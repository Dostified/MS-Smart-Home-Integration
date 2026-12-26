"""Qubo Smart Home provider — exact port of MSSmartHome QuboCloudClient + QuboProducts + QuboIntegration."""

from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import hashlib
import json
import logging
import re
import time
from typing import Any
import uuid

from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import PROVIDER_QUBO
from ..models import ControlSpec, DeviceRecord, ProviderCoordinator

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://srvcapp.platform.quboworld.com"
SP_ID = "d10e4bfb0153496e8e8bb955f7ebe413"
APP_ID = "com.hero.iot"
POLL_INTERVAL = timedelta(seconds=20)
WRITE_GRACE_SEC = 15.0
SILENT_LOGIN_GAP_SEC = 900.0

PRODUCT_BY_MODEL: dict[str, str] = {
    "HBH01": "bleHub", "HBW01": "smartBulbWifi", "HCB01": "babyMonitoringCamera",
    "HCD01": "videoDoorbell", "HCD04": "videoDoorbellPro", "HCD05": "videoDoorbellProWifi",
    "HCI01": "indoorCamera", "HCM01": "multipurposeCamera", "HCO01": "outdoorCamera",
    "HCO04": "bulletOutdoorCamera", "HCO06": "bulletcam2K4MP", "HCO07": "bulletcamPan2K4MP",
    "HCP01": "ptzCamera", "HCP02": "ptzeCamera", "HCP03": "ptzSkirtCamera", "HCP04": "ptze2kCamera",
    "HCP05": "ptzCamera", "HCP06": "ptzCamera3MP", "HCP07": "ptzCameraQ1003MP", "HCP10": "cam3602K4MP",
    "HCP11": "outdoorCam3602K4MP", "HCP12": "ptzCamera3MP", "HCP14": "ptzCamera3MP",
    "HCP15": "ptzCamera3MP", "HCP16": "ptzCameraQ1003MP", "HCP17": "ptzCamera3MP",
    "HCP18": "cam360BabyMonitoring", "HCP19": "cam360BabyMonitoring", "HCP21": "outdoorCam360Pro4G",
    "HCP22": "bulletCamPro1804G", "HDS01": "contactSwitch", "HDT01": "displayTablet",
    "HEB01": "emergencyButton", "HGS01": "gasSensor", "HHF01": "hearableFrames", "HHL01": "bleHub",
    "HLB01": "smartBulbWifi9W", "HLB10": "smartBulbWifi12W", "HLM01": "smartDoorLock",
    "HLM02": "DeftunLock", "HLM04": "smartDoorLockElite", "HLM05": "smartDoorLockPrima",
    "HLM07": "NextGenEliteM7", "HLM08": "DeftunLock", "HLM09": "smartDoorLockSelectGold",
    "HLM10": "smartDoorLockEssentialGold", "HLR01": "rimDoorLock", "HLW01": "DeftunLock",
    "HMS01": "occupancySensor", "HPH01": "smartPurifier", "HPH02": "smartPurifier",
    "HPH03": "smartPurifier", "HPH04": "smartAirPurifierX4", "HPH05": "smartAirPurifierX5",
    "HPH06": "smartAirPurifierR250", "HPH07": "smartAirPurifierR700", "HPH08": "smartAirPurifierQ450",
    "HRH02": "smartPTCHeaterQ2000", "HSA01": "smokeSensor", "HSP01": "smartPlug",
    "HSP02": "smartPlugWifi10A", "HSP10": "smartPlugWifi16A", "HVS01": "movementSensor",
    "HWL01": "waterLeakage",
}
PRODUCT_NAMES: dict[str, str] = {
    v.lower(): v for v in list(PRODUCT_BY_MODEL.values()) + ["cam3602K3MP14"]
}
MODEL_RE = re.compile(r"^H[A-Z]{2}\d{2}")
MOBILE_APP_RE = re.compile(r"^mobile[ _-]?(app|phone|device)", re.IGNORECASE)
NAME_FIELDS = ("deviceName", "dName", "name", "nickName", "displayName", "fullName")
WRAPPERS = {"data", "shadow", "state", "reported", "services", "devices", "shadows", "device"}
PURIFIER_MODES = {"Auto": "auto", "Sleep": "sleep", "Manual": "manual", "QSense": "qsense"}


class QuboAuthError(RuntimeError):
    """Structured Qubo auth error carrying an HA translation error key."""

    def __init__(self, error_key: str, message: str) -> None:
        super().__init__(message)
        self.error_key = error_key


def generate_qubo_device_id(seed: str = "") -> str:
    """Return a stable Qubo Source-Device-Id when seeded, or a random one otherwise."""
    if seed:
        digest = hashlib.sha256(f"ms_smart_home_qubo:{seed.strip().lower()}".encode("utf-8")).hexdigest()[:16]
        return f"msh-{digest}"
    return f"msh-{uuid.uuid4().hex[:16]}"


def _normalize_phone(raw: str, isd: str = "+91") -> tuple[str, str]:
    clean_isd = isd.strip() or "+91"
    if not clean_isd.startswith("+"):
        clean_isd = f"+{clean_isd}"
    digits = "".join(c for c in raw if c.isdigit())
    if clean_isd == "+91" and len(digits) > 10 and digits.startswith("91"):
        digits = digits[-10:]
    if clean_isd == "+91" and len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits, clean_isd


def _looks_like_user_id(value: str) -> bool:
    return len(value) >= 16 and any(c.isdigit() for c in value)


def _parse_jwt_sub(jwt: str) -> str:
    parts = jwt.split(".")
    if len(parts) < 2:
        return ""
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        obj = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        # Qubo tokens carry the account id in "user"; "sub" is only the token kind ("USER"), never an id.
        for k in ("userUUID", "user_uuid", "user", "uuid", "sub"):
            if _looks_like_user_id(str(obj.get(k) or "")):
                return str(obj[k])
    except Exception:
        pass
    return ""


def _decode_jwt_expiry_ms(jwt: str) -> int:
    parts = jwt.split(".")
    if len(parts) < 2:
        return 0
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        obj = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        exp = obj.get("exp")
        if isinstance(exp, (int, float)) and exp > 0:
            return int(float(exp) * 1000)
    except Exception:
        pass
    return 0


def _unwrap_data(root: dict[str, Any]) -> dict[str, Any]:
    d = root.get("data")
    if isinstance(d, dict):
        return d
    if isinstance(d, list) and d:
        objs = [x for x in d if isinstance(x, dict)]
        for o in objs:
            if o.get("email") or o.get("accessToken") or o.get("token"):
                return o
        if objs:
            return objs[0]
    return root


def _extract_array(obj: dict[str, Any], *keys: str) -> list[Any]:
    for k in keys:
        v = obj.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            for sub in ("items", "list", "units", "devices", "shadows"):
                inner = v.get(sub)
                if isinstance(inner, list):
                    return inner
    return []


def _extract_auth(
    root: dict[str, Any],
    dev_id: str,
    email: str = "",
    phone: str = "",
    isd: str = "+91",
    fallback_uid: str = "",
    fallback_sub: str = "",
) -> dict[str, Any]:
    data = _unwrap_data(root)
    tok_obj = data.get("token") if isinstance(data.get("token"), dict) else (data.get("auth") if isinstance(data.get("auth"), dict) else data)
    access = str(
        tok_obj.get("accessToken")
        or tok_obj.get("access_token")
        or data.get("accessToken")
        or data.get("access_token")
        or root.get("accessToken")
        or (data.get("token") if isinstance(data.get("token"), str) else "")
        or ""
    )
    refresh = str(
        tok_obj.get("refreshToken")
        or tok_obj.get("refresh_token")
        or data.get("refreshToken")
        or data.get("refresh_token")
        or root.get("refreshToken")
        or ""
    )
    uid = str(
        data.get("userUUID")
        or data.get("userUuid")
        or data.get("uuid")
        or data.get("userId")
        or root.get("userUUID")
        or _parse_jwt_sub(access)
        or fallback_uid
        or ""
    )
    raw_exp = tok_obj.get("expiresIn") or tok_obj.get("expires_in") or data.get("expiresIn") or data.get("expires_in") or root.get("expiresIn")
    jwt_exp_ms = _decode_jwt_expiry_ms(access)
    if jwt_exp_ms > 0:
        expiry_ms = jwt_exp_ms
    else:
        try:
            exp_sec = int(float(raw_exp)) if raw_exp is not None else 3600
        except (TypeError, ValueError):
            exp_sec = 3600
        if exp_sec <= 0:
            exp_sec = 3600
        expiry_ms = int(time.time() * 1000) + exp_sec * 1000
    # Authenticated Qubo REST requests require Subscriber-Key == current accessToken (never a stale OTP token).
    sub_key = str(data.get("subscriberKey") or tok_obj.get("subscriberKey") or access or fallback_sub)
    return {
        "email": email or str(data.get("email") or ""),
        "phone": phone,
        "isd_code": isd,
        "source_device_id": dev_id,
        "access_token": access,
        "refresh_token": refresh,
        "user_uuid": uid,
        "subscriber_key": sub_key,
        "token_expiry_ms": expiry_ms,
    }


def _collect_text(obj: dict[str, Any], out: dict[str, str], depth: int = 0) -> None:
    for k, v in obj.items():
        if isinstance(v, str) and k not in out:
            out[k] = v.strip()
        elif isinstance(v, dict) and depth == 0:
            _collect_text(v, out, 1)


def _kind_of_model(code: str) -> str | None:
    if code.startswith("HC"):
        return "camera"
    if code.startswith("HSP"):
        return "plug"
    if code.startswith(("HLB", "HBW")):
        return "bulb"
    if code.startswith("HPH"):
        return "purifier"
    if code.startswith("HRH"):
        return "heater"
    if code.startswith("HL"):
        return "lock"
    return None


def _kind_of_product(product: str) -> str | None:
    p = product.lower()
    if "cam" in p or "doorbell" in p:
        return "camera"
    if "plug" in p or "socket" in p:
        return "plug"
    if "bulb" in p or "light" in p:
        return "bulb"
    if "purifier" in p:
        return "purifier"
    if "heater" in p:
        return "heater"
    if "lock" in p or p == "nextgenelitem7":
        return "lock"
    if "sensor" in p or p in {"contactswitch", "waterleakage", "emergencybutton", "blehub", "displaytablet", "hearableframes"}:
        return "sensor"
    if "switch" in p:
        return "plug"
    return None


def identify_qubo_device(obj: dict[str, Any]) -> tuple[str, str, str] | None:
    """Exact port of QuboProducts.identify -> (model, product, kind) or None for mobile apps."""
    fields: dict[str, str] = {}
    _collect_text(obj, fields)
    described = [v for k, v in fields.items() if k not in NAME_FIELDS]
    model_text = next(
        (fields[k] for k in ("modelNo", "actualModelNo", "dModelNo", "deviceModel", "model", "modelCode") if fields.get(k)),
        "",
    )
    if not model_text:
        model_text = next((v for v in described if MODEL_RE.match(v.upper())), "")
    m = MODEL_RE.match(model_text.strip().upper())
    code = m.group(0) if m else None
    product = next((PRODUCT_NAMES[v.lower()] for v in described if v.lower() in PRODUCT_NAMES), None)
    if product is None and code:
        product = PRODUCT_BY_MODEL.get(code)
    dev_type = next(
        (fields[k] for k in ("deviceDeclarationName", "productType", "productName", "deviceType", "type", "category") if fields.get(k)),
        "",
    )
    display_name = next((fields[k] for k in NAME_FIELDS if fields.get(k)), "Qubo Device")
    handles = [fields.get("handleName"), fields.get("device_handleName"), dev_type, model_text]
    if any(h and MOBILE_APP_RE.search(h) for h in handles):
        return None
    if product is None and code is None and MOBILE_APP_RE.search(display_name):
        return None
    kind = (
        _kind_of_product(product)
        if product
        else (_kind_of_model(code) if code else _kind_of_product(dev_type))
    )
    if not kind:
        return None
    return model_text, product or dev_type, kind


def identify_qubo_kind(dev: dict[str, Any]) -> str | None:
    ident = identify_qubo_device(dev)
    return ident[2] if ident else None


def stream_device_type(product: str) -> str:
    p = product.lower()
    if not p:
        return "CAMERA"
    if p in ("multipurposecamera", "outdoorcamera"):
        return "MPC"
    if p == "babymonitoringcamera":
        return "BMC"
    if p in {
        "bulletoutdoorcamera", "ptzcamera", "videodoorbell", "ptze2kcamera", "ptzcamera3mp",
        "cam3602k3mp14", "cam360babymonitoring", "ptzcameraq1003mp", "ptzecamera",
        "bulletcam2k4mp", "bulletcampan2k4mp", "cam3602k4mp", "outdoorcam3602k4mp", "outdoorcam360pro4g",
    }:
        return "ptzCamera"
    return product


def power_service(product: str, attrs: dict[str, str]) -> str:
    if "lcswitchcontrol.power" in attrs:
        return "lcSwitchControl"
    if "switchcontrol.power" in attrs or product.lower() == "smartplug":
        return "switchControl"
    return "lcSwitchControl"


def as_switch(val: str | None) -> bool | None:
    if val is None:
        return None
    v = val.strip().lower()
    if v in ("on", "true", "1", "enable", "enabled", "yes"):
        return True
    if v in ("off", "false", "0", "disable", "disabled", "no"):
        return False
    return None


def switch_word(current: str | None, on: bool) -> str:
    v = (current or "").strip().lower()
    if v in ("true", "false"):
        return "true" if on else "false"
    if v in ("on", "off"):
        return "on" if on else "off"
    if v in ("1", "0"):
        return "1" if on else "0"
    return "enable" if on else "disable"


def pan_tilt_payload(unit_uuid: str, device_uuid: str, direction: str) -> dict[str, Any] | None:
    cmd = {"up": "moveDown", "right": "moveRight", "down": "moveTop", "left": "moveLeft"}.get(direction.lower())
    if not cmd:
        return None
    return {
        "payload": {
            "devices": {
                "deviceUUID": device_uuid,
                "services": {
                    "panTiltControl": {
                        "commands": {cmd: {"instanceId": 0, "parameters": {}}}
                    }
                },
            }
        },
        "topic": f"/control/{unit_uuid}/{device_uuid}/panTiltControl",
    }


def _attributes_of(kind: str, product: str, attrs: dict[str, str]) -> list[tuple[str, str]]:
    pwr = (power_service(product, attrs), "power")
    if kind == "camera":
        return [
            ("cameraFunction", "state"),
            ("nightModeControl", "bulletCamNightMode" if product == "bulletOutdoorCamera" else "mpc_nightMode"),
            ("motionTracking", "enabled"),
            ("intruderAlarmControl", "intruderAlarm"),
        ]
    if kind == "bulb":
        return [pwr, ("colorModeControl", "mode"), ("colorRGBControl", "color"), ("colorWarmthControl", "color")]
    if kind == "purifier":
        return [pwr, ("fanSpeedControl", "speed"), ("fanControlMode", "state"), ("aqiStatus", "PM25"), ("childLockControl", "state")]
    if kind == "heater":
        return [pwr, ("swingControl", "state"), ("childLockControl", "state"), ("temperatureSettings", "currentRoomTemperature")]
    if kind == "plug":
        return [pwr, ("powerMeasurement", "consumption")] if pwr[0] == "switchControl" else [pwr]
    if kind == "lock":
        return [("lockControl", "lockState")]
    if kind == "sensor":
        return {
            "smokeSensor": [("smokeSensing", "state")],
            "gasSensor": [("gasSensing", "state")],
            "contactSwitch": [("contactSwitchStatus", "state")],
        }.get(product, [])
    return []


def parse_shadow(root: Any) -> dict[str, str]:
    """Exact port of QuboProducts.parseShadow."""
    out: dict[str, str] = {}

    def _put(service: str | None, name: str | None, val: Any) -> None:
        if not service or not name:
            return
        scalar: str | None = None
        if isinstance(val, (str, int, float, bool)):
            scalar = str(val)
        elif isinstance(val, dict):
            sv = val.get("value", val.get("attributeValue"))
            if isinstance(sv, (str, int, float, bool)):
                scalar = str(sv)
        if scalar is not None:
            cleaned = scalar.strip().strip('"')
            if cleaned:
                out[f"{service}.{name}".lower()] = cleaned

    def _walk(el: Any, inherited: str | None) -> None:
        if el is None:
            return
        if isinstance(el, list):
            for item in el:
                _walk(item, inherited)
            return
        if not isinstance(el, dict):
            return
        named = el.get("serviceName") or el.get("service")
        service = str(named) if isinstance(named, str) and named else inherited
        if isinstance(el.get("attributeName"), str):
            _put(service, el["attributeName"], el.get("attributeValue", el.get("value")))
        attrs = el.get("attributes")
        if isinstance(attrs, list):
            for item in attrs:
                if not isinstance(item, dict):
                    continue
                if "serviceName" in item or "service" in item:
                    _walk(item, service)
                else:
                    nm = item.get("name") or item.get("attributeName")
                    _put(service, str(nm) if nm else None, item.get("value", item.get("attributeValue")))
        elif isinstance(attrs, dict):
            for k, v in attrs.items():
                _put(service, str(k), v)
        keyed_by_service = named is None and inherited is not None and "attributeName" not in el
        for k, v in el.items():
            if k in ("attributes", "desired", "metadata"):
                continue
            if keyed_by_service and isinstance(v, (str, int, float, bool)):
                _put(service, k, v)
            elif keyed_by_service and isinstance(v, dict) and "value" in v:
                _put(service, k, v)
            elif isinstance(v, (dict, list)):
                _walk(v, service if k in WRAPPERS else (service or k))

    _walk(root, None)
    return out


def format_qubo_bulb_color(
    rgb: tuple[int, int, int] = (255, 255, 255),
    cool: int = 0,
    warm: int = 0,
    brightness: int = 100,
    tail: str = "0.5,0.5",
) -> str:
    """Exact Qubo bulb wire format: 'r,g,b,cool,warm,brightness,0.5,0.5'."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return f"{r},{g},{b},{int(cool)},{int(warm)},{max(1, min(100, int(brightness)))},{tail}"


def parse_qubo_bulb_color(raw: str | None) -> dict[str, Any]:
    parts = [p.strip() for p in (raw or "").split(",")]
    if len(parts) < 5:
        return {}
    try:
        r, g, b, cool, warm = (int(parts[i]) for i in range(5))
        br = max(1, min(100, int(parts[5]))) if len(parts) >= 6 else 100
        tail = f"{parts[6]},{parts[7]}" if len(parts) >= 8 else "0.5,0.5"
        return {"rgb_color": (r, g, b), "cool": cool, "warm": warm, "brightness_pct": br, "tail": tail}
    except ValueError:
        return {}


def _headers(
    dev_id: str,
    access_token: str = "",
    user_uuid: str = "",
    subscriber_key: str = "",
    source: str = "Android",
    include_token_type: bool = True,
    include_identity: bool = True,
) -> dict[str, str]:
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "okhttp/4.12.0",
        "App-Id": APP_ID,
        "Source-Device-Id": dev_id,
        "Source": source,
    }
    if include_token_type:
        h["Token-Type"] = "USER"
    if access_token:
        h["Authorization"] = f"Bearer {access_token}"
    if include_identity:
        if user_uuid:
            h["User-UUID"] = user_uuid
        sub = access_token or subscriber_key
        if sub:
            h["Subscriber-Key"] = sub
    else:
        if user_uuid:
            h["User-UUID"] = user_uuid
        if subscriber_key:
            h["Subscriber-Key"] = subscriber_key
    return h


async def _read_json_safe(resp: Any) -> tuple[dict[str, Any], str]:
    """Read an aiohttp response safely into (dict, raw_text), wrapping arrays like OkHttp client."""
    try:
        raw_text = await resp.text()
    except Exception:
        return {}, ""
    if not raw_text:
        return {}, ""
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return {}, raw_text.strip()
    if isinstance(parsed, dict):
        return parsed, raw_text
    if isinstance(parsed, list):
        return {"data": parsed}, raw_text
    return {}, raw_text.strip()


def _extract_error_code(data: dict[str, Any]) -> str:
    for key in ("code", "errorCode"):
        val = data.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    inner = data.get("data")
    if isinstance(inner, dict):
        for key in ("code", "errorCode"):
            val = inner.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
    return ""


def _extract_error_message(data: dict[str, Any], raw_text: str = "") -> str:
    def _from_obj(obj: dict[str, Any] | None) -> str:
        if not isinstance(obj, dict):
            return ""
        for key in ("message", "errorMessage", "error", "msg", "description"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list):
                joined = "; ".join(str(x).strip() for x in val if str(x).strip())
                if joined:
                    return joined
        return ""

    msg = _from_obj(data) or _from_obj(data.get("data") if isinstance(data.get("data"), dict) else None)
    if msg:
        return msg
    if raw_text and len(raw_text) < 200 and not raw_text.lstrip().startswith("<"):
        return raw_text
    return ""


def _is_login_limit(code: int, data: dict[str, Any], raw_text: str = "") -> bool:
    err_code = _extract_error_code(data).upper()
    if err_code == "ERR_SM_050":
        return True
    combined = f"{_extract_error_message(data, raw_text)} {err_code}".lower()
    return code in (400, 401, 403) and any(
        needle in combined for needle in ("login limit", "session limit", "device limit", "err_sm_050")
    )


def _to_auth_error(status: int, data: dict[str, Any], raw_text: str, fallback: str) -> QuboAuthError:
    err_code = _extract_error_code(data).upper()
    msg = _extract_error_message(data, raw_text)
    if _is_login_limit(status, data, raw_text):
        return QuboAuthError(
            "qubo_login_limit",
            "Qubo login limit reached (ERR_SM_050). Open Qubo app → Settings → Logged In Devices, sign out an old device, and retry.",
        )
    if err_code == "ERR_SM_059" or "otp limit" in msg.lower() or "err_sm_059" in msg.lower():
        return QuboAuthError(
            "qubo_otp_limit",
            "Qubo OTP verification limit exhausted (ERR_SM_059). Wait 60 minutes or sign in with Email & Password.",
        )
    if status <= 0 or status >= 500:
        return QuboAuthError("cannot_connect", msg or fallback)
    detail = f"{msg} ({err_code})" if (msg and err_code and err_code not in msg.upper()) else (msg or fallback)
    return QuboAuthError("invalid_auth", detail)


async def async_qubo_email_login(
    hass: HomeAssistant, email: str, password: str, source_device_id: str, allow_force: bool = True
) -> dict[str, Any]:
    """Port of QuboCloudClient.loginWithEmailPassword.

    A force login makes Qubo sign another device out when the account is full (two devices on the
    free plan). Only a sign-in the user starts may do that; a background renewal passes
    ``allow_force=False``, or Home Assistant and the phone would keep signing each other out.
    """
    session = async_get_clientsession(hass)
    clean_email = email.strip()
    if not clean_email or not password:
        raise QuboAuthError("invalid_auth", "Enter your Qubo email and password.")
    last_status = 0
    last_data: dict[str, Any] = {}
    last_raw = ""
    last_err: Exception | None = None
    attempts = (
        # Every attempt keeps system=CS: Qubo rejects a login without it (ERR_BAD_REQUEST), which
        # used to stop this loop before the force login and hide the real reason.
        ("?system=CS", False, "USER"),
        ("?system=CS&forceLogin=true", True, "USER"),
        ("?system=CS&forceLogin=true", True, "Android"),
    )
    if not allow_force:
        attempts = attempts[:1]
    limit_error: QuboAuthError | None = None
    for suffix, force, src in attempts:
        body: dict[str, Any] = {
            "username": clean_email,
            "password": password,
            "deviceAttribute": source_device_id,
            "deviceId": source_device_id,
        }
        if force:
            body["forceLogin"] = True
        hdrs = _headers(source_device_id, source=src, include_token_type=True, include_identity=False)
        try:
            async with session.post(
                f"{BASE_URL}/sms/api/v1/sp/{SP_ID}/user/login{suffix}",
                json=body,
                headers=hdrs,
                timeout=ClientTimeout(total=25),
            ) as resp:
                data, raw_text = await _read_json_safe(resp)
                last_status, last_data, last_raw = resp.status, data, raw_text
                if resp.status in range(200, 300) and data:
                    parsed = _extract_auth(data, source_device_id, email=clean_email)
                    if parsed["access_token"]:
                        return parsed
                _LOGGER.warning(
                    "Qubo email login %s (src=%s) -> HTTP %s code=%s msg=%s",
                    suffix or "(default)",
                    src,
                    resp.status,
                    _extract_error_code(data),
                    _extract_error_message(data, raw_text)[:160],
                )
                if _is_login_limit(resp.status, data, raw_text):
                    limit_error = _to_auth_error(resp.status, data, raw_text, "")
                    continue
                if resp.status >= 500:
                    continue
                break
        except (ClientError, TimeoutError) as err:
            last_err = err
            _LOGGER.warning("Qubo email login %s (src=%s) network/timeout: %s", suffix or "(default)", src, err)
            # Do not go on to a force login (it signs out another device) just because of a timeout.
            break
    if limit_error is not None:
        raise limit_error
    if last_status == 0 and last_err is not None:
        raise QuboAuthError("cannot_connect", f"Could not reach Qubo server: {last_err}") from last_err
    raise _to_auth_error(last_status, last_data, last_raw, f"Qubo login failed (HTTP {last_status})")


async def async_qubo_phone_send_otp(
    hass: HomeAssistant, phone: str, source_device_id: str, isd_code: str = "+91"
) -> dict[str, Any]:
    num, isd = _normalize_phone(phone, isd_code)
    if len(num) < 7:
        raise QuboAuthError("invalid_auth", "Enter a valid mobile number.")
    session = async_get_clientsession(hass)
    try:
        async with session.post(
            f"{BASE_URL}/sms/api/v1/sp/{SP_ID}/user/phone/login",
            json={"phone": num, "isdCode": isd, "deviceAttribute": source_device_id},
            headers=_headers(source_device_id, source="USER", include_token_type=False, include_identity=False),
            timeout=ClientTimeout(total=18),
        ) as resp:
            data, raw_text = await _read_json_safe(resp)
            if resp.status not in range(200, 300) or not data:
                _LOGGER.warning(
                    "Qubo send OTP -> HTTP %s code=%s msg=%s",
                    resp.status,
                    _extract_error_code(data),
                    _extract_error_message(data, raw_text)[:160],
                )
                raise _to_auth_error(resp.status, data, raw_text, f"Failed to send Qubo OTP (HTTP {resp.status})")
            d_obj = _unwrap_data(data)
            return {
                "phone": num,
                "isd_code": isd,
                "challenge_uuid": str(d_obj.get("uuid") or data.get("uuid") or ""),
            }
    except QuboAuthError:
        raise
    except (ClientError, TimeoutError) as err:
        raise QuboAuthError("cannot_connect", f"Could not reach Qubo server: {err}") from err


async def async_qubo_phone_verify_otp(
    hass: HomeAssistant,
    phone: str,
    otp: str,
    source_device_id: str,
    isd_code: str = "+91",
    challenge_uuid: str = "",
) -> dict[str, Any]:
    """Exact port of QuboCloudClient.verifyPhoneOtp + emailprofile/login exchange."""
    num, isd = _normalize_phone(phone, isd_code)
    clean_otp = "".join(ch for ch in str(otp) if ch.isdigit()) or str(otp).strip()
    if not clean_otp:
        raise QuboAuthError("invalid_auth", "Enter the OTP code sent to your phone.")
    session = async_get_clientsession(hass)
    verify_body: dict[str, Any] = {
        "phone": num,
        "isdCode": isd,
        "otp": clean_otp,
        "deviceAttribute": source_device_id,
    }
    if challenge_uuid:
        verify_body["uuid"] = challenge_uuid
    try:
        async with session.post(
            f"{BASE_URL}/sms/api/v1/sp/{SP_ID}/user/phone/verify",
            json=verify_body,
            headers=_headers(source_device_id, source="USER", include_token_type=False, include_identity=False),
            timeout=ClientTimeout(total=18),
        ) as resp:
            raw, raw_text = await _read_json_safe(resp)
            if resp.status not in range(200, 300) or not raw:
                _LOGGER.warning(
                    "Qubo verify OTP -> HTTP %s code=%s msg=%s",
                    resp.status,
                    _extract_error_code(raw),
                    _extract_error_message(raw, raw_text)[:160],
                )
                raise _to_auth_error(resp.status, raw, raw_text, f"Invalid Qubo OTP (HTTP {resp.status})")
    except QuboAuthError:
        raise
    except (ClientError, TimeoutError) as err:
        raise QuboAuthError("cannot_connect", f"Could not reach Qubo server: {err}") from err

    # /user/phone/verify can return multiple account profiles; prefer the profile carrying an email.
    candidates: list[dict[str, Any]] = []
    if isinstance(raw.get("data"), list):
        candidates = [x for x in raw["data"] if isinstance(x, dict)]
    d_obj = next((c for c in candidates if c.get("email")), None) or _unwrap_data(raw)
    temp_tok = str(d_obj.get("accessToken") or d_obj.get("token") or d_obj.get("subscriberKey") or raw.get("token") or "")
    uid = str(d_obj.get("userUUID") or d_obj.get("userUuid") or d_obj.get("uuid") or d_obj.get("userId") or raw.get("userUUID") or _parse_jwt_sub(temp_tok) or "")
    profiles = d_obj.get("profiles") or raw.get("profiles") or d_obj.get("emailProfiles") or []
    target_user = ""
    if isinstance(profiles, list) and profiles and isinstance(profiles[0], dict):
        target_user = str(profiles[0].get("email") or profiles[0].get("username") or "")
    target_user = target_user or str(d_obj.get("email") or d_obj.get("username") or raw.get("email") or num)

    ex_status = 0
    ex_data: dict[str, Any] = {}
    ex_raw_text = ""
    if uid and temp_tok:
        for force in (False, True):
            suffix = "?forceLogin=true" if force else ""
            ex_body: dict[str, Any] = {"username": target_user, "deviceAttribute": source_device_id}
            if force:
                ex_body["forceLogin"] = True
            try:
                async with session.post(
                    f"{BASE_URL}/sms/api/v1/sp/{SP_ID}/user/emailprofile/login{suffix}",
                    json=ex_body,
                    headers=_headers(source_device_id, source="Android", include_token_type=True, include_identity=False, user_uuid=uid, subscriber_key=temp_tok),
                    timeout=ClientTimeout(total=18),
                ) as resp2:
                    ex_data, ex_raw_text = await _read_json_safe(resp2)
                    ex_status = resp2.status
                    if resp2.status in range(200, 300) and ex_data:
                        parsed = _extract_auth(ex_data, source_device_id, email=target_user if "@" in target_user else "", phone=num, isd=isd, fallback_uid=uid)
                        if parsed["access_token"]:
                            return parsed
                    _LOGGER.warning(
                        "Qubo emailprofile/login%s -> HTTP %s code=%s msg=%s",
                        suffix,
                        resp2.status,
                        _extract_error_code(ex_data),
                        _extract_error_message(ex_data, ex_raw_text)[:160],
                    )
                    if not _is_login_limit(resp2.status, ex_data, ex_raw_text):
                        break
            except (ClientError, TimeoutError) as err:
                raise QuboAuthError("cannot_connect", f"Qubo session exchange failed: {err}") from err

    partial = _extract_auth(raw, source_device_id, email=target_user if "@" in target_user else "", phone=num, isd=isd, fallback_uid=uid, fallback_sub=temp_tok)
    if partial["access_token"]:
        return partial
    raise _to_auth_error(ex_status, ex_data, ex_raw_text, "Qubo OTP exchange returned no access token")


class QuboCoordinator(ProviderCoordinator):
    """Coordinator matching MSSmartHome QuboCloudClient + QuboIntegration."""

    provider_id = PROVIDER_QUBO

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, entry, update_interval=POLL_INTERVAL)
        self._access_token = str(entry.data.get("access_token", ""))
        self._refresh_token = str(entry.data.get("refresh_token", ""))
        self._user_uuid = str(entry.data.get("user_uuid", ""))
        # Auto-heal any entry where an older build saved a temporary OTP token in subscriber_key!
        self._subscriber_key = self._access_token or str(entry.data.get("subscriber_key", ""))
        self._device_id = str(entry.data.get("source_device_id") or generate_qubo_device_id())
        jwt_exp = _decode_jwt_expiry_ms(self._access_token)
        try:
            saved_exp = int(entry.data.get("token_expiry_ms") or 0)
        except (TypeError, ValueError):
            saved_exp = 0
        self._token_expiry_ms = jwt_exp or saved_exp
        if not _looks_like_user_id(self._user_uuid):
            # Older versions saved the token kind ("USER") as the account id, so every renewal was refused.
            self._user_uuid = (
                _parse_jwt_sub(self._access_token) or _parse_jwt_sub(self._refresh_token) or self._user_uuid
            )
        self._email = str(entry.data.get("email", ""))
        self._password = str(entry.data.get("password", ""))
        self._token_lock = asyncio.Lock()
        self._silent_login_at = 0.0
        self._sign_in_needed = False
        self._records: dict[str, dict[str, Any]] = {}
        self._sent: dict[str, tuple[str, float]] = {}
        self._active_streams: dict[str, dict[str, str]] = {}

    def _hdrs(self, include_bearer: bool = True) -> dict[str, str]:
        return _headers(
            self._device_id,
            self._access_token if include_bearer else "",
            self._user_uuid,
            self._subscriber_key if include_bearer else "",
            include_identity=include_bearer,
        )

    async def _ensure_token(self, force: bool = False, refused_token: str = "") -> bool:
        """Renew the session when needed.

        One renewal at a time: a refresh token works once, so two requests that renew together would
        end the session. ``refused_token`` is the token a request just failed with.
        """
        async with self._token_lock:
            if force and refused_token and refused_token != self._access_token:
                return True  # Renewed by another request in the meantime.
            if not force and self._access_token and (
                self._token_expiry_ms <= 0 or time.time() * 1000 < self._token_expiry_ms - 120_000
            ):
                return True
            refreshed = await self._refresh_session()
            if refreshed:
                self._sign_in_needed = False
                return True
            if refreshed is False and await self._silent_login():
                self._sign_in_needed = False
                return True
            return not force and bool(self._access_token)

    def _store_session(self, upd: dict[str, Any]) -> None:
        self._access_token = upd["access_token"]
        self._refresh_token = upd["refresh_token"] or self._refresh_token
        self._user_uuid = upd["user_uuid"] or self._user_uuid
        self._subscriber_key = upd["subscriber_key"]
        self._token_expiry_ms = upd["token_expiry_ms"]
        self.update_entry_data({
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "user_uuid": self._user_uuid,
            "subscriber_key": self._subscriber_key,
            "token_expiry_ms": self._token_expiry_ms,
        })

    async def _silent_login(self) -> bool:
        """Sign in again with the saved email and password, without signing out other devices."""
        if not self._email or not self._password:
            self._sign_in_needed = True
            return False
        if self._silent_login_at and time.monotonic() - self._silent_login_at < SILENT_LOGIN_GAP_SEC:
            return False
        self._silent_login_at = time.monotonic()
        try:
            upd = await async_qubo_email_login(
                self.hass, self._email, self._password, self._device_id, allow_force=False
            )
        except QuboAuthError as err:
            _LOGGER.warning("Qubo background sign-in failed (%s): %s", err.error_key, err)
            self._sign_in_needed = err.error_key != "cannot_connect"
            return False
        self._store_session(upd)
        self._silent_login_at = 0.0
        _LOGGER.info("Qubo signed in again with the saved email")
        return True

    async def _refresh_session(self) -> bool | None:
        """True when renewed, False when Qubo refused, None when Qubo could not be reached."""
        if not self._refresh_token or not self._user_uuid:
            _LOGGER.warning("Qubo cannot refresh token: missing refresh_token or user_uuid")
            return False
        session = async_get_clientsession(self.hass)
        refresh_url = f"{BASE_URL}/sms/api/v1/sp/{SP_ID}/users/{self._user_uuid}/auth/refresh"
        refresh_body = {"accessToken": self._access_token, "refreshToken": self._refresh_token}
        last_status = 0
        last_code = ""
        last_msg = ""
        for include_bearer in (True, False):
            hdrs = _headers(
                self._device_id,
                self._access_token if include_bearer else "",
                self._user_uuid,
                self._access_token,
                include_identity=True,
            )
            try:
                async with session.post(
                    refresh_url,
                    json=refresh_body,
                    headers=hdrs,
                    timeout=ClientTimeout(total=15),
                ) as resp:
                    last_status = resp.status
                    data, raw_text = await _read_json_safe(resp)
                    if resp.status in range(200, 300) and data:
                        upd = _extract_auth(data, self._device_id, fallback_uid=self._user_uuid)
                        if upd["access_token"]:
                            self._store_session(upd)
                            _LOGGER.info("Qubo session token refreshed successfully")
                            return True
                    last_code = _extract_error_code(data)
                    last_msg = _extract_error_message(data, raw_text)[:160]
            except (ClientError, TimeoutError, ValueError) as err:
                last_status = 0
                last_msg = str(err)[:160]
        _LOGGER.warning(
            "Qubo token refresh failed -> HTTP %s code=%s msg=%s",
            last_status,
            last_code,
            last_msg,
        )
        return False if 400 <= last_status < 500 and last_status not in (408, 429) else None

    async def _request(self, method: str, path: str, body: Any = None, quiet_404: bool = False) -> tuple[int, Any]:
        session = async_get_clientsession(self.hass)
        await self._ensure_token(force=False)
        for attempt in range(2):
            used_token = self._access_token
            hdrs = self._hdrs()
            try:
                async with session.request(
                    method, f"{BASE_URL}{path}", json=body, headers=hdrs, timeout=ClientTimeout(total=20)
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        if await self._ensure_token(force=True, refused_token=used_token):
                            continue
                        try:
                            raw = await resp.json(content_type=None)
                        except ValueError:
                            raw = {}
                        return 401, raw
                    raw_text = ""
                    try:
                        raw_text = await resp.text()
                    except Exception:
                        raw_text = ""
                    if resp.status >= 400 and not (quiet_404 and resp.status == 404):
                        _LOGGER.warning(
                            "Qubo %s %s -> HTTP %s: %s",
                            method,
                            path.split("?", 1)[0],
                            resp.status,
                            raw_text[:240],
                        )
                    if not raw_text:
                        return resp.status, {}
                    try:
                        raw = json.loads(raw_text)
                        if isinstance(raw, list):
                            return resp.status, {"data": raw}
                        return resp.status, raw
                    except ValueError:
                        return resp.status, {"_raw": raw_text[:240]}
            except (ClientError, TimeoutError):
                return -1, None
        return -1, None

    async def _fetch_shadows(self, recs: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
        wanted = {r["device_uuid"]: _attributes_of(r["kind"], r["product"], r["attrs"]) for r in recs}
        wanted = {k: v for k, v in wanted.items() if v}
        if not wanted:
            return {}
        for limit in (999, 1):
            req_arr = [
                {
                    "deviceUUID": dev_id,
                    "services": [
                        {"serviceName": svc, "attributes": [{"name": attr}]}
                        for svc, attr in pairs[:limit]
                    ],
                }
                for dev_id, pairs in wanted.items()
            ]
            code, raw = await self._request("POST", f"/unit-entity-management/api/v1/sp/{SP_ID}/devices/shadow", req_arr)
            if code in range(200, 300) and isinstance(raw, dict):
                out: dict[str, dict[str, str]] = {}
                for item in _extract_array(raw, "devices", "shadows", "data"):
                    if isinstance(item, dict) and item.get("deviceUUID"):
                        parsed = parse_shadow(item)
                        if parsed:
                            out[str(item["deviceUUID"])] = parsed
                if out:
                    return out
        # Fallback one-by-one
        single_out: dict[str, dict[str, str]] = {}
        for dev_id, pairs in wanted.items():
            svc, attr = pairs[0]
            res = await self._fetch_attribute(dev_id, svc, attr)
            if res:
                single_out[dev_id] = res
        return single_out

    async def _fetch_attribute(self, dev_id: str, svc: str, attr: str) -> dict[str, str] | None:
        code, raw = await self._request(
            "GET",
            f"/unit-entity-management/api/v2/sp/{SP_ID}/devices/{dev_id}/deviceshadow?serviceName={svc}&attributeName={attr}",
        )
        if code not in range(200, 300) or not isinstance(raw, dict):
            return None
        key = f"{svc}.{attr}".lower()
        parsed = parse_shadow(raw)
        if key in parsed:
            return parsed
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        val = data.get("attributeValue") or data.get("value") or data.get(attr) or (raw.get("data") if isinstance(raw.get("data"), str) else None)
        if val is not None:
            return {key: str(val).strip().strip('"')}
        return None

    async def _async_update_data(self) -> dict[str, DeviceRecord]:
        units_path = f"/unit-entity-management/api/v1/sp/{SP_ID}/units"
        code, u_json = await self._request("GET", units_path, quiet_404=True)
        if code == 404:
            # Repair user_uuid / subscriber_key & force-refresh once; if still 404, try silent email login.
            repaired_uid = _parse_jwt_sub(self._access_token) or _parse_jwt_sub(self._refresh_token)
            if repaired_uid and repaired_uid != self._user_uuid:
                self._user_uuid = repaired_uid
                self.update_entry_data({"user_uuid": repaired_uid})
            self._subscriber_key = self._access_token
            if await self._ensure_token(force=True, refused_token=self._access_token):
                code, u_json = await self._request("GET", units_path, quiet_404=True)
            if code == 404 and await self._silent_login():
                code, u_json = await self._request("GET", units_path, quiet_404=True)
        if code == 401 and not self._sign_in_needed:
            raise UpdateFailed("Qubo session could not be renewed yet; trying again")
        if code == 401:
            raise ConfigEntryAuthFailed("Qubo session expired (HTTP 401). Please re-authenticate.")
        if code == 404 and isinstance(u_json, dict):
            err_code = _extract_error_code(u_json).upper()
            msg = _extract_error_message(u_json, str(u_json.get("_raw") or ""))
            # If the account was logged in via an unfinalized OTP token (no refresh_token & ERR_UNKNOWN_001), prompt re-auth.
            if not self._refresh_token and err_code == "ERR_UNKNOWN_001":
                raise ConfigEntryAuthFailed(
                    "Qubo OTP session needs to be re-linked with Email & Password (or fresh OTP)."
                )
            msg_l = msg.lower()
            if ("unit" in msg_l and "not found" in msg_l) or ("no unit" in msg_l) or err_code in ("ERR_UNIT_001", "ERR_NO_UNITS"):
                _LOGGER.info("Qubo account reports no units yet (%s); returning empty list", err_code or msg)
                return {}
        if code not in range(200, 300) or not isinstance(u_json, dict):
            detail = _extract_error_message(u_json, str(u_json.get("_raw") or "")) if isinstance(u_json, dict) else ""
            suffix = f": {detail}" if detail else ""
            raise UpdateFailed(f"Failed to load Qubo units (HTTP {code}){suffix}")

        units_raw = [u for u in _extract_array(u_json, "units", "data") if isinstance(u, dict)]
        found: list[dict[str, Any]] = []
        seen_devs: set[str] = set()

        def _ingest_device_list(items: list[Any], unit_uuid: str, default_entity: str = "") -> None:
            for obj in items:
                if not isinstance(obj, dict):
                    continue
                dev_uuid = str(
                    obj.get("deviceUUID") or obj.get("deviceUuid") or obj.get("dUUID") or obj.get("uuid") or obj.get("id") or ""
                )
                if not dev_uuid or dev_uuid in seen_devs:
                    continue
                ident = identify_qubo_device(obj)
                if ident is None:
                    continue
                seen_devs.add(dev_uuid)
                model, product, kind = ident
                online_flag = obj.get("isOnline") if isinstance(obj.get("isOnline"), bool) else (
                    obj.get("online") if isinstance(obj.get("online"), bool) else (str(obj.get("status") or "").lower() not in ("offline", "disconnected", "false", "0"))
                )
                found.append({
                    "device_uuid": dev_uuid,
                    "unit_uuid": unit_uuid,
                    "entity_uuid": str(
                        obj.get("entityUUID") or obj.get("entityUuid") or obj.get("eUUID") or obj.get("entityId") or default_entity or dev_uuid
                    ),
                    "name": next((str(obj[k]) for k in NAME_FIELDS if obj.get(k)), "Qubo Device"),
                    "model": model,
                    "product": product,
                    "kind": kind,
                    "online": online_flag,
                    "attrs": parse_shadow(obj),
                })

        unit_404_count = 0
        for u in units_raw:
            unit_uuid = str(u.get("unitUUID") or u.get("unitUuid") or u.get("uuid") or u.get("id") or "")
            if not unit_uuid:
                continue
            # 1. Devices embedded directly inside /units response
            _ingest_device_list(_extract_array(u, "devices"), unit_uuid)
            # 2. Primary /units/{unit_uuid}/devices endpoint
            dc, d_json = await self._request(
                "GET",
                f"/unit-entity-management/api/v1/sp/{SP_ID}/units/{unit_uuid}/devices",
                quiet_404=True,
            )
            if dc in range(200, 300) and isinstance(d_json, dict):
                _ingest_device_list(_extract_array(d_json, "devices", "data"), unit_uuid)
                continue
            if dc == 404:
                unit_404_count += 1
                # Fallback: check entities inside this unit via /entities/{entity_uuid}/devices/self
                for ent in _extract_array(u, "entities"):
                    if not isinstance(ent, dict):
                        continue
                    ent_uuid = str(ent.get("entityUUID") or ent.get("uuid") or ent.get("id") or "")
                    _ingest_device_list(_extract_array(ent, "devices"), unit_uuid, ent_uuid)
                    if ent_uuid:
                        ec, e_json = await self._request(
                            "GET",
                            f"/unit-entity-management/api/v1/sp/{SP_ID}/units/{unit_uuid}/entities/{ent_uuid}/devices/self",
                            quiet_404=True,
                        )
                        if ec in range(200, 300) and isinstance(e_json, dict):
                            _ingest_device_list(_extract_array(e_json, "devices", "data"), unit_uuid, ent_uuid)

        # If every unit returned 404 on /devices and 0 devices were found, try one forced token refresh before next poll
        if units_raw and not found and unit_404_count == len(units_raw):
            if await self._ensure_token(force=True, refused_token=self._access_token):
                for u in units_raw:
                    unit_uuid = str(u.get("unitUUID") or u.get("unitUuid") or u.get("uuid") or u.get("id") or "")
                    if not unit_uuid:
                        continue
                    dc, d_json = await self._request(
                        "GET",
                        f"/unit-entity-management/api/v1/sp/{SP_ID}/units/{unit_uuid}/devices",
                        quiet_404=True,
                    )
                    if dc in range(200, 300) and isinstance(d_json, dict):
                        _ingest_device_list(_extract_array(d_json, "devices", "data"), unit_uuid)

        shadows = await self._fetch_shadows(found)
        now = time.monotonic()
        records: dict[str, DeviceRecord] = {}
        self._records.clear()
        for rec in found:
            dev_id = rec["device_uuid"]
            merged = dict(rec["attrs"])
            merged.update(shadows.get(dev_id, {}))
            for lk, (val, ts) in list(self._sent.items()):
                if lk.startswith(f"{dev_id}:"):
                    attr = lk.split(":", 1)[1]
                    if attr not in merged or now - ts < WRITE_GRACE_SEC:
                        merged[attr] = val
                    else:
                        self._sent.pop(lk, None)
            rec["attrs"] = merged
            self._records[dev_id] = rec
            records[dev_id] = self._build_device(rec)
        return records

    def _build_device(self, rec: dict[str, Any]) -> DeviceRecord:
        dev_id = rec["device_uuid"]
        kind = rec["kind"]
        attrs = rec["attrs"]
        product = rec["product"]
        pwr_svc = power_service(product, attrs).lower()
        pwr_on = as_switch(attrs.get(f"{pwr_svc}.power")) is True
        c: dict[str, ControlSpec] = {}

        if kind == "camera":
            c["camera"] = ControlSpec(
                key="camera",
                name="Camera Feed",
                platform="camera",
                value="online" if rec["online"] else "offline",
                meta={
                    "always_available": True,
                    "supports_stream": True,
                    "rtsp_transport": "tcp",
                },
            )
            cam_on = as_switch(attrs.get("camerafunction.state"))
            c["qubo_privacy"] = ControlSpec(key="qubo_privacy", name="Privacy Mode", platform="switch", value=(False if cam_on is None else not cam_on), icon="mdi:eye-off")
            # Always expose Siren / Intruder Alarm, Motion Tracking & matching Night Vision
            # (shadow polls often omit these attributes until toggled).
            c["qubo_intruder_alarm"] = ControlSpec(
                key="qubo_intruder_alarm",
                name="Siren / Intruder Alarm",
                platform="switch",
                value=bool(as_switch(attrs.get("intruderalarmcontrol.intruderalarm"))),
                icon="mdi:alarm-light-outline",
            )
            c["qubo_motion_tracking"] = ControlSpec(
                key="qubo_motion_tracking",
                name="Motion Tracking",
                platform="switch",
                value=bool(as_switch(attrs.get("motiontracking.enabled"))),
                icon="mdi:motion-sensor",
            )
            if product == "bulletOutdoorCamera":
                c["qubo_night_vision_bullet"] = ControlSpec(
                    key="qubo_night_vision_bullet",
                    name="Night Vision",
                    platform="switch",
                    value=bool(as_switch(attrs.get("nightmodecontrol.bulletcamnightmode"))),
                    icon="mdi:weather-night",
                )
            else:
                c["qubo_night_vision"] = ControlSpec(
                    key="qubo_night_vision",
                    name="Night Vision",
                    platform="switch",
                    value=bool(as_switch(attrs.get("nightmodecontrol.mpc_nightmode"))),
                    icon="mdi:weather-night",
                )
            if "ptz" in product.lower() or "cam360" in product.lower() or "campan" in product.lower() or rec["model"].upper().startswith("HCP"):
                for d_k, lbl, icon in (("ptz_up", "PTZ Up", "mdi:arrow-up"), ("ptz_down", "PTZ Down", "mdi:arrow-down"), ("ptz_left", "PTZ Left", "mdi:arrow-left"), ("ptz_right", "PTZ Right", "mdi:arrow-right")):
                    c[d_k] = ControlSpec(key=d_k, name=lbl, platform="button", icon=icon)
        elif kind == "bulb":
            rgb = parse_qubo_bulb_color(attrs.get("colorrgbcontrol.color"))
            cw = parse_qubo_bulb_color(attrs.get("colorwarmthcontrol.color"))
            in_rgb = str(attrs.get("colormodecontrol.mode", "")).lower() == "rgb"
            br_pct = (rgb if in_rgb else cw).get("brightness_pct", 100)
            c["bulb"] = ControlSpec(
                key="bulb",
                name="Light",
                platform="light",
                value=pwr_on,
                meta={
                    "supports_rgb": True,
                    "supports_color_temp": True,
                    "supports_brightness": True,
                    "color_mode": "rgb" if in_rgb else "color_temp",
                    "brightness": round(br_pct * 2.55),
                    "rgb_color": rgb.get("rgb_color", (255, 255, 255)),
                },
            )
        elif kind == "purifier":
            spd = max(1, min(3, int(float(attrs.get("fanspeedcontrol.speed", "1") or 1))))
            c["fan"] = ControlSpec(
                key="fan", name="Purifier", platform="fan", value=pwr_on, options=list(PURIFIER_MODES.keys()),
                meta={"supports_speed": True, "speed_count": 3, "percentage": round(spd * 100 / 3) if pwr_on else 0,
                      "preset_mode": next((k for k, v in PURIFIER_MODES.items() if v == str(attrs.get("fancontrolmode.state", "")).lower()), "Auto")},
            )
            if "aqistatus.pm25" in attrs:
                c["qubo_pm25"] = ControlSpec(key="qubo_pm25", name="PM2.5", platform="sensor", value=float(attrs["aqistatus.pm25"]), unit="µg/m³", device_class="pm25")
            if "childlockcontrol.state" in attrs:
                c["qubo_child_lock"] = ControlSpec(key="qubo_child_lock", name="Child Lock", platform="switch", value=bool(as_switch(attrs["childlockcontrol.state"])))
        elif kind == "heater":
            c["qubo_power"] = ControlSpec(key="qubo_power", name="Power", platform="switch", value=pwr_on, icon="mdi:radiator")
            if "swingcontrol.state" in attrs:
                c["qubo_swing"] = ControlSpec(key="qubo_swing", name="Swing", platform="switch", value=bool(as_switch(attrs["swingcontrol.state"])))
            if "childlockcontrol.state" in attrs:
                c["qubo_child_lock"] = ControlSpec(key="qubo_child_lock", name="Child Lock", platform="switch", value=bool(as_switch(attrs["childlockcontrol.state"])))
            if "temperaturesettings.currentroomtemperature" in attrs:
                c["qubo_room_temp"] = ControlSpec(key="qubo_room_temp", name="Room Temp", platform="sensor", value=float(attrs["temperaturesettings.currentroomtemperature"]), unit="°C", device_class="temperature")
        elif kind == "lock":
            c["qubo_lock"] = ControlSpec(key="qubo_lock", name="Lock", platform="lock", value="lock" in str(attrs.get("lockcontrol.lockstate", "")).lower() and "unlock" not in str(attrs.get("lockcontrol.lockstate", "")).lower(), read_only=True)
        elif kind == "sensor":
            val = next((v for k, v in attrs.items() if k.endswith((".state", ".status"))), "Linked")
            c["qubo_status"] = ControlSpec(key="qubo_status", name="Status", platform="sensor", value=val)
        else:
            c["qubo_power"] = ControlSpec(key="qubo_power", name="Power", platform="switch", value=pwr_on, icon="mdi:power-socket-in")
            if "powermeasurement.consumption" in attrs:
                try:
                    c["qubo_energy"] = ControlSpec(key="qubo_energy", name="Consumed", platform="sensor", value=round(float(attrs["powermeasurement.consumption"]), 0), unit="Wh", device_class="energy")
                except ValueError:
                    pass

        return DeviceRecord(device_id=dev_id, name=rec["name"], manufacturer="Qubo", model=rec["model"] or product, online=rec["online"], controls=c)

    async def _write_attr(self, rec: dict[str, Any], svc: str, attr: str, value: str, instance_id: int = 0) -> bool:
        path = f"/unit-entity-management/api/v1/sp/{SP_ID}/units/{rec['unit_uuid']}/entities/{rec['entity_uuid']}/devices/{rec['device_uuid']}/shadow/attribute"
        code, _ = await self._request("PUT", path, {"instanceId": instance_id, "serviceName": svc, "attributeName": attr, "attributeValue": value})
        if code in range(200, 300):
            lk = f"{rec['device_uuid']}:{svc}.{attr}".lower()
            self._sent[lk] = (value, time.monotonic())
            rec["attrs"][f"{svc}.{attr}".lower()] = value
            return True
        return False

    async def async_send_command(self, device_id: str, key: str, value: Any) -> bool:
        rec = self._records.get(device_id)
        if not rec:
            return False
        attrs = rec["attrs"]
        pwr_svc = power_service(rec["product"], attrs)

        if key == "qubo_power":
            return await self._write_attr(rec, pwr_svc, "power", "on" if value else "off")
        if key == "qubo_child_lock":
            return await self._write_attr(rec, "childLockControl", "state", switch_word(attrs.get("childlockcontrol.state"), bool(value)))
        if key == "qubo_swing":
            return await self._write_attr(rec, "swingControl", "state", switch_word(attrs.get("swingcontrol.state"), bool(value)))
        if key == "qubo_privacy":
            return await self._write_attr(rec, "cameraFunction", "state", "disable" if value else "enable")
        if key == "qubo_night_vision":
            return await self._write_attr(rec, "nightModeControl", "mpc_nightMode", switch_word(attrs.get("nightmodecontrol.mpc_nightmode"), bool(value)))
        if key == "qubo_night_vision_bullet":
            return await self._write_attr(rec, "nightModeControl", "bulletCamNightMode", switch_word(attrs.get("nightmodecontrol.bulletcamnightmode"), bool(value)))
        if key == "qubo_motion_tracking":
            return await self._write_attr(rec, "motionTracking", "enabled", switch_word(attrs.get("motiontracking.enabled"), bool(value)))
        if key == "qubo_intruder_alarm":
            return await self._write_attr(rec, "intruderAlarmControl", "intruderAlarm", switch_word(attrs.get("intruderalarmcontrol.intruderalarm"), bool(value)))
        if key == "fan" and isinstance(value, dict):
            ok = True
            if "on" in value:
                ok = await self._write_attr(rec, pwr_svc, "power", "on" if value["on"] else "off")
            if "percentage" in value and int(value["percentage"]) > 0:
                sp = max(1, min(3, round(int(value["percentage"]) * 3 / 100)))
                ok = await self._write_attr(rec, "fanSpeedControl", "speed", str(sp)) and ok
            if "preset_mode" in value and value["preset_mode"] in PURIFIER_MODES:
                ok = await self._write_attr(rec, "fanControlMode", "state", PURIFIER_MODES[value["preset_mode"]]) and ok
            return ok
        if key == "bulb" and isinstance(value, dict):
            ok = await self._write_attr(rec, pwr_svc, "power", "on" if value.get("on", True) else "off")
            if "rgb_color" in value or "brightness" in value:
                in_rgb = "rgb_color" in value or str(attrs.get("colormodecontrol.mode", "")).lower() == "rgb"
                br = max(1, min(100, round(int(value.get("brightness", 255)) / 2.55)))
                if in_rgb:
                    rgb = value.get("rgb_color") or parse_qubo_bulb_color(attrs.get("colorrgbcontrol.color")).get("rgb_color", (255, 255, 255))
                    wire = format_qubo_bulb_color(rgb=rgb, cool=0, warm=0, brightness=br)
                    ok = await self._write_attr(rec, "colorRGBControl", "color", wire) and ok
                else:
                    wire = format_qubo_bulb_color(rgb=(255, 255, 255), cool=128, warm=127, brightness=br)
                    ok = await self._write_attr(rec, "colorWarmthControl", "color", wire) and ok
            return ok
        if key.startswith("ptz_"):
            payload = pan_tilt_payload(rec["unit_uuid"], rec["device_uuid"], key.removeprefix("ptz_"))
            if not payload:
                return False
            path = f"/unit-entity-management/api/v1/sp/{SP_ID}/units/{rec['unit_uuid']}/entities/{rec['entity_uuid']}/devices/{rec['device_uuid']}/command"
            code, _ = await self._request("PUT", path, payload)
            return code in range(200, 300)
        return False

    async def _stop_live_stream(self, rec: dict[str, Any], session: dict[str, str]) -> None:
        """Stop an active Qubo Wowza stream session (matches MSSmartHome QuboCloudClient.stopLiveStream)."""
        app_session_id = session.get("app_session_id", "")
        if not app_session_id:
            return
        user_app_id = f"{self._device_id}_{rec['device_uuid']}"
        path = (
            f"/stream-manager/api/v2/sp/{SP_ID}/stream/unit/{rec['unit_uuid']}"
            f"/device/{rec['device_uuid']}?appSessionId={app_session_id}&type=low&userAppID={user_app_id}"
        )
        try:
            code, _ = await self._request("DELETE", path)
            _LOGGER.debug("Qubo stopLiveStream %s -> HTTP %s", rec["device_uuid"], code)
        except Exception as err:  # pragma: no cover - best effort cleanup
            _LOGGER.debug("Qubo stopLiveStream error for %s: %s", rec["device_uuid"], err)

    async def async_get_stream_url(self, device_id: str) -> str | None:
        rec = self._records.get(device_id)
        if not rec:
            _LOGGER.warning("Qubo camera %s not ready yet for live stream", device_id)
            return None

        # Always release any previous Wowza session first so the camera doesn't stall/refuse.
        prev = self._active_streams.pop(device_id, None)
        if prev:
            await self._stop_live_stream(rec, prev)

        body = {"userAppID": f"{self._device_id}_{rec['device_uuid']}"}
        dtype = stream_device_type(rec["product"])
        type_candidates = [dtype, "CAMERA"] if dtype != "CAMERA" else ["CAMERA"]
        for quality in ("high", "low"):
            for candidate in type_candidates:
                path = (
                    f"/stream-manager/api/v1/sp/{SP_ID}/stream/unit/{rec['unit_uuid']}"
                    f"/device/{rec['device_uuid']}?timestamp=NOW&type={quality}"
                    f"&streamSourceCamera=primary&deviceType={candidate}"
                )
                code, raw = await self._request("POST", path, body)
                if code in range(200, 300) and isinstance(raw, dict):
                    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
                    url = str(data.get("streamURL") or data.get("streamUrl") or data.get("url") or "").strip()
                    if url:
                        scheme = url.split("://", 1)[0] if "://" in url else "unknown"
                        app_sid = str(data.get("appSessionId") or data.get("appSessionID") or "")
                        inst_id = str(data.get("instanceId") or data.get("instanceID") or "")
                        self._active_streams[device_id] = {
                            "stream_url": url,
                            "app_session_id": app_sid,
                            "instance_id": inst_id,
                        }
                        # URL carries a short-lived secret token — log only the scheme & profile.
                        _LOGGER.info(
                            "Qubo stream ready for %s: scheme=%s quality=%s deviceType=%s",
                            device_id,
                            scheme,
                            quality,
                            candidate,
                        )
                        return url
                _LOGGER.debug(
                    "Qubo stream request failed for %s: HTTP=%s quality=%s deviceType=%s",
                    device_id,
                    code,
                    quality,
                    candidate,
                )
        _LOGGER.warning("Qubo did not return a live stream URL for %s", device_id)
        return None

    async def async_release_stream(self, device_id: str, failed: bool = False) -> None:
        """Give the camera's live place back as soon as nobody watches."""
        session = self._active_streams.pop(device_id, None)
        rec = self._records.get(device_id)
        if session and rec:
            await self._stop_live_stream(rec, session)

    async def async_shutdown(self) -> None:
        items = list(self._active_streams.items())
        self._active_streams.clear()
        for dev_id, sess in items:
            rec = self._records.get(dev_id)
            if rec:
                await self._stop_live_stream(rec, sess)
