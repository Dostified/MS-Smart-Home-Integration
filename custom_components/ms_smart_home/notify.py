"""Generic notify platform for MS Smart Home Integration (Amazon Alexa & Fire TV)."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ._entity import MsSmartHomeEntity, async_register_platform


class MsSmartHomeNotify(MsSmartHomeEntity, NotifyEntity):
    """Notify entity so automations can target any Echo or Fire TV with notify.send_message."""

    _attr_supported_features = getattr(NotifyEntityFeature, "TITLE", 0)

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        await self.coordinator.async_send_command(
            self._device_id,
            self._control_key,
            {"message": message, "title": title or "MS Smart Home"},
        )


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_register_platform(hass, entry, async_add_entities, "notify", MsSmartHomeNotify)
