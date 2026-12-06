"""Limits for a public deployment: per-visitor rate limits and a daily LLM budget for the whole site.

Anyone on the internet can send questions, and each one costs LLM calls. Two limits, both in memory (per
instance; the Cloud Run service runs with max one instance, so they hold site-wide):

  RateLimiter   per client IP: REGINTEL_RATE_PER_MINUTE (default 6) and REGINTEL_RATE_PER_DAY (default 60)
                questions. Over the limit -> HTTP 429 with Retry-After.
  DailyBudget   REGINTEL_LLM_DAILY_BUDGET questions a day (default 300) may use the LLM, for everyone together.
                After that the site keeps answering in the no-LLM mode, with a notice, until midnight UTC.

The budget is enforced by wrapping the writer, explainer and checker in Budgeted: when the current request is
over budget it raises WriterUnavailable, so the answer service's existing fallback (extractive answer, context
summary, notice) takes over. 0 disables a limit.
"""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from contextvars import ContextVar
from datetime import UTC, datetime

from answer.llm import WriterUnavailable

over_budget: ContextVar[bool] = ContextVar("over_budget", default=False)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def client_ip(headers, peer: str | None, hops: int | None = None) -> str:
    """The client's address. Behind a proxy (Cloud Run) it is in X-Forwarded-For, `hops` entries from the right:
    entries further left were supplied by the client and can be forged. REGINTEL_PROXY_HOPS=0 ignores the header."""
    hops = _env_int("REGINTEL_PROXY_HOPS", 1) if hops is None else hops
    xff = headers.get("x-forwarded-for", "")
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    if hops > 0 and len(parts) >= hops:
        return parts[-hops]
    return peer or "unknown"


class RateLimiter:
    def __init__(self, per_minute: int | None = None, per_day: int | None = None, clock=time.monotonic):
        self.per_minute = _env_int("REGINTEL_RATE_PER_MINUTE", 6) if per_minute is None else per_minute
        self.per_day = _env_int("REGINTEL_RATE_PER_DAY", 60) if per_day is None else per_day
        self.clock = clock
        self.seen: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str) -> int:
        """0 if this request may go ahead (and counts it), else seconds to wait."""
        now = self.clock()
        with self.lock:
            q = self.seen[key]
            while q and now - q[0] >= 86400:
                q.popleft()
            if self.per_day and len(q) >= self.per_day:
                return int(86400 - (now - q[0])) + 1
            recent = [t for t in q if now - t < 60]
            if self.per_minute and len(recent) >= self.per_minute:
                return int(60 - (now - recent[0])) + 1
            q.append(now)
            if len(self.seen) > 50_000:  # bound memory: forget visitors with nothing in the last day
                for k in [k for k, v in self.seen.items() if not v]:
                    del self.seen[k]
            return 0


class DailyBudget:
    def __init__(self, limit: int | None = None, today=lambda: datetime.now(UTC).date()):
        self.limit = _env_int("REGINTEL_LLM_DAILY_BUDGET", 300) if limit is None else limit
        self.today = today
        self.day, self.used = today(), 0
        self.lock = threading.Lock()

    def take(self) -> bool:
        """True if one more question may use the LLM today (and counts it)."""
        with self.lock:
            if self.today() != self.day:
                self.day, self.used = self.today(), 0
            if self.limit and self.used >= self.limit:
                return False
            self.used += 1
            return True

    def left(self) -> int | None:
        with self.lock:
            return None if not self.limit else max(0, self.limit - (0 if self.today() != self.day else self.used))


class Budgeted:
    """An LLM writer, explainer or checker that steps aside when the current request is over the daily budget."""

    REASON = "the site's daily LLM budget is used up; it resets at midnight UTC"

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):  # mode, provider, model, models ...
        return getattr(self.inner, name)

    def _gate(self):
        if over_budget.get():
            raise WriterUnavailable(self.REASON)

    def draft(self, *a, **kw):
        self._gate()
        return self.inner.draft(*a, **kw)

    def explain(self, *a, **kw):
        self._gate()
        return self.inner.explain(*a, **kw)

    def judge(self, *a, **kw):
        self._gate()
        return self.inner.judge(*a, **kw)
