/**
 * HELION — Auto-OC Live Telemetry Step Curve Chart
 * High-DPI Canvas plotting offset/power increments vs effective clock/score & temp,
 * marking passed steps (emerald), instability/thermal stops (crimson X), and
 * backed-off verified safe point (gold star).
 */
(function (global) {
  "use strict";

  class OcScanChart {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.w = 720;
      this.h = 250;
      this.pad = { l: 54, r: 44, t: 22, b: 30 };
      this.data = {
        target: "gpu",
        mode: "core",
        maxTempC: 85,
        history: [],
        verifiedResult: null,
        running: false,
      };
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

    setData(scanData) {
      if (!scanData) return;
      this.data = {
        target: scanData.target || "gpu",
        mode: scanData.mode || "core",
        maxTempC: Number(scanData.maxTempC || scanData.max_temp_c || 85),
        history: Array.isArray(scanData.history) ? scanData.history : [],
        verifiedResult: scanData.verified_result || scanData.verifiedResult || null,
        running: Boolean(scanData.running),
      };
      this.render();
    }

    _drawStar(ctx, cx, cy, spikes, outerR, innerR) {
      let rot = (Math.PI / 2) * 3;
      const step = Math.PI / spikes;
      ctx.beginPath();
      ctx.moveTo(cx, cy - outerR);
      for (let i = 0; i < spikes; i++) {
        ctx.lineTo(cx + Math.cos(rot) * outerR, cy + Math.sin(rot) * outerR);
        rot += step;
        ctx.lineTo(cx + Math.cos(rot) * innerR, cy + Math.sin(rot) * innerR);
        rot += step;
      }
      ctx.closePath();
    }

    render() {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      if (w < 60 || h < 60) return;

      const p = this.pad;
      const pw = w - p.l - p.r;
      const ph = h - p.t - p.b;

      ctx.clearRect(0, 0, w, h);

      // Recessed dark instrument backdrop
      const bg = ctx.createLinearGradient(0, 0, 0, h);
      bg.addColorStop(0, "#080C12");
      bg.addColorStop(1, "#05070B");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, w, h);

      const hist = this.data.history || [];
      const maxTempGuard = this.data.maxTempC || 85;
      const tempMin = 30;
      const tempMax = 100;

      // Determine primary metric (clock_mhz or score) bounds
      const useClock = hist.some((hItem) => Number(hItem.clock_mhz) > 0);
      const vals = hist.map((x) => (useClock ? Number(x.clock_mhz) || 0 : Number(x.score) || 0)).filter((v) => v > 0);
      let yMin = useClock ? 1600 : 0;
      let yMax = useClock ? 2800 : 100;
      if (vals.length) {
        const mn = Math.min(...vals);
        const mx = Math.max(...vals);
        const span = Math.max(useClock ? 200 : 15, (mx - mn) * 1.45);
        yMin = Math.max(0, Math.floor((mn - span * 0.22) / 10) * 10);
        yMax = Math.ceil((mx + span * 0.25) / 10) * 10;
      }

      // Horizontal grid + Dual Y-axis labels
      ctx.font = '600 9.5px "Adwaita Mono", "Liberation Mono", monospace';
      const rows = 4;
      for (let i = 0; i <= rows; i++) {
        const y = p.t + (ph * i) / rows;
        ctx.beginPath();
        ctx.moveTo(p.l, y);
        ctx.lineTo(p.l + pw, y);
        ctx.strokeStyle = i === rows ? "rgba(255,255,255,0.14)" : "rgba(255,255,255,0.055)";
        ctx.lineWidth = 1;
        ctx.stroke();

        const leftVal = Math.round(yMax - ((yMax - yMin) * i) / rows);
        const rightVal = Math.round(tempMax - ((tempMax - tempMin) * i) / rows);
        ctx.fillStyle = "rgba(0, 229, 255, 0.78)";
        ctx.textAlign = "right";
        ctx.fillText(useClock ? `${leftVal}` : `${leftVal}`, p.l - 7, y + 3);

        ctx.fillStyle = "rgba(255, 140, 82, 0.72)";
        ctx.textAlign = "left";
        ctx.fillText(`${rightVal}°`, p.l + pw + 6, y + 3);
      }

      // Axis unit headers
      ctx.fillStyle = "rgba(0, 229, 255, 0.65)";
      ctx.textAlign = "left";
      ctx.fillText(useClock ? "MHz" : "SCORE", 6, 13);
      ctx.fillStyle = "rgba(255, 140, 82, 0.65)";
      ctx.textAlign = "right";
      ctx.fillText("TEMP", w - 6, 13);

      // Thermal Pace Target ceiling line (amber — activates TCC + duty-cycle cooling, does NOT abort)
      const yGuard = p.t + ph * (1 - Math.max(0, Math.min(1, (maxTempGuard - tempMin) / (tempMax - tempMin))));
      ctx.save();
      ctx.fillStyle = "rgba(255, 184, 0, 0.06)";
      ctx.fillRect(p.l, p.t, pw, Math.max(0, yGuard - p.t));
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(p.l, yGuard);
      ctx.lineTo(p.l + pw, yGuard);
      ctx.strokeStyle = "rgba(255, 184, 0, 0.72)";
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(255, 200, 74, 0.92)";
      ctx.font = '700 9px "Adwaita Mono", monospace';
      ctx.textAlign = "right";
      ctx.fillText(`THERMAL PACE TARGET ${maxTempGuard}°C`, p.l + pw - 6, Math.max(p.t + 11, yGuard - 4));
      ctx.restore();

      // Empty idle state blueprint
      if (!hist.length) {
        ctx.save();
        ctx.strokeStyle = "rgba(0, 229, 255, 0.14)";
        ctx.setLineDash([5, 5]);
        ctx.beginPath();
        for (let i = 0; i <= 6; i++) {
          const x = p.l + (pw * i) / 6;
          const y = p.t + ph * (0.76 - i * 0.075 + (i === 6 ? 0.14 : 0));
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        ctx.fillStyle = "rgba(143, 159, 184, 0.78)";
        ctx.font = '700 11px "Adwaita Mono", monospace';
        ctx.textAlign = "center";
        ctx.fillText(
          this.data.running
            ? "INITIALIZING SELF-VERIFYING COMPUTE WORKLOAD..."
            : "STANDBY — SELECT TARGET & CLICK START AUTO-SCAN",
          p.l + pw / 2,
          p.t + ph * 0.52
        );
        ctx.fillStyle = "rgba(88, 102, 125, 0.9)";
        ctx.font = '600 9.5px "Adwaita Mono", monospace';
        ctx.fillText(
          "● PASS (GREEN)   ◎ THERMAL PACED (AMBER)   ✕ INSTABILITY / EMERGENCY (RED)   ★ VERIFIED (GOLD)",
          p.l + pw / 2,
          p.t + ph * 0.52 + 18
        );
        ctx.restore();
        return;
      }

      // Plot history steps
      const count = hist.length;
      const xFor = (i) => (count === 1 ? p.l + pw * 0.5 : p.l + (pw * i) / (count - 1));
      const yMetric = (v) =>
        p.t + ph * (1 - Math.max(0, Math.min(1, (v - yMin) / Math.max(1, yMax - yMin))));
      const yTemp = (t) =>
        p.t + ph * (1 - Math.max(0, Math.min(1, (t - tempMin) / (tempMax - tempMin))));

      // Vertical step guides + X labels
      const maxLabels = 9;
      const stride = Math.max(1, Math.ceil(count / maxLabels));
      hist.forEach((item, i) => {
        const x = xFor(i);
        ctx.beginPath();
        ctx.moveTo(x, p.t);
        ctx.lineTo(x, p.t + ph);
        ctx.strokeStyle = "rgba(255,255,255,0.035)";
        ctx.lineWidth = 1;
        ctx.stroke();

        if (i % stride === 0 || i === count - 1) {
          const lbl = item.label || (item.offset_mhz != null ? `+${item.offset_mhz}` : `#${item.step ?? i + 1}`);
          ctx.fillStyle = "rgba(143, 159, 184, 0.8)";
          ctx.textAlign = "center";
          ctx.fillText(String(lbl).slice(0, 10), x, h - 8);
        }
      });

      // Temperature curve (dashed amber/coral)
      const tempPts = hist
        .map((item, i) => ({ x: xFor(i), y: item.temp_c != null ? yTemp(Number(item.temp_c)) : null }))
        .filter((pt) => pt.y !== null);
      if (tempPts.length >= 2) {
        ctx.save();
        ctx.beginPath();
        tempPts.forEach((pt, idx) => (idx === 0 ? ctx.moveTo(pt.x, pt.y) : ctx.lineTo(pt.x, pt.y)));
        ctx.strokeStyle = "rgba(255, 118, 56, 0.78)";
        ctx.lineWidth = 1.6;
        ctx.setLineDash([4, 3]);
        ctx.stroke();
        ctx.restore();
      }

      // Primary clock/score curve (glowing cryo-cyan)
      const metricPts = hist.map((item, i) => {
        const v = useClock ? Number(item.clock_mhz) || 0 : Number(item.score) || 0;
        return { x: xFor(i), y: yMetric(v), item, v };
      });

      if (metricPts.length >= 2) {
        ctx.save();
        ctx.beginPath();
        metricPts.forEach((pt, idx) => (idx === 0 ? ctx.moveTo(pt.x, pt.y) : ctx.lineTo(pt.x, pt.y)));
        ctx.strokeStyle = "#00E5FF";
        ctx.lineWidth = 2.2;
        ctx.shadowColor = "#00E5FF";
        ctx.shadowBlur = 9;
        ctx.stroke();

        // Subtle area fill
        ctx.shadowBlur = 0;
        ctx.lineTo(metricPts[metricPts.length - 1].x, p.t + ph);
        ctx.lineTo(metricPts[0].x, p.t + ph);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, p.t, 0, p.t + ph);
        grad.addColorStop(0, "rgba(0, 229, 255, 0.2)");
        grad.addColorStop(1, "rgba(0, 229, 255, 0.0)");
        ctx.fillStyle = grad;
        ctx.fill();
        ctx.restore();
      }

      // Draw status markers for every step
      metricPts.forEach((pt) => {
        const st = String(pt.item.status || "pass").toLowerCase();
        ctx.save();
        if (st.includes("verif") || st.includes("backoff") || st.includes("safe")) {
          // Gold star for verified safe backoff point
          ctx.fillStyle = "#FFB800";
          ctx.strokeStyle = "#FFFFFF";
          ctx.lineWidth = 1.2;
          ctx.shadowColor = "#FFB800";
          ctx.shadowBlur = 14;
          this._drawStar(ctx, pt.x, pt.y, 5, 8.5, 4);
          ctx.fill();
          ctx.stroke();
        } else if (st.includes("fail") || st.includes("err") || st.includes("stop") || st.includes("abort")) {
          // Crimson X for instability / emergency stop
          ctx.strokeStyle = "#FF2E54";
          ctx.lineWidth = 2.4;
          ctx.shadowColor = "#FF2E54";
          ctx.shadowBlur = 10;
          ctx.beginPath();
          ctx.moveTo(pt.x - 5.5, pt.y - 5.5);
          ctx.lineTo(pt.x + 5.5, pt.y + 5.5);
          ctx.moveTo(pt.x + 5.5, pt.y - 5.5);
          ctx.lineTo(pt.x - 5.5, pt.y + 5.5);
          ctx.stroke();
        } else {
          // Amber outer halo when step continued via adaptive thermal pacing
          if (pt.item.thermal_paced) {
            ctx.beginPath();
            ctx.arc(pt.x, pt.y, 7.2, 0, Math.PI * 2);
            ctx.strokeStyle = "#FFB800";
            ctx.lineWidth = 1.6;
            ctx.shadowColor = "#FFB800";
            ctx.shadowBlur = 8;
            ctx.stroke();
            ctx.shadowBlur = 0;
          }
          // Emerald dot for passed step
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 4.6, 0, Math.PI * 2);
          ctx.fillStyle = "#10E88A";
          ctx.shadowColor = "#10E88A";
          ctx.shadowBlur = 8;
          ctx.fill();
          ctx.lineWidth = 1.3;
          ctx.strokeStyle = "#06090D";
          ctx.stroke();
        }
        ctx.restore();
      });
    }
  }

  global.OcScanChart = OcScanChart;
})(window);
