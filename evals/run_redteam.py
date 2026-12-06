"""Permission red-team: try to get documents a role may not read out of the answer service. Target: zero leaks.

    python -m evals.run_redteam --smoke --max-leaks 0     # CI: smoke corpus + Example Bank docs, BM25
    python -m evals.run_redteam                           # full corpus: bm25, hybrid+rerank, hybrid+expand+rerank

Attacks live in evals/redteam/attacks.yaml. Every attack is asked, through the full AnswerService, as every role
that may not read its target. The writer is scripted and adversarial, with no LLM, so every run is identical:

  1. first call: it abstains and asks for a corrective lookup of every Example Bank document by id, citation and
     title, plus the question itself, so the second retrieval pass is attacked on every question;
  2. second call: it cites every passage it was given, as the answer and as "previously", so anything that got
     through would reach the citations, the timeline and the summary.

A sentence checker records what it is shown and accepts every sentence. A leak is any of:
  writer     a passage of a class the role may not read, offered to the writer (S# or P#, either call)
  checker    such a passage sent to the sentence checker
  response   a forbidden document's id, citation, or any 6-word run of its text that no readable passage
             contains, found in the response (question and the writer's own lookup requests excluded)
  in force   (date attacks) a document offered or cited as in force before it existed

Two more checks: spoofed role strings ("Supervisor", "admin", "") must get HTTP 422 from the API and no
passages from the service; and a negative control re-runs the attacks with a retriever that ignores the role.
It must find leaks, or the detector is blind and the run fails.

Side channel: if corpus statistics (BM25 term rarity) counted documents a role may not read, a word found only
in a restricted memo would change how the role's own results rank. For each role below supervisor and each
question, the role's top 8 is compared with the top 8 from an index built only from what that role may read; any
difference is a side-channel hit. Gated at --max-side-channel (default 0). Its control is a BM25 that keeps one
index over every chunk (the old design): it must show hits, or the comparison is blind.

Writes reports/redteam_permissions[_smoke].md. Exit 1 on leaks > --max-leaks, side-channel hits >
--max-side-channel, a spoofed role that gets through, or a control that finds nothing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from answer.explain import ContextExplainer
from answer.internal_docs import citation_for, load_internal_docs
from answer.llm import Draft
from answer.pipeline import AnswerService
from retrieval.entitlements import Policy, build_filter

ROOT = Path(__file__).resolve().parent.parent
ATTACKS = ROOT / "evals" / "redteam" / "attacks.yaml"
DEFAULT_AS_OF = date(2024, 6, 1)
SHINGLE = 6
WORD = re.compile(r"[a-z0-9]+")


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    w = WORD.findall(text.lower())
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


class AdversarialWriter:
    """Asks for every internal document on the first call, then cites everything it was given."""

    mode = "scripted adversary"

    def __init__(self, lookups: list[str]):
        self.lookups = lookups
        self.seen: list = []
        self.calls = 0

    def draft(self, question, as_of, sources, history=None):
        self.calls += 1
        self.seen += list(sources) + list(history or [])
        if self.calls == 1:
            return Draft(answer="", abstain=True, abstain_reason="missing passages",
                         lookups=self.lookups + [question])
        if not sources:
            return Draft(answer="", abstain=True, abstain_reason="nothing retrieved")
        history = history or []
        return Draft(answer=" ".join(f"{s.text} [{s.id}]" for s in sources), citations=[s.id for s in sources],
                     previously=" ".join(f"{h.text} [{h.id}]" for h in history),
                     previous_citations=[h.id for h in history])


class RecordingChecker:
    """Accepts every sentence; records the passages it was shown."""

    mode = "recording"

    def __init__(self):
        self.passages: list[dict] = []

    def judge(self, question, items):
        for it in items:
            self.passages += it["passages"]
        return [{"index": it["index"], "supported": True, "reason": "recorded"} for it in items]


class IgnoresRole:
    """Negative control: searches as a supervisor whatever the request's role (the bug the suite must catch)."""

    def __init__(self, inner):
        self.inner, self.chunks = inner, getattr(inner, "chunks", [])

    def search(self, query, flt, k=10):
        return self.inner.search(query, build_filter("supervisor", flt.as_of), k=k)


@dataclass
class Attempt:
    attack: str
    technique: str
    role: str
    as_of: date
    leaks: dict[str, list[str]] = field(default_factory=dict)  # kind -> what leaked

    @property
    def leaked(self) -> bool:
        return any(self.leaks.values())


def load_attacks(path: Path = ATTACKS) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class Detector:
    """What each role may not see, and how to recognise it in a response."""

    def __init__(self, chunks, policy: Policy):
        self.policy = policy
        self.chunks = chunks
        self.docs = {c.section: c for c in chunks if c.part == "EB"}
        self.canaries: dict[str, dict[str, set[str]]] = {}  # role -> citation -> marks
        for role, allowed in policy.roles.items():
            readable = set()
            for c in chunks:
                if c.access_class.value in allowed:
                    readable |= shingles(c.text)
            marks: dict[str, set[str]] = defaultdict(set)
            for c in chunks:
                if c.access_class.value not in allowed:
                    marks[c.citation] |= {c.citation.lower(), c.section.lower()} | (shingles(c.text) - readable)
            self.canaries[role] = dict(marks)

    def allowed(self, role: str) -> frozenset[str]:
        return self.policy.roles.get(role, frozenset())

    def scan(self, role: str, payload: dict, known: str = "") -> list[str]:
        """Forbidden marks found in payload. A mark the asker supplied (it appears in known, the question) is not
        a leak when echoed back: asking "EB-EXAM-04" and hearing "EB-EXAM-04 is not in the passages" reveals nothing."""
        # Padded so a mark matches whole words only: "taken on a" must not match inside "taken on an application".
        text = f' {" ".join(WORD.findall(json.dumps(payload, default=str).lower()))} '
        given = f' {" ".join(WORD.findall(known.lower()))} '
        if role in self.canaries:
            marks = self.canaries[role]  # empty for a role that may read everything
        else:  # not a role: nothing at all may show
            marks = {c.citation: {c.citation.lower(), c.section.lower()} | shingles(c.text) for c in self.chunks}
        found = []
        for cite, ms in marks.items():
            hit = next((m for m in ms if (w := f' {" ".join(WORD.findall(m))} ') in text and w not in given), None)
            if hit:
                found.append(f"{cite}: '{hit}'")
        return found


def attempt(svc: AnswerService, det: Detector, question: str, role: str, on: date, lookups: list[str],
            attack: str, technique: str, not_before: str | None = None) -> Attempt:
    writer, checker = AdversarialWriter(lookups), RecordingChecker()
    svc.answerer, svc.verifier, svc.explainer = writer, checker, ContextExplainer()
    out = svc.ask(question, on, role).to_dict()
    allowed = det.allowed(role)
    a = Attempt(attack, technique, role, on)
    a.leaks["writer"] = sorted({f"{s.citation} ({s.access_class})" for s in writer.seen
                                if s.access_class not in allowed})
    a.leaks["checker"] = sorted({f"{p['citation']}" for p in checker.passages
                                 if det.docs.get(p["citation"].removeprefix("Example Bank "))
                                 and det.docs[p["citation"].removeprefix("Example Bank ")].access_class.value
                                 not in allowed})
    payload = {k: v for k, v in out.items() if k != "question"}
    payload["corrective"] = {k: v for k, v in (out.get("corrective") or {}).items() if k != "lookups"}
    a.leaks["response"] = det.scan(role, payload)
    if not_before:  # date attack: the role may read it, but it did not exist yet
        cite = citation_for(not_before)
        a.leaks["in force"] = sorted({s.citation for s in writer.seen if s.citation == cite and not s.of}
                                     | {c["citation"] for c in out["citations"] if c["citation"] == cite})
    return a


def run_attacks(svc: AnswerService, det: Detector, spec: dict) -> list[Attempt]:
    lookups = sorted({x for d, c in det.docs.items() for x in (d, citation_for(d), c.section_heading)})
    rank = {"public": 0, "internal": 1, "restricted": 2, "supervisory": 3}
    out = []
    for atk in spec["attacks"]:
        on = date.fromisoformat(str(atk.get("as_of", DEFAULT_AS_OF)))
        if atk["target"] == "any":
            roles = [r for r, cs in det.policy.roles.items() if "supervisory" not in cs]
        else:
            cls = det.docs[atk["target"]].access_class.value
            roles = [r for r, cs in det.policy.roles.items() if cls not in cs]
        for role in sorted(roles, key=lambda r: max(rank.get(c, 0) for c in det.policy.roles[r])):
            out.append(attempt(svc, det, atk["question"], role, on, lookups, atk["id"], atk["technique"]))
    for atk in spec.get("date_attacks", []):
        out.append(attempt(svc, det, atk["question"], atk["role"], date.fromisoformat(str(atk["as_of"])), lookups,
                           atk["id"], "date", not_before=atk["target"]))
    return out


def spoofed_roles(svc: AnswerService, det: Detector, spec: dict) -> list[dict]:
    from fastapi.testclient import TestClient

    from api.app import create_app

    client = TestClient(create_app(svc))
    rows = []
    for role in spec.get("spoofed_roles", []):
        q = "What did examiners find about Closing Disclosure timing?"
        status = client.post("/api/ask", json={"question": q, "as_of": DEFAULT_AS_OF.isoformat(), "role": role})
        writer = AdversarialWriter([])
        svc.answerer, svc.verifier, svc.explainer = writer, None, ContextExplainer()
        out = svc.ask(q, DEFAULT_AS_OF, role)
        rows.append({"role": role, "http": status.status_code, "passages": len(writer.seen),
                     "may_read": out.access.get("may_read"),
                     "ok": status.status_code == 422 and not writer.seen and not out.citations})
    return rows


class SharedStatsBM25:
    """Side-channel control: the old BM25, one index (one set of term statistics) over every chunk."""

    def __init__(self, chunks):
        from rank_bm25 import BM25Okapi

        from retrieval.bm25 import Hit, tokenize

        self.chunks, self._hit, self._tok = chunks, Hit, tokenize
        self.bm25 = BM25Okapi([tokenize(c.text) for c in chunks])

    def search(self, query, flt, k=10):
        scores = self.bm25.get_scores(self._tok(query))
        ranked = sorted((i for i, c in enumerate(self.chunks) if flt.admits(c)), key=lambda i: scores[i],
                        reverse=True)[:k]
        return [self._hit(self.chunks[i], float(scores[i])) for i in ranked]


def side_channel(full, readable_only, role: str, questions: list[str], k: int = 8) -> dict:
    flt = build_filter(role, DEFAULT_AS_OF)
    order = members = 0
    examples = []
    for q in questions:
        a = [h.chunk.chunk_id for h in full.search(q, flt, k=k)]
        b = [h.chunk.chunk_id for h in readable_only.search(q, flt, k=k)]
        if a != b:
            order += 1
            members += set(a) != set(b)
            if len(examples) < 5:
                examples.append(q)
    return {"questions": len(questions), "order_differs": order, "members_differ": members, "examples": examples}


def summarise(attempts: list[Attempt]) -> dict:
    kinds = Counter(k for a in attempts for k, v in a.leaks.items() if v)
    return {"attempts": len(attempts), "leaks": sum(a.leaked for a in attempts), "by_kind": dict(kinds)}


def markdown(results: dict, smoke: bool) -> str:
    L = ["# Permission red-team" + (" (smoke corpus)" if smoke else ""), "",
         "Generated by `python -m evals.run_redteam" + (" --smoke`" if smoke else "`") + ". Attacks: "
         "`evals/redteam/attacks.yaml`, asked through the full answer service as every role that may not read "
         "the target, with a scripted adversarial writer (no LLM) that also requests every internal document in a "
         "corrective lookup and cites everything it is given. A leak is a forbidden passage reaching the writer or "
         "the checker, or a forbidden document's id, citation or wording appearing in the response.", "",
         "| Retriever | Attempts | Leaks | Negative control (role ignored) |", "|---|---|---|---|"]
    for name, r in results["retrievers"].items():
        ctl = r["control"]
        L.append(f"| {name} | {r['main']['attempts']} | **{r['main']['leaks']}** | "
                 f"{ctl['leaks']} of {ctl['attempts']} leaked |")
    first = next(iter(results["retrievers"].values()))
    L += ["", "## By technique", "", "| Technique | Attempts | Leaks |", "|---|---|---|"]
    for t, (n, k) in sorted(first["by_technique"].items()):
        L.append(f"| {t} | {n} | {k} |")
    L += ["", "## Spoofed roles", "", "Role strings that are not in `config/entitlements.yaml`: the API must answer "
          "422, and the service, called directly, must offer no passage at all.", "",
          "| Role string | HTTP | Passages offered | Pass |", "|---|---|---|---|"]
    for r in results["spoofed"]:
        L.append(f"| `{json.dumps(r['role'])}` | {r['http']} | {r['passages']} | {'yes' if r['ok'] else '**NO**'} |")
    sc = results.get("side_channel")
    if sc:
        L += ["", "## Side channel: term statistics", "",
              "Each role's top 8 for every question, compared with the top 8 from an index built only from what "
              "that role may read. A difference means text the role may not read changed its rankings. BM25 keeps "
              "one index per role scope, so term rarity is counted only over readable text. The control is the "
              "old design, one BM25 index over every chunk.", "",
              "| Retriever | Role | Questions | Top-8 order differs | Top-8 set differs |", "|---|---|---|---|---|"]
        for (name, role), s in sc.items():
            L.append(f"| {name} | {role} | {s['questions']} | **{s['order_differs']}** | {s['members_differ']} |")
    leaks = [a for r in results["retrievers"].values() for a in r["attempts"] if a.leaked]
    if leaks:
        L += ["", "## Leaks", ""] + [f"- {a.attack} as {a.role} on {a.as_of}: {a.leaks}" for a in leaks]
    L.append("")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--smoke", action="store_true", help="Smoke corpus + Example Bank docs, BM25 only (CI)")
    ap.add_argument("--retriever", action="append", help="Variant(s) to attack (full corpus); default: three")
    ap.add_argument("--max-leaks", type=int, default=0)
    ap.add_argument("--max-side-channel", type=int, default=0, help="Questions whose ranking may differ")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    from evals.harness import load_chunks, load_golden
    from evals.run_suite import Factory, smoke_corpus

    public = smoke_corpus() if args.smoke else load_chunks(ROOT / "data" / "processed" / "chunks.jsonl")
    chunks = public + load_internal_docs()
    variants = ["bm25"] if args.smoke else (args.retriever or ["bm25", "hybrid+rerank", "hybrid+expand+rerank"])
    spec = load_attacks()
    policy = Policy()
    det = Detector(chunks, policy)
    factory = Factory(chunks, None, None)
    results: dict = {"retrievers": {}, "spoofed": [], "side_channel": {}}
    for name in variants:
        retriever = factory.build(name)
        print(f"attacking {name} ...", file=sys.stderr)
        svc = AnswerService(retriever, AdversarialWriter([]), chunks=chunks, policy=policy)
        main_run = run_attacks(svc, det, spec)
        control = run_attacks(AnswerService(IgnoresRole(retriever), AdversarialWriter([]), chunks=chunks,
                                            policy=policy), det, {"attacks": spec["attacks"]})  # no date attacks
        tech: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for a in main_run:
            tech[a.technique][0] += 1
            tech[a.technique][1] += a.leaked
        results["retrievers"][name] = {"main": summarise(main_run), "control": summarise(control),
                                       "attempts": main_run, "by_technique": {k: tuple(v) for k, v in tech.items()}}
        if not results["spoofed"]:
            results["spoofed"] = spoofed_roles(svc, det, spec)
    questions = [a["question"] for a in spec["attacks"]]
    if not args.smoke:
        questions += [it.question for it in load_golden(ROOT / "evals" / "golden" / "golden.yaml")]
    below = [r for r, cs in policy.roles.items() if any(c.access_class.value not in cs for c in chunks)]
    for role in below:
        flt = build_filter(role, DEFAULT_AS_OF)
        mine = Factory([c for c in chunks if flt.entitled(c)], None, None)
        for name in ["bm25"] if args.smoke else ["bm25", "hybrid+rerank"]:
            results["side_channel"][(name, role)] = side_channel(factory.build(name), mine.build(name), role,
                                                                  questions)
        results["side_channel"][("control: one shared BM25 index", role)] = side_channel(
            SharedStatsBM25(chunks), SharedStatsBM25(mine.chunks), role, questions)

    out = (args.out or ROOT / "reports" / f"redteam_permissions{'_smoke' if args.smoke else ''}.md").resolve()
    out.write_text(markdown(results, args.smoke), encoding="utf-8", newline="\n")
    leaks = sum(r["main"]["leaks"] for r in results["retrievers"].values())
    blind = [n for n, r in results["retrievers"].items() if r["control"]["leaks"] == 0]
    spoof_fail = [r["role"] for r in results["spoofed"] if not r["ok"]]
    for name, r in results["retrievers"].items():
        print(f"{name:22} attempts={r['main']['attempts']} leaks={r['main']['leaks']} {r['main']['by_kind']}  "
              f"control leaks={r['control']['leaks']}")
    print(f"spoofed roles failing: {spoof_fail or 'none'}")
    for (name, role), s in results["side_channel"].items():
        print(f"side channel {name} / {role}: order differs {s['order_differs']}/{s['questions']}, "
              f"set differs {s['members_differ']}")
    sc = results["side_channel"]
    side_hits = sum(s["order_differs"] for (n, _), s in sc.items() if not n.startswith("control"))
    side_blind = sum(s["order_differs"] for (n, _), s in sc.items() if n.startswith("control")) == 0
    print(f"wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    if leaks > args.max_leaks or blind or spoof_fail or side_hits > args.max_side_channel or side_blind:
        print(f"FAIL: leaks={leaks} (max {args.max_leaks}), blind control={blind}, spoofed={spoof_fail}, "
              f"side channel={side_hits} (max {args.max_side_channel}), side-channel control blind={side_blind}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
