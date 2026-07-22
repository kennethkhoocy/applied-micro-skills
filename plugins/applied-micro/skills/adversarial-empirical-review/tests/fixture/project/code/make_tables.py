from __future__ import annotations

import csv
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "snapshot.csv"
TABLE = ROOT / "paper" / "tables" / "t1.tex"
NUMBERS = ROOT / "paper" / "numbers.json"


def _read_rows(path: Path) -> list[dict[str, float]]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows: list[dict[str, float]] = []
        for row in csv.DictReader(handle):
            rows.append(
                {
                    "unit": float(row["unit"]),
                    "treat": float(row["treat"]),
                    "outcome": float(row["outcome"]),
                }
            )
    return rows


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _sample_variance(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    avg = _mean(values)
    return sum((value - avg) ** 2 for value in values) / (len(values) - 1)


def _compute_numbers(rows: list[dict[str, float]]) -> dict[str, float | int]:
    treated = [row["outcome"] for row in rows if row["treat"] == 1.0]
    control = [row["outcome"] for row in rows if row["treat"] == 0.0]
    treated_mean = _mean(treated)
    control_mean = _mean(control)
    effect = treated_mean - control_mean
    se_effect = math.sqrt(
        _sample_variance(treated) / len(treated)
        + _sample_variance(control) / len(control)
    )
    return {
        "correct_control_mean": round(control_mean, 2),
        "correct_treated_mean": round(treated_mean, 2),
        "main_effect": round(effect, 2),
        "n_obs": len(rows),
        "se_effect": round(se_effect, 6),
        "treated_share": round(len(treated) / len(rows), 2),
    }


def _write_numbers(numbers: dict[str, float | int]) -> None:
    NUMBERS.write_text(
        json.dumps(numbers, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_table(numbers: dict[str, float | int]) -> None:
    lines = [
        r"\begin{tabular}{lr}",
        r"\hline",
        r"Quantity & Value \\",
        r"\hline",
        f"Main effect & {numbers['main_effect']:.2f} \\\\",
        f"Standard error & {numbers['se_effect']:.6f} \\\\",
        f"Control mean & {numbers['correct_control_mean']:.2f} \\\\",
        f"Treated mean & {numbers['correct_treated_mean']:.2f} \\\\",
        f"Observations & {numbers['n_obs']} \\\\",
        r"\hline",
        r"\end{tabular}",
        "",
    ]
    TABLE.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    rows = _read_rows(SNAPSHOT)
    numbers = _compute_numbers(rows)
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    NUMBERS.parent.mkdir(parents=True, exist_ok=True)
    _write_numbers(numbers)
    _write_table(numbers)


if __name__ == "__main__":
    main()
