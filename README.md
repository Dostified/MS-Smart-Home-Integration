# MS Smart Home Integration

![Developed by Mukesh](https://raw.githubusercontent.com/Dostified/MS-Smart-Home-Integration/main/custom_components/ms_smart_home/brand/marketplace_header.png)

<p align="center">
  <a href="https://whatsapp.com/channel/0029Va8zuwILCoX7PJQRD71K"><img src="https://img.shields.io/badge/WhatsApp-1fa855?style=for-the-badge&logo=whatsapp&logoColor=white" alt="WhatsApp" /></a>
  <a href="https://t.me/Dostified"><img src="https://img.shields.io/badge/Telegram-1e96c8?style=for-the-badge&logo=telegram&logoColor=white" alt="Telegram" /></a>
  <a href="https://www.instagram.com/Dostified"><img src="https://img.shields.io/badge/Instagram-E4405F?style=for-the-badge&logo=instagram&logoColor=white" alt="Instagram" /></a>
  <a href="https://www.facebook.com/Dostified"><img src="https://img.shields.io/badge/Facebook-1877F2?style=for-the-badge&logo=facebook&logoColor=white" alt="Facebook" /></a>
  <a href="https://twitter.com/dostified"><img src="https://img.shields.io/badge/X-000000?style=for-the-badge&logo=x&logoColor=white" alt="X" /></a>
  <a href="https://youtube.com/@Dostified"><img src="https://img.shields.io/badge/YouTube-FF0000?style=for-the-badge&logo=youtube&logoColor=white" alt="YouTube" /></a>
</p>

---

## Features

- **Self-healing Multi-Home Mesh Sync** — Link 3, 4, 5+ Home Assistants directly with zero single point of failure
- **Mobile & Desktop App Pairing** — Instant QR code scanning (contains both URL & pairing code inside one QR)
- **Auto-share HomeKit Bridge & Dashboard Devices** — Automatically syncs devices carried by shared bridges and dashboards
- **Amazon Alexa & Fire TV** — 52-char 2FA Key or Cookie-Editor sign-in, volume, mute, music search, Fire TV app launch, voice commands, announcements & Echo Drop-In
- **Smart Home Brands** — **V-Guard Smart 2.0**, **Qubo**, **Hikvision EZVIZ**, **CP Plus EZYKAM+**, **Tuya / Smart Life**, **TP-Link Tapo**, **Atomberg**, **EvolvIoT**, **Panasonic MirAIe**, **MS IP Cam**, and **Local RTSP / ONVIF**

## Release Notes / Changelog

- **v1.9.24** — **Three root-cause fixes from live Home Assistant logs:**
  1. **Qubo (`HTTP 404: ERR_UNKNOWN_001` fixed):** fixed poisoned `Subscriber-Key` header (where OTP sign-in & token refreshes kept an expired temporary OTP token instead of `accessToken`, causing Qubo's gateway to return `HTTP 404 ERR_UNKNOWN_001`), restored `"Content-Type": "application/json"`, added JWT `exp` decoding + multi-profile OTP selection + entity-level `/devices/self` fallback, and auto-heals existing Qubo entries on restart.
  2. **Xiaomi Home (`Bearer` auth, Paste Redirect URL & custom-domain redirect fixed):** matched `XiaoMi/ha_xiaomi_home`'s exact header **`Authorization: Bearer<access_token>` (without space)**, queried regional **`i2.ha.api.io.mi.com` FIRST** with integer `client_id` + matching `ha.<uuid>` `device_id` so single-use OAuth codes are never burned on China's server, added automatic `refresh_token` renewal + `/homeroom/gethome` → `/home/device_list_page` discovery (auto-heals already-added Xiaomi entries!), and replaced the stuck spinner on custom domains (`redmi.dostified.com` / Termux) with a unified **Open Xiaomi Sign-In + Paste Redirect URL** dialog.
  3. **Amazon Alexa & Fire TV (`HTTP 429 Rate exceeded` & `/api/np/command -> 404 No routes found` fixed):** switched to `PitanguiBridge` iOS API User-Agent, added serialized `/api/behaviors/preview` rate-spacing (`1.6s`) + automatic exponential backoff on `HTTP 429` (`2.2s`→`12s`), cut background `/api/np/player` polling load so `alexa_media` coexists without exhausting Amazon's quota, matched exact `alexapy` `SerialNode` payloads (`AlexaAnnouncement`, `Alexa.TextCommand` with `skillId` inside `operationPayload`, `Alexa.DeviceControls.Stop`, `Alexa.Notifications.DropIn`), and routed `Play`/`Pause`/`Stop`/`Next`/`Prev` through `/api/endpoints` (`websiteApiUrl`) & behavior sequences when `alexa.<region>/api/np/command` returns `404`.
- **v1.9.23** — **Root-cause fix for Amazon Alexa & Fire TV controls:** removed the mocked `alexapy` login wrapper (which silently swallowed errors and returned fake success while only DND worked!) and now sends **every** control directly through our verified `httpx` client + cookies + `csrf` + `customerId`: **`/api/behaviors/preview`** (`Alexa.DeviceControls.Volume`, `Alexa.TextCommand` with `skillId: amzn1.ask.1p.tellalexa`, `Alexa.Announcement`, `Alexa.Speak`, `Alexa.Music.PlaySearchPhrase`), **`/api/np/command`** (`PlayCommand`, `PauseCommand`, `NextCommand`, `PreviousCommand`, `RepeatCommand`, `ShuffleCommand`, `VolumeLevelCommand`), `/api/dnd/status`, and `/api/device-notification-state`. Checks real HTTP status codes on every action and raises exact Amazon errors instead of falsely reporting success!
- **v1.9.22** — **Root-cause fix for Xiaomi India OAuth & cloud calls:** mapped India region to Xiaomi's real OAuth v2 host **`i2.ha.api.io.mi.com`** (`in.ha.api.io.mi.com` does not exist in DNS!) with automatic fallback to `sg.ha.api.io.mi.com` / `ha.api.io.mi.com`, fixed redirect-hop `serviceToken` cookie extraction for QR & password sign-in, added Return to Home Assistant button/auto-navigation in OAuth callback HTML, put **QR Code** first (instant, zero redirect on custom domains like `redmi.dostified.com`), and improved **Qubo** HTTP 404 handling (omits `Content-Type` on GET/DELETE, retries once with `User-UUID` repair & token refresh, logs exact Qubo error body)
- **v1.9.21** — Completed real **Xiaomi OAuth 2.0 token exchange** (`https://ha.api.io.mi.com/app/v2/ha/oauth/get_token` with `X-Client-BizId: haapi`, `X-Client-AppId`, `Bearer` `/app/v2` calls + `/home/device_list_page` fallback) + **Finish Browser Sign-In (Paste Redirect URL)** menu option & fallback for custom domains (e.g. `redmi.dostified.com`); also updated `MsSmartHomeClimate` to non-deprecated `native_*` temperature properties (removes all 3 HA 2027.11 warnings)
- **v1.9.20** — Fixed **Xiaomi Official Browser Sign-In** `wrong URL` error by matching `XiaoMi/ha_xiaomi_home`'s exact whitelisted OAuth `redirect_uri` format (`http://homeassistant.local:8123/api/webhook/...`) using Home Assistant's native webhook registry
- **v1.9.19** — Added **Xiaomi Home (Mi Home / MIoT-Spec-V2)** provider built from scratch (`xiaomi_home`): Email/Phone + Password or Token JSON sign-in, dynamic MIoT-Spec-V2 discovery across lights/fans/plugs/ACs/purifiers/sensors/cameras, RC4-signed Xiaomi Cloud API, and optional `go2rtc` / RTSP camera streaming
- **v1.9.18** — **Root-cause fix** so the unified inline **Mic / Provider / Search / Send** buttons **actually appear inside every Alexa & Fire TV input box** on Home Assistant's Controls page (fixed silent `document.appendChild(style)` `HierarchyRequestError` crash + added `.config` / `._config` / `label` attribute detection while keeping all `v1.9.17` sensors & controls intact)
- **v1.9.17** — Added full **Echo & Fire TV controls, sensors & configuration** matching official Alexa integrations: **Do Not Disturb**, **Repeat**, **Shuffle**, **Alarm & Notification Volume**, **Alarm Sound** picker, **Amazon Kids**, **Ascending Alarm**, **Restart** button, **Next Alarm**, **Next Reminder**, **Next Timer**, **Amazon Kids Status**, and **Firmware** info — alongside all unified inline input boxes
- **v1.9.16** — Implemented approved **unified single-row input boxes** inside the Alexa & Fire TV **Controls** card (replaces plain text rows cleanly with zero Shadow DOM button wrapping): **`[ Announcement | 🎤 | ➤ ]`**, **`[ Play Music | Provider ▼ | 🔍 ]`**, **`[ Voice Command | 🎤 | ➤ ]`**, **`[ Launch App | ➤ ]`**, keeping **all** existing controls (**Drop-In Call**, **Player**, **Mute**, **Volume**, **Volume Down**, **Volume Up**) intact
- **v1.9.15** — Removed separate Send/Search button rows and placed **action icons directly on the right side of each Alexa / Fire TV input row** (`[input][🎤][➤]` for **Announcement** & **Voice Command**, `[input][Provider ▼][🔍]` for **Play Music / Search Song**, `[input][➤]` for **Launch App**); upgraded Announcement recorder to **2 distinct modes** (**🎙️ Record Voice Clip** + **🗣️ Speak to Text** with clear error messages); added **Music Provider picker** (**Amazon Music, Spotify, JioSaavn, Apple Music, Gaana, Wynk Music, TuneIn**)
- **v1.9.14** — Added **Voice Recording (`🎤 Record` + preview)**, **Search (`🔍`)**, and explicit **`➤ Send` buttons** to **every** Amazon Alexa & Fire TV input field: **`Announcement / Notification`** (Record + Send), **`Play Music / Search Song`** (Search + Speak + Send), **`Launch App`** (App Search + Open), and **`Voice Command`** (Speak + Send) — as both native HA buttons on the device Controls card AND an inline action bar + optional **`custom:ms-alexa-announce-card`** dashboard card
- **v1.9.13** — Simplified **Amazon Alexa & Fire TV** sign-in to 2 reliable options (**Email + Password + 52-char 2FA Key** with full OAuth PKCE + TOTP + auto-renewing refresh token, and **Cookie-Editor JSON / Header / `/ap/maplanding` URL** verified directly against `alexa.<region>/api/bootstrap` & `devices-v2/device`); removed browser proxy option; fixed false *"Invalid credentials"* error banner so exact Amazon/cookie errors display clearly; added `reauth` support for expired entries
- **v1.9.11** — Fixed premature `maplanding` detection on Amazon email step + LAN sign-in tip
- **v1.9.10** — Forced IPv4, disabled HTTP/2, added connection retries & longer timeouts in `AlexaProxy`
- **v1.9.9** — Fixed `code_expired` pairing race + exact active host detection in QR codes
- **v1.9.4** — Razor-sharp `3×` Retina `Developed by Mukesh` card banner, centered HACS Marketplace header, official icon-only badges (WhatsApp, Telegram, Instagram, Facebook, X, YouTube — no email), and full changelog notes
- **v1.9.3** — Fixed Amazon Alexa & Fire TV browser login (absolute URL + non-blocking init)
- **v1.9.2** — Bordered `Developed by Mukesh` banner & official icon-only badges
- **v1.9.1** — QR code `scale=6` / `MEDIUM` + re-pair QR menu + Amazon browser login proxy
- **v1.9.0** — Amazon Alexa & Fire TV provider + `0. Home Assistant Sync` pinned at top
- **v1.8.13** — Added `Developed by Mukesh` branding & social links
- **v1.8.12** — Fixed `code_expired` pairing error + built-in QR code pairing
- **v1.8.11** — Pinned sync controls at top & grouped mirrored devices by home name
- **v1.8.10** — Renamed root menu label to `Home Assistant Sync (Multi-Home Mesh & App)`
- **v1.8.9** — Self-healing P2P auto-mesh (`mesh_intro`) + dedicated **Pair Mobile / Desktop App** menu
- **v1.8.8** — Full-mesh multi-HA sync, HomeKit API, and **Auto-share HomeKit Bridge / dashboard devices** switches
