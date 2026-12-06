"""Where the ONNX models (embedder, cross-encoder) run: GPU when it works, CPU otherwise.

    device="auto"  CUDA if onnxruntime-gpu is installed and a session starts on it; else CPU
    device="cuda"  CUDA or an error (for benchmarks: never silently measure the CPU)
    device="cpu"   CPU only (CI, machines without a GPU, reproducing CPU numbers)

The default comes from REGINTEL_DEVICE, else "auto". The plain `onnxruntime` wheel has no
CUDA provider, so `auto` is CPU there with no extra setup; `onnxruntime-gpu` also ships the
CPU provider, so the fallback needs no second install. GPU and CPU scores agree to about
1e-4, which can reorder near-ties: the device a run used is recorded with its results.
"""

from __future__ import annotations

import os
from collections.abc import Callable

CPU = ["CPUExecutionProvider"]
CUDA = ["CUDAExecutionProvider", "CPUExecutionProvider"]
DEVICES = ("auto", "cpu", "cuda")


def default_device() -> str:
    d = os.environ.get("REGINTEL_DEVICE", "auto").lower()
    if d not in DEVICES:
        raise ValueError(f"REGINTEL_DEVICE must be one of {DEVICES}, got {d!r}")
    return d


def cpu_threads() -> int:
    """Threads for each ONNX session: REGINTEL_THREADS if set, else the CPUs this process may really use.

    Left to itself, onnxruntime sizes its pool to the host's physical cores. In a container limited to 2 vCPUs
    on a large host, that pool oversubscribes the 2 CPUs: measured on 2 pinned cores, retrieval took 11-23 s
    (spikes to 53 s) with the default pool and 7-9 s with 2 threads. The limit is the smallest of the cgroup
    CPU quota (Linux containers, Cloud Run), the CPU affinity and the CPU count.
    """
    if (env := os.environ.get("REGINTEL_THREADS", "").strip()) and int(env) > 0:
        return int(env)
    limits = [os.cpu_count() or 1]
    if hasattr(os, "sched_getaffinity"):
        limits.append(len(os.sched_getaffinity(0)))
    try:  # cgroup v2: "max 100000" (no limit) or "200000 100000" (2 CPUs)
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()[:2]
        if quota != "max":
            limits.append(max(1, -(-int(quota) // int(period))))
    except (OSError, ValueError):
        pass
    return max(1, min(limits))


def cuda_available() -> bool:
    try:
        import onnxruntime as ort
    except ImportError:
        return False
    if "CUDAExecutionProvider" not in ort.get_available_providers():
        return False
    if hasattr(ort, "preload_dlls"):  # onnxruntime-gpu >= 1.21: load CUDA/cuDNN from the nvidia-* wheels
        try:
            ort.preload_dlls()
        except Exception:  # noqa: BLE001 - any failure here just means "no usable GPU"
            return False
    return True


def load_on_device[T](make: Callable[[list[str]], T], session_providers: Callable[[T], list[str]],
                   device: str | None = None) -> tuple[T, str]:
    """Build a model with `make(providers)`; return it and the device it really runs on.

    onnxruntime quietly drops to CPU when a CUDA session cannot start, so the providers the
    session reports are checked, not the ones that were asked for.
    """
    device = (device or default_device()).lower()
    if device not in DEVICES:
        raise ValueError(f"device must be one of {DEVICES}, got {device!r}")
    if device == "cpu":
        return make(CPU), "cpu"
    if not cuda_available():
        if device == "cuda":
            raise RuntimeError("device='cuda' but no CUDA provider: pip install 'onnxruntime-gpu[cuda,cudnn]'")
        return make(CPU), "cpu"
    try:
        model = make(CUDA)
        on_gpu = session_providers(model)[:1] == ["CUDAExecutionProvider"]
    except Exception:
        if device == "cuda":
            raise
        return make(CPU), "cpu"
    if not on_gpu:
        if device == "cuda":
            raise RuntimeError("CUDA session did not start; onnxruntime fell back to CPU")
        return model, "cpu"
    return model, "cuda"


def fastembed_session_providers(model) -> list[str]:
    """The providers of the onnxruntime session inside a fastembed model (empty if not reachable)."""
    inner = getattr(model, "model", None)
    sess = getattr(inner, "model", None)
    get = getattr(sess, "get_providers", None)
    return list(get()) if get else []
