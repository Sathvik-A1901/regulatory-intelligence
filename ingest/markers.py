"""CFR paragraph-marker hierarchy.

Federal regulations number paragraphs in a fixed six-level scheme:

    (a)  lowercase letter
    (1)  arabic numeral
    (i)  lowercase roman
    (A)  uppercase letter
    (1)  italic arabic
    (i)  italic roman

The hard part is that some tokens are ambiguous: '(i)' is both the ninth letter and
the first roman numeral, '(v)' and '(x)' likewise. A fixed-size splitter never sees
this; a citation-producing parser has to resolve it from what came before.
"""

from __future__ import annotations

import re

ITALIC = "†"  # sentinel the XML layer inserts for italic markers: (<I>1</I>) -> (†1)

ROMAN = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
    "xi": 11, "xii": 12, "xiii": 13, "xiv": 14, "xv": 15, "xvi": 16, "xvii": 17, "xviii": 18,
    "xix": 19, "xx": 20, "xxi": 21, "xxii": 22, "xxiii": 23, "xxiv": 24, "xxv": 25,
}

LOWER, DIGIT, ROMAN_L, UPPER, IT_DIGIT, IT_ROMAN = 1, 2, 3, 4, 5, 6


def _letter_index(tok: str) -> int | None:
    """a=1 .. z=26, aa=27 .. zz=52 (the CFR doubles letters past z)."""
    if re.fullmatch(r"[a-z]", tok):
        return ord(tok) - 96
    if re.fullmatch(r"([a-z])\1", tok):
        return 26 + ord(tok[0]) - 96
    return None


def _upper_index(tok: str) -> int | None:
    if re.fullmatch(r"[A-Z]", tok):
        return ord(tok) - 64
    if re.fullmatch(r"([A-Z])\1", tok):
        return 26 + ord(tok[0]) - 64
    return None


def ordinal(level: int, tok: str) -> int | None:
    if level == LOWER:
        return _letter_index(tok)
    if level in (DIGIT, IT_DIGIT):
        return int(tok) if tok.isdigit() else None
    if level in (ROMAN_L, IT_ROMAN):
        return ROMAN.get(tok)
    if level == UPPER:
        return _upper_index(tok)
    return None


def candidate_levels(tok: str, italic: bool) -> list[int]:
    if italic:
        if tok.isdigit():
            return [IT_DIGIT]
        if tok in ROMAN:
            return [IT_ROMAN]
        # Only numerals have italic levels. An italicized letter ('(<I>a</I>) Introduction',
        # live Appendix J headings) is typesetting, not a level: read it as plain.
    out = []
    if _letter_index(tok) is not None:
        out.append(LOWER)
    if tok.isdigit():
        out.append(DIGIT)
    if tok in ROMAN:
        out.append(ROMAN_L)
    if _upper_index(tok) is not None:
        out.append(UPPER)
    return out


class MarkerStack:
    """Tracks the current position in the hierarchy and resolves each new marker."""

    def __init__(self) -> None:
        self.stack: list[tuple[int, str]] = []  # (level, token), outermost first

    def path(self) -> list[str]:
        return [tok for _, tok in self.stack]

    def _continues(self, lvl: int, tok: str) -> bool:
        for level, prev in self.stack:
            if level == lvl:
                po, to = ordinal(lvl, prev), ordinal(lvl, tok)
                return po is not None and to == po + 1
        return False

    def _resolve_letter_or_roman(self, tok: str, next_tok: str | None, prev_text: str) -> int | None:
        """'(i)', '(v)', '(x)' that could both continue a letter sequence and be a roman numeral.

        Live 1026.3(h)(2) reads 'The transaction is for the purpose of:' then '(i) Downpayment
        ...', '(ii) Property rehabilitation ...'. Continuing (h) -> (i) by default filed the rest
        of paragraph (h) under a bogus '1026.3(ii)'. The next marker settles it: '(ii)' or an
        uppercase child means roman, '(j)' or an arabic child means letter. Without a decisive
        next marker, a list-introducing colon means a roman list is opening.
        """
        letter = self._continues(LOWER, tok)
        cur = self.stack[-1][0] if self.stack else 0
        roman = self._continues(ROMAN_L, tok) or (tok == "i" and LOWER < cur < ROMAN_L)
        if not (letter and roman):
            return None
        roman_next = {v: k for k, v in ROMAN.items()}.get(ROMAN[tok] + 1)
        letter_next = chr(ord(tok) + 1)
        if next_tok == roman_next or (next_tok and next_tok[0].isupper()):
            return ROMAN_L
        if next_tok == letter_next or (next_tok and next_tok.isdigit()):
            return LOWER
        return ROMAN_L if prev_text.rstrip().endswith((":", "—")) else LOWER

    def push(self, tok: str, italic: bool = False, next_tok: str | None = None, prev_text: str = "") -> bool:
        """Place a marker. Returns False if it fits nowhere (caller treats it as text).

        `next_tok` (the following marker) and `prev_text` (the text just before) only matter
        for the ambiguous letter/roman tokens; see `_resolve_letter_or_roman`.
        """
        cands = candidate_levels(tok, italic)
        if not cands:
            return False
        depth_levels = [lvl for lvl, _ in self.stack]

        chosen: int | None = None
        if not italic and tok in ("i", "v", "x"):
            chosen = self._resolve_letter_or_roman(tok, next_tok, prev_text)
        # 1. The token continues a sequence already open in the stack.
        for lvl in cands if chosen is None else []:
            if lvl in depth_levels:
                prev = self.stack[depth_levels.index(lvl)][1]
                po, to = ordinal(lvl, prev), ordinal(lvl, tok)
                if po is not None and to == po + 1:
                    chosen = lvl
                    break
        # 2. The token opens the next level down.
        if chosen is None:
            next_level = (self.stack[-1][0] + 1) if self.stack else LOWER
            for lvl in cands:
                if lvl == next_level and ordinal(lvl, tok) == 1:
                    chosen = lvl
                    break
        # 3. A first-of-sequence token at any deeper level (skipped levels happen).
        if chosen is None:
            cur = self.stack[-1][0] if self.stack else 0
            for lvl in cands:
                if lvl > cur and ordinal(lvl, tok) == 1:
                    chosen = lvl
                    break
        # 4. Fall back to the shallowest candidate that is not deeper than one past current.
        if chosen is None:
            cur = self.stack[-1][0] if self.stack else 0
            fits = [lvl for lvl in cands if lvl <= cur + 1]
            # A doubled letter ('ii' = the 35th letter) only ever continues 'hh', which rule 1
            # already handles; in the fallback it is always wrong. Read the token as roman.
            if len(tok) == 2 and tok[0] == tok[1] and tok.islower():
                fits = [lvl for lvl in fits if lvl != LOWER] or ([ROMAN_L] if ROMAN_L in cands else [])
            if not fits:
                return False
            chosen = fits[0]

        while self.stack and self.stack[-1][0] >= chosen:
            self.stack.pop()
        self.stack.append((chosen, tok))
        return True


EMPH = "‡"  # sentinel the XML layer wraps around italic runs: <I>Timing.</I> -> ‡Timing.‡

MARKER_RE = re.compile(r"\s*\((" + ITALIC + r"?)([a-zA-Z]{1,5}|\d{1,3})\)")
# The dash after a heading is an em dash in current eCFR XML but a spaced ASCII
# hyphen (' - ') or double hyphen in older point-in-time versions.
DASH = r"(?:[—–]|-{1,2}(?=\s|\())"
HEADING_RE = re.compile(r"\s*" + EMPH + r"([^" + EMPH + r"]{1,200})" + EMPH + r"(\s*" + DASH + r")?")


def clean_heading(h: str) -> str:
    return h.strip().strip("—.:- ").strip()


def strip_sentinels(text: str) -> str:
    return text.replace(ITALIC, "").replace(EMPH, "")


def split_leading_markers(text: str) -> list[tuple[str, bool, str | None, int, int]]:
    """Find the run of paragraph markers that opens a paragraph.

    Handles the eCFR habit of packing several levels into one paragraph:
    '(e) ‡Mortgage loans‡—(1) ‡Provision of disclosures‡—(i) ‡Creditor.‡ body'.

    Returns [(token, italic, heading_or_None, start, end), ...] where start/end are
    offsets in `text`, so a caller that rejects a marker can recover the text.
    """
    found: list[tuple[str, bool, str | None, int, int]] = []
    pos = 0
    while True:
        m = MARKER_RE.match(text, pos)
        if not m:
            break
        italic, tok = bool(m.group(1)), m.group(2)
        start, pos = m.start(), m.end()
        heading = None
        h = HEADING_RE.match(text, pos)
        defined_term = False
        if h:
            heading = clean_heading(h.group(1))
            # '(4) ‡Higher-priced covered transaction‡ means ...' is a definition, not a
            # heading: no closing period or dash, and the sentence runs on in lowercase.
            # The term stays in the body text so the chunk still says what it defines.
            defined_term = (h.group(2) is None and not h.group(1).rstrip().endswith((".", ":", "?"))
                            and re.match(r"\s*[a-z]", text[h.end():]) is not None)
            if not defined_term:
                pos = h.end()
        found.append((tok, italic, heading or None, start, pos))
        if defined_term:
            break
    return found
