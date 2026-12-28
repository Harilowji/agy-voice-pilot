/* agy-voice-pilot v1.0.0 — Offline Desktop Voice Chatbot Client */

(() => {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  const TOKEN = params.get("token") || "";

  const state = {
    version: "1.0.1",
    sessions: [],
    activeSessionId: null,
    messages: [],
    prompts: [],
    models: [],
    activeModel: "",
    lmStudioOnline: null,
    lmStudioError: null,
    lmStudioLatencyMs: 0,
    engine: "antigravity",
    antigravityMode: "cli",
    antigravityCliAvailable: false,
    antigravityCliName: "",
    runnerDryRun: false,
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
    memorySearch: "",
    memoryCategory: "",
    editingMemoryId: null,
    pendingDeleteMemoryId: null,
    pendingDeleteTimer: null,
    pendingAttachments: [],
    lastVoiceMetric: null,
    turnMetrics: [],
    noiseFloorRms: 0,
    effectiveThreshold: 0.025,
    callViewActive: false,
    callFps: 0,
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
    palettePendingConfirm: null,
    activeBannerKind: null,
    activeBannerAction: null,
    activeBannerAltAction: null,
    activeReplayAudio: null,
    activeMediaStream: null,
    activeAudioContext: null,
    dialogState: null,
    ws: null,
    wsConnected: false,
    wsReconnectAttempt: 0,
    wsHeartbeatTimer: null,
    reconnectTimer: null,
    countdownActive: false,
    shuttingDown: false,
  };

  // DOM refs
  const $ = (id) => document.getElementById(id);
  const el = {
    appShell: $("appShell"),
    sidebarBackdrop: $("sidebarBackdrop"),
    versionTag: $("versionTag"),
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
    lmStatusChip: $("lmStatusChip"),
    lmStatusText: $("lmStatusText"),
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
    resetConfigBtn: $("resetConfigBtn"),
    refreshAudioDevicesBtn: $("refreshAudioDevicesBtn"),
    closeDrawerBtn: $("closeDrawerBtn"),
    estopBtn: $("estopBtn"),
    detailText: $("detailText"),
    guiProgressPill: $("guiProgressPill"),
    guiProgressLabel: $("guiProgressLabel"),
    guiProgressStopBtn: $("guiProgressStopBtn"),
    hotkeyHints: $("hotkeyHints"),
    statusBanner: $("statusBanner"),
    statusBannerTitle: $("statusBannerTitle"),
    statusBannerText: $("statusBannerText"),
    statusBannerActionBtn: $("statusBannerActionBtn"),
    statusBannerAltBtn: $("statusBannerAltBtn"),
    statusBannerCloseBtn: $("statusBannerCloseBtn"),
    telemetryText: $("telemetryText"),
    callHudPill: $("callHudPill"),
    callHudText: $("callHudText"),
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
    paletteConfirmBar: $("paletteConfirmBar"),
    paletteConfirmText: $("paletteConfirmText"),
    paletteConfirmYesBtn: $("paletteConfirmYesBtn"),
    paletteConfirmNoBtn: $("paletteConfirmNoBtn"),
    paletteList: $("paletteList"),
    appDialogBackdrop: $("appDialogBackdrop"),
    appDialogModal: $("appDialogModal"),
    appDialogTitle: $("appDialogTitle"),
    appDialogMessage: $("appDialogMessage"),
    appDialogInputWrap: $("appDialogInputWrap"),
    appDialogInput: $("appDialogInput"),
    appDialogStepNote: $("appDialogStepNote"),
    appDialogCancelBtn: $("appDialogCancelBtn"),
    appDialogConfirmBtn: $("appDialogConfirmBtn"),
    appDialogCloseBtn: $("appDialogCloseBtn"),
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
    memorySearchInput: $("memorySearchInput"),
    memoryFilterCategory: $("memoryFilterCategory"),
    memoryCountLabel: $("memoryCountLabel"),
    exportMemoriesBtn: $("exportMemoriesBtn"),
    clearMemoriesBtn: $("clearMemoriesBtn"),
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
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2800);
  }

  function createSvgIcon(size, elements, opts = {}) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", opts.fill || "none");
    svg.setAttribute("stroke", opts.stroke || "currentColor");
    svg.setAttribute("stroke-width", String(opts.strokeWidth || 2));
    svg.setAttribute("aria-hidden", "true");
    for (const [tag, attrs] of elements) {
      const node = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs)) {
        node.setAttribute(k, String(v));
      }
      svg.appendChild(node);
    }
    return svg;
  }

  function showStatusBanner({ kind, level = "warning", title, message, actionLabel, onAction, altLabel, onAlt }) {
    if (!el.statusBanner) return;
    state.activeBannerKind = kind || "notice";
    state.activeBannerAction = typeof onAction === "function" ? onAction : null;
    state.activeBannerAltAction = typeof onAlt === "function" ? onAlt : null;
    el.statusBanner.setAttribute("data-level", level);
    if (el.statusBannerTitle) el.statusBannerTitle.textContent = title || "Notice";
    if (el.statusBannerText) el.statusBannerText.textContent = message || "";
    if (el.statusBannerActionBtn) {
      el.statusBannerActionBtn.textContent = actionLabel || "";
      el.statusBannerActionBtn.classList.toggle("hidden", !actionLabel || !state.activeBannerAction);
    }
    if (el.statusBannerAltBtn) {
      el.statusBannerAltBtn.textContent = altLabel || "";
      el.statusBannerAltBtn.classList.toggle("hidden", !altLabel || !state.activeBannerAltAction);
    }
    el.statusBanner.classList.remove("hidden");
  }

  function hideStatusBanner(kind = null) {
    if (!el.statusBanner) return;
    if (kind && state.activeBannerKind !== kind) return;
    state.activeBannerKind = null;
    state.activeBannerAction = null;
    state.activeBannerAltAction = null;
    el.statusBanner.classList.add("hidden");
  }

  function updateCallHud() {
    if (!el.callHudPill || !el.callHudText) return;
    const styleLabel =
      state.avatarStyle === "orb"
        ? "Shadow Orb"
        : state.avatarStyle === "pngtuber"
        ? "PNGTuber"
        : "Mascot v2";
    const fpsPart =
      state.avatarStyle === "pngtuber" && state.callFps === 0
        ? "Standby"
        : `${Math.max(0, Math.round(state.callFps || 0))} FPS`;
    const wsPart = state.wsConnected ? "WS OK" : "WS Reconnecting";
    const latest = state.turnMetrics.length ? state.turnMetrics[state.turnMetrics.length - 1] : null;
    const rawMs = latest && typeof latest.total_turn_ms === "number" ? latest.total_turn_ms : 0;
    const latPart = rawMs >= 1 ? ` · ${Math.round(rawMs)}ms` : rawMs > 0 ? " · <1ms" : "";
    el.callHudPill.setAttribute("data-ws", state.wsConnected ? "online" : "offline");
    el.callHudText.textContent = `${styleLabel} · ${fpsPart} · ${wsPart}${latPart}`;
  }

  function openAppDialog(opts) {
    return new Promise((resolve) => {
      if (!el.appDialogModal || !el.appDialogBackdrop) {
        resolve(opts.mode === "prompt" ? null : false);
        return;
      }
      if (state.dialogState && typeof state.dialogState.resolve === "function") {
        state.dialogState.resolve(state.dialogState.mode === "prompt" ? null : false);
      }
      const mode = opts.mode || "confirm";
      const twoStep = Boolean(opts.twoStep);
      const danger = Boolean(opts.danger);
      state.dialogState = {
        mode,
        twoStep,
        step: 1,
        danger,
        confirmLabel: opts.confirmLabel || (twoStep ? "Continue (1/2)" : "Confirm"),
        stepTwoLabel: opts.stepTwoLabel || "Confirm Permanently (2/2)",
        resolve,
      };
      if (el.appDialogTitle) el.appDialogTitle.textContent = opts.title || "Confirm Action";
      if (el.appDialogMessage) el.appDialogMessage.textContent = opts.message || "";
      if (el.appDialogInputWrap && el.appDialogInput) {
        const isPrompt = mode === "prompt";
        el.appDialogInputWrap.classList.toggle("hidden", !isPrompt);
        el.appDialogInput.value = isPrompt ? String(opts.defaultValue || "") : "";
        el.appDialogInput.placeholder = opts.placeholder || "";
      }
      if (el.appDialogStepNote) {
        el.appDialogStepNote.classList.add("hidden");
        el.appDialogStepNote.textContent =
          opts.stepTwoNote || "Step 2 of 2: Click again or press Enter to confirm permanently.";
      }
      if (el.appDialogConfirmBtn) {
        el.appDialogConfirmBtn.textContent = state.dialogState.confirmLabel;
        el.appDialogConfirmBtn.className = danger
          ? "btn btn-danger btn-sm"
          : "btn btn-primary btn-sm";
      }
      el.appDialogBackdrop.classList.remove("hidden");
      el.appDialogModal.classList.remove("hidden");
      if (mode === "prompt" && el.appDialogInput) {
        el.appDialogInput.focus();
        el.appDialogInput.select();
      } else if (el.appDialogConfirmBtn) {
        el.appDialogConfirmBtn.focus();
      }
    });
  }

  function closeAppDialog(result) {
    const current = state.dialogState;
    state.dialogState = null;
    if (el.appDialogBackdrop) el.appDialogBackdrop.classList.add("hidden");
    if (el.appDialogModal) el.appDialogModal.classList.add("hidden");
    if (current && typeof current.resolve === "function") {
      current.resolve(result);
    }
  }

  function submitAppDialog() {
    const current = state.dialogState;
    if (!current) return;
    if (current.mode === "prompt") {
      const val = el.appDialogInput ? el.appDialogInput.value.trim() : "";
      closeAppDialog(val || null);
      return;
    }
    if (current.twoStep && current.step === 1) {
      current.step = 2;
      if (el.appDialogStepNote) el.appDialogStepNote.classList.remove("hidden");
      if (el.appDialogConfirmBtn) {
        el.appDialogConfirmBtn.textContent = current.stepTwoLabel;
        el.appDialogConfirmBtn.className = "btn btn-danger btn-sm";
      }
      return;
    }
    closeAppDialog(true);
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
          onMetrics: (m) => {
            state.callFps = m.fps || 0;
            updateCallHud();
          },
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

  // ---- Zero-innerHTML DOM-Safe Offline Markdown Renderer + Single-Pass Highlighter ----

  const VISION_IMG_PATH_RE = /^\/api\/vision\/[A-Za-z0-9_-]{6,64}$/;
  const CODE_TOKEN_RE =
    /(#[^\n]*|\/\/[^\n]*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(def|class|return|import|from|async|await|if|elif|else|for|while|try|except|finally|with|as|True|False|None|const|let|var|function|export|param)\b|\b(\d+(?:\.\d+)?)\b/g;
  const INLINE_TOKEN_RE =
    /(!\[([^\]]*)\]\((\/api\/vision\/[A-Za-z0-9_-]{6,64})\))|(`([^`]+)`)|(\*\*([^*]+)\*\*)|(\*([^*]+)\*)|(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/g;

  function isSafeHttpUrl(rawUrl) {
    try {
      const parsed = new URL(rawUrl);
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch (_) {
      return false;
    }
  }

  function highlightCodeToFragment(rawCode) {
    const frag = document.createDocumentFragment();
    const text = String(rawCode || "");
    CODE_TOKEN_RE.lastIndex = 0;
    let lastIdx = 0;
    let match;
    while ((match = CODE_TOKEN_RE.exec(text)) !== null) {
      if (match.index > lastIdx) {
        frag.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
      }
      const span = document.createElement("span");
      if (match[1]) span.className = "tok-com";
      else if (match[2]) span.className = "tok-str";
      else if (match[3]) span.className = "tok-kw";
      else if (match[4]) span.className = "tok-num";
      span.textContent = match[0];
      frag.appendChild(span);
      lastIdx = CODE_TOKEN_RE.lastIndex;
    }
    if (lastIdx < text.length) {
      frag.appendChild(document.createTextNode(text.slice(lastIdx)));
    }
    return frag;
  }

  function appendInlineMarkdown(parent, rawText) {
    const text = String(rawText || "");
    INLINE_TOKEN_RE.lastIndex = 0;
    let lastIdx = 0;
    let match;
    while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
      if (match.index > lastIdx) {
        parent.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
      }
      if (match[1]) {
        const alt = match[2] || "screenshot";
        const path = match[3] || "";
        if (VISION_IMG_PATH_RE.test(path)) {
          const img = document.createElement("img");
          img.className = "chat-screenshot";
          img.src = `${path}?token=${encodeURIComponent(TOKEN)}`;
          img.alt = alt;
          parent.appendChild(img);
        } else {
          parent.appendChild(document.createTextNode(match[0]));
        }
      } else if (match[4]) {
        const code = document.createElement("code");
        code.className = "inline-code";
        code.textContent = match[5];
        parent.appendChild(code);
      } else if (match[6]) {
        const strong = document.createElement("strong");
        strong.textContent = match[7];
        parent.appendChild(strong);
      } else if (match[8]) {
        const em = document.createElement("em");
        em.textContent = match[9];
        parent.appendChild(em);
      } else if (match[10]) {
        const label = match[11];
        const href = match[12];
        if (isSafeHttpUrl(href)) {
          const a = document.createElement("a");
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = label;
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(match[0]));
        }
      }
      lastIdx = INLINE_TOKEN_RE.lastIndex;
    }
    if (lastIdx < text.length) {
      parent.appendChild(document.createTextNode(text.slice(lastIdx)));
    }
  }

  function renderMarkdownToFragment(md) {
    const frag = document.createDocumentFragment();
    if (!md) return frag;

    const codeBlocks = [];
    const textWithTokens = String(md).replace(/```([\w+-]*)\r?\n?([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push({ lang: lang || "text", code: code.replace(/\n$/, "") });
      return `@@CODEBLOCK_${idx}@@`;
    });

    const lines = textWithTokens.split(/\r?\n/);
    let currentList = null;
    let currentListTag = "";

    const closeList = () => {
      if (currentList) {
        frag.appendChild(currentList);
        currentList = null;
        currentListTag = "";
      }
    };

    for (const line of lines) {
      const tokenMatch = line.trim().match(/^@@CODEBLOCK_(\d+)@@$/);
      if (tokenMatch) {
        closeList();
        const blk = codeBlocks[Number(tokenMatch[1])];
        if (blk) {
          const wrap = document.createElement("div");
          wrap.className = "code-block";

          const header = document.createElement("div");
          header.className = "code-block-header";
          const langSpan = document.createElement("span");
          langSpan.textContent = blk.lang;
          const copyBtn = document.createElement("button");
          copyBtn.className = "btn btn-ghost btn-xs copy-code-btn";
          copyBtn.type = "button";
          copyBtn.textContent = "Copy";
          copyBtn.addEventListener("click", async () => {
            try {
              await navigator.clipboard.writeText(blk.code);
              copyBtn.textContent = "Copied";
              setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
            } catch (_) {
              showToast("Copy failed");
            }
          });
          header.append(langSpan, copyBtn);

          const pre = document.createElement("pre");
          const codeEl = document.createElement("code");
          codeEl.appendChild(highlightCodeToFragment(blk.code));
          pre.appendChild(codeEl);

          wrap.append(header, pre);
          frag.appendChild(wrap);
        }
        continue;
      }

      const h3 = line.match(/^###\s+(.*)/);
      const h2 = line.match(/^##\s+(.*)/);
      const h1 = line.match(/^#\s+(.*)/);
      if (h3 || h2 || h1) {
        closeList();
        const heading = document.createElement(h3 ? "h3" : h2 ? "h2" : "h1");
        appendInlineMarkdown(heading, (h3 || h2 || h1)[1]);
        frag.appendChild(heading);
        continue;
      }

      const bq = line.match(/^>\s?(.*)/);
      if (bq) {
        closeList();
        const quote = document.createElement("blockquote");
        appendInlineMarkdown(quote, bq[1]);
        frag.appendChild(quote);
        continue;
      }

      const ul = line.match(/^\s*[-*]\s+(.*)/);
      if (ul) {
        if (currentListTag !== "ul") {
          closeList();
          currentList = document.createElement("ul");
          currentListTag = "ul";
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, ul[1]);
        currentList.appendChild(li);
        continue;
      }

      const ol = line.match(/^\s*\d+\.\s+(.*)/);
      if (ol) {
        if (currentListTag !== "ol") {
          closeList();
          currentList = document.createElement("ol");
          currentListTag = "ol";
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, ol[1]);
        currentList.appendChild(li);
        continue;
      }

      if (!line.trim()) {
        closeList();
        continue;
      }

      closeList();
      const p = document.createElement("p");
      appendInlineMarkdown(p, line);
      frag.appendChild(p);
    }

    closeList();
    return frag;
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
    if (detail) {
      el.detailText.textContent = String(detail).replace(
        "unloaded/unloaded",
        "Whisper standby"
      );
    }
    state.recording = status === "LISTENING";
    el.micBtn.classList.toggle("recording", state.recording);
    if (el.dockMicBtn) el.dockMicBtn.classList.toggle("recording", state.recording);
    if (!state.recording) {
      state.rmsHistory.fill(0);
      drawWaveform();
      if (callStage && !state.handsFree) callStage.setRmsLevel(0);
    }
  }

  function updateLmStatusUI() {
    if (!el.lmStatusChip || !el.lmStatusText) return;
    if (state.lmStudioOnline === true) {
      el.lmStatusChip.setAttribute("data-online", "true");
      const lat = state.lmStudioLatencyMs > 0 ? ` (${Math.round(state.lmStudioLatencyMs)}ms)` : "";
      el.lmStatusText.textContent = `LM: Online${lat}`;
      el.lmStatusChip.title = `LM Studio online · ${state.models.length} model(s) loaded`;
      hideStatusBanner("lm_offline");
    } else if (state.lmStudioOnline === false) {
      el.lmStatusChip.setAttribute("data-online", "false");
      el.lmStatusText.textContent = "LM: Offline";
      el.lmStatusChip.title = state.lmStudioError
        ? `LM Studio offline (${state.lmStudioError}) — Antigravity fallback ready`
        : "LM Studio offline — Antigravity fallback ready";
      if (state.engine === "lm_studio") {
        showStatusBanner({
          kind: "lm_offline",
          level: "warning",
          title: "LM Studio Offline",
          message:
            "Local endpoint unreachable — prompts auto-route to Antigravity or you can switch engines.",
          actionLabel: "Retry LM Studio",
          onAction: async () => {
            await refreshModels();
            showToast(
              state.lmStudioOnline
                ? `LM Studio online (${state.models.length} model(s))`
                : "LM Studio still offline"
            );
          },
          altLabel: "Switch to Antigravity",
          onAlt: () => {
            state.engine = "antigravity";
            applyControlsUI();
            wsSend({ action: "set_engine", engine: "antigravity", session_id: state.activeSessionId });
            hideStatusBanner("lm_offline");
            showToast("Switched engine to Antigravity");
          },
        });
      } else {
        hideStatusBanner("lm_offline");
      }
    } else {
      el.lmStatusChip.setAttribute("data-online", "unknown");
      el.lmStatusText.textContent = "LM: ...";
    }
  }

  function applyControlsUI() {
    if (el.versionTag && state.version) {
      const drySuffix = state.runnerDryRun ? " · Dry-Run" : "";
      el.versionTag.textContent = `v${state.version} · Local Desktop${drySuffix}`;
    }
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
    updateLmStatusUI();
    updateCallHud();
  }

  function updateSendButtonUI() {
    if (!el.sendBtn) return;
    el.sendBtn.replaceChildren();
    const label = document.createElement("span");
    if (state.streaming) {
      el.sendBtn.className = "btn btn-stop-gen send-btn";
      el.sendBtn.setAttribute("aria-label", "Stop generating");
      el.sendBtn.title = "Stop generating (soft cancel — keeps windows-mcp active)";
      const icon = createSvgIcon(
        14,
        [["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2 }]],
        { fill: "currentColor", stroke: "none" }
      );
      label.textContent = "Stop";
      el.sendBtn.append(icon, label);
    } else {
      el.sendBtn.className = "btn btn-primary send-btn";
      el.sendBtn.setAttribute("aria-label", "Send message");
      el.sendBtn.title = "Send message";
      const icon = createSvgIcon(
        15,
        [
          ["line", { x1: 22, y1: 2, x2: 11, y2: 13 }],
          ["polygon", { points: "22 2 15 22 11 13 2 9 22 2" }],
        ],
        { strokeWidth: 2.2 }
      );
      label.textContent = "Send";
      el.sendBtn.append(icon, label);
    }
  }

  function renderWorkspaceProfiles() {
    if (!el.workspaceProfileBar || !el.workspaceProfileSelect) return;
    const entries = Object.keys(state.workspaceProfiles || {});
    el.workspaceProfileBar.classList.toggle("hidden", entries.length === 0);
    el.workspaceProfileSelect.replaceChildren();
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
    sel.replaceChildren();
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
    el.macroPills.replaceChildren();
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
    el.sessionList.replaceChildren();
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
      renameBtn.appendChild(
        createSvgIcon(12, [
          ["path", { d: "M12 20h9" }],
          ["path", { d: "M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4L16.5 3.5z" }],
        ])
      );
      renameBtn.addEventListener("click", (e) => { e.stopPropagation(); renameSession(sess); });

      const exportBtn = document.createElement("button");
      exportBtn.type = "button";
      exportBtn.className = "icon-btn icon-btn-xs";
      exportBtn.title = "Export Markdown";
      exportBtn.setAttribute("aria-label", `Export ${sess.title} as Markdown`);
      exportBtn.appendChild(
        createSvgIcon(12, [
          ["path", { d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" }],
          ["polyline", { points: "7 10 12 15 17 10" }],
          ["line", { x1: 12, y1: 15, x2: 12, y2: 3 }],
        ])
      );
      exportBtn.addEventListener("click", (e) => { e.stopPropagation(); exportSession(sess.id); });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "icon-btn icon-btn-xs";
      delBtn.title = "Delete session";
      delBtn.setAttribute("aria-label", `Delete ${sess.title}`);
      delBtn.appendChild(
        createSvgIcon(12, [
          ["polyline", { points: "3 6 5 6 21 6" }],
          ["path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" }],
        ])
      );
      delBtn.addEventListener("click", (e) => { e.stopPropagation(); deleteSession(sess); });

      actions.append(renameBtn, exportBtn, delBtn);
      meta.appendChild(actions);

      item.append(top, meta);
      item.addEventListener("click", () => {
        selectSession(sess.id);
        if (window.innerWidth <= 880) {
          el.appShell.classList.add("sidebar-collapsed");
          syncCompactSidebarState(false);
        }
      });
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
    const roleSpan = document.createElement("span");
    roleSpan.textContent = roleLabel;
    const metaSpan = document.createElement("span");
    metaSpan.className = "msg-meta";
    metaSpan.textContent = metaParts.filter(Boolean).join(" · ");
    left.append(roleSpan, metaSpan);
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
      const summary = document.createElement("summary");
      summary.textContent = "Polished voice transcript (click to view raw)";
      const rawDiv = document.createElement("div");
      rawDiv.style.marginTop = "4px";
      rawDiv.textContent = msg.raw_transcript;
      details.append(summary, rawDiv);
      card.appendChild(details);
    }

    const body = document.createElement("div");
    body.className = "msg-body";
    body.appendChild(renderMarkdownToFragment(msg.content));
    if (isStreaming) {
      const cursor = document.createElement("span");
      cursor.className = "streaming-cursor";
      body.appendChild(cursor);
    }
    card.appendChild(body);
    if (msg._telemetryLabel) {
      const chip = document.createElement("div");
      chip.className = "msg-telemetry-chip";
      chip.textContent = msg._telemetryLabel;
      card.appendChild(chip);
    }
    return card;
  }

  function buildEmptyChatState() {
    const empty = document.createElement("div");
    empty.className = "chat-empty";
    const h2 = document.createElement("h2");
    h2.textContent = `agy-voice-pilot v${state.version}`;
    const p = document.createElement("p");
    p.textContent =
      "Speak with local faster-whisper, share your screen, stream from LM Studio, or bridge safely to Antigravity with OS-level 3-Layer Emergency Stop.";
    const grid = document.createElement("div");
    grid.className = "empty-shortcuts";
    const shortcuts = [
      ["F9", "Hold & release to speak"],
      ["F12", "Cut mic, TTS & windows-mcp"],
      ["Ctrl+K", "Command Palette"],
      ["Ctrl+Shift+C", "Live Call Mode"],
      ["Ctrl+Alt+R", "Read clipboard aloud"],
      ["Esc", "Cancel 1.2s AUTO_SEND"],
    ];
    for (const [key, desc] of shortcuts) {
      const row = document.createElement("div");
      const kbd = document.createElement("kbd");
      kbd.textContent = key;
      row.append(kbd, document.createTextNode(` ${desc}`));
      grid.appendChild(row);
    }
    empty.append(h2, p, grid);
    return empty;
  }

  function renderMessages() {
    el.chatStream.replaceChildren();
    if (!state.messages.length && !state.streaming) {
      el.chatStream.appendChild(buildEmptyChatState());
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
    const term = await openAppDialog({
      mode: "prompt",
      title: "Add Term to Glossary",
      message: "Enter the exact spelling of the technical term to add to Whisper & LLM glossary:",
      defaultValue: suggested,
      placeholder: "e.g., FastAPI, Playwright, Antigravity",
      confirmLabel: "Add Term",
    });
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

  function stopActiveAudioResources() {
    if (state.activeReplayAudio) {
      try {
        state.activeReplayAudio.pause();
        state.activeReplayAudio.removeAttribute("src");
        state.activeReplayAudio.load();
      } catch (_) {}
      state.activeReplayAudio = null;
    }
    if (state.activeMediaStream) {
      try {
        for (const track of state.activeMediaStream.getTracks()) track.stop();
      } catch (_) {}
      state.activeMediaStream = null;
    }
    if (state.activeAudioContext) {
      try {
        if (state.activeAudioContext.state !== "closed") state.activeAudioContext.close();
      } catch (_) {}
      state.activeAudioContext = null;
    }
  }

  function setCallView(active) {
    state.callViewActive = Boolean(active);
    stopActiveAudioResources();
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
      hideStatusBanner("mic_error");
      applyControlsUI();
      showToast(state.handsFree ? "Hands-Free Call ON" : "Hands-Free Call OFF");
    } catch (err) {
      state.handsFree = false;
      applyControlsUI();
      showStatusBanner({
        kind: "mic_error",
        level: "warning",
        title: "Hands-Free Microphone Unavailable",
        message: `${err.message}. Check Windows microphone permissions or pick another input in Settings.`,
        actionLabel: "Open Settings",
        onAction: () => openDrawer("settings"),
      });
      showToast(`Hands-Free unavailable: ${err.message}`);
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
      body.replaceChildren(renderMarkdownToFragment(state.streamBuffer));
      const cursor = document.createElement("span");
      cursor.className = "streaming-cursor";
      body.appendChild(cursor);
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
    const next = await openAppDialog({
      mode: "prompt",
      title: "Rename Chat Session",
      message: "Enter a new title for this conversation:",
      defaultValue: sess.title,
      placeholder: "Session title",
      confirmLabel: "Rename",
    });
    if (!next || !next.trim() || next.trim() === sess.title) return;
    await apiFetch(`/api/sessions/${encodeURIComponent(sess.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ title: next.trim() }),
    });
    await loadSessions(el.sessionSearch.value);
    showToast("Session renamed");
  }

  async function deleteSession(sessOrId) {
    const sess = typeof sessOrId === "object" ? sessOrId : { id: sessOrId, title: String(sessOrId) };
    const confirmed = await openAppDialog({
      mode: "confirm",
      twoStep: false,
      danger: true,
      title: "Delete Session",
      message: `Delete "${sess.title}" and all its messages? This cannot be undone.`,
      confirmLabel: "Delete Session",
    });
    if (!confirmed) return;
    const data = await apiFetch(`/api/sessions/${encodeURIComponent(sess.id)}`, {
      method: "DELETE",
    });
    await loadSessions(el.sessionSearch.value);
    if (data.active_session_id) {
      await selectSession(data.active_session_id);
    }
    showToast("Session deleted");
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
      if (typeof data.lm_studio_online === "boolean") state.lmStudioOnline = data.lm_studio_online;
      state.lmStudioError = data.lm_studio_error || null;
      if (typeof data.lm_studio_latency_ms === "number") {
        state.lmStudioLatencyMs = data.lm_studio_latency_ms;
      }
      renderModels();
      updateLmStatusUI();
    } catch (err) {
      state.lmStudioOnline = false;
      state.lmStudioError = err.message;
      updateLmStatusUI();
    }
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
    el.attachmentStrip.replaceChildren();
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

  async function quitServer(skipDialog = false) {
    if (!skipDialog) {
      const confirmed = await openAppDialog({
        mode: "confirm",
        twoStep: true,
        danger: true,
        title: "Quit Server & Free VRAM",
        message: "Stop the local agy-voice-pilot backend, release the Whisper model, and close this window?",
        confirmLabel: "Continue (1/2)",
        stepTwoLabel: "Quit Server Now (2/2)",
      });
      if (!confirmed) return;
    }
    state.shuttingDown = true;
    clearTimeout(state.reconnectTimer);
    clearInterval(state.wsHeartbeatTimer);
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

  async function resetSettingsToDefaults(skipDialog = false) {
    if (!skipDialog) {
      const confirmed = await openAppDialog({
        mode: "confirm",
        twoStep: true,
        danger: true,
        title: "Reset Local Settings",
        message: "Reset all editable preferences (hotkeys, macros, TTS, LLM, Call Mode) back to defaults? Local paths are preserved.",
        confirmLabel: "Review Reset (1/2)",
        stepTwoLabel: "Reset Settings Now (2/2)",
      });
      if (!confirmed) return;
    }
    try {
      await apiFetch("/api/config/reset", { method: "POST" });
      await loadSettingsIntoForm();
      const promptData = await apiFetch("/api/prompts");
      state.prompts = promptData.items || [];
      renderMacros();
      showToast("Settings reset to defaults");
    } catch (err) {
      showToast(`Reset failed: ${err.message}`);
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
    const nextH = Math.min(160, el.composerInput.scrollHeight);
    el.composerInput.style.height = nextH + "px";
    el.composerInput.style.overflowY = el.composerInput.scrollHeight > 160 ? "auto" : "hidden";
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
    const params = new URLSearchParams();
    if (state.memoryCategory) params.set("category", state.memoryCategory);
    if (state.memorySearch.trim()) params.set("q", state.memorySearch.trim());
    const qs = params.toString() ? `?${params.toString()}` : "";
    const data = await apiFetch(`/api/memories${qs}`);
    state.memories = data.memories || [];
    renderMemories();
  }

  function clearPendingDeleteMemory() {
    state.pendingDeleteMemoryId = null;
    clearTimeout(state.pendingDeleteTimer);
    state.pendingDeleteTimer = null;
  }

  function renderMemories() {
    if (!el.memoryList) return;
    el.memoryList.replaceChildren();
    if (el.memoryCountLabel) {
      const count = state.memories.length;
      const filterSuffix = state.memorySearch.trim() || state.memoryCategory ? " (filtered)" : "";
      el.memoryCountLabel.textContent = `${count} ${count === 1 ? "memory" : "memories"}${filterSuffix}`;
    }
    if (!state.memories.length) {
      const empty = document.createElement("div");
      empty.className = "palette-empty";
      empty.textContent =
        state.memorySearch.trim() || state.memoryCategory
          ? "No memories match the current filter."
          : 'No memories saved yet. Say "nhớ giúp tôi là..." or add one above.';
      el.memoryList.appendChild(empty);
      return;
    }
    for (const mem of state.memories) {
      const card = document.createElement("div");
      card.className = "memory-item" + (mem.pinned ? " pinned" : "");
      card.dataset.memoryId = String(mem.id);

      if (state.editingMemoryId === mem.id) {
        const editWrap = document.createElement("div");
        editWrap.className = "memory-edit-row";

        const catSel = document.createElement("select");
        catSel.setAttribute("aria-label", "Edit memory category");
        for (const catName of ["preference", "project", "pronunciation", "workflow"]) {
          const opt = document.createElement("option");
          opt.value = catName;
          opt.textContent = catName;
          if (catName === mem.category) opt.selected = true;
          catSel.appendChild(opt);
        }

        const contentInput = document.createElement("input");
        contentInput.type = "text";
        contentInput.maxLength = 400;
        contentInput.value = mem.content;
        contentInput.setAttribute("aria-label", "Edit memory content");

        const actRow = document.createElement("div");
        actRow.className = "memory-edit-actions";

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-ghost btn-xs";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", () => {
          state.editingMemoryId = null;
          renderMemories();
        });

        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "btn btn-primary btn-xs";
        saveBtn.textContent = "Save";
        const commitEdit = async () => {
          const nextContent = contentInput.value.trim();
          if (!nextContent) return;
          try {
            await apiFetch(`/api/memories/${mem.id}`, {
              method: "PATCH",
              body: JSON.stringify({ content: nextContent, category: catSel.value }),
            });
            state.editingMemoryId = null;
            await loadMemories();
            showToast("Memory updated");
          } catch (err) {
            showToast(`Update failed: ${err.message}`);
          }
        };
        saveBtn.addEventListener("click", commitEdit);
        contentInput.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commitEdit();
          } else if (e.key === "Escape") {
            state.editingMemoryId = null;
            renderMemories();
          }
        });

        actRow.append(cancelBtn, saveBtn);
        editWrap.append(catSel, contentInput, actRow);
        card.appendChild(editWrap);
        el.memoryList.appendChild(card);
        continue;
      }

      const head = document.createElement("div");
      head.className = "memory-item-head";
      const cat = document.createElement("span");
      cat.className = "memory-cat";
      cat.textContent = mem.category + (mem.pinned ? " · pinned" : "");

      const actions = document.createElement("div");
      actions.className = "memory-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-ghost btn-xs";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => {
        clearPendingDeleteMemory();
        state.editingMemoryId = mem.id;
        renderMemories();
      });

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

      if (state.pendingDeleteMemoryId === mem.id) {
        const confirmDelBtn = document.createElement("button");
        confirmDelBtn.type = "button";
        confirmDelBtn.className = "btn btn-danger btn-xs";
        confirmDelBtn.textContent = "Confirm Delete";
        confirmDelBtn.addEventListener("click", async () => {
          clearPendingDeleteMemory();
          await apiFetch(`/api/memories/${mem.id}`, { method: "DELETE" });
          await loadMemories();
          showToast("Memory deleted");
        });

        const cancelDelBtn = document.createElement("button");
        cancelDelBtn.type = "button";
        cancelDelBtn.className = "btn btn-ghost btn-xs";
        cancelDelBtn.textContent = "Cancel";
        cancelDelBtn.addEventListener("click", () => {
          clearPendingDeleteMemory();
          renderMemories();
        });

        actions.append(confirmDelBtn, cancelDelBtn);
      } else {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-danger-ghost btn-xs";
        delBtn.textContent = "Delete";
        delBtn.addEventListener("click", () => {
          clearPendingDeleteMemory();
          state.pendingDeleteMemoryId = mem.id;
          state.pendingDeleteTimer = setTimeout(() => {
            clearPendingDeleteMemory();
            renderMemories();
          }, 5000);
          renderMemories();
        });
        actions.append(editBtn, pinBtn, delBtn);
      }

      head.append(cat, actions);

      const body = document.createElement("div");
      body.className = "memory-content";
      body.textContent = mem.content;

      card.append(head, body);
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

  async function exportMemoriesBackup() {
    try {
      const payload = await apiFetch("/api/memories/export");
      const jsonText =
        typeof payload === "string" ? payload : JSON.stringify(payload, null, 2) + "\n";
      const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "agy-memories-backup.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast("Exported Companion Memory backup (.json)");
    } catch (err) {
      showToast(`Export failed: ${err.message}`);
    }
  }

  async function clearAllMemories(skipDialog = false) {
    if (!skipDialog) {
      const confirmed = await openAppDialog({
        mode: "confirm",
        twoStep: true,
        danger: true,
        title: "Clear All Companion Memories",
        message: "Permanently delete every saved memory entry? Export a JSON backup first if you want a copy.",
        confirmLabel: "Continue (1/2)",
        stepTwoLabel: "Delete All Memories (2/2)",
      });
      if (!confirmed) return;
    }
    try {
      const data = await apiFetch("/api/memories", { method: "DELETE" });
      clearPendingDeleteMemory();
      state.editingMemoryId = null;
      await loadMemories();
      showToast(`Cleared ${data.deleted_count ?? 0} memory item(s)`);
    } catch (err) {
      showToast(`Clear failed: ${err.message}`);
    }
  }

  async function loadAudioDevices(selectedOverride = undefined) {
    const sel = $("cfgInputDevice");
    if (!sel) return;
    try {
      const data = await apiFetch("/api/audio-devices");
      state.audioDevices = data.devices || [];
      const selected = selectedOverride !== undefined ? selectedOverride : data.selected;
      const selectedStr = selected === null || selected === undefined ? "" : String(selected);

      sel.replaceChildren();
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

  // ---- WebSocket Connection (Exponential Backoff + Heartbeat + Clean Teardown) ----

  function stopWsHeartbeat() {
    if (state.wsHeartbeatTimer !== null) {
      clearInterval(state.wsHeartbeatTimer);
      state.wsHeartbeatTimer = null;
    }
  }

  function closeExistingWs() {
    stopWsHeartbeat();
    if (state.ws) {
      const old = state.ws;
      state.ws = null;
      old.onopen = null;
      old.onmessage = null;
      old.onclose = null;
      old.onerror = null;
      try {
        if (old.readyState === WebSocket.OPEN || old.readyState === WebSocket.CONNECTING) {
          old.close(1000, "Reconnecting");
        }
      } catch (_) {}
    }
  }

  function connectWS() {
    if (state.shuttingDown || !TOKEN) return;
    clearTimeout(state.reconnectTimer);
    closeExistingWs();

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws?token=${encodeURIComponent(TOKEN)}`;
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.onopen = () => {
      if (state.ws !== ws) return;
      state.wsConnected = true;
      state.wsReconnectAttempt = 0;
      hideStatusBanner("ws_reconnect");
      updateCallHud();
      stopWsHeartbeat();
      state.wsHeartbeatTimer = setInterval(() => {
        if (state.ws === ws && ws.readyState === WebSocket.OPEN) {
          wsSend({ action: "ping" });
        }
      }, 25000);
    };

    ws.onmessage = (event) => {
      if (state.ws !== ws) return;
      let msg;
      try { msg = JSON.parse(event.data); } catch (_) { return; }

      switch (msg.type) {
        case "pong":
          break;

        case "state":
          if (msg.version) state.version = String(msg.version);
          state.runnerDryRun = Boolean(msg.runner_dry_run);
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
          if (typeof msg.lm_studio_online === "boolean") state.lmStudioOnline = msg.lm_studio_online;
          if (msg.lm_studio_error !== undefined) state.lmStudioError = msg.lm_studio_error;
          if (typeof msg.lm_studio_latency_ms === "number") {
            state.lmStudioLatencyMs = msg.lm_studio_latency_ms;
          }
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

        case "lm_studio_status":
          if (typeof msg.online === "boolean") state.lmStudioOnline = msg.online;
          state.lmStudioError = msg.error || null;
          if (typeof msg.latency_ms === "number") state.lmStudioLatencyMs = msg.latency_ms;
          if (Array.isArray(msg.models)) state.models = msg.models;
          if (msg.active_model) state.activeModel = msg.active_model;
          renderModels();
          updateLmStatusUI();
          break;

        case "service_notice":
          showStatusBanner({
            kind: msg.kind || "notice",
            level: msg.level || "warning",
            title: msg.title || "Notice",
            message: msg.message || "",
            actionLabel: msg.kind === "mic_error" ? "Open Settings" : "",
            onAction: msg.kind === "mic_error" ? () => openDrawer("settings") : null,
          });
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
            updateCallHud();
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
          stopActiveAudioResources();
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

    ws.onclose = (ev) => {
      if (state.ws !== ws) return;
      state.ws = null;
      state.wsConnected = false;
      stopWsHeartbeat();
      updateCallHud();
      if (state.shuttingDown || ev.code === 4401) return;
      const attempt = Math.min(state.wsReconnectAttempt, 5);
      const delayMs = Math.min(10000, 1000 * (2 ** attempt)) + Math.round(Math.random() * 400);
      state.wsReconnectAttempt += 1;
      showStatusBanner({
        kind: "ws_reconnect",
        level: "info",
        title: "Realtime Link Reconnecting",
        message: `WebSocket disconnected — retrying in ${(delayMs / 1000).toFixed(1)}s...`,
        actionLabel: "Reconnect Now",
        onAction: () => {
          state.wsReconnectAttempt = 0;
          connectWS();
        },
      });
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(connectWS, delayMs);
    };
  }

  // ---- Event Wiring ----

  function syncCompactSidebarState(forceCollapseOnCompact = false) {
    if (!el.appShell) return;
    const isCompact = window.innerWidth <= 880;
    if (isCompact && forceCollapseOnCompact) {
      el.appShell.classList.add("sidebar-collapsed");
    }
    if (el.sidebarBackdrop) {
      const showBackdrop = isCompact && !el.appShell.classList.contains("sidebar-collapsed");
      el.sidebarBackdrop.classList.toggle("hidden", !showBackdrop);
    }
  }

  const compactMediaQuery =
    typeof window.matchMedia === "function" ? window.matchMedia("(max-width: 880px)") : null;
  const onCompactMediaChange = (ev) => {
    if (!el.appShell) return;
    if (ev.matches) {
      el.appShell.classList.add("sidebar-collapsed");
    } else {
      el.appShell.classList.remove("sidebar-collapsed");
    }
    syncCompactSidebarState(false);
  };
  if (compactMediaQuery) {
    if (typeof compactMediaQuery.addEventListener === "function") {
      compactMediaQuery.addEventListener("change", onCompactMediaChange);
    } else if (typeof compactMediaQuery.addListener === "function") {
      compactMediaQuery.addListener(onCompactMediaChange);
    }
  }

  el.newChatBtn.addEventListener("click", createSession);
  el.toggleSidebarBtn.addEventListener("click", () => {
    el.appShell.classList.toggle("sidebar-collapsed");
    syncCompactSidebarState(false);
  });
  if (el.sidebarBackdrop) {
    el.sidebarBackdrop.addEventListener("click", () => {
      el.appShell.classList.add("sidebar-collapsed");
      syncCompactSidebarState(false);
    });
  }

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
    el.quitServerBtn.addEventListener("click", () => quitServer(false));
  }
  if (el.drawerQuitBtn) {
    el.drawerQuitBtn.addEventListener("click", () => quitServer(false));
  }
  if (el.resetConfigBtn) {
    el.resetConfigBtn.addEventListener("click", () => resetSettingsToDefaults(false));
  }
  if (el.statusBannerActionBtn) {
    el.statusBannerActionBtn.addEventListener("click", () => {
      if (typeof state.activeBannerAction === "function") state.activeBannerAction();
    });
  }
  if (el.statusBannerAltBtn) {
    el.statusBannerAltBtn.addEventListener("click", () => {
      if (typeof state.activeBannerAltAction === "function") state.activeBannerAltAction();
    });
  }
  if (el.statusBannerCloseBtn) {
    el.statusBannerCloseBtn.addEventListener("click", () => hideStatusBanner());
  }
  if (el.appDialogBackdrop) {
    el.appDialogBackdrop.addEventListener("click", () =>
      closeAppDialog(state.dialogState && state.dialogState.mode === "prompt" ? null : false)
    );
  }
  if (el.appDialogCloseBtn) {
    el.appDialogCloseBtn.addEventListener("click", () =>
      closeAppDialog(state.dialogState && state.dialogState.mode === "prompt" ? null : false)
    );
  }
  if (el.appDialogCancelBtn) {
    el.appDialogCancelBtn.addEventListener("click", () =>
      closeAppDialog(state.dialogState && state.dialogState.mode === "prompt" ? null : false)
    );
  }
  if (el.appDialogConfirmBtn) {
    el.appDialogConfirmBtn.addEventListener("click", submitAppDialog);
  }
  if (el.appDialogInput) {
    el.appDialogInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitAppDialog();
      }
    });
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

  // Click-to-zoom screenshots in chat stream (Copy buttons bound safely via DOM closures)
  el.chatStream.addEventListener("click", (e) => {
    const img = e.target.closest(".chat-screenshot");
    if (img && el.imageLightbox && el.lightboxImg) {
      el.lightboxImg.src = img.src;
      el.imageLightbox.classList.remove("hidden");
    }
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
  let memSearchTimer = null;
  if (el.memorySearchInput) {
    el.memorySearchInput.addEventListener("input", () => {
      state.memorySearch = el.memorySearchInput.value;
      clearTimeout(memSearchTimer);
      memSearchTimer = setTimeout(() => loadMemories().catch(() => {}), 160);
    });
  }
  if (el.memoryFilterCategory) {
    el.memoryFilterCategory.addEventListener("change", () => {
      state.memoryCategory = el.memoryFilterCategory.value;
      loadMemories().catch(() => {});
    });
  }
  if (el.exportMemoriesBtn) {
    el.exportMemoriesBtn.addEventListener("click", () => exportMemoriesBackup());
  }
  if (el.clearMemoriesBtn) {
    el.clearMemoriesBtn.addEventListener("click", () => clearAllMemories(false));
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
      stopActiveAudioResources();
      const audio = new Audio(
        `/api/audio/replay/${encodeURIComponent(replayId)}?token=${encodeURIComponent(TOKEN)}`
      );
      audio.addEventListener("ended", () => {
        if (state.activeReplayAudio === audio) state.activeReplayAudio = null;
      });
      state.activeReplayAudio = audio;
      audio.play().catch((err) => showToast(`Replay failed: ${err.message}`));
    } catch (err) {
      showToast(`Replay error: ${err.message}`);
    }
  }

  function rankPaletteItem(query, item) {
    const q = String(query || "").trim().toLowerCase();
    if (!q) return 1;
    const label = String(item.label || "").toLowerCase();
    const group = String(item.group || "").toLowerCase();
    const keywords = String(item.keywords || "").toLowerCase();

    if (label === q) return 1000;
    if (label.startsWith(q)) return 600 - label.length;
    const wordIdx = label.indexOf(` ${q}`);
    if (wordIdx >= 0) return 450 - wordIdx;
    const subIdx = label.indexOf(q);
    if (subIdx >= 0) return 300 - subIdx;
    if (keywords && keywords.includes(q)) return 220;
    if (group.startsWith(q)) return 160;
    if (group.includes(q)) return 120;

    // Ordered fuzzy subsequence on label
    let qi = 0;
    let score = 0;
    let consecutive = 0;
    for (let li = 0; li < label.length && qi < q.length; li++) {
      if (label[li] === q[qi]) {
        qi++;
        consecutive++;
        score += 4 + consecutive * 2;
      } else {
        consecutive = 0;
      }
    }
    return qi === q.length ? score : 0;
  }

  function buildPaletteItems() {
    const items = [
      { group: "Action", label: state.callViewActive ? "Switch to Chat View (Ctrl+Shift+C)" : "Switch to Call Mode (Ctrl+Shift+C)", keywords: "voice avatar mascot orb pngtuber", run: () => setCallView(!state.callViewActive) },
      { group: "Action", label: "Avatar: Mascot v2", keywords: "call mode avatar mascot", run: () => { setCallView(true); selectAvatarStyle("mascot"); } },
      { group: "Action", label: "Avatar: Shadow Orb", keywords: "call mode avatar orb", run: () => { setCallView(true); selectAvatarStyle("orb"); } },
      { group: "Action", label: "Avatar: PNGTuber", keywords: "call mode avatar png", run: () => { setCallView(true); selectAvatarStyle("pngtuber"); } },
      { group: "Action", label: "Capture Active Window Screenshot", keywords: "vision screen", run: () => captureScreenForComposer("active_window") },
      { group: "Action", label: "Capture Primary Monitor Screenshot", keywords: "vision screen monitor", run: () => captureScreenForComposer("primary_monitor") },
      { group: "Action", label: state.handsFree ? "Disable Hands-Free Call" : "Enable Hands-Free Call", keywords: "vad mic voice", run: () => toggleHandsFree() },
      { group: "Action", label: state.mcpEnabled ? "Disable windows-mcp" : "Enable windows-mcp", keywords: "gui automation", run: () => toggleMcpServer() },
      { group: "Action", label: "Refresh LM Studio Models", keywords: "llm offline status", run: () => refreshModels() },
      { group: "Action", label: "Copy Antigravity Bridge Rules", keywords: "reply.txt rules", run: () => copyBridgeRules() },
      { group: "Action", label: "Export Current Session (.md)", keywords: "download markdown", run: () => state.activeSessionId && exportSession(state.activeSessionId) },
      { group: "Action", label: "Export Companion Memory Backup (.json)", keywords: "memory backup download", run: () => exportMemoriesBackup() },
      { group: "Action", label: "New Chat Session", keywords: "create session", run: () => createSession() },
      { group: "Action", label: "Open Settings Drawer", keywords: "config preferences", run: () => openDrawer("settings") },
      { group: "Action", label: "Open Companion Memory", keywords: "remember facts", run: () => openDrawer("memory") },
      { group: "Action", label: "Open Live Logs", keywords: "debug console", run: () => openDrawer("logs") },
      { group: "Action", label: "Emergency Stop (F12)", keywords: "estop kill cut", run: () => wsSend({ action: "emergency_stop" }) },
      {
        group: "Danger",
        label: "Clear All Companion Memories",
        keywords: "delete wipe memory destructive",
        destructive: true,
        confirmMessage: "Permanently delete ALL saved Companion Memories?",
        run: () => clearAllMemories(true),
      },
      {
        group: "Danger",
        label: "Reset Local Settings to Defaults",
        keywords: "reset config restore defaults destructive",
        destructive: true,
        confirmMessage: "Reset all editable local settings back to defaults?",
        run: () => resetSettingsToDefaults(true),
      },
      {
        group: "Danger",
        label: "Quit Server & Free VRAM",
        keywords: "shutdown exit stop destructive",
        destructive: true,
        confirmMessage: "Shut down agy-voice-pilot server and free GPU/RAM?",
        run: () => quitServer(true),
      },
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

  function clearPaletteConfirm() {
    state.palettePendingConfirm = null;
    if (el.paletteConfirmBar) el.paletteConfirmBar.classList.add("hidden");
  }

  function armPaletteConfirm(item) {
    state.palettePendingConfirm = item;
    if (el.paletteConfirmText) {
      el.paletteConfirmText.textContent =
        `Step 2/2: ${item.confirmMessage || `Confirm "${item.label}"?`}`;
    }
    if (el.paletteConfirmBar) el.paletteConfirmBar.classList.remove("hidden");
  }

  function confirmArmedPaletteItem() {
    const armed = state.palettePendingConfirm;
    clearPaletteConfirm();
    if (!armed) return;
    closeCommandPalette();
    if (typeof armed.run === "function") armed.run();
  }

  function renderPaletteList() {
    if (!el.paletteList || !el.paletteInput) return;
    const q = el.paletteInput.value;
    const all = buildPaletteItems();
    const ranked = all
      .map((item) => ({ item, score: rankPaletteItem(q, item) }))
      .filter((x) => x.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 30)
      .map((x) => x.item);

    state.paletteItems = ranked;
    if (state.paletteSelectedIdx >= ranked.length) state.paletteSelectedIdx = 0;

    el.paletteList.replaceChildren();
    if (!ranked.length) {
      const empty = document.createElement("div");
      empty.className = "palette-empty";
      const txt = document.createElement("div");
      txt.textContent = q.trim()
        ? `No commands match "${q.trim()}"`
        : "No matching commands";
      const clrBtn = document.createElement("button");
      clrBtn.type = "button";
      clrBtn.className = "btn btn-ghost btn-xs";
      clrBtn.textContent = "Clear search";
      clrBtn.addEventListener("click", () => {
        el.paletteInput.value = "";
        state.paletteSelectedIdx = 0;
        clearPaletteConfirm();
        renderPaletteList();
        el.paletteInput.focus();
      });
      empty.append(txt, clrBtn);
      el.paletteList.appendChild(empty);
      return;
    }
    let selectedBtn = null;
    ranked.forEach((item, idx) => {
      const isSelected = idx === state.paletteSelectedIdx;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "palette-item" +
        (item.destructive ? " danger" : "") +
        (isSelected ? " selected" : "");
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(isSelected));
      const labelSpan = document.createElement("span");
      labelSpan.textContent = item.label;
      const groupSpan = document.createElement("span");
      groupSpan.className = "palette-item-group";
      groupSpan.textContent = item.destructive ? "2-Step Confirm" : item.group;
      btn.append(labelSpan, groupSpan);
      btn.addEventListener("click", () => executePaletteItem(idx));
      el.paletteList.appendChild(btn);
      if (isSelected) selectedBtn = btn;
    });
    if (selectedBtn && typeof selectedBtn.scrollIntoView === "function") {
      selectedBtn.scrollIntoView({ block: "nearest" });
    }
  }

  async function openCommandPalette() {
    if (!el.commandPaletteModal || !el.paletteBackdrop) return;
    state.paletteOpen = true;
    state.paletteSelectedIdx = 0;
    clearPaletteConfirm();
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
    clearPaletteConfirm();
    if (el.paletteBackdrop) el.paletteBackdrop.classList.add("hidden");
    if (el.commandPaletteModal) el.commandPaletteModal.classList.add("hidden");
  }

  function executePaletteItem(idx) {
    const picked = state.paletteItems[idx];
    if (!picked) return;
    if (picked.destructive) {
      if (state.palettePendingConfirm && state.palettePendingConfirm.label === picked.label) {
        confirmArmedPaletteItem();
      } else {
        armPaletteConfirm(picked);
      }
      return;
    }
    closeCommandPalette();
    if (typeof picked.run === "function") {
      picked.run();
    }
  }

  if (el.paletteBackdrop) el.paletteBackdrop.addEventListener("click", closeCommandPalette);
  if (el.paletteConfirmYesBtn) {
    el.paletteConfirmYesBtn.addEventListener("click", confirmArmedPaletteItem);
  }
  if (el.paletteConfirmNoBtn) {
    el.paletteConfirmNoBtn.addEventListener("click", () => {
      clearPaletteConfirm();
      if (el.paletteInput) el.paletteInput.focus();
    });
  }
  if (el.paletteInput) {
    el.paletteInput.addEventListener("input", () => {
      state.paletteSelectedIdx = 0;
      clearPaletteConfirm();
      renderPaletteList();
    });
    el.paletteInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        clearPaletteConfirm();
        if (state.paletteItems.length) {
          state.paletteSelectedIdx = (state.paletteSelectedIdx + 1) % state.paletteItems.length;
          renderPaletteList();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        clearPaletteConfirm();
        if (state.paletteItems.length) {
          state.paletteSelectedIdx =
            (state.paletteSelectedIdx - 1 + state.paletteItems.length) % state.paletteItems.length;
          renderPaletteList();
        }
      } else if (e.key === "Home") {
        e.preventDefault();
        clearPaletteConfirm();
        state.paletteSelectedIdx = 0;
        renderPaletteList();
      } else if (e.key === "End") {
        e.preventDefault();
        clearPaletteConfirm();
        if (state.paletteItems.length) {
          state.paletteSelectedIdx = state.paletteItems.length - 1;
          renderPaletteList();
        }
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (state.palettePendingConfirm) {
          confirmArmedPaletteItem();
        } else {
          executePaletteItem(state.paletteSelectedIdx);
        }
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
    if (state.dialogState) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeAppDialog(state.dialogState.mode === "prompt" ? null : false);
      } else if (e.key === "Enter" && state.dialogState.mode === "confirm") {
        e.preventDefault();
        submitAppDialog();
      }
      return;
    }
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
        if (state.palettePendingConfirm) {
          clearPaletteConfirm();
          if (el.paletteInput) el.paletteInput.focus();
        } else {
          closeCommandPalette();
        }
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

  function cleanupAllResources() {
    state.shuttingDown = true;
    clearTimeout(state.reconnectTimer);
    clearTimeout(toastTimer);
    clearTimeout(searchTimer);
    clearTimeout(memSearchTimer);
    clearPendingDeleteMemory();
    closeExistingWs();
    stopActiveAudioResources();
    if (callStage && typeof callStage.destroy === "function") {
      callStage.destroy();
    }
    if (compactMediaQuery && typeof compactMediaQuery.removeEventListener === "function") {
      compactMediaQuery.removeEventListener("change", onCompactMediaChange);
    }
  }
  window.addEventListener("pagehide", cleanupAllResources);
  window.addEventListener("beforeunload", cleanupAllResources);

  // ---- Bootstrap ----

  async function init() {
    drawWaveform();
    syncCompactSidebarState(true);
    if (!TOKEN) {
      applyStatus("BLOCKED", "Missing session token (?token=...) in URL");
      return;
    }
    try {
      const [st, promptData] = await Promise.all([
        apiFetch("/api/state"),
        apiFetch("/api/prompts"),
      ]);
      if (st.version) state.version = String(st.version);
      state.runnerDryRun = Boolean(st.runner_dry_run);
      applyStatus(st.status || "IDLE", st.detail || "");
      applyWhisperState(st);
      state.engine = st.engine || "antigravity";
      state.antigravityMode = st.antigravity_mode || "cli";
      state.antigravityCliAvailable = Boolean(st.antigravity_cli_available);
      state.antigravityCliName = st.antigravity_cli_name || "";
      if (typeof st.lm_studio_online === "boolean") state.lmStudioOnline = st.lm_studio_online;
      state.lmStudioError = st.lm_studio_error || null;
      if (typeof st.lm_studio_latency_ms === "number") {
        state.lmStudioLatencyMs = st.lm_studio_latency_ms;
      }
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
