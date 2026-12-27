/**
 * HELION — Interactive PHN16-73 4-Zone RGB Keyboard & Predator Crest Visualizer
 * Anatomically accurate 16-inch Predator Helios Neo 16 keyboard + live 60fps shader.
 */
(function (global) {
  "use strict";

  // Row definitions: [label, widthUnits, zoneOverride(optional), accentType(optional)]
  const ROWS = [
    // Function Row (compact top row aligned flush with 19.35u main+numpad width)
    [
      ["MODE", 0.98, 0, "turbo"], ["ESC", 0.92, 0], ["F1", 0.92, 0], ["F2", 0.92, 0], ["F3", 0.92, 0], ["F4", 0.92, 1],
      ["F5", 0.92, 1], ["F6", 0.92, 1], ["F7", 0.92, 1], ["F8", 0.92, 1], ["F9", 0.92, 2], ["F10", 0.92, 2],
      ["F11", 0.92, 2], ["F12", 0.92, 2], ["DEL", 0.92, 2], ["⏻", 0.92, 2],
      ["GAP", 0.35], ["PRED", 0.97, 3, "predator"], ["HOME", 0.97, 3], ["PGUP", 0.97, 3], ["PGDN", 0.97, 3]
    ],
    // Number Row
    [
      ["`", 1.0, 0], ["1", 1.0, 0], ["2", 1.0, 0], ["3", 1.0, 0], ["4", 1.0, 0], ["5", 1.0, 1],
      ["6", 1.0, 1], ["7", 1.0, 1], ["8", 1.0, 1], ["9", 1.0, 1], ["0", 1.0, 2], ["-", 1.0, 2],
      ["=", 1.0, 2], ["BKSP", 2.0, 2],
      ["GAP", 0.35], ["NUM", 1.0, 3], ["/", 1.0, 3], ["*", 1.0, 3], ["-", 1.0, 3]
    ],
    // QWERTY Row
    [
      ["TAB", 1.5, 0], ["Q", 1.0, 0], ["W", 1.0, 0, "wasd"], ["E", 1.0, 0], ["R", 1.0, 0], ["T", 1.0, 1],
      ["Y", 1.0, 1], ["U", 1.0, 1], ["I", 1.0, 1], ["O", 1.0, 2], ["P", 1.0, 2], ["[", 1.0, 2],
      ["]", 1.0, 2], ["\\", 1.5, 2],
      ["GAP", 0.35], ["7", 1.0, 3], ["8", 1.0, 3], ["9", 1.0, 3], ["+", 1.0, 3]
    ],
    // Home Row
    [
      ["CAPS", 1.75, 0], ["A", 1.0, 0, "wasd"], ["S", 1.0, 0, "wasd"], ["D", 1.0, 0, "wasd"], ["F", 1.0, 1],
      ["G", 1.0, 1], ["H", 1.0, 1], ["J", 1.0, 1], ["K", 1.0, 2], ["L", 1.0, 2], [";", 1.0, 2],
      ["'", 1.0, 2], ["ENTER", 2.25, 2],
      ["GAP", 0.35], ["4", 1.0, 3], ["5", 1.0, 3], ["6", 1.0, 3], ["+", 1.0, 3]
    ],
    // Shift Row
    [
      ["SHIFT", 2.25, 0], ["Z", 1.0, 0], ["X", 1.0, 0], ["C", 1.0, 1], ["V", 1.0, 1], ["B", 1.0, 1],
      ["N", 1.0, 1], ["M", 1.0, 2], [",", 1.0, 2], [".", 1.0, 2], ["/", 1.0, 2], ["SHIFT", 1.75, 2],
      ["▲", 1.0, 2, "arrow"],
      ["GAP", 0.35], ["1", 1.0, 3], ["2", 1.0, 3], ["3", 1.0, 3], ["ENT", 1.0, 3]
    ],
    // Bottom Row
    [
      ["CTRL", 1.25, 0], ["FN", 1.0, 0], ["WIN", 1.0, 0], ["ALT", 1.25, 0],
      ["SPACE", 5.5, 1], ["ALT", 1.0, 2], ["CTRL", 1.0, 2],
      ["◀", 1.0, 2, "arrow"], ["▼", 1.0, 2, "arrow"], ["▶", 1.0, 2, "arrow"],
      ["GAP", 0.35], ["0", 2.0, 3], [".", 1.0, 3], ["ENT", 1.0, 3]
    ],
  ];

  function hexToRgb(hex) {
    const clean = (hex || "#FF5A1F").replace("#", "");
    const n = parseInt(clean.length === 3 ? clean.replace(/(.)/g, "$1$1") : clean, 16);
    if (Number.isNaN(n)) return [255, 90, 31];
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function hslToRgb(h, s, l) {
    const c = (1 - Math.abs(2 * l - 1)) * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = l - c / 2;
    let r = 0, g = 0, b = 0;
    if (h < 60) [r, g, b] = [c, x, 0];
    else if (h < 120) [r, g, b] = [x, c, 0];
    else if (h < 180) [r, g, b] = [0, c, x];
    else if (h < 240) [r, g, b] = [0, x, c];
    else if (h < 300) [r, g, b] = [x, 0, c];
    else [r, g, b] = [c, 0, x];
    return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
  }

  function lerpRgb(a, b, t) {
    return [
      Math.round(a[0] + (b[0] - a[0]) * t),
      Math.round(a[1] + (b[1] - a[1]) * t),
      Math.round(a[2] + (b[2] - a[2]) * t),
    ];
  }

  class ChromaKeyboard {
    constructor(canvas, onZoneSelect) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onZoneSelect = onZoneSelect;
      this.selectedZone = 0;
      this.state = {
        mode: "wave",
        brightness: 85,
        speed: 5,
        direction: "right",
        zones: ["#FF5A1F", "#FFB800", "#00E5FF", "#FF5A1F"],
        reactive_source: "none",
      };
      this.liveCpuTemp = 55;
      this.liveGpuTemp = 48;
      this.liveCpuLoad = 28;
      this.keyRects = [];
      this.w = 1000;
      this.h = 280;

      this.canvas.addEventListener("click", (ev) => {
        const rect = this.canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        for (const k of this.keyRects) {
          if (x >= k.x && x <= k.x + k.w && y >= k.y && y <= k.y + k.h) {
            this.selectedZone = k.zone;
            if (typeof this.onZoneSelect === "function") {
              this.onZoneSelect(k.zone);
            }
            break;
          }
        }
      });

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
      this._layoutKeys();
    }

    setState(rgbState) {
      if (!rgbState) return;
      this.state = {
        ...this.state,
        ...rgbState,
        zones: Array.isArray(rgbState.zones) && rgbState.zones.length === 4
          ? [...rgbState.zones]
          : this.state.zones,
      };
    }

    setTelemetry(cpuTemp, gpuTemp, cpuLoad) {
      if (cpuTemp != null) this.liveCpuTemp = Number(cpuTemp);
      if (gpuTemp != null) this.liveGpuTemp = Number(gpuTemp);
      if (cpuLoad != null) this.liveCpuLoad = Number(cpuLoad);
    }

    setSelectedZone(z) {
      this.selectedZone = Math.max(0, Math.min(3, Number(z) || 0));
    }

    _layoutKeys() {
      this.keyRects = [];
      const padX = Math.max(24, this.w * 0.045);
      const topOffset = 52; // Space for Predator illuminated crest & deck status strip
      const botPad = 18;
      const deckW = this.w - padX * 2;
      const deckH = this.h - topOffset - botPad;

      const totalUnits = 19.45;
      const gap = 4;
      const unitW = (deckW - gap * 19) / totalUnits;
      const rowH = Math.min(34, (deckH - gap * (ROWS.length - 1)) / ROWS.length);
      const actualH = rowH * ROWS.length + gap * (ROWS.length - 1);
      const startY = topOffset + (deckH - actualH) / 2;

      this.deckBounds = {
        x: padX - 12,
        y: startY - 10,
        w: deckW + 24,
        h: actualH + 20,
      };

      ROWS.forEach((row, rIdx) => {
        // Compute exact row width in units + gaps so every row aligns flush left-to-right!
        const nonGaps = row.filter((k) => k[0] !== "GAP");
        const gapEntry = row.find((k) => k[0] === "GAP");
        const gapUnits = gapEntry ? gapEntry[1] : 0;
        const sumUnits = nonGaps.reduce((acc, k) => acc + k[1], 0) + gapUnits;
        const numGaps = row.length - 1;
        const rowUnitW = (deckW - gap * numGaps) / sumUnits;

        let curX = padX;
        const y = startY + rIdx * (rowH + gap);
        row.forEach(([label, units, zone, accent]) => {
          if (label === "GAP") {
            curX += units * rowUnitW + gap;
            return;
          }
          const kw = units * rowUnitW;
          const normX = (curX + kw / 2 - padX) / Math.max(1, deckW);
          this.keyRects.push({
            label,
            x: curX,
            y,
            w: kw,
            h: rowH,
            zone: zone ?? 0,
            accent: accent || null,
            normX: Math.max(0, Math.min(1, normX)),
            normY: rIdx / (ROWS.length - 1),
          });
          curX += kw + gap;
        });
      });
    }

    _computeColor(normX, zone, tSec) {
      const { mode, brightness, speed, direction, zones, reactive_source } = this.state;
      const bright = Math.max(0.08, Math.min(1, (Number(brightness) || 0) / 100));
      const spd = 0.5 + (Number(speed) || 5) * 0.32;
      const dir = direction === "left" ? -1 : 1;
      const zColors = zones.map(hexToRgb);

      let rgb = zColors[zone] || [255, 90, 31];
      let lum = 1.0;

      if (mode === "off") {
        return [18, 24, 34];
      } else if (mode === "static") {
        rgb = zColors[zone];
      } else if (mode === "breathing") {
        rgb = zColors[zone];
        lum = 0.25 + 0.75 * (0.5 + 0.5 * Math.sin(tSec * spd * 1.8));
      } else if (mode === "neon") {
        const hue = ((tSec * spd * 42) % 360 + 360) % 360;
        rgb = hslToRgb(hue, 0.96, 0.55);
      } else if (mode === "wave") {
        const pos = ((normX * 3 - tSec * spd * 0.65 * dir) % 4 + 4) % 4;
        const idx0 = Math.floor(pos) % 4;
        const idx1 = (idx0 + 1) % 4;
        rgb = lerpRgb(zColors[idx0], zColors[idx1], pos - Math.floor(pos));
      } else if (mode === "shifting") {
        const idx = ((zone - Math.floor(tSec * spd * 1.1 * dir)) % 4 + 4) % 4;
        rgb = zColors[idx];
      } else if (mode === "zoom") {
        const dist = Math.abs(normX - 0.5) * 2;
        const pulse = 0.5 + 0.5 * Math.sin(dist * 5.2 - tSec * spd * 2.8 * dir);
        rgb = lerpRgb(zColors[zone], zColors[(zone + 1) % 4], pulse);
        lum = 0.45 + 0.55 * pulse;
      } else if (mode === "meteor") {
        const head = ((tSec * spd * 0.55 * dir) % 1 + 1) % 1;
        const d = ((dir > 0 ? head - normX : normX - head) % 1 + 1) % 1;
        const tail = d < 0.32 ? Math.pow(1 - d / 0.32, 2.2) : 0.08;
        rgb = zColors[zone];
        lum = Math.max(0.12, tail);
      } else if (mode === "twinkle") {
        const seed = Math.sin(normX * 91.7 + zone * 17.3 + Math.floor(tSec * spd * 2.2) * 3.1);
        const sparkle = 0.25 + 0.75 * Math.max(0, seed);
        rgb = zColors[zone];
        lum = sparkle;
      } else if (mode === "thermal") {
        const src = reactive_source === "gpu_temp" ? this.liveGpuTemp : this.liveCpuTemp;
        const k = Math.max(0, Math.min(1, (src - 35) / 55));
        rgb =
          k < 0.5
            ? lerpRgb([0, 229, 255], [255, 184, 0], k * 2)
            : lerpRgb([255, 184, 0], [255, 36, 66], (k - 0.5) * 2);
      } else if (mode === "load") {
        const k = Math.max(0, Math.min(1, this.liveCpuLoad / 100));
        rgb = lerpRgb([16, 232, 138], [255, 90, 31], k);
        lum = 0.45 + 0.55 * k;
      }

      const scale = bright * lum;
      return [
        Math.round(rgb[0] * scale),
        Math.round(rgb[1] * scale),
        Math.round(rgb[2] * scale),
      ];
    }

    render(tSec) {
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      if (w < 60 || h < 60 || !this.deckBounds) return;

      ctx.clearRect(0, 0, w, h);

      // Draw Predator Lid Crest emblem centered above keyboard
      const crestColor = this._computeColor(0.5, 3, tSec);
      const crestCss = `rgb(${crestColor[0]},${crestColor[1]},${crestColor[2]})`;
      const cx = w / 2;
      const cy = 22;

      ctx.save();
      ctx.strokeStyle = crestCss;
      ctx.fillStyle = `rgba(${crestColor[0]},${crestColor[1]},${crestColor[2]},0.22)`;
      ctx.shadowColor = crestCss;
      ctx.shadowBlur = 14;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(cx, cy - 13);
      ctx.lineTo(cx + 22, cy - 3);
      ctx.lineTo(cx + 12, cy + 12);
      ctx.lineTo(cx, cy + 6);
      ctx.lineTo(cx - 12, cy + 12);
      ctx.lineTo(cx - 22, cy - 3);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      ctx.shadowBlur = 0;
      ctx.font = '700 9px "Adwaita Mono", monospace';
      ctx.fillStyle = "rgba(143,159,184,0.75)";
      ctx.textAlign = "right";
      ctx.fillText("PHN16-73 // ENEK5130", cx - 34, cy + 3);
      ctx.textAlign = "left";
      ctx.fillText(`MODE: ${String(this.state.mode).toUpperCase()}`, cx + 34, cy + 3);
      ctx.restore();

      // Machined recessed aluminum keyboard chassis bay
      const db = this.deckBounds;
      ctx.save();
      ctx.fillStyle = "#080B10";
      ctx.strokeStyle = "rgba(255,255,255,0.1)";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(db.x, db.y, db.w, db.h, 8);
      ctx.fill();
      ctx.stroke();
      ctx.restore();

      // Draw every keycap with live under-key RGB spill + legend illumination
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";

      for (const k of this.keyRects) {
        const [r, g, b] = this._computeColor(k.normX, k.zone, tSec);
        const rgbStr = `rgb(${r},${g},${b})`;
        const isSelectedZone = k.zone === this.selectedZone;

        // Subtle under-keycap ambient halo
        ctx.save();
        ctx.fillStyle = `rgba(${r},${g},${b},0.18)`;
        ctx.beginPath();
        ctx.roundRect(k.x - 1, k.y - 1, k.w + 2, k.h + 2, 5);
        ctx.fill();

        // Keycap body
        ctx.fillStyle = "#101621";
        ctx.beginPath();
        ctx.roundRect(k.x, k.y, k.w, k.h, 4);
        ctx.fill();

        // Keycap perimeter LED bevel
        ctx.strokeStyle =
          k.accent === "wasd" || k.accent === "arrow"
            ? rgbStr
            : `rgba(${r},${g},${b},${isSelectedZone ? 0.85 : 0.45})`;
        ctx.lineWidth = k.accent === "wasd" || k.accent === "arrow" ? 1.5 : 1;
        ctx.stroke();

        // Special Turbo / Predator signature indicator pips
        if (k.accent === "turbo" || k.accent === "predator") {
          ctx.fillStyle = k.accent === "turbo" ? "#00E5FF" : "#FF5A1F";
          ctx.fillRect(k.x + 4, k.y + 3, k.w - 8, 2);
        }

        // Illuminated key legend
        const fontSize = k.label.length > 3 ? 8.2 : k.label.length > 1 ? 9 : 10.2;
        ctx.font = `700 ${fontSize}px "Adwaita Mono", "Liberation Mono", monospace`;
        ctx.fillStyle = `rgb(${Math.min(255, r + 65)},${Math.min(255, g + 65)},${Math.min(255, b + 65)})`;
        ctx.fillText(k.label, k.x + k.w / 2, k.y + k.h / 2 + 0.5);
        ctx.restore();
      }
    }
  }

  global.ChromaKeyboard = ChromaKeyboard;
})(window);
