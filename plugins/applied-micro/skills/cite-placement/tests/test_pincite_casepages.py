# tests/test_pincite_casepages.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.case_pages import build_case_pages, build_para_map, resolve_format
from pincite.quotes import find_quote

XML = """<casebody firstpage="113" lastpage="178">
<opinion type="majority">
<p>This Texas federal appeal presents the question &amp; the syllabus states it.</p>
<page-number label="114" citation-index="1">*114</page-number>
<p>The District Court held that the appellee had standing to sue.</p>
<page-number citation-index="1" label="115">*115</page-number>
<p>We are next confronted with issues of justiciability and mootness.</p>
<page-number label="116">*116</page-number>
<p>The right of privacy is broad enough to encompass the decision.</p>
</opinion>
</casebody>"""


def pp(m):
    return [p["printed_page"] for p in m["pages"]]


def text_on(m, page):
    return next(p["text"] for p in m["pages"] if p["printed_page"] == page)


def test_xml_harvard_happy_path():
    m = build_case_pages(XML, "xml_harvard", 113)
    assert m["verified"] is True and m["reason"] == "ok"
    assert m["cover_pages"] == 0 and m["start_page"] == 113 and m["no_text_pages"] == []
    assert pp(m) == [113, 114, 115, 116]
    # text before the first marker is on the opinion's own first page, and the
    # text AFTER *116 is on 116 (the marker opens the page, it does not close it)
    assert "syllabus states it" in text_on(m, 113)
    assert "standing to sue" in text_on(m, 114)
    assert "justiciability" in text_on(m, 115)
    assert "right of privacy" in text_on(m, 116)


def test_xml_markup_and_markers_stripped_from_text():
    m = build_case_pages(XML, "xml_harvard", 113)
    joined = " ".join(p["text"] for p in m["pages"])
    assert "<" not in joined and ">" not in joined
    assert "*114" not in joined and "page-number" not in joined
    assert "question & the syllabus" in joined  # &amp; unescaped


def test_entities_unescaped_after_tags_are_stripped():
    content = ('<p>Section &sect; 1983 and &quot;due process&quot; apply.</p>'
               '<p>The clerk wrote &lt;not a tag&gt; in the margin.</p>'
               '<page-number label="120">*120</page-number><p>Later text.</p>')
    m = build_case_pages(content, "xml_harvard", 119)
    first = text_on(m, 119)
    assert 'Section § 1983 and "due process" apply.' in first
    # unescaping BEFORE stripping would have eaten this as markup
    assert "<not a tag>" in first


def test_plain_star_markers():
    content = ("The opinion opens with the procedural history.\n"
               "*114\nThe District Court held that appellee had standing.\n"
               "*115\nWe are next confronted with issues of justiciability.")
    m = build_case_pages(content, "plain", 113)
    assert m["verified"] is True
    assert pp(m) == [113, 114, 115]
    assert "procedural history" in text_on(m, 113)
    assert "standing" in text_on(m, 114)
    assert "*114" not in " ".join(p["text"] for p in m["pages"])


def test_footnote_asterisk_outside_window_ignored():
    content = ("The court below*3 relied on a treatise*7 for the proposition.\n"
               "*114\nText that genuinely sits on the second page.")
    m = build_case_pages(content, "plain", 113)
    assert m["verified"] is True and pp(m) == [113, 114]
    # the tiny numbers are footnote references, so they stay in the text
    assert "*3" in text_on(m, 113) and "*7" in text_on(m, 113)


def test_html_span_and_bare_markers():
    content = ('<p>Opening paragraph of the opinion.</p>'
               '<span class="star-pagination">*114</span>'
               '<p>Second page discussion.</p>'
               '<p>Third page begins here: *115 and continues.</p>')
    m = build_case_pages(content, "html", 113)
    assert m["verified"] is True and pp(m) == [113, 114, 115]
    assert "Opening paragraph" in text_on(m, 113)
    assert "Second page discussion" in text_on(m, 114)
    assert "and continues" in text_on(m, 115)
    assert "*114" not in " ".join(p["text"] for p in m["pages"])


def test_no_markers_unverified_but_text_returned():
    content = "A short per curiam opinion with no star pagination at all."
    m = build_case_pages(content, "plain", 410)
    assert m["verified"] is False and m["reason"] == "no star pagination"
    assert pp(m) == [410] and m["pages"][0]["text"] == content
    assert m["pages"][0]["pdf_page"] == 0


def test_decreasing_labels_unverified():
    content = "Opening.\n*114\nSecond.\n*116\nThird.\n*115\nFourth."
    m = build_case_pages(content, "plain", 113)
    assert m["verified"] is False and "not strictly increasing" in m["reason"]
    assert "116 then 115" in m["reason"]


def test_duplicate_labels_unverified():
    content = "Opening.\n*114\nSecond.\n*114\nStill second?"
    m = build_case_pages(content, "plain", 113)
    assert m["verified"] is False and "not strictly increasing" in m["reason"]


def test_label_outside_window_unverified():
    content = '<p>Opening.</p><page-number label="9999">*9999</page-number><p>Later.</p>'
    m = build_case_pages(content, "xml_harvard", 113)
    assert m["verified"] is False and "outside page window" in m["reason"]


def test_label_before_start_page_unverified():
    content = '<p>Opening.</p><page-number label="112">*112</page-number><p>Later.</p>'
    m = build_case_pages(content, "xml_harvard", 113)
    assert m["verified"] is False and "does not follow start page 113" in m["reason"]


def test_leading_marker_for_start_page_is_a_no_op():
    content = ('<page-number label="113">*113</page-number><p>Opening text.</p>'
               '<page-number label="114">*114</page-number><p>Second page text.</p>')
    m = build_case_pages(content, "xml_harvard", 113)
    assert m["verified"] is True and pp(m) == [113, 114]
    assert "Opening text" in text_on(m, 113) and "*113" not in text_on(m, 113)


def test_missing_start_page_reports_instead_of_raising():
    m = build_case_pages(XML, "xml_harvard", None)
    assert m["verified"] is False and m["reason"] == "no start page for case"
    assert [p["printed_page"] for p in m["pages"]] == [None]
    assert "right of privacy" in m["pages"][0]["text"]


def test_legacy_opinion_field_names_accepted():
    assert resolve_format("plain_text") == "plain"
    assert resolve_format("html_with_citations") == "html"
    assert resolve_format("xml_harvard") == "xml_harvard"
    m = build_case_pages(XML, "xml_harvard", 113)
    assert pp(m) == [113, 114, 115, 116]


def test_pages_feed_find_quote():
    m = build_case_pages(XML, "xml_harvard", 113)
    hit = find_quote("the right of privacy is broad enough to encompass the decision", m["pages"])
    assert hit["printed_pages"] == [116] and hit["multiple"] is False


def test_page_maps_declare_their_unit():
    assert build_case_pages(XML, "xml_harvard", 113)["unit"] == "page"
    assert build_case_pages(XML, "xml_harvard", None)["unit"] == "page"


# --- paragraph-numbered judgments (Commonwealth style) ---

HEAD = ("HEADNOTE: The appellant sued the respondent in contract.\n"
        "Counsel for the appellant: A. Advocate SC.")
BODY = "Paragraph {} discusses the submissions of counsel at some length."


def judgment(n=20, marker="[{}]", head=HEAD, body=BODY):
    parts = [head] if head else []
    parts += [f"{marker.format(i)} {body.format(i)}" for i in range(1, n + 1)]
    return "\n\n".join(parts)


def paras(m):
    return [p["printed_page"] for p in m["pages"]]


def test_bracketed_paragraph_run_verified():
    m = build_para_map(judgment())
    assert m["verified"] is True and m["reason"] == "ok" and m["unit"] == "para"
    assert m["cover_pages"] == 0 and m["start_page"] is None and m["no_text_pages"] == []
    # the headnote belongs to no paragraph, so it is mapped to None
    assert paras(m) == [None] + list(range(1, 21))
    assert "Counsel for the appellant" in m["pages"][0]["text"]
    seg = next(p for p in m["pages"] if p["printed_page"] == 14)
    assert seg["text"] == BODY.format(14)  # marker consumed, next marker excluded
    assert m["pages"][-1]["text"] == BODY.format(20)
    assert [p["pdf_page"] for p in m["pages"]] == list(range(21))


def test_bare_numbered_paragraph_run_verified():
    m = build_para_map(judgment(marker="{}."))
    assert m["verified"] is True and paras(m) == [None] + list(range(1, 21))
    assert next(p for p in m["pages"] if p["printed_page"] == 7)["text"] == BODY.format(7)


def test_judgment_without_a_headnote_has_no_unmapped_entry():
    m = build_para_map(judgment(head=""))
    assert m["verified"] is True and paras(m) == list(range(1, 21))


def test_longer_style_wins_when_both_appear():
    # a bracketed judgment quoting a short numbered list, and the reverse
    bracketed = build_para_map(judgment() + "\n\n" + judgment(3, "{}.", head=""))
    assert bracketed["verified"] is True and paras(bracketed)[-1] == 20
    bare = build_para_map(judgment(marker="{}.") + "\n\n" + judgment(3, head=""))
    assert bare["verified"] is True and paras(bare)[-1] == 20


def test_header_citation_is_not_a_paragraph_marker():
    # every scraped judgment opens with its own neutral citation, which starts
    # a line exactly as "[1]" does
    text = "\n\n".join(["Salomon v A Salomon & Co Ltd", "[1897] AC 22 (HL)"]
                       + [f"[{i}] {BODY.format(i)}" for i in range(1, 21)])
    m = build_para_map(text)
    assert m["verified"] is True and paras(m) == [None] + list(range(1, 21))
    assert "[1897] AC 22" in m["pages"][0]["text"]


def test_a_citation_quoted_at_a_line_start_is_dropped_not_fatal():
    lines = []
    for i in range(1, 21):
        lines.append(f"[{i}] {BODY.format(i)}")
        if i == 12:
            lines.append("[2015] SGCA 32 at [14] was cited in argument.")
    m = build_para_map("\n\n".join([HEAD] + lines))
    assert m["verified"] is True and paras(m) == [None] + list(range(1, 21))
    # the quoted citation stays in the paragraph that quotes it
    assert "[2015] SGCA 32" in next(p["text"] for p in m["pages"]
                                    if p["printed_page"] == 12)


def test_short_run_unverified_with_the_count():
    m = build_para_map(judgment(n=6))
    assert m["verified"] is False
    assert m["reason"] == "no paragraph numbering (found 6 markers)"
    assert paras(m) == [None] and "Paragraph 6" in m["pages"][0]["text"]


def test_non_increasing_run_unverified():
    text = judgment(n=12).replace("[5]", "[3]")
    m = build_para_map(text)
    assert m["verified"] is False
    assert m["reason"] == "no paragraph numbering (found 12 markers)"


def test_front_loaded_list_is_not_paragraph_numbering():
    # a 12-item list in the first quarter, then unnumbered prose: the run never
    # reaches the second half, so it is a list rather than a judgment's spine
    listing = "\n".join(f"{i}. Ground of appeal number {i}." for i in range(1, 13))
    prose = "\n\n".join("The court considered each ground in turn." for _ in range(60))
    m = build_para_map(listing + "\n\n" + prose)
    assert m["verified"] is False
    assert m["reason"] == "no paragraph numbering (found 12 markers)"


def test_run_starting_too_late_is_not_paragraph_numbering():
    # numbering that opens at 41 is a section list, not a judgment's paragraphs
    text = "\n\n".join([HEAD] + [f"[{i}] {BODY.format(i)}" for i in range(41, 61)])
    m = build_para_map(text)
    assert m["verified"] is False and "found 20 markers" in m["reason"]


def test_unnumbered_judgment_returns_its_text_unverified():
    text = "The appeal is dismissed with costs. " * 20
    m = build_para_map(text)
    assert m["verified"] is False
    assert m["reason"] == "no paragraph numbering (found 0 markers)"
    assert paras(m) == [None] and m["pages"][0]["pdf_page"] == 0
    assert "appeal is dismissed" in m["pages"][0]["text"]


def test_empty_text_is_unverified_and_empty():
    m = build_para_map("")
    assert m["verified"] is False and m["pages"] == []


def test_para_map_feeds_find_quote():
    m = build_para_map(judgment())
    hit = find_quote(BODY.format(14), m["pages"])
    assert hit["printed_pages"] == [14] and hit["multiple"] is False
    # a quote from the headnote maps to None, which apply refuses to pincite
    assert find_quote("Counsel for the appellant: A. Advocate SC.",
                      m["pages"])["printed_pages"] == [None]


def test_para_map_caps_the_paragraph_count():
    from pincite.case_pages import MAX_PARAS

    m = build_para_map(judgment(n=MAX_PARAS + 100))
    assert m["verified"] is True and MAX_PARAS == 2000
    numbered = [p for p in m["pages"] if p["printed_page"] is not None]
    assert len(numbered) == MAX_PARAS and numbered[-1]["printed_page"] == MAX_PARAS
    # everything past the cap falls into the last mapped paragraph
    assert BODY.format(MAX_PARAS + 100) in numbered[-1]["text"]
