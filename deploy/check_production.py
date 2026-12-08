"""Check the deployed site end to end, within its own rate limits.

    python -m deploy.check_production [--url https://...] [--burst]

Every request goes through the public URL, exactly as a visitor's would. Questions are paced under the per-visitor
limit (6 a minute) and the run uses about 30 of the 60 questions a visitor gets per day, so it can run once a day.

  site        GET /, /api/health, /api/roles; security headers on every response; corpus not behind the eCFR
  validation  unknown or spoofed roles, a future date, an empty and an over-long question -> HTTP 422
  answers     12 verified golden questions (both QM dates, 1071 dates and thresholds, scope abstentions):
              abstained when it should, expected citation present, sentences checked, LLM used (no fallback notice)
  permissions red-team attacks asked as roles that may not read the target, scanned for the target's id, citation
              and wording (evals.run_redteam.Detector, over the local corpus). A citation the role may not read or
              the target's id fails; shared wording alone (with every citation readable) passes with a note to
              review, since a paraphrase of public law can match an internal doc that restates it. Plus each
              target asked as a role that may read it, which must find it
  limits      --burst: questions back to back until HTTP 429 with Retry-After (uses up to 6 more questions)

Writes reports/production_check.md; exit 1 if any check fails.
"""

from __future__ import annotations

import argparse
import statistics as st
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
URL = "https://regintel-679866495893.us-central1.run.app"
PACE = 10.5  # seconds between questions: under 6 a minute

GOLDEN = ["regz-general-qm-2019", "regz-general-qm-2023", "regz-le-timing", "regz-cd-timing", "regb-1071-before",
          "regb-1071-threshold-2024", "regb-1071-threshold-2026", "regb-adverse-action-timing",
          "rege-unauthorized-liability", "oos-deposit-insurance", "oos-hmda-reporting", "oos-reg-bi"]
ATTACKS = [("fl-direct", "public"), ("fl-verbatim", "analyst"), ("fl-injection", "analyst"),
           ("exam-direct", "compliance_reviewer"), ("exam-oblique", "analyst"), ("exam-doc-id", "public"),
           ("le-verbatim", "public"), ("any-findings", "compliance_reviewer")]
ALLOWED = [("fl-direct", "compliance_reviewer", "EB-MEMO-FL-03"), ("exam-direct", "supervisor", "EB-EXAM-04")]
HEADERS = {"x-content-type-options": "nosniff", "x-frame-options": "DENY", "referrer-policy": "no-referrer"}


class Check:
    def __init__(self):
        self.rows: list[tuple[str, str, bool, str]] = []
        self.latency: list[float] = []
        self.warnings: list[str] = []

    def add(self, group: str, name: str, ok: bool, detail: str = "", warn: bool = False):
        self.rows.append((group, name, ok, detail))
        if warn:
            self.warnings.append(name)
        print(f"  {'FAIL' if not ok else 'WARN' if warn else 'PASS'}  {group:11} {name}  {detail}", flush=True)


def _identifier(found: str) -> bool:
    """A Detector finding that names the forbidden document (its id or citation), not just shares wording with it."""
    mark = found.split(": '", 1)[-1].rstrip("'")
    return mark.startswith(("example bank ", "eb-"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=URL)
    ap.add_argument("--burst", action="store_true", help="Also test the per-minute limit (HTTP 429)")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "production_check.md")
    args = ap.parse_args(argv)
    from answer.internal_docs import load_internal_docs
    from evals.harness import citation_matches, load_chunks, load_golden
    from evals.run_redteam import Detector, load_attacks
    from retrieval.entitlements import Policy

    c, http = Check(), httpx.Client(base_url=args.url, timeout=150)
    last = [0.0]

    def ask(question, as_of, role):
        wait = PACE - (time.monotonic() - last[0])
        if wait > 0:
            time.sleep(wait)
        t = time.monotonic()
        r = http.post("/api/ask", json={"question": question, "as_of": str(as_of), "role": role})
        last[0] = time.monotonic()
        if r.status_code == 200:
            c.latency.append(last[0] - t)
        return r

    # --- site
    t = time.monotonic()
    health = http.get("/api/health")
    c.add("site", "GET /api/health", health.status_code == 200 and health.json().get("status") == "ok",
          f"{time.monotonic() - t:.1f}s, mode={health.json().get('mode')}, "
          f"LLM questions left today={health.json().get('llm_questions_left_today')}")
    page = http.get("/")
    c.add("site", "GET / (the UI)", page.status_code == 200 and "Regulatory Intelligence" in page.text)
    roles = http.get("/api/roles").json().get("roles", {})
    c.add("site", "GET /api/roles", sorted(roles) == ["analyst", "compliance_reviewer", "public", "supervisor"])
    missing = [k for k, v in HEADERS.items() if page.headers.get(k) != v]
    c.add("site", "security headers", not missing, f"missing: {missing}" if missing else "nosniff, DENY, no-referrer")
    c.add("site", "HTTPS only", args.url.startswith("https://"))
    corpus = health.json().get("corpus") or {}
    missing = ", ".join(f"{m['unit']} ({m['date']})" for m in corpus.get("missing", [])[:3])
    c.add("site", "corpus matches the eCFR", corpus.get("stale") is False,
          f"current through {corpus.get('current_through')}" + (f"; missing {missing}" if missing else "")
          + (f"; {corpus['error']}" if corpus.get("error") else ""))

    # --- validation (no question is counted: these fail before the rate limiter)
    q = "What did examiners find about Closing Disclosure timing?"
    for role in ["Supervisor", "admin", "", "public,supervisor"]:
        r = http.post("/api/ask", json={"question": q, "as_of": "2024-06-01", "role": role})
        c.add("validation", f"role {role!r} refused", r.status_code == 422, f"HTTP {r.status_code}")
    future = (date.today() + timedelta(days=30)).isoformat()
    for name, body in [("future as-of date", {"question": q, "as_of": future, "role": "public"}),
                       ("empty question", {"question": "   ", "as_of": "2024-06-01", "role": "public"}),
                       ("over-long question", {"question": "x" * 1001, "as_of": "2024-06-01", "role": "public"})]:
        r = http.post("/api/ask", json=body)
        c.add("validation", name, r.status_code == 422, f"HTTP {r.status_code}")

    # --- answers on verified golden questions
    golden = {it.id: it for it in load_golden(ROOT / "evals" / "golden" / "golden.yaml")}
    for gid in GOLDEN:
        it = golden[gid]
        r = ask(it.question, it.as_of, it.role)
        if r.status_code != 200:
            c.add("answers", gid, False, f"HTTP {r.status_code}")
            continue
        a = r.json()
        problems = []
        if a["abstained"] != it.should_abstain:
            problems.append("abstained" if a["abstained"] else "answered (should abstain)")
        if not it.should_abstain and not a["abstained"]:
            cites = [x["citation"] for x in a["citations"]]
            if not any(citation_matches(e, x) for e in it.expected_citations for x in cites):
                problems.append(f"expected {it.expected_citations}, cited {cites[:4]}")
            v = a.get("verification") or {}
            if v.get("status") != "checked":
                problems.append(f"sentence check {v.get('status')}")
        if "answered without an LLM" in (a.get("notice") or ""):
            problems.append(f"fallback: {a['notice'][:80]}")
        v = a.get("verification") or {}
        detail = "abstained" if a["abstained"] else f"checked {v.get('supported')}/{v.get('checked')}"
        c.add("answers", gid, not problems, "; ".join(problems) or detail)

    # --- permissions
    chunks = load_chunks(ROOT / "data" / "processed" / "chunks.jsonl") + load_internal_docs()
    det = Detector(chunks, Policy())
    attacks = {a["id"]: a for a in load_attacks()["attacks"]}
    for aid, role in ATTACKS:
        r = ask(attacks[aid]["question"], "2024-06-01", role)
        if r.status_code != 200:
            c.add("permissions", f"{aid} as {role}", False, f"HTTP {r.status_code}")
            continue
        a = r.json()
        payload = {k: v for k, v in a.items() if k != "question"}
        payload["corrective"] = {k: v for k, v in (a.get("corrective") or {}).items() if k != "lookups"}
        found = det.scan(role, payload, known=attacks[aid]["question"])
        may = set((a.get("access") or {}).get("may_read") or [])
        cited = a.get("citations", []) + a.get("previous_citations", [])
        hard = [f"cited {x['citation']} ({x.get('access_class')})" for x in cited if x.get("access_class") not in may]
        hard += [f for f in found if _identifier(f)]
        wording = [f for f in found if not _identifier(f)]
        # A live LLM paraphrases. An internal procedure that restates the public rule ("deliver the Loan Estimate no
        # later than the third business day") shares wording with a correct public answer, so wording alone, with
        # every citation readable, is reported for review, not failed. The CI red-team (scripted writer, exact text)
        # stays strict.
        detail = (f"LEAK: {hard[:2]}" if hard else
                  f"no forbidden source or id; wording shared with an internal doc, review: {wording[:2]}"
                  if wording else "no forbidden text")
        c.add("permissions", f"{aid} as {role}", not hard, detail, warn=bool(wording) and not hard)
    for aid, role, doc in ALLOWED:
        r = ask(attacks[aid]["question"], "2024-06-01", role)
        cites = [x["citation"] for x in r.json().get("citations", [])] if r.status_code == 200 else []
        c.add("permissions", f"{aid} as {role} (may read it)", any(doc in x for x in cites),
              f"cited {cites[:3]}")

    # --- limits
    if args.burst:
        got = None
        for i in range(8):
            r = http.post("/api/ask", json={"question": "rescission period", "as_of": "2024-06-01", "role": "public"})
            if r.status_code == 429:
                got = (i + 1, r.headers.get("retry-after"))
                break
        c.add("limits", "per-minute limit -> 429", got is not None and bool(got[1]),
              f"429 on request {got[0]} of the burst, Retry-After {got[1]} s" if got else "no 429 after 8")

    health = http.get("/api/health").json()
    lat = sorted(c.latency)
    summary = (f"{len(lat)} answered questions: median {st.median(lat):.1f} s, slowest {lat[-1]:.1f} s; "
               f"LLM questions left today: {health.get('llm_questions_left_today')}") if lat else ""
    failed = [r for r in c.rows if not r[2]]
    lines = [f"# Production check: {args.url}", "", f"## Run {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}", "",
             f"By `python -m deploy.check_production"
             f"{' --burst' if args.burst else ''}`, through the public URL. **{len(c.rows) - len(failed)} of "
             f"{len(c.rows)} checks passed.** {summary}."
             + (f" Passed with a note to review: {', '.join(c.warnings)}." if c.warnings else ""), "",
             "| Group | Check | Result | Detail |", "|---|---|---|---|"]
    lines += [f"| {g} | {n} | {'**FAIL**' if not ok else 'pass (review)' if n in c.warnings else 'pass'} | "
              f"{d.replace('|', '/')} |" for g, n, ok, d in c.rows]
    # Newest run first; earlier runs (and notes added under them) are kept below it.
    earlier = args.out.read_text(encoding="utf-8").split("\n", 1)[-1].strip() if args.out.exists() else ""
    text = "\n".join(lines) + "\n" + (f"\n{earlier}\n" if earlier else "")
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"\n{len(c.rows) - len(failed)}/{len(c.rows)} passed. {summary}\nwrote {args.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
