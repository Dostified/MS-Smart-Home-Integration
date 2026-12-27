"""Constants for MS Smart Home Integration."""

from __future__ import annotations

DOMAIN = "ms_smart_home"
SW_VERSION = "1.9.27"

CONF_PROVIDER = "provider"

# 11 consolidated providers, and the link to another Home Assistant.
PROVIDER_MS_IP_CAM = "ms_ip_cam"
PROVIDER_VGUARD = "vguard"
PROVIDER_QUBO = "qubo"
PROVIDER_EZVIZ = "ezviz"
PROVIDER_EZYKAM = "ezykam"
PROVIDER_RTSP = "rtsp"
PROVIDER_TUYA = "tuya"
PROVIDER_TAPO = "tapo"
PROVIDER_ATOMBERG = "atomberg"
PROVIDER_EVOLVIOT = "evolviot"
PROVIDER_MIRAIE = "miraie"
PROVIDER_ALEXA = "alexa"
PROVIDER_XIAOMI = "xiaomi_home"
PROVIDER_HA_SYNC = "ha_sync"

PROVIDERS: dict[str, str] = {
    PROVIDER_MS_IP_CAM: "MS IP Cam (Phone Camera)",
    PROVIDER_VGUARD: "V-Guard Smart 2.0",
    PROVIDER_QUBO: "Qubo Smart Home",
    PROVIDER_EZVIZ: "Hikvision EZVIZ",
    PROVIDER_EZYKAM: "CP Plus EZYKAM+",
    PROVIDER_RTSP: "Local RTSP / ONVIF Camera",
    PROVIDER_TUYA: "Tuya / Smart Life",
    PROVIDER_TAPO: "TP-Link Tapo",
    PROVIDER_ATOMBERG: "Atomberg",
    PROVIDER_EVOLVIOT: "EvolvIoT",
    PROVIDER_MIRAIE: "Panasonic MirAIe",
    PROVIDER_ALEXA: "Amazon Alexa & Fire TV",
    PROVIDER_XIAOMI: "Xiaomi Home (Mi Home / MIoT)",
    PROVIDER_HA_SYNC: "Home Assistant Sync (Multi-Home Mesh & App)",
}

PLATFORMS: list[str] = [
    "binary_sensor",
    "button",
    "camera",
    "climate",
    "fan",
    "light",
    "lock",
    "media_player",
    "notify",
    "number",
    "select",
    "sensor",
    "switch",
    "text",
]
