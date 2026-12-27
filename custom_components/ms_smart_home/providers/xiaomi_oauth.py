"""Official Xiaomi OAuth 2.0 browser sign-in matching ``XiaoMi/ha_xiaomi_home``.

Xiaomi's public Home Assistant OAuth app (``client_id=2882303761520251711``) strictly
whitelists ``http://homeassistant.local:8123/api/webhook/...`` as its ``redirect_uri``.
Using any custom domain (like ``https://redmi.dostified.com/api/ms_smart_home/...``) makes
Xiaomi reject the authorize request with a "wrong URL" error.

Key contract details verified against ``XiaoMi/ha_xiaomi_home`` (``miot_cloud.py``):
- Regional OAuth host MUST be queried FIRST (India ``in`` -> ``i2.ha.api.io.mi.com``; China ``cn`` -> ``ha.api.io.mi.com``)
  so single-use authorization codes are never burned against the wrong region.
- ``client_id`` inside ``get_token``'s JSON ``data`` parameter MUST be an integer (``2882303761520251711``)
  and include the matching ``device_id`` (``ha.<32-char-hex>``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientTimeout, web
from aiohttp.hdrs import METH_GET
from homeassistant.components import webhook as ha_webhook
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_OAUTH_VIEW = "ms_smart_home_xiaomi_oauth_view"
DATA_OAUTH_SESSIONS = "ms_smart_home_xiaomi_oauth_sessions"
OAUTH_PATH = "/api/ms_smart_home/xiaomi_oauth"
# Official Xiaomi Home Assistant public OAuth app ID & registered redirect origin
XIAOMI_OAUTH_CLIENT_ID = "2882303761520251711"
XIAOMI_OAUTH_CLIENT_ID_INT = 2882303761520251711
OFFICIAL_REDIRECT_BASE = "http://homeassistant.local:8123"
_OAUTH_TOKEN_URL_CN = "https://ha.api.io.mi.com/app/v2/ha/oauth/get_token"
_OAUTH_REGION_MAP = {
    "in": "i2",
    "i2": "i2",
    "sg": "sg",
    "de": "de",
    "us": "us",
    "ru": "ru",
}


def get_xiaomi_ha_device_id(hass: HomeAssistant, region: str = "in") -> str:
    """Build a deterministic ``ha.<32-hex>`` OAuth client device_id for this HA instance."""
    seed = f"{hass.config.config_dir}.{region.lower()}"
    return f"ha.{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]}"


def _token_urls_for_region(region: str) -> list[str]:
    reg = (region or "in").strip().lower()
    if reg == "cn":
        return [_OAUTH_TOKEN_URL_CN, "https://sg.ha.api.io.mi.com/app/v2/ha/oauth/get_token"]
    prefix = _OAUTH_REGION_MAP.get(reg, "i2")
    regional = f"https://{prefix}.ha.api.io.mi.com/app/v2/ha/oauth/get_token"
    # Always query the selected regional host FIRST so single-use codes aren't consumed by cn!
    return list(dict.fromkeys([regional, _OAUTH_TOKEN_URL_CN]))


async def _fetch_xiaomi_profile_nick(hass: HomeAssistant, access_token: str, ua: str) -> str:
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            "https://open.account.xiaomi.com/user/profile",
            params={"clientId": XIAOMI_OAUTH_CLIENT_ID, "token": access_token},
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": ua},
            timeout=ClientTimeout(total=12),
        ) as resp:
            body = await resp.json(content_type=None)
        if isinstance(body, dict) and body.get("code") == 0 and isinstance(body.get("data"), dict):
            nick = str(body["data"].get("miliaoNick") or body["data"].get("unionId") or "").strip()
            if nick:
                return nick
    except Exception as err:
        _LOGGER.debug("Xiaomi user/profile lookup skipped: %s", err)
    return ""


async def async_exchange_oauth_code(
    hass: HomeAssistant,
    code: str,
    redirect_uri: str,
    region: str = "in",
    oauth_device_id: str = "",
) -> dict[str, Any]:
    """Exchange Xiaomi OAuth authorization code for ``access_token`` / ``refresh_token``."""
    reg = (region or "in").strip().lower()
    dev_id = oauth_device_id or get_xiaomi_ha_device_id(hass, reg)
    ua = f"ha_xiaomi_home/0.4.5 client/{dev_id}"
    req_headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": ua,
    }
    session = async_get_clientsession(hass)
    clean_code = code.strip()
    redirect_candidates = list(dict.fromkeys([redirect_uri, OFFICIAL_REDIRECT_BASE]))
    last_err = "Could not exchange Xiaomi OAuth code for token."

    for url in _token_urls_for_region(reg):
        for r_uri in redirect_candidates:
            data_payload = {
                "client_id": XIAOMI_OAUTH_CLIENT_ID_INT,
                "redirect_uri": r_uri,
                "code": clean_code,
                "device_id": dev_id,
            }
            try:
                async with session.get(
                    url,
                    params={"data": json.dumps(data_payload)},
                    headers=req_headers,
                    timeout=ClientTimeout(total=20),
                ) as resp:
                    body = await resp.json(content_type=None)
                result = body.get("result") if isinstance(body, dict) else None
                if isinstance(body, dict) and body.get("code") == 0 and isinstance(result, dict) and result.get("access_token"):
                    acc = str(result["access_token"])
                    ref = str(result.get("refresh_token") or "")
                    uid = str(result.get("union_id") or result.get("open_id") or result.get("user_id") or "xiaomi")
                    nick = await _fetch_xiaomi_profile_nick(hass, acc, ua)
                    return {
                        "access_token": acc,
                        "refresh_token": ref,
                        "user_id": uid,
                        "username": nick or uid,
                        "region": reg,
                        "device_id": dev_id,
                        "redirect_uri": r_uri,
                        "auth_type": "oauth",
                    }
                if isinstance(result, dict) and result.get("error_description"):
                    err_code = result.get("error")
                    last_err = f"{result['error_description']} (code {err_code})"
                    # Code 96013 = invalid/already-used authorization code; try alternate redirect_uri only if mismatch
                    if err_code == 96013 and r_uri == redirect_uri:
                        continue
                else:
                    last_err = str((body or {}).get("description") or (body or {}).get("message") or f"HTTP {resp.status}")
            except Exception as exc:
                last_err = str(exc)
    raise RuntimeError(last_err)


async def async_refresh_oauth_token(
    hass: HomeAssistant,
    refresh_token: str,
    region: str = "in",
    redirect_uri: str = OFFICIAL_REDIRECT_BASE,
    oauth_device_id: str = "",
) -> dict[str, str] | None:
    """Refresh an expired Xiaomi OAuth ``access_token`` using ``refresh_token``."""
    clean_ref = (refresh_token or "").strip()
    if not clean_ref:
        return None
    reg = (region or "in").strip().lower()
    dev_id = oauth_device_id or get_xiaomi_ha_device_id(hass, reg)
    ua = f"ha_xiaomi_home/0.4.5 client/{dev_id}"
    session = async_get_clientsession(hass)
    for url in _token_urls_for_region(reg):
        for r_uri in dict.fromkeys([redirect_uri or OFFICIAL_REDIRECT_BASE, OFFICIAL_REDIRECT_BASE]):
            data_payload = {
                "client_id": XIAOMI_OAUTH_CLIENT_ID_INT,
                "redirect_uri": r_uri,
                "refresh_token": clean_ref,
            }
            try:
                async with session.get(
                    url,
                    params={"data": json.dumps(data_payload)},
                    headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": ua},
                    timeout=ClientTimeout(total=20),
                ) as resp:
                    body = await resp.json(content_type=None)
                result = body.get("result") if isinstance(body, dict) else None
                if isinstance(body, dict) and body.get("code") == 0 and isinstance(result, dict) and result.get("access_token"):
                    return {
                        "access_token": str(result["access_token"]),
                        "refresh_token": str(result.get("refresh_token") or clean_ref),
                    }
            except Exception as exc:
                _LOGGER.debug("Xiaomi OAuth token refresh failed on %s: %s", url, exc)
    return None


def _ensure_fallback_view(hass: HomeAssistant) -> None:
    if DATA_OAUTH_VIEW not in hass.data:
        hass.data[DATA_OAUTH_VIEW] = True
        hass.http.register_view(XiaomiOAuthCallbackView(hass))


def _make_webhook_handler(hass: HomeAssistant, flow_id: str):
    async def _handle(hass_obj: HomeAssistant, webhook_id: str, request: web.Request) -> web.Response:
        return await _process_callback(hass_obj, flow_id, request)

    return _handle


async def _process_callback(hass: HomeAssistant, flow_id: str, request: web.Request) -> web.Response:
    session = hass.data.get(DATA_OAUTH_SESSIONS, {}).get(flow_id)
    if session is None:
        return web.Response(
            text=_html(
                "Session Expired",
                "This Xiaomi sign-in link has expired. Close this tab, return to Home Assistant, and try again.",
            ),
            content_type="text/html",
            status=404,
        )
    code = str(request.query.get("code") or "").strip()
    recv_state = str(request.query.get("state") or "").strip()
    expected_state = str(session.get("state") or "").strip()
    err = str(request.query.get("error_description") or request.query.get("error") or "").strip()
    if not code:
        session["error"] = err or "Xiaomi did not return an authorization code."
        fut: asyncio.Future[str] | None = session.get("fut_oauth_code")
        if fut is not None and not fut.done():
            fut.set_exception(RuntimeError(session["error"]))
        return web.Response(
            text=_html("Sign-In Not Completed", session["error"]),
            content_type="text/html",
            status=400,
        )
    if expected_state and recv_state and recv_state != expected_state:
        msg = "Invalid OAuth state received from Xiaomi. Close this tab and try again."
        session["error"] = msg
        fut_err: asyncio.Future[str] | None = session.get("fut_oauth_code")
        if fut_err is not None and not fut_err.done():
            fut_err.set_exception(RuntimeError(msg))
        return web.Response(
            text=_html("Sign-In Failed", msg),
            content_type="text/html",
            status=400,
        )
    session["code"] = code
    session["done"] = True
    _LOGGER.info("Xiaomi OAuth webhook received authorization code for flow %s", flow_id)

    # Exact official XiaoMi/ha_xiaomi_home pattern: resolve the Future awaited by async_show_progress.
    fut_ok: asyncio.Future[str] | None = session.get("fut_oauth_code")
    if fut_ok is not None and not fut_ok.done():
        fut_ok.set_result(code)

    return web.Response(
        text=_html(
            "Xiaomi Sign-In Successful!",
            "You can close this tab now and return to Home Assistant — setup will finish automatically.",
        ),
        content_type="text/html",
    )


def register_oauth_session(
    hass: HomeAssistant,
    flow_id: str,
    region: str,
    base_url: str = "",
) -> str:
    """Register an official-format webhook + Future and return the Xiaomi OAuth2 authorize URL."""
    _ensure_fallback_view(hass)
    pop_oauth_session(hass, flow_id)
    reg = (region or "in").strip().lower()
    dev_id = get_xiaomi_ha_device_id(hass, reg)
    # Match official XiaoMi/ha_xiaomi_home state format
    state = hashlib.sha1(f"d={dev_id}".encode("utf-8")).hexdigest()
    webhook_id = str(secrets.randbits(64))
    webhook_path = ha_webhook.async_generate_path(webhook_id=webhook_id)
    try:
        ha_webhook.async_register(
            hass,
            DOMAIN,
            "MS Smart Home Xiaomi OAuth",
            webhook_id,
            _make_webhook_handler(hass, flow_id),
            allowed_methods=(METH_GET,),
        )
        _LOGGER.info("Registered Xiaomi OAuth webhook %s for flow %s", webhook_path, flow_id)
    except Exception as exc:
        _LOGGER.warning("Could not register Xiaomi OAuth webhook %s: %s", webhook_id, exc)

    # Exact redirect_uri pattern whitelisted by Xiaomi for client_id 2882303761520251711
    redirect_uri = f"{OFFICIAL_REDIRECT_BASE}{webhook_path}"
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    sessions = hass.data.setdefault(DATA_OAUTH_SESSIONS, {})
    sessions[flow_id] = {
        "flow_id": flow_id,
        "region": reg,
        "device_id": dev_id,
        "state": state,
        "webhook_id": webhook_id,
        "redirect_uri": redirect_uri,
        "active_base_url": base_url.rstrip("/") if base_url else "",
        "fut_oauth_code": fut,
        "done": False,
        "code": "",
        "error": "",
    }
    query = urlencode(
        {
            "redirect_uri": redirect_uri,
            "client_id": XIAOMI_OAUTH_CLIENT_ID_INT,
            "response_type": "code",
            "device_id": dev_id,
            "state": state,
            "skip_confirm": False,
            "_locale": "en_US",
        }
    )
    return f"https://account.xiaomi.com/oauth2/authorize?{query}"


def get_oauth_session(hass: HomeAssistant, flow_id: str) -> dict[str, Any] | None:
    return hass.data.get(DATA_OAUTH_SESSIONS, {}).get(flow_id)


def pop_oauth_session(hass: HomeAssistant, flow_id: str) -> dict[str, Any] | None:
    session = hass.data.get(DATA_OAUTH_SESSIONS, {}).pop(flow_id, None)
    if session:
        fut: asyncio.Future[str] | None = session.get("fut_oauth_code")
        if fut is not None and not fut.done():
            fut.cancel()
        if session.get("webhook_id"):
            try:
                ha_webhook.async_unregister(hass, str(session["webhook_id"]))
            except Exception:
                pass
    return session


class XiaomiOAuthCallbackView(HomeAssistantView):
    """Fallback callback endpoint at ``/api/ms_smart_home/xiaomi_oauth/{flow_id}``."""

    url = f"{OAUTH_PATH}/{{flow_id}}"
    name = "api:ms_smart_home:xiaomi_oauth"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, flow_id: str) -> web.Response:
        return await _process_callback(self._hass, flow_id, request)


def _html(title: str, msg: str, auto_close: bool = False, return_url: str = "") -> str:
    btn = (
        f"<p style='margin-top:20px'><a href='{return_url}' "
        f"style='display:inline-block;background:#0284c7;color:#fff;text-decoration:none;"
        f"padding:10px 18px;border-radius:10px;font-weight:600'>Return to Home Assistant</a></p>"
        if return_url
        else ""
    )
    if auto_close:
        nav = f"else if('{return_url}'){{window.location.href='{return_url}';}}" if return_url else ""
        js = (
            "<script>setTimeout(function(){"
            "if(window.opener){try{window.close();}catch(e){}}"
            f"{nav}"
            "}, 900);</script>"
        )
    else:
        js = ""
    return (
        f"<!doctype html><html><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{title}</title></head>"
        f"<body style='font-family:system-ui;background:#0f172a;color:#f8fafc;display:flex;"
        f"align-items:center;justify-content:center;min-height:100vh;margin:0'>"
        f"<div style='background:#1e293b;border:1px solid #334155;border-radius:16px;padding:28px;"
        f"max-width:420px;text-align:center'><h2>{title}</h2><p style='color:#cbd5e1'>{msg}</p>{btn}</div>"
        f"{js}</body></html>"
    )
