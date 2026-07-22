"""Generated-fragment certification (Tier.STATIC) for adversarial-empirical-review.

``builtin.fragment_regeneration`` is the certification path that closes the
parse-and-compare ceiling of the table-number crux: for every table whose
``numbers.json`` carries a ``layouts`` entry, the check re-renders the fragment
with :mod:`tablegen` and compares it BYTE-FOR-BYTE (modulo line endings and
trailing whitespace) against the on-disk fragment in the output partition.

Because the comparison is byte identity rather than LaTeX parsing, the gaps
that parse-and-compare cannot reach — a second numeric token inside one cell,
numeric spanning descriptor rows, exotic macros, anything only visible after
macro expansion — are all covered: ANY byte of drift between the fragment and
what the computed source renders to is a FAIL. The parse-and-compare crux
(``builtin.table_source_agreement``) keeps running on the same artifact as
defense in depth.

Status semantics (fail-closed):
    PASS         every laid-out table regenerates identically.
    FAIL         a fragment differs from its rendering, is absent, cannot be
                 rendered (layout/value defect), declares a fragment that
                 contradicts the manuscript's table order, lacks a ``tables``
                 entry — or, with ``require_all``, a manuscript table has no
                 layout at all.
    CHECK_ERROR  generation is not in use (no numbers artifact or no
                 ``layouts`` object). Advisory for legacy projects; projects
                 that adopt generation should add this check to
                 ``required_checks`` so an unevaluated state blocks
                 convergence exactly like the crux.

Config (``battery.builtin["builtin.fragment_regeneration"]``):
    ``enabled``      bool, default true (standard built-in switch).
    ``require_all``  bool, default false. When true, EVERY manuscript table
                     must have a layout — full generation certification, no
                     mixed mode.
"""

from __future__ import annotations

import re

from contracts import (
    ArtifactView,
    CheckResult,
    CheckSpec,
    CheckStatus,
    Config,
    Evidence,
    Location,
    Tier,
)

import tablegen
from checks_builtin import consistency

_CHECK_ID = "builtin.fragment_regeneration"

#: Cap on reported per-table mismatch locations (the message stays readable;
#: the first divergence is what a drafter needs to regenerate anyway).
_MAX_DIFF_LOCATIONS = 5


#: Canonical paper-table key forms: "Table 7" / "table_7" / "table7" / "7".
#: Zero-padded numbers ("table_07") are NOT canonical — they collide with
#: fragment FILE stems, which the crux's keying doctrine reserves for files,
#: never paper Tables. Anything else ("Appendix Table A1", "Table A1", a
#: descriptive name) is UNNUMBERED: it is still byte-certified against its
#: declared fragment, but it earns no manuscript-coverage credit and skips the
#: order cross-check — so an appendix-style key can never satisfy
#: ``require_all`` for a main table (and may not bind a manuscript-numbered
#: fragment at all; see the guard in the audit loop).
_CANONICAL_KEY_RE = re.compile(r"^\s*(?:table[\s_]*)?(\d+)\s*$", re.IGNORECASE)


def _paper_no(table_key: str) -> int | None:
    m = _CANONICAL_KEY_RE.match(table_key)
    if not m or m.group(1) != str(int(m.group(1))):   # leading zero -> file stem
        return None
    return int(m.group(1))


def _first_diffs(want: str, got: str, limit: int) -> list[tuple[int, str, str]]:
    """(line_no, expected, found) for the first differing lines (1-based)."""
    a = want.split("\n")
    b = got.split("\n")
    out: list[tuple[int, str, str]] = []
    for i in range(max(len(a), len(b))):
        wa = a[i] if i < len(a) else "<absent line>"
        gb = b[i] if i < len(b) else "<absent line>"
        if wa != gb:
            out.append((i + 1, wa, gb))
            if len(out) >= limit:
                break
    return out


def _fragment_regeneration(check_id: str):
    def run(view: ArtifactView, cfg: Config) -> CheckResult:
        nums, err = consistency._safe_numbers(view)
        if err is not None or not nums:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0,
                message=(err or "no numbers artifact; generated-fragment "
                                "certification not evaluable"))
        layouts = nums.get("layouts")
        if not isinstance(layouts, dict) or not layouts:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.CHECK_ERROR,
                confidence=0.0,
                message=("numbers artifact has no 'layouts' object; generated-"
                         "fragment certification is not in use. Add layouts (see "
                         "tablegen.py) to certify displayed == computed by "
                         "construction; the parse-and-compare crux still applies."))
        tables_src = nums.get("tables") if isinstance(nums.get("tables"), dict) else {}

        files = {consistency._table_id(rel): (rel, text)
                 for rel, text in consistency._table_files(view)}
        by_no, _by_stem = consistency._manuscript_table_map(view)

        opts = cfg.builtin.get(check_id, {}) if isinstance(cfg.builtin, dict) else {}
        require_all = bool(opts.get("require_all", False)) if isinstance(opts, dict) else False

        violations: list[Location] = []
        first_ev: Evidence | None = None
        compared = 0
        msgs: list[str] = []

        def _ev(q, expected, found):
            nonlocal first_ev
            if first_ev is None:
                first_ev = Evidence(quantity=q, expected=str(expected)[:200],
                                    found=str(found)[:200])

        covered_nos: set[int] = set()
        for tkey in sorted(layouts):
            layout = layouts[tkey]
            if not isinstance(layout, dict):
                violations.append(Location(file="numbers_artifact", table=tkey,
                                           cell="LAYOUT_NOT_OBJECT", quantity=tkey))
                _ev(tkey, "a layout object", type(layout).__name__)
                msgs.append(f"{tkey}: layout is not an object")
                continue
            stem = layout.get("fragment")
            if not stem or not isinstance(stem, str):
                violations.append(Location(file="numbers_artifact", table=tkey,
                                           cell="NO_FRAGMENT_DECLARED", quantity=tkey))
                _ev(tkey, "a 'fragment' stem", "absent")
                msgs.append(f"{tkey}: layout declares no fragment stem")
                continue

            no = _paper_no(tkey)
            if no is not None:
                covered_nos.add(no)
            # An UNNUMBERED layout may not bind a fragment the manuscript numbers:
            # that fragment's certification must go through its canonical paper-
            # Table key so the order cross-check and coverage accounting apply —
            # otherwise an appendix-style key could byte-certify a main table
            # against the wrong value set with no order check at all.
            if no is None and by_no and stem in set(by_no.values()):
                violations.append(Location(file=stem, table=tkey,
                                           cell="UNNUMBERED_MANUSCRIPT_FRAGMENT",
                                           quantity=tkey))
                _ev(tkey, f"a canonical 'Table N' layout key for manuscript "
                          f"fragment '{stem}'", f"unnumbered key {tkey!r}")
                msgs.append(f"{tkey}: unnumbered layout binds manuscript fragment "
                            f"'{stem}'; key it by its paper Table number")
                continue
            # The manuscript's table ORDER is the spine: a layout claiming a paper
            # number whose manuscript slot is a different fragment (or no slot at
            # all) would certify the wrong file.
            if by_no and no is not None and by_no.get(no) != stem:
                violations.append(Location(file=stem, table=tkey,
                                           cell="MANUSCRIPT_ORDER_MISMATCH",
                                           quantity=tkey))
                _ev(f"{tkey} fragment", by_no.get(no, "<no such manuscript table>"), stem)
                msgs.append(f"{tkey}: layout names fragment '{stem}' but the "
                            f"manuscript's table {no} is "
                            f"'{by_no.get(no, '<absent>')}'")
                continue

            # STRICT shared-key contract (mirrors tablegen.render_all): the layout
            # key must exist verbatim under 'tables'. No fuzzy fallback — a loose
            # lookup could silently bind a layout to the wrong value set.
            rows = tables_src.get(tkey)
            if not isinstance(rows, dict):
                violations.append(Location(file="numbers_artifact", table=tkey,
                                           cell="NO_TABLE_VALUES", quantity=tkey))
                _ev(tkey, "a 'tables' entry under the SAME key (the shared "
                          "numeric source)", "absent")
                msgs.append(f"{tkey}: no 'tables' entry under the same key")
                continue

            if stem not in files:
                violations.append(Location(file=stem, table=tkey,
                                           cell="FRAGMENT_FILE_ABSENT", quantity=tkey))
                _ev(tkey, f"fragment file '{stem}' in the output partition", "absent")
                msgs.append(f"{tkey}: fragment file '{stem}' is absent")
                continue

            try:
                rendered = tablegen.render_fragment(layout, rows, table_name=tkey)
            except tablegen.TableGenError as exc:
                # Fail-closed: a defective layout/value set cannot certify anything.
                violations.append(Location(file=stem, table=tkey,
                                           cell="RENDER_ERROR", quantity=tkey))
                _ev(tkey, "a renderable layout", str(exc))
                msgs.append(f"{tkey}: render error: {exc}")
                continue

            rel, disk = files[stem]
            want = tablegen.normalize_text(rendered)
            got = tablegen.normalize_text(disk)
            if want != got:
                for line_no, w, g in _first_diffs(want, got, _MAX_DIFF_LOCATIONS):
                    violations.append(Location(file=rel, line=line_no, table=tkey,
                                               cell="REGEN_MISMATCH", quantity=tkey))
                    _ev(f"{tkey} ({stem}) line {line_no}", w, g)
                msgs.append(f"{tkey}: fragment '{stem}' differs from its rendering")
                continue
            compared += 1

        ungenerated: list[str] = []
        if by_no:
            ungenerated = [f"Table {no}" for no in sorted(by_no) if no not in covered_nos]
        if require_all and ungenerated:
            for tname in ungenerated:
                violations.append(Location(file="numbers_artifact", table=tname,
                                           cell="NO_LAYOUT", quantity=tname))
            _ev("require_all coverage", "a layout for every manuscript table",
                f"{len(ungenerated)} table(s) without one")
            msgs.append(f"require_all: {len(ungenerated)} manuscript table(s) have no "
                        f"layout: {', '.join(ungenerated[:8])}")

        if violations:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                evidence=first_ev, locations=violations, confidence=1.0,
                message=("generated-fragment certification failed (fail-closed): "
                         + "; ".join(msgs[:8])
                         + ". Regenerate fragments from numbers.json (python "
                           "tablegen.py --numbers ... --tables-dir ...) or fix the "
                           "layout/source values."))
        if compared == 0:
            return CheckResult(
                check_id=check_id, tier=Tier.STATIC, status=CheckStatus.FAIL,
                confidence=1.0,
                message=("'layouts' is present but certified 0 tables; nothing "
                         "regenerated identically, so no fragment is certified."))
        note = ""
        if ungenerated:
            note = (f"; {len(ungenerated)} manuscript table(s) not generation-"
                    f"certified ({', '.join(ungenerated[:8])}) — the parse-and-"
                    f"compare crux still covers them")
        return CheckResult(
            check_id=check_id, tier=Tier.STATIC, status=CheckStatus.PASS,
            confidence=1.0,
            message=(f"{compared} table(s) regenerate byte-identically from the "
                     f"computed source (displayed == computed by construction)"
                     + note))
    return run


def get_checks(cfg: Config) -> list[CheckSpec]:
    """Return the generation catalog (one check, Tier.STATIC)."""
    return [
        CheckSpec(
            id=_CHECK_ID,
            tier=Tier.STATIC,
            kind="python",
            params={},
            source="builtin",
            run=_fragment_regeneration(_CHECK_ID),
        )
    ]
