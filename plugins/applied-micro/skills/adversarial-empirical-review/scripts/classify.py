"""Independent category classifier (guards the non-dismissable gate).

Per spec §4/§6, every residual's category is re-derived by a fresh, independent
agent so the reviewer cannot defuse the consequential gate by mislabelling an
identification/specification/causal-overclaim critique as ordinary prose. The
classifier is a Codex agent (family ``"codex"``) given ONLY the disputed claim
and the target text inline; it picks a category from the fixed taxonomy.

``merge_classification`` combines the reviewer's tag and the classifier's tag with
an escalation-on-disagreement rule: the effective category is treated as
*consequential* when either tag is in ``CONSEQUENTIAL_CLASSES`` OR the two tags
differ. The effective category resolves to the consequential one when applicable
(reviewer's if it is consequential, else the classifier's), otherwise to the
reviewer's category.
"""

from __future__ import annotations

import json

from contracts import (
    AgentRequest,
    Classification,
    CONSEQUENTIAL_CLASSES,
    Critique,
    RunPaths,
)

#: The fixed category taxonomy the classifier must choose from.
CLASSIFIER_CATEGORIES: tuple[str, ...] = (
    "identification",
    "specification",
    "causal_overclaim",
    "presentation",
    "interpretation",
    "other",
)


def _target_text(critique: Critique) -> str:
    """Render the critique's target locations as a compact inline block.

    The classifier needs the claim plus enough of the target to categorize; we
    pass the structured locations rather than reading any file, keeping the
    classifier self-contained (no file reads) and independent of the workspace.
    """
    lines: list[str] = []
    for loc in critique.target_locations:
        parts = [f"file={loc.file}"]
        if loc.line is not None:
            parts.append(f"line={loc.line}")
        if loc.table:
            parts.append(f"table={loc.table}")
        if loc.cell:
            parts.append(f"cell={loc.cell}")
        if loc.quantity:
            parts.append(f"quantity={loc.quantity}")
        lines.append("  - " + ", ".join(parts))
    return "\n".join(lines) if lines else "  (no explicit target locations)"


def build_classifier_request(critique: Critique, run: RunPaths) -> AgentRequest:
    """Build the AgentRequest for the independent category classifier.

    Role ``"classifier"``, family ``"codex"``. The full instruction + the disputed
    claim + the (inline) target description are packed into ``inline`` so the
    classifier needs no file read. The agent must write a one-line JSON
    ``{"category": "<one-of-taxonomy>"}`` to ``output_path``.

    The reviewer's own category is deliberately NOT included in the payload so the
    classification is independent.
    """
    safe_cid = str(critique.id).replace("/", "_").replace("\\", "_")
    out_path = str((run.artifacts / f"classification_{safe_cid}.json"))
    work_dir = str(run.judge_scratch / f"classifier_{safe_cid}")

    categories = ", ".join(CLASSIFIER_CATEGORIES)
    payload = (
        "You are an independent methodology classifier for an empirical-research "
        "critique. Read the disputed claim and the target description below and "
        "assign EXACTLY ONE category from this closed set:\n"
        f"  {categories}\n\n"
        "Definitions:\n"
        "  identification   - the critique concerns the causal-identification "
        "strategy (exogeneity, instrument validity, selection, confounding, "
        "parallel trends, etc.).\n"
        "  specification    - the critique concerns the econometric specification "
        "(functional form, controls, fixed effects, clustering, estimator choice).\n"
        "  causal_overclaim - the critique is that a causal claim outruns what the "
        "design/evidence supports.\n"
        "  presentation     - formatting, table/figure layout, rounding, notation, "
        "cross-reference, or typographic issues.\n"
        "  interpretation   - the substantive reading/wording of a result that is "
        "not itself a causal overclaim.\n"
        "  other            - none of the above.\n\n"
        "Decide solely from the text provided; do NOT read any files. Output ONLY a "
        'single JSON object on one line: {"category": "<one of the categories>"}.\n\n'
        "----- DISPUTED CLAIM -----\n"
        f"{(critique.claim or '').strip()}\n\n"
        "----- TARGET -----\n"
        f"{_target_text(critique)}\n"
    )

    return AgentRequest(
        role="classifier",
        family="codex",
        prompt_path=None,
        input_paths=[],
        output_path=out_path,
        inline=payload,
        no_network=True,
        cwd=work_dir,
        meta={
            "critique_id": str(critique.id),
            "categories": list(CLASSIFIER_CATEGORIES),
        },
    )


def merge_classification(
    critique: Critique,
    classifier_category: str,
) -> Classification:
    """Combine reviewer and classifier categories with escalation-on-disagreement.

    ``consequential`` is True if EITHER the reviewer's category or the classifier's
    category is in ``CONSEQUENTIAL_CLASSES``, OR the two categories differ.

    ``effective_category``:
      * the consequential category when ``consequential`` is True (the reviewer's
        if it is itself consequential, otherwise the classifier's if that is
        consequential, otherwise the reviewer's — covering the "they merely
        differ" case where neither is consequential);
      * the reviewer's category otherwise.
    """
    reviewer_category = critique.category
    rc = classifier_category

    reviewer_conseq = reviewer_category in CONSEQUENTIAL_CLASSES
    classifier_conseq = rc in CONSEQUENTIAL_CLASSES
    differ = reviewer_category != rc

    consequential = reviewer_conseq or classifier_conseq or differ

    if reviewer_conseq:
        effective = reviewer_category
    elif classifier_conseq:
        effective = rc
    else:
        # Either they agree on a non-consequential category, or they merely
        # differ without either being consequential; default to the reviewer's
        # tag (the disagreement still forces consequential handling via the flag).
        effective = reviewer_category

    return Classification(
        critique_id=str(critique.id),
        reviewer_category=reviewer_category,
        classifier_category=rc,
        effective_category=effective,
        consequential=consequential,
    )
