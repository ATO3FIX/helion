/**
 * HELION — MSI Afterburner-Style Interactive GPU Voltage/Frequency Curve Editor
 * High-DPI Canvas plotting Voltage (650–1150 mV) vs Core Frequency (300–3200 MHz),
 * with Factory Reference Curve, 14 draggable bins, Undervolt Flattening (Shift+L),
 * and live GPU Operating Crosshair.
 */
(function (global) {
  "use strict";

  const DEFAULT_FACTORY = [
    [700, 1185], [725, 1335], [750, 1485], [775, 1635],
    [800, 1785], [825, 1935], [850, 2085], [875, 2220],
    [900, 2340], [925, 2445], [950, 2535], [975, 2610],
    [1000, 2670], [1050, 2730],
  ];

  class GpuVfCurveEditor {
    constructor(canvas, onChange) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onChange = onChange;

      this.minMv = 650;
      this.maxMv = 1150;
      this.minMhz = 300;
      this.maxMhz = 3200;

      this.factoryPoints = DEFAULT_FACTORY.map((p) => [...p]);
      this.points = DEFAULT_FACTORY.map((p) => [...p]);
      this.offsetMhz = 0;
      this.flattenEnabled = false;
      this.flattenMv = null;
      this.flattenMhz = null;

      this.selectedIdx = 8; // 900 mV default selection
      this.dragIdx = -1;
      this.hoverIdx = -1;
      this.liveClockMhz = null;
      this.liveVoltageMv = null;

      this.w = 900;
      this.h = 230;
      this.pad = { l: 54, r: 22, t: 20, b: 30 };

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

    setCurveState(vf) {
      if (!vf || this.dragIdx !== -1) return;
      if (Array.isArray(vf.factory_points) && vf.factory_points.length >= 2) {
        this.factoryPoints = vf.factory_points.map((p) => [Number(p[0]), Number(p[1])]);
      }
      if (Array.isArray(vf.points) && vf.points.length >= 2) {
        this.points = vf.points.map((p) => [Number(p[0]), Number(p[1])]);
      }
      if (vf.offset_mhz != null) this.offsetMhz = Math.round(Number(vf.offset_mhz));
      this.flattenEnabled = Boolean(vf.flatten_enabled);
      this.flattenMv = vf.flatten_mv != null ? Number(vf.flatten_mv) : null;
      this.flattenMhz = vf.flatten_mhz != null ? Number(vf.flatten_mhz) : null;
      if (this.selectedIdx >= this.points.length) this.selectedIdx = this.points.length - 1;
      this.render();
    }

    setLiveOperating(clockMhz) {
      if (clockMhz == null || Number.isNaN(Number(clockMhz))) {
        this.liveClockMhz = null;
        this.liveVoltageMv = null;
      } else {
        this.liveClockMhz = Number(clockMhz);
        // Estimate voltage bin along active curve for operating crosshair
        let estMv = this.points[0][0];
        for (let i = 0; i < this.points.length; i++) {
          if (this.points[i][1] >= this.liveClockMhz) {
            estMv = this.points[i][0];
            break;
          }
          estMv = this.points[i][0];
        }
        this.liveVoltageMv = estMv;
      }
      this.render();
    }

    applyGlobalShift(offsetMhz) {
      const off = Math.max(-300, Math.min(350, Math.round(Number(offsetMhz) || 0)));
      this.offsetMhz = off;
      this.points = this.factoryPoints.map(([mv, mhz]) => {
        let nextMhz = Math.max(this.minMhz, Math.min(this.maxMhz, mhz + off));
        if (this.flattenEnabled && this.flattenMv != null && mv >= this.flattenMv && this.flattenMhz != null) {
          nextMhz = Math.min(nextMhz, this.flattenMhz);
        }
        return [mv, nextMhz];
      });
      this.render();
      this._emit();
    }

    flattenAtSelected() {
      const sel = this.points[this.selectedIdx];
      if (!sel) return;
      const [selMv, selMhz] = sel;
      this.flattenEnabled = true;
      this.flattenMv = selMv;
      this.flattenMhz = selMhz;
      const factoryAtSel = this.factoryPoints[this.selectedIdx]
        ? this.factoryPoints[this.selectedIdx][1]
        : selMhz;
      this.offsetMhz = Math.max(-300, Math.min(350, Math.round(selMhz - factoryAtSel)));

      for (let i = 0; i < this.points.length; i++) {
        if (this.points[i][0] >= selMv) {
          this.points[i][1] = selMhz;
        }
      }
      this.render();
      this._emit();
    }

    applyPreset(name) {
      this.flattenEnabled = false;
      this.flattenMv = null;
      this.flattenMhz = null;
      this.offsetMhz = 0;

      if (name === "stock") {
        this.points = this.factoryPoints.map((p) => [...p]);
        this.selectedIdx = 8;
      } else if (name === "cool_uv") {
        // 875 mV @ +150 MHz flattened undervolt
        this.offsetMhz = 150;
        this.points = this.factoryPoints.map(([mv, mhz]) => [mv, Math.min(this.maxMhz, mhz + 150)]);
        const idx = this.points.findIndex((p) => p[0] >= 875);
        this.selectedIdx = idx >= 0 ? idx : 7;
        this.flattenAtSelected();
        return;
      } else if (name === "balanced_uv_oc") {
        // 950 mV @ +135 MHz flattened undervolt + OC
        this.offsetMhz = 135;
        this.points = this.factoryPoints.map(([mv, mhz]) => [mv, Math.min(this.maxMhz, mhz + 135)]);
        const idx = this.points.findIndex((p) => p[0] >= 950);
        this.selectedIdx = idx >= 0 ? idx : 10;
        this.flattenAtSelected();
        return;
      } else if (name === "max_boost") {
        this.offsetMhz = 180;
        this.points = this.factoryPoints.map(([mv, mhz]) => [mv, Math.min(this.maxMhz, mhz + 180)]);
        this.selectedIdx = 12;
      }
      this.render();
      this._emit();
    }

    getPayload() {
      return {
        points: this.points.map((p) => [Math.round(p[0]), Math.round(p[1])]),
        offset_mhz: Math.round(this.offsetMhz),
        flatten_enabled: this.flattenEnabled,
        flatten_mv: this.flattenEnabled ? Math.round(this.flattenMv || 900) : null,
        flatten_mhz: this.flattenEnabled ? Math.round(this.flattenMhz || 2400) : null,
      };
    }

    getSelectedPoint() {
      const p = this.points[this.selectedIdx] || this.points[0];
      const f = this.factoryPoints[this.selectedIdx] || p;
      return {
        mv: p[0],
        mhz: p[1],
        deltaMhz: Math.round(p[1] - f[1]),
        flattenEnabled: this.flattenEnabled,
        flattenMhz: this.flattenMhz,
        offsetMhz: this.offsetMhz,
      };
    }

    _emit() {
      if (typeof this.onChange === "function") {
        this.onChange(this.getPayload(), this.getSelectedPoint());
      }
    }

    _plotRect() {
      return {
        x: this.pad.l,
        y: this.pad.t,
        w: this.w - this.pad.l - this.pad.r,
        h: this.h - this.pad.t - this.pad.b,
      };
    }

    _toCanvas(mv, mhz) {
      const r = this._plotRect();
      const x = r.x + ((mv - this.minMv) / (this.maxMv - this.minMv)) * r.w;
      const y = r.y + (1 - (mhz - this.minMhz) / (this.maxMhz - this.minMhz)) * r.h;
      return { x, y };
    }

    _mhzFromY(cy) {
      const r = this._plotRect();
      const norm = 1 - (cy - r.y) / r.h;
      const raw = this.minMhz + norm * (this.maxMhz - this.minMhz);
      return Math.round(Math.max(this.minMhz, Math.min(this.maxMhz, raw)) / 15) * 15;
    }

    _hitTest(mx, my) {
      for (let i = 0; i < this.points.length; i++) {
        const c = this._toCanvas(this.points[i][0], this.points[i][1]);
        if (Math.hypot(mx - c.x, my - c.y) <= 11) return i;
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
          this.selectedIdx = idx;
          this.dragIdx = idx;
          this.canvas.setPointerCapture(ev.pointerId);
          this.render();
          this._emit();
        }
      });

      this.canvas.addEventListener("pointermove", (ev) => {
        const p = pos(ev);
        if (this.dragIdx !== -1) {
          const newMhz = this._mhzFromY(p.y);
          this.points[this.dragIdx][1] = newMhz;
          const base = this.factoryPoints[this.dragIdx] ? this.factoryPoints[this.dragIdx][1] : newMhz;
          this.offsetMhz = Math.max(-300, Math.min(350, Math.round(newMhz - base)));
          if (this.flattenEnabled && this.flattenMv != null && this.points[this.dragIdx][0] >= this.flattenMv) {
            this.flattenMhz = newMhz;
            for (let i = 0; i < this.points.length; i++) {
              if (this.points[i][0] >= this.flattenMv) this.points[i][1] = newMhz;
            }
          }
          this.render();
          this._emit();
        } else {
          const hit = this._hitTest(p.x, p.y);
          if (hit !== this.hoverIdx) {
            this.hoverIdx = hit;
            this.canvas.style.cursor = hit !== -1 ? "ns-resize" : "crosshair";
            this.render();
          }
        }
      });

      const endDrag = () => {
        if (this.dragIdx !== -1) {
          this.dragIdx = -1;
          this.render();
        }
      };
      this.canvas.addEventListener("pointerup", endDrag);
      this.canvas.addEventListener("pointercancel", endDrag);
    }

    render() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      if (w < 60 || h < 60) return;
      const r = this._plotRect();

      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = "#06090D";
      ctx.fillRect(0, 0, w, h);

      // Horizontal MHz grid
      ctx.font = '600 9.5px "Adwaita Mono", "Liberation Mono", monospace';
      for (let mhz = 500; mhz <= 3000; mhz += 500) {
        const y = this._toCanvas(this.minMv, mhz).y;
        ctx.beginPath();
        ctx.moveTo(r.x, y);
        ctx.lineTo(r.x + r.w, y);
        ctx.strokeStyle = "rgba(255,255,255,0.055)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = "rgba(143,159,184,0.78)";
        ctx.textAlign = "right";
        ctx.fillText(`${mhz}`, r.x - 7, y + 3);
      }

      // Vertical Voltage mV grid
      for (let mv = 650; mv <= 1150; mv += 50) {
        const x = this._toCanvas(mv, this.minMhz).x;
        ctx.beginPath();
        ctx.moveTo(x, r.y);
        ctx.lineTo(x, r.y + r.h);
        ctx.strokeStyle = mv % 100 === 0 ? "rgba(255,255,255,0.065)" : "rgba(255,255,255,0.03)";
        ctx.lineWidth = 1;
        ctx.stroke();
        if (mv % 50 === 0) {
          ctx.fillStyle = "rgba(143,159,184,0.72)";
          ctx.textAlign = "center";
          ctx.fillText(`${mv}`, x, r.y + r.h + 16);
        }
      }

      // Axis labels
      ctx.fillStyle = "rgba(255,184,0,0.68)";
      ctx.textAlign = "left";
      ctx.fillText("MHz", 6, 13);
      ctx.textAlign = "right";
      ctx.fillStyle = "rgba(0,229,255,0.68)";
      ctx.fillText("VOLTAGE (mV)", r.x + r.w, r.y + r.h + 27);

      // Factory Reference Curve (dashed titanium)
      ctx.save();
      ctx.beginPath();
      this.factoryPoints.forEach((p, i) => {
        const c = this._toCanvas(p[0], p[1]);
        if (i === 0) ctx.moveTo(c.x, c.y);
        else ctx.lineTo(c.x, c.y);
      });
      ctx.strokeStyle = "rgba(148, 163, 184, 0.42)";
      ctx.lineWidth = 1.4;
      ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.restore();

      // Horizontal Flatten Ceiling Line when Undervolt-Flattened
      if (this.flattenEnabled && this.flattenMhz != null) {
        const fy = this._toCanvas(this.minMv, this.flattenMhz).y;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(r.x, fy);
        ctx.lineTo(r.x + r.w, fy);
        ctx.strokeStyle = "rgba(0, 229, 255, 0.65)";
        ctx.lineWidth = 1.3;
        ctx.setLineDash([6, 4]);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#00E5FF";
        ctx.font = '700 9.5px "Adwaita Mono", monospace';
        ctx.textAlign = "right";
        ctx.fillText(`FLATTEN CAP: ${Math.round(this.flattenMhz)} MHz @ ${Math.round(this.flattenMv || 900)} mV`, r.x + r.w - 6, fy - 6);
        ctx.restore();
      }

      // Edited V/F Curve (glowing Theme Accent — Solar-Amber on Obsidian Solar)
      const cs = getComputedStyle(document.body);
      const curveColor = (cs.getPropertyValue("--accent") || "#FF6B1A").trim();
      const cpts = this.points.map((p) => this._toCanvas(p[0], p[1]));
      ctx.save();
      ctx.beginPath();
      cpts.forEach((c, i) => (i === 0 ? ctx.moveTo(c.x, c.y) : ctx.lineTo(c.x, c.y)));
      ctx.strokeStyle = curveColor;
      ctx.lineWidth = 2.4;
      ctx.shadowColor = curveColor;
      ctx.shadowBlur = 10;
      ctx.stroke();

      // Subtle under-curve gradient
      ctx.shadowBlur = 0;
      ctx.lineTo(cpts[cpts.length - 1].x, r.y + r.h);
      ctx.lineTo(cpts[0].x, r.y + r.h);
      ctx.closePath();
      const g = ctx.createLinearGradient(0, r.y, 0, r.y + r.h);
      g.addColorStop(0, curveColor.startsWith("#") && curveColor.length === 7 ? curveColor + "33" : "rgba(255, 107, 26, 0.2)");
      g.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = g;
      ctx.fill();
      ctx.restore();

      // Live GPU Operating Crosshair when GPU is active
      if (this.liveClockMhz != null && this.liveVoltageMv != null) {
        const lp = this._toCanvas(this.liveVoltageMv, this.liveClockMhz);
        ctx.save();
        ctx.strokeStyle = "rgba(16, 232, 138, 0.48)";
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(lp.x, r.y);
        ctx.lineTo(lp.x, r.y + r.h);
        ctx.moveTo(r.x, lp.y);
        ctx.lineTo(r.x + r.w, lp.y);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.arc(lp.x, lp.y, 6, 0, Math.PI * 2);
        ctx.strokeStyle = "#10E88A";
        ctx.lineWidth = 1.6;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(lp.x, lp.y, 3, 0, Math.PI * 2);
        ctx.fillStyle = "#10E88A";
        ctx.fill();
        ctx.restore();
      }

      // 14 Draggable Voltage-Bin Nodes
      cpts.forEach((c, i) => {
        const isSel = i === this.selectedIdx;
        const isHov = i === this.hoverIdx || i === this.dragIdx;
        ctx.save();
        if (isSel || isHov) {
          ctx.beginPath();
          ctx.arc(c.x, c.y, 10, 0, Math.PI * 2);
          ctx.fillStyle = isSel ? "rgba(0, 229, 255, 0.22)" : "rgba(255, 184, 0, 0.2)";
          ctx.fill();
        }
        ctx.beginPath();
        ctx.arc(c.x, c.y, isSel ? 5.8 : 4.4, 0, Math.PI * 2);
        ctx.fillStyle = "#0B1018";
        ctx.fill();
        ctx.lineWidth = isSel ? 2.3 : 1.7;
        ctx.strokeStyle = isSel ? "#00E5FF" : "#FFB800";
        ctx.stroke();

        if (isSel) {
          ctx.font = '700 9.5px "Adwaita Mono", monospace';
          ctx.fillStyle = "#00E5FF";
          ctx.textAlign = "center";
          ctx.fillText(
            `${this.points[i][0]}mV · ${this.points[i][1]}MHz`,
            Math.max(r.x + 56, Math.min(r.x + r.w - 56, c.x)),
            Math.max(r.y + 13, c.y - 11)
          );
        }
        ctx.restore();
      });
    }
  }

  global.GpuVfCurveEditor = GpuVfCurveEditor;
})(window);
