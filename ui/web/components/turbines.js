/**
 * HELION — True Zero-Stutter GPU-Composited WAAPI AeroBlade Turbine Gauge
 * Fixes poll stutter 100%:
 *   1. ZERO setInterval / _easeTimer mutations (no synchronous .playbackRate jumps).
 *   2. ±150 RPM hysteresis deadband: minor EC RPM jitter (±25 RPM) leaves the GPU
 *      compositor WAAPI animation completely untouched!
 *   3. Genuine speed transitions (>=150 RPM or 0 <-> >0) commit ONCE via
 *      `updatePlaybackRate(rate)` (fallback `.playbackRate = rate`) with zero phase jump.
 *   4. Housing + outer arc redraw deadband >= 2%.
 *   5. Independent live RPM velocity per fan (CPU RPM vs GPU RPM).
 */
(function (global) {
  "use strict";

  class TurbineGauge {
    constructor(housingCanvas, rotorCanvas, opts = {}) {
      this.canvas = housingCanvas;
      this.ctx = housingCanvas.getContext("2d");
      this.rotorCanvas = rotorCanvas;
      this.rotorCtx = rotorCanvas ? rotorCanvas.getContext("2d") : null;

      this.accent = opts.accent || "#FF6B1A";
      this.secondary = opts.secondary || "#00E5FF";

      this.targetRpm = 0;
      this.targetPwm = 0;
      this._committedRpm = -1;
      this._committedRate = -1;
      this.lastDrawnPct = -1;
      this.telemetryAvailable = true;
      this.animMode = "smooth";

      this._anim = null;
      this._dpr = 1;
      this.w = 146;
      this.h = 146;

      this._initWaapi();
      this._resize();
    }

    _readThemeColors() {
      const cs = getComputedStyle(document.body);
      const a = (cs.getPropertyValue("--accent") || "").trim();
      const s = (cs.getPropertyValue("--cyan") || "").trim();
      if (a) this.accent = a;
      if (s) this.secondary = s;
    }

    _initWaapi() {
      if (!this.rotorCanvas || typeof this.rotorCanvas.animate !== "function") return;
      try {
        this._anim = this.rotorCanvas.animate(
          [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }],
          { duration: 1000, iterations: Infinity, easing: "linear" }
        );
        if (typeof this._anim.updatePlaybackRate === "function") {
          this._anim.updatePlaybackRate(0);
        } else {
          this._anim.playbackRate = 0;
        }
        this._committedRate = 0;
      } catch (_) {
        this._anim = null;
      }
    }

    _resize(force = false) {
      this._readThemeColors();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cssW = this.canvas.clientWidth || 146;
      const cssH = this.canvas.clientHeight || 146;
      if (!force && this._built && this.w === cssW && this.h === cssH && this._dpr === dpr) {
        return;
      }
      this._dpr = dpr;
      this.w = cssW;
      this.h = cssH;
      const pxW = Math.round(cssW * dpr);
      const pxH = Math.round(cssH * dpr);

      this.canvas.width = pxW;
      this.canvas.height = pxH;
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      if (this.rotorCanvas && this.rotorCtx) {
        this.rotorCanvas.width = pxW;
        this.rotorCanvas.height = pxH;
        this.rotorCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
        this._prerenderRotor();
      }

      this._built = true;
      this.lastDrawnPct = -1;
      this._drawHousingAndArc();
    }

    refreshTheme() {
      this._resize(true);
    }

    setAnimationMode(mode) {
      const next = mode || "smooth";
      if (this.animMode !== next) {
        this.animMode = next;
        this._committedRpm = -1; // Force clean rate commit for new mode
        this._commitPlaybackRate();
      }
    }

    _prerenderRotor() {
      const ctx = this.rotorCtx;
      if (!ctx) return;
      const w = this.w;
      const h = this.h;
      const cx = w / 2;
      const cy = h / 2;
      const rOuter = Math.min(w, h) * 0.46;
      const rRing = rOuter - 7;
      const rBlade = rRing - 6;

      ctx.clearRect(0, 0, w, h);
      ctx.save();
      ctx.translate(cx, cy);

      const blades = 9;
      for (let i = 0; i < blades; i++) {
        ctx.save();
        ctx.rotate((i / blades) * Math.PI * 2);

        const bladeGrad = ctx.createLinearGradient(0, -10, rBlade, 8);
        bladeGrad.addColorStop(0, "#1D2636");
        bladeGrad.addColorStop(0.55, "#3E4C63");
        bladeGrad.addColorStop(1, "#6C7D98");

        ctx.beginPath();
        ctx.moveTo(10, -2.5);
        ctx.quadraticCurveTo(rBlade * 0.56, -13, rBlade, -2);
        ctx.quadraticCurveTo(rBlade * 0.78, 5, rBlade * 0.55, 6.5);
        ctx.quadraticCurveTo(rBlade * 0.25, 4, 10, 3);
        ctx.closePath();
        ctx.fillStyle = bladeGrad;
        ctx.fill();
        ctx.strokeStyle = "rgba(255,255,255,0.16)";
        ctx.lineWidth = 0.7;
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(rBlade * 0.68, -6.2);
        ctx.lineTo(rBlade * 0.96, -2.2);
        ctx.strokeStyle = this.secondary + "6B";
        ctx.lineWidth = 1.1;
        ctx.stroke();

        ctx.restore();
      }

      const hubGrad = ctx.createRadialGradient(-4, -4, 2, 0, 0, 15);
      hubGrad.addColorStop(0, "#50607A");
      hubGrad.addColorStop(0.55, "#1E2736");
      hubGrad.addColorStop(1, "#0B1018");
      ctx.beginPath();
      ctx.arc(0, 0, 14.5, 0, Math.PI * 2);
      ctx.fillStyle = hubGrad;
      ctx.fill();
      ctx.lineWidth = 1.3;
      ctx.strokeStyle = "rgba(255,255,255,0.28)";
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(0, -11);
      ctx.lineTo(0, -5);
      ctx.strokeStyle = this.accent;
      ctx.lineWidth = 2;
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(0, 0, 5.2, 0, Math.PI * 2);
      ctx.fillStyle = this.secondary + "35";
      ctx.fill();
      ctx.beginPath();
      ctx.arc(0, 0, 3.0, 0, Math.PI * 2);
      ctx.fillStyle = this.secondary;
      ctx.fill();

      ctx.restore();
    }

    _drawHousingAndArc() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      const cx = w / 2;
      const cy = h / 2;
      const rOuter = Math.min(w, h) * 0.46;
      const rRing = rOuter - 7;

      const pct = this.telemetryAvailable
        ? Math.max(0, Math.min(100, this.targetRpm > 0 ? Math.round((this.targetRpm / 5800) * 100) : this.targetPwm))
        : Math.max(0, Math.min(100, Math.round(this.targetPwm)));

      // >= 2% deadband prevents redundant housing canvas redraws on minor EC jitter
      if (this.lastDrawnPct !== -1 && Math.abs(pct - this.lastDrawnPct) < 2) {
        return;
      }
      this.lastDrawnPct = pct;

      ctx.clearRect(0, 0, w, h);

      const housingGrad = ctx.createRadialGradient(cx, cy, 8, cx, cy, rOuter);
      housingGrad.addColorStop(0, "#141B29");
      housingGrad.addColorStop(0.7, "#0B1018");
      housingGrad.addColorStop(1, "#05070B");
      ctx.beginPath();
      ctx.arc(cx, cy, rOuter, 0, Math.PI * 2);
      ctx.fillStyle = housingGrad;
      ctx.fill();
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = "rgba(255,255,255,0.12)";
      ctx.stroke();

      for (let i = 0; i < 60; i++) {
        const a = (i / 60) * Math.PI * 2 - Math.PI / 2;
        const major = i % 5 === 0;
        const r1 = rOuter - (major ? 6.5 : 4.2);
        const r2 = rOuter - 1.5;
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
        ctx.lineTo(cx + Math.cos(a) * r2, cy + Math.sin(a) * r2);
        ctx.strokeStyle = major ? "rgba(255,255,255,0.28)" : "rgba(255,255,255,0.1)";
        ctx.lineWidth = major ? 1.2 : 0.8;
        ctx.stroke();
      }

      const startA = Math.PI * 0.75;
      const sweep = Math.PI * 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, rRing, startA, startA + sweep);
      ctx.strokeStyle = "rgba(255,255,255,0.075)";
      ctx.lineWidth = 3.5;
      ctx.lineCap = "round";
      ctx.stroke();

      const norm = pct / 100;
      if (norm > 0.01) {
        const endA = startA + sweep * norm;
        const arcColor = norm > 0.8 ? "#FF2E54" : norm > 0.52 ? this.accent : this.secondary;

        ctx.beginPath();
        ctx.arc(cx, cy, rRing, startA, endA);
        ctx.strokeStyle = arcColor + "38";
        ctx.lineWidth = 7;
        ctx.lineCap = "round";
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(cx, cy, rRing, startA, endA);
        ctx.strokeStyle = arcColor;
        ctx.lineWidth = 3.5;
        ctx.lineCap = "round";
        ctx.stroke();
      }
    }

    _commitPlaybackRate() {
      if (!this._anim) return;

      // ±150 RPM hysteresis deadband: never disturb compositor on normal EC ±25 RPM jitter!
      if (
        this.telemetryAvailable &&
        this.targetRpm > 0 &&
        this._committedRpm > 0 &&
        Math.abs(this.targetRpm - this._committedRpm) < 150
      ) {
        return;
      }

      let rate = 0;
      if (this.animMode === "reduced") {
        rate = 0;
      } else if (this.telemetryAvailable) {
        rate = this.targetRpm <= 0 ? 0 : Math.max(0.18, Math.min(6.5, this.targetRpm / 950));
      } else {
        rate = this.targetPwm <= 0 ? 0 : Math.max(0.18, Math.min(5.0, (this.targetPwm / 100) * 4.5));
      }

      if (this.animMode === "eco") {
        rate *= 0.65;
      }

      this._committedRpm = this.targetRpm;
      if (Math.abs(rate - this._committedRate) < 0.01) return;
      this._committedRate = rate;

      if (typeof this._anim.updatePlaybackRate === "function") {
        this._anim.updatePlaybackRate(rate);
      } else {
        this._anim.playbackRate = rate;
      }
    }

    setData(rpm, pwmPct, telemetryAvailable = true) {
      this.targetRpm = Math.max(0, Number(rpm) || 0);
      this.targetPwm = Math.max(0, Math.min(100, Number(pwmPct) || 0));
      this.telemetryAvailable = telemetryAvailable;
      this._drawHousingAndArc();
      this._commitPlaybackRate();
    }

    render() {
      this._drawHousingAndArc();
    }
  }

  global.TurbineGauge = TurbineGauge;
})(window);
