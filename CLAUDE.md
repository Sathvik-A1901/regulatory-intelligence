# Regulatory Intelligence — project context

Repo: https://github.com/Sathvik-A1901/regulatory-intelligence (main, CI green)
Goal: portfolio RAG project for AI-engineer roles. A governed retrieval service over
CFPB regulations that is version-aware (answers "as of" a date), permission-aware
(ACL filter inside the query), and gated by evals in CI on every PR.

Corpus: 12 CFR 1026 (Reg Z), 1002 (Reg B), 1005 (Reg E), every eCFR version since
2017-01-03, including Supplement I official interpretations. Config: config/corpus.yaml.
LLM for later phases: Anthropic API (not used yet).

## Built (week 1)
- ingest/sources/: eCFR versioner + Federal Register clients, polite HTTP, permanent disk cache
- ingest/markers.py + parse.py: CFR paragraph hierarchy (a)(1)(i)(A)(1)(i), resolves
  ambiguous (i)/(v)/(x), packed markers "(e) X—(1) Y—(i) Z.", tables as Markdown,
  Supplement I citations like "Comment 19(e)(1)(iii)-1.i"
- ingest/chunk.py: clause chunks with valid_from/valid_to, superseded_by, unchanged
  paragraphs compacted across versions, ancestor-heading breadcrumb in `context`
- ingest/flow.py: `python -m ingest.flow [--only 1026.19] [--no-fr] [--offline]` -> data/processed/
  (`--offline`: cache only, version index and Federal Register included; raises CacheMiss, never fetches)
  (chunks.jsonl, units/, manifest.json, parse_report.json)
- retrieval/entitlements.py: the ONLY place a RetrievalFilter (role + as_of) is built;
  audit-logs every decision. Design rule enforced by tests/test_entitlements.py
  (sealed filter, retrievers reject bare dates, static check on retrieval/).
- retrieval/bm25.py: baseline retriever, filters before ranking
- evals/: harness.py (recall@k, MRR, stale-rate with/without as-of filter),
  run_suite.py (`--smoke` for CI, `--min-recall` gate), golden/golden.yaml (16 DRAFT
  items, none verified), golden/smoke.yaml (CI)
- .github/workflows/evals.yml: ruff, pytest (124 tests), smoke eval gate

## First live run (2026-11-26): 1026.19 + 1026.43
- `python -m ingest.flow --only 1026.19 --only 1026.43`: 15 versions, 18 fetches, 0 failures,
  441 chunks (401 in force today). Every marked <P> in every version maps to exactly one
  block, no duplicate citations.
- Two parser bugs found on real XML and fixed (regression tests in tests/test_parse.py):
  1. Defined terms "(1) <I>Covered transaction</I> means ..." were stripped as headings;
     body now keeps the term (heading still recorded for the breadcrumb).
  2. Pre-2022 versions write the heading dash as ASCII " - " not "—", which broke packed
     markers ((c)(5)(A) instead of (c)(5)(i)(A)) and created ~190 spurious supersessions
     on non-substantive version dates. Chunk count fell 631 -> 441 after the fix.
- All three regulations have now been run live (see below).
- Observed: very short list-item chunks ("Prepaid interest;") exist; consider merging
  into parent at index time if they hurt retrieval.
- Golden set citations must still be hand-checked in eCFR before any number is published.

## Supplement I live run (2026-11-27)
- 77 versions (84 eCFR rows; pre-window dates collapse onto 2017-01-03), 0 failures,
  6212 chunks (5548 in force today), no duplicate in-force citations.
- Fixed in ingest/parse.py (regression tests in tests/test_parse.py):
  1. Introduction cites as "Comment I-1" (was "Supplement I to Part 1026-1").
  2. Appendix commentary gets its own anchor ("Comment app. K(b)(9)-1"); it used to
     inherit the last section's anchor.
  3. Comment levels use a stack: "1. / A. / B." no longer nests as -1.A.B.
  4. Italic "<I>1.</I>" is the 4th level (-4.iv.A.1), not a new comment 1. With 3,
     this cut duplicate citations in the current version from 56 to 8.
  5. Packed comments "1. <I>Effective date.</I> i. <I>General.</I> ..." split into -1 and
     -1.i (163 in the current version), incl. one italic run spanning both headings.
- Fixed in ingest/chunk.py: change comparison normalizes dash variants and blank-line
  underscores. eCFR retypeset ' - ' to '—' on 2023-03-20 (non-substantive) and closed
  ~290 chunks as superseded; stored text is unchanged.
- Remaining duplicate citations (8) and 16/650 unresolved cross-references are errors in
  the eCFR source text (e.g. two "2." under 11(c), two "i." under 9(c)(2)(v)-13, missing
  "A." under 36(a)-5.iv); chunker concatenates same-cited text.
- Still on non-substantive dates: 89 real wording edits (e.g. LIBOR -> SOFR on 2022-04-01).

## Appendix H live run (2026-11-27)
- 12 versions, 0 failures, 86 chunks (69 in force today, 50 forms), no duplicate
  citations in any version. Most forms are images in eCFR; 10 in-force chunks are
  "[published in eCFR as N images; no text]" markers (findable via heading context).
- Fixed in ingest/parse.py (regression tests in tests/test_parse.py):
  1. <FP-1>/<FP-DASH> were skipped: the table of contents (only text naming H-1..H-12)
     was lost. Any FP-* tag is now text, in every parser.
  2. Citations name the form: "Appendix H to Part 1026, H-4(C), How Your Interest Rate
     Can Change". Before, H-4(C) and H-14 sub-headings collided.
  3. H-14's title is typeset as <FP-1> after the H-13 heading, so H-14 was filed under
     H-13. After the first real heading, a short FP line opening with a new form id
     starts the next form (contents lines before it are left alone).
  4. <br> joined words: "Interestrate(%)". Now a space, in every parser.
  5. Placeholder-only "[graphic omitted]" chunks replaced by one marker; image runs
     collapse to one placeholder.
  6. Text split at max_words shared one citation (the chunker glued it back); continuations
     are "[part n]", tables "[table n]" counted separately.
- ingest/chunk.py: standalone-hyphen and dash runs compare equal ("- -" vs "——" blank cells
  on 2022-04-01); hyphenated words and negative numbers still differ.
- Remaining changes on non-substantive dates are real: a TOC line added (shifts that TOC
  part boundary) and footnotes moved into tables on 2023-10-01.

## Full Reg Z live run (2026-11-28)
- 75 units (sections, appendices A-Q, Supplement I), 302 unit-versions, 0 fetch failures,
  9888 chunks (9047 in force today). Reused cache; 198 new fetches.
- Audit (every unit-version vs its raw XML): no section version loses a marked paragraph;
  no duplicate citation outside Supplement I in any version; no citation that flips
  between versions and back (was 16).
- eCFR's `substantive` flag is useless for Reg Z: every unit-date has at least one row
  marked substantive. Version problems are found by "same text, new citation" instead;
  the 20 left are real renumberings (2019-04-01, 2020-12-28) or identical image markers.
- Fixed (regression tests in tests/test_parse.py):
  1. (i) after (h): '(h)(2) ... for the purpose of:' + '(i) ...' + '(ii) ...' was read as
     letters, filing the rest of (h) under a bogus '1026.3(ii)' (also 1026.23, 1026.37).
     Ambiguous i/v/x now look ahead at the next marker; a colon breaks ties.
  2. Doubled letters ('ii' = 35th letter) no longer win the marker fallback.
  3. Italic letters '(<I>a</I>)' read as plain letters (only numerals have italic levels).
  4. Supplement I: comment number inside the italic run '<I>1. Heading.</I> i. ...' (2021);
     packed comments in versions with no italics at all (2019-2020); unitalicized 4th-level
     numbers that go backwards ('1.' under 'A.', 2020) or continue an italic list ('9.' after
     '<I>8.</I>', first publication of each year's 35(b)(2)(iii) threshold).
  5. Appendices numbered like regulation text (J, K, L, M1, parts of A/B/G/H) get paragraph
     citations 'Appendix J to Part 1026, (b)(5)(i)' instead of positional '[part n]'
     blocks; appendix flush at 250 words so the chunker no longer re-splits ('[part 2] [part 1]').
- Source errors left as published: Supplement I duplicates (11(c)-2, 32(b)(1)(ii)-5.ii/iii,
  34(b)-1, 43(e)(2)(iv)-7.iv*, 43(e)(3)(ii)-1 in 2020-10..12, 59(d)-6.i, 9(c)(2)(v)-13.i);
  1026.42(f)(4)(iii) runs '(A) ...;(B) ...' into one paragraph, so (B) is cited as (A).
- Limits: the audit script lives outside the repo; plain-text packed split only applies to
  paragraphs with no italics.

## Regs B and E live run (2026-11-28) - full corpus now ingested
- `python -m ingest.flow` (all three parts; Reg Z from cache): 0 fetch failures, 13309 chunks
  (12037 in force today). Reg B 37 units / 1488 chunks; Reg E 31 units / 2005 chunks.
- Same audit as Reg Z, all three parts: no missing paragraphs, no duplicate citation outside
  the Supplements, no sibling gaps, no citation flip-backs, no chunk storing doubled text.
- Fixed (regression tests in tests/test_parse.py, tests/test_versions.py):
  1. Reserved ranges '(k)-(l) [Reserved]' (1002.102, .107, .114, 2026-06-30) were read as (k)
     with body '-(l) [Reserved]'; now one block '1002.102(k)-(l)' and the stack ends on (l).
  2. A paragraph heading glued to the end of a comment ('...)<I>2(g) Business credit.</I>' in
     Reg B Supplement I) filed all of 2(g) under 2(f); it is now split off as a heading.
  3. Chunker: text printed twice under one citation is stored once (Reg B 2026-06-30 repeats
     all of comment 107(a)(5); Reg E repeats 32(b)(1)-2). Reg Z lost 72 duplicate chunks, none
     in force. Different text under one citation is still concatenated.
- Source errors left as published: Reg E Supplement I restarts numbering '1., 2., 1., 2.' under
  17(b)(2) (a missing heading).
- Citation changes with the same text are real amendments (Reg E 2019-04-01 prepaid rule,
  Reg B 2026-07-21 rewrite of comment 4(b)-1).

## Parse-quality report (2026-11-28) - week 2 done
- evals/parse_audit.py (the old scratch audit + flip check, now in the repo; tests in
  tests/test_parse_audit.py). `python -m evals.parse_audit [--part 1002] [--fail-on-new]` writes
  reports/parse_quality.md + .json. Offline only; deterministic (two runs are byte-identical);
  report carries sha256 fingerprints of the cache files read, chunks.jsonl and ingest/ source.
- Known eCFR source errors live in evals/parse_audit_known.yaml (part, check, unit, citation
  glob, reason). Any gated finding not listed there is NEW and fails --fail-on-new.
- Result: 0 new findings in Z, B, E. Known: 3 Reg Z sibling gaps (1026.42(f)(4)(iii)), current
  Supplement I duplicates (Z 9, B 31, E 15). Reserved units with no text: 1026.44-45, App. I, P
  (Z), App. B (E).
- Earlier data/processed had been built with --no-fr (amending_documents empty everywhere). Rebuilt
  with `--offline` from the cached FR responses: 3083 chunks gained amending_documents, text unchanged.
- Audit counts differ slightly from the scratch audit: units counted with >= 1 live version;
  'marked paragraphs' compared with blocks that have a path (the unmarked intro is not a paragraph).
- The full audit needs data/raw (gitignored), so it runs locally; CI audits a committed real-XML sample
  instead (see "Audit in CI" below).

## Week 3 started (2026-11-28): dense, hybrid (RRF), cross-encoder rerank, ablation
- retrieval/dense.py: DenseRetriever, exact cosine over an in-process numpy matrix; FastEmbedEmbedder
  (BAAI/bge-small-en-v1.5, ONNX, CPU). Embeddings cached in data/processed/embeddings/ keyed by model +
  indexed text (first full embed of 13309 chunks: ~20 min CPU; cached runs: seconds).
- retrieval/hybrid.py: HybridRetriever, reciprocal rank fusion (k=60, depth 50 per component).
- retrieval/rerank.py: RerankRetriever over any first stage (depth 30), FastEmbedCrossEncoder
  (Xenova/ms-marco-MiniLM-L-6-v2). Re-checks flt.admits on every candidate (defence in depth).
- All take a RetrievalFilter; tests/test_retrievers.py runs the gate tests on every variant with a
  hash bag-of-words embedder (no model download in CI). 89 tests.
- `python -m evals.run_suite --ablation` -> reports/retrieval_ablation.md; `--retriever <variant>`.
  Optional deps: pip install -e ".[retrieval]" (fastembed). CI still runs BM25 smoke only.
- Deviation from plan: no Docker on this machine, so no pgvector/OpenSearch yet. The in-process index
  is exact; pgvector should replace DenseRetriever's storage behind the same search() contract.
- First ablation (13 DRAFT questions, diagnostic only, not results): recall@10 bm25 0.538, dense 0.577,
  hybrid 0.731, +rerank 0.731-0.769; MRR bm25 0.240 -> ~0.54 with dense or rerank. Rerank costs
  ~1.5 s/query on CPU. Stale share with the as-of filter off is 9-17%; 0% with it on, every variant.
- Misses in every variant (citations exist and are in force): 1026.19(f)(1)(ii) CD timing,
  1026.23(a)(3) rescission, 1002.105(b). Diagnosed: wording gap (rule never says "Closing Disclosure"),
  near miss in the right section ((a)(1) beats (a)(3)(i)), definition with other vocabulary.

## Week 3 fixes for the three misses (2026-11-29)
- retrieval/indexing.py: shared index text for BM25, dense and rerank. Section-name aliases: a section
  whose heading has a parenthetical name (1026.37 Loan Estimate, 1026.38 Closing Disclosure) lends it to
  every top-level subtree of another section that cites it (88 chunks: 1026.19(e), 1026.19(f), 1026.22(a)).
  Index text only; chunks.jsonl unchanged, so the parse audit still holds.
- retrieval/expand.py: CandidateExpander between first stage and rerank: follows references (§ refs,
  "paragraph (x) of this section", comment -> clause it interprets) and adds siblings of the top 5 hits,
  max 40, every added chunk through flt.admits. Variant `hybrid+expand+rerank`.
- Dense cache is per text now (data/processed/embeddings/emb_<model>.npz); seeded from the first matrix.
- Result (13 DRAFT questions, diagnostic): aliases raised MRR in every variant (bm25 0.240->0.306,
  hybrid+rerank 0.540->0.606) and fixed regz-le-timing (rank 1 everywhere), but none of the three
  targets entered the top 10 with MiniLM. Expansion does put all three targets in the rerank pool;
  MiniLM-L6 then ranks them 31/15/32. With BAAI/bge-reranker-base: CD timing 5, rescission 9, recall
  0.846, but regz-atr-factors drops out, MRR 0.511, ~16 s/query on CPU. regb-1071-after still missed.
- No reranker choice made yet: needs verified questions (13 drafts cannot separate these rows) and GPU
  or a smaller strong reranker for latency.
- evals/check_golden.py: mechanical screen (citation in force on as_of, answer-point word coverage,
  as-of pairs differ, abstention twins) + `--worksheet` -> reports/golden_worksheet.md (eCFR point-in-time
  link, cached text, checklist, flags). Never changes status. First run: 14 OK, 2 review, 0 fix.
  GoldenItem has verified_by / verified_on / verified_source.
- First verified item (2026-11-29, commit 7a149fb): regz-le-timing -> 1026.19(e)(1)(iii)(A).
- evals/golden/proposals.yaml: proposed citation / answer-point corrections + flags for the drafts,
  never applied automatically; the worksheet shows each with its own in-force check and direct
  per-paragraph eCFR links. Key flags: regb-1071-after likely wrong as drafted (on 2024-06-01 no one had
  to comply yet: first compliance date 2024-10-01 per 1002.114(b)); 1002.105(b) changed 2026-06-30
  (100 -> 1,000, new as-of pair); rescission question also covers open-end 1026.15(a)(3).

## Golden set verification (2026-11-29)
- All 16 items verified by hand against the eCFR on each item's as-of date (verified_by sathvik-1901,
  verified_on 2026-11-29, verified_source = point-in-time eCFR URL); each has notes on exceptions, scope
  and paragraphs deliberately not expected. Applied proposals are removed; proposals.yaml now holds
  only its header, ready for new items.
- Abstentions: regb-1071-before (twin not in force), oos-deposit-insurance (12 CFR 330), oos-reg-bi
  (17 CFR 240.15l-1). check_golden reads title-qualified citations ('17 CFR 240.15l-1') as well as
  'Part 330'; a part counts as outside if its title is not 12 or its part is not in config/corpus.yaml
  (raises if the corpus ever spans another title). All 16 items pass the mechanical screen.
- Citations narrowed where the answer sits in one subparagraph: 1026.19(f)(1)(ii)(A), 1026.23(a)(3)(i).
  Kept broad on purpose (any child is a hit): 1026.43(c)(2), 1026.43(e)(2)(vi), 1026.35(b)(3), 1026.4(d)(1).
  Rescission question now says closed-end credit (open-end 1026.15(a)(3) is not expected).
- regb-1071-before verified as an abstention: subpart B is not in force before 2023-08-29; the
  100-origination definition (1002.105(b), 2023-08-29 to 2026-06-30) belongs to regb-1071-after.
- regb-1071-after: on 2024-06-01 no institution had to comply yet, so 1002.114(b) is an expected citation
  with the tiered dates (2,500+: 2024-10-01; 500+: 2025-04-01; 100+: 2026-01-01). Dates moved on 2024-09-19
  and 2025-07-18; 1,000 threshold from 2026-06-30 (compliance 2028-01-01): candidates for new as-of items.
- Hybrid on the 13 scored verified items (abstentions are not scored for recall): recall@10 0.731,
  MRR 0.543, stale 0% with the as-of filter (9.2% without). Misses: regz-cd-timing, regz-rescission-period,
  regb-1071-after (neither 1002.105(b) nor 1002.114(b) in the top 10), and 1005.11(c)(1) for
  rege-error-investigation. Diagnostic only: too few items to publish.

## Audit in CI, chunk invariants, chunk_id fix (2026-11-29)
- tests/corpus_sample/: real eCFR cache files (72 files, 3.5 MB, byte-identical copies; .gitattributes keeps
  them -text) for 15 units chosen in selection.yaml (1026.3/.19/.42/.43, App. H and J, 1002.9/.102/.105/.114,
  1005.6/.11/.18, two versions each of Reg B and Reg E Supplement I), version indexes filtered to them.
  tests/test_corpus_sample.py ingests it offline (no FR), audits it and compares with expected_audit.json;
  its own CI step. Rebuild: `python -m evals.build_corpus_sample --snapshot` (needs data/raw). Reproduces the
  known findings (1026.42 gap, current B/E Supplement I duplicates), so the known-list matching is tested too.
- evals/parse_audit.py gated chunk invariants: duplicate_chunk_ids, interval_errors (order, overlap per
  citation), supersession_errors (target exists, same citation, starts on valid_to; successor linked),
  version_date_errors (against the eCFR version index, not our manifest), access_class_errors (class in
  config/entitlements.yaml and the default for the kind). Full corpus: 0 new findings.
- Bug found and fixed: make_chunk_id omitted the part, so Supplement I comments with the same number and
  date in Regs Z, B and E shared an id (171 ids, 365 chunks, 150 ids with 2+ chunks in force). Hybrid RRF,
  the expander and aliases key on chunk_id, so such chunks were merged or dropped at query time. Now
  make_chunk_id(title, part, citation, valid_from); every chunk id changed, nothing else in chunks.jsonl did
  (offline re-ingest; embedding cache is keyed by text). Retrieval on the 13 scored golden items unchanged
  (bm25 0.538/0.306, hybrid 0.731/0.543, hybrid+expand+rerank 0.769/0.606): no item hit a collision.
- Still open from the audit plan: text fidelity (XML paragraph text == chunk text), an independent oracle,
  unmarked paragraphs, then the weekly freshness / FR coverage / content-trend warnings.

## Benchmark and golden expansion batch 1 (2026-11-29)
- Harness: matching is part-aware (evals/harness.py chunk_matches / expected_part). A citation names its
  part (1026.19..., 'Appendix H to Part 1026'); bare 'Comment ...' takes the item's new `part` field, and
  loading fails without it. Comment sub-paragraphs match with a dot (Comment 19(f)(1)(ii)-1 covers -1.i).
  Results keep all k (top, top_parts). GoldenItem `split: dev|test` (default dev; the 16 seeds are dev);
  `run_suite --split`. check_golden links Supplement I via the item's part.
- Verified benchmark (13 scored): hybrid+rerank MiniLM recall@10 0.769, MRR 0.606, hit@1 0.538, best;
  bge-reranker-base same recall, MRR 0.503, hit@1 0.308, 3x latency. Misses in every variant:
  regz-rescission-period, regb-1071-after, regz-cd-timing (bge finds it at 5). Unchanged by part-aware matching.
- Batch 1: 33 drafts (14 dev, 19 test, 3 abstentions) appended to golden.yaml: 1071 compliance-date triple,
  1071 threshold pair (100 -> 1,000), TILA exemption threshold pair (Comment 3(b)-3.xv/.xvi), late-fee pair
  (1026.52(b)(1)(ii)), commentary items (Reg Z/B/E), 15 regulation-text items, consumer-phrased versions of
  the misses (test), out-of-corpus Reg C, Reg X, NCUA.
- Batch 1 verified (2026-11-29), all 33, by an automated check, not by hand (verified_by
  claude-ecfr-api-check): each unit fetched fresh from the eCFR versioner API (full/{as_of}; the endpoint
  requires Accept-Encoding gzip), cached text of every expected citation found verbatim, every number /
  date / amount in the answer points present; abstention parts confirmed on eCFR (1003 Reg C, 1024.17 Reg X,
  701.21 NCUA). Reviewer decisions: regz-rescission-plain adds 1026.23(f)(2) (same-creditor refinance
  exemption); regz-late-fee-2024-06 tests the eCFR $8 text plus a caveat that the rule is stayed (CFPB rule
  page; FR 2024-05011; a vacatur was not confirmed, so not claimed); regz-cd-hand-delivery-example adds that
  Saturday counts as a business day (Comment 19(f)(1)(ii)-1). proposals.yaml is down to its header.
  check_golden: 48 OK, 1 review (the late-fee caveat is not eCFR text: expected).
- Open: verified seed regz-rescission-period does not mention 1026.23(f)(1) (residential mortgage
  transaction, i.e. a purchase loan, has no right to rescind); left as is to preserve the seeds.
- Diagnostic on drafts (not results), hybrid+expand+rerank MiniLM: dev recall 0.769 / MRR 0.296, test 0.765 /
  0.504. Misses show the next problems: year-indexed commentary (.xv/.xvi never retrieved), consumer phrasing
  of the misses (rescission retrieves the H-9 model form), cross-regulation drift (a Reg E fee question gets
  Reg Z comment 13(i)), regulation text vs its commentary (late fee 2024-01 gets Comment 52(b)(1)(ii)-3).

## MVP: grounded answers, API, UI (2026-11-29)
- 49-question retrieval baseline (all verified, 43 scored; reports/retrieval_ablation.md): hybrid 0.767 recall@10
  / MRR 0.391; hybrid+rerank MiniLM 0.767 / 0.485; bm25+rerank best MRR 0.503; bge-reranker-base 0.767 / 0.432
  at 811 ms. Stale 0% with the as-of filter in every variant. Retrieval code unchanged.
- answer/llm.py: ClaudeAnswerer (claude-opus-5-5, beta.messages.create, output_config effort medium + json_schema
  {abstain, abstain_reason, answer, citations}, fallbacks "default" with beta server-side-fallback-2026-07-01;
  refusal / max_tokens -> abstention) and ExtractiveAnswerer (no LLM: quotes top 2, abstains below a top
  reranker score). anthropic 2.14 installed (not 1.x).
- answer/pipeline.py: AnswerService(retriever, answerer, k=8): build_filter(role, as_of) -> sources S1..Sk ->
  draft -> check(): citations must be sent ids (inline [S#] too), unknown ids dropped and reported, no valid
  citation -> abstain; before 2017-01-03 -> abstain without retrieval. Point-in-time eCFR links incl. appendices.
- api/app.py (python -m api): GET / UI (api/static/index.html), GET /api/health, POST /api/ask; validation:
  question 3-1000 chars, as_of not in the future (UI uses the local date), role in config/entitlements.yaml.
  Service built lazily (hybrid+rerank over the full corpus; Claude if ANTHROPIC_API_KEY/AUTH_TOKEN, else
  extractive; REGINTEL_ANSWERER to force).
- tests/test_answer_e2e.py (13): HTTP -> answer on the smoke corpus with a scripted writer (as-of: 2019 sees the
  43% text, 2023 never does), abstention, hallucinated citation withheld, pre-corpus date, 422s, UI/health,
  extractive mode, eCFR links, and the real SDK call through httpx2.MockTransport (request shape + parsing;
  refusal -> abstention). dev extra now includes fastapi, httpx, anthropic so CI runs them.
- evals/answer_eval.py: abstention accuracy, false abstentions, citation precision/recall, answer-point coverage,
  per split. Extractive, threshold 0.508 calibrated on dev: abstention 0.967 dev / 0.789 test (0/2 test
  abstentions caught), citation recall 0.404 dev / 0.667 test. The Claude run is not done: no API key here.
- demo/run_demo.py + demo/README.md (captured output). .claude/launch.json for the UI lives in D:/RAG-project.

## GPU reranking (2026-11-29)
- retrieval/device.py: device "auto" (default; $REGINTEL_DEVICE) = CUDA if a session really starts on it,
  else CPU; "cuda" errors instead of running on CPU; "cpu" forced. Checks the session's providers, since
  onnxruntime drops to CPU silently. Embedder and cross-encoder both take `device=`; runs record it.
  `--device` on run_suite; tests/test_device.py covers every fallback path with fakes (no GPU in CI).
- Local env: onnxruntime (CPU) swapped for `onnxruntime-gpu[cuda,cudnn]==1.32.0` (CUDA 13 + cuDNN 9 from
  nvidia-* wheels, loaded by ort.preload_dlls()). It includes the CPU provider, so CPU fallback needs nothing
  else. `pip check` warns that fastembed wants `onnxruntime`: expected, same module. Revert:
  `pip uninstall onnxruntime-gpu && pip install onnxruntime==1.32.0`. RTX 4060 Laptop, driver 621.14.
- evals/bench_rerank.py -> reports/rerank_device_benchmark.md: identical pools on both devices. Same top 10
  on CPU and GPU for all 13 questions, both rerankers. Median ms/query: MiniLM 2282 -> 139 (16.5x),
  bge-reranker-base 15151 -> 600 (25x). End-to-end ablation on GPU: every recall/MRR/stale/rank identical
  to CPU; hybrid+expand+rerank 2554 -> 239 ms, with bge-reranker-base 15927 -> 720 ms.
- The reranker choice is still open: GPU removes the latency objection to bge-reranker-base, not the
  quality trade-off (CD timing 5, rescission 9, but atr-factors out of top 10, MRR 0.511 vs 0.606).

## Next steps
1. Week 3, remaining:
   a. Golden set: 49/49 verified; keep expanding toward ~200 (~30 as-of pairs, ~20 abstentions); decide
      on the regz-rescission-period 1026.23(f)(1) gap.
   b. Choose a reranker on verified items (MiniLM vs bge-reranker-base); GPU path is in place.
   c. pgvector (+ OpenSearch for BM25) once Docker is available; same RetrievalFilter contract.
2. Week 5: authored SOPs (internal/restricted classes) + ACL red-team suite, zero leaks.
3. Week 6: run evals.answer_eval --answerer claude (needs a key; 49 billed requests); corrective loop; MCP server.
Known limit: BM25 IDF is computed over all chunks incl. restricted (term-rarity side channel).

## Conventions
- Python 3.12+, `pip install -e ".[dev]"`, set REGINTEL_CONTACT env var (User-Agent email).
- Before committing: `ruff check .`, `pytest -q`, `python -m evals.run_suite --smoke --min-recall 1.0`.
  If ingest/ or evals/parse_audit.py changed: `python -m evals.parse_audit --fail-on-new` (full corpus) and
  rebuild the sample snapshot (`python -m evals.build_corpus_sample --snapshot`) when its output changes.
- README states plainly what is real vs synthetic (entitlements are synthetic; fixtures abridged).
- Never report draft golden items as results.
