"""Question + date -> retrieval (entitlements and as-of enforced) -> draft -> checked, cited answer.

The answer rests only on text in force on the as-of date ([S#] passages, from build_filter). To explain
what changed, the service also looks up the earlier versions of the passages it retrieved ([P#], through
history_filter: entitlements still apply, the date does not) and the date each in-force passage changed
after the as-of date, if it did. The writer is not trusted with citations: every [S#] / [P#] it cites must
be one it was sent, inline markers that point nowhere are removed, and an answer left with no valid [S#]
citation becomes an abstention.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date

from answer.explain import Explainer, Summary
from answer.llm import Answerer, Draft, SourceText, WriterUnavailable, split_grouped
from answer.scope import other_laws, rests_on_sample_text, sample_wording
from answer.verify import Verification, Verifier, apply_verdicts, items_for
from evals.check_golden import ecfr_url
from ingest.freshness import notice_for
from retrieval.bm25 import Hit
from retrieval.entitlements import build_filter, history_filter
from retrieval.expand import parent_citation
from retrieval.indexing import alias_map, index_text, references

CORPUS_START = date(2017, 1, 3)
CITATION = re.compile(r"^10(26|02|05)\.\d+(\([0-9a-zA-Z]+\))*$")  # a CFR citation the writer asked to look up
RULES_ADDED = 2  # regulation paragraphs added when commentary crowds the rule out (0 turns it off)
RULES_POOL = 10  # rule paragraphs scored to choose them: 10 kept every gain of 40 (38/43 vs 37/43), 17 fewer passes
HISTORY_FOR = 4  # earlier versions are looked up for the top N in-force passages
VERSIONS_BACK = 2  # at most this many earlier versions per passage


CFR_PARTS = {"1026", "1002", "1005"}


def _order(citation: str) -> tuple:
    """Sort key for sibling citations by their last paragraph marker: (1) < (2) < (10); (i) < (ii); (A) < (B)."""
    m = re.search(r"\(([0-9a-zA-Z]+)\)$", citation)
    tok = m.group(1) if m else citation
    roman = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
    if tok.isdigit():
        return (0, int(tok))
    if tok in roman:
        return (1, roman[tok])
    return (2, tok)


def source_url(citation: str, part: str, on: date) -> str:
    """Point-in-time eCFR link for a cited chunk (regulation text, Supplement I, or an appendix).

    Internal documents have no public page: empty string.
    """
    if part not in CFR_PARTS:
        return ""
    base = citation.split(" [part")[0]
    if base.startswith("Appendix "):
        unit = base.split(",")[0]  # 'Appendix H to Part 1026'
        return (f"https://www.ecfr.gov/on/{on.isoformat()}/title-12/part-{part}/"
                f"appendix-{urllib.parse.quote(unit)}")
    return ecfr_url(base, on, part)


@dataclass
class Citation:
    id: str
    citation: str
    part: str
    heading: str
    valid_from: str
    valid_to: str | None
    url: str
    text: str
    access_class: str = "public"


@dataclass
class Version:
    citation: str  # usually the timeline's own citation; the parent's when the text was renumbered
    valid_from: str
    valid_to: str | None
    url: str
    text: str
    source_id: str = ""  # the P# id, when this version was offered to the writer


@dataclass
class Timeline:
    """One cited provision: the version in force on the as-of date, what came before, what came after."""

    citation: str
    part: str
    in_effect_since: str
    in_effect_until: str | None  # set when the text changed (or was removed) after the as-of date
    # True only when no earlier version exists under this citation or the one it was split out of: the corpus
    # shows no predecessor. It does not prove the rule is new (text can move between paragraphs).
    new_provision: bool
    renumbered_from: str | None = None  # the parent citation whose text this one continues, if any
    earlier: list[Version] = field(default_factory=list)  # most recent first
    later: list[Version] = field(default_factory=list)  # versions after the as-of date, oldest first


@dataclass
class Answer:
    question: str
    as_of: str
    role: str
    mode: str
    abstained: bool
    answer: str
    abstain_reason: str = ""
    citations: list[Citation] = field(default_factory=list)
    previously: str = ""
    previous_citations: list[Citation] = field(default_factory=list)
    timeline: list[Timeline] = field(default_factory=list)
    summary: Summary | None = None  # plain-language explanation of the checked answer
    access: dict = field(default_factory=dict)  # the access decision this answer was retrieved under
    sources_considered: int = 0
    dropped_citations: list[str] = field(default_factory=list)  # ids the writer cited but was not given
    model: str = ""
    notice: str = ""  # set when Claude was unavailable and the no-LLM fallback answered instead
    corrective: dict = field(default_factory=dict)  # second retrieval pass: lookups, passages added, answered
    verification: dict = field(default_factory=dict)  # sentence-level grounding check (answer.verify)
    latency_ms: float = 0.0
    timings: dict = field(default_factory=dict)  # ms per stage: retrieval, history, writer, corrective, check, summary

    def to_dict(self) -> dict:
        return asdict(self)


class AnswerService:
    def __init__(self, retriever, answerer: Answerer, k: int = 8, policy=None, chunks=None,
                 explainer: Explainer | None = None, fallback_answerer: Answerer | None = None,
                 fallback_explainer: Explainer | None = None, verifier: Verifier | None = None, freshness=None):
        self.retriever = retriever
        # Callable -> ingest.freshness.Freshness | None: how current the corpus is. An answer for a date on or after
        # a version the corpus lacks (in a regulation it draws on) says so in `notice`.
        self.freshness = freshness
        self.answerer = answerer
        self.explainer = explainer
        # Used when the primary (Claude) raises WriterUnavailable, so a demo never fails on a billing or network
        # problem. The answer says so in `notice` and reports the mode that actually answered.
        self.fallback_answerer = fallback_answerer
        self.fallback_explainer = fallback_explainer
        self.verifier = verifier  # checks each sentence against the passages it cites
        self.k = k
        self.policy = policy
        self.versions: dict[tuple[str, str, str], list] = defaultdict(list)  # (part, section, citation)
        corpus = list(chunks if chunks is not None else getattr(retriever, "chunks", []))
        for c in corpus:
            self.versions[(c.part, c.section, c.citation)].append(c)
        # Forms a paragraph's subtree refers to, named in the sections it cites ('Closing Disclosure' for 1026.19(f)):
        # the rule says "the disclosures required under paragraph (f)(1)(i)", so the writer and checker need the name.
        self.aliases = alias_map(corpus)
        for vs in self.versions.values():
            vs.sort(key=lambda c: c.valid_from)

    def source(self, sid: str, c, score: float = 0.0, **kw) -> SourceText:
        """A numbered passage from a chunk, with its heading path and any names its paragraph takes."""
        kw.setdefault("heading", c.section_heading or c.context)
        return SourceText(id=sid, citation=c.citation, part=c.part, valid_from=c.valid_from, valid_to=c.valid_to,
                          text=c.text, score=score, access_class=c.access_class.value, context=c.context,
                          aliases=self.aliases.get(c.chunk_id, []), sample=sample_wording(c.text),
                          other_law=other_laws(c.text), **kw)

    def sources(self, question: str, as_of: date, role: str) -> list[SourceText]:
        hits = self.retriever.search(question, build_filter(role, as_of, self.policy), k=self.k)
        return [self.source(f"S{i}", h.chunk, float(h.score)) for i, h in enumerate(hits, start=1)]

    def _versions(self, part: str, section: str, citation: str, hflt) -> list:
        return [c for c in self.versions.get((part, section, citation), []) if hflt.admits(c)]

    def _earlier(self, s: SourceText, section: str, hflt) -> tuple[list, str | None]:
        """Earlier versions (oldest first) and, when the text was renumbered, the citation they were under.

        Same citation first. If it has none, the parent citation's version that ended the day this one
        began: eCFR splits a paragraph into subparagraphs (1026.43(e)(5)(i)(B) -> (B)(1)-(3) on 2021-03-01).
        """
        same = [c for c in self._versions(s.part, section, s.citation, hflt) if c.valid_from < s.valid_from]
        if same:
            return same, None
        parent = parent_citation(s.citation)
        if parent:
            prior = [c for c in self._versions(s.part, section, parent, hflt) if c.valid_from < s.valid_from]
            if prior and prior[-1].valid_to == s.valid_from:
                return prior, parent
        return [], None

    def history(self, sources: list[SourceText], sections: dict[str, str], hflt) -> list[SourceText]:
        """Earlier versions of the top in-force passages, as P# sources (most recent first per passage)."""
        out: list[SourceText] = []
        for s in sources[:HISTORY_FOR]:
            earlier, _ = self._earlier(s, sections[s.id], hflt)
            for c in reversed(earlier[-VERSIONS_BACK:]):
                out.append(self.source(f"P{len(out) + 1}", c, heading=s.heading, of=s.id))
        return out

    def siblings(self, hits, flt, top: int = 8, cap: int = 4) -> list:
        """Sibling paragraphs (same parent citation) of the top hits that retrieval left out.

        A rule and its exceptions are usually siblings: 1026.19(f)(1)(ii)(A) is the general three-day rule and
        (ii)(B) the timeshare exception. Search often finds one and misses the other, so the writer would see
        the exception without the rule. Same filter as the query (date + role); at most `cap` added.
        """
        if not hasattr(self, "_children"):
            self._children: dict[tuple[str, str, str], list[str]] = defaultdict(list)
            for part, section, cite in self.versions:
                if (p := parent_citation(cite)) is not None:
                    self._children[(part, section, p)].append(cite)
        have = {(h.chunk.part, h.chunk.citation) for h in hits}
        added = []
        for h in hits[:top]:
            parent = parent_citation(h.chunk.citation)
            if parent is None:
                continue
            if len(added) >= cap:
                break
            # Only the first paragraph under the same parent: usually the general rule the others qualify.
            for cite in sorted(self._children.get((h.chunk.part, h.chunk.section, parent), []), key=_order):
                live = [c for c in self.versions[(h.chunk.part, h.chunk.section, cite)] if flt.admits(c)]
                if not live:
                    continue
                if (h.chunk.part, cite) not in have:
                    have.add((h.chunk.part, cite))
                    added.append(live[-1])
                break
        return added

    def rules(self, question: str, hits, flt, top_refs: int = 4, pool_cap: int | None = None) -> list:
        """Regulation paragraphs the retrieved commentary points at, when retrieval left them out.

        Commentary is far more numerous than rule text and often outranks it: for "how many transactions make a
        covered financial institution", seven Comment 114(b)-4 examples filled the passages while 1002.105(b),
        which five of them cite, came ninth. The paragraphs the top hits refer to most (and the comments'
        own rules), with everything under the same parent, are scored by the retriever's own cross-encoder;
        the best RULES_ADDED join the passages. Same filter as the query (date + role).
        """
        encoder = getattr(self.retriever, "encoder", None)
        if encoder is None or not RULES_ADDED:
            return []
        if not hasattr(self, "_rule_cites"):
            self._rule_cites: dict[str, list[tuple[str, str, str]]] = defaultdict(list)  # part -> rule keys
            for key in self.versions:
                if key[0] in CFR_PARTS and not key[2].startswith("Comment"):
                    self._rule_cites[key[0]].append(key)
        have = {(h.chunk.part, h.chunk.citation) for h in hits}
        counts: dict[tuple[str, str], int] = defaultdict(int)
        for h in hits:
            for ref in references(h.chunk):
                if CITATION.match(ref):
                    counts[(h.chunk.part, ref)] += 1
        pool, seen = [], set()
        for (part, ref), _ in sorted(counts.items(), key=lambda kv: -kv[1])[:top_refs]:
            # The paragraph's parent and everything under it: the rule, its exceptions, and the general rule a
            # cited exception qualifies. Prefix match, because heading-only levels like (f)(1)(ii) have no text.
            base = parent_citation(ref) or ref
            for key in self._rule_cites.get(part, []):
                cite = key[2]
                if (cite == base or cite.startswith(base + "(")) and (part, cite) not in have | seen:
                    live = [c for c in self.versions[key] if flt.admits(c)]
                    if live:
                        seen.add((part, cite))
                        pool.append(live[-1])
        pool = pool[:pool_cap or RULES_POOL]  # most-cited references first
        if not pool:
            return []
        scores = encoder.score(question, [index_text(c, self.aliases) for c in pool])
        best = sorted(range(len(pool)), key=lambda i: (-scores[i], i))[:RULES_ADDED]
        return [pool[i] for i in best]

    def passages(self, question: str, flt) -> list[Hit]:
        """What the writer is sent: the top k hits, the rules their commentary points at, and rule/exception
        siblings of both."""
        hits = self.retriever.search(question, flt, k=self.k)
        hits = hits + [Hit(c, 0.0) for c in self.rules(question, hits, flt)]
        return hits + [Hit(c, 0.0) for c in self.siblings(hits, flt, top=len(hits))]

    def lookup(self, lookups: list[str], flt, sources: list[SourceText], sections: dict[str, str],
               per_lookup: int = 3) -> list[SourceText]:
        """Passages for the writer's lookups: a citation is fetched directly (it and its subparagraphs), anything
        else is searched. Everything goes through `flt`, the request's own date + entitlement filter."""
        have = {(s.part, s.citation, s.valid_from) for s in sources}
        found = []
        for item in lookups[:3]:
            item = item.strip().removeprefix("12 CFR ").removeprefix("§").strip()
            if CITATION.match(item):
                cands = sorted((c for (part, _, cite), cs in self.versions.items()
                                if cite == item or cite.startswith(item + "(") for c in cs if flt.admits(c)),
                               key=lambda c: len(c.citation))
            else:
                cands = [h.chunk for h in self.retriever.search(item, flt, k=per_lookup)]
            for c in cands[:per_lookup]:
                if (c.part, c.citation, c.valid_from) not in have:
                    have.add((c.part, c.citation, c.valid_from))
                    found.append(c)
        out = []
        for c in found[:6]:
            sid = f"S{len(sources) + len(out) + 1}"
            sections[sid] = c.section
            out.append(self.source(sid, c))
        return out

    def ask(self, question: str, as_of: date, role: str = "public") -> Answer:
        t = time.perf_counter()
        timings, mark = {}, [t]

        def lap(stage: str) -> None:  # time since the previous lap, added to `stage`
            now = time.perf_counter()
            timings[stage] = round(timings.get(stage, 0.0) + 1000 * (now - mark[0]), 1)
            mark[0] = now
        if as_of < CORPUS_START:
            return Answer(question, as_of.isoformat(), role, self.answerer.mode, True, "",
                          f"The corpus starts on {CORPUS_START.isoformat()}; earlier versions are not available.",
                          latency_ms=round(1000 * (time.perf_counter() - t), 1))
        flt = build_filter(role, as_of, self.policy)
        hits = self.passages(question, flt)
        lap("retrieval")
        sources = [self.source(f"S{i}", h.chunk, float(h.score)) for i, h in enumerate(hits, start=1)]
        access = {"role": role, "may_read": sorted(flt.allowed_classes), "as_of": as_of.isoformat(),
                  "role_known": bool(flt.allowed_classes)}
        sections = {f"S{i}": h.chunk.section for i, h in enumerate(hits, start=1)}
        hflt = history_filter(role, self.policy)  # one access decision (and audit entry) per request
        history = self.history(sources, sections, hflt)
        lap("history")
        writer, notice = self.answerer, ""
        try:
            draft = writer.draft(question, as_of, sources, history)
        except WriterUnavailable as exc:
            if self.fallback_answerer is None:
                raise
            notice = f"{getattr(writer, 'provider', 'The LLM')} unavailable ({exc.reason}); answered without an LLM."
            writer = self.fallback_answerer
            draft = writer.draft(question, as_of, sources, history)
        lap("writer")
        corrective = {}
        # A lookup for another law ('12 CFR 701.21', 'FDIC insurance limit') can only find passages that mention it
        # in passing; the second pass then answered deposit insurance from a Reg E sample disclosure.
        lookups = [x for x in draft.lookups if not other_laws(x)]
        if draft.abstain and lookups and not draft.outside_scope:
            # Corrective pass: the writer said what was missing. Fetch it through the same filter (date + role),
            # add it as new S# passages, and ask once more. The answer must still cite what it was sent.
            added = self.lookup(lookups, flt, sources, sections)
            corrective = {"lookups": lookups, "added": [s.citation for s in added], "answered": False}
            if added:
                sources = sources + added
                history = self.history(sources, sections, hflt)
                try:
                    second = writer.draft(question, as_of, sources, history)
                except WriterUnavailable:
                    second = None
                if second is not None and not second.abstain:
                    draft, corrective["answered"] = second, True
            lap("corrective")
        out = check(question, as_of, role, writer.mode, draft, sources, history)
        by_id = {s.id: s for s in sources}
        if self.freshness is not None:
            stale = notice_for(self.freshness(), as_of, {s.part for s in sources})
            notice = f"{notice} {stale}".strip()
        out.notice = notice
        out.access = access
        out.corrective = corrective
        if not out.abstained:
            self._verify(out, question, writer, sources, history)
        lap("check")
        cited = [by_id[c.id] for c in out.citations]
        if (not out.abstained and cited and all(s.sample for s in cited)
                and rests_on_sample_text(out.answer, [s.text for s in cited])):
            # Every figure in the answer comes from quoted sample wording ("insured up to $250,000"): an example of
            # how a disclosure may be phrased, never the rule asked about.
            out.abstained, out.answer, out.citations, out.previously, out.previous_citations = True, "", [], "", []
            out.abstain_reason = ("The only support was sample disclosure wording in an example, which shows how a "
                                  "disclosure may be phrased, not a rule of Regulation Z, B or E.")
        if not out.abstained:
            cited = {c.id for c in out.citations}
            out.timeline = [self._timeline(s, sections[s.id], as_of, hflt, history) for s in sources if s.id in cited]
            if self.explainer is not None:  # runs on the checked answer only, never on raw drafts
                try:
                    out.summary = self.explainer.explain(out, as_of)
                except WriterUnavailable as exc:
                    if self.fallback_explainer is None:
                        raise
                    out.summary = self.fallback_explainer.explain(out, as_of)
                    who = getattr(self.explainer, "provider", "The LLM")
                    out.notice = out.notice or f"{who} unavailable ({exc.reason}); explanation without an LLM."
            lap("summary")
        out.timings = timings
        out.latency_ms = round(1000 * (time.perf_counter() - t), 1)
        return out

    def _verify(self, out: Answer, question: str, writer, sources: list[SourceText], history: list[SourceText]):
        """Keep only sentences their cited passages support (answer.verify). Updates `out` in place."""
        if self.verifier is None:
            return
        if writer.mode.startswith("extractive"):
            out.verification = Verification(mode="-", status="skipped",
                                            note="Extractive answers quote the passages verbatim.").to_dict()
            return
        passages = {s.id: {"id": s.id, "citation": s.citation, "text": s.text,
                           "internal": s.access_class != "public", "valid_from": s.valid_from.isoformat(),
                           "valid_to": s.valid_to.isoformat() if s.valid_to else None,
                           "context": s.context, "aliases": s.aliases, "sample": s.sample,
                           "other_law": s.other_law}
                    for s in [*sources, *history]}
        items = items_for(out.answer, out.previously, passages, [c.id for c in out.citations],
                          [c.id for c in out.previous_citations])
        try:
            raw = self.verifier.judge(question, items)
        except WriterUnavailable as exc:
            out.verification = Verification(mode=self.verifier.mode, status="unavailable",
                                             note=f"Not verified: {exc.reason}.").to_dict()
            return
        answer_text, previously, ver = apply_verdicts(items, raw, self.verifier.mode)
        out.verification = ver.to_dict()
        if ver.supported == ver.checked:
            return
        # Keep the citations of the sentences that passed (an unmarked sentence was checked against the
        # answer's own citation list, so its kept citations come from the verdict, not from inline markers).
        keep = {i for v in ver.verdicts if v.supported and v.part == "answer" for i in v.cited}
        pkeep = {i for v in ver.verdicts if v.supported and v.part == "previously" for i in v.cited}
        out.answer, out.citations = answer_text, [c for c in out.citations if c.id in keep]
        out.previously, out.previous_citations = previously, [c for c in out.previous_citations if c.id in pkeep]
        if not out.answer or not out.citations:
            out.abstained, out.answer, out.citations = True, "", []
            out.previously, out.previous_citations = "", []
            out.abstain_reason = ("The draft answer's statements were not supported by the passages they cited, "
                                  "so it was withheld.")

    def _timeline(self, s: SourceText, section: str, as_of: date, hflt, history: list[SourceText]) -> Timeline:
        offered = {(h.citation, h.valid_from): h.id for h in history if h.of == s.id}

        def ver(c) -> Version:
            return Version(citation=c.citation, valid_from=c.valid_from.isoformat(),
                           valid_to=c.valid_to.isoformat() if c.valid_to else None,
                           url=source_url(c.citation, c.part, c.valid_from), text=c.text,
                           source_id=offered.get((c.citation, c.valid_from), ""))

        earlier, renumbered_from = self._earlier(s, section, hflt)
        later = [ver(c) for c in self._versions(s.part, section, s.citation, hflt) if c.valid_from > as_of]
        return Timeline(citation=s.citation, part=s.part, in_effect_since=s.valid_from.isoformat(),
                        in_effect_until=s.valid_to.isoformat() if s.valid_to else None,
                        new_provision=not earlier and s.valid_from > CORPUS_START, renumbered_from=renumbered_from,
                        earlier=[ver(c) for c in reversed(earlier)], later=later)


def _cite(s: SourceText, on: date) -> Citation:
    return Citation(id=s.id, citation=s.citation, part=s.part, heading=s.heading,
                    valid_from=s.valid_from.isoformat(), valid_to=s.valid_to.isoformat() if s.valid_to else None,
                    url=source_url(s.citation, s.part, on), text=s.text, access_class=s.access_class)


def _clean(text: str, allowed: dict) -> str:
    """Remove inline [S#]/[P#] markers that point at nothing the writer was sent."""
    return re.sub(r"\s*\[([SP]\d+)\]", lambda m: m.group(0) if m.group(1) in allowed else "", text).strip()


def check(question: str, as_of: date, role: str, mode: str, draft: Draft, sources: list[SourceText],
          history: list[SourceText] | None = None) -> Answer:
    """Keep only citations to passages that were sent; an answer with no valid [S#] is an abstention.

    The in-effect answer may cite only [S#] (in force on the date); `previously` only [P#] (earlier versions).
    """
    by_id = {s.id: s for s in sources}
    prev_by_id = {h.id: h for h in (history or [])}
    draft.answer, draft.previously = split_grouped(draft.answer), split_grouped(draft.previously)
    cited = list(dict.fromkeys([*draft.citations, *re.findall(r"\[([SP]\d+)\]", draft.answer)]))
    pcited = list(dict.fromkeys([*draft.previous_citations, *re.findall(r"\[([SP]\d+)\]", draft.previously)]))
    valid = [c for c in cited if c in by_id]
    pvalid = [c for c in pcited if c in prev_by_id]
    dropped = [c for c in cited if c not in by_id] + [c for c in pcited if c not in prev_by_id]
    text = _clean(draft.answer, by_id)
    previously = _clean(draft.previously, prev_by_id) if pvalid else ""
    base = dict(question=question, as_of=as_of.isoformat(), role=role, mode=mode,
                sources_considered=len(sources), dropped_citations=list(dict.fromkeys(dropped)), model=draft.model)
    if draft.abstain:
        return Answer(**base, abstained=True, answer="", abstain_reason=draft.abstain_reason or "Not answerable.")
    if not valid or not text:
        return Answer(**base, abstained=True, answer="",
                      abstain_reason="The draft answer cited no retrieved passage, so it was withheld.")
    return Answer(**base, abstained=False, answer=text, citations=[_cite(by_id[c], as_of) for c in valid],
                  previously=previously,
                  previous_citations=[_cite(prev_by_id[c], prev_by_id[c].valid_from) for c in pvalid])
