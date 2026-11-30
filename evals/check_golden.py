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

from evals.harness import GoldenItem, chunk_matches, load_chunks, load_golden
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


def cited_in_force(chunks: list[Chunk], citation: str, on: date, part: str | None = None) -> list[Chunk]:
    return sorted((c for c in chunks if chunk_matches(citation, part, c) and c.in_force_on(on)),
                  key=lambda c: c.citation)


def point_coverage(point: str, text: str) -> float:
    words = set(tokenize(point))
    if not words:
        return 1.0
    have = set(tokenize(text))
    return len(words & have) / len(words)


CORPUS_TITLE = "12"  # every part in config/corpus.yaml is in title 12; corpus_parts() checks this


def corpus_parts() -> set[str]:
    cfg = yaml.safe_load((ROOT / "config" / "corpus.yaml").read_text(encoding="utf-8"))
    if {str(p["title"]) for p in cfg["parts"]} != {CORPUS_TITLE}:
        raise ValueError("corpus spans another CFR title; make the abstain check title-aware per part")
    return {str(p["part"]) for p in cfg["parts"]}


def check_items(items: list[GoldenItem], chunks: list[Chunk], parts: set[str]) -> list[ItemReport]:
    by_question: dict[str, list[GoldenItem]] = defaultdict(list)
    for it in items:
        by_question[it.question.strip().lower()].append(it)

    reports = []
    for it in items:
        rep = ItemReport(it)
        for cite in it.expected_citations:
            hits = cited_in_force(chunks, cite, it.as_of, it.part)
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
                early = [c for cite in o.expected_citations for c in cited_in_force(chunks, cite, it.as_of, o.part)]
                rep.checks.append(Check("abstain", not early,
                                        f"{o.id}'s citations in force on {it.as_of}: {len(early)}"))
            elif o.expected_citations == it.expected_citations and it.expected_citations:
                mine = {c.text for cite in it.expected_citations
                        for c in cited_in_force(chunks, cite, it.as_of, it.part)}
                theirs = {c.text for cite in o.expected_citations
                          for c in cited_in_force(chunks, cite, o.as_of, o.part)}
                rep.checks.append(Check("as_of_pair", mine != theirs,
                                        f"cited text differs between {it.as_of} and {o.as_of}: {mine != theirs}"))

        if it.should_abstain and not twins:
            text = " ".join(it.answer_points)
            # "17 CFR 240.15l-1" / "12 CFR Part 330": title-qualified, so another title's part is outside
            # even if its number matches ours. A bare "Part 330" is read as title 12 (the corpus's title).
            cfr = re.findall(r"\b(\d{1,2}) CFR (?:Part )?(\d{1,4})\b", text)
            bare = re.findall(r"(?<!CFR )\bPart (\d{3,4})\b", text)
            named = {(t, p) for t, p in cfr} | {(CORPUS_TITLE, p) for p in bare}
            outside = sorted(f"{t} CFR {p}" for t, p in named if t != CORPUS_TITLE or p not in parts)
            if outside:
                rep.checks.append(Check("abstain", True, f"names {', '.join(outside)}, not in the corpus"))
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
    if it.part:
        return it.part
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


def load_proposals(path: Path) -> dict[str, dict]:
    """evals/golden/proposals.yaml: suggested corrections per item, never applied automatically."""
    if not path.exists():
        return {}
    return {p["id"]: p for p in (yaml.safe_load(path.read_text(encoding="utf-8")) or [])}


def check_proposal(it: GoldenItem, prop: dict, chunks: list[Chunk]) -> tuple[list[Check], list[Chunk]]:
    """The same screen as for the draft, run on the proposed citations and answer points."""
    checks: list[Check] = []
    cited: list[Chunk] = []
    for cite in prop.get("citations", []):
        hits = cited_in_force(chunks, cite, it.as_of, it.part)
        cited += hits
        checks.append(Check("proposed_citation_in_force", bool(hits),
                            f"{cite}: {len(hits)} chunk(s) in force on {it.as_of}"))
    pool = cited or [c for cite in it.expected_citations for c in cited_in_force(chunks, cite, it.as_of, it.part)]
    text = "\n".join(c.text for c in pool)
    if pool:
        for pt in prop.get("answer_points", []):
            cov = point_coverage(pt, text)
            checks.append(Check("proposed_answer_points", cov >= POINT_THRESHOLD or None,
                                f"{cov:.0%} of the content words of '{pt}' appear in the cited text"))
    return checks, cited


def _quotes(chunks: list[Chunk], on: date, part: str | None, limit: int = 8) -> list[str]:
    out = []
    for c in chunks[:limit]:
        text = c.text if len(c.text) <= 700 else c.text[:700] + " …"
        out += [f"> [`{c.citation}`]({ecfr_url(c.citation, on, part)}) (in force {c.valid_from} → "
                f"{c.valid_to or 'today'}): {text}", ">"]
    if len(chunks) > limit:
        out.append(f"> … and {len(chunks) - limit} more chunks under these citations")
    return out


def _mark(c: Check) -> str:
    return f"- {({True: 'pass', False: 'FAIL', None: 'review'})[c.ok]} · {c.name}: {c.detail}"


def _proposal_kind(prop: dict) -> str:
    if prop.get("citations") and prop.get("answer_points"):
        return "citations + answer"
    if prop.get("citations"):
        return "citations"
    if prop.get("answer_points"):
        return "answer points"
    return "flag only" if prop else "—"


def worksheet_markdown(reports: list[ItemReport], results: dict | None, proposals: dict[str, dict],
                       chunks: list[Chunk] | None = None) -> str:
    """One section per item. `chunks` (the corpus) is needed only to show proposed citations' text."""
    counts = {v: sum(r.verdict == v for r in reports) for v in ("OK", "REVIEW", "FIX")}
    pending = [r for r in reports if r.item.status != "verified"]
    lines = [
        "# Golden set verification worksheet",
        "",
        "Generated by `python -m evals.check_golden --worksheet`. Every eCFR link opens the regulation "
        "**as it read on the item's as-of date**, at the cited paragraph. For each pending item: open the "
        "links, compare with the cached text, decide on the proposal (from `evals/golden/proposals.yaml`; "
        "nothing in it is applied automatically), and fill in the checklist. Only then copy what you "
        "accept into `evals/golden/golden.yaml`, set `status: verified` and the three `verified_*` fields.",
        "",
        f"Items: {len(reports)} ({len(reports) - len(pending)} verified, {len(pending)} pending). Mechanical "
        f"checks on the current drafts: {counts['OK']} OK, {counts['REVIEW']} need review, {counts['FIX']} "
        "need a fix.",
        "",
        "| Item | as of | Status | Draft checks | Proposal | Best variant's rank |",
        "|---|---|---|---|---|---|",
    ]
    for r in reports:
        lines.append(f"| [{r.item.id}](#{r.item.id}) | {r.item.as_of} | {r.item.status} | **{r.verdict}** | "
                     f"{_proposal_kind(proposals.get(r.item.id, {}))} | {_first_rank(r.item.id, results)} |")

    for r in reports:
        it = r.item
        part = it_part(it)
        prop = proposals.get(it.id, {})
        cites_md = ", ".join(f"`{c}`" for c in it.expected_citations) or "(none)"
        tag = "" if it.status == "verified" else " (draft)"
        lines += ["", f"## {it.id}", "",
                  f"**Question:** {it.question}  ",
                  f"**As of:** {it.as_of} · **Role:** {it.role} · **Should abstain:** {it.should_abstain} · "
                  f"**Status:** {it.status}  ",
                  f"**Expected citations{tag}:** {cites_md}  ",
                  f"**Answer points{tag}:** " + ("; ".join(it.answer_points) or "(none)"), ""]
        if it.status == "verified":
            lines += [f"Verified by {it.verified_by} on {it.verified_on}: {it.verified_source}", ""]
        if flag := prop.get("flag"):
            lines += [f"> **Flag:** {flag}", ""]

        lines += ["Mechanical checks (draft):", ""]
        lines += [_mark(c) for c in r.checks] or ["- (none apply)"]
        if r.cited:
            lines += ["", f"Cached text in force on {it.as_of}, each linked to its paragraph in the eCFR:", ""]
            lines += _quotes(r.cited, it.as_of, part)
        elif it.expected_citations:
            lines += ["", "eCFR on the as-of date:", ""]
            lines += [f"- `{c}`: {ecfr_url(c, it.as_of, part)}" for c in it.expected_citations]

        new_cites = prop.get("citations", [])
        new_points = prop.get("answer_points", [])
        if new_cites or new_points:
            pchecks, pcited = check_proposal(it, prop, chunks or [])
            lines += ["", "### Proposed (not applied)", ""]
            if new_cites:
                lines.append("Citations: " + ", ".join(f"[`{c}`]({ecfr_url(c, it.as_of, part)})" for c in new_cites))
            if new_points:
                lines += ["", "Answer points:", ""] + [f"- {pt}" for pt in new_points]
            if pchecks:
                lines += ["", "Checks on the proposal:", ""] + [_mark(c) for c in pchecks]
            shown = {x.chunk_id for x in r.cited}
            extra = [c for c in pcited if c.chunk_id not in shown]
            if extra:
                lines += ["", "Cached text for the proposed citations not shown above:", ""]
                lines += _quotes(extra, it.as_of, part)
        if refs := prop.get("references"):
            lines += ["", "Also open (as of the same date):", ""]
            lines += [f"- `{ref}`: {ecfr_url(ref, it.as_of, ref.split('.')[0])}" for ref in refs]

        if it.status == "verified":
            continue
        cites = new_cites or it.expected_citations
        points = new_points or it.answer_points
        source = ecfr_url(cites[0], it.as_of, part) if cites else "<the eCFR page you checked>"
        lines += ["", "Checklist:", "",
                  "- [ ] I opened the eCFR links above; the text on the as-of date matches the cached text",
                  "- [ ] The cited paragraph(s) answer the question on that date",
                  "- [ ] No other paragraph is needed for a complete answer (else add it)",
                  "- [ ] Every answer point is stated in the cited text",
                  "- [ ] The question is phrased as a user would ask it, not copied from the regulation",
                  "- [ ] I decided on the flag and the proposal (accept, change, or reject)",
                  "", "If you accept the proposal as is, the item becomes:", "", "```yaml",
                  "  expected_citations: [" + ", ".join(f'"{c}"' for c in cites) + "]",
                  "  answer_points: [" + ", ".join(f'"{pt}"' for pt in points) + "]",
                  "  status: verified", "  verified_by: <name>", "  verified_on: <YYYY-MM-DD>",
                  f"  verified_source: {source}", "```"]
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chunks", type=Path, default=ROOT / "data" / "processed" / "chunks.jsonl")
    ap.add_argument("--golden", type=Path, default=ROOT / "evals" / "golden" / "golden.yaml")
    ap.add_argument("--results", type=Path, default=None,
                    help="evals/results/<variant>_latest.json to show each item's rank (default: best by recall)")
    ap.add_argument("--proposals", type=Path, default=ROOT / "evals" / "golden" / "proposals.yaml")
    ap.add_argument("--worksheet", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "golden_worksheet.md")
    args = ap.parse_args(argv)

    if not args.chunks.exists():
        print(f"No corpus at {args.chunks}. Run: python -m ingest.flow --offline", file=sys.stderr)
        return 2
    chunks = load_chunks(args.chunks)
    reports = check_items(load_golden(args.golden), chunks, corpus_parts())
    proposals = load_proposals(args.proposals)
    unknown = sorted(set(proposals) - {r.item.id for r in reports})
    if unknown:
        print(f"proposals for unknown items: {unknown}", file=sys.stderr)
        return 2
    for r in reports:
        print(f"{r.verdict:6} {r.item.id}")
        for c in r.checks:
            if c.ok is not True:
                print(f"         {'FAIL' if c.ok is False else 'review'} {c.name}: {c.detail}")
        if r.item.id in proposals:
            for c in check_proposal(r.item, proposals[r.item.id], chunks)[0]:
                if c.ok is not True:
                    print(f"         proposal {'FAIL' if c.ok is False else 'review'} {c.name}: {c.detail}")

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
        md = worksheet_markdown(reports, results, proposals, chunks)
        if results:
            md = md.replace("| Best variant's rank |", f"| Rank in `{results['retriever']}` |", 1)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8", newline="\n")
        print(f"wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}")
    return 1 if any(r.verdict == "FIX" for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
