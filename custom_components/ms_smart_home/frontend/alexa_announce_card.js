/* MS Smart Home — Inline Right-Side Buttons, 2-Mode Voice Recorder & Music Provider Picker (v1.9.15)
 *
 * Puts action buttons physically on the RIGHT SIDE of each Alexa / Fire TV input row (same line!):
 *   - Announcement / Notification -> [ input ][ 🎤 ][ ➤ ]  (clicking 🎤 opens 2-mode recorder: Voice Clip OR Speak-to-Text)
 *   - Play Music / Search Song    -> [ input ][ Provider ▼ ][ 🔍 ]
 *   - Launch App (Fire TV)        -> [ input ][ ➤ ]
 *   - Voice Command               -> [ input ][ 🎤 ][ ➤ ]
 * Also registers <ms-alexa-announce-card> (custom:ms-alexa-announce-card) for dashboards.
 */
(() => {
  if (window.__msAlexaControlsV1915) return;
  window.__msAlexaControlsV1915 = true;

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
    .ms-ax-inline {
      display: inline-flex; align-items: center; gap: 5px;
      margin-left: 6px; flex: 0 0 auto; align-self: center;
    }
    .ms-ax-icon-btn {
      width: 36px; height: 36px; border-radius: 50%; border: none;
      display: inline-flex; align-items: center; justify-content: center;
      cursor: pointer; padding: 0; color: #fff;
      box-shadow: 0 2px 6px rgba(0,0,0,0.28);
      transition: transform 0.1s ease, opacity 0.15s ease;
      font-size: 16px; line-height: 1; flex: 0 0 auto;
    }
    .ms-ax-icon-btn:active { transform: scale(0.93); }
    .ms-ax-icon-btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .ms-ax-icon-btn svg { width: 18px; height: 18px; fill: currentColor; pointer-events: none; }
    .ms-ax-send { background: #03a9f4; }
    .ms-ax-search { background: #22c55e; }
    .ms-ax-mic { background: #ef4444; }
    .ms-ax-mic.active { background: #b91c1c; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-prov {
      height: 34px; max-width: 118px; padding: 0 6px; border-radius: 8px;
      border: 1px solid rgba(255,255,255,0.22);
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
      font-size: 11.5px; font-weight: 500; cursor: pointer;
    }
    .ms-ax-drawer {
      display: flex; flex-direction: column; gap: 6px;
      margin: 4px 0 8px 40px; padding: 8px 10px;
      border-radius: 10px;
      background: rgba(3, 169, 244, 0.08);
      border: 1px solid rgba(3, 169, 244, 0.25);
      font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    }
    .ms-ax-drawer-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .ms-ax-pill {
      display: inline-flex; align-items: center; gap: 5px;
      padding: 6px 12px; border-radius: 999px; border: none;
      font-size: 12px; font-weight: 600; cursor: pointer; color: #fff;
    }
    .ms-ax-pill:disabled { opacity: 0.45; cursor: not-allowed; }
    .ms-ax-pill-clip { background: #ef4444; }
    .ms-ax-pill-clip.recording { background: #b91c1c; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-pill-stt { background: #8b5cf6; }
    .ms-ax-pill-stt.recording { background: #6d28d9; animation: msAxPulse 1s ease-in-out infinite; }
    .ms-ax-pill-send { background: #03a9f4; margin-left: auto; }
    .ms-ax-pill-sec {
      background: rgba(255,255,255,0.1);
      color: var(--primary-text-color, #e5e7eb);
      border: 1px solid rgba(255,255,255,0.18);
    }
    .ms-ax-status { font-size: 11.5px; color: var(--secondary-text-color, #9ca3af); margin: 2px 0 6px 40px; }
    .ms-ax-status:empty { display: none; }
    .ms-ax-status.ok { color: #22c55e; }
    .ms-ax-status.err { color: #f87171; }
    .ms-ax-audio { width: 100%; height: 32px; }
    @keyframes msAxPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.6; } }
    /* Dashboard card */
    .ms-ax-card { padding: 16px; display: flex; flex-direction: column; gap: 10px; }
    .ms-ax-card-title { font-size: 16px; font-weight: 600; }
    .ms-ax-card-row { display: flex; align-items: center; gap: 6px; }
    .ms-ax-input, .ms-ax-select {
      flex: 1; min-width: 0; box-sizing: border-box;
      padding: 9px 11px; border-radius: 10px;
      border: 1px solid var(--divider-color, rgba(255,255,255,0.2));
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
      font-size: 13.5px;
    }
  `;

  const ICON_SEND = `<svg viewBox="0 0 24 24"><path d="M2,21L23,12L2,3V10L17,12L2,14V21Z"/></svg>`;
  const ICON_SEARCH = `<svg viewBox="0 0 24 24"><path d="M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z"/></svg>`;
  const ICON_MIC = `<svg viewBox="0 0 24 24"><path d="M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z"/></svg>`;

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
      entry_id,
      device_id,
      field: field || "announce",
      message: message || "",
      provider: provider || "",
      transcript: transcript || message || "",
    };
    if (audioBlob && payload.field === "announce") {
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

  // Two distinct, reliable recording engines:
  //   mode === "clip" -> MediaRecorder captures real voice audio (MP3 on Alexa)
  //   mode === "stt"  -> SpeechRecognition transcribes spoken words straight into the input box
  function createDualRecorder(onUpdate) {
    let activeMode = ""; // "" | "clip" | "stt"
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
        emit({ error: "Voice Clip needs HTTPS (open Home Assistant via https://redmi.dostified.com)." });
        return;
      }
      if (!window.MediaRecorder) {
        emit({ error: "This browser does not support audio recording. Try Speak to Text instead." });
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      } catch (err) {
        emit({ error: `Microphone blocked: ${err.message || err}. Allow microphone permission for this site.` });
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
        const msg = (ev.error && ev.error.message) || "Recording failed";
        activeMode = "";
        cleanup();
        emit({ error: msg });
      };
      mediaRecorder.onstop = () => {
        if (chunks.length) {
          audioBlob = new Blob(chunks, { type: (mediaRecorder && mediaRecorder.mimeType) || chosen || "audio/webm" });
          audioUrl = URL.createObjectURL(audioBlob);
        }
        activeMode = "";
        cleanup();
        emit();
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
        emit({ error: "Speak-to-Text is not supported in this browser (use Chrome / Edge on HTTPS)." });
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
          for (let i = 0; i < ev.results.length; i++) {
            txt += ev.results[i][0].transcript + " ";
          }
          transcript = txt.trim();
          emit();
        };
        recognition.onerror = (ev) => {
          const msg = ev.error === "not-allowed"
            ? "Microphone permission denied. Allow microphone in browser settings."
            : `Speech recognition error: ${ev.error || "unknown"}`;
          activeMode = "";
          cleanup();
          emit({ error: msg });
        };
        recognition.onend = () => {
          if (activeMode === "stt") {
            activeMode = "";
            cleanup();
            emit();
          }
        };
        activeMode = "stt";
        startedAt = Date.now();
        recognition.start();
        timer = setInterval(() => emit(), 500);
        emit();
      } catch (err) {
        activeMode = "";
        cleanup();
        emit({ error: `Could not start Speak-to-Text: ${err.message || err}` });
      }
    }

    function stop() {
      if (activeMode === "clip" && mediaRecorder) {
        try { mediaRecorder.stop(); } catch (_) { activeMode = ""; cleanup(); emit(); }
      } else if (activeMode === "stt" && recognition) {
        activeMode = "";
        cleanup();
        emit();
      }
    }

    function clearAudio() {
      if (audioUrl) { try { URL.revokeObjectURL(audioUrl); } catch (_) {} }
      audioBlob = null;
      audioUrl = "";
      chunks = [];
      emit();
    }

    return { startClip, startStt, stop, clearAudio, getMode: () => activeMode };
  }

  function createControlSet({ field, getDevice, getText, setText, focusInput, inlineRight = true }) {
    const rightGroup = document.createElement("div");
    rightGroup.className = "ms-ax-inline";
    rightGroup.setAttribute("data-ms-ax-right", field);

    const status = document.createElement("div");
    status.className = "ms-ax-status";

    const drawer = document.createElement("div");
    drawer.className = "ms-ax-drawer";
    drawer.style.display = "none";

    // Music provider selector right beside the search input
    let provSelect = null;
    if (field === "play_music") {
      provSelect = document.createElement("select");
      provSelect.className = "ms-ax-prov";
      provSelect.title = "Choose music provider";
      cachedProviders.forEach((p) => {
        const o = document.createElement("option");
        o.value = p.id;
        o.textContent = p.label;
        provSelect.appendChild(o);
      });
      provSelect.addEventListener("click", (e) => e.stopPropagation());
      provSelect.addEventListener("change", (e) => e.stopPropagation());
      rightGroup.appendChild(provSelect);
      // Hydrate latest providers & saved selection
      loadMeta().then(({ providers }) => {
        if (!provSelect) return;
        const prev = provSelect.value;
        provSelect.innerHTML = "";
        providers.forEach((p) => {
          const o = document.createElement("option");
          o.value = p.id;
          o.textContent = p.label;
          provSelect.appendChild(o);
        });
        if (prev) provSelect.value = prev;
        getDevice().then((d) => {
          if (d && d.music_provider && !provSelect.value) provSelect.value = d.music_provider;
        });
      });
    }

    // Mic button for Announcement & Voice Command (opens 2-mode recorder drawer)
    let micBtn = null;
    let recState = { activeMode: "", audioBlob: null, audioUrl: "", transcript: "", seconds: 0 };
    const showStatus = (text, kind = "") => {
      status.className = `ms-ax-status${kind ? " " + kind : ""}`;
      status.textContent = text;
    };

    const clipBtn = document.createElement("button");
    clipBtn.type = "button";
    clipBtn.className = "ms-ax-pill ms-ax-pill-clip";
    clipBtn.textContent = "🎙️ Record Voice Clip";

    const sttBtn = document.createElement("button");
    sttBtn.type = "button";
    sttBtn.className = "ms-ax-pill ms-ax-pill-stt";
    sttBtn.textContent = "🗣️ Speak to Text";

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "ms-ax-pill ms-ax-pill-sec";
    clearBtn.textContent = "✕ Clear";
    clearBtn.style.display = "none";

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ms-ax-pill ms-ax-pill-sec";
    closeBtn.textContent = "Close";
    closeBtn.style.marginLeft = "auto";

    const audio = document.createElement("audio");
    audio.className = "ms-ax-audio";
    audio.controls = true;
    audio.style.display = "none";

    const drawerRow = document.createElement("div");
    drawerRow.className = "ms-ax-drawer-row";
    if (field === "announce") drawerRow.append(clipBtn, sttBtn, clearBtn, closeBtn);
    else drawerRow.append(sttBtn, closeBtn);
    drawer.append(drawerRow, audio);

    const recorder = createDualRecorder((st) => {
      recState = st;
      if (st.error) showStatus(`✕ ${st.error}`, "err");
      if (st.activeMode === "clip") {
        clipBtn.classList.add("recording");
        clipBtn.textContent = `⏹ Stop Clip (${fmtTime(st.seconds)})`;
        sttBtn.disabled = true;
        if (micBtn) micBtn.classList.add("active");
        showStatus(`Recording voice clip… ${fmtTime(st.seconds)}`);
      } else if (st.activeMode === "stt") {
        sttBtn.classList.add("recording");
        sttBtn.textContent = `⏹ Stop (${fmtTime(st.seconds)})`;
        clipBtn.disabled = true;
        if (micBtn) micBtn.classList.add("active");
        if (st.transcript && setText) setText(st.transcript);
        showStatus(st.transcript ? `Heard: "${st.transcript}"` : "Listening… speak now");
      } else {
        clipBtn.classList.remove("recording");
        clipBtn.textContent = st.audioBlob ? "🎙️ Re-record Clip" : "🎙️ Record Voice Clip";
        sttBtn.classList.remove("recording");
        sttBtn.textContent = "🗣️ Speak to Text";
        clipBtn.disabled = false;
        sttBtn.disabled = false;
        if (micBtn) micBtn.classList.remove("active");
        if (st.transcript && setText) setText(st.transcript);
        if (st.audioUrl) {
          audio.src = st.audioUrl;
          audio.style.display = "block";
          clearBtn.style.display = "inline-flex";
          if (!st.error) showStatus("Voice clip ready! Preview above, then tap ➤ on the right.");
        } else {
          audio.style.display = "none";
          audio.src = "";
          clearBtn.style.display = "none";
        }
      }
    });

    if (field === "announce" || field === "voice_command") {
      micBtn = document.createElement("button");
      micBtn.type = "button";
      micBtn.className = "ms-ax-icon-btn ms-ax-mic";
      micBtn.title = field === "announce" ? "Record voice (Clip or Speak-to-Text)" : "Speak command";
      micBtn.innerHTML = ICON_MIC;
      micBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (recorder.getMode()) {
          recorder.stop();
          return;
        }
        drawer.style.display = drawer.style.display === "none" ? "flex" : "none";
        if (drawer.style.display === "flex" && field === "announce") {
          showStatus("Choose: Record Voice Clip (your voice) or Speak to Text.");
        }
      });
      rightGroup.appendChild(micBtn);
    }

    clipBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (recorder.getMode() === "clip") recorder.stop();
      else recorder.startClip();
    });
    sttBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (recorder.getMode() === "stt") recorder.stop();
      else recorder.startStt();
    });
    clearBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      recorder.clearAudio();
      showStatus("Recording cleared.");
    });
    closeBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      recorder.stop();
      drawer.style.display = "none";
    });

    // Primary right-side action button: Search (Play Music) or Send (Announcement / Launch App / Voice Command)
    const primaryBtn = document.createElement("button");
    primaryBtn.type = "button";
    primaryBtn.className = `ms-ax-icon-btn ${field === "play_music" ? "ms-ax-search" : "ms-ax-send"}`;
    primaryBtn.title = field === "play_music" ? "Search & play on selected provider" : (field === "launch_app" ? "Launch app" : "Send");
    primaryBtn.innerHTML = field === "play_music" ? ICON_SEARCH : ICON_SEND;

    async function doSend() {
      const dev = await getDevice();
      if (!dev) {
        showStatus("Could not find matching Alexa / Fire TV device.", "err");
        return;
      }
      const message = String(getText() || "").trim();
      const hasAudio = field === "announce" && Boolean(recState.audioBlob);
      if (!hasAudio && !message) {
        showStatus(field === "play_music" ? "Type a song name first." : "Type a message or record voice first.", "err");
        if (focusInput) focusInput();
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
        if (hasAudio) {
          recorder.clearAudio();
          drawer.style.display = "none";
        }
      } catch (err) {
        showStatus(`✕ ${err.message || err}`, "err");
      } finally {
        primaryBtn.disabled = false;
      }
    }

    primaryBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      doSend();
    });
    rightGroup.appendChild(primaryBtn);

    return { rightGroup, drawer, status, doSend, recorder };
  }

  // ---- Part 1: Inline right-side attachment inside every Alexa / Fire TV hui-text-entity-row ----
  function walkShadow(root, cb) {
    if (!root) return;
    cb(root);
    const els = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of els) {
      if (el.shadowRoot) walkShadow(el.shadowRoot, cb);
    }
  }

  function ensureStyleIn(root) {
    if (!root || !root.querySelector || root.querySelector("style[data-ms-ax-style='1915']")) return;
    const st = document.createElement("style");
    st.setAttribute("data-ms-ax-style", "1915");
    st.textContent = STYLE;
    root.appendChild(st);
  }

  function findDeviceNameFromPage() {
    let name = "";
    walkShadow(document, (root) => {
      if (name || !root.querySelectorAll) return;
      for (const el of root.querySelectorAll("h1, .header .title, [slot='header'], ha-dialog-header")) {
        const txt = (el.textContent || "").trim();
        if (txt && txt.length < 80 && txt !== "Controls" && txt !== "Home Assistant") {
          name = txt;
          return;
        }
      }
    });
    return name;
  }

  function readInputInside(rowEl) {
    let input = null;
    walkShadow(rowEl, (r) => {
      if (input || !r.querySelector) return;
      const cand = r.querySelector("input, textarea");
      if (cand) input = cand;
    });
    return input;
  }

  function detectField(fname, label, entityId) {
    const hay = `${fname} ${label} ${entityId}`;
    if (hay.includes("announcement")) return "announce";
    if (hay.includes("play_music") || hay.includes("play music") || hay.includes("search song")) return "play_music";
    if (hay.includes("launch_app") || hay.includes("launch app")) return "launch_app";
    if (hay.includes("voice_command") || hay.includes("voice command")) return "voice_command";
    return "";
  }

  function attachRightSide(row, field, stateObj, fname) {
    const sr = row.shadowRoot;
    const generic = sr && sr.querySelector("hui-generic-entity-row");
    const targetParent = generic || sr || row;
    ensureStyleIn(sr || row);
    if (generic && generic.shadowRoot) ensureStyleIn(generic.shadowRoot);

    const set = createControlSet({
      field,
      getDevice: async () => {
        const { devices } = await loadMeta(true);
        if (!devices.length) return null;
        const cleanFn = fname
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
      getText: () => {
        const inp = readInputInside(row);
        if (inp && inp.value != null) return inp.value;
        return stateObj && stateObj.state && stateObj.state !== "unknown" ? stateObj.state : "";
      },
      setText: (txt) => {
        const inp = readInputInside(row);
        if (inp) {
          inp.value = txt;
          inp.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
          inp.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
        }
      },
      focusInput: () => {
        const inp = readInputInside(row);
        if (inp) inp.focus();
      },
    });

    // Place the buttons on the RIGHT SIDE of the exact same input line!
    if (generic) {
      generic.style.display = "flex";
      generic.style.alignItems = "center";
      const tf = generic.querySelector("ha-textfield, input");
      if (tf) {
        tf.style.flex = "1";
        tf.style.minWidth = "0";
      }
      generic.appendChild(set.rightGroup);
    } else {
      targetParent.appendChild(set.rightGroup);
    }

    // Drawer (only visible when Mic is tapped) & status line right underneath inside the row's container
    if (row.parentNode) {
      ensureStyleIn(row.parentNode.getRootNode ? row.parentNode.getRootNode() : row.parentNode);
      row.parentNode.insertBefore(set.status, row.nextSibling);
      row.parentNode.insertBefore(set.drawer, row.nextSibling);
    }
  }

  function enhanceDeviceRows() {
    try {
      walkShadow(document, (root) => {
        if (!root.querySelectorAll) return;
        for (const row of root.querySelectorAll("hui-text-entity-row")) {
          if (row.getAttribute("data-ms-ax-done") === "1915") continue;
          const label = ((row.shadowRoot && row.shadowRoot.textContent) || row.textContent || "").toLowerCase();
          const stateObj = row.hass && row.config && row.config.entity ? row.hass.states[row.config.entity] : null;
          const fname = ((stateObj && stateObj.attributes && stateObj.attributes.friendly_name) || "").toLowerCase();
          const entityId = ((row.config && row.config.entity) || "").toLowerCase();
          const field = detectField(fname, label, entityId);
          if (!field) continue;
          row.setAttribute("data-ms-ax-done", "1915");
          attachRightSide(row, field, stateObj, fname);
        }
      });
    } catch (_) { /* never break HA UI */ }
  }

  // ---- Part 2: Optional dashboard card <ms-alexa-announce-card> ----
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
          <div class="ms-ax-card-title">📢 Alexa & Fire TV Controls</div>
          <select class="ms-ax-select" id="dev"></select>
          <select class="ms-ax-select" id="fld">
            <option value="announce">📢 Announcement / Notification</option>
            <option value="play_music">🔍 Play Music / Search Song</option>
            <option value="launch_app">🚀 Launch App (Fire TV)</option>
            <option value="voice_command">🎤 Voice Command</option>
          </select>
          <div class="ms-ax-card-row" id="inputRow">
            <input class="ms-ax-input" id="msg" type="text" placeholder="Type message, song, or command…" />
          </div>
          <div id="extras"></div>
        </div></ha-card>`;
      const sel = this.shadowRoot.getElementById("dev");
      const fld = this.shadowRoot.getElementById("fld");
      const inputRow = this.shadowRoot.getElementById("inputRow");
      const msg = this.shadowRoot.getElementById("msg");
      const extras = this.shadowRoot.getElementById("extras");
      devices.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = `${d.entry_id}::${d.device_id}`;
        opt.textContent = `${d.name}${d.fire_tv ? " (Fire TV)" : ""}`;
        sel.appendChild(opt);
      });
      const mount = () => {
        inputRow.querySelectorAll("[data-ms-ax-right]").forEach((n) => n.remove());
        extras.innerHTML = "";
        const set = createControlSet({
          field: fld.value,
          getDevice: async () => {
            const { devices: list } = await loadMeta();
            const [eid, did] = String(sel.value || "").split("::");
            return list.find((d) => d.entry_id === eid && d.device_id === did) || list[0] || null;
          },
          getText: () => msg.value,
          setText: (t) => { msg.value = t; },
          focusInput: () => msg.focus(),
        });
        inputRow.appendChild(set.rightGroup);
        extras.append(set.drawer, set.status);
      };
      fld.addEventListener("change", mount);
      mount();
    }
    getCardSize() { return 3; }
  }
  if (!customElements.get("ms-alexa-announce-card")) {
    customElements.define("ms-alexa-announce-card", MsAlexaAnnounceCard);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "ms-alexa-announce-card")) {
    window.customCards.push({
      type: "ms-alexa-announce-card",
      name: "MS Smart Home — Alexa & Fire TV Controls",
      description: "Inline right-side search/send buttons, music provider picker & 2-mode voice recorder.",
    });
  }

  let debounce = null;
  const schedule = () => {
    if (debounce) return;
    debounce = setTimeout(() => { debounce = null; enhanceDeviceRows(); }, 300);
  };
  const mo = new MutationObserver(schedule);
  if (document.body) mo.observe(document.body, { childList: true, subtree: true });
  setInterval(enhanceDeviceRows, 1500);
  setTimeout(enhanceDeviceRows, 600);
})();
