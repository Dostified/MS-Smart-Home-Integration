/* MS Smart Home — Alexa & Fire TV Inline Search, Voice Record & Send Controls (v1.9.14)
 * 1) Automatically enhances every Alexa / Fire TV text input row in Home Assistant Controls:
 *    - Announcement / Notification  -> 🎤 Record (audio + transcript) + preview + ➤ Send
 *    - Play Music / Search Song     -> 🔍 Search + 🎤 Speak + ➤ Send
 *    - Launch App (Fire TV)         -> 🔍 App + ➤ Open
 *    - Voice Command                -> 🎤 Speak + ➤ Send
 * 2) Registers <ms-alexa-announce-card> (custom:ms-alexa-announce-card) for dashboards.
 */
(() => {
  if (window.__msAlexaAnnounceLoaded) return;
  window.__msAlexaAnnounceLoaded = true;

  const STYLE = `
    .ms-ann-wrap {
      display: flex; flex-direction: column; gap: 6px;
      margin: 4px 0 12px 0; padding: 8px 10px;
      border-radius: 12px;
      background: rgba(3, 169, 244, 0.07);
      border: 1px solid rgba(3, 169, 244, 0.25);
      font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    }
    .ms-ann-row {
      display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
    }
    .ms-ann-btn {
      display: inline-flex; align-items: center; gap: 5px;
      padding: 6px 13px; border-radius: 999px; border: none;
      font-size: 12.5px; font-weight: 600; cursor: pointer;
      transition: transform 0.1s ease, opacity 0.15s ease;
      line-height: 1.2;
    }
    .ms-ann-btn:active { transform: scale(0.97); }
    .ms-ann-btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .ms-ann-rec { background: #ef4444; color: #fff; }
    .ms-ann-rec.recording {
      background: #b91c1c;
      animation: msAnnPulse 1s ease-in-out infinite;
    }
    .ms-ann-send { background: #03a9f4; color: #fff; margin-left: auto; }
    .ms-ann-search { background: #22c55e; color: #fff; }
    .ms-ann-sec {
      background: rgba(255,255,255,0.1);
      color: var(--primary-text-color, #e5e7eb);
      border: 1px solid rgba(255,255,255,0.18);
    }
    .ms-ann-status {
      font-size: 11.5px; color: var(--secondary-text-color, #9ca3af);
      min-height: 14px;
    }
    .ms-ann-status:empty { display: none; }
    .ms-ann-status.ok { color: #22c55e; }
    .ms-ann-status.err { color: #f87171; }
    .ms-ann-audio { width: 100%; height: 34px; margin-top: 2px; }
    @keyframes msAnnPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.65; } }
    .ms-ann-card { padding: 16px; display: flex; flex-direction: column; gap: 10px; }
    .ms-ann-title { font-size: 16px; font-weight: 600; display: flex; align-items: center; gap: 8px; }
    .ms-ann-input, .ms-ann-select {
      width: 100%; box-sizing: border-box;
      padding: 10px 12px; border-radius: 10px;
      border: 1px solid var(--divider-color, rgba(255,255,255,0.2));
      background: var(--card-background-color, #1e293b);
      color: var(--primary-text-color, #f8fafc);
      font-size: 14px;
    }
  `;

  const FIELD_META = {
    announce: {
      allowRecord: true,
      allowSearch: false,
      recordLabel: "🎤 Record",
      sendLabel: "➤ Send",
      hint: "Record your voice or type a message, then tap Send.",
      emptyErr: "Type an announcement or tap Record first.",
    },
    play_music: {
      allowRecord: true,
      allowSearch: true,
      recordLabel: "🎤 Speak",
      searchLabel: "🔍 Search",
      sendLabel: "➤ Send",
      hint: "Search a song by typing or speaking, then tap Search / Send.",
      emptyErr: "Type or speak a song name first.",
    },
    launch_app: {
      allowRecord: false,
      allowSearch: true,
      searchLabel: "🔍 App",
      sendLabel: "➤ Open",
      hint: "Enter an app name (e.g. YouTube, Netflix), then tap Open.",
      emptyErr: "Type an app name first.",
    },
    voice_command: {
      allowRecord: true,
      allowSearch: false,
      recordLabel: "🎤 Speak",
      sendLabel: "➤ Send",
      hint: "Speak or type an Alexa command, then tap Send.",
      emptyErr: "Speak or type a command first.",
    },
  };

  function getHass() {
    const ha = document.querySelector("home-assistant");
    return ha && ha.hass ? ha.hass : null;
  }

  async function apiFetch(path, opts = {}) {
    const hass = getHass();
    if (!hass) throw new Error("Home Assistant not ready");
    if (typeof hass.fetchWithAuth === "function") {
      return hass.fetchWithAuth(path, opts);
    }
    const token = hass.auth && hass.auth.data && hass.auth.data.access_token;
    const headers = Object.assign({}, opts.headers || {}, token ? { Authorization: `Bearer ${token}` } : {});
    return fetch(path, Object.assign({}, opts, { headers }));
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => resolve(String(reader.result || ""));
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  let cachedDevices = [];
  let cachedAt = 0;
  async function loadDevices(force = false) {
    if (!force && cachedDevices.length && Date.now() - cachedAt < 15000) return cachedDevices;
    try {
      const resp = await apiFetch("/api/ms_smart_home/alexa_devices");
      if (!resp.ok) return cachedDevices;
      const data = await resp.json();
      cachedDevices = Array.isArray(data.devices) ? data.devices : [];
      cachedAt = Date.now();
    } catch (_) {
      /* ignore */
    }
    return cachedDevices;
  }

  function createRecorderController(onUpdate, recordAudio = true) {
    let mediaRecorder = null;
    let stream = null;
    let chunks = [];
    let recognition = null;
    let timer = null;
    let startedAt = 0;
    let audioBlob = null;
    let audioUrl = "";
    let transcript = "";
    let recording = false;

    const cleanupStream = () => {
      if (timer) { clearInterval(timer); timer = null; }
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
      if (recognition) { try { recognition.stop(); } catch (_) {} recognition = null; }
    };

    const emit = (extra = {}) => onUpdate(Object.assign({
      recording, audioBlob, audioUrl, transcript,
      seconds: recording ? Math.max(0, Math.floor((Date.now() - startedAt) / 1000)) : 0,
    }, extra));

    async function start() {
      clear();
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        emit({ error: "Microphone access requires HTTPS (e.g. redmi.dostified.com)." });
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (_) {
        emit({ error: "Microphone permission denied. Allow microphone in browser settings." });
        return;
      }
      chunks = [];
      if (recordAudio && window.MediaRecorder) {
        const mimeTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
        const chosen = mimeTypes.find((m) => MediaRecorder.isTypeSupported(m)) || "";
        mediaRecorder = chosen ? new MediaRecorder(stream, { mimeType: chosen }) : new MediaRecorder(stream);
        mediaRecorder.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) chunks.push(ev.data); };
        mediaRecorder.onstop = () => {
          if (chunks.length) {
            audioBlob = new Blob(chunks, { type: mediaRecorder.mimeType || "audio/webm" });
            audioUrl = URL.createObjectURL(audioBlob);
          }
          recording = false;
          cleanupStream();
          emit();
        };
      }
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (SR) {
        try {
          recognition = new SR();
          recognition.continuous = true;
          recognition.interimResults = true;
          recognition.lang = navigator.language || "en-IN";
          recognition.onresult = (ev) => {
            let txt = "";
            for (let i = 0; i < ev.results.length; i++) {
              txt += ev.results[i][0].transcript + " ";
            }
            transcript = txt.trim();
            emit();
          };
          recognition.onerror = () => {};
          recognition.onend = () => {
            if (!recordAudio && recording) {
              recording = false;
              cleanupStream();
              emit();
            }
          };
          recognition.start();
        } catch (_) { recognition = null; }
      }
      recording = true;
      startedAt = Date.now();
      if (mediaRecorder) mediaRecorder.start(250);
      timer = setInterval(() => emit(), 500);
      emit();
    }

    function stop() {
      if (mediaRecorder && recording) {
        try { mediaRecorder.stop(); } catch (_) { recording = false; cleanupStream(); emit(); }
      } else if (recording) {
        recording = false;
        cleanupStream();
        emit();
      }
    }

    function clear() {
      if (audioUrl) { try { URL.revokeObjectURL(audioUrl); } catch (_) {} }
      audioBlob = null;
      audioUrl = "";
      transcript = "";
      chunks = [];
      emit();
    }

    return { start, stop, clear, isRecording: () => recording };
  }

  async function sendAction({ entry_id, device_id, field, message, audioBlob, transcript }) {
    const payload = {
      entry_id,
      device_id,
      field: field || "announce",
      message: message || "",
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
      throw new Error(data.error || data.detail || `Failed (HTTP ${resp.status})`);
    }
    return data;
  }

  function fmtTime(sec) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function buildWidget({ getField, getDevice, getText, setText, focusInput, compact = false }) {
    const field = () => getField() || "announce";
    const meta = () => FIELD_META[field()] || FIELD_META.announce;

    const wrap = document.createElement("div");
    wrap.className = "ms-ann-wrap";
    wrap.setAttribute("data-ms-alexa-action", "1");

    const row = document.createElement("div");
    row.className = "ms-ann-row";

    const recBtn = document.createElement("button");
    recBtn.type = "button";
    recBtn.className = "ms-ann-btn ms-ann-rec";

    const searchBtn = document.createElement("button");
    searchBtn.type = "button";
    searchBtn.className = "ms-ann-btn ms-ann-search";

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "ms-ann-btn ms-ann-sec";
    clearBtn.textContent = "✕ Clear";
    clearBtn.style.display = "none";

    const sendBtn = document.createElement("button");
    sendBtn.type = "button";
    sendBtn.className = "ms-ann-btn ms-ann-send";

    row.append(recBtn, searchBtn, clearBtn, sendBtn);

    const audio = document.createElement("audio");
    audio.className = "ms-ann-audio";
    audio.controls = true;
    audio.style.display = "none";

    const status = document.createElement("div");
    status.className = "ms-ann-status";

    wrap.append(row, audio, status);

    let lastState = { recording: false, audioBlob: null, audioUrl: "", transcript: "", seconds: 0 };

    function syncLabels() {
      const m = meta();
      recBtn.style.display = m.allowRecord ? "inline-flex" : "none";
      recBtn.textContent = lastState.audioBlob ? "🎤 Re-record" : m.recordLabel;
      searchBtn.style.display = m.allowSearch ? "inline-flex" : "none";
      if (m.allowSearch) searchBtn.textContent = m.searchLabel || "🔍 Search";
      sendBtn.textContent = m.sendLabel || "➤ Send";
      if (!compact && !status.textContent) status.textContent = m.hint;
    }

    const ctrl = createRecorderController((st) => {
      lastState = st;
      if (st.error) {
        status.className = "ms-ann-status err";
        status.textContent = st.error;
      }
      if (st.recording) {
        recBtn.classList.add("recording");
        recBtn.textContent = `⏹ Stop (${fmtTime(st.seconds)})`;
        sendBtn.disabled = true;
        searchBtn.disabled = true;
        clearBtn.style.display = "none";
        audio.style.display = "none";
        status.className = "ms-ann-status";
        status.textContent = st.transcript ? `Heard: "${st.transcript}"` : "Listening…";
      } else {
        recBtn.classList.remove("recording");
        sendBtn.disabled = false;
        searchBtn.disabled = false;
        if (st.transcript && setText) setText(st.transcript);
        if (field() === "announce" && st.audioUrl) {
          audio.src = st.audioUrl;
          audio.style.display = "block";
          clearBtn.style.display = "inline-flex";
          if (!st.error) {
            status.className = "ms-ann-status";
            status.textContent = st.transcript
              ? `Voice clip ready ("${st.transcript}"). Tap Send.`
              : "Voice clip ready. Preview above or tap Send.";
          }
        } else {
          audio.style.display = "none";
          audio.src = "";
          clearBtn.style.display = "none";
        }
        syncLabels();
      }
    }, true);

    async function doSend() {
      const f = field();
      const m = meta();
      const dev = await getDevice();
      if (!dev) {
        status.className = "ms-ann-status err";
        status.textContent = "Could not match this Alexa / Fire TV device.";
        return;
      }
      const message = String(getText() || "").trim();
      const hasAudio = f === "announce" && Boolean(lastState.audioBlob);
      if (!hasAudio && !message) {
        status.className = "ms-ann-status err";
        status.textContent = m.emptyErr;
        if (focusInput) focusInput();
        return;
      }
      sendBtn.disabled = true;
      searchBtn.disabled = true;
      status.className = "ms-ann-status";
      status.textContent = `Sending to ${dev.name}…`;
      try {
        const res = await sendAction({
          entry_id: dev.entry_id,
          device_id: dev.device_id,
          field: f,
          message,
          audioBlob: hasAudio ? lastState.audioBlob : null,
          transcript: lastState.transcript || message,
        });
        status.className = "ms-ann-status ok";
        status.textContent = `✓ ${res.detail || `Sent to ${dev.name}!`}`;
        if (hasAudio) ctrl.clear();
      } catch (err) {
        status.className = "ms-ann-status err";
        status.textContent = `✕ ${err.message || err}`;
      } finally {
        sendBtn.disabled = false;
        searchBtn.disabled = false;
      }
    }

    recBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (ctrl.isRecording()) ctrl.stop();
      else ctrl.start();
    });
    clearBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      ctrl.clear();
      status.className = "ms-ann-status";
      status.textContent = "Cleared.";
    });
    searchBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      doSend();
    });
    sendBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      doSend();
    });

    wrap._syncLabels = () => { ctrl.clear(); status.textContent = ""; syncLabels(); };
    syncLabels();
    return wrap;
  }

  // ---- Part 1: Custom Lovelace Card <ms-alexa-announce-card> ----
  class MsAlexaAnnounceCard extends HTMLElement {
    setConfig(config) {
      this._config = config || {};
      this._render();
    }
    set hass(hass) {
      this._hass = hass;
      if (!this._initialized) {
        this._initialized = true;
        this._render();
      }
    }
    async _render() {
      if (!this.shadowRoot) this.attachShadow({ mode: "open" });
      const devices = await loadDevices(true);
      this.shadowRoot.innerHTML = `<style>${STYLE}</style>
        <ha-card><div class="ms-ann-card">
          <div class="ms-ann-title">📢 Alexa & Fire TV Controls</div>
          <select class="ms-ann-select" id="dev"></select>
          <select class="ms-ann-select" id="fld">
            <option value="announce">📢 Announcement / Notification (Voice or Text)</option>
            <option value="play_music">🔍 Play Music / Search Song</option>
            <option value="launch_app">🚀 Launch App (Fire TV)</option>
            <option value="voice_command">🎤 Voice Command</option>
          </select>
          <input class="ms-ann-input" id="msg" type="text" placeholder="Type or tap Record / Speak below…" />
          <div id="slot"></div>
        </div></ha-card>`;
      const sel = this.shadowRoot.getElementById("dev");
      const fld = this.shadowRoot.getElementById("fld");
      const msg = this.shadowRoot.getElementById("msg");
      const slot = this.shadowRoot.getElementById("slot");
      devices.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = `${d.entry_id}::${d.device_id}`;
        opt.textContent = `${d.name}${d.fire_tv ? " (Fire TV)" : ""}`;
        sel.appendChild(opt);
      });
      if (!devices.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No Alexa / Fire TV devices found";
        sel.appendChild(opt);
      }
      if (this._config && this._config.device_id) {
        const found = devices.find((d) => d.device_id === this._config.device_id);
        if (found) sel.value = `${found.entry_id}::${found.device_id}`;
      }
      const widget = buildWidget({
        getField: () => fld.value,
        getDevice: async () => {
          const list = await loadDevices();
          const [eid, did] = String(sel.value || "").split("::");
          return list.find((d) => d.entry_id === eid && d.device_id === did) || list[0] || null;
        },
        getText: () => msg.value,
        setText: (t) => { msg.value = t; },
        focusInput: () => msg.focus(),
      });
      fld.addEventListener("change", () => widget._syncLabels && widget._syncLabels());
      slot.appendChild(widget);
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
      description: "Voice recorder, song search, app launcher, and send controls for Echo & Fire TV.",
    });
  }

  // ---- Part 2: Inline Search / Record / Send bar under EVERY Alexa / Fire TV text row ----
  function walkShadow(root, cb) {
    if (!root) return;
    cb(root);
    const els = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of els) {
      if (el.shadowRoot) walkShadow(el.shadowRoot, cb);
    }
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

  function ensureStyleIn(root) {
    if (!root || !root.querySelector || root.querySelector("style[data-ms-ann-style]")) return;
    const st = document.createElement("style");
    st.setAttribute("data-ms-ann-style", "1");
    st.textContent = STYLE;
    root.appendChild(st);
  }

  function detectField(fname, label, entityId) {
    const hay = `${fname} ${label} ${entityId}`;
    if (hay.includes("announcement")) return "announce";
    if (hay.includes("play_music") || hay.includes("play music") || hay.includes("search song")) return "play_music";
    if (hay.includes("launch_app") || hay.includes("launch app")) return "launch_app";
    if (hay.includes("voice_command") || hay.includes("voice command")) return "voice_command";
    return "";
  }

  function enhanceDeviceRows() {
    try {
      walkShadow(document, (root) => {
        if (!root.querySelectorAll) return;
        for (const row of root.querySelectorAll("hui-text-entity-row")) {
          if (row.getAttribute("data-ms-ann-enhanced") === "1") continue;
          const label = ((row.shadowRoot && row.shadowRoot.textContent) || row.textContent || "").toLowerCase();
          const stateObj = row.hass && row.config && row.config.entity ? row.hass.states[row.config.entity] : null;
          const fname = ((stateObj && stateObj.attributes && stateObj.attributes.friendly_name) || "").toLowerCase();
          const entityId = ((row.config && row.config.entity) || "").toLowerCase();
          const field = detectField(fname, label, entityId);
          if (!field) continue;

          row.setAttribute("data-ms-ann-enhanced", "1");
          ensureStyleIn(root);
          const widget = buildWidget({
            compact: true,
            getField: () => field,
            getDevice: async () => {
              const list = await loadDevices(true);
              if (!list.length) return null;
              const cleanFn = fname
                .replace("announcement / notification", "")
                .replace("play music / search song", "")
                .replace("voice command", "")
                .replace("launch app", "")
                .trim();
              if (cleanFn) {
                const exact = list.find((d) => cleanFn.includes(d.name.toLowerCase()) || d.name.toLowerCase().includes(cleanFn));
                if (exact) return exact;
              }
              const heading = findDeviceNameFromPage().toLowerCase();
              if (heading) {
                const byHead = list.find((d) => heading.includes(d.name.toLowerCase()) || d.name.toLowerCase().includes(heading));
                if (byHead) return byHead;
              }
              return list[0];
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
          row.parentNode && row.parentNode.insertBefore(widget, row.nextSibling);
        }
      });
    } catch (_) {
      /* never break HA UI */
    }
  }

  let debounce = null;
  const schedule = () => {
    if (debounce) return;
    debounce = setTimeout(() => { debounce = null; enhanceDeviceRows(); }, 350);
  };
  const mo = new MutationObserver(schedule);
  if (document.body) mo.observe(document.body, { childList: true, subtree: true });
  setInterval(enhanceDeviceRows, 2000);
  setTimeout(enhanceDeviceRows, 800);
})();
