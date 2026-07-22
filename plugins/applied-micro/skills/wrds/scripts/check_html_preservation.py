"""Verify whether a wrds_sec_search.filing_* table preserves HTML or strips it.

Confirmed 2026-05 on `filing_def` (Tesla 2024 DEF 14A, accession
0001104659-24-053333, 3.2 MB): the SGML wrapper (<DOCUMENT>, <TEXT>, <TYPE>,
<SEQUENCE>, <FILENAME>) is preserved, but **all HTML tags inside <TEXT>
blocks are stripped** (zero <html>, <table>, <tr>, <td>, <p>, <div>, <span>,
<font>, <b>, <a>). WRDS pre-processes for full-text search (the filing_tsv
TSVECTOR column is the giveaway).

Implication: WRDS is fine for filtering + keyword search, useless as a source
of bytes for DOM-based parsers (Item 403 tables, footnote anchors, etc.).
For those, fetch from EDGAR by accession.

This script lets you re-verify the property on any other filing_* table
(filing_10_k, filing_8_k, filing_sc_13d, etc.) before committing to a parser.
"""
import os
import re
import wrds

# Edit these for the table / form you want to check.
LIBRARY = "wrds_sec_search"
TABLE = "filing_def"
FORM = "DEF 14A"
DATE_LO = "2024-01-01"
DATE_HI = "2024-12-31"
MIN_BYTES = 500_000  # pick a sizable filing so layout has room to show up


def main():
    username = os.environ.get("WRDS_USERNAME") or os.environ.get("PGUSER")
    if not username:
        raise SystemExit("Set $WRDS_USERNAME (or $PGUSER) and $PGPASSFILE before running.")
    db = wrds.Connection(wrds_username=username)
    try:
        row = db.raw_sql(
            f"""
            SELECT accession, form, filing_date,
                   OCTET_LENGTH(filing) AS bytes_len,
                   filing
            FROM {LIBRARY}.{TABLE}
            WHERE form = '{FORM}'
              AND filing_date BETWEEN '{DATE_LO}' AND '{DATE_HI}'
              AND OCTET_LENGTH(filing) > {MIN_BYTES}
            ORDER BY OCTET_LENGTH(filing) DESC
            LIMIT 1
            """
        )
        r = row.iloc[0]
        text = r["filing"]
        print(f"accession={r['accession']}  form={r['form']}  "
              f"filing_date={r['filing_date']}  bytes={r['bytes_len']:,}")
        print()

        def count_ci(needle):
            return len(re.findall(re.escape(needle), text, re.IGNORECASE))

        sgml_tags = ["<DOCUMENT", "<TEXT", "<TYPE>", "<SEQUENCE>", "<FILENAME>"]
        html_tags = ["<html", "<head", "<body", "<table", "<tr", "<td", "<th",
                     "<p ", "<p>", "<div", "<span", "<font", "<b>", "<a "]

        print("=== SGML wrapper tags ===")
        for t in sgml_tags:
            print(f"  {t:<14} {count_ci(t):>6}")
        print("\n=== HTML tags (zero = HTML stripped) ===")
        for t in html_tags:
            print(f"  {t:<14} {count_ci(t):>6}")
        print()

        n = len(text)
        for label, start in [("head", 0), ("50%", n // 2), ("tail", max(0, n - 1000))]:
            end = min(n, start + 1500)
            print(f"--- {label} (chars {start:,}..{end:,}) ---")
            print(text[start:end])
            print()
    finally:
        db.close()


if __name__ == "__main__":
    main()
