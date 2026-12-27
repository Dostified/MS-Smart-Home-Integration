"""MS Smart Home Integration — unified Home Assistant integration for 11 providers."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import CONF_PROVIDER, DOMAIN, PLATFORMS, PROVIDER_HA_SYNC
from .models import ProviderCoordinator
from .providers import create_coordinator

_LOGGER = logging.getLogger(__name__)


def _prune_disabled_devices(hass: HomeAssistant, entry: ConfigEntry, provider: str) -> None:
    """Remove devices unchecked in the integration's Configure options from Home Assistant."""
    disabled = {str(x) for x in (entry.options.get("disabled_devices") or [])}
    if not disabled:
        return
    dev_reg = dr.async_get(hass)
    for dev in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
        if any(
            domain == DOMAIN and ident == f"{provider}_{did}"
            for domain, ident in dev.identifiers
            for did in disabled
        ):
            dev_reg.async_remove_device(dev.id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up an MS Smart Home provider config entry."""
    hass.data.setdefault(DOMAIN, {})
    from .sync import homekit_api
    from .providers import alexa_announce

    homekit_api.async_register(hass)
    alexa_announce.async_register(hass)

    provider = str(entry.data.get(CONF_PROVIDER, ""))
    if provider == PROVIDER_HA_SYNC:
        from .sync import setup as sync_setup

        hass.data[DOMAIN][f"{entry.entry_id}_options"] = dict(entry.options)
        await sync_setup.async_setup(hass, entry)
        entry.async_on_unload(entry.add_update_listener(_async_update_listener))
        return True
    try:
        coordinator: ProviderCoordinator = create_coordinator(hass, entry)
    except ValueError as err:
        _LOGGER.error("Unsupported MS Smart Home provider %r: %s", provider, err)
        return False

    try:
        await coordinator.async_config_entry_first_refresh()
    except (ConfigEntryAuthFailed, ConfigEntryNotReady):
        await coordinator.async_shutdown()
        raise
    except Exception as err:  # pragma: no cover - defensive wrap
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady(f"{provider} initialization failed: {err}") from err

    hass.data[DOMAIN][entry.entry_id] = coordinator
    hass.data[DOMAIN][f"{entry.entry_id}_options"] = dict(entry.options)
    _prune_disabled_devices(hass, entry, provider)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if provider == "alexa":
        alexa_announce.register_device_notify_services(hass, entry.entry_id, coordinator)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry only when user options change (not on token/cache writes to entry.data)."""
    opts_key = f"{entry.entry_id}_options"
    prev_opts = hass.data.get(DOMAIN, {}).get(opts_key)
    curr_opts = dict(entry.options)
    if prev_opts is not None and curr_opts == prev_opts:
        return
    hass.data.setdefault(DOMAIN, {})[opts_key] = curr_opts
    if prev_opts is not None and entry.data.get(CONF_PROVIDER) == PROVIDER_HA_SYNC:
        from .sync.share import SHARE_OPTIONS

        if {k for k in {*prev_opts, *curr_opts} if prev_opts.get(k) != curr_opts.get(k)} <= SHARE_OPTIONS:
            await hass.data[DOMAIN][entry.entry_id].async_share_changed()
            return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an MS Smart Home provider config entry."""
    if entry.data.get(CONF_PROVIDER) == PROVIDER_HA_SYNC:
        from .sync import setup as sync_setup

        return await sync_setup.async_unload(hass, entry)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        domain_data = hass.data.get(DOMAIN, {})
        domain_data.pop(f"{entry.entry_id}_options", None)
        if str(entry.data.get(CONF_PROVIDER, "")) == "alexa":
            from .providers import alexa_announce

            alexa_announce.unregister_device_notify_services(hass, entry.entry_id)
        coordinator: ProviderCoordinator | None = domain_data.pop(
            entry.entry_id, None
        )
        if coordinator is not None:
            await coordinator.async_shutdown()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up what a link to another home leaves behind."""
    if entry.data.get(CONF_PROVIDER) == PROVIDER_HA_SYNC:
        from .sync import setup as sync_setup

        await sync_setup.async_remove(hass, entry)
