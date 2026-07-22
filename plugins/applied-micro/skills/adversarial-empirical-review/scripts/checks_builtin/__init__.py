"""Built-in check catalog for adversarial-empirical-review.

Aggregates the built-in modules into a single list of CheckSpecs:

    consistency.py   -- Tier.STATIC : TABLE CELLS vs the computed source of truth
                        (table_source_agreement -- the table audit), manuscript<->
                        numbers agreement, x-refs, placeholders, stars, coef/SE/t,
                        sample sizes, precision.
    generation.py    -- Tier.STATIC : fragment_regeneration -- re-render each
                        table from numbers.json layouts (tablegen.py) and compare
                        byte-for-byte with the on-disk fragment, so displayed ==
                        computed by construction (no parser gaps).
    bounds.py        -- Tier.STATIC : R^2/p in [0,1], SE>0, proportions in [0,1],
                        df coherent with N.
    reproduction.py  -- Tier.REEXEC : reproducibility tolerance, no-divergence,
                        determinism (results produced by reexec.py).

A check is included unless explicitly disabled via config, i.e. it is included
when ``cfg.builtin.get(id, {}).get("enabled", True)`` is truthy (default enabled
when the id is unspecified in config) -- EXCEPT the prose-scanning checks in
``PROSE_SCANNING_CHECK_IDS``, which default to disabled and run only when
``battery.builtin`` sets ``enabled: true`` for them. The audit is an empirical
+ code review (committed LaTeX table cells versus freshly reproduced ones); the
manuscript is consulted only as the spine that maps paper Table numbers to
fragment files, never examined as prose.

Import convention (cwd is ``scripts/``):
    from checks_builtin import all_builtin_checks
"""

from __future__ import annotations

from contracts import CheckSpec, Config

from checks_builtin import bounds, consistency, generation, reproduction

#: The built-in modules, in a stable order. ``generation`` imports
#: ``consistency`` (shared helpers), so ``consistency`` must precede it here.
_MODULES = (consistency, generation, bounds, reproduction)


#: Checks that scan the manuscript prose. The audit certifies the empirical
#: chain -- committed table cells versus the cells a fresh pipeline run
#: reproduces -- and the manuscript's only role in it is the spine mapping
#: paper Table numbers to fragment files. These checks therefore default OFF
#: and require an explicit ``battery.builtin: {<id>: {enabled: true}}``.
PROSE_SCANNING_CHECK_IDS = frozenset({
    "builtin.manuscript_numbers_consistency",
    "builtin.cross_reference_integrity",
    "builtin.placeholder_scan",
})


def _enabled(cfg: Config, check_id: str) -> bool:
    """A built-in is enabled unless config explicitly sets enabled=False.

    ``cfg.builtin`` maps a check id to a dict of options; a missing id or a
    missing ``enabled`` key both default to enabled -- except for the
    prose-scanning checks in ``PROSE_SCANNING_CHECK_IDS``, which default to
    disabled and require an explicit ``enabled: true``.
    """
    default = check_id not in PROSE_SCANNING_CHECK_IDS
    try:
        entry = cfg.builtin.get(check_id, {})
    except Exception:
        return default
    if not isinstance(entry, dict):
        return bool(entry)
    return bool(entry.get("enabled", default))


def all_builtin_checks(cfg: Config) -> list[CheckSpec]:
    """Return every enabled built-in CheckSpec, aggregated across modules.

    Determinism: modules are queried in a fixed order and the result preserves
    catalog order; callers that need a canonical ordering should pass the result
    through ``battery.freeze`` (id-sorted).
    """
    specs: list[CheckSpec] = []
    seen: set[str] = set()
    for module in _MODULES:
        for spec in module.get_checks(cfg):
            if spec.id in seen:
                # Defensive: never emit duplicate ids across modules.
                continue
            if _enabled(cfg, spec.id):
                specs.append(spec)
                seen.add(spec.id)
    return specs


__all__ = ["all_builtin_checks"]
