# tests/test_pincite_pagemap.py
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.page_map import build_book_page_map, build_page_map


def make_pdf(path, pages, cover=False):
    """pages: list of (header_number_or_None, body_text)."""
    doc = fitz.open()
    if cover:
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 100), "Content downloaded from heinonline.com | support@heinonline.com")
    for num, body in pages:
        p = doc.new_page(width=612, height=720)
        if num is not None:
            p.insert_text((520, 40), str(num))  # header band
        p.insert_text((72, 40), "DUKE LAW JOURNAL")
        p.insert_text((72, 200), body)
    doc.save(str(path))


def test_clean_pdf_verified(tmp_path):
    pdf = tmp_path / "a.pdf"
    make_pdf(pdf, [(557 + i, f"body text page {i}") for i in range(5)])
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True and m["cover_pages"] == 0
    assert [p["printed_page"] for p in m["pages"]] == [557, 558, 559, 560, 561]


def test_cover_page_detected_and_offset(tmp_path):
    pdf = tmp_path / "b.pdf"
    make_pdf(pdf, [(557 + i, f"page {i}") for i in range(5)], cover=True)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert m["pages"][0]["pdf_page"] == 1 and m["pages"][0]["printed_page"] == 557


def test_sparse_headers_still_verified_with_span(tmp_path):
    pdf = tmp_path / "c.pdf"
    rows = [(557, "p0")] + [(None, f"p{i}") for i in range(1, 4)] + [(561, "p4")]
    make_pdf(pdf, rows)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True  # span matches + >=1 anchor, 0 mismatches


def test_anchor_mismatch_unverifies(tmp_path):
    pdf = tmp_path / "d.pdf"
    rows = [(557, "p0"), (559, "p1"), (None, "p2"), (None, "p3"), (None, "p4")]  # off by one
    make_pdf(pdf, rows)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "mismatch" in m["reason"]


def test_span_length_mismatch_unverifies(tmp_path):
    pdf = tmp_path / "e.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(4)])  # 4 pages, span says 5
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "span" in m["reason"]


def test_a_span_off_by_two_is_a_hard_false(tmp_path):
    # `verified` has to be a BOOL, not a falsy None: extract sums it, and a
    # None crashed the live run rather than reporting an unverified map
    pdf = tmp_path / "span2.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(7)])  # 7 pages, span says 5
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "span" in m["reason"]


def test_no_start_page_unverified(tmp_path):
    pdf = tmp_path / "f.pdf"
    make_pdf(pdf, [(1, "p")])
    m = build_page_map(str(pdf), None, None)
    assert m["verified"] is False


def test_no_text_pages_flagged(tmp_path):
    pdf = tmp_path / "g.pdf"
    doc = fitz.open()
    doc.new_page()  # image-only page: no text at all
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 5, 5)
    assert m["no_text_pages"] == [0]


def test_span_off_by_one_tolerated_with_strong_anchors(tmp_path):
    pdf = tmp_path / "h.pdf"
    # 6 physical pages, every header present; metadata says 557-561 (5 pages)
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(6)])
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True

def test_span_off_by_one_not_tolerated_with_few_anchors(tmp_path):
    pdf = tmp_path / "i.pdf"
    rows = [(557, "p0")] + [(None, f"p{i}") for i in range(1, 6)]  # 1 anchor only
    make_pdf(pdf, rows)
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is False and "span" in m["reason"]


# --- books: no metadata, so the folios alone carry the offset ---------------

HEAD = "THE PROBLEM OF SOCIAL COST"


def make_book_pdf(path, rows, cover=False):
    """rows: list of (folio_or_None, running_head).

    The folio sits alone in the bottom band, as a centered book folio does;
    the running head occupies the top band, where a chapter-opener number
    would also land.
    """
    doc = fitz.open()
    if cover:
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 100), "Electronic copy available at: https://ssrn.com/abstract=123456")
    for i, (folio, head) in enumerate(rows):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), head)
        p.insert_text((72, 200), f"Body of the page indexed {i} in this volume,")
        p.insert_text((72, 220), "continuing the discussion of the same point.")
        if folio is not None:
            p.insert_text((300, 690), str(folio))
    doc.save(str(path))


def printed(m):
    return [p["printed_page"] for p in m["pages"]]


def test_book_front_matter_unmapped(tmp_path):
    pdf = tmp_path / "book_front.pdf"
    rows = [(None, "CONTENTS")] * 4 + [(101 + k, HEAD) for k in range(10)]
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert m["start_page"] is None and m["cover_pages"] == 0 and m["no_text_pages"] == []
    assert printed(m) == [None] * 4 + list(range(101, 111))
    # same contract as the article path, so apply needs no book-specific branch
    assert set(m) == {"verified", "reason", "cover_pages", "start_page", "pages",
                      "no_text_pages", "version_mismatch", "article_number",
                      "article_number_evidence"}
    assert m["version_mismatch"] is None and m["article_number"] is None
    assert m["article_number_evidence"] is None


def test_book_cover_page_skipped(tmp_path):
    pdf = tmp_path / "book_cover.pdf"
    make_book_pdf(pdf, [(101 + k, HEAD) for k in range(10)], cover=True)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 1
    assert m["pages"][0]["pdf_page"] == 1 and m["pages"][0]["printed_page"] == 101
    assert printed(m) == list(range(101, 111))


def test_book_offset_drift_maps_both_segments(tmp_path):
    pdf = tmp_path / "book_drift.pdf"
    rows = ([(101 + k, HEAD) for k in range(5)]      # pdf 0-4, offset 101
            + [(None, "PLATES")] * 2                 # pdf 5-6, unnumbered inserts
            + [(106 + k, HEAD) for k in range(5)])   # pdf 7-11, offset 99
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == [101, 102, 103, 104, 105, None, None, 106, 107, 108, 109, 110]


def test_book_stray_anchor_splits_envelope_without_shifting(tmp_path):
    pdf = tmp_path / "book_stray.pdf"
    rows = ([(101 + k, HEAD) for k in range(4)]      # pdf 0-3, offset 101
            + [(None, "OFFPRINT 77")]                # pdf 4, a wild one-anchor run
            + [(106 + k, HEAD) for k in range(5)])   # pdf 5-9, offset 101 again
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    # the stray costs us page 4 and nothing else: every mapped page keeps the
    # number its own folio run supports
    assert m["verified"] is True
    assert printed(m) == [101, 102, 103, 104, None, 106, 107, 108, 109, 110]


def test_book_short_run_is_not_believed(tmp_path):
    pdf = tmp_path / "book_shortrun.pdf"
    rows = ([(9, HEAD), (10, HEAD)]                  # pdf 0-1: a run of 2, dropped
            + [(None, HEAD)]                         # pdf 2
            + [(101 + k, HEAD) for k in range(8)])   # pdf 3-10, offset 98
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True  # 8 anchors inside the one believed segment
    assert printed(m) == [None, None, None] + list(range(101, 109))


def test_book_too_few_anchors_unverified(tmp_path):
    # 6 unanimous folios carry a 6-page note, but not a 20-page document:
    # the whole-map threshold scales with the scannable page count
    pdf = tmp_path / "book_few.pdf"
    make_book_pdf(pdf, [(201 + k, HEAD) for k in range(6)] + [(None, HEAD)] * 14)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert "insufficient book anchors" in m["reason"] and "found 6" in m["reason"]
    assert printed(m) == list(range(201, 207)) + [None] * 14  # mapped, but unverified blocks pincites


def test_short_doc_verified_by_its_own_few_folios(tmp_path):
    # a 6-page essay physically cannot supply MIN_BOOK_ANCHORS folios; a
    # believed segment covering all but its opening page is enough
    pdf = tmp_path / "book_short.pdf"
    make_book_pdf(pdf, [(None, HEAD)] + [(2 + k, HEAD) for k in range(5)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [None, 2, 3, 4, 5, 6]


def test_two_page_doc_verified_by_two_unanimous_folios(tmp_path):
    pdf = tmp_path / "book_two.pdf"
    make_book_pdf(pdf, [(1509, HEAD), (1510, HEAD)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == [1509, 1510]


def test_book_no_anchors_unverified(tmp_path):
    pdf = tmp_path / "book_none.pdf"
    make_book_pdf(pdf, [(None, HEAD)] * 5)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False and "found 0 in 0 segments" in m["reason"]
    assert printed(m) == [None] * 5


# --- widened folio detection (live corpus, 2026-08-31) -----------------------

STAMP = "Electronic copy available at: https://ssrn.com/abstract=1760054"


def make_lines_pdf(path, pages):
    """pages: list of list[(x, y, text)] — arbitrary lines per page."""
    doc = fitz.open()
    for lines in pages:
        p = doc.new_page(width=612, height=720)
        for x, y, text in lines:
            p.insert_text((x, y), text)
    doc.save(str(path))


def test_stamped_every_page_is_not_a_cover(tmp_path):
    # pre-2013 SSRN stamps the marker on EVERY page; reading them all as
    # cover sheets left zero scannable pages (live: 12 docs mapped empty)
    pdf = tmp_path / "stamped.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body of page {k}"),
                          (300, 660, str(k + 1)), (150, 706, STAMP)]
                         for k in range(10)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 11))


def test_repeated_boilerplate_number_does_not_break_folio_runs(tmp_path):
    # a year in the running head repeats on every verso; as a per-page
    # anchor it used to break every folio run in two (live: 4 docs)
    pdf = tmp_path / "yearhead.pdf"
    pages = []
    for k in range(10):
        head = [(72, 40, "2011 OSGOODE HALL LAW JOURNAL")] if k % 2 else [(72, 40, HEAD)]
        pages.append(head + [(72, 200, f"body {k}"), (300, 690, str(k + 101))])
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == list(range(101, 111))


def test_decorated_footer_folio(tmp_path):
    # "26       © OECD 2009" — the folio shares its line with boilerplate;
    # the repeated year is dropped, the unique edge number anchors
    pdf = tmp_path / "oecd.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body {k}"),
                          (72, 690, f"{k + 26}       © OECD 2009")]
                         for k in range(8)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == list(range(26, 34))


def test_page_n_of_m_header(tmp_path):
    # CM/ECF stamps: "Case 1:25-cv-10810 Document 108 Filed 06/13/25 Page 1 of 2"
    pdf = tmp_path / "ecf.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"Case 1:25-cv-10810 Document 108 Filed 06/13/25 Page {k + 1} of 2"),
                          (72, 200, f"order text {k}")] for k in range(2)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == [1, 2]


def test_slash_page_footer(tmp_path):
    # PLOS footers: "PLOS ONE | https://doi.org/10.1371/... August 27, 2020 3 / 19"
    pdf = tmp_path / "plos.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body {k}"),
                          (40, 700, f"PLOS ONE |  https://doi.org/10.1371/journal.pone.0237862 August 27, 2020 {k + 1} / 19")]
                         for k in range(5)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == [1, 2, 3, 4, 5]


def test_vol_head_embedded_folio(tmp_path):
    # AEA P&P heads carry the folio mid-line: "VOL. 113 115 CHINA IN TAX HAVENS"
    pdf = tmp_path / "aea.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"VOL. 113 {k + 115} CHINA IN TAX HAVENS"),
                          (72, 200, f"body {k}")] for k in range(5)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == list(range(115, 120))


def test_long_single_line_head_still_anchors(tmp_path):
    # NBSP-padded running heads exceed any sane length cap but are one line
    pdf = tmp_path / "padded.pdf"
    pad = " " * 80
    make_lines_pdf(pdf, [[(72, 40, f"{k + 2}{pad}OSGOODE HALL LAW JOURNAL"),
                          (72, 200, f"body {k}")] for k in range(8)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == list(range(2, 10))


def test_federal_register_folios(tmp_path):
    # FR layout: page 0 carries the folio standalone in a sidebar next to
    # dated lines; later pages wrap it into a long two-line running head.
    # Five-digit folios and date-tail years are both in play here.
    pdf = tmp_path / "fedreg.pdf"
    pages = [[(520, 40, "26185"), (200, 60, "Presidential Documents"),
              (50, 70, "Federal Register"), (450, 90, "Vol. 90, No. 117"),
              (50, 100, "Friday, June 20, 2025"), (200, 300, "order body")]]
    for k in (1, 2):
        pages.append([(50, 40, f"{26185 + k}  Federal Register  / Vol. 90, No. 117 / Friday, June 20, 2025 / Presidential Documents"),
                      (200, 300, f"order body {k}")])
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [26185, 26186, 26187]


def test_letter_folio_is_never_a_numeric_anchor(tmp_path):
    # Fed. Res. Bull. pages are "A61": reading the 61 would emit "at 61"
    # for a page whose real cite is "at A61" — no anchor, and no positional
    pdf = tmp_path / "letter.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"Understanding Securities Data A{k + 61}"),
                          (72, 200, f"body {k}")] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False
    assert printed(m) == [None] * 8


# --- positional fallback (the author 2026-08-31: an SSRN paper running pages
# --- 1-14 is cited by exactly those numbers) --------------------------------


def test_positional_fallback_maps_position_after_cover(tmp_path):
    pdf = tmp_path / "pos.pdf"
    make_lines_pdf(pdf, [[(72, 100, STAMP)]]  # cover sheet
                   + [[(72, 200, f"unnumbered body {k}")] for k in range(3)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True
    assert m["reason"] == "positional (unpaginated work, no folios)"
    assert m["cover_pages"] == 1
    assert printed(m) == [1, 2, 3]


def test_positional_needs_opt_in(tmp_path):
    # books and chapters start mid-volume: position never equals the
    # printed number, so the caller must opt in for unpaginated work types
    pdf = tmp_path / "pos_optin.pdf"
    make_lines_pdf(pdf, [[(72, 200, f"unnumbered body {k}")] for k in range(3)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert printed(m) == [None] * 3


def test_positional_refused_when_a_segment_is_believed(tmp_path):
    # believed folios say the document IS numbered — positional would
    # contradict them, so the partial map stands and stays unverified
    pdf = tmp_path / "pos_seg.pdf"
    make_lines_pdf(pdf, [[(72, 200, f"body {k}"), (300, 690, str(k + 101))] for k in range(3)]
                   + [[(72, 200, f"body {k}")] for k in range(3, 20)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "insufficient book anchors" in m["reason"]
    assert printed(m) == [101, 102, 103] + [None] * 17


def test_positional_refused_on_a_stamped_doc(tmp_path):
    # stamped-era papers always self-number; a stamp beyond the leading
    # covers means the cover count itself cannot be trusted
    pdf = tmp_path / "pos_stamp.pdf"
    make_lines_pdf(pdf, [[(72, 200, f"body {k}"), (150, 706, STAMP)] for k in range(4)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False
    assert printed(m) == [None] * 4


def test_positional_survives_a_dropped_stray(tmp_path):
    # one wild in-band number is a dropped run-of-one, not evidence of
    # pagination — the accepted-risk policy for genuinely unnumbered docs
    pdf = tmp_path / "pos_stray.pdf"
    pages = [[(72, 200, f"unnumbered body {k}")] for k in range(10)]
    pages[4].append((72, 690, "47 See supra note 3."))
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True
    assert m["reason"] == "positional (unpaginated work, no folios)"
    assert printed(m) == list(range(1, 11))


# --- round-1 audit fixes (r1-M1..M5, 2026-08-31) -----------------------------


def test_counter_stamped_over_real_folios_maps_nothing(tmp_path):
    # r1-M1: "Page N of M" stamped over journal folios makes every page
    # ambiguous — no anchors, and positional must not invent 1..8 either
    pdf = tmp_path / "counter_conflict.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"Page {k + 1} of 8"), (72, 200, f"body {k}"),
                          (300, 690, str(101 + k))] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False
    assert printed(m) == [None] * 8


def test_sparse_real_folios_block_positional(tmp_path):
    # r1-M2: two coherent folios are too few to believe, but they are still
    # evidence the document IS numbered — positional would contradict them
    pdf = tmp_path / "sparse_folios.pdf"
    pages = [[(72, 200, f"body {k}")] for k in range(8)]
    pages[0].append((300, 690, "101"))
    pages[1].append((300, 690, "102"))
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False
    assert printed(m) == [None] * 8


def test_uppercase_page_n_of_m_counts(tmp_path):
    # r1-M3: agency and court stamps also come as "PAGE 7 OF 14" in caps
    pdf = tmp_path / "caps_counter.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"PAGE {7 + k} OF 14"), (72, 200, f"body {k}")]
                         for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(7, 15))


def test_hyphenated_letter_folio_blocks_positional(tmp_path):
    # r1-M3: supplement pagination ("APPENDIX S-101") is letter pagination
    pdf = tmp_path / "supplement.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"APPENDIX S-{101 + k}"), (72, 200, f"body {k}")]
                         for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "letter" in m["reason"]
    assert printed(m) == [None] * 8


def test_letter_folios_veto_numeric_counter_verification(tmp_path):
    # r1-M5: "A61" folios plus "Page N of M" repository counters — the
    # counters must neither verify nor number a letter-paginated work
    pdf = tmp_path / "letter_counter.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"FEDERAL RESERVE BULLETIN A{61 + k}"),
                          (300, 690, f"Page {k + 1} of 2"),
                          (72, 200, f"body {k}")] for k in range(2)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "letter" in m["reason"]
    assert printed(m) == [None, None]


def test_sporadic_letter_labels_do_not_veto_numeric_folios(tmp_path):
    # letter-shaped CONTENT labels ("H5:" hypotheses, "G15" JEL codes) are
    # not letter pagination — the veto needs a unique-token run at least as
    # strong as the numeric evidence (live: five docs lost verified maps)
    pdf = tmp_path / "letter_sprinkle.pdf"
    pages = [[(72, 40, HEAD), (72, 200, f"body {k}"), (300, 690, str(k + 101))]
             for k in range(10)]
    pages[3].append((72, 60, "H5: Institutions maintain shareholdings"))
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 111))


def test_repeating_letter_labels_are_boilerplate_not_folios(tmp_path):
    # "Q2" column heads repeat across table pages; folios never repeat
    pdf = tmp_path / "letter_repeat.pdf"
    pages = [[(72, 40, "2024 2025  Q1 Q2 Q3 Q4"), (72, 200, f"body {k}"),
              (300, 690, str(k + 5))] for k in range(10)]
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(5, 15))


# --- round-2 audit fixes (r2-1..r2-4, 2026-08-31) ----------------------------


def test_out_of_window_folio_run_unverifies_article(tmp_path):
    # r2-1: repository counters ("Page 1 of 8") happen to match metadata that
    # a coherent folio run (101..108, printed bottom-of-page) contradicts —
    # the counters must not verify a map the folios say is off by 100
    pdf = tmp_path / "r2_window.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"Page {k + 1} of 8"), (72, 200, f"body {k}"),
                          (300, 690, str(101 + k))] for k in range(8)])
    m = build_page_map(str(pdf), 1, 8)
    assert m["verified"] is False
    assert "conflicting folio run" in m["reason"]


def test_in_window_folios_with_counters_stay_verified(tmp_path):
    # r2-1 guard: the common case — a repository counter stamped over folios
    # that DO match the metadata. Page-of values are exempt from the folio-run
    # check, so this must stay verified.
    pdf = tmp_path / "r2_window_ok.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"Page {k + 1} of 8"), (72, 200, f"body {k}"),
                          (300, 690, str(557 + k))] for k in range(8)])
    m = build_page_map(str(pdf), 557, 564)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(557, 565))


def test_counter_and_folio_overlap_maps_no_chimera(tmp_path):
    # r2-2a: counters 1..8 over folios 5..12 overlap in 5..8, so the repeat
    # filter kills exactly the overlap and leaves each page one unique value
    # from a DIFFERENT series — a map spliced from both (1,2,3,4,9,10,11,12).
    # A page carrying a counter and a folio at once is ambiguous, not an anchor.
    pdf = tmp_path / "r2_chimera.pdf"
    make_lines_pdf(pdf, [[(72, 30, f"Page {k + 1} of 8"), (72, 200, f"body {k}"),
                          (300, 690, str(5 + k))] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False
    assert printed(m) == [None] * 8


def make_wrapped_head_pdf(path, heads):
    """One genuinely multi-line running-head block per page, in the top band."""
    doc = fitz.open()
    for k, head in enumerate(heads):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(30, 10, 580, 95), head, fontsize=9)
        p.insert_text((72, 200), f"body of page {k}")
    doc.save(str(path))


def test_wrapped_letter_running_head_blocks_positional(tmp_path):
    # r2-3a: a WRAPPED head is longer than the body-text cut and multi-line,
    # so the length skip used to drop it before the letter scan and the
    # supplement ("S-101") read as unpaginated
    pdf = tmp_path / "r2_wrapped.pdf"
    make_wrapped_head_pdf(pdf, [
        "FEDERAL RESERVE BULLETIN SUPPLEMENTAL APPENDIX\n"
        f"CONTINUED STATISTICAL TABLES S-{101 + k}" for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "letter" in m["reason"]
    assert printed(m) == [None] * 8


def make_unicode_lines_pdf(path, pages):
    """make_lines_pdf for text outside Latin-1.

    page.insert_text() draws base-14 Helvetica through an 8-bit encoding that
    folds an en dash to U+00B7, so a fixture built with it would not carry the
    character under test. A TextWriter over the same font keeps the codepoint.
    """
    doc = fitz.open()
    font = fitz.Font("helv")
    for lines in pages:
        p = doc.new_page(width=612, height=720)
        tw = fitz.TextWriter(p.rect)
        for x, y, text in lines:
            tw.append((x, y), text, font=font, fontsize=11)
        tw.write_text(p)
    doc.save(str(path))


def test_en_dash_letter_folio_is_never_a_numeric_anchor(tmp_path):
    # r2-3b: typeset supplements use an EN DASH ("S–101"); the numeric reader
    # used to take the 101 and map the document as 101..108, silently dropping
    # the letter prefix — a wrong printed number, the failure that matters
    pdf = tmp_path / "r2_endash.pdf"
    make_unicode_lines_pdf(pdf, [[(72, 40, f"CONTINUED STATISTICAL TABLES S–{101 + k}"),
                                  (72, 200, f"body {k}")] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "letter" in m["reason"]
    assert printed(m) == [None] * 8


def test_dash_decorated_centered_folio_anchors(tmp_path):
    # r2-3c: "- 101 -" is a folio, but the trailing dash defeats the end
    # pattern and the leading one the start pattern, so the page offered no
    # candidate and a numbered document fell through to positional 1..8
    pdf = tmp_path / "r2_dashfolio.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body {k}"),
                          (300, 690, f"- {101 + k} -")] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 109))


def test_en_dash_decorated_centered_folio_anchors(tmp_path):
    # r2-3c: the same decoration as typeset, with en dashes
    pdf = tmp_path / "r2_dashfolio_en.pdf"
    make_unicode_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body {k}"),
                                  (300, 690, f"– {101 + k} –")] for k in range(8)])
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 109))


def test_letter_folio_veto_survives_one_ocr_miss(tmp_path):
    # r2-4: one page loses its "A64" head to OCR, so 7 letter pages faced 8
    # counter anchors and the veto's count prong failed — the work is still
    # letter-paginated and the counters must not number it 1..8
    pdf = tmp_path / "r2_ocr_miss.pdf"
    pages = []
    for k in range(8):
        lines = [(72, 200, f"body {k}"), (300, 690, f"Page {k + 1} of 8")]
        if k != 4:
            lines.insert(0, (72, 40, f"FEDERAL RESERVE BULLETIN A{61 + k}"))
        pages.append(lines)
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is False and "letter" in m["reason"]
    assert printed(m) == [None] * 8


def test_mid_volume_folios_outrun_a_bare_counter_sequence(tmp_path):
    # r2-1 boundary: a bare repository counter (no "of M") beside folios
    # matching a MID-VOLUME window is decoration, not a second edition —
    # three live maps (coffee, gilson-milhaupt, megginson) were refused
    # before the start-page gate
    pdf = tmp_path / "midvol.pdf"
    make_lines_pdf(pdf, [[(72, 30, str(i + 2)), (72, 200, f"body {i}"),
                          (300, 690, str(641 + i))] for i in range(8)])
    m = build_page_map(str(pdf), 641, 648)
    assert m["verified"] is True and m["reason"] == "ok"


def test_counter_like_window_still_refused_on_a_conflicting_run(tmp_path):
    # bare counters matching a 1-based window prove nothing when a coherent
    # second pagination exists (the r2-1 harm reached via bare stamps)
    pdf = tmp_path / "counterwin.pdf"
    make_lines_pdf(pdf, [[(72, 30, str(i + 1)), (72, 200, f"body {i}"),
                          (300, 690, str(101 + i))] for i in range(8)])
    m = build_page_map(str(pdf), 1, 8)
    assert m["verified"] is False and "conflicting folio run" in m["reason"]


# --- Lane-1 fix wave (2026-08-31): verifier relief + operator map hints ------
# Every relaxation here is evidence-preserving: none of them lets a page keep a
# printed number some anchor contradicts. The conflicting-run check, the
# letter-folio veto, the counter/folio gates and the mismatch==0 rule for real
# anchors are all untouched.


def test_footer_folio_just_above_the_band_cut_anchors(tmp_path):
    # live (bajuri, AAMJAF): an A4 journal with a deep bottom margin prints its
    # folio at 0.79 of the page height, above the 0.82 band cut, so a correct
    # 20-page map reported "insufficient anchors (found 0)". The LAST text
    # block on a page is a footer wherever the margin puts it, provided it is
    # short enough to be a folio line rather than body matter.
    pdf = tmp_path / "deep_margin.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 300, f"body {k}"),
                          (300, 570, str(75 + k))] for k in range(8)])
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(75, 83))


def test_a_long_trailing_block_is_not_read_as_a_footer_folio(tmp_path):
    # the guard on the widened footer: a footnote that runs to the foot of the
    # text block is body matter, and its trailing number is a citation year or
    # a note number, never a folio
    pdf = tmp_path / "deep_margin_note.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 300, f"body {k}"),
                          (72, 570, "17 See Coase, The Problem of Social Cost, "
                                    "3 J.L. & Econ. 1, 15 (1960)")]
                         for k in range(8)])
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is False and "insufficient anchors" in m["reason"]


def test_a_table_row_in_a_deep_margin_is_not_a_footer_folio(tmp_path):
    # live (bortolotti): a table's last row sits at 0.75 in a deep bottom
    # margin, short enough to pass for a folio line. It is not one line, and
    # reading its leading "3" as a folio cost the page carrying the real
    # folio 3 its anchor (the repeat filter deletes a value seen twice).
    pdf = tmp_path / "table_tail.pdf"
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), HEAD)
        p.insert_text((72, 300), f"body {k}")
        p.insert_textbox(fitz.Rect(60, 540, 560, 610),
                         "1 year  204  -6.22%  -0.28%  100  103\n"
                         "2 years  126  9.38%  -2.63%  61  64\n"
                         "3 years  126  0.85%  2.82%  64  61", fontsize=9)
    doc.save(str(pdf))
    m = build_book_page_map(str(pdf), positional_ok=True)
    # nothing anchors: no folio, and the table rows are not folio lines
    assert m["verified"] is True
    assert m["reason"] == "positional (unpaginated work, no folios)"


def test_opening_page_bibliographic_number_does_not_unverify(tmp_path):
    # live (fichtner): the opening page carries the masthead's own citation
    # ("298-326"), whose numbers describe the article rather than the page.
    # One mismatch there, against unanimous folios everywhere else, is the
    # masthead — not a broken offset.
    pdf = tmp_path / "opening_cite.pdf"
    pages = [[(72, 40, "Hidden power of the Big Three? 304"), (72, 200, "body 0")]]
    pages += [[(72, 40, str(298 + k)), (72, 200, f"body {k}")] for k in range(1, 8)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 298, 305)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(298, 306))


def test_opening_page_tolerance_needs_the_rest_unanimous(tmp_path):
    # a second mismatch anywhere else is a broken offset, not a masthead
    pdf = tmp_path / "opening_plus.pdf"
    pages = [[(72, 40, "Hidden power of the Big Three? 304"), (72, 200, "body 0")]]
    pages += [[(72, 40, str(298 + k)), (72, 200, f"body {k}")] for k in range(1, 7)]
    pages += [[(72, 40, "311"), (72, 200, "body 7")]]  # expected 305
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 298, 305)
    assert m["verified"] is False and "mismatch" in m["reason"]


def test_opening_page_tolerance_needs_enough_surviving_anchors(tmp_path):
    # two agreeing folios do not outvote a contradicted opening page: the
    # anchors-alone bar (3) is what the tolerance is measured against
    pdf = tmp_path / "opening_thin.pdf"
    pages = [[(72, 40, "Hidden power of the Big Three? 304"), (72, 200, "body 0")]]
    pages += [[(72, 40, str(298 + k)), (72, 200, f"body {k}")] for k in (1, 2)]
    pages += [[(72, 200, f"body {k}")] for k in range(3, 8)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 298, 305)
    assert m["verified"] is False and "mismatch" in m["reason"]


def test_a_mismatch_on_a_later_page_is_never_tolerated(tmp_path):
    # the tolerance is for the OPENING page only — a masthead sits on one page
    pdf = tmp_path / "late_mismatch.pdf"
    pages = [[(72, 40, str(298 + k)), (72, 200, f"body {k}")] for k in range(8)]
    pages[5] = [(72, 40, "304"), (72, 200, "body 5")]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 298, 305)
    assert m["verified"] is False and "mismatch" in m["reason"]


MARKER = "*   *   *   *   *   *"


def test_trailing_marker_page_is_not_mapped(tmp_path):
    # live (stout, hu-black): HeinOnline closes a scanned article with a
    # "* * * * * *" sheet. Mapping it invents a printed page the article does
    # not have (stout's map ran to 2024 for an article ending at 2023).
    pdf = tmp_path / "hein_marker.pdf"
    pages = [[(72, 40, str(2003 + k)), (72, 200, f"body {k}")] for k in range(8)]
    pages.append([(72, 300, MARKER)])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, None)
    assert m["verified"] is True
    assert printed(m) == list(range(2003, 2011))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(8))
    assert 8 not in m["no_text_pages"]  # the dropped sheet is nobody's OCR job


def test_trailing_marker_page_is_not_mapped_in_the_book_path(tmp_path):
    pdf = tmp_path / "hein_marker_book.pdf"
    pages = [[(72, 40, HEAD), (72, 200, f"body {k}"), (300, 690, str(101 + k))]
             for k in range(8)]
    pages.append([(72, 300, MARKER)])
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 109))


def test_a_mid_document_marker_page_is_kept(tmp_path):
    # only the TAIL is end matter: a decoration page inside the article is a
    # page of the article whose text the scan lost
    pdf = tmp_path / "mid_marker.pdf"
    pages = [[(72, 40, str(2003 + k)), (72, 200, f"body {k}")] for k in range(8)]
    pages[4] = [(72, 300, MARKER)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, None)
    assert printed(m) == list(range(2003, 2011))


def test_a_trailing_page_with_words_is_never_dropped(tmp_path):
    pdf = tmp_path / "tail_text.pdf"
    pages = [[(72, 40, str(2003 + k)), (72, 200, f"body {k}")] for k in range(8)]
    pages.append([(72, 300, "Appendix: data sources and construction")])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, None)
    assert printed(m) == list(range(2003, 2012))


# --- operator map hints -----------------------------------------------------


def test_cover_pages_hint_overrides_detection(tmp_path):
    # live (warnock-cleaver): a Fed IFDP opens with an unmarked series cover
    # and an unnumbered title page, which no marker detects; the operator
    # counts them and the folios then match unanimously
    pdf = tmp_path / "hint_cover.pdf"
    pages = [[(72, 300, "Board of Governors of the Federal Reserve System")],
             [(72, 300, "Financial Centers and the Geography of Capital Flows")]]
    pages += [[(72, 40, HEAD), (72, 200, f"body {k}"), (300, 690, str(1 + k))]
              for k in range(8)]
    make_lines_pdf(pdf, pages)
    plain = build_page_map(str(pdf), 1, 10)
    assert plain["verified"] is False
    m = build_page_map(str(pdf), 1, 10, hints={"cover_pages": 2})
    assert m["verified"] is True and m["cover_pages"] == 2
    assert printed(m) == list(range(1, 9))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(2, 10))


def test_cover_pages_hint_explains_a_span_the_metadata_overcounts(tmp_path):
    # the same live case: CrossRef's "pages 1-45" counts the IFDP's own cover
    # sheets, so the mapped span is short by exactly the hinted cover count —
    # an explained discrepancy, not a contradicted offset. Unanimous anchors
    # are still required, and a span off by anything else still fails.
    pdf = tmp_path / "hint_span.pdf"
    pages = [[(72, 300, "cover")], [(72, 300, "title page")]]
    pages += [[(72, 40, HEAD), (72, 200, f"body {k}"), (300, 690, str(1 + k))]
              for k in range(8)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 1, 10, hints={"cover_pages": 2})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 9))
    bad = build_page_map(str(pdf), 1, 12, hints={"cover_pages": 2})
    assert bad["verified"] is False and "span" in bad["reason"]


def test_cover_pages_hint_in_the_book_path(tmp_path):
    # live (bainbridge): an eScholarship deposit adds one cover sheet to a
    # working paper carrying no folios at all — positional after the cover
    pdf = tmp_path / "hint_cover_book.pdf"
    pages = [[(72, 300, "eScholarship.org Powered by the California Digital Library")]]
    pages += [[(72, 200, f"unnumbered body {k}")] for k in range(9)]
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True, hints={"cover_pages": 1})
    assert m["verified"] is True
    assert m["reason"] == "positional (unpaginated work, no folios)"
    assert printed(m) == list(range(1, 10))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(1, 10))


def test_cover_pages_hint_retires_the_stamp_distrust(tmp_path):
    # the positional fallback refuses a document carrying SSRN stamps past the
    # covers, because a stamp makes the DETECTED cover count untrustworthy. An
    # operator who has counted the front matter has answered that question, and
    # a footnote that merely cites an SSRN URL is not a stamp at all (live:
    # bainbridge's note 2 blocked the fallback for a 2025 eScholarship paper).
    pdf = tmp_path / "hint_stamp.pdf"
    pages = [[(72, 300, "eScholarship.org Powered by the California Digital Library")]]
    pages += [[(72, 200, f"unnumbered body {k}")] for k in range(9)]
    pages[2].append((72, 500, "2 See Bainbridge, available at https://ssrn.com/abstract=1"))
    make_lines_pdf(pdf, pages)
    assert build_book_page_map(str(pdf), positional_ok=True)["verified"] is False
    m = build_book_page_map(str(pdf), positional_ok=True, hints={"cover_pages": 1})
    assert m["verified"] is True
    assert printed(m) == list(range(1, 10))


def test_end_page_hint_supplies_the_span_check(tmp_path):
    # live (passador): a HeinOnline scan whose OCR left two folios standing,
    # both agreeing, none contradicting. Two anchors are below the
    # anchors-alone bar, but the operator-supplied end page puts the span
    # check back in play, which is the ordinary article standard.
    pdf = tmp_path / "hint_end.pdf"
    pages = [[(72, 200, f"body {k}")] for k in range(24)]
    pages[6] = [(72, 40, "13:2 (2019) The Woeful Inadequacy of Section 13(d) 285"),
                (72, 200, "body 6")]
    pages[7] = [(72, 40, "286 Virginia Law & Business Review 13:2 (2019)"),
                (72, 200, "body 7")]
    make_lines_pdf(pdf, pages)
    assert build_page_map(str(pdf), 279, None)["verified"] is False
    m = build_page_map(str(pdf), 279, None, hints={"end_page": 302})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(279, 303))


def test_end_page_hint_still_falsifiable(tmp_path):
    # the hint adds evidence; it does not excuse a contradicted offset
    pdf = tmp_path / "hint_end_bad.pdf"
    pages = [[(72, 200, f"body {k}")] for k in range(24)]
    pages[6] = [(72, 40, "290"), (72, 200, "body 6")]  # expected 285
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 279, None, hints={"end_page": 302})
    assert m["verified"] is False and "mismatch" in m["reason"]


def test_drop_trailing_marker_pages_false_keeps_the_sheet(tmp_path):
    pdf = tmp_path / "hint_keep.pdf"
    pages = [[(72, 40, str(2003 + k)), (72, 200, f"body {k}")] for k in range(8)]
    pages.append([(72, 300, MARKER)])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, None,
                       hints={"drop_trailing_marker_pages": False})
    assert printed(m) == list(range(2003, 2012))


def test_drop_trailing_marker_pages_true_drops_a_textless_tail(tmp_path):
    # a textless trailing page is left alone by default (it may be a real page
    # whose OCR failed); the operator who has looked at it can say otherwise
    pdf = tmp_path / "hint_blank.pdf"
    pages = [[(72, 40, str(2003 + k)), (72, 200, f"body {k}")] for k in range(8)]
    make_lines_pdf(pdf, pages)
    doc = fitz.open(str(pdf))
    doc.new_page(width=612, height=720)
    pdf2 = tmp_path / "hint_blank2.pdf"
    doc.save(str(pdf2))
    auto = build_page_map(str(pdf2), 2003, None)
    assert printed(auto) == list(range(2003, 2012)) and 8 in auto["no_text_pages"]
    m = build_page_map(str(pdf2), 2003, None,
                       hints={"drop_trailing_marker_pages": True})
    assert printed(m) == list(range(2003, 2011)) and 8 not in m["no_text_pages"]


def test_unknown_hint_key_is_refused(tmp_path):
    pdf = tmp_path / "hint_bad.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    with pytest.raises(ValueError) as e:
        build_page_map(str(pdf), 557, 561, hints={"cover_page": 1})
    assert "cover_page" in str(e.value)
    with pytest.raises(ValueError):
        build_book_page_map(str(pdf), hints={"positional": True})


def test_hint_value_types_are_checked(tmp_path):
    pdf = tmp_path / "hint_types.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    for bad in ({"cover_pages": "1"}, {"cover_pages": True}, {"cover_pages": -1},
                {"drop_trailing_marker_pages": "yes"}, {"end_page": 561.0}):
        with pytest.raises(ValueError):
            build_page_map(str(pdf), 557, 561, hints=bad)


def test_cover_pages_hint_past_the_end_is_refused(tmp_path):
    pdf = tmp_path / "hint_toobig.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    with pytest.raises(ValueError):
        build_page_map(str(pdf), 557, 561, hints={"cover_pages": 5})


def test_running_foot_volume_number_is_not_a_folio(tmp_path):
    # live (rose, stout): law review versos close with "[Vol. 87" and
    # "[Vol. 161: 2003" — a volume number and the article's own start page.
    # Read as folios they sit inside the metadata window and unverified two
    # correct maps with 21 and 3 "header anchor mismatches".
    pdf = tmp_path / "vol_foot.pdf"
    pages = []
    for k in range(8):
        if k % 2:
            pages.append([(72, 690, "NORTH CAROLINA LAW REVIEW [Vol. 87"),
                          (72, 200, f"body {k}")])
        else:
            pages.append([(72, 690, f"2008] {83 + k}"), (72, 200, f"body {k}")])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 83, 90)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(83, 91))


def test_running_foot_volume_and_start_page_is_not_a_folio(tmp_path):
    pdf = tmp_path / "vol_start_foot.pdf"
    pages = []
    for k in range(8):
        if k % 2:
            pages.append([(72, 690, "University of Pennsylvania Law Review "
                                    "[Vol. 161: 2003"), (72, 200, f"body {k}")])
        else:
            pages.append([(72, 690, f"2013] {2003 + k}"), (72, 200, f"body {k}")])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, 2010)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(2003, 2011))


# --- audit round 1 (2026-08-31): three material defects, fixed -------------

def test_a_short_deep_margin_footnote_is_not_a_footer_folio(tmp_path):
    # audit r1-M2: a one-line footnote fragment short enough to pass the
    # looks-like-a-folio test ("17 See Authority, at 75") sat as the LAST
    # block in a deep margin and became the sole anchor verifying a
    # wrong-version PDF as 75-82. The deep-margin exception now admits only
    # a BARE folio (the number alone, at most dash-decorated).
    pdf = tmp_path / "deep_note.pdf"
    pages = [[(72, 200, f"body of a same-length wrong version {k}")]
             for k in range(8)]
    pages[0].append((72, 570, "17 See Authority, at 75"))
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is False and "insufficient anchors" in m["reason"]


def test_a_dash_decorated_deep_margin_folio_still_anchors(tmp_path):
    # the bare-folio restriction keeps the decorated form ("- 76 -") that
    # centered folios come in, not only bajuri's undecorated digits
    pdf = tmp_path / "deep_dash.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 300, f"body {k}"),
                          (280, 570, f"- {75 + k} -")] for k in range(8)])
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(75, 83))


def test_cover_span_relief_is_signed(tmp_path):
    # audit r1-M1: the absolute-difference form of the cover-span relief also
    # forgave a PDF LONGER than the metadata span by the cover count,
    # verifying printed numbers past end_page that the work does not have.
    # Metadata 1-8 (span 8), two hinted covers, TEN content pages, the first
    # five carrying matching folios: the buggy form verified and mapped 9-10.
    pdf = tmp_path / "wrong_direction.pdf"
    pages = [[(72, 300, "Repository cover")], [(72, 300, "Title sheet")]]
    for k in range(10):
        lines = [(72, 200, f"content page {k + 1}")]
        if k < 5:
            lines.insert(0, (520, 40, str(k + 1)))
        pages.append(lines)
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 1, 8, hints={"cover_pages": 2})
    assert m["verified"] is False and "span" in m["reason"]


def test_unhinted_signature_is_byte_identical_to_prehint_form(tmp_path):
    # audit r1-M3: hashing the EMPTY hint dict appended a digest to every
    # unhinted signature, breaking byte-identity with the pre-hint form and
    # invalidating every cached map once. Unhinted works sign exactly as
    # they did before the hint slot existed.
    from pincite import stages
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 tiny")
    st = src.stat()
    v5 = f"{st.st_size}:{st.st_mtime_ns}:557:561"
    assert stages._src_sig(str(src), 557, 561) == v5
    assert stages._src_sig(str(src), 557, 561, {}) == v5
    hinted = stages._src_sig(str(src), 557, 561, {"cover_pages": 1})
    assert hinted.startswith(v5 + ":") and len(hinted) == len(v5) + 13
    assert hinted != stages._src_sig(str(src), 557, 561, {"cover_pages": 2})


def test_hint_preflight_refuses_before_any_map_is_written(tmp_path, monkeypatch):
    # audit r1-m4: artifact-dependent hint validation ran inside the build
    # loop, so a valid article EARLIER in the loop had its pages.json written
    # before a later work's case hint refused. Preflight now checks every
    # hinted, acquired work before the loop writes anything.
    import json
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import acquire as aq
    from pincite import stages
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    cfg = {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}
    art = tmp_path / "article.pdf"
    make_lines_pdf(art, [[(520, 40, "1"), (72, 200, "article body")]])
    opinion = tmp_path / "opinion.json"
    opinion.write_text(json.dumps({"content": "*557 text", "fmt": "text"}),
                       encoding="utf-8")
    (pdir / "works.json").write_text(json.dumps({
        "article-first": {"type": "article", "start_page": 1, "end_page": 1,
                          "legal_cite": None},
        "case-second": {"type": "case", "start_page": 557, "end_page": None,
                        "legal_cite": None}}), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "article-first": {"status": "oa", "pdf": str(art), "reason": None},
        "case-second": {"status": "case-web", "opinion": str(opinion),
                        "reason": None}}), encoding="utf-8")
    (pdir / "map_hints.json").write_text(
        json.dumps({"case-second": {"cover_pages": 1}}), encoding="utf-8")
    with pytest.raises(ValueError, match="mapped from an opinion"):
        stages.cmd_extract(cfg)
    assert not (aq.cache_dir("article-first") / "pages.json").exists()


# --- audit round 2 (2026-08-31): two material refinements, fixed -----------

def test_cover_one_inverse_is_not_masked_by_the_filler_relief(tmp_path):
    # audit r2-M1: with cover_pages=1 the inverted cover relationship
    # (content one page LONGER than the metadata span) coincides with the
    # generic +-1 filler-page relief, which resurrected the direction the
    # signed check refuses — verifying and mapping a page past end_page.
    pdf = tmp_path / "cover_one_inverse.pdf"
    pages = [[(72, 300, "Repository cover")]]
    for k in range(9):
        lines = [(72, 200, f"content page {k + 1}")]
        if k < 5:
            lines.insert(0, (520, 40, str(k + 1)))
        pages.append(lines)
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 1, 8, hints={"cover_pages": 1})
    assert m["verified"] is False and "span" in m["reason"]


def test_unhinted_filler_page_relief_survives(tmp_path):
    # the r2-M1 exclusion is scoped to hinted covers: the plain CrossRef
    # end-page-one-short case (no hint) still verifies on >=5 anchors
    pdf = tmp_path / "filler.pdf"
    pages = [[(72, 40, HEAD), (72, 200, f"body {k}"), (300, 690, str(75 + k))]
             for k in range(8)]
    pages.append([(72, 300, "colophon and printer information leaf")])
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is True


def test_a_single_deep_margin_number_cannot_verify_alone(tmp_path):
    # audit r2-M2: any standalone deep-margin number (a bare year, a stray
    # figure) can coincide with the expected opening page, and with an exact
    # metadata span one such anchor verified a wrong-version PDF. Deep-relief
    # anchors carry a map alone only as a run of three or more.
    pdf = tmp_path / "deep_year.pdf"
    pages = [[(72, 200, f"body of a same-length wrong version {k}")]
             for k in range(8)]
    pages[0].append((72, 570, "2003"))
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, 2010)
    assert m["verified"] is False and "deep-margin" in m["reason"]


def test_two_deep_margin_anchors_are_still_not_enough(tmp_path):
    pdf = tmp_path / "deep_two.pdf"
    pages = [[(72, 200, f"body {k}")] for k in range(8)]
    pages[0].append((72, 570, "2003"))
    pages[3].append((72, 570, "2006"))
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 2003, 2010)
    assert m["verified"] is False and "deep-margin" in m["reason"]


def test_an_in_band_anchor_corroborates_deep_margin_anchors(tmp_path):
    # one ordinary header-band folio agreeing with the model lets deep
    # anchors count normally
    pdf = tmp_path / "deep_corroborated.pdf"
    pages = [[(72, 200, f"body {k}")] for k in range(8)]
    pages[0].append((520, 40, "75"))          # in-band folio
    pages[1].append((72, 570, "76"))          # deep-margin folio
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 75, 82)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(75, 83))


def test_preflight_refuses_a_cover_hint_on_an_unreadable_pdf(tmp_path, monkeypatch):
    # audit r2-m1: swallowing the open failure let earlier works' maps be
    # written before the corrupt hinted PDF failed loudly in the build loop
    import json
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import acquire as aq
    from pincite import stages
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    cfg = {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}
    art = tmp_path / "article.pdf"
    make_lines_pdf(art, [[(520, 40, "1"), (72, 200, "article body")]])
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 not really a pdf")
    (pdir / "works.json").write_text(json.dumps({
        "article-first": {"type": "article", "start_page": 1, "end_page": 1,
                          "legal_cite": None},
        "bad-second": {"type": "article", "start_page": 9, "end_page": 16,
                       "legal_cite": None}}), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "article-first": {"status": "oa", "pdf": str(art), "reason": None},
        "bad-second": {"status": "manual", "pdf": str(bad), "reason": None}}),
        encoding="utf-8")
    (pdir / "map_hints.json").write_text(
        json.dumps({"bad-second": {"cover_pages": 1}}), encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        stages.cmd_extract(cfg)
    assert not (aq.cache_dir("article-first") / "pages.json").exists()


# --- audit round 3 (2026-08-31): provenance order-independence -------------

def test_dual_source_anchor_is_never_deep_whatever_the_block_order(tmp_path):
    # audit r3-M1: capturing deep provenance as a per-block delta baked
    # extraction order in — the same page verified or failed depending on
    # whether the in-band or the deep block came first in the content stream.
    # Deep-ONLY provenance is now computed over the whole page scan.
    for order in ("band_first", "deep_first"):
        pdf = tmp_path / f"dual_{order}.pdf"
        doc = fitz.open()
        p = doc.new_page(width=612, height=720)
        if order == "band_first":
            p.insert_text((520, 40), "75")    # in-band folio
            p.insert_text((72, 200), "body 0")
            p.insert_text((300, 570), "75")   # deep bare duplicate
        else:
            p.insert_text((300, 570), "75")
            p.insert_text((72, 200), "body 0")
            p.insert_text((520, 40), "75")
        for k in range(1, 8):
            q = doc.new_page(width=612, height=720)
            q.insert_text((72, 200), f"body {k}")
        doc.save(str(pdf))
        m = build_page_map(str(pdf), 75, 82)
        assert m["verified"] is True, (order, m["reason"])
        assert printed(m) == list(range(75, 83))


def test_preflight_refuses_any_hint_on_an_unreadable_pdf(tmp_path, monkeypatch):
    # audit r3-m1: the unreadable-PDF preflight ran only for cover hints; an
    # end_page-only hinted corrupt PDF wrote the preceding map before failing
    # raw in the build loop. Preflight now opens EVERY hinted PDF.
    import json
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    from pincite import acquire as aq
    from pincite import stages
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    cfg = {"output_tex": str(tmp_path / "ms.tex"), "citation_style": "bluebook"}
    art = tmp_path / "article.pdf"
    make_lines_pdf(art, [[(520, 40, "1"), (72, 200, "article body")]])
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 not really a pdf")
    (pdir / "works.json").write_text(json.dumps({
        "article-first": {"type": "article", "start_page": 1, "end_page": 1,
                          "legal_cite": None},
        "bad-second": {"type": "article", "start_page": 9, "end_page": None,
                       "legal_cite": None}}), encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "article-first": {"status": "oa", "pdf": str(art), "reason": None},
        "bad-second": {"status": "manual", "pdf": str(bad), "reason": None}}),
        encoding="utf-8")
    (pdir / "map_hints.json").write_text(
        json.dumps({"bad-second": {"end_page": 16}}), encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        stages.cmd_extract(cfg)
    assert not (aq.cache_dir("article-first") / "pages.json").exists()


def test_wrapped_long_head_keeps_its_early_candidates(tmp_path):
    # regression from the r3-M1 refactor (v9, same evening): the multi-line
    # length skip was a `continue` that bypassed the provenance join,
    # silently dropping candidates collected before it — wrapped Fed. Reg.
    # heads, page-of counters, decorated folios. Three live maps moved,
    # caught by the v8->v9 acceptance diff, not by the suite; this pins it.
    from pincite import page_map as pm
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    p.insert_textbox(fitz.Rect(60, 20, 550, 90),
                     "26185 Federal Register / Vol. 90, No. 117 / Friday, "
                     "June 20, 2025 / Presidential Documents and more text "
                     "so the running head wraps onto a second line",
                     fontsize=11)
    p.insert_text((72, 300), "body of the page")
    cands, _letter, _page_of, _deep = pm._band_candidates(doc[0])
    assert 26185 in cands


def test_a_wrapped_top_head_yields_its_last_line_folio(tmp_path):
    # live (five JFE PDFs, 2026-09-01): Elsevier's running head wraps to two
    # lines and exceeds the head-length cut, so the multi-line gate hid the
    # folio that ends its LAST line ("... 88 (2008) 499-533 500"). The last
    # line alone is scanned, TOP band only (r2-3a's numeric sibling).
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 400, 80),
                         'M.A. Ferreira, P. Matos / Journal of Financial '
                         'Economics 88 (2008) 500-507 %d' % (500 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'jfe_head.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 500, 507)
    assert m['verified'] is True and m['reason'] == 'ok'
    assert printed(m) == list(range(500, 508))


def test_a_long_two_line_block_in_the_body_still_hides_its_numbers(tmp_path):
    # the last-line scan is TOP band only: a two-line body block ending in a
    # number (a table continuation, a dense footnote) stays excluded, which
    # is the bortolotti protection the multi-line gate exists for
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), HEAD)
        p.insert_textbox(fitz.Rect(60, 300, 560, 360),
                         'a very long body passage that wraps onto a second '
                         'line and inconveniently ends with the number %d'
                         % (75 + k), fontsize=11)
    pdf = tmp_path / 'body_tail_num.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 75, 82)
    assert m['verified'] is False


def test_an_old_elsevier_verso_head_leads_with_its_folio(tmp_path):
    # live (dahlquist-robertsson, JFE 2001): the wrapped verso head LEADS
    # with the folio and encodes the en-dash as "}" ("414 M. Dahlquist,
    # G. Robertsson / Journal of Financial Economics 59 (2001) 413 } 440")
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 400, 80),
                         '%d M. Dahlquist, G. Robertsson / Journal of '
                         'Financial Economics 59 (2001) 414 } 421' % (414 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'jfe_old_verso.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 414, 421)
    assert m['verified'] is True and m['reason'] == 'ok'
    assert printed(m) == list(range(414, 422))


def test_a_wrapped_top_block_without_the_head_signature_stays_silent(tmp_path):
    # the v10->v11 regression class: a wrapped top-band TITLE ending (or
    # starting) with a number must contribute nothing — the branch fires
    # only on the Elsevier signature (slash + the article's own range)
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 400, 80),
                         '2019 Annual Survey of Institutional Ownership and '
                         'Corporate Control in Section %d' % (75 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'wrapped_title.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 75, 82)
    assert m['verified'] is False


def test_a_head_whose_folio_wraps_onto_its_own_line_anchors(tmp_path):
    # the ACTUAL live split (ferreira-matos): line 0 is the whole head
    # ending with the article's range, line 1 is the bare folio
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 560, 80),
                         'M.A. Ferreira, P. Matos / Journal of Financial '
                         'Economics 88 (2008) 500-507\n%d' % (500 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'jfe_split_folio.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 500, 507)
    assert m['verified'] is True and m['reason'] == 'ok'
    assert printed(m) == list(range(500, 508))


def test_the_head_branch_requires_the_articles_own_range(tmp_path):
    # audit jfehead r1-M1: "and/or" plus a title-embedded range satisfied
    # the looser gate, and the leading bibliography number was read as a
    # folio, silently verifying a wrong map. The branch now requires the
    # block's range to EQUAL the metadata range.
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 400, 80),
                         '%d J. Smith and/or A. Jones, Corporate Law '
                         '1990-2000 https://example.org/archive' % (12 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'andor_head.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 12, 19)
    assert m['verified'] is False


def test_a_range_split_at_its_dash_is_not_a_bare_folio(tmp_path):
    # audit jfehead r1-m1: "...499-" / "533" made 533 a candidate on every
    # page (34 loud mismatches). A bare last line completing a range begun
    # on the line above is the range's end, never a folio.
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 560, 80),
                         'M.A. Ferreira, P. Matos / Journal of Financial '
                         'Economics 88 (2008) 499-\n533', fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'split_range.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 499, 533)
    assert 'mismatch' not in m['reason']


def test_an_and_or_slash_is_not_the_head_separator(tmp_path):
    # audit jfehead r2-M1: "and/or" plus a bibliography range that EQUALS
    # the metadata range satisfied the bare-slash gate and the leading
    # bibliography number verified silently. The slash must carry the
    # running-head separator form " / ".
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_textbox(fitz.Rect(60, 30, 400, 80),
                         '%d J. Smith and/or A. Jones, Corporate Law '
                         '12-19 https://example.org/archive' % (12 + k),
                         fontsize=11)
        p.insert_text((72, 300), 'body %d' % k)
    pdf = tmp_path / 'andor_equal_range.pdf'
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 12, 19)
    assert m['verified'] is False


# --- round 13 (2026-09-02): cover sheets, duplicate folio series, wrong
# --- versions, article numbers ----------------------------------------------

FILLER = ("The corporation is a nexus of contracts among the participants in "
          "the enterprise, and the terms on which they deal are the subject "
          "of the chapter that follows. ")


def long_body(page, chars=2000):
    """Body prose long enough that the page can never read as a cover sheet.

    Sits between the margin bands, so it offers no page-number candidate.
    """
    page.insert_textbox(fitz.Rect(50, 150, 570, 570), (FILLER * 40)[:chars],
                        fontsize=5)


def sheet(page, text):
    page.insert_textbox(fitz.Rect(50, 80, 570, 500), text, fontsize=8)


TANDF_SHEET = (
    "Business History\n"
    "ISSN: 0007-6791 (Print) Journal homepage: www.tandfonline.com/fbsh20\n"
    "International business, multinational enterprises and nationality of "
    "the company: a constructive review of literature\n"
    "To cite this article: Alfred Reckendrees, Boris Gehlen & Christian Marx "
    "(2022) International business, Business History, 64:9, 1567-1599\n"
    "Full Terms & Conditions of access and use can be found at\n"
    "https://www.tandfonline.com/action/journalInformation?journalCode=fbsh20")

REPOSITORY_SHEET = (
    "University of Miami Law Review\n"
    "Volume 80 Number 3 Article 6\n"
    "Contractualizing Corporate Governance\n"
    "Jonathan C. Lipson, Temple University-Beasley School of Law\n"
    "Recommended Citation\n"
    "Jonathan C. Lipson & Eli Alexander Evans, Contractualizing Corporate "
    "Governance, 80 U. Mia. L. Rev. 613 (2026).\n"
    "Available at: https://repository.law.miami.edu/umlr/vol80/iss3/6\n"
    "This Article is brought to you for free and open access by the Journals "
    "at University of Miami School of Law Institutional Repository.")

DEPOSIT_SHEET = (
    "LBS Research Online\n"
    "L Fonseca, K Nikalexi and E Papaioannou\n"
    "The globalization of corporate control\n"
    "This version is available in the LBS Research Online repository:\n"
    "https://lbsresearch.london.edu/id/eprint/3686/\n"
    "Users may download and/or print one copy of any article(s) in LBS "
    "Research Online for purposes of research and/or private study.")

IFDP_SHEET = (
    "Board of Governors of the Federal Reserve System\n"
    "International Finance Discussion Papers\n"
    "Number 1113\n"
    "August 2014\n"
    "Estimating U.S. Cross-Border Securities Positions\n"
    "NOTE: International Finance Discussion Papers are preliminary materials "
    "circulated to stimulate discussion and critical comment.\n"
    "This paper can be downloaded without charge from the Social Science "
    "Research Network electronic library at www.ssrn.com.")

HEIN_SHEET = (
    "heinonline.com | support@heinonline.com\n"
    "CITATIONS:\n"
    "Bluebook 22nd ed.\n"
    "Lucian A. Bebchuk & Roberto Tallarita, The Illusory Promise of "
    "Stakeholder Governance, 106 CORNELL L. REV. 91 (2020).\n"
    "Date Downloaded: Sun Aug 30 06:34:00 2026\n"
    "Terms, Conditions & Use of PDF Document:\n"
    "Please note, citations are provided as a general guideline.")

ECGI_SHEET = (
    "Finance Working Paper N 521/2017\n"
    "August 2017\n"
    "Oliver Hart, Harvard University, NBER and ECGI\n"
    "Luigi Zingales, University of Chicago, NBER, CEPR and ECGI\n"
    "This paper can be downloaded without charge from:\n"
    "http://ssrn.com/abstract_id=3004794\n"
    "www.ecgi.org/wp")

REPRINT_SHEET = (
    "taxnotes federal\n"
    "Volume 183, Number 1, April 1, 2024\n"
    "Who's Left to Tax? Grappling With A Dwindling Shareholder Tax Base\n"
    "by Steven M. Rosenthal and Livia Mucciolo\n"
    "Reprinted from Tax Notes Federal, April 1, 2024, p. 91")


def make_deposit_pdf(path, front, folios, first_folio, stamp=None,
                     body_chars=2000):
    """`front` cover/front-matter page texts, then one long page per folio.

    A folio of None prints no page number, which is how an unnumbered front
    leaf behaves once it is past the cover sheets.
    """
    doc = fitz.open()
    for text in front:
        p = doc.new_page(width=612, height=720)
        sheet(p, text)
        if stamp:
            p.insert_text((100, 706), stamp)
    for k in range(folios):
        p = doc.new_page(width=612, height=720)
        if first_folio is not None:
            p.insert_text((520, 40), str(first_folio + k))
        long_body(p, body_chars)
        if stamp:
            p.insert_text((100, 706), stamp)
    doc.save(str(path))
    return doc.page_count


def test_a_download_cover_sheet_is_counted_and_the_folios_then_match(tmp_path):
    # live (reckendrees): a Taylor & Francis download sheet, recognisable by
    # its "To cite this article" / "Full Terms & Conditions" boilerplate
    pdf = tmp_path / "tandf.pdf"
    make_deposit_pdf(pdf, [TANDF_SHEET], 8, 1567)
    m = build_page_map(str(pdf), 1567, 1574)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(1567, 1575))


def test_an_institutional_repository_sheet_is_counted(tmp_path):
    # live (lipson-evans): a bepress deposit sheet — "Recommended Citation"
    # and "brought to you for free and open access"
    pdf = tmp_path / "repo.pdf"
    make_deposit_pdf(pdf, [REPOSITORY_SHEET], 8, 613)
    m = build_page_map(str(pdf), 613, 620)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(613, 621))


def test_a_publisher_deposit_sheet_is_counted(tmp_path):
    # live (fonseca): "Users may download and/or print one copy ..."
    pdf = tmp_path / "lbs.pdf"
    make_deposit_pdf(pdf, [DEPOSIT_SHEET], 8, 1)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(1, 9))


def test_a_reprint_slug_survives_a_document_wide_ssrn_stamp(tmp_path):
    # live (rosenthal-mucciolo): a Tax Notes reprint sheet in front of an
    # article whose EVERY page carries the SSRN stamp. The stamp marks no page
    # a cover — it is on all of them — but the reprint slug marks the one that
    # is, and the whole-document guard used to zero the count instead.
    pdf = tmp_path / "reprint.pdf"
    make_deposit_pdf(pdf, [REPRINT_SHEET], 8, 91, stamp=STAMP)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(91, 99))


def test_a_stamped_preprints_short_leading_pages_are_not_cover_sheets(tmp_path):
    # the guard on the rule above (live: heemskerk-veldman): the same stamp on
    # every page, and the paper's own title and abstract leaves are SHORT. They
    # are its folios 1 and 2, not slip sheets, because the only marker they
    # carry is the one the whole document carries.
    pdf = tmp_path / "stamped_short.pdf"
    doc = fitz.open()
    for k in range(10):
        p = doc.new_page(width=612, height=720)
        p.insert_text((520, 40), str(k + 1))
        long_body(p, 300 if k < 2 else 2000)
        p.insert_text((100, 706), STAMP)
    doc.save(str(pdf))
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 11))


def test_a_series_name_in_every_running_head_is_not_a_cover_sheet(tmp_path):
    # live (okafor): every page names the research-paper series, so the series
    # name cannot tell a front sheet from a page of the work
    pdf = tmp_path / "series_head.pdf"
    doc = fitz.open()
    for k in range(10):
        p = doc.new_page(width=612, height=720)
        p.insert_text((520, 40), str(k + 1))
        long_body(p, 300 if k == 0 else 2000)
        p.insert_text((60, 300), "Law and Economics Research Paper Series")
    doc.save(str(pdf))
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 11))


def test_a_body_page_citing_an_ssrn_url_is_not_a_second_cover_sheet(tmp_path):
    # live (bebchuk-tallarita): ONE HeinOnline sheet, and an author note on the
    # article's first page citing an SSRN abstract URL. Counted as a second
    # cover, the note cost the article its opening folio 91.
    pdf = tmp_path / "hein_note.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, HEIN_SHEET)
    for k in range(8):
        q = doc.new_page(width=612, height=720)
        q.insert_text((520, 40), str(91 + k))
        long_body(q)
        if k == 0:
            q.insert_text((60, 600), "Presentation slides summarizing this "
                                     "Article are at https://papers.ssrn.com/"
                                     "abstract=3581299.")
    doc.save(str(pdf))
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(91, 99))


def test_an_unnumbered_leaf_behind_a_series_cover_is_front_matter(tmp_path):
    # live (bertaut-judson): a Fed IFDP cover sheet, then the paper's own
    # unnumbered title-and-abstract leaf, and only then folio 1. No text rule
    # can read that leaf — it carries the paper's own abstract — so the FOLIO
    # SERIES says where the work starts.
    pdf = tmp_path / "ifdp.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, IFDP_SHEET)
    q = doc.new_page(width=612, height=720)
    long_body(q)                                  # title + abstract, no folio
    for k in range(8):
        r = doc.new_page(width=612, height=720)
        r.insert_text((72, 30), f"Page {k + 1} of 8")
        long_body(r)
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 1, 8)
    assert m["verified"] is True and m["cover_pages"] == 2
    assert printed(m) == list(range(1, 9))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(2, 10))


def test_an_unnumbered_opening_page_of_the_work_is_not_front_matter(tmp_path):
    # the guard: an ordinary article behind one cover sheet whose own opening
    # page simply prints no folio. Its next page carries start_page + 1, not
    # start_page, so nothing is skipped and the opening page keeps its number.
    pdf = tmp_path / "no_opening_folio.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, TANDF_SHEET)
    for k in range(8):
        q = doc.new_page(width=612, height=720)
        if k:
            q.insert_text((520, 40), str(k + 1))
        long_body(q)
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 1, 8)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(1, 9))


# --- duplicate folio series --------------------------------------------------


def make_two_series_pdf(path, main, appendix_start, appendix):
    """`main` folios 1..main, then `appendix` folios from `appendix_start`."""
    doc = fitz.open()
    for k in range(main):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), HEAD)
        p.insert_text((72, 200), f"body of the work, page {k}")
        p.insert_text((300, 690), str(k + 1))
    for k in range(appendix):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), "FORM INSTRUCTIONS")
        p.insert_text((72, 200), f"reprinted booklet page {k}")
        p.insert_text((300, 690), str(appendix_start + k))
    doc.save(str(path))


def test_a_reproduced_appendix_needs_evidence_of_which_series_is_the_work(tmp_path):
    # live (the Treasury report folio'd 1-42 whose Appendix C reprints a form
    # booklet folio'd 4-37, and Lewellen's appendix restarting at 0): every
    # folio in the overlap was seen twice, the repeat filter deleted it as
    # boilerplate, and a 154-page report mapped five pages. A value repeated
    # inside its own linear run is a second pagination, not boilerplate — but
    # WHICH pagination is the work's is not something the folios can answer
    # (r13-M4), so unaided the map is refused rather than guessed.
    pdf = tmp_path / "two_series.pdf"
    make_two_series_pdf(pdf, 12, 1, 18)           # 1-12, then 1-18
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert "overlapping folio series" in m["reason"]
    assert "trailing_pages" in m["reason"] and "end_page" in m["reason"]
    assert printed(m) == [None] * 30


def test_the_trailing_hint_settles_a_reproduced_appendix(tmp_path):
    # the operator route out of the refusal above: naming the reproduced
    # pages removes them before any anchor is read, and the work's own folios
    # then carry the map with nothing to be ambiguous about
    pdf = tmp_path / "two_series_hinted.pdf"
    make_two_series_pdf(pdf, 12, 1, 18)           # 1-12, then 1-18
    m = build_book_page_map(str(pdf), hints={"trailing_pages": 18})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 13))


def test_an_end_page_settles_which_overlapping_series_is_the_work(tmp_path):
    # the other route: a cited last page names the work's series directly —
    # the run that ENDS on it is the work — and the reproduction goes None
    # whole rather than donating its non-colliding tail to the map
    pdf = tmp_path / "two_series_endpage.pdf"
    make_two_series_pdf(pdf, 12, 8, 10)           # 1-12, then 8-17
    m = build_book_page_map(str(pdf), hints={"end_page": 12})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 13)) + [None] * 10


def test_an_end_page_naming_neither_series_settles_nothing(tmp_path):
    # and it has to name a series END, not merely fall inside one: an end page
    # no run finishes on is evidence about neither, so the refusal stands
    pdf = tmp_path / "two_series_bad_endpage.pdf"
    make_two_series_pdf(pdf, 12, 8, 10)           # 1-12, then 8-17
    m = build_book_page_map(str(pdf), hints={"end_page": 10})
    assert m["verified"] is False
    assert "overlapping folio series" in m["reason"]


def test_disjoint_folio_series_are_owned_by_the_dominant_one(tmp_path):
    # r13r2-M3 narrowed this. Disjoint value ranges mean no page of either
    # series can take a number the other's page also claims, so the map is not
    # REFUSED — but they do not make the second series the work's pagination
    # either, and numbering it invents pincites the work never printed. The
    # work is the dominant series; its neighbour numbers nothing.
    pdf = tmp_path / "two_series_disjoint.pdf"
    make_two_series_pdf(pdf, 12, 40, 8)           # 1-12, then 40-47
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 13)) + [None] * 8


def test_a_value_repeated_off_its_run_is_still_boilerplate(tmp_path):
    # the discipline the restoration keeps: repetition alone restores nothing.
    # A volume number on two pages proposes a different offset on each, so it
    # anchors neither, and a document carrying only such numbers is unnumbered.
    pdf = tmp_path / "repeat_off_run.pdf"
    pages = [[(72, 200, f"unnumbered body {k}")] for k in range(10)]
    pages[3].append((72, 40, "NORTH CAROLINA LAW REVIEW 87"))
    pages[7].append((72, 40, "NORTH CAROLINA LAW REVIEW 87"))
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf), positional_ok=True)
    assert m["verified"] is True
    assert m["reason"] == "positional (unpaginated work, no folios)"
    assert printed(m) == list(range(1, 11))


def test_a_unique_folio_outranks_a_repeated_table_series(tmp_path):
    # live (dlugosz, also-bertaut): "Table 1".."Table 5" runs down consecutive
    # pages twice, so those numbers are both repeated AND linear. The folio is
    # unique and equally corroborated, and it is what the page anchors on.
    pdf = tmp_path / "table_series.pdf"
    pages = []
    for k in range(10):
        pages.append([(72, 40, str(101 + k)), (72, 200, f"body {k}"),
                      (72, 690, f"Table {k % 5 + 1}")])
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 111))


# --- the trailing_pages hint -------------------------------------------------


def test_trailing_pages_hint_drops_a_reproduced_appendix(tmp_path):
    pdf = tmp_path / "trailing_article.pdf"
    make_two_series_pdf(pdf, 8, 3, 6)
    plain = build_page_map(str(pdf), 1, 8)
    assert plain["verified"] is False and "span" in plain["reason"]
    m = build_page_map(str(pdf), 1, 8, hints={"trailing_pages": 6})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 9))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(8))


def test_trailing_pages_hint_in_the_book_path(tmp_path):
    pdf = tmp_path / "trailing_book.pdf"
    make_two_series_pdf(pdf, 12, 4, 10)
    m = build_book_page_map(str(pdf), hints={"trailing_pages": 10})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 13))
    assert [p["pdf_page"] for p in m["pages"]] == list(range(12))


def test_trailing_pages_hint_composes_with_the_cover_hint(tmp_path):
    pdf = tmp_path / "trailing_both.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    p.insert_text((72, 300), "Repository cover")
    doc.save(str(pdf))
    body = tmp_path / "trailing_both_body.pdf"
    make_two_series_pdf(body, 8, 3, 4)
    out = fitz.open(str(pdf))
    out.insert_pdf(fitz.open(str(body)))
    both = tmp_path / "trailing_both_all.pdf"
    out.save(str(both))
    m = build_page_map(str(both), 1, 8,
                       hints={"cover_pages": 1, "trailing_pages": 4})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 9))


def test_trailing_pages_hint_value_types_are_checked(tmp_path):
    pdf = tmp_path / "trailing_types.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    for bad in ({"trailing_pages": True}, {"trailing_pages": -1},
                {"trailing_pages": "2"}, {"trailing_pages": 2.0}):
        with pytest.raises(ValueError):
            build_page_map(str(pdf), 557, 561, hints=bad)
        with pytest.raises(ValueError):
            build_book_page_map(str(pdf), hints=bad)


def test_trailing_pages_hint_leaving_no_pages_is_refused(tmp_path):
    pdf = tmp_path / "trailing_toobig.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    with pytest.raises(ValueError):
        build_page_map(str(pdf), 557, 561, hints={"trailing_pages": 5})
    with pytest.raises(ValueError):
        build_book_page_map(str(pdf), hints={"trailing_pages": 5})
    with pytest.raises(ValueError):
        build_page_map(str(pdf), 557, 561,
                       hints={"cover_pages": 3, "trailing_pages": 2})


# --- wrong-version diagnosis -------------------------------------------------


def test_an_ssrn_preprint_cited_to_the_published_printing_says_so(tmp_path):
    # live (steuer): an SSRN preprint self-numbered 1-12 against a cite of
    # 91-102. The verdict is unchanged — still unverified — but "span length
    # 12 != 12" and a pile of header mismatches told the operator nothing
    # about what to do, which is to acquire the published printing.
    pdf = tmp_path / "preprint.pdf"
    pages = [[(520, 40, str(k + 1)), (72, 200, f"body {k}"), (100, 706, STAMP)]
             for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 91, 102)
    assert m["verified"] is False
    assert m["version_mismatch"] == {"artifact_folios": [1, 12], "marker": "ssrn"}
    assert m["reason"].startswith("artifact self-numbers 1-12 (SSRN preprint) "
                                  "but the cite runs 91-102: wrong version")
    assert "acquire the cited printing" in m["reason"]


def test_a_series_working_paper_cited_to_the_journal_says_so(tmp_path):
    # live (hart-zingales, dasgupta): an ECGI working paper self-numbered from
    # 1 behind its series cover, cited to the journal's folios
    pdf = tmp_path / "ecgi.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, ECGI_SHEET)
    for k in range(10):
        q = doc.new_page(width=612, height=720)
        q.insert_text((520, 40), str(k + 1))
        long_body(q)
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 247, 256)
    assert m["verified"] is False
    assert m["version_mismatch"] == {"artifact_folios": [1, 10], "marker": "ecgi"}
    assert "self-numbers 1-10 (ECGI working paper)" in m["reason"]
    assert "the cite runs 247-256" in m["reason"]


def test_a_wrong_version_reason_keeps_the_mechanical_detail(tmp_path):
    pdf = tmp_path / "preprint_span.pdf"
    pages = [[(520, 40, str(k + 1)), (72, 200, f"body {k}"), (100, 706, STAMP)]
             for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 91, 110)          # span 20 against 12 pages
    assert m["verified"] is False
    assert "wrong version" in m["reason"] and "span length 12 != 20" in m["reason"]


def test_a_self_numbered_artifact_with_no_preprint_marker_is_not_diagnosed(tmp_path):
    # the discipline: a scan of the RIGHT article whose OCR dropped its folios
    # must not be reported as a wrong version. Only an artifact that
    # self-identifies as a preprint or a series paper earns the diagnosis.
    pdf = tmp_path / "no_marker.pdf"
    pages = [[(520, 40, str(k + 1)), (72, 200, f"body {k}")] for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 91, 102)
    assert m["verified"] is False and m["version_mismatch"] is None
    assert "wrong version" not in m["reason"]


def test_a_verified_map_reports_no_version_mismatch(tmp_path):
    pdf = tmp_path / "vm_none.pdf"
    pages = [[(520, 40, str(91 + k)), (72, 200, f"body {k}"), (100, 706, STAMP)]
             for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 91, 102)
    assert m["verified"] is True and m["version_mismatch"] is None


# --- article numbers ---------------------------------------------------------


def test_an_article_number_start_page_falls_back_to_the_folio_map(tmp_path):
    # live (fonseca): CrossRef reports Elsevier's ARTICLE NUMBER 103754 in the
    # start-page slot for a paper whose folios run 1-10. An anchor window there
    # can never close over a folio, so the folios have to supply the offset.
    pdf = tmp_path / "article_number.pdf"
    make_lines_pdf(pdf, [[(520, 40, str(k + 1)), (72, 200, f"body {k}")]
                         for k in range(10)])
    m = build_page_map(str(pdf), 103754, None)
    assert m["article_number"] == 103754 and m["start_page"] is None
    assert m["verified"] is True and printed(m) == list(range(1, 11))


def test_an_article_number_still_honours_the_cover_count(tmp_path):
    pdf = tmp_path / "article_number_cover.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, DEPOSIT_SHEET)
    for k in range(10):
        q = doc.new_page(width=612, height=720)
        q.insert_text((520, 40), str(k + 1))
        long_body(q)
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 103754, None)
    assert m["verified"] is True and m["cover_pages"] == 1
    assert m["article_number"] == 103754 and printed(m) == list(range(1, 11))


def test_an_ordinary_start_page_is_not_read_as_an_article_number(tmp_path):
    pdf = tmp_path / "ordinary_start.pdf"
    make_pdf(pdf, [(557 + i, f"p{i}") for i in range(5)])
    m = build_page_map(str(pdf), 557, 561)
    assert m["verified"] is True and m["article_number"] is None
    assert m["start_page"] == 557
    # an ordinary folio never raises the question, so there is nothing to say
    assert m["article_number_evidence"] is None


def test_six_digit_consecutive_folios_map_as_an_ordinary_article(tmp_path):
    # the defect this branch was reworked for (Codex audit, 2026-09-02): IEEE
    # Access is CONSECUTIVELY paginated and its folios reach six digits
    # (8 IEEE Access 126951-126964 (2020)). A size threshold on the start page
    # filed such an article as article-NUMBERED and suppressed its real folios.
    pdf = tmp_path / "ieee_access.pdf"
    make_lines_pdf(pdf, [[(72, 40, "H. AUTHOR et al.: DEEP LEARNING SURVEY"),
                          (520, 40, str(126951 + k)),
                          (72, 200, f"body of page {k}")]
                         for k in range(14)])
    m = build_page_map(str(pdf), 126951, 126964)
    assert m["verified"] is True and m["article_number"] is None
    assert m["start_page"] == 126951
    assert printed(m) == list(range(126951, 126965))
    assert m["article_number_evidence"] == ("anchored map verified with "
                                            "six-digit folios")


def test_the_anchored_probe_keeps_every_gate(tmp_path):
    # the widened ceiling widens NOTHING else. Six-digit heads that contradict
    # the cited window fail the header-anchor gate exactly as five-digit ones
    # do, so the map is refused.
    #
    # r13r2-M1 changed what happens NEXT. The failure used to fall through to
    # the folio-driven map, which read a six-digit-foliated artifact as
    # unnumbered, verified positional pages 1-14 over folios 126951-126964 and
    # settled 126951 as an article number — so a quote on PDF page 5 cited
    # "126951, at 5" instead of 126955, off by a whole pagination. One
    # mis-OCR'd running head is not evidence that a consecutively paginated
    # journal has no pages, so the anchored failure now stands as it is.
    pdf = tmp_path / "ieee_off_by_one.pdf"
    rows = [[(72, 40, "H. AUTHOR et al.: SURVEY"),
             (520, 40, str(126951 + k + (1 if k == 3 else 0))),
             (72, 200, f"body of page {k}")] for k in range(14)]
    make_lines_pdf(pdf, rows)
    m = build_page_map(str(pdf), 126951, 126964)
    assert m["verified"] is False
    assert m["reason"] == "1 header anchor mismatch(es)"
    assert m["article_number"] is None and m["start_page"] == 126951
    assert m["article_number_evidence"] == (
        "wide folios present (13 anchors, offset 126951): not an article "
        "number; anchored map failed: 1 header anchor mismatch(es)")


def test_an_article_number_records_the_evidence_that_settled_it(tmp_path):
    # the fonseca shape: folios 1-20 against a cited "start page" of 103754.
    # The anchored attempt is made first and reported, so the operator can see
    # that the article-number verdict was earned rather than assumed.
    pdf = tmp_path / "artnum_evidence.pdf"
    make_lines_pdf(pdf, [[(520, 40, str(k + 1)), (72, 200, f"body {k}")]
                         for k in range(20)])
    m = build_page_map(str(pdf), 103754, None)
    assert m["article_number"] == 103754 and m["start_page"] is None
    assert m["verified"] is True and printed(m) == list(range(1, 21))
    assert m["article_number_evidence"] == (
        "anchored map failed: insufficient anchors (found 0, end page "
        "unknown); folio map verified 1-20")


def test_an_article_number_evidence_names_a_failed_folio_map_too(tmp_path):
    # neither map works — no folios anywhere, and a per-page SSRN stamp that
    # refuses the positional fallback. The evidence has to say so rather than
    # leave the operator to guess which half of the decision failed.
    pdf = tmp_path / "artnum_both_fail.pdf"
    make_lines_pdf(pdf, [[(72, 40, "RUNNING HEAD"), (72, 200, f"body {k}"),
                          (100, 706, STAMP)] for k in range(6)])
    m = build_page_map(str(pdf), 103754, 103760)
    assert m["verified"] is False and m["article_number"] == 103754
    assert m["article_number_evidence"].startswith("anchored map failed: ")
    assert "folio map unverified: insufficient book anchors" \
        in m["article_number_evidence"]


def test_an_article_numbered_artifact_is_not_diagnosed_as_a_wrong_version(tmp_path):
    # an article-numbered paper self-numbering from 1 is the EXPECTED shape of
    # the artifact, so the probe's wrong-version diagnosis is suppressed:
    # telling the operator to acquire the cited printing would send them after
    # a printing that does not exist
    pdf = tmp_path / "artnum_preprint.pdf"
    pages = [[(520, 40, str(k + 1)), (72, 200, f"body {k}"), (100, 706, STAMP)]
             for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 103754, None)
    assert m["article_number"] == 103754 and m["version_mismatch"] is None
    assert "wrong version" not in m["article_number_evidence"]


def test_a_seven_digit_accession_is_never_an_anchor_on_an_ordinary_work(tmp_path):
    # the widened ceiling belongs to the article-number probe alone. A work
    # cited to an ordinary folio keeps the 99999 rule, so a seven-digit
    # DOI/accession run in the margin yields no candidate at all — not its
    # first five digits, not its last five, nothing.
    pdf = tmp_path / "accession_book.pdf"
    make_lines_pdf(pdf, [[(72, 40, "RUNNING HEAD"),
                          (72, 200, f"body of page {k}"),
                          (300, 690, str(1234567 + k))] for k in range(12)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False and "insufficient book anchors" in m["reason"]
    assert printed(m) == [None] * 12


def test_a_seven_digit_accession_run_does_not_contradict_a_folio_window(tmp_path):
    # the discriminating half: were the accession numbers admitted, their
    # consecutive run would read as a second pagination outside a counter-like
    # metadata window and unverify a map its own folios confirm
    pdf = tmp_path / "accession_article.pdf"
    make_lines_pdf(pdf, [[(72, 40, "RUNNING HEAD"), (520, 40, str(k + 1)),
                          (72, 200, f"body of page {k}"),
                          (300, 690, str(1234567 + k))] for k in range(6)])
    m = build_page_map(str(pdf), 1, 6)
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 7))
    assert m["article_number"] is None and m["article_number_evidence"] is None


# --- round 13, audit round 1 (2026-09-02): four material defects, fixed -----
# --- cover classification (r13-M1, r13-M2), the front-matter skip (r13-M3),
# --- and component ownership plus monotonicity (r13-M4) ---------------------

PROSE = ("The corporation is a nexus of contracts among the participants in "
         "the enterprise, and the terms on which they deal are the subject of "
         "the discussion that follows in this part of the argument. ")


def make_banded_pdf(path, specs):
    """specs: dicts of {folio, mid, top, bottom, chars} — one page each.

    `folio` sits in the top band and `mid` at 0.17 of the page height, just
    below the band cut: a folio a human reads and the extractor cannot, which
    is how the auditor's fixtures keep a genuine page's own number out of the
    evidence. `chars` of prose fill the middle of the page.
    """
    doc = fitz.open()
    for s in specs:
        p = doc.new_page(width=612, height=720)
        if s.get("top"):
            p.insert_text((60, 40), s["top"], fontsize=9)
        if s.get("folio") is not None:
            p.insert_text((520, 40), str(s["folio"]), fontsize=9)
        if s.get("mid") is not None:
            p.insert_text((520, 120), str(s["mid"]), fontsize=9)
        p.insert_textbox(fitz.Rect(50, 150, 570, 570),
                         (PROSE * 40)[:s.get("chars", 2200)], fontsize=5)
        if s.get("bottom"):
            p.insert_text((60, 690), s["bottom"], fontsize=9)
    doc.save(str(path))


def make_series_pdf(path, runs):
    """runs: (first_folio, page_count, running_head) in PDF order."""
    doc = fitz.open()
    for first, count, head in runs:
        for k in range(count):
            p = doc.new_page(width=612, height=720)
            p.insert_text((72, 40), head)
            p.insert_text((72, 200), f"{head.lower()}, sheet {k}")
            p.insert_text((300, 690), str(first + k))
    doc.save(str(path))


FOOTNOTE_CITE = ("Editorial footnote: To cite this article, consult the final "
                 "published report.")


def test_a_cover_phrase_in_a_footnote_does_not_consume_a_real_page(tmp_path):
    # r13-M1: "To cite this article" is a Taylor & Francis slip-sheet phrase,
    # and an editorial footnote on a GENUINE first page quotes it. Read as a
    # cover, that page was eaten and every folio behind it shifted by one.
    pdf = tmp_path / "phrase_on_a_real_page.pdf"
    make_banded_pdf(pdf, [{"folio": 1, "bottom": FOOTNOTE_CITE}]
                    + [{"folio": n} for n in range(2, 9)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 9))


def test_a_cover_phrase_on_a_real_page_never_shifts_an_anchored_map(tmp_path):
    # the same page in the anchored path, with the work's folios OUTSIDE the
    # bands so no folio can rescue the classification: the page is prose
    # carrying one cover phrase, the boilerplate does not dominate it, and the
    # resulting map faces the span check instead of sliding under the
    # tolerated one-page end discrepancy
    pdf = tmp_path / "phrase_shift.pdf"
    make_banded_pdf(pdf, [{"mid": 1, "bottom": FOOTNOTE_CITE},
                          {"mid": 2, "bottom": "Footnote 1"}]
                    + [{"mid": n} for n in range(3, 9)])
    m = build_page_map(str(pdf), 1, 7)
    assert m["cover_pages"] == 0 and m["verified"] is False
    assert "mismatch" in m["reason"] and "span" in m["reason"]


LONG_SLIP_SHEET = (
    HEIN_SHEET + "\n"
    + "\n".join(f"{style} citation: Lucian A. Bebchuk & Roberto Tallarita, "
                "The Illusory Promise of Stakeholder Governance, 106 Cornell "
                "Law Review 91 (2020), retrieved from the law journal library "
                "on the date shown above."
                for style in ("ALWD", "APA", "Chicago", "McGill", "AGLC",
                              "MLA", "OSCOLA")))


def test_a_long_slip_sheet_carrying_stray_band_numbers_is_still_a_cover(tmp_path):
    # live (bebchuk-tallarita): a HeinOnline sheet reciting eight citation
    # formats runs past 3,000 characters, and its foot prints a download year,
    # a permalink id and a postal code in the bottom band. Neither length nor
    # a stray number makes it a page of the work — it prints no folio SERIES,
    # and its boilerplate is the whole page rather than a phrase inside one.
    pdf = tmp_path / "long_hein.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    p.insert_text((72, 30), "heinonline.com | support@heinonline.com")
    sheet(p, LONG_SLIP_SHEET)
    p.insert_text((72, 700), "Date Downloaded: Sun Aug 30 06:34:00 2026")
    p.insert_text((72, 712), "William S. Hein & Co., Getzville, NY 14068")
    for k in range(8):
        q = doc.new_page(width=612, height=720)
        q.insert_text((520, 40), str(91 + k))
        long_body(q)
    doc.save(str(pdf))
    assert len(fitz.open(str(pdf))[0].get_text().strip()) > 1500
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 1
    assert printed(m) == list(range(91, 99))


def test_one_cover_phrase_on_a_long_page_is_a_quotation_not_a_sheet(tmp_path):
    # the guard on the rule above: past the length cap a SINGLE marker is the
    # work quoting the phrase, so the page keeps its place in the artifact and
    # the folios behind it keep their own numbers
    pdf = tmp_path / "one_marker_long.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, LONG_SLIP_SHEET.replace("heinonline.com | support@heinonline.com",
                                     "law journal library"))
    for k in range(8):
        q = doc.new_page(width=612, height=720)
        q.insert_text((520, 40), str(91 + k))
        long_body(q)
    doc.save(str(pdf))
    m = build_book_page_map(str(pdf))
    assert m["cover_pages"] == 0
    assert printed(m) == [None] + list(range(91, 99))


def test_a_short_series_title_page_carrying_a_folio_is_not_a_cover(tmp_path):
    # r13-M2: a genuine title page under the length cap whose head names a
    # research-paper series. The series-name rule read it as a deposit cover
    # and swallowed folio 1; the folio it prints says it is a page of the work.
    pdf = tmp_path / "series_title_folio.pdf"
    make_banded_pdf(pdf, [{"folio": 1, "chars": 300,
                           "top": "Corporate Governance Research Paper"}]
                    + [{"folio": n} for n in range(2, 9)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 9))


def test_a_marginal_number_alone_cannot_license_a_front_matter_skip(tmp_path):
    # r13-M3: one genuine cover, then the work's own pages, whose folios sit
    # outside the bands. A marginal "Footnote 1" on the work's SECOND page
    # licensed skipping its first, and then verified the shifted map as that
    # map's only anchor. Evidence that licenses a skip may not also be the
    # evidence that the skip was right.
    pdf = tmp_path / "front_matter_coincidence.pdf"
    make_banded_pdf(pdf, [{"top": "To cite this article: repository download "
                                  "sheet", "chars": 200},
                          {"mid": 1},
                          {"mid": 2, "bottom": "Footnote 1"}]
                    + [{"mid": n} for n in range(3, 9)])
    m = build_page_map(str(pdf), 1, 7)
    assert m["cover_pages"] == 1 and m["verified"] is False
    assert [p["pdf_page"] for p in m["pages"]] == list(range(1, 9))


def test_a_front_matter_skip_survives_when_the_series_continues(tmp_path):
    # the control: the Fed IFDP shape, where the leaf really is front matter
    # and the counter that licenses the skip is a pagination — 1, then 2, then
    # 3 on the pages behind it — rather than one coincidental number
    pdf = tmp_path / "front_matter_series.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612, height=720)
    sheet(p, IFDP_SHEET)
    q = doc.new_page(width=612, height=720)
    long_body(q)
    for k in range(8):
        r = doc.new_page(width=612, height=720)
        r.insert_text((72, 30), f"Page {k + 1} of 8")
        long_body(r)
    doc.save(str(pdf))
    m = build_page_map(str(pdf), 1, 8)
    assert m["verified"] is True and m["cover_pages"] == 2
    assert printed(m) == list(range(1, 9))


def test_a_weak_marker_on_exactly_half_the_pages_is_a_stamp(tmp_path):
    # r13 minor: the strict-majority form left a marker on four of eight pages
    # a cover marker, and the four short genuine pages carrying it were
    # counted as cover sheets. At least half the document makes it a stamp.
    pdf = tmp_path / "stamp_half.pdf"
    stamp = "Electronic copy available at repository.example"
    make_banded_pdf(pdf, [{"top": stamp, "chars": 300} for _ in range(4)]
                    + [{"folio": n} for n in range(5, 9)])
    m = build_book_page_map(str(pdf))
    assert m["cover_pages"] == 0
    # the four unnumbered pages stay in scope and stay unmapped, so the map is
    # refused rather than shifted onto them
    assert m["verified"] is False
    assert printed(m) == [None] * 4 + list(range(5, 9))


def test_a_weak_marker_on_exactly_half_never_eats_a_numbered_page(tmp_path):
    # the auditor's own fixture: the same coverage over pages that DO print
    # their folios, which the map then carries end to end
    pdf = tmp_path / "stamp_half_folios.pdf"
    stamp = "Electronic copy available at repository.example"
    make_banded_pdf(pdf, [{"folio": n, "top": stamp, "chars": 300}
                          for n in range(1, 5)]
                    + [{"folio": n} for n in range(5, 9)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 9))


# --- component ownership and monotonicity (r13-M4) --------------------------


def test_a_booklet_bound_before_the_work_is_never_given_its_folios(tmp_path):
    # r13-M4: a reproduced booklet folio'd 5-12 in FRONT of a work folio'd
    # 1-12. "The first page to claim a number keeps it" handed the booklet the
    # work's own folios, left the work with 1-4, and called the result
    # verified — a map that decreases from 12 to 1 halfway down the artifact.
    pdf = tmp_path / "booklet_first.pdf"
    make_series_pdf(pdf, [(5, 8, "FORM INSTRUCTIONS"), (1, 12, "THE WORK")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert "overlapping folio series" in m["reason"]
    assert printed(m) == [None] * 20


def test_a_non_overlapping_booklet_in_front_of_the_work_numbers_nothing(tmp_path):
    # two paginations whose VALUES never collide, bound in an order that made
    # the printed numbers run backwards. The monotonicity gate used to catch
    # this after the fact and refuse the whole map; ownership now catches it
    # first and refuses only the booklet, so the work keeps its own folios
    # (r13r2-M3). A quote in the booklet lands on an unnumbered page, which is
    # what an unnumbered page is for.
    pdf = tmp_path / "descending.pdf"
    make_series_pdf(pdf, [(40, 8, "FORM INSTRUCTIONS"), (1, 12, "THE WORK")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [None] * 8 + list(range(1, 13))
    vals = [p["printed_page"] for p in m["pages"] if p["printed_page"] is not None]
    assert vals == sorted(vals)


def test_the_map_gate_reports_the_first_descent_and_any_collision():
    # the gate is a property of the MAP, so it is checked on the assembled
    # assignment rather than inside either builder's arithmetic
    from pincite.page_map import _map_faults
    rising = [{"pdf_page": 0, "printed_page": 4},
              {"pdf_page": 1, "printed_page": None},
              {"pdf_page": 2, "printed_page": 9}]
    assert _map_faults(rising) == []
    falling = rising + [{"pdf_page": 3, "printed_page": 8}]
    assert len(_map_faults(falling)) == 1
    assert "descend at PDF page 3" in _map_faults(falling)[0]
    repeated = [{"pdf_page": 0, "printed_page": 7},
                {"pdf_page": 1, "printed_page": 7}]
    assert any("claimed by PDF pages 0 and 1" in f
               for f in _map_faults(repeated))


def test_a_body_shorter_than_its_reproduced_appendix_is_refused(tmp_path):
    # ledgered risk, now refused: a five-page body in front of a twelve-page
    # reproduction. Restoration used to give the body 1-5 and donate the
    # reproduction's 6-12 to the map, numbers the work never printed.
    pdf = tmp_path / "short_body.pdf"
    make_series_pdf(pdf, [(1, 5, "THE WORK"), (1, 12, "FORM INSTRUCTIONS")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False and "overlapping folio series" in m["reason"]
    hinted = build_book_page_map(str(pdf), hints={"trailing_pages": 12})
    assert hinted["verified"] is True and printed(hinted) == list(range(1, 6))


def test_an_appendix_restarting_at_zero_is_refused(tmp_path):
    # the other ledgered risk: a reproduction restarting its own numbering
    # behind the work. Its unique suffix used to leak into the map.
    pdf = tmp_path / "restart_zero.pdf"
    make_series_pdf(pdf, [(1, 8, "THE WORK"), (0, 10, "REPRINTED BOOKLET")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False and "overlapping folio series" in m["reason"]
    hinted = build_book_page_map(str(pdf), hints={"trailing_pages": 10})
    assert hinted["verified"] is True and printed(hinted) == list(range(1, 9))


# --- trailing_pages boundaries and interactions -----------------------------


def test_trailing_pages_accepts_zero_and_all_but_one_page(tmp_path):
    pdf = tmp_path / "trailing_edges.pdf"
    make_pdf(pdf, [(1 + i, f"p{i}") for i in range(5)])
    zero = build_page_map(str(pdf), 1, 5, hints={"trailing_pages": 0})
    assert zero["verified"] is True and len(zero["pages"]) == 5
    assert printed(zero) == list(range(1, 6))
    edge = build_page_map(str(pdf), 1, 1, hints={"trailing_pages": 4})
    assert edge["verified"] is True and len(edge["pages"]) == 1
    assert printed(edge) == [1]
    book = build_book_page_map(str(pdf), hints={"trailing_pages": 0})
    assert len(book["pages"]) == 5


def test_trailing_pages_at_or_past_the_page_count_is_refused(tmp_path):
    pdf = tmp_path / "trailing_past.pdf"
    make_pdf(pdf, [(1 + i, f"p{i}") for i in range(5)])
    for bad in (5, 6, 50):
        with pytest.raises(ValueError):
            build_page_map(str(pdf), 1, 5, hints={"trailing_pages": bad})
        with pytest.raises(ValueError):
            build_book_page_map(str(pdf), hints={"trailing_pages": bad})


def test_trailing_pages_composes_with_the_marker_rule_and_end_page(tmp_path):
    # the hinted appendix comes off first, so the printer's marker sheet in
    # front of it is then the artifact's last page and the automatic end-sheet
    # rule takes it too; drop_trailing_marker_pages=False keeps it, and an
    # end_page hint supplies the span the metadata got wrong
    pdf = tmp_path / "trailing_marker.pdf"
    doc = fitz.open()
    for k in range(8):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), HEAD)
        p.insert_text((72, 200), f"body page {k}")
        p.insert_text((300, 690), str(k + 1))
    doc.new_page(width=612, height=720).insert_text((72, 300), "* * * * * *")
    for k in range(4):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), "FORM INSTRUCTIONS")
        p.insert_text((72, 200), f"reprinted sheet {k}")
        p.insert_text((300, 690), str(k + 1))
    doc.save(str(pdf))
    auto = build_page_map(str(pdf), 1, 8, hints={"trailing_pages": 4})
    assert auto["verified"] is True and len(auto["pages"]) == 8
    assert printed(auto) == list(range(1, 9))
    keep = build_page_map(str(pdf), 1, 8,
                          hints={"trailing_pages": 4,
                                 "drop_trailing_marker_pages": False})
    assert keep["verified"] is True and len(keep["pages"]) == 9
    end_hint = build_page_map(str(pdf), 1, 12,
                              hints={"trailing_pages": 4, "end_page": 8})
    assert end_hint["verified"] is True and len(end_hint["pages"]) == 8
    assert printed(end_hint) == list(range(1, 9))


def test_a_seven_hundred_page_map_builds_promptly(tmp_path):
    # no gate added here may be quadratic in the page count: the cover scan,
    # the front-matter probe and ownership resolution each look at a bounded
    # slice of the document or a bounded number of segments
    import time
    pdf = tmp_path / "big.pdf"
    doc = fitz.open()
    for k in range(700):
        p = doc.new_page(width=612, height=720)
        p.insert_text((72, 40), HEAD)
        p.insert_text((72, 200), f"body page {k}")
        p.insert_text((300, 690), str(1001 + k))
    doc.save(str(pdf))
    start = time.perf_counter()
    book = build_book_page_map(str(pdf))
    book_seconds = time.perf_counter() - start
    start = time.perf_counter()
    article = build_page_map(str(pdf), 1001, 1700)
    article_seconds = time.perf_counter() - start
    assert book["verified"] is True and printed(book) == list(range(1001, 1701))
    assert article["verified"] is True and printed(article) == list(range(1001, 1701))
    assert book_seconds < 5 and article_seconds < 5


# --- round 13, audit round 2 (2026-09-02): three material defects, fixed ----
# --- a failed wide-folio probe is not evidence of an article number
# --- (r13r2-M1), deep-margin folios protect a genuine title page (r13r2-M2),
# --- and label numbers are not folios while component ownership binds even
# --- without an overlap (r13r2-M3) -----------------------------------------


def make_wide_pdf(path, folios, head="IEEE ACCESS"):
    """One page per folio, the running head and the folio in the top band."""
    doc = fitz.open()
    for folio in folios:
        p = doc.new_page(width=612, height=720)
        p.insert_text((60, 40), head, fontsize=9)
        if folio is not None:
            p.insert_text((520, 40), str(folio), fontsize=9)
        p.insert_textbox(fitz.Rect(50, 150, 570, 570), (PROSE * 40)[:2200],
                         fontsize=5)
    doc.save(str(path))


# --- r13r2-M1: a failed probe is not evidence of an article number ----------


def test_a_short_metadata_end_never_turns_wide_folios_into_an_article_number(
        tmp_path):
    # the ordinary defect that reached the fallback: CrossRef's end page is two
    # short of the artifact, so the span gate fails. The fallback then read a
    # six-digit-foliated journal as unnumbered and verified positional pages
    # 1-14 over folios 126951-126964, so a quote on PDF page 5 cited
    # "126951, at 5" when the printed page is 126955. Wide folios present means
    # the artifact IS paginated at that width, whatever the metadata says.
    pdf = tmp_path / "wide_short_metadata.pdf"
    make_wide_pdf(pdf, range(126951, 126965))
    m = build_page_map(str(pdf), 126951, 126962)
    assert m["verified"] is False
    assert m["reason"] == "span length 14 != 12 from metadata"
    assert m["article_number"] is None
    assert m["article_number_evidence"] == (
        "wide folios present (14 anchors, offset 126951): not an article "
        "number; anchored map failed: span length 14 != 12 from metadata")
    # and nothing positional leaks out: the operator fixes the metadata
    assert 1 not in printed(m)


def test_one_bad_wide_header_fails_closed_rather_than_renumbering(tmp_path):
    # the other ordinary defect: one OCR-mangled running head. Same rule.
    pdf = tmp_path / "wide_bad_header.pdf"
    make_wide_pdf(pdf, [126960 if k == 3 else 126951 + k for k in range(14)])
    m = build_page_map(str(pdf), 126951, 126964)
    assert m["verified"] is False and m["article_number"] is None
    assert m["article_number_evidence"].startswith(
        "wide folios present (13 anchors, offset 126951): not an article "
        "number; anchored map failed: 1 header anchor mismatch")


def test_two_readable_wide_folios_and_no_end_page_still_fail_closed(tmp_path):
    # the r13 round-3 boundary: the round-2 M4 fixture showed a real
    # wide-folio PDF may expose only two machine-readable headers, and a
    # first run has no CrossRef end page yet. Two pages agreeing on one
    # offset are a run (a constant identifier never gets two), so the
    # fallback stays closed and PDF page 5 is not cited "126951, at 5".
    pdf = tmp_path / "wide_sparse.pdf"
    make_wide_pdf(pdf, [126951 + k if k < 2 else None for k in range(14)])
    m = build_page_map(str(pdf), 126951, None)
    assert m["verified"] is False and m["article_number"] is None
    assert m["article_number_evidence"].startswith(
        "wide folios present (2 anchors, offset 126951): not an article "
        "number; anchored map failed: ")
    assert 1 not in printed(m)


def test_a_failed_probe_with_no_wide_folios_still_settles_the_article_number(
        tmp_path):
    # the guard on the new refusal. The fonseca shape — an article number in
    # the start-page slot over a paper self-numbered 1-8 — carries no wide
    # folio anywhere, so the fallback is exactly as available as before.
    pdf = tmp_path / "no_wide_folios.pdf"
    make_lines_pdf(pdf, [[(72, 40, HEAD), (72, 200, f"body {k}"),
                          (300, 690, str(k + 1))] for k in range(8)])
    m = build_page_map(str(pdf), 103754, None)
    assert m["verified"] is True and m["article_number"] == 103754
    assert printed(m) == list(range(1, 9))
    assert "folio map verified 1-8" in m["article_number_evidence"]


def test_a_scattered_wide_identifier_is_not_a_wide_folio_run(tmp_path):
    # the evidence has to be a SERIES. A constant accession number stamped on
    # every page proposes a different offset on each, so it says nothing about
    # whether the artifact is paginated at that width and the fallback stands.
    pdf = tmp_path / "wide_constant.pdf"
    make_lines_pdf(pdf, [[(72, 40, "REPOSITORY 1234567"),
                          (72, 200, f"body {k}"), (300, 690, str(k + 1))]
                         for k in range(8)])
    m = build_page_map(str(pdf), 1234567, None)
    assert m["verified"] is True and m["article_number"] == 1234567
    assert printed(m) == list(range(1, 9))


# --- r13r2-M2: deep-margin folios protect a genuine title page --------------


def make_deep_folio_pdf(path, specs):
    """specs: (top, folio) — the folio in a DEEP bottom margin, above the cut.

    An A4 journal with a deep bottom margin prints its folio at about 0.75 of
    the page height, which is the expressly supported layout the extractor
    admits as a deep-margin relief block (live: bajuri).
    """
    doc = fitz.open()
    for top, folio in specs:
        p = doc.new_page(width=612, height=720)
        p.insert_text((60, 40), top, fontsize=9)
        p.insert_textbox(fitz.Rect(50, 150, 570, 400), (PROSE * 40)[:800],
                         fontsize=6)
        if folio is not None:
            p.insert_text((520, 540), str(folio), fontsize=9)
    doc.save(str(path))


def test_a_short_series_title_page_with_a_deep_folio_is_not_a_cover(tmp_path):
    # r13r2-M2: the series-name rule ate a genuine first page because the
    # folio-series gate read the in-band candidates only, and this document's
    # folios are all deep-margin. The page was classified as a cover sheet,
    # folio 1 was discarded, and every quotation on the work's first page lost
    # its pincite. A page inside the work's folio series is a page of the work.
    pdf = tmp_path / "deep_series_title.pdf"
    make_deep_folio_pdf(
        pdf, [("Corporate Governance Research Paper", 1)]
        + [("THE ARTICLE", n) for n in range(2, 9)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["cover_pages"] == 0
    assert printed(m) == list(range(1, 9))


def test_a_deep_folio_that_no_successor_continues_still_leaves_a_cover(tmp_path):
    # the gate is a SERIES, not a number: a slip sheet's own deep-margin
    # number is corroborated by nothing behind it and protects nothing.
    pdf = tmp_path / "deep_lone_number.pdf"
    make_deep_folio_pdf(
        pdf, [("Corporate Governance Research Paper", 77)]
        + [("THE ARTICLE", n) for n in range(2, 9)])
    m = build_book_page_map(str(pdf))
    assert m["cover_pages"] == 1
    assert printed(m) == list(range(2, 9))


# --- r13r2-M3(a): a number a label introduces is never a folio --------------


@pytest.mark.parametrize("label", [
    "Table", "Tbl.", "Figure", "Fig.", "Chart", "Exhibit", "Panel",
    "Appendix", "App.", "Chapter", "Ch.", "Part", "Section", "§",
    "No.", "Note", "Column", "Col.", "Box", "Item", "Schedule", "Form",
])
def test_a_label_word_number_is_never_a_folio_candidate(tmp_path, label):
    # every one of these numbers something other than the page. Read as
    # folios they run linearly down consecutive pages, survive the repeat
    # filter as a restored run and pass every downstream gate, which is how a
    # table booklet acquired a pagination (r13r2-M3).
    pdf = tmp_path / "labelled.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"{label} {k + 1}"),
                          (72, 200, f"body of the page indexed {k}")]
                         for k in range(8)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert printed(m) == [None] * 8


def test_a_folio_after_a_label_and_other_matter_is_still_a_folio(tmp_path):
    # the rule reaches only what the label INTRODUCES: a running head that
    # names a table and then ends on the page's own folio keeps the folio.
    pdf = tmp_path / "label_then_folio.pdf"
    make_lines_pdf(pdf, [[(72, 40, f"Table 1: Summary Statistics {101 + k}"),
                          (72, 200, f"body of the page indexed {k}")]
                         for k in range(8)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True
    assert printed(m) == list(range(101, 109))


def test_a_label_series_beside_real_folios_costs_the_folios_nothing(tmp_path):
    # live (dlugosz, also-bertaut): "Table 1".."Table 5" repeating down the
    # pages beside the work's own folios. The folios carry the map and the
    # labels contribute nothing at all.
    pdf = tmp_path / "labels_and_folios.pdf"
    make_lines_pdf(pdf, [[(72, 40, str(101 + k)), (72, 200, f"body {k}"),
                          (72, 690, f"Table {k % 5 + 1}")] for k in range(10)])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(101, 111))


# --- r13r2-M3(b): component ownership without an overlap --------------------


def test_a_table_booklet_bound_before_the_work_numbers_nothing(tmp_path):
    # the reported defect end to end: an unfoliated eight-page table booklet
    # headed "Table 1".."Table 8" bound in front of a work folio'd 101-108
    # that repeats the same labels. The map was [1..8, 101..108] and verified,
    # so a quotation in the booklet took a pincite the work never printed.
    pdf = tmp_path / "table_booklet.pdf"
    pages = [[(72, 40, f"Table {k}"), (72, 200, f"booklet sheet {k}")]
             for k in range(1, 9)]
    pages += [[(72, 40, f"Table {k}"), (72, 200, f"work page {k}"),
               (300, 690, str(100 + k))] for k in range(1, 9)]
    make_lines_pdf(pdf, pages)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [None] * 8 + list(range(101, 109))


def test_the_book_map_keeps_only_the_dominant_series_and_its_continuation(
        tmp_path):
    # ownership without an overlap, in the folio builder. A foreign booklet
    # folio'd 40-47 asks for 27 printed numbers the artifact has no pages for,
    # so it is not this document's pagination however disjoint its values are.
    pdf = tmp_path / "dominant.pdf"
    make_series_pdf(pdf, [(1, 12, "THE WORK"), (40, 8, "FORM INSTRUCTIONS")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == list(range(1, 13)) + [None] * 8


def test_an_end_page_names_the_work_among_disjoint_series(tmp_path):
    # and the operator overrides the count: the series the cited last page
    # ends on is the work even when it is the shorter of the two.
    pdf = tmp_path / "dominant_endpage.pdf"
    make_series_pdf(pdf, [(1, 12, "THE WORK"), (40, 8, "FORM INSTRUCTIONS")])
    m = build_book_page_map(str(pdf), hints={"end_page": 47})
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [None] * 12 + list(range(40, 48))


def test_two_rival_series_of_equal_weight_are_refused(tmp_path):
    # the impasse: neither length nor the operator says which is the work, so
    # the map is refused with the same route out that an overlap offers.
    pdf = tmp_path / "rivals.pdf"
    make_series_pdf(pdf, [(1, 8, "THE WORK"), (40, 8, "FORM INSTRUCTIONS")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert m["reason"].startswith("rival folio series (1-8, 40-47)")
    assert "trailing_pages" in m["reason"] and "end_page" in m["reason"]
    assert printed(m) == [None] * 16
    hinted = build_book_page_map(str(pdf), hints={"trailing_pages": 8})
    assert hinted["verified"] is True and printed(hinted) == list(range(1, 9))


def test_a_pagination_broken_across_two_segments_is_one_series(tmp_path):
    # the guard on the refusal, and why ownership chains segments before it
    # counts them. A folio run split by an unnumbered plate is ONE pagination
    # in two segments: every number it skips has a physical page to sit on.
    pdf = tmp_path / "drift_chain.pdf"
    rows = ([(101 + k, HEAD) for k in range(5)]
            + [(None, "PLATES")] * 2
            + [(106 + k, HEAD) for k in range(5)])
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == [101, 102, 103, 104, 105, None, None,
                          106, 107, 108, 109, 110]


def test_the_anchored_map_declines_the_pages_of_a_foreign_component(tmp_path):
    # ownership without an overlap, in the anchored builder. The work's folios
    # run 101-112 over the first twelve pages; the last four carry a bound-in
    # form booklet's own coherent run and none of the work's numbers. The
    # single-offset model handed them 113-116 on the strength of their
    # POSITION, which is the assumption r13r2-M3 refuses in both builders.
    pdf = tmp_path / "anchored_foreign.pdf"
    pages = [[(72, 40, HEAD), (72, 200, f"work page {k}"),
              (300, 690, str(101 + k))] for k in range(12)]
    pages += [[(72, 40, "FORM INSTRUCTIONS"), (72, 200, f"booklet sheet {k}"),
               (300, 690, str(501 + k))] for k in range(4)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 101, 116)
    assert m["verified"] is True
    assert printed(m) == list(range(101, 113)) + [None] * 4


def test_the_anchored_map_keeps_a_page_that_carries_the_works_own_folio(
        tmp_path):
    # the guard: a page printing the work's folio is the work's page whatever
    # else it also prints, so a repository accession beside the folio costs
    # nothing (the ledgered accession conjunction stays where it is).
    pdf = tmp_path / "anchored_accession.pdf"
    pages = [[(72, 40, str(101 + k)), (72, 200, f"work page {k}"),
              (72, 690, f"Repository accession {900001 + k}")]
             for k in range(12)]
    make_lines_pdf(pdf, pages)
    m = build_page_map(str(pdf), 101, 112)
    assert m["verified"] is True
    assert printed(m) == list(range(101, 113))


def test_a_compound_artifact_with_no_dominant_series_is_refused(tmp_path):
    # live (also-ringe): an acquired edited volume whose six chapters each
    # carry their own pagination. The longest run is 91 anchors against 207 in
    # the rest and it is NOT the cited chapter, so "longest wins" would number
    # somebody else's pages with a verified map. A dominant series carries
    # more anchors than every other series together; short of that the
    # artifact is a compound the operator has to resolve.
    pdf = tmp_path / "compound.pdf"
    make_series_pdf(pdf, [(1, 6, "CHAPTER ONE"), (40, 5, "CHAPTER TWO"),
                          (80, 4, "CHAPTER THREE")])
    m = build_book_page_map(str(pdf))
    assert m["verified"] is False
    assert m["reason"].startswith("rival folio series (1-6, 40-44, 80-83)")
    assert printed(m) == [None] * 15
    hinted = build_book_page_map(str(pdf), hints={"trailing_pages": 9})
    assert hinted["verified"] is True and printed(hinted) == list(range(1, 7))


def test_a_foreign_run_inside_the_work_does_not_sever_its_pagination(tmp_path):
    # live (gilson-milhaupt): the work is folio'd 1345-1370 with three pages
    # in the middle an OCR miss numbered 363-365. Chaining only to the
    # immediately preceding segment let those three pages cut the work in two
    # and its own tail was then dropped as a rival series; a segment joins the
    # most recent series it continues instead.
    pdf = tmp_path / "interrupted.pdf"
    rows = ([(1345 + k, "THE WORK") for k in range(6)]
            + [(363 + k, "THE WORK") for k in range(3)]
            + [(1354 + k, "THE WORK") for k in range(6)])
    make_book_pdf(pdf, rows)
    m = build_book_page_map(str(pdf))
    assert m["verified"] is True and m["reason"] == "ok"
    assert printed(m) == (list(range(1345, 1351)) + [None] * 3
                          + list(range(1354, 1360)))
