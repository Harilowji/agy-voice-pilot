/* agy-voice-pilot v1.0.0 — 60fps Call Stage Avatar Engine (Mascot v2, Shadow Orb, PNGTuber) */

(() => {
  "use strict";

  const STATUS_PALETTES = {
    IDLE: { primary: "#818cf8", secondary: "#a855f7", glow: "rgba(99, 102, 241, 0.34)" },
    LISTENING: { primary: "#22c55e", secondary: "#4ade80", glow: "rgba(34, 197, 94, 0.42)" },
    THINKING: { primary: "#f59e0b", secondary: "#fbbf24", glow: "rgba(245, 158, 11, 0.38)" },
    SPEAKING: { primary: "#a855f7", secondary: "#d8b4fe", glow: "rgba(168, 85, 247, 0.45)" },
    STOPPED: { primary: "#ef4444", secondary: "#fca5a5", glow: "rgba(239, 68, 68, 0.42)" },
    "STOPPED (MCP CUT)": { primary: "#ef4444", secondary: "#fca5a5", glow: "rgba(239, 68, 68, 0.44)" },
    BLOCKED: { primary: "#ef4444", secondary: "#fca5a5", glow: "rgba(239, 68, 68, 0.38)" },
  };

  function getPalette(status) {
    return STATUS_PALETTES[status] || STATUS_PALETTES.IDLE;
  }

  class CallStageController {
    constructor(opts) {
      this.canvas = opts.canvas;
      this.pngStage = opts.pngStage;
      this.pngImg = opts.pngImg;
      this.pngGlow = opts.pngGlow;
      this.pngEmpty = opts.pngEmpty;
      this.token = opts.token || "";
      this.onMetrics = typeof opts.onMetrics === "function" ? opts.onMetrics : null;

      this.active = false;
      this._destroyed = false;
      this.avatarStyle = "mascot";
      this.status = "IDLE";
      this.targetRms = 0;
      this.targetTts = 0;
      this.smoothRms = 0;
      this.smoothTts = 0;

      this.avatarStates = { idle: false, blink: false, talk: false, think: false };
      this.avatarVersion = 1;
      this._currentPngKey = "";

      this._rafId = null;
      this._lastTime = 0;
      this._elapsed = 0;
      this._fpsFrames = 0;
      this._fpsLastReport = 0;
      this._currentFps = 0;
      this._resizeObserver = null;
      this._nextBlinkAt = 2.8;
      this._blinkProgress = 0; // 0 = open, 1 = closed
      this._blinkActive = false;
      this._doubleBlinkQueued = false;
      this._reducedMotion =
        window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

      // Mascot v2: pointer eye tracking, expressive state, and background visibility auto-pause
      this._pointerTargetX = 0;
      this._pointerTargetY = 0;
      this._pointerX = 0;
      this._pointerY = 0;
      this._expression = "neutral"; // "neutral" | "happy" | "focused" | "alert"
      this._expressionUntil = 0;
      this._bgParticles = Array.from({ length: 18 }, (_, i) => ({
        x: ((i * 73) % 100) / 100,
        y: ((i * 41 + 17) % 100) / 100,
        vx: ((i % 2 === 0 ? 1 : -1) * (0.012 + (i % 5) * 0.004)),
        vy: (-0.01 - (i % 4) * 0.005),
        size: 1.2 + (i % 3) * 0.85,
        alpha: 0.16 + (i % 4) * 0.06,
      }));

      this._particles = Array.from({ length: 14 }, (_, i) => ({
        angle: (i / 14) * Math.PI * 2,
        radius: 0.62 + (i % 3) * 0.12,
        speed: (0.28 + (i % 4) * 0.11) * (i % 2 === 0 ? 1 : -1),
        size: 1.8 + (i % 3) * 1.1,
      }));

      this._onVisibilityChange = () => {
        if (this._destroyed) return;
        if (document.hidden) {
          this._stopLoop();
        } else if (this.active && this._rafId === null) {
          this._startLoop();
        }
      };
      document.addEventListener("visibilitychange", this._onVisibilityChange);

      if (typeof window.ResizeObserver === "function" && this.canvas) {
        this._resizeObserver = new window.ResizeObserver(() => {
          if (this.active && !this._destroyed && this.avatarStyle !== "pngtuber") {
            this._renderCanvas(0.016);
          }
        });
        this._resizeObserver.observe(this.canvas);
      }
    }

    _hasAnyPng() {
      const s = this.avatarStates;
      return Boolean(s.idle || s.blink || s.talk || s.think);
    }

    _emitMetrics(fps) {
      if (!this.onMetrics) return;
      try {
        this.onMetrics({
          fps: Math.round(fps),
          style: this.avatarStyle,
          active: this.active,
        });
      } catch (_) {}
    }

    _startLoop() {
      if (this._destroyed || !this.active || document.hidden || this._rafId !== null) return;
      if (this.avatarStyle === "pngtuber" && !this._hasAnyPng()) {
        this._updatePngTuberDom(0);
        this._emitMetrics(0);
        return;
      }
      const now = performance.now();
      this._lastTime = now;
      this._fpsLastReport = now;
      this._fpsFrames = 0;
      this._rafId = requestAnimationFrame((ts) => this._tick(ts));
    }

    _stopLoop() {
      if (this._rafId !== null) {
        cancelAnimationFrame(this._rafId);
        this._rafId = null;
      }
    }

    destroy() {
      if (this._destroyed) return;
      this._destroyed = true;
      this.active = false;
      this._stopLoop();
      document.removeEventListener("visibilitychange", this._onVisibilityChange);
      if (this._resizeObserver) {
        try {
          this._resizeObserver.disconnect();
        } catch (_) {}
        this._resizeObserver = null;
      }
      if (this.canvas) {
        const ctx = this.canvas.getContext("2d");
        if (ctx) ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      }
      if (this.pngImg) {
        this.pngImg.removeAttribute("src");
        this.pngImg.style.transform = "";
      }
      this._currentPngKey = "";
    }

    setPointerTarget(nx, ny) {
      this._pointerTargetX = Math.max(-1, Math.min(1, Number(nx) || 0));
      this._pointerTargetY = Math.max(-1, Math.min(1, Number(ny) || 0));
    }

    setExpression(expr, durationSec = 2.4) {
      const valid = new Set(["neutral", "happy", "focused", "alert"]);
      this._expression = valid.has(expr) ? expr : "neutral";
      this._expressionUntil =
        this._expression === "neutral" || durationSec <= 0
          ? 0
          : this._elapsed + Math.max(0.4, Number(durationSec) || 2.4);
    }

    _activeExpression() {
      if (
        this.status === "STOPPED" ||
        this.status === "STOPPED (MCP CUT)" ||
        this.status === "BLOCKED"
      ) {
        return "alert";
      }
      if (this._expression !== "neutral" && this._expressionUntil > 0 && this._elapsed > this._expressionUntil) {
        this._expression = "neutral";
        this._expressionUntil = 0;
      }
      if (this._expression !== "neutral") return this._expression;
      if (this.status === "THINKING") return "focused";
      return "neutral";
    }

    setActive(isActive) {
      if (this._destroyed) return;
      this.active = Boolean(isActive);
      if (this.active) {
        this._syncStageVisibility();
        this._startLoop();
      } else {
        this._stopLoop();
        this.smoothRms = 0;
        this.smoothTts = 0;
        this._currentFps = 0;
      }
    }

    setAvatarStyle(style) {
      if (this._destroyed) return;
      if (style === "mascot" || style === "orb" || style === "pngtuber") {
        this.avatarStyle = style;
        this._syncStageVisibility();
        if (this.active) {
          if (style === "pngtuber" && !this._hasAnyPng()) {
            this._stopLoop();
            this._emitMetrics(0);
          } else {
            this._startLoop();
            if (style !== "pngtuber") {
              this._renderCanvas(0.016);
            }
          }
        }
      }
    }

    setStatus(status) {
      this.status = status || "IDLE";
    }

    setRmsLevel(level) {
      this.targetRms = Math.max(0, Math.min(1, Number(level) || 0));
    }

    setTtsLevel(level) {
      this.targetTts = Math.max(0, Math.min(1, Number(level) || 0));
    }

    setAvatarStatus(states) {
      this.avatarStates = Object.assign(
        { idle: false, blink: false, talk: false, think: false },
        states || {}
      );
      this.avatarVersion += 1;
      this._currentPngKey = "";
      this._syncStageVisibility();
      if (this.active && this.avatarStyle === "pngtuber") {
        if (this._hasAnyPng()) this._startLoop();
        else {
          this._stopLoop();
          this._emitMetrics(0);
        }
      }
    }

    _syncStageVisibility() {
      const isPng = this.avatarStyle === "pngtuber";
      if (this.canvas) this.canvas.classList.toggle("hidden", isPng);
      if (this.pngStage) this.pngStage.classList.toggle("hidden", !isPng);
      if (isPng) this._updatePngTuberDom(0);
    }

    _avatarUrl(stateKey) {
      return `/api/avatar/${stateKey}?token=${encodeURIComponent(this.token)}&v=${this.avatarVersion}`;
    }

    _resolvePngState() {
      const s = this.avatarStates;
      const any = s.idle || s.blink || s.talk || s.think;
      if (!any) return null;

      if (this.smoothTts > 0.08 && s.talk) return "talk";
      if (this.status === "THINKING" && s.think) return "think";
      if (this.status === "IDLE" && this._blinkProgress > 0.55 && s.blink) return "blink";
      if (s.idle) return "idle";
      return s.talk ? "talk" : s.think ? "think" : "blink";
    }

    _updatePngTuberDom(dt) {
      if (!this.pngStage || !this.pngImg || !this.pngEmpty) return;
      const chosen = this._resolvePngState();
      if (!chosen) {
        this.pngImg.classList.add("hidden");
        this.pngEmpty.classList.remove("hidden");
        return;
      }

      this.pngEmpty.classList.add("hidden");
      this.pngImg.classList.remove("hidden");

      const urlKey = `${chosen}:${this.avatarVersion}`;
      if (this._currentPngKey !== urlKey) {
        this._currentPngKey = urlKey;
        this.pngImg.src = this._avatarUrl(chosen);
      }

      const pal = getPalette(this.status);
      const energy = Math.max(this.smoothTts, this.smoothRms);
      if (this.pngGlow) {
        const glowScale = 1 + energy * 0.24;
        this.pngGlow.style.background = `radial-gradient(circle, ${pal.glow} 0%, transparent 70%)`;
        this.pngGlow.style.transform = `scale(${glowScale.toFixed(3)})`;
      }

      if (this._reducedMotion) {
        this.pngImg.style.transform = "none";
        return;
      }

      const breathY = Math.sin(this._elapsed * 2.1) * 3.0;
      const talkBounce = this.smoothTts > 0.06 ? -this.smoothTts * 14.0 : 0;
      const squashX = 1 + this.smoothTts * 0.045;
      const squashY = 1 - this.smoothTts * 0.03 + (this.smoothTts > 0.06 ? 0.05 : 0);
      const tilt = this.status === "LISTENING" ? Math.sin(this._elapsed * 2.8) * 1.8 : 0;
      this.pngImg.style.transform =
        `translateY(${(breathY + talkBounce).toFixed(2)}px) ` +
        `scale(${squashX.toFixed(3)}, ${squashY.toFixed(3)}) ` +
        `rotate(${tilt.toFixed(2)}deg)`;
      void dt;
    }

    _updateBlink(dt) {
      if (this._blinkActive) {
        this._blinkProgress += dt * 11.5;
        if (this._blinkProgress >= 2.0) {
          this._blinkActive = false;
          this._blinkProgress = 0;
          if (this._doubleBlinkQueued) {
            this._doubleBlinkQueued = false;
            this._nextBlinkAt = this._elapsed + 0.14;
          } else {
            this._nextBlinkAt = this._elapsed + 2.5 + Math.random() * 2.5;
          }
        }
      } else if (this._elapsed >= this._nextBlinkAt) {
        this._blinkActive = true;
        this._blinkProgress = 0;
        this._doubleBlinkQueued = Math.random() < 0.18;
      }
    }

    _blinkClosedAmount() {
      if (!this._blinkActive) return 0;
      return this._blinkProgress <= 1.0 ? this._blinkProgress : 2.0 - this._blinkProgress;
    }

    _tick(now) {
      if (this._destroyed || !this.active || document.hidden) {
        this._rafId = null;
        return;
      }
      if (this.avatarStyle === "pngtuber" && !this._hasAnyPng()) {
        this._updatePngTuberDom(0);
        this._rafId = null;
        return;
      }
      const dt = Math.min(0.05, Math.max(0.001, (now - this._lastTime) / 1000));
      this._lastTime = now;
      this._elapsed += dt;
      this._fpsFrames += 1;
      const sinceReport = now - this._fpsLastReport;
      if (sinceReport >= 500) {
        this._currentFps = (this._fpsFrames * 1000) / sinceReport;
        this._fpsFrames = 0;
        this._fpsLastReport = now;
        this._emitMetrics(this._currentFps);
      }

      // Smooth cursor eye tracking
      this._pointerX += (this._pointerTargetX - this._pointerX) * Math.min(1, dt * 7);
      this._pointerY += (this._pointerTargetY - this._pointerY) * Math.min(1, dt * 7);

      // Spring-damped audio smoothing (fast attack, smooth release)
      const rmsRate = this.targetRms > this.smoothRms ? 18 : 10;
      const ttsRate = this.targetTts > this.smoothTts ? 22 : 12;
      this.smoothRms += (this.targetRms - this.smoothRms) * Math.min(1, dt * rmsRate);
      this.smoothTts += (this.targetTts - this.smoothTts) * Math.min(1, dt * ttsRate);
      if (this.smoothRms < 0.002) this.smoothRms = 0;
      if (this.smoothTts < 0.002) this.smoothTts = 0;

      this._updateBlink(dt);

      if (this.avatarStyle === "pngtuber") {
        this._updatePngTuberDom(dt);
      } else {
        this._renderCanvas(dt);
      }

      this._rafId = requestAnimationFrame((next) => this._tick(next));
    }

    _ensureCanvasDpi() {
      const canvas = this.canvas;
      if (!canvas) return null;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const cssW = canvas.clientWidth || 360;
      const cssH = canvas.clientHeight || 360;
      const targetW = Math.round(cssW * dpr);
      const targetH = Math.round(cssH * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { ctx, w: cssW, h: cssH };
    }

    _renderCanvas(dt) {
      const setup = this._ensureCanvasDpi();
      if (!setup) return;
      const { ctx, w, h } = setup;
      ctx.clearRect(0, 0, w, h);

      this._drawBackgroundParticles(ctx, w, h, dt);
      if (this.avatarStyle === "orb") {
        this._drawShadowOrb(ctx, w, h, dt);
      } else {
        this._drawMascot(ctx, w, h, dt);
      }
    }

    _drawBackgroundParticles(ctx, w, h, dt) {
      if (this._reducedMotion) return;
      const pal = getPalette(this.status);
      const energy = Math.max(this.smoothRms, this.smoothTts);
      const boost = 1 + energy * 3.2;
      for (const p of this._bgParticles) {
        p.x = (p.x + p.vx * dt * boost + 1) % 1;
        p.y = (p.y + p.vy * dt * boost + 1) % 1;
        ctx.fillStyle = pal.secondary;
        ctx.globalAlpha = Math.min(0.85, p.alpha + energy * 0.35);
        ctx.beginPath();
        ctx.arc(p.x * w, p.y * h, p.size * (1 + energy * 0.55), 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }

    _drawRoundedRect(ctx, x, y, w, h, r) {
      const radius = Math.min(r, w / 2, h / 2);
      ctx.beginPath();
      ctx.moveTo(x + radius, y);
      ctx.arcTo(x + w, y, x + w, y + h, radius);
      ctx.arcTo(x + w, y + h, x, y + h, radius);
      ctx.arcTo(x, y + h, x, y, radius);
      ctx.arcTo(x, y, x + w, y, radius);
      ctx.closePath();
    }

    _drawMascot(ctx, w, h, dt) {
      void dt;
      const cx = w / 2;
      const cy = h / 2;
      const unit = Math.min(w, h) / 360;
      const pal = getPalette(this.status);
      const isHalted =
        this.status === "STOPPED" ||
        this.status === "STOPPED (MCP CUT)" ||
        this.status === "BLOCKED";
      const energy = Math.max(this.smoothRms, this.smoothTts);

      // 1. Reactive background halo rings (stronger during LISTENING / SPEAKING)
      const auraR = (118 + energy * 34) * unit;
      const auraGrad = ctx.createRadialGradient(cx, cy, 24 * unit, cx, cy, auraR);
      auraGrad.addColorStop(0, pal.glow);
      auraGrad.addColorStop(1, "rgba(13, 17, 23, 0)");
      ctx.fillStyle = auraGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, auraR, 0, Math.PI * 2);
      ctx.fill();

      if (this.status === "LISTENING" || this.smoothTts > 0.05) {
        const ringCount = 2;
        for (let i = 0; i < ringCount; i++) {
          const phase = (this._elapsed * (0.75 + energy * 0.6) + i * 0.5) % 1;
          const r = (92 + phase * (54 + energy * 24)) * unit;
          ctx.strokeStyle = pal.primary;
          ctx.globalAlpha = (1 - phase) * (0.28 + energy * 0.35);
          ctx.lineWidth = (2.2 - phase) * unit;
          ctx.beginPath();
          ctx.arc(cx, cy, r, 0, Math.PI * 2);
          ctx.stroke();
        }
        ctx.globalAlpha = 1;
      }

      // 2. Orbiting thinking particles
      if (this.status === "THINKING" && !this._reducedMotion) {
        for (let i = 0; i < 3; i++) {
          const ang = this._elapsed * 2.2 + (i * Math.PI * 2) / 3;
          const px = cx + Math.cos(ang) * 116 * unit;
          const py = cy + Math.sin(ang) * 44 * unit - 18 * unit;
          ctx.fillStyle = pal.secondary;
          ctx.globalAlpha = 0.78;
          ctx.beginPath();
          ctx.arc(px, py, 4.5 * unit, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
      }

      // 3. Companion body transform (breathing float + attentive tilt + talk bounce)
      const floatY = this._reducedMotion ? 0 : Math.sin(this._elapsed * 2.1) * 4.5 * unit;
      const talkLift = this._reducedMotion ? 0 : -this.smoothTts * 8 * unit;
      const tiltRad = this._reducedMotion
        ? 0
        : this.status === "LISTENING"
        ? Math.sin(this._elapsed * 1.9) * 0.055 + 0.03
        : this.status === "THINKING"
        ? -0.04
        : 0;

      ctx.save();
      ctx.translate(cx, cy + floatY + talkLift);
      ctx.rotate(tiltRad);

      // Antenna stem + glowing acoustic crystal
      ctx.strokeStyle = "rgba(148, 163, 184, 0.5)";
      ctx.lineWidth = 3.5 * unit;
      ctx.beginPath();
      ctx.moveTo(0, -76 * unit);
      ctx.lineTo(0, -104 * unit);
      ctx.stroke();

      ctx.fillStyle = pal.primary;
      ctx.shadowColor = pal.primary;
      ctx.shadowBlur = (12 + energy * 16) * unit;
      ctx.beginPath();
      ctx.arc(0, -109 * unit, (7.5 + energy * 3.5) * unit, 0, Math.PI * 2);
      ctx.fill();
      ctx.shadowBlur = 0;

      // Side ear-pods reacting to audio energy
      const earGlow = 0.45 + energy * 0.55;
      for (const side of [-1, 1]) {
        this._drawRoundedRect(ctx, side * 88 * unit - 11 * unit, -22 * unit, 22 * unit, 48 * unit, 10 * unit);
        ctx.fillStyle = "#161d2e";
        ctx.fill();
        ctx.strokeStyle = pal.primary;
        ctx.globalAlpha = earGlow;
        ctx.lineWidth = 2 * unit;
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      // Main obsidian chassis head
      const headGrad = ctx.createLinearGradient(0, -82 * unit, 0, 82 * unit);
      headGrad.addColorStop(0, "#1c2438");
      headGrad.addColorStop(1, "#0d1117");
      this._drawRoundedRect(ctx, -84 * unit, -78 * unit, 168 * unit, 152 * unit, 48 * unit);
      ctx.fillStyle = headGrad;
      ctx.fill();
      ctx.strokeStyle = pal.primary;
      ctx.lineWidth = 2.6 * unit;
      ctx.shadowColor = pal.primary;
      ctx.shadowBlur = (10 + energy * 14) * unit;
      ctx.stroke();
      ctx.shadowBlur = 0;

      // Inner dark glass visor faceplate
      this._drawRoundedRect(ctx, -66 * unit, -52 * unit, 132 * unit, 102 * unit, 30 * unit);
      ctx.fillStyle = "#080b12";
      ctx.fill();
      ctx.strokeStyle = "rgba(148, 163, 184, 0.16)";
      ctx.lineWidth = 1.2 * unit;
      ctx.stroke();

      // Eyes (Mascot v2: cursor tracking + happy/focused/alert expressions)
      const expr = this._activeExpression();
      const canTrackPointer =
        !this._reducedMotion && (this.status === "IDLE" || this.status === "LISTENING");
      const glanceX =
        this.status === "THINKING" && !this._reducedMotion
          ? Math.sin(this._elapsed * 1.4) * 9 * unit
          : canTrackPointer
          ? this._pointerX * 7.5 * unit
          : 0;
      const glanceY =
        this.status === "THINKING"
          ? -6 * unit
          : canTrackPointer
          ? this._pointerY * 5.0 * unit
          : 0;
      const blinkAmt = isHalted || expr === "happy" ? 0 : this._blinkClosedAmount();
      const eyeOpenScale = Math.max(0.08, 1 - blinkAmt);

      if (expr === "focused" && !this._reducedMotion) {
        const scanY = -44 * unit + ((this._elapsed * 58) % 88) * unit;
        ctx.strokeStyle = pal.primary;
        ctx.globalAlpha = 0.22;
        ctx.lineWidth = 2 * unit;
        ctx.beginPath();
        ctx.moveTo(-58 * unit, scanY);
        ctx.lineTo(58 * unit, scanY);
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      for (const side of [-1, 1]) {
        const ex = side * 28 * unit + glanceX;
        const ey = -12 * unit + glanceY;
        ctx.save();
        ctx.translate(ex, ey);
        if (isHalted) {
          // Crisp startled X halt eyes
          ctx.strokeStyle = pal.primary;
          ctx.lineWidth = 4.2 * unit;
          ctx.lineCap = "round";
          ctx.shadowColor = pal.primary;
          ctx.shadowBlur = 10 * unit;
          ctx.beginPath();
          ctx.moveTo(-9 * unit, -9 * unit);
          ctx.lineTo(9 * unit, 9 * unit);
          ctx.moveTo(9 * unit, -9 * unit);
          ctx.lineTo(-9 * unit, 9 * unit);
          ctx.stroke();
        } else if (expr === "happy") {
          // Warm joyful crescent eyes on completion
          ctx.strokeStyle = "#4ade80";
          ctx.lineWidth = 4.0 * unit;
          ctx.lineCap = "round";
          ctx.shadowColor = "#22c55e";
          ctx.shadowBlur = 12 * unit;
          ctx.beginPath();
          ctx.arc(0, 3 * unit, 10 * unit, 1.15 * Math.PI, 1.85 * Math.PI);
          ctx.stroke();
        } else if (expr === "alert") {
          // Alert widened eyes + warning ring
          ctx.strokeStyle = "#f59e0b";
          ctx.fillStyle = "#fde68a";
          ctx.lineWidth = 2.6 * unit;
          ctx.shadowColor = "#f59e0b";
          ctx.shadowBlur = 14 * unit;
          ctx.beginPath();
          ctx.arc(0, 0, 11.5 * unit, 0, Math.PI * 2);
          ctx.stroke();
          ctx.beginPath();
          ctx.arc(0, 0, 4.5 * unit, 0, Math.PI * 2);
          ctx.fill();
        } else {
          const eyeW = (expr === "focused" ? 21 : 18) * unit;
          const baseH = expr === "focused" ? 13 : this.status === "LISTENING" ? 26 : 22;
          const eyeH = baseH * unit * eyeOpenScale;
          this._drawRoundedRect(ctx, -eyeW / 2, -eyeH / 2, eyeW, eyeH, 9 * unit);
          ctx.fillStyle = pal.secondary;
          ctx.shadowColor = pal.primary;
          ctx.shadowBlur = 12 * unit;
          ctx.fill();
          ctx.shadowBlur = 0;
          if (eyeOpenScale > 0.45) {
            ctx.fillStyle = "#ffffff";
            ctx.globalAlpha = 0.85;
            ctx.beginPath();
            ctx.arc(-3 * unit, -eyeH * 0.22, 3 * unit, 0, Math.PI * 2);
            ctx.fill();
            ctx.globalAlpha = 1;
          }
        }
        ctx.restore();
      }

      // Mouth — smooth 4-stage lip-sync driven by ttsLevel
      const my = 24 * unit;
      ctx.strokeStyle = pal.secondary;
      ctx.fillStyle = pal.primary;
      ctx.shadowColor = pal.primary;
      ctx.shadowBlur = (8 + this.smoothTts * 12) * unit;
      ctx.lineCap = "round";

      if (isHalted) {
        ctx.lineWidth = 3.2 * unit;
        ctx.beginPath();
        ctx.moveTo(-14 * unit, my + 2 * unit);
        ctx.lineTo(14 * unit, my + 2 * unit);
        ctx.stroke();
      } else if (this.smoothTts < 0.08) {
        // Stage 0: Gentle idle/listening smile
        ctx.lineWidth = 3.2 * unit;
        ctx.beginPath();
        ctx.arc(0, my - 5 * unit, 14 * unit, 0.2 * Math.PI, 0.8 * Math.PI);
        ctx.stroke();
      } else if (this.smoothTts < 0.24) {
        // Stage 1: Slight open syllable
        this._drawRoundedRect(ctx, -11 * unit, my - 4 * unit, 22 * unit, 9 * unit, 5 * unit);
        ctx.fill();
      } else if (this.smoothTts < 0.5) {
        // Stage 2: Medium rounded vocalization
        const mh = (12 + (this.smoothTts - 0.24) * 26) * unit;
        this._drawRoundedRect(ctx, -15 * unit, my - mh / 2, 30 * unit, mh, 10 * unit);
        ctx.fill();
        ctx.fillStyle = "#f5d0fe";
        ctx.globalAlpha = 0.45;
        this._drawRoundedRect(ctx, -8 * unit, my - mh * 0.25, 16 * unit, mh * 0.45, 5 * unit);
        ctx.fill();
        ctx.globalAlpha = 1;
      } else {
        // Stage 3: Wide expressive vowel peak
        const mw = (34 + (this.smoothTts - 0.5) * 14) * unit;
        const mh = (20 + (this.smoothTts - 0.5) * 14) * unit;
        this._drawRoundedRect(ctx, -mw / 2, my - mh / 2, mw, mh, 12 * unit);
        ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.globalAlpha = 0.5;
        this._drawRoundedRect(ctx, -mw * 0.26, my - mh * 0.22, mw * 0.52, mh * 0.42, 6 * unit);
        ctx.fill();
        ctx.globalAlpha = 1;
      }

      ctx.shadowBlur = 0;
      ctx.restore();
    }

    _drawShadowOrb(ctx, w, h, dt) {
      const cx = w / 2;
      const cy = h / 2;
      const baseR = Math.min(w, h) * 0.27;
      const pal = getPalette(this.status);
      const energy = Math.max(this.smoothRms, this.smoothTts);

      // Ambient outer radial nebula
      const outerR = baseR * (1.85 + energy * 0.45);
      const outerGrad = ctx.createRadialGradient(cx, cy, baseR * 0.2, cx, cy, outerR);
      outerGrad.addColorStop(0, pal.glow);
      outerGrad.addColorStop(0.55, "rgba(123, 44, 191, 0.14)");
      outerGrad.addColorStop(1, "rgba(13, 17, 23, 0)");
      ctx.fillStyle = outerGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, outerR, 0, Math.PI * 2);
      ctx.fill();

      // 3 organic harmonic wave rings reacting to RMS + TTS levels
      const layers = [
        { k: 3, amp: 5 + energy * 24, speed: 1.9, alpha: 0.65, width: 2.4, color: pal.primary },
        { k: 5, amp: 3.5 + energy * 18, speed: -2.6, alpha: 0.48, width: 1.8, color: pal.secondary },
        { k: 7, amp: 2.5 + energy * 14, speed: 3.3, alpha: 0.34, width: 1.4, color: "#ffffff" },
      ];
      const steps = 96;
      for (const layer of layers) {
        const amp = this._reducedMotion ? 2 : layer.amp;
        ctx.beginPath();
        for (let i = 0; i <= steps; i++) {
          const theta = (i / steps) * Math.PI * 2;
          const wave =
            Math.sin(theta * layer.k + this._elapsed * layer.speed) * amp +
            Math.cos(theta * (layer.k - 1) - this._elapsed * layer.speed * 0.7) * (amp * 0.45);
          const r = baseR * (1.02 + energy * 0.14) + wave;
          const px = cx + Math.cos(theta) * r;
          const py = cy + Math.sin(theta) * r;
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.closePath();
        ctx.strokeStyle = layer.color;
        ctx.globalAlpha = layer.alpha;
        ctx.lineWidth = layer.width;
        ctx.stroke();
      }
      ctx.globalAlpha = 1;

      // Volumetric Shadow Core
      const coreR = baseR * (0.86 + energy * 0.16);
      const coreGrad = ctx.createRadialGradient(
        cx - coreR * 0.28,
        cy - coreR * 0.28,
        coreR * 0.08,
        cx,
        cy,
        coreR
      );
      coreGrad.addColorStop(0, pal.secondary);
      coreGrad.addColorStop(0.38, pal.primary);
      coreGrad.addColorStop(0.82, "#1e1b4b");
      coreGrad.addColorStop(1, "#090d16");
      ctx.fillStyle = coreGrad;
      ctx.shadowColor = pal.primary;
      ctx.shadowBlur = 22 + energy * 28;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();
      ctx.shadowBlur = 0;

      // Orbiting luminous sparks
      if (!this._reducedMotion) {
        for (const p of this._particles) {
          p.angle += p.speed * dt * (1 + energy * 2.2);
          const pr = baseR * (p.radius * 1.6 + energy * 0.35);
          const px = cx + Math.cos(p.angle) * pr;
          const py = cy + Math.sin(p.angle) * pr * 0.85;
          ctx.fillStyle = pal.secondary;
          ctx.globalAlpha = 0.45 + energy * 0.45;
          ctx.beginPath();
          ctx.arc(px, py, p.size, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
      }
    }
  }

  window.AgyCallStage = CallStageController;
})();
