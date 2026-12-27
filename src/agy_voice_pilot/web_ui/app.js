/* agy-voice-pilot v0.3.0 — Offline Desktop Voice Chatbot Client */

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
    hotkeyHints: $("hotkeyHints"),
    chatStream: $("chatStream"),
    countdownBanner: $("countdownBanner"),
    countdownText: $("countdownText"),
    countdownFill: $("countdownFill"),
    cancelCountdownBtn: $("cancelCountdownBtn"),
    waveformCanvas: $("waveformCanvas"),
    micBtn: $("micBtn"),
    composerInput: $("composerInput"),
    stopTtsBtn: $("stopTtsBtn"),
    sendBtn: $("sendBtn"),
    drawerBackdrop: $("drawerBackdrop"),
    sideDrawer: $("sideDrawer"),
    tabSettingsBtn: $("tabSettingsBtn"),
    tabLogsBtn: $("tabLogsBtn"),
    settingsForm: $("settingsForm"),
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
        detail = err.detail || detail;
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
    if (detail) el.detailText.textContent = detail;
    state.recording = status === "LISTENING";
    el.micBtn.classList.toggle("recording", state.recording);
    if (!state.recording) {
      state.rmsHistory.fill(0);
      drawWaveform();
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
    return card;
  }

  function renderMessages() {
    el.chatStream.innerHTML = "";
    if (!state.messages.length && !state.streaming) {
      el.chatStream.innerHTML = `
        <div class="chat-empty">
          <h2>agy-voice-pilot v0.4.0</h2>
          <p>Speak with local faster-whisper, stream from LM Studio, or bridge safely to Antigravity with OS-level 3-Layer Emergency Stop.</p>
          <div class="empty-shortcuts">
            <div><kbd>F9</kbd> Hold &amp; release to speak</div>
            <div><kbd>F12</kbd> Cut mic, TTS &amp; windows-mcp</div>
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
    el.chatStream.scrollTop = el.chatStream.scrollHeight;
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

  async function sendMessage() {
    const content = el.composerInput.value.trim();
    if (!content || !state.activeSessionId) return;
    el.composerInput.value = "";
    autoResizeComposer();
    await apiFetch(`/api/sessions/${encodeURIComponent(state.activeSessionId)}/messages`, {
      method: "POST",
      body: JSON.stringify({
        content,
        engine: state.engine,
        model: state.activeModel,
        source: "text",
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
    const logData = await apiFetch("/api/logs?tail=250");
    state.logs = logData.lines || [];
    renderLogs();
  }

  function closeDrawer() {
    el.drawerBackdrop.classList.add("hidden");
    el.sideDrawer.classList.add("hidden");
  }

  function switchDrawerTab(tab) {
    const isSettings = tab === "settings";
    el.tabSettingsBtn.classList.toggle("active", isSettings);
    el.tabSettingsBtn.setAttribute("aria-selected", String(isSettings));
    el.tabLogsBtn.classList.toggle("active", !isSettings);
    el.tabLogsBtn.setAttribute("aria-selected", String(!isSettings));
    el.settingsForm.classList.toggle("hidden", !isSettings);
    el.logsPane.classList.toggle("hidden", isSettings);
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
          state.ttsSpeaking = Boolean(msg.tts_speaking);
          state.engine = msg.engine || state.engine;
          state.antigravityMode = msg.antigravity_mode || state.antigravityMode;
          state.antigravityCliAvailable = Boolean(msg.antigravity_cli_available);
          state.antigravityCliName = msg.antigravity_cli_name || "";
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

        case "rms_level":
          pushRms(Number(msg.level) || 0);
          break;

        case "countdown":
          if (msg.remaining > 0 && msg.total > 0) {
            state.countdownActive = true;
            const pct = Math.max(0, Math.min(100, (msg.remaining / msg.total) * 100));
            const preview = msg.preview.length > 64 ? msg.preview.slice(0, 61) + "..." : msg.preview;
            el.countdownText.textContent = `[Esc cancel ${msg.remaining.toFixed(1)}s] ${preview}`;
            el.countdownFill.style.width = `${pct}%`;
            el.countdownBanner.classList.remove("hidden");
          } else {
            state.countdownActive = false;
            el.countdownBanner.classList.add("hidden");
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
          state.countdownActive = false;
          el.countdownBanner.classList.add("hidden");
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
              state.messages.push(msg.message);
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
            updateSendButtonUI();
            renderMessages();
          }
          break;

        case "session_updated":
        case "session_deleted":
          loadSessions(el.sessionSearch.value).catch(() => {});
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
  if (el.mcpToggleBtn) {
    el.mcpToggleBtn.addEventListener("click", toggleMcpServer);
  }
  el.estopBtn.addEventListener("click", () => wsSend({ action: "emergency_stop" }));
  el.stopTtsBtn.addEventListener("click", () => wsSend({ action: "stop_tts" }));
  el.cancelCountdownBtn.addEventListener("click", () => wsSend({ action: "cancel_countdown" }));

  // Mic supports both click-to-toggle and hold-to-speak (>280ms press)
  let micPressAt = 0;
  let micStartedOnDown = false;
  el.micBtn.addEventListener("pointerdown", () => {
    micPressAt = Date.now();
    if (!state.recording) {
      micStartedOnDown = true;
      wsSend({ action: "start_recording" });
    } else {
      micStartedOnDown = false;
    }
  });
  el.micBtn.addEventListener("pointerup", () => {
    const heldMs = Date.now() - micPressAt;
    if (micStartedOnDown) {
      if (heldMs >= 280) {
        wsSend({ action: "stop_recording" });
      }
    } else if (state.recording) {
      wsSend({ action: "stop_recording" });
    }
    micStartedOnDown = false;
  });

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

  // Delegated Copy button for rendered code blocks
  el.chatStream.addEventListener("click", async (e) => {
    const btn = e.target.closest(".copy-code-btn");
    if (!btn) return;
    try {
      await navigator.clipboard.writeText(btn.getAttribute("data-code") || "");
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = "Copy"), 1200);
    } catch (_) {}
  });

  // Drawer controls
  el.openDrawerBtn.addEventListener("click", () => openDrawer("settings"));
  el.closeDrawerBtn.addEventListener("click", closeDrawer);
  el.drawerBackdrop.addEventListener("click", closeDrawer);
  el.tabSettingsBtn.addEventListener("click", () => switchDrawerTab("settings"));
  el.tabLogsBtn.addEventListener("click", () => switchDrawerTab("logs"));
  el.settingsForm.addEventListener("submit", saveSettings);
  el.logLevelFilter.addEventListener("change", renderLogs);
  el.logSearchInput.addEventListener("input", renderLogs);
  el.clearLogsBtn.addEventListener("click", () => {
    state.logs = [];
    renderLogs();
  });

  // Global keyboard shortcuts inside app window
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (state.countdownActive) {
        wsSend({ action: "cancel_countdown" });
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
      connectWS();
    } catch (err) {
      applyStatus("BLOCKED", `Init error: ${err.message}`);
    }
  }

  init();
})();
