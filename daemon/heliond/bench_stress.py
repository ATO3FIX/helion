"""Real CPU & GPU Stress Testing and Reproducible Benchmark Engine (zero external pip deps)."""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .nvml_oc import NvmlOverclockController
from .oc_scanner import CpuStressRunner, CudaStressRunner, _count_dmesg_pattern
from .sysfs_utils import HardwareAccessError


class BenchStressEngine:
    """Thread-safe background CPU & GPU stress test and reproducible benchmark runner."""

    def __init__(
        self,
        nvml: NvmlOverclockController,
        read_cpu_metrics_cb: Callable[[], Dict[str, Any]],
    ) -> None:
        self._nvml = nvml
        self._read_cpu_metrics = read_cpu_metrics_cb
        self._cpu_runner = CpuStressRunner()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._state: Dict[str, Any] = {
            "running": False,
            "target": None,
            "mode": None,
            "phase": "idle",
            "elapsed_sec": 0.0,
            "duration_sec": 0,
            "progress_pct": 0.0,
            "live": {
                "score_rate": 0.0,
                "unit": "",
                "clock_mhz": 0,
                "temp_c": 0.0,
                "power_w": 0.0,
                "checksum_ok": True,
                "errors": 0,
            },
            "result": None,
            "logs": [],
            "error": None,
        }

    def _log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        with self._lock:
            self._state["logs"].append(f"[{ts}] {msg}")
            if len(self._state["logs"]) > 150:
                self._state["logs"] = self._state["logs"][-150:]

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._state["running"],
                "target": self._state["target"],
                "mode": self._state["mode"],
                "phase": self._state["phase"],
                "elapsed_sec": round(float(self._state["elapsed_sec"]), 1),
                "duration_sec": int(self._state["duration_sec"]),
                "progress_pct": round(float(self._state["progress_pct"]), 1),
                "live": dict(self._state["live"]),
                "result": dict(self._state["result"]) if isinstance(self._state["result"], dict) else self._state["result"],
                "logs": list(self._state["logs"]),
                "error": self._state["error"],
            }

    def start(self, params: Dict[str, Any]) -> Dict[str, Any]:
        target = str(params.get("target", "cpu")).strip().lower()
        mode = str(params.get("mode", "benchmark")).strip().lower()
        if target not in ("cpu", "gpu"):
            raise HardwareAccessError(f"Invalid target '{target}': expected 'cpu' or 'gpu'", code="invalid_param")
        if mode not in ("benchmark", "stress"):
            raise HardwareAccessError(f"Invalid mode '{mode}': expected 'benchmark' or 'stress'", code="invalid_param")

        raw_dur = params.get("duration_sec")
        if mode == "benchmark":
            # Default 25s CPU (10s 1T + 15s All-Core) or 20s GPU (10s FMA + 10s VRAM); allows shorter explicit duration
            default_dur = 25 if target == "cpu" else 20
            duration_sec = max(2, min(120, int(raw_dur))) if raw_dur is not None else default_dur
        else:
            # 0 = continuous until manually stopped
            duration_sec = max(0, min(3600, int(raw_dur))) if raw_dur is not None else 60

        max_cores = os.cpu_count() or 24
        threads = max(1, min(max_cores, int(params.get("threads", max_cores))))
        max_temp_c = max(65.0, min(98.0, float(params.get("max_temp_c", 92.0 if target == "cpu" else 86.0))))

        with self._lock:
            if self._state["running"]:
                raise HardwareAccessError("A benchmark or stress test is already running. Stop it first.", code="bench_busy")
            self._stop_event.clear()
            self._state = {
                "running": True,
                "target": target,
                "mode": mode,
                "phase": "initializing",
                "elapsed_sec": 0.0,
                "duration_sec": duration_sec,
                "progress_pct": 0.0,
                "live": {
                    "score_rate": 0.0,
                    "unit": "GFLOP/s" if target == "cpu" else "TFLOP/s",
                    "clock_mhz": 0,
                    "temp_c": 0.0,
                    "power_w": 0.0,
                    "checksum_ok": True,
                    "errors": 0,
                },
                "result": None,
                "logs": [],
                "error": None,
            }
            worker = self._run_cpu if target == "cpu" else self._run_gpu
            self._thread = threading.Thread(
                target=worker,
                args=(mode, duration_sec, threads, max_temp_c),
                name=f"helion-bench-{target}-{mode}",
                daemon=True,
            )
            self._thread.start()

        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        self._stop_event.set()
        t = None
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=6.0)
        with self._lock:
            self._state["running"] = False
            if self._state["phase"] not in ("completed", "failed"):
                self._state["phase"] = "stopped"
        self._log("Benchmark/stress test stopped.")
        return self.get_status()

    # ------------------------------------------------------------------
    # CPU Benchmark & Stress
    # ------------------------------------------------------------------
    def _run_cpu(self, mode: str, duration_sec: int, threads: int, max_temp_c: float) -> None:
        t_start = time.monotonic()
        try:
            if mode == "benchmark":
                # Split duration: 40% Single-Core, 60% All-Core (default 10s + 15s)
                sc_dur = max(1.0, round(duration_sec * 0.4, 1))
                mc_dur = max(1.0, round(duration_sec - sc_dur, 1))
                self._log(f"Starting CPU Benchmark: {sc_dur:.0f}s Single-Core + {mc_dur:.0f}s All-Core ({threads}T), guard {max_temp_c:.0f}°C.")

                # Phase 1: Single-Core
                sc_peak_temp = 0.0
                sc_clocks: List[float] = []
                sc_powers: List[float] = []

                def _sample_sc() -> Tuple[bool, Optional[str]]:
                    nonlocal sc_peak_temp
                    m = self._read_cpu_metrics()
                    t = float(m.get("package_temp_c") or 0.0)
                    clk = float(m.get("avg_freq_mhz") or 0.0)
                    pwr = float(m.get("package_w") or 0.0)
                    sc_peak_temp = max(sc_peak_temp, t)
                    if clk > 0:
                        sc_clocks.append(clk)
                    if pwr > 0:
                        sc_powers.append(pwr)
                    el = time.monotonic() - t_start
                    with self._lock:
                        self._state["phase"] = "single_core"
                        self._state["elapsed_sec"] = el
                        self._state["progress_pct"] = min(40.0, (el / max(0.5, duration_sec)) * 100.0)
                        self._state["live"].update({"clock_mhz": int(clk), "temp_c": round(t, 1), "power_w": round(pwr, 1)})
                    if t >= max_temp_c:
                        return False, f"Thermal limit hit ({t:.1f}°C >= {max_temp_c:.1f}°C)"
                    return True, None

                res_sc = self._cpu_runner.run_workload(threads=1, duration_s=sc_dur, stop_event=self._stop_event, sample_cb=_sample_sc)
                if not res_sc["ok"]:
                    raise HardwareAccessError(res_sc.get("reason") or "Single-core benchmark stopped", code="bench_stopped")
                sc_gflops = float(res_sc["score"])
                single_score = int(round(sc_gflops * 120.0))
                self._log(f"Single-Core complete: {sc_gflops:.1f} {res_sc.get('unit', 'GFLOP/s')} (Score {single_score}).")

                # Phase 2: All-Core Multi-Thread
                mc_peak_temp = sc_peak_temp
                mc_clocks: List[float] = []
                mc_powers: List[float] = []

                def _sample_mc() -> Tuple[bool, Optional[str]]:
                    nonlocal mc_peak_temp
                    m = self._read_cpu_metrics()
                    t = float(m.get("package_temp_c") or 0.0)
                    clk = float(m.get("avg_freq_mhz") or 0.0)
                    pwr = float(m.get("package_w") or 0.0)
                    mc_peak_temp = max(mc_peak_temp, t)
                    if clk > 0:
                        mc_clocks.append(clk)
                    if pwr > 0:
                        mc_powers.append(pwr)
                    el = time.monotonic() - t_start
                    with self._lock:
                        self._state["phase"] = "multi_core"
                        self._state["elapsed_sec"] = el
                        self._state["progress_pct"] = min(98.0, (el / max(0.5, duration_sec)) * 100.0)
                        self._state["live"].update({"clock_mhz": int(clk), "temp_c": round(t, 1), "power_w": round(pwr, 1)})
                    if t >= max_temp_c:
                        return False, f"Thermal limit hit ({t:.1f}°C >= {max_temp_c:.1f}°C)"
                    return True, None

                res_mc = self._cpu_runner.run_workload(threads=threads, duration_s=mc_dur, stop_event=self._stop_event, sample_cb=_sample_mc)
                if not res_mc["ok"]:
                    raise HardwareAccessError(res_mc.get("reason") or "Multi-core benchmark stopped", code="bench_stopped")
                mc_gflops = float(res_mc["score"])
                multi_score = int(round(mc_gflops * 120.0))
                avg_clk = int(round(sum(mc_clocks) / len(mc_clocks))) if mc_clocks else 0
                avg_pwr = round(sum(mc_powers) / len(mc_powers), 1) if mc_powers else 0.0
                throttled = mc_peak_temp >= (max_temp_c - 2.0)

                final_res = {
                    "target": "cpu",
                    "mode": "benchmark",
                    "single_score": single_score,
                    "multi_score": multi_score,
                    "peak_gflops": round(mc_gflops, 1),
                    "single_gflops": round(sc_gflops, 1),
                    "avg_clock_mhz": avg_clk,
                    "peak_temp_c": round(mc_peak_temp, 1),
                    "avg_power_w": avg_pwr,
                    "throttled": throttled,
                    "checksum_ok": True,
                }
                with self._lock:
                    self._state["phase"] = "completed"
                    self._state["elapsed_sec"] = time.monotonic() - t_start
                    self._state["progress_pct"] = 100.0
                    self._state["live"].update(
                        {"score_rate": round(mc_gflops, 1), "unit": res_mc.get("unit", "GFLOP/s"), "checksum_ok": True}
                    )
                    self._state["result"] = final_res
                self._log(f"CPU Benchmark PASSED: Single={single_score}, Multi={multi_score} ({mc_gflops:.1f} GFLOP/s, peak {mc_peak_temp:.1f}°C).")
            else:
                # Continuous CPU Stress
                self._log(f"Starting CPU Stress ({threads}T, duration={'∞' if duration_sec == 0 else str(duration_sec) + 's'}, guard {max_temp_c:.0f}°C).")
                peak_temp = 0.0
                errors = 0
                last_rate = 0.0
                clocks: List[float] = []
                powers: List[float] = []

                while not self._stop_event.is_set():
                    el = time.monotonic() - t_start
                    if duration_sec > 0 and el >= duration_sec:
                        break
                    chunk = 2.0 if duration_sec == 0 else min(2.0, max(0.5, duration_sec - el))
                    mce_before = _count_dmesg_pattern("mce:")

                    def _sample_st() -> Tuple[bool, Optional[str]]:
                        nonlocal peak_temp
                        m = self._read_cpu_metrics()
                        t = float(m.get("package_temp_c") or 0.0)
                        clk = float(m.get("avg_freq_mhz") or 0.0)
                        pwr = float(m.get("package_w") or 0.0)
                        peak_temp = max(peak_temp, t)
                        if clk > 0:
                            clocks.append(clk)
                        if pwr > 0:
                            powers.append(pwr)
                        cur_el = time.monotonic() - t_start
                        with self._lock:
                            self._state["phase"] = "stressing"
                            self._state["elapsed_sec"] = cur_el
                            self._state["progress_pct"] = min(99.0, (cur_el / duration_sec) * 100.0) if duration_sec > 0 else 50.0
                            self._state["live"].update({"clock_mhz": int(clk), "temp_c": round(t, 1), "power_w": round(pwr, 1)})
                        if t >= max_temp_c:
                            return False, f"Thermal limit hit ({t:.1f}°C >= {max_temp_c:.1f}°C)"
                        return True, None

                    res = self._cpu_runner.run_workload(threads=threads, duration_s=chunk, stop_event=self._stop_event, sample_cb=_sample_st)
                    mce_after = _count_dmesg_pattern("mce:")
                    if mce_before is not None and mce_after is not None and mce_after > mce_before:
                        res["ok"] = False
                        res["reason"] = "Machine Check Exception (MCE) detected"
                    if not res["ok"]:
                        if res.get("aborted"):
                            break
                        errors += 1
                        with self._lock:
                            self._state["live"]["checksum_ok"] = False
                            self._state["live"]["errors"] = errors
                        raise HardwareAccessError(res.get("reason") or "CPU stress error", code="stress_error")
                    last_rate = float(res["score"])
                    with self._lock:
                        self._state["live"]["score_rate"] = round(last_rate, 1)
                        self._state["live"]["unit"] = res.get("unit", "GFLOP/s")

                el_final = time.monotonic() - t_start
                with self._lock:
                    self._state["phase"] = "stopped" if self._stop_event.is_set() else "completed"
                    self._state["elapsed_sec"] = el_final
                    self._state["progress_pct"] = 100.0 if not self._stop_event.is_set() else self._state["progress_pct"]
                    self._state["result"] = {
                        "target": "cpu",
                        "mode": "stress",
                        "elapsed_sec": round(el_final, 1),
                        "peak_gflops": round(last_rate, 1),
                        "avg_clock_mhz": int(round(sum(clocks) / len(clocks))) if clocks else 0,
                        "peak_temp_c": round(peak_temp, 1),
                        "avg_power_w": round(sum(powers) / len(powers), 1) if powers else 0.0,
                        "checksum_ok": errors == 0,
                        "errors": errors,
                    }
                self._log(f"CPU Stress finished ({el_final:.1f}s, peak {peak_temp:.1f}°C, errors={errors}).")
        except HardwareAccessError as exc:
            with self._lock:
                self._state["error"] = exc.message
                self._state["phase"] = "failed"
            self._log(f"STOPPED: {exc.message}")
        except Exception as exc:
            with self._lock:
                self._state["error"] = str(exc)
                self._state["phase"] = "failed"
            self._log(f"ERROR: {exc}")
        finally:
            with self._lock:
                self._state["running"] = False

    # ------------------------------------------------------------------
    # GPU Benchmark & Stress (Isolated --cuda-worker -> RTD3 D3cold safe!)
    # ------------------------------------------------------------------
    def _run_gpu(self, mode: str, duration_sec: int, _threads: int, max_temp_c: float) -> None:
        t_start = time.monotonic()
        cuda_runner = CudaStressRunner()
        self._nvml.set_scan_active(True)
        try:
            gpu_init = self._nvml.get_telemetry(force_wake=True)
            if not gpu_init.get("available"):
                raise HardwareAccessError(gpu_init.get("reason") or "NVIDIA GPU driver not active", code="nvml_unavailable")
            dev_name = cuda_runner.initialize()
            cuda_runner.capture_golden()
            self._log(f"CUDA PTX 8.0 engine ready on {dev_name} (guard {max_temp_c:.0f}°C).")

            peak_clock = 0
            peak_temp = 0.0
            peak_power = 0.0

            def _make_sampler(phase_name: str, total_dur: float):
                def _sample() -> Tuple[bool, Optional[str]]:
                    nonlocal peak_clock, peak_temp, peak_power
                    tel = self._nvml.get_telemetry(force_wake=True)
                    t = float(tel.get("temp_c") or 0.0)
                    clk = int(tel.get("gpu_clock_mhz") or 0)
                    pwr = float(tel.get("power_w") or 0.0)
                    peak_temp = max(peak_temp, t)
                    peak_clock = max(peak_clock, clk)
                    peak_power = max(peak_power, pwr)
                    el = time.monotonic() - t_start
                    with self._lock:
                        self._state["phase"] = phase_name
                        self._state["elapsed_sec"] = el
                        self._state["progress_pct"] = min(98.0, (el / max(0.5, total_dur)) * 100.0) if total_dur > 0 else 50.0
                        self._state["live"].update({"clock_mhz": clk, "temp_c": round(t, 1), "power_w": round(pwr, 1)})
                    if t >= max_temp_c:
                        return False, f"GPU thermal limit hit ({t:.1f}°C >= {max_temp_c:.1f}°C)"
                    return True, None
                return _sample

            if mode == "benchmark":
                fma_dur = max(1.0, round(duration_sec * 0.5, 1))
                vram_dur = max(1.0, round(duration_sec - fma_dur, 1))
                self._log(f"Running GPU Benchmark: {fma_dur:.0f}s FP32 Compute + {vram_dur:.0f}s GDDR7 Bandwidth.")

                r_fma = cuda_runner.run_workload(
                    mode="core", duration_s=fma_dur, stop_event=self._stop_event, sample_cb=_make_sampler("gpu_compute", duration_sec)
                )
                if not r_fma["ok"]:
                    raise HardwareAccessError(r_fma.get("reason") or "GPU compute benchmark failed", code="bench_stopped")
                compute_tflops = float(r_fma["score"])
                self._log(f"FP32 Compute complete: {compute_tflops:.2f} TFLOP/s (checksum PASS).")

                r_vram = cuda_runner.run_workload(
                    mode="vram", duration_s=vram_dur, stop_event=self._stop_event, sample_cb=_make_sampler("gpu_vram", duration_sec)
                )
                if not r_vram["ok"]:
                    raise HardwareAccessError(r_vram.get("reason") or "GPU VRAM benchmark failed", code="bench_stopped")
                vram_gb_s = float(r_vram["score"])
                gpu_score = int(round(compute_tflops * 500.0 + vram_gb_s * 10.0))

                final_res = {
                    "target": "gpu",
                    "mode": "benchmark",
                    "gpu_score": gpu_score,
                    "compute_tflops": round(compute_tflops, 2),
                    "vram_gb_s": round(vram_gb_s, 1),
                    "peak_clock_mhz": peak_clock,
                    "peak_temp_c": round(peak_temp, 1),
                    "peak_power_w": round(peak_power, 1),
                    "checksum_ok": True,
                }
                with self._lock:
                    self._state["phase"] = "completed"
                    self._state["elapsed_sec"] = time.monotonic() - t_start
                    self._state["progress_pct"] = 100.0
                    self._state["live"].update({"score_rate": round(compute_tflops, 2), "unit": "TFLOP/s", "checksum_ok": True})
                    self._state["result"] = final_res
                self._log(f"GPU Benchmark PASSED: Score={gpu_score} ({compute_tflops:.2f} TFLOP/s, {vram_gb_s:.1f} GB/s, peak {peak_temp:.1f}°C).")
            else:
                self._log(f"Starting GPU Stress (duration={'∞' if duration_sec == 0 else str(duration_sec) + 's'}, guard {max_temp_c:.0f}°C).")
                errors = 0
                last_tflops = 0.0
                while not self._stop_event.is_set():
                    el = time.monotonic() - t_start
                    if duration_sec > 0 and el >= duration_sec:
                        break
                    chunk = 2.0 if duration_sec == 0 else min(2.0, max(0.5, duration_sec - el))
                    xid_b = _count_dmesg_pattern("NVRM: Xid")
                    r = cuda_runner.run_workload(
                        mode="both", duration_s=chunk, stop_event=self._stop_event, sample_cb=_make_sampler("gpu_stressing", duration_sec)
                    )
                    xid_a = _count_dmesg_pattern("NVRM: Xid")
                    if xid_b is not None and xid_a is not None and xid_a > xid_b:
                        r["ok"] = False
                        r["reason"] = "NVRM Xid kernel error detected"
                    if not r["ok"]:
                        if r.get("aborted"):
                            break
                        errors += 1
                        with self._lock:
                            self._state["live"]["checksum_ok"] = False
                            self._state["live"]["errors"] = errors
                        raise HardwareAccessError(r.get("reason") or "GPU stress error", code="stress_error")
                    last_tflops = float(r["score"])
                    with self._lock:
                        self._state["live"]["score_rate"] = round(last_tflops, 2)
                        self._state["live"]["unit"] = "TFLOP/s"

                el_final = time.monotonic() - t_start
                with self._lock:
                    self._state["phase"] = "stopped" if self._stop_event.is_set() else "completed"
                    self._state["elapsed_sec"] = el_final
                    self._state["progress_pct"] = 100.0 if not self._stop_event.is_set() else self._state["progress_pct"]
                    self._state["result"] = {
                        "target": "gpu",
                        "mode": "stress",
                        "elapsed_sec": round(el_final, 1),
                        "compute_tflops": round(last_tflops, 2),
                        "peak_clock_mhz": peak_clock,
                        "peak_temp_c": round(peak_temp, 1),
                        "peak_power_w": round(peak_power, 1),
                        "checksum_ok": errors == 0,
                        "errors": errors,
                    }
                self._log(f"GPU Stress finished ({el_final:.1f}s, peak {peak_temp:.1f}°C, errors={errors}).")
        except HardwareAccessError as exc:
            with self._lock:
                self._state["error"] = exc.message
                self._state["phase"] = "failed"
            self._log(f"STOPPED: {exc.message}")
        except Exception as exc:
            with self._lock:
                self._state["error"] = str(exc)
                self._state["phase"] = "failed"
            self._log(f"ERROR: {exc}")
        finally:
            cuda_runner.cleanup()
            self._nvml.set_scan_active(False)
            self._nvml.close()
            with self._lock:
                self._state["running"] = False

    def close(self) -> None:
        if self.get_status().get("running"):
            self.stop()
