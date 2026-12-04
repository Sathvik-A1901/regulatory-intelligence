# Regulatory Intelligence

**A governed retrieval service for financial regulation: version-aware, permission-aware, and gated by an evaluation suite that runs on every pull request.**

Between 40% and 60% of enterprise RAG projects never reach production, and the reasons are rarely the model: stale chunks that outrank the rule now in force, permissions applied after retrieval, chunking that destroys clause numbering and tables, no measured abstention, and no regression gate. This project is built around those five failures. The question it is designed to answer well:

> *"What were the requirements for X as of March 2024, and exactly which clause says so?"*

**Corpus:** three CFPB regulations, with every version in force since January 2017: Regulation Z (12 CFR 1026, Truth in Lending), Regulation B (12 CFR 1002, Equal Credit Opportunity) and Regulation E (12 CFR 1005, Electronic Fund Transfers), including the official staff interpretations.

## Status

| Week | Deliverable | State |
|---|---|---|
| 1 | Corpus ingestion, eval skeleton in CI | **Built.** First live run done on 1026.19 and 1026.43 (15 versions, 0 failures) |
| 2 | Structure-aware parsing and chunking, parse-quality report | Done: Regs Z, B, E ingested live; [parse-quality report](reports/parse_quality.md) |
| 3 | Hybrid retrieval and reranking, ablation table | **In progress.** Dense, RRF hybrid, name aliases, candidate expansion and cross-encoder rerank built; [diagnostic ablation](reports/retrieval_ablation.md) on draft questions; golden set 49 items, all verified ([worksheet](reports/golden_worksheet.md)) |
| 4 | Version-aware retrieval | As-of filtering built and tested on fixtures |
| 5 | ACL enforcement and red-team suite | Entitlement gate built; red-team suite not started |
| 6 | Corrective loop, abstention, MCP server | **MVP built:** grounded answers with checked citations and abstention, FastAPI + question/date UI, end-to-end tests, [demo](demo/README.md); corrective loop and MCP server not started |

## How it works so far

**1. Every version, not just today's.** `ingest/sources/ecfr.py` asks the eCFR versioner API for every date each section changed since 2017-01-03, then fetches each section as it read on each of those dates. Past versions never change, so every response is cached to disk permanently, and a re-run only fetches dates it has not seen. `ingest/sources/federal_register.py` matches each change date to the final rule that took effect that day, so every chunk can name the rule document that put it in force.

**2. Parse the legal structure.** `ingest/markers.py` and `ingest/parse.py` resolve the six-level CFR paragraph hierarchy, (a) (1) (i) (A) *(1)* *(i)*, including the ambiguous cases: `(i)` after `(h)` is a letter, `(i)` under `(1)` is a roman numeral. They also unpack eCFR's habit of packing several levels into one paragraph (`(e) Mortgage loans—(1) Provision of disclosures—(i) Creditor.`). Every block gets an exact citation such as `1026.19(e)(1)(iii)`. Tables stay whole as Markdown. Supplement I commentary gets its own parser with citations such as `Comment 19(e)(1)(iii)-1.i`.

**3. Give every chunk an in-force window.** `ingest/chunk.py` walks each section's versions in date order. A paragraph whose text never changed is one chunk with one long window, not one duplicate per amendment. A paragraph whose text changed is closed on the amendment date and points to its replacement through `superseded_by`. Each chunk also carries a breadcrumb of its ancestor headings, so `(vi) ... does not exceed 43 percent` is still findable by "qualified mortgage".

**4. Filter before ranking, in one place.** `retrieval/entitlements.py` is the policy decision point. It turns *who is asking* and *as of when* into a sealed `RetrievalFilter` and writes an audit record for every decision. Retrievers accept nothing else, so a chunk the asker may not see, or one that was not in force on the date, never competes for a rank. Tests enforce the rule: a filter cannot be built outside that module, a retriever rejects a bare date, and a static check fails the build if any other retrieval module reads access or date fields itself.

**5. Measure from the first commit.** `evals/run_suite.py` scores recall@k and MRR against a golden set. It also re-runs every question with the date filter switched off and reports how many superseded chunks reach the top k. That is the number that shows what version-aware retrieval buys.

## Evaluation

| Metric | Target | Measured |
|---|---|---|
| Recall@10, all variants | — | not yet: 49 verified questions, still well short of the ~200 target ([diagnostic ablation](reports/retrieval_ablation.md)) |
| Stale results in top 10, as-of filter on | 0% | 0% on the smoke corpus |
| Stale results in top 10, as-of filter off | — | reported for comparison |
| Faithfulness (RAGAS) | ≥ 0.90 | Phase 6 |
| Citation accuracy | ≥ 0.95 | Phase 6 |
| Abstention correctness | ≥ 0.90 | Phase 6 |
| ACL leaks across red-team suite | **0** | Phase 5 |

`evals/golden/golden.yaml` holds 49 questions: 16 seeds and a first expansion batch of 33 with more as-of pairs (including year-indexed commentary), consumer-phrased questions and abstentions. Each item is in a `dev` split (may be used to tune retrieval) or a held-out `test` split. An item counts only once its citation has been checked against the eCFR on its as-of date and it is marked `verified` (with who, when and the eCFR page). **All 49 are verified** (2026-11-29): the 16 seeds by hand; the 33 new items by an automated check against the eCFR versioner API (`verified_by: claude-ecfr-api-check`: cited text verbatim on the as-of date, every number, date and amount in the answer present), with the three open questions decided by the reviewer. One answer point (the stayed credit card late-fee rule) rests on the CFPB's rule page, not eCFR text. New items start as drafts; corrections are proposed in `evals/golden/proposals.yaml` and applied only by hand. Drafts are never reported as results, and no headline number is published until the set grows toward the ~200-item target.

CI (`.github/workflows/evals.yml`) runs lint, the unit tests and the eval suite on a fixture corpus on every pull request. It fails on any regression there.

## Ask a question (MVP)

```powershell
pip install -e ".[dev,api,retrieval]"
python -m api          # UI at http://127.0.0.1:8000; POST /api/ask {"question", "as_of", "role"}
python -m demo.run_demo
```

Question + as-of date (+ role) -> retrieval with entitlements and the date enforced (hybrid + MiniLM rerank,
top 8) -> an answer writer -> a citation check -> answer with point-in-time eCFR links, or an abstention with
the reason. Each answer separates **what is in effect on the date** (cited [S#], text in force then) from **what
the rule was before** (cited [P#], earlier versions of the same provisions), and shows a dated timeline per cited
provision, including changes after the date asked about.

**Permissions** are shown the same way. Alongside the regulations, the index holds a few synthetic internal
documents for a fictional "Example Bank" (`internal_docs/example_bank.yaml`: internal procedures, a
restricted review memo, a supervisory exam note, some with versions of their own). Every answer carries its
access check (role, the classes it may read, the date), every source an access badge, and "Compare with
public" runs the same question as two roles side by side. The filter runs inside retrieval, before ranking,
so text a role may not read never reaches the model (`tests/test_permissions_e2e.py`). The role is picked in
the UI for the demo; in production it would come from the user's login. Each answer also opens with a
plain-English card: Claude's explanation with a key, or the answer's context (regulation, section, dates,
changes) and a small glossary without one. The writer is Claude (`claude-opus-5-5`, structured JSON output, refusal fallback) when
`ANTHROPIC_API_KEY` is set, or Google Gemini (`GEMINI_API_KEY`; tries `gemini-3.5-flash`, `gemini-3.8-flash`,
then `gemini-3.1-flash-lite`, moving past overloaded models) when only that is set; otherwise an extractive
mode that quotes the top passages. `REGINTEL_ANSWERER=claude|gemini|extractive` forces one. If the LLM
fails (no credits, bad key, overload), the answer comes from the extractive mode with a visible notice. Before the
writer runs, the first paragraph under the same parent as each hit is added (a rule and its exception are
usually siblings, and search often finds only the exception); if the writer still abstains for a missing
passage, it names citations or phrases to look up, and one corrective pass fetches them through the same
date and role filter and asks again. Finally every sentence is **checked against the passages it cites**
(one batched LLM call, `answer/verify.py`): a citation can name a retrieved passage that does not actually say
what the sentence claims (seen live: the three-day Closing Disclosure rule cited to the corrections paragraph
1026.19(f)(2)(ii)). Unsupported sentences are removed and listed with the reason; an answer with nothing
supported left is withheld. Every citation must name a passage the
writer was sent; an answer with none left is withheld. See [demo/README.md](demo/README.md).

Answer-level eval (`python -m evals.answer_eval`): extractive mode only so far, since no API key was
available: [reports/answer_eval_extractive.md](reports/answer_eval_extractive.md). The Claude run is
`python -m evals.answer_eval --answerer claude` (49 billed requests). With Gemini
(`--answerer gemini`, [reports/answer_eval_gemini.md](reports/answer_eval_gemini.md), 2026-12-03): faithfulness
0.871 (share of statements the cited passages support), abstention accuracy 0.898, citation recall 0.700,
3 of 43 answerable questions declined. Diagnostic: 49 items are still too few to publish.

## Running it

Python 3.12+. On Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
$env:REGINTEL_CONTACT = "your.email@example.edu"

pytest -q                                          # parser, versioning, entitlement gate
python -m evals.run_suite --smoke                  # eval harness on the fixture corpus

python -m ingest.flow --only 1026.19 --only 1026.43   # small live run first
python -m ingest.flow                                 # all three regulations
python -m ingest.flow --offline                       # rebuild from data/raw only, no network
python -m evals.parse_audit --fail-on-new             # parse-quality audit -> reports/
python -m evals.run_suite                             # score the real corpus (BM25)
pip install -e ".[retrieval]"                          # local embedding + rerank models
# optional GPU (NVIDIA): swap the CPU onnxruntime for the CUDA build; CPU stays the fallback
pip uninstall -y onnxruntime; pip install "onnxruntime-gpu[cuda,cudnn]"
python -m evals.bench_rerank --all                    # CPU vs GPU reranking -> reports/
$env:REGINTEL_DEVICE = "cpu"                          # force CPU (default: auto = GPU if usable)
python -m evals.run_suite --ablation --compare-baseline   # every variant, before/after -> reports/
python -m evals.check_golden --worksheet              # golden-set checks -> reports/golden_worksheet.md
```

Ingestion writes `data/processed/chunks.jsonl`, the parsed versions of every unit (`units/`), a `manifest.json` that records what changed since the last run, and a `parse_report.json` listing units to inspect by hand.

## What is real and what is synthetic

| Component | Status |
|---|---|
| Regulatory text and version history | **Real**: eCFR versioner API |
| Effective dates and supersession | **Real**: eCFR version dates, linked to Federal Register final rules |
| Internal documents (Example Bank) | **Synthetic**: five short documents in `internal_docs/`, written for the permissions demo |
| Entitlements | **Synthetic** |
| Test fixtures in `tests/fixtures/` | **Abridged** eCFR-shaped XML, not authoritative text |

No public corpus ships with access-control lists, so the entitlement model in `config/entitlements.yaml` is invented: four roles (public, analyst, compliance reviewer, supervisor), with entitlements attached to document classes rather than individual chunks. The *enforcement* is real engineering; the *assignment* is made up.

## Repository layout

```
ingest/
  sources/        ecfr.py, federal_register.py, http.py (polite client, permanent cache)
  markers.py      CFR paragraph-hierarchy resolution
  parse.py        eCFR XML -> cited blocks; tables; Supplement I commentary
  chunk.py        clause chunks with in-force windows and supersession
  metadata.py     Chunk and SectionVersion models
  flow.py         the ingestion pipeline (Prefect in Phase 7)
retrieval/
  entitlements.py policy decision point: the only place a filter is built
  bm25.py         baseline retriever
  dense.py        embeddings + exact cosine search (fastembed, local ONNX)
  hybrid.py       reciprocal rank fusion of filtered retrievers
  indexing.py     shared index text, section-name aliases, cross-references
  expand.py       candidate expansion before reranking
  rerank.py       cross-encoder second stage
  device.py       GPU if usable, CPU fallback, for the ONNX models
api/, mcp_server/ Phase 6
evals/
  golden/         golden.yaml (49/49 verified), proposals.yaml, smoke.yaml (CI)
  redteam/        Phase 5
  harness.py, run_suite.py
config/           corpus.yaml, entitlements.yaml
tests/
```

## Licence

MIT. Regulatory text is a US government work and in the public domain.
