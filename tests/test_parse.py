from pathlib import Path

from ingest.markers import MarkerStack
from ingest.metadata import DocKind
from ingest.parse import parse_unit

FIX = Path(__file__).parent / "fixtures"


def _blocks(name, ident, kind="section"):
    return parse_unit((FIX / name).read_text(encoding="utf-8"), ident, kind)


def test_marker_stack_resolves_i_as_letter_after_h():
    s = MarkerStack()
    for tok in ["a", "b", "c", "d", "e", "f", "g", "h", "i"]:
        s.push(tok)
    assert s.path() == ["i"]


def test_marker_stack_resolves_i_as_roman_under_digit():
    s = MarkerStack()
    for tok in ["e", "1", "i"]:
        s.push(tok)
    assert s.path() == ["e", "1", "i"]


def test_marker_stack_v_after_iv_is_roman():
    s = MarkerStack()
    for tok in ["a", "1", "i", "ii", "iii", "iv", "v"]:
        s.push(tok)
    assert s.path() == ["a", "1", "v"]


def test_marker_stack_pops_back_up():
    s = MarkerStack()
    for tok in ["e", "1", "iii", "A", "B", "2"]:
        s.push(tok)
    assert s.path() == ["e", "2"]


def test_section_citations_and_headings():
    heading, kind, blocks = _blocks("section_1026_19.xml", "1026.19")
    assert kind is DocKind.REGULATION
    assert heading.startswith("§ 1026.19")
    cites = [b.citation for b in blocks]
    assert "1026.19(e)(1)(iii)" in cites
    assert "1026.19(f)(1)(ii)" in cites
    assert "1026.19(e)(1)(iii)(B)(1)" in cites  # italic numerals are level five
    timing = next(b for b in blocks if b.citation == "1026.19(e)(1)(iii)")
    assert timing.heading == "Timing"
    assert timing.text.startswith("Except as provided")


def test_ninth_letter_is_not_roman():
    _, _, blocks = _blocks("section_1026_19.xml", "1026.19")
    assert any(b.citation == "1026.19(i)" and "ninth lettered" in b.text for b in blocks)


def test_flush_paragraph_joins_previous_block():
    _, _, blocks = _blocks("section_1026_19.xml", "1026.19")
    b = next(b for b in blocks if b.citation == "1026.19(e)(1)(iii)(B)")
    assert "flush paragraph continues" in b.text


def test_table_kept_whole_as_markdown():
    _, _, blocks = _blocks("section_1026_19.xml", "1026.19")
    tables = [b for b in blocks if b.is_table]
    assert len(tables) == 1
    assert "| Loan amount | Threshold |" in tables[0].text
    assert "| Less than $100,000 | $3,000 |" in tables[0].text


def test_citation_note_is_skipped():
    _, _, blocks = _blocks("section_1026_19.xml", "1026.19")
    assert not any("78 FR 79730" in b.text for b in blocks)


def test_commentary_citations():
    _, kind, blocks = _blocks("supplement_i.xml", "Supplement I to Part 1026", "appendix")
    assert kind is DocKind.INTERPRETATION
    cites = [b.citation for b in blocks]
    assert cites == [
        "Comment 19-1",
        "Comment 19(e)(1)(iii)-1",
        "Comment 19(e)(1)(iii)-1.i",
        "Comment 19(e)(1)(iii)-1.i.A",
        "Comment 19(e)(1)(iii)-1.ii",
        "Comment 19(e)(1)(iii)-2",
    ]
    assert blocks[0].heading == "Certain Mortgage and Variable-Rate Transactions"


# ---------------------------------------------------------------- regressions from the first live eCFR run

def _section(body: str, ident: str = "1026.43"):
    xml = f'<DIV8 N="{ident}" TYPE="SECTION"><HEAD>§ {ident} Test.</HEAD>{body}</DIV8>'
    return parse_unit(xml, ident, "section")[2]


def test_defined_term_stays_in_body():
    # Live 1026.43(b): the italic run is the defined term, not a heading to strip.
    blocks = _section(
        "<P>(b) <I>Definitions.</I> For purposes of this section:</P>"
        "<P>(1) <I>Covered transaction</I> means a consumer credit transaction secured by a dwelling.</P>"
        "<P>(2) <I>Fully amortizing payment</I> means a periodic payment of principal and interest.</P>"
    )
    b1 = next(b for b in blocks if b.citation == "1026.43(b)(1)")
    assert b1.text.startswith("Covered transaction means")
    assert b1.heading == "Covered transaction"
    assert next(b for b in blocks if b.citation == "1026.43(b)").heading == "Definitions"


def test_ascii_hyphen_heading_dash_in_older_versions():
    # Pre-2022 eCFR versions write 'Payment calculation - (i)' where current XML has an em dash.
    old = _section("<P>(c) <I>Repayment ability</I> - (5) <I>Payment calculation</I> - (i) "
                   "<I>General rule.</I> A creditor must make the calculation.</P>"
                   "<P>(A) The fully indexed rate.</P>")
    new = _section("<P>(c) <I>Repayment ability</I>—(5) <I>Payment calculation</I>—(i) "
                   "<I>General rule.</I> A creditor must make the calculation.</P>"
                   "<P>(A) The fully indexed rate.</P>")
    assert [(b.citation, b.text) for b in old] == [(b.citation, b.text) for b in new]
    assert [b.citation for b in old] == ["1026.43(c)(5)(i)", "1026.43(c)(5)(i)(A)"]


def test_hyphen_inside_body_is_not_a_heading_dash():
    blocks = _section("<P>(a) <I>Scope.</I> This applies to a non-recourse loan.</P>")
    assert blocks[0].text == "This applies to a non-recourse loan."


# ---------------------------------------------------------------- regressions from the live Supplement I run

def _commentary(body: str):
    xml = (f'<DIV9 N="Supplement I to Part 1026" TYPE="APPENDIX">'
           f'<HEAD>Supplement I to Part 1026—Official Interpretations</HEAD>{body}</DIV9>')
    return parse_unit(xml, "Supplement I to Part 1026", "appendix")[2]


def test_introduction_comments_cite_as_comment_i():
    blocks = _commentary("<HD1>Introduction</HD1><P>1. <I>Official status.</I> This commentary ...</P>"
                         "<HD1>Subpart A—General</HD1>"
                         "<HD2>Section 1026.1—Authority</HD2><HD3>1(c) Coverage</HD3><P>1. Text.</P>")
    assert [b.citation for b in blocks] == ["Comment I-1", "Comment 1(c)-1"]


def test_appendix_commentary_gets_its_own_anchor():
    # Live XML: comments to the appendices used to inherit the last section's anchor.
    blocks = _commentary(
        "<HD2>Section 1026.62—Disclosures</HD2><HD3>62(a) General</HD3><P>1. Section text.</P>"
        "<HD1>Appendix D—Multiple-Advance Construction Loans</HD1><P>1. <I>General.</I> Appendix text.</P>"
        "<HD1>Appendices G and H—Open-End and Closed-End Model Forms and Clauses</HD1><P>1. Forms.</P>"
        "<HD1>Appendix K—Total Annual Loan Cost Rate Computations</HD1>"
        "<HD3>(b)(9) Assumption for discretionary cash advances</HD3><P>1. Cash advances.</P>"
        "<HD2>Section 1026.63—Next</HD2><HD3>63(a) X</HD3><P>1. Back to sections.</P>"
    )
    assert [b.citation for b in blocks] == [
        "Comment 62(a)-1", "Comment app. D-1", "Comment app. G and H-1",
        "Comment app. K(b)(9)-1", "Comment 63(a)-1",
    ]
    assert blocks[1].heading == "Multiple-Advance Construction Loans"


def test_uppercase_siblings_do_not_nest_without_a_roman_level():
    blocks = _commentary("<HD3>2(a) X</HD3><P>1. Examples:</P><P>A. First.</P><P>B. Second.</P>")
    assert [b.citation for b in blocks] == ["Comment 2(a)-1", "Comment 2(a)-1.A", "Comment 2(a)-1.B"]


def test_italic_numerals_are_the_fourth_level_not_new_comments():
    # Live comment 3(b)-4: '<I>1.</I>' under 'A.' used to restart as comment 1 (duplicate citations).
    blocks = _commentary(
        "<HD3>3(b) Threshold</HD3><P>1. <I>Threshold amount.</I> Text.</P><P>4. <I>Open-end credit.</I></P>"
        "<P>iv. <I>Firm commitment.</I></P><P>A. <I>General.</I> Text.</P>"
        "<P><I>1.</I> Assume one.</P><P><I>2.</I> Assume two.</P><P>B. Next.</P><P>5. Five.</P>"
    )
    assert [b.citation for b in blocks] == [
        "Comment 3(b)-1", "Comment 3(b)-4", "Comment 3(b)-4.iv", "Comment 3(b)-4.iv.A",
        "Comment 3(b)-4.iv.A.1", "Comment 3(b)-4.iv.A.2", "Comment 3(b)-4.iv.B", "Comment 3(b)-5",
    ]
    assert blocks[4].text == "Assume one."


def test_packed_comment_levels_are_split():
    # Live comment 1(d)(5)-1: '1. <I>Effective date.</I> i. <I>General.</I> ...' holds -1 and -1.i.
    blocks = _commentary(
        "<HD3>1(d)(5) Effective date</HD3>"
        "<P>1. <I>Effective date.</I> i. <I>General.</I> The revisions apply.</P><P>ii. Second.</P>"
        "<P>2. <I>Private mortgage insurance.</I> i. <I>Payable after.</I> Text. ii. Not a split.</P>"
        "<P>3. <I>Reasonable determination. i. General.</I> One italic run spans both.</P>"
    )
    got = [(b.citation, b.text) for b in blocks]
    assert got == [
        ("Comment 1(d)(5)-1", "Effective date."),
        ("Comment 1(d)(5)-1.i", "General. The revisions apply."),
        ("Comment 1(d)(5)-1.ii", "Second."),
        ("Comment 1(d)(5)-2", "Private mortgage insurance."),
        ("Comment 1(d)(5)-2.i", "Payable after. Text. ii. Not a split."),
        ("Comment 1(d)(5)-3", "Reasonable determination."),
        ("Comment 1(d)(5)-3.i", "General. One italic run spans both."),
    ]


def test_sentence_with_capital_letter_marker_is_not_split():
    blocks = _commentary("<HD3>5(b) X</HD3><P>1. <I>Scope.</I> See appendix. A. Smith applies.</P>")
    assert [b.citation for b in blocks] == ["Comment 5(b)-1"]


# ---------------------------------------------------------------- regressions from the live Appendix H run

APP_H = "Appendix H to Part 1026"


def _appendix(body: str):
    xml = f'<DIV9 N="{APP_H}" TYPE="APPENDIX"><HEAD>{APP_H}—Closed-End Model Forms and Clauses</HEAD>{body}</DIV9>'
    return parse_unit(xml, APP_H, "appendix")[2]


def test_fp1_table_of_contents_is_kept():
    # Live Appendix H lists every form in <FP-1> lines; it was silently dropped.
    blocks = _appendix("<FP-1>H-1 Credit Sale Model Form (§ 1026.18)</FP-1>"
                       "<FP-1>H-2 Loan Model Form (§ 1026.18)</FP-1><HD1>H-4(C)—Variable Rate</HD1><P>Text.</P>")
    assert blocks[0].citation == APP_H
    assert blocks[0].text == "H-1 Credit Sale Model Form (§ 1026.18)\nH-2 Loan Model Form (§ 1026.18)"


def test_appendix_citations_name_the_form_and_stay_unique():
    # 'How Your Interest Rate Can Change' appears in both H-4(C) and H-14; both used to cite
    # as 'Appendix H to Part 1026, How Your Interest Rate Can Change'.
    blocks = _appendix(
        "<HD1>H-4(C)—Variable Rate Model Clauses</HD1><P>Intro.</P>"
        "<HD2>How Your Interest Rate Can Change</HD2><P>Model clause text.</P>"
        "<HD1>H-14—Variable Rate Mortgage Sample</HD1>"
        "<HD2>How Your Interest Rate Can Change</HD2><P>Sample text.</P>"
    )
    assert [b.citation for b in blocks] == [
        f"{APP_H}, H-4(C)",
        f"{APP_H}, H-4(C), How Your Interest Rate Can Change",
        f"{APP_H}, H-14, How Your Interest Rate Can Change",
    ]
    assert blocks[1].heading == "How Your Interest Rate Can Change"
    assert blocks[1].ancestors == [(f"{APP_H}, H-4(C)", "H-4(C)—Variable Rate Model Clauses")]


def test_form_title_typeset_as_fp1_opens_the_next_form():
    # Live: '<FP-1>H-14—Variable Rate Mortgage Sample' follows the H-13 heading, so the whole
    # H-14 sample was filed under H-13.
    blocks = _appendix(
        "<FP-1>H-13 Closed-End Transaction With Demand Feature Sample</FP-1>"  # contents line
        "<FP-1>H-14 Variable Rate Mortgage Sample</FP-1>"                    # contents line
        "<HD1>H-13—Closed-End Transaction With Demand Feature Sample</HD1><img src='a.gif'/>"
        "<FP-1>H-14—Variable Rate Mortgage Sample</FP-1><P>This disclosure describes the ARM.</P>"
    )
    assert [b.citation for b in blocks] == [APP_H, f"{APP_H}, H-13", f"{APP_H}, H-14"]
    assert blocks[0].text.count("\n") == 1  # both contents lines stay contents
    assert blocks[2].text == "This disclosure describes the ARM."


def test_line_break_in_table_header_separates_words():
    blocks = _appendix("<HD1>H-14—Sample</HD1><TABLE><TR><TH>Interest<br/>rate (%)</TH><TH>Monthly<br/>payment ($)"
                       "</TH></TR><TR><TD>9.0</TD><TD>80.47</TD></TR></TABLE>")
    assert blocks[0].is_table
    assert blocks[0].text.splitlines()[0] == "| Interest rate (%) | Monthly payment ($) |"


def test_image_only_form_is_one_marker_not_placeholder_noise():
    blocks = _appendix("<HD1>H-15 Closed-End Graduated Payment Transaction Sample</HD1>"
                       "<img src='a.gif'/><img src='b.gif'/>"
                       "<HD1>H-4(K)—No-Guarantee Clause</HD1><P>There is no guarantee.</P>"
                       "<img src='c.gif'/><img src='d.gif'/>")
    assert [(b.citation, b.text) for b in blocks] == [
        (f"{APP_H}, H-15", "[published in eCFR as 2 images; no text]"),
        (f"{APP_H}, H-4(K)", "There is no guarantee.\n[graphic omitted]"),
    ]
    assert blocks[0].heading == "H-15 Closed-End Graduated Payment Transaction Sample"


def test_long_appendix_text_continues_under_part_numbers():
    # Blocks split at max_words used to share one citation, and the chunker glued them back.
    words = " ".join(["word"] * 200)
    blocks = _appendix(f"<HD1>H-17(A) Debt Suspension Model Clause</HD1><P>{words}</P><P>{words}</P><P>{words}</P>")
    assert [b.citation for b in blocks] == [f"{APP_H}, H-17(A)", f"{APP_H}, H-17(A) [part 2]"]


def test_appendix_tables_are_numbered_apart_from_text():
    # Live 2023-10-01: eCFR moved a footnote into its table; with one shared counter every later
    # '[part n]' renumbered and was closed as superseded.
    blocks = _appendix("<HD1>H-14—Sample</HD1><HD2>[Example</HD2><P>The example below.</P>"
                       "<TABLE><TR><TD>Amount</TD><TD>$10,000</TD></TR></TABLE>"
                       "<TABLE><TR><TD>Year</TD><TD>Index</TD></TR></TABLE><img src='a.gif'/>")
    assert [b.citation for b in blocks] == [
        f"{APP_H}, H-14, [Example",
        f"{APP_H}, H-14, [Example [table 1]",
        f"{APP_H}, H-14, [Example [table 2]",
        f"{APP_H}, H-14, [Example [part 2]",
    ]
