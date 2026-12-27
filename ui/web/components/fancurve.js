/**
 * HELION — Interactive Dual Bezier Acoustic Fan Curve Editor
 * High-DPI Canvas graph with draggable glowing nodes, >90°C danger zone & live crosshair.
 */
(function (global) {
  "use strict";

  const PRESETS = {
    silent:   [[40, 15], [58, 25], [72, 42], [84, 65], [94, 95]],
    balanced: [[40, 22], [55, 36], [70, 58], [82, 82], [92, 100]],
    gaming:   [[38, 32], [52, 48], [66, 70], [78, 90], [88, 100]],
    cryo:     [[35, 55], [50, 72], [65, 88], [76, 100], [86, 100]],
  };

  class FanCurveEditor {
    constructor(canvas, onChange) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onChange = onChange;

      this.target = "cpu";
      this.curves = {
        cpu: PRESETS.balanced.map((p) => [...p]),
        gpu: [[40, 20], [55, 38], [68, 62], [78, 84], [87, 100]],
      };
      this.liveTemp = { cpu: 55, gpu: 48 };
      this.livePwm = { cpu: 40, gpu: 38 };

      this.minT = 30;
      this.maxT = 105;
      this.dragIdx = -1;
      this.hoverIdx = -1;
      this.w = 640;
      this.h = 260;
      this.pad = { l: 46, r: 22, t: 26, b: 32 };

      this._bindEvents();
      this.resize();
    }

    resize() {
      const rect = this.canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.w = rect.width;
      this.h = rect.height;
      this.canvas.width = Math.round(this.w * dpr);
      this.canvas.height = Math.round(this.h * dpr);
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.render();
    }

    setTarget(target) {
      this.target = target === "gpu" ? "gpu" : "cpu";
      this.dragIdx = -1;
      this.hoverIdx = -1;
      this.render();
    }

    setCurves(curves) {
      if (this.dragIdx !== -1) return; // Don't clobber active drag
      if (curves && Array.isArray(curves.cpu) && curves.cpu.length >= 2) {
        this.curves.cpu = curves.cpu.map((p) => [Number(p[0]), Number(p[1])]);
      }
      if (curves && Array.isArray(curves.gpu) && curves.gpu.length >= 2) {
        this.curves.gpu = curves.gpu.map((p) => [Number(p[0]), Number(p[1])]);
      }
      this.render();
    }

    applyPreset(name) {
      const p = PRESETS[name];
      if (!p) return;
      this.curves[this.target] = p.map((pt) => [...pt]);
      this.render();
      if (typeof this.onChange === "function") {
        this.onChange(this.target, this.getActivePoints());
      }
    }

    setLivePoint(cpuTemp, cpuPwm, gpuTemp, gpuPwm) {
      if (cpuTemp != null) this.liveTemp.cpu = Number(cpuTemp);
      if (cpuPwm != null) this.livePwm.cpu = Number(cpuPwm);
      if (gpuTemp != null) this.liveTemp.gpu = Number(gpuTemp);
      if (gpuPwm != null) this.livePwm.gpu = Number(gpuPwm);
    }

    getActivePoints() {
      return this.curves[this.target].map((p) => [Math.round(p[0]), Math.round(p[1])]);
    }

    _plotRect() {
      return {
        x: this.pad.l,
        y: this.pad.t,
        w: this.w - this.pad.l - this.pad.r,
        h: this.h - this.pad.t - this.pad.b,
      };
    }

    _toCanvas(temp, pwm) {
      const r = this._plotRect();
      const x = r.x + ((temp - this.minT) / (this.maxT - this.minT)) * r.w;
      const y = r.y + (1 - pwm / 100) * r.h;
      return { x, y };
    }

    _fromCanvas(cx, cy) {
      const r = this._plotRect();
      const temp = this.minT + ((cx - r.x) / r.w) * (this.maxT - this.minT);
      const pwm = (1 - (cy - r.y) / r.h) * 100;
      return {
        temp: Math.round(Math.max(this.minT, Math.min(this.maxT, temp))),
        pwm: Math.round(Math.max(0, Math.min(100, pwm))),
      };
    }

    _hitTest(mx, my) {
      const pts = this.curves[this.target];
      for (let i = 0; i < pts.length; i++) {
        const c = this._toCanvas(pts[i][0], pts[i][1]);
        if (Math.hypot(mx - c.x, my - c.y) <= 13) return i;
      }
      return -1;
    }

    _bindEvents() {
      const pos = (ev) => {
        const rect = this.canvas.getBoundingClientRect();
        return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
      };

      this.canvas.addEventListener("pointerdown", (ev) => {
        const p = pos(ev);
        const idx = this._hitTest(p.x, p.y);
        if (idx !== -1) {
          this.dragIdx = idx;
          this.canvas.setPointerCapture(ev.pointerId);
          this.render();
        }
      });

      this.canvas.addEventListener("pointermove", (ev) => {
        const p = pos(ev);
        if (this.dragIdx !== -1) {
          const pts = this.curves[this.target];
          const val = this._fromCanvas(p.x, p.y);
          // Enforce non-crossing horizontal temperature bounds
          const minX = this.dragIdx > 0 ? pts[this.dragIdx - 1][0] + 3 : this.minT + 2;
          const maxX =
            this.dragIdx < pts.length - 1 ? pts[this.dragIdx + 1][0] - 3 : this.maxT - 2;
          pts[this.dragIdx][0] = Math.max(minX, Math.min(maxX, val.temp));
          pts[this.dragIdx][1] = val.pwm;
          this.render();
          if (typeof this.onChange === "function") {
            this.onChange(this.target, this.getActivePoints(), false);
          }
        } else {
          const hit = this._hitTest(p.x, p.y);
          if (hit !== this.hoverIdx) {
            this.hoverIdx = hit;
            this.canvas.style.cursor = hit !== -1 ? "grab" : "crosshair";
            this.render();
          }
        }
      });

      const endDrag = () => {
        if (this.dragIdx !== -1) {
          this.dragIdx = -1;
          this.render();
          if (typeof this.onChange === "function") {
            this.onChange(this.target, this.getActivePoints(), true);
          }
        }
      };

      this.canvas.addEventListener("pointerup", endDrag);
      this.canvas.addEventListener("pointercancel", endDrag);
    }

    render(pulsePhase = 0) {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      if (w < 40 || h < 40) return;

      const r = this._plotRect();
      ctx.clearRect(0, 0, w, h);

      // Background
      ctx.fillStyle = "#06090D";
      ctx.fillRect(0, 0, w, h);

      // Danger thermal zone (>90°C)
      const x90 = this._toCanvas(90, 0).x;
      ctx.save();
      ctx.fillStyle = "rgba(255, 46, 84, 0.11)";
      ctx.fillRect(x90, r.y, r.x + r.w - x90, r.h);
      ctx.strokeStyle = "rgba(255, 46, 84, 0.45)";
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(x90, r.y);
      ctx.lineTo(x90, r.y + r.h);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(255, 118, 142, 0.78)";
      ctx.font = '700 9px "Adwaita Mono", monospace';
      ctx.textAlign = "center";
      ctx.fillText("THERMAL GUARD", (x90 + r.x + r.w) / 2, r.y + 13);
      ctx.fillText(">90°C", (x90 + r.x + r.w) / 2, r.y + 24);
      ctx.restore();

      // Grid lines + Axis labels
      ctx.font = '600 10px "Adwaita Mono", monospace';
      for (let pwm = 0; pwm <= 100; pwm += 20) {
        const y = this._toCanvas(this.minT, pwm).y;
        ctx.beginPath();
        ctx.moveTo(r.x, y);
        ctx.lineTo(r.x + r.w, y);
        ctx.strokeStyle = pwm === 0 ? "rgba(255,255,255,0.16)" : "rgba(255,255,255,0.06)";
        ctx.lineWidth = 1;
        ctx.stroke();

        ctx.fillStyle = "rgba(143, 159, 184, 0.78)";
        ctx.textAlign = "right";
        ctx.fillText(`${pwm}%`, r.x - 8, y + 3.5);
      }

      for (let t = 30; t <= 100; t += 10) {
        const x = this._toCanvas(t, 0).x;
        ctx.beginPath();
        ctx.moveTo(x, r.y);
        ctx.lineTo(x, r.y + r.h);
        ctx.strokeStyle = "rgba(255,255,255,0.055)";
        ctx.lineWidth = 1;
        ctx.stroke();

        ctx.fillStyle = "rgba(143, 159, 184, 0.78)";
        ctx.textAlign = "center";
        ctx.fillText(`${t}°C`, x, r.y + r.h + 17);
      }

      const cs = getComputedStyle(document.body);
      const themeAccent = (cs.getPropertyValue("--accent") || "#FF6B1A").trim();
      const themeCyan = (cs.getPropertyValue("--cyan") || "#00E5FF").trim();
      const accent = this.target === "cpu" ? themeAccent : themeCyan;
      const pts = this.curves[this.target];
      const cpts = pts.map((p) => this._toCanvas(p[0], p[1]));

      // Under-curve gradient fill
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(r.x, cpts[0].y);
      ctx.lineTo(cpts[0].x, cpts[0].y);
      for (let i = 0; i < cpts.length - 1; i++) {
        const p0 = cpts[i];
        const p1 = cpts[i + 1];
        const cxMid = (p0.x + p1.x) / 2;
        ctx.bezierCurveTo(cxMid, p0.y, cxMid, p1.y, p1.x, p1.y);
      }
      ctx.lineTo(r.x + r.w, cpts[cpts.length - 1].y);
      ctx.lineTo(r.x + r.w, r.y + r.h);
      ctx.lineTo(r.x, r.y + r.h);
      ctx.closePath();
      const fillG = ctx.createLinearGradient(0, r.y, 0, r.y + r.h);
      fillG.addColorStop(0, accent + "36");
      fillG.addColorStop(1, accent + "02");
      ctx.fillStyle = fillG;
      ctx.fill();
      ctx.restore();

      // Main glowing Bezier spline
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(r.x, cpts[0].y);
      ctx.lineTo(cpts[0].x, cpts[0].y);
      for (let i = 0; i < cpts.length - 1; i++) {
        const p0 = cpts[i];
        const p1 = cpts[i + 1];
        const cxMid = (p0.x + p1.x) / 2;
        ctx.bezierCurveTo(cxMid, p0.y, cxMid, p1.y, p1.x, p1.y);
      }
      ctx.lineTo(r.x + r.w, cpts[cpts.length - 1].y);
      ctx.strokeStyle = accent;
      ctx.lineWidth = 2.6;
      ctx.shadowColor = accent;
      ctx.shadowBlur = 12;
      ctx.stroke();
      ctx.restore();

      // Live pulsing operating point crosshair
      const curT = this.liveTemp[this.target];
      const curP = this.livePwm[this.target];
      const livePos = this._toCanvas(
        Math.max(this.minT, Math.min(this.maxT, curT)),
        Math.max(0, Math.min(100, curP))
      );

      ctx.save();
      ctx.strokeStyle = "rgba(16, 232, 138, 0.38)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(livePos.x, r.y);
      ctx.lineTo(livePos.x, r.y + r.h);
      ctx.moveTo(r.x, livePos.y);
      ctx.lineTo(r.x + r.w, livePos.y);
      ctx.stroke();
      ctx.setLineDash([]);

      const pulseR = 6 + Math.sin(pulsePhase * 4) * 2.5;
      ctx.beginPath();
      ctx.arc(livePos.x, livePos.y, pulseR, 0, Math.PI * 2);
      ctx.strokeStyle = "#10E88A";
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(livePos.x, livePos.y, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = "#10E88A";
      ctx.fill();

      ctx.fillStyle = "#10E88A";
      ctx.font = '700 10px "Adwaita Mono", monospace';
      ctx.textAlign = "left";
      ctx.fillText(
        `LIVE ${curT.toFixed(0)}°C / ${Math.round(curP)}%`,
        Math.min(livePos.x + 10, r.x + r.w - 110),
        Math.max(r.y + 14, livePos.y - 8)
      );
      ctx.restore();

      // Draggable control nodes
      cpts.forEach((c, i) => {
        const active = i === this.dragIdx || i === this.hoverIdx;
        ctx.save();
        if (active) {
          ctx.beginPath();
          ctx.arc(c.x, c.y, 13, 0, Math.PI * 2);
          ctx.fillStyle = accent + "2B";
          ctx.fill();
        }
        ctx.beginPath();
        ctx.arc(c.x, c.y, active ? 7.5 : 6, 0, Math.PI * 2);
        ctx.fillStyle = "#0B1018";
        ctx.fill();
        ctx.lineWidth = 2.4;
        ctx.strokeStyle = active ? "#FFFFFF" : accent;
        ctx.shadowColor = accent;
        ctx.shadowBlur = active ? 14 : 7;
        ctx.stroke();

        // Node coordinate pill
        ctx.shadowBlur = 0;
        ctx.font = '700 9.5px "Adwaita Mono", monospace';
        ctx.fillStyle = active ? "#FFFFFF" : "#D6E2F5";
        ctx.textAlign = "center";
        ctx.fillText(`${pts[i][0]}°/${pts[i][1]}%`, c.x, c.y - 12);
        ctx.restore();
      });
    }
  }

  global.FanCurveEditor = FanCurveEditor;
})(window);
