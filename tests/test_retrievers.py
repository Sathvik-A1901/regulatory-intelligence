"""Dense, hybrid and rerank retrievers: same gate as BM25, and the fusion/rerank logic itself.

Uses a deterministic bag-of-words embedder and a word-overlap cross-encoder, so CI needs
no model download. Real-model quality is measured by `python -m evals.run_suite --ablation`.
"""

import hashlib
from datetime import date

import numpy as np
import pytest

from ingest.metadata import AccessClass, Chunk, DocKind
from retrieval.bm25 import BM25Retriever, Hit, tokenize
from retrieval.dense import DenseRetriever
from retrieval.entitlements import ablation_filter_ignoring_dates, build_filter
from retrieval.expand import CandidateExpander
from retrieval.hybrid import HybridRetriever, rrf
from retrieval.indexing import alias_map
from retrieval.rerank import RerankRetriever

DIM = 256


class HashEmbedder:
    name = "test/hash-bow"

    def __init__(self):
        self.doc_calls = 0

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(DIM, np.float32)
        for t in tokenize(text):
            v[int(hashlib.md5(t.encode()).hexdigest(), 16) % DIM] += 1.0
        return v

    def embed_documents(self, texts):
        self.doc_calls += 1
        return np.stack([self._vec(t) for t in texts])

    def embed_query(self, text):
        return self._vec(text)


class OverlapEncoder:
    name = "test/overlap"

    def score(self, query, passages):
        q = set(tokenize(query))
        return [float(len(q & set(tokenize(p)))) for p in passages]


def _chunk(cid, text, cls=AccessClass.PUBLIC, start=date(2017, 1, 3), end=None):
    return Chunk(chunk_id=cid, title=12, part="1026", section="1026.99", section_heading="§ 1026.99 Test",
                 citation=f"1026.99({cid})", kind=DocKind.REGULATION, text=text, access_class=cls,
                 valid_from=start, valid_to=end, document_version="v", parent_id="p")


CORPUS = [
    _chunk("a", "escalation procedure for overdraft complaints"),
    _chunk("b", "escalation procedure for overdraft complaints internal", AccessClass.INTERNAL),
    _chunk("c", "escalation procedure for overdraft complaints restricted", AccessClass.RESTRICTED),
    _chunk("d", "debt to income ratio may not exceed 43 percent", end=date(2021, 3, 1)),
    _chunk("e", "annual percentage rate may not exceed the average prime offer rate", start=date(2021, 3, 1)),
]


def _all():
    dense = DenseRetriever(CORPUS, HashEmbedder())
    bm25 = BM25Retriever(CORPUS)
    hybrid = HybridRetriever([bm25, dense], depth=10)
    return {
        "dense": dense,
        "hybrid": hybrid,
        "bm25+rerank": RerankRetriever(bm25, OverlapEncoder(), depth=10),
        "hybrid+rerank": RerankRetriever(hybrid, OverlapEncoder(), depth=10),
        "hybrid+expand+rerank": RerankRetriever(hybrid, OverlapEncoder(), depth=10,
                                                expander=CandidateExpander(CORPUS), aliases=alias_map(CORPUS)),
    }


RETRIEVERS = _all()


@pytest.mark.parametrize("name", RETRIEVERS)
def test_rejects_anything_but_a_filter(name):
    with pytest.raises(TypeError):
        RETRIEVERS[name].search("overdraft", date.today())


@pytest.mark.parametrize("name", RETRIEVERS)
def test_public_role_never_sees_internal_or_restricted(name):
    hits = RETRIEVERS[name].search("restricted internal escalation", build_filter("public", date.today()), k=10)
    assert hits and {h.chunk.access_class for h in hits} == {AccessClass.PUBLIC}


@pytest.mark.parametrize("name", RETRIEVERS)
def test_unknown_role_gets_nothing(name):
    assert RETRIEVERS[name].search("overdraft", build_filter("intern", date.today()), k=10) == []


@pytest.mark.parametrize("name", RETRIEVERS)
def test_as_of_filter_excludes_text_not_in_force(name):
    hits = RETRIEVERS[name].search("debt to income ratio 43 percent", build_filter("public", date(2024, 6, 1)), k=10)
    assert "d" not in {h.chunk.chunk_id for h in hits}
    old = RETRIEVERS[name].search("debt to income ratio 43 percent", build_filter("public", date(2019, 6, 1)), k=1)
    assert old[0].chunk.chunk_id == "d"


@pytest.mark.parametrize("name", RETRIEVERS)
def test_date_ablation_still_enforces_entitlements(name):
    hits = RETRIEVERS[name].search("restricted", ablation_filter_ignoring_dates("analyst"), k=10)
    assert AccessClass.RESTRICTED not in {h.chunk.access_class for h in hits}


def test_dense_ranks_by_cosine_and_caches_embeddings(tmp_path):
    emb = HashEmbedder()
    r = DenseRetriever(CORPUS, emb, cache_dir=tmp_path)
    top = r.search("average prime offer rate", build_filter("public", date(2024, 6, 1)), k=1)
    assert top[0].chunk.chunk_id == "e" and 0 < top[0].score <= 1.0 + 1e-6
    again = HashEmbedder()
    r2 = DenseRetriever(CORPUS, again, cache_dir=tmp_path)
    assert again.doc_calls == 0 and r2.embedded_now == 0  # same model + same texts: served from the cache
    np.testing.assert_allclose(r2.matrix, r.matrix)
    changed = [*CORPUS[:-1], _chunk("e", "annual percentage rate, amended wording", start=date(2021, 3, 1))]
    r3 = DenseRetriever(changed, again, cache_dir=tmp_path)
    assert r3.embedded_now == 1  # only the changed text is embedded; the rest comes from the cache
    np.testing.assert_allclose(r3.matrix[:-1], r.matrix[:-1])
    assert not np.allclose(r3.matrix[-1], r.matrix[-1])  # never a stale row for changed text


def _h(cid):
    return Hit(_chunk(cid, "x"), 0.0)


def test_rrf_rewards_agreement_and_is_deterministic():
    a = [_h("x"), _h("y"), _h("z")]
    b = [_h("y"), _h("w")]
    fused = rrf([a, b], k_rrf=60)
    assert [h.chunk.chunk_id for h in fused] == ["y", "x", "w", "z"]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    # A tie (same ranks in mirrored lists) is broken by chunk_id, not by input order.
    assert [h.chunk.chunk_id for h in rrf([[_h("q")], [_h("p")]])] == ["p", "q"]


class _RogueBase:
    """A first stage that ignores the filter. The reranker must not pass its leak through."""

    name = "rogue"

    def search(self, query, flt, k=10):
        return [Hit(c, 0.0) for c in CORPUS]


def test_reranker_drops_inadmissible_candidates_from_a_faulty_first_stage():
    r = RerankRetriever(_RogueBase(), OverlapEncoder(), depth=10)
    hits = r.search("restricted internal escalation", build_filter("public", date(2024, 6, 1)), k=10)
    assert {h.chunk.chunk_id for h in hits} == {"a", "e"}  # public and in force on the date


def test_reranker_reorders_by_cross_encoder_score():
    base = BM25Retriever(CORPUS)
    r = RerankRetriever(base, OverlapEncoder(), depth=10)
    hits = r.search("average prime offer rate exceed", build_filter("public", date(2024, 6, 1)), k=2)
    assert hits[0].chunk.chunk_id == "e"
    assert hits[0].score >= hits[1].score
