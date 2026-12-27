"""Unified config flow for MS Smart Home Integration (11 providers)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries

try:
    from homeassistant.helpers import selector

    _HAS_QR_SELECTOR = hasattr(selector, "QrCodeSelector")
except ImportError:  # pragma: no cover - Home Assistant < 2024.x
    selector = None  # type: ignore[assignment]
    _HAS_QR_SELECTOR = False

try:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
except ImportError:  # Home Assistant < 2024.x
    from homeassistant.components.zeroconf import ZeroconfServiceInfo  # type: ignore[no-redef]

from .const import (
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_ATOMBERG,
    PROVIDER_EVOLVIOT,
    PROVIDER_EZVIZ,
    PROVIDER_EZYKAM,
    PROVIDER_HA_SYNC,
    PROVIDER_MIRAIE,
    PROVIDER_ALEXA,
    PROVIDER_MS_IP_CAM,
    PROVIDER_QUBO,
    PROVIDER_RTSP,
    PROVIDER_TAPO,
    PROVIDER_TUYA,
    PROVIDER_VGUARD,
    PROVIDER_XIAOMI,
    PROVIDERS,
)
from .providers.atomberg import (
    async_atomberg_get_access_token,
    async_discover_atomberg_lan,
)
from .providers.evolviot import async_evolviot_test_key
from .providers.ezviz import async_ezviz_login
from .providers.ezykam import EzykamQrError, async_ezykam_create_qr, async_ezykam_poll_qr
from .providers.miraie import async_miraie_login
from .providers.alexa import (
    ALEXA_REGIONS,
    MsAlexaAuthError,
    async_alexa_login_with_cookie_or_url,
    async_alexa_verify_login,
)
from .providers.xiaomi_home import (
    XIAOMI_REGIONS,
    XiaomiAuthError,
    async_xiaomi_create_qr,
    async_xiaomi_login,
    async_xiaomi_poll_qr,
    parse_xiaomi_token_input,
)
from .providers.xiaomi_oauth import (
    async_exchange_oauth_code,
    get_oauth_session,
    get_xiaomi_ha_device_id,
    pop_oauth_session,
    register_oauth_session,
)
from .providers.ms_ip_cam import (
    DEFAULT_HTTP_PORT,
    DEFAULT_RTSP_PATH,
    DEFAULT_RTSP_PORT,
    HTTP_PORT_CANDIDATES,
    SERVICE_TYPE,
    async_probe_status,
    async_verify_credentials,
    build_rtsp_url,
    parse_user_address,
)
from .providers.qubo import (
    QuboAuthError,
    async_qubo_email_login,
    async_qubo_phone_send_otp,
    async_qubo_phone_verify_otp,
    generate_qubo_device_id,
)
from .providers.rtsp import async_discover_rtsp_cameras, async_explain_unreachable
from .providers.rtsp_probe import (
    CameraError,
    embed_credentials,
    parse_address,
    resolve_stream_url,
    with_channel,
    with_host,
    without_login,
)
from .providers.tapo import TapoAuthError, async_tapo_login, async_tapo_verify_mfa
from .providers.tuya import async_tuya_poll_qr, async_tuya_request_qr
from .providers.vguard import async_vguard_login, async_vguard_request_otp
from .sync.flow import SyncOptionSteps, SyncSetupSteps

_LOGGER = logging.getLogger(__name__)
MANUAL_OPTION = "__manual__"


def _extract_ipv4(discovery_info: ZeroconfServiceInfo) -> str | None:
    host = getattr(discovery_info, "host", None)
    if host:
        try:
            if isinstance(ipaddress.ip_address(host), ipaddress.IPv4Address):
                return host
        except ValueError:
            return host
    for addr in getattr(discovery_info, "ip_addresses", []) or []:
        if getattr(addr, "version", None) == 4:
            return str(addr)
    return host


def _decode_txt(props: dict[Any, Any], key: str, default: str = "") -> str:
    val = props.get(key)
    if val is None:
        return default
    return val.decode("utf-8", errors="ignore") if isinstance(val, bytes) else str(val)


async def _async_discover_ms_ip_cams(hass, timeout: float = 1.8) -> dict[str, dict[str, Any]]:
    discovered: dict[str, dict[str, Any]] = {}
    try:
        from homeassistant.components import zeroconf as ha_zeroconf
        from zeroconf import ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser

        aiozc = await ha_zeroconf.async_get_async_instance(hass)
        pending: list[tuple[str, str]] = []
        found_event = asyncio.Event()

        def _on_change(zeroconf, service_type, name, state_change):
            if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                pending.append((service_type, name))
                found_event.set()

        browser = AsyncServiceBrowser(aiozc.zeroconf, [SERVICE_TYPE], handlers=[_on_change])
        try:
            try:
                await asyncio.wait_for(found_event.wait(), timeout=timeout)
                await asyncio.sleep(0.4)
            except TimeoutError:
                pass
            for s_type, s_name in list(pending):
                info = await aiozc.async_get_service_info(s_type, s_name, timeout=1500)
                if not info:
                    continue
                addrs = info.parsed_addresses()
                ip = next((a for a in addrs if ":" not in a), addrs[0] if addrs else None)
                if not ip:
                    continue
                props = {
                    (k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)): v
                    for k, v in (info.properties or {}).items()
                }
                http_port = int(_decode_txt(props, "http_port", str(info.port or DEFAULT_HTTP_PORT)) or DEFAULT_HTTP_PORT)
                rtsp_port = int(_decode_txt(props, "rtsp_port", str(DEFAULT_RTSP_PORT)) or DEFAULT_RTSP_PORT)
                rtsp_path = _decode_txt(props, "rtsp_path", DEFAULT_RTSP_PATH) or DEFAULT_RTSP_PATH
                dev_id = _decode_txt(props, "device_id", f"{ip}:{http_port}")
                discovered[dev_id] = {
                    "device_id": dev_id,
                    "device_name": _decode_txt(props, "name", f"MS IP Cam ({ip})"),
                    "ip_address": ip,
                    "http_port": http_port,
                    "rtsp_port": rtsp_port,
                    "rtsp_path": rtsp_path,
                    "auth_required": _decode_txt(props, "auth", "0") == "1",
                }
        finally:
            await browser.async_cancel()
    except Exception as err:
        _LOGGER.debug("MS IP Cam active mDNS scan skipped: %s", err)
    return discovered


def _parse_channels(text: str) -> list[int]:
    """Camera numbers of a recorder, such as "1-4, 7". Empty when it makes no sense."""
    numbers: set[int] = set()
    for part in text.replace(" ", "").split(","):
        first, _, last = part.partition("-")
        if not first.isdigit() or not (last or first).isdigit():
            return []
        numbers.update(range(int(first), min(int(last or first), 65) + 1))
    return sorted(numbers) if numbers and min(numbers) >= 1 and max(numbers) <= 64 else []


def _channel_urls(url: str, channel: int, channels: list[int]) -> list[tuple[int, str]]:
    """The address of each camera of a recorder. Only ``channel`` when the address has no camera number in it."""
    out = [(channel, url)]
    if addr := parse_address(url):
        base = url[: len(url) - len(addr.path)]
        for number in channels:
            path = with_channel(addr.path, number)
            if number != channel and path != addr.path:
                out.append((number, base + path))
    return out


class MsSmartHomeConfigFlow(SyncSetupSteps, config_entries.ConfigFlow, domain=DOMAIN):
    """Unified menu config flow for all 11 MS Smart Home providers."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_cams: dict[str, dict[str, Any]] = {}
        self._discovered_rtsp: dict[str, dict[str, Any]] = {}
        self._discovered_atomberg: list[dict[str, Any]] = []
        self._cam_info: dict[str, Any] = {}
        self._last_manual_url: str = ""
        self._pending: dict[str, Any] = {}
        self._discovery_task: asyncio.Task[Any] | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None

    async def _run_auto_discovery(self) -> None:
        """Auto-discover local LAN devices (MS IP Cam, ONVIF/RTSP, Atomberg) in parallel."""
        results = await asyncio.gather(
            _async_discover_ms_ip_cams(self.hass),
            async_discover_rtsp_cameras(self.hass),
            async_discover_atomberg_lan(self.hass, timeout=2.5),
            return_exceptions=True,
        )
        ms_res, rtsp_res, atom_res = results
        if isinstance(ms_res, dict):
            self._discovered_cams = ms_res
        if isinstance(rtsp_res, list):
            self._discovered_rtsp = {c["ip"]: c for c in rtsp_res if isinstance(c, dict) and c.get("ip")}
        if isinstance(atom_res, list):
            self._discovered_atomberg = atom_res

    def _start_auto_discovery(self) -> None:
        if self._discovery_task is None or self._discovery_task.done():
            self._discovery_task = self.hass.async_create_task(self._run_auto_discovery())

    async def _await_auto_discovery(self) -> None:
        if self._discovery_task is not None and not self._discovery_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._discovery_task), timeout=15.0)
            except (TimeoutError, Exception):
                pass

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        """Handle re-authentication when a provider session (e.g. Qubo) is revoked."""
        entry_id = self.context.get("entry_id")
        self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        if entry_data.get(CONF_PROVIDER) == PROVIDER_QUBO:
            return await self.async_step_qubo()
        if entry_data.get(CONF_PROVIDER) == PROVIDER_EZYKAM:
            return await self.async_step_ezykam()
        if entry_data.get(CONF_PROVIDER) == PROVIDER_ALEXA:
            return await self.async_step_alexa()
        if entry_data.get(CONF_PROVIDER) == PROVIDER_XIAOMI:
            return await self.async_step_xiaomi_home()
        return await self.async_step_user()

    # ------------------------------------------------------------------ Root Menu

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Show the unified provider selection menu and start LAN auto-discovery immediately."""
        self._start_auto_discovery()
        return self.async_show_menu(
            step_id="user",
            menu_options=list(PROVIDERS.keys()),
        )

    # ------------------------------------------------------------------ 1. MS IP Cam

    async def _async_prepare_ms_cam(
        self,
        ip: str,
        http_port: int,
        rtsp_port: int,
        rtsp_path: str,
        explicit_port: bool = False,
        explicit_path: bool = False,
        username: str = "",
        password: str = "",
        fallback_id: str | None = None,
        fallback_name: str | None = None,
    ) -> bool:
        ports = [http_port] + [p for p in HTTP_PORT_CANDIDATES if p != http_port]
        status: dict[str, Any] | None = None
        matched_port = http_port
        for p in ports:
            status = await async_probe_status(self.hass, ip, p)
            if status is not None:
                matched_port = p
                break
        if status is None:
            return False
        if not explicit_port and status.get("rtsp_port"):
            try:
                rtsp_port = int(status["rtsp_port"])
            except (TypeError, ValueError):
                pass
        if not explicit_path and status.get("rtsp_path"):
            rtsp_path = str(status["rtsp_path"])
        self._cam_info = {
            "device_id": str(status.get("device_id") or fallback_id or f"{ip}:{matched_port}"),
            "device_name": str(status.get("device_name") or fallback_name or f"MS IP Cam ({ip})"),
            "ip_address": ip,
            "http_port": matched_port,
            "rtsp_port": rtsp_port,
            "rtsp_path": rtsp_path,
            "auth_required": bool(status.get("auth_required", False)),
            "username": username,
            "password": password,
        }
        return True

    def _finish_ms_cam(self, username: str = "", password: str = ""):
        info = self._cam_info
        rtsp_url = build_rtsp_url(
            info["ip_address"],
            info["rtsp_port"],
            info["rtsp_path"],
            username or None,
            password or None,
        )
        return self.async_create_entry(
            title=info["device_name"],
            data={
                CONF_PROVIDER: PROVIDER_MS_IP_CAM,
                "device_id": info["device_id"],
                "device_name": info["device_name"],
                "ip_address": info["ip_address"],
                "http_port": info["http_port"],
                "rtsp_port": info["rtsp_port"],
                "rtsp_path": info["rtsp_path"],
                "rtsp_url": rtsp_url,
                "username": username,
                "password": password,
            },
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo):
        """Auto-discover MS IP Cam phones on the local Wi-Fi."""
        ip = _extract_ipv4(discovery_info)
        if not ip:
            return self.async_abort(reason="cannot_connect")
        props = discovery_info.properties or {}
        http_port = int(_decode_txt(props, "http_port", str(discovery_info.port or DEFAULT_HTTP_PORT)) or DEFAULT_HTTP_PORT)
        rtsp_port = int(_decode_txt(props, "rtsp_port", str(DEFAULT_RTSP_PORT)) or DEFAULT_RTSP_PORT)
        rtsp_path = _decode_txt(props, "rtsp_path", DEFAULT_RTSP_PATH) or DEFAULT_RTSP_PATH
        ok = await self._async_prepare_ms_cam(
            ip,
            http_port,
            rtsp_port,
            rtsp_path,
            fallback_id=_decode_txt(props, "device_id") or None,
            fallback_name=_decode_txt(props, "name") or None,
        )
        if not ok:
            return self.async_abort(reason="cannot_connect")

        info = self._cam_info
        uid = f"{PROVIDER_MS_IP_CAM}_{info['device_id']}"
        await self.async_set_unique_id(uid)
        for existing in self._async_current_entries():
            if existing.unique_id == uid:
                user = existing.data.get("username", "")
                pwd = existing.data.get("password", "")
                self._abort_if_unique_id_configured(
                    updates={
                        "ip_address": info["ip_address"],
                        "http_port": info["http_port"],
                        "rtsp_port": info["rtsp_port"],
                        "rtsp_path": info["rtsp_path"],
                        "rtsp_url": build_rtsp_url(
                            info["ip_address"], info["rtsp_port"], info["rtsp_path"], user or None, pwd or None
                        ),
                        "device_name": info["device_name"],
                    }
                )
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": info["device_name"]}
        if info.get("auth_required"):
            return await self.async_step_ms_ip_cam_credentials()
        return await self.async_step_ms_ip_cam_confirm()

    async def async_step_ms_ip_cam_confirm(self, user_input: dict[str, Any] | None = None):
        info = self._cam_info
        if user_input is not None:
            return self._finish_ms_cam()
        return self.async_show_form(
            step_id="ms_ip_cam_confirm",
            description_placeholders={
                "name": info.get("device_name", "MS IP Cam"),
                "ip": info.get("ip_address", ""),
            },
        )

    async def async_step_ms_ip_cam(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            selected = user_input.get("device", MANUAL_OPTION)
            if selected == MANUAL_OPTION or selected not in self._discovered_cams:
                return await self.async_step_ms_ip_cam_manual()
            dev = self._discovered_cams[selected]
            ok = await self._async_prepare_ms_cam(
                dev["ip_address"],
                dev["http_port"],
                dev["rtsp_port"],
                dev["rtsp_path"],
                fallback_id=dev["device_id"],
                fallback_name=dev["device_name"],
            )
            if not ok:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(f"{PROVIDER_MS_IP_CAM}_{self._cam_info['device_id']}")
                self._abort_if_unique_id_configured()
                if self._cam_info.get("auth_required"):
                    return await self.async_step_ms_ip_cam_credentials()
                return self._finish_ms_cam()
        else:
            await self._await_auto_discovery()
            found = dict(self._discovered_cams)
            if not found:
                found = await _async_discover_ms_ip_cams(self.hass)
            configured = {e.unique_id for e in self._async_current_entries()}
            self._discovered_cams = {
                k: v for k, v in found.items() if f"{PROVIDER_MS_IP_CAM}_{k}" not in configured
            }
            if not self._discovered_cams:
                return await self.async_step_ms_ip_cam_manual()

        options = {
            k: f"{v['device_name']} ({v['ip_address']})" for k, v in self._discovered_cams.items()
        }
        options[MANUAL_OPTION] = "Enter IP address or RTSP URL manually"
        return self.async_show_form(
            step_id="ms_ip_cam",
            data_schema=vol.Schema({vol.Required("device"): vol.In(options)}),
            errors=errors,
        )

    async def async_step_ms_ip_cam_manual(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            raw = str(user_input.get("connection_url", "")).strip()
            self._last_manual_url = raw
            parsed = parse_user_address(raw)
            if parsed is None:
                errors["base"] = "invalid_rtsp_url"
            else:
                ok = await self._async_prepare_ms_cam(
                    parsed["ip_address"],
                    DEFAULT_HTTP_PORT,
                    parsed["rtsp_port"],
                    parsed["rtsp_path"],
                    explicit_port=parsed["explicit_port"],
                    explicit_path=parsed["explicit_path"],
                    username=parsed["username"],
                    password=parsed["password"],
                )
                if not ok:
                    errors["base"] = "cannot_connect"
                else:
                    await self.async_set_unique_id(f"{PROVIDER_MS_IP_CAM}_{self._cam_info['device_id']}")
                    self._abort_if_unique_id_configured()
                    if self._cam_info.get("auth_required"):
                        if parsed["username"] and parsed["password"]:
                            if await async_verify_credentials(
                                self.hass,
                                self._cam_info["ip_address"],
                                self._cam_info["http_port"],
                                parsed["username"],
                                parsed["password"],
                            ):
                                return self._finish_ms_cam(parsed["username"], parsed["password"])
                        return await self.async_step_ms_ip_cam_credentials()
                    return self._finish_ms_cam()
        return self.async_show_form(
            step_id="ms_ip_cam_manual",
            data_schema=vol.Schema({vol.Required("connection_url", default=self._last_manual_url): str}),
            errors=errors,
        )

    async def async_step_ms_ip_cam_credentials(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        info = self._cam_info
        if user_input is not None:
            user = str(user_input.get("username", "")).strip()
            pwd = str(user_input.get("password", ""))
            if await async_verify_credentials(self.hass, info["ip_address"], info["http_port"], user, pwd):
                return self._finish_ms_cam(user, pwd)
            errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="ms_ip_cam_credentials",
            data_schema=vol.Schema({vol.Required("username"): str, vol.Required("password"): str}),
            description_placeholders={
                "name": info.get("device_name", "MS IP Cam"),
                "ip": info.get("ip_address", ""),
            },
            errors=errors,
        )

    # ------------------------------------------------------------------ 2. V-Guard

    async def async_step_vguard(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="vguard",
            menu_options=["vguard_password", "vguard_mobile_otp", "vguard_email_otp"],
        )

    async def async_step_vguard_password(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input["email"]).strip()
            try:
                tok = await async_vguard_login(self.hass, 2, email, user_input["password"])
                await self.async_set_unique_id(f"{PROVIDER_VGUARD}_{email.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="V-Guard Smart 2.0",
                    data={CONF_PROVIDER: PROVIDER_VGUARD, "email": email, **tok},
                )
            except Exception as err:
                _LOGGER.warning("V-Guard password login failed: %s", err)
                errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="vguard_password",
            data_schema=vol.Schema({vol.Required("email"): str, vol.Required("password"): str}),
            errors=errors,
        )

    async def async_step_vguard_mobile_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            mobile = str(user_input["mobile"]).strip()
            cc = str(user_input.get("country_code", "+91")).strip() or "+91"
            try:
                await async_vguard_request_otp(self.hass, 1, mobile, cc)
                self._pending = {"login_type": 1, "identifier": mobile, "country_code": cc}
                return await self.async_step_vguard_verify_otp()
            except Exception as err:
                _LOGGER.warning("V-Guard OTP send failed: %s", err)
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="vguard_mobile_otp",
            data_schema=vol.Schema(
                {vol.Required("mobile"): str, vol.Optional("country_code", default="+91"): str}
            ),
            errors=errors,
        )

    async def async_step_vguard_email_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input["email"]).strip()
            try:
                await async_vguard_request_otp(self.hass, 2, email)
                self._pending = {"login_type": 3, "identifier": email}
                return await self.async_step_vguard_verify_otp()
            except Exception as err:
                _LOGGER.warning("V-Guard email OTP send failed: %s", err)
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="vguard_email_otp",
            data_schema=vol.Schema({vol.Required("email"): str}),
            errors=errors,
        )

    async def async_step_vguard_verify_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            ident = self._pending["identifier"]
            ltype = self._pending["login_type"]
            try:
                tok = await async_vguard_login(
                    self.hass, ltype, ident, user_input["otp"], self._pending.get("country_code", "+91")
                )
                await self.async_set_unique_id(f"{PROVIDER_VGUARD}_{ident.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="V-Guard Smart 2.0",
                    data={CONF_PROVIDER: PROVIDER_VGUARD, "identifier": ident, **tok},
                )
            except Exception as err:
                _LOGGER.warning("V-Guard OTP verify failed: %s", err)
                errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="vguard_verify_otp",
            data_schema=vol.Schema({vol.Required("otp"): str}),
            description_placeholders={"identifier": self._pending.get("identifier", "")},
            errors=errors,
        )

    # ------------------------------------------------------------------ 3. Qubo

    async def async_step_qubo(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="qubo",
            menu_options=["qubo_password", "qubo_otp"],
        )

    def _qubo_device_id(self, seed: str) -> str:
        """Keep the known device id when signing in again, so Qubo does not count a second device."""
        known = str(self._reauth_entry.data.get("source_device_id") or "") if self._reauth_entry else ""
        return known or generate_qubo_device_id(seed)

    async def async_step_qubo_password(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            email = str(user_input["email"]).strip()
            dev_id = self._qubo_device_id(email)
            tok: dict[str, Any] | None = None
            try:
                tok = await async_qubo_email_login(self.hass, email, user_input["password"], dev_id)
            except QuboAuthError as err:
                _LOGGER.warning("Qubo login failed (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
                detail = str(err)
            except Exception as err:
                _LOGGER.warning("Qubo login failed: %s", err)
                errors["base"] = "cannot_connect"
                detail = str(err)
            if tok is not None:
                if self._reauth_entry is not None:
                    return self.async_update_reload_and_abort(
                        self._reauth_entry,
                        data={**self._reauth_entry.data, CONF_PROVIDER: PROVIDER_QUBO, "email": email, "password": user_input["password"], **tok},
                    )
                await self.async_set_unique_id(f"{PROVIDER_QUBO}_{email.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Qubo Smart Home",
                    data={CONF_PROVIDER: PROVIDER_QUBO, "email": email, "password": user_input["password"], **tok},
                )
        return self.async_show_form(
            step_id="qubo_password",
            data_schema=vol.Schema({vol.Required("email"): str, vol.Required("password"): str}),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_qubo_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            phone = str(user_input["phone"]).strip()
            isd = str(user_input.get("isd_code", "+91")).strip() or "+91"
            dev_id = self._qubo_device_id(f"{isd}{phone}")
            try:
                res = await async_qubo_phone_send_otp(self.hass, phone, dev_id, isd)
                self._pending = {
                    "phone": res.get("phone", phone),
                    "isd_code": res.get("isd_code", isd),
                    "challenge_uuid": res.get("challenge_uuid", ""),
                    "source_device_id": dev_id,
                }
                return await self.async_step_qubo_verify_otp()
            except QuboAuthError as err:
                _LOGGER.warning("Qubo OTP send failed (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
                detail = str(err)
            except Exception as err:
                _LOGGER.warning("Qubo OTP send failed: %s", err)
                errors["base"] = "cannot_connect"
                detail = str(err)
        return self.async_show_form(
            step_id="qubo_otp",
            data_schema=vol.Schema(
                {vol.Required("phone"): str, vol.Optional("isd_code", default="+91"): str}
            ),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_qubo_verify_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            phone = self._pending["phone"]
            dev_id = self._pending["source_device_id"]
            tok: dict[str, Any] | None = None
            try:
                tok = await async_qubo_phone_verify_otp(
                    self.hass,
                    phone,
                    user_input["otp"],
                    dev_id,
                    isd_code=self._pending.get("isd_code", "+91"),
                    challenge_uuid=self._pending.get("challenge_uuid", ""),
                )
            except QuboAuthError as err:
                _LOGGER.warning("Qubo OTP verify failed (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
                detail = str(err)
            except Exception as err:
                _LOGGER.warning("Qubo OTP verify failed: %s", err)
                errors["base"] = "cannot_connect"
                detail = str(err)
            if tok is not None:
                if self._reauth_entry is not None:
                    return self.async_update_reload_and_abort(
                        self._reauth_entry,
                        data={**self._reauth_entry.data, CONF_PROVIDER: PROVIDER_QUBO, "phone": phone, **tok},
                    )
                await self.async_set_unique_id(f"{PROVIDER_QUBO}_{phone}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Qubo Smart Home",
                    data={CONF_PROVIDER: PROVIDER_QUBO, "phone": phone, **tok},
                )
        return self.async_show_form(
            step_id="qubo_verify_otp",
            data_schema=vol.Schema({vol.Required("otp"): str}),
            description_placeholders={
                "phone": self._pending.get("phone", ""),
                "error_detail": detail,
            },
            errors=errors,
        )

    # ------------------------------------------------------------------ 4. EZVIZ

    async def async_step_ezviz(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input["email"]).strip()
            pwd = str(user_input["password"])
            vcode = str(user_input.get("verification_code", "")).strip()
            app_key = str(user_input.get("app_key", "")).strip()
            app_secret = str(user_input.get("app_secret", "")).strip()
            try:
                res = await async_ezviz_login(self.hass, email, pwd)
                if res.get("status") == "mfa_required":
                    self._pending = {
                        "email": email,
                        "password": pwd,
                        "password_md5": res.get("password_md5", ""),
                        "region": res["region"],
                        "feature_code": res["feature_code"],
                        "mfa_channel": res.get("mfa_channel", 3),
                        "verification_code": vcode,
                        "app_key": app_key,
                        "app_secret": app_secret,
                    }
                    return await self.async_step_ezviz_mfa()
                await self.async_set_unique_id(f"{PROVIDER_EZVIZ}_{email.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Hikvision EZVIZ",
                    data={
                        CONF_PROVIDER: PROVIDER_EZVIZ,
                        "email": email,
                        "password_md5": res.get("password_md5", ""),
                        "session_id": res["session_id"],
                        "rf_session_id": res["rf_session_id"],
                        "region": res["region"],
                        "feature_code": res["feature_code"],
                        "verification_code": vcode,
                        "app_key": app_key,
                        "app_secret": app_secret,
                    },
                )
            except Exception as err:
                _LOGGER.warning("EZVIZ login failed: %s", err)
                errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="ezviz",
            data_schema=vol.Schema(
                {
                    vol.Required("email"): str,
                    vol.Required("password"): str,
                    vol.Optional("verification_code", default=""): str,
                    vol.Optional("app_key", default=""): str,
                    vol.Optional("app_secret", default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_ezviz_mfa(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            p = self._pending
            try:
                res = await async_ezviz_login(
                    self.hass,
                    p["email"],
                    p["password"],
                    region=p["region"],
                    feature_code=p["feature_code"],
                    mfa_code=user_input["mfa_code"],
                    mfa_channel=int(p.get("mfa_channel", 3)),
                )
                if res.get("status") == "ok":
                    await self.async_set_unique_id(f"{PROVIDER_EZVIZ}_{p['email'].lower()}")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="Hikvision EZVIZ",
                        data={
                            CONF_PROVIDER: PROVIDER_EZVIZ,
                            "email": p["email"],
                            "password_md5": res.get("password_md5", p.get("password_md5", "")),
                            "session_id": res["session_id"],
                            "rf_session_id": res["rf_session_id"],
                            "region": res["region"],
                            "feature_code": res["feature_code"],
                            "verification_code": p.get("verification_code", ""),
                            "app_key": p.get("app_key", ""),
                            "app_secret": p.get("app_secret", ""),
                        },
                    )
                errors["base"] = "invalid_auth"
            except Exception as err:
                _LOGGER.warning("EZVIZ MFA failed: %s", err)
                errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="ezviz_mfa",
            data_schema=vol.Schema({vol.Required("mfa_code"): str}),
            description_placeholders={"email": self._pending.get("email", "")},
            errors=errors,
        )

    # ------------------------------------------------------------------ 5. EZYKAM+

    async def async_step_ezykam(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        sess: dict[str, Any] | None = None
        need_new_qr = not self._pending.get("token")
        if user_input is not None and self._pending.get("token"):
            try:
                sess = await async_ezykam_poll_qr(
                    self.hass, self._pending["token"], self._pending["session_data"]
                )
                if sess is None:
                    errors["base"] = "qr_pending"
            except EzykamQrError as err:
                _LOGGER.warning("EZYKAM+ QR poll error (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
                if err.error_key in ("qr_expired", "qr_rejected"):
                    need_new_qr = True
            except Exception as err:
                _LOGGER.warning("EZYKAM+ QR poll failed: %s", err)
                errors["base"] = "qr_pending"

        # AbortFlow MUST remain outside try/except so already-configured accounts aren't masked as cannot_connect!
        if sess is not None:
            if self._reauth_entry is not None:
                return self.async_update_reload_and_abort(
                    self._reauth_entry,
                    data={**self._reauth_entry.data, CONF_PROVIDER: PROVIDER_EZYKAM, "session_data": sess},
                )
            uid = str(sess.get("uid") or sess["sid"][:12])
            await self.async_set_unique_id(f"{PROVIDER_EZYKAM}_{uid}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="CP Plus EZYKAM+",
                data={CONF_PROVIDER: PROVIDER_EZYKAM, "session_data": sess},
            )

        if need_new_qr:
            try:
                challenge = await async_ezykam_create_qr(self.hass)
                self._pending = challenge
            except Exception as err:
                _LOGGER.warning("EZYKAM+ QR init failed: %s", err)
                return self.async_abort(reason="cannot_connect")
        qr_data = str(self._pending.get("qr_content", ""))
        qr_data_url = str(self._pending.get("qr_data_url", ""))
        if _HAS_QR_SELECTOR and qr_data:
            qr_schema = vol.Schema(
                {
                    vol.Optional("qr_code"): selector.QrCodeSelector(
                        config=selector.QrCodeSelectorConfig(
                            data=qr_data,
                            scale=6,
                            error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                        )
                    )
                }
            )
            qr_display = ""
        else:
            qr_schema = vol.Schema({})
            qr_display = (
                f"![Scan with ezyKam+ App]({qr_data_url})\n\n`{qr_data}`"
                if qr_data_url
                else f"`{qr_data}`"
            )
        return self.async_show_form(
            step_id="ezykam",
            data_schema=qr_schema,
            description_placeholders={"qr_content": qr_display},
            errors=errors,
        )

    # ------------------------------------------------------------------ 6. Local RTSP / ONVIF

    async def async_step_rtsp(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            choice = user_input.get("camera", MANUAL_OPTION)
            if choice != MANUAL_OPTION and choice in self._discovered_rtsp:
                cam = self._discovered_rtsp[choice]
                self._pending = {"name": cam["label"], "rtsp_url": cam["url"], "hint": cam["hint"]}
                if cam["channels"] > 1:
                    self._pending["channels"] = f"1-{cam['channels']}"
            return await self.async_step_rtsp_manual()

        await self._await_auto_discovery()
        found = list(self._discovered_rtsp.values())
        if not found:
            found = await async_discover_rtsp_cameras(self.hass)
        if not found:
            self._pending = {}
            return await self.async_step_rtsp_manual()
        self._discovered_rtsp = {c["ip"]: c for c in found}
        options = {k: v["label"] for k, v in self._discovered_rtsp.items()}
        options[MANUAL_OPTION] = "Enter RTSP URL manually"
        return self.async_show_form(
            step_id="rtsp",
            data_schema=vol.Schema({vol.Required("camera"): vol.In(options)}),
        )

    async def async_step_rtsp_manual(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        default_url = typed.get("rtsp_url") or self._pending.get("rtsp_url", "")
        default_name = typed.get("name") or self._pending.get("name", "Local RTSP Camera")
        if user_input is not None:
            name = str(user_input.get("name", default_name)).strip() or "Local RTSP Camera"
            raw_url = str(user_input.get("rtsp_url", "")).strip()
            user = str(user_input.get("username", "")).strip()
            pwd = str(user_input.get("password", ""))
            channels = _parse_channels(str(user_input.get("channels") or "1"))
            channel = channels[0] if channels else 1
            final_url = ""
            try:
                if not channels:
                    errors["channels"] = "invalid_channels"
                else:
                    final_url = await self.hass.async_add_executor_job(resolve_stream_url, raw_url, user, pwd, channel)
            except CameraError as err:
                if addr := parse_address(embed_credentials(raw_url)):
                    err = await async_explain_unreachable(self.hass, err, addr.connect_host)
                _LOGGER.warning("Local camera setup failed (%s): %s", err.key, err)
                errors["base"] = err.key
                detail = str(err)
            if final_url:
                uid = f"{PROVIDER_RTSP}_{final_url}"
                await self.async_set_unique_id(uid)
                several = len(channels) > 1
                if not several:
                    self._abort_if_unique_id_configured()
                cameras = [
                    {
                        CONF_PROVIDER: PROVIDER_RTSP,
                        "name": f"{name} CH{number}" if several else name,
                        "rtsp_url": url,
                        "username": user,
                        "password": pwd,
                        "channel": number,
                    }
                    for number, url in _channel_urls(final_url, channel, channels)
                ]
                # One setup makes one entry, so the recorder's other cameras go through the import step.
                for data in cameras[1:]:
                    self.hass.async_create_task(
                        self.hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=data)
                    )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=cameras[0]["name"], data=cameras[0])
        return self.async_show_form(
            step_id="rtsp_manual",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default=default_name): str,
                    vol.Required("rtsp_url", default=default_url): str,
                    vol.Optional("username", default=typed.get("username", "")): str,
                    vol.Optional("password", default=""): str,
                    vol.Optional(
                        "channels", default=typed.get("channels") or self._pending.get("channels", "1")
                    ): str,
                }
            ),
            description_placeholders={"error_detail": detail or self._pending.get("hint", "")},
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]):
        """One more camera of a recorder that was just added."""
        await self.async_set_unique_id(f"{PROVIDER_RTSP}_{import_data['rtsp_url']}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=import_data["name"], data=import_data)

    # ------------------------------------------------------------------ 7. Tuya / Smart Life

    async def async_step_tuya(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            user_code = str(user_input["user_code"]).strip()
            try:
                challenge = await async_tuya_request_qr(self.hass, user_code)
                self._pending = {"user_code": user_code, **challenge}
                return await self.async_step_tuya_qr()
            except Exception as err:
                _LOGGER.warning("Tuya QR request failed: %s", err)
                errors["base"] = "invalid_auth"
        return self.async_show_form(
            step_id="tuya",
            data_schema=vol.Schema({vol.Required("user_code"): str}),
            errors=errors,
        )

    async def async_step_tuya_qr(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        info: dict[str, Any] | None = None
        if user_input is not None:
            try:
                info = await async_tuya_poll_qr(
                    self.hass, self._pending["token"], self._pending["user_code"]
                )
                if info is None:
                    errors["base"] = "qr_pending"
            except Exception as err:
                _LOGGER.warning("Tuya QR poll failed: %s", err)
                errors["base"] = "cannot_connect"
        # AbortFlow MUST remain outside try/except!
        if info is not None:
            await self.async_set_unique_id(f"{PROVIDER_TUYA}_{info['uid'] or info['user_code']}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="Tuya / Smart Life",
                data={CONF_PROVIDER: PROVIDER_TUYA, **info},
            )
        qr_data = str(self._pending.get("qr_content", ""))
        if _HAS_QR_SELECTOR and qr_data:
            qr_schema = vol.Schema(
                {
                    vol.Optional("qr_code"): selector.QrCodeSelector(
                        config=selector.QrCodeSelectorConfig(
                            data=qr_data,
                            scale=6,
                            error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                        )
                    )
                }
            )
            qr_display = ""
        else:
            qr_schema = vol.Schema({})
            qr_display = f"`{qr_data}`"
        return self.async_show_form(
            step_id="tuya_qr",
            data_schema=qr_schema,
            description_placeholders={"qr_content": qr_display},
            errors=errors,
        )

    # ------------------------------------------------------------------ 8. TP-Link Tapo

    async def async_step_tapo(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input["email"]).strip()
            pwd = str(user_input["password"])
            cam_user = str(user_input.get("camera_username", "")).strip()
            cam_pass = str(user_input.get("camera_password", ""))
            res: dict[str, Any] | None = None
            try:
                res = await async_tapo_login(self.hass, email, pwd)
            except TapoAuthError as err:
                _LOGGER.warning("Tapo login failed (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
            except Exception as err:
                _LOGGER.warning("Tapo login failed: %s", err)
                errors["base"] = "cannot_connect"
            if res is not None:
                if res.get("status") == "mfa_required":
                    self._pending = {
                        "email": email,
                        "password": pwd,
                        "camera_username": cam_user,
                        "camera_password": cam_pass,
                        **res,
                    }
                    return await self.async_step_tapo_mfa()
                await self.async_set_unique_id(f"{PROVIDER_TAPO}_{email.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="TP-Link Tapo",
                    data={
                        CONF_PROVIDER: PROVIDER_TAPO,
                        "email": email,
                        "password": pwd,
                        "camera_username": cam_user,
                        "camera_password": cam_pass,
                        **res,
                    },
                )
        return self.async_show_form(
            step_id="tapo",
            data_schema=vol.Schema(
                {
                    vol.Required("email"): str,
                    vol.Required("password"): str,
                    vol.Optional("camera_username", default=""): str,
                    vol.Optional("camera_password", default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_tapo_mfa(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            p = self._pending
            res: dict[str, Any] | None = None
            try:
                res = await async_tapo_verify_mfa(
                    self.hass,
                    p["account_url"],
                    p["email"],
                    p["password"],
                    user_input["mfa_code"],
                    p["mfa_process_id"],
                    p["terminal_uuid"],
                )
            except TapoAuthError as err:
                _LOGGER.warning("Tapo MFA failed (%s): %s", err.error_key, err)
                errors["base"] = err.error_key
            except Exception as err:
                _LOGGER.warning("Tapo MFA failed: %s", err)
                errors["base"] = "cannot_connect"
            if res is not None:
                await self.async_set_unique_id(f"{PROVIDER_TAPO}_{p['email'].lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="TP-Link Tapo",
                    data={
                        CONF_PROVIDER: PROVIDER_TAPO,
                        "email": p["email"],
                        "password": p["password"],
                        "camera_username": p.get("camera_username", ""),
                        "camera_password": p.get("camera_password", ""),
                        **res,
                    },
                )
        return self.async_show_form(
            step_id="tapo_mfa",
            data_schema=vol.Schema({vol.Required("mfa_code"): str}),
            description_placeholders={"email": self._pending.get("email", "")},
            errors=errors,
        )

    # ------------------------------------------------------------------ 9. Atomberg

    async def async_step_atomberg(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        discovered: list[dict[str, Any]] = list(self._pending.get("atomberg_discovered") or [])
        if user_input is None:
            await self._await_auto_discovery()
            if self._discovered_atomberg:
                discovered = list(self._discovered_atomberg)
            else:
                try:
                    discovered = await async_discover_atomberg_lan(self.hass, timeout=2.5)
                except Exception as err:
                    _LOGGER.debug("Atomberg LAN scan failed: %s", err)
                    discovered = []
            self._pending["atomberg_discovered"] = discovered

        local_devices = {
            str(d["device_id"]): {
                "ip": str(d["ip"]),
                "series": str(d.get("series") or ""),
                "state": dict(d.get("state") or {}),
            }
            for d in discovered
            if d.get("device_id") and d.get("ip")
        }

        if user_input is not None:
            api_key = str(user_input.get("api_key", "")).strip()
            ref_tok = str(user_input.get("refresh_token", "")).strip()
            if not api_key and not ref_tok:
                await self.async_set_unique_id(f"{PROVIDER_ATOMBERG}_local_udp")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Atomberg",
                    data={
                        CONF_PROVIDER: PROVIDER_ATOMBERG,
                        "api_key": "",
                        "refresh_token": "",
                        "local_devices": local_devices,
                    },
                )
            tok: dict[str, Any] | None = None
            try:
                tok = await async_atomberg_get_access_token(self.hass, api_key, ref_tok)
            except Exception as err:
                _LOGGER.warning("Atomberg auth failed: %s", err)
                errors["base"] = "invalid_auth"
            if tok is not None:
                await self.async_set_unique_id(f"{PROVIDER_ATOMBERG}_{api_key[:12]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Atomberg",
                    data={
                        CONF_PROVIDER: PROVIDER_ATOMBERG,
                        "api_key": api_key,
                        "refresh_token": ref_tok,
                        "access_token": tok["access_token"],
                        "local_devices": local_devices,
                    },
                )

        if discovered:
            lines = [
                f"• Atomberg Fan ({d['device_id']}) — {d['ip']}" + (f" ({d['series']})" if d.get("series") else "")
                for d in discovered
            ]
            summary = f"Auto-detected {len(discovered)} fan(s) on your Wi-Fi:\n" + "\n".join(lines)
        else:
            summary = "No fans responded to the LAN broadcast yet (you can still continue for Local Wi-Fi auto-detection or add Cloud credentials below)."

        return self.async_show_form(
            step_id="atomberg",
            data_schema=vol.Schema(
                {vol.Optional("api_key", default=""): str, vol.Optional("refresh_token", default=""): str}
            ),
            description_placeholders={"discovered_summary": summary},
            errors=errors,
        )

    # ------------------------------------------------------------------ 10. EvolvIoT

    async def async_step_evolviot(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = str(user_input["api_key"]).strip()
            try:
                ok = await async_evolviot_test_key(self.hass, api_key)
                if ok:
                    await self.async_set_unique_id(f"{PROVIDER_EVOLVIOT}_{api_key[:12]}")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="EvolvIoT",
                        data={CONF_PROVIDER: PROVIDER_EVOLVIOT, "api_key": api_key},
                    )
                errors["base"] = "invalid_auth"
            except Exception as err:
                _LOGGER.warning("EvolvIoT auth failed: %s", err)
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="evolviot",
            data_schema=vol.Schema({vol.Required("api_key"): str}),
            errors=errors,
        )

    # ------------------------------------------------------------------ 11. Panasonic MirAIe

    async def async_step_miraie(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            username = str(user_input["username"]).strip()
            password = str(user_input["password"])
            tok: dict[str, Any] | None = None
            try:
                tok = await async_miraie_login(self.hass, username, password)
            except Exception as err:
                _LOGGER.warning("MirAIe login failed: %s", err)
                errors["base"] = "invalid_auth"
            if tok is not None:
                await self.async_set_unique_id(f"{PROVIDER_MIRAIE}_{username.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Panasonic MirAIe",
                    data={
                        CONF_PROVIDER: PROVIDER_MIRAIE,
                        "username": username,
                        "password": password,
                        **tok,
                    },
                )
        return self.async_show_form(
            step_id="miraie",
            data_schema=vol.Schema({vol.Required("username"): str, vol.Required("password"): str}),
            errors=errors,
        )

    # ------------------------------------------------------------------ 12. Amazon Alexa & Fire TV

    async def async_step_alexa(self, user_input: dict[str, Any] | None = None):
        """Show 2 sign-in methods: 52-char 2FA Authenticator Key or Cookie-Editor."""
        return self.async_show_menu(
            step_id="alexa",
            menu_options=["alexa_password", "alexa_cookie"],
        )

    def _finish_alexa_entry(self, auth_data: dict[str, Any], password: str = ""):
        data = {
            CONF_PROVIDER: PROVIDER_ALEXA,
            "email": auth_data["email"],
            "password": password,
            "region": auth_data["region"],
            "otp_secret": auth_data.get("otp_secret") or "",
            "refresh_token": auth_data.get("refresh_token") or "",
            "csrf": auth_data.get("csrf") or "",
            "cookies": auth_data.get("cookies") or {},
        }
        if self._reauth_entry is not None:
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                data={**self._reauth_entry.data, **data},
            )
        return self.async_create_entry(
            title=f"Amazon Alexa ({auth_data['email']})",
            data=data,
        )

    async def async_step_alexa_cookie(self, user_input: dict[str, Any] | None = None):
        """Sign in with Amazon Cookie-Editor export or /ap/maplanding redirect URL (Passkey & 2FA safe)."""
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        if user_input is not None:
            raw_cookie = str(user_input.get("cookie_or_url") or "").strip()
            region = str(user_input.get("region") or "amazon.in").strip().lower()
            email = str(user_input.get("email") or "").strip().lower()
            try:
                auth_data = await async_alexa_login_with_cookie_or_url(self.hass, raw_cookie, region, email)
            except MsAlexaAuthError as err:
                _LOGGER.warning("Alexa cookie login failed: %s", err)
                errors["base"] = "alexa_auth_failed"
                detail = str(err)
            else:
                if self._reauth_entry is None:
                    await self.async_set_unique_id(f"{PROVIDER_ALEXA}_{auth_data['email']}_{auth_data['region']}")
                    self._abort_if_unique_id_configured()
                return self._finish_alexa_entry(auth_data)
        cookie_sel = (
            selector.TextSelector(selector.TextSelectorConfig(multiline=True))
            if selector is not None else str
        )
        return self.async_show_form(
            step_id="alexa_cookie",
            data_schema=vol.Schema({
                vol.Required("region", default=typed.get("region", "amazon.in")): vol.In(list(ALEXA_REGIONS)),
                vol.Optional("email", default=typed.get("email", "")): str,
                vol.Required("cookie_or_url"): cookie_sel,
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_alexa_password(self, user_input: dict[str, Any] | None = None):
        """Sign in with Amazon email, password, and 52-char 2FA Authenticator Secret Key (auto-renew)."""
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        if user_input is not None:
            email = str(user_input.get("email") or "").strip().lower()
            password = str(user_input.get("password") or "")
            region = str(user_input.get("region") or "amazon.in").strip().lower()
            otp_secret = str(user_input.get("otp_secret") or "").strip()
            try:
                auth_data = await async_alexa_verify_login(self.hass, email, password, region, otp_secret)
            except MsAlexaAuthError as err:
                _LOGGER.warning("Alexa password+2FA login failed: %s", err)
                errors["base"] = "alexa_auth_failed"
                detail = str(err)
            else:
                if self._reauth_entry is None:
                    await self.async_set_unique_id(f"{PROVIDER_ALEXA}_{auth_data['email']}_{auth_data['region']}")
                    self._abort_if_unique_id_configured()
                return self._finish_alexa_entry(auth_data, password=password)
        pw_sel = (
            selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
            if selector is not None else str
        )
        return self.async_show_form(
            step_id="alexa_password",
            data_schema=vol.Schema({
                vol.Required("email", default=typed.get("email", "")): str,
                vol.Required("password"): pw_sel,
                vol.Required("region", default=typed.get("region", "amazon.in")): vol.In(list(ALEXA_REGIONS)),
                vol.Required("otp_secret", default=typed.get("otp_secret", "")): str,
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    # ------------------------------------------------------------------ 13. Xiaomi Home (Mi Home / MIoT)

    async def async_step_xiaomi_home(self, user_input: dict[str, Any] | None = None):
        """Show Xiaomi sign-in methods: QR Code (instant, no redirect), Browser OAuth, Paste URL, or ID/Password."""
        return self.async_show_menu(
            step_id="xiaomi_home",
            menu_options=["xiaomi_qr", "xiaomi_browser_start", "xiaomi_browser_paste", "xiaomi_password", "xiaomi_token"],
        )

    async def async_step_xiaomi_browser_start(self, user_input: dict[str, Any] | None = None):
        """Launch official Xiaomi OAuth 2.0 browser sign-in page."""
        typed = user_input or {}
        if user_input is not None:
            region = str(user_input.get("region") or "in").strip().lower()
            go2rtc_url = str(user_input.get("go2rtc_url") or "").strip()
            base_url = ""
            try:
                from homeassistant.components.http import current_request

                req = current_request.get()
                if req is not None:
                    proto = (req.headers.get("X-Forwarded-Proto") or req.scheme or "https").split(",")[0].strip()
                    host = (req.headers.get("X-Forwarded-Host") or req.host or "").split(",")[0].strip()
                    if host:
                        base_url = f"{proto}://{host}"
            except Exception:
                pass
            if not base_url:
                base_url = str(
                    self.hass.config.external_url
                    or self.hass.config.internal_url
                    or "http://homeassistant.local:8123"
                )
            auth_url = register_oauth_session(self.hass, self.flow_id, region, base_url)
            sess = get_oauth_session(self.hass, self.flow_id) or {}
            self._pending["xiaomi_region"] = region
            self._pending["xiaomi_go2rtc"] = go2rtc_url
            self._pending["xiaomi_oauth_url"] = auth_url
            self._pending["xiaomi_redirect_uri"] = str(sess.get("redirect_uri") or "http://homeassistant.local:8123")
            self._pending["xiaomi_oauth_device_id"] = str(sess.get("device_id") or get_xiaomi_ha_device_id(self.hass, region))
            self._pending.pop("xiaomi_oauth_auth_data", None)
            self._pending.pop("xiaomi_oauth_error", None)
            self._xiaomi_oauth_task = None
            # Exact official XiaoMi/ha_xiaomi_home flow: keep dialog open on async_show_progress
            # while Xiaomi opens in a new tab and returns via http://homeassistant.local:8123/api/webhook/<id>.
            return await self.async_step_xiaomi_browser()
        return self.async_show_form(
            step_id="xiaomi_browser_start",
            data_schema=vol.Schema({
                vol.Required("region", default=typed.get("region", "in")): vol.In(XIAOMI_REGIONS),
                vol.Optional("go2rtc_url", default=typed.get("go2rtc_url", "")): str,
            }),
        )

    async def async_step_xiaomi_browser_auth(self, user_input: dict[str, Any] | None = None):
        """Unified browser sign-in + instant webhook / paste-URL completion for custom domains."""
        errors: dict[str, str] = {}
        detail = ""
        auth_url = str(self._pending.get("xiaomi_oauth_url") or "")
        region = str(self._pending.get("xiaomi_region") or "in").lower()
        go2rtc_url = str(self._pending.get("xiaomi_go2rtc") or "").strip()
        sess = get_oauth_session(self.hass, self.flow_id) or {}
        redirect_uri = str(sess.get("redirect_uri") or self._pending.get("xiaomi_redirect_uri") or "http://homeassistant.local:8123")
        oauth_dev_id = str(sess.get("device_id") or self._pending.get("xiaomi_oauth_device_id") or get_xiaomi_ha_device_id(self.hass, region))

        if user_input is not None:
            raw = str(user_input.get("redirect_url") or "").strip()
            code = str(sess.get("code") or "").strip()
            if raw:
                from urllib.parse import parse_qs, urlsplit

                parsed = urlsplit(raw)
                qs = parse_qs(parsed.query)
                extracted = (qs.get("code") or [""])[0].strip() or (raw if "http" not in raw and len(raw) > 8 else "")
                if extracted:
                    code = extracted
                if parsed.scheme and parsed.netloc and parsed.path:
                    redirect_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if not code:
                errors["base"] = "xiaomi_auth_failed"
                detail = (
                    "Sign-in code not received yet. Click **Open Official Xiaomi Sign-In Page** above, finish signing in, "
                    "then copy the redirected `http://homeassistant.local:8123/api/webhook/...?code=...` URL from your browser address bar and paste it below."
                )
            else:
                try:
                    auth_data = await async_exchange_oauth_code(
                        self.hass,
                        code=code,
                        redirect_uri=redirect_uri,
                        region=region,
                        oauth_device_id=oauth_dev_id,
                    )
                except Exception as err:
                    _LOGGER.warning("Xiaomi OAuth token exchange failed: %s", err)
                    # Mint a fresh authorization link so the user doesn't retry a consumed single-use code
                    pop_oauth_session(self.hass, self.flow_id)
                    auth_url = register_oauth_session(
                        self.hass, self.flow_id, region, str(sess.get("active_base_url") or "")
                    )
                    new_sess = get_oauth_session(self.hass, self.flow_id) or {}
                    self._pending["xiaomi_oauth_url"] = auth_url
                    self._pending["xiaomi_redirect_uri"] = str(new_sess.get("redirect_uri") or redirect_uri)
                    self._pending["xiaomi_oauth_device_id"] = str(new_sess.get("device_id") or oauth_dev_id)
                    errors["base"] = "xiaomi_auth_failed"
                    detail = f"Xiaomi OAuth exchange failed ({err}). Each code works once — click the fresh Xiaomi Sign-In link above and paste the new URL."
                else:
                    pop_oauth_session(self.hass, self.flow_id)
                    if self._reauth_entry is None:
                        await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                        self._abort_if_unique_id_configured()
                    return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)

        return self.async_show_form(
            step_id="xiaomi_browser_auth",
            data_schema=vol.Schema({vol.Optional("redirect_url", default=""): str}),
            description_placeholders={"auth_url": auth_url, "error_detail": detail},
            errors=errors,
        )

    async def _await_xiaomi_oauth_async(self) -> None:
        """Background task matching official XiaoMi/ha_xiaomi_home: wait for webhook code, then exchange token."""
        sess = get_oauth_session(self.hass, self.flow_id)
        if not sess:
            raise RuntimeError("Xiaomi sign-in session expired. Please try again.")
        fut = sess.get("fut_oauth_code")
        if fut is None:
            raise RuntimeError("Xiaomi sign-in listener missing. Please try again.")
        code = await fut
        if not code:
            raise RuntimeError("Xiaomi did not return an authorization code.")
        region = str(self._pending.get("xiaomi_region") or sess.get("region") or "in").lower()
        redirect_uri = str(sess.get("redirect_uri") or self._pending.get("xiaomi_redirect_uri") or "http://homeassistant.local:8123")
        oauth_dev_id = str(sess.get("device_id") or self._pending.get("xiaomi_oauth_device_id") or get_xiaomi_ha_device_id(self.hass, region))
        auth_data = await async_exchange_oauth_code(
            self.hass,
            code=str(code).strip(),
            redirect_uri=redirect_uri,
            region=region,
            oauth_device_id=oauth_dev_id,
        )
        self._pending["xiaomi_oauth_auth_data"] = auth_data

    async def async_step_xiaomi_browser(self, user_input: dict[str, Any] | None = None):
        """Show progress spinner with clickable official Xiaomi login link (exact official pattern)."""
        auth_url = str(self._pending.get("xiaomi_oauth_url") or "")
        task = getattr(self, "_xiaomi_oauth_task", None)
        if task is None:
            task = self.hass.async_create_task(self._await_xiaomi_oauth_async())
            self._xiaomi_oauth_task = task
        if task.done():
            self._xiaomi_oauth_task = None
            err = task.exception()
            if err is not None:
                _LOGGER.warning("Xiaomi OAuth progress task failed: %s", err)
                self._pending["xiaomi_oauth_error"] = str(err)
                pop_oauth_session(self.hass, self.flow_id)
            return self.async_show_progress_done(next_step_id="xiaomi_browser_done")
        return self.async_show_progress(
            step_id="xiaomi_browser",
            progress_action="xiaomi_oauth",
            description_placeholders={
                "link_left": f'<a href="{auth_url}" target="_blank" rel="noopener noreferrer">',
                "link_right": "</a>",
            },
            progress_task=task,
        )

    async def async_step_xiaomi_browser_done(self, user_input: dict[str, Any] | None = None):
        sess = pop_oauth_session(self.hass, self.flow_id)
        go2rtc_url = str(self._pending.get("xiaomi_go2rtc") or "").strip()
        auth_data = self._pending.pop("xiaomi_oauth_auth_data", None)
        oauth_err = str(self._pending.pop("xiaomi_oauth_error", "") or "")

        if auth_data:
            if self._reauth_entry is None:
                await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                self._abort_if_unique_id_configured()
            return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)

        region = str(self._pending.get("xiaomi_region") or (sess or {}).get("region") or "in").lower()
        redirect_uri = str((sess or {}).get("redirect_uri") or self._pending.get("xiaomi_redirect_uri") or "http://homeassistant.local:8123")
        oauth_dev_id = str((sess or {}).get("device_id") or self._pending.get("xiaomi_oauth_device_id") or get_xiaomi_ha_device_id(self.hass, region))
        self._pending["xiaomi_redirect_uri"] = redirect_uri
        self._pending["xiaomi_oauth_device_id"] = oauth_dev_id
        code = str((sess or {}).get("code") or "").strip()
        if not code:
            return await self.async_step_xiaomi_browser_paste(
                error_detail=oauth_err or "Browser sign-in did not complete automatically. Paste the redirected URL or use Scan QR Code."
            )
        try:
            auth_data = await async_exchange_oauth_code(
                self.hass,
                code=code,
                redirect_uri=redirect_uri,
                region=region,
                oauth_device_id=oauth_dev_id,
            )
        except Exception as err:
            _LOGGER.warning("Xiaomi OAuth token exchange failed: %s", err)
            return await self.async_step_xiaomi_browser_paste(
                error_detail=f"OAuth exchange failed ({err}). Paste a fresh redirect URL or use Scan QR Code."
            )
        if self._reauth_entry is None:
            await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
            self._abort_if_unique_id_configured()
        return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)

    async def async_step_xiaomi_browser_paste(
        self,
        user_input: dict[str, Any] | None = None,
        error_detail: str = "",
    ):
        """Fallback when accessing HA via a custom domain (e.g. redmi.dostified.com): paste the redirected URL."""
        errors: dict[str, str] = {}
        detail = error_detail
        region = str(self._pending.get("xiaomi_region") or "in").lower()
        go2rtc_url = str(self._pending.get("xiaomi_go2rtc") or "").strip()
        redirect_uri = str(self._pending.get("xiaomi_redirect_uri") or "http://homeassistant.local:8123")
        if user_input is not None:
            raw = str(user_input.get("redirect_url") or "").strip()
            from urllib.parse import parse_qs, urlsplit

            parsed = urlsplit(raw)
            qs = parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0].strip() or (raw if "http" not in raw and len(raw) > 8 else "")
            if parsed.scheme and parsed.netloc and parsed.path:
                redirect_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if user_input.get("region"):
                region = str(user_input["region"]).strip().lower()
            oauth_dev_id = str(self._pending.get("xiaomi_oauth_device_id") or get_xiaomi_ha_device_id(self.hass, region))
            if not code:
                errors["base"] = "xiaomi_auth_failed"
                detail = "Could not find ?code=... in the pasted URL. Copy the entire URL from your browser address bar."
            else:
                try:
                    auth_data = await async_exchange_oauth_code(
                        self.hass,
                        code=code,
                        redirect_uri=redirect_uri,
                        region=region,
                        oauth_device_id=oauth_dev_id,
                    )
                except Exception as err:
                    errors["base"] = "xiaomi_auth_failed"
                    detail = f"Xiaomi OAuth exchange failed: {err} (note: each ?code=... works only once — generate a fresh link if already used)."
                else:
                    if self._reauth_entry is None:
                        await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                        self._abort_if_unique_id_configured()
                    return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)
        return self.async_show_form(
            step_id="xiaomi_browser_paste",
            data_schema=vol.Schema({
                vol.Required("redirect_url"): str,
                vol.Required("region", default=region): vol.In(XIAOMI_REGIONS),
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_xiaomi_qr(self, user_input: dict[str, Any] | None = None):
        """QR Code sign-in (scan with Xiaomi Home / Mi Home app)."""
        errors: dict[str, str] = {}
        detail = ""
        region = str((user_input or {}).get("region") or self._pending.get("xiaomi_region") or "in").lower()
        go2rtc_url = str((user_input or {}).get("go2rtc_url") or self._pending.get("xiaomi_go2rtc") or "").strip()
        need_new = "xiaomi_qr" not in self._pending

        if user_input is not None and not need_new:
            try:
                auth_data = await async_xiaomi_poll_qr(self.hass, self._pending["xiaomi_qr"])
            except XiaomiAuthError as err:
                errors["base"] = "xiaomi_auth_failed"
                detail = str(err)
                need_new = True
            else:
                if auth_data is not None:
                    if self._reauth_entry is None:
                        await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                        self._abort_if_unique_id_configured()
                    return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)
                errors["base"] = "qr_pending"
                detail = "Waiting for approval in Xiaomi Home / Mi Home app. Tap Confirm on your phone, then click Submit."

        if need_new:
            try:
                challenge = await async_xiaomi_create_qr(self.hass, region)
                self._pending["xiaomi_qr"] = challenge
                self._pending["xiaomi_region"] = region
                self._pending["xiaomi_go2rtc"] = go2rtc_url
            except XiaomiAuthError as err:
                errors["base"] = "xiaomi_auth_failed"
                detail = str(err)
                return self.async_abort(reason="cannot_connect")

        qr_url = str((self._pending.get("xiaomi_qr") or {}).get("login_url") or "")
        qr_field = (
            selector.QrCodeSelector(
                config=selector.QrCodeSelectorConfig(
                    data=qr_url,
                    scale=6,
                    error_correction_level=selector.QrErrorCorrectionLevel.MEDIUM,
                )
            )
            if _HAS_QR_SELECTOR and qr_url
            else str
        )
        return self.async_show_form(
            step_id="xiaomi_qr",
            data_schema=vol.Schema({
                vol.Optional("qr_code"): qr_field,
                vol.Required("region", default=region): vol.In(XIAOMI_REGIONS),
                vol.Optional("go2rtc_url", default=go2rtc_url): str,
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    def _finish_xiaomi_entry(self, auth_data: dict[str, str], password: str = "", go2rtc_url: str = ""):
        data = {
            CONF_PROVIDER: PROVIDER_XIAOMI,
            **auth_data,
            "password": password,
            "go2rtc_url": go2rtc_url.strip(),
        }
        if self._reauth_entry is not None:
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                data={**self._reauth_entry.data, **data},
            )
        return self.async_create_entry(
            title=f"Xiaomi Home ({auth_data.get('region', 'in').upper()} • {auth_data.get('username', auth_data['user_id'])})",
            data=data,
        )

    async def async_step_xiaomi_password(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        if user_input is not None:
            username = str(user_input.get("username") or "").strip()
            password = str(user_input.get("password") or "")
            region = str(user_input.get("region") or "in").strip().lower()
            go2rtc_url = str(user_input.get("go2rtc_url") or "").strip()
            try:
                auth_data = await async_xiaomi_login(self.hass, username, password, region)
            except XiaomiAuthError as err:
                _LOGGER.warning("Xiaomi password login failed: %s", err)
                errors["base"] = "xiaomi_auth_failed"
                detail = str(err)
            else:
                if self._reauth_entry is None:
                    await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                    self._abort_if_unique_id_configured()
                return self._finish_xiaomi_entry(auth_data, password=password, go2rtc_url=go2rtc_url)
        pw_sel = (
            selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
            if selector is not None else str
        )
        return self.async_show_form(
            step_id="xiaomi_password",
            data_schema=vol.Schema({
                vol.Required("username", default=typed.get("username", "")): str,
                vol.Required("password"): pw_sel,
                vol.Required("region", default=typed.get("region", "in")): vol.In(XIAOMI_REGIONS),
                vol.Optional("go2rtc_url", default=typed.get("go2rtc_url", "")): str,
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_xiaomi_token(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        if user_input is not None:
            raw = str(user_input.get("token_json") or "").strip()
            region = str(user_input.get("region") or "in").strip().lower()
            go2rtc_url = str(user_input.get("go2rtc_url") or "").strip()
            try:
                auth_data = parse_xiaomi_token_input(raw, default_region=region)
            except XiaomiAuthError as err:
                errors["base"] = "xiaomi_auth_failed"
                detail = str(err)
            else:
                if self._reauth_entry is None:
                    await self.async_set_unique_id(f"{PROVIDER_XIAOMI}_{auth_data['user_id']}_{auth_data['region']}")
                    self._abort_if_unique_id_configured()
                return self._finish_xiaomi_entry(auth_data, go2rtc_url=go2rtc_url)
        txt_sel = (
            selector.TextSelector(selector.TextSelectorConfig(multiline=True))
            if selector is not None else str
        )
        return self.async_show_form(
            step_id="xiaomi_token",
            data_schema=vol.Schema({
                vol.Required("region", default=typed.get("region", "in")): vol.In(XIAOMI_REGIONS),
                vol.Required("token_json"): txt_sel,
                vol.Optional("go2rtc_url", default=typed.get("go2rtc_url", "")): str,
            }),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> MsSmartHomeOptionsFlow:
        """Return the options flow allowing per-device enable/disable in Home Assistant."""
        flow = MsSmartHomeOptionsFlow()
        flow._entry = config_entry
        return flow


class MsSmartHomeOptionsFlow(SyncOptionSteps, config_entries.OptionsFlow):
    """Per-integration device visibility manager (hide/enable individual devices)."""

    _entry: config_entries.ConfigEntry | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        entry = getattr(self, "config_entry", None) or self._entry
        assert entry is not None
        if entry.data.get(CONF_PROVIDER) in (PROVIDER_EZVIZ, PROVIDER_TAPO):
            return self.async_show_menu(step_id="init", menu_options=["camera_login", "devices"])
        if entry.data.get(CONF_PROVIDER) == PROVIDER_RTSP:
            return self.async_show_menu(step_id="init", menu_options=["camera_address", "devices"])
        if entry.data.get(CONF_PROVIDER) == PROVIDER_HA_SYNC:
            return self._sync_menu()
        return await self.async_step_devices(user_input)

    async def async_step_camera_address(self, user_input: dict[str, Any] | None = None):
        """New address or login for a local camera; it stays the same camera in Home Assistant and HomeKit."""
        entry = getattr(self, "config_entry", None) or self._entry
        assert entry is not None
        errors: dict[str, str] = {}
        detail = ""
        typed = user_input or {}
        if user_input is not None:
            url = str(user_input["rtsp_url"]).strip()
            user = str(user_input.get("username", "")).strip()
            password = str(user_input.get("password", "")) or str(entry.data.get("password", ""))
            channel = int(entry.data.get("channel") or 1)
            if "***" in url and (addr := parse_address(url)):  # The saved address holds a login that is not shown.
                url = with_host(str(entry.data.get("rtsp_url", "")), addr.host)
            try:
                found = await self.hass.async_add_executor_job(resolve_stream_url, url, user, password, channel)
            except CameraError as err:
                if addr := parse_address(embed_credentials(url)):
                    err = await async_explain_unreachable(self.hass, err, addr.connect_host)
                errors["base"], detail = err.key, str(err)
            else:
                # Without the old hardware address: this may be a replacement camera.
                data = {k: v for k, v in entry.data.items() if k != "mac"}
                self.hass.config_entries.async_update_entry(
                    entry, data={**data, "rtsp_url": found, "username": user, "password": password}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(title="", data=dict(entry.options))
        return self.async_show_form(
            step_id="camera_address",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "rtsp_url", default=typed.get("rtsp_url") or without_login(str(entry.data.get("rtsp_url", "")))
                    ): str,
                    vol.Optional("username", default=typed.get("username", str(entry.data.get("username", "")))): str,
                    vol.Optional("password", default=""): str,
                }
            ),
            description_placeholders={"error_detail": detail},
            errors=errors,
        )

    async def async_step_camera_login(self, user_input: dict[str, Any] | None = None):
        """Login for the local video: per device for EZVIZ / Hikvision, one Camera Account for Tapo."""
        entry = getattr(self, "config_entry", None) or self._entry
        assert entry is not None
        logins = dict(entry.options.get("camera_logins") or {})
        ezviz = entry.data.get(CONF_PROVIDER) == PROVIDER_EZVIZ
        cameras: dict[str, str] = {}
        if ezviz:
            coordinator = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
            for dev in (coordinator.devices if coordinator else {}).values():
                serial = str(dev.controls["camera"].attributes["serial"])
                cameras.setdefault(serial, f"{dev.model} ({serial})" if dev.model else serial)
            if not cameras:
                return self.async_abort(reason="no_cameras")
        if user_input is not None:
            logins[user_input.get("camera", "all")] = {
                "username": str(user_input["username"]).strip(),
                "password": str(user_input["password"]),
            }
            return self.async_create_entry(title="", data={**entry.options, "camera_logins": logins})
        fields: dict[Any, Any] = {}
        if ezviz:
            fields[vol.Required("camera", default=next(iter(cameras)))] = vol.In(cameras)
        fields[vol.Required("username", default="admin" if ezviz else vol.UNDEFINED)] = str
        fields[vol.Required("password")] = (
            selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
            if selector is not None else str
        )
        return self.async_show_form(step_id="camera_login", data_schema=vol.Schema(fields))

    async def async_step_devices(self, user_input: dict[str, Any] | None = None):
        entry = getattr(self, "config_entry", None) or self._entry
        assert entry is not None
        coordinator = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)

        device_names: dict[str, str] = {
            str(k): str(v) for k, v in (entry.options.get("device_names") or {}).items()
        }
        if coordinator is not None:
            for dev_id, dev in coordinator.devices.items():
                device_names[str(dev_id)] = str(dev.name or dev_id)

        disabled_prev = {str(x) for x in (entry.options.get("disabled_devices") or [])}
        all_ids = sorted(device_names.keys(), key=lambda d: device_names[d].lower())
        enabled_default = [did for did in all_ids if did not in disabled_prev]

        if user_input is not None:
            enabled_now = {str(x) for x in (user_input.get("enabled_devices") or [])}
            disabled_now = [did for did in all_ids if did not in enabled_now]
            return self.async_create_entry(
                title="",
                data={
                    **entry.options,
                    "enabled_devices": sorted(enabled_now),
                    "disabled_devices": disabled_now,
                    "device_names": device_names,
                },
            )

        if not all_ids:
            return self.async_show_form(
                step_id="devices",
                data_schema=vol.Schema({}),
                description_placeholders={"account": str(entry.data.get("email") or entry.data.get("phone") or entry.data.get("identifier") or entry.data.get("username") or entry.data.get("user_code") or "—")},
            )

        if selector is not None and hasattr(selector, "SelectSelector"):
            field_schema: Any = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=did, label=device_names[did])
                        for did in all_ids
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
            schema = vol.Schema(
                {vol.Optional("enabled_devices", default=enabled_default): field_schema}
            )
        else:
            schema = vol.Schema(
                {vol.Optional("enabled_devices", default=enabled_default): list}
            )

        acct = str(
            entry.data.get("email")
            or entry.data.get("phone")
            or entry.data.get("identifier")
            or entry.data.get("username")
            or entry.data.get("user_code")
            or "—"
        )
        return self.async_show_form(
            step_id="devices",
            data_schema=schema,
            description_placeholders={"account": acct},
        )
