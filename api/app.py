"""HTTP API and a one-page UI for asking a question as of a date.

    python -m api                       # http://127.0.0.1:8000  (hybrid+rerank retrieval; Claude if a key is set)
    REGINTEL_ANSWERER=extractive python -m api   # force the no-LLM mode

POST /api/ask {"question": ..., "as_of": "YYYY-MM-DD", "role": "public"} -> answer with citations, or an
abstention with the reason. GET /api/health reports the mode and corpus size.
"""

from __future__ import annotations

import os
import threading
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from answer.pipeline import CORPUS_START, AnswerService

ROOT = Path(__file__).resolve().parent.parent
UI = Path(__file__).with_name("static") / "index.html"
# Extractive mode abstains below this top reranker score (MiniLM logit), set on the dev split by
# evals/answer_eval.py --calibrate. Claude mode decides abstention itself and ignores it.
EXTRACTIVE_MIN_SCORE = float(os.environ.get("REGINTEL_EXTRACTIVE_MIN_SCORE", "0.508"))


class AskRequest(BaseModel):
    question: Annotated[str, Field(min_length=3, max_length=1000)]
    as_of: date = Field(default_factory=date.today)
    role: str = "public"

    @field_validator("question")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("question is empty")
        return v

    @field_validator("as_of")
    @classmethod
    def _in_range(cls, v: date) -> date:
        if v > date.today():
            raise ValueError("as_of cannot be in the future")
        return v


def default_service() -> AnswerService:
    """Best retrieval variant from the ablation (hybrid + MiniLM rerank) over the full corpus."""
    from answer.env import load_env

    load_env()  # API keys from the local, gitignored .env (shell variables win)
    from answer.explain import ClaudeExplainer, ContextExplainer
    from answer.internal_docs import load_internal_docs
    from answer.llm import ClaudeAnswerer, ExtractiveAnswerer, has_claude_credentials
    from evals.harness import load_chunks
    from evals.run_suite import Factory

    # eCFR regulation text (public) plus the synthetic Example Bank documents (internal / restricted /
    # supervisory): one index, so the entitlement filter decides what each role can retrieve.
    chunks = load_chunks(ROOT / "data" / "processed" / "chunks.jsonl") + load_internal_docs()
    retriever = Factory(chunks, None, None).build("hybrid+rerank")
    from answer.gemini import GeminiAnswerer, GeminiExplainer, GeminiVerifier, gemini_key
    from answer.verify import ClaudeVerifier

    # REGINTEL_ANSWERER: claude | gemini | ollama | extractive | auto (Claude if an Anthropic key is set, else Gemini
    # if a Gemini key is set, else no LLM; auto never picks Ollama). Whichever LLM is used, a failure falls back
    # to no-LLM with a notice.
    want = os.environ.get("REGINTEL_ANSWERER", "auto")
    if want == "claude" or (want == "auto" and has_claude_credentials()):
        model = os.environ.get("REGINTEL_MODEL", "claude-opus-5-5")
        answerer, explainer = ClaudeAnswerer(model=model), ClaudeExplainer(model=model)
        verifier = ClaudeVerifier(model=model)
    elif want == "gemini" or (want == "auto" and gemini_key()):
        answerer = GeminiAnswerer()
        explainer = GeminiExplainer(models=answerer.models)  # one shared list: a working model moves up for both
        verifier = GeminiVerifier(models=answerer.models)
    elif want == "ollama":  # a local model; never chosen by auto
        from answer.ollama import OllamaAnswerer, OllamaExplainer, OllamaVerifier

        answerer, explainer, verifier = OllamaAnswerer(), OllamaExplainer(), OllamaVerifier()
    else:
        answerer, explainer = ExtractiveAnswerer(min_score=EXTRACTIVE_MIN_SCORE), ContextExplainer()
        verifier = None  # extractive answers are verbatim quotes
    svc = AnswerService(retriever, answerer, chunks=chunks, explainer=explainer,
                        fallback_answerer=ExtractiveAnswerer(min_score=EXTRACTIVE_MIN_SCORE),
                        fallback_explainer=ContextExplainer(), verifier=verifier)
    svc.n_chunks = len(chunks)
    svc.class_counts = {}
    for c in chunks:
        if c.valid_to is None:
            svc.class_counts[c.access_class.value] = svc.class_counts.get(c.access_class.value, 0) + 1
    return svc


def create_app(service: AnswerService | None = None, factory=default_service) -> FastAPI:
    app = FastAPI(title="Regulatory Intelligence", version="0.1")
    state = {"service": service}
    lock = threading.Lock()

    def svc() -> AnswerService:
        with lock:
            if state["service"] is None:
                state["service"] = factory()
        return state["service"]

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return UI.read_text(encoding="utf-8")

    @app.get("/api/health")
    def health() -> dict:
        s = svc()
        return {"status": "ok", "mode": s.answerer.mode, "chunks": getattr(s, "n_chunks", None),
                "corpus_start": CORPUS_START.isoformat(), "regulations": ["12 CFR 1026", "12 CFR 1002", "12 CFR 1005"]}

    @app.get("/api/roles")
    def roles() -> dict:
        """Who may read what: the policy in config/entitlements.yaml, and how much text each class holds."""
        s = svc()
        policy = s.policy or _default_policy()
        return {"roles": {r: sorted(c) for r, c in policy.roles.items()},
                "in_force_by_class": getattr(s, "class_counts", {})}

    @app.post("/api/ask")
    def ask(req: AskRequest) -> dict:
        s = svc()
        roles = (s.policy or _default_policy()).roles
        if req.role not in roles:
            raise HTTPException(status_code=422, detail=f"unknown role '{req.role}'; one of {sorted(roles)}")
        return s.ask(req.question, req.as_of, req.role).to_dict()

    return app


def _default_policy():
    from retrieval.entitlements import Policy

    return Policy()


app = create_app()
