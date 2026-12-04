"""Sentence-level grounding check: splitting, verdicts, pipeline behaviour, and a recorded real misattribution."""

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from answer.gemini import GeminiVerifier
from answer.llm import Draft, ExtractiveAnswerer, WriterUnavailable
from answer.pipeline import AnswerService
from answer.verify import apply_verdicts, items_for, split_sentences, verify_prompt
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever

FIX = Path(__file__).parent / "fixtures" / "verifier_cd_misattribution.json"
QM_Q = "What limit does the general qualified mortgage definition put on the debt-to-income ratio?"


def test_sentences_keep_their_markers_and_skip_abbreviations():
    assert split_sentences("Rule one. [S1] Rule two, e.g. a case [S2, S3]. Before 2021 it was 43 percent [P1].") == [
        "Rule one. [S1]", "Rule two, e.g. a case [S2] [S3].", "Before 2021 it was 43 percent [P1]."]
    assert split_sentences("See 12 CFR 1026.19(f)(1)(ii)(A) [S3].") == ["See 12 CFR 1026.19(f)(1)(ii)(A) [S3]."]
    assert split_sentences("") == []
    # Seen in the Gemini eval: a stray ', [S3].' after a sentence is not a statement of its own.
    assert split_sentences("Limited to $50 [S1]. , [S3]. Next [S2].") == ["Limited to $50 [S1]. [S3]", "Next [S2]."]


def test_recorded_misattribution_is_removed_through_the_real_gemini_path():
    """Replays Gemini's real verdicts (2026-12-03) on the Closing Disclosure answer through GeminiVerifier."""
    fx = json.loads(FIX.read_text(encoding="utf-8"))
    reply = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(
        {"verdicts": fx["verdicts"]})}]}}]}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=reply)))
    items = items_for(fx["answer"], "", fx["passages"])
    raw = GeminiVerifier(models=["m"], key="k", client=client).judge(fx["question"], items)
    answer, _, ver = apply_verdicts(items, raw, "gemini")
    assert (ver.checked, ver.supported) == (3, 2)
    assert ver.removed[0].cited == ["S8"] and "corrected" in ver.removed[0].reason
    assert "[S8]" not in answer and "[S11]" in answer and "[S6]" in answer


class Writer:
    mode = "scripted"

    def __init__(self, answer, previously=""):
        self.answer, self.previously = answer, previously

    def draft(self, question, as_of, sources, history=None):
        prev = [h for h in (history or [])][:1]
        return Draft(answer=self.answer, citations=["S1", "S2"],
                     previously=self.previously.replace("[P1]", f"[{prev[0].id}]") if prev else "",
                     previous_citations=[prev[0].id] if prev else [])


class Judge:
    """Marks a sentence supported unless it contains one of `bad` (a substring)."""

    mode = "scripted-judge"

    def __init__(self, bad=(), fail=False):
        self.bad, self.fail, self.seen = bad, fail, []

    def judge(self, question, items):
        if self.fail:
            raise WriterUnavailable("the verifier quota is used up")
        self.seen = items
        return [{"index": it["index"], "supported": not any(b in it["sentence"] for b in self.bad),
                 "reason": "mismatch" if any(b in it["sentence"] for b in self.bad) else "stated"} for it in items]


@pytest.fixture(scope="module")
def corpus():
    return smoke_corpus()


def svc(corpus, writer, judge):
    return AnswerService(BM25Retriever(corpus), writer, k=5, verifier=judge)


def test_unsupported_sentence_is_removed_and_its_citation_dropped(corpus):
    out = svc(corpus, Writer("Good claim [S1]. Wrong claim [S2]."), Judge(bad=["Wrong"])).ask(QM_Q, date(2023, 6, 1))
    assert out.answer == "Good claim [S1]." and [c.id for c in out.citations] == ["S1"]
    v = out.verification
    assert (v["checked"], v["supported"], v["status"]) == (2, 1, "checked")
    assert v["removed"][0]["sentence"] == "Wrong claim [S2]." and v["removed"][0]["reason"] == "mismatch"


def test_nothing_supported_means_the_answer_is_withheld(corpus):
    out = svc(corpus, Writer("Wrong one [S1]. Wrong two [S2]."), Judge(bad=["Wrong"])).ask(QM_Q, date(2023, 6, 1))
    assert out.abstained and out.answer == "" and out.citations == []
    assert "not supported by the passages they cited" in out.abstain_reason


def test_unmarked_sentence_is_checked_against_the_answers_own_citations(corpus):
    """Some models list citations without inline markers: such a sentence is judged on all the answer cites."""
    j = Judge(bad=["aside"])
    out = svc(corpus, Writer("Cited [S1]. An unmarked claim. An unmarked aside."), j).ask(QM_Q, date(2023, 6, 1))
    unmarked = [it for it in j.seen if it["inferred"]]
    assert len(unmarked) == 2 and unmarked[0]["cited"] == ["S1", "S2"]  # the writer's citation list
    assert out.answer == "Cited [S1]. An unmarked claim."  # supported unmarked sentence kept
    assert out.verification["removed"][0]["sentence"] == "An unmarked aside."
    assert {c.id for c in out.citations} == {"S1", "S2"}  # citations of the sentences that passed


def test_previously_is_verified_too(corpus):
    j = Judge(bad=["invented"])
    writer = Writer("Now [S1].", previously="Before 2021 it was invented [P1].")
    out = svc(corpus, writer, j).ask(QM_Q, date(2023, 6, 1))
    assert out.previously == "" and out.previous_citations == []
    assert any(it["part"] == "previously" for it in j.seen)


def test_verifier_failure_keeps_the_answer_and_says_it_was_not_verified(corpus):
    out = svc(corpus, Writer("Claim [S1]."), Judge(fail=True)).ask(QM_Q, date(2023, 6, 1))
    assert not out.abstained and out.answer == "Claim [S1]."
    assert out.verification["status"] == "unavailable" and "quota" in out.verification["note"]


def test_extractive_answers_are_not_sent_to_the_verifier(corpus):
    j = Judge()
    out = svc(corpus, ExtractiveAnswerer(), j).ask(QM_Q, date(2019, 6, 1))
    assert out.verification["status"] == "skipped" and j.seen == []


CD_CONTEXT = ("12 CFR § 1026.19 Certain mortgage and variable-rate transactions. > 1026.19(f) Mortgage loans secured "
              "by real property - final disclosures > 1026.19(f)(1)(ii) Timing > 1026.19(f)(1)(ii)(A) In general")


def cd_corpus():
    """1026.19(f)(1)(ii)(A) says 'the disclosures required under paragraph (f)(1)(i)', never 'Closing Disclosure'."""
    from tests.test_week3_fixes import CORPUS

    return [c.model_copy(update={"context": CD_CONTEXT}) if c.citation == "1026.19(f)(1)(ii)(A)" else c
            for c in CORPUS]


def test_checker_sees_headings_and_the_form_the_paragraph_refers_to():
    """Seen live: without them, the correct three-day Closing Disclosure rule was removed as unsupported."""
    j = Judge()

    class CitesTheRule(Writer):
        def draft(self, question, as_of, sources, history=None):
            sid = next(s.id for s in sources if s.citation == "1026.19(f)(1)(ii)(A)")
            return Draft(answer=f"The consumer must receive the Closing Disclosure three business days before "
                                f"consummation [{sid}].", citations=[sid])

    out = svc(cd_corpus(), CitesTheRule(""), j).ask("When must the consumer receive the Closing Disclosure?",
                                                    date(2024, 6, 1))
    assert out.verification["supported"] == 1
    p = j.seen[0]["passages"][0]
    assert p["aliases"] == ["Closing Disclosure"] and p["context"] == CD_CONTEXT
    prompt = verify_prompt("q", j.seen)
    assert "headings: 12 CFR § 1026.19" in prompt and "> 1026.19(f)(1)(ii)(A) In general" in prompt
    assert "forms this part of the section refers to: Closing Disclosure" in prompt


def test_passages_without_headings_or_names_add_nothing_to_the_prompt():
    items = items_for("Three days [S8].", "", {"S8": {"id": "S8", "citation": "1026.19(f)(2)(ii)",
                                                      "text": "corrected disclosures ...", "internal": False}})
    assert "[S8] 1026.19(f)(2)(ii): corrected disclosures" in verify_prompt("q", items)


def test_writer_prompt_names_the_form_too():
    from answer.llm import render_sources

    s = AnswerService(BM25Retriever(cd_corpus()), Writer("")).sources(
        "receive the disclosures three business days before consummation", date(2024, 6, 1), "public")
    a = next(x for x in s if x.citation == "1026.19(f)(1)(ii)(A)")
    assert a.aliases == ["Closing Disclosure"]
    assert "Forms this part of the section refers to: Closing Disclosure." in render_sources([a])


def test_claude_verifier_request_shape():
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    from answer.verify import ClaudeVerifier

    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        return httpx2.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps({"verdicts": [
                {"index": 1, "supported": False, "reason": "covers corrections only"}]})}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = anthropic.Anthropic(api_key="t", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    items = items_for("Three days [S8].", "", {"S8": {"id": "S8", "citation": "1026.19(f)(2)(ii)",
                                                      "text": "corrected disclosures ...", "internal": False}})
    raw = ClaudeVerifier(client=client).judge("q", items)
    assert raw[0]["supported"] is False
    body = sent["body"]
    user = body["messages"][0]["content"]
    assert "Statement 1: Three days." in user and "Statement 1: Three days [S8]" not in user  # marker stripped
    assert "[S8] 1026.19(f)(2)(ii): corrected disclosures" in user  # the passage is shown under its id
    assert body["output_config"]["format"]["schema"]["properties"]["verdicts"]["type"] == "array"
