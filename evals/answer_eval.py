"""Answer-level eval: the full pipeline (retrieval -> writer -> citation check) on the verified golden set.

    python -m evals.answer_eval                          # extractive writer (no API key needed)
    python -m evals.answer_eval --answerer claude        # Claude writes the answers (billed; needs a key)
    python -m evals.answer_eval --answerer gemini        # Gemini writes and checks the answers (GEMINI_API_KEY)
    python -m evals.answer_eval --answerer ollama        # a local model through Ollama (REGINTEL_OLLAMA_MODEL)
    python -m evals.answer_eval --calibrate              # set the extractive abstention threshold on dev

Metrics, per split (dev / test) and overall:
  abstention accuracy   abstained iff the item should_abstain (6 abstention items, 43 answerable)
  false abstentions     answerable items the pipeline declined
  citation precision    share of cited passages that are an expected citation (or a descendant), same part
  citation recall       share of expected citations the answer cites
  answer-point coverage share of each answer point's content words found in the answer (crude, word-level)
  faithfulness          LLM writers only: share of checked statements the cited passages support (answer.verify),
                        before unsupported ones are removed; plus statements removed and corrective passes used
  errors                questions the LLM could not answer after retries (excluded from the other metrics; the
                        eval never falls back to the extractive mode, which would blur the numbers)
Writes reports/answer_eval[_<answerer>].md. Retrieval is the ablation's best variant, hybrid + MiniLM rerank.
"""

from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from datetime import date
from pathlib import Path

from answer.llm import ClaudeAnswerer, ExtractiveAnswerer, WriterUnavailable
from answer.pipeline import AnswerService
from evals.check_golden import point_coverage
from evals.harness import citation_matches, expected_part, load_chunks, load_golden

ROOT = Path(__file__).resolve().parent.parent


def cite_ok(expected: str, item_part: str | None, cite) -> bool:
    return cite.part == expected_part(expected, item_part) and citation_matches(expected, cite.citation)


def score(items, answers) -> dict:
    rows = []
    for it, a in zip(items, answers, strict=True):
        if a is None:  # the LLM failed on this question after retries
            rows.append({"id": it.id, "split": it.split, "should_abstain": it.should_abstain, "error": True})
            continue
        r = {"id": it.id, "split": it.split, "should_abstain": it.should_abstain, "abstained": a.abstained,
             "correct_abstention": a.abstained == it.should_abstain, "n_cited": len(a.citations)}
        v = a.verification or {}
        if v.get("status") == "checked":
            r["checked"], r["supported"], r["removed"] = v["checked"], v["supported"], len(v["removed"])
        r["corrective"] = bool(a.corrective and a.corrective.get("answered"))
        if not it.should_abstain and not a.abstained:
            good = [c for c in a.citations if any(cite_ok(e, it.part, c) for e in it.expected_citations)]
            r["precision"] = len(good) / len(a.citations)
            r["recall"] = sum(any(cite_ok(e, it.part, c) for c in a.citations)
                              for e in it.expected_citations) / len(it.expected_citations)
            r["coverage"] = st.mean(point_coverage(p, a.answer) for p in it.answer_points) if it.answer_points else 1.0
        rows.append(r)
    return {"rows": rows, **summary(rows)}


def summary(rows) -> dict:
    errors = [r for r in rows if r.get("error")]
    rows = [r for r in rows if not r.get("error")]
    ans = [r for r in rows if not r["should_abstain"]]
    abst = [r for r in rows if r["should_abstain"]]
    answered = [r for r in ans if not r["abstained"]]

    def m(key, rs):
        return round(st.mean(r[key] for r in rs), 3) if rs else None

    return {"n": len(rows), "n_answerable": len(ans), "n_abstain": len(abst),
            "abstention_accuracy": m("correct_abstention", rows),
            "abstained_when_should": f"{sum(r['abstained'] for r in abst)}/{len(abst)}",
            "false_abstentions": f"{sum(r['abstained'] for r in ans)}/{len(ans)}",
            "citation_precision": m("precision", answered), "citation_recall": m("recall", answered),
            "answer_point_coverage": m("coverage", answered),
            "faithfulness": (round(sum(r["supported"] for r in rows if "checked" in r)
                                   / sum(r["checked"] for r in rows if "checked" in r), 3)
                             if any(r.get("checked") for r in rows) else None),
            "statements_removed": sum(r.get("removed", 0) for r in rows),
            "answered_after_corrective_pass": sum(r.get("corrective", False) for r in rows),
            "errors": len(errors)}


def ask_with_retries(svc: AnswerService, it, tries: int = 4):
    """One question; waits and retries when the LLM is rate limited or overloaded. None if it never answers."""
    for attempt in range(tries):
        try:
            return svc.ask(it.question, it.as_of, it.role)
        except WriterUnavailable as exc:
            transient = any(w in exc.reason for w in ("rate", "quota", "overloaded", "not responding", "reached"))
            print(f"    LLM unavailable ({exc.reason}){'; retrying' if transient else ''}", file=sys.stderr)
            if not transient or attempt == tries - 1:
                return None
            time.sleep(20 * (attempt + 1))
    return None


def calibrate(svc: AnswerService, items) -> float:
    """Threshold on the top reranker score that best separates dev abstention items from answerable ones."""
    dev = [it for it in items if it.split == "dev"]
    tops = [(svc.sources(it.question, it.as_of, it.role)[0].score, it.should_abstain) for it in dev]
    cands = sorted({s for s, _ in tops})
    best = max(((sum((s < t) == ab for s, ab in tops) / len(tops), t) for t in cands + [cands[-1] + 1]),
               key=lambda x: (x[0], -abs(x[1])))
    for s, ab in sorted(tops):
        print(f"  top score {s:7.3f}  {'ABSTAIN' if ab else 'answer '}", file=sys.stderr)
    print(f"dev accuracy {best[0]:.3f} at threshold {best[1]:.3f}", file=sys.stderr)
    return best[1]


def markdown(title, res_all, by_split, answerer_mode, n_chunks) -> str:
    keys = ["abstention_accuracy", "abstained_when_should", "false_abstentions", "citation_precision",
            "citation_recall", "answer_point_coverage", "faithfulness", "statements_removed",
            "answered_after_corrective_pass", "errors"]
    lines = [f"# Answer eval: {title}", "",
             f"Generated by `python -m evals.answer_eval` over {n_chunks} chunks, on the verified golden set "
             f"({res_all['n']} items: {res_all['n_answerable']} answerable, {res_all['n_abstain']} abstentions). "
             f"Writer: **{answerer_mode}**; retrieval: hybrid + MiniLM rerank, top 8, as-of and entitlements "
             "enforced. Citation metrics are over answered, answerable items.", "",
             "| Metric | all | dev | test |", "|---|---|---|---|"]
    for k in keys:
        lines.append(f"| {k.replace('_', ' ')} | {res_all[k]} | {by_split['dev'][k]} | {by_split['test'][k]} |")
    lines += ["", "## Per question", "",
              "| Question | split | should abstain | abstained | precision | recall | coverage | supported |",
              "|---|---|---|---|---|---|---|---|"]
    for r in res_all["rows"]:
        if r.get("error"):
            lines.append(f"| {r['id']} | {r['split']} | {r['should_abstain']} | error | | | | |")
            continue
        p, rc, cv = ("" if k not in r else f"{r[k]:.2f}" for k in ("precision", "recall", "coverage"))
        sup = f"{r['supported']}/{r['checked']}" if "checked" in r else ""
        lines.append(f"| {r['id']} | {r['split']} | {r['should_abstain']} | {r['abstained']} | {p} | {rc} | {cv} "
                     f"| {sup} |")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answerer", choices=["extractive", "claude", "gemini", "ollama"], default="extractive")
    ap.add_argument("--model", default="claude-opus-5-5", help="Claude model (Gemini: REGINTEL_GEMINI_MODEL)")
    ap.add_argument("--no-verify", action="store_true", help="Skip the sentence-level grounding check")
    ap.add_argument("--pause", type=float, default=0.0, help="Seconds between questions (rate limits)")
    ap.add_argument("--min-score", type=float, default=None, help="Extractive abstention threshold")
    ap.add_argument("--calibrate", action="store_true", help="Set --min-score on the dev split first")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    from answer.env import load_env

    load_env()  # API keys from the local, gitignored .env (shell variables win)

    from api.app import EXTRACTIVE_MIN_SCORE
    from evals.run_suite import Factory

    chunks = load_chunks(ROOT / "data" / "processed" / "chunks.jsonl")
    items = [it for it in load_golden(ROOT / "evals" / "golden" / "golden.yaml") if it.status == "verified"]
    retriever = Factory(chunks, None, None).build("hybrid+rerank")
    svc = AnswerService(retriever, ExtractiveAnswerer(), chunks=chunks)  # chunks: for earlier versions
    threshold = args.min_score if args.min_score is not None else EXTRACTIVE_MIN_SCORE
    if args.calibrate:
        threshold = calibrate(svc, items)
    if args.answerer == "claude":
        from answer.verify import ClaudeVerifier

        svc.answerer, svc.verifier = ClaudeAnswerer(model=args.model), ClaudeVerifier(model=args.model)
    elif args.answerer == "gemini":
        from answer.gemini import GeminiAnswerer, GeminiVerifier

        svc.answerer = GeminiAnswerer()
        svc.verifier = GeminiVerifier(models=svc.answerer.models)
    elif args.answerer == "ollama":
        from answer.ollama import OllamaAnswerer, OllamaVerifier

        svc.answerer, svc.verifier = OllamaAnswerer(), OllamaVerifier()
    else:
        svc.answerer = ExtractiveAnswerer(min_score=threshold)
    if args.no_verify:
        svc.verifier = None
    answers = []
    for i, it in enumerate(items, 1):
        print(f"[{i}/{len(items)}] {it.id}", file=sys.stderr)
        answers.append(ask_with_retries(svc, it))
        time.sleep(args.pause)
    res = score(items, answers)
    by_split = {s: summary([r for r in res["rows"] if r["split"] == s]) for s in ("dev", "test")}
    title = svc.answerer.mode + (f", abstain below top score {threshold:.3f}" if args.answerer == "extractive" else "")
    if args.answerer == "ollama":
        title += f" ({svc.answerer.model}, local)"
    out = (args.out or ROOT / "reports" / f"answer_eval_{args.answerer}.md").resolve()
    dump = ROOT / "evals" / "results" / f"answer_eval_{args.answerer}.json"  # gitignored: full answers, for review
    dump.parent.mkdir(parents=True, exist_ok=True)
    dump.write_text(json.dumps([a.to_dict() if a else None for a in answers], indent=1, default=str), encoding="utf-8")
    out.write_text(markdown(title, res, by_split, svc.answerer.mode, len(chunks)), encoding="utf-8", newline="\n")
    for name, s in [("all", res), *by_split.items()]:
        print(f"{name:5} " + "  ".join(f"{k}={s[k]}" for k in ("abstention_accuracy", "abstained_when_should",
              "false_abstentions", "citation_precision", "citation_recall", "answer_point_coverage",
              "faithfulness", "statements_removed", "answered_after_corrective_pass", "errors")))
    print(f"wrote {out.relative_to(ROOT)}  (as of {date.today()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
