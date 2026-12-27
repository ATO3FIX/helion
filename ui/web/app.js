/**
 * HELION — Main Cockpit Controller & Kinetic Horology Mode Dial
 * Connects via Section 3 Contract REST API to heliond / HelionController.
 */
(function () {
  "use strict";

  const PROFILE_META = {
    quiet: {
      code: "MODE // 01",
      label: "STEALTH",
      angle: -120,
      color: "#00E5FF",
      caption: "Whisper acoustics · Low-power Arrow Lake-HX efficiency curve",
    },
    balanced: {
      code: "MODE // 02",
      label: "BALANCED",
      angle: -60,
      color: "#FF7A1A",
      caption: "Adaptive Arrow Lake-HX boost envelope · Balanced acoustics",
    },
    performance: {
      code: "MODE // 03",
      label: "PERFORMANCE",
      angle: 0,
      color: "#FF5A1F",
      caption: "Sustained high-wattage PL1/PL2 boost · Aggressive AeroBlade cooling",
    },
    turbo: {
      code: "MODE // 04",
      label: "TURBO",
      angle: 60,
      color: "#FF2E4C",
      caption: "Full thermal unlock · 100% AeroBlade jet overdrive & peak GPU TGP",
    },
    custom: {
      code: "MODE // 05",
      label: "CUSTOM",
      angle: 120,
      color: "#A855F7",
      caption: "User-sculpted RAPL envelope, custom Bezier curves & manual silicon policy",
    },
  };

  const PROFILE_ORDER = ["quiet", "balanced", "performance", "turbo", "custom"];

  const state = {
    activeView: "cockpit",
    telemetry: null,
    capabilities: null,
    appState: null,
    hardwareLab: null,
    labTab: "wmi",
    labSearch: "",
    activeProfile: "balanced",
    ocTab: "basic",
    ocExpertArmed: false,
    ocMsrCanWrite: false,
    scanTarget: "gpu",
    scanMode: "core",
    scanCoreScope: "both",
    scanClocksOnly: true,
    scanAutoFanBoost: true,
    scanWorkloadType: "fp32_fma",
    lastScanState: null,
    pendingDriverJob: null,
    driverJobPollTimer: null,
    firmwareStatus: null,
    firmwareChecking: false,
    benchCpuMode: "benchmark",
    benchCpuDur: 60,
    benchGpuMode: "benchmark",
    benchGpuDur: 60,
    benchPollTimer: null,
    pbCpuKey: "intel_275hx",
    pbGpuKey: "nv_rtx50",
    pbAutoDetected: false,
    pollTimerId: null,
    selectedPerCoreId: 1,
    perCoreDirty: false,
    manualTab: "guide",
    guideTab: "deck",
    systemHub: null,
    sysProcFilter: "",
    sysSliderDirty: false,
    sysPollTimer: null,
    settings: {
      theme: "obsidian-solar",
      skin: "aerospace",
      language: "en",
      poll_interval_ms: 1000,
      temp_unit: "C",
      animation_mode: "smooth",
      startup_view: "cockpit",
      gpu_sleep_guard: true,
      toast_notifications: true,
      auto_restore_profile: true,
      minimize_to_tray: true,
      start_minimized: false,
      auto_check_updates: true,
    },
    ocSavedProfiles: {},
    ocStartupProfile: null,
    bugDiagText: "",
    updateInfo: null,
    updateChecking: false,
    updateBannerDismissed: false,
    selectedRgbZone: 0,
    rgbDraft: {
      mode: "wave",
      brightness: 85,
      speed: 5,
      direction: "right",
      zones: ["#FF5A1F", "#FFB800", "#00E5FF", "#FF5A1F"],
      reactive_source: "none",
    },
    rgbUserDirty: false,
    slidersDirty: { rapl: false, policy: false, manualFan: false, ocGpu: false, ocCpu: false, ocVolt: false, ocRatios: false, tempLimits: false, vfCurve: false, igpuOc: false, uncoreOc: false },
  };

  const lastText = new Map();

  // Component instances
  let cpuTurbine = null;
  let gpuTurbine = null;
  let scope = null;
  let siliconMap = null;
  let fanCurve = null;
  let chromaKb = null;
  let ocScanChart = null;
  let gpuVfCurve = null;

  // ==========================================================================
  // API HELPERS & TOASTS
  // ==========================================================================
  async function apiGet(path) {
    const res = await fetch(path, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  async function apiAction(action, params = {}, silent = false) {
    try {
      const res = await fetch("/api/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, params }),
      });
      const data = await res.json();
      if (!data.ok) {
        toast(data.error || `Action '${action}' failed`, "warn");
      } else if (!silent) {
        toast(formatActionToast(action, params), "ok");
      }
      return data;
    } catch (err) {
      toast(`Bridge error: ${err.message}`, "err");
      return { ok: false, error: err.message };
    }
  }

  function formatActionToast(action, params) {
    switch (action) {
      case "set_thermal_profile":
        return `Profile engaged: ${String(params.profile).toUpperCase()}`;
      case "set_fan_mode":
        return `AeroBlade fans → ${String(params.mode).toUpperCase()}`;
      case "set_fan_curve":
        return `Applied ${String(params.target).toUpperCase()} acoustic fan curve`;
      case "set_toggle":
        return `${params.key.replace(/_/g, " ").toUpperCase()} → ${params.value ? "ON" : "OFF"}`;
      case "set_rgb":
        return `Chroma Deck synced (${String(params.mode).toUpperCase()})`;
      case "set_rapl":
        return `RAPL limits applied: PL1 ${params.pl1_w}W / PL2 ${params.pl2_w}W`;
      case "set_cpu_policy":
        return `Silicon policy updated (${params.governor} / ${params.epp})`;
      case "set_core_online":
        return `Core CPU ${params.core_id} ${params.online ? "ONLINE" : "PARKED"}`;
      case "set_gpu_pm":
        return `RTX 5070 Ti PCIe PM → ${String(params.control).toUpperCase()}`;
      case "save_profile":
        return `Saved preset "${params.name}" to vault`;
      case "load_profile":
        return `Loaded preset "${params.name}"`;
      case "delete_profile":
        return `Deleted preset "${params.name}"`;
      case "set_gpu_oc":
        return `RTX 5070 Ti OC applied (Core ${formatSigned(params.core_offset_mhz)} / VRAM ${formatSigned(params.mem_offset_mhz)} MHz)`;
      case "reset_gpu_oc":
        return "RTX 5070 Ti clocks & TGP restored to VBIOS stock";
      case "set_cpu_oc":
        return "Core Ultra 9 275HX power/frequency envelope updated";
      case "set_cpu_voltage":
        return "275HX FIVR voltage offsets written via MSR 0x150";
      case "set_oc_preset":
        return `Overclock preset engaged: ${String(params.preset).toUpperCase()}`;
      case "reset_all_oc":
        return "All CPU & GPU overclock parameters reset to stock";
      case "msr_raw_rw":
        return `MSR ${params.reg_hex} ${params.value_hex ? "WRITE" : "READ"} complete`;
      case "wake_gpu":
        return "RTX 5070 Ti woken from D3cold — telemetry refreshed";
      case "set_cpu_ratios":
        return `275HX Turbo Ratios written (P ${params.p_core_max_ratio}x / E ${params.e_core_max_ratio}x)`;
      case "start_oc_scan":
        return `Auto-OC Scanner started (${String(params.target).toUpperCase()} / ${params.mode})`;
      case "abort_oc_scan":
        return "Auto-OC Scan aborted — stock clocks & power restored";
      case "apply_oc_scan_result":
        return "Verified Auto-OC result applied to hardware";
      case "set_temp_limits":
        return `Thermal limits updated (CPU ${formatTemp(params.cpu_max_temp_c, 0)} / GPU ${formatTemp(params.gpu_max_temp_c, 0)})`;
      case "set_gpu_vf_curve":
        return `GPU V/F Curve applied (${formatSigned(params.offset_mhz)} MHz${params.flatten_enabled ? ` · cap ${params.flatten_mhz} MHz` : ""})`;
      case "reset_gpu_vf_curve":
        return "GPU V/F Curve restored to factory VBIOS reference";
      case "start_driver_job":
        return `Driver job started: ${params.job}`;
      case "cancel_driver_job":
        return "Driver job cancelled";
      case "set_settings":
        return "HELION preferences saved";
      case "set_core_clock":
        return `CPU ${params.core_id} clock bounds → ${params.min_mhz}–${params.max_mhz} MHz`;
      case "reset_core_clocks":
        return "All 24 CPU cores restored to factory clock bounds";
      case "set_game_boost":
        return params.enabled ? "GAME BOOST ENGAGED (EC Perf + EPP Perf + HWP Boost)" : "Game Boost disengaged — prior profile restored";
      case "set_audio":
        return "PipeWire audio updated";
      case "set_display":
        return "Display setting updated";
      case "process_action":
        return `Process PID ${params.pid} → ${params.op}`;
      case "apply_community_preset":
        return `Community recipe applied: ${String(params.preset).toUpperCase()}`;
      case "check_firmware_updates":
        return "BIOS & LVFS firmware status refreshed";
      case "check_app_update":
        return "Checked GitHub Releases for HELION updates";
      case "save_oc_profile":
        return `Saved OC profile: ${params.name}`;
      case "load_oc_profile":
        return `Applied saved OC profile: ${params.name}`;
      case "delete_oc_profile":
        return `Deleted saved OC profile: ${params.name}`;
      case "set_startup_oc_profile":
        return params.name ? `Startup OC profile set: ${params.name}` : "Startup OC profile cleared";
      case "enable_gnome_tray":
        return "Updated GNOME top-bar tray extension";
      case "open_url":
        return "Opened official support link in browser";
      case "set_igpu_oc":
        return `iGPU clocks applied (${params.min_mhz}–${params.max_mhz} MHz, Boost ${params.boost_mhz} MHz)`;
      case "set_uncore_oc":
        return `CPU Cache/Ring (${params.ring_min_ratio}x–${params.ring_max_ratio}x) & Uncore voltage applied`;
      case "start_bench_stress":
        return `Started ${String(params.target || "").toUpperCase()} ${String(params.mode || "benchmark").toUpperCase()}`;
      case "stop_bench_stress":
        return "Benchmark / Stress workload stopped";
      case "reboot_to_uefi":
        return "Rebooting to UEFI Firmware Setup...";
      default:
        return `Action completed: ${action}`;
    }
  }

  function toast(message, kind = "info") {
    if (state.settings && state.settings.toast_notifications === false && kind !== "err") return;
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateX(12px)";
      el.style.transition = "all 0.2s ease";
      setTimeout(() => el.remove(), 220);
    }, 3200);
  }

  function formatTemp(celsius, decimals = 1) {
    if (celsius == null || Number.isNaN(Number(celsius))) return `--°${state.settings.temp_unit || "C"}`;
    const c = Number(celsius);
    const unit = state.settings.temp_unit === "F" ? "F" : "C";
    const val = unit === "F" ? c * 1.8 + 32 : c;
    return `${val.toFixed(decimals)}°${unit}`;
  }

  // ==========================================================================
  // HERO KINETIC HOROLOGY MODE DIAL (INTERACTIVE SVG)
  // ==========================================================================
  function buildKineticDial() {
    const wrap = document.getElementById("kinetic-dial-wrap");
    if (!wrap) return;

    const size = 236;
    const cx = size / 2;
    const cy = size / 2;

    // 48 fine perimeter graduation ticks
    let ticksSvg = "";
    for (let i = 0; i < 48; i++) {
      const deg = -135 + (i / 47) * 270;
      const rad = ((deg - 90) * Math.PI) / 180;
      const major = i % 6 === 0;
      const r1 = major ? 96 : 101;
      const r2 = 108;
      const x1 = (cx + Math.cos(rad) * r1).toFixed(2);
      const y1 = (cy + Math.sin(rad) * r1).toFixed(2);
      const x2 = (cx + Math.cos(rad) * r2).toFixed(2);
      const y2 = (cy + Math.sin(rad) * r2).toFixed(2);
      ticksSvg += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${
        major ? "rgba(255,255,255,0.34)" : "rgba(255,255,255,0.12)"
      }" stroke-width="${major ? 1.5 : 1}" />`;
    }

    // 5 clickable detent beacons around the dial
    let detentsSvg = "";
    PROFILE_ORDER.forEach((key) => {
      const m = PROFILE_META[key];
      const rad = ((m.angle - 90) * Math.PI) / 180;
      const dx = (cx + Math.cos(rad) * 84).toFixed(2);
      const dy = (cy + Math.sin(rad) * 84).toFixed(2);
      detentsSvg += `
        <g class="dial-detent-node" data-dial-profile="${key}" style="cursor:pointer">
          <circle cx="${dx}" cy="${dy}" r="12" fill="transparent" />
          <circle class="detent-dot" data-dot="${key}" cx="${dx}" cy="${dy}" r="4.5" fill="#182233" stroke="${m.color}" stroke-width="1.6" />
        </g>
      `;
    });

    wrap.innerHTML = `
      <svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" class="kinetic-dial-svg">
        <defs>
          <radialGradient id="dialCoreGrad" cx="50%" cy="45%" r="55%">
            <stop offset="0%" stop-color="#1A2436" />
            <stop offset="70%" stop-color="#0D121C" />
            <stop offset="100%" stop-color="#070A0F" />
          </radialGradient>
        </defs>

        <!-- Outer machined bezel -->
        <circle cx="${cx}" cy="${cy}" r="112" fill="#080B10" stroke="rgba(255,255,255,0.11)" stroke-width="1.3" />
        ${ticksSvg}

        <!-- Luminous active sweep track -->
        <circle cx="${cx}" cy="${cy}" r="84" fill="none" stroke="rgba(255,255,255,0.06)" stroke-width="4" stroke-dasharray="396 140" transform="rotate(135 ${cx} ${cy})" />
        <circle id="dial-active-ring" cx="${cx}" cy="${cy}" r="72" fill="none" stroke="#FF7A1A" stroke-width="2" stroke-dasharray="6 4" opacity="0.65" />

        <!-- Inner core rotor -->
        <circle cx="${cx}" cy="${cy}" r="62" fill="url(#dialCoreGrad)" stroke="rgba(255,255,255,0.16)" stroke-width="1.4" />
        <circle cx="${cx}" cy="${cy}" r="54" fill="none" stroke="rgba(255,255,255,0.06)" stroke-width="1" />

        <!-- Rotating kinetic needle assembly (zero SVG blur filter for buttery 60fps compositing) -->
        <g id="dial-needle-group" transform="rotate(-60 ${cx} ${cy})">
          <polygon points="${cx},${cy - 89} ${cx - 8},${cy - 59} ${cx + 8},${cy - 59}" fill="#FF7A1A" opacity="0.24" id="dial-needle-halo" />
          <polygon points="${cx},${cy - 86} ${cx - 5.5},${cy - 60} ${cx + 5.5},${cy - 60}" fill="#FF7A1A" id="dial-needle-tip" />
          <line x1="${cx}" y1="${cy - 62}" x2="${cx}" y2="${cy - 44}" stroke="#FFFFFF" stroke-width="1.8" stroke-linecap="round" />
        </g>

        ${detentsSvg}

        <!-- Center Readout -->
        <text x="${cx}" y="${cy - 10}" text-anchor="middle" fill="#6F809B" font-size="8.5" font-weight="800" letter-spacing="1.6" font-family="Adwaita Mono, monospace">PROFILE</text>
        <text id="dial-center-label" x="${cx}" y="${cy + 10}" text-anchor="middle" fill="#FFFFFF" font-size="14.5" font-weight="800" letter-spacing="1.6">BALANCED</text>
        <text id="dial-center-sub" x="${cx}" y="${cy + 26}" text-anchor="middle" fill="#FF7A1A" font-size="9.5" font-weight="700" font-family="Adwaita Mono, monospace">EC READY</text>
      </svg>
    `;

    wrap.querySelectorAll("[data-dial-profile]").forEach((node) => {
      node.addEventListener("click", () => {
        const prof = node.getAttribute("data-dial-profile");
        if (prof) selectProfile(prof);
      });
    });
  }

  function updateKineticDial(profile, force = false) {
    const key = PROFILE_META[profile] ? profile : "balanced";
    if (!force && state.activeProfile === key && document.body.getAttribute("data-profile") === key) return;
    const meta = PROFILE_META[key];
    state.activeProfile = key;
    document.body.setAttribute("data-profile", key);

    const needleGroup = document.getElementById("dial-needle-group");
    const needleTip = document.getElementById("dial-needle-tip");
    const needleHalo = document.getElementById("dial-needle-halo");
    const activeRing = document.getElementById("dial-active-ring");
    const centerLabel = document.getElementById("dial-center-label");
    const centerSub = document.getElementById("dial-center-sub");
    const codeEl = document.getElementById("dial-profile-code");
    const capEl = document.getElementById("dial-caption");

    if (needleGroup) needleGroup.setAttribute("transform", `rotate(${meta.angle} 118 118)`);
    if (needleTip) needleTip.setAttribute("fill", meta.color);
    if (needleHalo) needleHalo.setAttribute("fill", meta.color);
    if (activeRing) activeRing.setAttribute("stroke", meta.color);
    if (centerLabel) centerLabel.textContent = meta.label;
    if (centerSub) centerSub.setAttribute("fill", meta.color);
    if (codeEl) codeEl.textContent = meta.code;
    if (capEl) capEl.textContent = meta.caption;

    document.querySelectorAll(".detent-dot").forEach((dot) => {
      const k = dot.getAttribute("data-dot");
      dot.setAttribute("fill", k === key ? PROFILE_META[k].color : "#141C2A");
      dot.setAttribute("r", k === key ? "5.8" : "4.2");
    });

    document.querySelectorAll("button[data-profile]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-profile") === key);
    });
  }

  async function selectProfile(profile) {
    updateKineticDial(profile);
    await apiAction("set_thermal_profile", { profile });
    await pollTelemetry();
  }

  // ==========================================================================
  // NAVIGATION & VIEW SWITCHING
  // ==========================================================================
  function switchView(viewName, animate = true) {
    const valid = ["cockpit", "silicon", "overclock", "thermal", "chroma", "system", "drivers", "forge", "manual", "settings"];
    const target = valid.includes(viewName) ? viewName : "cockpit";
    state.activeView = target;

    document.querySelectorAll(".rail-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-view") === target);
    });
    document.getElementById("btn-top-manual")?.classList.toggle("active", target === "manual");
    document.querySelectorAll(".deck-view").forEach((sec) => {
      const isTarget = sec.id === `view-${target}`;
      sec.classList.toggle("active", isTarget);
      sec.classList.toggle("animate-in", isTarget && animate);
    });

    // Manage System Hub 2s refresh timer cleanly (only polls while SYSTEM view is active)
    if (state.sysPollTimer) {
      clearInterval(state.sysPollTimer);
      state.sysPollTimer = null;
    }
    if (target === "system") {
      loadSystemHub();
      state.sysPollTimer = setInterval(loadSystemHub, 2000);
    }

    // Hydrate newly opened view immediately from cached telemetry (zero stale values!)
    if (state.telemetry) {
      applyTelemetry(state.telemetry, true);
    }

    // Resize and immediately paint target view canvases
    const syncCanvases = () => {
      if (target === "cockpit") {
        if (cpuTurbine) { cpuTurbine._resize(); cpuTurbine.render(); }
        if (gpuTurbine) { gpuTurbine._resize(); gpuTurbine.render(); }
        if (scope) { scope.resize(); }
      } else if (target === "thermal" && fanCurve) {
        fanCurve.resize();
        fanCurve.render(performance.now() / 1000);
      } else if (target === "chroma" && chromaKb) {
        chromaKb.resize();
        chromaKb.render(performance.now() / 1000);
      } else if (target === "overclock") {
        if (state.ocTab === "autoscan" && ocScanChart) ocScanChart.resize();
        if (state.ocTab === "expert" && gpuVfCurve) gpuVfCurve.resize();
      }
    };
    syncCanvases();
    requestAnimationFrame(syncCanvases);

    if (target === "forge") {
      if (state.hardwareLab) renderLabTable();
      loadHardwareLab();
      loadAppState();
    } else if (target === "drivers") {
      loadDriverStatus();
      pollDriverJobStatus();
      loadFirmwareStatus(false);
    } else if (target === "settings") {
      syncSettingsUi();
    }
  }

  // ==========================================================================
  // TELEMETRY RECONCILIATION
  // ==========================================================================
  function applyTelemetry(t, viewSwitchHydrate = false) {
    if (!t || typeof t !== "object") return;
    state.telemetry = t;

    const sys = t.system || {};
    const drv = t.driver || {};
    const cpu = t.cpu || {};
    const rapl = cpu.rapl || {};
    const gpu = t.gpu || {};
    const dgpu = gpu.dgpu || {};
    const igpu = gpu.igpu || {};
    const fans = t.fans || {};
    const therm = t.thermals || {};
    const mem = t.memory || {};
    const pwr = t.power || {};
    const toggles = t.toggles || {};
    const rgb = t.rgb || {};
    const view = state.activeView;

    // Top bar identity & dynamic multi-hardware labels (always updated — memoized via lastText)
    const prodName = sys.product_name || "Acer Laptop";
    const boardName = sys.board_name || "System Board";
    const cpuModelShort = String(cpu.model || "Processor")
      .replace(/\(R\)|\(TM\)|Intel|AMD|CPU|@.*$/gi, "")
      .replace(/\s+/g, " ")
      .trim() || "Processor";
    const dgpuNameShort = String(dgpu.name || "Discrete GPU")
      .replace(/NVIDIA GeForce\s*/i, "")
      .replace(/AMD Radeon\s*/i, "Radeon ")
      .trim() || "Discrete GPU";
    const coreCount = Array.isArray(cpu.cores) ? cpu.cores.length : 0;

    setText("top-hw-tag", `${prodName} · ${boardName}`);
    setText("vital-kernel-meta", sys.kernel ? sys.kernel.split("-")[0] + " · LINUX" : "FEDORA");
    setText("vital-cpu-k", `SILICON // ${coreCount ? coreCount + "-CORE" : "CPU"}`);
    setText("vital-cpu-title", cpuModelShort);
    setText("vital-gpu-k", `DISCRETE GPU // ${String(dgpu.driver || "PCIe").toUpperCase()}`);
    setText("vital-gpu-title", dgpuNameShort);
    setText("oc-basic-gpu-title", `${dgpuNameShort.toUpperCase()} — QUICK OVERCLOCK`);
    setText("oc-basic-cpu-title", `${cpuModelShort.toUpperCase()} — QUICK OVERCLOCK`);
    setText("oc-exp-gpu-title", `${dgpuNameShort.toUpperCase()} — NVML EXPERT CONTROLS`);
    setText("oc-exp-cpu-title", `${cpuModelShort.toUpperCase()} — FIVR VOLTAGE (MSR 0x150), ENVELOPE & RAW MSR`);
    setText("oc-vf-title", `${dgpuNameShort.toUpperCase()} — INTERACTIVE V/F CURVE EDITOR`);
    setText("scan-btn-gpu", `${dgpuNameShort.toUpperCase()} GPU`);
    setText("scan-btn-cpu", `${cpuModelShort.toUpperCase()} CPU`);
    setText("oc-pill-cpu-txt", `${cpuModelShort.split(" ").slice(-1)[0] || "CPU"} POWER/MSR`);
    setText("oc-pill-gpu-txt", `${dgpuNameShort.slice(0, 14)} NVML`);
    setText("bench-cpu-title", `${cpuModelShort.toUpperCase()} — STRESS & BENCHMARK`);
    setText("bench-gpu-title", `${dgpuNameShort.toUpperCase()} — STRESS & BENCHMARK`);
    setText("about-chassis", prodName);
    setText("about-board", `${boardName} · BIOS ${sys.bios_version || "--"}`);
    setText("about-cpu", `${cpu.model || cpuModelShort}${coreCount ? ` (${coreCount} threads)` : ""}`);
    setText("about-gpu", `${dgpu.name || dgpuNameShort} + ${igpu.name || "Integrated GPU"}`);
    if (!state.pbAutoDetected && (cpu.model || dgpu.name)) {
      autoSelectHardwarePlaybooks(cpu.model || "", dgpu.name || "");
    }

    const cpuTemp = cpu.package_temp_c;
    const pkgW = rapl.package_w;
    setText("top-cpu-temp", cpuTemp != null ? formatTemp(cpuTemp, 1) : "--.-°C");
    setText("top-cpu-w", pkgW != null ? `${Number(pkgW).toFixed(0)}W` : "--W");

    const ocGpu = (t.overclock && t.overclock.gpu) || {};
    const gpuSleeping = Boolean(ocGpu.sleeping) || dgpu.runtime_status === "suspended";
    const gpuActive = !gpuSleeping && dgpu.runtime_status === "active";
    const topGpuPill = document.getElementById("top-gpu-pill");
    if (topGpuPill) topGpuPill.classList.toggle("d3cold", gpuSleeping);
    if (gpuSleeping) {
      setText("top-gpu-temp", "D3COLD");
      setText("top-gpu-w", "0W");
    } else {
      setText(
        "top-gpu-temp",
        dgpu.temp_c != null ? formatTemp(dgpu.temp_c, 0) : gpuActive ? "ACTIVE" : "STBY"
      );
      setText("top-gpu-w", dgpu.power_w != null ? `${Number(dgpu.power_w).toFixed(0)}W` : gpuActive ? "ON" : "D3");
    }
    setText("top-psys-w", rapl.psys_w != null ? `${Number(rapl.psys_w).toFixed(0)}W` : "--W");
    setText("top-bat-pct", pwr.battery_percent != null ? `${Math.round(pwr.battery_percent)}%` : "--%");
    setText("top-bat-ac", pwr.ac_online ? "AC" : "BAT");

    // Driver & Privilege Badges
    const backendRaw = String(drv.backend || "none").toLowerCase();
    const backendName = backendRaw.toUpperCase();
    const hasFullEc = backendRaw === "helion_ec" || backendRaw === "linuwu_sense";
    const drvBadge = document.getElementById("top-driver-badge");
    if (drvBadge) {
      setText("top-driver-badge", backendRaw === "none" ? "USERSPACE" : backendName);
      drvBadge.className = "status-badge " + (hasFullEc ? "ok" : backendRaw === "simulated" ? "" : "warn");
    }
    const privBadge = document.getElementById("top-priv-badge");
    if (privBadge) {
      setText("top-priv-badge", drv.privileged ? "ROOT" : "USER");
      privBadge.className = "status-badge priv" + (drv.privileged ? " ok" : "");
    }

    const beaconDot = document.getElementById("rail-beacon-dot");
    if (beaconDot) {
      if (hasFullEc) {
        beaconDot.className = "beacon-dot";
        setText("rail-beacon-label", "EC OK");
      } else if (backendRaw === "simulated") {
        beaconDot.className = "beacon-dot cyan";
        setText("rail-beacon-label", "SIM");
      } else {
        beaconDot.className = "beacon-dot warn";
        setText("rail-beacon-label", "WMI");
      }
    }

    // Active profile sync (only update dial when changed)
    if (toggles.thermal_profile && PROFILE_META[toggles.thermal_profile] && toggles.thermal_profile !== state.activeProfile) {
      updateKineticDial(toggles.thermal_profile);
    }

    // Always append oscilloscope rolling history on fresh polls (only renders canvas when cockpit is active)
    const sysZone = (therm.zones || []).find((z) => z.name === "SEN4" || z.name === "acpitz") || (therm.zones || [])[0];
    const sysTemp = sysZone ? sysZone.temp_c : cpuTemp ? cpuTemp - 12 : 38;
    if (scope && !viewSwitchHydrate) {
      scope.pushSample({
        cpuTemp: cpuTemp || 0,
        gpuTemp: dgpu.temp_c,
        pkgW: pkgW || 0,
        sysTemp: sysTemp || 0,
      });
    }

    const fanMode = String(fans.mode || "auto").toLowerCase();
    const cpuRpm = Number(fans.cpu_rpm) || 0;
    const gpuRpm = Number(fans.gpu_rpm) || 0;
    const cpuPwm = Number(fans.cpu_pwm_pct) || 0;
    const gpuPwm = Number(fans.gpu_pwm_pct) || 0;
    const cpuUsage = Number(cpu.usage_percent) || 0;

    // ---- VIEW-SCOPED DOM UPDATES (Zero hidden-view DOM churn!) ----
    if (view === "cockpit") {
      const dialSub = document.getElementById("dial-center-sub");
      if (dialSub) {
        setText(
          "dial-center-sub",
          hasFullEc ? "HELION_EC LIVE" : backendRaw === "simulated" ? "PHN16-73 SIM" : `${backendName} LIVE`
        );
      }
      if (scope) {
        const peaks = scope.getPeaks();
        setText("scope-val-cpu", cpuTemp != null ? formatTemp(cpuTemp, 1) : "--°C");
        setText("scope-val-gpu", dgpu.temp_c != null ? formatTemp(dgpu.temp_c, 1) : "STBY");
        setText("scope-val-pwr", pkgW != null ? `${Number(pkgW).toFixed(1)}W` : "--W");
        setText("scope-val-sys", sysTemp != null ? formatTemp(sysTemp, 1) : "--°C");
        setText(
          "scope-peak-readout",
          `PEAK CPU: ${formatTemp(peaks.peakCpu, 1)} · PEAK PKG: ${peaks.peakPkg.toFixed(1)}W`
        );
      }

      if (cpuTurbine) cpuTurbine.setData(cpuRpm, cpuPwm, fans.telemetry_available !== false);
      if (gpuTurbine) gpuTurbine.setData(gpuRpm, gpuPwm, fans.telemetry_available !== false);
      setText("fan-mode-readout", fanMode.toUpperCase());
      setText("turbine-cpu-rpm", fans.telemetry_available === false ? "EC N/A" : `${cpuRpm} RPM`);
      setText("turbine-cpu-pwm", `${cpuPwm}%`);
      setText("turbine-gpu-rpm", fans.telemetry_available === false ? "EC N/A" : `${gpuRpm} RPM`);
      setText("turbine-gpu-pwm", `${gpuPwm}%`);

      document.querySelectorAll("#cockpit-fan-pills .seg-btn").forEach((b) => {
        const m = b.getAttribute("data-fanmode");
        b.classList.toggle("active", m === fanMode || (m === "max" && fanMode === "manual" && cpuPwm === 100 && gpuPwm === 100));
      });

      syncSwitch("battery_limiter", Boolean(toggles.battery_limiter));
      syncSwitch("lcd_override", Boolean(toggles.lcd_override));
      syncSwitch("usb_charging", Boolean(toggles.usb_charging));
      syncSwitch("boot_sound", Boolean(toggles.boot_sound));
      syncSwitch("turbo_boost", toggles.turbo_boost !== false);
      syncSwitch("thermal_rgb", rgb.mode === "thermal");

      setText("vital-cpu-main", `${cpuUsage.toFixed(1)}% · ${Math.round(cpu.avg_freq_mhz || 0)} MHz`);
      setBar("vital-cpu-bar", cpuUsage);
      setText(
        "vital-cpu-sub",
        `PKG ${cpuTemp != null ? formatTemp(cpuTemp, 0) : "--"} · PL1 ${rapl.pl1_w ?? "--"}W / PL2 ${rapl.pl2_w ?? "--"}W`
      );

      if (gpuActive) {
        const hasTelemetry = dgpu.temp_c != null || dgpu.power_w != null;
        setText(
          "vital-gpu-main",
          hasTelemetry
            ? `${dgpu.temp_c != null ? formatTemp(dgpu.temp_c, 0) : "ACTIVE"} · ${dgpu.power_w != null ? dgpu.power_w.toFixed(0) + "W" : "ON"}`
            : `ACTIVE · ${String(dgpu.driver || "gpu").toUpperCase()}`
        );
        setBar("vital-gpu-bar", dgpu.usage_percent != null ? dgpu.usage_percent : 18);
        setText(
          "vital-gpu-sub",
          dgpu.vram_total_mb != null
            ? `VRAM ${dgpu.vram_used_mb ?? 0}/${dgpu.vram_total_mb} MB · ${dgpu.clock_mhz ?? "--"} MHz`
            : `PCI ${dgpu.pci || "02:00.0"} · iGPU ${igpu.driver || "xe"} ${igpu.clock_mhz ? igpu.clock_mhz + "MHz" : "active"}`
        );
      } else {
        setText("vital-gpu-main", "D3COLD STANDBY");
        setBar("vital-gpu-bar", 4);
        setText("vital-gpu-sub", `iGPU ${igpu.driver || "xe"} active · 0.0W draw`);
      }

      const memUsed = Number(mem.used_gb) || 0;
      const memTot = Number(mem.total_gb) || 32;
      const memPct = Number(mem.percent) || (memUsed / Math.max(1, memTot)) * 100;
      setText("vital-ram-main", `${memUsed.toFixed(1)} / ${memTot.toFixed(0)} GB`);
      setBar("vital-ram-bar", memPct);
      const dimms = therm.dimms || [];
      setText(
        "vital-ram-sub",
        dimms.length >= 2
          ? `DIMM A ${formatTemp(dimms[0].temp_c, 0)} · B ${formatTemp(dimms[1].temp_c, 0)}`
          : dimms.length === 1
          ? `DIMM ${formatTemp(dimms[0].temp_c, 0)}`
          : "DDR5 Dual Channel"
      );

      const nvmes = therm.nvme || [];
      setText(
        "vital-nvme-main",
        nvmes.length >= 2
          ? `${formatTemp(nvmes[0].temp_c, 0)} / ${formatTemp(nvmes[1].temp_c, 0)}`
          : nvmes.length === 1
          ? formatTemp(nvmes[0].temp_c, 0)
          : "--°C"
      );
      const nvmeMax = nvmes.reduce((m, d) => Math.max(m, Number(d.temp_c) || 0), 30);
      setBar("vital-nvme-bar", Math.min(100, ((nvmeMax - 20) / 60) * 100));
      setText(
        "vital-nvme-sub",
        `Wi-Fi RF: ${therm.wifi_temp_c != null ? formatTemp(therm.wifi_temp_c, 1) : "--"}`
      );

      const batPct = Number(pwr.battery_percent) || 0;
      setText(
        "vital-bat-main",
        `${Math.round(batPct)}% · ${pwr.battery_voltage_v != null ? Number(pwr.battery_voltage_v).toFixed(2) + "V" : "--V"}`
      );
      setBar("vital-bat-bar", batPct);
      setText(
        "vital-bat-sub",
        `Health ${pwr.battery_health_pct != null ? Number(pwr.battery_health_pct).toFixed(1) : "--"}% · ${pwr.battery_cycles ?? "--"} cyc`
      );
    } else if (view === "silicon") {
      if (siliconMap && Array.isArray(cpu.cores)) {
        siliconMap.update(cpu.cores);
        const pOn = cpu.cores.filter((c) => c.kind === "P" && c.online !== false).length;
        const eOn = cpu.cores.filter((c) => c.kind !== "P" && c.online !== false).length;
        setText("die-pcore-stat", `${pOn}/8 P-CORES ONLINE`);
        setText("die-ecore-stat", `${eOn}/16 E-CORES ONLINE`);
      }

      setText("rapl-pkg-val", rapl.package_w != null ? `${Number(rapl.package_w).toFixed(1)} W` : "N/A");
      setText("rapl-core-val", rapl.core_w != null ? `${Number(rapl.core_w).toFixed(1)} W` : "N/A");
      setText("rapl-uncore-val", rapl.uncore_w != null ? `${Number(rapl.uncore_w).toFixed(1)} W` : "N/A");
      setText("rapl-psys-val", rapl.psys_w != null ? `${Number(rapl.psys_w).toFixed(1)} W` : "N/A");
      setBar("rapl-pkg-bar", Math.min(100, ((Number(rapl.package_w) || 0) / 160) * 100));
      setBar("rapl-core-bar", Math.min(100, ((Number(rapl.core_w) || 0) / 130) * 100));
      setBar("rapl-uncore-bar", Math.min(100, ((Number(rapl.uncore_w) || 0) / 35) * 100));
      setBar("rapl-psys-bar", Math.min(100, ((Number(rapl.psys_w) || 0) / 230) * 100));

      if (!state.slidersDirty.rapl) {
        if (rapl.pl1_w != null) setSlider("slider-pl1", "val-pl1", Math.round(rapl.pl1_w), " W");
        if (rapl.pl2_w != null) setSlider("slider-pl2", "val-pl2", Math.round(rapl.pl2_w), " W");
        if (rapl.tau_s != null) setSlider("slider-tau", "val-tau", Math.round(rapl.tau_s), " s");
      }

      if (!state.slidersDirty.policy) {
        document.querySelectorAll("#governor-pills .seg-btn").forEach((b) => {
          b.classList.toggle("active", b.getAttribute("data-gov") === cpu.governor);
        });
        document.querySelectorAll("#epp-pills .seg-btn").forEach((b) => {
          b.classList.toggle("active", b.getAttribute("data-epp") === cpu.epp);
        });
      }

      setText("igpu-name", igpu.name || "Intel Arrow Lake-S Graphics");
      setText("igpu-state", String(igpu.status || "active").toUpperCase());
      setText("igpu-driver", `Driver: ${igpu.driver || "xe"} · PCI ${igpu.pci || "00:02.0"}`);
      setText("dgpu-name", dgpu.name || "NVIDIA GeForce RTX 5070 Ti Mobile");
      setText("dgpu-state", String(dgpu.runtime_status || "suspended").toUpperCase());
      setText(
        "dgpu-stats",
        gpuActive && dgpu.vram_total_mb != null
          ? `VRAM ${dgpu.vram_used_mb ?? 0}/${dgpu.vram_total_mb}MB · ${dgpu.power_w ?? "--"}W · ${dgpu.clock_mhz ?? "--"}MHz`
          : gpuActive
          ? `Driver: ${dgpu.driver || "nouveau"} · PCI ${dgpu.pci || "02:00.0"} · Active`
          : `Driver: ${dgpu.driver || "nvidia"} · PCIe D3Cold Suspended`
      );
    } else if (view === "thermal") {
      setText("thermal-fan-state", fanMode.toUpperCase());
      setText("mf-cpu-rpm", fans.telemetry_available === false ? "EC N/A" : `${cpuRpm} RPM`);
      setText("mf-cpu-pwm", `${cpuPwm}% PWM`);
      setText("mf-gpu-rpm", fans.telemetry_available === false ? "EC N/A" : `${gpuRpm} RPM`);
      setText("mf-gpu-pwm", `${gpuPwm}% PWM`);
      document.querySelectorAll("#thermal-fan-modes .seg-btn").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-fmode") === fanMode);
      });
      if (fanCurve) {
        fanCurve.setLivePoint(cpuTemp, cpuPwm, dgpu.temp_c ?? sysTemp, gpuPwm);
        if (fans.curves) fanCurve.setCurves(fans.curves);
      }
      renderHeatmap(therm, cpuTemp, dgpu.temp_c);
    } else if (view === "chroma") {
      if (chromaKb) {
        chromaKb.setTelemetry(cpuTemp, dgpu.temp_c ?? sysTemp, cpuUsage);
        if (!state.rgbUserDirty && rgb.mode) {
          state.rgbDraft = {
            mode: rgb.mode || "wave",
            brightness: rgb.brightness ?? 85,
            speed: rgb.speed ?? 5,
            direction: rgb.direction || "right",
            zones: Array.isArray(rgb.zones) && rgb.zones.length === 4 ? [...rgb.zones] : state.rgbDraft.zones,
            reactive_source: rgb.reactive_source || "none",
          };
          syncRgbControlsFromDraft();
        }
        chromaKb.setState(state.rgbDraft);
      }
      renderRgbHidStatus(rgb, drv);
    } else if (view === "forge") {
      renderForgeDriverSummary(drv);
    } else if (view === "overclock") {
      renderOverclockStudio(t);
    }
  }

  function formatSigned(val) {
    const n = Number(val) || 0;
    return n >= 0 ? `+${n}` : `${n}`;
  }

  function switchOcTab(tab) {
    const valid = ["basic", "playbooks", "expert", "autoscan", "bench", "saved"];
    const next = valid.includes(tab) ? tab : "basic";
    state.ocTab = next;
    document.querySelectorAll("#oc-mode-tabs .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-octab") === next);
    });
    document.getElementById("oc-pane-basic")?.classList.toggle("active", next === "basic");
    document.getElementById("oc-pane-playbooks")?.classList.toggle("active", next === "playbooks");
    document.getElementById("oc-pane-expert")?.classList.toggle("active", next === "expert");
    document.getElementById("oc-pane-autoscan")?.classList.toggle("active", next === "autoscan");
    document.getElementById("oc-pane-bench")?.classList.toggle("active", next === "bench");
    document.getElementById("oc-pane-saved")?.classList.toggle("active", next === "saved");
    if (next === "playbooks") {
      renderHardwarePlaybooks();
    } else if (next === "autoscan") {
      requestAnimationFrame(() => {
        if (ocScanChart) ocScanChart.resize();
      });
      pollOcScanStatus();
    } else if (next === "expert") {
      requestAnimationFrame(() => {
        if (gpuVfCurve) gpuVfCurve.resize();
      });
    } else if (next === "bench") {
      pollBenchStressStatus();
    } else if (next === "saved") {
      loadOcProfiles();
    }
  }

  function updateExpertGateButtons() {
    const armed = state.ocExpertArmed;
    const bar = document.getElementById("oc-interlock-bar");
    const lbl = document.getElementById("oc-expert-arm-label");
    if (bar) bar.classList.toggle("armed", armed);
    if (lbl) lbl.textContent = armed ? "ARMED" : "SAFE";

    const btnExpGpu = document.getElementById("btn-apply-gpu-oc-expert");
    if (btnExpGpu) btnExpGpu.disabled = !armed;

    const btnMsrW = document.getElementById("btn-msr-write");
    if (btnMsrW) btnMsrW.disabled = !armed;

    const btnVolt = document.getElementById("btn-apply-voltage");
    if (btnVolt) {
      btnVolt.disabled = !(armed && state.ocMsrCanWrite);
      btnVolt.title = !state.ocMsrCanWrite
        ? "Blocked by kernel lockdown or BIOS IA32_OC_LOCK"
        : !armed
        ? "Arm EXPERT INTERLOCK to apply FIVR voltages"
        : "Write FIVR voltage offsets via Intel OC Mailbox (MSR 0x150)";
    }

    const btnRatios = document.getElementById("btn-apply-ratios");
    if (btnRatios) {
      btnRatios.disabled = !(armed && state.ocMsrCanWrite);
      btnRatios.title = !state.ocMsrCanWrite
        ? "Blocked by kernel lockdown or BIOS IA32_OC_LOCK"
        : !armed
        ? "Arm EXPERT INTERLOCK to apply MSR 0x1AD Turbo Ratios"
        : "Write Turbo Ratio Multipliers via MSR 0x1AD";
    }

    const btnUncore = document.getElementById("btn-apply-uncore-oc");
    if (btnUncore) {
      btnUncore.disabled = !(armed && state.ocMsrCanWrite);
      btnUncore.title = !state.ocMsrCanWrite
        ? "Blocked by kernel lockdown or BIOS IA32_OC_LOCK"
        : !armed
        ? "Arm EXPERT INTERLOCK to apply MSR 0x620 Cache/Ring & Uncore OC"
        : "Write CPU Cache/Ring Ratio (MSR 0x620) & Uncore voltages (MSR 0x150)";
    }
  }

  function renderOverclockStudio(t) {
    const oc = t.overclock || {};
    const cpu = oc.cpu || {};
    const gpu = oc.gpu || {};
    const rapl = (t.cpu && t.cpu.rapl) || {};

    // Header readiness pills
    const msr = cpu.msr_status || {};
    state.ocMsrCanWrite = Boolean(msr.can_write);
    const cpuPill = document.getElementById("oc-pill-cpu");
    const cpuPillTxt = document.getElementById("oc-pill-cpu-txt");
    if (cpuPill && cpuPillTxt) {
      const pl4Txt = cpu.pl4_w != null ? `PL4 ${Math.round(cpu.pl4_w)}W` : "RAPL";
      const msrTxt = msr.can_write ? "MSR RW" : msr.oc_locked ? "OC_LOCK" : "MSR LOCKED";
      cpuPillTxt.textContent = `275HX · ${pl4Txt} · ${msrTxt}`;
      cpuPill.className = "oc-ready-pill " + (msr.can_write ? "ok" : "warn");
    }

    const gpuAvail = Boolean(gpu.available);
    const gpuSleeping = Boolean(gpu.sleeping) || (gpuAvail && (gpu.runtime_status === "suspended" || (t.gpu && t.gpu.dgpu && t.gpu.dgpu.runtime_status === "suspended")));
    const gpuPill = document.getElementById("oc-pill-gpu");
    const gpuPillTxt = document.getElementById("oc-pill-gpu-txt");
    if (gpuPill && gpuPillTxt) {
      if (gpuSleeping) {
        gpuPillTxt.textContent = "RTX 5070 Ti · D3COLD SLEEPING (0.0W)";
        gpuPill.className = "oc-ready-pill ok";
      } else if (gpuAvail) {
        gpuPillTxt.textContent = `RTX 5070 Ti · NVML ${gpu.driver_version || "LIVE"}`;
        gpuPill.className = "oc-ready-pill ok";
      } else {
        gpuPillTxt.textContent = "RTX 5070 Ti · NOUVEAU (REBOOT 7.3.11)";
        gpuPill.className = "oc-ready-pill warn";
      }
    }

    // Active preset highlight
    const activePreset = oc.active_preset || (state.appState && state.appState.overclock && state.appState.overclock.active_preset) || "stock";
    setText("oc-active-preset-meta", `ACTIVE // ${String(activePreset).toUpperCase()}`);
    document.querySelectorAll("#oc-preset-grid .oc-preset-card").forEach((card) => {
      card.classList.toggle("active", card.getAttribute("data-ocpreset") === activePreset);
    });

    // GPU Telemetry Strip, Nouveau Banner & D3cold Sleep Banner
    setText(
      "oc-gpu-driver-meta",
      gpuSleeping
        ? "D3COLD SLEEPING (0.0W)"
        : gpuAvail
        ? `NVML ${gpu.driver_version || ""} // GB205M`
        : "NOUVEAU // NVML STANDBY"
    );
    setText("oc-gpu-clk", gpuSleeping ? "SLEEP" : gpu.gpu_clock_mhz != null ? `${Math.round(gpu.gpu_clock_mhz)} MHz` : "-- MHz");
    setText("oc-gpu-memclk", gpuSleeping ? "SLEEP" : gpu.mem_clock_mhz != null ? `${Math.round(gpu.mem_clock_mhz)} MHz` : "-- MHz");
    setText("oc-gpu-temp", gpuSleeping ? "D3COLD" : gpu.temp_c != null ? `${Number(gpu.temp_c).toFixed(1)}°C` : "--°C");
    setText("oc-gpu-pwr", gpuSleeping ? "0.0 W" : gpu.power_w != null ? `${Number(gpu.power_w).toFixed(1)} W` : "-- W");
    setText("oc-gpu-pstate", gpuSleeping ? "D3COLD" : gpu.pstate || (gpuAvail ? "P8" : "STBY"));

    const nouveauBanner = document.getElementById("oc-nouveau-banner");
    const nouveauTxt = document.getElementById("oc-nouveau-banner-text");
    if (nouveauBanner) {
      nouveauBanner.classList.toggle("hidden", gpuAvail);
      if (!gpuAvail && nouveauTxt && gpu.reason) {
        nouveauTxt.textContent = gpu.reason;
      }
    }
    const d3coldBanner = document.getElementById("oc-d3cold-banner");
    if (d3coldBanner) {
      d3coldBanner.classList.toggle("hidden", !gpuSleeping);
    }

    // Throttle Reason LEDs
    const reasons = new Set((gpu.throttle_reasons || []).map((r) => String(r).toLowerCase()));
    const thMap = {
      pwr: reasons.has("sw_power_cap") || reasons.has("hw_power_brake"),
      therm: reasons.has("sw_thermal") || reasons.has("hw_thermal"),
      vrel: reasons.has("hw_slowdown"),
      sw: reasons.has("app_clocks") || reasons.has("display_clock"),
      sync: reasons.has("sync_boost"),
    };
    document.querySelectorAll("#oc-throttle-leds .t-led").forEach((el) => {
      const k = el.getAttribute("data-th");
      const active = Boolean(thMap[k]);
      el.classList.toggle("active", active);
      el.classList.toggle("amber", active && (k === "pwr" || k === "sw" || k === "sync"));
    });

    // Dynamic VBIOS TGP range + GPU sliders sync
    const pMin = Math.round(gpu.power_min_w ?? 50);
    const pMax = Math.round(gpu.power_max_w ?? 140);
    const tgpEl = document.getElementById("oc-gpu-tgp");
    const expTgpEl = document.getElementById("oc-exp-gpu-tgp");
    if (tgpEl) { tgpEl.min = pMin; tgpEl.max = pMax; }
    if (expTgpEl) { expTgpEl.min = pMin; expTgpEl.max = pMax; }
    const ticksEl = document.getElementById("oc-gpu-tgp-ticks");
    if (ticksEl) {
      const step = (pMax - pMin) / 4;
      ticksEl.innerHTML = [0, 1, 2, 3, 4].map((i) => `<span>${Math.round(pMin + step * i)}W</span>`).join("");
    }

    if (!state.slidersDirty.ocGpu) {
      const gOff = Math.round(gpu.gpu_offset_mhz ?? 0);
      const mOff = Math.round(gpu.mem_offset_mhz ?? 0);
      const tgp = Math.round(gpu.power_limit_w ?? gpu.power_default_w ?? 115);
      setSliderSigned("oc-gpu-core", "val-oc-gpu-core", Math.max(-300, Math.min(350, gOff)), " MHz");
      setSliderSigned("oc-gpu-mem", "val-oc-gpu-mem", Math.max(-500, Math.min(2000, mOff)), " MHz");
      setSlider("oc-gpu-tgp", "val-oc-gpu-tgp", Math.max(pMin, Math.min(pMax, tgp)), " W");

      setSliderSigned("oc-exp-gpu-core", "val-oc-exp-gpu-core", gOff, " MHz");
      setSliderSigned("oc-exp-gpu-mem", "val-oc-exp-gpu-mem", mOff, " MHz");
      setSlider("oc-exp-gpu-tgp", "val-oc-exp-gpu-tgp", Math.max(pMin, Math.min(pMax, tgp)), " W");

      const gpuLocked = gpu.locked_gpu_min_mhz != null && gpu.locked_gpu_max_mhz != null;
      const memLocked = gpu.locked_mem_min_mhz != null && gpu.locked_mem_max_mhz != null;
      setSwitchById("oc-lock-gpu-toggle", gpuLocked);
      setSwitchById("oc-lock-mem-toggle", memLocked);
      if (gpuLocked) {
        setInputVal("oc-lock-gpu-min", gpu.locked_gpu_min_mhz);
        setInputVal("oc-lock-gpu-max", gpu.locked_gpu_max_mhz);
      }
      if (memLocked) {
        setInputVal("oc-lock-mem-min", gpu.locked_mem_min_mhz);
        setInputVal("oc-lock-mem-max", gpu.locked_mem_max_mhz);
      }
      setSwitchById("oc-toggle-persist", Boolean(gpu.persistence_mode));
    }

    // Expert GPU spec box
    setText("oc-exp-gpu-vbios", gpu.vbios ? `VBIOS ${gpu.vbios}` : "VBIOS --");
    setText("oc-exp-pcie", gpu.pcie_gen ? `Gen${gpu.pcie_gen} x${gpu.pcie_width || "?"}` : "--");
    setText("oc-exp-drv", gpu.driver_version || (gpuAvail ? "nvidia" : "nouveau"));
    const bitmask = gpu.throttle_bitmask ? ` (${gpu.throttle_bitmask})` : "";
    setText("oc-exp-throttles", (reasons.size ? Array.from(reasons).join(", ").toUpperCase() : "NONE") + bitmask);

    // CPU Live Readback + Sliders
    const pl1 = cpu.pl1_w ?? rapl.pl1_w;
    const pl2 = cpu.pl2_w ?? rapl.pl2_w;
    const pl4 = cpu.pl4_w;
    const tau = cpu.tau_s ?? rapl.tau_s;
    setText("oc-cpu-pl1-live", pl1 != null ? `${Math.round(pl1)} W` : "-- W");
    setText("oc-cpu-pl2-live", pl2 != null ? `${Math.round(pl2)} W` : "-- W");
    setText("oc-cpu-pl4-live", pl4 != null ? `${Math.round(pl4)} W` : "-- W");
    setText("oc-cpu-temp-live", t.cpu && t.cpu.package_temp_c != null ? `${Number(t.cpu.package_temp_c).toFixed(1)}°C` : "--°C");

    if (!state.slidersDirty.ocCpu) {
      if (pl1 != null) setSlider("oc-cpu-pl1", "val-oc-cpu-pl1", Math.round(pl1), " W");
      if (pl2 != null) setSlider("oc-cpu-pl2", "val-oc-cpu-pl2", Math.round(pl2), " W");
      if (pl4 != null) setSlider("oc-cpu-pl4", "val-oc-cpu-pl4", Math.round(pl4), " W");
      if (tau != null) setSlider("oc-cpu-tau", "val-oc-cpu-tau", Math.round(tau), " s");
      if (cpu.hwp_dynamic_boost != null) setSwitchById("oc-toggle-hwp", Boolean(cpu.hwp_dynamic_boost));
      if (cpu.turbo_boost != null) setSwitchById("oc-toggle-turbo", Boolean(cpu.turbo_boost));
      if (cpu.p_min_mhz != null) setInputVal("oc-pmin-mhz", Math.round(cpu.p_min_mhz));
      if (cpu.p_max_mhz != null) setInputVal("oc-pmax-mhz", Math.round(cpu.p_max_mhz));
      if (cpu.e_min_mhz != null) setInputVal("oc-emin-mhz", Math.round(cpu.e_min_mhz));
      if (cpu.e_max_mhz != null) setInputVal("oc-emax-mhz", Math.round(cpu.e_max_mhz));
      if (cpu.min_perf_pct != null) setSlider("oc-min-perf", "val-oc-min-perf", Math.round(cpu.min_perf_pct), "%");
      if (cpu.max_perf_pct != null) setSlider("oc-max-perf", "val-oc-max-perf", Math.round(cpu.max_perf_pct), "%");
    }

    // MSR Hardware Gate Badges
    const lockMode = String(msr.lockdown_mode || "unknown").toUpperCase();
    const gLockdown = document.getElementById("gate-lockdown");
    if (gLockdown) {
      gLockdown.textContent = `LOCKDOWN: ${lockMode}`;
      gLockdown.className = "gate-badge " + (lockMode === "NONE" ? "ok" : "err");
    }
    const gMsr = document.getElementById("gate-msr-dev");
    if (gMsr) {
      const mText = msr.msr_writable ? "RW" : msr.msr_device_present ? "RO / ROOT REQ" : "NO /dev/cpu/0/msr";
      gMsr.textContent = `/dev/cpu/0/msr: ${mText}`;
      gMsr.className = "gate-badge " + (msr.msr_writable ? "ok" : "warn");
    }
    const gOc = document.getElementById("gate-oc-lock");
    if (gOc) {
      const oText = msr.oc_locked === true ? "LOCKED" : msr.oc_locked === false ? "UNLOCKED" : "UNKNOWN";
      gOc.textContent = `IA32_OC_LOCK: ${oText}`;
      gOc.className = "gate-badge " + (msr.oc_locked === false ? "ok" : msr.oc_locked === true ? "err" : "warn");
    }
    setText("oc-msr-canwrite-tag", msr.can_write ? "FIVR UNLOCKED" : "FIVR GATED");
    setText("gate-reason-text", msr.reason || (msr.can_write ? "MSR OC Mailbox 0x150 ready for voltage writes." : "FIVR voltage writes gated by kernel lockdown or BIOS OC lock."));

    // FIVR Voltage Sliders
    if (!state.slidersDirty.ocVolt && cpu.voltage_offsets_mv) {
      const v = cpu.voltage_offsets_mv;
      setSliderSigned("oc-mv-pcore", "val-oc-mv-pcore", Math.round(v.p_core ?? 0), " mV");
      setSliderSigned("oc-mv-ecore", "val-oc-mv-ecore", Math.round(v.e_core ?? 0), " mV");
      setSliderSigned("oc-mv-ring", "val-oc-mv-ring", Math.round(v.ring_cache ?? 0), " mV");
      setSliderSigned("oc-mv-igpu", "val-oc-mv-igpu", Math.round(v.igpu ?? 0), " mV");
      setSliderSigned("oc-mv-sa", "val-oc-mv-sa", Math.round(v.system_agent ?? 0), " mV");
    }

    // 275HX Turbo Ratio Multipliers (MSR 0x1AD)
    if (!state.slidersDirty.ocRatios) {
      if (cpu.p_core_max_ratio != null) setRatioSlider("oc-ratio-pmax", "val-oc-ratio-pmax", Math.round(cpu.p_core_max_ratio));
      if (cpu.p_core_all_ratio != null) setRatioSlider("oc-ratio-pall", "val-oc-ratio-pall", Math.round(cpu.p_core_all_ratio));
      if (cpu.e_core_max_ratio != null) setRatioSlider("oc-ratio-emax", "val-oc-ratio-emax", Math.round(cpu.e_core_max_ratio));
      if (cpu.e_core_all_ratio != null) setRatioSlider("oc-ratio-eall", "val-oc-ratio-eall", Math.round(cpu.e_core_all_ratio));
    }

    // Live Auto-Scan telemetry sync
    if (oc.scan) {
      renderAutoScanState(oc.scan);
    }

    // Live GPU Wake Process Inspector (OC -> BASIC)
    const wakeProcs = Array.isArray(gpu.wake_processes)
      ? gpu.wake_processes
      : Array.isArray(gpu.gpu_wake_processes)
      ? gpu.gpu_wake_processes
      : [];
    const wakeStrip = document.getElementById("oc-gpu-wake-strip");
    if (wakeStrip) {
      wakeStrip.classList.toggle("awake-warn", wakeProcs.length > 0);
      if (wakeProcs.length > 0) {
        const listTxt = wakeProcs.slice(0, 4).map((p) => `${p.name} (${p.pid})`).join(", ");
        setText("oc-gpu-wake-val", `HELD AWAKE BY: ${listTxt}${wakeProcs.length > 4 ? ` +${wakeProcs.length - 4}` : ""}`);
      } else if (gpuSleeping) {
        setText("oc-gpu-wake-val", "0 apps holding dGPU · 0.0W D3cold active");
      } else {
        setText("oc-gpu-wake-val", "0 user apps holding /dev/nvidia0 (P8 / driver idle)");
      }
    }

    // Live iGPU Clock Control (works live with Secure Boot ON!)
    const igpuOc = oc.igpu || oc.igpu_oc || cpu.igpu_oc || null;
    if (igpuOc && typeof igpuOc === "object") {
      const avail = Boolean(igpuOc.available);
      const curM = igpuOc.cur_mhz != null ? Math.round(igpuOc.cur_mhz) : "--";
      const hwMin = Math.round(igpuOc.hw_min_mhz ?? 300);
      const hwMax = Math.round(igpuOc.hw_max_mhz ?? 2000);
      setText("igpu-live-badge", avail ? `iGPU LIVE: ${curM} MHz (${String(igpuOc.vendor || "iGPU").toUpperCase()})` : "iGPU SYSFS N/A");
      setText(
        "igpu-hw-range-meta",
        `HW Range: ${hwMin}–${hwMax} MHz · Vendor: ${String(igpuOc.vendor || "iGPU").toUpperCase()} · Current: ${curM} MHz`
      );
      for (const sid of ["oc-igpu-min", "oc-igpu-max", "oc-igpu-boost"]) {
        const el = document.getElementById(sid);
        if (el) { el.min = hwMin; el.max = hwMax; }
      }
      if (!state.slidersDirty.igpuOc && avail) {
        if (igpuOc.min_mhz != null) setSlider("oc-igpu-min", "val-oc-igpu-min", Math.round(igpuOc.min_mhz), " MHz");
        if (igpuOc.max_mhz != null) setSlider("oc-igpu-max", "val-oc-igpu-max", Math.round(igpuOc.max_mhz), " MHz");
        if (igpuOc.boost_mhz != null) setSlider("oc-igpu-boost", "val-oc-igpu-boost", Math.round(igpuOc.boost_mhz), " MHz");
      }
    }

    // CPU Cache / Ring Ratio (MSR 0x620) & Uncore Voltages
    const uncore = cpu.uncore_oc || null;
    if (uncore && !state.slidersDirty.uncoreOc) {
      if (uncore.ring_min_ratio != null) setRatioSlider("oc-ring-min", "val-oc-ring-min", Math.round(uncore.ring_min_ratio));
      if (uncore.ring_max_ratio != null) setRatioSlider("oc-ring-max", "val-oc-ring-max", Math.round(uncore.ring_max_ratio));
      if (uncore.ring_mv != null) setSliderSigned("oc-uncore-ring-mv", "val-oc-uncore-ring-mv", Math.round(uncore.ring_mv), " mV");
      if (uncore.sa_mv != null) setSliderSigned("oc-uncore-sa-mv", "val-oc-uncore-sa-mv", Math.round(uncore.sa_mv), " mV");
      if (uncore.igpu_mv != null) setSliderSigned("oc-uncore-igpu-mv", "val-oc-uncore-igpu-mv", Math.round(uncore.igpu_mv), " mV");
    }

    // Live Bench/Stress telemetry sync
    if (oc.bench_stress) {
      renderBenchStress(oc.bench_stress);
    }

    // Update Secure Boot & UVP guide live badges
    setText("sec-guide-sb-badge", `LOCKDOWN: ${lockMode}`);
    setText("sec-guide-oclock-badge", `IA32_OC_LOCK: ${msr.oc_locked === true ? "LOCKED" : msr.oc_locked === false ? "UNLOCKED" : "MSR 0x194"}`);

    // Thermal Ceiling Limits (HW TCC + GPU Guard)
    const tl = oc.temp_limits || {};
    if (tl.cpu_max_temp_c != null || tl.gpu_max_temp_c != null) {
      const cMax = tl.cpu_max_temp_c != null ? Math.round(tl.cpu_max_temp_c) : 92;
      const gMax = tl.gpu_max_temp_c != null ? Math.round(tl.gpu_max_temp_c) : 83;
      const tccOff = tl.cpu_tcc_offset != null ? Math.round(tl.cpu_tcc_offset) : 105 - cMax;
      setText("oc-tcc-hw-badge", `HW TCC: ${formatTemp(cMax, 0)} (OFFSET ${tccOff})`);
      setText(
        "oc-gpu-vbios-markers",
        `(${formatTemp(tl.gpu_vbios_gps_c ?? 87, 0)} GPS · ${formatTemp(tl.gpu_vbios_max_c ?? 89, 0)} MAX · ${formatTemp(tl.gpu_vbios_slowdown_c ?? 99, 0)} SLOW)`
      );
      if (!state.slidersDirty.tempLimits) {
        const cs = document.getElementById("oc-limit-cpu-temp");
        const gs = document.getElementById("oc-limit-gpu-temp");
        if (cs) cs.value = cMax;
        if (gs) gs.value = gMax;
        setText("val-oc-limit-cpu-temp", formatTemp(cMax, 0));
        setText("val-oc-limit-gpu-temp", formatTemp(gMax, 0));
        if (tl.gpu_temp_guard_enabled != null) {
          setSwitchById("oc-toggle-gpu-guard", Boolean(tl.gpu_temp_guard_enabled));
        }
      }
    }

    // GPU V/F Curve Editor live sync
    if (gpuVfCurve) {
      if (gpu.vf_curve && !state.slidersDirty.vfCurve) {
        gpuVfCurve.setCurveState(gpu.vf_curve);
        syncVfHeaderReadout();
      }
      gpuVfCurve.setLiveOperating(gpuSleeping ? null : gpu.gpu_clock_mhz);
    }

    // 24-Core Per-Core Clock Tuner live sync
    if (t.cpu && Array.isArray(t.cpu.cores)) {
      renderPerCoreTuner(t.cpu.cores);
    }

    updateExpertGateButtons();
  }

  function renderPerCoreTuner(cores) {
    const pGrid = document.getElementById("pc-tiles-p");
    const eGrid = document.getElementById("pc-tiles-e");
    if (!pGrid || !eGrid || !Array.isArray(cores) || !cores.length) return;

    const makeHtml = (c) => {
      const isP = c.kind === "P";
      const fav = Boolean(c.favored) || (isP && Number(c.hw_max_mhz || c.max_mhz) >= 5400);
      const sel = c.id === state.selectedPerCoreId;
      const on = c.online !== false;
      const tag = `${isP ? "P" : "E"}${String(c.id).padStart(2, "0")}`;
      const curG = on && c.freq_mhz ? `${(Number(c.freq_mhz) / 1000).toFixed(2)}G` : "OFF";
      const capM = Math.round(Number(c.max_mhz || c.hw_max_mhz || (isP ? 5300 : 4700)));
      return `<button type="button" class="pc-tile ${isP ? "p-core" : "e-core"}${sel ? " selected" : ""}${!on ? " offline" : ""}" data-pcid="${c.id}">
        <span class="pc-tile-top mono"><span>${tag}</span>${fav ? '<span class="pc-star">★</span>' : ""}</span>
        <span class="pc-tile-mhz mono">${curG}</span>
        <span class="pc-tile-cap mono">cap ${capM}</span>
      </button>`;
    };

    const pCores = cores.filter((c) => c.kind === "P");
    const eCores = cores.filter((c) => c.kind !== "P");
    pGrid.innerHTML = pCores.map(makeHtml).join("");
    eGrid.innerHTML = eCores.map(makeHtml).join("");

    const bindClicks = (root) => {
      root.querySelectorAll("[data-pcid]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.selectedPerCoreId = Number(btn.getAttribute("data-pcid"));
          state.perCoreDirty = false;
          renderPerCoreTuner(cores);
        });
      });
    };
    bindClicks(pGrid);
    bindClicks(eGrid);

    const selCore = cores.find((c) => c.id === state.selectedPerCoreId) || cores[0];
    if (selCore) {
      const isP = selCore.kind === "P";
      const hwMin = Math.round(Number(selCore.hw_min_mhz || 800));
      const hwMax = Math.round(Number(selCore.hw_max_mhz || (isP ? 5400 : 4700)));
      const ocCeil = isP ? 6200 : 5400;
      const curMin = Math.round(Number(selCore.min_mhz || hwMin));
      const curMax = Math.round(Number(selCore.target_max_mhz || selCore.max_mhz || hwMax));
      const fav = Boolean(selCore.favored) || (isP && hwMax >= 5400);
      const tag = `${isP ? "P" : "E"}${String(selCore.id).padStart(2, "0")}`;

      setText(
        "pc-selected-badge",
        `${tag}${fav ? " ★ FAVORED" : ""} · ${hwMax} MHz STOCK / ${ocCeil} OC · ${selCore.temp_c != null ? formatTemp(selCore.temp_c, 0) : "--"} · ${Math.round(selCore.freq_mhz || 0)} MHz LIVE`
      );
      setText("btn-pc-sync-cluster", isP ? "SYNC TO ALL P-CORES" : "SYNC TO ALL E-CORES");

      const minS = document.getElementById("pc-min-slider");
      const maxS = document.getElementById("pc-max-slider");
      if (minS) { minS.min = hwMin; minS.max = hwMax; }
      if (maxS) { maxS.min = hwMin; maxS.max = ocCeil; }
      if (!state.perCoreDirty) {
        setSlider("pc-min-slider", "val-pc-min", Math.max(hwMin, Math.min(hwMax, curMin)), " MHz");
        setSlider("pc-max-slider", "val-pc-max", Math.max(hwMin, Math.min(ocCeil, curMax)), " MHz");
      }
      updatePerCoreOcBadge(Number(maxS?.value || curMax), hwMax);

      const onSw = document.getElementById("pc-toggle-online");
      if (onSw) {
        onSw.setAttribute("aria-checked", selCore.online !== false ? "true" : "false");
        onSw.disabled = selCore.id === 0;
      }
      setText("pc-online-lbl", selCore.id === 0 ? "BSP LOCKED" : selCore.online !== false ? "ONLINE" : "PARKED");
    }
  }

  function updatePerCoreOcBadge(targetMhz, hwMaxMhz) {
    const badge = document.getElementById("pc-oc-zone-badge");
    if (!badge) return;
    const isOc = targetMhz > hwMaxMhz;
    badge.classList.toggle("hidden", !isOc);
    if (isOc) {
      setText("pc-oc-zone-badge", `OC TARGET: ${targetMhz} MHz (${Math.round(targetMhz / 100)}x MSR)`);
    }
  }

  function syncVfHeaderReadout() {
    if (!gpuVfCurve) return;
    const sel = gpuVfCurve.getSelectedPoint();
    const capTxt = sel.flattenEnabled && sel.flattenMhz ? ` · CAP ${sel.flattenMhz} MHz` : "";
    setText("vf-selected-readout", `${sel.mv} mV · ${sel.mhz} MHz (${formatSigned(sel.deltaMhz)} MHz${capTxt})`);
    setSliderSigned("vf-shift-slider", "val-vf-shift", sel.offsetMhz, " MHz");
  }

  // ==========================================================================
  // VIEW 6: DRIVERS TAB (STATUS AUDIT & STREAMING JOB CONSOLE)
  // ==========================================================================
  function renderDriverStatus(d) {
    if (!d || typeof d !== "object") return;
    const g = d.gpu_driver || {};
    const ec = d.ec_driver || {};

    const activeMap = {
      "nvidia-open": `NVIDIA Official Open ${g.version || ""} (${g.license || "Dual MIT/GPL"})`,
      "nvidia-proprietary": `NVIDIA Proprietary ${g.version || ""}`,
      nouveau: "Open-Source Nouveau (In-Tree DRM)",
      none: "No Discrete GPU Driver Active",
    };
    setText("drv-gpu-active-name", activeMap[g.active_driver] || String(g.active_driver || "Unknown"));

    const setGate = (id, text, ok) => {
      const el = document.getElementById(id);
      if (!el) return;
      setText(id, text);
      el.className = "gate-badge " + (ok ? "ok" : "warn");
    };
    setGate("drv-pill-cuda", `CUDA: ${g.cuda_installed ? "READY" : "NOT INSTALLED"}`, Boolean(g.cuda_installed));
    setGate("drv-pill-nvml", `NVML: ${g.nvml_available ? "AVAILABLE" : "UNAVAILABLE"}`, Boolean(g.nvml_available));
    setGate("drv-pill-rpmf", `RPM FUSION: ${g.rpmfusion_enabled ? "ENABLED" : "DISABLED"}`, Boolean(g.rpmfusion_enabled));
    setGate("drv-pill-rtd3", `RTD3: ${g.rtd3_status || "UNKNOWN"}`, String(g.rtd3_status || "").toLowerCase().includes("enabled"));

    document.querySelectorAll("#drv-gpu-cards .drv-action-card").forEach((c) => {
      const job = c.getAttribute("data-drvjob");
      const isActive =
        (job === "install_nvidia_open" && g.active_driver === "nvidia-open") ||
        (job === "install_nvidia_proprietary" && g.active_driver === "nvidia-proprietary") ||
        (job === "switch_nouveau" && g.active_driver === "nouveau") ||
        (job === "install_cuda" && Boolean(g.cuda_installed));
      c.classList.toggle("active-drv", isActive);
    });

    setText("drv-ec-ver-badge", ec.version ? `v${ec.version}` : "helion_ec");
    setText("drv-ec-loaded", ec.loaded ? "LOADED" : "NOT LOADED");
    setText("drv-ec-mok", ec.mok_enrolled ? "ENROLLED" : String(ec.secure_boot || "UNKNOWN").toUpperCase());
    setText("drv-ec-daemon", ec.heliond_active ? "ACTIVE" : "INACTIVE");
    setText("drv-ec-udev", ec.udev_installed ? "INSTALLED" : "MISSING");

    const dkmsLines = Array.isArray(ec.dkms_status) && ec.dkms_status.length
      ? ec.dkms_status.join(" | ")
      : "No DKMS helion-ec builds registered";
    setText("drv-dkms-list", `DKMS: ${dkmsLines}`);

    const sysList = document.getElementById("drv-sys-list");
    if (sysList && Array.isArray(d.system_drivers)) {
      sysList.innerHTML = d.system_drivers
        .map(
          (s) => `
          <div class="drv-sys-row">
            <span style="color:var(--text-primary);font-weight:700">${escapeHtml(s.name)}</span>
            <span class="mono" style="color:${s.status === "ok" ? "#10E88A" : "#FFB800"}">${escapeHtml(s.detail || s.status)}</span>
          </div>
        `
        )
        .join("");
    }

    // UEFI Secure Boot & MOK Manager Guide live telemetry
    const mok = ec.mok_info || {};
    const sbState = String(mok.secure_boot || ec.secure_boot || "unknown").toUpperCase();
    const sbEl = document.getElementById("mok-sb-badge");
    if (sbEl) {
      setText("mok-sb-badge", `SECURE BOOT: ${sbState}`);
      sbEl.className = "gate-badge " + (sbState === "ENABLED" ? "ok" : "warn");
    }
    const dkEl = document.getElementById("mok-dkms-badge");
    if (dkEl) {
      const dkText = mok.dkms_key_enrolled
        ? "ENROLLED"
        : mok.dkms_key_pending
        ? "PENDING REBOOT"
        : ec.mok_enrolled
        ? "ENROLLED"
        : "NOT ENROLLED";
      setText("mok-dkms-badge", `DKMS KEY: ${dkText}`);
      dkEl.className = "gate-badge " + (dkText === "ENROLLED" ? "ok" : "warn");
    }
    const enrolled = Array.isArray(mok.enrolled_keys) ? mok.enrolled_keys : [];
    const pending = Array.isArray(mok.pending_keys) ? mok.pending_keys : [];
    const keyLines = [];
    if (enrolled.length) keyLines.push(`Enrolled (${enrolled.length}): ${enrolled.slice(0, 3).join(" · ")}`);
    if (pending.length) keyLines.push(`Pending Reboot (${pending.length}): ${pending.slice(0, 2).join(" · ")}`);
    if (!keyLines.length) keyLines.push(`MOK Public Key: ${mok.mok_pub_path || "/var/lib/dkms/mok.pub"} (${mok.mok_pub_exists ? "present" : "ready on DKMS build"})`);
    setText("mok-keys-list", keyLines.join(" | "));
    setText("mok-header-state", `SB: ${sbState} // ${mok.dkms_key_enrolled || ec.mok_enrolled ? "TRUSTED" : "ENROLL READY"}`);

    if (d.job_status) {
      renderDriverJobStatus(d.job_status);
    }
  }

  async function loadDriverStatus() {
    const res = await apiAction("get_driver_status", {}, true);
    if (!res || !res.ok || !res.result) return;
    renderDriverStatus(res.result);
  }

  function renderFirmwareCenter(raw) {
    const fw = raw && raw.bios ? raw : raw && raw.firmware ? raw.firmware : null;
    if (!fw || typeof fw !== "object") return;
    state.firmwareStatus = fw;

    const bios = fw.bios || {};
    const lvfs = fw.lvfs || {};

    // 1. Installed BIOS
    setText("bios-installed-ver", bios.installed_version || "--");
    setText("bios-ec-tag", bios.ec_version ? `EC ${bios.ec_version}` : bios.board_name || "DMI");
    const instMetaParts = [bios.bios_vendor, bios.bios_date, bios.board_name].filter(Boolean);
    setText("bios-installed-meta", instMetaParts.join(" · ") || "Live DMI firmware");

    // 2. Latest Known (Manifest)
    setText("bios-latest-ver", bios.latest_known_version || "--");
    const st = String(bios.status || "unknown").toLowerCase();
    const stEl = document.getElementById("bios-status-pill");
    if (stEl) {
      if (st === "up_to_date") {
        setText("bios-status-pill", "UP TO DATE");
        stEl.className = "gate-badge ok mono";
      } else if (st === "update_available") {
        setText("bios-status-pill", "UPDATE AVAILABLE");
        stEl.className = "gate-badge mono";
      } else if (st === "newer_than_manifest") {
        setText("bios-status-pill", "NEWER");
        stEl.className = "gate-badge cyan mono";
      } else {
        setText("bios-status-pill", "UNKNOWN");
        stEl.className = "gate-badge mono";
      }
    }
    const srcTag = bios.manifest_source ? String(bios.manifest_source).toUpperCase() : "LOCAL";
    setText(
      "bios-manifest-meta",
      `Manifest (${srcTag})${bios.latest_release_date ? " · Released " + bios.latest_release_date : ""}`
    );
    setText("bios-manifest-notes", bios.manifest_notes || "");

    // Acer Support Link button
    const acerBtn = document.getElementById("btn-bios-open-acer");
    if (acerBtn) {
      const modelCode = bios.model_code || "PHN16-73";
      acerBtn.textContent = `OPEN ACER ${modelCode} BIOS PAGE ↗`;
      acerBtn.setAttribute(
        "data-url",
        bios.official_acer_url || `https://www.acer.com/us-en/support/product-support/${modelCode}/downloads`
      );
    }

    // BIOS firmware-attributes status pill
    const fwAttrSupported = Boolean(fw.bios_attributes_supported || bios.bios_attributes_supported);
    const fwAttrCount = Number(fw.bios_attributes_count ?? bios.bios_attributes_count ?? 0);
    const fwAttrEl = document.getElementById("bios-fwattr-pill");
    if (fwAttrEl) {
      if (fwAttrSupported) {
        setText("bios-fwattr-pill", `BIOS KNOBS: ${fwAttrCount} EXPOSED`);
        fwAttrEl.className = "gate-badge ok mono";
      } else {
        setText("bios-fwattr-pill", "BIOS KNOBS: UEFI ONLY (INSYDE)");
        fwAttrEl.className = "gate-badge mono";
      }
      const note = fw.bios_attributes_note || bios.bios_attributes_note || bios.note;
      if (note) fwAttrEl.title = String(note);
    }

    // 3. LVFS Firmware Status
    const devList = Array.isArray(lvfs.devices) ? lvfs.devices : [];
    const updList = Array.isArray(lvfs.updates) ? lvfs.updates : [];
    const devCount = lvfs.device_count != null ? Number(lvfs.device_count) : devList.length;
    const updCount = lvfs.update_count != null ? Number(lvfs.update_count) : updList.length;
    const lvfsPill = document.getElementById("bios-lvfs-pill");
    if (lvfsPill) {
      if (lvfs.available === false || lvfs.status === "unavailable") {
        setText("bios-lvfs-pill", "LVFS UNAVAILABLE");
        lvfsPill.className = "gate-badge mono";
      } else if (updCount > 0 || lvfs.status === "updates_available") {
        setText("bios-lvfs-pill", `${devCount} DEVICES · ${updCount} UPDATE${updCount === 1 ? "" : "S"}`);
        lvfsPill.className = "gate-badge mono";
      } else {
        setText("bios-lvfs-pill", `${devCount} DEVICES · 0 UPDATES`);
        lvfsPill.className = "gate-badge ok mono";
      }
    }
    if (lvfs.note) {
      setText("bios-lvfs-meta", lvfs.note);
    } else if (fw.checked_at) {
      const ts = new Date(Number(fw.checked_at) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      setText("bios-lvfs-meta", `LVFS synced at ${ts} · fwupdmgr`);
    } else {
      setText("bios-lvfs-meta", "Linux Vendor Firmware Service");
    }

    // Available LVFS Updates Banner
    const updBanner = document.getElementById("bios-updates-banner");
    if (updBanner) {
      if (updList.length > 0) {
        updBanner.classList.remove("hidden");
        updBanner.innerHTML = updList
          .map(
            (u) => `<div class="bios-upd-row">
              <span><strong>LVFS UPDATE:</strong> ${escapeHtml(u.device || "Firmware Device")} — ${escapeHtml(u.summary || "Update available")}</span>
              <span class="mono">${escapeHtml(u.current_version || "--")} → <strong>${escapeHtml(u.new_version || "--")}</strong></span>
            </div>`
          )
          .join("");
      } else {
        updBanner.classList.add("hidden");
        updBanner.innerHTML = "";
      }
    }

    // Compact LVFS Firmware Device Inventory Grid
    const devGrid = document.getElementById("bios-lvfs-devices");
    if (devGrid) {
      const updNames = new Set(updList.map((u) => String(u.device || "").toLowerCase()));
      if (devList.length > 0) {
        devGrid.innerHTML = devList
          .slice(0, 9)
          .map((d) => {
            const hasUpd = updNames.has(String(d.name || "").toLowerCase());
            const tag = hasUpd ? "UPDATE" : d.updatable ? "LVFS" : "SYSTEM";
            return `<div class="bios-dev-card${hasUpd ? " has-update" : ""}">
              <div class="bios-dev-top">
                <span class="bios-dev-name" title="${escapeAttr(d.name || "")}">${escapeHtml(d.name || "Firmware Device")}</span>
                <span class="bios-dev-ver mono">${escapeHtml(d.version || "--")}</span>
              </div>
              <div class="bios-dev-sub mono">
                <span>${escapeHtml(d.vendor || d.summary || "Hardware")}</span>
                <span class="bios-upd-tag${d.updatable || hasUpd ? "" : " readonly"}">${tag}</span>
              </div>
            </div>`;
          })
          .join("");
      } else {
        const msg = lvfs.note || "No LVFS firmware devices reported (run fwupdmgr on host)";
        devGrid.innerHTML = `<div class="bios-dev-card" style="grid-column:span 3">
          <div class="bios-dev-top"><span>LVFS Inventory</span><span class="bios-dev-ver mono">${lvfs.available ? "0 DEVICES" : "OFFLINE"}</span></div>
          <div class="bios-dev-sub mono"><span>${escapeHtml(msg)}</span><span class="bios-upd-tag readonly">FWUPDMGR</span></div>
        </div>`;
      }
    }
  }

  async function loadFirmwareStatus(refreshLvfs = false) {
    if (state.firmwareChecking) return;
    state.firmwareChecking = true;
    const btn = document.getElementById("btn-bios-check-updates");
    if (btn && refreshLvfs) {
      btn.disabled = true;
      btn.textContent = "CHECKING LVFS...";
    }
    try {
      const res = await apiAction("check_firmware_updates", { refresh_lvfs: Boolean(refreshLvfs) }, !refreshLvfs);
      if (res && res.ok && res.result) {
        renderFirmwareCenter(res.result);
        if (refreshLvfs) {
          const biosSt = (res.result.bios && res.result.bios.status) || "up_to_date";
          const updCnt = (res.result.lvfs && Number(res.result.lvfs.update_count)) || 0;
          if (biosSt === "update_available" || updCnt > 0) {
            toast(`Firmware check complete: ${biosSt === "update_available" ? "New BIOS in manifest" : ""}${updCnt > 0 ? ` · ${updCnt} LVFS update(s)` : ""}`, "warn");
          }
        }
      }
    } finally {
      state.firmwareChecking = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "CHECK FOR UPDATES";
      }
    }
  }

  function renderDriverJobStatus(job) {
    if (!job || typeof job !== "object") return;
    const st = String(job.status || "idle").toUpperCase();
    const badge = document.getElementById("drv-job-status-badge");
    if (badge) {
      setText("drv-job-status-badge", st);
      badge.className = "gate-badge mono " + (st === "SUCCESS" ? "ok" : st === "ERROR" ? "err" : "");
    }
    const rb = document.getElementById("drv-reboot-badge");
    if (rb) rb.classList.toggle("hidden", !job.requires_reboot);
    setBar("drv-job-progress", Number(job.progress_pct) || 0);
    const cancelBtn = document.getElementById("btn-drv-job-cancel");
    if (cancelBtn) cancelBtn.disabled = !job.running;

    const logEl = document.getElementById("drv-console-log");
    if (logEl && Array.isArray(job.logs) && job.logs.length) {
      logEl.textContent = job.logs.join("\n");
      logEl.scrollTop = logEl.scrollHeight;
    }

    if (job.running) {
      if (!state.driverJobPollTimer) {
        state.driverJobPollTimer = setInterval(pollDriverJobStatus, 500);
      }
    } else if (state.driverJobPollTimer) {
      clearInterval(state.driverJobPollTimer);
      state.driverJobPollTimer = null;
      loadDriverStatus();
    }
  }

  async function pollDriverJobStatus() {
    const res = await apiAction("get_driver_job_status", {}, true);
    if (res && res.ok && res.result) {
      renderDriverJobStatus(res.result);
    }
  }

  async function launchDriverJob(jobId) {
    const res = await apiAction("start_driver_job", { job: jobId, confirm: true });
    if (res && res.ok && res.result) {
      renderDriverJobStatus(res.result);
    } else if (res && res.error) {
      const logEl = document.getElementById("drv-console-log");
      if (logEl) logEl.textContent += `\n[ERROR] ${res.error}`;
    }
    await pollDriverJobStatus();
  }

  // ==========================================================================
  // VIEW 7: SETTINGS & 10-LANGUAGE ENGINE
  // ==========================================================================
  function populateLanguageSelect() {
    const sel = document.getElementById("set-language");
    if (!sel || !window.HelionI18n) return;
    sel.innerHTML = window.HelionI18n.LANGUAGES.map(
      (l) => `<option value="${l.code}">${escapeHtml(l.native)}</option>`
    ).join("");
  }

  const THEME_LABELS = {
    "obsidian-solar": "OBSIDIAN SOLAR (DEFAULT)",
    "cryo-valkyrie": "CRYO VALKYRIE",
    "emerald-matrix": "EMERALD MATRIX",
    "aether-ultraviolet": "AETHER ULTRAVIOLET",
  };

  function applyTheme(themeId) {
    const valid = THEME_LABELS[themeId] ? themeId : "obsidian-solar";
    document.body.setAttribute("data-theme", valid);
    setText("settings-active-theme-meta", THEME_LABELS[valid]);
    document.querySelectorAll("#theme-gallery-grid .theme-card").forEach((c) => {
      c.classList.toggle("active", c.getAttribute("data-settheme") === valid);
    });
    // Refresh theme-aware Canvas components cleanly
    requestAnimationFrame(() => {
      if (cpuTurbine) cpuTurbine.refreshTheme();
      if (gpuTurbine) gpuTurbine.refreshTheme();
      if (fanCurve) fanCurve.render(performance.now() / 1000);
      if (gpuVfCurve) gpuVfCurve.render();
      if (ocScanChart) ocScanChart.render();
    });
  }

  const SKIN_LABELS = {
    aerospace: "AEROSPACE (DEFAULT)",
    afterburner: "CYBER RACK // AFTERBURNER",
    "holo-hud": "STEALTH HUD // GLASS",
  };

  function applySkin(skinId) {
    const valid = SKIN_LABELS[skinId] ? skinId : "aerospace";
    document.body.setAttribute("data-skin", valid);
    setText("settings-active-skin-meta", SKIN_LABELS[valid]);
    document.querySelectorAll("#skin-gallery-grid [data-setskin]").forEach((c) => {
      c.classList.toggle("active", c.getAttribute("data-setskin") === valid);
    });
    requestAnimationFrame(() => {
      if (scope) scope.resize();
      if (fanCurve) fanCurve.resize();
      if (chromaKb) chromaKb.resize();
      if (gpuVfCurve) gpuVfCurve.resize();
      if (ocScanChart) ocScanChart.resize();
    });
  }

  function applySettingsLocally(next) {
    state.settings = { ...state.settings, ...next };
    try {
      localStorage.setItem("helion_settings_v1", JSON.stringify(state.settings));
    } catch (_) {}

    applySkin(state.settings.skin || "aerospace");
    applyTheme(state.settings.theme || "obsidian-solar");
    if (window.HelionI18n) {
      window.HelionI18n.applyI18n(state.settings.language || "en");
    }
    if (scope) {
      scope.setTempUnit(state.settings.temp_unit || "C");
    }
    if (cpuTurbine) cpuTurbine.setAnimationMode(state.settings.animation_mode || "smooth");
    if (gpuTurbine) gpuTurbine.setAnimationMode(state.settings.animation_mode || "smooth");
    document.body.setAttribute("data-anim", state.settings.animation_mode || "smooth");
    restartTelemetryPollLoop();
    syncSettingsUi();
    if (state.telemetry) applyTelemetry(state.telemetry, true);
  }

  function syncSettingsUi() {
    const s = state.settings;
    const langSel = document.getElementById("set-language");
    if (langSel) langSel.value = s.language || "en";
    const startSel = document.getElementById("set-startup-view");
    if (startSel) startSel.value = s.startup_view || "cockpit";

    document.querySelectorAll("#set-poll-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.getAttribute("data-pollms")) === Number(s.poll_interval_ms));
    });
    document.querySelectorAll("#set-unit-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-tunit") === (s.temp_unit || "C"));
    });
    const normAnim = s.animation_mode === "60fps" ? "smooth" : s.animation_mode === "30fps" ? "eco" : (s.animation_mode || "smooth");
    document.querySelectorAll("#set-anim-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-anim") === normAnim);
    });
    setSwitchById("set-toggle-sleepguard", s.gpu_sleep_guard !== false);
    setSwitchById("set-toggle-autorestore", s.auto_restore_profile !== false);
    setSwitchById("set-toggle-toasts", s.toast_notifications !== false);
    setSwitchById("set-toggle-tray", s.minimize_to_tray !== false);
    setSwitchById("set-toggle-startmin", Boolean(s.start_minimized));
    setSwitchById("set-toggle-autoupdate", s.auto_check_updates !== false);
  }

  async function loadOcProfiles() {
    const res = await apiAction("list_oc_profiles", {}, true);
    if (res && res.ok && res.result) {
      state.ocSavedProfiles = res.result.profiles || {};
      state.ocStartupProfile = res.result.startup_profile || null;
      renderOcSavedProfiles();
    }
  }

  function renderOcSavedProfiles() {
    const grid = document.getElementById("oc-saved-profiles-grid");
    const startup = state.ocStartupProfile;
    setText("oc-startup-profile-meta", startup ? `STARTUP: ${startup.toUpperCase()}` : "STARTUP: NONE");
    if (!grid) return;

    const names = Object.keys(state.ocSavedProfiles || {}).sort((a, b) => a.localeCompare(b));
    if (!names.length) {
      grid.innerHTML = `<div class="oc-empty-state mono">No saved OC profiles yet. Configure your settings in BASIC / EXPERT, name them above, and click SAVE CURRENT SETTINGS.</div>`;
      return;
    }

    grid.innerHTML = names
      .map((name) => {
        const p = state.ocSavedProfiles[name] || {};
        const cpu = p.cpu || {};
        const gpu = p.gpu || {};
        const tl = p.temp_limits || {};
        const igpu = p.igpu || {};
        const isStartup = startup === name;
        const pills = [];
        if (cpu.pl1_w != null) pills.push(`PL1 ${Math.round(cpu.pl1_w)}W`);
        if (cpu.pl2_w != null) pills.push(`PL2 ${Math.round(cpu.pl2_w)}W`);
        if (cpu.turbo_boost === false) pills.push("TURBO OFF");
        if (cpu.turbo_boost === true) pills.push("TURBO ON");
        if (tl.cpu_max_temp_c != null) pills.push(`CPU ≤${tl.cpu_max_temp_c}°C`);
        if (tl.gpu_max_temp_c != null) pills.push(`GPU ≤${tl.gpu_max_temp_c}°C`);
        if ((gpu.core_offset_mhz || 0) !== 0) pills.push(`GPU ${gpu.core_offset_mhz > 0 ? "+" : ""}${gpu.core_offset_mhz}`);
        if ((gpu.mem_offset_mhz || 0) !== 0) pills.push(`VRAM ${gpu.mem_offset_mhz > 0 ? "+" : ""}${gpu.mem_offset_mhz}`);
        if (gpu.power_limit_w != null) pills.push(`TGP ${Math.round(gpu.power_limit_w)}W`);
        if (igpu.max_mhz != null) pills.push(`iGPU ${igpu.max_mhz}MHz`);
        const safeName = escapeHtml(name);
        return `
          <article class="oc-saved-card ${isStartup ? "is-startup" : ""}" data-ocpname="${safeName}">
            <div class="oc-saved-card-head">
              <strong>${safeName}</strong>
              ${isStartup ? `<span class="gate-badge ok mono">RUN ON STARTUP</span>` : `<span class="panel-meta mono">SAVED</span>`}
            </div>
            ${p.description ? `<div class="oc-saved-note">${escapeHtml(p.description)}</div>` : ""}
            <div class="oc-saved-pills mono">
              ${pills.map((x) => `<span class="oc-spec-pill">${escapeHtml(x)}</span>`).join("")}
            </div>
            <div class="oc-saved-actions">
              <label class="oc-startup-check mono">
                <input type="checkbox" class="oc-card-startup-chk" ${isStartup ? "checked" : ""} />
                <span>STARTUP</span>
              </label>
              <div style="display:flex;gap:6px;">
                <button type="button" class="action-btn primary mini-btn oc-card-load-btn">LOAD</button>
                <button type="button" class="action-btn danger mini-btn oc-card-del-btn">DELETE</button>
              </div>
            </div>
          </article>`;
      })
      .join("");

    grid.querySelectorAll(".oc-saved-card").forEach((card) => {
      const pname = card.getAttribute("data-ocpname");
      card.querySelector(".oc-card-load-btn")?.addEventListener("click", async () => {
        const res = await apiAction("load_oc_profile", { name: pname });
        if (res && res.ok) {
          await pollTelemetry();
          await loadOcProfiles();
        }
      });
      card.querySelector(".oc-card-del-btn")?.addEventListener("click", async () => {
        const res = await apiAction("delete_oc_profile", { name: pname });
        if (res && res.ok) {
          await loadOcProfiles();
        }
      });
      card.querySelector(".oc-card-startup-chk")?.addEventListener("change", async (ev) => {
        const want = Boolean(ev.target.checked);
        const res = await apiAction("set_startup_oc_profile", { name: want ? pname : null });
        if (res && res.ok && res.result) {
          state.ocStartupProfile = res.result.startup_profile || null;
          renderOcSavedProfiles();
        }
      });
    });
  }

  async function refreshTrayStatus() {
    const res = await apiAction("get_tray_status", {}, true);
    if (!res || !res.ok || !res.result) return;
    const st = res.result;
    const pill = document.getElementById("set-tray-status-pill");
    const desc = document.getElementById("set-tray-status-desc");
    const btn = document.getElementById("btn-enable-gnome-tray");
    if (st.active) {
      if (pill) { setText("set-tray-status-pill", "ACTIVE"); pill.className = "gate-badge mono ok"; }
      if (desc) desc.textContent = "HELION icon is active in your top bar next to Wi-Fi, Sound & Battery.";
      if (btn) btn.classList.add("hidden");
    } else if (st.gnome_extension_installed && !st.gnome_extension_enabled) {
      if (pill) { setText("set-tray-status-pill", "EXT DISABLED"); pill.className = "gate-badge mono warn"; }
      if (desc) desc.textContent = "AppIndicator extension is installed — click ENABLE TRAY to show the top-bar icon.";
      if (btn) btn.classList.remove("hidden");
    } else {
      if (pill) { setText("set-tray-status-pill", "NO WATCHER"); pill.className = "gate-badge mono"; }
      if (desc) desc.textContent = "Install gnome-shell-extension-appindicator, log out/in once, then click ENABLE TRAY.";
      if (btn) btn.classList.toggle("hidden", !st.gnome_extension_installed);
    }
  }

  async function refreshBugReportPreview() {
    const res = await apiAction("get_bug_report_preview", {}, true);
    if (!res || !res.ok || !res.result) return;
    state.bugDiagText = res.result.diagnostic_text || "";
    const badge = document.getElementById("bug-relay-badge");
    if (badge) {
      if (res.result.relay_configured) {
        setText("bug-relay-badge", "PRIVATE RELAY READY");
        badge.className = "gate-badge mono ok";
      } else {
        setText("bug-relay-badge", "GITHUB / COPY FALLBACK");
        badge.className = "gate-badge mono";
      }
    }
  }

  function renderAppUpdateStatus(info, manual = false) {
    if (!info || typeof info !== "object") return;
    state.updateInfo = info;
    const curVer = info.current_version ? `v${String(info.current_version).replace(/^v/i, "")}` : "v3.1.0";
    const latVer = info.latest_version ? `v${String(info.latest_version).replace(/^v/i, "")}` : "—";
    setText("upd-current-ver", curVer);
    setText("upd-latest-ver", latVer);

    const pill = document.getElementById("upd-status-pill");
    const status = String(info.status || "offline");
    if (pill) {
      if (status === "update_available") {
        setText("upd-status-pill", "UPDATE AVAILABLE");
        pill.className = "gate-badge mono warn";
      } else if (status === "up_to_date") {
        setText("upd-status-pill", "UP TO DATE");
        pill.className = "gate-badge mono ok";
      } else if (status === "dev_ahead") {
        setText("upd-status-pill", "DEV BUILD");
        pill.className = "gate-badge mono ok";
      } else {
        setText("upd-status-pill", "OFFLINE");
        pill.className = "gate-badge mono";
      }
    }

    const noteEl = document.getElementById("upd-status-note");
    if (noteEl) {
      if (status === "update_available") {
        noteEl.textContent = `${info.release_name || latVer} is available on GitHub Releases.`;
      } else if (status === "up_to_date") {
        noteEl.textContent = `You are running the latest official HELION release (${curVer}).`;
      } else if (status === "dev_ahead") {
        noteEl.textContent = `Local build (${curVer}) is newer than latest public release (${latVer}).`;
      } else {
        noteEl.textContent = info.error ? `Could not reach GitHub (${info.error}).` : "Offline — unable to check GitHub Releases right now.";
      }
    }

    const banner = document.getElementById("app-update-banner");
    if (banner) {
      const showBanner = Boolean(info.update_available) && !state.updateBannerDismissed;
      banner.classList.toggle("hidden", !showBanner);
      if (showBanner) {
        setText("app-update-banner-text", `NEW HELION UPDATE AVAILABLE: ${latVer}${info.release_name ? " — " + info.release_name : ""}`);
      }
    }

    if (manual) {
      if (status === "update_available") {
        toast(`HELION ${latVer} is available on GitHub!`, "warn");
      } else if (status === "up_to_date") {
        toast(`HELION ${curVer} is up to date.`, "ok");
      } else if (status === "dev_ahead") {
        toast(`Running pre-release / dev build ${curVer}.`, "ok");
      } else {
        toast("Update check offline — could not reach GitHub.", "warn");
      }
    }
  }

  async function checkForAppUpdates(manual = false) {
    if (state.updateChecking) return;
    state.updateChecking = true;
    const btn = document.getElementById("btn-app-update-check");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "CHECKING...";
    }
    try {
      const res = await apiAction("check_app_update", {}, true);
      if (res && res.ok && res.result) {
        if (manual) state.updateBannerDismissed = false;
        renderAppUpdateStatus(res.result, manual);
      } else if (manual) {
        toast((res && res.error) || "Update check failed", "warn");
      }
    } finally {
      state.updateChecking = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "CHECK NOW";
      }
    }
  }

  // ==========================================================================
  // VIEW 5B: ALL-IN-ONE SYSTEM HUB
  // ==========================================================================
  async function loadSystemHub() {
    const res = await apiAction("get_system_hub", {}, true);
    if (res && res.ok && res.result) {
      renderSystemHub(res.result);
    }
  }

  function renderSystemHub(hub) {
    if (!hub || typeof hub !== "object") return;
    state.systemHub = hub;

    // Game Boost Banner
    const gb = hub.game_boost || {};
    const gbOn = Boolean(gb.enabled);
    const gbHero = document.getElementById("sys-gameboost-banner");
    if (gbHero) gbHero.classList.toggle("engaged", gbOn);
    const gbBadge = document.getElementById("sys-gb-badge");
    if (gbBadge) {
      setText("sys-gb-badge", gbOn ? "ENGAGED" : "STANDBY");
      gbBadge.className = "gate-badge mono " + (gbOn ? "ok" : "");
    }
    setText("btn-sys-gameboost", gbOn ? "DISENGAGE GAME BOOST" : "ENGAGE GAME BOOST");
    if (gbOn && Array.isArray(gb.active_tweaks) && gb.active_tweaks.length) {
      setText("sys-gb-tweaks", `ACTIVE TWEAKS: ${gb.active_tweaks.join(" · ")}`);
    } else {
      setText("sys-gb-tweaks", "One-click esports boost: engages EC Performance/Turbo, Intel HWP EPP Performance & Dynamic Boost.");
    }

    // Display Brightness & Refresh Rate
    const disp = hub.display || {};
    if (!state.sysSliderDirty && disp.brightness_pct != null) {
      setSlider("sys-brightness-slider", "val-sys-brightness", Math.round(disp.brightness_pct), "%");
    }
    const primary = (Array.isArray(disp.displays) && disp.displays[0]) || null;
    if (primary) {
      setText("sys-disp-connector", `${primary.connector || "eDP-1"} · ${primary.current_hz ? Math.round(primary.current_hz) + " Hz" : ""}`);
      const hzRoot = document.getElementById("sys-hz-pills");
      const rates = Array.isArray(primary.available_hz) && primary.available_hz.length ? primary.available_hz : [240, 60];
      if (hzRoot) {
        hzRoot.innerHTML = rates
          .map((hz) => {
            const act = primary.current_hz && Math.abs(Number(hz) - Number(primary.current_hz)) < 2;
            return `<button class="seg-btn${act ? " active" : ""}" data-hz="${Math.round(hz)}" data-conn="${escapeAttr(primary.connector || "eDP-1")}">${Math.round(hz)} Hz</button>`;
          })
          .join("");
        hzRoot.querySelectorAll("[data-hz]").forEach((b) => {
          b.addEventListener("click", async () => {
            await apiAction("set_display", { connector: b.getAttribute("data-conn"), refresh_hz: Number(b.getAttribute("data-hz")) });
            await loadSystemHub();
          });
        });
      }
    }

    // PipeWire Audio
    const aud = hub.audio || {};
    if (!state.sysSliderDirty && aud.volume_pct != null) {
      setSlider("sys-vol-slider", "val-sys-vol", Math.round(aud.volume_pct), "%");
    }
    const muteBtn = document.getElementById("btn-sys-mute");
    if (muteBtn) {
      setText("btn-sys-mute", aud.muted ? "UNMUTE" : "MUTE");
      muteBtn.classList.toggle("danger", Boolean(aud.muted));
    }
    const micBtn = document.getElementById("btn-sys-mic-mute");
    if (micBtn) {
      setText("btn-sys-mic-mute", aud.mic_muted ? "MIC MUTED" : "MIC LIVE");
      micBtn.classList.toggle("danger", Boolean(aud.mic_muted));
    }
    const sinkSel = document.getElementById("sys-audio-sink");
    if (sinkSel && Array.isArray(aud.sinks)) {
      const opts = aud.sinks.length
        ? aud.sinks.map((s) => `<option value="${escapeAttr(s.name)}"${s.active || s.name === aud.default_sink ? " selected" : ""}>${escapeHtml(s.description || s.name)}</option>`).join("")
        : `<option value="">${aud.available ? "Default PipeWire Output" : "Session Audio Standby"}</option>`;
      if (sinkSel.innerHTML !== opts) sinkSel.innerHTML = opts;
    }

    // NVMe SMART Health Cards
    const nvmeEl = document.getElementById("sys-nvme-list");
    if (nvmeEl && Array.isArray(hub.storage)) {
      nvmeEl.innerHTML = hub.storage.length
        ? hub.storage
            .map((d) => {
              const hp = d.health_pct != null ? `${d.health_pct}%` : "--";
              const tmp = d.temp_c != null ? formatTemp(d.temp_c, 0) : "--";
              const tbw = d.data_written_tb != null ? `${Number(d.data_written_tb).toFixed(1)} TBW` : "-- TBW";
              const hrs = d.power_on_hours != null ? `${d.power_on_hours}h` : "--h";
              return `<div class="nvme-card">
                <div class="nvme-top"><span>${escapeHtml(d.model || d.device)}</span><span class="mono" style="color:var(--emerald)">${hp} · ${tmp}</span></div>
                <div class="nvme-sub mono">R ${Number(d.read_mb_s || 0).toFixed(1)} / W ${Number(d.write_mb_s || 0).toFixed(1)} MB/s · ${tbw} · ${hrs}</div>
              </div>`;
            })
            .join("")
        : `<div class="nvme-card"><span class="nvme-sub">No NVMe drives detected</span></div>`;
    }

    // Network I/O (Smart KB/s vs MB/s + live non-loopback interface)
    const net = hub.network || {};
    const linkTxt = net.link_state ? String(net.link_state).toUpperCase() : net.link_up ? "UP" : "DOWN";
    const kindTxt = net.kind ? ` ${String(net.kind).toUpperCase()}` : "";
    setText("sys-net-iface", `${net.interface || "NIC"} ·${kindTxt} ${linkTxt}`.replace(/\s+/g, " "));
    const fmtNetRate = (kb, mb) => {
      const k = kb != null ? Number(kb) : Number(mb || 0) * 1024;
      if (k >= 1024) return `${(k / 1024).toFixed(2)} MB/s`;
      return `${k.toFixed(1)} KB/s`;
    };
    setText("sys-net-rx", fmtNetRate(net.rx_kb_s, net.rx_mb_s));
    setText("sys-net-tx", fmtNetRate(net.tx_kb_s, net.tx_mb_s));

    // Battery Live Signed Power (+W Charging / -W Discharging / 0.0W AC Bypass) + PSys + ETA
    const eta = hub.battery_eta || {};
    setText("sys-bat-pct-badge", eta.percent != null ? `${Math.round(eta.percent)}%` : "--%");
    const signedW = eta.signed_power_w != null ? Number(eta.signed_power_w) : Number(eta.battery_power_w || 0);
    const stLbl = String(eta.state_label || eta.status || "AC Bypass");
    const batPwrEl = document.getElementById("sys-bat-power-val");
    if (batPwrEl) {
      const isChg = stLbl.toLowerCase() === "charging" || signedW > 0.2;
      const isDis = stLbl.toLowerCase() === "discharging" || signedW < -0.2;
      batPwrEl.className = "sys-bat-power-line mono" + (isChg ? " charging" : isDis ? " discharging" : "");
      if (isChg) {
        setText("sys-bat-power-val", `+${Math.abs(signedW).toFixed(1)} W · CHARGING`);
      } else if (isDis) {
        setText("sys-bat-power-val", `-${Math.abs(signedW).toFixed(1)} W · DISCHARGING`);
      } else {
        setText("sys-bat-power-val", `0.0 W · ${stLbl.toUpperCase()}`);
      }
    }
    const mins = eta.minutes_remaining;
    if (eta.formatted) {
      setText("sys-bat-eta-val", eta.formatted);
    } else if (mins != null && mins > 0) {
      const h = Math.floor(mins / 60);
      const m = Math.round(mins % 60);
      setText("sys-bat-eta-val", `${h}h ${m}m`);
    } else {
      setText("sys-bat-eta-val", eta.label || eta.status || "AC Plugged");
    }
    const psysTxt = eta.psys_w != null ? `PSys Wall: ${Number(eta.psys_w).toFixed(1)}W` : "PSys: --W";
    setText("sys-bat-eta-sub", `${psysTxt} · ${eta.status || "BAT1"}`);

    // GPU Wake Process Inspector in System Hub
    const sysWake = Array.isArray(hub.gpu_wake_processes) ? hub.gpu_wake_processes : [];
    const sysWakeEl = document.getElementById("sys-gpu-wake-pill");
    if (sysWakeEl) {
      sysWakeEl.classList.toggle("awake", sysWake.length > 0);
      if (sysWake.length > 0) {
        const names = sysWake.slice(0, 3).map((p) => `${p.name}(${p.pid})`).join(", ");
        setText("sys-gpu-wake-pill", `dGPU HELD AWAKE: ${names}`);
      } else {
        setText("sys-gpu-wake-pill", "dGPU: 0.0W D3COLD (0 wake apps)");
      }
    }

    // Process Table
    renderSystemProcesses(hub.processes || []);
  }

  function renderSystemProcesses(procs) {
    const tbody = document.getElementById("sys-proc-tbody");
    if (!tbody) return;
    const q = state.sysProcFilter.trim().toLowerCase();
    const list = procs.filter((p) => !q || String(p.name).toLowerCase().includes(q) || String(p.pid).includes(q));
    tbody.innerHTML = list.length
      ? list
          .slice(0, 30)
          .map(
            (p) => `<tr>
              <td>${p.pid}</td>
              <td style="color:var(--text-primary);font-weight:700">${escapeHtml(p.name)}</td>
              <td style="color:${p.cpu_pct > 25 ? "var(--amber)" : "var(--cyan)"}">${Number(p.cpu_pct || 0).toFixed(1)}%</td>
              <td>${Number(p.mem_mb || 0).toFixed(1)}</td>
              <td>${p.nice ?? 0}</td>
              <td>${escapeHtml(p.affinity_label || "All 24")}</td>
              <td>
                <div class="proc-act-btns">
                  <button class="action-btn cyan-btn" data-pop="pin_pcores" data-pid="${p.pid}" title="Pin to 8 P-Cores">P-CORE</button>
                  <button class="action-btn" data-pop="nice_high" data-pid="${p.pid}" title="Boost Priority (nice -10)">BOOST</button>
                  <button class="action-btn danger" data-pop="term" data-pid="${p.pid}" title="Terminate Process">KILL</button>
                </div>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="7">No matching processes</td></tr>`;

    tbody.querySelectorAll("[data-pop]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = Number(btn.getAttribute("data-pid"));
        const op = btn.getAttribute("data-pop");
        await apiAction("process_action", { pid, op });
        await loadSystemHub();
      });
    });
  }

  // ==========================================================================
  // VIEW 8: MANUAL STEP-BY-STEP GUIDE DATA & SWITCHING
  // ==========================================================================
  const TAB_GUIDES = {
    deck: [
      { n: "STEP 1", t: "Kinetic Mode Dial", b: "Click any detent (Stealth, Balanced, Perf, Turbo, Custom) to write hardware Acer WMI Gaming v4 profiles via helion_ec." },
      { n: "STEP 2", t: "AeroBlade Turbines & Scope", b: "Each impeller spins strictly at its own live RPM via GPU-composited WAAPI. Hover the Oscilloscope for timestamped 4-channel readings." },
      { n: "STEP 3", t: "Hardware Control Matrix", b: "Toggle 80% Battery Guard, LCD Overdrive, USB Off-Charge, Boot Audio, Turbo Boost, or Thermal-Sync RGB directly." },
    ],
    silicon: [
      { n: "STEP 1", t: "24-Core Die Map", b: "Inspect live MHz, load, and coretemp across all 8 Lion Cove P-Cores (amber) and 16 Skymont E-Cores (cyan). Click CPU 1–23 to park/unpark." },
      { n: "STEP 2", t: "RAPL Power & HWP EPP", b: "Adjust PL1 sustained, PL2 burst, and Tau windows, or switch Governor & Intel HWP EPP, then click APPLY." },
      { n: "STEP 3", t: "Jump to Per-Core Tuner", b: "Click TUNE PER-CORE in the top-right header to set individual min/max MHz bounds per core in OC → Expert." },
    ],
    oc: [
      { n: "STEP 1", t: "Basic OC & HW Temp Limits", b: "Start with 1-click presets, Core/VRAM/TGP sliders, or set hardware Intel DTT CPU Max Temp (TCC Offset) & GPU Thermal Guard." },
      { n: "STEP 2", t: "Expert V/F Curve & Per-Core", b: "Arm EXPERT INTERLOCK for expanded offsets, MSI Afterburner-style GPU V/F Shift + Flatten undervolting, 6.2GHz Per-Core tuning, and MSR lab." },
      { n: "STEP 3", t: "Auto-OC Scanner", b: "Switch to AUTO-SCAN to run self-verifying CUDA FP32 FMA / 24-core stress sweeps with automatic safety backoff before applying." },
    ],
    thermal: [
      { n: "STEP 1", t: "Select CPU or GPU Channel", b: "Toggle between CPU AEROBLADE and GPU AEROBLADE tabs above the Bezier graph." },
      { n: "STEP 2", t: "Sculpt Bezier Control Nodes", b: "Drag any glowing node to map Temp °C → Fan PWM %, set Hysteresis (3–5°C recommended), or choose a 1-click acoustic preset." },
      { n: "STEP 3", t: "Apply & Monitor Heatmap", b: "Click APPLY CURVE or engage Direct Manual PWM. All 16 chassis sensors (DDR5 DIMMs, Dual NVMe, TCPU, SEN2–5) update live below." },
    ],
    chroma: [
      { n: "STEP 1", t: "Select Effect & Target Palette", b: "Pick any native ENEK5130 mode (Wave, Meteor, Twinkle, Breathing, Neon, Static, Thermal, CPU Load, Off) and adjust Luminance/Velocity." },
      { n: "STEP 2", t: "Click Keyboard Zones 1–4", b: "Click directly on the 16-inch PHN16-73 keyboard preview or Zone cards to customize individual hex colors." },
      { n: "STEP 3", t: "Push to ENEK5130 (0CF2:5130)", b: "Click PUSH TO DECK to commit Feature Report 0xA4 simultaneously to 0x21 Keyboard, 0x65 Lid Crest, and 0x83 Chassis LED." },
    ],
    system: [
      { n: "STEP 1", t: "One-Click Game Boost", b: "Click ENGAGE GAME BOOST to switch EC thermal profile, CPU EPP, and HWP Dynamic Boost instantly (click again to restore)." },
      { n: "STEP 2", t: "Display & PipeWire Command", b: "Control panel backlight brightness, display refresh rate (240Hz/60Hz), master volume (0–150%), mute, and audio sinks in one place." },
      { n: "STEP 3", t: "NVMe SMART & P-Core Pinning", b: "Monitor live NVMe health/TBW & network rates, and pin demanding games or apps straight to the 8 P-Cores in the Process table." },
    ],
    drivers: [
      { n: "STEP 1", t: "Audit GPU & EC Stack", b: "Check active NVIDIA Official Open / Proprietary / Nouveau state, CUDA/NVML readiness, and helion_ec DKMS builds." },
      { n: "STEP 2", t: "Queue Secure Boot MOK Key", b: "If Secure Boot is enabled, set a simple one-time code (e.g. helion123), click QUEUE MOK KEY, and follow the 5-step blue UEFI screen on reboot." },
      { n: "STEP 3", t: "Stream Live DNF/DKMS Jobs", b: "Monitor every line of automated Fedora 45 driver installs or helion_ec rebuilds live in the Automated Installation Console." },
    ],
    forge: [
      { n: "STEP 1", t: "Save & Load Hardware Presets", b: "Snapshot your full thermal, RAPL, fan, and RGB state into the Profile Preset Vault for instant switching." },
      { n: "STEP 2", t: "Inspect ACPI WMI & HID Bus", b: "Search all 20 WMI GUIDs (7A4DDFE7 Gaming v4, 79772EC5 Battery), HIDraw controllers, PCIe devices, and RAPL domains." },
      { n: "STEP 3", t: "Export Diagnostic Bundle", b: "Click EXPORT DIAGNOSTIC JSON for a complete timestamped hardware report, or arm interlock for guarded raw WMI queries." },
    ],
    settings: [
      { n: "STEP 1", t: "Pick 1 of 12 Skin × Theme Looks", b: "Combine 3 structural layouts (Aerospace Rail, Afterburner Top Rack, Holo-HUD Floating Dock) with 4 color palettes instantly." },
      { n: "STEP 2", t: "Language, Units & Frame Pacing", b: "Switch between 10 languages live without restart, toggle °C/°F, adjust poll interval (500–2000ms), and set animation quality." },
      { n: "STEP 3", t: "D3cold Guard & GNOME Tray", b: "Keep D3cold GPU Sleep Guard enabled for 0.0W idle battery life and Minimize to Tray ON for instant GNOME Top-Bar quick controls." },
    ],
  };

  const CPU_PLAYBOOKS = {
    intel_275hx: {
      title: "INTEL CORE ULTRA 9 275HX — TUNING PLAYBOOK",
      meta: "ARROW LAKE-HX · 8P + 16E · 5.4 GHz",
      notes: [
        "<strong>DLVR &amp; Thermal Behavior:</strong> 275HX uses per-core Digital Linear Voltage Regulators. Even with Secure Boot ON, <strong>PL1/PL2/PL4</strong> and hardware-native <strong>Intel DTT TCC Offset (85–90°C)</strong> eliminate 100°C throttling without losing burst snap.",
        "<strong>Favored Silicon &amp; Uncore:</strong> Cores <code>P01</code> &amp; <code>P05</code> (★) are 5.4 GHz bins. Raising <strong>L3 Cache/Ring (MSR 0x620)</strong> or tuning <strong>Intel iGPU clocks</strong> (works live with Secure Boot ON) boosts 1% low responsiveness.",
      ],
      recipes: [
        { name: "275HX Cool Daily & Whisper", spec: "PL1 65W · PL2 115W · TCC 85°C · P-Max 5.0G · Bal-Pwr", desc: "Ideal for coding, browsing & quiet fan curves with sub-80°C peak thermals.", preset: "275hx_cool_daily", danger: false },
        { name: "275HX Gaming Balanced Sweet-Spot", spec: "PL1 95W · PL2 150W · PL4 291W · TCC 88°C · HWP ON", desc: "Maximizes GPU thermal headroom in combined 140W RTX + CPU gaming loads.", preset: "275hx_gaming_balanced", danger: false },
        { name: "275HX Max All-Core Benchmark", spec: "PL1 145W · PL2 190W · PL4 320W · TCC 95°C · Perf", desc: "Unlocks sustained Cinebench / Blender rendering throughput (pair with Turbo fans).", preset: "275hx_max_bench", danger: true },
      ],
    },
    intel_14900hx: {
      title: "INTEL CORE i9-14900HX / i7-14700HX — TUNING PLAYBOOK",
      meta: "RAPTOR LAKE-HX · 8P + 16E · 5.8 GHz",
      notes: [
        "<strong>Voltage &amp; Thermal Headroom:</strong> 14900HX / 14700HX respond dramatically to <strong>PL1 90–110W + TCC 88°C</strong>. On unlocked BIOS with Secure Boot OFF, FIVR undervolts of <strong>-80mV to -125mV (P-Core)</strong> and <strong>-60mV (Ring)</strong> cut 20W+ at identical 5.2+ GHz all-core clocks.",
        "<strong>Esports Optimization:</strong> Pin games to P-Cores in <code>SYSTEM</code> and set <strong>HWP EPP = Performance</strong> with P-Max 5.2 GHz for flat frame pacing.",
      ],
      recipes: [
        { name: "14900HX Cool Daily (75W)", spec: "PL1 75W · PL2 125W · TCC 85°C · HWP ON", desc: "Tames Raptor Lake burst heat for whisper-quiet daily productivity.", customCpu: { pl1_w: 75, pl2_w: 125, tau_s: 28 }, tempCpu: 85, danger: false },
        { name: "14900HX Gaming Sweet-Spot (105W)", spec: "PL1 105W · PL2 155W · TCC 88°C · Perf", desc: "Sustains high P-Core gaming clocks while leaving full chassis headroom for the dGPU.", customCpu: { pl1_w: 105, pl2_w: 155, tau_s: 56 }, tempCpu: 88, danger: false },
        { name: "14900HX Max Render (157W)", spec: "PL1 157W · PL2 190W · TCC 95°C · Max Perf", desc: "Full 24-core Cinebench / compile wattage ceiling.", customCpu: { pl1_w: 157, pl2_w: 190, tau_s: 56 }, tempCpu: 95, danger: true },
      ],
    },
    amd_7945hx: {
      title: "AMD RYZEN 9 7945HX / 9955HX — TUNING PLAYBOOK",
      meta: "ZEN 4 / ZEN 5 · DUAL-CCD 16C/32T",
      notes: [
        "<strong>Dual-CCD Thermal &amp; EPP Control:</strong> Dragon Range / Fire Range 16-core chips use <code>amd-pstate-epp</code> and <code>k10temp</code> (Tctl/Tdie). Capping PPT to <strong>75–90W</strong> in gaming keeps Tdie under 82°C with almost zero FPS loss.",
        "<strong>Curve Optimizer &amp; Affinity:</strong> Pair <code>ryzenadj</code> PPT/Tctl limits with <strong>CCD0 pinning</strong> in <code>SYSTEM</code> to eliminate cross-CCD L3 latency spikes in competitive shooters.",
      ],
      recipes: [
        { name: "Ryzen HX Cool Silent (55W)", spec: "EPP Balance-Power · Boost ON · Quiet Fans", desc: "Sub-72°C silent coding & battery-friendly desktop operation.", customCpu: { pl1_w: 55, pl2_w: 80, tau_s: 28 }, tempCpu: 82, danger: false },
        { name: "Ryzen HX Gaming Sweet-Spot (85W)", spec: "85W Sustained · EPP Performance · 86°C", desc: "Optimal Zen 4/5 efficiency curve leaving maximum cooling for dGPU.", customCpu: { pl1_w: 85, pl2_w: 115, tau_s: 56 }, tempCpu: 86, danger: false },
        { name: "Ryzen HX All-Core Max (130W)", spec: "130W Max PPT · Performance Governor", desc: "Unleashes all 32 threads for compilation and rendering.", customCpu: { pl1_w: 130, pl2_w: 150, tau_s: 56 }, tempCpu: 94, danger: true },
      ],
    },
    amd_hx370: {
      title: "AMD RYZEN AI 9 HX 370 / 8945HS — TUNING PLAYBOOK",
      meta: "STRIX / HAWK POINT · MONOLITHIC + RDNA 3.5 iGPU",
      notes: [
        "<strong>High-Efficiency Monolithic SoC:</strong> Strix Point (4 Zen 5 + 8 Zen 5c) &amp; Hawk Point shine between <strong>35W and 65W</strong>. Beyond 70W, power scaling flattens rapidly while fan noise doubles.",
        "<strong>iGPU Tuning:</strong> Use <strong>OC → EXPERT → iGPU Clock Tuner</strong> to raise Radeon 890M/780M DPM floors for ultra-smooth handheld/unplugged gaming.",
      ],
      recipes: [
        { name: "HX 370 Ultra-Battery (28W)", spec: "28W Sustained · EPP Power · Silent", desc: "All-day unplugged battery life with cool palm rests.", customCpu: { pl1_w: 28, pl2_w: 40, tau_s: 20 }, tempCpu: 78, danger: false },
        { name: "HX 370 Balanced Gaming (54W)", spec: "54W Sustained · 65W Burst · 85°C", desc: "Peak performance-per-watt sweet spot for Zen 5 + RDNA 3.5.", customCpu: { pl1_w: 54, pl2_w: 65, tau_s: 40 }, tempCpu: 85, danger: false },
        { name: "HX 370 Max Performance (80W)", spec: "80W Sustained · Performance EPP", desc: "Maximum sustained compute & iGPU shared-budget ceiling.", customCpu: { pl1_w: 80, pl2_w: 90, tau_s: 56 }, tempCpu: 92, danger: true },
      ],
    },
  };

  const GPU_PLAYBOOKS = {
    nv_rtx50: {
      title: "NVIDIA RTX 5070 Ti / 5080 / 5090 MOBILE — PLAYBOOK",
      meta: "BLACKWELL · GDDR7 · 140–175W TGP",
      notes: [
        "<strong>GDDR7 &amp; Core Offsets:</strong> Blackwell GDDR7 routinely clocks <strong>+1500 to +2000 MHz</strong> (always verify VRAM GB/s in <code>STRESS &amp; BENCH</code> — GDDR7 ECC silently retries before crashing!). Core offsets typically land at <strong>+250 to +350 MHz</strong>.",
        "<strong>V/F Curve Undervolting:</strong> Flattening at <strong>875mV @ 2650 MHz</strong> saves 25–30W; <strong>925mV @ 2820 MHz</strong> beats stock by +10–14% under 140W TGP.",
      ],
      recipes: [
        { name: "Blackwell Cool Efficiency UV (875mV)", spec: "875mV @ 2650 MHz Flatten · +1500 GDDR7 · 115W · 80°C", desc: "Whisper-quiet 1440p/1600p gaming with ~10°C cooler GPU & zero power bounce.", preset: "rtx_uv_875", danger: false },
        { name: "Blackwell Balanced UV+OC (925mV)", spec: "925mV @ 2820 MHz Flatten · +2000 GDDR7 · 140W · 83°C", desc: "Community gold-standard 140W gaming curve: higher sustained clocks & flatter frame times.", preset: "rtx_uv_925", danger: false },
        { name: "Blackwell Max Benchmark OC", spec: "+275 MHz Core · +2000 GDDR7 · 140W TGP · 86°C Cap", desc: "Full Blackwell boost ceiling for 3D benchmarks & peak FPS runs.", preset: "rtx_max_oc", danger: true },
      ],
    },
    nv_rtx40_hi: {
      title: "NVIDIA RTX 4080 / 4090 MOBILE — ADA PLAYBOOK",
      meta: "ADA LOVELACE · 12–16GB GDDR6 · 150–175W",
      notes: [
        "<strong>Ada Efficiency King:</strong> RTX 4080/4090 Mobile scale cleanly with <strong>+150 to +225 MHz Core</strong> and <strong>+800 to +1200 MHz GDDR6</strong>. Keep GPU Thermal Guard at 83°C to avoid the 87°C Ada thermal throttle wall.",
        "<strong>900mV Sweet-Spot:</strong> Flattening the V/F curve near <strong>900–925mV</strong> eliminates TGP bouncing at 150–175W and drops hotspot temps by ~8°C.",
      ],
      recipes: [
        { name: "RTX 4080/4090 Whisper UV", spec: "+120 Core · +600 VRAM · 125W TGP · 80°C", desc: "Cool & quiet high-refresh gaming without jet-engine fans.", customGpu: { core_offset_mhz: 120, mem_offset_mhz: 600, power_limit_w: 125 }, tempGpu: 80, danger: false },
        { name: "RTX 4080/4090 Balanced Gaming OC", spec: "+180 Core · +1000 VRAM · 150W TGP · 83°C", desc: "Daily driver OC verified across AAA ray-traced titles.", customGpu: { core_offset_mhz: 180, mem_offset_mhz: 1000, power_limit_w: 150 }, tempGpu: 83, danger: false },
        { name: "RTX 4080/4090 Max 175W Bench", spec: "+225 Core · +1200 VRAM · Max TGP · 86°C", desc: "Peak Ada Lovelace compute & 3D benchmark profile.", customGpu: { core_offset_mhz: 225, mem_offset_mhz: 1200, power_limit_w: 175 }, tempGpu: 86, danger: true },
      ],
    },
    nv_rtx40_mid: {
      title: "NVIDIA RTX 4060 / 4070 MOBILE — ADA PLAYBOOK",
      meta: "ADA LOVELACE · 8GB GDDR6 · 100–140W",
      notes: [
        "<strong>Voltage-Limited Past 105W:</strong> RTX 4060/4070 Mobile hit Ada's ~1.0V voltage ceiling around <strong>100–105W</strong> — extra TGP beyond 115W rarely adds FPS! Focus on <strong>+180–240 MHz Core</strong> and <strong>+800–1000 MHz VRAM</strong>.",
        "<strong>D3cold Battery Rule:</strong> Keep HELION's Mesa iGPU compositing pin active so your RTX 4060/4070 stays at 0.0W D3cold off-charger.",
      ],
      recipes: [
        { name: "RTX 4060/4070 Silent 85W", spec: "+135 Core · +500 VRAM · 85W TGP · 78°C", desc: "92% of stock FPS at dramatically lower noise and heat.", customGpu: { core_offset_mhz: 135, mem_offset_mhz: 500, power_limit_w: 85 }, tempGpu: 78, danger: false },
        { name: "RTX 4060/4070 Sweet-Spot 105W", spec: "+195 Core · +900 VRAM · 105W TGP · 82°C", desc: "Optimal Ada voltage-ceiling curve for 1440p gaming.", customGpu: { core_offset_mhz: 195, mem_offset_mhz: 900, power_limit_w: 105 }, tempGpu: 82, danger: false },
        { name: "RTX 4060/4070 Max Boost", spec: "+240 Core · +1100 VRAM · 130W TGP · 85°C", desc: "Maximum boost headroom for benchmarks.", customGpu: { core_offset_mhz: 240, mem_offset_mhz: 1100, power_limit_w: 130 }, tempGpu: 85, danger: true },
      ],
    },
    amd_rx7000: {
      title: "AMD RADEON RX 7700S / 7900M — RDNA 3 PLAYBOOK",
      meta: "AMDGPU DRM · RDNA 3 · SMARTSHIFT",
      notes: [
        "<strong>Native Linux `amdgpu` Stack:</strong> RDNA 3 mobile GPUs expose power cap (<code>power1_cap</code>), edge/junction thermals, and DPM performance levels directly via open-source Linux sysfs — zero proprietary driver needed.",
        "<strong>SmartShift Balance:</strong> Keep CPU PL1 reasonable (65–85W) so AMD SmartShift routes maximum thermal & power budget to the Radeon dGPU in GPU-bound titles.",
      ],
      recipes: [
        { name: "Radeon Quiet Efficiency", spec: "90W Cap · Balanced DPM · 80°C Target", desc: "Quiet 1080p/1440p gaming with low junction temps.", customGpu: { core_offset_mhz: 0, mem_offset_mhz: 0, power_limit_w: 90 }, tempGpu: 80, danger: false },
        { name: "Radeon High Performance", spec: "130W Cap · High DPM · 85°C Target", desc: "Sustained high-TGP RDNA 3 gaming performance.", customGpu: { core_offset_mhz: 0, mem_offset_mhz: 0, power_limit_w: 130 }, tempGpu: 85, danger: false },
      ],
    },
  };

  function autoSelectHardwarePlaybooks(cpuModel, gpuName) {
    const c = String(cpuModel || "").toLowerCase();
    const g = String(gpuName || "").toLowerCase();
    let ck = "intel_275hx";
    if (c.includes("7945hx") || c.includes("9955hx") || c.includes("7845hx")) ck = "amd_7945hx";
    else if (c.includes("ryzen") || c.includes("amd")) ck = "amd_hx370";
    else if (c.includes("14900") || c.includes("14700") || c.includes("13900") || c.includes("13700")) ck = "intel_14900hx";

    let gk = "nv_rtx50";
    if (g.includes("radeon") || g.includes("rx ")) gk = "amd_rx7000";
    else if (g.includes("4080") || g.includes("4090")) gk = "nv_rtx40_hi";
    else if (g.includes("4060") || g.includes("4070") || g.includes("4050")) gk = "nv_rtx40_mid";

    state.pbCpuKey = ck;
    state.pbGpuKey = gk;
    state.pbAutoDetected = true;
    for (const id of ["pb-cpu-select", "oc-pb-cpu-select"]) {
      const el = document.getElementById(id);
      if (el) el.value = ck;
    }
    for (const id of ["pb-gpu-select", "oc-pb-gpu-select"]) {
      const el = document.getElementById(id);
      if (el) el.value = gk;
    }
    renderHardwarePlaybooks();
  }

  function renderPlaybookSet(prefix, cpuPb, gpuPb) {
    setText(`${prefix}cpu-title`, cpuPb.title);
    setText(`${prefix}cpu-meta`, cpuPb.meta);
    const cn = document.getElementById(`${prefix}cpu-notes`);
    if (cn) cn.innerHTML = cpuPb.notes.map((p) => `<p>${p}</p>`).join("");
    const cr = document.getElementById(`${prefix}cpu-recipes`);
    if (cr) {
      cr.innerHTML = cpuPb.recipes
        .map(
          (r, idx) => `<div class="recipe-card${r.danger ? " danger-border" : ""}">
            <div class="rc-info">
              <div class="rc-head"><span>${escapeHtml(r.name)}</span><span class="mono rc-spec">${escapeHtml(r.spec)}</span></div>
              <p>${escapeHtml(r.desc)}</p>
            </div>
            <button class="action-btn ${r.danger ? "danger" : "primary"} mini-btn" data-pbapply-cpu="${idx}">APPLY THIS RECIPE</button>
          </div>`
        )
        .join("");
      cr.querySelectorAll("[data-pbapply-cpu]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const r = cpuPb.recipes[Number(btn.getAttribute("data-pbapply-cpu"))];
          if (!r) return;
          if (r.preset) {
            await apiAction("apply_community_preset", { preset: r.preset });
          } else if (r.customCpu) {
            await apiAction("set_cpu_oc", r.customCpu);
            if (r.tempCpu) await apiAction("set_temp_limits", { cpu_max_temp_c: r.tempCpu }, true);
          }
          await pollTelemetry();
        });
      });
    }

    setText(`${prefix}gpu-title`, gpuPb.title);
    setText(`${prefix}gpu-meta`, gpuPb.meta);
    const gn = document.getElementById(`${prefix}gpu-notes`);
    if (gn) gn.innerHTML = gpuPb.notes.map((p) => `<p>${p}</p>`).join("");
    const gr = document.getElementById(`${prefix}gpu-recipes`);
    if (gr) {
      gr.innerHTML = gpuPb.recipes
        .map(
          (r, idx) => `<div class="recipe-card${r.danger ? " danger-border" : ""}">
            <div class="rc-info">
              <div class="rc-head"><span>${escapeHtml(r.name)}</span><span class="mono rc-spec">${escapeHtml(r.spec)}</span></div>
              <p>${escapeHtml(r.desc)}</p>
            </div>
            <button class="action-btn ${r.danger ? "danger" : "cyan-btn"} mini-btn" data-pbapply-gpu="${idx}">APPLY THIS RECIPE</button>
          </div>`
        )
        .join("");
      gr.querySelectorAll("[data-pbapply-gpu]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const r = gpuPb.recipes[Number(btn.getAttribute("data-pbapply-gpu"))];
          if (!r) return;
          if (r.preset) {
            await apiAction("apply_community_preset", { preset: r.preset });
          } else if (r.customGpu) {
            await apiAction("set_gpu_oc", r.customGpu);
            if (r.tempGpu) await apiAction("set_temp_limits", { gpu_max_temp_c: r.tempGpu }, true);
          }
          await pollTelemetry();
        });
      });
    }
  }

  function renderHardwarePlaybooks() {
    const cpuPb = CPU_PLAYBOOKS[state.pbCpuKey] || CPU_PLAYBOOKS.intel_275hx;
    const gpuPb = GPU_PLAYBOOKS[state.pbGpuKey] || GPU_PLAYBOOKS.nv_rtx50;
    for (const id of ["pb-cpu-select", "oc-pb-cpu-select"]) {
      const el = document.getElementById(id);
      if (el && el.value !== state.pbCpuKey) el.value = state.pbCpuKey;
    }
    for (const id of ["pb-gpu-select", "oc-pb-gpu-select"]) {
      const el = document.getElementById(id);
      if (el && el.value !== state.pbGpuKey) el.value = state.pbGpuKey;
    }
    renderPlaybookSet("pb-", cpuPb, gpuPb);
    renderPlaybookSet("oc-pb-", cpuPb, gpuPb);
  }

  function renderBenchStress(bs) {
    if (!bs || typeof bs !== "object") return;
    const running = Boolean(bs.running);
    const tgt = String(bs.target || "cpu").toLowerCase();
    const live = bs.live || {};
    const res = bs.result || {};
    const phase = String(bs.phase || (running ? "running" : "idle")).toUpperCase();
    const pct = Math.max(0, Math.min(100, Number(bs.progress_pct) || 0));

    setBar("bench-progress-bar", pct);
    const pBadge = document.getElementById("bench-phase-badge");
    if (pBadge) {
      setText("bench-phase-badge", `${tgt.toUpperCase()} // ${phase}`);
      pBadge.className = "gate-badge mono " + (phase === "COMPLETE" ? "ok" : running ? "cyan" : phase === "ERROR" ? "err" : "");
    }
    setText(
      "bench-elapsed-meta",
      `${Number(bs.elapsed_sec || 0).toFixed(1)}s · ${Number(live.errors || 0)} ERRORS · ${Math.round(pct)}%`
    );

    const logEl = document.getElementById("bench-console-log");
    if (logEl && Array.isArray(bs.logs) && bs.logs.length) {
      logEl.textContent = bs.logs.join("\n");
      logEl.scrollTop = logEl.scrollHeight;
    }

    const cpuStart = document.getElementById("btn-bench-cpu-start");
    const cpuStop = document.getElementById("btn-bench-cpu-stop");
    const gpuStart = document.getElementById("btn-bench-gpu-start");
    const gpuStop = document.getElementById("btn-bench-gpu-stop");
    if (cpuStart) cpuStart.disabled = running;
    if (gpuStart) gpuStart.disabled = running;
    if (cpuStop) cpuStop.disabled = !(running && tgt === "cpu");
    if (gpuStop) gpuStop.disabled = !(running && tgt === "gpu");

    if (tgt === "cpu") {
      if (res.single_score != null) setText("bcpu-single", String(Math.round(res.single_score)));
      if (res.multi_score != null) setText("bcpu-multi", String(Math.round(res.multi_score)));
      const gf = res.peak_gflops != null ? res.peak_gflops : live.score_rate;
      if (gf != null && Number(gf) > 0) setText("bcpu-gflops", `${Number(gf).toFixed(1)} GFLOP/s`);
      const clk = res.avg_clock_mhz != null ? res.avg_clock_mhz : live.clock_mhz;
      if (clk != null && Number(clk) > 0) setText("bcpu-clock", `${Math.round(clk)} MHz`);
      const tmp = res.peak_temp_c != null ? res.peak_temp_c : live.temp_c;
      const pwr = res.avg_power_w != null ? res.avg_power_w : live.power_w;
      if (tmp != null && Number(tmp) > 0) {
        setText("bcpu-temppwr", `${formatTemp(tmp, 1)} · ${pwr != null ? Number(pwr).toFixed(0) + "W" : "--W"}`);
      }
      const ok = res.checksum_ok !== undefined ? res.checksum_ok : live.checksum_ok;
      setText("bcpu-chk", ok === false ? "FAIL" : running ? "VERIFYING..." : phase === "COMPLETE" ? "PASS" : "STANDBY");
    } else if (tgt === "gpu") {
      if (res.gpu_score != null) setText("bgpu-score", String(Math.round(res.gpu_score)));
      const tf = res.compute_tflops != null ? res.compute_tflops : live.score_rate;
      if (tf != null && Number(tf) > 0) setText("bgpu-tflops", `${Number(tf).toFixed(2)} TFLOP/s`);
      if (res.vram_gb_s != null) setText("bgpu-vram", `${Number(res.vram_gb_s).toFixed(1)} GB/s`);
      const clk = res.peak_clock_mhz != null ? res.peak_clock_mhz : live.clock_mhz;
      if (clk != null && Number(clk) > 0) setText("bgpu-clock", `${Math.round(clk)} MHz`);
      const tmp = res.peak_temp_c != null ? res.peak_temp_c : live.temp_c;
      const pwr = res.peak_power_w != null ? res.peak_power_w : live.power_w;
      if (tmp != null && Number(tmp) > 0) {
        setText("bgpu-temppwr", `${formatTemp(tmp, 1)} · ${pwr != null ? Number(pwr).toFixed(0) + "W" : "--W"}`);
      }
      const ok = res.checksum_ok !== undefined ? res.checksum_ok : live.checksum_ok;
      setText("bgpu-chk", ok === false ? "FAIL" : running ? "VERIFYING..." : phase === "COMPLETE" ? "PASS" : "STANDBY");
    }

    if (running) {
      if (!state.benchPollTimer) {
        state.benchPollTimer = setInterval(pollBenchStressStatus, 750);
      }
    } else if (state.benchPollTimer) {
      clearInterval(state.benchPollTimer);
      state.benchPollTimer = null;
    }
  }

  async function pollBenchStressStatus() {
    const res = await apiAction("get_bench_stress_status", {}, true);
    if (res && res.ok && res.result) {
      renderBenchStress(res.result);
    }
  }

  function switchManualTab(tab) {
    const valid = ["guide", "playbook", "security", "recovery"];
    const next = valid.includes(tab) ? tab : "guide";
    state.manualTab = next;
    document.querySelectorAll("#manual-subtabs .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-mtab") === next);
    });
    document.getElementById("manual-pane-guide")?.classList.toggle("active", next === "guide");
    document.getElementById("manual-pane-playbook")?.classList.toggle("active", next === "playbook");
    document.getElementById("manual-pane-security")?.classList.toggle("active", next === "security");
    document.getElementById("manual-pane-recovery")?.classList.toggle("active", next === "recovery");
  }

  function renderGuideTab(tabKey) {
    state.guideTab = TAB_GUIDES[tabKey] ? tabKey : "deck";
    document.querySelectorAll("#guide-tab-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-gtab") === state.guideTab);
    });
    const root = document.getElementById("guide-steps-container");
    if (!root) return;
    const steps = TAB_GUIDES[state.guideTab] || [];
    root.innerHTML = steps
      .map(
        (s) => `<article class="panel manual-card guide-step-card">
          <div class="step-num">${escapeHtml(s.n)} // ${escapeHtml(state.guideTab.toUpperCase())}</div>
          <h3>${escapeHtml(s.t)}</h3>
          <p>${escapeHtml(s.b)}</p>
        </article>`
      )
      .join("");
  }

  async function persistSettings(patch) {
    applySettingsLocally(patch);
    await apiAction("set_settings", state.settings, true);
  }

  function restartTelemetryPollLoop() {
    if (state.pollTimerId) clearInterval(state.pollTimerId);
    const ms = Math.max(500, Math.min(5000, Number(state.settings.poll_interval_ms) || 1000));
    state.pollTimerId = setInterval(pollTelemetry, ms);
  }

  function setRatioSlider(sliderId, labelId, ratio) {
    const s = document.getElementById(sliderId);
    const l = document.getElementById(labelId);
    if (s) s.value = ratio;
    if (l) l.textContent = `${ratio}x (${(ratio / 10).toFixed(1)}G)`;
  }

  const SCAN_MODES = {
    gpu: [
      { id: "core", title: "Core Offset (Clocks Only)", desc: "CUDA FP32 FMA shader math sweep on stock V/F voltage curve" },
      { id: "vram", title: "VRAM Offset (Clocks Only)", desc: "128 MB GDDR7 pattern & checksum integrity sweep" },
      { id: "both", title: "Full Core + VRAM", desc: "Sequential Core + VRAM optimization with automatic backoff" },
    ],
    cpu: [
      { id: "clocks_only", title: "Clocks-Only Sweep — No Voltage (Live Now)", desc: "Steps P/E clock ceilings only — zero FIVR voltage or RAPL writes" },
      { id: "power_sweetspot", title: "Power & Thermal Sweet-Spot", desc: "Steps PL1/PL2 + HWP boost (no FIVR voltage changes)" },
      { id: "ratio", title: "Turbo Ratio Step (MSR)", desc: "Steps +1x MSR 0x1AD/0x650 multipliers (unlocked MSR)" },
      { id: "undervolt", title: "FIVR Undervolt Step (MSR)", desc: "Steps -10mV FIVR offsets (blocked when Clocks-Only is ON)", requiresVoltage: true },
    ],
  };

  const SCAN_WORKLOADS = {
    gpu: [
      { id: "fp32_fma", label: "CUDA FP32 Shader Math (524K threads)" },
      { id: "vram_integrity", label: "GDDR7 VRAM Integrity (128 MB LCG/XOR)" },
      { id: "compute_vram", label: "Combined Shader Math + GDDR7 VRAM" },
    ],
    cpu: [
      { id: "fp64_fma", label: "Heavy FP64 Vector Math (AVX/FMA)" },
      { id: "mixed_3d_cache", label: "3D Physics, Int Hash & Cache Sweep" },
    ],
  };

  function populateScanWorkloads() {
    const sel = document.getElementById("scan-workload-select");
    if (!sel) return;
    const opts = SCAN_WORKLOADS[state.scanTarget] || SCAN_WORKLOADS.gpu;
    if (!opts.some((o) => o.id === state.scanWorkloadType)) {
      state.scanWorkloadType = opts[0].id;
    }
    sel.innerHTML = opts
      .map((o) => `<option value="${o.id}">${escapeHtml(o.label)}</option>`)
      .join("");
    sel.value = state.scanWorkloadType;
  }

  function syncScanStepInputs() {
    const incEl = document.getElementById("scan-step-inc");
    const ceilEl = document.getElementById("scan-max-ceiling");
    if (!incEl || !ceilEl) return;
    if (state.scanTarget === "gpu" && state.scanMode === "vram") {
      incEl.value = 100; ceilEl.value = 1500;
    } else if (state.scanTarget === "gpu") {
      incEl.value = 15; ceilEl.value = 300;
    } else {
      incEl.value = 200;
      ceilEl.value = state.scanCoreScope === "e_only" ? 4700 : 5400;
    }
  }

  function renderScanModeCards() {
    const list = document.getElementById("scan-mode-list");
    const scopeGrp = document.getElementById("scan-core-scope-group");
    if (scopeGrp) scopeGrp.classList.toggle("hidden", state.scanTarget !== "cpu");
    setSwitchById("scan-toggle-clocks-only", state.scanClocksOnly !== false);
    setSwitchById("scan-toggle-fan-boost", state.scanAutoFanBoost !== false);
    populateScanWorkloads();
    if (!list) return;
    const modes = SCAN_MODES[state.scanTarget] || SCAN_MODES.gpu;
    if (!modes.some((m) => m.id === state.scanMode) || (state.scanClocksOnly && state.scanMode === "undervolt")) {
      state.scanMode = modes[0].id;
    }
    list.innerHTML = modes
      .map((m) => {
        const blocked = Boolean(m.requiresVoltage && state.scanClocksOnly);
        return `
        <button type="button" class="scan-mode-card ${m.id === state.scanMode ? "active" : ""} ${blocked ? "is-disabled" : ""}" data-scanmode="${m.id}" ${blocked ? "disabled" : ""}>
          <span class="sm-title">${escapeHtml(m.title)}</span>
          <span class="sm-desc">${escapeHtml(m.desc)}</span>
        </button>
      `;
      })
      .join("");
    list.querySelectorAll("[data-scanmode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.scanMode = btn.getAttribute("data-scanmode");
        renderScanModeCards();
        updateScanBackoffScale();
        syncScanStepInputs();
      });
    });
    updateScanBackoffScale();
  }

  function updateScanBackoffScale() {
    const lblText = document.getElementById("lbl-scan-backoff-text");
    const s = document.getElementById("scan-backoff");
    const v = document.getElementById("val-scan-backoff");
    const ticks = document.getElementById("ticks-scan-backoff");
    if (!s || !lblText || !v) return;
    if (state.scanTarget === "gpu" && state.scanMode === "vram") {
      lblText.textContent = "SAFETY BACKOFF MARGIN (VRAM)";
      s.min = 50; s.max = 300; s.step = 50; s.value = 150;
      v.textContent = "150 MHz";
      if (ticks) ticks.innerHTML = "<span>50 MHz</span><span>150 MHz</span><span>250 MHz</span><span>300 MHz</span>";
    } else if (state.scanTarget === "gpu") {
      lblText.textContent = "SAFETY BACKOFF MARGIN (CORE)";
      s.min = 15; s.max = 60; s.step = 15; s.value = 30;
      v.textContent = "30 MHz";
      if (ticks) ticks.innerHTML = "<span>15 MHz</span><span>30 MHz</span><span>45 MHz</span><span>60 MHz</span>";
    } else {
      lblText.textContent = "SAFETY BACKOFF MARGIN (STEPS)";
      s.min = 1; s.max = 3; s.step = 1; s.value = 1;
      v.textContent = "1 step";
      if (ticks) ticks.innerHTML = "<span>1 step</span><span>2 steps</span><span>3 steps</span>";
    }
  }

  function formatScanStepObj(step) {
    if (!step) return "--";
    if (typeof step === "string") return step;
    if (typeof step === "object") {
      const idx = step.step != null ? `#${step.step}` : "";
      const lbl = step.label || (step.core_offset_mhz != null ? `Core ${formatSigned(step.core_offset_mhz)}` : "");
      if (idx && lbl) return `${idx} · ${lbl}`;
      return lbl || idx || "--";
    }
    return String(step);
  }

  function formatScanSummaryObj(obj) {
    if (!obj) return "--";
    if (typeof obj === "string") return obj;
    if (obj.summary) return obj.summary;
    const parts = [];
    if (obj.core_offset_mhz != null && (obj.mem_offset_mhz == null || obj.core_offset_mhz !== 0 || obj.mem_offset_mhz === 0)) {
      parts.push(`${formatSigned(obj.core_offset_mhz)} Core`);
    }
    if (obj.mem_offset_mhz != null && obj.mem_offset_mhz !== 0) parts.push(`${formatSigned(obj.mem_offset_mhz)} VRAM`);
    if (obj.p_max_mhz != null) parts.push(`P ${obj.p_max_mhz}MHz`);
    if (obj.e_max_mhz != null) parts.push(`E ${obj.e_max_mhz}MHz`);
    if (obj.pl1_w != null) parts.push(`PL1 ${Math.round(obj.pl1_w)}W`);
    if (obj.pl2_w != null) parts.push(`PL2 ${Math.round(obj.pl2_w)}W`);
    if (obj.offset_mv != null) parts.push(`${obj.offset_mv}mV`);
    if (obj.undervolt_mv != null) parts.push(`${obj.undervolt_mv}mV`);
    if (obj.p_core_max_ratio != null) parts.push(`P ${obj.p_core_max_ratio}x`);
    if (obj.e_core_max_ratio != null) parts.push(`E ${obj.e_core_max_ratio}x`);
    if (obj.ratio != null) parts.push(`${obj.ratio}x`);
    return parts.length ? parts.join(" · ") : "--";
  }

  function renderAutoScanState(scan) {
    if (!scan || typeof scan !== "object") return;
    state.lastScanState = scan;
    const running = Boolean(scan.running);
    const pct = Math.max(0, Math.min(100, Number(scan.progress_pct) || 0));

    setText("scan-progress-pct", `${Math.round(pct)}%`);
    setBar("scan-progress-bar", pct);
    const rawPhase = String(scan.phase || (running ? "SCANNING" : "IDLE")).toLowerCase();
    const paceCnt = Number(scan.thermal_pace_events || 0);
    const phaseLabel = rawPhase === "thermal_pacing"
      ? (paceCnt > 0 ? `THERMAL PACING (x${paceCnt})` : "THERMAL PACING")
      : rawPhase.replace(/_/g, " ").toUpperCase();
    setText("scan-stat-phase", phaseLabel);
    setText("scan-stat-step", formatScanStepObj(scan.current_step));
    setText("scan-stat-best", formatScanSummaryObj(scan.best_stable));
    setText(
      "scan-stat-verified",
      scan.verified_result ? formatScanSummaryObj(scan.verified_result) : running ? "RUNNING..." : "PENDING"
    );

    const wi = scan.workload_info;
    if (wi && typeof wi === "object") {
      setText("scan-wl-title", `${wi.engine || "ENGINE"} · ${wi.title || "WORKLOAD"}`.toUpperCase());
      setText("scan-wl-scope", wi.core_scope || (scan.target === "cpu" ? "CPU" : "RTX dGPU"));
      const vp = document.getElementById("scan-wl-vpolicy");
      if (vp) {
        const txt = wi.voltage_policy || "STRICTLY CLOCKS ONLY (NO VOLTAGE)";
        setText("scan-wl-vpolicy", txt.includes("NO VOLTAGE") ? "CLOCKS ONLY (NO VOLTAGE)" : "VOLTAGE / POWER ENABLED");
        vp.className = "gate-badge " + (txt.includes("NO VOLTAGE") ? "ok" : "warn");
      }
      if (wi.detail) setText("scan-wl-detail", wi.detail);
    }

    const btnStart = document.getElementById("btn-scan-start");
    const btnAbort = document.getElementById("btn-scan-abort");
    const btnApply = document.getElementById("btn-scan-apply");
    if (btnStart) btnStart.disabled = running;
    if (btnAbort) btnAbort.disabled = !running;
    if (btnApply) btnApply.disabled = running || !scan.verified_result;

    const logEl = document.getElementById("oc-scan-log");
    if (logEl && Array.isArray(scan.logs) && scan.logs.length) {
      logEl.textContent = scan.logs.join("\n");
      logEl.scrollTop = logEl.scrollHeight;
    }

    if (ocScanChart) {
      const maxT = Number(document.getElementById("scan-max-temp")?.value || scan.max_temp_c || 85);
      ocScanChart.setData({ ...scan, maxTempC: maxT });
    }
  }

  async function pollOcScanStatus() {
    const res = await apiAction("get_oc_scan_status", {}, true);
    if (res && res.ok && res.result) {
      renderAutoScanState(res.result);
    }
  }

  function setSliderSigned(sliderId, labelId, val, suffix) {
    const s = document.getElementById(sliderId);
    const l = document.getElementById(labelId);
    if (s) s.value = val;
    if (l) l.textContent = `${formatSigned(val)}${suffix}`;
  }

  function setSwitchById(id, checked) {
    const el = document.getElementById(id);
    if (el) el.setAttribute("aria-checked", checked ? "true" : "false");
  }

  function setInputVal(id, val) {
    const el = document.getElementById(id);
    if (el && document.activeElement !== el) el.value = val;
  }

  function setText(id, val) {
    const s = String(val);
    if (lastText.get(id) === s) return;
    const el = document.getElementById(id);
    if (el) {
      el.textContent = s;
      lastText.set(id, s);
    }
  }

  function setBar(id, pct) {
    const el = document.getElementById(id);
    if (el) el.style.width = `${Math.max(0, Math.min(100, Number(pct) || 0)).toFixed(1)}%`;
  }

  function setSlider(sliderId, labelId, val, suffix) {
    const s = document.getElementById(sliderId);
    const l = document.getElementById(labelId);
    if (s) s.value = val;
    if (l) l.textContent = `${val}${suffix}`;
  }

  function syncSwitch(key, checked) {
    const btn = document.querySelector(`[data-toggle-btn="${key}"]`);
    if (btn) btn.setAttribute("aria-checked", checked ? "true" : "false");
  }

  // ==========================================================================
  // VIEW 3: CHASSIS THERMAL SENSOR HEATMAP
  // ==========================================================================
  function renderHeatmap(therm, cpuTemp, gpuTemp) {
    const grid = document.getElementById("thermal-heatmap-grid");
    if (!grid) return;

    const items = [];
    if (cpuTemp != null) items.push({ name: "CPU Package", temp: cpuTemp });
    if (gpuTemp != null) items.push({ name: "RTX 5070 Ti", temp: gpuTemp });
    (therm.zones || []).forEach((z) => {
      if (z && z.temp_c != null) items.push({ name: z.name, temp: z.temp_c });
    });
    (therm.dimms || []).forEach((d) => {
      if (d && d.temp_c != null) items.push({ name: d.name, temp: d.temp_c });
    });
    (therm.nvme || []).forEach((n) => {
      if (n && n.temp_c != null) items.push({ name: n.name, temp: n.temp_c });
    });
    if (therm.wifi_temp_c != null) {
      items.push({ name: "Intel Wi-Fi RF", temp: therm.wifi_temp_c });
    }

    setText("heatmap-count", `${items.length} SENSORS ACTIVE`);

    grid.innerHTML = items
      .map((item) => {
        const t = Number(item.temp);
        const pct = Math.max(5, Math.min(100, ((t - 20) / 80) * 100));
        const col =
          t >= 85 ? "#FF2E54" : t >= 70 ? "#FF6B1A" : t >= 55 ? "#FFB800" : "#00E5FF";
        return `
          <div class="heat-cell">
            <div class="heat-top">
              <span class="heat-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
              <span class="heat-val mono" style="color:${col}">${formatTemp(t, 1)}</span>
            </div>
            <div class="heat-bar"><i style="width:${pct.toFixed(0)}%;background:${col}"></i></div>
          </div>
        `;
      })
      .join("");
  }

  // ==========================================================================
  // VIEW 4: CHROMA DECK SYNC & HID STATUS
  // ==========================================================================
  function syncRgbControlsFromDraft() {
    const d = state.rgbDraft;
    document.querySelectorAll("#rgb-mode-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-rgbmode") === d.mode);
    });
    document.querySelectorAll("#rgb-dir-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-rgbdir") === d.direction);
    });
    document.querySelectorAll("#rgb-reactive-pills .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-react") === d.reactive_source);
    });
    setSlider("slider-rgb-bright", "val-rgb-bright", d.brightness, "%");
    setSlider("slider-rgb-speed", "val-rgb-speed", d.speed, " / 9");

    d.zones.forEach((hex, idx) => {
      const cIn = document.querySelector(`[data-zone-color="${idx}"]`);
      const hIn = document.querySelector(`[data-zone-hex="${idx}"]`);
      if (cIn) cIn.value = hex;
      if (hIn && document.activeElement !== hIn) hIn.value = hex.toUpperCase();
    });
  }

  function selectRgbZone(idx) {
    state.selectedRgbZone = idx;
    if (chromaKb) chromaKb.setSelectedZone(idx);
    document.querySelectorAll(".zone-card").forEach((c) => {
      c.classList.toggle("active", Number(c.getAttribute("data-zone-idx")) === idx);
    });
    document.querySelectorAll("[data-selectzone]").forEach((t) => {
      t.classList.toggle("active", Number(t.getAttribute("data-selectzone")) === idx);
    });
  }

  function renderRgbHidStatus(rgb, drv) {
    const list = document.getElementById("rgb-hid-list");
    if (!list) return;
    const devs = rgb.hid_devices || [];
    const feats = drv.features || {};
    const activeBackend = String(rgb.active_backend || "").toLowerCase();
    setText(
      "rgb-backend-badge",
      activeBackend === "enek5130_hid"
        ? "ENEK5130 I2C-HID LIVE"
        : feats.rgb_wmi
        ? "WMI v4 + I2C-HID"
        : feats.rgb_hid
        ? "I2C-HID READY"
        : "PREVIEW / UDEV REQ"
    );

    const targetsEl = document.getElementById("rgb-targets-strip");
    if (targetsEl) {
      const targets = Array.isArray(rgb.targets) && rgb.targets.length
        ? rgb.targets
        : [
            { id: "0x21", name: "4-Zone Keyboard", zones: 4 },
            { id: "0x65", name: "Lid Crest", zones: 1 },
            { id: "0x83", name: "Chassis LED", zones: 1 },
          ];
      targetsEl.innerHTML = targets
        .map(
          (tg) =>
            `<span class="rgb-target-pill">● ${escapeHtml(String(tg.id))} ${escapeHtml(tg.name || "Target")} (${tg.zones || 1}z)</span>`
        )
        .join("");
    }

    if (!devs.length) {
      list.innerHTML = `<div class="hid-row"><span>No ENE/Acer HIDraw nodes detected</span><span>--</span></div>`;
      return;
    }

    list.innerHTML = devs
      .map(
        (d) => `
        <div class="hid-row">
          <span>${escapeHtml(d.name || "HID")} (${escapeHtml(d.vid || "????")}:${escapeHtml(d.pid || "????")}) · ${escapeHtml(d.path || "")}</span>
          <span style="color:${d.accessible ? "#10E88A" : "#FFB800"}">${d.accessible ? "RW READY" : "UDEV REQ"}</span>
        </div>
      `
      )
      .join("");
  }

  // ==========================================================================
  // VIEW 5: HARDWARE FORGE (DRIVER, VAULT, LAB MATRIX, WMI CONSOLE)
  // ==========================================================================
  function renderForgeDriverSummary(drv) {
    const b = String(drv.backend || "none").toLowerCase();
    setText("forge-backend", b.toUpperCase());
    setText("forge-mod-loaded", b === "helion_ec" ? "LOADED" : "NOT INSTALLED");
    setText("forge-sb", String(drv.secure_boot || "unknown").toUpperCase());
    setText("forge-priv", drv.privileged ? "ROOT / DAEMON" : "UNPRIVILEGED");

    const chips = document.getElementById("forge-feature-chips");
    if (chips && drv.features) {
      chips.innerHTML = Object.entries(drv.features)
        .map(
          ([k, v]) =>
            `<span class="feat-chip ${v ? "on" : ""}">${v ? "●" : "○"} ${escapeHtml(k.toUpperCase())}</span>`
        )
        .join("");
    }
  }

  async function loadAppState() {
    try {
      const s = await apiGet("/api/state");
      state.appState = s;
      renderProfileVault(s.profiles || {});
    } catch (_) {
      // ignore transient
    }
  }

  function renderProfileVault(profiles) {
    const list = document.getElementById("vault-profile-list");
    if (!list) return;
    const entries = Object.entries(profiles);
    setText("vault-count", `${entries.length} PROFILES`);
    if (!entries.length) {
      list.innerHTML = `<div class="vault-item"><span class="vault-meta">No saved profiles yet</span></div>`;
      return;
    }
    list.innerHTML = entries
      .map(([name, cfg]) => {
        const mode = String(cfg.thermal_profile || "custom").toUpperCase();
        const pl1 = cfg.rapl?.pl1_w ?? cfg.pl1_w ?? "--";
        const pl2 = cfg.rapl?.pl2_w ?? cfg.pl2_w ?? "--";
        return `
          <div class="vault-item">
            <div>
              <div class="vault-name">${escapeHtml(name)}</div>
              <div class="vault-meta mono">${mode} · PL1 ${pl1}W / PL2 ${pl2}W</div>
            </div>
            <div class="vault-btns">
              <button class="action-btn" data-vault-load="${escapeAttr(name)}">LOAD</button>
              <button class="action-btn danger" data-vault-del="${escapeAttr(name)}">DEL</button>
            </div>
          </div>
        `;
      })
      .join("");

    list.querySelectorAll("[data-vault-load]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const name = btn.getAttribute("data-vault-load");
        await apiAction("load_profile", { name });
        state.rgbUserDirty = false;
        state.slidersDirty.rapl = false;
        state.slidersDirty.policy = false;
        await pollTelemetry();
      });
    });

    list.querySelectorAll("[data-vault-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const name = btn.getAttribute("data-vault-del");
        await apiAction("delete_profile", { name });
        await loadAppState();
      });
    });
  }

  async function loadHardwareLab() {
    const res = await apiAction("get_hardware_lab", {}, true);
    if (res && res.ok && res.result) {
      state.hardwareLab = res.result;
      renderLabTable();
    }
  }

  function renderLabTable() {
    const head = document.getElementById("lab-table-head");
    const body = document.getElementById("lab-table-body");
    if (!head || !body) return;

    const lab = state.hardwareLab || {};
    const q = state.labSearch.trim().toLowerCase();
    const tab = state.labTab;

    const match = (obj) => !q || JSON.stringify(obj).toLowerCase().includes(q);

    if (tab === "wmi") {
      head.innerHTML = `<tr><th>WMI GUID</th><th>DESCRIPTION</th><th>ACPI / BUS</th><th>DRIVER</th></tr>`;
      const rawRows = lab.wmi_devices || lab.wmi_guids || [];
      const isAcerKey = (r) => {
        const up = String(r.guid || r.device || "").toUpperCase();
        return (
          Boolean(r.highlight) ||
          up.startsWith("7A4DDFE7") ||
          up.startsWith("79772EC5") ||
          up.startsWith("676AA15E") ||
          up.startsWith("6AF4F258")
        );
      };
      const rows = rawRows.filter(match).sort((a, b) => Number(isAcerKey(b)) - Number(isAcerKey(a)));
      body.innerHTML = rows.length
        ? rows
            .map((r) => {
              const g = String(r.guid || r.device || "");
              const hi = isAcerKey(r);
              return `<tr class="${hi ? "highlight" : ""}">
                <td>${escapeHtml(g)}</td>
                <td>${escapeHtml(r.description || r.name || "ACPI WMI Interface")}</td>
                <td>${escapeHtml(r.acpi_bus || r.category || "wmi")}</td>
                <td>${escapeHtml(r.driver || "wmi")}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="4">No matching WMI GUIDs</td></tr>`;
    } else if (tab === "hid") {
      head.innerHTML = `<tr><th>DEVICE NODE</th><th>VID:PID</th><th>CONTROLLER NAME</th><th>ACCESS</th></tr>`;
      const rows = (lab.hidraw_devices || []).filter(match);
      body.innerHTML = rows.length
        ? rows
            .map((r) => {
              const vp = `${r.vid || "????"}:${r.pid || "????"}`;
              const hi =
                r.is_predator_rgb ||
                vp.toUpperCase() === "0CF2:5130" ||
                vp.toUpperCase() === "1025:174B";
              return `<tr class="${hi ? "highlight" : ""}">
                <td>${escapeHtml(r.path || "")}</td>
                <td>${escapeHtml(vp)}</td>
                <td>${escapeHtml(r.name || r.role || "HID Device")}</td>
                <td style="color:${r.accessible ? "#10E88A" : "#FFB800"}">${r.accessible ? "RW READY" : "ROOT / UDEV"}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="4">No matching HIDraw devices</td></tr>`;
    } else if (tab === "pcie") {
      head.innerHTML = `<tr><th>PCI SLOT</th><th>PCI ID / DEVICE</th><th>KERNEL DRIVER</th><th>RUNTIME PM</th></tr>`;
      const rows = (lab.pcie_devices || []).filter(match);
      body.innerHTML = rows.length
        ? rows
            .map((r) => {
              const slot = String(r.slot || r.pci || "");
              const hi = slot.includes("02:00") || slot.includes("00:02");
              const devLabel = r.device || (r.pci_id ? `${r.pci_id} (${r.driver || "unclaimed"})` : r.description || "");
              return `<tr class="${hi ? "highlight" : ""}">
                <td>${escapeHtml(slot)}</td>
                <td>${escapeHtml(devLabel)}</td>
                <td>${escapeHtml(r.driver || "--")}</td>
                <td>${escapeHtml(r.runtime_status || r.runtime_pm || r.status || "--")}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="4">No matching PCIe devices</td></tr>`;
    } else {
      head.innerHTML = `<tr><th>DOMAIN / DEVICE</th><th>TYPE / ROLE</th><th>CURRENT / PL1</th><th>LIMIT / PL2</th></tr>`;
      const cool = (lab.cooling_devices || []).map((c) => ({
        a: c.id || c.name || "cooling",
        b: c.type || "cooling_device",
        c: String(c.cur_state ?? "--"),
        d: String(c.max_state ?? "--"),
      }));
      const rapl = (lab.rapl_domains || []).map((r) => ({
        a: r.id ? `${r.id} (${r.name || ""})` : r.name || "intel-rapl",
        b: "Intel RAPL Power Domain",
        c: r.pl1_w != null ? `PL1 ${Number(r.pl1_w).toFixed(0)}W` : "--",
        d: r.pl2_w != null ? `PL2 ${Number(r.pl2_w).toFixed(0)}W` : "--",
      }));
      const rows = [...rapl, ...cool].filter(match);
      body.innerHTML = rows.length
        ? rows
            .map(
              (r) => `<tr>
                <td>${escapeHtml(r.a)}</td>
                <td>${escapeHtml(r.b)}</td>
                <td>${escapeHtml(r.c)}</td>
                <td>${escapeHtml(r.d)}</td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="4">No matching cooling or RAPL entries</td></tr>`;
    }
  }

  // ==========================================================================
  // EVENT WIRING
  // ==========================================================================
  function wireControls() {
    // Left Rail navigation
    document.querySelectorAll(".rail-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
    });

    // Quick profile bar + Dial detent strip (strictly buttons — NEVER match <body data-profile>!)
    document.querySelectorAll("button[data-profile]").forEach((btn) => {
      btn.addEventListener("click", () => selectProfile(btn.getAttribute("data-profile")));
    });

    // Oscilloscope channel toggles
    document.querySelectorAll("#scope-legend .legend-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        if (!scope) return;
        const ch = chip.getAttribute("data-ch");
        const on = scope.toggleChannel(ch);
        chip.classList.toggle("active", on);
      });
    });

    // Cockpit fan pills
    document.querySelectorAll("#cockpit-fan-pills .seg-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const m = btn.getAttribute("data-fanmode");
        if (m === "max") {
          await apiAction("set_fan_mode", { mode: "manual", cpu_pwm: 100, gpu_pwm: 100 });
        } else {
          await apiAction("set_fan_mode", { mode: m });
        }
        await pollTelemetry();
      });
    });

    // Hardware Control Matrix switches
    document.querySelectorAll("[data-toggle-btn]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.getAttribute("data-toggle-btn");
        const nextVal = btn.getAttribute("aria-checked") !== "true";
        btn.setAttribute("aria-checked", nextVal ? "true" : "false");

        if (key === "thermal_rgb") {
          state.rgbDraft.mode = nextVal ? "thermal" : "wave";
          state.rgbDraft.reactive_source = nextVal ? "cpu_temp" : "none";
          await apiAction("set_rgb", state.rgbDraft);
        } else {
          await apiAction("set_toggle", { key, value: nextVal });
        }
        await pollTelemetry();
      });
    });

    // RAPL sliders & apply
    bindSliderLive("slider-pl1", "val-pl1", " W", () => (state.slidersDirty.rapl = true));
    bindSliderLive("slider-pl2", "val-pl2", " W", () => (state.slidersDirty.rapl = true));
    bindSliderLive("slider-tau", "val-tau", " s", () => (state.slidersDirty.rapl = true));
    onClick("btn-apply-rapl", async () => {
      const pl1_w = Number(document.getElementById("slider-pl1").value);
      const pl2_w = Number(document.getElementById("slider-pl2").value);
      const tau_s = Number(document.getElementById("slider-tau").value);
      await apiAction("set_rapl", { pl1_w, pl2_w, tau_s });
      state.slidersDirty.rapl = false;
      await pollTelemetry();
    });

    // CPU Policy pills & sliders
    document.querySelectorAll("#governor-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.slidersDirty.policy = true;
        document.querySelectorAll("#governor-pills .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
      });
    });
    document.querySelectorAll("#epp-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.slidersDirty.policy = true;
        document.querySelectorAll("#epp-pills .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
      });
    });
    bindSliderLive("slider-pmax", "val-pmax", " MHz", () => (state.slidersDirty.policy = true));
    bindSliderLive("slider-emax", "val-emax", " MHz", () => (state.slidersDirty.policy = true));

    onClick("btn-apply-cpu-policy", async () => {
      const gov = document.querySelector("#governor-pills .seg-btn.active")?.getAttribute("data-gov") || "powersave";
      const epp = document.querySelector("#epp-pills .seg-btn.active")?.getAttribute("data-epp") || "balance_performance";
      const p_max_mhz = Number(document.getElementById("slider-pmax").value);
      const e_max_mhz = Number(document.getElementById("slider-emax").value);
      await apiAction("set_cpu_policy", { governor: gov, epp, p_max_mhz, e_max_mhz });
      state.slidersDirty.policy = false;
      await pollTelemetry();
    });

    // GPU PM pills
    document.querySelectorAll("#gpu-pm-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        const control = b.getAttribute("data-gpupm");
        document.querySelectorAll("#gpu-pm-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        await apiAction("set_gpu_pm", { control });
        await pollTelemetry();
      });
    });

    // Thermal & Fan Curve Studio
    document.querySelectorAll("#curve-target-tabs .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        const t = b.getAttribute("data-curvetarget");
        document.querySelectorAll("#curve-target-tabs .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        if (fanCurve) {
          fanCurve.setTarget(t);
          updateCurvePointsBar(t, fanCurve.getActivePoints());
        }
      });
    });

    document.querySelectorAll("[data-curvepreset]").forEach((b) => {
      b.addEventListener("click", () => {
        if (fanCurve) fanCurve.applyPreset(b.getAttribute("data-curvepreset"));
      });
    });

    bindSliderLive("slider-hyst", "val-hyst", "°C");
    onClick("btn-apply-curve", async () => {
      if (!fanCurve) return;
      const target = fanCurve.target;
      const points = fanCurve.getActivePoints();
      const hysteresis_c = Number(document.getElementById("slider-hyst").value);
      await apiAction("set_fan_curve", { target, points, hysteresis_c });
      await pollTelemetry();
    });

    document.querySelectorAll("#thermal-fan-modes .seg-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        const mode = b.getAttribute("data-fmode");
        const cpu_pwm = Number(document.getElementById("slider-cpu-pwm").value);
        const gpu_pwm = Number(document.getElementById("slider-gpu-pwm").value);
        await apiAction("set_fan_mode", { mode, cpu_pwm, gpu_pwm });
        await pollTelemetry();
      });
    });

    bindSliderLive("slider-cpu-pwm", "val-cpu-pwm", "%");
    bindSliderLive("slider-gpu-pwm", "val-gpu-pwm", "%");
    onClick("btn-apply-manual-pwm", async () => {
      const cpu_pwm = Number(document.getElementById("slider-cpu-pwm").value);
      const gpu_pwm = Number(document.getElementById("slider-gpu-pwm").value);
      await apiAction("set_fan_mode", { mode: "manual", cpu_pwm, gpu_pwm });
      await pollTelemetry();
    });

    // Chroma Deck Controls
    document.querySelectorAll("#rgb-mode-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.rgbUserDirty = true;
        state.rgbDraft.mode = b.getAttribute("data-rgbmode");
        if (state.rgbDraft.mode === "thermal" && state.rgbDraft.reactive_source === "none") {
          state.rgbDraft.reactive_source = "cpu_temp";
        } else if (state.rgbDraft.mode === "load") {
          state.rgbDraft.reactive_source = "cpu_load";
        }
        syncRgbControlsFromDraft();
        if (chromaKb) chromaKb.setState(state.rgbDraft);
      });
    });

    document.querySelectorAll("#rgb-dir-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.rgbUserDirty = true;
        state.rgbDraft.direction = b.getAttribute("data-rgbdir");
        syncRgbControlsFromDraft();
        if (chromaKb) chromaKb.setState(state.rgbDraft);
      });
    });

    document.querySelectorAll("#rgb-reactive-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.rgbUserDirty = true;
        state.rgbDraft.reactive_source = b.getAttribute("data-react");
        syncRgbControlsFromDraft();
        if (chromaKb) chromaKb.setState(state.rgbDraft);
      });
    });

    bindSliderLive("slider-rgb-bright", "val-rgb-bright", "%", (v) => {
      state.rgbUserDirty = true;
      state.rgbDraft.brightness = Number(v);
      if (chromaKb) chromaKb.setState(state.rgbDraft);
    });
    bindSliderLive("slider-rgb-speed", "val-rgb-speed", " / 9", (v) => {
      state.rgbUserDirty = true;
      state.rgbDraft.speed = Number(v);
      if (chromaKb) chromaKb.setState(state.rgbDraft);
    });

    document.querySelectorAll(".palette-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cols = (btn.getAttribute("data-colors") || "").split(",");
        if (cols.length === 4) {
          state.rgbUserDirty = true;
          state.rgbDraft.zones = cols;
          syncRgbControlsFromDraft();
          if (chromaKb) chromaKb.setState(state.rgbDraft);
        }
      });
    });

    document.querySelectorAll(".zone-card").forEach((card) => {
      card.addEventListener("click", () => selectRgbZone(Number(card.getAttribute("data-zone-idx"))));
    });
    document.querySelectorAll("[data-selectzone]").forEach((tag) => {
      tag.addEventListener("click", () => selectRgbZone(Number(tag.getAttribute("data-selectzone"))));
    });

    document.querySelectorAll("[data-zone-color]").forEach((inp) => {
      inp.addEventListener("input", () => {
        const idx = Number(inp.getAttribute("data-zone-color"));
        state.rgbUserDirty = true;
        state.rgbDraft.zones[idx] = inp.value.toUpperCase();
        const hexIn = document.querySelector(`[data-zone-hex="${idx}"]`);
        if (hexIn) hexIn.value = inp.value.toUpperCase();
        if (chromaKb) chromaKb.setState(state.rgbDraft);
      });
    });

    document.querySelectorAll("[data-zone-hex]").forEach((inp) => {
      inp.addEventListener("change", () => {
        const idx = Number(inp.getAttribute("data-zone-hex"));
        let v = inp.value.trim().toUpperCase();
        if (!v.startsWith("#")) v = "#" + v;
        if (/^#[0-9A-F]{6}$/.test(v)) {
          state.rgbUserDirty = true;
          state.rgbDraft.zones[idx] = v;
          const cIn = document.querySelector(`[data-zone-color="${idx}"]`);
          if (cIn) cIn.value = v;
          if (chromaKb) chromaKb.setState(state.rgbDraft);
        }
      });
    });

    onClick("btn-rgb-sync-all", () => {
      state.rgbUserDirty = true;
      const col = state.rgbDraft.zones[state.selectedRgbZone] || "#FF5A1F";
      state.rgbDraft.zones = [col, col, col, col];
      syncRgbControlsFromDraft();
      if (chromaKb) chromaKb.setState(state.rgbDraft);
    });

    onClick("btn-apply-rgb", async () => {
      await apiAction("set_rgb", state.rgbDraft);
      state.rgbUserDirty = false;
      await pollTelemetry();
    });

    // Hardware Forge
    onClick("btn-refresh-lab", () => loadHardwareLab());

    onClick("btn-copy-install", async () => {
      const cmd = document.getElementById("forge-install-cmd")?.textContent || "";
      try {
        await navigator.clipboard.writeText(cmd);
        toast("Copied Fedora DKMS + MOK install command", "ok");
      } catch (_) {
        toast("Command ready — select and copy from box", "info");
      }
    });

    onClick("btn-save-profile", async () => {
      const inp = document.getElementById("input-profile-name");
      const name = (inp?.value || "").trim();
      if (!name) {
        toast("Enter a profile name first", "warn");
        return;
      }
      const res = await apiAction("save_profile", { name });
      if (res.ok && inp) inp.value = "";
      await loadAppState();
    });

    document.querySelectorAll("#lab-tab-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.labTab = b.getAttribute("data-labtab");
        document.querySelectorAll("#lab-tab-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        renderLabTable();
      });
    });

    const searchIn = document.getElementById("lab-search-input");
    if (searchIn) {
      searchIn.addEventListener("input", () => {
        state.labSearch = searchIn.value;
        renderLabTable();
      });
    }

    const armCheck = document.getElementById("wmi-arm-checkbox");
    const armLbl = document.getElementById("wmi-arm-label");
    const execBtn = document.getElementById("btn-exec-wmi");
    if (armCheck && armLbl && execBtn) {
      armCheck.addEventListener("change", () => {
        const armed = armCheck.checked;
        armLbl.textContent = armed ? "ARMED" : "SAFE";
        execBtn.disabled = !armed;
        appendTerminal(armed ? "[INTERLOCK] ARMED — Raw WMI queries unlocked." : "[INTERLOCK] SAFE — Raw WMI queries locked.");
      });
    }

    onClick("btn-exec-wmi", async () => {
      if (!armCheck?.checked) return;
      const method_id = document.getElementById("wmi-method-input")?.value.trim() || "0x05";
      const arg = document.getElementById("wmi-arg-input")?.value.trim() || "0x00000001";
      appendTerminal(`> WMI_QUERY method=${method_id} arg=${arg}`);
      const res = await apiAction("wmi_raw_query", { method_id, arg, confirm: true }, true);
      if (res.ok) {
        appendTerminal(`< OK ${JSON.stringify(res.result)}`);
      } else {
        appendTerminal(`< ERR ${res.error}`);
      }
    });

    onClick("btn-export-snapshot", async () => {
      const res = await apiAction("export_snapshot", {}, true);
      if (res.ok && res.result) {
        const blob = new Blob([JSON.stringify(res.result, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `helion-phn16-73-snapshot-${Date.now()}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        appendTerminal("[EXPORT] Diagnostic JSON bundle generated & downloaded.");
        toast("Diagnostic JSON snapshot exported", "ok");
      }
    });

    // ======================================================================
    // OVERCLOCKING STUDIO CONTROLS (BASIC + EXPERT)
    // ======================================================================
    document.querySelectorAll("#oc-mode-tabs .seg-btn").forEach((b) => {
      b.addEventListener("click", () => switchOcTab(b.getAttribute("data-octab")));
    });

    onClick("btn-oc-reset-all", async () => {
      await apiAction("reset_all_oc", {});
      state.slidersDirty.ocGpu = false;
      state.slidersDirty.ocCpu = false;
      state.slidersDirty.ocVolt = false;
      await pollTelemetry();
    });

    document.querySelectorAll("#oc-preset-grid .oc-preset-card").forEach((card) => {
      card.addEventListener("click", async () => {
        const preset = card.getAttribute("data-ocpreset");
        await apiAction("set_oc_preset", { preset });
        state.slidersDirty.ocGpu = false;
        state.slidersDirty.ocCpu = false;
        await pollTelemetry();
      });
    });

    // Basic GPU sliders
    bindSliderSigned("oc-gpu-core", "val-oc-gpu-core", " MHz", () => (state.slidersDirty.ocGpu = true));
    bindSliderSigned("oc-gpu-mem", "val-oc-gpu-mem", " MHz", () => (state.slidersDirty.ocGpu = true));
    bindSliderLive("oc-gpu-tgp", "val-oc-gpu-tgp", " W", () => (state.slidersDirty.ocGpu = true));

    onClick("btn-apply-gpu-oc-basic", async () => {
      await apiAction("set_gpu_oc", {
        core_offset_mhz: Number(document.getElementById("oc-gpu-core").value),
        mem_offset_mhz: Number(document.getElementById("oc-gpu-mem").value),
        power_limit_w: Number(document.getElementById("oc-gpu-tgp").value),
        expert: false,
      });
      state.slidersDirty.ocGpu = false;
      await pollTelemetry();
    });

    const resetGpuFn = async () => {
      await apiAction("reset_gpu_oc", {});
      state.slidersDirty.ocGpu = false;
      await pollTelemetry();
    };
    onClick("btn-reset-gpu-oc-basic", resetGpuFn);
    onClick("btn-reset-gpu-oc-expert", resetGpuFn);

    // Basic CPU sliders & toggles
    bindSliderLive("oc-cpu-pl1", "val-oc-cpu-pl1", " W", () => (state.slidersDirty.ocCpu = true));
    bindSliderLive("oc-cpu-pl2", "val-oc-cpu-pl2", " W", () => (state.slidersDirty.ocCpu = true));
    bindSliderLive("oc-cpu-pl4", "val-oc-cpu-pl4", " W", () => (state.slidersDirty.ocCpu = true));
    bindSliderLive("oc-cpu-tau", "val-oc-cpu-tau", " s", () => (state.slidersDirty.ocCpu = true));

    ["oc-toggle-hwp", "oc-toggle-turbo", "oc-lock-gpu-toggle", "oc-lock-mem-toggle", "oc-toggle-persist"].forEach((id) => {
      onClick(id, () => {
        const el = document.getElementById(id);
        if (!el) return;
        const next = el.getAttribute("aria-checked") !== "true";
        el.setAttribute("aria-checked", next ? "true" : "false");
        if (id.includes("hwp") || id.includes("turbo")) state.slidersDirty.ocCpu = true;
        else state.slidersDirty.ocGpu = true;
      });
    });

    onClick("btn-apply-cpu-oc-basic", async () => {
      const pl1_w = Number(document.getElementById("oc-cpu-pl1").value);
      const pl2_w = Number(document.getElementById("oc-cpu-pl2").value);
      const pl4_w = Number(document.getElementById("oc-cpu-pl4").value);
      const needsExpertBounds = pl1_w > 125 || pl2_w > 190 || pl4_w > 300;
      await apiAction("set_cpu_oc", {
        pl1_w,
        pl2_w,
        pl4_w,
        tau_s: Number(document.getElementById("oc-cpu-tau").value),
        hwp_dynamic_boost: document.getElementById("oc-toggle-hwp")?.getAttribute("aria-checked") === "true",
        turbo_boost: document.getElementById("oc-toggle-turbo")?.getAttribute("aria-checked") === "true",
        expert: needsExpertBounds,
      });
      state.slidersDirty.ocCpu = false;
      await pollTelemetry();
    });

    // Expert Interlock
    const ocArmCheck = document.getElementById("oc-expert-arm");
    if (ocArmCheck) {
      ocArmCheck.addEventListener("change", () => {
        state.ocExpertArmed = ocArmCheck.checked;
        updateExpertGateButtons();
        appendMsrLog(
          state.ocExpertArmed
            ? "[INTERLOCK] EXPERT ARMED — Expanded NVML, FIVR 0x150, and MSR WRITE unlocked."
            : "[INTERLOCK] SAFE — High-risk OC writes locked."
        );
      });
    }

    // Expert GPU sliders & apply
    bindSliderSigned("oc-exp-gpu-core", "val-oc-exp-gpu-core", " MHz", () => (state.slidersDirty.ocGpu = true));
    bindSliderSigned("oc-exp-gpu-mem", "val-oc-exp-gpu-mem", " MHz", () => (state.slidersDirty.ocGpu = true));
    bindSliderLive("oc-exp-gpu-tgp", "val-oc-exp-gpu-tgp", " W", () => (state.slidersDirty.ocGpu = true));

    onClick("btn-apply-gpu-oc-expert", async () => {
      if (!state.ocExpertArmed) return;
      const lockGpu = document.getElementById("oc-lock-gpu-toggle")?.getAttribute("aria-checked") === "true";
      const lockMem = document.getElementById("oc-lock-mem-toggle")?.getAttribute("aria-checked") === "true";
      await apiAction("set_gpu_oc", {
        core_offset_mhz: Number(document.getElementById("oc-exp-gpu-core").value),
        mem_offset_mhz: Number(document.getElementById("oc-exp-gpu-mem").value),
        power_limit_w: Number(document.getElementById("oc-exp-gpu-tgp").value),
        locked_gpu_min_mhz: lockGpu ? Number(document.getElementById("oc-lock-gpu-min").value) : null,
        locked_gpu_max_mhz: lockGpu ? Number(document.getElementById("oc-lock-gpu-max").value) : null,
        locked_mem_min_mhz: lockMem ? Number(document.getElementById("oc-lock-mem-min").value) : null,
        locked_mem_max_mhz: lockMem ? Number(document.getElementById("oc-lock-mem-max").value) : null,
        persistence_mode: document.getElementById("oc-toggle-persist")?.getAttribute("aria-checked") === "true",
        expert: true,
      });
      state.slidersDirty.ocGpu = false;
      await pollTelemetry();
    });

    // FIVR Voltage Offsets
    bindSliderSigned("oc-mv-pcore", "val-oc-mv-pcore", " mV", () => (state.slidersDirty.ocVolt = true));
    bindSliderSigned("oc-mv-ecore", "val-oc-mv-ecore", " mV", () => (state.slidersDirty.ocVolt = true));
    bindSliderSigned("oc-mv-ring", "val-oc-mv-ring", " mV", () => (state.slidersDirty.ocVolt = true));
    bindSliderSigned("oc-mv-igpu", "val-oc-mv-igpu", " mV", () => (state.slidersDirty.ocVolt = true));
    bindSliderSigned("oc-mv-sa", "val-oc-mv-sa", " mV", () => (state.slidersDirty.ocVolt = true));

    onClick("btn-apply-voltage", async () => {
      if (!state.ocExpertArmed) return;
      await apiAction("set_cpu_voltage", {
        p_core_mv: Number(document.getElementById("oc-mv-pcore").value),
        e_core_mv: Number(document.getElementById("oc-mv-ecore").value),
        ring_cache_mv: Number(document.getElementById("oc-mv-ring").value),
        igpu_mv: Number(document.getElementById("oc-mv-igpu").value),
        system_agent_mv: Number(document.getElementById("oc-mv-sa").value),
        confirm: true,
      });
      state.slidersDirty.ocVolt = false;
      await pollTelemetry();
    });

    // Expert Cluster Frequency & P-State Envelope
    bindSliderLive("oc-min-perf", "val-oc-min-perf", "%", () => (state.slidersDirty.ocCpu = true));
    bindSliderLive("oc-max-perf", "val-oc-max-perf", "%", () => (state.slidersDirty.ocCpu = true));

    onClick("btn-apply-cpu-envelope", async () => {
      await apiAction("set_cpu_oc", {
        p_min_mhz: Number(document.getElementById("oc-pmin-mhz").value),
        p_max_mhz: Number(document.getElementById("oc-pmax-mhz").value),
        e_min_mhz: Number(document.getElementById("oc-emin-mhz").value),
        e_max_mhz: Number(document.getElementById("oc-emax-mhz").value),
        min_perf_pct: Number(document.getElementById("oc-min-perf").value),
        max_perf_pct: Number(document.getElementById("oc-max-perf").value),
        expert: true,
      });
      state.slidersDirty.ocCpu = false;
      await pollTelemetry();
    });

    // Guarded Raw MSR Console
    document.querySelectorAll("[data-msrreg]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const inp = document.getElementById("msr-reg-hex");
        if (inp) inp.value = chip.getAttribute("data-msrreg");
      });
    });

    onClick("btn-msr-read", async () => {
      const cpu_id = Number(document.getElementById("msr-cpu-id")?.value || 0);
      const reg_hex = (document.getElementById("msr-reg-hex")?.value || "0x194").trim();
      appendMsrLog(`> RDMSR cpu=${cpu_id} reg=${reg_hex}`);
      const res = await apiAction("msr_raw_rw", { cpu_id, reg_hex, value_hex: null, confirm: false }, true);
      appendMsrLog(res.ok ? `< OK ${JSON.stringify(res.result)}` : `< ERR ${res.error}`);
    });

    onClick("btn-msr-write", async () => {
      if (!state.ocExpertArmed) return;
      const cpu_id = Number(document.getElementById("msr-cpu-id")?.value || 0);
      const reg_hex = (document.getElementById("msr-reg-hex")?.value || "0x194").trim();
      const value_hex = (document.getElementById("msr-val-hex")?.value || "").trim();
      if (!value_hex) {
        toast("Enter a hex value to write", "warn");
        return;
      }
      appendMsrLog(`> WRMSR cpu=${cpu_id} reg=${reg_hex} val=${value_hex}`);
      const res = await apiAction("msr_raw_rw", { cpu_id, reg_hex, value_hex, confirm: true }, true);
      appendMsrLog(res.ok ? `< OK ${JSON.stringify(res.result)}` : `< ERR ${res.error}`);
    });

    // Wake / Probe GPU from D3cold
    onClick("btn-wake-gpu", async () => {
      await apiAction("wake_gpu", {});
      await pollTelemetry();
    });

    // 275HX Turbo Ratio Multipliers (MSR 0x1AD)
    const bindRatio = (sid, lid) => {
      const s = document.getElementById(sid);
      const l = document.getElementById(lid);
      if (!s) return;
      s.addEventListener("input", () => {
        state.slidersDirty.ocRatios = true;
        const r = Number(s.value);
        if (l) l.textContent = `${r}x (${(r / 10).toFixed(1)}G)`;
      });
    };
    bindRatio("oc-ratio-pmax", "val-oc-ratio-pmax");
    bindRatio("oc-ratio-pall", "val-oc-ratio-pall");
    bindRatio("oc-ratio-emax", "val-oc-ratio-emax");
    bindRatio("oc-ratio-eall", "val-oc-ratio-eall");

    onClick("btn-apply-ratios", async () => {
      if (!state.ocExpertArmed) return;
      await apiAction("set_cpu_ratios", {
        p_core_max_ratio: Number(document.getElementById("oc-ratio-pmax").value),
        p_core_all_ratio: Number(document.getElementById("oc-ratio-pall").value),
        e_core_max_ratio: Number(document.getElementById("oc-ratio-emax").value),
        e_core_all_ratio: Number(document.getElementById("oc-ratio-eall").value),
        confirm: true,
      });
      state.slidersDirty.ocRatios = false;
      await pollTelemetry();
    });

    // AUTO-SCAN Controls
    document.querySelectorAll("#scan-target-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.scanTarget = b.getAttribute("data-scantarget");
        document.querySelectorAll("#scan-target-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        renderScanModeCards();
        syncScanStepInputs();
      });
    });

    document.querySelectorAll("#scan-core-scope-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.scanCoreScope = b.getAttribute("data-corescope") || "both";
        document.querySelectorAll("#scan-core-scope-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        syncScanStepInputs();
      });
    });

    onClick("scan-toggle-clocks-only", () => {
      state.scanClocksOnly = !state.scanClocksOnly;
      setSwitchById("scan-toggle-clocks-only", state.scanClocksOnly);
      renderScanModeCards();
    });

    onClick("scan-toggle-fan-boost", () => {
      state.scanAutoFanBoost = !(state.scanAutoFanBoost !== false);
      setSwitchById("scan-toggle-fan-boost", state.scanAutoFanBoost);
    });

    document.getElementById("scan-workload-select")?.addEventListener("change", (ev) => {
      state.scanWorkloadType = ev.target.value;
    });

    bindSliderLive("scan-step-sec", "val-scan-step-sec", " s");
    bindSliderLive("scan-max-temp", "val-scan-max-temp", " °C", () => {
      if (ocScanChart && state.lastScanState) {
        ocScanChart.setData({ ...state.lastScanState, maxTempC: Number(document.getElementById("scan-max-temp").value) });
      }
    });
    const backoffSlider = document.getElementById("scan-backoff");
    if (backoffSlider) {
      backoffSlider.addEventListener("input", () => {
        const unit = state.scanTarget === "gpu" ? " MHz" : Number(backoffSlider.value) === 1 ? " step" : " steps";
        setText("val-scan-backoff", `${backoffSlider.value}${unit}`);
      });
    }

    onClick("btn-scan-start", async () => {
      const step_seconds = Number(document.getElementById("scan-step-sec")?.value || 4);
      const max_temp_c = Number(document.getElementById("scan-max-temp")?.value || 85);
      const backoff = Number(document.getElementById("scan-backoff")?.value || 30);
      const stepInc = Number(document.getElementById("scan-step-inc")?.value || 15);
      const maxCeil = Number(document.getElementById("scan-max-ceiling")?.value || 300);
      const params = {
        target: state.scanTarget,
        mode: state.scanMode,
        core_scope: state.scanCoreScope || "both",
        clocks_only: state.scanClocksOnly !== false,
        auto_fan_boost: state.scanAutoFanBoost !== false,
        workload_type: state.scanWorkloadType,
        step_seconds,
        max_temp_c,
      };
      if (state.scanTarget === "gpu") {
        if (state.scanMode === "vram") {
          params.safety_margin_mem_mhz = backoff;
          params.mem_step_mhz = stepInc;
          params.mem_max_mhz = maxCeil;
        } else {
          params.safety_margin_core_mhz = backoff;
          params.core_step_mhz = stepInc;
          params.core_max_mhz = maxCeil;
        }
      } else {
        params.safety_margin_steps = backoff;
        params.cpu_step_mhz = stepInc;
        params.cpu_max_mhz = maxCeil;
      }
      const res = await apiAction("start_oc_scan", params);
      if (res && res.ok && res.result) renderAutoScanState(res.result);
      await pollOcScanStatus();
    });

    onClick("btn-scan-abort", async () => {
      const res = await apiAction("abort_oc_scan", {});
      if (res && res.ok && res.result) renderAutoScanState(res.result);
      await pollOcScanStatus();
    });

    onClick("btn-scan-apply", async () => {
      await apiAction("apply_oc_scan_result", {});
      state.slidersDirty.ocGpu = false;
      state.slidersDirty.ocCpu = false;
      await pollTelemetry();
      await pollOcScanStatus();
    });

    // Thermal Ceiling Limits (HW TCC + GPU Guard)
    const cpuLimSlider = document.getElementById("oc-limit-cpu-temp");
    if (cpuLimSlider) {
      cpuLimSlider.addEventListener("input", () => {
        state.slidersDirty.tempLimits = true;
        const c = Number(cpuLimSlider.value);
        setText("val-oc-limit-cpu-temp", formatTemp(c, 0));
        setText("oc-tcc-hw-badge", `HW TCC: ${formatTemp(c, 0)} (OFFSET ${105 - c})`);
      });
    }
    const gpuLimSlider = document.getElementById("oc-limit-gpu-temp");
    if (gpuLimSlider) {
      gpuLimSlider.addEventListener("input", () => {
        state.slidersDirty.tempLimits = true;
        setText("val-oc-limit-gpu-temp", formatTemp(Number(gpuLimSlider.value), 0));
      });
    }
    onClick("oc-toggle-gpu-guard", () => {
      const el = document.getElementById("oc-toggle-gpu-guard");
      if (!el) return;
      state.slidersDirty.tempLimits = true;
      el.setAttribute("aria-checked", el.getAttribute("aria-checked") !== "true" ? "true" : "false");
    });
    onClick("btn-apply-temp-limits", async () => {
      const cpu_max_temp_c = Number(document.getElementById("oc-limit-cpu-temp")?.value || 92);
      const gpu_max_temp_c = Number(document.getElementById("oc-limit-gpu-temp")?.value || 83);
      const gpu_temp_guard_enabled = document.getElementById("oc-toggle-gpu-guard")?.getAttribute("aria-checked") === "true";
      await apiAction("set_temp_limits", { cpu_max_temp_c, gpu_max_temp_c, gpu_temp_guard_enabled });
      state.slidersDirty.tempLimits = false;
      await pollTelemetry();
    });

    // Quick Open V/F Curve Editor from Basic OC
    onClick("btn-open-vf-editor", () => {
      switchOcTab("expert");
      requestAnimationFrame(() => {
        document.getElementById("oc-vf-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });

    // GPU V/F Curve Editor controls
    const vfShift = document.getElementById("vf-shift-slider");
    if (vfShift) {
      vfShift.addEventListener("input", () => {
        state.slidersDirty.vfCurve = true;
        if (gpuVfCurve) {
          gpuVfCurve.applyGlobalShift(Number(vfShift.value));
          syncVfHeaderReadout();
        }
      });
    }
    document.querySelectorAll("[data-vfpreset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.slidersDirty.vfCurve = true;
        if (gpuVfCurve) {
          gpuVfCurve.applyPreset(btn.getAttribute("data-vfpreset"));
          syncVfHeaderReadout();
        }
      });
    });
    onClick("btn-vf-flatten", () => {
      state.slidersDirty.vfCurve = true;
      if (gpuVfCurve) {
        gpuVfCurve.flattenAtSelected();
        syncVfHeaderReadout();
      }
    });
    onClick("btn-vf-apply", async () => {
      if (!gpuVfCurve) return;
      const payload = { ...gpuVfCurve.getPayload(), expert: state.ocExpertArmed };
      await apiAction("set_gpu_vf_curve", payload);
      state.slidersDirty.vfCurve = false;
      await pollTelemetry();
    });
    onClick("btn-vf-reset", async () => {
      await apiAction("reset_gpu_vf_curve", {});
      state.slidersDirty.vfCurve = false;
      if (gpuVfCurve) {
        gpuVfCurve.applyPreset("stock");
        syncVfHeaderReadout();
      }
      await pollTelemetry();
    });

    // DRIVERS Tab controls
    onClick("btn-drivers-refresh", () => loadDriverStatus());
    document.querySelectorAll("#drv-gpu-cards [data-drvjob]").forEach((card) => {
      card.addEventListener("click", () => {
        const job = card.getAttribute("data-drvjob");
        const needsConfirm = card.getAttribute("data-confirm") === "true";
        if (needsConfirm) {
          state.pendingDriverJob = job;
          const bar = document.getElementById("drv-confirm-bar");
          setText("drv-confirm-text", `Confirm "${job}"? This invokes Fedora dnf/akmods and may require a reboot.`);
          if (bar) bar.classList.remove("hidden");
        } else {
          launchDriverJob(job);
        }
      });
    });
    onClick("btn-drv-confirm-yes", () => {
      const job = state.pendingDriverJob;
      state.pendingDriverJob = null;
      document.getElementById("drv-confirm-bar")?.classList.add("hidden");
      if (job) launchDriverJob(job);
    });
    onClick("btn-drv-confirm-no", () => {
      state.pendingDriverJob = null;
      document.getElementById("drv-confirm-bar")?.classList.add("hidden");
    });
    document.querySelectorAll("[data-ecjob]").forEach((btn) => {
      btn.addEventListener("click", () => launchDriverJob(btn.getAttribute("data-ecjob")));
    });
    onClick("btn-drv-job-cancel", async () => {
      await apiAction("cancel_driver_job", {});
      await pollDriverJobStatus();
    });

    // SETTINGS Tab controls
    document.getElementById("set-language")?.addEventListener("change", (ev) => {
      persistSettings({ language: ev.target.value });
      toast("Language updated", "ok");
    });
    document.getElementById("set-startup-view")?.addEventListener("change", (ev) => {
      persistSettings({ startup_view: ev.target.value });
      toast("Startup view saved", "ok");
    });
    document.querySelectorAll("#set-poll-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => persistSettings({ poll_interval_ms: Number(b.getAttribute("data-pollms")) }));
    });
    document.querySelectorAll("#set-unit-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => persistSettings({ temp_unit: b.getAttribute("data-tunit") }));
    });
    document.querySelectorAll("#set-anim-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => persistSettings({ animation_mode: b.getAttribute("data-anim") }));
    });
    onClick("set-toggle-sleepguard", () => persistSettings({ gpu_sleep_guard: !(state.settings.gpu_sleep_guard !== false) }));
    onClick("set-toggle-autorestore", () => persistSettings({ auto_restore_profile: !(state.settings.auto_restore_profile !== false) }));
    onClick("set-toggle-toasts", () => persistSettings({ toast_notifications: !(state.settings.toast_notifications !== false) }));
    onClick("set-toggle-tray", () => persistSettings({ minimize_to_tray: !(state.settings.minimize_to_tray !== false) }));
    onClick("set-toggle-startmin", () => persistSettings({ start_minimized: !Boolean(state.settings.start_minimized) }));
    onClick("btn-enable-gnome-tray", async () => {
      await apiAction("enable_gnome_tray", {});
      await refreshTrayStatus();
    });
    onClick("btn-oc-save-profile", async () => {
      const nameEl = document.getElementById("oc-save-name");
      const descEl = document.getElementById("oc-save-desc");
      const chkEl = document.getElementById("oc-save-startup-chk");
      const name = String((nameEl && nameEl.value) || "").trim();
      if (!name) {
        toast("Please enter a name for your OC profile.", "warn");
        return;
      }
      const res = await apiAction("save_oc_profile", {
        name,
        description: String((descEl && descEl.value) || "").trim(),
        run_on_startup: Boolean(chkEl && chkEl.checked),
      });
      if (res && res.ok) {
        if (nameEl) nameEl.value = "";
        if (descEl) descEl.value = "";
        if (chkEl) chkEl.checked = false;
        await loadOcProfiles();
      }
    });
    onClick("btn-oc-profiles-refresh", () => loadOcProfiles());
    onClick("btn-dev-github", () => apiAction("open_url", { url: "https://github.com/ATO3FIX/helion" }));
    onClick("btn-dev-releases", () => apiAction("open_url", { url: "https://github.com/ATO3FIX/helion/releases" }));
    onClick("btn-dev-jump-bug", () => {
      document.getElementById("bug-report-panel")?.scrollIntoView({ behavior: "smooth", block: "center" });
      document.getElementById("bug-title")?.focus();
    });
    onClick("btn-bug-copy-diag", async () => {
      if (!state.bugDiagText) await refreshBugReportPreview();
      try {
        await navigator.clipboard.writeText(state.bugDiagText || "");
        toast("Anonymized diagnostics copied to clipboard.", "ok");
      } catch (_) {
        toast("Could not access clipboard automatically.", "warn");
      }
    });
    onClick("btn-bug-submit", async () => {
      const btn = document.getElementById("btn-bug-submit");
      const msgEl = document.getElementById("bug-status-msg");
      const title = String(document.getElementById("bug-title")?.value || "").trim();
      const category = String(document.getElementById("bug-category")?.value || "bug");
      const description = String(document.getElementById("bug-description")?.value || "").trim();
      const contact = String(document.getElementById("bug-contact")?.value || "").trim();
      const attach = Boolean(document.getElementById("bug-attach-diag")?.checked);
      if (btn) { btn.disabled = true; btn.textContent = "SENDING..."; }
      try {
        const res = await apiAction("submit_bug_report", {
          title,
          category,
          description,
          contact,
          attach_diagnostics: attach,
        }, true);
        const r = (res && res.result) || {};
        if (msgEl) {
          msgEl.classList.remove("hidden", "ok", "err");
          if (r.sent) {
            msgEl.classList.add("ok");
            msgEl.textContent = r.message || "Bug report sent privately to ATO3FIX.";
            if (document.getElementById("bug-title")) document.getElementById("bug-title").value = "";
            if (document.getElementById("bug-description")) document.getElementById("bug-description").value = "";
          } else if (r.mode === "github_fallback" && r.issue_url) {
            msgEl.textContent = r.message + " Opening pre-filled GitHub Issue...";
            apiAction("open_url", { url: r.issue_url });
          } else {
            msgEl.classList.add("err");
            msgEl.textContent = r.error || (res && res.error) || "Could not submit bug report.";
          }
        }
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "SEND BUG REPORT"; }
      }
    });
    onClick("set-toggle-autoupdate", () => persistSettings({ auto_check_updates: !(state.settings.auto_check_updates !== false) }));
    onClick("btn-app-update-check", () => checkForAppUpdates(true));
    onClick("btn-app-update-open", () => {
      const url = (state.updateInfo && state.updateInfo.release_url) || "https://github.com/ATO3FIX/helion/releases";
      apiAction("open_url", { url });
    });
    onClick("btn-app-update-releases", () => {
      apiAction("open_url", { url: "https://github.com/ATO3FIX/helion/releases" });
    });
    onClick("btn-app-update-dismiss", () => {
      state.updateBannerDismissed = true;
      const b = document.getElementById("app-update-banner");
      if (b) b.classList.add("hidden");
    });
    onClick("btn-settings-reset", () => {
      persistSettings({
        theme: "obsidian-solar",
        skin: "aerospace",
        language: "en",
        poll_interval_ms: 1000,
        temp_unit: "C",
        animation_mode: "smooth",
        startup_view: "cockpit",
        gpu_sleep_guard: true,
        toast_notifications: true,
        auto_restore_profile: true,
        minimize_to_tray: true,
        start_minimized: false,
        auto_check_updates: true,
      });
      toast("Preferences restored to defaults", "ok");
    });

    // 3-Card Structural Skin Gallery
    document.querySelectorAll("#skin-gallery-grid [data-setskin]").forEach((card) => {
      card.addEventListener("click", () => {
        const skin = card.getAttribute("data-setskin");
        persistSettings({ skin });
        toast(`UI Layout Skin → ${SKIN_LABELS[skin] || skin}`, "ok");
      });
    });

    // 4-Card Theme Gallery
    document.querySelectorAll("#theme-gallery-grid [data-settheme]").forEach((card) => {
      card.addEventListener("click", () => {
        const theme = card.getAttribute("data-settheme");
        persistSettings({ theme });
        toast(`Theme switched → ${THEME_LABELS[theme] || theme}`, "ok");
      });
    });

    // Top-Bar ? MANUAL button, Manual Sub-Tabs & Community Playbook Recipes
    onClick("btn-top-manual", () => switchView(state.activeView === "manual" ? "cockpit" : "manual"));
    document.querySelectorAll("#manual-subtabs .seg-btn").forEach((b) => {
      b.addEventListener("click", () => switchManualTab(b.getAttribute("data-mtab")));
    });
    document.querySelectorAll("#guide-tab-pills .seg-btn").forEach((b) => {
      b.addEventListener("click", () => renderGuideTab(b.getAttribute("data-gtab")));
    });
    document.querySelectorAll("[data-commpreset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const preset = btn.getAttribute("data-commpreset");
        await apiAction("apply_community_preset", { preset });
        await pollTelemetry();
      });
    });
    document.getElementById("manual-search-input")?.addEventListener("input", (ev) => {
      const q = String(ev.target.value || "").trim().toLowerCase();
      document.querySelectorAll("#view-manual .manual-card, #view-manual .recipe-card").forEach((card) => {
        const hay = (card.getAttribute("data-msearch") || "") + " " + card.textContent.toLowerCase();
        card.classList.toggle("hidden", Boolean(q) && !hay.includes(q));
      });
    });

    // System Hub controls
    onClick("btn-sys-refresh", () => loadSystemHub());
    onClick("btn-sys-gameboost", async () => {
      const cur = Boolean(state.systemHub && state.systemHub.game_boost && state.systemHub.game_boost.enabled);
      await apiAction("set_game_boost", { enabled: !cur });
      await Promise.all([loadSystemHub(), pollTelemetry()]);
    });
    const brSlider = document.getElementById("sys-brightness-slider");
    if (brSlider) {
      brSlider.addEventListener("input", () => {
        state.sysSliderDirty = true;
        setText("val-sys-brightness", `${brSlider.value}%`);
      });
      brSlider.addEventListener("change", async () => {
        await apiAction("set_display", { brightness_pct: Number(brSlider.value) });
        state.sysSliderDirty = false;
      });
    }
    const volSlider = document.getElementById("sys-vol-slider");
    if (volSlider) {
      volSlider.addEventListener("input", () => {
        state.sysSliderDirty = true;
        setText("val-sys-vol", `${volSlider.value}%`);
      });
      volSlider.addEventListener("change", async () => {
        await apiAction("set_audio", { volume_pct: Number(volSlider.value) });
        state.sysSliderDirty = false;
      });
    }
    onClick("btn-sys-mute", async () => {
      const cur = Boolean(state.systemHub && state.systemHub.audio && state.systemHub.audio.muted);
      await apiAction("set_audio", { muted: !cur });
      await loadSystemHub();
    });
    onClick("btn-sys-mic-mute", async () => {
      const cur = Boolean(state.systemHub && state.systemHub.audio && state.systemHub.audio.mic_muted);
      await apiAction("set_audio", { mic_muted: !cur });
      await loadSystemHub();
    });
    document.getElementById("sys-audio-sink")?.addEventListener("change", async (ev) => {
      if (ev.target.value) {
        await apiAction("set_audio", { sink_name: ev.target.value });
        await loadSystemHub();
      }
    });
    document.getElementById("sys-proc-search")?.addEventListener("input", (ev) => {
      state.sysProcFilter = ev.target.value || "";
      if (state.systemHub) renderSystemProcesses(state.systemHub.processes || []);
    });

    // Silicon -> Jump to Per-Core Clock Tuner
    onClick("btn-silicon-percore", () => {
      switchView("overclock");
      switchOcTab("expert");
      requestAnimationFrame(() => {
        document.getElementById("oc-percore-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });

    // 24-Core Per-Core Clock Tuner controls (unlocked up to 6.2GHz P / 5.4GHz E)
    bindSliderLive("pc-min-slider", "val-pc-min", " MHz", () => (state.perCoreDirty = true));
    bindSliderLive("pc-max-slider", "val-pc-max", " MHz", (val) => {
      state.perCoreDirty = true;
      const cores = (state.telemetry && state.telemetry.cpu && state.telemetry.cpu.cores) || [];
      const sel = cores.find((c) => c.id === state.selectedPerCoreId);
      const hwMax = sel ? Math.round(Number(sel.hw_max_mhz || (sel.kind === "P" ? 5400 : 4700))) : 5400;
      updatePerCoreOcBadge(Number(val), hwMax);
    });
    onClick("pc-toggle-online", async () => {
      const cid = state.selectedPerCoreId;
      if (cid === 0) return;
      const el = document.getElementById("pc-toggle-online");
      const next = el?.getAttribute("aria-checked") !== "true";
      await apiAction("set_core_online", { core_id: cid, online: next });
      await pollTelemetry();
    });
    onClick("btn-pc-apply", async () => {
      const core_id = state.selectedPerCoreId;
      let min_mhz = Number(document.getElementById("pc-min-slider")?.value || 800);
      let max_mhz = Number(document.getElementById("pc-max-slider")?.value || 5400);
      if (min_mhz > max_mhz) max_mhz = min_mhz;
      const res = await apiAction("set_core_clock", { core_id, min_mhz, max_mhz });
      const noteEl = document.getElementById("pc-msr-note");
      if (noteEl && res && res.result && res.result.msr_note) {
        noteEl.textContent = res.result.msr_note;
        noteEl.classList.remove("hidden");
      } else if (noteEl) {
        noteEl.classList.add("hidden");
      }
      state.perCoreDirty = false;
      await pollTelemetry();
    });
    onClick("btn-pc-sync-cluster", async () => {
      const cores = (state.telemetry && state.telemetry.cpu && state.telemetry.cpu.cores) || [];
      const sel = cores.find((c) => c.id === state.selectedPerCoreId);
      const isP = !sel || sel.kind === "P";
      const min_mhz = Number(document.getElementById("pc-min-slider")?.value || 800);
      const max_mhz = Number(document.getElementById("pc-max-slider")?.value || (isP ? 5400 : 4700));
      const group = cores.filter((c) => (isP ? c.kind === "P" : c.kind !== "P"));
      for (const c of group) {
        await apiAction("set_core_clock", { core_id: c.id, min_mhz, max_mhz }, true);
      }
      state.perCoreDirty = false;
      toast(`Synced ${group.length} ${isP ? "P" : "E"}-Cores to ${min_mhz}–${max_mhz} MHz`, "ok");
      await pollTelemetry();
    });
    onClick("btn-pc-reset-all", async () => {
      await apiAction("reset_core_clocks", {});
      state.perCoreDirty = false;
      document.getElementById("pc-msr-note")?.classList.add("hidden");
      await pollTelemetry();
    });

    // Queue MOK Key Enrollment
    onClick("btn-mok-queue", async () => {
      const code = (document.getElementById("mok-code-input")?.value || "helion123").trim();
      if (!/^[A-Za-z0-9]{6,20}$/.test(code)) {
        toast("MOK code must be 6–20 alphanumeric characters", "warn");
        return;
      }
      const res = await apiAction("start_driver_job", { job: "enroll_mok", mok_code: code, confirm: true });
      if (res && res.ok && res.result) renderDriverJobStatus(res.result);
      await pollDriverJobStatus();
    });

    // BIOS & LVFS Firmware Update Center actions
    onClick("btn-bios-check-updates", () => loadFirmwareStatus(true));
    onClick("btn-bios-open-acer", async () => {
      const btn = document.getElementById("btn-bios-open-acer");
      const url =
        (btn && btn.getAttribute("data-url")) ||
        (state.firmwareStatus && state.firmwareStatus.bios && state.firmwareStatus.bios.official_acer_url) ||
        "https://www.acer.com/us-en/support/product-support/PHN16-73/downloads";
      await apiAction("open_url", { url });
    });
    onClick("btn-bios-reboot-uefi", () => {
      document.getElementById("bios-uefi-confirm-bar")?.classList.remove("hidden");
    });
    onClick("btn-bios-uefi-confirm-no", () => {
      document.getElementById("bios-uefi-confirm-bar")?.classList.add("hidden");
    });
    onClick("btn-bios-uefi-confirm-yes", async () => {
      document.getElementById("bios-uefi-confirm-bar")?.classList.add("hidden");
      await apiAction("reboot_to_uefi", { confirm: true });
    });

    // OC -> EXPERT: "Why are MSR / Undervolt locked?" jump to Manual -> Secure Boot & UVP
    onClick("btn-explain-msr-lock", () => {
      switchView("manual");
      switchManualTab("security");
    });
    onClick("btn-sec-goto-uefi", () => {
      switchView("drivers");
      requestAnimationFrame(() => {
        document.getElementById("bios-firmware-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });

    // Quick jump from OC -> BASIC to OC -> PLAYBOOKS
    onClick("btn-oc-open-playbooks", () => switchOcTab("playbooks"));

    // Multi-Hardware Playbook selectors (Manual + OC Playbooks synced 2-way)
    for (const id of ["pb-cpu-select", "oc-pb-cpu-select"]) {
      document.getElementById(id)?.addEventListener("change", (ev) => {
        state.pbCpuKey = ev.target.value;
        renderHardwarePlaybooks();
      });
    }
    for (const id of ["pb-gpu-select", "oc-pb-gpu-select"]) {
      document.getElementById(id)?.addEventListener("change", (ev) => {
        state.pbGpuKey = ev.target.value;
        renderHardwarePlaybooks();
      });
    }

    // OC -> EXPERT: iGPU Clock OC & Uncore Cache/Ring OC
    bindSliderLive("oc-igpu-min", "val-oc-igpu-min", " MHz", () => (state.slidersDirty.igpuOc = true));
    bindSliderLive("oc-igpu-max", "val-oc-igpu-max", " MHz", () => (state.slidersDirty.igpuOc = true));
    bindSliderLive("oc-igpu-boost", "val-oc-igpu-boost", " MHz", () => (state.slidersDirty.igpuOc = true));
    onClick("btn-apply-igpu-oc", async () => {
      let min_mhz = Number(document.getElementById("oc-igpu-min")?.value || 300);
      let max_mhz = Number(document.getElementById("oc-igpu-max")?.value || 2000);
      let boost_mhz = Number(document.getElementById("oc-igpu-boost")?.value || max_mhz);
      if (min_mhz > max_mhz) max_mhz = min_mhz;
      await apiAction("set_igpu_oc", { min_mhz, max_mhz, boost_mhz });
      state.slidersDirty.igpuOc = false;
      await pollTelemetry();
    });

    const bindRingRatio = (id, lbl) => {
      const s = document.getElementById(id);
      if (!s) return;
      s.addEventListener("input", () => {
        state.slidersDirty.uncoreOc = true;
        const r = Number(s.value);
        setText(lbl, `${r}x (${(r / 10).toFixed(1)}G)`);
      });
    };
    bindRingRatio("oc-ring-min", "val-oc-ring-min");
    bindRingRatio("oc-ring-max", "val-oc-ring-max");
    bindSliderSigned("oc-uncore-ring-mv", "val-oc-uncore-ring-mv", " mV", () => (state.slidersDirty.uncoreOc = true));
    bindSliderSigned("oc-uncore-sa-mv", "val-oc-uncore-sa-mv", " mV", () => (state.slidersDirty.uncoreOc = true));
    bindSliderSigned("oc-uncore-igpu-mv", "val-oc-uncore-igpu-mv", " mV", () => (state.slidersDirty.uncoreOc = true));
    onClick("btn-apply-uncore-oc", async () => {
      if (!state.ocExpertArmed) {
        toast("Arm EXPERT INTERLOCK before applying MSR 0x620 / Uncore OC", "warn");
        return;
      }
      await apiAction("set_uncore_oc", {
        ring_min_ratio: Number(document.getElementById("oc-ring-min")?.value || 8),
        ring_max_ratio: Number(document.getElementById("oc-ring-max")?.value || 44),
        ring_mv: Number(document.getElementById("oc-uncore-ring-mv")?.value || 0),
        sa_mv: Number(document.getElementById("oc-uncore-sa-mv")?.value || 0),
        igpu_mv: Number(document.getElementById("oc-uncore-igpu-mv")?.value || 0),
        confirm: true,
      });
      state.slidersDirty.uncoreOc = false;
      await pollTelemetry();
    });

    // OC -> STRESS & BENCH controls
    document.querySelectorAll("#bench-cpu-mode-pills [data-bcpumode]").forEach((b) => {
      b.addEventListener("click", () => {
        state.benchCpuMode = b.getAttribute("data-bcpumode");
        document.querySelectorAll("#bench-cpu-mode-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        setText("btn-bench-cpu-start", state.benchCpuMode === "benchmark" ? "RUN CPU BENCHMARK" : "START CPU STRESS");
      });
    });
    document.querySelectorAll("#bench-cpu-dur-pills [data-bcpudur]").forEach((b) => {
      b.addEventListener("click", () => {
        state.benchCpuDur = Number(b.getAttribute("data-bcpudur"));
        document.querySelectorAll("#bench-cpu-dur-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
      });
    });
    document.querySelectorAll("#bench-gpu-mode-pills [data-bgpumode]").forEach((b) => {
      b.addEventListener("click", () => {
        state.benchGpuMode = b.getAttribute("data-bgpumode");
        document.querySelectorAll("#bench-gpu-mode-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
        setText("btn-bench-gpu-start", state.benchGpuMode === "benchmark" ? "RUN GPU BENCHMARK" : "START GPU STRESS");
      });
    });
    document.querySelectorAll("#bench-gpu-dur-pills [data-bgpuduration]").forEach((b) => {
      b.addEventListener("click", () => {
        state.benchGpuDur = Number(b.getAttribute("data-bgpuduration"));
        document.querySelectorAll("#bench-gpu-dur-pills .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
      });
    });
    bindSliderLive("bench-cpu-threads", "val-bench-cpu-threads", " T");
    bindSliderLive("bench-cpu-maxtemp", "val-bench-cpu-maxtemp", " °C");
    bindSliderLive("bench-gpu-maxtemp", "val-bench-gpu-maxtemp", " °C");

    onClick("btn-bench-cpu-start", async () => {
      const res = await apiAction("start_bench_stress", {
        target: "cpu",
        mode: state.benchCpuMode,
        duration_sec: state.benchCpuMode === "benchmark" ? 30 : state.benchCpuDur,
        threads: Number(document.getElementById("bench-cpu-threads")?.value || 24),
        max_temp_c: Number(document.getElementById("bench-cpu-maxtemp")?.value || 92),
      });
      if (res && res.ok && res.result) renderBenchStress(res.result);
    });
    onClick("btn-bench-gpu-start", async () => {
      const res = await apiAction("start_bench_stress", {
        target: "gpu",
        mode: state.benchGpuMode,
        duration_sec: state.benchGpuMode === "benchmark" ? 30 : state.benchGpuDur,
        max_temp_c: Number(document.getElementById("bench-gpu-maxtemp")?.value || 85),
      });
      if (res && res.ok && res.result) renderBenchStress(res.result);
    });
    const stopBench = async () => {
      const res = await apiAction("stop_bench_stress", {});
      if (res && res.ok && res.result) renderBenchStress(res.result);
    };
    onClick("btn-bench-cpu-stop", stopBench);
    onClick("btn-bench-gpu-stop", stopBench);

    initHelpTooltips();
  }

  function initHelpTooltips() {
    const tip = document.getElementById("helion-tooltip");
    if (!tip) return;
    const show = (btn) => {
      const txt = btn.getAttribute("data-tip");
      if (!txt) return;
      tip.textContent = txt;
      tip.classList.add("visible");
      const r = btn.getBoundingClientRect();
      const tw = tip.offsetWidth || 280;
      const th = tip.offsetHeight || 54;
      let left = r.left + r.width / 2 - tw / 2;
      left = Math.max(12, Math.min(window.innerWidth - tw - 12, left));
      let top = r.top - th - 10;
      if (top < 12) top = r.bottom + 10;
      tip.style.left = `${Math.round(left)}px`;
      tip.style.top = `${Math.round(top)}px`;
    };
    const hide = () => tip.classList.remove("visible");

    document.addEventListener("mouseover", (ev) => {
      const btn = ev.target && ev.target.closest && ev.target.closest(".help-tip");
      if (btn) show(btn);
    });
    document.addEventListener("mouseout", (ev) => {
      const btn = ev.target && ev.target.closest && ev.target.closest(".help-tip");
      if (btn) hide();
    });
    document.addEventListener("focusin", (ev) => {
      const btn = ev.target && ev.target.closest && ev.target.closest(".help-tip");
      if (btn) show(btn);
    });
    document.addEventListener("focusout", (ev) => {
      const btn = ev.target && ev.target.closest && ev.target.closest(".help-tip");
      if (btn) hide();
    });
  }

  function appendMsrLog(line) {
    const el = document.getElementById("msr-terminal-log");
    if (!el) return;
    el.textContent += "\n" + line;
    el.scrollTop = el.scrollHeight;
  }

  function bindSliderSigned(sliderId, labelId, suffix, onExtra) {
    const s = document.getElementById(sliderId);
    const l = document.getElementById(labelId);
    if (!s) return;
    s.addEventListener("input", () => {
      if (l) l.textContent = `${formatSigned(s.value)}${suffix}`;
      if (typeof onExtra === "function") onExtra(s.value);
    });
  }

  function updateCurvePointsBar(target, points) {
    const str = points.map((p) => `${p[0]}°C→${p[1]}%`).join("  ·  ");
    setText("curve-points-readout", `${target.toUpperCase()} CURVE: ${str}`);
  }

  function appendTerminal(line) {
    const el = document.getElementById("wmi-terminal-log");
    if (!el) return;
    el.textContent += "\n" + line;
    el.scrollTop = el.scrollHeight;
  }

  function bindSliderLive(sliderId, labelId, suffix, onExtra) {
    const s = document.getElementById(sliderId);
    const l = document.getElementById(labelId);
    if (!s) return;
    s.addEventListener("input", () => {
      if (l) l.textContent = `${s.value}${suffix}`;
      if (typeof onExtra === "function") onExtra(s.value);
    });
  }

  function onClick(id, fn) {
    const el = document.getElementById(id);
    if (el) el.addEventListener("click", fn);
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function escapeAttr(str) {
    return escapeHtml(str).replace(/'/g, "&#39;");
  }

  // ==========================================================================
  // POLLING & 60FPS ANIMATION LOOP
  // ==========================================================================
  async function pollTelemetry() {
    try {
      const t = await apiGet("/api/telemetry");
      applyTelemetry(t);
    } catch (_) {
      // keep last frame alive
    }
  }

  let lastRenderTs = 0;
  function animFrame(now) {
    const animMode = state.settings.animation_mode || "smooth";
    const minIntervalMs = animMode === "reduced" ? 120 : (animMode === "eco" || animMode === "30fps") ? 32 : 0;

    if (now - lastRenderTs >= minIntervalMs) {
      lastRenderTs = now;
      const tSec = now / 1000;

      // Turbines spin 100% off-main-thread via GPU-composited WAAPI; Oscilloscope is event-driven!
      if (state.activeView === "thermal") {
        if (fanCurve) fanCurve.render(tSec);
      } else if (state.activeView === "chroma") {
        if (chromaKb) chromaKb.render(tSec);
      }
    }

    requestAnimationFrame(animFrame);
  }

  // ==========================================================================
  // BOOTSTRAP
  // ==========================================================================
  async function init() {
    buildKineticDial();

    cpuTurbine = new window.TurbineGauge(
      document.getElementById("turbine-cpu-canvas"),
      document.getElementById("turbine-cpu-rotor"),
      { accent: "#FF6B1A", secondary: "#00E5FF" }
    );
    gpuTurbine = new window.TurbineGauge(
      document.getElementById("turbine-gpu-canvas"),
      document.getElementById("turbine-gpu-rotor"),
      { accent: "#FFB800", secondary: "#00E5FF" }
    );
    scope = new window.ThermalOscilloscope(document.getElementById("oscilloscope-canvas"));
    siliconMap = new window.SiliconDieMap(
      document.getElementById("silicon-die-root"),
      async (coreId, online) => {
        await apiAction("set_core_online", { core_id: coreId, online });
        await pollTelemetry();
      }
    );
    fanCurve = new window.FanCurveEditor(
      document.getElementById("fancurve-canvas"),
      (target, pts) => updateCurvePointsBar(target, pts)
    );
    chromaKb = new window.ChromaKeyboard(
      document.getElementById("chroma-keyboard-canvas"),
      (zoneIdx) => selectRgbZone(zoneIdx)
    );
    ocScanChart = new window.OcScanChart(document.getElementById("oc-scan-canvas"));
    gpuVfCurve = new window.GpuVfCurveEditor(
      document.getElementById("vf-curve-canvas"),
      () => syncVfHeaderReadout()
    );
    populateLanguageSelect();
    renderScanModeCards();

    wireControls();

    // Load cached localStorage settings first, then hydrate from server bootstrap/state
    try {
      const saved = JSON.parse(localStorage.getItem("helion_settings_v1") || "null");
      if (saved && typeof saved === "object") state.settings = { ...state.settings, ...saved };
    } catch (_) {}

    // Hydrate synchronously from server-injected bootstrap payload (zero-flash first paint!)
    const boot = window.__HELION_BOOTSTRAP__;
    if (boot && typeof boot === "object") {
      if (boot.state && boot.state.settings) {
        state.settings = { ...state.settings, ...boot.state.settings };
      }
      if (boot.hardware_lab) {
        state.hardwareLab = boot.hardware_lab;
        renderLabTable();
      }
      if (boot.state && boot.state.profiles) {
        state.appState = boot.state;
        renderProfileVault(boot.state.profiles);
      }
      if (boot.driver_status && boot.driver_status.gpu_driver) {
        renderDriverStatus(boot.driver_status);
      }
      if (boot.system_hub && boot.system_hub.processes) {
        renderSystemHub(boot.system_hub);
      }
      if (boot.firmware && boot.firmware.bios) {
        renderFirmwareCenter(boot.firmware);
      }
      if (boot.telemetry) {
        state.telemetry = boot.telemetry;
      }
    }

    // Support ?view=...&octab=...&manualtab=...&focus=...&theme=...&skin=... deep-links
    const params = new URLSearchParams(window.location.search);
    const urlTheme = params.get("theme");
    const urlSkin = params.get("skin");
    if (urlTheme && THEME_LABELS[urlTheme]) state.settings.theme = urlTheme;
    if (urlSkin && SKIN_LABELS[urlSkin]) state.settings.skin = urlSkin;
    applySkin(state.settings.skin || "aerospace");
    applyTheme(state.settings.theme || "obsidian-solar");
    if (window.HelionI18n) window.HelionI18n.applyI18n(state.settings.language || "en");
    if (scope) scope.setTempUnit(state.settings.temp_unit || "C");
    if (cpuTurbine) cpuTurbine.setAnimationMode(state.settings.animation_mode || "smooth");
    if (gpuTurbine) gpuTurbine.setAnimationMode(state.settings.animation_mode || "smooth");
    document.body.setAttribute("data-anim", state.settings.animation_mode || "smooth");
    syncSettingsUi();
    renderGuideTab("deck");
    renderHardwarePlaybooks();
    updateKineticDial(state.activeProfile || "balanced", true);

    const startView = params.get("view") || state.settings.startup_view || "cockpit";
    const startOcTab = params.get("octab") || params.get("tab") || "basic";
    const startManualTab = params.get("manualtab") || "guide";
    const focusAnchor = params.get("focus");
    switchOcTab(startOcTab);
    switchManualTab(startManualTab);
    switchView(startView, false);
    if (focusAnchor === "vf" && startView === "overclock") {
      const vfEl = document.getElementById("oc-vf-card");
      if (vfEl) vfEl.scrollIntoView({ behavior: "instant", block: "end" });
      if (gpuVfCurve) gpuVfCurve.resize();
    } else if (focusAnchor === "percore" && startView === "overclock") {
      const pcEl = document.getElementById("oc-percore-card");
      if (pcEl) pcEl.scrollIntoView({ behavior: "instant", block: "end" });
    } else if (focusAnchor === "uncore" && startView === "overclock") {
      const ucEl = document.getElementById("oc-uncore-igpu-card");
      if (ucEl) ucEl.scrollIntoView({ behavior: "instant", block: "center" });
    }

    let resizeRafId = 0;
    function scheduleAllCanvasesResize() {
      if (resizeRafId) return;
      resizeRafId = requestAnimationFrame(() => {
        resizeRafId = 0;
        if (cpuTurbine) { cpuTurbine._resize(); cpuTurbine.render(); }
        if (gpuTurbine) { gpuTurbine._resize(); gpuTurbine.render(); }
        if (scope) { scope.resize(); }
        if (fanCurve) { fanCurve.resize(); fanCurve.render(performance.now() / 1000); }
        if (chromaKb) { chromaKb.resize(); chromaKb.render(performance.now() / 1000); }
        if (ocScanChart) { ocScanChart.resize(); }
        if (gpuVfCurve) { gpuVfCurve.resize(); }
      });
    }

    window.addEventListener("resize", scheduleAllCanvasesResize);

    const vpEl = document.querySelector(".deck-viewport");
    if (vpEl && typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(() => scheduleAllCanvasesResize());
      ro.observe(vpEl);
    }

    let morphClearTimer = 0;
    let morphRedrawTimer = 0;
    window.__helionWindowMorph = function (dir) {
      if (state.settings.animation_mode === "reduced") {
        scheduleAllCanvasesResize();
        return;
      }
      const cls = dir === "maximize" ? "window-morph-expand" : "window-morph-restore";
      document.body.classList.remove("window-morph-expand", "window-morph-restore");
      void document.body.offsetWidth;
      document.body.classList.add(cls);
      scheduleAllCanvasesResize();
      if (morphRedrawTimer) clearTimeout(morphRedrawTimer);
      if (morphClearTimer) clearTimeout(morphClearTimer);
      morphRedrawTimer = setTimeout(() => scheduleAllCanvasesResize(), 400);
      morphClearTimer = setTimeout(() => {
        document.body.classList.remove("window-morph-expand", "window-morph-restore");
      }, 440);
    };

    restartTelemetryPollLoop();
    requestAnimationFrame(animFrame);
    if (!boot) {
      await Promise.all([pollTelemetry(), loadAppState(), loadHardwareLab()]);
    }

    // Silent GitHub Releases update check shortly after first paint
    setTimeout(() => {
      refreshTrayStatus();
      refreshBugReportPreview();
      if (state.settings.auto_check_updates !== false) {
        checkForAppUpdates(false);
      }
    }, 1500);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
