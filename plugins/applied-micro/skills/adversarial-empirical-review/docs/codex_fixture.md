Created these files:

- `tests/fixture/aer.config.json`
- `tests/fixture/project/data/snapshot.csv`
- `tests/fixture/project/code/make_tables.py`
- `tests/fixture/project/paper/main.tex`
- `tests/fixture/project/paper/tables/t1.tex`
- `tests/fixture/project/paper/numbers.json`
- `tests/fixture/project/checks/broken_check.py`
- `tests/test_acceptance.py`

Verification: `python -m pytest tests/test_acceptance.py -q` passed.

FIXTURE_DONE