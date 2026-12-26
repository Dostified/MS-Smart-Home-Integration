"""Official Xiaomi OAuth 2.0 browser sign-in callback for Home Assistant.

Redirects the user to Xiaomi's official ``https://account.xiaomi.com/oauth2/authorize``
page, receives the authorization code at ``/api/ms_smart_home/xiaomi_oauth/{flow_id}``,
and automatically returns to the Home Assistant config flow.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientTimeout, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

DATA_OAUTH_VIEW = "ms_smart_home_xiaomi_oauth_view"
DATA_OAUTH_SESSIONS = "ms_smart_home_xiaomi_oauth_sessions"
OAUTH_PATH = "/api/ms_smart_home/xiaomi_oauth"
# Xiaomi Home Assistant public OAuth client id
XIAOMI_OAUTH_CLIENT_ID = "2882303761520251711"


def _ensure_view(hass: HomeAssistant) -> None:
    if DATA_OAUTH_VIEW not in hass.data:
        hass.data[DATA_OAUTH_VIEW] = True
        hass.http.register_view(XiaomiOAuthCallbackView(hass))


def register_oauth_session(
    hass: HomeAssistant,
    flow_id: str,
    region: str,
    base_url: str,
) -> str:
    """Register an OAuth session and return the official Xiaomi browser sign-in URL."""
    _ensure_view(hass)
    redirect_uri = f"{base_url.rstrip('/')}{OAUTH_PATH}/{flow_id}"
    sessions = hass.data.setdefault(DATA_OAUTH_SESSIONS, {})
    sessions[flow_id] = {
        "flow_id": flow_id,
        "region": region or "in",
        "redirect_uri": redirect_uri,
        "done": False,
        "code": "",
        "error": "",
    }
    query = urlencode(
        {
            "client_id": XIAOMI_OAUTH_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "state": flow_id,
            "skip_confirm": "false",
            "_locale": "en_US",
        }
    )
    return f"https://account.xiaomi.com/oauth2/authorize?{query}"


def pop_oauth_session(hass: HomeAssistant, flow_id: str) -> dict[str, Any] | None:
    return hass.data.get(DATA_OAUTH_SESSIONS, {}).pop(flow_id, None)


class XiaomiOAuthCallbackView(HomeAssistantView):
    """Receives Xiaomi's official OAuth 2.0 redirect and resumes the HA config flow."""

    url = f"{OAUTH_PATH}/{{flow_id}}"
    name = "api:ms_smart_home:xiaomi_oauth"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, flow_id: str) -> web.Response:
        session = self._hass.data.get(DATA_OAUTH_SESSIONS, {}).get(flow_id)
        if session is None:
            return web.Response(
                text=_html("Session Expired", "This Xiaomi sign-in link has expired. Return to Home Assistant and try again."),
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
                await self._hass.config_entries.flow.async_configure(flow_id, {"code": code})
            except Exception as exc:
                _LOGGER.warning("Could not resume Xiaomi OAuth flow %s: %s", flow_id, exc)

        self._hass.async_create_task(_resume())
        return web.Response(
            text=_html(
                "Xiaomi Connected!",
                "Sign-in complete! Returning to Home Assistant to load your devices…",
                auto_close=True,
            ),
            content_type="text/html",
        )


def _html(title: str, msg: str, auto_close: bool = False) -> str:
    js = "<script>setTimeout(function(){window.close();}, 1200);</script>" if auto_close else ""
    return (
        f"<!doctype html><html><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{title}</title></head>"
        f"<body style='font-family:system-ui;background:#0f172a;color:#f8fafc;display:flex;"
        f"align-items:center;justify-content:center;min-height:100vh;margin:0'>"
        f"<div style='background:#1e293b;border:1px solid #334155;border-radius:16px;padding:28px;"
        f"max-width:420px;text-align:center'><h2>{title}</h2><p style='color:#cbd5e1'>{msg}</p></div>"
        f"{js}</body></html>"
    )
