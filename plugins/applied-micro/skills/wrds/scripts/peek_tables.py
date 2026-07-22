"""Peek at WRDS table schemas and sample rows â€” generic exploration template.

Usage: edit the TABLES list to whatever you need to inspect, then run. Prints
each table's column list, types, comments, and a few sample rows. Use this
before writing real queries â€” it is faster than the WRDS web manual and
covers libraries that have no public documentation page.

Two foot-guns this script also documents:
  1. `PGPASSFILE` may not be inherited from your shell â€” set it explicitly.
  2. Inside `raw_sql`, escape LIKE wildcards as `%%` because pandas's
     `read_sql_query` treats `%` as parameter substitution. Sample queries
     at the bottom show this pattern.

The default TABLES list is the SEC Analytics Suite (DEF 14A proxies + CIK
linking) that was used to map out the skill's "SEC Analytics Suite" section.
Replace it for other libraries.
"""
import os
import sys


# Connect through the fail-fast guard so a missing or stale .pgpass aborts with
# a warning instead of dropping into wrds's interactive prompt + retry, which
# can lock the WRDS account. See wrds_connect.py in this directory.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wrds_connect import connect, WRDSAuthError

# Edit this list for the tables you want to peek at.
TABLES = [
    # Form-code dictionary + CIK linking (wrdssec_common)
    ("wrdssec_common", "sec_form_descriptions"),
    ("wrdssec_common", "wciklink_gvkey"),
    ("wrdssec_common", "wciklink_cusip"),
    ("wrdssec_common", "wciklink_ticker"),
    ("wrdssec_common", "wciklink_names"),
    # Per-form filing tables with raw text inline (wrds_sec_search)
    ("wrds_sec_search", "filing_def"),  # DEF proxies
    # Master filing index across all 26M filings (wrdssec_all)
    ("wrdssec_all", "wrds_forms"),
    ("wrdssec_all", "forms"),
]


BIG_TEXT_COLS = {"filing", "filing_tsv"}  # in wrds_sec_search.filing_* tables


def peek(db, lib, tbl, n_sample=3):
    print(f"=== {lib}.{tbl} ===")
    cols = db.describe_table(library=lib, table=tbl)
    print(cols.to_string())
    print("\nSample rows:")
    try:
        col_names = list(cols["name"])
        blobs = [c for c in col_names if c in BIG_TEXT_COLS]
        if blobs:
            safe = [c for c in col_names if c not in BIG_TEXT_COLS]
            preview = "".join(
                f", OCTET_LENGTH({c}) AS {c}_bytes,"
                f" LEFT({c}::text, 200) AS {c}_preview"
                for c in blobs
            )
            sql = f"SELECT {', '.join(safe)}{preview} FROM {lib}.{tbl} LIMIT {n_sample}"
            df = db.raw_sql(sql)
        else:
            df = db.get_table(library=lib, table=tbl, obs=n_sample)
        print(df.to_string())
    except Exception as e:
        print(f"  (sample failed: {e})")
    print()


def main():
    try:
        db = connect()  # account/file from args or env; see wrds_connect.py
    except WRDSAuthError as e:
        print(e)
        raise SystemExit(2)  # STOP â€” do not retry; retries risk a lockout.
    try:
        for lib, tbl in TABLES:
            peek(db, lib, tbl)

        # --- Worked examples (uncomment to run) ---------------------------
        # Form-code lookup with LIKE â€” note the %% escapes.
        # print(db.raw_sql("""
        #     SELECT form, description
        #     FROM wrdssec_common.sec_form_descriptions
        #     WHERE UPPER(form) LIKE '%%DEF%%14%%'
        #        OR UPPER(form) LIKE '%%PRE%%14%%'
        #        OR UPPER(description) LIKE '%%PROXY%%'
        #     ORDER BY form
        # """).to_string())
        #
        # Coverage / row counts by category â€” fast even for huge TEXT tables.
        # print(db.raw_sql("""
        #     SELECT form, COUNT(*) AS n,
        #            MIN(filing_date) AS min_date,
        #            MAX(filing_date) AS max_date
        #     FROM wrds_sec_search.filing_def
        #     GROUP BY form
        #     ORDER BY n DESC
        # """).to_string())
        # ------------------------------------------------------------------
    finally:
        db.close()


if __name__ == "__main__":
    main()
