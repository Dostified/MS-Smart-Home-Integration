"""Official Xiaomi OAuth 2.0 browser sign-in matching ``XiaoMi/ha_xiaomi_home``.

Xiaomi's public Home Assistant OAuth app (``client_id=2882303761520251711``) strictly
whitelists ``http://homeassistant.local:8123/api/webhook/...`` as its ``redirect_uri``.
Using any custom domain (like ``https://redmi.dostified.com/api/ms_smart_home/...``) makes
Xiaomi reject the request with a "wrong URL" error.

This module registers a Home Assistant webhook matching that exact official format and
also keeps a fallback endpoint at ``/api/ms_smart_home/xiaomi_oauth/{flow_id}``.
"""

from __future__ import annotations

import json
import logging
import secrets
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientTimeout, web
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
OFFICIAL_REDIRECT_BASE = "http://homeassistant.local:8123"
_OAUTH_TOKEN_URL = "https://ha.api.io.mi.com/app/v2/ha/oauth/get_token"
_OAUTH_REGION_MAP = {
    "in": "i2",
    "i2": "i2",
    "sg": "sg",
    "de": "de",
    "us": "us",
    "ru": "ru",
}


async def async_exchange_oauth_code(
    hass: HomeAssistant,
    code: str,
    redirect_uri: str,
    region: str = "in",
) -> dict[str, Any]:
    """Exchange Xiaomi OAuth authorization code for ``access_token`` / ``refresh_token``."""
    data = {
        "client_id": XIAOMI_OAUTH_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "code": code.strip(),
    }
    session = async_get_clientsession(hass)
    host_prefix = _OAUTH_REGION_MAP.get((region or "in").lower())
    region_host = (
        f"https://{host_prefix}.ha.api.io.mi.com/app/v2/ha/oauth/get_token"
        if host_prefix
        else _OAUTH_TOKEN_URL
    )
    req_headers = {
        "content-type": "application/x-www-form-urlencoded",
        "X-Client-BizId": "haapi",
        "X-Client-AppId": XIAOMI_OAUTH_CLIENT_ID,
    }
    last_err = "Could not exchange Xiaomi OAuth code for token."
    for url in dict.fromkeys([_OAUTH_TOKEN_URL, region_host]):
        try:
            async with session.get(
                url,
                params={"data": json.dumps(data)},
                headers=req_headers,
                timeout=ClientTimeout(total=20),
            ) as resp:
                body = await resp.json(content_type=None)
            result = body.get("result") if isinstance(body, dict) else None
            if isinstance(result, dict) and result.get("access_token"):
                return {
                    "access_token": str(result["access_token"]),
                    "refresh_token": str(result.get("refresh_token") or ""),
                    "user_id": str(result.get("union_id") or result.get("open_id") or result.get("user_id") or "xiaomi"),
                    "username": str(result.get("union_id") or result.get("open_id") or "xiaomi"),
                    "region": region or "in",
                    "auth_type": "oauth",
                }
            # Try redirect_uri = OFFICIAL_REDIRECT_BASE if Xiaomi expects base origin
            if redirect_uri != OFFICIAL_REDIRECT_BASE:
                data_base = {**data, "redirect_uri": OFFICIAL_REDIRECT_BASE}
                async with session.get(
                    url,
                    params={"data": json.dumps(data_base)},
                    headers=req_headers,
                    timeout=ClientTimeout(total=20),
                ) as resp2:
                    body2 = await resp2.json(content_type=None)
                res2 = body2.get("result") if isinstance(body2, dict) else None
                if isinstance(res2, dict) and res2.get("access_token"):
                    return {
                        "access_token": str(res2["access_token"]),
                        "refresh_token": str(res2.get("refresh_token") or ""),
                        "user_id": str(res2.get("union_id") or res2.get("open_id") or res2.get("user_id") or "xiaomi"),
                        "username": str(res2.get("union_id") or res2.get("open_id") or "xiaomi"),
                        "region": region or "in",
                        "auth_type": "oauth",
                    }
                if isinstance(res2, dict) and res2.get("error_description"):
                    last_err = f"{res2['error_description']} (code {res2.get('error')})"
                    continue
            if isinstance(result, dict) and result.get("error_description"):
                last_err = f"{result['error_description']} (code {result.get('error')})"
            else:
                last_err = str((body or {}).get("description") or (body or {}).get("message") or f"HTTP {resp.status}")
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(last_err)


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
                "This Xiaomi sign-in link has expired. Return to Home Assistant and try again.",
            ),
            content_type="text/html",
            status=404,
        )
    code = str(request.query.get("code") or "").strip()
    err = str(request.query.get("error_description") or request.query.get("error") or "").strip()
    if not code:
        session["error"] = err or "Xiaomi did not return an authorization code."
        return web.Response(
            text=_html("Sign-In Not Completed", session["error"]),
            content_type="text/html",
            status=400,
        )
    session["code"] = code
    session["done"] = True

    async def _resume() -> None:
        try:
            await hass.config_entries.flow.async_configure(flow_id, {"code": code})
        except Exception as exc:
            _LOGGER.warning("Could not resume Xiaomi OAuth flow %s: %s", flow_id, exc)

    hass.async_create_task(_resume())
    active_base = str(session.get("active_base_url") or "").rstrip("/")
    return_url = f"{active_base}/config/integrations/dashboard" if active_base else ""
    return web.Response(
        text=_html(
            "Xiaomi Connected!",
            "Sign-in complete! Returning to Home Assistant to load your devices…",
            auto_close=True,
            return_url=return_url,
        ),
        content_type="text/html",
    )


def register_oauth_session(
    hass: HomeAssistant,
    flow_id: str,
    region: str,
    base_url: str = "",
) -> str:
    """Register an official-format webhook and return the exact Xiaomi OAuth2 authorize URL."""
    _ensure_fallback_view(hass)
    webhook_id = f"ms_smart_home_xiaomi_{secrets.token_hex(8)}"
    try:
        ha_webhook.async_register(
            hass,
            DOMAIN,
            "MS Smart Home Xiaomi OAuth",
            webhook_id,
            _make_webhook_handler(hass, flow_id),
            allowed_methods=("GET",),
        )
    except Exception as exc:
        _LOGGER.warning("Could not register Xiaomi OAuth webhook %s: %s", webhook_id, exc)

    # Exact redirect_uri pattern whitelisted by Xiaomi for client_id 2882303761520251711
    redirect_uri = f"{OFFICIAL_REDIRECT_BASE}/api/webhook/{webhook_id}"

    sessions = hass.data.setdefault(DATA_OAUTH_SESSIONS, {})
    sessions[flow_id] = {
        "flow_id": flow_id,
        "region": region or "in",
        "webhook_id": webhook_id,
        "redirect_uri": redirect_uri,
        "active_base_url": base_url.rstrip("/") if base_url else "",
        "done": False,
        "code": "",
        "error": "",
    }
    query = urlencode(
        {
            "redirect_uri": redirect_uri,
            "client_id": XIAOMI_OAUTH_CLIENT_ID,
            "response_type": "code",
            "state": flow_id,
            "_locale": "en_US",
        }
    )
    return f"https://account.xiaomi.com/oauth2/authorize?{query}"


def pop_oauth_session(hass: HomeAssistant, flow_id: str) -> dict[str, Any] | None:
    session = hass.data.get(DATA_OAUTH_SESSIONS, {}).pop(flow_id, None)
    if session and session.get("webhook_id"):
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
