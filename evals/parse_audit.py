"""Parse-quality audit: every ingested unit-version re-checked against its own raw eCFR XML.

    python -m evals.parse_audit                     # all parts in config/corpus.yaml -> reports/
    python -m evals.parse_audit --part 1002         # one part
    python -m evals.parse_audit --fail-on-new       # exit 1 if any finding is not a known source error

Reproducible by construction:
  * Offline only. XML and the version index come from the data/raw cache; a request the cache
    has never answered is reported as `not_cached`, never fetched. Same cache, same report.
  * Unit-versions are enumerated exactly as `ingest.flow` does (dates before the corpus window
    collapse onto its start; removed versions skipped).
  * Output is deterministic: sorted, no wall-clock timestamps. The report carries fingerprints of
    its inputs (cache files read, chunks.jsonl) and of the parser source, so two reports can be
    compared by fingerprint first.

Checks, per unit-version (from XML):
  missing_paragraphs   every <P> that opens with a paragraph marker maps to exactly one block
  duplicate_citations  one citation used for two blocks (regulation text and appendices)
  supplement_duplicates  the same, in Supplement I commentary (eCFR repeats some comments)
  sibling_gaps         a sequence that skips: (a) then (c), (1) then (3)
  empty_blocks         blocks with no text
Checks across versions (from data/processed/chunks.jsonl):
  same_text_new_citation  a chunk's text reappears under another citation when it closes
                          (a real renumbering, or a parser that cannot make up its mind)
  flip_backs           A -> B and later B -> A with the same text: always a parser problem
  doubled_text         one chunk storing the same paragraph twice
Chunk invariants (from chunks.jsonl, against the version index and config/entitlements.yaml):
  duplicate_chunk_ids  two chunks with one chunk_id (anywhere in the corpus)
  interval_errors      valid_to not after valid_from; two chunks of one citation in force at once
  supersession_errors  superseded_by naming no chunk, or one that is not the same citation starting on
                       valid_to; a same-citation successor starting on valid_to that is not linked
  version_date_errors  valid_from / valid_to that is not a version date of the unit in the eCFR index
  access_class_errors  access_class that is not a class in config/entitlements.yaml, or not the
                       default for the chunk's kind

Findings that are errors in the eCFR source text, checked by hand, are listed in
evals/parse_audit_known.yaml with a reason; the report marks them known instead of new.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml
from lxml import etree

from ingest.chunk import _norm
from ingest.markers import ordinal, split_leading_markers
from ingest.parse import _walk, element_text, find_unit, parse_unit
from ingest.sources.ecfr import ECFRClient, UnitVersion
from ingest.sources.http import CacheMiss

ROOT = Path(__file__).resolve().parent.parent
GATED = ("not_cached", "parse_errors", "missing_paragraphs", "duplicate_citations",
         "supplement_duplicates_latest", "sibling_gaps", "empty_blocks", "units_without_text",
         "flip_backs", "doubled_text", "duplicate_chunk_ids", "interval_errors", "supersession_errors",
         "version_date_errors", "access_class_errors")


# ---------------------------------------------------------------- per unit-version checks

def sibling_gaps(blocks) -> list[tuple[str, str, str]]:
    """(citation, previous sibling, token) wherever a sibling sequence skips.

    Heading-only parents ('(b) Rules—' with no body) produce no block, so every path prefix
    is registered. A reserved range '(k)-(l)' supplies both ends.
    """
    seen: set[tuple[str, ...]] = set()
    events: list[tuple[tuple[str, ...], str]] = []
    for b in blocks:
        prefixes = [tuple(b.path[:i]) for i in range(1, len(b.path) + 1)]
        if ")-(" in b.citation and b.path:
            first = b.citation.rsplit(")-(", 1)[0].rsplit("(", 1)[1]
            prefixes.insert(len(prefixes) - 1, tuple(b.path[:-1]) + (first,))
        for pref in prefixes:
            if pref not in seen:
                seen.add(pref)
                events.append((pref, b.citation))
    gaps = []
    last_child: dict[tuple[str, ...], str] = {}
    for pref, cite in events:
        parent, tok = pref[:-1], pref[-1]
        prev = last_child.get(parent)
        last_child[parent] = tok
        if prev is None:
            continue
        steps = [ordinal(lvl, tok) - ordinal(lvl, prev) for lvl in range(1, 7)
                 if ordinal(lvl, prev) is not None and ordinal(lvl, tok) is not None]
        if steps and 1 not in steps and 0 not in steps:
            gaps.append((cite, prev, tok))
    return gaps


def marked_paragraphs(xml: str, identifier: str) -> int:
    root = etree.fromstring(xml.encode(), parser=etree.XMLParser(recover=True, huge_tree=True))
    unit = find_unit(root, identifier)
    return sum(1 for e in _walk(unit) if e.tag == "P" and split_leading_markers(element_text(e)))


def audit_unit_version(xml: str, identifier: str, unit_type: str) -> dict:
    heading, kind, blocks = parse_unit(xml, identifier, unit_type)
    counts = Counter(b.citation for b in blocks)
    rec = {
        "kind": kind.value,
        "blocks": len(blocks),
        "tables": sum(b.is_table for b in blocks),
        "duplicates": sorted(c for c, n in counts.items() if n > 1),
        # Duplicates whose copies read the same: eCFR printed the passage twice; the chunker stores it once.
        "same_text_duplicates": sorted(
            c for c, n in counts.items()
            if n > 1 and len({_norm(b.text) for b in blocks if b.citation == c}) == 1),
        "empty_blocks": sum(1 for b in blocks if not b.text.strip()),
    }
    if kind.value == "regulation":
        rec["marked_p"] = marked_paragraphs(xml, identifier)
        rec["marked_blocks"] = sum(1 for b in blocks if b.path)
        rec["gaps"] = sibling_gaps(blocks)
    return rec


def unit_versions(rows: list[UnitVersion], since: date) -> dict[str, list[tuple[date, UnitVersion]]]:
    """Exactly the (unit, date) pairs `ingest.flow.ingest_part` parses."""
    by_unit: dict[str, list[UnitVersion]] = defaultdict(list)
    for r in rows:
        by_unit[r.identifier].append(r)
    out = {}
    for ident, uvs in sorted(by_unit.items()):
        uvs.sort(key=lambda u: u.date)
        meta = {max(u.date, since): u for u in uvs}  # last row per date wins, as in the flow
        removed = {max(u.date, since) for u in uvs if u.removed}
        out[ident] = [(d, meta[d]) for d in sorted(meta) if d not in removed]
    return out


# ---------------------------------------------------------------- cross-version checks

def version_findings(chunks: list[dict]) -> dict:
    """Same text under a new citation when a chunk closes, and flip-backs among those."""
    opened = defaultdict(list)
    for c in chunks:
        opened[(c["section"], c["valid_from"], _norm(c["text"]))].append(c)
    moves = []
    for c in chunks:
        if c["valid_to"] and not c["superseded_by"] and len(c["text"]) > 30:  # citation vanished
            for n in opened.get((c["section"], c["valid_to"], _norm(c["text"])), []):
                if n["citation"] != c["citation"]:
                    moves.append((c["section"], c["valid_to"], c["citation"], n["citation"]))
    moves = sorted(set(moves))
    pairs = {(s, a, b) for s, _, a, b in moves}
    flip_backs = sorted((s, a, b) for s, a, b in pairs if (s, b, a) in pairs and a < b)
    return {"same_text_new_citation": moves, "flip_backs": flip_backs}


def doubled_text(chunks: list[dict]) -> list[str]:
    """Chunks whose text is one passage twice over: X, newline, X.

    The chunker joins same-cited pieces with newlines and must store a passage eCFR printed
    twice only once. A single repeated line is not flagged: model forms legitimately repeat
    lines ('2. Estimated annual percentage rate—Assume ...' under both A. and B. of Appendix D).
    """
    out = []
    for c in chunks:
        pieces = [_norm(p) for p in c["text"].split("\n") if p.strip()]
        half = len(pieces) // 2
        if half and len(pieces) % 2 == 0 and pieces[:half] == pieces[half:]:
            out.append(c["chunk_id"])
    return sorted(out)


def chunk_stats(chunks: list[dict]) -> dict:
    live = [c for c in chunks if c["valid_to"] is None]
    words = sorted(len(c["text"].split()) for c in live)
    return {
        "chunks": len(chunks),
        "in_force_today": len(live),
        "superseded": sum(1 for c in chunks if c["superseded_by"]),
        "closed_without_successor": sum(1 for c in chunks if c["valid_to"] and not c["superseded_by"]),
        "in_force_by_kind": dict(sorted(Counter(c["kind"] for c in live).items())),
        "in_force_tables": sum(c["is_table"] for c in live),
        "in_force_image_markers": sum("[published in eCFR as" in c["text"] for c in live),
        "in_force_words_median": words[len(words) // 2] if words else 0,
        "in_force_words_max": words[-1] if words else 0,
        "in_force_under_5_words": sum(1 for w in words if w < 5),
    }


@dataclass(frozen=True)
class Entitlements:
    classes: frozenset[str]
    defaults: dict[str, str]

    @classmethod
    def load(cls, path: Path) -> Entitlements:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
        return cls(frozenset(c for cs in cfg["roles"].values() for c in cs), dict(cfg["defaults"]))


def chunk_invariants(chunks: list[dict], id_counts: Counter, version_dates: dict[str, set[str]],
                     ent: Entitlements) -> dict[str, list[dict]]:
    """Structural invariants of one part's chunks. `id_counts` counts chunk_ids over the whole corpus."""
    out: dict[str, list[dict]] = {k: [] for k in ("duplicate_chunk_ids", "interval_errors",
                                                  "supersession_errors", "version_date_errors",
                                                  "access_class_errors")}
    by_id = {c["chunk_id"]: c for c in chunks}

    def add(check, c, detail):
        out[check].append({"unit": c["section"], "citation": c["citation"], "detail": detail})

    by_cite: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for c in chunks:
        by_cite[(c["section"], c["citation"])].append(c)
        if id_counts[c["chunk_id"]] > 1:
            add("duplicate_chunk_ids", c, f"{c['chunk_id']} used by {id_counts[c['chunk_id']]} chunks")
        if c["valid_to"] and not c["valid_from"] < c["valid_to"]:
            add("interval_errors", c, f"valid_to {c['valid_to']} not after valid_from {c['valid_from']}")
        dates = version_dates.get(c["section"], set())
        for field_ in ("valid_from", "valid_to"):
            if c[field_] and c[field_] not in dates:
                add("version_date_errors", c, f"{field_} {c[field_]} is not a version date of {c['section']}")
        if c["access_class"] not in ent.classes:
            add("access_class_errors", c, f"unknown class {c['access_class']}")
        elif c["access_class"] != ent.defaults.get(c["kind"]):
            add("access_class_errors", c, f"{c['access_class']} is not the default for {c['kind']}")
        if (s := c["superseded_by"]) is not None:
            t = by_id.get(s)
            if t is None:
                add("supersession_errors", c, f"superseded_by {s} names no chunk")
            elif (t["section"], t["citation"], t["valid_from"]) != (c["section"], c["citation"], c["valid_to"]):
                add("supersession_errors", c, f"superseded_by {s} is {t['citation']} from {t['valid_from']}")
    for cs in by_cite.values():
        cs.sort(key=lambda c: c["valid_from"])
        for a, b in zip(cs, cs[1:], strict=False):
            if a["valid_to"] is None or a["valid_to"] > b["valid_from"]:
                add("interval_errors", b, f"overlaps the chunk from {a['valid_from']}")
            elif a["valid_to"] == b["valid_from"] and a["superseded_by"] != b["chunk_id"]:
                add("supersession_errors", a, f"successor from {b['valid_from']} is not linked")
    for check in out:
        out[check].sort(key=lambda f: (f["unit"], f["citation"], f["detail"]))
    return out


# ---------------------------------------------------------------- known source errors

@dataclass
class Known:
    entries: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Known:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")) or []) if path.exists() else cls()

    def reason(self, part: str, check: str, unit: str, citation: str) -> str | None:
        for e in self.entries:
            same_place = (str(e["part"]), e["check"], e["unit"]) == (part, check, unit)
            if same_place and fnmatch.fnmatchcase(citation, e["citation"]):  # citation may use * and ?
                return e["reason"]
        return None


# ---------------------------------------------------------------- the audit

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_fingerprint() -> str:
    files = sorted((ROOT / "ingest").rglob("*.py")) + [Path(__file__)]
    h = hashlib.sha256()
    for f in files:
        h.update(f.relative_to(ROOT).as_posix().encode())
        h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def audit_part(title: int, part: str, name: str, since: date, client: ECFRClient,
               chunks: list[dict], known: Known, read_log: list[Path], ent: Entitlements,
               id_counts: Counter) -> dict:
    rows = client.versions(title, part, refresh=False)
    read_log.append(client.http._cache_path(
        f"https://www.ecfr.gov/api/versioner/v1/versions/title-{title}.json", {"part": part}, ".json"))
    plan = unit_versions(rows, since)

    findings: dict[str, list] = {k: [] for k in GATED}
    kinds = Counter()
    n_versions = 0
    supplement_dups_all = 0
    reserved_units = []
    for ident, dated in plan.items():
        latest_date = dated[-1][0] if dated else None
        unit_blocks = 0
        for d, u in dated:
            n_versions += 1
            params = {"part": part, ("appendix" if u.type == "appendix" else "section"): ident}
            path = client.http._cache_path(
                f"https://www.ecfr.gov/api/versioner/v1/full/{d.isoformat()}/title-{title}.xml", params, ".xml")
            try:
                xml = client.unit_xml(title, part, u, d)
            except CacheMiss:
                findings["not_cached"].append({"unit": ident, "date": d.isoformat()})
                continue
            read_log.append(path)
            try:
                rec = audit_unit_version(xml, ident, u.type)
            except Exception as exc:  # report, keep going
                findings["parse_errors"].append({"unit": ident, "date": d.isoformat(), "error": repr(exc)})
                continue
            kinds[rec["kind"]] += 1
            unit_blocks += rec["blocks"]
            where = {"unit": ident, "date": d.isoformat()}
            if rec["empty_blocks"]:
                findings["empty_blocks"].append({**where, "count": rec["empty_blocks"]})
            if rec["kind"] == "interpretation":
                supplement_dups_all += len(rec["duplicates"])
                if d == latest_date:
                    findings["supplement_duplicates_latest"] += [
                        {**where, "citation": c, "same_text": c in rec["same_text_duplicates"]}
                        for c in rec["duplicates"]]
            else:
                findings["duplicate_citations"] += [{**where, "citation": c} for c in rec["duplicates"]]
            if rec["kind"] == "regulation":
                if rec["marked_p"] != rec["marked_blocks"]:
                    findings["missing_paragraphs"].append(
                        {**where, "citation": "", "marked_p": rec["marked_p"], "marked_blocks": rec["marked_blocks"]})
                findings["sibling_gaps"] += [{**where, "citation": c, "after": p, "token": t}
                                             for c, p, t in rec["gaps"]]

        if dated and not unit_blocks:  # no text in any version: fine only for a '[Reserved]' unit
            unit_name = dated[-1][1].name
            if "[Reserved]" in unit_name:
                reserved_units.append(ident)
            else:
                findings["units_without_text"].append({"unit": ident, "citation": "", "name": unit_name})

    part_chunks = [c for c in chunks if c["part"] == part]
    vf = version_findings(part_chunks)
    findings["flip_backs"] = [{"unit": s, "citation": f"{a} <-> {b}"} for s, a, b in vf["flip_backs"]]
    findings["doubled_text"] = [{"unit": "", "citation": cid} for cid in doubled_text(part_chunks)]
    version_dates: dict[str, set[str]] = defaultdict(set)
    for r in rows:  # every dated row, removals included: a chunk may close on a removal date
        version_dates[r.identifier].add(max(r.date, since).isoformat())
    findings.update(chunk_invariants(part_chunks, id_counts, version_dates, ent))

    # Mark each gated finding known (with the reason) or new.
    new = 0
    for check in GATED:
        for f in findings[check]:
            r = known.reason(part, check, f.get("unit", ""), f.get("citation", ""))
            f["known"] = r
            new += r is None

    moves = vf["same_text_new_citation"]
    return {
        "part": part,
        "name": name,
        "units": sum(1 for dated in plan.values() if dated),  # units with at least one live version
        "reserved_units": sorted(reserved_units),
        "unit_versions": n_versions,
        "unit_versions_by_kind": dict(sorted(kinds.items())),
        "chunk_stats": chunk_stats(part_chunks),
        "supplement_duplicates_all_versions": supplement_dups_all,
        "same_text_new_citation": len(moves),
        "same_text_new_citation_by_date": [
            {"unit": s, "date": d, "count": n}
            for (s, d), n in sorted(Counter((s, d) for s, d, _, _ in moves).items())],
        "findings": findings,
        "new_findings": new,
    }


def run(config: Path, data: Path, parts: list[str] | None, known_path: Path,
        entitlements: Path = ROOT / "config" / "entitlements.yaml") -> dict:
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    since = date.fromisoformat(str(cfg["since"]))
    chunks_path = data / "processed" / "chunks.jsonl"
    chunks = [json.loads(line) for line in chunks_path.open(encoding="utf-8")]
    client = ECFRClient(data / "raw", offline=True)
    known = Known.load(known_path)
    ent = Entitlements.load(entitlements)
    id_counts = Counter(c["chunk_id"] for c in chunks)
    read_log: list[Path] = []
    try:
        results = [audit_part(int(p["title"]), str(p["part"]), p["name"], since, client, chunks, known,
                              read_log, ent, id_counts)
                   for p in cfg["parts"] if not parts or str(p["part"]) in parts]
    finally:
        client.close()

    h = hashlib.sha256()
    raw = data / "raw"
    for p in sorted(set(read_log)):
        h.update(p.relative_to(raw).as_posix().encode())
        h.update(_sha(p.read_bytes()).encode())
    return {
        "corpus_since": since.isoformat(),
        "fingerprints": {
            "raw_cache_files_read": len(set(read_log)),
            "raw_cache_sha256": h.hexdigest(),
            "chunks_jsonl_sha256": _sha(chunks_path.read_bytes()),
            "parser_and_audit_source_sha256": code_fingerprint(),
        },
        "parts": results,
        "new_findings": sum(r["new_findings"] for r in results),
    }


# ---------------------------------------------------------------- rendering

CHECK_LABELS = {
    "not_cached": "Unit-versions missing from the cache",
    "parse_errors": "Parse errors",
    "missing_paragraphs": "Sections where marked paragraphs != blocks",
    "duplicate_citations": "Duplicate citations (regulation text, appendices)",
    "supplement_duplicates_latest": "Duplicate citations, current Supplement I",
    "sibling_gaps": "Sibling gaps (sequence skips)",
    "empty_blocks": "Unit-versions with empty blocks",
    "units_without_text": "Units with no text that are not [Reserved]",
    "flip_backs": "Citation flip-backs across versions",
    "doubled_text": "Chunks storing doubled text",
    "duplicate_chunk_ids": "Chunks sharing a chunk_id with another chunk",
    "interval_errors": "Chunks with a bad or overlapping validity interval",
    "supersession_errors": "Chunks with a wrong or missing superseded_by link",
    "version_date_errors": "Chunks dated off the unit's eCFR version dates",
    "access_class_errors": "Chunks with an unknown or non-default access class",
}


def render_markdown(report: dict) -> str:
    parts = report["parts"]
    head = " | ".join(f"{p['name'].split(' (')[0]} ({p['part']})" for p in parts)
    sep = "|".join(["---"] * (len(parts) + 1))

    def row(label, fn):
        return f"| {label} | " + " | ".join(str(fn(p)) for p in parts) + " |"

    def found(p, check):
        fs = p["findings"][check]
        n_new = sum(1 for f in fs if f["known"] is None)
        if not fs:
            return "0"
        return f"{len(fs)} ({len(fs) - n_new} known source error{'s' if len(fs) - n_new != 1 else ''})" \
            if n_new == 0 else f"**{len(fs)} ({n_new} new)**"

    cs = lambda key: (lambda p: p["chunk_stats"][key])  # noqa: E731
    lines = [
        "# Parse-quality report",
        "",
        "Generated by `python -m evals.parse_audit` from the cached eCFR XML in `data/raw` and the chunks in",
        "`data/processed/chunks.jsonl`. Every unit-version ingested since "
        f"{report['corpus_since']} is re-parsed and checked against its own XML. The audit never fetches,",
        "so the same cache and code give the same report byte for byte.",
        "",
        f"**New findings: {report['new_findings']}.** Findings that are errors in the published eCFR text are",
        "listed in `evals/parse_audit_known.yaml` with the reason, and counted as known.",
        "",
        "## Ingestion",
        "",
        f"| | {head} |",
        f"|{sep}|",
        row("Units (sections, appendices, supplements)", lambda p: p["units"]),
        row("  of which [Reserved], no text", lambda p: len(p["reserved_units"])),
        row("Unit-versions parsed", lambda p: p["unit_versions"]),
        row("  of which regulation text", lambda p: p["unit_versions_by_kind"].get("regulation", 0)),
        row("  of which appendices", lambda p: p["unit_versions_by_kind"].get("appendix", 0)),
        row("  of which Supplement I", lambda p: p["unit_versions_by_kind"].get("interpretation", 0)),
        row("Chunks (all versions)", cs("chunks")),
        row("Chunks in force today", cs("in_force_today")),
        row("Chunks superseded by new text", cs("superseded")),
        row("Chunks closed with no successor (citation removed)", cs("closed_without_successor")),
        row("In force: tables", cs("in_force_tables")),
        row("In force: image-only placeholders", cs("in_force_image_markers")),
        row("In force: median / max words", lambda p: f"{p['chunk_stats']['in_force_words_median']} / "
                                                     f"{p['chunk_stats']['in_force_words_max']}"),
        row("In force: chunks under 5 words", cs("in_force_under_5_words")),
        "",
        "## Audit",
        "",
        f"| Check | {head} |",
        f"|{sep}|",
        *[row(label, lambda p, c=check: found(p, c)) for check, label in CHECK_LABELS.items()],
        row("Same text under a new citation (not gated)", lambda p: p["same_text_new_citation"]),
        row("Duplicate citations, all Supplement I versions (not gated)",
            lambda p: p["supplement_duplicates_all_versions"]),
        "",
        "Gated checks must have no new findings. The last two rows are reported, not gated: same text",
        "under a new citation is how a real renumbering looks, and older Supplement I versions repeat",
        "comments in the published text.",
        "",
    ]

    # One row per cause: known findings grouped by reason, new ones by part, check and unit.
    rows: dict[tuple, dict] = {}
    for p in parts:
        for check in GATED:
            for f in p["findings"][check]:
                key = (p["part"], check, f.get("unit", ""), f["known"] or "NEW ")
                g = rows.setdefault(key, {"citations": [], "dates": set()})
                if f.get("citation") and f["citation"] not in g["citations"]:
                    g["citations"].append(f["citation"])
                if f.get("date"):
                    g["dates"].add(f["date"])
    if rows:
        lines += ["## Findings", "", "| Part | Check | Unit | Citations | Versions | Status |",
                  "|---|---|---|---|---|---|"]
        for (part, check, unit, reason), g in rows.items():
            cites = g["citations"]
            shown = ", ".join(f"`{c}`" for c in cites[:3]) + (f" and {len(cites) - 3} more" if len(cites) > 3 else "")
            status = "**NEW**" if reason.startswith("NEW ") else f"known: {reason}"
            lines.append(f"| {part} | {check} | {unit} | {shown} | {', '.join(sorted(g['dates']))} | {status} |")
        lines.append("")

    lines += ["## Renumberings (same text, new citation)", "",
              "| Part | Unit | Date | Paragraphs moved |", "|---|---|---|---|"]
    for p in parts:
        lines += [f"| {p['part']} | {m['unit']} | {m['date']} | {m['count']} |"
                  for m in p["same_text_new_citation_by_date"]]
    fp = report["fingerprints"]
    lines += [
        "",
        "## Reproduce",
        "",
        "```",
        "python -m ingest.flow --offline      # rebuild data/processed from the cache only",
        "python -m evals.parse_audit --fail-on-new",
        "```",
        "",
        "Inputs and code this report was built from:",
        "",
        f"- eCFR cache files read (XML + version index): {fp['raw_cache_files_read']}, "
        f"sha256 `{fp['raw_cache_sha256']}`",
        f"- `chunks.jsonl` sha256 `{fp['chunks_jsonl_sha256']}`",
        f"- `ingest/` + `evals/parse_audit.py` source sha256 `{fp['parser_and_audit_source_sha256']}`",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=ROOT / "config" / "corpus.yaml")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--part", action="append", help="Limit to a CFR part, e.g. 1026; repeatable")
    ap.add_argument("--known", type=Path, default=ROOT / "evals" / "parse_audit_known.yaml")
    ap.add_argument("--out", type=Path, default=ROOT / "reports")
    ap.add_argument("--fail-on-new", action="store_true", help="Exit 1 if any gated finding is not known")
    args = ap.parse_args(argv)

    report = run(args.config, args.data, args.part, args.known)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "parse_quality.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n",
                                                 encoding="utf-8", newline="\n")
    (args.out / "parse_quality.md").write_text(render_markdown(report), encoding="utf-8", newline="\n")
    for p in report["parts"]:
        s = p["chunk_stats"]
        print(f"{p['part']}: {p['unit_versions']} unit-versions, {s['chunks']} chunks "
              f"({s['in_force_today']} in force), new findings {p['new_findings']}")
    print(f"wrote {args.out / 'parse_quality.md'}")
    return 1 if args.fail_on_new and report["new_findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
