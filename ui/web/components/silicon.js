/**
 * HELION — 24-Core Architectural Silicon Die Map Component
 * Intel Core Ultra 9 275HX: 8 Lion Cove P-Cores + 16 Skymont E-Cores.
 */
(function (global) {
  "use strict";

  class SiliconDieMap {
    constructor(rootEl, onToggleCore) {
      this.root = rootEl;
      this.onToggleCore = onToggleCore;
      this.tiles = new Map();
      this._initialized = false;
    }

    _buildStructure(cores) {
      this.root.innerHTML = "";
      this.tiles.clear();

      const pCores = cores.filter((c) => c.kind === "P");
      const eCores = cores.filter((c) => c.kind !== "P");

      // Fallback split if backend omits kind
      const pList = pCores.length ? pCores : cores.slice(0, 8);
      const eList = eCores.length ? eCores : cores.slice(8);

      const pCluster = document.createElement("div");
      pCluster.className = "die-cluster p-cluster";
      pCluster.innerHTML = `
        <div class="die-cluster-title">
          <span>PERFORMANCE DIE // LION COVE P-CORES (${pList.length})</span>
          <span class="mono" style="color:#FFB800">MAX 5.4 GHz</span>
        </div>
        <div class="core-grid-p"></div>
      `;
      const pGrid = pCluster.querySelector(".core-grid-p");

      const eCluster = document.createElement("div");
      eCluster.className = "die-cluster e-cluster";
      eCluster.innerHTML = `
        <div class="die-cluster-title">
          <span>EFFICIENCY QUAD CLUSTERS // SKYMONT E-CORES (${eList.length})</span>
          <span class="mono" style="color:#00E5FF">MAX 4.6 GHz</span>
        </div>
        <div class="core-grid-e"></div>
      `;
      const eGrid = eCluster.querySelector(".core-grid-e");

      const makeTile = (core, isP) => {
        const el = document.createElement("button");
        el.type = "button";
        el.className = `core-tile ${isP ? "p-core" : "e-core"}${core.id === 0 ? " locked" : ""}`;
        el.title =
          core.id === 0
            ? "CPU 0 (Bootstrap P-Core — Hardware Locked Online)"
            : `Click to park/unpark ${isP ? "P" : "E"}-Core ${core.id}`;

        const idTag = `${isP ? "P" : "E"}${String(core.id).padStart(2, "0")}`;
        el.innerHTML = `
          <div class="core-top mono">
            <span class="core-id">${idTag}${core.id === 0 ? " 🔒" : ""}</span>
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

      pList.forEach((c) => pGrid.appendChild(makeTile(c, true)));
      eList.forEach((c) => eGrid.appendChild(makeTile(c, false)));

      this.root.appendChild(pCluster);
      this.root.appendChild(eCluster);
      this._initialized = true;
    }

    update(cores) {
      if (!Array.isArray(cores) || cores.length === 0) return;
      if (!this._initialized || this.tiles.size !== cores.length) {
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
