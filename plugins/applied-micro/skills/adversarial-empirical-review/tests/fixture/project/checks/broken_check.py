from __future__ import annotations

from contracts import CheckSpec, Tier


def _run(_view, _cfg):
    raise RuntimeError("intentional acceptance fixture broken check")


def get_checks(_cfg):
    return [
        CheckSpec(
            id="project.broken_check",
            tier=Tier.STATIC,
            kind="python",
            params={"fixture_defect": "intentional_raise"},
            source="project",
            run=_run,
        )
    ]
