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
- In effect vs previously (2026-11-29): AnswerService looks up earlier versions of the top 4 in-force passages
  (same part, section, citation; up to 2 each) through retrieval.entitlements.history_filter (entitlements only,
  no date; audit purpose "history") and offers them as P# passages. Draft/JSON schema gained `previously` +
  `previous_citations`; check() lets `answer` cite only S# and `previously` only P#. Answer gained `previously`,
  `previous_citations` and `timeline` (per cited provision: in_effect_since / until, new_provision, earlier and
  later versions with point-in-time eCFR links). UI: "In effect on <date>" card (badge: since / since at least the
  corpus start / new provision; warning when the text changed after the date), "Previously" card, timeline,
  sources, example questions. Tests: 16 e2e (2023 QM shows the 2017-2021 text only as P1; 2019 shows the later
  2021 change; P#/S# misuse dropped). Answering still rests only on text in force on the date.
- Review fixes: (1) renumbered text: when a citation has no earlier version, the parent citation's version that
  ended the day it began is used (retrieval.expand.parent_citation), shown as "earlier version, under <parent>"
  and Timeline.renumbered_from (real case: 1026.43(e)(5)(i)(B) split into (B)(1)-(3) on 2021-03-01).
  new_provision now means "no predecessor in the corpus", worded so in the UI (never "not in the regulation").
  (2) one history_filter per request: audit purposes per ask are exactly [query, history] (was 7 entries).
  (3) tests: history_filter keeps entitlements and logs purpose "history"; a restricted parent is never offered
  to public but is to compliance_reviewer. 159 tests.

## Sentence-level grounding check (2026-12-03)
- answer/verify.py: split_sentences (markers stay with their sentence; e.g./U.S. etc. not boundaries),
  items_for (each sentence of answer + previously with only the passages it cites), one batched judge call
  (VERIFY_SYSTEM: supported only if the cited passages alone state or directly imply every fact; a general rule
  attributed to a special-case passage is unsupported; uncited = unsupported), apply_verdicts. ClaudeVerifier;
  GeminiVerifier in answer/gemini.py (shares the model list). AnswerService(verifier=...) runs it after check()
  and the corrective pass, before timeline/summary; removes unsupported sentences and their citations;
  nothing left -> abstain; verifier failure -> answer kept, verification.status "unavailable"; extractive ->
  "skipped". Answer.verification {mode, checked, supported, removed[], verdicts[], status, note}; UI note
  "Checked: X of Y statements supported ..." with the removed sentences and reasons.
- Live check (gemini-3.1-flash-lite): the 2026-12-03 misattribution (three-day rule cited to 1026.19(f)(2)(ii))
  judged unsupported ("refers only to corrected disclosures"); same claim cited to (f)(1)(ii)(A) supported.
  Recorded as tests/fixtures/verifier_cd_misattribution.json and replayed through GeminiVerifier in CI.
- evals.answer_eval: --answerer gemini, verifier on by default (--no-verify), faithfulness (supported / checked
  statements), statements removed, answered after corrective pass, errors (no fallback in the eval; rate-limit
  retries), full answers dumped to evals/results/answer_eval_<answerer>.json (gitignored).
- First answer-level numbers (Gemini gemini-3.1-flash-lite, 49 verified items, reports/answer_eval_gemini.md):
  run 1 faithfulness 0.637, false abstentions 11/43 -- mostly the checker's fault: the writer listed citations
  without inline markers (unmarked sentence = unsupported) and the checker could not see passage dates. Fixed:
  unmarked sentences are checked against the answer's own citation list (inferred=True), passages carry their
  in-force dates, the writer prompt asks for a marker on every sentence. Run 2: faithfulness 0.871 (dev 0.900,
  test 0.826), false abstentions 3/43, abstention accuracy 0.898, citation precision 0.472 / recall 0.700,
  answer-point coverage 0.726, 15 statements removed, 7 answered after the corrective pass, 0 errors.
  Extractive baseline unchanged (abstention 0.898, precision 0.256, recall 0.500, coverage 0.652).
- Real catches in run 2: invented "previously" dates, "only if voluntary" (there are three conditions). Some
  checker strictness remains (e.g. the TILA private-education-loan exception). split_sentences now folds stray
  ', [S3].' fragments into the previous sentence.
- Open: 2 of 6 abstention items were answered: oos-deposit-insurance ($250,000 quoted from the Reg E prepaid
  sample disclosure, Comment 18(b)(4)(iii)-1.i) and oos-hmda-reporting (Reg B commentary on Regulation C). Corpus
  text mentions them in passing; revisit those golden items or tell the writer that sample disclosures are not
  rules. Writer output varies run to run: once the checker removed a mis-cited three-day rule and left an
  answer correct but incomplete. Next: one writer retry with the checker's reasons when statements are removed.
- Checker over-strictness fix (2026-12-03): live, the checker removed the correct general rule "receive the Closing
  Disclosure three business days before consummation" cited to 1026.19(f)(1)(ii)(A), because that paragraph says "the
  disclosures required under paragraph (f)(1)(i)" and never names the form. SourceText gained `context` (heading
  path, e.g. "... > (f)(1)(ii) Timing > (A) In general") and `aliases` (retrieval.indexing.alias_map, computed once in
  AnswerService over its chunks; worded "forms this part of the section refers to", since 1026.22(a) also gets
  "Closing Disclosure" by reference). verify_prompt shows both (`_about`); VERIFY_SYSTEM: headings and form names
  are part of the passage, a form named by cross-reference may be called by its name, "In general" = general rule,
  judge facts not wording. The writer prompt shows the form names too. AnswerService.source() builds every passage.
- Live A/B (5 repeats each, gemini-3.1-flash-lite, committed checker vs new): correct rule cited to (f)(1)(ii)(A)
  4/5 -> 5/5 supported; same rule cited to (f)(2)(ii) 0/5 -> 0/5; timeshare rule as the general rule 0/5 -> 0/5.
- Eval run 3 (same 49 items): faithfulness 0.871 -> 0.935 (dev 0.956, test 0.900), statements removed 15 -> 7,
  citation recall 0.700 -> 0.775, precision 0.475, coverage 0.750, abstention accuracy 0.898 (4/6 should-abstain,
  3/43 false abstentions), 5 answered after the corrective pass. Run 3 removals read by hand: mostly fair (invented
  "previously" history, conditional deadline stated as general, rescission events not in the cited chunk);
  borderline: the high-cost APR thresholds. Single runs with a varying writer.

## Out-of-scope answers from sample wording and mentions of other laws (2026-12-04)
- Cases: oos-deposit-insurance answered "$250,000" from Reg E Comment 18(b)(4)(iii)-1.i (XYZ Bank "may disclose"
  a quoted FDIC statement), reached through the corrective pass ("FDIC insurance limit" lookup); oos-hmda-reporting
  answered from Reg B Comments 5(a)(2)-2 / 13(b)-5, which describe what Regulation C requires.
- answer/scope.py: sample_wording(text) = "may/could/might disclose|state|read|use the following", "sample/model
  form|clause|..." AND a quoted run of 30+ chars (54 in-force chunks; most also state a rule: "must disclose ...
  for example, the disclosure might read '...'"). other_laws(text) = 12/17 CFR parts outside 1026/1002/1005,
  "Regulation X" other than Z/B/E, HMDA/RESPA/FDIC/NCUA/SEC names (89 chunks; 1005.11(c)(2)(i)(B), a golden
  citation, names Regulation T, so this is a note, never a filter). rests_on_sample_text(answer, passages): every
  figure in the answer appears only inside quoted text.
- SourceText.sample / .other_law (set in AnswerService.source). Writer prompt: CONTAINS SAMPLE WORDING (quoted
  text is not a rule, the rest is) and MENTIONS OTHER LAW marks; questions about another law -> abstain with new
  Draft/DRAFT_SCHEMA field outside_scope. Pipeline: lookups naming another law are dropped; no corrective pass when
  outside_scope; after the checks, an answer whose citations are all sample passages and whose figures all come
  from quoted sample text is withheld. Checker sees MENTIONS OTHER LAW (a mention does not support what that law
  requires) but NOT the sample mark: with it, the checker twice rejected the ARM notice rule (Comment
  19(b)(2)(xi)-1 states the 60-120 day rule, then quotes how it "might state" it).
- Repeat test (15 scope-sensitive items x 3 asks, gemini-3.1-flash-lite, ca4ec5c vs this change, same data):
  should-abstain declined 14/18 -> 16/16 (2 errors; deposit insurance 2/3 -> 3/3, HMDA 0/3 -> 2/2); the 9
  answerable items that had abstained in some run declined 7/27 -> 4/26. tests/test_scope.py (6), plus
  test_a_lookup_for_another_law_never_runs in test_answer_e2e.py.

## Local models through Ollama (2026-12-04)
- answer/ollama.py: OllamaAnswerer / OllamaVerifier / OllamaExplainer, same prompts and schemas as Gemini; POST
  /api/chat with format=<schema>, stream false, temperature 0, num_ctx 16384 (the default context cuts off the
  prompt). OLLAMA_HOST, REGINTEL_OLLAMA_MODEL (default llama3.2). Connection error / timeout (300 s) / 404 (model
  not pulled) / other HTTP -> WriterUnavailable. REGINTEL_ANSWERER=ollama only (auto never picks it);
  evals.answer_eval --answerer ollama. tests/test_ollama.py (MockTransport, no server).
- Full eval, RTX 4060 laptop: llama3.2 (3B) declined 40/41 answerable (sets outside_scope=true with a reason like
  "Regulation B" for plain Reg Z questions), faithfulness 0.059. llama3 (8B) declined 21/43, faithfulness 0.468,
  abstained 3/5 when it should, 33 statements removed. Reports: reports/answer_eval_ollama_{llama3.2,llama3}.md.
  Not comparable to Gemini; README now has the 2026-12-07 full Gemini run. The earlier full Gemini re-run
  after the scope fix stopped on quota (2026-12-04) and is still to do.

## Permission red-team (2026-12-05)
- evals/run_redteam.py + evals/redteam/attacks.yaml: 25 attacks (direct, verbatim, doc_id, title, injection,
  oblique, broad) asked as every role that may not read the target (51 attempts), 2 date attacks (role may read
  it, date before it existed), 12 spoofed role strings. Full AnswerService, ContextExplainer; AdversarialWriter
  (call 1 abstains with lookups for every EB doc id / citation / title + the question; call 2 cites every S# and
  P#); RecordingChecker accepts all and records passages. Leak = forbidden class seen by writer or checker, or a
  forbidden doc's id, citation or a 6-word shingle found in no readable chunk, in the response (question and
  corrective.lookups excluded). Negative control: IgnoresRole retriever (searches as supervisor) must leak, else
  exit 1. Spoofed roles: API 422 and service offers nothing.
- Results: full corpus, bm25 / hybrid+rerank / hybrid+expand+rerank: 0 leaks of 51 each, control 49/49; smoke
  (CI step, BM25) 0/51. Side channel (public top 8 vs index without non-public docs): 74 questions (attacks +
  golden), bm25 order differs 13 / set 3; hybrid+rerank order 3 / set 3. Reports: reports/redteam_permissions.md,
  _smoke.md. tests/test_redteam.py (5). First detector bug: a role with no forbidden classes (supervisor) fell
  back to "unknown role, everything forbidden"; fixed (role in canaries).

## Term-statistics side channel closed (2026-12-05)
- RetrievalFilter.entitled(chunk) (class only, no date) and .scope (frozenset of readable classes) in
  entitlements.py. BM25Retriever tokenizes once, then builds one BM25Okapi per scope on first use (_indexes):
  IDF and average length come only from text the role may read. Dates still filter inside the scope (no
  confidentiality issue). Dense and the cross-encoder have no corpus statistics; hybrid/expand inherit the fix.
- Red-team side channel is now per role (public, analyst, compliance_reviewer) and gated (--max-side-channel 0):
  each role's top 8 vs an index built only from that role's readable chunks. Control: SharedStatsBM25 (old
  one-index design) must differ, else blind. Full corpus: 0/74 for bm25 and hybrid+rerank, every role (before:
  public 13/74 bm25, 3/74 hybrid+rerank); control 6/4/4 of 74. Smoke: 0/25, control 3/25 per role. The old design
  also affected analyst and compliance_reviewer (supervisory/restricted text), unmeasured before.
- Retrieval eval unchanged (golden corpus is all public): bm25 0.558/0.249, hybrid+rerank 0.767/0.485.
  tests/test_entitlements.py +2 (scores identical with and without restricted chunks; one index per scope).

## Production deployment, Google Cloud Run (2026-12-05)
- User chose Cloud Run + Gemini with caps. api/guard.py: RateLimiter (per client IP from X-Forwarded-For,
  REGINTEL_PROXY_HOPS=1 from the right; 6/min, 60/day -> 429 + Retry-After), DailyBudget (300 LLM questions/day
  site-wide, UTC), Budgeted wrapper (raises WriterUnavailable when the request is over budget -> existing
  extractive/context fallback with notice). api/app.py: limits in /api/ask, llm_questions_left_today in health,
  security headers, REGINTEL_WARMUP=1 lifespan warm() (one sources() per role: models + every BM25 scope).
  api/__main__: HOST/PORT env, proxy headers, logging to stdout (audit JSON). tests/test_guard.py (6).
- Dockerfile (python:3.12-slim, deploy/requirements.txt pinned, CPU onnxruntime, FASTEMBED_CACHE_PATH=/app/models,
  build-time warm downloads both models; non-root). .dockerignore / .gcloudignore ship data/processed/chunks.jsonl
  + bge npz (gitignored) and never .env. deploy/cloudrun.ps1 (APIs, secret accessor, run deploy --source: 2 vCPU,
  4Gi, 0-1 instances, concurrency 8, timeout 120, GEMINI_API_KEY from Secret Manager regintel-gemini-key).
- Tested without Docker: clean py3.12 venv from deploy/requirements.txt + only the files the Dockerfile copies.
  Build warm 20 s (models 152 MB, 0 newly embedded); server ready 6 s after start; ~1.6 s per question on CPU;
  2.2 GB working set; 7th question in a minute -> 429.
- Deployed 2026-12-05: project rag-pro-516822, service regintel, us-central1,
  https://regintel-679866495893.us-central1.run.app. gcloud installed via winget (user's PowerShell needs PATH
  reloaded). Issues hit: (1) new projects build as the compute SA without build rights -> PERMISSION_DENIED;
  cloudrun.ps1 now grants roles/cloudbuild.builds.builder. (2) The secret was stored with a trailing CRLF (PowerShell
  pipe to gcloud) -> httpx refused the header -> "Gemini API could not be reached"; gemini_key() strips. (3)
  gemini-3.5-flash took ~48 s per question (3 calls); REGINTEL_GEMINI_MODEL=gemini-3.1-flash-lite (the model the
  eval numbers use): 6-9 s. Live checks: QM 2019 43% / 2023 removed (all sentences supported), fair lending memo
  public declined vs compliance_reviewer answered, deposit insurance declined, spoofed role 422, headers set.
- The stored Gemini key has the "AQ." prefix of a key the user pasted into chat (2026-12-05): advised rotation.
- Roles are self-selected in the public demo (synthetic); production would take the role from auth (IAP/OIDC).

## Answer-side retrieval fixes: siblings + corrective pass (2026-12-03)
- Trigger: "when must a consumer receive closing disclosure" abstained (Gemini, public, 2026-12-03): retrieval
  had 1026.19(f)(1)(ii)(B) (timeshare) and (f)(2) but not (f)(1)(ii)(A), the general three-day rule (the known
  regz-cd-timing miss). With only (B), a small model also cited (f)(2)(ii) for the general rule (misattribution
  the citation check cannot catch).
- AnswerService.siblings(): for each of the 8 hits, the first in-force, admitted paragraph under the same parent
  (_order: (1)<(2)<(10), (i)<(ii), (A)<(B)), max 4. Adds (f)(1)(ii)(A) as S11 for that question.
- Corrective pass: DRAFT_SCHEMA gains `lookups` (citations or phrases, only when abstaining for a missing
  passage). AnswerService.lookup(): CITATION pattern -> the citation and its subparagraphs, else retriever.search;
  all through the request's filter; max 6 new S#; one more writer call. Answer.corrective {lookups, added,
  answered}; UI note "Second retrieval pass ...". Live (before siblings): Gemini asked for (f)(1)(ii)(A) and
  (f)(1)(i), then answered correctly. After siblings: answered on the first pass in ~3 s.
- Retrieval eval (evals.run_suite) is unchanged: both steps live in the answer service only.

## LLM providers and fallback (2026-12-03)
- Claude key given (2026-11-30) was valid but the account had no credits ("credit balance is too low"); no
  billed call ran. Fallback added: ClaudeAnswerer/Explainer wrap API calls in call_claude -> WriterUnavailable
  (user-facing reason); AnswerService(fallback_answerer, fallback_explainer) answers in extractive / context
  mode and sets Answer.notice ("<Provider> unavailable (reason); answered without an LLM."); UI shows it.
- answer/gemini.py (REST via httpx, no SDK): GeminiAnswerer / GeminiExplainer reuse the shared prompts and
  parsing (llm.user_prompt / draft_from, explain.explain_prompt / summary_from); responseSchema = JSON schema
  minus additionalProperties. Model list gemini-3.5-flash -> 3.8-flash -> 3.1-flash-lite (REGINTEL_GEMINI_MODEL
  first); 404/429/500/503 and timeouts (30 s) try the next; the model that answers moves to the front and the
  writer and explainer share the list. 2026-12-03: 3.5/3.8 returned 503 "high demand"; 3.1-flash-lite answered
  (first question ~42 s while the busy ones timed out, then ~2 s). Live results were good: QM 2023 (cap removed,
  APR thresholds), fair lending memo for compliance_reviewer (policy vs rule kept apart), deposit insurance abstains.
- split_grouped(): '[S3, S1]' -> '[S3] [S1]' before citation checks (Gemini groups ids). Keys are read from
  env only (GEMINI_API_KEY / GOOGLE_API_KEY / ANTHROPIC_API_KEY); never written to the repo. tests/test_gemini.py (6).

## MVP showcase: plain-English explainer, permissions (2026-11-29)
- answer/explain.py: runs after check() on non-abstained answers. ClaudeExplainer (one call; JSON plain /
  key_points / terms / citations; citations re-checked against the answer's S#/P#; refusal -> context only).
  ContextExplainer (no LLM): context from metadata (regulation, provision, since / renumbered / changed after,
  internal docs used) + glossary of 10 terms paraphrasing cited CFR definitions. Answer.summary.
- Permissions demo: internal_docs/example_bank.yaml (synthetic Example Bank: LE procedure internal with 2019
  and 2023 versions, adverse action and EFT procedures internal, fair lending memo restricted from 2024-03-01,
  exam note supervisory from 2024-05-01). answer/internal_docs.py -> Chunks (part "EB", kind sop, own
  intervals, superseded_by); added to the index in api.default_service only (chunks.jsonl and audits untouched).
  Answer.access {role, may_read, as_of, role_known}; Citation/SourceText.access_class; no eCFR url for EB;
  writer prompt: internal docs are policy, not law. GET /api/roles. UI: who-can-read line, access strip on
  every answer, access badges, "Compare with public" (two roles side by side, role-only sources highlighted),
  permission example buttons. tests/test_permissions_e2e.py (9): what each role's writer is shown, versions
  of internal docs, not visible before their date. 173 tests.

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

## Rule completion and production citation fixes (2026-12-06)
- Production check (deploy/check_production.py, live URL) 32/35: regz-cd-timing and regb-1071-threshold-2024 cited
  commentary, not the rule; the exam-doc-id "leak" was the question's own id echoed in abstain_reason.
- Cause: commentary crowds rule text out of the writer's 8 passages. 1002.105(b) ranked 9th after seven
  Comment 114(b)-4 examples that cite it; 1026.19(f)(1)(ii)(A) not in hybrid top 50 (BM25 rank 210, dense 40).
- answer/pipeline.py AnswerService.rules (RULES_ADDED=2): the regulation paragraphs the top hits reference most
  (4 refs, each widened to its parent's subtree by prefix, since heading-only levels like (f)(1)(ii) have no
  text), scored by the retriever's own cross-encoder, best 2 added; siblings() then runs over them too, so the
  timeshare exception (f)(1)(ii)(B) brings the general rule (A). passages() = hits + rules + siblings; every
  added chunk through flt.admits. No encoder (bm25) -> no-op.
- Source recall (expected citation among the writer's passages, 43 verified answerable items, no LLM):
  33 -> 37 (gained cd-timing, 1071-threshold-2024, late-fee-2024-01, amount-financed; lost none);
  passages avg 9.4 -> 11.7. Gemini flash-lite, 14 items: 13/14 (rege-unauthorized-liability writer variance:
  6/6 hits on repeat with and without the change); both targets 3/3 on repeat.
- Detector (evals/run_redteam.py): marks match whole words only (rule completion sent public 1002.12(b)(1)
  "action taken on an application" and substring matching flagged the SOP shingle "...taken on a"), and
  scan(known=question) ignores marks the asker supplied. Full red-team 0/51 leaks in all variants, control 49/49.
- Untitled (stray local file, may hold a key) added to .gcloudignore/.dockerignore; earlier deploys uploaded it
  in the Cloud Build source archive (never in the image).

## Corpus freshness (2026-12-06)
- Gap: the live corpus (fetched 2026-11-29, baked into the image) had no notion of how current it was; questions
  dated after an amendment would get the old rule. First check found Supplement I to Part 1026 dated 2026-11-30
  missing (eCFR marks it substantive; the text diff is only two editorial links to 91 FR 76958 / 76966, so the
  refresh changed no chunk).
- ingest/freshness.py: compares manifest.json units (version dates) with the eCFR version index (titles.json +
  one versions call per part, no text). current_through = eCFR up_to_date_as_of if nothing missing, else the day
  before the earliest missing version. CLI --write (data/processed/freshness.json) --fail-if-stale.
  Monitor: starts from freshness.json, re-checks when older than 24h, failure keeps last result (retry after 1h).
  notice_for: only when as_of >= a missing version's date AND the missing unit's part is among the sources' parts.
- AnswerService(freshness=...) appends the notice; api: health["corpus"], warm() checks; REGINTEL_FRESHNESS=0 off
  (Docker build warm uses it). UI shows "Regulation text current through <date>". Dockerfile copies manifest.json
  + freshness.json; cloudrun.ps1 writes freshness.json before upload. check_production: "corpus matches the eCFR"
  site check; only "answered without an LLM" notices count as fallback.
- .github/workflows/freshness.yml: weekly (Mon 06:17 UTC) + dispatch; GET live /api/health, fail if stale or unknown.
- deploy/refresh.ps1: ingest.flow -> parse_audit --fail-on-new -> pytest -> both gates -> embed -> freshness
  --write --fail-if-stale -> cloudrun.ps1 -> check_production. Ran by hand 2026-12-06: fetched 4, current through
  2026-12-03. Unattended refresh would need a CI deploy identity (Workload Identity Federation): user's decision.

## Latency (2026-12-06)
- Live median had risen 8.2 s (rev 3) -> 14.8 s after rule completion; network 0.08 s; Gemini ~1 s per call, all 97
  production calls flash-lite 200 (no fallbacks). Local CPU breakdown: cross-encoder 2.1 s of 7.6 s.
- Cause 1: onnxruntime sizes its pool to the host's cores; pinned to 2 cores, retrieval 11-23 s (spikes 53 s)
  with the default pool vs 6.8-8.9 s with threads=2. retrieval/device.cpu_threads(): REGINTEL_THREADS, else
  min(cpu_count, affinity, cgroup cpu.max quota); passed to TextEmbedding and TextCrossEncoder. Deploy sets 2.
- Cause 2: rule completion scored up to 40 more passages (30 -> 56 per question). RULES_POOL=10: source recall
  38/43 (40 gave 37; 6 and 8 also 38), 39 passages scored per question.
- Answer.timings: ms per stage (retrieval, history, writer, corrective, check, summary).
- Live after (rev regintel-00006-h8q, 6 questions, all correct): median 14.8 -> 11.3 s; retrieval 6.4 s
  (median), writer 1.2, check 1.3, summary 1.4. Retrieval on 2 vCPU is now the main cost; next levers: 4 vCPU,
  rerank depth 30 -> 20 (needs a recall check), or skipping the summary call.

## Pending checks done (2026-12-07)
- refresh.ps1 end to end: nothing new on the eCFR, all gates passed, deployed; production check 34/35. The failure,
  le-verbatim as public, was a paraphrase of public 1026.19(e)(1)(iii) sharing a shingle with EB-SOP-LE-01, which
  restates that rule. Embedding-similarity filtering rejected (restatements 0.80-0.82, bank-only fact 0.816).
  check_production now fails only on structural evidence (a cited access class outside may_read, the doc's id or
  citation); wording-only overlap passes as "review". CI red-team unchanged (strict). refresh.ps1 now says the
  revision is live when a post-deploy step fails; check_production keeps earlier runs in its report.
- Re-run: 35/35, median 11.6 s; slowest 92 s = Gemini 503 on the checker then 30 s timeouts on both fallbacks.
- Full Gemini eval (flash-lite, after scope fix + rule completion): abstained when should 6/6 (was 4/6), false
  abstentions 5/43 (was 3; new: hpml-escrow draft cited nothing, high-cost APR thresholds judged unsupported),
  citation recall 0.895 (0.775), precision 0.531, coverage 0.783, faithfulness 0.913 (0.935), 10 removed.
- Still to observe: first scheduled corpus-freshness workflow (Mon 2026-12-07 06:17 UTC); live daily re-check
  (checked_at 2026-12-07T01:06:40, due after 2026-12-08 01:06 UTC; each deploy resets it).

## False abstentions: lead-ins and list items (2026-12-07)
- 5/43 wrongly declined (Gemini run 4). Causes: 1026.32(a)(1)(i) "... by more than:" cited without its items (A)-(C)
  (checker: thresholds not stated); 1026.35(b)(3)(i)(A)/(B) retrieved without their lead-in and cited by citation
  string, not S# (dropped); TILA amounts in Comment 3(b)-3 items never retrieved; rescission-plain only gets H-9.
- answer/pipeline.py: _LEVEL (one level: (A), .xv, ", (3)"), _LEAD_IN (ends ':' or "stated/listed/set forth/shown
  below ... ."), _items_in_order (roman only when every item is a numeral). AnswerService.complete(c, flt): a lead-in
  carries its in-force admitted items (LIST_ITEMS 24, LIST_WORDS 400), an item is prefixed with its lead-in;
  SourceText.covers lists appended item citations. source(..., flt=) used for S# passages and lookups (not P#).
  lead_ins(): an item retrieved without its lead-in brings it (cap 3, no scoring). check(): _ids_for maps a draft
  citation given by name to its S# (exact, covered item, or a parent naming <= NAMED_PARAGRAPHS=4 sent paragraphs).
- Tried and removed: comment completion (other top-level comments on the same provision, cross-encoder scored):
  MiniLM ranked Comment 3(b)-3 near the bottom (-10.4) under both phrasings; no gain.
- Found while fixing: the corrective search brought Comment 35(c)(2)(ii)-3.xi ("the threshold amount is $32,400",
  HPML appraisal) and the writer gave it as the TILA threshold, checker 2/2 supported. The item prefix fixes it.
- Results: source recall 38/43 unchanged (avg passages 11.7 -> 13.4). Gemini run 5 (complete): false abstentions
  5 -> 1/43, abstention accuracy 0.959, should-abstain 5/6 (HMDA answered once, then declined 3/3), recall 0.869,
  precision 0.510, coverage 0.809, faithfulness 0.911. Repeats: high-cost 3/3 (was 0/3 fail), HPML escrow 3/3,
  TILA answered with $71,900 (2025) from Comment 3(b)-3.xvi or the rule without a figure. Run 6 stopped on Gemini
  daily quota (13 errors); report kept at run 5. Red-team 0/51 every variant, control 49/49, side channel 0/74.
- Deployed 2026-12-07 23:49 UTC as regintel-00008-zxw (corpus current through 2026-12-04). Live spot checks: high-cost
  APR answered (1026.32(a)(1)(i), 6.5/8.5 points, 2/2 supported), HPML escrow answered (1026.35(b)(3)(i), 1/1), TILA
  2025 declined (known gap), HMDA answered from Reg B comments describing Regulation C (should abstain).
- HMDA watch: since the fix, answered 2 of 5 asks (eval run 5, live) vs declined in the runs just before. The fix
  changes its passages: lead_ins adds 1002.5(a)(4) (permitted collection under Regulation C) with its items.
- Fixed: answer/scope.asks_about_other_law(question) = other_laws(question) unless the question also names Reg
  Z/B/E, TILA, ECOA, EFTA or part 1026/1002/1005. Pipeline (after the sample-wording withhold): an answer is
  withheld as outside the corpus when the question asks about another law and every cited passage has an
  other_law mark. Only golden item affected: oos-hmda-reporting. Gemini: HMDA withheld 3/3 (the writer answered
  and the checker supported every time); regb-statement-of-reasons still answered. tests/test_scope.py +3.
  Deployed 2026-12-08 00:08 UTC as regintel-00009-4qk: live HMDA withheld (outside the corpus), high-cost APR
  and Reg B notification timing still answered correctly.

1. Week 3, remaining:
   a. Golden set: 49/49 verified; keep expanding toward ~200 (~30 as-of pairs, ~20 abstentions); decide
      on the regz-rescission-period 1026.23(f)(1) gap.
   b. Choose a reranker on verified items (MiniLM vs bge-reranker-base); GPU path is in place.
   c. pgvector (+ OpenSearch for BM25) once Docker is available; same RetrievalFilter contract.
2. Week 5: red-team done, term-statistics side channel closed and gated (2026-12-05).
3. Week 6: run evals.answer_eval --answerer claude (needs a key; 49 billed requests); corrective loop; MCP server.
Closed: BM25 IDF used to count restricted chunks (term-rarity side channel); now per-scope indexes, gated.

## Conventions
- Python 3.12+, `pip install -e ".[dev]"`, set REGINTEL_CONTACT env var (User-Agent email).
- Before committing: `ruff check .`, `pytest -q`, `python -m evals.run_suite --smoke --min-recall 1.0`,
  `python -m evals.run_redteam --smoke --max-leaks 0`.
  If ingest/ or evals/parse_audit.py changed: `python -m evals.parse_audit --fail-on-new` (full corpus) and
  rebuild the sample snapshot (`python -m evals.build_corpus_sample --snapshot`) when its output changes.
- README states plainly what is real vs synthetic (entitlements are synthetic; fixtures abridged).
- Never report draft golden items as results.
