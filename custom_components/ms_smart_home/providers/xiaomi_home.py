"""Xiaomi Home (Mi Home / MIoT-Spec-V2) provider for MS Smart Home Integration.

Authored from scratch using Xiaomi Cloud's signed REST/MIoT-Spec-V2 API so any Xiaomi
device (lights, fans, switches, plugs, ACs, air purifiers, vacuums, sensors, and cameras)
is discovered automatically with zero hardcoded model tables.

Supports:
1. Xiaomi Account (Email / Phone / Mi ID + Password) login with clear 2FA/CAPTCHA reporting
2. Direct Token JSON login (`userId`, `serviceToken`, `ssecurity`, `region`) for Passkey/2FA accounts
3. Optional local RTSP / go2rtc bridge URL per camera for live Xiaomi P2P video streaming
"""

from __future__ import annotations

import base64
from datetime import timedelta
import gzip
import hashlib
import json
import logging
import os
import random
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import PROVIDER_XIAOMI
from ..models import ControlSpec, DeviceRecord, ProviderCoordinator

_LOGGER = logging.getLogger(__name__)

XIAOMI_REGIONS: dict[str, str] = {
    "in": "India (in)",
    "sg": "Singapore (sg)",
    "cn": "China Mainland (cn)",
    "de": "Europe (de)",
    "us": "United States (us)",
    "ru": "Russia (ru)",
}

_REGION_HOSTS: dict[str, str] = {
    "cn": "https://api.io.mi.com/app",
    "in": "https://in.api.io.mi.com/app",
    "i2": "https://i2.api.io.mi.com/app",
    "sg": "https://sg.api.io.mi.com/app",
    "de": "https://de.api.io.mi.com/app",
    "us": "https://us.api.io.mi.com/app",
    "ru": "https://ru.api.io.mi.com/app",
    "tw": "https://tw.api.io.mi.com/app",
}

# Verified Xiaomi Home Assistant OAuth v2 hosts (note: India uses "i2", NOT "in" — in.ha.api.io.mi.com does not exist in DNS!)
_HA_OAUTH_HOSTS: dict[str, str] = {
    "in": "https://i2.ha.api.io.mi.com/app/v2",
    "i2": "https://i2.ha.api.io.mi.com/app/v2",
    "sg": "https://sg.ha.api.io.mi.com/app/v2",
    "de": "https://de.ha.api.io.mi.com/app/v2",
    "us": "https://us.ha.api.io.mi.com/app/v2",
    "ru": "https://ru.ha.api.io.mi.com/app/v2",
    "cn": "https://ha.api.io.mi.com/app/v2",
}


def _extract_service_token(resp: Any) -> str:
    """Extract ``serviceToken`` cookie from response or any intermediate redirect hop."""
    if "serviceToken" in resp.cookies:
        return str(resp.cookies["serviceToken"].value)
    for hop in (*resp.history, resp):
        if "serviceToken" in hop.cookies:
            return str(hop.cookies["serviceToken"].value)
        for sc in hop.headers.getall("Set-Cookie", []):
            m = re.search(r"serviceToken=([^;]+)", sc)
            if m:
                return m.group(1)
    return ""

_MIOT_SPEC_BASE = "https://miot-spec.org/miot-spec-v2"
_USER_AGENT = (
    "Android-7.1.1-1.0.0-ONEPLUS A3010-136-123456789012345 "
    "APP/xiaomi.smarthome APPV/62830"
)
_POLL_INTERVAL = timedelta(seconds=45)


class XiaomiAuthError(Exception):
    """Raised when Xiaomi account sign-in or token verification fails."""


def _rc4_crypt(key: bytes, data: bytes) -> bytes:
    """Pure-Python RC4 stream cipher (matches Xiaomi Cloud API signature encryption)."""
    s = list(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % klen]) & 0xFF
        s[i], s[j] = s[j], s[i]
    # Xiaomi MIoT skips first 1024 keystream bytes (RC4-drop1024)
    i = j = 0
    for _ in range(1024):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    for idx, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[idx] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def _generate_nonce(millis: int) -> str:
    salt = bytearray(os.urandom(8))
    salt.extend(int(millis / 60000).to_bytes(4, "big"))
    return base64.b64encode(bytes(salt)).decode("ascii")


def _signed_nonce(ssecurity: str, nonce: str) -> str:
    raw = base64.b64decode(ssecurity) + base64.b64decode(nonce)
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def _generate_enc_signature(url_path: str, method: str, signed_nonce: str, params: dict[str, str]) -> str:
    parts = [method.upper(), url_path]
    for k in sorted(params.keys()):
        parts.append(f"{k}={params[k]}")
    parts.append(signed_nonce)
    return base64.b64encode(hashlib.sha1("&".join(parts).encode("utf-8")).digest()).decode("ascii")


def _build_signed_params(url_path: str, ssecurity: str, data_obj: dict[str, Any]) -> tuple[dict[str, str], str]:
    """Build RC4-encrypted Xiaomi Cloud request form parameters and return ``(params, signed_nonce)``."""
    data_str = json.dumps(data_obj, separators=(",", ":"))
    nonce = _generate_nonce(int(time.time() * 1000))
    sn = _signed_nonce(ssecurity, nonce)
    sn_bytes = base64.b64decode(sn)

    params: dict[str, str] = {"data": data_str}
    rc4_sig = _generate_enc_signature(url_path, "POST", sn, params)
    params["rc4_hash__"] = rc4_sig
    encrypted: dict[str, str] = {}
    for k, v in params.items():
        encrypted[k] = base64.b64encode(_rc4_crypt(sn_bytes, v.encode("utf-8"))).decode("ascii")
    encrypted["signature"] = _generate_enc_signature(url_path, "POST", sn, encrypted)
    encrypted["_nonce"] = nonce
    encrypted["ssecurity"] = ssecurity
    return encrypted, sn


def _strip_xiaomi_prefix(text: str) -> str:
    return text[11:] if text.startswith("&&&START&&&") else text


def _translate_xiaomi_error_en(raw: str, code: int | None = None) -> str:
    """Ensure Xiaomi login errors are always returned in clear English (never Chinese)."""
    s = (raw or "").strip()
    if code == 70016 or any(k in s for k in ("用户名或密码", "密码错误", "帐号或密码")):
        return "Incorrect Xiaomi User ID/Email or Password."
    if code == 87001 or "验证码" in s:
        return "Xiaomi requires a CAPTCHA verification code. Please use QR Code sign-in instead."
    if any(k in s for k in ("二次验证", "安全验证", "身份验证")):
        return "Xiaomi requires 2FA verification. Please use QR Code sign-in instead."
    if any(k in s for k in ("过期", "失效")):
        return "The Xiaomi login session or QR code expired. Please generate a new QR code and try again."
    if code == 70002 or any(k in s for k in ("频繁", "上限")):
        return "Too many login attempts. Wait a few minutes or use QR Code sign-in."
    if any(k in s for k in ("不存在", "未注册")):
        return "Xiaomi account not found. Check your User ID, email, or phone number."
    has_cjk = any("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef" for ch in s)
    if has_cjk or not s:
        return (
            f"Xiaomi sign-in failed (code {code}). Please check your credentials or use QR Code sign-in."
            if code
            else "Xiaomi sign-in failed. Please check your credentials or use QR Code sign-in."
        )
    return s


async def async_xiaomi_create_qr(hass: HomeAssistant, region: str = "in") -> dict[str, Any]:
    """Generate a Xiaomi Account QR Code challenge (scan with Xiaomi Home / Mi Home app)."""
    dev_id = _device_id_token()
    session = async_get_clientsession(hass)
    url = (
        "https://account.xiaomi.com/longPolling/loginUrl"
        "?_qrsize=480&qs=%3Fsid%3Dxiaomiio%26_json%3Dtrue%26_locale%3Den_US"
        "&callback=https%3A%2F%2Fsts.api.io.mi.com%2Fsts"
        "&_hasLogo=false&sid=xiaomiio"
        "&serviceParam=%7B%22checkSafePhone%22%3Afalse%2C%22checkSafeAddress%22%3Afalse%2C%22lsrp_score%22%3A0.0%7D"
        "&_locale=en_US&showActiveX=false&theme=&needTheme=false&bizDeviceType="
    )
    async with session.get(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        cookies={"sdkVersion": "accountsdk-18.8.15", "deviceId": dev_id},
        timeout=ClientTimeout(total=20),
    ) as resp:
        obj = json.loads(_strip_xiaomi_prefix(await resp.text()))
    login_url = str(obj.get("loginUrl") or "")
    lp_url = str(obj.get("lp") or "")
    if not login_url or not lp_url:
        raise XiaomiAuthError(_translate_xiaomi_error_en(str(obj.get("desc") or ""), obj.get("code")))
    return {
        "login_url": login_url,
        "lp_url": lp_url,
        "device_id": dev_id,
        "region": region if region in _REGION_HOSTS else "in",
    }


async def async_xiaomi_poll_qr(hass: HomeAssistant, challenge: dict[str, Any]) -> dict[str, str] | None:
    """Poll Xiaomi QR login once; returns auth dict once approved, or None if still pending."""
    lp_url = str(challenge.get("lp_url") or "")
    if not lp_url:
        raise XiaomiAuthError("QR session missing; generate a new QR code.")
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            lp_url,
            headers={"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=ClientTimeout(total=12),
        ) as resp:
            if resp.status != 200:
                return None
            obj = json.loads(_strip_xiaomi_prefix(await resp.text()))
    except TimeoutError:
        return None
    ssecurity = str(obj.get("ssecurity") or "")
    user_id = str(obj.get("userId") or "")
    location = str(obj.get("location") or "")
    if not ssecurity or not location:
        code = obj.get("code")
        if code in (70016, 0, None):
            return None
        msg = _translate_xiaomi_error_en(str(obj.get("desc") or ""), code)
        if "expired" in msg.lower():
            raise XiaomiAuthError(msg)
        return None
    service_token = ""
    async with session.get(
        location,
        headers={"User-Agent": _USER_AGENT},
        timeout=ClientTimeout(total=20),
        allow_redirects=True,
    ) as resp2:
        service_token = _extract_service_token(resp2)
    if not service_token:
        raise XiaomiAuthError("Xiaomi did not return a session token after QR approval.")
    return {
        "username": user_id,
        "user_id": user_id,
        "ssecurity": ssecurity,
        "service_token": service_token,
        "region": str(challenge.get("region") or "in"),
        "device_id": str(challenge.get("device_id") or _device_id_token()),
    }


def _device_id_token() -> str:
    return "".join(random.choices("ABCDEF0123456789", k=16))


def _urn_short(urn: str) -> str:
    """Extract concise type name from a MIoT URN, e.g. ``urn:miot-spec-v2:property:on:...`` -> ``on``."""
    parts = str(urn or "").split(":")
    return parts[3].lower() if len(parts) >= 4 else str(urn or "").lower()


def _is_camera_model(model: str, spec_type: str = "") -> bool:
    hay = f"{model} {spec_type}".lower()
    return any(k in hay for k in ("camera", "ipc", "cam", "chuangmi.camera", "isa.camera", "mjsxj", "mwc"))


def parse_xiaomi_token_input(raw: str, default_region: str = "in") -> dict[str, str]:
    """Parse pasted Xiaomi auth JSON (`userId`, `serviceToken`, `ssecurity`, `region`)."""
    text = (raw or "").strip()
    if not text:
        raise XiaomiAuthError("Paste your Xiaomi token JSON containing userId, serviceToken, and ssecurity.")
    try:
        obj = json.loads(text)
    except ValueError as err:
        raise XiaomiAuthError(f"Invalid JSON format: {err}") from err
    if not isinstance(obj, dict):
        raise XiaomiAuthError("Token data must be a JSON object.")
    user_id = str(obj.get("userId") or obj.get("user_id") or obj.get("uid") or "").strip()
    service_token = str(obj.get("serviceToken") or obj.get("service_token") or "").strip()
    ssecurity = str(obj.get("ssecurity") or "").strip()
    region = str(obj.get("region") or obj.get("country") or default_region or "in").strip().lower()
    if region not in _REGION_HOSTS:
        region = default_region if default_region in _REGION_HOSTS else "in"
    if not user_id or not service_token or not ssecurity:
        raise XiaomiAuthError("JSON must include userId, serviceToken, and ssecurity.")
    return {
        "user_id": user_id,
        "service_token": service_token,
        "ssecurity": ssecurity,
        "region": region,
        "username": str(obj.get("username") or user_id),
        "device_id": str(obj.get("deviceId") or obj.get("device_id") or _device_id_token()),
    }


async def async_xiaomi_login(
    hass: HomeAssistant,
    username: str,
    password: str,
    region: str = "in",
) -> dict[str, str]:
    """Authenticate with Xiaomi Account (``serviceLogin`` -> ``serviceLoginAuth2`` -> ``serviceToken``)."""
    clean_user = (username or "").strip()
    clean_region = (region or "in").strip().lower()
    if clean_region not in _REGION_HOSTS:
        clean_region = "in"
    if not clean_user or not password:
        raise XiaomiAuthError("Enter your Xiaomi email/phone/ID and password.")

    device_id = _device_id_token()
    session = async_get_clientsession(hass)
    headers = {"User-Agent": _USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"}
    cookies = {
        "sdkVersion": "accountsdk-18.8.15",
        "deviceId": device_id,
    }

    try:
        # Step 1: Fetch _sign
        async with session.get(
            "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true",
            headers=headers,
            cookies=cookies,
            timeout=ClientTimeout(total=20),
        ) as resp:
            raw1 = _strip_xiaomi_prefix(await resp.text())
            data1 = json.loads(raw1)
            sign = str(data1.get("_sign") or "")
        if not sign:
            raise XiaomiAuthError("Xiaomi login did not return a session sign token. Try Token JSON sign-in.")

        # Step 2: Submit credentials
        pwd_md5 = hashlib.md5(password.encode("utf-8")).hexdigest().upper()
        form = {
            "sid": "xiaomiio",
            "hash": pwd_md5,
            "callback": "https://sts.api.io.mi.com/sts",
            "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
            "user": clean_user,
            "_sign": sign,
            "_json": "true",
        }
        async with session.post(
            "https://account.xiaomi.com/pass/serviceLoginAuth2",
            data=form,
            headers=headers,
            cookies={**cookies, "userId": clean_user},
            timeout=ClientTimeout(total=20),
        ) as resp:
            raw2 = _strip_xiaomi_prefix(await resp.text())
            data2 = json.loads(raw2)

        if data2.get("notificationUrl"):
            raise XiaomiAuthError(
                "Xiaomi requested 2FA / Email verification on this account. "
                "Sign in on the Xiaomi site/app once or use the Token JSON sign-in option."
            )
        if data2.get("captchaUrl"):
            raise XiaomiAuthError(
                "Xiaomi showed a CAPTCHA challenge. Wait a minute and retry, or use the Token JSON sign-in option."
            )
        ssecurity = str(data2.get("ssecurity") or "")
        user_id = str(data2.get("userId") or "")
        location = str(data2.get("location") or "")
        if not ssecurity or not location:
            desc = _translate_xiaomi_error_en(str(data2.get("desc") or data2.get("description") or ""), data2.get("code"))
            raise XiaomiAuthError(desc)

        # Step 3: Follow STS location to receive serviceToken cookie
        async with session.get(
            location,
            headers={"User-Agent": _USER_AGENT},
            timeout=ClientTimeout(total=20),
            allow_redirects=True,
        ) as resp3:
            service_token = _extract_service_token(resp3)
        if not service_token:
            raise XiaomiAuthError("Xiaomi did not return a serviceToken cookie.")

        return {
            "username": clean_user,
            "user_id": user_id,
            "ssecurity": ssecurity,
            "service_token": service_token,
            "region": clean_region,
            "device_id": device_id,
        }
    except XiaomiAuthError:
        raise
    except (ClientError, TimeoutError, ValueError) as err:
        raise XiaomiAuthError(f"Could not connect to Xiaomi Cloud: {err}") from err


async def async_xiaomi_api_call(
    hass: HomeAssistant,
    creds: dict[str, str],
    path: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Send either an OAuth Bearer call or an RC4-signed POST call to Xiaomi Cloud API."""
    region = str(creds.get("region") or "in").lower()
    base = _REGION_HOSTS.get(region, _REGION_HOSTS["in"])
    access_token = str(creds.get("access_token") or "")
    if access_token and not creds.get("ssecurity"):
        session = async_get_clientsession(hass)
        primary_base = _HA_OAUTH_HOSTS.get(region, _HA_OAUTH_HOSTS["in"])
        candidates = list(dict.fromkeys([primary_base, _HA_OAUTH_HOSTS["sg"], _HA_OAUTH_HOSTS["cn"]]))
        dev_id = str(creds.get("device_id") or "ha.0123456789abcdef0123456789abcdef")
        if not dev_id.startswith("ha."):
            dev_id = f"ha.{dev_id}"
        body_payload = dict(payload)
        # Official XiaoMi/ha_xiaomi_home includes datasource=1 ONLY on /miotspec/prop/get (never on prop/set)
        if path == "/miotspec/prop/get" and "datasource" not in body_payload:
            body_payload["datasource"] = 1
        last_obj: dict[str, Any] = {}
        last_err: Exception | None = None
        for ha_base in candidates:
            host_name = urlsplit(ha_base).netloc
            # CRITICAL: Xiaomi's official HA OAuth backend requires 'Authorization: Bearer<token>' (NO SPACE!)
            headers = {
                "Host": host_name,
                "X-Client-BizId": "haapi",
                "Content-Type": "application/json",
                "Authorization": f"Bearer{access_token}",
                "X-Client-AppId": "2882303761520251711",
                "User-Agent": f"ha_xiaomi_home/0.4.5 client/{dev_id}",
            }
            try:
                async with session.post(
                    f"{ha_base}{path}",
                    json=body_payload,
                    headers=headers,
                    timeout=ClientTimeout(total=25),
                ) as resp:
                    if resp.status == 401:
                        last_err = XiaomiAuthError("Xiaomi OAuth token expired; please re-authenticate.")
                        continue
                    text = await resp.text()
                    obj = json.loads(_strip_xiaomi_prefix(text)) if text else {}
                    if isinstance(obj, dict):
                        last_obj = obj
                        if obj.get("code") in (2, 3, 9, 401):
                            last_err = XiaomiAuthError(
                                f"Xiaomi OAuth token rejected (code {obj.get('code')}: {obj.get('message')})."
                            )
                            continue
                        if obj.get("code") == 0 or "result" in obj:
                            return obj
            except Exception as err:
                last_err = err
                _LOGGER.debug("Xiaomi OAuth call failed on %s%s: %s", ha_base, path, err)
        if last_obj:
            return last_obj
        if isinstance(last_err, XiaomiAuthError):
            raise last_err
        raise XiaomiAuthError(f"Could not reach Xiaomi OAuth API: {last_err}")

    url = f"{base}{path}"
    api_path = path if path.startswith("/app") else path
    ssecurity = str(creds["ssecurity"])
    user_id = str(creds["user_id"])
    service_token = str(creds["service_token"])
    device_id = str(creds.get("device_id") or "ABCDEF0123456789")

    params, signed_nonce = _build_signed_params(api_path, ssecurity, payload)
    headers = {
        "User-Agent": _USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept-Encoding": "identity",
        "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
        "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
    }
    cookies = {
        "userId": user_id,
        "serviceToken": service_token,
        "yetAnotherServiceToken": service_token,
        "locale": "en_IN" if region in ("in", "i2") else "en_US",
        "channel": "MI_APP_STORE",
        "deviceId": device_id,
    }
    session = async_get_clientsession(hass)
    async with session.post(
        url,
        data=params,
        headers=headers,
        cookies=cookies,
        timeout=ClientTimeout(total=20),
    ) as resp:
        if resp.status == 401:
            raise XiaomiAuthError("Xiaomi session expired; please re-authenticate.")
        text = (await resp.text()).strip()
        if not text:
            return {}
        try:
            raw_dec = _rc4_crypt(base64.b64decode(signed_nonce), base64.b64decode(text))
            if len(raw_dec) >= 2 and raw_dec[0] == 0x1F and raw_dec[1] == 0x8B:
                raw_dec = gzip.decompress(raw_dec)
            obj = json.loads(raw_dec.decode("utf-8"))
        except Exception:
            obj = json.loads(_strip_xiaomi_prefix(text))
        if isinstance(obj, dict) and obj.get("code") in (2, 3):
            raise XiaomiAuthError("Xiaomi session expired; please re-authenticate.")
        return obj if isinstance(obj, dict) else {}


class XiaomiHomeCoordinator(ProviderCoordinator):
    """Unified Xiaomi Home (MIoT-Spec-V2) coordinator with camera & RTSP/go2rtc support."""

    provider_id = PROVIDER_XIAOMI

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, entry, update_interval=_POLL_INTERVAL)
        self._creds: dict[str, str] = {
            "username": str(entry.data.get("username") or ""),
            "user_id": str(entry.data.get("user_id") or ""),
            "ssecurity": str(entry.data.get("ssecurity") or ""),
            "service_token": str(entry.data.get("service_token") or ""),
            "access_token": str(entry.data.get("access_token") or ""),
            "refresh_token": str(entry.data.get("refresh_token") or ""),
            "redirect_uri": str(entry.data.get("redirect_uri") or "http://homeassistant.local:8123"),
            "region": str(entry.data.get("region") or "in").lower(),
            "device_id": str(entry.data.get("device_id") or _device_id_token()),
        }
        self._password = str(entry.data.get("password") or "")
        self._go2rtc_base = str(entry.options.get("go2rtc_url") or entry.data.get("go2rtc_url") or "").strip().rstrip("/")
        self._camera_urls: dict[str, str] = dict(entry.options.get("camera_urls") or {})
        self._spec_cache: dict[str, list[dict[str, Any]]] = {}
        self._model_urn_map: dict[str, str] = {}
        self._did_region: dict[str, str] = {}
        self._devices_meta: dict[str, dict[str, Any]] = {}
        self._prop_map: dict[tuple[str, str], tuple[int, int, str]] = {}  # (did, control_key) -> (siid, piid, format)
        self._prop_values: dict[str, dict[str, Any]] = {}

    async def _relogin_if_needed(self) -> bool:
        # 1. OAuth refresh_token renewal
        if self._creds.get("refresh_token") and not self._creds.get("ssecurity"):
            try:
                from .xiaomi_oauth import async_refresh_oauth_token

                refreshed = await async_refresh_oauth_token(
                    self.hass,
                    refresh_token=self._creds["refresh_token"],
                    region=self._creds["region"],
                    redirect_uri=self._creds.get("redirect_uri") or "http://homeassistant.local:8123",
                    oauth_device_id=self._creds.get("device_id") or "",
                )
                if refreshed and refreshed.get("access_token"):
                    self._creds.update(refreshed)
                    self.update_entry_data(refreshed)
                    return True
            except Exception as err:
                _LOGGER.warning("Xiaomi OAuth token refresh failed: %s", err)
        # 2. Password re-login
        if not self._password or not self._creds.get("username"):
            return False
        try:
            fresh = await async_xiaomi_login(
                self.hass, self._creds["username"], self._password, self._creds["region"]
            )
            self._creds.update(fresh)
            self.update_entry_data(fresh)
            return True
        except Exception as err:
            _LOGGER.warning("Xiaomi auto re-login failed: %s", err)
            return False

    async def _call(self, path: str, payload: dict[str, Any], region_override: str | None = None) -> dict[str, Any]:
        creds = {**self._creds, "region": region_override} if region_override else self._creds
        try:
            return await async_xiaomi_api_call(self.hass, creds, path, payload)
        except XiaomiAuthError:
            if await self._relogin_if_needed():
                creds2 = {**self._creds, "region": region_override} if region_override else self._creds
                return await async_xiaomi_api_call(self.hass, creds2, path, payload)
            raise ConfigEntryAuthFailed("Xiaomi Home session expired; please re-authenticate.")

    async def _resolve_spec_type(self, model: str, raw_spec_type: str) -> str:
        if raw_spec_type:
            return raw_spec_type
        if not model:
            return ""
        if not self._model_urn_map:
            session = async_get_clientsession(self.hass)
            try:
                async with session.get(
                    f"{_MIOT_SPEC_BASE}/instances?status=all",
                    timeout=ClientTimeout(total=20),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        for item in data.get("instances") or []:
                            m = str(item.get("model") or "").strip()
                            t = str(item.get("type") or "").strip()
                            if m and t:
                                self._model_urn_map[m] = t
            except Exception as err:
                _LOGGER.debug("MIoT instances catalog lookup skipped: %s", err)
        return self._model_urn_map.get(model, "")

    async def _fetch_miot_controls(self, spec_type: str) -> list[dict[str, Any]]:
        """Fetch and simplify MIoT-Spec-V2 services/properties for a device model URN."""
        if not spec_type:
            return []
        if spec_type in self._spec_cache:
            return self._spec_cache[spec_type]
        session = async_get_clientsession(self.hass)
        controls: list[dict[str, Any]] = []
        try:
            async with session.get(
                f"{_MIOT_SPEC_BASE}/instance?type={spec_type}",
                timeout=ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    return []
                spec = await resp.json(content_type=None)
            for svc in spec.get("services") or []:
                siid = int(svc.get("iid") or 0)
                svc_name = _urn_short(svc.get("type") or "")
                if siid <= 0 or svc_name == "device-information":
                    continue
                for prop in svc.get("properties") or []:
                    piid = int(prop.get("iid") or 0)
                    p_name = _urn_short(prop.get("type") or "")
                    p_fmt = str(prop.get("format") or "").lower()
                    access = set(prop.get("access") or [])
                    if piid <= 0 or not ("read" in access or "write" in access):
                        continue
                    controls.append({
                        "siid": siid,
                        "piid": piid,
                        "svc": svc_name,
                        "prop": p_name,
                        "fmt": p_fmt,
                        "writable": "write" in access,
                        "desc": str(prop.get("description") or p_name.replace("-", " ").title()),
                        "unit": prop.get("unit") if prop.get("unit") not in (None, "none") else None,
                        "range": prop.get("value-range"),
                        "value_list": prop.get("value-list"),
                    })
        except Exception as err:
            _LOGGER.debug("MIoT spec fetch skipped for %s: %s", spec_type, err)
        self._spec_cache[spec_type] = controls
        return controls

    def _resolve_camera_stream_url(self, did: str, meta: dict[str, Any]) -> str | None:
        override = str(self._camera_urls.get(did) or "").strip()
        if override:
            return override
        if self._go2rtc_base:
            return f"{self._go2rtc_base}/xiaomi_{did}"
        local_ip = str(meta.get("localip") or "").strip()
        if local_ip and meta.get("rtsp_port"):
            return f"rtsp://{local_ip}:{meta['rtsp_port']}/live/ch00_0"
        return None

    async def async_get_stream_url(self, device_id: str) -> str | None:
        meta = self._devices_meta.get(device_id)
        if not meta:
            return None
        return self._resolve_camera_stream_url(device_id, meta)

    async def _fetch_oauth_device_list(self) -> list[dict[str, Any]]:
        """Fetch full Xiaomi device list via OAuth v2 ``homeroom/gethome`` + ``home/device_list_page``."""
        dids: list[str] = []
        try:
            home_res = await self._call(
                "/homeroom/gethome",
                {"limit": 150, "fetch_share": True, "fetch_share_dev": True, "plat_form": 0, "app_ver": 9},
            )
            h_result = home_res.get("result") or {}
            for key in ("homelist", "share_home_list"):
                for home in h_result.get(key) or []:
                    if not isinstance(home, dict):
                        continue
                    for d in home.get("dids") or []:
                        if d and str(d) not in dids:
                            dids.append(str(d))
                    for room in home.get("roomlist") or []:
                        if isinstance(room, dict):
                            for d in room.get("dids") or []:
                                if d and str(d) not in dids:
                                    dids.append(str(d))
        except Exception as err:
            _LOGGER.debug("Xiaomi homeroom/gethome lookup skipped: %s", err)

        collected: dict[str, dict[str, Any]] = {}
        batches: list[list[str]] = [dids[i : i + 150] for i in range(0, len(dids), 150)] if dids else []
        batches.append([])  # Always include dids=[] pass to catch shared / ungrouped devices
        for batch in batches:
            start_did: str | None = None
            for _page in range(10):
                req_body: dict[str, Any] = {
                    "limit": 200,
                    "get_split_device": True,
                    "get_third_device": True,
                    "dids": batch,
                }
                if start_did:
                    req_body["start_did"] = start_did
                res = await self._call("/home/device_list_page", req_body)
                r_obj = res.get("result") or {}
                for item in r_obj.get("list") or []:
                    if isinstance(item, dict) and item.get("did"):
                        collected[str(item["did"])] = item
                next_did = r_obj.get("next_start_did")
                if r_obj.get("has_more") and next_did:
                    start_did = str(next_did)
                else:
                    break
        return list(collected.values())

    async def _fetch_rc4_device_list(self) -> list[dict[str, Any]]:
        """Discover devices across Xiaomi regional clusters (e.g. India ``i2`` + ``in`` + ``sg``) and Mi Home v2 homes."""
        base_reg = (self._creds.get("region") or "in").lower()
        primary = ["i2", "in", "sg"] if base_reg in ("in", "i2") else list(dict.fromkeys([base_reg, "i2", "in", "sg"]))
        collected: dict[str, dict[str, Any]] = {}

        async def _scan_server(srv: str) -> None:
            try:
                res = await self._call(
                    "/home/device_list",
                    {
                        "getVirtualModel": True,
                        "getHuamiDevices": 1,
                        "get_split_device": True,
                        "support_smart_home": True,
                    },
                    region_override=srv,
                )
                for item in (res.get("result") or {}).get("list") or []:
                    if isinstance(item, dict) and item.get("did") and not str(item["did"]).startswith("blt."):
                        did = str(item["did"])
                        if did not in collected:
                            collected[did] = item
                            self._did_region[did] = srv
            except Exception as err:
                _LOGGER.debug("Xiaomi /home/device_list on %s skipped: %s", srv, err)

            try:
                h_res = await self._call(
                    "/v2/homeroom/gethome",
                    {"fg": True, "fetch_share": True, "fetch_share_dev": True, "limit": 300, "app_ver": 7},
                    region_override=srv,
                )
                h_obj = h_res.get("result") or {}
                for h_key in ("homelist", "share_home_list"):
                    for home in h_obj.get(h_key) or []:
                        if not isinstance(home, dict):
                            continue
                        hid = int(str(home.get("id") or "0") or 0)
                        uid = int(str(home.get("uid") or self._creds.get("user_id") or "0") or 0)
                        if hid <= 0:
                            continue
                        hd_res = await self._call(
                            "/v2/home/home_device_list",
                            {
                                "home_owner": uid,
                                "home_id": hid,
                                "limit": 200,
                                "get_split_device": True,
                                "support_smart_home": True,
                            },
                            region_override=srv,
                        )
                        for item in (hd_res.get("result") or {}).get("device_info") or []:
                            if isinstance(item, dict) and item.get("did") and not str(item["did"]).startswith("blt."):
                                did = str(item["did"])
                                if did not in collected:
                                    collected[did] = item
                                    self._did_region[did] = srv
            except Exception as err:
                _LOGGER.debug("Xiaomi /v2/homeroom/gethome on %s skipped: %s", srv, err)

        for srv in primary:
            await _scan_server(srv)
        if not collected:
            for srv in _REGION_HOSTS:
                if srv not in primary:
                    await _scan_server(srv)
                    if collected:
                        break
        return list(collected.values())

    async def _async_update_data(self) -> dict[str, DeviceRecord]:
        if self._creds.get("access_token") and not self._creds.get("ssecurity"):
            raw_list = await self._fetch_oauth_device_list()
        else:
            raw_list = await self._fetch_rc4_device_list()
        if not isinstance(raw_list, list):
            raise UpdateFailed("Invalid device list returned by Xiaomi Cloud")

        records: dict[str, DeviceRecord] = {}
        poll_params: list[dict[str, Any]] = []

        for dev in raw_list:
            if not isinstance(dev, dict):
                continue
            did = str(dev.get("did") or "").strip()
            if not did:
                continue
            name = str(dev.get("name") or did).strip()
            model = str(dev.get("model") or "xiaomi.device").strip()
            online = bool(dev.get("isOnline", True))
            spec_type = await self._resolve_spec_type(model, str(dev.get("spec_type") or ""))
            localip = str(dev.get("localip") or "")
            self._devices_meta[did] = {
                "did": did,
                "name": name,
                "model": model,
                "online": online,
                "localip": localip,
                "token": str(dev.get("token") or ""),
                "spec_type": spec_type,
                "rssi": dev.get("rssi"),
            }
            spec_props = await self._fetch_miot_controls(spec_type)
            controls: dict[str, ControlSpec] = {}
            is_cam = _is_camera_model(model, spec_type)

            # Build camera entity for every Xiaomi IP camera
            if is_cam:
                stream_url = self._resolve_camera_stream_url(did, self._devices_meta[did])
                controls["camera"] = ControlSpec(
                    key="camera",
                    name=name,
                    platform="camera",
                    icon="mdi:cctv",
                    attributes={
                        "local_ip": localip or None,
                        "model": model,
                        "has_stream": bool(stream_url),
                        "stream_hint": (
                            None
                            if stream_url
                            else "Set a go2rtc/RTSP URL in Configure for live Xiaomi P2P video."
                        ),
                    },
                    meta={"supports_stream": bool(stream_url), "rtsp_transport": "tcp"},
                )

            # Map MIoT properties cleanly (cap per device to keep HA tidy)
            for p in spec_props[:18]:
                siid, piid = p["siid"], p["piid"]
                ckey = f"s{siid}p{piid}"
                self._prop_map[(did, ckey)] = (siid, piid, p["fmt"])
                poll_params.append({"did": did, "siid": siid, "piid": piid})

                cur_val = self._prop_values.get(did, {}).get(ckey)
                pname = p["prop"]
                pfmt = p["fmt"]
                writable = p["writable"]

                if writable and pfmt == "bool":
                    controls[ckey] = ControlSpec(
                        key=ckey,
                        name=p["desc"],
                        platform="switch",
                        value=bool(cur_val) if cur_val is not None else False,
                        icon="mdi:power" if pname == "on" else None,
                    )
                elif writable and p["range"] and len(p["range"]) >= 2:
                    vmin, vmax = float(p["range"][0]), float(p["range"][1])
                    vstep = float(p["range"][2]) if len(p["range"]) >= 3 else 1.0
                    controls[ckey] = ControlSpec(
                        key=ckey,
                        name=p["desc"],
                        platform="number",
                        value=float(cur_val) if isinstance(cur_val, (int, float)) else vmin,
                        min_value=vmin,
                        max_value=vmax,
                        step=vstep if vstep > 0 else 1.0,
                        unit=p["unit"],
                    )
                elif writable and p["value_list"]:
                    opts = [str(item.get("description") or item.get("value")) for item in p["value_list"]]
                    controls[ckey] = ControlSpec(
                        key=ckey,
                        name=p["desc"],
                        platform="select",
                        value=str(cur_val) if cur_val is not None else (opts[0] if opts else ""),
                        options=opts,
                    )
                else:
                    controls[ckey] = ControlSpec(
                        key=ckey,
                        name=p["desc"],
                        platform="sensor",
                        value=cur_val,
                        unit=p["unit"],
                        device_class=(
                            "temperature"
                            if "temperature" in pname
                            else ("humidity" if "humidity" in pname else ("battery" if "battery" in pname else None))
                        ),
                    )

            records[did] = DeviceRecord(
                device_id=did,
                name=name,
                manufacturer="Xiaomi",
                model=model,
                online=online,
                controls=controls,
                extra_attributes={"did": did, "local_ip": localip, "region": self._creds["region"]},
            )

        # Batch fetch live property states grouped by regional server (chunks of 120 per Xiaomi API limits)
        if poll_params:
            by_srv: dict[str | None, list[dict[str, Any]]] = {}
            for p_item in poll_params:
                srv = self._did_region.get(str(p_item.get("did") or ""))
                by_srv.setdefault(srv, []).append(p_item)
            for srv, srv_params in by_srv.items():
                for i in range(0, len(srv_params), 120):
                    chunk = srv_params[i : i + 120]
                    try:
                        pres = await self._call("/miotspec/prop/get", {"params": chunk}, region_override=srv)
                        for item in pres.get("result") or []:
                            if item.get("code") == 0 and "value" in item:
                                did = str(item.get("did") or "")
                                ckey = f"s{item.get('siid')}p{item.get('piid')}"
                                val = item.get("value")
                                self._prop_values.setdefault(did, {})[ckey] = val
                                rec = records.get(did)
                                if rec and ckey in rec.controls:
                                    rec.controls[ckey].value = val
                    except Exception as err:
                        _LOGGER.debug("Xiaomi property poll skipped on %s: %s", srv, err)

        return records

    async def async_send_command(self, device_id: str, key: str, value: Any) -> bool:
        mapping = self._prop_map.get((device_id, key))
        if mapping is None:
            return False
        siid, piid, pfmt = mapping
        out_val: Any = value
        if pfmt == "bool":
            out_val = bool(value) if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "yes")
        elif "int" in pfmt or "uint" in pfmt:
            try:
                out_val = int(round(float(value)))
            except (TypeError, ValueError):
                return False
        elif "float" in pfmt:
            try:
                out_val = float(value)
            except (TypeError, ValueError):
                return False
        try:
            res = await self._call(
                "/miotspec/prop/set",
                {"params": [{"did": device_id, "siid": siid, "piid": piid, "value": out_val}]},
                region_override=self._did_region.get(device_id),
            )
            results = res.get("result") or []
            ok = bool(results) and results[0].get("code") == 0
            if ok:
                self._prop_values.setdefault(device_id, {})[key] = out_val
                if self.data and device_id in self.data and key in self.data[device_id].controls:
                    self.data[device_id].controls[key].value = out_val
                self.async_set_updated_data(self.data or {})
            return ok
        except Exception as err:
            _LOGGER.warning("Xiaomi command failed (%s/%s=%r): %s", device_id, key, out_val, err)
            return False
