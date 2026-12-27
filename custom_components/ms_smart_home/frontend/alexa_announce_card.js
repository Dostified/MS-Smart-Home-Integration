/* MS Smart Home — Unified Inline Alexa & Fire TV Input Controls (v1.9.18)
 *
 * Fixes:
 *  - Fixed silent HierarchyRequestError when root === document (append <style> to document.head)
 *  - Checks both .config and ._config, plus ha-textfield/ha-input label attributes & nested shadow DOM
 *  - Replaces each Alexa / Fire TV text row visually with the approved single-row input box:
 *      Announcement / Notification : [ icon ] [ Type message...     | 🎤 | ➤ ]  (+ 2-mode recorder)
 *      Play Music / Search Song    : [ icon ] [ Song, artist...   | Provider ▼ | 🔍 ]
 *      Voice Command               : [ icon ] [ Turn off light... | 🎤 | ➤ ]
 *      Launch App (Fire TV)        : [ icon ] [ YouTube, Netflix  | ➤ ]
 *  - Leaves ALL other controls & sensors completely untouched (DND, Repeat, Shuffle, Mute,
 *    Volume, Alarms, Reminders, Timers, Amazon Kids, Restart, Temperature, Drop-In Call, Player).
 */
(() => {
  const VERSION = "1.9.27";
  if (window.__msAlexaUnifiedVersion === VERSION) return;
  window.__msAlexaUnifiedVersion = VERSION;

  const DEFAULT_PROVIDERS = [
    { id: "", label: "Alexa Default" },
    { id: "AMAZON_MUSIC", label: "Amazon Music" },
    { id: "SPOTIFY", label: "Spotify" },
    { id: "JIOSAAVN", label: "JioSaavn" },
    { id: "APPLE_MUSIC", label: "Apple Music" },
    { id: "GAANA", label: "Gaana" },
    { id: "WYNK", label: "Wynk Music" },
    { id: "TUNEIN", label: "TuneIn" },
  ];

  const STYLE = `
    .ms-ax-row {
      display: flex; align-items: flex-start; gap: 16px;
      margin: 8px 0; width: 100%; box-sizing: border-box;
      font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    }
    .ms-ax-lead {
      width: 32px; height: 48px; display: flex; align-items: center; justify-content: center;
      color: var(--state-icon-color, var(--paper-item-icon-color, #44739e)); flex: 0 0 32px;
      cursor: pointer; border-radius: 8px; transition: background 0.15s ease, color 0.15s ease;
    }
    .ms-ax-lead:hover {
      background: rgba(3,169,244,0.14);
      color: var(--primary-color, #03a9f4);
    }
    .ms-ax-label.clickable { cursor: pointer; }
    .ms-ax-label.clickable:hover { color: var(--primary-color, #03a9f4); text-decoration: underline; }
    .ms-ax-lead svg { width: 22px; height: 22px; fill: currentColor; }
    .ms-ax-col { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
    .ms-ax-box {
      display: flex; align-items: center; gap: 5px;
      background: var(--mdc-text-field-fill-color, rgba(255,255,255,0.06));
      border: 1px solid var(--divider-color, rgba(255,255,255,0.14));
      border-bottom: 2px solid var(--secondary-text-color, rgba(255,255,255,0.42));
      border-radius: 6px 6px 2px 2px;
      padding: 6px 7px 6px 12px;
      transition: border-color 0.15s ease;
    }
    .ms-ax-box:focus-within { border-bottom-color: var(--primary-color, #03a9f4); }
    .ms-ax-field { flex: 1; min-width: 0; display: flex; flex-direction: column; }
    .ms-ax-label {
      font-size: 11px; line-height: 1.2;
      color: var(--secondary-text-color, rgba(255,255,255,0.62));
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .ms-ax-input {
      width: 100%; border: none; background: transparent; outline: none; padding: 2px 0 0 0;
      font-size: 14px; color: var(--primary-text-color, #f8fafc); min-width: 0;
      font-family: inherit;
    }
    .ms-ax-input::placeholder { color: var(--secondary-text-color, rgba(255,255,255,0.42)); }
    .ms-ax-prov {
      height: 32px; max-width: 112px; padding: 0 5px; border-radius: 6px;
      border: 1px solid var(--divider-color, rgba(255,255,255,0.22));
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
      font-size: 11.5px; font-weight: 500; cursor: pointer; flex: 0 0 auto;
    }
    .ms-ax-ibtn {
      width: 34px; height: 34px; border-radius: 999px; border: none; padding: 0;
      display: inline-flex; align-items: center; justify-content: center;
      cursor: pointer; color: #fff; flex: 0 0 34px;
      box-shadow: 0 1px 4px rgba(0,0,0,0.3);
      transition: transform 0.1s ease, opacity 0.15s ease, filter 0.15s ease;
    }
    .ms-ax-ibtn:hover { filter: brightness(1.08); }
    .ms-ax-ibtn:active { transform: scale(0.92); }
    .ms-ax-ibtn:disabled { opacity: 0.45; cursor: not-allowed; }
    .ms-ax-ibtn svg { width: 17px; height: 17px; fill: currentColor; pointer-events: none; }
    .ms-ax-mic { background: #ef4444; }
    .ms-ax-mic.active { background: #b91c1c; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-send { background: #03a9f4; }
    .ms-ax-search { background: #22c55e; }
    .ms-ax-drawer {
      display: flex; flex-direction: column; gap: 6px;
      padding: 8px 10px; border-radius: 10px;
      border: 1px solid rgba(3,169,244,0.4);
      background: rgba(3,169,244,0.1);
    }
    .ms-ax-drawer-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .ms-ax-pill {
      display: inline-flex; align-items: center; gap: 6px;
      padding: 6px 12px; border-radius: 999px; border: none;
      font-size: 12px; font-weight: 600; cursor: pointer; color: #fff;
    }
    .ms-ax-pill:disabled { opacity: 0.45; cursor: not-allowed; }
    .ms-ax-pill-clip { background: #ef4444; }
    .ms-ax-pill-clip.recording { background: #b91c1c; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-pill-stt { background: #8b5cf6; }
    .ms-ax-pill-stt.recording { background: #6d28d9; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-pill-dot { width: 7px; height: 7px; border-radius: 50%; background: #fff; }
    .ms-ax-pill-sec {
      background: rgba(255,255,255,0.1);
      color: var(--primary-text-color, #e5e7eb);
      border: 1px solid rgba(255,255,255,0.2);
    }
    .ms-ax-close {
      margin-left: auto; background: transparent; border: none;
      color: var(--secondary-text-color, #9ca3af); font-size: 12px; cursor: pointer; padding: 4px 6px;
    }
    .ms-ax-audio { width: 100%; height: 32px; }
    .ms-ax-status { font-size: 11.5px; color: var(--secondary-text-color, #9ca3af); }
    .ms-ax-status:empty { display: none; }
    .ms-ax-status.ok { color: #22c55e; }
    .ms-ax-status.err { color: #f87171; }
    @keyframes msAxPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.6; } }
    .ms-ax-card { padding: 16px; display: flex; flex-direction: column; gap: 6px; }
    .ms-ax-card-head { font-size: 16px; font-weight: 600; margin-bottom: 4px; display: flex; align-items: center; justify-content: space-between; }
  `;

  const ICONS = {
    announce: `<svg viewBox="0 0 24 24"><path d="M12,8H4A2,2 0 0,0 2,10V14A2,2 0 0,0 4,16H5V20A1,1 0 0,0 6,21H8A1,1 0 0,0 9,20V16H12L17,20V4L12,8M21.5,12C21.5,13.71 20.54,15.26 19,16V8C20.53,8.75 21.5,10.3 21.5,12Z"/></svg>`,
    play_music: `<svg viewBox="0 0 24 24"><path d="M12,3V13.55A4,4 0 1,0 14,17V7H18V3H12Z"/></svg>`,
    voice_command: `<svg viewBox="0 0 24 24"><path d="M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z"/></svg>`,
    launch_app: `<svg viewBox="0 0 24 24"><path d="M14,3V5H17.59L7.76,14.83L9.17,16.24L19,6.41V10H21V3M19,19H5V5H12V3H5C3.89,3 3,3.9 3,5V19A2,2 0 0,0 5,21H19A2,2 0 0,0 21,19V12H19V19Z"/></svg>`,
    mic: `<svg viewBox="0 0 24 24"><path d="M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z"/></svg>`,
    send: `<svg viewBox="0 0 24 24"><path d="M2,21L23,12L2,3V10L17,12L2,14V21Z"/></svg>`,
    search: `<svg viewBox="0 0 24 24"><path d="M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z"/></svg>`,
  };

  const META = {
    announce: { label: "Announcement / Notification", placeholder: "Type message or tap mic...", mic: true, clip: true, search: false },
    play_music: { label: "Play Music / Search Song", placeholder: "Song, artist, or playlist...", mic: false, clip: false, search: true },
    voice_command: { label: "Voice Command", placeholder: "e.g. turn off bedroom light", mic: true, clip: false, search: false },
    launch_app: { label: "Launch App", placeholder: "e.g. YouTube, Netflix, Prime Video", mic: false, clip: false, search: false },
  };

  function getHass() {
    const ha = document.querySelector("home-assistant");
    return ha && ha.hass ? ha.hass : null;
  }

  async function apiFetch(path, opts = {}) {
    const hass = getHass();
    if (!hass) throw new Error("Home Assistant not ready");
    if (typeof hass.fetchWithAuth === "function") return hass.fetchWithAuth(path, opts);
    const token = hass.auth && hass.auth.data && hass.auth.data.access_token;
    const headers = Object.assign({}, opts.headers || {}, token ? { Authorization: `Bearer ${token}` } : {});
    return fetch(path, Object.assign({}, opts, { headers }));
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onloadend = () => resolve(String(r.result || ""));
      r.onerror = reject;
      r.readAsDataURL(blob);
    });
  }

  let cachedDevices = [];
  let cachedProviders = DEFAULT_PROVIDERS;
  let cachedAt = 0;
  async function loadMeta(force = false) {
    if (!force && cachedDevices.length && Date.now() - cachedAt < 15000) {
      return { devices: cachedDevices, providers: cachedProviders };
    }
    try {
      const resp = await apiFetch("/api/ms_smart_home/alexa_devices");
      if (resp.ok) {
        const data = await resp.json();
        cachedDevices = Array.isArray(data.devices) ? data.devices : [];
        if (Array.isArray(data.music_providers) && data.music_providers.length) {
          cachedProviders = data.music_providers;
        }
        cachedAt = Date.now();
      }
    } catch (_) { /* ignore */ }
    return { devices: cachedDevices, providers: cachedProviders };
  }

  async function sendAction({ entry_id, device_id, field, message, provider, audioBlob, transcript }) {
    const payload = {
      entry_id, device_id, field,
      message: message || "",
      provider: provider || "",
      transcript: transcript || message || "",
    };
    if (audioBlob && field === "announce") {
      payload.audio_b64 = await blobToBase64(audioBlob);
      payload.mime_type = audioBlob.type || "audio/webm";
    }
    const resp = await apiFetch("/api/ms_smart_home/alexa_announce", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || data.detail || `Request failed (HTTP ${resp.status})`);
    }
    return data;
  }

  function fmtTime(sec) {
    return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
  }

  function createDualRecorder(onUpdate) {
    let activeMode = "";
    let mediaRecorder = null;
    let stream = null;
    let chunks = [];
    let recognition = null;
    let timer = null;
    let startedAt = 0;
    let audioBlob = null;
    let audioUrl = "";
    let transcript = "";

    const cleanup = () => {
      if (timer) { clearInterval(timer); timer = null; }
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
      if (recognition) { try { recognition.stop(); } catch (_) {} recognition = null; }
      mediaRecorder = null;
    };

    const emit = (extra = {}) => onUpdate(Object.assign({
      activeMode, audioBlob, audioUrl, transcript,
      seconds: activeMode ? Math.max(0, Math.floor((Date.now() - startedAt) / 1000)) : 0,
    }, extra));

    async function startClip() {
      stop();
      clearAudio();
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        emit({ error: "Voice Clip requires HTTPS (open Home Assistant via https://redmi.dostified.com)." });
        return;
      }
      if (!window.MediaRecorder) {
        emit({ error: "Audio recording is not supported in this browser. Try Speak to Text instead." });
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      } catch (err) {
        emit({ error: `Microphone permission denied: ${err.message || err}` });
        return;
      }
      chunks = [];
      const types = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
      const chosen = types.find((t) => { try { return MediaRecorder.isTypeSupported(t); } catch (_) { return false; } }) || "";
      try {
        mediaRecorder = chosen ? new MediaRecorder(stream, { mimeType: chosen }) : new MediaRecorder(stream);
      } catch (err) {
        cleanup();
        emit({ error: `Recorder error: ${err.message || err}` });
        return;
      }
      mediaRecorder.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) chunks.push(ev.data); };
      mediaRecorder.onerror = (ev) => {
        activeMode = ""; cleanup();
        emit({ error: (ev.error && ev.error.message) || "Recording failed" });
      };
      mediaRecorder.onstop = () => {
        if (chunks.length) {
          audioBlob = new Blob(chunks, { type: (mediaRecorder && mediaRecorder.mimeType) || chosen || "audio/webm" });
          audioUrl = URL.createObjectURL(audioBlob);
        }
        activeMode = ""; cleanup(); emit();
      };
      activeMode = "clip";
      startedAt = Date.now();
      try { mediaRecorder.start(250); } catch (err) { activeMode = ""; cleanup(); emit({ error: String(err) }); return; }
      timer = setInterval(() => emit(), 500);
      emit();
    }

    function startStt() {
      stop();
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        emit({ error: "Speak-to-Text needs Chrome / Edge on HTTPS." });
        return;
      }
      try {
        recognition = new SR();
        recognition.continuous = true;
        recognition.interimResults = true;
        recognition.lang = navigator.language || "en-IN";
        transcript = "";
        recognition.onresult = (ev) => {
          let txt = "";
          for (let i = 0; i < ev.results.length; i++) txt += ev.results[i][0].transcript + " ";
          transcript = txt.trim();
          emit();
        };
        recognition.onerror = (ev) => {
          const msg = ev.error === "not-allowed"
            ? "Microphone permission denied. Allow microphone in browser settings."
            : `Speech recognition error: ${ev.error || "unknown"}`;
          activeMode = ""; cleanup(); emit({ error: msg });
        };
        recognition.onend = () => {
          if (activeMode === "stt") { activeMode = ""; cleanup(); emit(); }
        };
        activeMode = "stt";
        startedAt = Date.now();
        recognition.start();
        timer = setInterval(() => emit(), 500);
        emit();
      } catch (err) {
        activeMode = ""; cleanup();
        emit({ error: `Speak-to-Text failed: ${err.message || err}` });
      }
    }

    function stop() {
      if (activeMode === "clip" && mediaRecorder) {
        try { mediaRecorder.stop(); } catch (_) { activeMode = ""; cleanup(); emit(); }
      } else if (activeMode === "stt" && recognition) {
        activeMode = ""; cleanup(); emit();
      }
    }

    function clearAudio() {
      if (audioUrl) { try { URL.revokeObjectURL(audioUrl); } catch (_) {} }
      audioBlob = null; audioUrl = ""; chunks = []; emit();
    }

    return { startClip, startStt, stop, clearAudio, getMode: () => activeMode };
  }

  function openMoreInfo(sourceEl, entityId) {
    if (!entityId) return;
    const ev = new CustomEvent("hass-more-info", {
      detail: { entityId },
      bubbles: true,
      composed: true,
    });
    const ha = document.querySelector("home-assistant");
    const target = (ha && ha.shadowRoot && ha.shadowRoot.querySelector("home-assistant-main")) || ha || sourceEl || document.body;
    target.dispatchEvent(ev);
  }

  function buildUnifiedRow({ field, initialValue = "", entityId = "", getDevice }) {
    const meta = META[field];
    const row = document.createElement("div");
    row.className = "ms-ax-row";
    row.setAttribute("data-ms-ax-unified", field);

    const lead = document.createElement("div");
    lead.className = "ms-ax-lead";
    lead.innerHTML = ICONS[field] || ICONS.announce;
    const openEntity = async (e) => {
      e.preventDefault();
      e.stopPropagation();
      let eid = entityId;
      if (!eid) {
        const dev = await getDevice();
        const hass = getHass();
        if (dev && hass && hass.states) {
          const slug = String(dev.name || "").toLowerCase().replace(/[^a-z0-9]+/g, "_");
          const kw = field === "announce" ? "announcement" : field;
          eid = Object.keys(hass.states).find((k) => k.startsWith("text.") && k.includes(slug) && k.includes(kw)) || "";
        }
      }
      if (eid) openMoreInfo(row, eid);
    };
    lead.title = entityId ? `Open ${entityId} (view / copy Entity ID)` : "Open entity details (view / copy Entity ID)";
    lead.addEventListener("click", openEntity);

    const col = document.createElement("div");
    col.className = "ms-ax-col";

    const box = document.createElement("div");
    box.className = "ms-ax-box";

    const fieldWrap = document.createElement("div");
    fieldWrap.className = "ms-ax-field";

    const label = document.createElement("div");
    label.className = "ms-ax-label clickable";
    label.textContent = meta.label;
    label.title = lead.title;
    label.addEventListener("click", openEntity);

    const input = document.createElement("input");
    input.type = "text";
    input.className = "ms-ax-input";
    input.placeholder = meta.placeholder;
    input.value = initialValue && initialValue !== "unknown" && initialValue !== "unavailable" ? initialValue : "";
    fieldWrap.append(label, input);
    box.appendChild(fieldWrap);

    const status = document.createElement("div");
    status.className = "ms-ax-status";
    const showStatus = (msg, kind = "") => {
      status.className = `ms-ax-status${kind ? " " + kind : ""}`;
      status.textContent = msg;
    };

    let provSelect = null;
    if (meta.search) {
      provSelect = document.createElement("select");
      provSelect.className = "ms-ax-prov";
      provSelect.title = "Music provider";
      cachedProviders.forEach((p) => {
        const o = document.createElement("option");
        o.value = p.id; o.textContent = p.label;
        provSelect.appendChild(o);
      });
      box.appendChild(provSelect);
      loadMeta().then(({ providers }) => {
        const prev = provSelect.value;
        provSelect.innerHTML = "";
        providers.forEach((p) => {
          const o = document.createElement("option");
          o.value = p.id; o.textContent = p.label;
          provSelect.appendChild(o);
        });
        if (prev) provSelect.value = prev;
        getDevice().then((d) => {
          if (d && d.music_provider && !provSelect.value) provSelect.value = d.music_provider;
        });
      });
    }

    const drawer = document.createElement("div");
    drawer.className = "ms-ax-drawer";
    drawer.style.display = "none";
    const drawerRow = document.createElement("div");
    drawerRow.className = "ms-ax-drawer-row";

    const clipBtn = document.createElement("button");
    clipBtn.type = "button";
    clipBtn.className = "ms-ax-pill ms-ax-pill-clip";
    clipBtn.innerHTML = `<span class="ms-ax-pill-dot"></span><span>Record Voice Clip</span>`;

    const sttBtn = document.createElement("button");
    sttBtn.type = "button";
    sttBtn.className = "ms-ax-pill ms-ax-pill-stt";
    sttBtn.textContent = "Speak to Text";

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "ms-ax-pill ms-ax-pill-sec";
    clearBtn.textContent = "Clear";
    clearBtn.style.display = "none";

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ms-ax-close";
    closeBtn.textContent = "Close";

    const audio = document.createElement("audio");
    audio.className = "ms-ax-audio";
    audio.controls = true;
    audio.style.display = "none";

    if (meta.clip) drawerRow.append(clipBtn, sttBtn, clearBtn, closeBtn);
    else drawerRow.append(sttBtn, closeBtn);
    drawer.append(drawerRow, audio);

    let micBtn = null;
    let recState = { activeMode: "", audioBlob: null, audioUrl: "", transcript: "", seconds: 0 };
    const recorder = createDualRecorder((st) => {
      recState = st;
      if (st.error) showStatus(st.error, "err");
      if (st.activeMode === "clip") {
        clipBtn.classList.add("recording");
        clipBtn.lastElementChild.textContent = `Stop (${fmtTime(st.seconds)})`;
        sttBtn.disabled = true;
        if (micBtn) micBtn.classList.add("active");
        showStatus(`Recording voice clip… ${fmtTime(st.seconds)}`);
      } else if (st.activeMode === "stt") {
        sttBtn.classList.add("recording");
        sttBtn.textContent = `Stop (${fmtTime(st.seconds)})`;
        clipBtn.disabled = true;
        if (micBtn) micBtn.classList.add("active");
        if (st.transcript) input.value = st.transcript;
        showStatus(st.transcript ? `Heard: "${st.transcript}"` : "Listening… speak now");
      } else {
        clipBtn.classList.remove("recording");
        clipBtn.lastElementChild.textContent = st.audioBlob ? "Re-record Clip" : "Record Voice Clip";
        sttBtn.classList.remove("recording");
        sttBtn.textContent = "Speak to Text";
        clipBtn.disabled = false;
        sttBtn.disabled = false;
        if (micBtn) micBtn.classList.remove("active");
        if (st.transcript) input.value = st.transcript;
        if (st.audioUrl) {
          audio.src = st.audioUrl;
          audio.style.display = "block";
          clearBtn.style.display = "inline-flex";
          if (!st.error) showStatus("Voice clip ready! Tap the blue Send icon on the right.");
        } else {
          audio.style.display = "none";
          audio.src = "";
          clearBtn.style.display = "none";
        }
      }
    });

    if (meta.mic) {
      micBtn = document.createElement("button");
      micBtn.type = "button";
      micBtn.className = "ms-ax-ibtn ms-ax-mic";
      micBtn.title = meta.clip ? "Record voice (2 options)" : "Speak command";
      micBtn.innerHTML = ICONS.mic;
      micBtn.addEventListener("click", (e) => {
        e.preventDefault(); e.stopPropagation();
        if (recorder.getMode()) { recorder.stop(); return; }
        drawer.style.display = drawer.style.display === "none" ? "flex" : "none";
      });
      box.appendChild(micBtn);
    }

    clipBtn.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      if (recorder.getMode() === "clip") recorder.stop(); else recorder.startClip();
    });
    sttBtn.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      if (recorder.getMode() === "stt") recorder.stop(); else recorder.startStt();
    });
    clearBtn.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      recorder.clearAudio();
      showStatus("Recording cleared.");
    });
    closeBtn.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      recorder.stop();
      drawer.style.display = "none";
    });

    const primaryBtn = document.createElement("button");
    primaryBtn.type = "button";
    primaryBtn.className = `ms-ax-ibtn ${meta.search ? "ms-ax-search" : "ms-ax-send"}`;
    primaryBtn.title = meta.search ? "Search & play song" : (field === "launch_app" ? "Open app" : "Send");
    primaryBtn.innerHTML = meta.search ? ICONS.search : ICONS.send;

    async function doSend() {
      const dev = await getDevice();
      if (!dev) { showStatus("Could not match this Alexa / Fire TV device.", "err"); return; }
      const message = input.value.trim();
      const hasAudio = field === "announce" && Boolean(recState.audioBlob);
      if (!hasAudio && !message) {
        showStatus(meta.search ? "Type a song name first." : "Type a message or record voice first.", "err");
        input.focus();
        return;
      }
      primaryBtn.disabled = true;
      showStatus(`Sending to ${dev.name}…`);
      try {
        const res = await sendAction({
          entry_id: dev.entry_id,
          device_id: dev.device_id,
          field,
          message,
          provider: provSelect ? provSelect.value : "",
          audioBlob: hasAudio ? recState.audioBlob : null,
          transcript: recState.transcript || message,
        });
        showStatus(`✓ ${res.detail || `Sent to ${dev.name}!`}`, "ok");
        if (hasAudio) { recorder.clearAudio(); drawer.style.display = "none"; }
      } catch (err) {
        showStatus(`✕ ${err.message || err}`, "err");
      } finally {
        primaryBtn.disabled = false;
      }
    }

    primaryBtn.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); doSend(); });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doSend(); } });
    box.appendChild(primaryBtn);

    col.append(box, drawer, status);
    row.append(lead, col);
    return row;
  }

  function walkShadow(root, cb) {
    if (!root) return;
    cb(root);
    const els = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of els) {
      if (el.shadowRoot) walkShadow(el.shadowRoot, cb);
    }
  }

  // SAFE style injector — fixes HierarchyRequestError when getRootNode() returns `document`!
  function ensureStyleIn(node) {
    try {
      const root = node && typeof node.getRootNode === "function" ? node.getRootNode() : document;
      const target = root === document ? (document.head || document.documentElement) : root;
      if (!target || !target.querySelector) return;
      if (target.querySelector(`style[data-ms-ax-style="${VERSION}"]`)) return;
      const st = document.createElement("style");
      st.setAttribute("data-ms-ax-style", VERSION);
      st.textContent = STYLE;
      target.appendChild(st);
    } catch (err) {
      console.warn("[MS-Alexa] style inject warning:", err);
    }
  }

  function collectTextHints(el) {
    const parts = [];
    const cfg = el.config || el._config || null;
    const entityId = String((cfg && cfg.entity) || "").toLowerCase();
    const hass = el.hass || getHass();
    const stateObj = hass && entityId && hass.states ? hass.states[entityId] : null;
    if (entityId) parts.push(entityId);
    if (stateObj && stateObj.attributes && stateObj.attributes.friendly_name) {
      parts.push(String(stateObj.attributes.friendly_name));
    }
    const checkAttrs = (n) => {
      if (!n || !n.getAttribute) return;
      for (const attr of ("label", "title", "aria-label", "placeholder", "name")) {
        const v = n.getAttribute(attr);
        if (v) parts.push(v);
      }
    };
    checkAttrs(el);
    walkShadow(el, (sub) => {
      if (sub === el) return;
      if (sub.querySelectorAll) {
        for (const child of sub.querySelectorAll("ha-textfield, ha-input, input, label, span, div.label")) {
          checkAttrs(child);
        }
      }
      if (sub.textContent && sub.textContent.length < 180) parts.push(sub.textContent);
    });
    return {
      combined: parts.join(" ").toLowerCase(),
      fname: String((stateObj && stateObj.attributes && stateObj.attributes.friendly_name) || "").toLowerCase(),
      stateObj,
      entityId,
    };
  }

  function detectField(combined) {
    if (combined.includes("announcement")) return "announce";
    if (combined.includes("play_music") || combined.includes("play music") || combined.includes("search song")) return "play_music";
    if (combined.includes("voice_command") || combined.includes("voice command")) return "voice_command";
    if (combined.includes("launch_app") || combined.includes("launch app")) return "launch_app";
    return "";
  }

  function findDeviceNameFromPage() {
    let name = "";
    walkShadow(document, (root) => {
      if (name || !root.querySelectorAll) return;
      for (const el of root.querySelectorAll("h1, .header .title, [slot='header'], ha-dialog-header")) {
        const txt = (el.textContent || "").trim();
        if (txt && txt.length < 80 && txt !== "Controls" && txt !== "Home Assistant") {
          name = txt; return;
        }
      }
    });
    return name;
  }

  function enhanceDeviceRows() {
    try {
      walkShadow(document, (root) => {
        if (!root.querySelectorAll) return;
        for (const textRow of root.querySelectorAll("hui-text-entity-row")) {
          if (textRow.getAttribute("data-ms-ax-done") === VERSION) continue;
          if (!textRow.parentNode) continue;

          const hints = collectTextHints(textRow);
          const field = detectField(hints.combined);
          if (!field) continue;

          textRow.setAttribute("data-ms-ax-done", VERSION);
          ensureStyleIn(textRow.parentNode);

          // Remove any stale replacement from earlier version
          const prev = textRow.previousElementSibling;
          if (prev && prev.getAttribute && prev.getAttribute("data-ms-ax-unified") === field) {
            prev.remove();
          }

          textRow.style.setProperty("display", "none", "important");
          const unified = buildUnifiedRow({
            field,
            initialValue: hints.stateObj ? hints.stateObj.state : "",
            entityId: hints.entityId,
            getDevice: async () => {
              const { devices } = await loadMeta(true);
              if (!devices.length) return null;
              const cleanFn = hints.fname
                .replace("announcement / notification", "")
                .replace("play music / search song", "")
                .replace("voice command", "")
                .replace("launch app", "")
                .trim();
              if (cleanFn) {
                const exact = devices.find((d) => cleanFn.includes(d.name.toLowerCase()) || d.name.toLowerCase().includes(cleanFn));
                if (exact) return exact;
              }
              const heading = findDeviceNameFromPage().toLowerCase();
              if (heading) {
                const byHead = devices.find((d) => heading.includes(d.name.toLowerCase()) || d.name.toLowerCase().includes(heading));
                if (byHead) return byHead;
              }
              return devices[0];
            },
          });
          textRow.parentNode.insertBefore(unified, textRow);
        }
      });
    } catch (err) {
      console.warn("[MS-Alexa] enhanceDeviceRows error:", err);
    }
  }

  // Optional dashboard card <ms-alexa-announce-card>
  class MsAlexaAnnounceCard extends HTMLElement {
    setConfig(config) { this._config = config || {}; this._render(); }
    set hass(hass) {
      this._hass = hass;
      if (!this._initialized) { this._initialized = true; this._render(); }
    }
    async _render() {
      if (!this.shadowRoot) this.attachShadow({ mode: "open" });
      const { devices } = await loadMeta(true);
      this.shadowRoot.innerHTML = `<style>${STYLE}</style>
        <ha-card><div class="ms-ax-card">
          <div class="ms-ax-card-head">
            <span>Controls</span>
            <select id="dev" class="ms-ax-prov" style="max-width:200px;"></select>
          </div>
          <div id="rows"></div>
        </div></ha-card>`;
      const sel = this.shadowRoot.getElementById("dev");
      const rowsEl = this.shadowRoot.getElementById("rows");
      devices.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = `${d.entry_id}::${d.device_id}`;
        opt.textContent = `${d.name}${d.fire_tv ? " (Fire TV)" : ""}`;
        sel.appendChild(opt);
      });
      if (this._config && this._config.device_id) {
        const found = devices.find((d) => d.device_id === this._config.device_id);
        if (found) sel.value = `${found.entry_id}::${found.device_id}`;
      }
      const getDevice = async () => {
        const { devices: list } = await loadMeta();
        const [eid, did] = String(sel.value || "").split("::");
        return list.find((d) => d.entry_id === eid && d.device_id === did) || list[0] || null;
      };
      const mount = () => {
        rowsEl.innerHTML = "";
        const [eid, did] = String(sel.value || "").split("::");
        const cur = devices.find((d) => d.entry_id === eid && d.device_id === did) || devices[0];
        const fields = cur && cur.fire_tv
          ? ["announce", "play_music", "voice_command", "launch_app"]
          : ["announce", "play_music", "voice_command"];
        fields.forEach((f) => rowsEl.appendChild(buildUnifiedRow({ field: f, getDevice })));
      };
      sel.addEventListener("change", mount);
      mount();
    }
    getCardSize() { return 4; }
  }
  if (!customElements.get("ms-alexa-announce-card")) {
    customElements.define("ms-alexa-announce-card", MsAlexaAnnounceCard);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "ms-alexa-announce-card")) {
    window.customCards.push({
      type: "ms-alexa-announce-card",
      name: "MS Smart Home — Alexa & Fire TV Controls",
      description: "Unified single-row inputs with Mic, 2-mode voice recorder, Music Provider picker, Search & Send.",
    });
  }

  let debounce = null;
  const schedule = () => {
    if (debounce) return;
    debounce = setTimeout(() => { debounce = null; enhanceDeviceRows(); }, 250);
  };
  const start = () => {
    if (document.body) {
      new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true });
    }
    setInterval(enhanceDeviceRows, 1200);
    setTimeout(enhanceDeviceRows, 400);
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
