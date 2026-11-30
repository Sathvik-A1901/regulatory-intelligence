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
    from answer.llm import ClaudeAnswerer, ExtractiveAnswerer, has_claude_credentials
    from evals.harness import load_chunks
    from evals.run_suite import Factory

    chunks = load_chunks(ROOT / "data" / "processed" / "chunks.jsonl")
    retriever = Factory(chunks, None, None).build("hybrid+rerank")
    want = os.environ.get("REGINTEL_ANSWERER", "auto")
    if want == "claude" or (want == "auto" and has_claude_credentials()):
        answerer = ClaudeAnswerer(model=os.environ.get("REGINTEL_MODEL", "claude-opus-5-5"))
    else:
        answerer = ExtractiveAnswerer(min_score=EXTRACTIVE_MIN_SCORE)
    svc = AnswerService(retriever, answerer)
    svc.n_chunks = len(chunks)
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
