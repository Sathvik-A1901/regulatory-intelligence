"""End to end: HTTP request -> entitlements + as-of retrieval -> draft -> citation check -> JSON.

Runs on the smoke corpus (real 1026.43 text in its 2019 and 2021 versions, plus 1026.19) with BM25 and a
scripted answer writer, so it needs no models and no API key. The Claude writer is exercised through the
real SDK against a mock HTTP transport.
"""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from answer.llm import ClaudeAnswerer, Draft, ExtractiveAnswerer, SourceText
from answer.pipeline import AnswerService, source_url
from api.app import create_app
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever


class ScriptedAnswerer:
    """Cites the top source, abstains on out-of-corpus questions, or cites a source it was never sent."""

    mode = "scripted"

    def __init__(self, behaviour="cite"):
        self.behaviour = behaviour
        self.seen: list[SourceText] = []
        self.history: list[SourceText] = []

    def draft(self, question, as_of, sources, history=None):
        self.seen, self.history = sources, history or []
        if "deposit insurance" in question.lower():
            return Draft(answer="", abstain=True, abstain_reason="FDIC rules (12 CFR Part 330) are not in the corpus.")
        if self.behaviour == "hallucinate":
            return Draft(answer="The limit is 50 percent [S99].", citations=["S99"])
        prev = [h for h in self.history if h.of == "S1"][:1]
        if self.behaviour == "mixed-up":  # cites an in-force passage as 'previously', and a P# it was not sent
            return Draft(answer="Rule [S1] [P1]", citations=["S1", "P1"], previously="Before, it was X [S1] [P9].",
                         previous_citations=["S1", "P9"])
        return Draft(answer=f"Per {sources[0].citation}: {sources[0].text[:80]} [S1]", citations=["S1"],
                     previously=f"Before {prev[0].valid_to}: {prev[0].text[:60]} [{prev[0].id}]" if prev else "",
                     previous_citations=[prev[0].id] if prev else [])


@pytest.fixture(scope="module")
def corpus():
    return smoke_corpus()


def client_for(corpus, answerer) -> TestClient:
    return TestClient(create_app(AnswerService(BM25Retriever(corpus), answerer, k=5)))


def test_answer_cites_the_version_in_force_on_the_date(corpus):
    q = {"question": "What limit does the general qualified mortgage definition put on the debt-to-income ratio?"}
    seen = {}
    for on in ("2019-06-01", "2023-06-01"):
        a = ScriptedAnswerer()
        body = client_for(corpus, a).post("/api/ask", json={**q, "as_of": on}).json()
        d = date.fromisoformat(on)
        assert not body["abstained"] and body["citations"][0]["id"] == "S1"
        for s in a.seen:  # everything the writer was shown was in force on the asked date
            assert s.valid_from <= d and (s.valid_to is None or d < s.valid_to)
        for cite in body["citations"]:
            assert cite["url"].startswith(f"https://www.ecfr.gov/on/{on}/title-12/")
        seen[on] = " ".join(s.text for s in a.seen)
    assert "43 percent" in seen["2019-06-01"]        # the old DTI cap is retrieved for 2019
    assert "43 percent" not in seen["2023-06-01"]    # and never for 2023, when the pricing test applies


def test_out_of_corpus_question_is_an_abstention(corpus):
    r = client_for(corpus, ScriptedAnswerer()).post(
        "/api/ask", json={"question": "What is the standard deposit insurance amount?", "as_of": "2024-06-01"})
    body = r.json()
    assert r.status_code == 200 and body["abstained"] and body["citations"] == []
    assert "330" in body["abstain_reason"]


def test_citation_to_a_source_never_sent_is_dropped_and_the_answer_withheld(corpus):
    body = client_for(corpus, ScriptedAnswerer("hallucinate")).post(
        "/api/ask", json={"question": "debt-to-income ratio limit", "as_of": "2019-06-01"}).json()
    assert body["abstained"] and body["dropped_citations"] == ["S99"] and body["answer"] == ""


def test_before_the_corpus_window_abstains_without_retrieval(corpus):
    a = ScriptedAnswerer()
    body = client_for(corpus, a).post("/api/ask",
                                      json={"question": "Loan Estimate timing", "as_of": "2015-01-01"}).json()
    assert body["abstained"] and "2017-01-03" in body["abstain_reason"] and a.seen == []


@pytest.mark.parametrize("payload,why", [
    ({"question": "Loan Estimate timing", "as_of": "2999-01-01"}, "future"),
    ({"question": "  ", "as_of": "2024-06-01"}, "empty"),
    ({"question": "Loan Estimate timing", "as_of": "not-a-date"}, "date"),
    ({"question": "Loan Estimate timing", "as_of": "2024-06-01", "role": "admin"}, "role"),
])
def test_bad_requests_are_rejected(corpus, payload, why):
    assert client_for(corpus, ScriptedAnswerer()).post("/api/ask", json=payload).status_code == 422, why


def test_ui_and_health(corpus):
    c = client_for(corpus, ExtractiveAnswerer())
    page = c.get("/").text
    assert "<form" in page and "/api/ask" in page
    assert "In effect on" in page and "Previously" in page and "How the cited text changed" in page
    assert c.get("/api/health").json()["mode"] == "extractive (no LLM)"


def test_extractive_mode_quotes_and_cites_or_abstains(corpus):
    c = client_for(corpus, ExtractiveAnswerer(min_score=0.0))
    body = c.post("/api/ask", json={"question": "debt-to-income ratio 43 percent", "as_of": "2019-06-01"}).json()
    assert not body["abstained"] and [x["id"] for x in body["citations"]] == ["S1", "S2"]
    high = client_for(corpus, ExtractiveAnswerer(min_score=1e9))
    assert high.post("/api/ask", json={"question": "debt-to-income", "as_of": "2019-06-01"}).json()["abstained"]


def test_source_urls():
    on = date(2024, 6, 1)
    assert source_url("1026.19(e)(1)(iii)(A)", "1026", on).endswith("section-1026.19#p-1026.19(e)(1)(iii)(A)")
    assert source_url("Appendix H to Part 1026, H-9, Your Right To Cancel", "1026", on).endswith(
        "part-1026/appendix-Appendix%20H%20to%20Part%201026")
    assert "appendix-Supplement%20I%20to%20Part%201005" in source_url("Comment 11(c)-2", "1005", on)


def test_claude_answerer_request_and_parsing_through_the_sdk():
    """The real SDK call, against a mock transport: request shape in, structured JSON out."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        sent["beta"] = request.headers.get("anthropic-beta", "")
        payload = {"abstain": False, "abstain_reason": "", "answer": "Within three business days [S1].",
                   "citations": ["S1"]}
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(payload)}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 10}})

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    src = [SourceText("S1", "1026.19(e)(1)(iii)(A)", "1026", "§ 1026.19", date(2017, 1, 3), None,
                      "not later than the third business day after the creditor receives the application", 3.2)]
    d = ClaudeAnswerer(client=client).draft("When is the Loan Estimate due?", date(2024, 6, 1), src)
    assert d.citations == ["S1"] and not d.abstain and d.model == "claude-opus-5-5"
    b = sent["body"]
    assert b["model"] == "claude-opus-5-5" and b["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in sent["beta"]
    assert b["output_config"]["format"]["type"] == "json_schema" and b["output_config"]["effort"] == "medium"
    user = b["messages"][0]["content"]
    assert "As-of date: 2024-06-01" in user and "[S1] 1026.19(e)(1)(iii)(A)" in user
    assert "thinking" not in b and "temperature" not in b


def test_claude_refusal_becomes_an_abstention():
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")

    def handler(request):
        return httpx2.Response(200, json={
            "id": "msg_r", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
            "stop_reason": "refusal", "stop_sequence": None, "stop_details": {"type": "refusal", "category": None,
                                                                              "explanation": None},
            "usage": {"input_tokens": 1, "output_tokens": 0}})

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    d = ClaudeAnswerer(client=client).draft("q", date(2024, 6, 1), [])
    assert d.abstain and d.stop_reason == "refusal"


QM_Q = "What limit does the general qualified mortgage definition put on the debt-to-income ratio?"


def test_in_effect_and_previously_are_separated_with_dates(corpus):
    a = ScriptedAnswerer()
    body = client_for(corpus, a).post("/api/ask", json={"question": QM_Q, "as_of": "2023-06-01"}).json()
    assert not body["abstained"]
    # The writer was shown the 2017-2021 text only as an earlier version, never as in force.
    assert any("43 percent" in h.text and h.valid_to == date(2021, 3, 1) for h in a.history)
    assert all("43 percent" not in s.text for s in a.seen)
    t = body["timeline"][0]
    assert t["in_effect_since"] == "2021-03-01" and t["in_effect_until"] is None and not t["new_provision"]
    assert t["earlier"][0]["valid_from"] == "2017-01-03" and t["earlier"][0]["valid_to"] == "2021-03-01"
    assert t["earlier"][0]["url"].startswith("https://www.ecfr.gov/on/2017-01-03/")  # linked as it read then
    assert body["previously"].startswith("Before 2021-03-01") and "total monthly debt" in body["previously"]
    assert [c["id"] for c in body["previous_citations"]] == ["P1"]
    assert body["previous_citations"][0]["valid_to"] == "2021-03-01"


def test_answer_on_an_old_date_shows_the_later_change(corpus):
    body = client_for(corpus, ScriptedAnswerer()).post(
        "/api/ask", json={"question": QM_Q, "as_of": "2019-06-01"}).json()
    t = body["timeline"][0]
    assert t["in_effect_since"] == "2017-01-03" and t["in_effect_until"] == "2021-03-01"
    assert t["earlier"] == [] and t["later"] and t["later"][0]["valid_from"] == "2021-03-01"
    assert body["previously"] == ""


def test_previously_may_cite_only_earlier_versions(corpus):
    body = client_for(corpus, ScriptedAnswerer("mixed-up")).post(
        "/api/ask", json={"question": QM_Q, "as_of": "2023-06-01"}).json()
    assert [c["id"] for c in body["citations"]] == ["S1"]          # P1 is not allowed in the in-effect answer
    assert "[P1]" not in body["answer"]
    assert body["previously"] == "" and body["previous_citations"] == []  # S1 and P9 are not earlier versions
    assert set(body["dropped_citations"]) >= {"P1", "S1", "P9"}


def _reg(cid, cite, text, start, end=None, cls="public"):
    from ingest.metadata import AccessClass, Chunk, DocKind

    return Chunk(chunk_id=cid, title=12, part="1026", section="1026.43", section_heading="§ 1026.43 Test",
                 citation=cite, kind=DocKind.REGULATION, text=text, access_class=AccessClass(cls),
                 valid_from=start, valid_to=end, document_version="v", parent_id="p")


SPLIT = [  # eCFR split (B) into (B)(1)-(3) on 2021-03-01, like 1026.43(e)(5)(i)(B)
    _reg("b-old", "1026.43(e)(5)(i)(B)", "considers the debt-to-income ratio or residual income",
         date(2017, 1, 3), date(2021, 3, 1)),
    _reg("b-new", "1026.43(e)(5)(i)(B)", "For which the creditor:", date(2021, 3, 1)),
    _reg("b3", "1026.43(e)(5)(i)(B)(3)", "considers the monthly debt-to-income ratio or residual income",
         date(2021, 3, 1)),
    _reg("x", "1026.43(e)(9)", "an entirely new debt-to-income safe harbor paragraph", date(2022, 1, 1)),
    # Same shape as a renumbering (the parent ends the day (e)(9) begins), but restricted: a public asker must
    # not see it, so (e)(9) has no visible predecessor.
    _reg("r-old", "1026.43(e)", "restricted debt-to-income draft", date(2017, 1, 3), date(2022, 1, 1),
         cls="restricted"),
]


class _Fixed:
    """A retriever that returns the given chunks, still through the date + entitlements filter."""

    def __init__(self, chunks, cites):
        self.chunks, self.cites = chunks, cites

    def search(self, query, flt, k=10):
        from retrieval.bm25 import Hit

        return [Hit(c, 1.0) for c in self.chunks if c.citation in self.cites and flt.admits(c)][:k]


def test_renumbered_text_is_shown_under_its_old_citation_not_as_new():
    a = ScriptedAnswerer()
    svc = AnswerService(_Fixed(SPLIT, {"1026.43(e)(5)(i)(B)(3)"}), a)
    out = svc.ask("debt-to-income", date(2023, 6, 1))
    t = out.timeline[0]
    assert t.renumbered_from == "1026.43(e)(5)(i)(B)" and not t.new_provision
    assert t.earlier[0].citation == "1026.43(e)(5)(i)(B)" and t.earlier[0].valid_to == "2021-03-01"
    assert a.history and a.history[0].citation == "1026.43(e)(5)(i)(B)" and a.history[0].of == "S1"


def test_no_predecessor_is_reported_as_none_in_the_corpus_and_history_respects_access():
    a = ScriptedAnswerer()
    out = AnswerService(_Fixed(SPLIT, {"1026.43(e)(9)"}), a).ask("debt-to-income", date(2023, 6, 1))
    t = out.timeline[0]
    assert t.new_provision and t.renumbered_from is None and t.earlier == []
    assert a.history == []  # the restricted parent text never reaches a public asker
    sup = ScriptedAnswerer()  # a role that may read it does get it, as the text (e)(9) continues
    t2 = AnswerService(_Fixed(SPLIT, {"1026.43(e)(9)"}), sup).ask("debt-to-income", date(2023, 6, 1),
                                                                 role="compliance_reviewer").timeline[0]
    assert t2.renumbered_from == "1026.43(e)" and sup.history[0].text == "restricted debt-to-income draft"


def test_one_request_writes_two_access_decisions(corpus, caplog):
    with caplog.at_level("INFO", logger="regintel.audit"):
        AnswerService(BM25Retriever(corpus), ScriptedAnswerer(), k=8).ask(QM_Q, date(2023, 6, 1))
    purposes = [r.getMessage().split('"purpose": "')[1].split('"')[0] for r in caplog.records]
    assert purposes == ["query", "history"]


# ---------------------------------------------------------------- plain-language explainer

def _svc_with(corpus, explainer):
    return AnswerService(BM25Retriever(corpus), ScriptedAnswerer(), k=5, explainer=explainer)


def test_context_explainer_says_where_the_answer_comes_from(corpus):
    from answer.explain import ContextExplainer

    c = TestClient(create_app(_svc_with(corpus, ContextExplainer())))
    new = c.post("/api/ask", json={"question": QM_Q, "as_of": "2023-06-01"}).json()["summary"]
    assert new["mode"] == "context (no LLM)" and new["plain"] == ""  # no LLM: no restatement of the rule
    assert "June 1, 2023" in new["context"] and "Regulation Z (12 CFR 1026" in new["context"]
    assert "March 1, 2021" in new["context"] and "Previously" in new["context"]
    old = c.post("/api/ask", json={"question": QM_Q, "as_of": "2019-06-01"}).json()["summary"]
    assert "already in force when this record starts" in old["context"]
    assert "changed on March 1, 2021, after the date you asked about" in old["context"]
    assert all(t["source"].startswith("12 CFR") for t in old["terms"])  # every gloss points to its definition


def test_no_summary_for_an_abstention(corpus):
    from answer.explain import ContextExplainer

    body = TestClient(create_app(_svc_with(corpus, ContextExplainer()))).post(
        "/api/ask", json={"question": "deposit insurance limit", "as_of": "2024-06-01"}).json()
    assert body["abstained"] and body["summary"] is None


def test_glossary_matches_whole_terms_only():
    from answer.explain import glossary_terms

    found = {t.term for t in glossary_terms("At consummation the creditor's finance charges apply.")}
    assert found == {"consummation", "creditor", "finance charge"}
    assert {t.term for t in glossary_terms("Two creditors")} == {"creditor"}  # plural matches
    assert glossary_terms("reconsummation") == []  # a term inside another word does not


def _mock_client(payload, stop="end_turn"):
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        content = [{"type": "text", "text": json.dumps(payload)}] if payload is not None else []
        return httpx2.Response(200, json={
            "id": "msg_x", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
            "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    return client, sent


def test_claude_explainer_is_grounded_in_the_checked_answer(corpus):
    from answer.explain import ClaudeExplainer

    checked = _svc_with(corpus, None).ask(QM_Q, date(2023, 6, 1))
    client, sent = _mock_client({
        "plain": "Since March 2021 the rule no longer caps debt-to-income at 43% [S1]; it once did [P1] [S99].",
        "key_points": ["Look at pricing, not a fixed ratio [S1]", " "],
        "terms": [{"term": "consummation", "meaning": "when you sign and become bound by the loan"}],
        "citations": ["S1", "P1", "S99"]})
    s = ClaudeExplainer(client=client).explain(checked, date(2023, 6, 1))
    assert s.citations == ["S1", "P1"] and s.dropped_citations == ["S99"] and "[S99]" not in s.plain
    assert s.key_points == ["Look at pricing, not a fixed ratio [S1]"] and s.terms[0].term == "consummation"
    assert "June 1, 2023" in s.context
    body = sent["body"]
    user = body["messages"][0]["content"]
    assert "Checked answer (in effect on 2023-06-01)" in user and "[S1]" in user and "[P1]" in user
    assert body["output_config"]["format"]["schema"]["properties"]["terms"]["items"]["additionalProperties"] is False
    assert body["fallbacks"] == "default" and "advice" in body["system"]


def test_claude_explainer_refusal_keeps_the_context(corpus):
    from answer.explain import ClaudeExplainer

    checked = _svc_with(corpus, None).ask(QM_Q, date(2023, 6, 1))
    client, _ = _mock_client(None, stop="refusal")
    s = ClaudeExplainer(client=client).explain(checked, date(2023, 6, 1))
    assert s.plain == "" and s.key_points == [] and "June 1, 2023" in s.context


# ---------------------------------------------------------------- Claude unavailable -> fallback

def _failing_client(status, message):
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")

    def handler(request):
        return httpx2.Response(status, json={"type": "error", "error": {"type": "invalid_request_error",
                                                                       "message": message}})

    return anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)


def test_no_credits_falls_back_to_the_extractive_mode_with_a_notice(corpus):
    from answer.explain import ClaudeExplainer, ContextExplainer

    client = _failing_client(400, "Your credit balance is too low to access the Anthropic API.")
    svc = AnswerService(BM25Retriever(corpus), ClaudeAnswerer(client=client), k=5,
                        explainer=ClaudeExplainer(client=client),
                        fallback_answerer=ExtractiveAnswerer(), fallback_explainer=ContextExplainer())
    body = TestClient(create_app(svc)).post("/api/ask", json={"question": QM_Q, "as_of": "2023-06-01"}).json()
    assert not body["abstained"] and body["mode"] == "extractive (no LLM)"
    assert body["notice"] == "Claude unavailable (the Anthropic account has no API credits); answered without an LLM."
    assert body["summary"]["mode"] == "context (no LLM)"


def test_bad_key_reason_and_no_fallback_raises(corpus):
    from answer.llm import WriterUnavailable

    client = _failing_client(401, "invalid x-api-key")
    with pytest.raises(WriterUnavailable) as exc:
        AnswerService(BM25Retriever(corpus), ClaudeAnswerer(client=client), k=5).ask(QM_Q, date(2023, 6, 1))
    assert exc.value.reason == "the API key was rejected"


# ---------------------------------------------------------------- corrective second pass

class _MissFirst:
    """First search returns only an unrelated passage (the miss); later searches use real BM25."""

    def __init__(self, chunks):
        self.chunks, self.bm25, self.calls = chunks, BM25Retriever(chunks), 0

    def search(self, query, flt, k=10):
        from retrieval.bm25 import Hit

        self.calls += 1
        if self.calls == 1:
            return [Hit(c, 1.0) for c in self.chunks if c.citation == "1026.19(e)(1)(i)" and flt.admits(c)][:1]
        return self.bm25.search(query, flt, k)


class _AsksFor:
    """Abstains with `lookups` until a passage whose citation starts with `want` is present, then cites it."""

    mode = "scripted"

    def __init__(self, lookups, want):
        self.lookups, self.want, self.calls = lookups, want, []

    def draft(self, question, as_of, sources, history=None):
        self.calls.append([s.citation for s in sources])
        hit = next((s for s in sources if s.citation.startswith(self.want)), None)
        if hit is None:
            return Draft(answer="", abstain=True, abstain_reason="missing", lookups=self.lookups)
        return Draft(answer=f"{hit.text[:40]} [{hit.id}]", citations=[hit.id])


def test_citation_lookup_adds_the_version_in_force_and_answers(corpus):
    w = _AsksFor(["1026.43(e)(2)(vi)"], "1026.43(e)(2)(vi)")
    out = AnswerService(_MissFirst(corpus), w, k=8).ask(QM_Q, date(2023, 6, 1))
    assert len(w.calls) == 2 and not out.abstained
    assert out.corrective["answered"] and "1026.43(e)(2)(vi)" in out.corrective["added"]
    cited = out.citations[0]
    assert cited.citation.startswith("1026.43(e)(2)(vi)") and cited.valid_from == "2021-03-01"  # the 2023 text
    assert "43 percent" not in cited.text


def test_phrase_lookup_never_adds_text_the_role_may_not_read(corpus):
    from answer.internal_docs import load_internal_docs

    chunks = corpus + load_internal_docs()
    w = _AsksFor(["fair lending review adverse action notices internal standards"], "Example Bank EB-MEMO")
    out = AnswerService(_MissFirst(chunks), w, k=8).ask("fair lending findings", date(2024, 6, 1), role="public")
    assert out.abstained and all("EB-MEMO" not in c for c in out.corrective["added"])
    out = AnswerService(_MissFirst(chunks), w, k=8).ask("fair lending findings", date(2024, 6, 1),
                                                        role="compliance_reviewer")
    assert not out.abstained and out.citations[0].citation == "Example Bank EB-MEMO-FL-03"


def test_out_of_corpus_lookup_adds_nothing_and_stays_abstained(corpus):
    w = _AsksFor(["1026.999(z)"], "330")
    svc = AnswerService(_MissFirst(corpus), w, k=8)
    svc.retriever.search = lambda q, flt, k=10: []  # nothing anywhere for this question
    out = svc.ask("deposit insurance limit", date(2024, 6, 1))
    assert out.abstained and out.corrective == {"lookups": ["1026.999(z)"], "added": [], "answered": False}
    assert len(w.calls) == 1  # no second writer call when nothing was added


def test_a_lookup_for_another_law_never_runs(corpus):
    """'12 CFR 330.1' (FDIC) can only find passages that mention it in passing: no corrective pass."""
    w = _AsksFor(["12 CFR 330.1", "FDIC insurance limit"], "330")
    out = AnswerService(_MissFirst(corpus), w, k=8).ask("deposit insurance limit", date(2024, 6, 1))
    assert out.abstained and out.corrective == {} and len(w.calls) == 1


def test_extractive_mode_never_triggers_a_second_pass(corpus):
    out = AnswerService(BM25Retriever(corpus), ExtractiveAnswerer(min_score=1e9), k=5).ask(QM_Q, date(2023, 6, 1))
    assert out.abstained and out.corrective == {}


def test_the_general_rule_is_added_when_only_its_exception_was_retrieved():
    pair = [_reg("a", "1026.19(f)(1)(ii)(A)", "no later than three business days before consummation",
                 date(2017, 1, 3)),
            _reg("b", "1026.19(f)(1)(ii)(B)", "timeshare: no later than consummation", date(2017, 1, 3)),
            _reg("r", "1026.19(f)(1)(ii)(C)", "restricted note", date(2017, 1, 3), cls="restricted")]
    w = ScriptedAnswerer()
    AnswerService(_Fixed(pair, {"1026.19(f)(1)(ii)(B)"}), w).ask("closing disclosure timing", date(2024, 6, 1))
    assert [s.citation for s in w.seen] == ["1026.19(f)(1)(ii)(B)", "1026.19(f)(1)(ii)(A)"]  # (C) is restricted
