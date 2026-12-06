"""Latency controls: ONNX thread count, the rule-pool cap, and per-stage timings on every answer."""

from datetime import date

import answer.pipeline as pl
from retrieval import device
from tests.test_rule_completion import _Comments, _service


def test_threads_come_from_the_environment_when_set(monkeypatch):
    monkeypatch.setenv("REGINTEL_THREADS", "3")
    assert device.cpu_threads() == 3


def test_threads_follow_the_container_cpu_quota(monkeypatch):
    # Cloud Run: the host may have dozens of cores; the cgroup quota says 2 CPUs.
    monkeypatch.delenv("REGINTEL_THREADS", raising=False)
    monkeypatch.setattr(device.os, "cpu_count", lambda: 64)
    real_open = open

    def fake_open(path, *a, **k):
        if path == "/sys/fs/cgroup/cpu.max":
            from io import StringIO
            return StringIO("200000 100000\n")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    if hasattr(device.os, "sched_getaffinity"):
        monkeypatch.setattr(device.os, "sched_getaffinity", lambda pid: set(range(64)))
    assert device.cpu_threads() == 2


def test_no_quota_means_the_cpu_count(monkeypatch):
    monkeypatch.delenv("REGINTEL_THREADS", raising=False)
    monkeypatch.setattr(device.os, "cpu_count", lambda: 4)
    if hasattr(device.os, "sched_getaffinity"):
        monkeypatch.setattr(device.os, "sched_getaffinity", lambda pid: set(range(4)))
    assert device.cpu_threads() <= 4


class _CountingEncoder:
    def __init__(self):
        self.scored = 0

    def score(self, query, passages):
        self.scored += len(passages)
        return [1.0 if "timeshare" in p else 0.0 for p in passages]


def test_rule_pool_is_capped(monkeypatch):
    retriever = _Comments(["Comment 19(f)(2)(i)-1"])
    retriever.encoder = enc = _CountingEncoder()
    svc = _service(retriever)
    from retrieval.entitlements import build_filter
    monkeypatch.setattr(pl, "RULES_POOL", 1)
    svc.passages("when must the consumer receive the Closing Disclosure", build_filter("public", date(2024, 6, 1)))
    assert enc.scored == 1


def test_every_answer_reports_time_per_stage():
    svc = _service(_Comments(["Comment 19(f)(2)(i)-1"], phrase="timeshare"))
    a = svc.ask("when must the consumer receive the Closing Disclosure", date(2024, 6, 1))
    assert {"retrieval", "history", "writer", "check"} <= set(a.timings)
    assert all(v >= 0 for v in a.timings.values())
    assert sum(a.timings.values()) <= a.latency_ms + 1
    assert "timings" in a.to_dict()
