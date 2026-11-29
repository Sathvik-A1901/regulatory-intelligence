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
- .github/workflows/evals.yml: ruff, pytest (65 tests), smoke eval gate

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
- Not in CI: the audit needs data/raw (gitignored). CI covers its checks via unit tests only.

## Next steps
1. Week 3: dense (pgvector) + BM25 (OpenSearch) hybrid with RRF, cross-encoder rerank,
   ablation table. Keep every retriever taking a RetrievalFilter.
2. Week 5: authored SOPs (internal/restricted classes) + ACL red-team suite, zero leaks.
3. Week 6: corrective loop, abstention, grounded answers (Anthropic), FastAPI + MCP server.
Known limit: BM25 IDF is computed over all chunks incl. restricted (term-rarity side channel).

## Conventions
- Python 3.12+, `pip install -e ".[dev]"`, set REGINTEL_CONTACT env var (User-Agent email).
- Before committing: `ruff check .`, `pytest -q`, `python -m evals.run_suite --smoke --min-recall 1.0`.
- README states plainly what is real vs synthetic (entitlements are synthetic; fixtures abridged).
- Never report draft golden items as results.
