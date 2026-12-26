"""Provider registry for MS Smart Home Integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import (
    CONF_PROVIDER,
    PROVIDER_ATOMBERG,
    PROVIDER_ALEXA,
    PROVIDER_EVOLVIOT,
    PROVIDER_EZVIZ,
    PROVIDER_EZYKAM,
    PROVIDER_MIRAIE,
    PROVIDER_MS_IP_CAM,
    PROVIDER_QUBO,
    PROVIDER_RTSP,
    PROVIDER_TAPO,
    PROVIDER_TUYA,
    PROVIDER_VGUARD,
    PROVIDER_XIAOMI,
)
from ..models import ProviderCoordinator


def create_coordinator(hass: HomeAssistant, entry: ConfigEntry) -> ProviderCoordinator:
    """Instantiate the coordinator matching entry.data['provider']."""
    provider = entry.data.get(CONF_PROVIDER)

    if provider == PROVIDER_MS_IP_CAM:
        from .ms_ip_cam import MsIpCamCoordinator

        return MsIpCamCoordinator(hass, entry)
    if provider == PROVIDER_RTSP:
        from .rtsp import RtspCoordinator

        return RtspCoordinator(hass, entry)
    if provider == PROVIDER_VGUARD:
        from .vguard import VGuardCoordinator

        return VGuardCoordinator(hass, entry)
    if provider == PROVIDER_QUBO:
        from .qubo import QuboCoordinator

        return QuboCoordinator(hass, entry)
    if provider == PROVIDER_EZVIZ:
        from .ezviz import EzvizCoordinator

        return EzvizCoordinator(hass, entry)
    if provider == PROVIDER_EZYKAM:
        from .ezykam import EzykamCoordinator

        return EzykamCoordinator(hass, entry)
    if provider == PROVIDER_TUYA:
        from .tuya import TuyaCoordinator

        return TuyaCoordinator(hass, entry)
    if provider == PROVIDER_TAPO:
        from .tapo import TapoCoordinator

        return TapoCoordinator(hass, entry)
    if provider == PROVIDER_ATOMBERG:
        from .atomberg import AtombergCoordinator

        return AtombergCoordinator(hass, entry)
    if provider == PROVIDER_EVOLVIOT:
        from .evolviot import EvolviotCoordinator

        return EvolviotCoordinator(hass, entry)
    if provider == PROVIDER_MIRAIE:
        from .miraie import MiraieCoordinator

        return MiraieCoordinator(hass, entry)
    if provider == PROVIDER_ALEXA:
        from .alexa import AlexaCoordinator

        return AlexaCoordinator(hass, entry)
    if provider == PROVIDER_XIAOMI:
        from .xiaomi_home import XiaomiHomeCoordinator

        return XiaomiHomeCoordinator(hass, entry)

    raise ValueError(f"Unknown provider: {provider!r}")
