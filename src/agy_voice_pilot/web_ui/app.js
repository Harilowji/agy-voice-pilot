/* agy-voice-pilot v1.0.0 — Offline Desktop Voice Chatbot Client */

(() => {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  const TOKEN = params.get("token") || "";

  const state = {
    sessions: [],
    activeSessionId: null,
    messages: [],
    prompts: [],
    models: [],
    activeModel: "",
    engine: "antigravity",
    antigravityMode: "cli",
    antigravityCliAvailable: false,
    antigravityCliName: "",
    dispatchMode: "SAFE_PASTE",
    voiceGuard: false,
    autoReadTts: true,
    mcpEnabled: null,
    mcpBusy: false,
    pendingMcpRetry: null,
    pendingConfirm: null,
    workspaceProfiles: {},
    activeWorkspaceProfile: "",
    memories: [],
    pendingAttachments: [],
    lastVoiceMetric: null,
    turnMetrics: [],
    noiseFloorRms: 0,
    effectiveThreshold: 0.025,
    callViewActive: false,
    avatarStyle: "mascot",
    handsFree: false,
    bargeIn: false,
    avatarStates: { idle: false, blink: false, talk: false, think: false },
    ttsSpeaking: false,
    speakingMessageId: null,
    status: "IDLE",
    recording: false,
    streaming: false,
    streamBuffer: "",
    streamSource: "",
    rmsHistory: new Array(32).fill(0),
    logs: [],
    audioDevices: [],
    desktopApps: [],
    paletteOpen: false,
    paletteItems: [],
    paletteSelectedIdx: 0,
    activeReplayAudio: null,
    ws: null,
    reconnectTimer: null,
    countdownActive: false,
    shuttingDown: false,
  };

  // DOM refs
  const $ = (id) => document.getElementById(id);
  const el = {
    appShell: $("appShell"),
    newChatBtn: $("newChatBtn"),
    sessionSearch: $("sessionSearch"),
    workspaceProfileBar: $("workspaceProfileBar"),
    workspaceProfileSelect: $("workspaceProfileSelect"),
    sessionList: $("sessionList"),
    macroPills: $("macroPills"),
    toggleSidebarBtn: $("toggleSidebarBtn"),
    statusPill: $("statusPill"),
    statusText: $("statusText"),
    whisperBackend: $("whisperBackend"),
    engineLmBtn: $("engineLmBtn"),
    engineAgyBtn: $("engineAgyBtn"),
    modelPickerWrap: $("modelPickerWrap"),
    modelSelect: $("modelSelect"),
    refreshModelsBtn: $("refreshModelsBtn"),
    copyBridgeRulesBtn: $("copyBridgeRulesBtn"),
    copyBridgeRulesLabel: $("copyBridgeRulesLabel"),
    callModeToggleBtn: $("callModeToggleBtn"),
    callModeToggleLabel: $("callModeToggleLabel"),
    dispatchModeBtn: $("dispatchModeBtn"),
    dispatchModeLabel: $("dispatchModeLabel"),
    voiceGuardBtn: $("voiceGuardBtn"),
    voiceGuardLabel: $("voiceGuardLabel"),
    autoReadBtn: $("autoReadBtn"),
    autoReadLabel: $("autoReadLabel"),
    mcpToggleBtn: $("mcpToggleBtn"),
    mcpToggleLabel: $("mcpToggleLabel"),
    openDrawerBtn: $("openDrawerBtn"),
    quitServerBtn: $("quitServerBtn"),
    drawerQuitBtn: $("drawerQuitBtn"),
    refreshAudioDevicesBtn: $("refreshAudioDevicesBtn"),
    closeDrawerBtn: $("closeDrawerBtn"),
    estopBtn: $("estopBtn"),
    detailText: $("detailText"),
    guiProgressPill: $("guiProgressPill"),
    guiProgressLabel: $("guiProgressLabel"),
    guiProgressStopBtn: $("guiProgressStopBtn"),
    hotkeyHints: $("hotkeyHints"),
    telemetryText: $("telemetryText"),
    callNoiseMeter: $("callNoiseMeter"),
    callNoiseLabel: $("callNoiseLabel"),
    callNoiseFill: $("callNoiseFill"),
    callNoiseThrMarker: $("callNoiseThrMarker"),
    callConfirmCard: $("callConfirmCard"),
    callConfirmText: $("callConfirmText"),
    callConfirmRunBtn: $("callConfirmRunBtn"),
    callConfirmChatBtn: $("callConfirmChatBtn"),
    callConfirmCancelBtn: $("callConfirmCancelBtn"),
    chatStream: $("chatStream"),
    callView: $("callView"),
    composerWrap: $("composerWrap"),
    callAvatarCanvas: $("callAvatarCanvas"),
    pngtuberStage: $("pngtuberStage"),
    pngtuberGlow: $("pngtuberGlow"),
    pngtuberImg: $("pngtuberImg"),
    pngtuberEmpty: $("pngtuberEmpty"),
    openPngModalBtn: $("openPngModalBtn"),
    emptyUploadPngBtn: $("emptyUploadPngBtn"),
    callHandsFreePill: $("callHandsFreePill"),
    callHandsFreeLabel: $("callHandsFreeLabel"),
    callBargeInPill: $("callBargeInPill"),
    callBargeInLabel: $("callBargeInLabel"),
    callCountdownBanner: $("callCountdownBanner"),
    callCountdownText: $("callCountdownText"),
    callCancelCountdownBtn: $("callCancelCountdownBtn"),
    subtitleUser: $("subtitleUser"),
    subtitleAssistant: $("subtitleAssistant"),
    dockMicBtn: $("dockMicBtn"),
    dockHandsFreeBtn: $("dockHandsFreeBtn"),
    dockTtsBtn: $("dockTtsBtn"),
    dockChatBtn: $("dockChatBtn"),
    dockEstopBtn: $("dockEstopBtn"),
    pngModalBackdrop: $("pngModalBackdrop"),
    pngtuberModal: $("pngtuberModal"),
    closePngModalBtn: $("closePngModalBtn"),
    countdownBanner: $("countdownBanner"),
    countdownText: $("countdownText"),
    countdownFill: $("countdownFill"),
    cancelCountdownBtn: $("cancelCountdownBtn"),
    waveformCanvas: $("waveformCanvas"),
    composerCard: $("composerCard"),
    attachmentStrip: $("attachmentStrip"),
    captureScreenBtn: $("captureScreenBtn"),
    paletteBackdrop: $("paletteBackdrop"),
    commandPaletteModal: $("commandPaletteModal"),
    paletteInput: $("paletteInput"),
    paletteList: $("paletteList"),
    imageLightbox: $("imageLightbox"),
    lightboxImg: $("lightboxImg"),
    micBtn: $("micBtn"),
    composerInput: $("composerInput"),
    stopTtsBtn: $("stopTtsBtn"),
    sendBtn: $("sendBtn"),
    drawerBackdrop: $("drawerBackdrop"),
    sideDrawer: $("sideDrawer"),
    tabSettingsBtn: $("tabSettingsBtn"),
    tabMemoryBtn: $("tabMemoryBtn"),
    tabLogsBtn: $("tabLogsBtn"),
    settingsForm: $("settingsForm"),
    memoryPane: $("memoryPane"),
    memoryCategorySelect: $("memoryCategorySelect"),
    memoryPinCheck: $("memoryPinCheck"),
    memoryContentInput: $("memoryContentInput"),
    addMemoryBtn: $("addMemoryBtn"),
    memoryList: $("memoryList"),
    logsPane: $("logsPane"),
    logLevelFilter: $("logLevelFilter"),
    logSearchInput: $("logSearchInput"),
    clearLogsBtn: $("clearLogsBtn"),
    logViewer: $("logViewer"),
    toast: $("toast"),
  };

  let toastTimer = null;
  function showToast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2600);
  }

  const callStage =
    typeof window.AgyCallStage === "function" && el.callAvatarCanvas
      ? new window.AgyCallStage({
          canvas: el.callAvatarCanvas,
          pngStage: el.pngtuberStage,
          pngImg: el.pngtuberImg,
          pngGlow: el.pngtuberGlow,
          pngEmpty: el.pngtuberEmpty,
          token: TOKEN,
        })
      : null;

  async function apiFetch(path, options = {}) {
    const headers = Object.assign(
      { "X-Agy-Token": TOKEN },
      options.body ? { "Content-Type": "application/json" } : {},
      options.headers || {}
    );
    const resp = await fetch(path, Object.assign({}, options, { headers }));
    if (!resp.ok) {
      let detail = resp.statusText;
      try {
        const err = await resp.json();
        if (typeof err.detail === "string") {
          detail = err.detail;
        } else if (Array.isArray(err.detail)) {
          detail = err.detail.map((e) => e.msg || JSON.stringify(e)).join("; ");
        } else if (err.detail) {
          detail = JSON.stringify(err.detail);
        }
      } catch (_) {}
      throw new Error(`${resp.status}: ${detail}`);
    }
    const ct = resp.headers.get("content-type") || "";
    if (ct.includes("application/json")) return resp.json();
    return resp.text();
  }

  function wsSend(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
    }
  }

  // ---- Safe Offline Markdown Renderer + Syntax Highlighter ----

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function highlightCode(rawCode) {
    let html = escapeHtml(rawCode);
    // Comments
    html = html.replace(/(#[^\n]*|\/\/[^\n]*)/g, '<span class="tok-com">$1</span>');
    // Strings
    html = html.replace(/(&quot;[^&]*?&quot;|'[^']*?')/g, '<span class="tok-str">$1</span>');
    // Keywords
    html = html.replace(
      /\b(def|class|return|import|from|async|await|if|elif|else|for|while|try|except|finally|with|as|True|False|None|const|let|var|function|export|param)\b/g,
      '<span class="tok-kw">$1</span>'
    );
    // Numbers
    html = html.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="tok-num">$1</span>');
    return html;
  }

  function renderMarkdown(md) {
    if (!md) return "";
    const codeBlocks = [];
    const textWithTokens = String(md).replace(/```([\w+-]*)\r?\n?([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push({ lang: lang || "text", code: code.replace(/\n$/, "") });
      return `@@CODEBLOCK_${idx}@@`;
    });

    const lines = textWithTokens.split(/\r?\n/);
    const out = [];
    let inUl = false;
    let inOl = false;

    const closeLists = () => {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (inOl) { out.push("</ol>"); inOl = false; }
    };

    const formatInline = (s) => {
      let safe = escapeHtml(s);
      safe = safe.replace(
        /!\[([^\]]*)\]\((\/api\/vision\/[A-Za-z0-9_\-]+)\)/g,
        (_, alt, path) =>
          `<img class="chat-screenshot" src="${path}?token=${encodeURIComponent(TOKEN)}" alt="${alt || "screenshot"}" />`
      );
      safe = safe.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>');
      safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      safe = safe.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      safe = safe.replace(
        /\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
      );
      return safe;
    };

    for (const line of lines) {
      const tokenMatch = line.trim().match(/^@@CODEBLOCK_(\d+)@@$/);
      if (tokenMatch) {
        closeLists();
        const blk = codeBlocks[Number(tokenMatch[1])];
        out.push(
          `<div class="code-block">` +
            `<div class="code-block-header"><span>${escapeHtml(blk.lang)}</span>` +
            `<button class="btn btn-ghost btn-xs copy-code-btn" type="button" data-code="${escapeHtml(blk.code)}">Copy</button></div>` +
            `<pre><code>${highlightCode(blk.code)}</code></pre>` +
          `</div>`
        );
        continue;
      }

      const h3 = line.match(/^###\s+(.*)/);
      const h2 = line.match(/^##\s+(.*)/);
      const h1 = line.match(/^#\s+(.*)/);
      if (h3) { closeLists(); out.push(`<h3>${formatInline(h3[1])}</h3>`); continue; }
      if (h2) { closeLists(); out.push(`<h2>${formatInline(h2[1])}</h2>`); continue; }
      if (h1) { closeLists(); out.push(`<h1>${formatInline(h1[1])}</h1>`); continue; }

      const bq = line.match(/^>\s?(.*)/);
      if (bq) { closeLists(); out.push(`<blockquote>${formatInline(bq[1])}</blockquote>`); continue; }

      const ul = line.match(/^\s*[-*]\s+(.*)/);
      if (ul) {
        if (inOl) { out.push("</ol>"); inOl = false; }
        if (!inUl) { out.push("<ul>"); inUl = true; }
        out.push(`<li>${formatInline(ul[1])}</li>`);
        continue;
      }

      const ol = line.match(/^\s*\d+\.\s+(.*)/);
      if (ol) {
        if (inUl) { out.push("</ul>"); inUl = false; }
        if (!inOl) { out.push("<ol>"); inOl = true; }
        out.push(`<li>${formatInline(ol[1])}</li>`);
        continue;
      }

      if (!line.trim()) {
        closeLists();
        continue;
      }
      closeLists();
      out.push(`<p>${formatInline(line)}</p>`);
    }
    closeLists();
    return out.join("\n");
  }

  // ---- Waveform Canvas ----

  function drawWaveform() {
    const canvas = el.waveformCanvas;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    const bars = state.rmsHistory.length;
    const gap = 3;
    const barW = Math.max(2, (w - gap * (bars - 1)) / bars);
    for (let i = 0; i < bars; i++) {
      const lv = Math.max(0, Math.min(1, state.rmsHistory[i] || 0));
      const barH = Math.max(2, Math.round(lv * (h - 2)));
      const x = i * (barW + gap);
      const y = Math.round((h - barH) / 2);
      if (lv > 0.9) ctx.fillStyle = "#f59e0b";
      else if (lv > 0.05) ctx.fillStyle = state.recording ? "#22c55e" : "#a855f7";
      else ctx.fillStyle = "rgba(148, 163, 184, 0.22)";
      ctx.fillRect(x, y, barW, barH);
    }
  }

  function pushRms(level) {
    state.rmsHistory.shift();
    state.rmsHistory.push(level);
    drawWaveform();
  }

  // ---- UI Rendering ----

  function formatWhisperPill(device, computeType, backend, loaded) {
    const dev = String(device || "").trim();
    const comp = String(computeType || "").trim();
    if (dev && dev !== "unloaded") {
      return comp && comp !== "unloaded" ? `${dev} · ${comp}` : dev;
    }
    const raw = String(backend || "").trim();
    if (loaded && raw && !raw.includes("unloaded")) {
      return raw.replace("/", " · ");
    }
    if (raw && !raw.includes("unloaded")) {
      return raw.replace("/", " · ");
    }
    return "standby";
  }

  function applyWhisperState(msg) {
    if (!msg || !el.whisperBackend) return;
    el.whisperBackend.textContent = formatWhisperPill(
      msg.stt_device,
      msg.stt_compute_type,
      msg.stt_backend,
      Boolean(msg.stt_loaded)
    );
  }

  function applyStatus(status, detail) {
    state.status = status;
    el.statusText.textContent = status;
    el.statusPill.setAttribute("data-status", status);
    if (el.callView) el.callView.setAttribute("data-status", status);
    if (callStage) callStage.setStatus(status);
    if (detail) el.detailText.textContent = detail;
    state.recording = status === "LISTENING";
    el.micBtn.classList.toggle("recording", state.recording);
    if (el.dockMicBtn) el.dockMicBtn.classList.toggle("recording", state.recording);
    if (!state.recording) {
      state.rmsHistory.fill(0);
      drawWaveform();
      if (callStage && !state.handsFree) callStage.setRmsLevel(0);
    }
  }

  function applyControlsUI() {
    el.engineLmBtn.classList.toggle("active", state.engine === "lm_studio");
    el.engineAgyBtn.classList.toggle("active", state.engine === "antigravity");
    el.modelPickerWrap.style.opacity = state.engine === "lm_studio" ? "1" : "0.45";
    if (el.copyBridgeRulesBtn) {
      el.copyBridgeRulesBtn.classList.toggle("hidden", state.engine !== "antigravity");
    }

    el.dispatchModeLabel.textContent = state.dispatchMode;
    el.dispatchModeBtn.classList.toggle("active", state.dispatchMode === "SAFE_PASTE");
    el.dispatchModeBtn.classList.toggle("warn", state.dispatchMode === "AUTO_SEND");

    el.voiceGuardLabel.textContent = state.voiceGuard ? "Guard: ON" : "Guard: OFF";
    el.voiceGuardBtn.classList.toggle("active", state.voiceGuard);

    el.autoReadBtn.classList.toggle("active", state.autoReadTts);
    if (el.dockTtsBtn) {
      el.dockTtsBtn.classList.toggle("active", state.autoReadTts);
      el.dockTtsBtn.setAttribute("aria-pressed", String(state.autoReadTts));
    }

    if (el.callModeToggleBtn && el.callModeToggleLabel) {
      el.callModeToggleBtn.classList.toggle("active", state.callViewActive);
      el.callModeToggleBtn.setAttribute("aria-pressed", String(state.callViewActive));
      el.callModeToggleLabel.textContent = state.callViewActive ? "Chat View" : "Call View";
    }

    if (el.callHandsFreePill && el.callHandsFreeLabel) {
      el.callHandsFreePill.classList.toggle("active", state.handsFree);
      el.callHandsFreePill.setAttribute("aria-pressed", String(state.handsFree));
      el.callHandsFreeLabel.textContent = state.handsFree ? "Hands-Free: ON" : "Hands-Free: OFF";
    }
    if (el.dockHandsFreeBtn) {
      el.dockHandsFreeBtn.classList.toggle("active", state.handsFree);
      el.dockHandsFreeBtn.setAttribute("aria-pressed", String(state.handsFree));
    }
    if (el.callNoiseMeter) {
      el.callNoiseMeter.classList.toggle("hidden", !state.handsFree);
    }

    if (el.callBargeInPill && el.callBargeInLabel) {
      el.callBargeInPill.classList.toggle("active", state.bargeIn);
      el.callBargeInPill.setAttribute("aria-pressed", String(state.bargeIn));
      el.callBargeInLabel.textContent = state.bargeIn
        ? "Barge-In (Headphones): ON"
        : "Barge-In (Headphones): OFF";
    }

    for (const btn of document.querySelectorAll("[data-avatar-style]")) {
      btn.classList.toggle("active", btn.getAttribute("data-avatar-style") === state.avatarStyle);
    }
    if (el.openPngModalBtn) {
      el.openPngModalBtn.classList.toggle("hidden", state.avatarStyle !== "pngtuber");
    }
    if (callStage) {
      callStage.setAvatarStyle(state.avatarStyle);
    }

    if (el.mcpToggleBtn && el.mcpToggleLabel) {
      el.mcpToggleBtn.disabled = state.mcpBusy;
      if (state.mcpEnabled === true) {
        el.mcpToggleLabel.textContent = "MCP: ON";
        el.mcpToggleBtn.classList.add("active");
        el.mcpToggleBtn.classList.remove("warn");
      } else if (state.mcpEnabled === false) {
        el.mcpToggleLabel.textContent = "MCP: OFF";
        el.mcpToggleBtn.classList.remove("active");
        el.mcpToggleBtn.classList.add("warn");
      } else {
        el.mcpToggleLabel.textContent = "MCP: ...";
        el.mcpToggleBtn.classList.remove("active", "warn");
      }
    }
  }

  function updateSendButtonUI() {
    if (!el.sendBtn) return;
    if (state.streaming) {
      el.sendBtn.className = "btn btn-stop-gen send-btn";
      el.sendBtn.setAttribute("aria-label", "Stop generating");
      el.sendBtn.title = "Stop generating (soft cancel — keeps windows-mcp active)";
      el.sendBtn.innerHTML =
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
        '<rect x="6" y="6" width="12" height="12" rx="2" /></svg><span>Stop</span>';
    } else {
      el.sendBtn.className = "btn btn-primary send-btn";
      el.sendBtn.setAttribute("aria-label", "Send message");
      el.sendBtn.title = "Send message";
      el.sendBtn.innerHTML =
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">' +
        '<line x1="22" y1="2" x2="11" y2="13" />' +
        '<polygon points="22 2 15 22 11 13 2 9 22 2" /></svg><span>Send</span>';
    }
  }

  function renderWorkspaceProfiles() {
    if (!el.workspaceProfileBar || !el.workspaceProfileSelect) return;
    const entries = Object.keys(state.workspaceProfiles || {});
    el.workspaceProfileBar.classList.toggle("hidden", entries.length === 0);
    el.workspaceProfileSelect.innerHTML = "";
    for (const name of entries) {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = `Workspace: ${name}`;
      if (name === state.activeWorkspaceProfile) opt.selected = true;
      el.workspaceProfileSelect.appendChild(opt);
    }
  }

  async function switchWorkspaceProfile(name) {
    if (!name) return;
    try {
      const data = await apiFetch("/api/workspace/profile", {
        method: "POST",
        body: JSON.stringify({ profile: name }),
      });
      state.activeWorkspaceProfile = data.profile || data.active_workspace_profile || name;
      renderWorkspaceProfiles();
      showToast(`Workspace -> ${state.activeWorkspaceProfile}`);
    } catch (err) {
      showToast(`Workspace switch failed: ${err.message}`);
    }
  }

  function renderModels() {
    const sel = el.modelSelect;
    sel.innerHTML = "";
    const models = state.models.length ? state.models : [state.activeModel || "LM Studio offline"];
    for (const id of models) {
      const opt = document.createElement("option");
      opt.value = id;
      opt.textContent = id;
      if (id === state.activeModel) opt.selected = true;
      sel.appendChild(opt);
    }
  }

  function renderMacros() {
    el.macroPills.innerHTML = "";
    for (const item of state.prompts) {
      const rawLabel = String(item.label || item.trigger || "");
      if (/_rules/i.test(rawLabel)) continue;
      const cleanLabel = rawLabel.replace(/\.md$/i, "").trim();
      if (!cleanLabel) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "macro-pill";
      btn.textContent = cleanLabel;
      btn.title = item.content.slice(0, 140);
      btn.addEventListener("click", () => runMacro(item.trigger));
      el.macroPills.appendChild(btn);
    }
  }

  function renderSessions() {
    el.sessionList.innerHTML = "";
    for (const sess of state.sessions) {
      const item = document.createElement("div");
      item.className = "session-item" + (sess.id === state.activeSessionId ? " active" : "");
      item.setAttribute("role", "listitem");

      const top = document.createElement("div");
      top.className = "session-row-top";
      const title = document.createElement("div");
      title.className = "session-title";
      title.textContent = sess.title;
      top.appendChild(title);

      const meta = document.createElement("div");
      meta.className = "session-row-meta";
      const badge = document.createElement("span");
      badge.className = `mode-badge ${sess.mode}`;
      badge.textContent = sess.mode === "antigravity" ? "Antigravity" : "LM Studio";
      meta.appendChild(badge);

      const actions = document.createElement("div");
      actions.className = "session-actions";

      const renameBtn = document.createElement("button");
      renameBtn.type = "button";
      renameBtn.className = "icon-btn icon-btn-xs";
      renameBtn.title = "Rename session";
      renameBtn.setAttribute("aria-label", `Rename ${sess.title}`);
      renameBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>';
      renameBtn.addEventListener("click", (e) => { e.stopPropagation(); renameSession(sess); });

      const exportBtn = document.createElement("button");
      exportBtn.type = "button";
      exportBtn.className = "icon-btn icon-btn-xs";
      exportBtn.title = "Export Markdown";
      exportBtn.setAttribute("aria-label", `Export ${sess.title} as Markdown`);
      exportBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
      exportBtn.addEventListener("click", (e) => { e.stopPropagation(); exportSession(sess.id); });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "icon-btn icon-btn-xs";
      delBtn.title = "Delete session";
      delBtn.setAttribute("aria-label", `Delete ${sess.title}`);
      delBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>';
      delBtn.addEventListener("click", (e) => { e.stopPropagation(); deleteSession(sess.id); });

      actions.append(renameBtn, exportBtn, delBtn);
      meta.appendChild(actions);

      item.append(top, meta);
      item.addEventListener("click", () => selectSession(sess.id));
      el.sessionList.appendChild(item);
    }
  }

  function createMessageCard(msg, isStreaming = false) {
    const card = document.createElement("article");
    card.className = `msg-card ${msg.role}`;
    if (msg.id) card.dataset.msgId = String(msg.id);

    const header = document.createElement("div");
    header.className = "msg-header";

    const roleLabel =
      msg.role === "user" ? "You" : msg.role === "assistant" ? "Assistant" : "Bridge";
    const metaParts = [msg.source || ""];
    if (msg.elapsed_ms > 0) metaParts.push(`${Math.round(msg.elapsed_ms)}ms`);

    const left = document.createElement("div");
    left.className = "msg-role";
    left.innerHTML = `<span>${roleLabel}</span><span class="msg-meta">${escapeHtml(metaParts.filter(Boolean).join(" · "))}</span>`;
    header.appendChild(left);

    if (!isStreaming && msg.role !== "system") {
      const actions = document.createElement("div");
      actions.className = "msg-actions";

      const isThisSpeaking = state.ttsSpeaking && state.speakingMessageId === msg.id;
      const speakBtn = document.createElement("button");
      speakBtn.type = "button";
      speakBtn.className = "msg-action-btn" + (isThisSpeaking ? " speaking" : "");
      speakBtn.textContent = isThisSpeaking ? "Stop" : "Speak";
      speakBtn.addEventListener("click", () => {
        if (state.ttsSpeaking && state.speakingMessageId === msg.id) {
          wsSend({ action: "stop_tts" });
        } else {
          wsSend({ action: "speak_message", text: msg.content, message_id: msg.id });
        }
      });

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "msg-action-btn";
      copyBtn.textContent = "Copy";
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(msg.content);
          showToast("Copied to clipboard");
        } catch (_) {
          showToast("Copy failed");
        }
      });

      const bridgeBtn = document.createElement("button");
      bridgeBtn.type = "button";
      bridgeBtn.className = "msg-action-btn";
      bridgeBtn.textContent = "Send to Antigravity";
      bridgeBtn.addEventListener("click", () => {
        wsSend({
          action: "redispatch_antigravity",
          session_id: state.activeSessionId,
          content: msg.content,
        });
        showToast("Dispatched to Antigravity Bridge");
      });

      actions.append(speakBtn, copyBtn, bridgeBtn);
      if (msg.role === "user" && String(msg.source || "").includes("voice")) {
        const replayId = msg.replay_id || msg._replayId;
        if (replayId) {
          const replayBtn = document.createElement("button");
          replayBtn.type = "button";
          replayBtn.className = "msg-action-btn";
          replayBtn.textContent = "Replay my mic";
          replayBtn.title = "Play back your original recorded microphone audio";
          replayBtn.addEventListener("click", () => replayUserMic(replayId));
          actions.append(replayBtn);
        }
        const glossBtn = document.createElement("button");
        glossBtn.type = "button";
        glossBtn.className = "msg-action-btn";
        glossBtn.textContent = "+ Glossary";
        glossBtn.title = "Correct a misheard technical term and add it to post_process.glossary";
        glossBtn.addEventListener("click", () => correctAndAddGlossary(msg.content));
        actions.append(glossBtn);
      }
      header.appendChild(actions);
    }

    card.appendChild(header);

    if (msg.raw_transcript && msg.raw_transcript.trim() !== msg.content.trim()) {
      const details = document.createElement("details");
      details.className = "raw-transcript-details";
      details.innerHTML =
        `<summary>Polished voice transcript (click to view raw)</summary>` +
        `<div style="margin-top:4px">${escapeHtml(msg.raw_transcript)}</div>`;
      card.appendChild(details);
    }

    const body = document.createElement("div");
    body.className = "msg-body";
    body.innerHTML =
      renderMarkdown(msg.content) + (isStreaming ? '<span class="streaming-cursor"></span>' : "");
    card.appendChild(body);
    if (msg._telemetryLabel) {
      const chip = document.createElement("div");
      chip.className = "msg-telemetry-chip";
      chip.textContent = msg._telemetryLabel;
      card.appendChild(chip);
    }
    return card;
  }

  function renderMessages() {
    el.chatStream.innerHTML = "";
    if (!state.messages.length && !state.streaming) {
      el.chatStream.innerHTML = `
        <div class="chat-empty">
          <h2>agy-voice-pilot v1.0.0</h2>
          <p>Speak with local faster-whisper, share your screen, stream from LM Studio, or bridge safely to Antigravity with OS-level 3-Layer Emergency Stop.</p>
          <div class="empty-shortcuts">
            <div><kbd>F9</kbd> Hold &amp; release to speak</div>
            <div><kbd>F12</kbd> Cut mic, TTS &amp; windows-mcp</div>
            <div><kbd>Ctrl+K</kbd> Command Palette</div>
            <div><kbd>Ctrl+Shift+C</kbd> Live Call Mode</div>
            <div><kbd>Ctrl+Alt+R</kbd> Read clipboard aloud</div>
            <div><kbd>Esc</kbd> Cancel 1.2s AUTO_SEND</div>
          </div>
        </div>
      `;
      return;
    }

    for (const msg of state.messages) {
      el.chatStream.appendChild(createMessageCard(msg, false));
    }
    if (state.streaming) {
      const streamCard = createMessageCard(
        {
          role: "assistant",
          content: state.streamBuffer,
          source:
            state.streamSource ||
            (state.engine === "antigravity"
              ? `antigravity:${state.antigravityCliName || "agy"}`
              : `lm_studio:${state.activeModel}`),
        },
        true
      );
      streamCard.id = "activeStreamCard";
      el.chatStream.appendChild(streamCard);
    }
    if (state.pendingMcpRetry && state.pendingMcpRetry.sessionId === state.activeSessionId) {
      const retryCard = document.createElement("div");
      retryCard.className = "mcp-retry-card";
      const txt = document.createElement("span");
      txt.className = "mcp-retry-text";
      txt.textContent = "windows-mcp is OFF — enable GUI automation to run this desktop task.";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-primary btn-xs";
      btn.textContent = "Enable MCP & Retry";
      btn.addEventListener("click", () => {
        const pending = state.pendingMcpRetry;
        if (!pending) return;
        state.pendingMcpRetry = null;
        renderMessages();
        wsSend({
          action: "enable_mcp_and_retry",
          session_id: pending.sessionId,
          content: pending.originalText,
          handoff_prompt: pending.handoffPrompt,
        });
        showToast("Enabling windows-mcp & retrying GUI task...");
      });
      retryCard.append(txt, btn);
      el.chatStream.appendChild(retryCard);
    }
    if (state.pendingConfirm && state.pendingConfirm.sessionId === state.activeSessionId) {
      const c = state.pendingConfirm;
      const card = document.createElement("div");
      card.className = "confirm-card";
      const txt = document.createElement("span");
      txt.className = "confirm-text";
      txt.textContent = `Confirm (${c.reason}): "${c.originalText}"`;
      const acts = document.createElement("div");
      acts.className = "confirm-actions";

      const runBtn = document.createElement("button");
      runBtn.type = "button";
      runBtn.className = "btn btn-primary btn-xs";
      runBtn.textContent = "Run Now";
      runBtn.addEventListener("click", () => resolvePendingConfirm("run"));

      const chatBtn = document.createElement("button");
      chatBtn.type = "button";
      chatBtn.className = "btn btn-ghost btn-xs";
      chatBtn.textContent = "Send to Chat Instead";
      chatBtn.addEventListener("click", () => resolvePendingConfirm("chat"));

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-ghost btn-xs";
      cancelBtn.textContent = "Cancel (Esc)";
      cancelBtn.addEventListener("click", () => resolvePendingConfirm("cancel"));

      acts.append(runBtn, chatBtn, cancelBtn);
      card.append(txt, acts);
      el.chatStream.appendChild(card);
    }
    el.chatStream.scrollTop = el.chatStream.scrollHeight;
    updateCallSubtitles();
  }

  function updateCallConfirmUI() {
    if (!el.callConfirmCard || !el.callConfirmText) return;
    if (state.pendingConfirm) {
      el.callConfirmText.textContent = `Confirm (${state.pendingConfirm.reason}): "${state.pendingConfirm.originalText}"`;
      el.callConfirmCard.classList.remove("hidden");
    } else {
      el.callConfirmCard.classList.add("hidden");
    }
  }

  function resolvePendingConfirm(choice) {
    const pending = state.pendingConfirm;
    if (!pending) return;
    state.pendingConfirm = null;
    updateCallConfirmUI();
    renderMessages();
    wsSend({ action: "confirm_action", confirm_id: pending.confirmId, choice });
  }

  async function correctAndAddGlossary(defaultPhrase = "") {
    const suggested = String(defaultPhrase || "").trim().slice(0, 60);
    const term = window.prompt(
      "Enter the exact spelling of the technical term to add to Whisper & LLM glossary:",
      suggested
    );
    if (!term || !term.trim()) return;
    try {
      await apiFetch("/api/glossary/add", {
        method: "POST",
        body: JSON.stringify({ term: term.trim() }),
      });
      showToast(`Added "${term.trim()}" to glossary`);
    } catch (err) {
      showToast(`Glossary update failed: ${err.message}`);
    }
  }

  function renderTelemetryPill() {
    if (!el.telemetryText) return;
    const latest = state.turnMetrics.length ? state.turnMetrics[state.turnMetrics.length - 1] : null;
    const parts = [];
    if (latest) {
      if (latest.stt_ms) parts.push(`STT ${Math.round(latest.stt_ms)}ms`);
      if (latest.post_process_ms) parts.push(`Clean ${Math.round(latest.post_process_ms)}ms`);
      if (latest.llm_first_token_ms) parts.push(`TTFT ${Math.round(latest.llm_first_token_ms)}ms`);
      if (latest.route_tier) parts.push(String(latest.route_tier));
    }
    parts.push(
      `Noise ${state.noiseFloorRms.toFixed(3)} / Thr ${state.effectiveThreshold.toFixed(3)}`
    );
    el.telemetryText.textContent = parts.join(" · ");
  }

  function updateNoiseMeterUI(level) {
    if (!el.callNoiseMeter || !state.handsFree) return;
    if (el.callNoiseLabel) {
      el.callNoiseLabel.textContent =
        `Mic ${(level * 0.2).toFixed(3)} · Noise Floor ${state.noiseFloorRms.toFixed(3)} · Thr ${state.effectiveThreshold.toFixed(3)}`;
    }
    if (el.callNoiseFill) {
      el.callNoiseFill.style.width = `${Math.max(0, Math.min(100, level * 100)).toFixed(1)}%`;
    }
    if (el.callNoiseThrMarker) {
      const thrPct = Math.max(4, Math.min(96, state.effectiveThreshold * 500));
      el.callNoiseThrMarker.style.left = `${thrPct.toFixed(1)}%`;
    }
  }

  function updateCallSubtitles() {
    if (!el.subtitleUser || !el.subtitleAssistant) return;
    let lastUser = "";
    let lastAssistant = "";
    for (let i = state.messages.length - 1; i >= 0; i--) {
      const m = state.messages[i];
      if (!lastUser && m.role === "user") lastUser = m.content;
      if (!lastAssistant && m.role === "assistant") lastAssistant = m.content;
      if (lastUser && lastAssistant) break;
    }
    if (state.streaming && state.streamBuffer) {
      lastAssistant = state.streamBuffer;
    }
    el.subtitleUser.textContent = lastUser ? `You: ${lastUser.slice(0, 160)}` : "";
    const cleanAssistant = lastAssistant.replace(/```[\s\S]*?```/g, "[code on screen]").trim();
    el.subtitleAssistant.textContent =
      cleanAssistant.slice(-240) || "Hold F9 or enable Hands-Free to talk live...";
  }

  function setCallView(active) {
    state.callViewActive = Boolean(active);
    if (el.chatStream) el.chatStream.classList.toggle("hidden", state.callViewActive);
    if (el.composerWrap) el.composerWrap.classList.toggle("hidden", state.callViewActive);
    if (el.callView) el.callView.classList.toggle("hidden", !state.callViewActive);
    if (callStage) callStage.setActive(state.callViewActive);
    updateCallSubtitles();
    applyControlsUI();
  }

  async function refreshAvatarStatus() {
    try {
      const data = await apiFetch("/api/avatar/status");
      state.avatarStates = data.states || state.avatarStates;
      if (callStage) callStage.setAvatarStatus(state.avatarStates);
      renderAvatarModalThumbs();
    } catch (_) {}
  }

  function renderAvatarModalThumbs() {
    const map = [
      ["idle", "thumbIdle", "phIdle"],
      ["blink", "thumbBlink", "phBlink"],
      ["talk", "thumbTalk", "phTalk"],
      ["think", "thumbThink", "phThink"],
    ];
    const ver = Date.now();
    for (const [key, imgId, phId] of map) {
      const img = $(imgId);
      const ph = $(phId);
      if (!img || !ph) continue;
      if (state.avatarStates[key]) {
        img.src = `/api/avatar/${key}?token=${encodeURIComponent(TOKEN)}&v=${ver}`;
        img.classList.remove("hidden");
        ph.classList.add("hidden");
      } else {
        img.classList.add("hidden");
        ph.classList.remove("hidden");
      }
    }
  }

  function openPngModal() {
    if (el.pngModalBackdrop) el.pngModalBackdrop.classList.remove("hidden");
    if (el.pngtuberModal) el.pngtuberModal.classList.remove("hidden");
    refreshAvatarStatus();
  }

  function closePngModal() {
    if (el.pngModalBackdrop) el.pngModalBackdrop.classList.add("hidden");
    if (el.pngtuberModal) el.pngtuberModal.classList.add("hidden");
  }

  async function uploadAvatarFile(slotState, file) {
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      showToast("Image exceeds 5 MB limit");
      return;
    }
    try {
      const resp = await fetch(`/api/avatar/${encodeURIComponent(slotState)}`, {
        method: "POST",
        headers: {
          "X-Agy-Token": TOKEN,
          "Content-Type": file.type || "application/octet-stream",
        },
        body: file,
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || resp.statusText);
      }
      await refreshAvatarStatus();
      showToast(`Uploaded ${slotState} sprite`);
    } catch (err) {
      showToast(`Upload failed: ${err.message}`);
    }
  }

  async function clearAvatarSlot(slotState) {
    try {
      await apiFetch(`/api/avatar/${encodeURIComponent(slotState)}`, { method: "DELETE" });
      await refreshAvatarStatus();
      showToast(`Cleared ${slotState} sprite`);
    } catch (err) {
      showToast(`Clear failed: ${err.message}`);
    }
  }

  async function toggleHandsFree(desired = null) {
    try {
      const next = desired === null ? !state.handsFree : Boolean(desired);
      const data = await apiFetch("/api/call/hands-free", {
        method: "POST",
        body: JSON.stringify({ enabled: next }),
      });
      state.handsFree = Boolean(data.hands_free);
      state.bargeIn = Boolean(data.barge_in);
      applyControlsUI();
      showToast(state.handsFree ? "Hands-Free Call ON" : "Hands-Free Call OFF");
    } catch (err) {
      showToast(`Hands-Free error: ${err.message}`);
    }
  }

  async function toggleBargeIn() {
    try {
      const data = await apiFetch("/api/call/hands-free", {
        method: "POST",
        body: JSON.stringify({ barge_in: !state.bargeIn }),
      });
      state.bargeIn = Boolean(data.barge_in);
      applyControlsUI();
      showToast(
        state.bargeIn
          ? "Barge-In ON (use headphones to avoid echo)"
          : "Barge-In OFF (echo-safe mode)"
      );
    } catch (err) {
      showToast(`Barge-In error: ${err.message}`);
    }
  }

  async function selectAvatarStyle(style) {
    state.avatarStyle = style;
    applyControlsUI();
    try {
      await apiFetch("/api/config", {
        method: "PATCH",
        body: JSON.stringify({ patch: { call_mode: { avatar_style: style } } }),
      });
    } catch (_) {}
  }

  function updateStreamingCard() {
    let card = $("activeStreamCard");
    if (!card) {
      renderMessages();
      return;
    }
    const body = card.querySelector(".msg-body");
    if (body) {
      body.innerHTML = renderMarkdown(state.streamBuffer) + '<span class="streaming-cursor"></span>';
    }
    el.chatStream.scrollTop = el.chatStream.scrollHeight;
    updateCallSubtitles();
  }

  function renderLogs() {
    const level = el.logLevelFilter.value;
    const q = el.logSearchInput.value.trim().toLowerCase();
    const filtered = state.logs.filter((line) => {
      if (level !== "ALL" && !line.includes(` ${level} `)) return false;
      if (q && !line.toLowerCase().includes(q)) return false;
      return true;
    });
    el.logViewer.textContent = filtered.join("\n");
    el.logViewer.scrollTop = el.logViewer.scrollHeight;
  }

  // ---- Actions ----

  async function loadSessions(query = "") {
    const data = await apiFetch(`/api/sessions?q=${encodeURIComponent(query)}`);
    state.sessions = data.sessions || [];
    renderSessions();
  }

  async function selectSession(sessionId) {
    const data = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages`);
    state.activeSessionId = data.session.id;
    state.engine = data.session.mode || state.engine;
    state.messages = data.messages || [];
    state.streaming = false;
    state.streamBuffer = "";
    wsSend({ action: "set_active_session", session_id: sessionId });
    applyControlsUI();
    updateSendButtonUI();
    renderSessions();
    renderMessages();
  }

  async function createSession() {
    const data = await apiFetch("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ title: "New Chat", mode: state.engine }),
    });
    await loadSessions(el.sessionSearch.value);
    await selectSession(data.session.id);
    el.composerInput.focus();
  }

  async function renameSession(sess) {
    const next = window.prompt("Rename session:", sess.title);
    if (!next || !next.trim() || next.trim() === sess.title) return;
    await apiFetch(`/api/sessions/${encodeURIComponent(sess.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ title: next.trim() }),
    });
    await loadSessions(el.sessionSearch.value);
  }

  async function deleteSession(sessionId) {
    const data = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    });
    await loadSessions(el.sessionSearch.value);
    if (data.active_session_id) {
      await selectSession(data.active_session_id);
    }
  }

  async function exportSession(sessionId) {
    const md = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/export`);
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `chat-${sessionId}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast("Exported Markdown");
  }

  async function refreshModels() {
    try {
      const data = await apiFetch("/api/models");
      state.models = data.models || [];
      if (data.active_model) state.activeModel = data.active_model;
      renderModels();
    } catch (_) {}
  }

  async function refreshMcpStatus() {
    try {
      const data = await apiFetch("/api/mcp/status");
      if (data.status === "ENABLED" || data.status === "DISABLED") {
        state.mcpEnabled = Boolean(data.enabled);
      } else {
        state.mcpEnabled = null;
      }
      applyControlsUI();
    } catch (_) {}
  }

  async function toggleMcpServer() {
    if (state.mcpBusy) return;
    state.mcpBusy = true;
    applyControlsUI();
    try {
      const desired = state.mcpEnabled === null ? true : !state.mcpEnabled;
      const data = await apiFetch("/api/mcp/toggle", {
        method: "POST",
        body: JSON.stringify({ enable: desired }),
      });
      state.mcpEnabled = Boolean(data.enabled);
      if (state.mcpEnabled && state.pendingMcpRetry) {
        state.pendingMcpRetry = null;
        renderMessages();
      }
      showToast(`windows-mcp ${data.status || (state.mcpEnabled ? "ENABLED" : "DISABLED")}`);
    } catch (err) {
      showToast(`MCP toggle failed: ${err.message}`);
    } finally {
      state.mcpBusy = false;
      applyControlsUI();
    }
  }

  function renderAttachments() {
    if (!el.attachmentStrip) return;
    el.attachmentStrip.innerHTML = "";
    el.attachmentStrip.classList.toggle("hidden", state.pendingAttachments.length === 0);
    for (const att of state.pendingAttachments) {
      const chip = document.createElement("div");
      chip.className = "attachment-chip";
      const thumb = document.createElement("img");
      thumb.src = `/api/vision/${encodeURIComponent(att.capture_id)}?token=${encodeURIComponent(TOKEN)}`;
      thumb.alt = att.window_title || "screenshot";
      const lbl = document.createElement("span");
      lbl.textContent = (att.window_title || "Screenshot").slice(0, 22);
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "attachment-remove";
      rm.textContent = "×";
      rm.setAttribute("aria-label", "Remove screenshot");
      rm.addEventListener("click", () => {
        state.pendingAttachments = state.pendingAttachments.filter((a) => a.capture_id !== att.capture_id);
        renderAttachments();
      });
      chip.append(thumb, lbl, rm);
      el.attachmentStrip.appendChild(chip);
    }
  }

  async function captureScreenForComposer(mode = "active_window") {
    try {
      const data = await apiFetch("/api/vision/capture", {
        method: "POST",
        body: JSON.stringify({ mode }),
      });
      state.pendingAttachments.push(data);
      renderAttachments();
      showToast(`Captured: ${data.window_title || mode} (${data.width}×${data.height})`);
    } catch (err) {
      showToast(`Capture failed: ${err.message}`);
    }
  }

  async function uploadImageBlobForComposer(file) {
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) {
      showToast("Image exceeds 8 MB limit");
      return;
    }
    try {
      const resp = await fetch("/api/vision/upload", {
        method: "POST",
        headers: {
          "X-Agy-Token": TOKEN,
          "Content-Type": file.type || "application/octet-stream",
        },
        body: file,
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || resp.statusText);
      }
      const data = await resp.json();
      state.pendingAttachments.push(data);
      renderAttachments();
      showToast("Attached screenshot");
    } catch (err) {
      showToast(`Image upload failed: ${err.message}`);
    }
  }

  async function sendMessage() {
    const content = el.composerInput.value.trim();
    const imageIds = state.pendingAttachments.map((a) => a.capture_id);
    if ((!content && imageIds.length === 0) || !state.activeSessionId) return;
    el.composerInput.value = "";
    state.pendingAttachments = [];
    renderAttachments();
    autoResizeComposer();
    await apiFetch(`/api/sessions/${encodeURIComponent(state.activeSessionId)}/messages`, {
      method: "POST",
      body: JSON.stringify({
        content: content || "Analyze this screenshot.",
        engine: state.engine,
        model: state.activeModel,
        source: imageIds.length ? "vision" : "text",
        image_ids: imageIds,
      }),
    });
  }

  async function cancelGeneration() {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      wsSend({ action: "cancel_generation" });
    } else {
      await apiFetch("/api/chat/cancel", { method: "POST" });
    }
  }

  async function copyBridgeRules() {
    try {
      const data = await apiFetch("/api/bridge-rules");
      await navigator.clipboard.writeText(data.content || "");
      showToast("Copied!");
      if (el.copyBridgeRulesLabel) {
        el.copyBridgeRulesLabel.textContent = "Copied!";
        setTimeout(() => {
          if (el.copyBridgeRulesLabel) el.copyBridgeRulesLabel.textContent = "Copy Bridge Rules";
        }, 1500);
      }
    } catch (err) {
      showToast(`Copy failed: ${err.message}`);
    }
  }

  async function quitServer() {
    if (!window.confirm("Quit agy-voice-pilot server and free GPU/RAM?")) return;
    state.shuttingDown = true;
    clearTimeout(state.reconnectTimer);
    try {
      await apiFetch("/api/shutdown", { method: "POST" });
      applyStatus("STOPPED", "Server shut down — VRAM freed");
      showToast("Server shutting down...");
      setTimeout(() => {
        try { window.close(); } catch (_) {}
      }, 450);
    } catch (err) {
      state.shuttingDown = false;
      showToast(`Quit failed: ${err.message}`);
    }
  }

  function runMacro(trigger) {
    if (!state.activeSessionId) return;
    wsSend({
      action: "run_macro",
      trigger,
      session_id: state.activeSessionId,
      engine: state.engine,
      model: state.activeModel,
    });
  }

  function autoResizeComposer() {
    el.composerInput.style.height = "auto";
    el.composerInput.style.height = Math.min(160, el.composerInput.scrollHeight) + "px";
  }

  // ---- Drawer (Settings + Logs) ----

  async function openDrawer(tab = "settings") {
    el.drawerBackdrop.classList.remove("hidden");
    el.sideDrawer.classList.remove("hidden");
    switchDrawerTab(tab);
    await loadSettingsIntoForm();
    try {
      const mData = await apiFetch("/api/metrics");
      state.turnMetrics = mData.turns || [];
      if (typeof mData.noise_floor_rms === "number") state.noiseFloorRms = mData.noise_floor_rms;
      if (typeof mData.effective_threshold === "number") {
        state.effectiveThreshold = mData.effective_threshold;
      }
      renderTelemetryPill();
    } catch (_) {}
    const logData = await apiFetch("/api/logs?tail=250");
    state.logs = logData.lines || [];
    renderLogs();
    loadMemories().catch(() => {});
  }

  function closeDrawer() {
    el.drawerBackdrop.classList.add("hidden");
    el.sideDrawer.classList.add("hidden");
  }

  function switchDrawerTab(tab) {
    const isSettings = tab === "settings";
    const isMemory = tab === "memory";
    const isLogs = tab === "logs";
    el.tabSettingsBtn.classList.toggle("active", isSettings);
    el.tabSettingsBtn.setAttribute("aria-selected", String(isSettings));
    if (el.tabMemoryBtn) {
      el.tabMemoryBtn.classList.toggle("active", isMemory);
      el.tabMemoryBtn.setAttribute("aria-selected", String(isMemory));
    }
    el.tabLogsBtn.classList.toggle("active", isLogs);
    el.tabLogsBtn.setAttribute("aria-selected", String(isLogs));
    el.settingsForm.classList.toggle("hidden", !isSettings);
    if (el.memoryPane) el.memoryPane.classList.toggle("hidden", !isMemory);
    el.logsPane.classList.toggle("hidden", !isLogs);
    if (isMemory) loadMemories().catch(() => {});
  }

  async function loadMemories() {
    if (!el.memoryList) return;
    const data = await apiFetch("/api/memories");
    state.memories = data.memories || [];
    renderMemories();
  }

  function renderMemories() {
    if (!el.memoryList) return;
    el.memoryList.innerHTML = "";
    if (!state.memories.length) {
      el.memoryList.innerHTML =
        '<div style="font-size:12px;color:var(--text-muted);padding:8px 2px;">No memories saved yet. Say "nhớ giúp tôi là..." or add one above.</div>';
      return;
    }
    for (const mem of state.memories) {
      const card = document.createElement("div");
      card.className = "memory-item" + (mem.pinned ? " pinned" : "");

      const head = document.createElement("div");
      head.className = "memory-item-head";
      const cat = document.createElement("span");
      cat.className = "memory-cat";
      cat.textContent = mem.category + (mem.pinned ? " · pinned" : "");

      const actions = document.createElement("div");
      actions.className = "memory-actions";

      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = "btn btn-ghost btn-xs";
      pinBtn.textContent = mem.pinned ? "Unpin" : "Pin";
      pinBtn.addEventListener("click", async () => {
        await apiFetch(`/api/memories/${mem.id}`, {
          method: "PATCH",
          body: JSON.stringify({ pinned: !mem.pinned }),
        });
        await loadMemories();
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-ghost btn-xs";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await apiFetch(`/api/memories/${mem.id}`, { method: "DELETE" });
        await loadMemories();
      });

      actions.appendChild(pinBtn);
      actions.appendChild(delBtn);
      head.appendChild(cat);
      head.appendChild(actions);

      const body = document.createElement("div");
      body.className = "memory-content";
      body.textContent = mem.content;

      card.appendChild(head);
      card.appendChild(body);
      el.memoryList.appendChild(card);
    }
  }

  async function addMemoryFromUI() {
    if (!el.memoryContentInput) return;
    const text = el.memoryContentInput.value.trim();
    if (!text) return;
    await apiFetch("/api/memories", {
      method: "POST",
      body: JSON.stringify({
        content: text,
        category: el.memoryCategorySelect ? el.memoryCategorySelect.value : "preference",
        pinned: el.memoryPinCheck ? el.memoryPinCheck.checked : false,
      }),
    });
    el.memoryContentInput.value = "";
    if (el.memoryPinCheck) el.memoryPinCheck.checked = false;
    await loadMemories();
    showToast("Saved to Companion Memory");
  }

  async function loadAudioDevices(selectedOverride = undefined) {
    const sel = $("cfgInputDevice");
    if (!sel) return;
    try {
      const data = await apiFetch("/api/audio-devices");
      state.audioDevices = data.devices || [];
      const selected = selectedOverride !== undefined ? selectedOverride : data.selected;
      const selectedStr = selected === null || selected === undefined ? "" : String(selected);

      sel.innerHTML = "";
      const defOpt = document.createElement("option");
      defOpt.value = "";
      defOpt.textContent = "System Default";
      sel.appendChild(defOpt);

      let matched = selectedStr === "";
      for (const dev of state.audioDevices) {
        const opt = document.createElement("option");
        opt.value = String(dev.index);
        opt.textContent = `${dev.name}${dev.is_default ? " (default)" : ""}`;
        if (selectedStr === String(dev.index) || selectedStr === dev.name) {
          opt.selected = true;
          matched = true;
        }
        sel.appendChild(opt);
      }

      if (!matched && selectedStr) {
        const missingOpt = document.createElement("option");
        missingOpt.value = selectedStr;
        missingOpt.textContent = `${selectedStr} (disconnected — fallback to default)`;
        missingOpt.selected = true;
        sel.appendChild(missingOpt);
      }
    } catch (_) {}
  }

  async function loadSettingsIntoForm() {
    const data = await apiFetch("/api/config");
    const cfg = data.config;
    $("cfgLanguage").value = cfg.language || "vi";
    $("cfgDispatchMode").value = cfg.dispatcher.default_mode || "SAFE_PASTE";
    $("cfgAntigravityMode").value = (cfg.ui && cfg.ui.antigravity_mode) || "cli";
    $("cfgWorkspaceDir").value = (cfg.ui && cfg.ui.workspace_dir) || "";
    if ($("cfgWorkspaceProfiles")) {
      $("cfgWorkspaceProfiles").value = Object.entries((cfg.ui && cfg.ui.workspace_profiles) || {})
        .map(([k, v]) => `${k} = ${v}`)
        .join("\n");
    }
    if ($("cfgMemoryEnabled")) {
      $("cfgMemoryEnabled").checked = !(cfg.memory && cfg.memory.enabled === false);
    }
    await loadAudioDevices(cfg.stt ? cfg.stt.input_device : null);
    $("cfgPostEnabled").checked = Boolean(cfg.post_process.enabled);
    $("cfgBaseUrl").value = cfg.post_process.base_url || "";
    $("cfgModel").value = cfg.post_process.model || "";
    $("cfgPostMode").value = cfg.post_process.mode || "clean";
    $("cfgTimeout").value = String(cfg.post_process.timeout_sec ?? 0.8);
    $("cfgReasoningEffort").value = cfg.post_process.reasoning_effort || "none";
    $("cfgGlossary").value = (cfg.post_process.glossary || []).join(", ");
    $("cfgVoiceVi").value = cfg.tts.voice_vi || "vi-VN-HoaiMyNeural";
    $("cfgTtsRate").value = cfg.tts.rate || "+5%";
    $("cfgHkPtt").value = cfg.hotkeys.push_to_talk || "f9";
    $("cfgHkStop").value = cfg.hotkeys.emergency_stop || "f12";
    $("cfgHkClip").value = cfg.hotkeys.read_clipboard || "ctrl+alt+r";
    const macroLines = Object.entries(cfg.voice_macros.prompts || {}).map(
      ([k, v]) => `${k} = ${v}`
    );
    $("cfgMacros").value = macroLines.join("\n");

    const dc = cfg.desktop_commander || {};
    $("cfgDesktopEnabled").checked = dc.enabled !== false;
    $("cfgDesktopLlm").checked = dc.use_llm_intent_parser !== false;
    $("cfgDesktopApps").value = Object.entries(dc.apps || {})
      .map(([k, v]) => `${k} = ${v}`)
      .join("\n");
    $("cfgDesktopLinks").value = Object.entries(dc.links || {})
      .map(([k, v]) => `${k} = ${v}`)
      .join("\n");
  }

  function parseKeyValueLines(raw) {
    const out = {};
    for (const rawLine of String(raw || "").split(/\r?\n/)) {
      const idx = rawLine.indexOf("=");
      if (idx > 0) {
        const k = rawLine.slice(0, idx).trim();
        const v = rawLine.slice(idx + 1).trim();
        if (k && v) out[k] = v;
      }
    }
    return out;
  }

  async function saveSettings(e) {
    e.preventDefault();
    const prompts = parseKeyValueLines($("cfgMacros").value);
    const desktopApps = parseKeyValueLines($("cfgDesktopApps").value);
    const desktopLinks = parseKeyValueLines($("cfgDesktopLinks").value);
    const glossary = $("cfgGlossary")
      .value.split(",")
      .map((s) => s.trim())
      .filter(Boolean);

    const rawMicVal = $("cfgInputDevice") ? $("cfgInputDevice").value.trim() : "";
    const parsedMic = rawMicVal === "" ? null : /^\d+$/.test(rawMicVal) ? Number(rawMicVal) : rawMicVal;

    const patch = {
      language: $("cfgLanguage").value,
      stt: { input_device: parsedMic },
      dispatcher: { default_mode: $("cfgDispatchMode").value },
      ui: {
        antigravity_mode: $("cfgAntigravityMode").value,
        workspace_dir: $("cfgWorkspaceDir").value.trim(),
        workspace_profiles: parseKeyValueLines($("cfgWorkspaceProfiles") ? $("cfgWorkspaceProfiles").value : ""),
      },
      memory: {
        enabled: $("cfgMemoryEnabled") ? $("cfgMemoryEnabled").checked : true,
      },
      post_process: {
        enabled: $("cfgPostEnabled").checked,
        base_url: $("cfgBaseUrl").value.trim(),
        model: $("cfgModel").value.trim(),
        mode: $("cfgPostMode").value,
        timeout_sec: Number($("cfgTimeout").value) || 0.8,
        reasoning_effort: $("cfgReasoningEffort").value.trim(),
        glossary,
      },
      tts: {
        voice_vi: $("cfgVoiceVi").value,
        rate: $("cfgTtsRate").value.trim() || "+5%",
      },
      hotkeys: {
        push_to_talk: $("cfgHkPtt").value.trim().toLowerCase() || "f9",
        emergency_stop: $("cfgHkStop").value.trim().toLowerCase() || "f12",
        read_clipboard: $("cfgHkClip").value.trim().toLowerCase() || "ctrl+alt+r",
      },
      voice_macros: { prompts },
      desktop_commander: {
        enabled: $("cfgDesktopEnabled").checked,
        use_llm_intent_parser: $("cfgDesktopLlm").checked,
        apps: desktopApps,
        links: desktopLinks,
      },
    };

    try {
      await apiFetch("/api/config", {
        method: "PATCH",
        body: JSON.stringify({ patch }),
      });
      const promptData = await apiFetch("/api/prompts");
      state.prompts = promptData.items || [];
      renderMacros();
      showToast("Saved settings to config.local.json");
    } catch (err) {
      showToast(`Save failed: ${err.message}`);
    }
  }

  // ---- WebSocket Connection ----

  function connectWS() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws?token=${encodeURIComponent(TOKEN)}`;
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.onmessage = (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch (_) { return; }

      switch (msg.type) {
        case "state":
          applyStatus(msg.status || "IDLE", msg.detail || "");
          applyWhisperState(msg);
          state.dispatchMode = msg.mode || "SAFE_PASTE";
          state.voiceGuard = Boolean(msg.voice_guard);
          state.autoReadTts = Boolean(msg.auto_read_tts);
          if (typeof msg.mcp_enabled === "boolean") state.mcpEnabled = msg.mcp_enabled;
          if (typeof msg.hands_free === "boolean") state.handsFree = msg.hands_free;
          if (typeof msg.barge_in === "boolean") state.bargeIn = msg.barge_in;
          if (msg.avatar_style) state.avatarStyle = msg.avatar_style;
          state.ttsSpeaking = Boolean(msg.tts_speaking);
          state.engine = msg.engine || state.engine;
          state.antigravityMode = msg.antigravity_mode || state.antigravityMode;
          state.antigravityCliAvailable = Boolean(msg.antigravity_cli_available);
          state.antigravityCliName = msg.antigravity_cli_name || "";
          if (msg.workspace_profiles && typeof msg.workspace_profiles === "object") {
            state.workspaceProfiles = msg.workspace_profiles;
          }
          if (typeof msg.active_workspace_profile === "string") {
            state.activeWorkspaceProfile = msg.active_workspace_profile;
          }
          renderWorkspaceProfiles();
          state.activeModel = msg.active_model || state.activeModel;
          if (Array.isArray(msg.models) && msg.models.length) state.models = msg.models;
          if (msg.hotkeys) {
            el.hotkeyHints.textContent = `${msg.hotkeys.push_to_talk.toUpperCase()}: Push-to-Talk · ${msg.hotkeys.emergency_stop.toUpperCase()}: Emergency Stop · ${msg.hotkeys.read_clipboard}: Read Clipboard · Esc: Cancel`;
          }
          applyControlsUI();
          renderModels();
          break;

        case "stt_state":
          applyWhisperState(msg);
          break;

        case "status":
          applyStatus(msg.status, msg.detail);
          break;

        case "rms_level": {
          const lv = Number(msg.level) || 0;
          if (typeof msg.noise_floor_rms === "number") state.noiseFloorRms = msg.noise_floor_rms;
          if (typeof msg.effective_threshold === "number") {
            state.effectiveThreshold = msg.effective_threshold;
          }
          pushRms(lv);
          if (callStage) callStage.setRmsLevel(lv);
          updateNoiseMeterUI(lv);
          break;
        }

        case "toast":
          if (msg.message) showToast(msg.message);
          break;

        case "toggle_call_mode":
          setCallView(!state.callViewActive);
          break;

        case "gui_progress":
          if (el.guiProgressPill && el.guiProgressLabel) {
            el.guiProgressPill.classList.toggle("hidden", !msg.active);
            if (msg.label) el.guiProgressLabel.textContent = msg.label;
          }
          if (callStage) {
            callStage.setExpression(msg.active ? "focused" : "happy", msg.active ? 30 : 2.2);
          }
          break;

        case "transcript_preview":
          state.lastVoiceMetric = {
            stt_ms: msg.stt_ms || 0,
            post_process_ms: msg.post_process_ms || 0,
            route_tier: msg.route_tier || "chat",
            replay_id: msg.replay_id || "",
          };
          break;

        case "turn_metric":
          if (msg.metric) {
            state.turnMetrics.push(msg.metric);
            if (state.turnMetrics.length > 30) state.turnMetrics.shift();
            renderTelemetryPill();
          }
          break;

        case "confirm_required":
          state.pendingConfirm = {
            confirmId: msg.confirm_id,
            sessionId: msg.session_id,
            originalText: msg.original_text || "",
            reason: msg.reason || "confirm",
            confidence: msg.confidence || 0,
          };
          if (callStage) callStage.setExpression("alert", 8);
          updateCallConfirmUI();
          renderMessages();
          break;

        case "confirm_resolved":
          if (state.pendingConfirm && state.pendingConfirm.confirmId === msg.confirm_id) {
            state.pendingConfirm = null;
            updateCallConfirmUI();
            renderMessages();
          }
          break;

        case "tts_level":
          if (callStage) callStage.setTtsLevel(Number(msg.level) || 0);
          break;

        case "call_state":
          if (typeof msg.hands_free === "boolean") state.handsFree = msg.hands_free;
          if (typeof msg.barge_in === "boolean") state.bargeIn = msg.barge_in;
          if (msg.avatar_style) state.avatarStyle = msg.avatar_style;
          applyControlsUI();
          break;

        case "avatar_updated":
          refreshAvatarStatus();
          break;

        case "countdown":
          if (msg.remaining > 0 && msg.total > 0) {
            state.countdownActive = true;
            const pct = Math.max(0, Math.min(100, (msg.remaining / msg.total) * 100));
            const preview = msg.preview.length > 64 ? msg.preview.slice(0, 61) + "..." : msg.preview;
            el.countdownText.textContent = `[Esc cancel ${msg.remaining.toFixed(1)}s] ${preview}`;
            el.countdownFill.style.width = `${pct}%`;
            el.countdownBanner.classList.remove("hidden");
            if (el.callCountdownBanner && el.callCountdownText) {
              el.callCountdownText.textContent = `[Esc cancel ${msg.remaining.toFixed(1)}s] ${preview}`;
              el.callCountdownBanner.classList.remove("hidden");
            }
          } else {
            state.countdownActive = false;
            el.countdownBanner.classList.add("hidden");
            if (el.callCountdownBanner) el.callCountdownBanner.classList.add("hidden");
          }
          break;

        case "tts_speaking":
          state.ttsSpeaking = Boolean(msg.speaking);
          state.speakingMessageId = msg.message_id ?? null;
          renderMessages();
          break;

        case "mode":
          state.dispatchMode = msg.mode;
          applyControlsUI();
          break;

        case "voice_guard":
          state.voiceGuard = Boolean(msg.enabled);
          applyControlsUI();
          break;

        case "auto_read_tts":
          state.autoReadTts = Boolean(msg.enabled);
          applyControlsUI();
          break;

        case "mcp_state":
          state.mcpEnabled = Boolean(msg.enabled);
          if (state.mcpEnabled && state.pendingMcpRetry) {
            state.pendingMcpRetry = null;
            renderMessages();
          }
          applyControlsUI();
          break;

        case "mcp_required":
          state.mcpEnabled = false;
          applyControlsUI();
          if (msg.session_id === state.activeSessionId) {
            state.pendingMcpRetry = {
              sessionId: msg.session_id,
              originalText: msg.original_text || "",
              handoffPrompt: msg.handoff_prompt || "",
            };
            renderMessages();
            showToast("windows-mcp is OFF — click Enable MCP & Retry");
          }
          break;

        case "emergency_stop":
          state.streaming = false;
          state.handsFree = false;
          state.countdownActive = false;
          el.countdownBanner.classList.add("hidden");
          if (el.callCountdownBanner) el.callCountdownBanner.classList.add("hidden");
          if (callStage) {
            callStage.setRmsLevel(0);
            callStage.setTtsLevel(0);
            callStage.setExpression("alert", 4);
          }
          applyControlsUI();
          updateSendButtonUI();
          showToast(`Emergency Stop (${msg.source}) — ${msg.elapsed_ms}ms`);
          break;

        case "generation_cancelled":
          state.streaming = false;
          updateSendButtonUI();
          break;

        case "server_shutdown":
          state.shuttingDown = true;
          state.streaming = false;
          updateSendButtonUI();
          applyStatus("STOPPED", "Server shut down — VRAM freed");
          break;

        case "chat_message":
          if (msg.session_id === state.activeSessionId && msg.message) {
            if (!state.messages.some((m) => m.id === msg.message.id)) {
              const incoming = Object.assign({}, msg.message);
              if (incoming.role === "user" && state.lastVoiceMetric) {
                const m = state.lastVoiceMetric;
                const pieces = [];
                if (m.stt_ms > 0) pieces.push(`STT ${Math.round(m.stt_ms)}ms`);
                if (m.post_process_ms > 0) pieces.push(`Clean ${Math.round(m.post_process_ms)}ms`);
                if (m.route_tier) pieces.push(m.route_tier);
                if (pieces.length) incoming._telemetryLabel = pieces.join(" · ");
                if (!incoming.replay_id && m.replay_id) incoming._replayId = m.replay_id;
                state.lastVoiceMetric = null;
              }
              if (incoming.source === "desktop_commander" && callStage) {
                callStage.setExpression("happy", 2.2);
              }
              state.messages.push(incoming);
              renderMessages();
            }
          }
          break;

        case "chat_stream_start":
          if (msg.session_id === state.activeSessionId) {
            state.streaming = true;
            state.streamBuffer = "";
            state.streamSource = msg.model || "";
            updateSendButtonUI();
            renderMessages();
          }
          break;

        case "chat_stream_delta":
          if (msg.session_id === state.activeSessionId) {
            state.streaming = true;
            state.streamBuffer += msg.delta || "";
            updateSendButtonUI();
            updateStreamingCard();
          }
          break;

        case "chat_stream_done":
          if (msg.session_id === state.activeSessionId) {
            state.streaming = false;
            state.streamBuffer = "";
            if (msg.message && !state.messages.some((m) => m.id === msg.message.id)) {
              state.messages.push(msg.message);
            }
            if (callStage && !msg.cancelled && !msg.error) {
              callStage.setExpression("happy", 2.4);
            }
            updateSendButtonUI();
            renderMessages();
          }
          break;

        case "session_updated":
        case "session_deleted":
          loadSessions(el.sessionSearch.value).catch(() => {});
          break;

        case "memories_updated":
          if (el.memoryPane && !el.memoryPane.classList.contains("hidden")) {
            loadMemories().catch(() => {});
          }
          break;

        case "log_line":
          state.logs.push(msg.line);
          if (state.logs.length > 600) state.logs.shift();
          if (!el.logsPane.classList.contains("hidden")) renderLogs();
          break;
      }
    };

    ws.onclose = () => {
      if (state.shuttingDown) return;
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(connectWS, 1500);
    };
  }

  // ---- Event Wiring ----

  el.newChatBtn.addEventListener("click", createSession);
  el.toggleSidebarBtn.addEventListener("click", () => el.appShell.classList.toggle("sidebar-collapsed"));

  let searchTimer = null;
  el.sessionSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadSessions(el.sessionSearch.value), 180);
  });

  if (el.workspaceProfileSelect) {
    el.workspaceProfileSelect.addEventListener("change", () =>
      switchWorkspaceProfile(el.workspaceProfileSelect.value)
    );
  }
  el.engineLmBtn.addEventListener("click", () => {
    state.engine = "lm_studio";
    applyControlsUI();
    wsSend({ action: "set_engine", engine: "lm_studio", session_id: state.activeSessionId });
  });

  el.engineAgyBtn.addEventListener("click", () => {
    state.engine = "antigravity";
    applyControlsUI();
    wsSend({ action: "set_engine", engine: "antigravity", session_id: state.activeSessionId });
  });

  el.modelSelect.addEventListener("change", () => {
    state.activeModel = el.modelSelect.value;
    wsSend({ action: "set_model", model: state.activeModel });
  });

  el.refreshModelsBtn.addEventListener("click", async () => {
    await refreshModels();
    showToast(`Loaded ${state.models.length} model(s)`);
  });

  if (el.copyBridgeRulesBtn) {
    el.copyBridgeRulesBtn.addEventListener("click", copyBridgeRules);
  }
  if (el.quitServerBtn) {
    el.quitServerBtn.addEventListener("click", quitServer);
  }
  if (el.drawerQuitBtn) {
    el.drawerQuitBtn.addEventListener("click", quitServer);
  }
  if (el.refreshAudioDevicesBtn) {
    el.refreshAudioDevicesBtn.addEventListener("click", async () => {
      await loadAudioDevices();
      showToast(`Found ${state.audioDevices.length} microphone(s)`);
    });
  }

  el.dispatchModeBtn.addEventListener("click", () => wsSend({ action: "toggle_mode" }));
  el.voiceGuardBtn.addEventListener("click", () => wsSend({ action: "toggle_voice_guard" }));
  el.autoReadBtn.addEventListener("click", () => wsSend({ action: "toggle_auto_read" }));
  if (el.callModeToggleBtn) {
    el.callModeToggleBtn.addEventListener("click", () => setCallView(!state.callViewActive));
  }
  if (el.dockChatBtn) {
    el.dockChatBtn.addEventListener("click", () => setCallView(false));
  }
  if (el.dockTtsBtn) {
    el.dockTtsBtn.addEventListener("click", () => wsSend({ action: "toggle_auto_read" }));
  }
  if (el.dockEstopBtn) {
    el.dockEstopBtn.addEventListener("click", () => wsSend({ action: "emergency_stop" }));
  }
  if (el.dockHandsFreeBtn) {
    el.dockHandsFreeBtn.addEventListener("click", () => toggleHandsFree());
  }
  if (el.callHandsFreePill) {
    el.callHandsFreePill.addEventListener("click", () => toggleHandsFree());
  }
  if (el.callBargeInPill) {
    el.callBargeInPill.addEventListener("click", () => toggleBargeIn());
  }
  if (el.callCancelCountdownBtn) {
    el.callCancelCountdownBtn.addEventListener("click", () => wsSend({ action: "cancel_countdown" }));
  }
  if (el.callConfirmRunBtn) {
    el.callConfirmRunBtn.addEventListener("click", () => resolvePendingConfirm("run"));
  }
  if (el.callConfirmChatBtn) {
    el.callConfirmChatBtn.addEventListener("click", () => resolvePendingConfirm("chat"));
  }
  if (el.callConfirmCancelBtn) {
    el.callConfirmCancelBtn.addEventListener("click", () => resolvePendingConfirm("cancel"));
  }
  if (el.guiProgressStopBtn) {
    el.guiProgressStopBtn.addEventListener("click", () => cancelGeneration().catch(() => {}));
  }
  for (const btn of document.querySelectorAll("[data-avatar-style]")) {
    btn.addEventListener("click", () => selectAvatarStyle(btn.getAttribute("data-avatar-style")));
  }
  if (el.openPngModalBtn) el.openPngModalBtn.addEventListener("click", openPngModal);
  if (el.emptyUploadPngBtn) el.emptyUploadPngBtn.addEventListener("click", openPngModal);
  if (el.closePngModalBtn) el.closePngModalBtn.addEventListener("click", closePngModal);
  if (el.pngModalBackdrop) el.pngModalBackdrop.addEventListener("click", closePngModal);
  for (const input of document.querySelectorAll(".avatar-file-input")) {
    input.addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      uploadAvatarFile(input.getAttribute("data-state"), file);
      e.target.value = "";
    });
  }
  for (const btn of document.querySelectorAll(".avatar-clear-btn")) {
    btn.addEventListener("click", () => clearAvatarSlot(btn.getAttribute("data-state")));
  }
  if (el.mcpToggleBtn) {
    el.mcpToggleBtn.addEventListener("click", toggleMcpServer);
  }
  el.estopBtn.addEventListener("click", () => wsSend({ action: "emergency_stop" }));
  el.stopTtsBtn.addEventListener("click", () => wsSend({ action: "stop_tts" }));
  el.cancelCountdownBtn.addEventListener("click", () => wsSend({ action: "cancel_countdown" }));

  // Mic supports both click-to-toggle and hold-to-speak (>280ms press)
  function wireMicButton(btn) {
    if (!btn) return;
    let pressAt = 0;
    let startedOnDown = false;
    btn.addEventListener("pointerdown", () => {
      pressAt = Date.now();
      if (!state.recording) {
        startedOnDown = true;
        wsSend({ action: "start_recording" });
      } else {
        startedOnDown = false;
      }
    });
    btn.addEventListener("pointerup", () => {
      const heldMs = Date.now() - pressAt;
      if (startedOnDown) {
        if (heldMs >= 280) {
          wsSend({ action: "stop_recording" });
        }
      } else if (state.recording) {
        wsSend({ action: "stop_recording" });
      }
      startedOnDown = false;
    });
  }
  wireMicButton(el.micBtn);
  wireMicButton(el.dockMicBtn);

  el.sendBtn.addEventListener("click", () => {
    if (state.streaming) {
      cancelGeneration().catch((err) => showToast(err.message));
    } else {
      sendMessage().catch((err) => showToast(err.message));
    }
  });

  el.composerInput.addEventListener("input", autoResizeComposer);
  el.composerInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!state.streaming) {
        sendMessage().catch((err) => showToast(err.message));
      }
    }
  });

  // Delegated Copy button for rendered code blocks + Click-to-zoom screenshots
  el.chatStream.addEventListener("click", async (e) => {
    const img = e.target.closest(".chat-screenshot");
    if (img && el.imageLightbox && el.lightboxImg) {
      el.lightboxImg.src = img.src;
      el.imageLightbox.classList.remove("hidden");
      return;
    }
    const btn = e.target.closest(".copy-code-btn");
    if (!btn) return;
    try {
      await navigator.clipboard.writeText(btn.getAttribute("data-code") || "");
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = "Copy"), 1200);
    } catch (_) {}
  });

  if (el.imageLightbox) {
    el.imageLightbox.addEventListener("click", () => el.imageLightbox.classList.add("hidden"));
  }
  if (el.captureScreenBtn) {
    el.captureScreenBtn.addEventListener("click", () => captureScreenForComposer("active_window"));
  }
  el.composerInput.addEventListener("paste", (e) => {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        e.preventDefault();
        uploadImageBlobForComposer(item.getAsFile());
        break;
      }
    }
  });
  if (el.composerCard) {
    el.composerCard.addEventListener("dragover", (e) => {
      e.preventDefault();
      el.composerCard.classList.add("drag-over");
    });
    el.composerCard.addEventListener("dragleave", () => el.composerCard.classList.remove("drag-over"));
    el.composerCard.addEventListener("drop", (e) => {
      e.preventDefault();
      el.composerCard.classList.remove("drag-over");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files[0] && files[0].type.startsWith("image/")) {
        uploadImageBlobForComposer(files[0]);
      }
    });
  }

  // Drawer controls
  el.openDrawerBtn.addEventListener("click", () => openDrawer("settings"));
  el.closeDrawerBtn.addEventListener("click", closeDrawer);
  el.drawerBackdrop.addEventListener("click", closeDrawer);
  el.tabSettingsBtn.addEventListener("click", () => switchDrawerTab("settings"));
  if (el.tabMemoryBtn) el.tabMemoryBtn.addEventListener("click", () => switchDrawerTab("memory"));
  el.tabLogsBtn.addEventListener("click", () => switchDrawerTab("logs"));
  if (el.addMemoryBtn) el.addMemoryBtn.addEventListener("click", () => addMemoryFromUI().catch((err) => showToast(err.message)));
  if (el.memoryContentInput) {
    el.memoryContentInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addMemoryFromUI().catch((err) => showToast(err.message));
      }
    });
  }
  el.settingsForm.addEventListener("submit", saveSettings);
  el.logLevelFilter.addEventListener("change", renderLogs);
  el.logSearchInput.addEventListener("input", renderLogs);
  el.clearLogsBtn.addEventListener("click", () => {
    state.logs = [];
    renderLogs();
  });

  // ---- Audio Replay & Ctrl+K Command Palette ----

  function replayUserMic(replayId) {
    if (!replayId) return;
    try {
      if (state.activeReplayAudio) {
        state.activeReplayAudio.pause();
        state.activeReplayAudio = null;
      }
      const audio = new Audio(
        `/api/audio/replay/${encodeURIComponent(replayId)}?token=${encodeURIComponent(TOKEN)}`
      );
      state.activeReplayAudio = audio;
      audio.play().catch((err) => showToast(`Replay failed: ${err.message}`));
    } catch (err) {
      showToast(`Replay error: ${err.message}`);
    }
  }

  function fuzzyScore(query, target) {
    const q = String(query || "").trim().toLowerCase();
    const t = String(target || "").toLowerCase();
    if (!q) return 1;
    if (t.includes(q)) return 100 - t.indexOf(q);
    let qi = 0;
    let score = 0;
    for (let ti = 0; ti < t.length && qi < q.length; ti++) {
      if (t[ti] === q[qi]) {
        qi++;
        score += 2;
      }
    }
    return qi === q.length ? score : 0;
  }

  function buildPaletteItems() {
    const items = [
      { group: "Action", label: state.callViewActive ? "Switch to Chat View (Ctrl+Shift+C)" : "Switch to Call Mode (Ctrl+Shift+C)", run: () => setCallView(!state.callViewActive) },
      { group: "Action", label: "Capture Active Window Screenshot", run: () => captureScreenForComposer("active_window") },
      { group: "Action", label: "Capture Primary Monitor Screenshot", run: () => captureScreenForComposer("primary_monitor") },
      { group: "Action", label: state.handsFree ? "Disable Hands-Free Call" : "Enable Hands-Free Call", run: () => toggleHandsFree() },
      { group: "Action", label: state.mcpEnabled ? "Disable windows-mcp" : "Enable windows-mcp", run: () => toggleMcpServer() },
      { group: "Action", label: "Copy Antigravity Bridge Rules", run: () => copyBridgeRules() },
      { group: "Action", label: "Export Current Session (.md)", run: () => state.activeSessionId && exportSession(state.activeSessionId) },
      { group: "Action", label: "New Chat Session", run: () => createSession() },
      { group: "Action", label: "Open Settings Drawer", run: () => openDrawer("settings") },
      { group: "Action", label: "Open Companion Memory", run: () => openDrawer("memory") },
      { group: "Action", label: "Open Live Logs", run: () => openDrawer("logs") },
      { group: "Action", label: "Emergency Stop (F12)", run: () => wsSend({ action: "emergency_stop" }) },
      { group: "Action", label: "Quit Server & Free VRAM", run: () => quitServer() },
    ];
    for (const [name, folder] of Object.entries(state.workspaceProfiles || {})) {
      items.push({
        group: "Workspace",
        label: `${name} (${folder})`,
        run: () => switchWorkspaceProfile(name),
      });
    }
    for (const sess of state.sessions || []) {
      items.push({
        group: "Session",
        label: sess.title || sess.id,
        run: () => selectSession(sess.id),
      });
    }
    for (const macro of state.prompts || []) {
      items.push({
        group: "Macro",
        label: macro.label || macro.trigger,
        run: () => runMacro(macro.trigger),
      });
    }
    for (const app of state.desktopApps || []) {
      items.push({
        group: "App",
        label: `Open ${app.name}`,
        run: () => {
          if (!state.activeSessionId) return;
          apiFetch(`/api/sessions/${encodeURIComponent(state.activeSessionId)}/messages`, {
            method: "POST",
            body: JSON.stringify({ content: `/open ${app.name}`, engine: state.engine, source: "palette" }),
          }).catch((err) => showToast(err.message));
        },
      });
    }
    return items;
  }

  function renderPaletteList() {
    if (!el.paletteList || !el.paletteInput) return;
    const q = el.paletteInput.value;
    const all = buildPaletteItems();
    const ranked = all
      .map((item) => ({ item, score: fuzzyScore(q, `${item.group} ${item.label}`) }))
      .filter((x) => x.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 30)
      .map((x) => x.item);

    state.paletteItems = ranked;
    if (state.paletteSelectedIdx >= ranked.length) state.paletteSelectedIdx = 0;

    el.paletteList.innerHTML = "";
    if (!ranked.length) {
      el.paletteList.innerHTML = '<div class="palette-empty">No matching commands</div>';
      return;
    }
    ranked.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "palette-item" + (idx === state.paletteSelectedIdx ? " selected" : "");
      btn.setAttribute("role", "option");
      btn.innerHTML = `<span>${escapeHtml(item.label)}</span><span class="palette-item-group">${escapeHtml(item.group)}</span>`;
      btn.addEventListener("click", () => executePaletteItem(idx));
      el.paletteList.appendChild(btn);
    });
  }

  async function openCommandPalette() {
    if (!el.commandPaletteModal || !el.paletteBackdrop) return;
    state.paletteOpen = true;
    state.paletteSelectedIdx = 0;
    el.paletteBackdrop.classList.remove("hidden");
    el.commandPaletteModal.classList.remove("hidden");
    if (el.paletteInput) {
      el.paletteInput.value = "";
      el.paletteInput.focus();
    }
    if (!state.desktopApps.length) {
      try {
        const data = await apiFetch("/api/desktop/apps");
        state.desktopApps = data.apps || [];
      } catch (_) {}
    }
    renderPaletteList();
  }

  function closeCommandPalette() {
    state.paletteOpen = false;
    if (el.paletteBackdrop) el.paletteBackdrop.classList.add("hidden");
    if (el.commandPaletteModal) el.commandPaletteModal.classList.add("hidden");
  }

  function executePaletteItem(idx) {
    const picked = state.paletteItems[idx];
    closeCommandPalette();
    if (picked && typeof picked.run === "function") {
      picked.run();
    }
  }

  if (el.paletteBackdrop) el.paletteBackdrop.addEventListener("click", closeCommandPalette);
  if (el.paletteInput) {
    el.paletteInput.addEventListener("input", () => {
      state.paletteSelectedIdx = 0;
      renderPaletteList();
    });
    el.paletteInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (state.paletteItems.length) {
          state.paletteSelectedIdx = (state.paletteSelectedIdx + 1) % state.paletteItems.length;
          renderPaletteList();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (state.paletteItems.length) {
          state.paletteSelectedIdx =
            (state.paletteSelectedIdx - 1 + state.paletteItems.length) % state.paletteItems.length;
          renderPaletteList();
        }
      } else if (e.key === "Enter") {
        e.preventDefault();
        executePaletteItem(state.paletteSelectedIdx);
      }
    });
  }

  if (el.callView && callStage) {
    el.callView.addEventListener("pointermove", (e) => {
      if (!state.callViewActive) return;
      const rect = el.callView.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = ((e.clientY - rect.top) / rect.height) * 2 - 1;
      callStage.setPointerTarget(nx, ny);
    });
    el.callView.addEventListener("pointerleave", () => {
      callStage.setPointerTarget(0, 0);
    });
  }

  // Global keyboard shortcuts inside app window
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (state.paletteOpen) closeCommandPalette();
      else openCommandPalette();
      return;
    }
    if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      setCallView(!state.callViewActive);
      return;
    }
    if (e.key === "Escape") {
      if (state.paletteOpen) {
        closeCommandPalette();
      } else if (el.imageLightbox && !el.imageLightbox.classList.contains("hidden")) {
        el.imageLightbox.classList.add("hidden");
      } else if (state.pendingConfirm) {
        resolvePendingConfirm("cancel");
      } else if (state.countdownActive) {
        wsSend({ action: "cancel_countdown" });
      } else if (el.pngtuberModal && !el.pngtuberModal.classList.contains("hidden")) {
        closePngModal();
      } else if (!el.sideDrawer.classList.contains("hidden")) {
        closeDrawer();
      }
    }
  });

  // ---- Bootstrap ----

  async function init() {
    drawWaveform();
    if (!TOKEN) {
      applyStatus("BLOCKED", "Missing session token (?token=...) in URL");
      return;
    }
    try {
      const [st, promptData] = await Promise.all([
        apiFetch("/api/state"),
        apiFetch("/api/prompts"),
      ]);
      applyStatus(st.status || "IDLE", st.detail || "");
      applyWhisperState(st);
      state.engine = st.engine || "antigravity";
      state.antigravityMode = st.antigravity_mode || "cli";
      state.antigravityCliAvailable = Boolean(st.antigravity_cli_available);
      state.antigravityCliName = st.antigravity_cli_name || "";
      state.dispatchMode = st.mode || "SAFE_PASTE";
      state.voiceGuard = Boolean(st.voice_guard);
      state.autoReadTts = Boolean(st.auto_read_tts);
      state.handsFree = Boolean(st.hands_free);
      state.bargeIn = Boolean(st.barge_in);
      state.avatarStyle = st.avatar_style || "mascot";
      state.workspaceProfiles = st.workspace_profiles || {};
      state.activeWorkspaceProfile = st.active_workspace_profile || "";
      renderWorkspaceProfiles();
      applyControlsUI();
      state.prompts = promptData.items || [];
      renderMacros();
      await loadSessions();
      if (st.active_session_id) {
        await selectSession(st.active_session_id);
      } else if (state.sessions.length) {
        await selectSession(state.sessions[0].id);
      }
      refreshModels();
      refreshMcpStatus();
      refreshAvatarStatus();
      connectWS();
    } catch (err) {
      applyStatus("BLOCKED", `Init error: ${err.message}`);
    }
  }

  init();
})();
