"""Amazon Alexa & Fire TV provider for MS Smart Home Integration.

Authored from scratch with two reliable sign-in methods:
1. Amazon Email + Password + 52-character 2FA Authenticator Secret Key (OAuth PKCE + auto-renew)
2. Amazon Cookie-Editor JSON / Cookie header / /ap/maplanding redirect URL (Passkey & 2FA safe)

Exposes Echo speakers, Echo Show displays, Fire TV sticks/cubes, and Fire TV televisions as
unified grouped devices (all controls for one physical device share one ``DeviceRecord``).
"""

from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import hashlib
from http.cookies import SimpleCookie
import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
import httpx
import pyotp
from yarl import URL

from ..const import PROVIDER_ALEXA
from ..models import ControlSpec, DeviceRecord, ProviderCoordinator

_LOGGER = logging.getLogger(__name__)

ALEXA_REGIONS: tuple[str, ...] = (
    "amazon.in",
    "amazon.com",
    "amazon.co.uk",
    "amazon.de",
    "amazon.ca",
    "amazon.com.au",
    "amazon.co.jp",
    "amazon.fr",
    "amazon.it",
    "amazon.es",
)

# Cookie suffix -> Amazon region domain (used to detect wrong region automatically)
_COOKIE_REGION_MAP: tuple[tuple[str, str], ...] = (
    ("at-acbin", "amazon.in"),
    ("x-acbin", "amazon.in"),
    ("sess-at-acbin", "amazon.in"),
    ("at-main", "amazon.com"),
    ("x-main", "amazon.com"),
    ("sess-at-main", "amazon.com"),
    ("at-acbuk", "amazon.co.uk"),
    ("x-acbuk", "amazon.co.uk"),
    ("at-acbde", "amazon.de"),
    ("x-acbde", "amazon.de"),
    ("at-acbca", "amazon.ca"),
    ("x-acbca", "amazon.ca"),
    ("at-acbau", "amazon.com.au"),
    ("x-acbau", "amazon.com.au"),
    ("at-acbjp", "amazon.co.jp"),
    ("x-acbjp", "amazon.co.jp"),
    ("at-acbfr", "amazon.fr"),
    ("x-acbfr", "amazon.fr"),
    ("at-acbit", "amazon.it"),
    ("x-acbit", "amazon.it"),
    ("at-acbes", "amazon.es"),
    ("x-acbes", "amazon.es"),
)

_REGION_LANG: dict[str, str] = {
    "amazon.in": "en-IN,en;q=0.9",
    "amazon.com": "en-US,en;q=0.9",
    "amazon.co.uk": "en-GB,en;q=0.9",
    "amazon.de": "de-DE,de;q=0.9,en;q=0.8",
    "amazon.ca": "en-CA,en;q=0.9",
    "amazon.com.au": "en-AU,en;q=0.9",
    "amazon.co.jp": "ja-JP,ja;q=0.9,en;q=0.8",
    "amazon.fr": "fr-FR,fr;q=0.9,en;q=0.8",
    "amazon.it": "it-IT,it;q=0.9,en;q=0.8",
    "amazon.es": "es-ES,es;q=0.9,en;q=0.8",
}

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Official Alexa iOS bridge User-Agent used by alexapy RequestProfile.WEB_API / DISCOVERY
_PITANGUI_API_UA = (
    "AppleWebKit PitanguiBridge/2.2.785556.0-"
    "[HARDWARE=iPhone19_7][SOFTWARE=27.2.1][DEVICE=iPhone]"
)

_ALEXA_API_FALLBACK_HOST: dict[str, str] = {
    "amazon.com": "https://na-api-alexa.amazon.com",
    "amazon.ca": "https://na-api-alexa.amazon.com",
    "amazon.co.uk": "https://eu-api-alexa.amazon.com",
    "amazon.de": "https://eu-api-alexa.amazon.com",
    "amazon.fr": "https://eu-api-alexa.amazon.com",
    "amazon.it": "https://eu-api-alexa.amazon.com",
    "amazon.es": "https://eu-api-alexa.amazon.com",
    "amazon.in": "https://fe-api-alexa.amazon.com",
    "amazon.co.jp": "https://fe-api-alexa.amazon.com",
    "amazon.com.au": "https://fe-api-alexa.amazon.com",
}

_OAUTH_DEVICE_TYPE = "A2IVLV5VM2W81"
_OAUTH_ASSOC_HANDLE = "amzn_dp_project_dee_ios"

# Device families/types known to represent Fire TV hardware
_FIRE_TV_HINTS = ("fire tv", "aft", "stick", "cube", "television", "tv")

_DEFAULT_ALARM_SOUNDS: tuple[str, ...] = (
    "Simple Alarm",
    "Grand Tour",
    "Adrenaline",
    "Countertop",
    "Buzzer",
    "Chimes",
    "Echo",
    "Focus",
    "Glacier",
    "Pulse",
    "Sunrise",
    "Woodland",
)

MUSIC_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("", "Default (Alexa)"),
    ("AMAZON_MUSIC", "Amazon Music"),
    ("SPOTIFY", "Spotify"),
    ("JIOSAAVN", "JioSaavn"),
    ("APPLE_MUSIC", "Apple Music"),
    ("GAANA", "Gaana"),
    ("WYNK", "Wynk Music"),
    ("TUNEIN", "TuneIn"),
)

_MUSIC_PROVIDER_NAMES: dict[str, str] = {pid: label for pid, label in MUSIC_PROVIDERS if pid}
_ALEXAPY_MUSIC_IDS: frozenset[str] = frozenset({"AMAZON_MUSIC", "SPOTIFY", "APPLE_MUSIC", "TUNEIN"})


class MsAlexaAuthError(Exception):
    """Raised when Amazon Alexa login, cookie validation, or 2FA verification fails."""


def _clean_secret(secret: str) -> str:
    return "".join(ch for ch in (secret or "").upper() if ch.isalnum())


def _is_fire_tv(device_info: dict[str, Any]) -> bool:
    family = str(device_info.get("deviceFamily") or "").lower()
    dev_type = str(device_info.get("deviceType") or "").lower()
    name = str(device_info.get("accountName") or "").lower()
    return any(h in family or h in dev_type for h in _FIRE_TV_HINTS) or "fire tv" in name


def _normalize_region(region: str) -> str:
    r = (region or "amazon.in").strip().lower()
    for prefix in ("https://", "http://"):
        if r.startswith(prefix):
            r = r[len(prefix) :]
    r = r.strip("/")
    for sub in ("www.", "alexa.", "api."):
        if r.startswith(sub):
            r = r[len(sub) :]
    return r or "amazon.in"


def _detect_region_from_cookies(cookies: dict[str, str], fallback: str) -> str:
    for cookie_name, reg in _COOKIE_REGION_MAP:
        if cookie_name in cookies and cookies[cookie_name]:
            return reg
    return _normalize_region(fallback)


def _has_auth_cookie(cookies: dict[str, str]) -> bool:
    if any(name in cookies and cookies[name] for name, _ in _COOKIE_REGION_MAP):
        return True
    return bool(cookies.get("session-token"))


def _normalize_device_state(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized playback, volume, mute, and metadata from an Alexa player payload."""
    info = raw.get("playerInfo") if isinstance(raw.get("playerInfo"), dict) else raw
    state_str = str(info.get("state") or raw.get("state") or "idle").lower()
    if state_str in ("playing", "play"):
        ha_state = "playing"
    elif state_str in ("paused", "pause"):
        ha_state = "paused"
    elif state_str in ("buffering",):
        ha_state = "buffering"
    else:
        ha_state = "idle"

    vol_block = info.get("volume") if isinstance(info.get("volume"), dict) else {}
    raw_vol = vol_block.get("volume")
    if raw_vol is None:
        raw_vol = raw.get("volume")
    volume_pct: int | None = None
    try:
        if raw_vol is not None:
            v = float(raw_vol)
            volume_pct = (
                int(round(v * 100))
                if 0.0 <= v <= 1.0
                else int(round(max(0.0, min(100.0, v))))
            )
    except (TypeError, ValueError):
        volume_pct = None

    muted = bool(vol_block.get("muted", raw.get("muted", False)))

    info_text = info.get("infoText") if isinstance(info.get("infoText"), dict) else {}
    main_art = info.get("mainArt") if isinstance(info.get("mainArt"), dict) else {}

    return {
        "state": ha_state,
        "volume_pct": volume_pct,
        "volume_level": (volume_pct / 100.0) if volume_pct is not None else None,
        "muted": muted,
        "title": info_text.get("title") or "",
        "artist": info_text.get("subText1") or "",
        "album": info_text.get("subText2") or "",
        "artwork": main_art.get("url") or "",
    }


def _make_httpx_client(region: str, follow_redirects: bool = False) -> httpx.AsyncClient:
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
        "Accept-Language": _REGION_LANG.get(region, "en-US,en;q=0.9"),
        "Upgrade-Insecure-Requests": "1",
    }
    try:
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
        return httpx.AsyncClient(
            transport=transport,
            headers=headers,
            timeout=httpx.Timeout(45.0, connect=20.0),
            follow_redirects=follow_redirects,
            http2=False,
        )
    except Exception:
        return httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(45.0, connect=20.0),
            follow_redirects=follow_redirects,
        )


def _extract_cookies_dict(jar: Any) -> dict[str, str]:
    """Flatten any httpx/aiohttp/SimpleCookie/dict jar into a clean ``{name: value}`` dict."""
    out: dict[str, str] = {}
    if jar is None:
        return out
    if isinstance(jar, SimpleCookie):
        for k, morsel in jar.items():
            out[str(k)] = str(morsel.value)
        return out
    if isinstance(jar, dict):
        for k, v in jar.items():
            if hasattr(v, "value"):
                out[str(k)] = str(v.value)
            elif isinstance(v, str):
                out[str(k)] = v
            elif v is not None:
                out[str(k)] = str(v)
        return out
    inner = getattr(jar, "jar", None)
    if inner is not None:
        for item in inner:
            name = getattr(item, "name", None)
            val = getattr(item, "value", None)
            if name and val is not None:
                out[str(name)] = str(val)
        return out
    try:
        for item in jar:
            name = getattr(item, "name", None) or getattr(item, "key", None)
            val = getattr(item, "value", None)
            if name and val is not None:
                out[str(name)] = str(val)
    except Exception:
        pass
    return out


def _seed_httpx_cookies(client: httpx.AsyncClient, cookies: dict[str, str], region: str) -> None:
    dom = _normalize_region(region)
    domains = {f".{dom}", f"www.{dom}", f"alexa.{dom}", ".amazon.com"}
    for k, v in cookies.items():
        name = str(k).strip()
        if not name or v is None:
            continue
        val = str(v)
        for target_domain in domains:
            client.cookies.set(name, val, domain=target_domain, path="/")


def _build_api_headers(region: str, csrf: str = "") -> dict[str, str]:
    dom = _normalize_region(region)
    headers = {
        "User-Agent": _PITANGUI_API_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": _REGION_LANG.get(dom, "en-US,en;q=0.9"),
        "Origin": f"https://alexa.{dom}",
        "Referer": f"https://alexa.{dom}/spa/index.html",
        "DNT": "1",
    }
    if csrf:
        headers["csrf"] = csrf
    return headers


def parse_alexa_cookies_or_url(raw: str) -> tuple[dict[str, str], str]:
    """Parse an Amazon ``/ap/maplanding`` URL, Cookie-Editor JSON, Netscape cookies.txt, or Cookie header."""
    text = (raw or "").strip()
    if not text:
        return {}, ""

    # 1. Redirect URL containing openid.oa2.authorization_code
    if "openid.oa2.authorization_code" in text:
        params = parse_qs(urlsplit(text).query)
        code = (params.get("openid.oa2.authorization_code") or [""])[0].strip()
        if code:
            return {}, code

    # 2. JSON export (Cookie-Editor array or plain {name: value} dict)
    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                # Also handle wrapped formats like {"cookies": [...]}
                inner = parsed.get("cookies")
                if isinstance(inner, list):
                    parsed = inner
                else:
                    return {
                        str(k).strip(): str(v)
                        for k, v in parsed.items()
                        if str(k).strip() and v is not None and not isinstance(v, (dict, list))
                    }, ""
            if isinstance(parsed, list):
                out: dict[str, str] = {}
                for item in parsed:
                    if not isinstance(item, dict) or not item.get("name"):
                        continue
                    domain = str(item.get("domain") or "").lower()
                    if domain and "amazon." not in domain:
                        continue
                    name = str(item["name"]).strip()
                    val = item.get("value")
                    if name and val is not None:
                        out[name] = str(val)
                if out:
                    return out, ""
        except Exception:
            pass

    # 3. Netscape cookies.txt (tab-separated, 7 columns)
    if "\t" in text:
        out = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                domain = parts[0].lower()
                if "amazon." in domain:
                    out[parts[5].strip()] = parts[6]
        if out:
            return out, ""

    # 4. Raw Cookie header string ("session-id=...; at-acbin=...")
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    cookies: dict[str, str] = {}
    for part in text.replace("\r", ";").replace("\n", ";").split(";"):
        chunk = part.strip()
        if "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        k = k.strip()
        if k:
            cookies[k] = v.strip()
    return cookies, ""


def _validate_totp_secret(secret: str) -> str:
    cleaned = _clean_secret(secret)
    if not cleaned:
        raise MsAlexaAuthError(
            "Enter your 52-character 2FA Authenticator Secret Key from "
            "Amazon → Login & Security → 2-Step Verification → Authenticator App."
        )
    if len(cleaned) < 16:
        raise MsAlexaAuthError(
            f"Your 2FA secret key looks too short ({len(cleaned)} characters). "
            "Paste the full 52-character key without spaces."
        )
    try:
        pyotp.TOTP(cleaned).now()
    except Exception as err:
        raise MsAlexaAuthError(
            f"Your 2FA Authenticator Secret Key is invalid ({err}). "
            "Copy the exact Base32 key from Amazon (letters A-Z and digits 2-7, no spaces)."
        ) from err
    return cleaned


def _extract_auth_code_from_url(url: str) -> str:
    if not url or "openid.oa2.authorization_code" not in url:
        return ""
    params = parse_qs(urlsplit(url).query)
    return (params.get("openid.oa2.authorization_code") or [""])[0].strip()


def _extract_amazon_alert(soup: BeautifulSoup) -> str:
    for selector in (
        "#auth-error-message-box .a-alert-content",
        "#auth-warning-message-box .a-alert-content",
        ".auth-error-messages .a-alert-content",
        ".cvf-widget-alert-message",
        "#verification-code-form .a-alert-content",
    ):
        el = soup.select_one(selector)
        if el:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt:
                return txt
    return ""


def _pick_amazon_form(soup: BeautifulSoup) -> Any:
    """Pick Amazon's sign-in / password / OTP form (never the shopping search bar)."""
    for sel in (
        'form[name="signIn"]',
        'form#auth-mfa-form',
        'form#ap_signin_form',
        'form[action*="/ap/"]',
        'form[action*="signin"]',
        'form[action*="verify"]',
        'form[action*="cvf"]',
    ):
        form = soup.select_one(sel)
        if form is not None:
            return form
    for form in soup.find_all("form"):
        if form.find("input", {"name": re.compile(r"^(email|password|otpCode|guess)$", re.I)}):
            return form
    return None


def _form_inputs(form: Any) -> dict[str, str]:
    data: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name:
            continue
        itype = (inp.get("type") or "text").lower()
        if itype in ("submit", "button", "image", "reset"):
            continue
        if itype in ("checkbox", "radio") and not inp.has_attr("checked"):
            continue
        data[str(name)] = str(inp.get("value") or "")
    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name:
            continue
        opt = sel.find("option", selected=True) or sel.find("option")
        if opt is not None:
            data[str(name)] = str(opt.get("value") or "")
    return data


async def _exchange_auth_code_for_tokens(
    client: httpx.AsyncClient,
    region: str,
    auth_code: str,
    code_verifier: str,
    client_id: str,
) -> tuple[str, str]:
    """Exchange OAuth PKCE authorization_code for (refresh_token, access_token)."""
    dom = _normalize_region(region)
    urls = [
        f"https://api.{dom}/auth/token",
        "https://api.amazon.com/auth/token",
    ]
    last_err = ""
    for token_url in dict.fromkeys(urls):
        try:
            resp = await client.post(
                token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "code_verifier": code_verifier,
                    "client_id": client_id,
                },
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": _BROWSER_UA,
                },
            )
            if resp.status_code == 200:
                body = resp.json()
                rt = str(body.get("refresh_token") or "")
                at = str(body.get("access_token") or "")
                if rt or at:
                    return rt, at
            last_err = f"{token_url} HTTP {resp.status_code}: {resp.text[:200]}"
            _LOGGER.debug("Token exchange try failed: %s", last_err)
        except Exception as err:
            last_err = f"{token_url}: {err}"
            _LOGGER.debug("Token exchange exception: %s", last_err)
        # Try JSON / auth/register style fallback if form token call didn't return refresh_token
        try:
            resp2 = await client.post(
                token_url.replace("/auth/token", "/auth/register"),
                json={
                    "requested_extensions": ["device_info", "customer_info"],
                    "cookies": {"website_cookies": [], "domain": f".{dom}"},
                    "registration_data": {
                        "domain": "Device",
                        "app_version": "2.2.556530.0",
                        "device_type": _OAUTH_DEVICE_TYPE,
                        "device_name": "%FIRST_NAME%'s%DUPE_STRATEGY_1ST%MS Smart Home",
                        "os_version": "16.6",
                        "device_serial": secrets.token_hex(16).upper(),
                        "device_model": "iPhone",
                        "app_name": "Amazon Alexa",
                        "software_version": "1",
                    },
                    "auth_data": {
                        "client_id": client_id,
                        "authorization_code": auth_code,
                        "code_verifier": code_verifier,
                        "code_algorithm": "SHA-256",
                        "client_domain": "DeviceLegacy",
                    },
                    "user_context_map": {},
                    "requested_token_type": ["bearer", "mac_dms", "website_cookies"],
                },
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if resp2.status_code == 200:
                body = resp2.json()
                tokens = (
                    (body.get("response") or {})
                    .get("success", {})
                    .get("tokens", {})
                )
                bearer = tokens.get("bearer") or {}
                rt = str(bearer.get("refresh_token") or "")
                at = str(bearer.get("access_token") or "")
                if rt or at:
                    # Also capture any website_cookies returned directly by auth/register
                    wc = tokens.get("website_cookies") or []
                    for c in wc:
                        if isinstance(c, dict) and c.get("Name") and c.get("Value") is not None:
                            client.cookies.set(str(c["Name"]), str(c["Value"]), domain=f".{dom}", path="/")
                    return rt, at
            _LOGGER.debug("auth/register fallback HTTP %s: %s", resp2.status_code, resp2.text[:200])
        except Exception as err:
            _LOGGER.debug("auth/register fallback exception: %s", err)
    _LOGGER.warning("Amazon token exchange could not get refresh_token (%s); will try session cookies.", last_err)
    return "", ""


async def _exchange_refresh_token_for_cookies(
    client: httpx.AsyncClient,
    region: str,
    refresh_token: str,
) -> dict[str, str]:
    """Trade an Amazon LWA refresh_token for fresh regional auth cookies."""
    dom = _normalize_region(region)
    if not refresh_token:
        return {}
    form = {
        "app_name": "Amazon Alexa",
        "requested_token_type": "auth_cookies",
        "source_token_type": "refresh_token",
        "domain": f"www.{dom}",
        "source_token": refresh_token,
    }
    urls = [
        f"https://www.{dom}/ap/exchangetoken/cookies",
        f"https://api.{dom}/ap/exchangetoken/cookies",
        "https://api.amazon.com/ap/exchangetoken/cookies",
    ]
    out: dict[str, str] = {}
    for url in dict.fromkeys(urls):
        try:
            resp = await client.post(
                url,
                data=form,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": _BROWSER_UA,
                },
            )
            if resp.status_code != 200:
                _LOGGER.debug("exchangetoken/cookies %s -> HTTP %s", url, resp.status_code)
                continue
            body = resp.json()
            cookie_map = ((body.get("response") or {}).get("tokens") or {}).get("cookies") or {}
            for _domain_key, cookie_list in cookie_map.items():
                if not isinstance(cookie_list, list):
                    continue
                for c in cookie_list:
                    if isinstance(c, dict) and c.get("Name") and c.get("Value") is not None:
                        out[str(c["Name"])] = str(c["Value"])
            if out:
                _LOGGER.debug("Exchanged refresh_token for %d cookies via %s", len(out), url)
                return out
        except Exception as err:
            _LOGGER.debug("exchangetoken/cookies error (%s): %s", url, err)
    return out


async def _verify_and_bootstrap_alexa(
    region: str,
    cookies: dict[str, str],
    email_hint: str = "",
) -> dict[str, Any]:
    """Verify cookies directly against ``alexa.<region>`` and return email, csrf, cookies, and devices."""
    dom = _normalize_region(region)
    client = _make_httpx_client(dom, follow_redirects=True)
    try:
        merged_cookies = dict(cookies)
        _seed_httpx_cookies(client, merged_cookies, dom)

        # 1. Hit /api/bootstrap?version=0 to check auth + discover real customerEmail + csrf cookie
        boot_url = f"https://alexa.{dom}/api/bootstrap?version=0"
        boot_resp = await client.get(boot_url, headers=_build_api_headers(dom))
        merged_cookies.update(_extract_cookies_dict(client.cookies))
        csrf = merged_cookies.get("csrf", "")

        if boot_resp.status_code in (401, 403):
            raise MsAlexaAuthError(
                f"Amazon ({dom}) rejected the session cookies (HTTP {boot_resp.status_code}). "
                f"Make sure you are signed in on https://www.{dom} and copy fresh cookies with Cookie-Editor."
            )

        auth_info: dict[str, Any] = {}
        content_type = (boot_resp.headers.get("content-type") or "").lower()
        if boot_resp.status_code == 200 and "json" in content_type:
            try:
                boot_json = boot_resp.json()
                auth_info = boot_json.get("authentication") or {}
            except Exception:
                auth_info = {}
            if auth_info.get("authenticated") is False:
                raise MsAlexaAuthError(
                    f"Amazon ({dom}) reported these cookies are not signed in. "
                    f"Sign in on https://www.{dom}, open Cookie-Editor, click Export → JSON, and paste again."
                )
        elif boot_resp.status_code == 200 and "/ap/signin" in str(boot_resp.url):
            raise MsAlexaAuthError(
                f"Amazon ({dom}) redirected to sign-in — these cookies are expired or incomplete. "
                f"Sign in on https://www.{dom} and export ALL cookies with Cookie-Editor."
            )

        # 2. If csrf cookie wasn't returned yet, hit /api/language and /spa/index.html to grab it
        if not csrf:
            for path in ("/api/language", "/spa/index.html", "/api/devices-v2/device?cached=false"):
                try:
                    r = await client.get(f"https://alexa.{dom}{path}", headers=_build_api_headers(dom))
                    merged_cookies.update(_extract_cookies_dict(client.cookies))
                    csrf = merged_cookies.get("csrf", "")
                    if csrf:
                        break
                except Exception:
                    pass

        # Last-resort csrf token (Amazon accepts a matching header + cookie on several endpoints)
        if not csrf:
            csrf = str(-secrets.randbelow(2**31))
            merged_cookies["csrf"] = csrf
            client.cookies.set("csrf", csrf, domain=f".{dom}", path="/")

        # 3. Verify we can fetch devices (final proof that Alexa accepts the session!)
        dev_resp = await client.get(
            f"https://alexa.{dom}/api/devices-v2/device?cached=false",
            headers=_build_api_headers(dom, csrf),
        )
        merged_cookies.update(_extract_cookies_dict(client.cookies))
        if merged_cookies.get("csrf"):
            csrf = merged_cookies["csrf"]

        if "/ap/signin" in str(dev_resp.url) or dev_resp.status_code in (401, 403):
            raise MsAlexaAuthError(
                f"Amazon Alexa ({dom}) rejected this session (HTTP {dev_resp.status_code}). "
                f"Please verify Region is correct and paste fresh cookies from https://www.{dom} or https://alexa.{dom}."
            )
        if dev_resp.status_code != 200:
            raise MsAlexaAuthError(
                f"Amazon Alexa ({dom}) returned HTTP {dev_resp.status_code} when loading devices."
            )
        dev_ct = (dev_resp.headers.get("content-type") or "").lower()
        if "json" not in dev_ct:
            raise MsAlexaAuthError(
                f"Amazon Alexa ({dom}) did not return device data (expected JSON, got {dev_ct or 'unknown'}). "
                "Your cookies may be expired or for a different Amazon region."
            )

        devices = dev_resp.json().get("devices") or []
        detected_email = str(auth_info.get("customerEmail") or email_hint or "amazon").strip().lower()
        return {
            "email": detected_email or "amazon",
            "region": dom,
            "cookies": merged_cookies,
            "csrf": csrf,
            "device_count": len(devices),
            "authenticated": bool(auth_info.get("authenticated", True)),
        }
    finally:
        await client.aclose()


async def _cookie_or_url_exchange(raw_input: str, region: str, email: str) -> dict[str, Any]:
    """Authenticate from Cookie-Editor JSON, Cookie header, Netscape cookies.txt, or /ap/maplanding URL."""
    dom = _normalize_region(region)
    cookies, auth_code = parse_alexa_cookies_or_url(raw_input)
    if not cookies and not auth_code:
        raise MsAlexaAuthError(
            "Could not find any cookies or authorization code. "
            "In Cookie-Editor on amazon.in click Export → JSON (or Header string) and paste it here."
        )

    refresh_token = ""
    if auth_code:
        client = _make_httpx_client(dom, follow_redirects=False)
        try:
            serial_hex = secrets.token_hex(16).upper()
            client_id = f"device:{serial_hex.encode().hex()}#{_OAUTH_DEVICE_TYPE}"
            refresh_token, _ = await _exchange_auth_code_for_tokens(client, dom, auth_code, "", client_id)
            if refresh_token:
                cookies.update(await _exchange_refresh_token_for_cookies(client, dom, refresh_token))
        finally:
            await client.aclose()
        if not cookies:
            raise MsAlexaAuthError(
                "Could not exchange the pasted /ap/maplanding URL for session cookies. "
                "Please use the Cookie-Editor JSON export from https://www.amazon.in instead."
            )

    # Auto-correct region if cookies clearly belong to another Amazon marketplace (e.g. .com vs .in)
    detected_region = _detect_region_from_cookies(cookies, dom)
    if not _has_auth_cookie(cookies):
        sample = ", ".join(sorted(cookies.keys())[:8]) or "(none)"
        raise MsAlexaAuthError(
            f"Found {len(cookies)} cookies ({sample}), but no Amazon sign-in cookie (e.g. at-acbin / at-main / x-acbin). "
            f"Make sure you are signed in on https://www.{dom} before clicking Export in Cookie-Editor."
        )

    # Try selected region first, then auto-detected cookie region if different
    regions_to_try = [dom] + ([detected_region] if detected_region != dom else [])
    last_err: MsAlexaAuthError | None = None
    for try_reg in regions_to_try:
        try:
            res = await _verify_and_bootstrap_alexa(try_reg, cookies, email_hint=email)
            res["refresh_token"] = refresh_token
            res["otp_secret"] = ""
            return res
        except MsAlexaAuthError as err:
            last_err = err
    assert last_err is not None
    raise last_err


async def async_alexa_login_with_cookie_or_url(
    hass: HomeAssistant,
    raw_input: str,
    region: str,
    email: str = "",
) -> dict[str, Any]:
    """Verify pasted Cookie-Editor cookies or ``/ap/maplanding`` redirect URL."""
    try:
        return await _cookie_or_url_exchange(raw_input, region, email)
    except MsAlexaAuthError:
        raise
    except Exception as err:
        _LOGGER.exception("Alexa cookie verification failed: %s", err)
        raise MsAlexaAuthError(f"Could not verify Amazon cookies: {err}") from err


async def async_alexa_verify_login(
    hass: HomeAssistant,
    email: str,
    password: str,
    region: str,
    otp_secret: str = "",
) -> dict[str, Any]:
    """Sign in directly to Amazon with Email + Password + 52-character 2FA Authenticator Secret Key.

    Drives Amazon's real OAuth PKCE ``/ap/signin`` flow, automatically submits the live TOTP
    code generated from ``otp_secret``, exchanges the authorization code for a persistent
    ``refresh_token``, converts it into regional Alexa cookies, and verifies device access.
    """
    dom = _normalize_region(region)
    clean_email = (email or "").strip()
    if not clean_email or not password:
        raise MsAlexaAuthError("Enter both your Amazon email and password.")
    clean_secret = _validate_totp_secret(otp_secret)
    totp = pyotp.TOTP(clean_secret)

    # Build PKCE challenge + device client_id (same contract as Amazon Alexa iOS app)
    code_verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    serial_hex = secrets.token_hex(16).upper()
    client_id = f"device:{serial_hex.encode().hex()}#{_OAUTH_DEVICE_TYPE}"
    return_to = f"https://www.{dom}/ap/maplanding"
    signin_url = (
        f"https://www.{dom}/ap/signin"
        f"?openid.return_to={return_to}"
        f"&openid.assoc_handle={_OAUTH_ASSOC_HANDLE}"
        f"&openid.identity=http://specs.openid.net/auth/2.0/identifier_select"
        f"&pageId={_OAUTH_ASSOC_HANDLE}"
        f"&accountStatusPolicy=P1"
        f"&openid.claimed_id=http://specs.openid.net/auth/2.0/identifier_select"
        f"&openid.mode=checkid_setup"
        f"&openid.ns.oa2=http://www.amazon.com/ap/ext/oauth/2"
        f"&openid.oa2.client_id={client_id}"
        f"&openid.ns.pape=http://specs.openid.net/extensions/pape/1.0"
        f"&openid.oa2.response_type=code"
        f"&openid.ns=http://specs.openid.net/auth/2.0"
        f"&openid.pape.max_auth_age=0"
        f"&openid.oa2.scope=device_auth_access+offline_access"
        f"&openid.oa2.code_challenge_method=S256"
        f"&openid.oa2.code_challenge={code_challenge}"
    )

    client = _make_httpx_client(dom, follow_redirects=False)
    try:
        current_url = signin_url
        resp: httpx.Response | None = None
        auth_code = ""
        sent_email = False
        sent_password = False
        otp_attempts = 0
        otp_offsets = (0, -30, 30)

        for step in range(12):
            if resp is None:
                resp = await client.get(current_url)

            # Follow HTTP redirects manually so we capture /ap/maplanding?openid.oa2.authorization_code=...
            hops = 0
            while resp.is_redirect and hops < 10:
                loc = str(resp.headers.get("location") or "")
                next_url = urljoin(str(resp.url), loc)
                code = _extract_auth_code_from_url(next_url)
                if code:
                    auth_code = code
                    break
                if urlsplit(next_url).path.rstrip("/").endswith("/ap/maplanding"):
                    break
                current_url = next_url
                resp = await client.get(current_url)
                hops += 1

            if auth_code:
                break

            final_path = urlsplit(str(resp.url)).path.rstrip("/")
            if final_path.endswith("/ap/maplanding"):
                auth_code = _extract_auth_code_from_url(str(resp.url))
                break

            soup = BeautifulSoup(resp.text or "", "html.parser")
            alert_text = _extract_amazon_alert(soup)
            page_l = (resp.text or "").lower()

            # Check if Amazon requires CAPTCHA (never report this as "wrong password"!)
            has_captcha = (
                soup.find("input", {"name": re.compile(r"^(guess|field-keywords)$", re.I)}) is not None
                or "auth-captcha-image" in page_l
                or "opfcaptcha" in page_l
            )
            if has_captcha:
                raise MsAlexaAuthError(
                    "Amazon showed a CAPTCHA challenge on password sign-in (your password was NOT rejected). "
                    "Use the Cookie-Editor option instead — it signs in via your browser without CAPTCHA."
                )

            form = _pick_amazon_form(soup)
            if form is None:
                if alert_text:
                    raise MsAlexaAuthError(f"Amazon said: {alert_text}")
                if "passkey" in page_l or "webauthn" in page_l or "transactionapproval" in page_l:
                    raise MsAlexaAuthError(
                        "Amazon asked for Passkey or push approval instead of your 2FA Authenticator code. "
                        "Use the Cookie-Editor option (works with Passkey & 2FA)."
                    )
                raise MsAlexaAuthError(
                    f"Amazon returned an unexpected page at {final_path or str(resp.url)[:60]} "
                    f"(HTTP {resp.status_code}). Try the Cookie-Editor option instead."
                )

            fields = _form_inputs(form)
            action = str(form.get("action") or "").strip()
            post_url = urljoin(str(resp.url), action) if action else str(resp.url)
            field_names_lower = {k.lower() for k in fields}

            # Detect which Amazon step we're on
            has_otp = (
                "otpcode" in field_names_lower
                or form.find("input", {"name": "otpCode"}) is not None
                or "auth-mfa-otpcode" in page_l
            )
            has_password = form.find("input", {"name": "password"}) is not None
            has_email = form.find("input", {"name": "email"}) is not None

            if has_otp:
                if otp_attempts >= len(otp_offsets):
                    msg = f" ({alert_text})" if alert_text else ""
                    raise MsAlexaAuthError(
                        f"Amazon rejected the 6-digit code generated from your 52-character 2FA key{msg}. "
                        "Double-check the key (no spaces) and verify your device clock is accurate."
                    )
                # Ensure otpCode field is actually sent even if omitted from hidden inputs
                code_now = totp.at(int(time.time()) + otp_offsets[otp_attempts])
                otp_attempts += 1
                fields["otpCode"] = code_now
                fields["rememberDevice"] = "true"
                _LOGGER.debug("Submitting Amazon 2FA TOTP (attempt %d) to %s", otp_attempts, post_url)
            elif has_password:
                if sent_password and alert_text:
                    raise MsAlexaAuthError(f"Amazon said: {alert_text}")
                if sent_password:
                    raise MsAlexaAuthError(
                        "Amazon returned to the password screen without signing in. "
                        "Try the Cookie-Editor option if Amazon is prompting for Passkey or CAPTCHA."
                    )
                fields["email"] = clean_email
                fields["password"] = password
                fields["rememberMe"] = "true"
                sent_email = True
                sent_password = True
                _LOGGER.debug("Submitting Amazon password to %s", post_url)
            elif has_email and not sent_email:
                fields["email"] = clean_email
                fields.setdefault("create", "0")
                sent_email = True
                _LOGGER.debug("Submitting Amazon email to %s", post_url)
            elif "cvf" in final_path.lower() or "transactionapproval" in final_path.lower():
                raise MsAlexaAuthError(
                    f"Amazon requested extra verification ({alert_text or final_path}). "
                    "Use the Cookie-Editor option — it bypasses this completely."
                )
            elif alert_text:
                raise MsAlexaAuthError(f"Amazon said: {alert_text}")
            else:
                # Some Amazon pages show an intermediate continue form
                _LOGGER.debug("Submitting intermediate Amazon form step=%d to %s", step, post_url)

            resp = await client.post(
                post_url,
                data=fields,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": f"https://www.{dom}",
                    "Referer": str(resp.url),
                },
            )

        # Extract cookies gathered during login
        cookies = _extract_cookies_dict(client.cookies)
        refresh_token = ""
        if auth_code:
            refresh_token, _ = await _exchange_auth_code_for_tokens(
                client, dom, auth_code, code_verifier, client_id
            )
            if refresh_token:
                exchanged = await _exchange_refresh_token_for_cookies(client, dom, refresh_token)
                cookies.update(exchanged)

        if not _has_auth_cookie(cookies):
            raise MsAlexaAuthError(
                "Amazon did not issue sign-in cookies after login. "
                "Your account may require Passkey/CAPTCHA — please use the Cookie-Editor option instead."
            )

        res = await _verify_and_bootstrap_alexa(dom, cookies, email_hint=clean_email)
        res["refresh_token"] = refresh_token
        res["otp_secret"] = clean_secret
        return res
    except MsAlexaAuthError:
        raise
    except httpx.RequestError as err:
        raise MsAlexaAuthError(f"Could not reach Amazon ({dom}): {err}") from err
    except Exception as err:
        _LOGGER.exception("Alexa password+2FA login failed: %s", err)
        raise MsAlexaAuthError(f"Amazon sign-in error: {err}") from err
    finally:
        await client.aclose()


class _DeviceStub:
    """Minimal device descriptor expected by ``alexapy.AlexaAPI``."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.device_serial_number = str(data.get("serialNumber") or "")
        self._device_type = str(data.get("deviceType") or "")
        self._device_family = str(data.get("deviceFamily") or "")
        self._cluster_members = data.get("clusterMembers") or []
        self._locale = data.get("locale") or "en-IN"
        self.account_name = str(data.get("accountName") or self.device_serial_number)


async def _async_run_voice(api: Any, text: str) -> None:
    """Execute a natural-language Alexa command via ``alexapy``."""
    if hasattr(api, "run_custom"):
        await api.run_custom(text)
    elif hasattr(api, "send_command"):
        await api.send_command(text)
    else:
        await api.send_tts(text)


_REGION_DEFAULT_LOCALE: dict[str, str] = {
    "amazon.in": "en-IN",
    "amazon.com": "en-US",
    "amazon.co.uk": "en-GB",
    "amazon.de": "de-DE",
    "amazon.ca": "en-CA",
    "amazon.com.au": "en-AU",
    "amazon.co.jp": "ja-JP",
    "amazon.fr": "fr-FR",
    "amazon.it": "it-IT",
    "amazon.es": "es-ES",
}


class AlexaCoordinator(ProviderCoordinator):
    """Unified coordinator for Amazon Echo speakers, Echo Shows, Fire TV sticks, and Fire TVs.

    Executes every command directly against Amazon's verified Alexa Web API
    (``/api/behaviors/preview``, ``/api/np/command``, ``/api/dnd/status``,
    ``/api/device-notification-state``) with our live cookies + ``csrf`` token +
    ``customerId`` — never through a mocked ``alexapy`` login object — and checks
    real HTTP status codes on every single action.
    """

    provider_id = PROVIDER_ALEXA

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        # Poll gently (90s) so we never exhaust Amazon's per-account rate limit (especially alongside alexa_media)
        super().__init__(hass, entry, update_interval=timedelta(seconds=90))
        self._email = str(entry.data.get("email") or "").strip()
        self._password = str(entry.data.get("password") or "")
        self._region = _normalize_region(str(entry.data.get("region") or "amazon.in"))
        self._otp_secret = _clean_secret(str(entry.data.get("otp_secret") or ""))
        self._refresh_token = str(entry.data.get("refresh_token") or "")
        self._csrf = str(entry.data.get("csrf") or "")
        self._customer_id = str(entry.data.get("customer_id") or "")
        self._cookies: dict[str, str] = {
            str(k): str(v) for k, v in (entry.data.get("cookies") or {}).items() if v is not None
        }
        self._http: httpx.AsyncClient | None = None
        self._behavior_lock = asyncio.Lock()
        self._last_behavior_ts: float = 0.0
        self._first_devices_loaded = False
        self._website_api_base: str = ""
        self._np_command_supported: bool = True
        self._player_poll_ts: float = 0.0
        self._raw_devices: dict[str, dict[str, Any]] = {}
        self._last_state: dict[str, dict[str, Any]] = {}
        self._pre_mute_vol: dict[str, int] = {}
        self._last_text: dict[tuple[str, str], str] = {}
        self._music_provider: dict[str, str] = {}
        self._extra_poll_ts: float = 0.0
        self._dnd_map: dict[str, bool] = {}
        self._notif_summary: dict[str, dict[str, str]] = {}
        self._alarm_vol_map: dict[str, int] = {}
        self._alarm_sound_map: dict[str, str] = {}
        self._ascending_map: dict[str, bool] = {}
        self._kids_map: dict[str, bool] = {}
        self._temp_map: dict[str, float | None] = {}
        self._repeat_map: dict[str, bool] = {}
        self._shuffle_map: dict[str, bool] = {}
        self._last_action_error: str = ""

    def _ensure_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = _make_httpx_client(self._region, follow_redirects=True)
            _seed_httpx_cookies(self._http, self._cookies, self._region)
        return self._http

    def _sync_cookies_from_client(self, client: httpx.AsyncClient) -> None:
        fresh = _extract_cookies_dict(client.cookies)
        if fresh.get("csrf"):
            self._csrf = fresh["csrf"]
        if fresh:
            self._cookies.update(fresh)

    async def _ensure_customer_id(self, device_id: str = "") -> str:
        if device_id:
            raw_cid = str((self._raw_devices.get(device_id) or {}).get("deviceOwnerCustomerId") or "").strip()
            if raw_cid:
                return raw_cid
        if self._customer_id:
            return self._customer_id
        for dev in self._raw_devices.values():
            raw_cid = str(dev.get("deviceOwnerCustomerId") or "").strip()
            if raw_cid:
                self._customer_id = raw_cid
                return raw_cid
        try:
            client = self._ensure_http()
            r = await client.get(
                f"https://alexa.{self._region}/api/bootstrap?version=0",
                headers=_build_api_headers(self._region, self._csrf),
            )
            self._sync_cookies_from_client(client)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                cid = str(((r.json().get("authentication") or {}).get("customerId") or "")).strip()
                if cid:
                    self._customer_id = cid
                    return cid
        except Exception as err:
            _LOGGER.debug("Alexa bootstrap customerId lookup failed: %s", err)
        return ""

    def _device_locale(self, device_id: str) -> str:
        raw = self._raw_devices.get(device_id) or {}
        loc = str(raw.get("locale") or "").strip()
        if loc:
            return loc
        return _REGION_DEFAULT_LOCALE.get(self._region, "en-IN")

    async def _discover_website_api_base(self) -> str:
        if self._website_api_base:
            return self._website_api_base
        try:
            client = self._ensure_http()
            r = await client.get(
                f"https://alexa.{self._region}/api/endpoints",
                headers=_build_api_headers(self._region, self._csrf),
            )
            self._sync_cookies_from_client(client)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                api_url = str((r.json() or {}).get("websiteApiUrl") or "").strip().rstrip("/")
                if api_url.startswith("https://"):
                    self._website_api_base = api_url
                    return api_url
        except Exception as err:
            _LOGGER.debug("Alexa /api/endpoints discovery skipped: %s", err)
        self._website_api_base = _ALEXA_API_FALLBACK_HOST.get(self._region, f"https://alexa.{self._region}")
        return self._website_api_base

    async def _alexa_request(
        self,
        method: str,
        path: str,
        *,
        base_url: str = "",
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        allow_retry: bool = True,
        quiet_404: bool = False,
    ) -> tuple[bool, int, str]:
        """Send an authenticated request to Alexa API with automatic 401 refresh & 429 exponential backoff."""
        root = (base_url or f"https://alexa.{self._region}").rstrip("/")
        url = f"{root}{path}"
        backoff_delays = (2.2, 4.5, 8.0, 12.0) if allow_retry else ()
        refreshed_auth = False

        for attempt in range(len(backoff_delays) + 1):
            client = self._ensure_http()
            headers = _build_api_headers(self._region, self._csrf)
            if json_body is not None:
                headers["Content-Type"] = "application/json; charset=UTF-8"
            try:
                resp = await client.request(method, url, headers=headers, json=json_body, params=params)
                self._sync_cookies_from_client(client)
            except httpx.RequestError as err:
                _LOGGER.warning("Alexa %s %s network error: %s", method, path, err)
                return False, 0, str(err)

            body_preview = (resp.text or "")[:240].strip()

            if resp.status_code in (401, 403) and not refreshed_auth and allow_retry:
                refreshed_auth = True
                _LOGGER.info("Alexa %s %s returned HTTP %s; refreshing session cookies", method, path, resp.status_code)
                if await self._refresh_session():
                    continue

            is_throttled = resp.status_code == 429 or (
                resp.status_code == 400
                and any(m in body_preview for m in ("Rate exceeded", "ThrottlingException", "Too many requests"))
            )
            if is_throttled and attempt < len(backoff_delays):
                wait_s = backoff_delays[attempt]
                _LOGGER.info(
                    "Alexa %s %s throttled (HTTP %s); waiting %.1fs before retry %d/%d",
                    method,
                    path,
                    resp.status_code,
                    wait_s,
                    attempt + 1,
                    len(backoff_delays),
                )
                await asyncio.sleep(wait_s)
                continue

            ok = resp.status_code in (200, 201, 202, 204) and "/ap/signin" not in str(resp.url)
            if not ok and not (quiet_404 and resp.status_code == 404):
                _LOGGER.warning(
                    "Alexa %s %s failed -> HTTP %s: %s",
                    method,
                    path,
                    resp.status_code,
                    body_preview or "(empty body)",
                )
            return ok, resp.status_code, body_preview
        return False, 429, "Rate exceeded: Too many requests"

    async def _send_sequence(
        self,
        device_id: str,
        op_type: str,
        operation_payload: dict[str, Any],
        *,
        root_skill_id: str = "",
    ) -> tuple[bool, int, str]:
        """Execute an Alexa behavior sequence via ``POST /api/behaviors/preview`` (serialized & rate-spaced)."""
        node_data: dict[str, Any] = {
            "@type": "com.amazon.alexa.behaviors.model.OpaquePayloadOperationNode",
            "type": op_type,
            "operationPayload": operation_payload,
        }
        if root_skill_id:
            node_data["skillId"] = root_skill_id
        # Exact SerialNode envelope used by alexapy.run_behavior
        seq = {
            "@type": "com.amazon.alexa.behaviors.model.Sequence",
            "startNode": {
                "@type": "com.amazon.alexa.behaviors.model.SerialNode",
                "nodesToExecute": [node_data],
            },
        }
        body = {
            "behaviorId": "PREVIEW",
            "sequenceJson": json.dumps(seq),
            "status": "ENABLED",
        }
        async with self._behavior_lock:
            elapsed = time.monotonic() - self._last_behavior_ts
            if elapsed < 1.6 and self._last_behavior_ts > 0:
                await asyncio.sleep(1.6 - elapsed)
            ok, status, detail = await self._alexa_request("POST", "/api/behaviors/preview", json_body=body)
            self._last_behavior_ts = time.monotonic()
            return ok, status, detail

    async def _send_text_command(self, device_id: str, text: str) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        # Exact alexapy.run_custom payload: skillId MUST be inside operationPayload!
        payload = {
            "deviceType": dt,
            "deviceSerialNumber": device_id,
            "locale": self._device_locale(device_id),
            "customerId": cid,
            "skillId": "amzn1.ask.1p.tellalexa",
            "text": text,
        }
        return await self._send_sequence(device_id, "Alexa.TextCommand", payload)

    async def _send_speak(self, device_id: str, text_to_speak: str) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        # Exact alexapy.send_tts payload: skillId + target inside operationPayload
        payload = {
            "deviceType": dt,
            "deviceSerialNumber": device_id,
            "locale": self._device_locale(device_id),
            "customerId": cid,
            "textToSpeak": text_to_speak,
            "target": {
                "customerId": cid,
                "devices": [{"deviceSerialNumber": device_id, "deviceTypeId": dt}],
            },
            "skillId": "amzn1.ask.1p.saysomething",
        }
        return await self._send_sequence(device_id, "Alexa.Speak", payload)

    async def _send_stop_sequence(self, device_id: str) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        # Exact alexapy.stop payload (uses devices list instead of top-level deviceSerialNumber)
        payload = {
            "locale": self._device_locale(device_id),
            "customerId": cid,
            "skillId": "amzn1.ask.1p.alexadevicecontrols",
            "devices": [{"deviceSerialNumber": device_id, "deviceType": dt}],
        }
        return await self._send_sequence(device_id, "Alexa.DeviceControls.Stop", payload)

    async def _send_announcement(
        self,
        device_id: str,
        value: str,
        *,
        is_ssml: bool = False,
        title: str = "MS Smart Home",
    ) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        speak_val = value if (not is_ssml or "<speak" in value) else f"<speak>{value}</speak>"
        display_body = "Voice Announcement" if is_ssml else value
        # Exact alexapy.send_announcement payload: type is "AlexaAnnouncement" (no dot!) + skillId in operationPayload
        payload = {
            "deviceType": dt,
            "deviceSerialNumber": device_id,
            "locale": self._device_locale(device_id),
            "customerId": cid,
            "expireAfter": "PT5S",
            "content": [
                {
                    "locale": self._device_locale(device_id),
                    "display": {"title": title, "body": display_body},
                    "speak": {"type": "ssml" if is_ssml else "text", "value": speak_val},
                }
            ],
            "target": {
                "customerId": cid,
                "devices": [{"deviceSerialNumber": device_id, "deviceTypeId": dt}],
            },
            "skillId": "amzn1.ask.1p.routines.messaging",
        }
        return await self._send_sequence(device_id, "AlexaAnnouncement", payload)

    async def _send_np_command(self, device_id: str, cmd_body: dict[str, Any]) -> tuple[bool, int, str]:
        if not self._np_command_supported:
            return False, 404, "np/command unavailable"
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        q = {"deviceSerialNumber": device_id, "deviceType": dt}
        ok, status, detail = await self._alexa_request(
            "POST", "/api/np/command", params=q, json_body=cmd_body, quiet_404=True
        )
        if ok:
            return ok, status, detail
        if status == 404:
            api_base = await self._discover_website_api_base()
            if api_base and api_base != f"https://alexa.{self._region}":
                ok2, status2, detail2 = await self._alexa_request(
                    "POST",
                    "/api/np/command",
                    base_url=api_base,
                    params=q,
                    json_body=cmd_body,
                    quiet_404=True,
                )
                if ok2:
                    return ok2, status2, detail2
            self._np_command_supported = False
        return ok, status, detail

    async def _set_volume_level(self, device_id: str, pct: int) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        pct_clamped = max(0, min(100, int(pct)))
        # Primary: Alexa.DeviceControls.Volume sequence
        ok, status, detail = await self._send_sequence(
            device_id,
            "Alexa.DeviceControls.Volume",
            {
                "deviceType": dt,
                "deviceSerialNumber": device_id,
                "locale": self._device_locale(device_id),
                "customerId": cid,
                "value": pct_clamped,
            },
        )
        if ok or status == 429:
            return ok, status, detail
        # Only fall back on non-429 errors (e.g. Fire TV models ignoring Volume sequence)
        return await self._send_text_command(device_id, f"set volume to {pct_clamped} percent")

    async def _refresh_session(self) -> bool:
        """Renew session cookies via saved refresh_token (never needs password/CAPTCHA again)."""
        if not self._refresh_token:
            return False
        client = self._ensure_http()
        fresh = await _exchange_refresh_token_for_cookies(client, self._region, self._refresh_token)
        if not fresh:
            return False
        self._cookies.update(fresh)
        _seed_httpx_cookies(client, self._cookies, self._region)
        try:
            verified = await _verify_and_bootstrap_alexa(self._region, self._cookies, self._email)
            self._cookies = verified["cookies"]
            self._csrf = verified["csrf"]
            self._persist_cookies()
            return True
        except MsAlexaAuthError as err:
            _LOGGER.warning("Alexa refresh_token renewal failed: %s", err)
            return False

    def _persist_cookies(self) -> None:
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={
                **self.entry.data,
                "cookies": self._cookies,
                "csrf": self._csrf,
                "email": self._email,
                "region": self._region,
                "customer_id": self._customer_id,
            },
        )

    async def _reset_alexapy_login(self) -> None:
        return None

    async def _fetch_devices_raw(self) -> list[dict[str, Any]]:
        client = self._ensure_http()
        headers = _build_api_headers(self._region, self._csrf)
        cached_flag = "true" if self._first_devices_loaded else "false"
        resp = await client.get(
            f"https://alexa.{self._region}/api/devices-v2/device?cached={cached_flag}",
            headers=headers,
        )
        self._first_devices_loaded = True
        new_cookies = _extract_cookies_dict(client.cookies)
        if new_cookies.get("csrf"):
            self._csrf = new_cookies["csrf"]
        if "/ap/signin" in str(resp.url) or resp.status_code in (401, 403):
            if await self._refresh_session():
                headers = _build_api_headers(self._region, self._csrf)
                resp = await self._ensure_http().get(
                    f"https://alexa.{self._region}/api/devices-v2/device?cached=false",
                    headers=headers,
                )
            if "/ap/signin" in str(resp.url) or resp.status_code in (401, 403):
                raise ConfigEntryAuthFailed(
                    "Amazon Alexa session expired; open Re-authenticate to paste fresh Cookie-Editor cookies."
                )
        if resp.status_code != 200 or "json" not in (resp.headers.get("content-type") or "").lower():
            raise ConfigEntryAuthFailed(
                f"Amazon Alexa ({self._region}) returned HTTP {resp.status_code}; please re-authenticate."
            )
        return resp.json().get("devices") or []

    async def _fetch_player_state(self, serial: str, device_type: str) -> dict[str, Any] | None:
        try:
            client = self._ensure_http()
            resp = await client.get(
                f"https://alexa.{self._region}/api/np/player"
                f"?deviceSerialNumber={serial}&deviceType={device_type}&screenWidth=1392",
                headers=_build_api_headers(self._region, self._csrf),
            )
            if resp.status_code == 200 and "json" in (resp.headers.get("content-type") or "").lower():
                return resp.json()
        except Exception as err:
            _LOGGER.debug("Alexa state fetch skipped for %s: %s", serial, err)
        return None

    async def _refresh_extra_alexa_states(self, raw_list: list[dict[str, Any]]) -> None:
        """Best-effort fetch of DND, alarms, reminders, timers, notification volume, and temperature."""
        now = time.time()
        if now - self._extra_poll_ts < 180.0 and self._extra_poll_ts > 0:
            return
        self._extra_poll_ts = now
        client = self._ensure_http()
        headers = _build_api_headers(self._region, self._csrf)

        # 1. Do Not Disturb status across all devices
        try:
            r = await client.get(f"https://alexa.{self._region}/api/dnd/device-status-list", headers=headers)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                for entry in r.json().get("doNotDisturbDeviceStatusList") or []:
                    sn = str(entry.get("deviceSerialNumber") or "")
                    if sn:
                        self._dnd_map[sn] = bool(entry.get("enabled", False))
        except Exception as err:
            _LOGGER.debug("Alexa DND fetch skipped: %s", err)

        # 2. Next Alarm / Next Reminder / Next Timer
        try:
            r = await client.get(f"https://alexa.{self._region}/api/notifications?cached=false", headers=headers)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                grouped: dict[str, dict[str, list[str]]] = {}
                for n in r.json().get("notifications") or []:
                    if str(n.get("status") or "").upper() != "ON":
                        continue
                    sn = str(n.get("deviceSerialNumber") or "")
                    ntype = str(n.get("type") or "").lower()
                    if not sn:
                        continue
                    val = str(
                        n.get("dateAndTime")
                        or n.get("originalDate")
                        or n.get("originalTime")
                        or n.get("remainingTime")
                        or ""
                    ).strip()
                    if not val:
                        continue
                    bucket = grouped.setdefault(sn, {})
                    bucket.setdefault(ntype, []).append(val)
                for sn, bucket in grouped.items():
                    self._notif_summary[sn] = {
                        "alarm": min(bucket.get("alarm", []), default=""),
                        "reminder": min(bucket.get("reminder", []), default=""),
                        "timer": min(bucket.get("timer", []), default=""),
                    }
                for item in raw_list:
                    sn = str(item.get("serialNumber") or "")
                    if sn and sn not in grouped:
                        self._notif_summary[sn] = {"alarm": "", "reminder": "", "timer": ""}
        except Exception as err:
            _LOGGER.debug("Alexa notifications fetch skipped: %s", err)

        # 3. Alarm & notification volume per device
        try:
            r = await client.get(f"https://alexa.{self._region}/api/device-notification-state", headers=headers)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                for entry in r.json().get("deviceNotificationStates") or []:
                    sn = str(entry.get("deviceSerialNumber") or "")
                    vol = entry.get("volumeLevel")
                    if sn and vol is not None:
                        try:
                            self._alarm_vol_map[sn] = max(0, min(100, int(round(float(vol)))))
                        except (TypeError, ValueError):
                            pass
                    if sn and "ascendingAlarm" in entry:
                        self._ascending_map[sn] = bool(entry.get("ascendingAlarm"))
        except Exception as err:
            _LOGGER.debug("Alexa notification volume fetch skipped: %s", err)

        # 4. Device preferences (Amazon Kids)
        try:
            r = await client.get(f"https://alexa.{self._region}/api/device-preferences", headers=headers)
            if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
                for entry in r.json().get("devicePreferences") or []:
                    sn = str(entry.get("deviceSerialNumber") or "")
                    if sn and "freeTimeEnabled" in entry:
                        self._kids_map[sn] = bool(entry.get("freeTimeEnabled"))
        except Exception as err:
            _LOGGER.debug("Alexa device preferences fetch skipped: %s", err)

    async def _async_update_data(self) -> dict[str, DeviceRecord]:
        raw_list = await self._fetch_devices_raw()
        await self._ensure_customer_id()
        await self._refresh_extra_alexa_states(raw_list)

        now_ts = time.time()
        should_poll_players = (now_ts - self._player_poll_ts >= 180.0) or self._player_poll_ts == 0.0
        if should_poll_players:
            self._player_poll_ts = now_ts

        records: dict[str, DeviceRecord] = {}
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            serial = str(item.get("serialNumber") or "").strip()
            if not serial:
                continue
            name = str(item.get("accountName") or serial).strip()
            family = str(item.get("deviceFamily") or "ECHO").upper()
            dev_type = str(item.get("deviceType") or "")
            online = bool(item.get("online", True))
            fire_tv = _is_fire_tv(item)
            self._raw_devices[serial] = item
            if not self._customer_id and item.get("deviceOwnerCustomerId"):
                self._customer_id = str(item["deviceOwnerCustomerId"]).strip()

            state_info = self._last_state.get(
                serial,
                {
                    "state": "idle",
                    "volume_pct": 50,
                    "volume_level": 0.5,
                    "muted": False,
                    "title": "",
                    "artist": "",
                    "album": "",
                    "artwork": "",
                },
            )
            if should_poll_players and online and dev_type and family not in ("WHA", "VOX", "APPS"):
                raw_state = await self._fetch_player_state(serial, dev_type)
                if isinstance(raw_state, dict):
                    state_info = _normalize_device_state(raw_state)
                    self._last_state[serial] = state_info

            vol_pct = state_info.get("volume_pct")
            muted = bool(state_info.get("muted", False))

            controls: dict[str, ControlSpec] = {
                "player": ControlSpec(
                    key="player",
                    name=name,
                    platform="media_player",
                    value=state_info.get("state", "idle"),
                    icon="mdi:television-play" if fire_tv else "mdi:speaker",
                    attributes={
                        "volume_level": state_info.get("volume_level"),
                        "is_volume_muted": muted,
                        "media_title": state_info.get("title") or None,
                        "media_artist": state_info.get("artist") or None,
                        "media_album_name": state_info.get("album") or None,
                        "entity_picture": state_info.get("artwork") or None,
                        "device_kind": "fire_tv" if fire_tv else "echo",
                    },
                    meta={"fire_tv": fire_tv, "serial": serial},
                ),
                "volume": ControlSpec(
                    key="volume",
                    name="Volume",
                    platform="number",
                    value=vol_pct if vol_pct is not None else 50,
                    icon="mdi:volume-high",
                    unit="%",
                    min_value=0,
                    max_value=100,
                    step=1,
                ),
                "mute": ControlSpec(
                    key="mute",
                    name="Mute",
                    platform="switch",
                    value=muted,
                    icon="mdi:volume-off" if muted else "mdi:volume-high",
                ),
                "do_not_disturb": ControlSpec(
                    key="do_not_disturb",
                    name="Do Not Disturb",
                    platform="switch",
                    value=bool(self._dnd_map.get(serial, False)),
                    icon="mdi:minus-circle-off",
                ),
                "repeat": ControlSpec(
                    key="repeat",
                    name="Repeat",
                    platform="switch",
                    value=bool(self._repeat_map.get(serial, False)),
                    icon="mdi:repeat",
                ),
                "shuffle": ControlSpec(
                    key="shuffle",
                    name="Shuffle",
                    platform="switch",
                    value=bool(self._shuffle_map.get(serial, False)),
                    icon="mdi:shuffle",
                ),
                "alarm_volume": ControlSpec(
                    key="alarm_volume",
                    name="Alarm and Notification Volume",
                    platform="number",
                    value=int(self._alarm_vol_map.get(serial, 50)),
                    icon="mdi:alarm-note",
                    unit="%",
                    min_value=0,
                    max_value=100,
                    step=1,
                    entity_category="config",
                ),
                "alarm_sound": ControlSpec(
                    key="alarm_sound",
                    name="Alarm Sound",
                    platform="select",
                    value=self._alarm_sound_map.get(serial, _DEFAULT_ALARM_SOUNDS[0]),
                    options=list(_DEFAULT_ALARM_SOUNDS),
                    icon="mdi:alarm-check",
                    entity_category="config",
                ),
                "amazon_kids": ControlSpec(
                    key="amazon_kids",
                    name="Amazon Kids",
                    platform="switch",
                    value=bool(self._kids_map.get(serial, False)),
                    icon="mdi:account-child",
                    entity_category="config",
                ),
                "ascending_alarm": ControlSpec(
                    key="ascending_alarm",
                    name="Ascending Alarm",
                    platform="switch",
                    value=bool(self._ascending_map.get(serial, True)),
                    icon="mdi:alarm-plus",
                    entity_category="config",
                ),
                "restart": ControlSpec(
                    key="restart",
                    name="Restart",
                    platform="button",
                    icon="mdi:restart",
                    entity_category="config",
                ),
                "next_alarm": ControlSpec(
                    key="next_alarm",
                    name="Next Alarm",
                    platform="sensor",
                    value=(self._notif_summary.get(serial) or {}).get("alarm") or "None",
                    icon="mdi:alarm",
                ),
                "next_reminder": ControlSpec(
                    key="next_reminder",
                    name="Next Reminder",
                    platform="sensor",
                    value=(self._notif_summary.get(serial) or {}).get("reminder") or "None",
                    icon="mdi:hand-pointing-up",
                ),
                "next_timer": ControlSpec(
                    key="next_timer",
                    name="Next Timer",
                    platform="sensor",
                    value=(self._notif_summary.get(serial) or {}).get("timer") or "None",
                    icon="mdi:timer-outline",
                ),
                "amazon_kids_state": ControlSpec(
                    key="amazon_kids_state",
                    name="Amazon Kids Status",
                    platform="sensor",
                    value="On" if self._kids_map.get(serial, False) else "Off",
                    icon="mdi:account-child",
                ),
                "volume_up": ControlSpec(
                    key="volume_up",
                    name="Volume Up",
                    platform="button",
                    icon="mdi:volume-plus",
                ),
                "volume_down": ControlSpec(
                    key="volume_down",
                    name="Volume Down",
                    platform="button",
                    icon="mdi:volume-minus",
                ),
                "play_music": ControlSpec(
                    key="play_music",
                    name="Play Music / Search Song",
                    platform="text",
                    value=self._last_text.get((serial, "play_music"), ""),
                    icon="mdi:music-note-plus",
                ),
                "voice_command": ControlSpec(
                    key="voice_command",
                    name="Voice Command",
                    platform="text",
                    value=self._last_text.get((serial, "voice_command"), ""),
                    icon="mdi:microphone-message",
                ),
                "announce": ControlSpec(
                    key="announce",
                    name="Announcement / Notification",
                    platform="text",
                    value=self._last_text.get((serial, "announce"), ""),
                    icon="mdi:bullhorn",
                ),
                "notify": ControlSpec(
                    key="notify",
                    name="Notify",
                    platform="notify",
                    icon="mdi:bell-ring-outline",
                ),
            }
            if fire_tv:
                controls["launch_app"] = ControlSpec(
                    key="launch_app",
                    name="Launch App",
                    platform="text",
                    value=self._last_text.get((serial, "launch_app"), ""),
                    icon="mdi:application-export",
                )
            else:
                controls["drop_in"] = ControlSpec(
                    key="drop_in",
                    name="Drop-In Call",
                    platform="button",
                    icon="mdi:phone-in-talk",
                )

            if serial in self._temp_map and self._temp_map[serial] is not None:
                controls["temperature"] = ControlSpec(
                    key="temperature",
                    name="Temperature",
                    platform="sensor",
                    value=self._temp_map[serial],
                    unit="°C",
                    device_class="temperature",
                    icon="mdi:thermometer",
                )
            records[serial] = DeviceRecord(
                device_id=serial,
                name=name,
                manufacturer="Amazon",
                model="Fire TV" if fire_tv else f"Echo ({family})",
                online=online,
                controls=controls,
                sw_version=str(item.get("softwareVersion") or "") or None,
                extra_attributes={
                    "serial": serial,
                    "region": self._region,
                    "fire_tv": fire_tv,
                    "firmware": item.get("softwareVersion") or "",
                },
            )

        return records

    async def async_send_command(self, device_id: str, key: str, value: Any) -> bool:
        raw = self._raw_devices.get(device_id)
        if not raw:
            _LOGGER.warning("Alexa command %s skipped: unknown device %s", key, device_id)
            return False
        dev_type = str(raw.get("deviceType") or "")
        fire_tv = _is_fire_tv(raw)
        state = self._last_state.setdefault(
            device_id,
            {
                "state": "idle",
                "volume_pct": 50,
                "volume_level": 0.5,
                "muted": False,
            },
        )

        ok = False
        status = 0
        detail = ""
        try:
            if key == "volume":
                pct = max(0, min(100, int(round(float(value)))))
                ok, status, detail = await self._set_volume_level(device_id, pct)
                if ok:
                    state["volume_pct"] = pct
                    state["volume_level"] = pct / 100.0
                    state["muted"] = pct == 0
            elif key == "volume_up":
                pct = min(100, int(state.get("volume_pct") or 50) + 10)
                ok, status, detail = await self._set_volume_level(device_id, pct)
                if ok:
                    state["volume_pct"] = pct
                    state["volume_level"] = pct / 100.0
                    state["muted"] = False
            elif key == "volume_down":
                pct = max(0, int(state.get("volume_pct") or 50) - 10)
                ok, status, detail = await self._set_volume_level(device_id, pct)
                if ok:
                    state["volume_pct"] = pct
                    state["volume_level"] = pct / 100.0
                    state["muted"] = pct == 0
            elif key == "mute":
                muted = bool(value)
                if muted:
                    cur = int(state.get("volume_pct") or 40)
                    if cur > 0:
                        self._pre_mute_vol[device_id] = cur
                    target = 0
                else:
                    target = max(10, int(self._pre_mute_vol.get(device_id) or 40))
                ok, status, detail = await self._set_volume_level(device_id, target)
                if ok:
                    state["muted"] = muted
                    state["volume_pct"] = target
                    state["volume_level"] = target / 100.0
            elif key == "do_not_disturb":
                enabled = bool(value)
                ok, status, detail = await self._alexa_request(
                    "PUT",
                    "/api/dnd/status",
                    json_body={"deviceSerialNumber": device_id, "deviceType": dev_type, "enabled": enabled},
                )
                if ok:
                    self._dnd_map[device_id] = enabled
            elif key == "repeat":
                enabled = bool(value)
                ok, status, detail = await self._send_np_command(
                    device_id, {"type": "RepeatCommand", "repeat": enabled}
                )
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(
                        device_id, "repeat on" if enabled else "repeat off"
                    )
                if ok:
                    self._repeat_map[device_id] = enabled
            elif key == "shuffle":
                enabled = bool(value)
                ok, status, detail = await self._send_np_command(
                    device_id, {"type": "ShuffleCommand", "shuffle": enabled}
                )
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(
                        device_id, "shuffle on" if enabled else "shuffle off"
                    )
                if ok:
                    self._shuffle_map[device_id] = enabled
            elif key == "alarm_volume":
                pct = max(0, min(100, int(round(float(value)))))
                ok, status, detail = await self._alexa_request(
                    "PUT",
                    f"/api/device-notification-state/{dev_type}/{device_id}",
                    json_body={"deviceSerialNumber": device_id, "deviceType": dev_type, "volumeLevel": pct},
                )
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(
                        device_id, f"set alarm volume to {pct} percent"
                    )
                if ok:
                    self._alarm_vol_map[device_id] = pct
            elif key == "alarm_sound":
                choice = str(value or "").strip()
                if choice:
                    ok, status, detail = await self._send_text_command(
                        device_id, f"set my alarm sound to {choice}"
                    )
                    if ok:
                        self._alarm_sound_map[device_id] = choice
            elif key == "amazon_kids":
                enabled = bool(value)
                ok, status, detail = await self._send_text_command(
                    device_id, "turn on amazon kids" if enabled else "turn off amazon kids"
                )
                if ok:
                    self._kids_map[device_id] = enabled
            elif key == "ascending_alarm":
                enabled = bool(value)
                ok, status, detail = await self._alexa_request(
                    "PUT",
                    f"/api/device-notification-state/{dev_type}/{device_id}",
                    json_body={"deviceSerialNumber": device_id, "deviceType": dev_type, "ascendingAlarm": enabled},
                )
                if ok:
                    self._ascending_map[device_id] = enabled
            elif key == "restart":
                ok, status, detail = await self._send_text_command(device_id, "restart")
            elif key == "media_play":
                ok, status, detail = await self._send_np_command(device_id, {"type": "PlayCommand"})
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(device_id, "resume")
                if ok:
                    state["state"] = "playing"
            elif key == "media_pause":
                ok, status, detail = await self._send_np_command(device_id, {"type": "PauseCommand"})
                if not ok and status != 429:
                    ok, status, detail = await self._send_stop_sequence(device_id)
                if ok:
                    state["state"] = "paused"
            elif key == "media_stop":
                ok, status, detail = await self._send_stop_sequence(device_id)
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(device_id, "stop")
                if ok:
                    state["state"] = "idle"
            elif key == "media_next":
                ok, status, detail = await self._send_np_command(device_id, {"type": "NextCommand"})
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(device_id, "next")
            elif key == "media_previous":
                ok, status, detail = await self._send_np_command(device_id, {"type": "PreviousCommand"})
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(device_id, "previous")
            elif key == "play_music":
                query = str(value or "").strip()
                self._last_text[(device_id, "play_music")] = query
                if query:
                    ok, status, detail = await self._async_play_music_with_provider(
                        device_id, query, self._music_provider.get(device_id, "")
                    )
            elif key == "launch_app":
                app = str(value or "").strip()
                self._last_text[(device_id, "launch_app")] = app
                if app:
                    cmd = app if app.lower().startswith("open ") else f"open {app}"
                    ok, status, detail = await self._send_text_command(device_id, cmd)
            elif key == "voice_command":
                cmd = str(value or "").strip()
                self._last_text[(device_id, "voice_command")] = cmd
                if cmd:
                    ok, status, detail = await self._send_text_command(device_id, cmd)
            elif key == "announce":
                msg = str(value or "").strip()
                self._last_text[(device_id, "announce")] = msg
                if msg:
                    ok, status, detail = await self._send_announcement(device_id, msg)
                    if not ok and status != 429:
                        ok, status, detail = await self._send_speak(device_id, msg)
            elif key == "notify":
                if isinstance(value, dict):
                    msg = str(value.get("message") or "").strip()
                    title = str(value.get("title") or "MS Smart Home").strip() or "MS Smart Home"
                    extra = value.get("data") if isinstance(value.get("data"), dict) else {}
                    ntype = str(extra.get("type") or value.get("type") or "announce").strip().lower()
                else:
                    msg = str(value or "").strip()
                    title = "MS Smart Home"
                    ntype = "announce"
                if msg:
                    self._last_text[(device_id, "announce")] = msg
                    if ntype == "tts":
                        ok, status, detail = await self._send_speak(device_id, msg)
                    elif ntype in ("voice_command", "command"):
                        ok, status, detail = await self._send_text_command(device_id, msg)
                    else:
                        ok, status, detail = await self._send_announcement(device_id, msg, title=title)
                        if not ok and status != 429:
                            ok, status, detail = await self._send_speak(device_id, msg)
            elif key == "tts":
                msg = str(value or "").strip()
                if msg:
                    ok, status, detail = await self._send_speak(device_id, msg)
            elif key == "drop_in":
                if fire_tv:
                    raise HomeAssistantError(
                        "Amazon restricts two-way Drop-In calling to compatible Echo devices."
                    )
                target_name = str(raw.get("accountName") or "")
                cid = await self._ensure_customer_id(device_id)
                ok, status, detail = await self._send_sequence(
                    device_id,
                    "Alexa.Notifications.DropIn",
                    {
                        "customerId": cid,
                        "notificationMessage": f"Drop in on {target_name}",
                        "alexaUrl": "#v2/comms/conversation-list?showDropInDialog=true",
                        "title": "MS Smart Home Drop-In",
                    },
                    root_skill_id="amzn1.ask.1p.action.dropin",
                )
                if not ok and status != 429:
                    ok, status, detail = await self._send_text_command(device_id, f"drop in on {target_name}")
            else:
                return False
        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.warning("Alexa command %s=%r failed on %s: %s", key, value, device_id, err)
            raise HomeAssistantError(f"Alexa command '{key}' failed: {err}") from err

        if not ok:
            raise HomeAssistantError(
                f"Amazon rejected '{key}' on {raw.get('accountName') or device_id} (HTTP {status}: {detail or 'error'})."
            )

        self.async_set_updated_data(self.data or {})
        return True

    async def _async_play_music_with_provider(
        self, device_id: str, query: str, provider_id: str = ""
    ) -> tuple[bool, int, str]:
        raw = self._raw_devices.get(device_id) or {}
        dt = str(raw.get("deviceType") or "")
        cid = await self._ensure_customer_id(device_id)
        pid = (provider_id or "").strip().upper()
        self._music_provider[device_id] = pid
        label = _MUSIC_PROVIDER_NAMES.get(pid, "")
        clean_q = query.strip()

        # Primary: Alexa.Music.PlaySearchPhrase for built-in Amazon provider IDs
        if pid in _ALEXAPY_MUSIC_IDS:
            ok, status, detail = await self._send_sequence(
                device_id,
                "Alexa.Music.PlaySearchPhrase",
                {
                    "deviceType": dt,
                    "deviceSerialNumber": device_id,
                    "locale": self._device_locale(device_id),
                    "customerId": cid,
                    "musicProviderId": pid,
                    "searchPhrase": clean_q,
                    "sanitizedSearchPhrase": clean_q,
                },
            )
            if ok or status == 429:
                return ok, status, detail
            _LOGGER.debug("PlaySearchPhrase(%s) failed HTTP %s; falling back to TextCommand", pid, status)

        # Reliable universal path (also handles JioSaavn, Gaana, Wynk, Default & Fire TV!)
        phrase = f"play {clean_q} on {label}" if label else (clean_q if clean_q.lower().startswith("play ") else f"play {clean_q}")
        return await self._send_text_command(device_id, phrase)

    async def async_send_text_action(
        self, device_id: str, field: str, message: str, provider: str = ""
    ) -> bool:
        """Execute any Alexa / Fire TV text action (announce, play_music, launch_app, voice_command)."""
        if field not in ("announce", "play_music", "launch_app", "voice_command"):
            return False
        msg = (message or "").strip()
        if not msg:
            return False
        self._last_action_error = ""
        if field == "play_music":
            self._music_provider[device_id] = (provider or "").strip().upper()
        try:
            return await self.async_send_command(device_id, field, msg)
        except HomeAssistantError as err:
            self._last_action_error = str(err)
            _LOGGER.warning("Alexa text action %s failed on %s: %s", field, device_id, err)
            return False

    async def async_announce_text(self, device_id: str, message: str) -> bool:
        """Send a text announcement to an Echo or Fire TV device."""
        return await self.async_send_text_action(device_id, "announce", message)

    async def async_announce_audio_url(
        self, device_id: str, audio_url: str, fallback_text: str = ""
    ) -> dict[str, Any]:
        """Play a recorded voice MP3 announcement via Alexa SSML (with Speak & text fallback)."""
        if device_id not in self._raw_devices:
            return {"ok": False, "error": "Device not ready."}
        ssml = f'<speak><audio src="{audio_url}"/></speak>'
        ok, status, detail = await self._send_announcement(
            device_id, ssml, is_ssml=True, title="Voice Announcement"
        )
        if ok:
            return {"ok": True, "mode": "audio", "detail": "Recorded voice announcement sent!"}
        ok2, status2, detail2 = await self._send_speak(device_id, ssml)
        if ok2:
            return {"ok": True, "mode": "audio", "detail": "Recorded voice clip played!"}
        if fallback_text.strip():
            ok3 = await self.async_announce_text(device_id, fallback_text.strip())
            return {
                "ok": ok3,
                "mode": "text_fallback",
                "detail": "Sent your spoken words via Alexa voice."
                if ok3
                else f"Could not send announcement (HTTP {status2 or status}: {detail2 or detail}).",
            }
        return {"ok": False, "error": f"Amazon rejected the audio clip URL (HTTP {status2 or status}: {detail2 or detail})."}

    async def async_shutdown(self) -> None:
        await self._reset_alexapy_login()
        if self._http is not None and not self._http.is_closed:
            try:
                await self._http.aclose()
            except Exception:
                pass
            self._http = None
        await super().async_shutdown()
