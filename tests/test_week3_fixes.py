"""The week-3 fixes for the three questions every variant missed, on corpus-shaped chunks.

  1. Wording gap (regz-cd-timing): 1026.19(f) never says "Closing Disclosure"; only the heading
     of 1026.38 does. Section-name aliases carry the name into the subtree that cites it.
  2. Near miss (regz-rescission-period): (a)(1) outranks its sibling (a)(3)(i) that holds the answer.
     Expansion adds siblings of top hits for the reranker to judge.
  3. Definition (regb-1071-after): chunks that use "covered financial institution" cite
     § 1002.105(b) without being it. Expansion follows the reference.
Each fix must stay inside the RetrievalFilter: no added chunk may be restricted or out of date.
"""

from datetime import date

from ingest.metadata import AccessClass, Chunk, DocKind
from retrieval.bm25 import BM25Retriever, Hit
from retrieval.entitlements import ablation_filter_ignoring_dates, build_filter
from retrieval.expand import CandidateExpander, parent_citation
from retrieval.indexing import alias_map, index_text, references, section_names
from retrieval.rerank import RerankRetriever

D0, D1 = date(2017, 1, 3), date(2021, 3, 1)


def _c(cite, text, section=None, heading=None, kind=DocKind.REGULATION, part="1026",
       cls=AccessClass.PUBLIC, start=D0, end=None):
    section = section or cite.split("(")[0]
    return Chunk(chunk_id=f"{cite}|{start}", title=12, part=part, section=section,
                 section_heading=heading or f"§ {section} Heading.", citation=cite, kind=kind, text=text,
                 access_class=cls, valid_from=start, valid_to=end, document_version="v", parent_id="p")


CD_HEAD = "§ 1026.38 Content of disclosures for certain mortgage transactions (Closing Disclosure)."
LE_HEAD = "§ 1026.37 Content of disclosures for certain mortgage transactions (Loan Estimate)."
CORPUS = [
    _c("1026.38(a)", "General information.", heading=CD_HEAD),
    _c("1026.38(i)", "Calculating cash to close, compared with the amounts disclosed under § 1026.37.",
       heading=CD_HEAD),
    _c("1026.37(a)", "General information.", heading=LE_HEAD),
    _c("1026.19(f)(1)(i)", "the creditor shall provide the consumer with the disclosures required under § 1026.38"),
    _c("1026.19(f)(1)(ii)(A)", "the creditor shall ensure that the consumer receives the disclosures required "
                               "under paragraph (f)(1)(i) of this section no later than three business days "
                               "before consummation."),
    _c("1026.19(e)(1)(i)", "the creditor shall provide good faith estimates of the disclosures in § 1026.37."),
    _c("1026.23(a)(1)", "In a credit transaction in which a security interest is retained in a consumer's "
                        "principal dwelling, each consumer shall have the right to rescind."),
    _c("1026.23(a)(2)", "To exercise the right to rescind, the consumer shall notify the creditor."),
    _c("1026.23(a)(3)(i)", "The consumer may exercise the right until midnight of the third business day."),
    _c("Comment 23(a)(3)-1", "Rescission period. The period begins upon the latest event.",
       section="Supplement I to Part 1026", kind=DocKind.INTERPRETATION),
    _c("1002.105(b)", "Covered financial institution means a financial institution that originated at least "
                      "100 covered credit transactions.", part="1002"),
    _c("1002.107(a)", "A covered financial institution, as defined in § 1002.105(b), shall compile and maintain "
                      "data regarding covered applications from small businesses.", part="1002"),
    # Must never be reached by expansion for a public asker, or on a date it was not in force:
    _c("1002.105(b)(9)", "Internal threshold memo.", part="1002", cls=AccessClass.RESTRICTED),
    _c("1026.23(a)(3)(ii)", "Old wording replaced in 2021.", start=D0, end=D1),
]
BY = {c.citation: c for c in CORPUS}


# ---------------------------------------------------------------- 1. name aliases

def test_section_names_come_from_parenthetical_headings_only():
    assert section_names(CORPUS) == {"1026.38": "Closing Disclosure", "1026.37": "Loan Estimate"}


def test_alias_reaches_the_whole_subtree_that_cites_the_named_section():
    aliases = alias_map(CORPUS)
    # (f)(1)(ii)(A) cites only "(f)(1)(i) of this section"; its sibling (f)(1)(i) cites § 1026.38.
    assert aliases[BY["1026.19(f)(1)(ii)(A)"].chunk_id] == ["Closing Disclosure"]
    assert aliases[BY["1026.19(e)(1)(i)"].chunk_id] == ["Loan Estimate"]  # a different subtree, its own name
    assert BY["1026.23(a)(1)"].chunk_id not in aliases  # unrelated sections get nothing
    assert BY["1026.38(a)"].chunk_id not in aliases  # a section does not alias itself
    assert BY["1026.38(i)"].chunk_id not in aliases  # a named section citing another name keeps its own


def test_alias_is_in_the_index_text_but_not_in_the_stored_chunk():
    aliases = alias_map(CORPUS)
    c = BY["1026.19(f)(1)(ii)(A)"]
    assert "Also called: Closing Disclosure." in index_text(c, aliases)
    assert "Closing Disclosure" not in c.text
    assert index_text(c) == f"{c.context}\n{c.citation} {c.text}"  # without aliases: unchanged


def test_bm25_finds_the_cd_timing_rule_by_the_form_name_only_with_aliases():
    flt = build_filter("public", date(2024, 6, 1))
    q = "When must the consumer receive the Closing Disclosure"
    plain = BM25Retriever(CORPUS).search(q, flt, k=3)
    fixed = BM25Retriever(CORPUS, alias_map(CORPUS)).search(q, flt, k=3)
    target = BY["1026.19(f)(1)(ii)(A)"].chunk_id
    assert target in {h.chunk.chunk_id for h in fixed}
    rank = lambda hits: next((i for i, h in enumerate(hits) if h.chunk.chunk_id == target), 99)  # noqa: E731
    assert rank(fixed) < rank(plain)


# ---------------------------------------------------------------- 2 and 3. expansion

def test_references_parse_section_paragraph_and_comment_citations():
    assert references(BY["1002.107(a)"]) == ["1002.105(b)"]
    assert references(BY["1026.19(f)(1)(ii)(A)"]) == ["1026.19(f)(1)(i)"]
    assert references(BY["Comment 23(a)(3)-1"]) == ["1026.23(a)(3)"]


def test_parent_citation():
    assert parent_citation("1026.23(a)(3)(i)") == "1026.23(a)(3)"
    assert parent_citation("1026.23(a)") is None
    assert parent_citation("1026.23(a)(1) [part 2]") == "1026.23(a)"


def _ids(hits):
    return {h.chunk.citation for h in hits}


def test_expansion_follows_a_definition_reference():
    flt = build_filter("public", date(2024, 6, 1))
    added = CandidateExpander(CORPUS).expand([Hit(BY["1002.107(a)"], 1.0)], flt)
    assert "1002.105(b)" in _ids(added)


def test_expansion_maps_a_comment_to_the_clause_it_interprets():
    flt = build_filter("public", date(2024, 6, 1))
    added = CandidateExpander(CORPUS).expand([Hit(BY["Comment 23(a)(3)-1"], 1.0)], flt)
    assert "1026.23(a)(3)(i)" in _ids(added)


def test_expansion_adds_siblings_of_a_top_hit():
    flt = build_filter("public", date(2024, 6, 1))
    added = CandidateExpander(CORPUS).expand([Hit(BY["1026.23(a)(1)"], 1.0)], flt)
    assert {"1026.23(a)(2)", "1026.23(a)(3)(i)"} <= _ids(added)


def test_expansion_never_reaches_restricted_or_out_of_date_chunks():
    exp = CandidateExpander(CORPUS)
    seeds = [Hit(BY["1002.107(a)"], 1.0), Hit(BY["1026.23(a)(1)"], 1.0)]
    added = exp.expand(seeds, build_filter("public", date(2024, 6, 1)))
    assert "1002.105(b)(9)" not in _ids(added)  # restricted
    assert "1026.23(a)(3)(ii)" not in _ids(added)  # ended 2021-03-01
    assert "1026.23(a)(3)(ii)" in _ids(exp.expand(seeds, build_filter("public", date(2019, 6, 1))))
    assert "1002.105(b)(9)" in _ids(exp.expand(seeds, build_filter("supervisor", date(2024, 6, 1))))
    # Date ablation drops only the date rule; entitlements still hold.
    assert "1002.105(b)(9)" not in _ids(exp.expand(seeds, ablation_filter_ignoring_dates("public")))
    assert exp.expand(seeds, build_filter("intern", date(2024, 6, 1))) == []  # unknown role: nothing


def test_expansion_is_capped():
    exp = CandidateExpander(CORPUS, max_added=1)
    added = exp.expand([Hit(BY["1002.107(a)"], 1.0), Hit(BY["1026.23(a)(1)"], 1.0)],
                       build_filter("public", date(2024, 6, 1)))
    assert len(added) == 1


class _KeywordEncoder:
    """Scores a passage by whether it contains the answer phrase, like a cross-encoder would."""

    name = "test/keyword"

    def __init__(self, phrase):
        self.phrase = phrase

    def score(self, query, passages):
        return [1.0 if self.phrase in p else 0.0 for p in passages]


class _OnlyHit:
    name = "only"

    def __init__(self, chunk):
        self.chunk = chunk

    def search(self, query, flt, k=10):
        return [Hit(self.chunk, 1.0)] if flt.admits(self.chunk) else []


def test_rerank_with_expansion_surfaces_the_definition_the_first_stage_missed():
    flt = build_filter("public", date(2024, 6, 1))
    base = _OnlyHit(BY["1002.107(a)"])
    plain = RerankRetriever(base, _KeywordEncoder("originated at least 100"))
    fixed = RerankRetriever(base, _KeywordEncoder("originated at least 100"), expander=CandidateExpander(CORPUS))
    assert "1002.105(b)" not in _ids(plain.search("which institutions", flt))
    assert fixed.search("which institutions", flt, k=1)[0].chunk.citation == "1002.105(b)"
    assert fixed.name == "only+expand+rerank[keyword]"
