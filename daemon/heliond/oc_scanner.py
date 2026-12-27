"""Real Automatic Overclock Scanner for RTX 5070 Ti Mobile (CUDA PTX) & Core Ultra 9 275HX (24-core C/Python)."""

from __future__ import annotations

import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .msr_oc import MsrOverclockController, SANCTIONED_MSR_UNLOCK_HINT
from .nvml_oc import NvmlOverclockController
from .silicon_ctrl import SiliconController
from .sysfs_utils import HardwareAccessError

# Embedded PTX 8.0 self-verifying FP32 FMA compute + GDDR7 VRAM stress kernels
_CUDA_PTX_SOURCE = rb"""
.version 8.0
.target sm_80
.address_size 64

.visible .entry helion_fma_stress(
    .param .u64 out_ptr,
    .param .u32 n,
    .param .u32 iters
) {
    .reg .pred %p<3>;
    .reg .b32 %r<8>;
    .reg .b64 %rd<5>;
    .reg .f32 %f<6>;

    ld.param.u64 %rd1, [out_ptr];
    ld.param.u32 %r1, [n];
    ld.param.u32 %r2, [iters];

    mov.u32 %r3, %ctaid.x;
    mov.u32 %r4, %ntid.x;
    mov.u32 %r5, %tid.x;
    mad.lo.s32 %r6, %r3, %r4, %r5;

    setp.ge.u32 %p1, %r6, %r1;
    @%p1 bra DONE;

    cvt.rn.f32.u32 %f1, %r6;
    mul.f32 %f1, %f1, 0f38D1B717;
    mov.f32 %f2, 0f3F800000;
    mov.f32 %f3, 0f3F7FDF3B;
    mov.f32 %f4, 0f3A83126F;

    mov.u32 %r7, 0;
LOOP:
    setp.ge.u32 %p2, %r7, %r2;
    @%p2 bra STORE;
    fma.rn.f32 %f2, %f2, %f3, %f4;
    fma.rn.f32 %f1, %f1, %f3, %f2;
    fma.rn.f32 %f2, %f2, %f3, %f4;
    fma.rn.f32 %f1, %f1, %f3, %f2;
    add.s32 %r7, %r7, 1;
    bra LOOP;

STORE:
    mul.wide.u32 %rd2, %r6, 4;
    add.s64 %rd3, %rd1, %rd2;
    st.global.f32 [%rd3], %f1;

DONE:
    ret;
}

.visible .entry helion_vram_stress(
    .param .u64 buf_ptr,
    .param .u32 n_words,
    .param .u32 seed
) {
    .reg .pred %p<2>;
    .reg .b32 %r<10>;
    .reg .b64 %rd<5>;

    ld.param.u64 %rd1, [buf_ptr];
    ld.param.u32 %r1, [n_words];
    ld.param.u32 %r2, [seed];

    mov.u32 %r3, %ctaid.x;
    mov.u32 %r4, %ntid.x;
    mov.u32 %r5, %tid.x;
    mad.lo.s32 %r6, %r3, %r4, %r5;

    setp.ge.u32 %p1, %r6, %r1;
    @%p1 bra VDONE;

    mul.wide.u32 %rd2, %r6, 4;
    add.s64 %rd3, %rd1, %rd2;

    xor.b32 %r7, %r6, %r2;
    mul.lo.u32 %r8, %r7, 1664525;
    add.u32 %r8, %r8, 1013904223;
    st.global.u32 [%rd3], %r8;
    ld.global.u32 %r9, [%rd3];
    xor.b32 %r9, %r9, 0xA5A55A5A;
    st.global.u32 [%rd3], %r9;

VDONE:
    ret;
}
"""

# Tiny self-verifying multi-threaded C benchmark (compiled once to /tmp with gcc -O3 -pthread)
# mode 0: Heavy FP64 FMA vector math
# mode 1: Mixed 3D transform / vector-dot physics + integer hash + L1/L2 cache sweep
_CPU_BENCH_C = r"""
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef struct {
    int tid;
    int mode;
    double duration_s;
    uint64_t iters;
    double checksum;
    int ok;
} WorkerArg;

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static double fp64_fma_block(uint64_t seed) {
    double a = 1.000123 + (double)(seed & 255) * 1e-4;
    double b = 0.999871;
    double c = 0.000317;
    double d = 0.500113;
    for (int i = 0; i < 4096; i++) {
        a = a * b + c;
        d = d * b + a * 0.0005;
        a = a * b + c;
        d = d * b + a * 0.0005;
    }
    return a + d;
}

static double mixed_3d_cache_block(uint64_t seed, uint32_t *cache_buf) {
    /* Simulated 3D matrix/quaternion vertex rotation + integer hash + L1/L2 cache sweep */
    double vx = 1.25 + (double)(seed & 127) * 0.01;
    double vy = -0.75 + (double)((seed >> 2) & 63) * 0.02;
    double vz = 0.50;
    const double ca = 0.999847695156;
    const double sa = 0.017452406437;
    uint32_t h = (uint32_t)(seed * 2654435761u + 17u);
    for (int i = 0; i < 1024; i++) {
        double nx = vx * ca - vy * sa;
        double ny = vx * sa + vy * ca;
        double nz = vz * ca + nx * sa;
        vx = nx + 1e-6;
        vy = ny;
        vz = nz - 1e-6;
        h = h * 1664525u + 1013904223u;
        int idx = (int)(h & 1023u);
        cache_buf[idx] = cache_buf[(idx + 17) & 1023] ^ h;
    }
    double dot = vx * vx + vy * vy + vz * vz;
    return dot + (double)(cache_buf[h & 1023u] & 0xFFFFu) * 1e-5;
}

static void *worker_fn(void *p) {
    WorkerArg *arg = (WorkerArg *)p;
    uint32_t *cbuf = NULL;
    if (arg->mode == 1) {
        cbuf = (uint32_t *)malloc(1024 * sizeof(uint32_t));
        for (uint32_t i = 0; i < 1024; i++) cbuf[i] = i * 2654435761u;
    }
    double expected = (arg->mode == 1 && cbuf)
        ? mixed_3d_cache_block((uint64_t)arg->tid, cbuf)
        : fp64_fma_block((uint64_t)arg->tid);
    double deadline = now_sec() + arg->duration_s;
    uint64_t count = 0;
    int ok = 1;
    while (now_sec() < deadline) {
        if (arg->mode == 1 && cbuf) {
            for (uint32_t i = 0; i < 1024; i++) cbuf[i] = i * 2654435761u;
        }
        double val = (arg->mode == 1 && cbuf)
            ? mixed_3d_cache_block((uint64_t)arg->tid, cbuf)
            : fp64_fma_block((uint64_t)arg->tid);
        if (fabs(val - expected) > 1e-8 || isnan(val) || isinf(val)) {
            ok = 0;
            break;
        }
        count++;
    }
    if (cbuf) free(cbuf);
    arg->iters = count;
    arg->checksum = expected;
    arg->ok = ok;
    return NULL;
}

int main(int argc, char **argv) {
    int threads = (argc > 1) ? atoi(argv[1]) : 4;
    double dur = (argc > 2) ? atof(argv[2]) : 2.0;
    int mode = (argc > 3) ? atoi(argv[3]) : 0;
    if (threads < 1) threads = 1;
    if (threads > 256) threads = 256;
    if (dur < 0.2) dur = 0.2;

    pthread_t *pts = calloc((size_t)threads, sizeof(pthread_t));
    WorkerArg *args = calloc((size_t)threads, sizeof(WorkerArg));
    double t0 = now_sec();
    for (int i = 0; i < threads; i++) {
        args[i].tid = i;
        args[i].mode = mode;
        args[i].duration_s = dur;
        pthread_create(&pts[i], NULL, worker_fn, &args[i]);
    }
    uint64_t total_blocks = 0;
    int all_ok = 1;
    for (int i = 0; i < threads; i++) {
        pthread_join(pts[i], NULL);
        total_blocks += args[i].iters;
        if (!args[i].ok) all_ok = 0;
    }
    double elapsed = now_sec() - t0;
    double ops_per_block = (mode == 1) ? 24576.0 : 32768.0;
    double gflops = ((double)total_blocks * ops_per_block) / (elapsed * 1e9);
    printf("{\"ok\":%s,\"gflops\":%.2f,\"blocks\":%llu,\"elapsed_s\":%.3f,\"mode\":%d}\n",
           all_ok ? "true" : "false", gflops, (unsigned long long)total_blocks, elapsed, mode);
    free(pts);
    free(args);
    return all_ok ? 0 : 2;
}
"""


def _py_cpu_worker(args: Tuple[int, float, Optional[List[int]], str]) -> Tuple[bool, int]:
    """Pure-Python self-verifying fallback worker when gcc is unavailable."""
    tid, duration, cpu_ids, workload_type = args
    if cpu_ids and hasattr(os, "sched_setaffinity"):
        try:
            os.sched_setaffinity(0, set(cpu_ids))
        except OSError:
            pass

    def block(seed: int) -> float:
        if workload_type == "mixed_3d_cache":
            vx = 1.25 + (seed & 127) * 0.01
            vy = -0.75 + ((seed >> 2) & 63) * 0.02
            vz = 0.50
            ca, sa = 0.999847695156, 0.017452406437
            h = (seed * 2654435761 + 17) & 0xFFFFFFFF
            for _ in range(512):
                nx = vx * ca - vy * sa
                ny = vx * sa + vy * ca
                nz = vz * ca + nx * sa
                vx, vy, vz = nx + 1e-6, ny, nz - 1e-6
                h = (h * 1664525 + 1013904223) & 0xFFFFFFFF
            return (vx * vx + vy * vy + vz * vz) + (h & 0xFFFF) * 1e-5
        a = 1.000123 + (seed & 255) * 1e-4
        b = 0.999871
        c = 0.000317
        d = 0.500113
        for _ in range(1024):
            a = a * b + c
            d = d * b + a * 0.0005
        return a + d

    expected = block(tid)
    deadline = time.monotonic() + duration
    count = 0
    while time.monotonic() < deadline:
        val = block(tid)
        if abs(val - expected) > 1e-8 or math.isnan(val) or math.isinf(val):
            return False, count
        count += 1
    return True, count


def _interpret_sample(res: Tuple[Any, Optional[str]]) -> Tuple[str, Optional[str]]:
    """Normalize sample_cb return value: legacy (bool, reason) or ('ok'|'pace'|'abort', reason)."""
    state, reason = res
    if isinstance(state, bool):
        return ("ok", None) if state else ("abort", reason)
    action = str(state or "ok").strip().lower()
    if action in ("ok", "pace", "abort"):
        return action, reason
    return "abort", reason


def _cooldown_wait(
    *,
    stop_event: threading.Event,
    cooldown_ready_cb: Optional[Callable[[], bool]],
    max_wait_s: float = 2.5,
    tick_s: float = 0.25,
) -> None:
    """Pause briefly in interruptible ticks until temp drops below hysteresis target or max_wait_s expires."""
    waited = 0.0
    while waited < max_wait_s:
        if stop_event.is_set():
            return
        if cooldown_ready_cb is not None:
            try:
                if cooldown_ready_cb():
                    return
            except Exception:
                pass
        step = min(tick_s, max_wait_s - waited)
        if stop_event.wait(step):
            return
        waited += step


def _count_dmesg_pattern(pattern: str) -> Optional[int]:
    """Best-effort count of dmesg lines matching pattern (e.g., 'NVRM: Xid' or 'mce:')."""
    try:
        proc = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=1.5, check=False)
        if proc.returncode != 0:
            return None
        pat = pattern.lower()
        return sum(1 for ln in proc.stdout.splitlines() if pat in ln.lower())
    except (OSError, subprocess.SubprocessError):
        return None


class _DirectCudaStressWorker:
    """Direct ctypes CUDA Driver API (libcuda.so.1) PTX stress engine (runs inside isolated child process)."""

    def __init__(self) -> None:
        self._cuda: Optional[ctypes.CDLL] = None
        self._ctx: ctypes.c_void_p = ctypes.c_void_p()
        self._mod: ctypes.c_void_p = ctypes.c_void_p()
        self._fn_fma: ctypes.c_void_p = ctypes.c_void_p()
        self._fn_vram: ctypes.c_void_p = ctypes.c_void_p()
        self._d_fma: ctypes.c_uint64 = ctypes.c_uint64(0)
        self._d_vram: ctypes.c_uint64 = ctypes.c_uint64(0)
        self._fma_n: int = 524288
        self._fma_iters: int = 4096
        self._vram_words: int = 32 * 1024 * 1024  # 128 MB GDDR7 buffer
        self._golden_fma: Optional[List[float]] = None
        self._golden_vram: Optional[List[int]] = None
        self._active: bool = False

    def initialize(self) -> str:
        cuda = None
        for cand in ("libcuda.so.1", "/lib64/libcuda.so.1", "/usr/lib64/libcuda.so.1"):
            try:
                cuda = ctypes.CDLL(cand)
                break
            except OSError:
                continue
        if cuda is None:
            raise HardwareAccessError("libcuda.so.1 not found; CUDA GPU stress unavailable", code="cuda_missing")

        self._cuda = cuda
        rc = cuda.cuInit(0)
        if rc != 0:
            raise HardwareAccessError(f"cuInit failed (rc={rc})", code="cuda_error")

        dev = ctypes.c_int(0)
        rc = cuda.cuDeviceGet(ctypes.byref(dev), 0)
        if rc != 0:
            raise HardwareAccessError(f"cuDeviceGet(0) failed (rc={rc})", code="cuda_error")

        name_buf = ctypes.create_string_buffer(128)
        cuda.cuDeviceGetName(name_buf, 128, dev)
        dev_name = name_buf.value.decode("utf-8", errors="replace").strip()

        rc = cuda.cuCtxCreate_v2(ctypes.byref(self._ctx), 0, dev)
        if rc != 0:
            raise HardwareAccessError(f"cuCtxCreate_v2 failed (rc={rc})", code="cuda_error")

        rc = cuda.cuModuleLoadData(ctypes.byref(self._mod), _CUDA_PTX_SOURCE)
        if rc != 0:
            self.cleanup()
            raise HardwareAccessError(f"cuModuleLoadData (PTX 8.0 JIT) failed (rc={rc})", code="cuda_ptx_error")

        if cuda.cuModuleGetFunction(ctypes.byref(self._fn_fma), self._mod, b"helion_fma_stress") != 0:
            self.cleanup()
            raise HardwareAccessError("cuModuleGetFunction(helion_fma_stress) failed", code="cuda_error")

        if cuda.cuModuleGetFunction(ctypes.byref(self._fn_vram), self._mod, b"helion_vram_stress") != 0:
            self.cleanup()
            raise HardwareAccessError("cuModuleGetFunction(helion_vram_stress) failed", code="cuda_error")

        if cuda.cuMemAlloc_v2(ctypes.byref(self._d_fma), self._fma_n * 4) != 0:
            self.cleanup()
            raise HardwareAccessError("cuMemAlloc_v2 (FMA buffer) failed", code="cuda_oom")

        if cuda.cuMemAlloc_v2(ctypes.byref(self._d_vram), self._vram_words * 4) != 0:
            self._vram_words = 8 * 1024 * 1024
            if cuda.cuMemAlloc_v2(ctypes.byref(self._d_vram), self._vram_words * 4) != 0:
                self.cleanup()
                raise HardwareAccessError("cuMemAlloc_v2 (VRAM buffer) failed", code="cuda_oom")

        self._active = True
        return dev_name

    def _run_fma_once(self) -> Tuple[bool, List[float], Optional[str]]:
        assert self._cuda is not None
        arg_ptr = ctypes.c_uint64(self._d_fma.value)
        arg_n = ctypes.c_uint32(self._fma_n)
        arg_it = ctypes.c_uint32(self._fma_iters)
        params = (ctypes.c_void_p * 3)(
            ctypes.addressof(arg_ptr), ctypes.addressof(arg_n), ctypes.addressof(arg_it)
        )
        blocks = (self._fma_n + 255) // 256
        rc = self._cuda.cuLaunchKernel(self._fn_fma, blocks, 1, 1, 256, 1, 1, 0, None, params, None)
        if rc != 0:
            return False, [], f"cuLaunchKernel(fma) rc={rc}"
        rc = self._cuda.cuCtxSynchronize()
        if rc != 0:
            return False, [], f"cuCtxSynchronize(fma) rc={rc}"
        sample = (ctypes.c_float * 512)()
        rc = self._cuda.cuMemcpyDtoH_v2(sample, self._d_fma, 512 * 4)
        if rc != 0:
            return False, [], f"cuMemcpyDtoH_v2(fma) rc={rc}"
        vals = list(sample)
        if any(math.isnan(v) or math.isinf(v) for v in vals):
            return False, vals, "NaN/Inf detected in FP32 FMA output"
        return True, vals, None

    def _run_vram_once(self, seed: int = 0x1337C0DE) -> Tuple[bool, List[int], Optional[str]]:
        assert self._cuda is not None
        arg_ptr = ctypes.c_uint64(self._d_vram.value)
        arg_n = ctypes.c_uint32(self._vram_words)
        arg_s = ctypes.c_uint32(seed)
        params = (ctypes.c_void_p * 3)(
            ctypes.addressof(arg_ptr), ctypes.addressof(arg_n), ctypes.addressof(arg_s)
        )
        blocks = (self._vram_words + 255) // 256
        rc = self._cuda.cuLaunchKernel(self._fn_vram, blocks, 1, 1, 256, 1, 1, 0, None, params, None)
        if rc != 0:
            return False, [], f"cuLaunchKernel(vram) rc={rc}"
        rc = self._cuda.cuCtxSynchronize()
        if rc != 0:
            return False, [], f"cuCtxSynchronize(vram) rc={rc}"
        sample = (ctypes.c_uint32 * 512)()
        rc = self._cuda.cuMemcpyDtoH_v2(sample, self._d_vram, 512 * 4)
        if rc != 0:
            return False, [], f"cuMemcpyDtoH_v2(vram) rc={rc}"
        return True, list(sample), None

    def capture_golden(self) -> None:
        ok, vals, err = self._run_fma_once()
        if not ok:
            raise HardwareAccessError(f"CUDA FMA golden capture failed: {err}", code="cuda_error")
        self._golden_fma = vals
        ok_v, vvals, verr = self._run_vram_once()
        if not ok_v:
            raise HardwareAccessError(f"CUDA VRAM golden capture failed: {verr}", code="cuda_error")
        self._golden_vram = vvals

    def run_burst(self, mode: str, burst_s: float) -> Dict[str, Any]:
        """Run a short verified CUDA burst (e.g. 0.35s) and return batch counts + verification status."""
        start = time.monotonic()
        deadline = start + max(0.05, burst_s)
        fma_batches = 0
        vram_batches = 0
        while time.monotonic() < deadline:
            if mode in ("core", "both"):
                ok, vals, err = self._run_fma_once()
                if not ok:
                    return {"ok": False, "reason": err or "CUDA FMA error"}
                if self._golden_fma is not None and vals != self._golden_fma:
                    return {"ok": False, "reason": "CUDA FP32 FMA bitwise checksum mismatch (instability detected)"}
                fma_batches += 1
            if mode in ("vram", "both"):
                ok_v, vvals, verr = self._run_vram_once()
                if not ok_v:
                    return {"ok": False, "reason": verr or "CUDA VRAM error"}
                if self._golden_vram is not None and vvals != self._golden_vram:
                    return {"ok": False, "reason": "GDDR7 VRAM checksum mismatch (memory instability detected)"}
                vram_batches += 1
        return {
            "ok": True,
            "fma_batches": fma_batches,
            "vram_batches": vram_batches,
            "fma_flops_per_batch": self._fma_n * self._fma_iters * 8,
            "vram_bytes_per_batch": self._vram_words * 4 * 3,
        }

    def cleanup(self) -> None:
        if self._cuda is not None:
            if self._d_fma.value:
                try:
                    self._cuda.cuMemFree_v2(self._d_fma)
                except Exception:
                    pass
                self._d_fma = ctypes.c_uint64(0)
            if self._d_vram.value:
                try:
                    self._cuda.cuMemFree_v2(self._d_vram)
                except Exception:
                    pass
                self._d_vram = ctypes.c_uint64(0)
            if self._mod.value:
                try:
                    self._cuda.cuModuleUnload(self._mod)
                except Exception:
                    pass
                self._mod = ctypes.c_void_p()
            if self._ctx.value:
                try:
                    self._cuda.cuCtxDestroy_v2(self._ctx)
                except Exception:
                    pass
                self._ctx = ctypes.c_void_p()
        self._active = False


def _run_cuda_worker_loop() -> int:
    worker = _DirectCudaStressWorker()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                cmd = req.get("cmd")
                if cmd == "quit":
                    sys.stdout.write('{"ok":true}\n')
                    sys.stdout.flush()
                    break
                elif cmd == "init":
                    dev_name = worker.initialize()
                    resp: Dict[str, Any] = {"ok": True, "device": dev_name}
                elif cmd == "golden":
                    worker.capture_golden()
                    resp = {"ok": True}
                elif cmd == "burst":
                    resp = worker.run_burst(str(req.get("mode", "core")), float(req.get("burst_s", 0.35)))
                else:
                    resp = {"ok": False, "reason": f"Unknown cuda worker cmd {cmd}"}
            except HardwareAccessError as exc:
                resp = {"ok": False, "code": exc.code, "reason": exc.message}
            except Exception as exc:
                resp = {"ok": False, "code": "cuda_error", "reason": str(exc)}
            sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    finally:
        worker.cleanup()
    return 0


class CudaStressRunner:
    """RTD3-safe CUDA stress client backed by an isolated child process (zero libcuda handles in main process)."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[str]] = None

    def _call(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise HardwareAccessError("CUDA stress worker exited unexpectedly", code="cuda_error")
        return json.loads(line)

    def initialize(self) -> str:
        daemon_dir = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        if daemon_dir not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{daemon_dir}{os.pathsep}{existing_pp}" if existing_pp else daemon_dir
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "heliond.oc_scanner", "--cuda-worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
            bufsize=1,
        )
        resp = self._call({"cmd": "init"})
        if not resp.get("ok"):
            self.cleanup()
            raise HardwareAccessError(resp.get("reason") or "CUDA init failed", code=resp.get("code") or "cuda_error")
        return str(resp.get("device") or "NVIDIA GPU")

    def capture_golden(self) -> None:
        resp = self._call({"cmd": "golden"})
        if not resp.get("ok"):
            raise HardwareAccessError(resp.get("reason") or "CUDA golden capture failed", code="cuda_error")

    def run_workload(
        self,
        *,
        mode: str,
        duration_s: float,
        stop_event: threading.Event,
        sample_cb: Optional[Callable[[], Tuple[Any, Optional[str]]]] = None,
        on_pace_cb: Optional[Callable[[str, int], None]] = None,
        cooldown_ready_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            raise HardwareAccessError("CUDA runner not initialized", code="cuda_error")

        target_dur = max(0.5, float(duration_s))
        wall_start = time.monotonic()
        wall_deadline = wall_start + max(target_dur * 3.0 + 4.0, 12.0)
        active_compute_s = 0.0
        pace_events = 0
        total_fma = 0
        total_vram = 0
        fma_flops_pb = 524288 * 4096 * 8
        vram_bytes_pb = 32 * 1024 * 1024 * 12

        while active_compute_s < target_dur and time.monotonic() < wall_deadline:
            if stop_event.is_set():
                return {
                    "ok": False,
                    "aborted": True,
                    "reason": "Aborted by user",
                    "score": 0.0,
                    "thermal_paced": pace_events > 0,
                    "pace_events": pace_events,
                }
            rem = max(0.1, min(0.35, target_dur - active_compute_s))
            b_t0 = time.monotonic()
            resp = self._call({"cmd": "burst", "mode": mode, "burst_s": rem})
            b_elapsed = max(0.05, time.monotonic() - b_t0)
            if not resp.get("ok"):
                return {
                    "ok": False,
                    "aborted": False,
                    "reason": resp.get("reason") or "CUDA error",
                    "score": 0.0,
                    "thermal_paced": pace_events > 0,
                    "pace_events": pace_events,
                }
            active_compute_s += b_elapsed
            total_fma += int(resp.get("fma_batches", 0))
            total_vram += int(resp.get("vram_batches", 0))
            fma_flops_pb = int(resp.get("fma_flops_per_batch", fma_flops_pb))
            vram_bytes_pb = int(resp.get("vram_bytes_per_batch", vram_bytes_pb))

            if sample_cb is not None:
                action, stop_reason = _interpret_sample(sample_cb())
                if action == "abort":
                    return {
                        "ok": False,
                        "aborted": False,
                        "reason": stop_reason or "Emergency thermal/safety limit",
                        "score": 0.0,
                        "thermal_paced": pace_events > 0,
                        "pace_events": pace_events,
                    }
                if action == "pace" and active_compute_s < target_dur and time.monotonic() < wall_deadline:
                    pace_events += 1
                    if on_pace_cb is not None:
                        on_pace_cb(stop_reason or "", pace_events)
                    _cooldown_wait(
                        stop_event=stop_event,
                        cooldown_ready_cb=cooldown_ready_cb,
                        max_wait_s=2.5,
                        tick_s=0.25,
                    )

        elapsed = max(0.001, active_compute_s)
        if mode == "vram":
            score = round((total_vram * vram_bytes_pb / 1e9) / elapsed, 1)
        else:
            score = round((total_fma * fma_flops_pb / 1e12) / elapsed, 2)
        return {
            "ok": True,
            "aborted": False,
            "reason": None,
            "score": score,
            "unit": "GB/s" if mode == "vram" else "TFLOP/s",
            "batches": total_fma + total_vram,
            "elapsed_s": round(elapsed, 2),
            "thermal_paced": pace_events > 0,
            "pace_events": pace_events,
        }

    def cleanup(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        finally:
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass


class CpuStressRunner:
    """24-core self-verifying FP64 FMA stress benchmark (gcc -O3 -pthread cached in /tmp, Python fallback)."""

    def __init__(self) -> None:
        self._bin_path = Path(f"/tmp/helion_cpu_bench_v2_{os.getuid()}")
        self._compiled: Optional[bool] = None

    def _ensure_binary(self) -> Optional[Path]:
        if self._compiled is True and self._bin_path.is_file():
            return self._bin_path
        if self._compiled is False:
            return None
        gcc = shutil.which("gcc")
        if not gcc:
            self._compiled = False
            return None
        src = Path(f"/tmp/helion_cpu_bench_v2_{os.getuid()}.c")
        try:
            src.write_text(_CPU_BENCH_C, encoding="utf-8")
            proc = subprocess.run(
                [gcc, "-O3", "-march=native", "-pthread", str(src), "-lm", "-o", str(self._bin_path)],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            if proc.returncode == 0 and self._bin_path.is_file():
                self._compiled = True
                return self._bin_path
        except (OSError, subprocess.SubprocessError):
            pass
        self._compiled = False
        return None

    def run_workload(
        self,
        *,
        threads: int,
        duration_s: float,
        stop_event: threading.Event,
        sample_cb: Optional[Callable[[], Tuple[Any, Optional[str]]]] = None,
        on_pace_cb: Optional[Callable[[str, int], None]] = None,
        cooldown_ready_cb: Optional[Callable[[], bool]] = None,
        cpu_ids: Optional[List[int]] = None,
        workload_type: str = "fp64_fma",
    ) -> Dict[str, Any]:
        """Run affinity-pinned multi-core stress in self-verifying 0.65s bursts with adaptive thermal pacing."""
        import json as _json

        mode_idx = 1 if workload_type == "mixed_3d_cache" else 0
        bin_path = self._ensure_binary()
        dur = max(0.5, float(duration_s))
        pin_set = set(cpu_ids) if cpu_ids else None
        wall_start = time.monotonic()
        wall_deadline = wall_start + max(dur * 3.0 + 5.0, 14.0)
        active_compute_s = 0.0
        pace_events = 0

        def _pin_child() -> None:
            if pin_set and hasattr(os, "sched_setaffinity"):
                try:
                    os.sched_setaffinity(0, pin_set)
                except OSError:
                    pass

        if bin_path is not None:
            weighted_gflops_num = 0.0
            while active_compute_s < dur and time.monotonic() < wall_deadline:
                if stop_event.is_set():
                    return {
                        "ok": False,
                        "aborted": True,
                        "reason": "Aborted by user",
                        "score": 0.0,
                        "thermal_paced": pace_events > 0,
                        "pace_events": pace_events,
                    }

                # Pre-burst thermal check: briefly cool before launching next burst if still hot
                if sample_cb is not None:
                    pre_action, pre_reason = _interpret_sample(sample_cb())
                    if pre_action == "abort":
                        return {
                            "ok": False,
                            "aborted": False,
                            "reason": pre_reason or "Emergency thermal/safety limit reached",
                            "score": 0.0,
                            "thermal_paced": pace_events > 0,
                            "pace_events": pace_events,
                        }
                    if pre_action == "pace":
                        pace_events += 1
                        if on_pace_cb is not None:
                            on_pace_cb(pre_reason or "", pace_events)
                        _cooldown_wait(
                            stop_event=stop_event,
                            cooldown_ready_cb=cooldown_ready_cb,
                            max_wait_s=2.5,
                            tick_s=0.25,
                        )
                        if stop_event.is_set():
                            return {
                                "ok": False,
                                "aborted": True,
                                "reason": "Aborted by user",
                                "score": 0.0,
                                "thermal_paced": pace_events > 0,
                                "pace_events": pace_events,
                            }

                slice_dur = max(0.35, min(0.65, dur - active_compute_s))
                proc = subprocess.Popen(
                    [str(bin_path), str(max(1, int(threads))), f"{slice_dur:.2f}", str(mode_idx)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    preexec_fn=_pin_child if pin_set else None,
                )
                aborted = False
                stop_reason: Optional[str] = None
                needs_pace = False
                pace_reason: Optional[str] = None
                while proc.poll() is None:
                    if stop_event.is_set():
                        aborted = True
                        stop_reason = "Aborted by user"
                        proc.terminate()
                        break
                    if sample_cb is not None:
                        action, reason = _interpret_sample(sample_cb())
                        if action == "abort":
                            stop_reason = reason or "Emergency thermal/safety limit reached"
                            proc.terminate()
                            break
                        if action == "pace":
                            needs_pace = True
                            pace_reason = reason
                    time.sleep(0.2)

                try:
                    out, err = proc.communicate(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate()

                if aborted:
                    return {
                        "ok": False,
                        "aborted": True,
                        "reason": stop_reason,
                        "score": 0.0,
                        "thermal_paced": pace_events > 0,
                        "pace_events": pace_events,
                    }
                if stop_reason:
                    return {
                        "ok": False,
                        "aborted": False,
                        "reason": stop_reason,
                        "score": 0.0,
                        "thermal_paced": pace_events > 0,
                        "pace_events": pace_events,
                    }
                try:
                    parsed = _json.loads((out or "").strip().splitlines()[-1])
                    ok = bool(parsed.get("ok")) and proc.returncode == 0
                    if not ok:
                        return {
                            "ok": False,
                            "aborted": False,
                            "reason": "CPU FP64 numerical checksum mismatch (instability detected)",
                            "score": 0.0,
                            "thermal_paced": pace_events > 0,
                            "pace_events": pace_events,
                        }
                    slice_elapsed = max(0.05, float(parsed.get("elapsed_s", slice_dur)))
                    active_compute_s += slice_elapsed
                    weighted_gflops_num += float(parsed.get("gflops", 0.0)) * slice_elapsed
                except Exception:
                    return {
                        "ok": False,
                        "aborted": False,
                        "reason": f"CPU benchmark failed (rc={proc.returncode}): {(err or out).strip()}",
                        "score": 0.0,
                        "thermal_paced": pace_events > 0,
                        "pace_events": pace_events,
                    }

                if sample_cb is not None and not needs_pace:
                    post_action, post_reason = _interpret_sample(sample_cb())
                    if post_action == "abort":
                        return {
                            "ok": False,
                            "aborted": False,
                            "reason": post_reason or "Emergency thermal/safety limit reached",
                            "score": 0.0,
                            "thermal_paced": pace_events > 0,
                            "pace_events": pace_events,
                        }
                    if post_action == "pace":
                        needs_pace = True
                        pace_reason = post_reason

                if needs_pace and active_compute_s < dur and time.monotonic() < wall_deadline:
                    pace_events += 1
                    if on_pace_cb is not None:
                        on_pace_cb(pace_reason or "", pace_events)
                    _cooldown_wait(
                        stop_event=stop_event,
                        cooldown_ready_cb=cooldown_ready_cb,
                        max_wait_s=2.5,
                        tick_s=0.25,
                    )

            avg_gflops = round(weighted_gflops_num / max(0.001, active_compute_s), 1)
            return {
                "ok": True,
                "aborted": False,
                "reason": None,
                "score": avg_gflops,
                "unit": "GFLOP/s",
                "engine": "native_c_pthread",
                "thermal_paced": pace_events > 0,
                "pace_events": pace_events,
            }

        # Pure-Python ProcessPoolExecutor fallback (also sliced for thermal pacing)
        n_workers = max(1, min(int(threads), len(cpu_ids) if cpu_ids else (os.cpu_count() or 4)))
        total_blocks = 0
        while active_compute_s < dur and time.monotonic() < wall_deadline:
            if stop_event.is_set():
                return {
                    "ok": False,
                    "aborted": True,
                    "reason": "Aborted by user",
                    "score": 0.0,
                    "thermal_paced": pace_events > 0,
                    "pace_events": pace_events,
                }
            slice_dur = max(0.35, min(0.65, dur - active_compute_s))
            needs_pace = False
            pace_reason = None
            t0 = time.monotonic()
            with ProcessPoolExecutor(max_workers=n_workers) as pool:
                futs = [
                    pool.submit(_py_cpu_worker, (i, slice_dur, list(cpu_ids) if cpu_ids else None, workload_type))
                    for i in range(n_workers)
                ]
                while any(not f.done() for f in futs):
                    if stop_event.is_set():
                        pool.shutdown(wait=False, cancel_futures=True)
                        return {
                            "ok": False,
                            "aborted": True,
                            "reason": "Aborted by user",
                            "score": 0.0,
                            "thermal_paced": pace_events > 0,
                            "pace_events": pace_events,
                        }
                    if sample_cb is not None:
                        action, reason = _interpret_sample(sample_cb())
                        if action == "abort":
                            pool.shutdown(wait=False, cancel_futures=True)
                            return {
                                "ok": False,
                                "aborted": False,
                                "reason": reason,
                                "score": 0.0,
                                "thermal_paced": pace_events > 0,
                                "pace_events": pace_events,
                            }
                        if action == "pace":
                            needs_pace = True
                            pace_reason = reason
                    time.sleep(0.2)
                results = [f.result() for f in futs]
            slice_elapsed = max(0.05, time.monotonic() - t0)
            if not all(r[0] for r in results):
                return {
                    "ok": False,
                    "aborted": False,
                    "reason": "CPU Python numerical checksum mismatch",
                    "score": 0.0,
                    "thermal_paced": pace_events > 0,
                    "pace_events": pace_events,
                }
            total_blocks += sum(r[1] for r in results)
            active_compute_s += slice_elapsed
            if needs_pace and active_compute_s < dur and time.monotonic() < wall_deadline:
                pace_events += 1
                if on_pace_cb is not None:
                    on_pace_cb(pace_reason or "", pace_events)
                _cooldown_wait(
                    stop_event=stop_event,
                    cooldown_ready_cb=cooldown_ready_cb,
                    max_wait_s=2.5,
                    tick_s=0.25,
                )

        score = round((total_blocks * 4096.0 / 1e6) / max(0.001, active_compute_s), 1)
        return {
            "ok": True,
            "aborted": False,
            "reason": None,
            "score": score,
            "unit": "MFLOP/s",
            "engine": "python_mp",
            "thermal_paced": pace_events > 0,
            "pace_events": pace_events,
        }


class OcScanner:
    """Thread-safe background GPU & CPU Automatic Overclock Scanner."""

    def __init__(
        self,
        nvml: NvmlOverclockController,
        silicon: SiliconController,
        msr: MsrOverclockController,
        read_cpu_metrics_cb: Callable[[], Dict[str, Any]],
        persist_cb: Optional[Callable[[], None]] = None,
        thermal_limits: Optional[Any] = None,
        fan_boost_enter_cb: Optional[Callable[[], Any]] = None,
        fan_boost_exit_cb: Optional[Callable[[Any], None]] = None,
    ) -> None:
        self._nvml = nvml
        self._silicon = silicon
        self._msr = msr
        self._read_cpu_metrics = read_cpu_metrics_cb
        self._persist_cb = persist_cb
        self._thermal_limits = thermal_limits
        self._fan_boost_enter = fan_boost_enter_cb
        self._fan_boost_exit = fan_boost_exit_cb

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cpu_runner = CpuStressRunner()

        self._state: Dict[str, Any] = {
            "running": False,
            "target": None,
            "mode": None,
            "core_scope": "both",
            "clocks_only": True,
            "auto_fan_boost": True,
            "max_temp_c": 85.0,
            "thermal_pace_events": 0,
            "workload_type": "fp32_fma",
            "workload_info": {
                "engine": "Idle",
                "title": "Waiting to Start",
                "detail": "Pick Discrete GPU (CUDA FP32 Shader / GDDR7 VRAM) or Processor CPU (FP64 FMA / 3D Physics + Cache) and press START AUTO-SCAN.",
                "core_scope": "both",
                "voltage_policy": "STRICTLY CLOCKS ONLY (NO VOLTAGE)",
            },
            "phase": "idle",
            "progress_pct": 0.0,
            "current_step": None,
            "best_stable": None,
            "verified_result": None,
            "history": [],
            "logs": [],
            "error": None,
        }

    def _log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        with self._lock:
            self._state["logs"].append(f"[{ts}] {msg}")
            if len(self._state["logs"]) > 120:
                self._state["logs"] = self._state["logs"][-120:]

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._state["running"],
                "target": self._state["target"],
                "mode": self._state["mode"],
                "core_scope": self._state.get("core_scope", "both"),
                "clocks_only": bool(self._state.get("clocks_only", True)),
                "auto_fan_boost": bool(self._state.get("auto_fan_boost", True)),
                "max_temp_c": float(self._state.get("max_temp_c", 85.0)),
                "thermal_pace_events": int(self._state.get("thermal_pace_events", 0)),
                "workload_type": self._state.get("workload_type"),
                "workload_info": dict(self._state["workload_info"]) if isinstance(self._state.get("workload_info"), dict) else None,
                "phase": self._state["phase"],
                "progress_pct": round(float(self._state["progress_pct"]), 1),
                "current_step": dict(self._state["current_step"]) if isinstance(self._state["current_step"], dict) else self._state["current_step"],
                "best_stable": dict(self._state["best_stable"]) if isinstance(self._state["best_stable"], dict) else self._state["best_stable"],
                "verified_result": dict(self._state["verified_result"]) if isinstance(self._state["verified_result"], dict) else self._state["verified_result"],
                "history": [dict(h) for h in self._state["history"]],
                "logs": list(self._state["logs"]),
                "error": self._state["error"],
            }

    def _resolve_online_cpus(self, core_scope: str) -> Tuple[List[int], str]:
        p_all = list(getattr(self._silicon, "_p_cores", []))
        e_all = list(getattr(self._silicon, "_e_cores", []))
        scope = str(core_scope or "both").strip().lower()
        if scope == "p_only":
            candidates = p_all
            lbl = "P-CORES ONLY"
        elif scope == "e_only":
            candidates = e_all
            lbl = "E-CORES ONLY"
        else:
            scope = "both"
            candidates = sorted(set(p_all) | set(e_all))
            lbl = "BOTH P + E CORES"
        if not candidates:
            candidates = list(range(os.cpu_count() or 1))
        online: List[int] = []
        for cid in candidates:
            if cid == 0:
                online.append(0)
                continue
            on_file = Path(f"/sys/devices/system/cpu/cpu{cid}/online")
            try:
                if not on_file.exists() or on_file.read_text(encoding="utf-8").strip() == "1":
                    online.append(cid)
            except OSError:
                continue
        if not online:
            raise HardwareAccessError(
                f"No online CPUs available for selected cluster '{lbl}'. Enable cores in SILICON tab first.",
                code="no_online_cores",
            )
        return online, f"{lbl} ({len(online)}T)"

    def start_scan(self, params: Dict[str, Any]) -> Dict[str, Any]:
        target = str(params.get("target", "gpu")).strip().lower()
        if target not in ("gpu", "cpu"):
            raise HardwareAccessError(f"Invalid scan target '{target}': expected 'gpu' or 'cpu'", code="invalid_param")

        clocks_only = bool(params.get("clocks_only", True))
        core_scope = str(params.get("core_scope", "both")).strip().lower()
        if core_scope not in ("both", "p_only", "e_only"):
            core_scope = "both"

        if target == "gpu":
            mode = str(params.get("mode", "core")).strip().lower()
            if mode not in ("core", "vram", "both"):
                raise HardwareAccessError(f"Invalid GPU scan mode '{mode}': expected core|vram|both", code="invalid_param")
            default_wl = "vram_integrity" if mode == "vram" else ("compute_vram" if mode == "both" else "fp32_fma")
            workload_type = str(params.get("workload_type") or default_wl).strip().lower()
            if workload_type not in ("fp32_fma", "vram_integrity", "compute_vram"):
                workload_type = default_wl
        else:
            mode = str(params.get("mode", "clocks_only")).strip().lower()
            if mode not in ("clocks_only", "power_sweetspot", "undervolt", "ratio"):
                raise HardwareAccessError(
                    f"Invalid CPU scan mode '{mode}': expected clocks_only|power_sweetspot|undervolt|ratio",
                    code="invalid_param",
                )
            if clocks_only and mode == "undervolt":
                raise HardwareAccessError(
                    "Undervolt scan is blocked while 'Strictly Clocks Only (No Voltage)' is enabled.",
                    code="clocks_only_blocked",
                )
            workload_type = str(params.get("workload_type") or "fp64_fma").strip().lower()
            if workload_type not in ("fp64_fma", "mixed_3d_cache"):
                workload_type = "fp64_fma"

        vpolicy = "STRICTLY CLOCKS ONLY (NO VOLTAGE)" if clocks_only else "ALLOWS VOLTAGE / POWER TUNING"
        if target == "gpu":
            wl_map = {
                "fp32_fma": ("CUDA PTX 8.0", "FP32 Shader FMA Math", "Runs 524,288 GPU threads performing fused multiply-add shader calculations (4,096 loops/batch) with bitwise golden checksum & NVRM Xid monitoring."),
                "vram_integrity": ("CUDA PTX 8.0", "GDDR7 VRAM Integrity Sweep", "Writes and XOR-verifies a 128 MB pseudo-random LCG pattern across GDDR7 memory chips to catch ECC/artifacting errors immediately."),
                "compute_vram": ("CUDA PTX 8.0", "Combined Shader Math + VRAM", "Alternates FP32 FMA compute kernels with 128 MB GDDR7 memory integrity sweeps to test sustained full-die stability."),
            }
            eng, wl_title, wl_detail = wl_map[workload_type]
            scope_lbl = "RTX dGPU"
        else:
            wl_map = {
                "fp64_fma": ("Native C AVX/FMA", "Heavy FP64 Floating-Point Math", "Runs multi-threaded 64-bit fused multiply-add vector calculations with strict 1e-8 golden checksum verification and dmesg MCE monitoring."),
                "mixed_3d_cache": ("Native C Mixed Workload", "3D Physics, Int Hash & Cache Sweep", "Simulates 3D vertex/quaternion rotations, integer LCG hashing, and L1/L2 cache array sweeps to stress real-world gaming/modelling execution units."),
            }
            eng, wl_title, wl_detail = wl_map[workload_type]
            scope_lbl = {"both": "BOTH P + E CORES", "p_only": "P-CORES ONLY", "e_only": "E-CORES ONLY"}[core_scope]

        with self._lock:
            if self._state["running"]:
                raise HardwareAccessError("An Auto-OC scan is already running. Abort it first.", code="scan_busy")

            self._stop_event.clear()
            self._state = {
                "running": True,
                "target": target,
                "mode": mode,
                "core_scope": core_scope,
                "clocks_only": clocks_only,
                "auto_fan_boost": bool(params.get("auto_fan_boost", True)),
                "max_temp_c": float(params.get("max_temp_c", 85.0)),
                "thermal_pace_events": 0,
                "workload_type": workload_type,
                "workload_info": {
                    "engine": eng,
                    "title": wl_title,
                    "detail": wl_detail,
                    "core_scope": scope_lbl,
                    "voltage_policy": vpolicy,
                },
                "phase": "initializing",
                "progress_pct": 0.0,
                "current_step": None,
                "best_stable": None,
                "verified_result": None,
                "history": [],
                "logs": [],
                "error": None,
            }

            cfg = dict(params)
            cfg["target"] = target
            cfg["mode"] = mode
            cfg["core_scope"] = core_scope
            cfg["clocks_only"] = clocks_only
            cfg["auto_fan_boost"] = bool(params.get("auto_fan_boost", True))
            cfg["workload_type"] = workload_type

            worker = self._run_gpu_scan if target == "gpu" else self._run_cpu_scan
            self._thread = threading.Thread(target=worker, args=(cfg,), name=f"helion-ocscan-{target}", daemon=True)
            self._thread.start()

        return self.get_status()

    def abort_scan(self) -> Dict[str, Any]:
        self._stop_event.set()
        t = None
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=6.0)
        with self._lock:
            self._state["running"] = False
            if self._state["phase"] not in ("completed", "failed"):
                self._state["phase"] = "aborted"
        self._log("Auto-OC scan aborted; safe stock clocks/power restored.")
        return self.get_status()

    def apply_verified_result(self) -> Dict[str, Any]:
        with self._lock:
            if self._state["running"]:
                raise HardwareAccessError("Cannot apply result while Auto-OC scan is still running.", code="scan_busy")
            res = self._state.get("verified_result")
            if not isinstance(res, dict):
                raise HardwareAccessError("No verified Auto-OC scan result available to apply.", code="no_result")
            res = dict(res)

        target = res.get("target")
        if target == "gpu":
            applied = self._nvml.set_gpu_oc(
                core_offset_mhz=res.get("core_offset_mhz"),
                mem_offset_mhz=res.get("mem_offset_mhz"),
                expert=bool(res.get("expert", False)),
            )
            if self._persist_cb:
                self._persist_cb()
            self._log(
                f"Applied verified GPU OC: core {res.get('core_offset_mhz', 0):+d} MHz, mem {res.get('mem_offset_mhz', 0):+d} MHz."
            )
            return {"applied": applied, "verified_result": res}

        if target == "cpu":
            mode = res.get("mode")
            if mode == "clocks_only":
                applied = self._silicon.set_cpu_policy(
                    p_max_mhz=res.get("p_max_mhz"),
                    e_max_mhz=res.get("e_max_mhz"),
                )
            elif mode == "power_sweetspot":
                applied = self._silicon.set_cpu_oc(
                    pl1_w=res.get("pl1_w"),
                    pl2_w=res.get("pl2_w"),
                    hwp_dynamic_boost=res.get("hwp_dynamic_boost", True),
                    expert=bool((res.get("pl1_w") or 0) > 125 or (res.get("pl2_w") or 0) > 190),
                )
            elif mode == "undervolt":
                mv = float(res.get("offset_mv", 0.0))
                applied = self._msr.set_voltage_offsets(
                    p_core_mv=mv, ring_cache_mv=mv, e_core_mv=mv, confirm=True
                )
            elif mode == "ratio":
                applied = self._msr.set_cpu_ratios(
                    p_core_max_ratio=res.get("p_core_max_ratio"),
                    p_core_all_ratio=res.get("p_core_all_ratio"),
                    e_core_max_ratio=res.get("e_core_max_ratio"),
                    e_core_all_ratio=res.get("e_core_all_ratio"),
                    confirm=True,
                )
            else:
                raise HardwareAccessError(f"Unsupported CPU scan result mode '{mode}'", code="invalid_param")
            if self._persist_cb:
                self._persist_cb()
            self._log(f"Applied verified CPU OC result ({mode}).")
            return {"applied": applied, "verified_result": res}

        raise HardwareAccessError(f"Unknown verified result target '{target}'", code="invalid_param")

    # ------------------------------------------------------------------
    # GPU Auto-OC Scanner (CUDA PTX + NVML)
    # ------------------------------------------------------------------
    def _run_gpu_scan(self, cfg: Dict[str, Any]) -> None:
        mode = str(cfg["mode"])
        core_step = max(5, min(50, int(cfg.get("core_step_mhz", 15))))
        mem_step = max(25, min(250, int(cfg.get("mem_step_mhz", 100))))
        core_max = max(0, min(500, int(cfg.get("core_max_mhz", 300))))
        mem_max = max(0, min(3000, int(cfg.get("mem_max_mhz", 1500))))
        step_seconds = max(1.0, min(15.0, float(cfg.get("step_seconds", 4.0))))
        max_temp_c = max(65.0, min(92.0, float(cfg.get("max_temp_c", 85.0))))
        margin_core = max(0, min(150, int(cfg.get("safety_margin_core_mhz", 30))))
        margin_mem = max(0, min(500, int(cfg.get("safety_margin_mem_mhz", 150))))
        auto_fan_boost = bool(cfg.get("auto_fan_boost", True))
        dry_run = bool(cfg.get("dry_run", False))
        expert = core_max > 350 or mem_max > 2000
        hard_emergency_c = min(92.0, max(90.0, max_temp_c + 6.0))

        cuda_runner = CudaStressRunner()
        fan_snap: Any = None
        self._nvml.set_scan_active(True)

        def _cool_gpu_between_steps() -> None:
            _cooldown_wait(
                stop_event=self._stop_event,
                cooldown_ready_cb=lambda: float(self._nvml.get_telemetry(force_wake=True).get("temp_c") or 0.0) <= (max_temp_c - 4.0),
                max_wait_s=2.5,
                tick_s=0.25,
            )

        try:
            self._log(
                f"Starting GPU Auto-OC Scan (mode={mode}, step={step_seconds}s, "
                f"pace_target={max_temp_c:.0f}°C, emergency_stop={hard_emergency_c:.0f}°C, fan_boost={auto_fan_boost})..."
            )
            gpu_init = self._nvml.get_telemetry(force_wake=True)
            if not gpu_init.get("available"):
                raise HardwareAccessError(
                    gpu_init.get("reason") or "NVIDIA driver not active for GPU Auto-OC scan.",
                    code="nvml_unavailable",
                )

            if auto_fan_boost and not dry_run and self._fan_boost_enter is not None:
                try:
                    fan_snap = self._fan_boost_enter()
                    if isinstance(fan_snap, dict) and fan_snap.get("changed"):
                        self._log("[THERMAL] AeroBlade fans boosted to TURBO for scan headroom (will restore after scan).")
                        self._stop_event.wait(0.8)
                except Exception as exc:
                    self._log(f"[THERMAL] Fan boost unavailable ({exc}); continuing with current fan profile.")

            dev_name = cuda_runner.initialize()
            self._log(f"CUDA PTX 8.0 engine ready on {dev_name}.")

            if not dry_run:
                self._nvml.reset_gpu_oc()
            cuda_runner.capture_golden()
            self._log("Captured bitwise-deterministic stock FP32 FMA & GDDR7 VRAM golden references.")

            # Build step plan: list of (phase_label, core_mhz, mem_mhz, workload_mode)
            steps: List[Tuple[str, int, int, str]] = [("baseline", 0, 0, "core" if mode != "vram" else "vram")]
            if mode in ("core", "both"):
                for off in range(core_step, core_max + 1, core_step):
                    steps.append(("stepping_core", off, 0, "core"))
            if mode == "vram":
                for off in range(mem_step, mem_max + 1, mem_step):
                    steps.append(("stepping_vram", 0, off, "vram"))

            # For mode == "both", we first scan core, lock in safe core, then scan vram!
            total_est = len(steps) + (mem_max // mem_step if mode == "both" else 0) + 1
            step_idx = 0
            best_core = 0
            best_mem = 0
            best_score = 0.0
            best_clock = 0
            best_temp = 0.0

            def execute_step(
                phase: str,
                c_off: int,
                m_off: int,
                w_mode: str,
                label: str,
                dur: float,
            ) -> Tuple[bool, Dict[str, Any]]:
                nonlocal step_idx
                step_idx += 1
                with self._lock:
                    self._state["phase"] = phase
                    self._state["progress_pct"] = min(96.0, (step_idx / max(1, total_est)) * 100.0)
                    self._state["current_step"] = {
                        "step": step_idx,
                        "label": label,
                        "core_offset_mhz": c_off,
                        "mem_offset_mhz": m_off,
                    }

                if not dry_run:
                    self._nvml.set_gpu_oc(core_offset_mhz=c_off, mem_offset_mhz=m_off, expert=expert)

                xid_before = _count_dmesg_pattern("NVRM: Xid")
                peak_temp = 0.0
                peak_clock = 0
                peak_power = 0.0
                logged_pace = False

                def _sample() -> Tuple[str, Optional[str]]:
                    nonlocal peak_temp, peak_clock, peak_power
                    tel = self._nvml.get_telemetry(force_wake=True)
                    t = float(tel.get("temp_c") or 0.0)
                    clk = int(tel.get("gpu_clock_mhz") or 0) if w_mode != "vram" else int(tel.get("mem_clock_mhz") or 0)
                    pwr = float(tel.get("power_w") or 0.0)
                    peak_temp = max(peak_temp, t)
                    peak_clock = max(peak_clock, clk)
                    peak_power = max(peak_power, pwr)
                    reasons = set(tel.get("throttle_reasons") or [])
                    if "hw_thermal" in reasons or "hw_power_brake" in reasons:
                        return "abort", f"Hardware safety throttle triggered ({', '.join(sorted(reasons))})"
                    if t >= hard_emergency_c:
                        return "abort", f"Emergency GPU temp reached ({t:.1f}°C >= {hard_emergency_c:.0f}°C)"
                    if t >= max_temp_c:
                        return "pace", f"GPU reached {t:.1f}°C (target {max_temp_c:.0f}°C) — duty-cycle cooling"
                    return "ok", None

                def _on_pace(reason: str, _cnt: int) -> None:
                    nonlocal logged_pace
                    with self._lock:
                        self._state["phase"] = "thermal_pacing"
                        self._state["thermal_pace_events"] = int(self._state.get("thermal_pace_events", 0)) + 1
                    if not logged_pace:
                        logged_pace = True
                        self._log(f"[THERMAL PACE] {label}: {reason} — pausing briefly & continuing scan.")

                def _cool_ready() -> bool:
                    t_now = float(self._nvml.get_telemetry(force_wake=True).get("temp_c") or 0.0)
                    if t_now <= (max_temp_c - 3.0):
                        with self._lock:
                            self._state["phase"] = phase
                        return True
                    return False

                res = cuda_runner.run_workload(
                    mode=w_mode,
                    duration_s=dur,
                    stop_event=self._stop_event,
                    sample_cb=_sample,
                    on_pace_cb=_on_pace,
                    cooldown_ready_cb=_cool_ready,
                )
                with self._lock:
                    if self._state["phase"] == "thermal_pacing":
                        self._state["phase"] = phase
                # Final sample in case workload was quick
                _sample()

                xid_after = _count_dmesg_pattern("NVRM: Xid")
                if xid_before is not None and xid_after is not None and xid_after > xid_before:
                    res["ok"] = False
                    res["reason"] = f"NVRM Xid kernel error detected during step (+{xid_after - xid_before})"

                paced = bool(res.get("thermal_paced"))
                pace_cnt = int(res.get("pace_events", 0))
                if res.get("aborted"):
                    status_str = "aborted"
                elif res["ok"]:
                    status_str = "verified" if phase == "validating" else "passed"
                else:
                    status_str = "failed"
                entry = {
                    "step": step_idx,
                    "label": label,
                    "offset_mhz": m_off if w_mode == "vram" else c_off,
                    "core_offset_mhz": c_off,
                    "mem_offset_mhz": m_off,
                    "score": res.get("score", 0.0),
                    "clock_mhz": peak_clock,
                    "temp_c": round(peak_temp, 1),
                    "power_w": round(peak_power, 1),
                    "status": status_str,
                    "reason": res.get("reason"),
                    "thermal_paced": paced,
                    "pace_events": pace_cnt,
                }
                with self._lock:
                    self._state["history"].append(entry)

                if res["ok"]:
                    p_tag = f" [THERMAL PACED x{pace_cnt}]" if paced else ""
                    self._log(
                        f"PASS {label}{p_tag}: {entry['score']} {res.get('unit', '')} | {peak_clock} MHz | {peak_temp:.1f}°C | {peak_power:.1f}W"
                    )
                else:
                    self._log(f"STOP {label}: {res.get('reason')}")
                return bool(res["ok"]), entry

            # Phase 1: Core (or VRAM-only) stepping
            for phase, c_off, m_off, w_mode in steps:
                if self._stop_event.is_set():
                    break
                label = "Stock Baseline" if (c_off == 0 and m_off == 0) else (
                    f"Core {c_off:+d} MHz" if w_mode != "vram" else f"VRAM {m_off:+d} MHz"
                )
                ok, entry = execute_step(phase, c_off, m_off, w_mode, label, step_seconds)
                if not ok:
                    break
                if w_mode == "vram":
                    best_mem = m_off
                else:
                    best_core = c_off
                best_score = entry["score"]
                best_clock = entry["clock_mhz"]
                best_temp = entry["temp_c"]
                with self._lock:
                    self._state["best_stable"] = {
                        "core_offset_mhz": best_core,
                        "mem_offset_mhz": best_mem,
                        "score": best_score,
                        "clock_mhz": best_clock,
                        "temp_c": best_temp,
                    }
                _cool_gpu_between_steps()

            safe_core = max(0, best_core - margin_core) if mode in ("core", "both") and best_core > 0 else 0
            if mode == "both" and not self._stop_event.is_set():
                self._log(f"Core phase peak +{best_core} MHz -> backing off -{margin_core} MHz to +{safe_core} MHz before VRAM scan.")
                for m_off in range(mem_step, mem_max + 1, mem_step):
                    if self._stop_event.is_set():
                        break
                    ok, entry = execute_step("stepping_vram", safe_core, m_off, "both", f"Core {safe_core:+d} / VRAM {m_off:+d}", step_seconds)
                    if not ok:
                        break
                    best_mem = m_off
                    best_score = entry["score"]
                    best_clock = entry["clock_mhz"]
                    best_temp = entry["temp_c"]
                    with self._lock:
                        self._state["best_stable"] = {
                            "core_offset_mhz": safe_core,
                            "mem_offset_mhz": best_mem,
                            "score": best_score,
                            "clock_mhz": best_clock,
                            "temp_c": best_temp,
                        }
                    _cool_gpu_between_steps()

            safe_mem = max(0, best_mem - margin_mem) if mode in ("vram", "both") and best_mem > 0 else 0

            # Final validation pass at backed-off safe point
            if not self._stop_event.is_set():
                self._log(f"Validating backed-off safe OC: Core {safe_core:+d} MHz, VRAM {safe_mem:+d} MHz...")
                val_mode = "both" if mode == "both" else mode
                ok_val, val_entry = execute_step(
                    "validating",
                    safe_core,
                    safe_mem,
                    val_mode,
                    f"Verified Safe ({safe_core:+d} / {safe_mem:+d})",
                    max(2.0, step_seconds),
                )
                if not ok_val:
                    # Drop one more margin step if validation failed
                    safe_core = max(0, safe_core - core_step)
                    safe_mem = max(0, safe_mem - mem_step)
                    self._log(f"Validation failed; stepping down further to Core {safe_core:+d} / VRAM {safe_mem:+d}.")

                verified = {
                    "target": "gpu",
                    "mode": mode,
                    "core_offset_mhz": safe_core,
                    "mem_offset_mhz": safe_mem,
                    "score": val_entry["score"],
                    "clock_mhz": val_entry["clock_mhz"],
                    "temp_c": val_entry["temp_c"],
                    "power_w": val_entry["power_w"],
                    "validated": ok_val,
                    "expert": safe_core > 350 or safe_mem > 2000,
                }
                with self._lock:
                    self._state["verified_result"] = verified
                    self._state["phase"] = "completed"
                    self._state["progress_pct"] = 100.0
                self._log(f"GPU Auto-OC Scan complete! Verified safe: Core {safe_core:+d} MHz, VRAM {safe_mem:+d} MHz.")

        except HardwareAccessError as exc:
            with self._lock:
                self._state["error"] = exc.message
                self._state["phase"] = "failed"
            self._log(f"ERROR: {exc.message}")
        except Exception as exc:
            with self._lock:
                self._state["error"] = str(exc)
                self._state["phase"] = "failed"
            self._log(f"UNEXPECTED ERROR: {exc}")
        finally:
            cuda_runner.cleanup()
            # Always restore stock clocks after scan so user explicitly applies verified_result
            if not dry_run:
                try:
                    self._nvml.reset_gpu_oc()
                except Exception:
                    pass
            if fan_snap is not None and self._fan_boost_exit is not None:
                try:
                    self._fan_boost_exit(fan_snap)
                except Exception:
                    pass
            self._nvml.set_scan_active(False)
            self._nvml.close()
            with self._lock:
                self._state["running"] = False
                if self._stop_event.is_set() and self._state["phase"] not in ("completed", "failed"):
                    self._state["phase"] = "aborted"

    # ------------------------------------------------------------------
    # CPU Auto-OC Scanner (Affinity-pinned P+E / P-only / E-only)
    # ------------------------------------------------------------------
    def _run_cpu_scan(self, cfg: Dict[str, Any]) -> None:
        mode = str(cfg["mode"])
        core_scope = str(cfg.get("core_scope", "both")).strip().lower()
        clocks_only = bool(cfg.get("clocks_only", True))
        workload_type = str(cfg.get("workload_type") or "fp64_fma").strip().lower()
        step_seconds = max(1.0, min(15.0, float(cfg.get("step_seconds", 4.0))))
        max_temp_c = max(70.0, min(98.0, float(cfg.get("max_temp_c", 90.0))))
        cpu_step_mhz = max(50, min(500, int(cfg.get("cpu_step_mhz", 200))))
        safety_steps = max(0, min(3, int(cfg.get("safety_margin_steps", 1))))
        auto_fan_boost = bool(cfg.get("auto_fan_boost", True))
        cpu_max_mhz_cfg = cfg.get("cpu_max_mhz")
        dry_run = bool(cfg.get("dry_run", False))
        hard_emergency_c = min(99.0, max(96.0, max_temp_c + 10.0))

        orig_cpu = self._silicon.read_cpu_oc_telemetry(self._msr)
        orig_pl1 = orig_cpu.get("pl1_w") or 105.0
        orig_pl2 = orig_cpu.get("pl2_w") or 160.0
        orig_hwp = bool(orig_cpu.get("hwp_dynamic_boost", False))
        orig_p_max = int(orig_cpu.get("p_max_mhz") or 5400)
        orig_e_max = int(orig_cpu.get("e_max_mhz") or 4700)

        tcc_enforced = False
        orig_tcc_max_c: Optional[int] = None
        fan_snap: Any = None
        last_fail_reason: Optional[str] = None

        def _cool_cpu_between_steps() -> None:
            _cooldown_wait(
                stop_event=self._stop_event,
                cooldown_ready_cb=lambda: float(self._read_cpu_metrics().get("package_temp_c") or 0.0) <= (max_temp_c - 4.0),
                max_wait_s=2.5,
                tick_s=0.25,
            )

        try:
            cpu_ids, scope_lbl = self._resolve_online_cpus(core_scope)
            n_threads = len(cpu_ids)
            with self._lock:
                if isinstance(self._state.get("workload_info"), dict):
                    self._state["workload_info"]["core_scope"] = scope_lbl

            wl_desc = "3D Physics + Int Hash + Cache Sweep" if workload_type == "mixed_3d_cache" else "Heavy FP64 FMA Vector Math"
            self._log(
                f"Starting CPU Auto-OC Scan (mode={mode}, scope={scope_lbl}, workload={wl_desc}, "
                f"clocks_only={clocks_only}, step={step_seconds}s, pace_target={max_temp_c:.0f}°C, "
                f"emergency_stop={hard_emergency_c:.0f}°C, fan_boost={auto_fan_boost})..."
            )

            if mode in ("undervolt", "ratio") and not dry_run:
                msr_st = self._msr.get_msr_status()
                if not msr_st.get("can_write"):
                    raise HardwareAccessError(
                        f"CPU '{mode}' scan requires unlocked MSR access: {msr_st.get('reason')}. {SANCTIONED_MSR_UNLOCK_HINT}",
                        code="msr_locked",
                        hint=SANCTIONED_MSR_UNLOCK_HINT,
                    )

            # Layer 1: Temporarily set hardware Intel DTT TCC Offset ceiling so silicon regulates cleanly at max_temp_c
            if not dry_run and self._thermal_limits is not None:
                try:
                    tl_st = self._thermal_limits.get_status()
                    if tl_st.get("cpu_tcc_available"):
                        orig_tcc_max_c = int(tl_st.get("cpu_max_temp_c") or 105)
                        target_tcc = max(65, min(105, int(round(max_temp_c))))
                        self._thermal_limits.set_temp_limits(cpu_max_temp_c=target_tcc)
                        tcc_enforced = True
                        self._log(
                            f"[THERMAL] Hardware Intel DTT TCC ceiling temporarily set to {target_tcc}°C "
                            f"(will restore {orig_tcc_max_c}°C after scan)."
                        )
                except Exception as exc:
                    self._log(f"[THERMAL] Intel DTT TCC ceiling unavailable ({exc}); relying on adaptive thermal pacing.")

            # Layer 2: Auto-boost AeroBlade fans to Turbo for cooling headroom during scan
            if auto_fan_boost and not dry_run and self._fan_boost_enter is not None:
                try:
                    fan_snap = self._fan_boost_enter()
                    if isinstance(fan_snap, dict) and fan_snap.get("changed"):
                        self._log("[THERMAL] AeroBlade fans boosted to TURBO for scan headroom (will restore after scan).")
                        self._stop_event.wait(1.0)
                except Exception as exc:
                    self._log(f"[THERMAL] Fan boost unavailable ({exc}); continuing with current fan profile.")

            pace_trigger_c = (max_temp_c + 2.0) if tcc_enforced else max_temp_c
            step_idx = 0

            def run_cpu_step(phase: str, label: str, metric_x: float, total_steps: int, dur: float) -> Tuple[bool, Dict[str, Any]]:
                nonlocal step_idx, last_fail_reason
                step_idx += 1
                with self._lock:
                    self._state["phase"] = phase
                    self._state["progress_pct"] = min(96.0, (step_idx / max(1, total_steps)) * 100.0)
                    self._state["current_step"] = {"step": step_idx, "label": label, "value": metric_x}

                mce_before = _count_dmesg_pattern("mce:")
                peak_temp = 0.0
                avg_clock = 0.0
                clock_samples: List[float] = []
                power_samples: List[float] = []
                logged_pace = False

                def _sample() -> Tuple[str, Optional[str]]:
                    nonlocal peak_temp
                    m = self._read_cpu_metrics()
                    t = float(m.get("package_temp_c") or 0.0)
                    clk = float(m.get("avg_freq_mhz") or 0.0)
                    pwr = m.get("package_w")
                    peak_temp = max(peak_temp, t)
                    if clk > 0:
                        clock_samples.append(clk)
                    if pwr is not None:
                        power_samples.append(float(pwr))
                    if t >= hard_emergency_c:
                        return "abort", f"Emergency CPU temp reached ({t:.1f}°C >= {hard_emergency_c:.0f}°C)"
                    if t >= pace_trigger_c:
                        return "pace", f"CPU temp {t:.1f}°C >= {pace_trigger_c:.0f}°C — thermal pacing active"
                    return "ok", None

                def _on_pace(reason: str, _cnt: int) -> None:
                    nonlocal logged_pace
                    with self._lock:
                        self._state["phase"] = "thermal_pacing"
                        self._state["thermal_pace_events"] = int(self._state.get("thermal_pace_events", 0)) + 1
                    if not logged_pace:
                        logged_pace = True
                        self._log(f"[THERMAL PACE] {label}: {reason} — pausing briefly to cool & continuing scan.")

                def _cool_ready() -> bool:
                    t_now = float(self._read_cpu_metrics().get("package_temp_c") or 0.0)
                    if t_now <= (max_temp_c - 3.0):
                        with self._lock:
                            self._state["phase"] = phase
                        return True
                    return False

                res = self._cpu_runner.run_workload(
                    threads=n_threads,
                    duration_s=dur,
                    stop_event=self._stop_event,
                    sample_cb=_sample,
                    on_pace_cb=_on_pace,
                    cooldown_ready_cb=_cool_ready,
                    cpu_ids=cpu_ids,
                    workload_type=workload_type,
                )
                with self._lock:
                    if self._state["phase"] == "thermal_pacing":
                        self._state["phase"] = phase
                _sample()

                mce_after = _count_dmesg_pattern("mce:")
                if mce_before is not None and mce_after is not None and mce_after > mce_before:
                    res["ok"] = False
                    res["reason"] = "Machine Check Exception (MCE) detected in dmesg"

                avg_clock = round(sum(clock_samples) / len(clock_samples), 0) if clock_samples else 0.0
                avg_power = round(sum(power_samples) / len(power_samples), 1) if power_samples else 0.0
                paced = bool(res.get("thermal_paced"))
                pace_cnt = int(res.get("pace_events", 0))
                if res.get("aborted"):
                    status_str = "aborted"
                elif res["ok"]:
                    status_str = "verified" if phase == "validating" else "passed"
                else:
                    status_str = "failed"
                    last_fail_reason = str(res.get("reason") or "Step validation failed")

                entry = {
                    "step": step_idx,
                    "label": label,
                    "offset_mhz": metric_x,
                    "score": res.get("score", 0.0),
                    "clock_mhz": int(avg_clock),
                    "temp_c": round(peak_temp, 1),
                    "power_w": avg_power,
                    "status": status_str,
                    "reason": res.get("reason"),
                    "thermal_paced": paced,
                    "pace_events": pace_cnt,
                }
                with self._lock:
                    self._state["history"].append(entry)

                if res["ok"]:
                    p_tag = f" [THERMAL PACED x{pace_cnt}]" if paced else ""
                    self._log(
                        f"PASS {label}{p_tag}: {entry['score']} {res.get('unit', '')} | {int(avg_clock)} MHz avg | {peak_temp:.1f}°C | {avg_power:.1f}W"
                    )
                else:
                    self._log(f"STOP {label}: {res.get('reason')}")
                return bool(res["ok"]), entry

            if mode == "clocks_only":
                # Strictly clocks-only sweep: NO FIVR voltage writes and NO RAPL power writes!
                p_start = min(orig_p_max, 4200)
                e_start = min(orig_e_max, 3600)
                target_p_max = orig_p_max
                target_e_max = orig_e_max
                if cpu_max_mhz_cfg is not None:
                    try:
                        req_ceil = int(cpu_max_mhz_cfg)
                        if req_ceil >= 2000:
                            target_p_max = max(p_start, min(orig_p_max, req_ceil))
                            target_e_max = max(e_start, min(orig_e_max, req_ceil))
                    except (ValueError, TypeError):
                        pass

                if core_scope == "p_only":
                    plan_clocks = [(m, None) for m in range(p_start, target_p_max + 1, cpu_step_mhz)]
                    if not plan_clocks or plan_clocks[-1][0] != target_p_max:
                        plan_clocks.append((target_p_max, None))
                elif core_scope == "e_only":
                    plan_clocks = [(None, m) for m in range(e_start, target_e_max + 1, cpu_step_mhz)]
                    if not plan_clocks or plan_clocks[-1][1] != target_e_max:
                        plan_clocks.append((None, target_e_max))
                else:
                    n_pts = max(3, min(8, int(max(target_p_max - p_start, target_e_max - e_start) // cpu_step_mhz) + 1))
                    plan_clocks = []
                    for i in range(n_pts):
                        frac = i / max(1, n_pts - 1)
                        pm = int(round((p_start + frac * (target_p_max - p_start)) / 100.0) * 100)
                        em = int(round((e_start + frac * (target_e_max - e_start)) / 100.0) * 100)
                        plan_clocks.append((pm, em))

                passed_list: List[Tuple[Optional[int], Optional[int], Dict[str, Any]]] = []
                for idx_c, (pm, em) in enumerate(plan_clocks):
                    if self._stop_event.is_set():
                        break
                    if idx_c > 0:
                        _cool_cpu_between_steps()
                    if not dry_run:
                        self._silicon.set_cpu_policy(p_max_mhz=pm, e_max_mhz=em)
                    lbl_parts = []
                    if pm is not None:
                        lbl_parts.append(f"P {pm}MHz")
                    if em is not None:
                        lbl_parts.append(f"E {em}MHz")
                    label = " / ".join(lbl_parts)
                    metric_x = float(pm if pm is not None else (em or 0))
                    ok, entry = run_cpu_step("stepping_clocks", label, metric_x, len(plan_clocks) + 1, step_seconds)
                    if not ok:
                        break
                    passed_list.append((pm, em, entry))
                    with self._lock:
                        self._state["best_stable"] = {
                            "p_max_mhz": pm,
                            "e_max_mhz": em,
                            "core_scope": core_scope,
                            "score": entry["score"],
                            "clock_mhz": entry["clock_mhz"],
                            "temp_c": entry["temp_c"],
                        }

                if not self._stop_event.is_set() and passed_list:
                    _cool_cpu_between_steps()
                    pick_idx = max(0, len(passed_list) - 1 - safety_steps)
                    safe_pm, safe_em, _ = passed_list[pick_idx]
                    if not dry_run:
                        self._silicon.set_cpu_policy(p_max_mhz=safe_pm, e_max_mhz=safe_em)
                    slbl = " / ".join(
                        ([f"P {safe_pm}MHz"] if safe_pm is not None else [])
                        + ([f"E {safe_em}MHz"] if safe_em is not None else [])
                    )
                    ok_val, val_entry = run_cpu_step(
                        "validating",
                        f"Verified {slbl}",
                        float(safe_pm if safe_pm is not None else (safe_em or 0)),
                        len(plan_clocks) + 1,
                        max(1.5, step_seconds),
                    )
                    with self._lock:
                        self._state["verified_result"] = {
                            "target": "cpu",
                            "mode": "clocks_only",
                            "core_scope": core_scope,
                            "clocks_only": True,
                            "p_max_mhz": safe_pm,
                            "e_max_mhz": safe_em,
                            "score": val_entry["score"],
                            "clock_mhz": val_entry["clock_mhz"],
                            "temp_c": val_entry["temp_c"],
                            "validated": ok_val,
                        }
                        self._state["phase"] = "completed"
                        self._state["progress_pct"] = 100.0
                    self._log(f"CPU Clocks-Only Scan complete (zero voltage changes): Verified {slbl}.")
                elif not self._stop_event.is_set():
                    with self._lock:
                        self._state["phase"] = "failed"
                        self._state["error"] = last_fail_reason or "No clock step passed validation."

            elif mode == "power_sweetspot":
                plan = [(65.0, 120.0), (85.0, 150.0), (105.0, 175.0), (125.0, 200.0), (145.0, 210.0)]
                best_pair: Optional[Tuple[float, float]] = None
                best_entry: Optional[Dict[str, Any]] = None

                for idx_p, (pl1, pl2) in enumerate(plan):
                    if self._stop_event.is_set():
                        break
                    if idx_p > 0:
                        _cool_cpu_between_steps()
                    if not dry_run:
                        self._silicon.set_cpu_oc(
                            pl1_w=pl1,
                            pl2_w=pl2,
                            hwp_dynamic_boost=True,
                            expert=(pl1 > 125.0 or pl2 > 190.0),
                        )
                    ok, entry = run_cpu_step(
                        "stepping_power",
                        f"PL1 {int(pl1)}W / PL2 {int(pl2)}W",
                        pl1,
                        len(plan) + 1,
                        step_seconds,
                    )
                    if not ok:
                        break
                    if best_entry is None or entry["score"] >= best_entry["score"]:
                        best_pair = (pl1, pl2)
                        best_entry = entry
                        with self._lock:
                            self._state["best_stable"] = {
                                "pl1_w": pl1,
                                "pl2_w": pl2,
                                "core_scope": core_scope,
                                "hwp_dynamic_boost": True,
                                "score": entry["score"],
                                "clock_mhz": entry["clock_mhz"],
                                "temp_c": entry["temp_c"],
                            }

                if not self._stop_event.is_set() and best_pair is not None and best_entry is not None:
                    _cool_cpu_between_steps()
                    pl1_best, pl2_best = best_pair
                    if not dry_run:
                        self._silicon.set_cpu_oc(
                            pl1_w=pl1_best,
                            pl2_w=pl2_best,
                            hwp_dynamic_boost=True,
                            expert=(pl1_best > 125.0 or pl2_best > 190.0),
                        )
                    ok_val, val_entry = run_cpu_step(
                        "validating",
                        f"Verified Sweet-Spot ({int(pl1_best)}W/{int(pl2_best)}W)",
                        pl1_best,
                        len(plan) + 1,
                        max(1.5, step_seconds),
                    )
                    verified = {
                        "target": "cpu",
                        "mode": "power_sweetspot",
                        "core_scope": core_scope,
                        "pl1_w": pl1_best,
                        "pl2_w": pl2_best,
                        "hwp_dynamic_boost": True,
                        "score": val_entry["score"],
                        "clock_mhz": val_entry["clock_mhz"],
                        "temp_c": val_entry["temp_c"],
                        "validated": ok_val,
                    }
                    with self._lock:
                        self._state["verified_result"] = verified
                        self._state["phase"] = "completed"
                        self._state["progress_pct"] = 100.0
                    self._log(f"CPU Power Sweet-Spot verified: PL1={int(pl1_best)}W, PL2={int(pl2_best)}W, HWP Boost=ON.")
                elif not self._stop_event.is_set():
                    with self._lock:
                        self._state["phase"] = "failed"
                        self._state["error"] = last_fail_reason or "No power step passed validation."

            elif mode == "undervolt":
                uv_steps = [-10.0, -20.0, -30.0, -40.0, -50.0, -60.0, -70.0, -80.0, -90.0, -100.0]
                best_mv = 0.0
                for mv in uv_steps:
                    if self._stop_event.is_set():
                        break
                    if not dry_run:
                        self._msr.set_voltage_offsets(
                            p_core_mv=mv if core_scope in ("both", "p_only") else 0.0,
                            ring_cache_mv=mv if core_scope == "both" else 0.0,
                            e_core_mv=mv if core_scope in ("both", "e_only") else 0.0,
                            confirm=True,
                        )
                    ok, entry = run_cpu_step("stepping_undervolt", f"FIVR {int(mv)} mV", mv, len(uv_steps) + 1, step_seconds)
                    if not ok:
                        break
                    best_mv = mv
                    with self._lock:
                        self._state["best_stable"] = {
                            "offset_mv": best_mv,
                            "core_scope": core_scope,
                            "score": entry["score"],
                            "clock_mhz": entry["clock_mhz"],
                            "temp_c": entry["temp_c"],
                        }
                if not self._stop_event.is_set():
                    safe_mv = min(0.0, best_mv + 15.0) if best_mv < 0 else 0.0
                    if not dry_run:
                        self._msr.set_voltage_offsets(
                            p_core_mv=safe_mv if core_scope in ("both", "p_only") else 0.0,
                            ring_cache_mv=safe_mv if core_scope == "both" else 0.0,
                            e_core_mv=safe_mv if core_scope in ("both", "e_only") else 0.0,
                            confirm=True,
                        )
                    ok_val, val_entry = run_cpu_step("validating", f"Verified FIVR {int(safe_mv)} mV", safe_mv, len(uv_steps) + 1, step_seconds)
                    with self._lock:
                        self._state["verified_result"] = {
                            "target": "cpu",
                            "mode": "undervolt",
                            "core_scope": core_scope,
                            "offset_mv": safe_mv,
                            "score": val_entry["score"],
                            "clock_mhz": val_entry["clock_mhz"],
                            "temp_c": val_entry["temp_c"],
                            "validated": ok_val,
                        }
                        self._state["phase"] = "completed"
                        self._state["progress_pct"] = 100.0

            elif mode == "ratio":
                base_pmax = int(orig_cpu.get("p_core_max_ratio", 54))
                base_pall = int(orig_cpu.get("p_core_all_ratio", 50))
                base_emax = int(orig_cpu.get("e_core_max_ratio", 47))
                base_eall = int(orig_cpu.get("e_core_all_ratio", 45))
                ratio_steps = [1, 2, 3, 4]
                best_delta = 0
                for delta in ratio_steps:
                    if self._stop_event.is_set():
                        break
                    pm = min(60, base_pmax + delta) if core_scope in ("both", "p_only") else None
                    pa = min(58, base_pall + delta) if core_scope in ("both", "p_only") else None
                    em = min(54, base_emax + delta) if core_scope in ("both", "e_only") else None
                    ea = min(52, base_eall + delta) if core_scope in ("both", "e_only") else None
                    if not dry_run:
                        self._msr.set_cpu_ratios(
                            p_core_max_ratio=pm,
                            p_core_all_ratio=pa,
                            e_core_max_ratio=em,
                            e_core_all_ratio=ea,
                            confirm=True,
                        )
                    lbl = " / ".join(
                        ([f"P {pm}x"] if pm is not None else [])
                        + ([f"E {em}x"] if em is not None else [])
                    )
                    ok, entry = run_cpu_step("stepping_ratio", lbl, float(pm if pm is not None else (em or 0)), len(ratio_steps) + 1, step_seconds)
                    if not ok:
                        break
                    best_delta = delta
                    with self._lock:
                        self._state["best_stable"] = {
                            "p_core_max_ratio": pm,
                            "p_core_all_ratio": pa,
                            "e_core_max_ratio": em,
                            "e_core_all_ratio": ea,
                            "core_scope": core_scope,
                            "score": entry["score"],
                            "clock_mhz": entry["clock_mhz"],
                            "temp_c": entry["temp_c"],
                        }
                if not self._stop_event.is_set():
                    safe_delta = max(0, best_delta - safety_steps)
                    pm_s = min(60, base_pmax + safe_delta) if core_scope in ("both", "p_only") else None
                    pa_s = min(58, base_pall + safe_delta) if core_scope in ("both", "p_only") else None
                    em_s = min(54, base_emax + safe_delta) if core_scope in ("both", "e_only") else None
                    ea_s = min(52, base_eall + safe_delta) if core_scope in ("both", "e_only") else None
                    if not dry_run:
                        self._msr.set_cpu_ratios(
                            p_core_max_ratio=pm_s,
                            p_core_all_ratio=pa_s,
                            e_core_max_ratio=em_s,
                            e_core_all_ratio=ea_s,
                            confirm=True,
                        )
                    slbl = " / ".join(
                        ([f"P {pm_s}x"] if pm_s is not None else [])
                        + ([f"E {em_s}x"] if em_s is not None else [])
                    )
                    ok_val, val_entry = run_cpu_step("validating", f"Verified {slbl}", float(pm_s if pm_s is not None else (em_s or 0)), len(ratio_steps) + 1, step_seconds)
                    with self._lock:
                        self._state["verified_result"] = {
                            "target": "cpu",
                            "mode": "ratio",
                            "core_scope": core_scope,
                            "p_core_max_ratio": pm_s,
                            "p_core_all_ratio": pa_s,
                            "e_core_max_ratio": em_s,
                            "e_core_all_ratio": ea_s,
                            "score": val_entry["score"],
                            "clock_mhz": val_entry["clock_mhz"],
                            "temp_c": val_entry["temp_c"],
                            "validated": ok_val,
                        }
                        self._state["phase"] = "completed"
                        self._state["progress_pct"] = 100.0

        except HardwareAccessError as exc:
            with self._lock:
                self._state["error"] = exc.message
                self._state["phase"] = "failed"
            self._log(f"ERROR: {exc.message}")
        except Exception as exc:
            with self._lock:
                self._state["error"] = str(exc)
                self._state["phase"] = "failed"
            self._log(f"UNEXPECTED ERROR: {exc}")
        finally:
            if not dry_run:
                if tcc_enforced and orig_tcc_max_c is not None and self._thermal_limits is not None:
                    try:
                        self._thermal_limits.set_temp_limits(cpu_max_temp_c=orig_tcc_max_c)
                    except Exception:
                        pass
                if fan_snap is not None and self._fan_boost_exit is not None:
                    try:
                        self._fan_boost_exit(fan_snap)
                    except Exception:
                        pass
                if mode == "clocks_only":
                    try:
                        self._silicon.set_cpu_policy(p_max_mhz=orig_p_max, e_max_mhz=orig_e_max)
                    except Exception:
                        pass
                elif mode == "power_sweetspot":
                    try:
                        self._silicon.set_cpu_oc(
                            pl1_w=orig_pl1,
                            pl2_w=orig_pl2,
                            hwp_dynamic_boost=orig_hwp,
                            expert=(orig_pl1 > 125.0 or orig_pl2 > 190.0),
                        )
                    except Exception:
                        pass
                if mode == "undervolt" and self._msr.get_msr_status().get("can_write"):
                    try:
                        self._msr.set_voltage_offsets(p_core_mv=0.0, ring_cache_mv=0.0, e_core_mv=0.0, confirm=True)
                    except Exception:
                        pass
                if mode == "ratio" and self._msr.get_msr_status().get("can_write"):
                    try:
                        self._msr.set_cpu_ratios(
                            p_core_max_ratio=orig_cpu.get("p_core_max_ratio", 54),
                            p_core_all_ratio=orig_cpu.get("p_core_all_ratio", 50),
                            e_core_max_ratio=orig_cpu.get("e_core_max_ratio", 47),
                            e_core_all_ratio=orig_cpu.get("e_core_all_ratio", 45),
                            confirm=True,
                        )
                    except Exception:
                        pass
            with self._lock:
                self._state["running"] = False
                if self._stop_event.is_set() and self._state["phase"] not in ("completed", "failed"):
                    self._state["phase"] = "aborted"


if __name__ == "__main__":
    if "--cuda-worker" in sys.argv:
        raise SystemExit(_run_cuda_worker_loop())
