"""GPU when it works, CPU otherwise, and never a silent CPU run when the GPU was required."""

import pytest

from retrieval import device as dev
from retrieval.device import CPU, CUDA, load_on_device


class FakeModel:
    def __init__(self, providers, actually=None):
        self.asked = providers
        self.running = actually if actually is not None else providers


def _maker(fail_on_cuda=False, silent_cpu=False):
    calls = []

    def make(providers):
        calls.append(providers)
        if providers == CUDA and fail_on_cuda:
            raise RuntimeError("cudnn64_9.dll not found")
        return FakeModel(providers, CPU if (providers == CUDA and silent_cpu) else None)

    return make, calls


def _providers(m):
    return m.running


@pytest.fixture
def gpu(monkeypatch):
    def set_available(yes):
        monkeypatch.setattr(dev, "cuda_available", lambda: yes)
    return set_available


def test_cpu_is_cpu_even_with_a_gpu(gpu):
    gpu(True)
    make, calls = _maker()
    assert load_on_device(make, _providers, "cpu")[1] == "cpu" and calls == [CPU]


def test_auto_uses_the_gpu_when_it_works(gpu):
    gpu(True)
    make, calls = _maker()
    model, where = load_on_device(make, _providers, "auto")
    assert where == "cuda" and calls == [CUDA]


def test_auto_falls_back_to_cpu_without_a_cuda_provider(gpu):
    gpu(False)
    make, calls = _maker()
    assert load_on_device(make, _providers, "auto")[1] == "cpu" and calls == [CPU]


def test_auto_falls_back_to_cpu_when_the_cuda_session_fails(gpu):
    gpu(True)
    make, calls = _maker(fail_on_cuda=True)
    assert load_on_device(make, _providers, "auto")[1] == "cpu" and calls == [CUDA, CPU]


def test_auto_reports_cpu_when_onnxruntime_silently_drops_cuda(gpu):
    gpu(True)
    make, _ = _maker(silent_cpu=True)
    assert load_on_device(make, _providers, "auto")[1] == "cpu"  # the session's providers decide, not the request


@pytest.mark.parametrize("kw", [{}, {"fail_on_cuda": True}, {"silent_cpu": True}])
def test_cuda_required_never_runs_on_cpu(gpu, kw):
    gpu(not kw == {})  # no provider at all, a failing session, or a silent CPU fallback
    make, _ = _maker(**kw)
    with pytest.raises(RuntimeError):
        load_on_device(make, _providers, "cuda")


def test_env_var_sets_the_default(gpu, monkeypatch):
    gpu(True)
    make, calls = _maker()
    monkeypatch.setenv("REGINTEL_DEVICE", "cpu")
    assert load_on_device(make, _providers)[1] == "cpu" and calls == [CPU]
    monkeypatch.setenv("REGINTEL_DEVICE", "tpu")
    with pytest.raises(ValueError):
        load_on_device(make, _providers)


def test_cuda_available_is_false_without_onnxruntime_gpu(monkeypatch):
    ort = pytest.importorskip("onnxruntime")  # CI installs only [dev]; the logic above still runs there
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    assert dev.cuda_available() is False
