# tests/test_pincite_quotes.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.quotes import find_quote, normalize

PAGES = [
    {"pdf_page": 1, "printed_page": 557, "text": "RULES  VERSUS  STANDARDS\nThe  choice  between  rules  and  standards  affects  costs  of  promulgation."},
    {"pdf_page": 2, "printed_page": 558, "text": "Advance  determination  of  the  appro- priate  speed  on  expressways  is  a  rule."},
    {"pdf_page": 3, "printed_page": 559, "text": "A  standard  that  one  not  drive  at  excessive  speed  defers  the  determination."},
]


def test_normalize_collapses_ocr_artifacts():
    assert normalize("appro- priate  speed") == "appropriate speed"
    assert normalize("“curly” and ‘quotes’") == '"curly" and \'quotes\''


def test_find_quote_single_page():
    r = find_quote("the choice between rules and standards affects costs of promulgation", PAGES)
    assert r == {"printed_pages": [557], "pdf_pages": [1], "multiple": False}


def test_find_quote_dehyphenated():
    r = find_quote("advance determination of the appropriate speed on expressways", PAGES)
    assert r["printed_pages"] == [558]


def test_find_quote_spanning_pages():
    q = "is a rule. A standard that one not drive"
    r = find_quote(q, PAGES)
    assert r["printed_pages"] == [558, 559]


def test_find_quote_absent_returns_none():
    assert find_quote("this sentence does not appear anywhere in the article", PAGES) is None


def test_find_quote_too_short_returns_none():
    assert find_quote("a rule", PAGES) is None


def test_find_quote_multiple_flag():
    pages = PAGES + [{"pdf_page": 4, "printed_page": 560, "text": PAGES[0]["text"]}]
    r = find_quote("the choice between rules and standards affects costs of promulgation", pages)
    assert r["multiple"] is True and r["printed_pages"] == [557]
