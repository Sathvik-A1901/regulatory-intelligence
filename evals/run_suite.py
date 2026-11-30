"""Run the evaluation suite.

    python -m evals.run_suite                       # BM25 on data/processed/chunks.jsonl vs the golden set
    python -m evals.run_suite --retriever hybrid    # any one variant (see VARIANTS)
    python -m evals.run_suite --ablation            # every variant -> reports/retrieval_ablation.md
    python -m evals.run_suite --ablation --compare-baseline   # also the week-3 baseline, before vs after
    python -m evals.run_suite --smoke               # tiny fixture corpus, BM25 (what CI runs)
    python -m evals.run_suite --min-recall 0.6      # exit 1 below threshold: the merge gate

Dense, hybrid and rerank variants need the optional models: pip install -e ".[retrieval]".
Writes evals/results/<retriever>_latest.json and, inside GitHub Actions, appends the
scorecard to the job summary so every pull request shows its numbers.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date
from pathlib import Path

from evals.harness import evaluate, load_chunks, load_golden, scorecard_markdown, write_report
from retrieval.bm25 import BM25Retriever

ROOT = Path(__file__).resolve().parent.parent
EMBED_CACHE = ROOT / "data" / "processed" / "embeddings"

# Ablation rows, in the order the table shows them.
VARIANTS = ["bm25", "dense", "hybrid", "bm25+rerank", "dense+rerank", "hybrid+rerank", "hybrid+expand+rerank"]
# The first ablation (before name aliases and candidate expansion) had these rows.
BASELINE_VARIANTS = VARIANTS[:6]


def smoke_corpus():
    """Two versions of a fixture section plus one current section: enough to exercise as-of filtering."""
    from ingest.chunk import chunk_versions
    from ingest.metadata import SectionVersion
    from ingest.parse import parse_unit

    fx = ROOT / "tests" / "fixtures"
    chunks = []
    plan = {
        "1026.43": [("section_1026_43_v2019.xml", date(2017, 1, 3), date(2021, 3, 1)),
                    ("section_1026_43_v2021.xml", date(2021, 3, 1), None)],
        "1026.19": [("section_1026_19.xml", date(2017, 1, 3), None)],
    }
    for ident, files in plan.items():
        versions = []
        for name, start, end in files:
            heading, kind, blocks = parse_unit((fx / name).read_text(encoding="utf-8"), ident, "section")
            versions.append(SectionVersion(title=12, part="1026", identifier=ident, heading=heading,
                                           kind=kind, valid_from=start, valid_to=end, blocks=blocks))
        chunks += chunk_versions(versions)
    return chunks


class Factory:
    """Builds each variant once and shares components: the dense index is embedded once for all rows."""

    def __init__(self, chunks, embed_model: str | None = None, rerank_model: str | None = None,
                 depth: int = 50, rerank_depth: int = 30, aliases: bool = True, device: str | None = None):
        from retrieval.indexing import alias_map

        self.chunks = chunks
        self.device = device
        self.aliases = alias_map(chunks) if aliases else None
        self.embed_model = embed_model
        self.rerank_model = rerank_model
        self.depth = depth
        self.rerank_depth = rerank_depth
        self._cache: dict[str, object] = {}

    def _once(self, key, make):
        if key not in self._cache:
            self._cache[key] = make()
        return self._cache[key]

    def bm25(self):
        return self._once("bm25", lambda: BM25Retriever(self.chunks, self.aliases))

    def dense(self):
        from retrieval.dense import DEFAULT_EMBED_MODEL, DenseRetriever, FastEmbedEmbedder

        def make():
            t = time.perf_counter()
            embedder = FastEmbedEmbedder(self.embed_model or DEFAULT_EMBED_MODEL, device=self.device)
            r = DenseRetriever(self.chunks, embedder, EMBED_CACHE, aliases=self.aliases)
            print(f"  dense index ready in {time.perf_counter() - t:.1f}s ({r.embedded_now} newly embedded, "
                  f"{r.embedder.device})",
                  file=sys.stderr)
            return r
        return self._once("dense", make)

    def hybrid(self):
        from retrieval.hybrid import HybridRetriever

        return self._once("hybrid", lambda: HybridRetriever([self.bm25(), self.dense()], depth=self.depth))

    def encoder(self):
        from retrieval.rerank import DEFAULT_RERANK_MODEL, FastEmbedCrossEncoder

        return self._once("encoder", lambda: FastEmbedCrossEncoder(self.rerank_model or DEFAULT_RERANK_MODEL,
                                                                  device=self.device))

    def expander(self):
        from retrieval.expand import CandidateExpander

        return self._once("expander", lambda: CandidateExpander(self.chunks))

    def build(self, variant: str):
        from retrieval.rerank import RerankRetriever

        if variant.endswith("+expand+rerank"):
            base = self.build(variant.removesuffix("+expand+rerank"))
            return RerankRetriever(base, self.encoder(), depth=self.rerank_depth, expander=self.expander(),
                                   aliases=self.aliases)
        if variant.endswith("+rerank"):
            base = self.build(variant.removesuffix("+rerank"))
            return RerankRetriever(base, self.encoder(), depth=self.rerank_depth, aliases=self.aliases)
        return {"bm25": self.bm25, "dense": self.dense, "hybrid": self.hybrid}[variant]()


def devices_of(retriever) -> str:
    """'cuda' / 'cpu' for the ONNX models a variant uses; '-' for BM25 only."""
    found = []
    stack = [retriever]
    while stack:
        r = stack.pop()
        for attr in ("embedder", "encoder"):
            if (m := getattr(r, attr, None)) is not None and hasattr(m, "device"):
                found.append(m.device)
        stack += getattr(r, "retrievers", []) + ([r.base] if hasattr(r, "base") else [])
    return "/".join(sorted(set(found))) or "-"


def timed_evaluate(retriever, items, k, include_drafts):
    t = time.perf_counter()
    report = evaluate(retriever, items, k=k, include_drafts=include_drafts)
    # evaluate() runs two searches per scored item (as-of filter on, then off).
    searches = max(1, 2 * report["n_scored"])
    report["ms_per_query"] = round(1000 * (time.perf_counter() - t) / searches, 1)
    report["device"] = devices_of(retriever)
    return report


def ablation_markdown(reports: list[dict], k: int, golden: Path, n_chunks: int, drafts: bool,
                      all_reports: list[dict] | None = None) -> str:
    n = reports[0]["n_scored"]
    nv = reports[0]["n_verified"]
    lines = [
        "# Retrieval ablation",
        "",
        f"Generated by `python -m evals.run_suite --ablation` over {n_chunks} chunks "
        f"(`data/processed/chunks.jsonl`), golden set `{golden.relative_to(ROOT).as_posix()}`.",
        "",
    ]
    if drafts and nv < n:
        lines += [
            f"> **Diagnostic only.** {n - nv} of the {n} scored questions are unverified drafts. "
            "These numbers compare variants with each other on the same questions; they are not "
            "published results and must not be quoted as retrieval quality.",
            "",
        ]
    lines += [
        f"| Variant | recall@{k} | MRR | stale in top {k}, as-of on | stale in top {k}, as-of off | ms / query "
        "| device |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in reports:
        lines.append(f"| `{r['retriever']}` | {r[f'recall@{k}']:.3f} | {r['mrr']:.3f} | "
                     f"{r[f'stale_rate@{k}']:.1%} | {r[f'stale_rate@{k}_without_asof_filter']:.1%} | "
                     f"{r['ms_per_query']} | {r.get('device', '-')} |")
    lines += _comparison(all_reports or reports, k)
    lines += ["", f"## Per question: rank of the first correct chunk (— = not in top {k})", ""]
    lines.append("| Question | " + " | ".join(f"`{r['retriever']}`" for r in reports) + " |")
    lines.append("|---|" + "---|" * len(reports))
    for i, item in enumerate(reports[0]["items"]):
        cells = []
        for r in reports:
            rr = r["items"][i]["rr"]
            cells.append(str(round(1 / rr)) if rr else "—")
        lines.append(f"| {item['id']} | " + " | ".join(cells) + " |")
    lines += [
        "",
        f"Abstention questions ({reports[0]['n_abstain_deferred']}) are not scored here; abstention is "
        "measured at the answer stage (week 6). Latency is wall time on the machine that ran the "
        "report on the device shown (cuda: GPU, cpu: CPU), including query embedding and the filter scan.",
        "",
    ]
    return "\n".join(lines)


def _short(name: str) -> str:
    """'hybrid[bm25+dense[bge-small-en-v1.5]]+expand+rerank[ms-marco-...]' -> 'hybrid+expand+rerank'."""
    import re

    while re.search(r"\[[^\[\]]*\]", name):
        name = re.sub(r"\[[^\[\]]*\]", "", name)
    return name


def _extra(rows: list[dict]) -> dict | None:
    """The --extra-rerank-model row: a second hybrid+expand+rerank, compared with nothing."""
    same = [r for r in rows if _short(r["retriever"]) == "hybrid+expand+rerank"]
    return same[1] if len(same) > 1 else None


def _comparison(reports: list[dict], k: int) -> list[str]:
    before = {_short(r["retriever"]): r for r in reports if r.get("config") == "baseline"}
    if not before:
        return []
    after = [r for r in reports if r.get("config") != "baseline"]
    lines = ["", "## Before and after the week-3 fixes", "",
             "Before: the first ablation (no name aliases, no candidate expansion). After: name aliases in the "
             "index text of every variant, and candidate expansion in the `+expand` row. Same questions, same "
             "filters, same models.", "",
             f"| Variant | recall@{k} before | after | MRR before | after |", "|---|---|---|---|---|"]
    for r in after:
        b = before.get(_short(r["retriever"])) if r is not _extra(after) else None
        rb = f"{b[f'recall@{k}']:.3f}" if b else "—"
        mb = f"{b['mrr']:.3f}" if b else "—"
        label = r["retriever"].split("+rerank[")[-1].rstrip("]") if r is _extra(after) else ""
        name = f"{_short(r['retriever'])}, {label}" if label else _short(r["retriever"])
        lines.append(f"| `{name}` | {rb} | {r[f'recall@{k}']:.3f} | {mb} | {r['mrr']:.3f} |")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chunks", type=Path, default=ROOT / "data" / "processed" / "chunks.jsonl")
    ap.add_argument("--golden", type=Path, default=None)
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--retriever", choices=VARIANTS, default="bm25")
    ap.add_argument("--ablation", action="store_true", help="Score every variant; write reports/retrieval_ablation.md")
    ap.add_argument("--embed-model", default=None, help="fastembed model for the dense retriever")
    ap.add_argument("--rerank-model", default=None, help="fastembed cross-encoder for reranking")
    ap.add_argument("--extra-rerank-model", default=None,
                    help="With --ablation: one more hybrid+expand+rerank row using this cross-encoder")
    ap.add_argument("--device", choices=["auto", "cpu", "cuda"], default=None,
                    help="Where the ONNX models run (default: $REGINTEL_DEVICE or auto = GPU if usable, else CPU)")
    ap.add_argument("--no-aliases", action="store_true", help="Index without section-name aliases (week-3 baseline)")
    ap.add_argument("--compare-baseline", action="store_true",
                    help="With --ablation: also score the baseline (no aliases, no expansion) for a before/after table")
    ap.add_argument("--verified-only", action="store_true")
    ap.add_argument("--split", choices=["dev", "test"], default=None,
                    help="Score only one split of the golden set (default: both)")
    ap.add_argument("--min-recall", type=float, default=0.0)
    ap.add_argument("--smoke", action="store_true", help="Use the fixture corpus and smoke golden set")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "retrieval_ablation.md")
    args = ap.parse_args(argv)

    if args.smoke:
        chunks = smoke_corpus()
        golden = args.golden or ROOT / "evals" / "golden" / "smoke.yaml"
    else:
        if not args.chunks.exists():
            print(f"No corpus at {args.chunks}. Run: python -m ingest.flow", file=sys.stderr)
            return 2
        chunks = load_chunks(args.chunks)
        golden = args.golden or ROOT / "evals" / "golden" / "golden.yaml"

    items = [it for it in load_golden(golden) if args.split in (None, it.split)]
    factory = Factory(chunks, args.embed_model, args.rerank_model, aliases=not args.no_aliases, device=args.device)
    include_drafts = not args.verified_only

    if args.ablation:
        reports = []
        if args.compare_baseline:
            base = Factory(chunks, args.embed_model, args.rerank_model, aliases=False, device=args.device)
            base._cache["encoder"] = factory.encoder()  # same models, loaded once
            for v in BASELINE_VARIANTS:
                print(f"scoring baseline {v} ...", file=sys.stderr)
                r = timed_evaluate(base.build(v), items, args.k, include_drafts)
                r["config"] = "baseline"
                reports.append(r)
        for v in VARIANTS:
            print(f"scoring {v} ...", file=sys.stderr)
            r = timed_evaluate(factory.build(v), items, args.k, include_drafts)
            write_report(r, ROOT / "evals" / "results")
            reports.append(r)
        if args.extra_rerank_model:
            from retrieval.rerank import FastEmbedCrossEncoder, RerankRetriever

            print(f"scoring hybrid+expand+rerank with {args.extra_rerank_model} ...", file=sys.stderr)
            alt = RerankRetriever(factory.hybrid(), FastEmbedCrossEncoder(args.extra_rerank_model, device=args.device),
                                  depth=factory.rerank_depth, expander=factory.expander(), aliases=factory.aliases)
            r = timed_evaluate(alt, items, args.k, include_drafts)
            write_report(r, ROOT / "evals" / "results")
            reports.append(r)
        md = ablation_markdown([r for r in reports if r.get("config") != "baseline"], args.k, golden,
                               len(chunks), include_drafts, all_reports=reports)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8", newline="\n")
        print(md)
        print(f"wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}")
        return 0

    report = timed_evaluate(factory.build(args.retriever), items, args.k, include_drafts)
    path = write_report(report, ROOT / "evals" / "results")

    card = scorecard_markdown(report)
    print(card)
    for item in report["items"]:
        if item["missing"]:
            print(f"  miss {item['id']}: expected {item['missing']}, got {item['top'][:3]}")
    print(f"\n{len(chunks)} chunks; wrote {path.relative_to(ROOT)}")

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### Retrieval eval ({'smoke' if args.smoke else 'full'})\n\n{card}\n")

    if report[f"recall@{args.k}"] < args.min_recall:
        print(f"FAIL: recall@{args.k} {report[f'recall@{args.k}']:.3f} < {args.min_recall}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
