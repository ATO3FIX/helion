/**
 * HELION — Universal Architectural Silicon Die Map Component
 * Adapts automatically to Intel Hybrid (P-Cores + E-Cores) and AMD Ryzen (CCD / Unified Cores).
 */
(function (global) {
  "use strict";

  class SiliconDieMap {
    constructor(rootEl, onToggleCore) {
      this.root = rootEl;
      this.onToggleCore = onToggleCore;
      this.tiles = new Map();
      this._initialized = false;
      this._layoutKey = "";
    }

    _buildStructure(cores) {
      this.root.innerHTML = "";
      this.tiles.clear();

      const pCores = cores.filter((c) => c.kind === "P");
      const eCores = cores.filter((c) => c.kind === "E");
      const isHybrid = pCores.length > 0 && eCores.length > 0;

      const maxGHzOf = (arr, fallback) => {
        const mx = arr.reduce((acc, c) => Math.max(acc, Number(c.hw_max_mhz || c.max_mhz || 0)), 0);
        return mx > 0 ? `${(mx / 1000).toFixed(1)} GHz` : fallback;
      };

      const makeTile = (core, isP) => {
        const el = document.createElement("button");
        el.type = "button";
        el.className = `core-tile ${isP ? "p-core" : "e-core"}${core.id === 0 ? " locked" : ""}`;
        const prefix = isHybrid ? (isP ? "P" : "E") : "C";
        el.title =
          core.id === 0
            ? "CPU 0 (Bootstrap Core — Hardware Locked Online)"
            : `Click to park/unpark ${isHybrid ? (isP ? "P-Core" : "E-Core") : "Core"} ${core.id}`;

        const idTag = `${prefix}${String(core.id).padStart(2, "0")}`;
        el.innerHTML = `
          <div class="core-top mono">
            <span class="core-id">${idTag}${core.favored ? " ★" : ""}${core.id === 0 ? " 🔒" : ""}</span>
            <span class="core-temp" data-temp>--°</span>
          </div>
          <div class="core-freq mono" data-freq>----</div>
          <div class="core-bar"><i data-bar style="width:0%"></i></div>
          <div class="core-load-row mono">
            <span data-load>0%</span>
            <span data-state>ON</span>
          </div>
        `;

        el.addEventListener("click", () => {
          if (core.id === 0) return;
          const currentlyOnline = !el.classList.contains("offline");
          if (typeof this.onToggleCore === "function") {
            this.onToggleCore(core.id, !currentlyOnline);
          }
        });

        this.tiles.set(core.id, {
          el,
          isP,
          tempEl: el.querySelector("[data-temp]"),
          freqEl: el.querySelector("[data-freq]"),
          barEl: el.querySelector("[data-bar]"),
          loadEl: el.querySelector("[data-load]"),
          stateEl: el.querySelector("[data-state]"),
        });
        return el;
      };

      if (isHybrid) {
        const pCluster = document.createElement("div");
        pCluster.className = "die-cluster p-cluster";
        pCluster.innerHTML = `
          <div class="die-cluster-title">
            <span>PERFORMANCE DIE // P-CORES (${pCores.length})</span>
            <span class="mono" style="color:#FFB800">MAX ${maxGHzOf(pCores, "5.4 GHz")}</span>
          </div>
          <div class="core-grid-p"></div>
        `;
        const pGrid = pCluster.querySelector(".core-grid-p");

        const eCluster = document.createElement("div");
        eCluster.className = "die-cluster e-cluster";
        eCluster.innerHTML = `
          <div class="die-cluster-title">
            <span>EFFICIENCY CLUSTERS // E-CORES (${eCores.length})</span>
            <span class="mono" style="color:#00E5FF">MAX ${maxGHzOf(eCores, "4.7 GHz")}</span>
          </div>
          <div class="core-grid-e"></div>
        `;
        const eGrid = eCluster.querySelector(".core-grid-e");

        pCores.forEach((c) => pGrid.appendChild(makeTile(c, true)));
        eCores.forEach((c) => eGrid.appendChild(makeTile(c, false)));

        this.root.appendChild(pCluster);
        this.root.appendChild(eCluster);
      } else {
        // Unified / Dual-CCD layout (e.g., AMD Ryzen 9 7945HX / 9955HX / HX 370)
        const half = Math.ceil(cores.length / 2);
        const ccd0 = cores.length > 8 ? cores.slice(0, half) : cores;
        const ccd1 = cores.length > 8 ? cores.slice(half) : [];

        const c0 = document.createElement("div");
        c0.className = "die-cluster p-cluster";
        c0.innerHTML = `
          <div class="die-cluster-title">
            <span>${ccd1.length ? "CCD 0" : "COMPUTE DIE"} // UNIFIED CORES (${ccd0.length})</span>
            <span class="mono" style="color:#FFB800">MAX ${maxGHzOf(ccd0, "5.4 GHz")}</span>
          </div>
          <div class="core-grid-e"></div>
        `;
        const g0 = c0.querySelector(".core-grid-e");
        ccd0.forEach((c) => g0.appendChild(makeTile(c, true)));
        this.root.appendChild(c0);

        if (ccd1.length) {
          const c1 = document.createElement("div");
          c1.className = "die-cluster e-cluster";
          c1.innerHTML = `
            <div class="die-cluster-title">
              <span>CCD 1 // UNIFIED CORES (${ccd1.length})</span>
              <span class="mono" style="color:#00E5FF">MAX ${maxGHzOf(ccd1, "5.4 GHz")}</span>
            </div>
            <div class="core-grid-e"></div>
          `;
          const g1 = c1.querySelector(".core-grid-e");
          ccd1.forEach((c) => g1.appendChild(makeTile(c, false)));
          this.root.appendChild(c1);
        }
      }

      this._initialized = true;
      this._layoutKey = `${cores.length}:${isHybrid ? "hybrid" : "unified"}`;
    }

    update(cores) {
      if (!Array.isArray(cores) || cores.length === 0) return;
      const isHybrid = cores.some((c) => c.kind === "P") && cores.some((c) => c.kind === "E");
      const nextKey = `${cores.length}:${isHybrid ? "hybrid" : "unified"}`;
      if (!this._initialized || this.tiles.size !== cores.length || this._layoutKey !== nextKey) {
        this._buildStructure(cores);
      }

      for (const c of cores) {
        const ref = this.tiles.get(c.id);
        if (!ref) continue;

        const online = c.online !== false;
        ref.el.classList.toggle("offline", !online);

        const temp = c.temp_c != null ? `${Math.round(c.temp_c)}°` : "--°";
        const freqGHz = online && c.freq_mhz ? `${(c.freq_mhz / 1000).toFixed(2)}G` : "PARKED";
        const load = online ? Math.max(0, Math.min(100, Number(c.usage_percent) || 0)) : 0;

        ref.tempEl.textContent = temp;
        ref.freqEl.textContent = freqGHz;
        ref.barEl.style.width = `${load.toFixed(0)}%`;
        ref.loadEl.textContent = `${Math.round(load)}%`;
        ref.stateEl.textContent = online ? (c.id === 0 ? "BSP" : "ON") : "OFF";

        // Dynamic thermal aura border on hot cores
        if (online && c.temp_c != null) {
          if (c.temp_c >= 82) {
            ref.el.style.borderColor = "rgba(255, 46, 84, 0.72)";
          } else if (c.temp_c >= 68) {
            ref.el.style.borderColor = ref.isP
              ? "rgba(255, 107, 26, 0.65)"
              : "rgba(255, 184, 0, 0.55)";
          } else {
            ref.el.style.borderColor = ref.isP
              ? "rgba(255, 122, 26, 0.34)"
              : "rgba(0, 229, 255, 0.28)";
          }
        }
      }
    }
  }

  global.SiliconDieMap = SiliconDieMap;
})(window);
