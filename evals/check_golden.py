"""Mechanical checks on the golden set, and the worksheet a person uses to verify it.

    python -m evals.check_golden                 # print the checks
    python -m evals.check_golden --worksheet     # also write reports/golden_worksheet.md

The project rule stays: an item is `verified` only after a person has read the cited text
in the eCFR on the item's as-of date. This script never changes an item's status. It catches
the cheap errors first, so human time goes on judgement, and it lays out, per item, the text
our cache holds for that date beside a link to the eCFR's own point-in-time page.

Checks (per item)
  citation_in_force   every expected citation has at least one chunk in force on as_of
  answer_points       each answer point's content words appear in the cited text in force
                      (a rough screen; wording may differ legitimately)
  as_of_pair          items asking the same question on two dates: the cited text differs
                      between the dates, i.e. a change really falls between them
  abstain             an abstention item's paired question is not answerable on its date,
                      or the part it names is outside the corpus
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from evals.harness import GoldenItem, citation_matches, load_chunks, load_golden
from ingest.metadata import Chunk
from retrieval.bm25 import tokenize

ROOT = Path(__file__).resolve().parent.parent
POINT_THRESHOLD = 0.6  # share of an answer point's content words that must appear in the cited text


@dataclass
class Check:
    name: str
    ok: bool | None  # None = needs a person (cannot be decided mechanically)
    detail: str


@dataclass
class ItemReport:
    item: GoldenItem
    checks: list[Check] = field(default_factory=list)
    cited: list[Chunk] = field(default_factory=list)  # chunks in force on as_of under the expected citations

    @property
    def verdict(self) -> str:
        if any(c.ok is False for c in self.checks):
            return "FIX"
        if any(c.ok is None for c in self.checks):
            return "REVIEW"
        return "OK"


def cited_in_force(chunks: list[Chunk], citation: str, on: date) -> list[Chunk]:
    return sorted((c for c in chunks if citation_matches(citation, c.citation) and c.in_force_on(on)),
                  key=lambda c: c.citation)


def point_coverage(point: str, text: str) -> float:
    words = set(tokenize(point))
    if not words:
        return 1.0
    have = set(tokenize(text))
    return len(words & have) / len(words)


def corpus_parts() -> set[str]:
    cfg = yaml.safe_load((ROOT / "config" / "corpus.yaml").read_text(encoding="utf-8"))
    return {str(p["part"]) for p in cfg["parts"]}


def check_items(items: list[GoldenItem], chunks: list[Chunk], parts: set[str]) -> list[ItemReport]:
    by_question: dict[str, list[GoldenItem]] = defaultdict(list)
    for it in items:
        by_question[it.question.strip().lower()].append(it)

    reports = []
    for it in items:
        rep = ItemReport(it)
        for cite in it.expected_citations:
            hits = cited_in_force(chunks, cite, it.as_of)
            rep.cited += hits
            rep.checks.append(Check("citation_in_force", bool(hits),
                                    f"{cite}: {len(hits)} chunk(s) in force on {it.as_of}"))
        text = "\n".join(c.text for c in rep.cited)
        if rep.cited:
            for p in it.answer_points:
                cov = point_coverage(p, text)
                rep.checks.append(Check("answer_points", cov >= POINT_THRESHOLD or None,
                                        f"{cov:.0%} of the content words of '{p}' appear in the cited text"))

        twins = [o for o in by_question[it.question.strip().lower()] if o.id != it.id]
        for o in twins:
            if it.should_abstain and not it.expected_citations:
                # The twin's answer must not have been in force on this item's date.
                early = [c for cite in o.expected_citations for c in cited_in_force(chunks, cite, it.as_of)]
                rep.checks.append(Check("abstain", not early,
                                        f"{o.id}'s citations in force on {it.as_of}: {len(early)}"))
            elif o.expected_citations == it.expected_citations and it.expected_citations:
                mine = {c.text for cite in it.expected_citations for c in cited_in_force(chunks, cite, it.as_of)}
                theirs = {c.text for cite in o.expected_citations for c in cited_in_force(chunks, cite, o.as_of)}
                rep.checks.append(Check("as_of_pair", mine != theirs,
                                        f"cited text differs between {it.as_of} and {o.as_of}: {mine != theirs}"))

        if it.should_abstain and not twins:
            named = set(re.findall(r"\bPart (\d{3,4})\b", " ".join(it.answer_points)))
            outside = named - parts
            if outside:
                rep.checks.append(Check("abstain", True, f"names Part {', '.join(sorted(outside))}, not in the corpus"))
            else:
                rep.checks.append(Check("abstain", None, "out-of-corpus claim needs a person to confirm"))
        if not it.should_abstain and not it.expected_citations:
            rep.checks.append(Check("citation_in_force", False, "answerable item with no expected citation"))
        reports.append(rep)
    return reports


# ---------------------------------------------------------------- worksheet

def ecfr_url(citation: str, on: date, part: str | None = None) -> str:
    """Point-in-time eCFR page for the cited unit on the as-of date.

    '1026.19(f)(1)(ii)' -> .../on/2024-06-01/title-12/section-1026.19#p-1026.19(f)(1)(ii)
    'Comment 19(f)(1)(ii)-1' (needs `part`) -> the part's Supplement I page on that date.
    """
    if citation.startswith("Comment "):
        if not part:
            raise ValueError("a Supplement I citation needs its part to build the eCFR link")
        return (f"https://www.ecfr.gov/on/{on.isoformat()}/title-12/part-{part}/"
                f"appendix-Supplement%20I%20to%20Part%20{part}")
    section = citation.split("(")[0]
    anchor = f"#p-{citation}" if "(" in citation else ""
    return f"https://www.ecfr.gov/on/{on.isoformat()}/title-12/section-{section}{anchor}"


def it_part(it: GoldenItem) -> str | None:
    """The CFR part an item's citations belong to ('1026.19(e)' -> '1026'), for Supplement I links."""
    for c in it.expected_citations:
        if not c.startswith("Comment "):
            return c.split(".")[0]
    return None


def _first_rank(item_id: str, results: dict | None) -> str:
    if not results:
        return "n/a"
    for it in results.get("items", []):
        if it["id"] == item_id:
            return str(round(1 / it["rr"])) if it["rr"] else "not in top 10"
    return "not scored (abstention)"


def worksheet_markdown(reports: list[ItemReport], results: dict | None, notes: dict[str, str]) -> str:
    counts = {v: sum(r.verdict == v for r in reports) for v in ("OK", "REVIEW", "FIX")}
    lines = [
        "# Golden set verification worksheet",
        "",
        "Generated by `python -m evals.check_golden --worksheet`. For each item: open the eCFR link (it "
        "shows the regulation **as it read on the item's as-of date**), compare it with the cached text "
        "below, and fill in the checklist. Only then change the item's `status` to `verified` in "
        "`evals/golden/golden.yaml` and add the three `verified_*` fields shown.",
        "",
        f"Items: {len(reports)}. Mechanical checks: {counts['OK']} OK, {counts['REVIEW']} need review, "
        f"{counts['FIX']} need a fix before verification.",
        "",
        "| Item | as of | Checks | Best variant's rank |",
        "|---|---|---|---|",
    ]
    for r in reports:
        lines.append(f"| [{r.item.id}](#{r.item.id}) | {r.item.as_of} | **{r.verdict}** | "
                     f"{_first_rank(r.item.id, results)} |")
    for r in reports:
        it = r.item
        source = ecfr_url(it.expected_citations[0], it.as_of, it_part(it)) if it.expected_citations else "<url>"
        lines += ["", f"## {it.id}", "",
                  f"**Question:** {it.question}  ",
                  f"**As of:** {it.as_of} · **Role:** {it.role} · **Should abstain:** {it.should_abstain} · "
                  f"**Status:** {it.status}  ",
                  f"**Expected citations:** {', '.join(f'`{c}`' for c in it.expected_citations) or '(none)'}  ",
                  "**Answer points:** " + ("; ".join(it.answer_points) or "(none)"), ""]
        if note := notes.get(it.id):
            lines += [f"> **Flag:** {note}", ""]
        lines += ["Mechanical checks:", ""]
        for c in r.checks:
            mark = {True: "pass", False: "FAIL", None: "review"}[c.ok]
            lines.append(f"- {mark} · {c.name}: {c.detail}")
        if not r.checks:
            lines.append("- (none apply)")
        if it.expected_citations:
            lines += ["", "eCFR on the as-of date:", ""]
            for cite in it.expected_citations:
                lines.append(f"- `{cite}`: {ecfr_url(cite, it.as_of, it_part(it))}")
        if r.cited:
            lines += ["", f"Cached text in force on {it.as_of}:", ""]
            for c in r.cited[:6]:
                text = c.text if len(c.text) <= 700 else c.text[:700] + " …"
                lines.append(f"> `{c.citation}` (in force {c.valid_from} → {c.valid_to or 'today'}): {text}")
                lines.append(">")
            if len(r.cited) > 6:
                lines.append(f"> … and {len(r.cited) - 6} more chunks under these citations")
        lines += ["", "Checklist:", "",
                  "- [ ] The cited paragraph(s) answer the question on the as-of date in the eCFR",
                  "- [ ] No other paragraph is needed for a complete answer (else add it to `expected_citations`)",
                  "- [ ] Every answer point is stated in the cited text",
                  "- [ ] The question is phrased as a user would ask it, not copied from the regulation",
                  "", "When verified, set in golden.yaml:", "", "```yaml",
                  "  status: verified", "  verified_by: <name>", "  verified_on: <YYYY-MM-DD>",
                  f"  verified_source: {source}",
                  "```"]
    lines.append("")
    return "\n".join(lines)


# Findings from the week-3 diagnosis that a reviewer must settle; never applied automatically.
REVIEW_NOTES = {
    "regb-1071-after": "The expected citation is only the definition (1002.105(b)). A complete answer to "
                       "'which institutions must collect and report' may also need the duties themselves: "
                       "1002.107(a) (compile and maintain data) and 1002.109(a)(1)(i) (report it). Decide "
                       "whether to add them.",
    "regz-general-qm-2019": "Meant as an as-of pair with regz-general-qm-2023, but the two questions are worded "
                            "differently, so the pair check cannot run. Decide whether to ask one question on both "
                            "dates (a true as-of test) or keep them as two separate items.",
    "regz-general-qm-2023": "See regz-general-qm-2019: an intended as-of pair with different wording.",
    "regz-cd-timing":"1026.19(f)(1)(ii) has two in-force children: (A) the general three-business-day rule and "
                      "(B) timeshares. Confirm the item means (A) and whether it should cite (A) directly.",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chunks", type=Path, default=ROOT / "data" / "processed" / "chunks.jsonl")
    ap.add_argument("--golden", type=Path, default=ROOT / "evals" / "golden" / "golden.yaml")
    ap.add_argument("--results", type=Path, default=None,
                    help="evals/results/<variant>_latest.json to show each item's rank (default: best by recall)")
    ap.add_argument("--worksheet", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "golden_worksheet.md")
    args = ap.parse_args(argv)

    if not args.chunks.exists():
        print(f"No corpus at {args.chunks}. Run: python -m ingest.flow --offline", file=sys.stderr)
        return 2
    reports = check_items(load_golden(args.golden), load_chunks(args.chunks), corpus_parts())
    for r in reports:
        print(f"{r.verdict:6} {r.item.id}")
        for c in r.checks:
            if c.ok is not True:
                print(f"         {'FAIL' if c.ok is False else 'review'} {c.name}: {c.detail}")

    if args.worksheet:
        import json

        results = None
        path = args.results
        if path is None:
            found = sorted((ROOT / "evals" / "results").glob("*_latest.json"))
            scored = [(json.loads(p.read_text(encoding="utf-8")), p) for p in found]
            scored = [(r, p) for r, p in scored if r.get("n_scored", 0) > 3]  # skip the smoke run
            if scored:
                results, path = max(scored, key=lambda rp: (rp[0].get("recall@10", 0), rp[0].get("mrr", 0)))
        elif path.exists():
            results = json.loads(path.read_text(encoding="utf-8"))
        md = worksheet_markdown(reports, results, REVIEW_NOTES)
        if results:
            md = md.replace("| Best variant's rank |", f"| Rank in `{results['retriever']}` |", 1)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8", newline="\n")
        print(f"wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}")
    return 1 if any(r.verdict == "FIX" for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
