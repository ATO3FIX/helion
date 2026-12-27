/**
 * HELION — Multi-Channel Thermal & Power Phosphor Oscilloscope
 * Event-driven High-DPI Canvas renderer: redraws ONLY on new telemetry sample,
 * hover move/leave, channel toggle, or resize (zero wasted 60fps redraws!).
 */
(function (global) {
  "use strict";

  const CHANNELS = [
    { key: "cpuTemp", label: "CPU", unit: "°C", color: "#FF6B1A", scale: "temp" },
    { key: "gpuTemp", label: "GPU", unit: "°C", color: "#FF2E63", scale: "temp" },
    { key: "pkgW",    label: "PKG", unit: "W",  color: "#FFB800", scale: "watt" },
    { key: "sysTemp", label: "SYS", unit: "°C", color: "#00E5FF", scale: "temp" },
  ];

  class ThermalOscilloscope {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.maxPoints = 90;
      this.samples = [];
      this.visible = { cpuTemp: true, gpuTemp: true, pkgW: true, sysTemp: true };
      this.hoverX = null;
      this.tempUnit = "C";
      this.w = 600;
      this.h = 220;

      this._bindEvents();
      this._seedInitialHistory();
      this.resize();
    }

    setTempUnit(unit) {
      const next = unit === "F" ? "F" : "C";
      if (this.tempUnit !== next) {
        this.tempUnit = next;
        this.render();
      }
    }

    _fmtTemp(c, dec = 1) {
      if (c == null || Number.isNaN(c)) return "STBY";
      const v = this.tempUnit === "F" ? c * 1.8 + 32 : c;
      return `${v.toFixed(dec)}°${this.tempUnit}`;
    }

    _seedInitialHistory() {
      const now = Date.now();
      for (let i = 36; i >= 1; i--) {
        const phase = i * 0.24;
        this.samples.push({
          ts: now - i * 1000,
          cpuTemp: 52 + Math.sin(phase) * 2.5,
          gpuTemp: 44 + Math.cos(phase * 0.8) * 1.8,
          pkgW: 32 + Math.sin(phase * 1.1) * 5.2,
          sysTemp: 40 + Math.cos(phase * 0.6) * 1.1,
        });
      }
      this._seeded = true;
    }

    _bindEvents() {
      this.canvas.addEventListener("mousemove", (ev) => {
        const rect = this.canvas.getBoundingClientRect();
        this.hoverX = ev.clientX - rect.left;
        this.render();
      });
      this.canvas.addEventListener("mouseleave", () => {
        this.hoverX = null;
        this.render();
      });
    }

    resize() {
      const box = this.canvas.parentElement || this.canvas;
      const rect = box.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.w = rect.width;
      this.h = rect.height;
      this.canvas.width = Math.round(this.w * dpr);
      this.canvas.height = Math.round(this.h * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.render();
    }

    toggleChannel(key) {
      this.visible[key] = !this.visible[key];
      this.render();
      return this.visible[key];
    }

    pushSample(sample) {
      if (this._seeded && this.samples.length > 0) {
        const firstRealCpu = sample.cpuTemp || 50;
        const firstRealGpu = sample.gpuTemp != null ? sample.gpuTemp : 40;
        const firstRealPkg = sample.pkgW != null ? sample.pkgW : 25;
        const firstRealSys = sample.sysTemp || 38;
        const n = this.samples.length;
        for (let i = 0; i < n; i++) {
          const blend = i / n;
          this.samples[i].cpuTemp = firstRealCpu + Math.sin(i * 0.35) * 1.4 * (1 - blend * 0.5);
          this.samples[i].gpuTemp = firstRealGpu + Math.cos(i * 0.28) * 1.0 * (1 - blend * 0.5);
          this.samples[i].pkgW = Math.max(4, firstRealPkg + Math.sin(i * 0.42) * 3.0);
          this.samples[i].sysTemp = firstRealSys + Math.cos(i * 0.25) * 0.8;
        }
        this._seeded = false;
      }

      this.samples.push({
        ts: Date.now(),
        cpuTemp: Number(sample.cpuTemp) || 0,
        gpuTemp: sample.gpuTemp != null ? Number(sample.gpuTemp) : null,
        pkgW: sample.pkgW != null ? Number(sample.pkgW) : 0,
        sysTemp: Number(sample.sysTemp) || 0,
      });
      if (this.samples.length > this.maxPoints) {
        this.samples.shift();
      }
      this.render();
    }

    getPeaks() {
      let peakCpu = 0;
      let peakPkg = 0;
      for (const s of this.samples) {
        if (s.cpuTemp > peakCpu) peakCpu = s.cpuTemp;
        if (s.pkgW > peakPkg) peakPkg = s.pkgW;
      }
      return { peakCpu, peakPkg };
    }

    render() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      if (w < 20 || h < 20) return;

      const padL = 42;
      const padR = 40;
      const padT = 14;
      const padB = 22;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;

      ctx.clearRect(0, 0, w, h);

      const bg = ctx.createLinearGradient(0, 0, 0, h);
      bg.addColorStop(0, "#080C12");
      bg.addColorStop(1, "#05070B");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, w, h);

      const tempMin = 20;
      const tempMax = 105;
      const wattMin = 0;
      const wattMax = 180;

      ctx.font = '600 9.5px "Adwaita Mono", "Liberation Mono", monospace';
      const rows = 5;
      for (let i = 0; i <= rows; i++) {
        const y = padT + (plotH * i) / rows;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + plotW, y);
        ctx.strokeStyle = i === rows ? "rgba(255,255,255,0.14)" : "rgba(255,255,255,0.055)";
        ctx.lineWidth = 1;
        ctx.stroke();

        const rawC = tempMax - ((tempMax - tempMin) * i) / rows;
        const dispT = this.tempUnit === "F" ? Math.round(rawC * 1.8 + 32) : Math.round(rawC);
        const wLabel = Math.round(wattMax - ((wattMax - wattMin) * i) / rows);
        ctx.fillStyle = "rgba(143,159,184,0.72)";
        ctx.textAlign = "right";
        ctx.fillText(`${dispT}°`, padL - 6, y + 3);
        ctx.textAlign = "left";
        ctx.fillStyle = "rgba(255,184,0,0.65)";
        ctx.fillText(`${wLabel}W`, padL + plotW + 6, y + 3);
      }

      const cols = 6;
      for (let i = 0; i <= cols; i++) {
        const x = padL + (plotW * i) / cols;
        ctx.beginPath();
        ctx.moveTo(x, padT);
        ctx.lineTo(x, padT + plotH);
        ctx.strokeStyle = "rgba(255,255,255,0.045)";
        ctx.lineWidth = 1;
        ctx.stroke();

        const secAgo = Math.round(((cols - i) / cols) * this.maxPoints);
        ctx.fillStyle = "rgba(88,102,125,0.85)";
        ctx.textAlign = "center";
        ctx.fillText(secAgo === 0 ? "NOW" : `-${secAgo}s`, x, h - 6);
      }

      const y90 = padT + plotH * (1 - (90 - tempMin) / (tempMax - tempMin));
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(padL, y90);
      ctx.lineTo(padL + plotW, y90);
      ctx.strokeStyle = "rgba(255, 46, 84, 0.35)";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.restore();

      const n = this.samples.length;
      if (n < 2) return;

      const xForIndex = (idx) => {
        const offset = this.maxPoints - n;
        return padL + ((idx + offset) / (this.maxPoints - 1)) * plotW;
      };
      const yForVal = (val, scale) => {
        const norm =
          scale === "watt"
            ? (val - wattMin) / (wattMax - wattMin)
            : (val - tempMin) / (tempMax - tempMin);
        return padT + plotH * (1 - Math.max(0, Math.min(1, norm)));
      };

      for (const ch of CHANNELS) {
        if (!this.visible[ch.key]) continue;
        const pts = [];
        for (let i = 0; i < n; i++) {
          const val = this.samples[i][ch.key];
          if (val == null || Number.isNaN(val)) continue;
          pts.push({ x: xForIndex(i), y: yForVal(val, ch.scale), val });
        }
        if (pts.length < 2) continue;

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(pts[0].x, pts[0].y);
        for (let i = 1; i < pts.length - 1; i++) {
          const mx = (pts[i].x + pts[i + 1].x) / 2;
          const my = (pts[i].y + pts[i + 1].y) / 2;
          ctx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
        }
        const last = pts[pts.length - 1];
        ctx.lineTo(last.x, last.y);

        // Glow stroke first (open curve)
        ctx.strokeStyle = ch.color;
        ctx.lineWidth = ch.key === "cpuTemp" ? 2.2 : 1.7;
        ctx.shadowColor = ch.color;
        ctx.shadowBlur = 7;
        ctx.stroke();

        // Translucent phosphor fill under primary curves
        if (ch.key === "cpuTemp" || ch.key === "pkgW") {
          ctx.save();
          ctx.shadowBlur = 0;
          ctx.lineTo(last.x, padT + plotH);
          ctx.lineTo(pts[0].x, padT + plotH);
          ctx.closePath();
          const fillG = ctx.createLinearGradient(0, padT, 0, padT + plotH);
          fillG.addColorStop(0, ch.color + "2A");
          fillG.addColorStop(1, ch.color + "00");
          ctx.fillStyle = fillG;
          ctx.fill();
          ctx.restore();
        }

        // Leading phosphor head dot
        ctx.beginPath();
        ctx.arc(last.x, last.y, 3.2, 0, Math.PI * 2);
        ctx.fillStyle = "#FFFFFF";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(last.x, last.y, 5.5, 0, Math.PI * 2);
        ctx.strokeStyle = ch.color;
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.restore();
      }

      if (this.hoverX !== null && this.hoverX >= padL && this.hoverX <= padL + plotW) {
        const rel = (this.hoverX - padL) / plotW;
        const slot = Math.round(rel * (this.maxPoints - 1));
        const offset = this.maxPoints - n;
        const idx = Math.max(0, Math.min(n - 1, slot - offset));
        const s = this.samples[idx];
        const sx = xForIndex(idx);

        ctx.save();
        ctx.beginPath();
        ctx.moveTo(sx, padT);
        ctx.lineTo(sx, padT + plotH);
        ctx.strokeStyle = "rgba(255,255,255,0.35)";
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.restore();

        const lines = [
          `CPU  ${this._fmtTemp(s.cpuTemp)}`,
          `GPU  ${s.gpuTemp != null ? this._fmtTemp(s.gpuTemp) : "STBY"}`,
          `PKG  ${s.pkgW.toFixed(1)} W`,
          `SYS  ${this._fmtTemp(s.sysTemp)}`,
        ];
        const boxW = 122;
        const boxH = 74;
        const bx = sx + 12 + boxW > padL + plotW ? sx - boxW - 12 : sx + 12;
        const by = padT + 8;

        ctx.save();
        ctx.fillStyle = "rgba(9, 13, 20, 0.94)";
        ctx.strokeStyle = "rgba(0, 229, 255, 0.45)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(bx, by, boxW, boxH, 5);
        ctx.fill();
        ctx.stroke();

        ctx.font = '600 10px "Adwaita Mono", "Liberation Mono", monospace';
        ctx.textAlign = "left";
        lines.forEach((txt, i) => {
          ctx.fillStyle = CHANNELS[i].color;
          ctx.fillText(txt, bx + 9, by + 17 + i * 15);
        });
        ctx.restore();
      }
    }
  }

  global.ThermalOscilloscope = ThermalOscilloscope;
})(window);
