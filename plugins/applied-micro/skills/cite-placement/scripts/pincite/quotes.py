"""Verbatim-quote matching against page-mapped article text.

The locator LLM returns a quote; this module finds it and yields the
printed page(s). If the quote is not found verbatim (post-normalization),
there is no pincite — that is the anti-hallucination invariant.
"""
import re

MIN_QUOTE_CHARS = 20


def normalize(s: str) -> str:
    s = s.replace("­", "")
    s = re.sub(r"-\s+", "", s)  # OCR line-break hyphenation: "appro- priate"
    s = s.replace("‘", "'").replace("’", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def find_quote(quote: str, pages: list[dict]) -> dict | None:
    nq = normalize(quote)
    if len(nq) < MIN_QUOTE_CHARS:
        return None
    texts = [normalize(p["text"]) for p in pages]
    bounds, pos = [], 0
    for t in texts:
        bounds.append((pos, pos + len(t)))
        pos += len(t) + 1  # the " " joiner
    joined = " ".join(texts)
    first = joined.find(nq)
    if first < 0:
        return None
    s, e = first, first + len(nq) - 1
    idxs = [i for i, (a, b) in enumerate(bounds) if not (e < a or s >= b)]
    return {
        "printed_pages": [pages[i]["printed_page"] for i in idxs],
        "pdf_pages": [pages[i]["pdf_page"] for i in idxs],
        "multiple": joined.find(nq, first + 1) >= 0,
    }
