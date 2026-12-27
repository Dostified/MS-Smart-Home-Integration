"""Voice-recorded & text announcement endpoints + frontend card for Amazon Alexa & Fire TV."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import pathlib
import secrets
import shutil
import tempfile
import time
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from ..const import CONF_PROVIDER, DOMAIN, PROVIDER_ALEXA, SW_VERSION

_LOGGER = logging.getLogger(__name__)

DATA_REGISTERED = "ms_smart_home_alexa_announce_registered"
DATA_AUDIO_CLIPS = "ms_smart_home_alexa_audio_clips"
DATA_NOTIFY_SERVICES = "ms_smart_home_alexa_notify_services"
CARD_JS_URL = f"/api/ms_smart_home/alexa_card.js?v={SW_VERSION}"
CARD_JS_FILE = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "alexa_announce_card.js"
_AUDIO_TTL_SECONDS = 300
_MAX_CLIPS = 20
_MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB safety cap


def _prune_clips(clips: dict[str, tuple[float, bytes]]) -> None:
    now = time.time()
    expired = [tok for tok, (ts, _data) in clips.items() if now - ts > _AUDIO_TTL_SECONDS]
    for tok in expired:
        clips.pop(tok, None)
    if len(clips) > _MAX_CLIPS:
        for tok, _val in sorted(clips.items(), key=lambda kv: kv[1][0])[: len(clips) - _MAX_CLIPS]:
            clips.pop(tok, None)


def _find_alexa_coordinators(hass: HomeAssistant) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    domain_data = hass.data.get(DOMAIN, {})
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_PROVIDER) != PROVIDER_ALEXA:
            continue
        coord = domain_data.get(entry.entry_id)
        if coord is not None:
            out.append((entry.entry_id, coord))
    return out


def _base_url_from_request(hass: HomeAssistant, request: web.Request) -> str:
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("X-Forwarded-Host") or request.host or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}"
    try:
        from homeassistant.helpers.network import get_url

        return get_url(hass, allow_external=True, allow_internal=True, prefer_external=True).rstrip("/")
    except Exception:
        return str(hass.config.external_url or hass.config.internal_url or "").rstrip("/")


async def _convert_to_alexa_mp3(raw_bytes: bytes, mime_type: str) -> bytes | None:
    """Convert browser-recorded WebM/OGG/WAV/MP4 audio to Alexa-compatible MP3 via ffmpeg."""
    mime = (mime_type or "").lower()
    if "mpeg" in mime or "mp3" in mime:
        return raw_bytes
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        _LOGGER.warning("ffmpeg not found; cannot transcode voice announcement to MP3")
        return None
    suffix = ".webm"
    if "ogg" in mime:
        suffix = ".ogg"
    elif "mp4" in mime or "m4a" in mime:
        suffix = ".m4a"
    elif "wav" in mime:
        suffix = ".wav"
    in_path = ""
    out_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as fin:
            fin.write(raw_bytes)
            in_path = fin.name
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as fout:
            out_path = fout.name
        proc = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-i",
            in_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-b:a",
            "48k",
            "-f",
            "mp3",
            out_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=25.0)
        if proc.returncode != 0:
            _LOGGER.warning("ffmpeg conversion failed: %s", stderr.decode("utf-8", errors="ignore"))
            return None
        data = pathlib.Path(out_path).read_bytes()
        return data if data else None
    except Exception as err:
        _LOGGER.warning("Voice announcement transcode error: %s", err)
        return None
    finally:
        for p in (in_path, out_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass


class AlexaDevicesView(HomeAssistantView):
    """List connected Amazon Alexa & Fire TV devices for the announcement UI."""

    url = "/api/ms_smart_home/alexa_devices"
    name = "api:ms_smart_home:alexa_devices"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request) -> web.Response:
        from .alexa import MUSIC_PROVIDERS

        devices: list[dict[str, Any]] = []
        for entry_id, coord in _find_alexa_coordinators(self._hass):
            for dev_id, dev in (coord.data or {}).items():
                devices.append(
                    {
                        "entry_id": entry_id,
                        "device_id": dev_id,
                        "name": dev.name,
                        "model": dev.model,
                        "online": bool(dev.online),
                        "fire_tv": bool((dev.extra_attributes or {}).get("fire_tv")),
                        "music_provider": getattr(coord, "_music_provider", {}).get(dev_id, ""),
                    }
                )
        devices.sort(key=lambda d: str(d.get("name") or "").lower())
        return web.json_response(
            {
                "devices": devices,
                "music_providers": [{"id": pid, "label": label} for pid, label in MUSIC_PROVIDERS],
            }
        )


class AlexaAnnounceView(HomeAssistantView):
    """Send a text or voice-recorded announcement to an Alexa / Fire TV device."""

    url = "/api/ms_smart_home/alexa_announce"
    name = "api:ms_smart_home:alexa_announce"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def post(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body."}, status=400)

        entry_id = str(body.get("entry_id") or "").strip()
        device_id = str(body.get("device_id") or "").strip()
        field = str(body.get("field") or "announce").strip().lower()
        if field not in ("announce", "play_music", "launch_app", "voice_command"):
            field = "announce"
        message = str(body.get("message") or "").strip()
        transcript = str(body.get("transcript") or message).strip()
        audio_b64 = str(body.get("audio_b64") or "").strip()
        mime_type = str(body.get("mime_type") or "audio/webm").strip()

        coord = None
        if entry_id:
            coord = self._hass.data.get(DOMAIN, {}).get(entry_id)
        if coord is None:
            for _eid, candidate in _find_alexa_coordinators(self._hass):
                if not device_id or device_id in (candidate.data or {}):
                    coord = candidate
                    break
        if coord is None or not device_id or device_id not in (coord.data or {}):
            return web.json_response({"ok": False, "error": "Alexa / Fire TV device not found."}, status=404)

        # Non-announcement voice/text fields (Play Music with provider, Launch App, Voice Command)
        if field != "announce":
            text = (message or transcript).strip()
            provider = str(body.get("provider") or "").strip().upper()
            if not text:
                return web.json_response({"ok": False, "error": "Enter text or speak first."}, status=400)
            ok = await coord.async_send_text_action(device_id, field, text, provider=provider)
            prov_suffix = f" on {provider.replace('_', ' ').title()}" if (field == "play_music" and provider) else ""
            labels = {
                "play_music": f'Playing "{text}"{prov_suffix}!',
                "launch_app": f'Opening "{text}"!',
                "voice_command": f'Sent command "{text}"!',
            }
            err_msg = getattr(coord, "_last_action_error", "") or "Amazon did not accept the request."
            return web.json_response(
                {
                    "ok": ok,
                    "mode": field,
                    "detail": labels.get(field, "Sent!") if ok else err_msg,
                    "error": "" if ok else err_msg,
                },
                status=200 if ok else 502,
            )

        # Voice-recorded clip path (Announcement)
        if audio_b64:
            if "," in audio_b64 and audio_b64.startswith("data:"):
                audio_b64 = audio_b64.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(audio_b64)
            except Exception:
                return web.json_response({"ok": False, "error": "Invalid audio recording data."}, status=400)
            if not raw_bytes or len(raw_bytes) > _MAX_AUDIO_BYTES:
                return web.json_response({"ok": False, "error": "Recording is empty or too large (max 10 MB)."}, status=400)

            mp3_bytes = await _convert_to_alexa_mp3(raw_bytes, mime_type)
            base_url = _base_url_from_request(self._hass, request)
            if mp3_bytes and base_url.startswith("https://"):
                clips = self._hass.data.setdefault(DATA_AUDIO_CLIPS, {})
                _prune_clips(clips)
                token = secrets.token_urlsafe(16)
                clips[token] = (time.time(), mp3_bytes)
                audio_url = f"{base_url}/api/ms_smart_home/alexa_audio/{token}.mp3"
                result = await coord.async_announce_audio_url(device_id, audio_url, fallback_text=transcript)
                if result.get("ok"):
                    return web.json_response(result)
            # Fallback to speech transcript if ffmpeg or HTTPS URL isn't available
            if transcript:
                ok = await coord.async_announce_text(device_id, transcript)
                return web.json_response(
                    {
                        "ok": ok,
                        "mode": "text_fallback",
                        "detail": "Sent your spoken words via Alexa voice."
                        if ok
                        else "Could not send announcement to Alexa.",
                    },
                    status=200 if ok else 502,
                )
            return web.json_response(
                {
                    "ok": False,
                    "error": "Voice clip needs HTTPS access and ffmpeg; please also allow microphone speech-to-text or type a message.",
                },
                status=400,
            )

        # Text announcement path
        if not message:
            return web.json_response({"ok": False, "error": "Type a message or record your voice first."}, status=400)
        ok = await coord.async_announce_text(device_id, message)
        err_msg = getattr(coord, "_last_action_error", "") or "Amazon did not accept the announcement."
        return web.json_response(
            {
                "ok": ok,
                "mode": "text",
                "detail": "Announcement sent!" if ok else err_msg,
                "error": "" if ok else err_msg,
            },
            status=200 if ok else 502,
        )


class AlexaAudioClipView(HomeAssistantView):
    """Serve temporary unguessable MP3 clips so Amazon Echo / Fire TV can play recorded voice."""

    url = "/api/ms_smart_home/alexa_audio/{token}.mp3"
    name = "api:ms_smart_home:alexa_audio"
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def get(self, request: web.Request, token: str) -> web.Response:
        clips: dict[str, tuple[float, bytes]] = self._hass.data.get(DATA_AUDIO_CLIPS, {})
        _prune_clips(clips)
        item = clips.get(token)
        if not item:
            return web.Response(status=404, text="Recording expired")
        return web.Response(
            body=item[1],
            content_type="audio/mpeg",
            headers={"Cache-Control": "no-store"},
        )


class AlexaCardJsView(HomeAssistantView):
    """Serve the MS Smart Home Announcement Recorder JS module."""

    url = "/api/ms_smart_home/alexa_card.js"
    name = "api:ms_smart_home:alexa_card_js"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        if not CARD_JS_FILE.exists():
            return web.Response(status=404, text="// missing alexa_announce_card.js")
        text = CARD_JS_FILE.read_text(encoding="utf-8")
        return web.Response(
            text=text,
            content_type="application/javascript",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )


def async_register(hass: HomeAssistant) -> None:
    """Register announcement HTTP views and inject the recorder + send button script once."""
    if hass.data.get(DATA_REGISTERED):
        return
    hass.data[DATA_REGISTERED] = True
    hass.http.register_view(AlexaDevicesView(hass))
    hass.http.register_view(AlexaAnnounceView(hass))
    hass.http.register_view(AlexaAudioClipView(hass))
    hass.http.register_view(AlexaCardJsView())
    try:
        from homeassistant.components.frontend import add_extra_js_url

        add_extra_js_url(hass, CARD_JS_URL)
    except Exception as err:
        _LOGGER.debug("Could not add extra JS URL for Alexa announce card: %s", err)


def register_device_notify_services(hass: HomeAssistant, entry_id: str, coordinator: Any) -> None:
    """Register notify.ms_smart_home_<device> and notify.ms_smart_home_all services."""
    from homeassistant.util import slugify

    registry: dict[str, list[str]] = hass.data.setdefault(DATA_NOTIFY_SERVICES, {})
    unregister_device_notify_services(hass, entry_id)

    registered: list[str] = []
    devices: dict[str, Any] = getattr(coordinator, "devices", {}) or {}
    device_ids = list(devices.keys())

    for dev_id, dev in devices.items():
        dev_name = str(getattr(dev, "name", "") or dev_id)
        svc_name = f"ms_smart_home_{slugify(dev_name) or slugify(dev_id)}"
        if svc_name in registered:
            svc_name = f"ms_smart_home_{slugify(dev_name)}_{slugify(dev_id[-6:])}"

        async def _send_one(call: Any, _did: str = dev_id, _coord: Any = coordinator) -> None:
            msg = str(call.data.get("message") or "").strip()
            if not msg:
                return
            title = str(call.data.get("title") or "MS Smart Home").strip() or "MS Smart Home"
            extra = call.data.get("data") if isinstance(call.data.get("data"), dict) else {}
            await _coord.async_send_command(
                _did,
                "notify",
                {"message": msg, "title": title, "data": extra},
            )

        hass.services.async_register("notify", svc_name, _send_one)
        registered.append(svc_name)

    if device_ids:
        all_svc = "ms_smart_home_all"

        async def _send_all(call: Any, _dids: list[str] = device_ids, _coord: Any = coordinator) -> None:
            msg = str(call.data.get("message") or "").strip()
            if not msg:
                return
            title = str(call.data.get("title") or "MS Smart Home").strip() or "MS Smart Home"
            extra = call.data.get("data") if isinstance(call.data.get("data"), dict) else {}
            for _did in _dids:
                try:
                    await _coord.async_send_command(
                        _did,
                        "notify",
                        {"message": msg, "title": title, "data": extra},
                    )
                except Exception as err:
                    _LOGGER.warning("notify.%s failed on %s: %s", all_svc, _did, err)

        if not hass.services.has_service("notify", all_svc):
            hass.services.async_register("notify", all_svc, _send_all)
            registered.append(all_svc)

    registry[entry_id] = registered
    if registered:
        _LOGGER.info("Registered Alexa notify services: %s", [f"notify.{s}" for s in registered])


def unregister_device_notify_services(hass: HomeAssistant, entry_id: str) -> None:
    """Remove notify.ms_smart_home_* services owned by this config entry."""
    registry: dict[str, list[str]] = hass.data.setdefault(DATA_NOTIFY_SERVICES, {})
    for svc_name in registry.pop(entry_id, []):
        if hass.services.has_service("notify", svc_name):
            hass.services.async_remove("notify", svc_name)
