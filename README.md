# MS Smart Home Integration

Unified Home Assistant custom integration (`ms_smart_home`) consolidating **11 smart home and camera providers** behind a single setup menu.

## Included Providers
1. **MS IP Cam** (Android phone camera with `_msipcam._tcp.` auto-discovery, On-Demand `/wake`, `/snapshot`, flash, lens, mode, orientation, shutter)
2. **V-Guard Smart 2.0** (Email/password & OTP, inverters, retro switches, AES-128-CBC)
3. **Qubo Smart Home** (Email/password + Phone OTP, cameras, bulbs, plugs, purifiers, heaters, locks, sensors)
4. **Hikvision EZVIZ** (Consumer v6/v5 + MFA, Open Platform HLS, PTZ & ISAPI fallback)
5. **CP Plus EZYKAM+** (QR login, cameras, online status, PTZ)
6. **Local RTSP / ONVIF Camera** (WS-Discovery + TCP 554 scan, RTSP path resolver, ONVIF PTZ)
7. **Tuya / Smart Life** (QR login, AES-GCM/HMAC sharing API, switches, lights, fans, sensors, cameras)
8. **TP-Link Tapo** (Cloud v1/v2 + MFA, local UDP discovery + KLAP v1/v2 control, energy plugs, bulbs, cameras)
9. **Atomberg** (Developer Cloud v2/v1 + local UDP 5600/5625, rate-limit backoff)
10. **EvolvIoT** (REST discovery and control)
11. **Panasonic MirAIe** (AC climate control + Eco, Powerful, Display, Clean, Beep, Convertible)

*(Matter and Home Assistant are intentionally excluded since they are native to Home Assistant.)*

## Install via HACS
1. Open **HACS → Integrations → ⋮ → Custom repositories**.
2. Add URL: `https://github.com/Dostified/MS-Smart-Home-Integration` with category **Integration**.
3. Download **MS Smart Home Integration** (`v1.0.0`) and restart Home Assistant.
4. Go to **Settings → Devices & Services → Add Integration → MS Smart Home Integration**.
