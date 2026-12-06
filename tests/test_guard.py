"""Public-deployment limits (api/guard.py): rate limits per visitor, a daily LLM budget, headers, client address."""

from datetime import date

from fastapi.testclient import TestClient

from answer.explain import ContextExplainer
from answer.llm import ExtractiveAnswerer
from answer.pipeline import AnswerService
from api.app import create_app
from api.guard import Budgeted, DailyBudget, RateLimiter, client_ip
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever
from tests.test_answer_e2e import ScriptedAnswerer

Q = {"question": "What debt-to-income ratio limit applies to a qualified mortgage?", "as_of": "2019-06-01",
     "role": "public"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class AllSupported:
    mode = "test checker"

    def judge(self, question, items):
        return [{"index": it["index"], "supported": True, "reason": "ok"} for it in items]


def service(llm=True):
    corpus = smoke_corpus()
    if not llm:
        return AnswerService(BM25Retriever(corpus), ScriptedAnswerer())
    return AnswerService(BM25Retriever(corpus), Budgeted(ScriptedAnswerer()), explainer=Budgeted(ContextExplainer()),
                         verifier=Budgeted(AllSupported()), fallback_answerer=ExtractiveAnswerer(min_score=-99),
                         fallback_explainer=ContextExplainer())


def test_rate_limit_per_minute_then_per_day():
    clock = Clock()
    lim = RateLimiter(per_minute=2, per_day=3, clock=clock)
    assert lim.check("a") == 0 and lim.check("a") == 0
    assert 0 < lim.check("a") <= 61  # third in the same minute
    assert lim.check("b") == 0  # other visitors are not affected
    clock.t += 61
    assert lim.check("a") == 0  # a new minute
    clock.t += 61
    assert lim.check("a") > 3600  # but the day's 3 are used
    clock.t += 86400
    assert lim.check("a") == 0


def test_daily_budget_resets_with_the_date():
    day = [date(2026, 12, 5)]
    b = DailyBudget(limit=2, today=lambda: day[0])
    assert b.take() and b.take() and not b.take() and b.left() == 0
    day[0] = date(2026, 12, 6)
    assert b.left() == 2 and b.take()
    assert DailyBudget(limit=0).take()  # 0 = no budget limit


def test_client_ip_takes_the_proxy_entry_not_a_forged_one():
    h = {"x-forwarded-for": "6.6.6.6, 203.0.113.9"}  # the client forged the first entry; the proxy added the last
    assert client_ip(h, "10.0.0.1", hops=1) == "203.0.113.9"
    assert client_ip(h, "10.0.0.1", hops=0) == "10.0.0.1"
    assert client_ip({}, "10.0.0.1", hops=1) == "10.0.0.1"


def test_api_returns_429_with_retry_after():
    client = TestClient(create_app(service(llm=False), limiter=RateLimiter(per_minute=2, per_day=100)))
    assert [client.post("/api/ask", json=Q).status_code for _ in range(2)] == [200, 200]
    r = client.post("/api/ask", json=Q)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0 and "Try again" in r.json()["detail"]


def test_over_budget_answers_without_the_llm_and_says_why():
    client = TestClient(create_app(service(), limiter=RateLimiter(0, 0), budget=DailyBudget(limit=1)))
    first = client.post("/api/ask", json=Q).json()
    assert first["mode"] == "scripted" and not first["notice"]
    second = client.post("/api/ask", json=Q).json()
    assert second["mode"].startswith("extractive") and "daily LLM budget" in second["notice"]
    assert client.get("/api/health").json()["llm_questions_left_today"] == 0


def test_security_headers_on_every_response():
    r = TestClient(create_app(service(llm=False))).get("/")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
