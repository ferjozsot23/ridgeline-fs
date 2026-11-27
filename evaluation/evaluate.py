"""Score outputs/ against answer_key/ for the RFQs that have one (rfq_01 to rfq_03).

This is the only code that reads answer_key/. The pipeline never does.

    python run_pipeline.py          # writes outputs/
    python evaluation/evaluate.py   # reads outputs/ + answer_key/, writes evaluation/results.json

Metrics (lines are compared by line number; a missing line counts as wrong):
  extraction_accuracy  quantity AND unit both equal the answer key / expected lines
  match_precision      proposed parts that are correct / parts proposed
  match_recall         expected parts proposed correctly / lines whose answer has a part
A part counts as "proposed" at threshold t when it is non-null and confidence >= t.
A line is "auto-accepted" at t when it has no flags and confidence >= t (i.e. not
needs_review); it is "correct" when part, quantity and unit all match the answer key.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quote_desk.match import REVIEW_BELOW  # noqa: E402  (the pipeline's operating threshold)

ANSWER_DIR = ROOT / "answer_key"
OUTPUT_DIR = ROOT / "outputs"
RESULTS = ROOT / "evaluation" / "results.json"
THRESHOLDS = [round(0.5 + 0.05 * i, 2) for i in range(10)]  # 0.50 .. 0.95


def _pairs() -> list[tuple[str, dict, dict | None]]:
    """(rfq_id, expected line, our line or None) for every expected line."""
    pairs = []
    for key_path in sorted(ANSWER_DIR.glob("*.json")):
        key = json.loads(key_path.read_text(encoding="utf-8"))
        out_path = OUTPUT_DIR / key_path.name
        ours = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {"lines": []}
        by_line = {l["line"]: l for l in ours.get("lines", [])}
        for exp in key["lines"]:
            pairs.append((key["rfq_id"], exp, by_line.get(exp["line"])))
    return pairs


def _extraction_ok(exp: dict, got: dict | None) -> bool:
    return got is not None and got.get("quantity") == exp["quantity"] and got.get("unit") == exp["unit"]


def _part_ok(exp: dict, got: dict | None) -> bool:
    return got is not None and got.get("ridgeline_part_number") == exp["expected_part_number"]


def _ratio(num: int, den: int) -> float:
    return round(num / den, 4) if den else 0.0


def score(pairs, threshold: float) -> dict:
    proposed = correct_proposed = 0
    auto = auto_correct = 0
    for _, exp, got in pairs:
        conf = (got or {}).get("confidence") or 0.0
        part = (got or {}).get("ridgeline_part_number")
        if part and conf >= threshold:
            proposed += 1
            correct_proposed += part == exp["expected_part_number"]
        if got and part and not got.get("flags") and conf >= threshold:
            auto += 1
            auto_correct += _part_ok(exp, got) and _extraction_ok(exp, got)

    expected_parts = sum(1 for _, exp, _ in pairs if exp["expected_part_number"])
    total = len(pairs)
    return {
        "threshold": threshold,
        "match_precision": _ratio(correct_proposed, proposed),
        "match_recall": _ratio(correct_proposed, expected_parts),
        "auto_accepted": auto,
        "auto_accepted_correct": auto_correct,
        "auto_accept_accuracy": _ratio(auto_correct, auto),
        "review_rate": _ratio(total - auto, total),
    }


def main() -> None:
    pairs = _pairs()
    total = len(pairs)
    extraction_ok = sum(_extraction_ok(exp, got) for _, exp, got in pairs)
    expected_null = [(exp, got) for _, exp, got in pairs if exp["expected_part_number"] is None]
    sweep = [score(pairs, t) for t in THRESHOLDS]
    operating = score(pairs, REVIEW_BELOW)

    print(f"{total} lines from {len({r for r, _, _ in pairs})} RFQs | "
          f"extraction accuracy {extraction_ok}/{total} = {_ratio(extraction_ok, total):.2f}\n")
    print(f"{'thresh':>6} {'prec':>6} {'recall':>6} {'auto':>5} {'auto_ok':>7} {'review%':>7}")
    for row in sweep:
        mark = "  <- pipeline" if row["threshold"] == REVIEW_BELOW else ""
        print(f"{row['threshold']:>6.2f} {row['match_precision']:>6.2f} {row['match_recall']:>6.2f} "
              f"{row['auto_accepted']:>5} {row['auto_accepted_correct']:>7} {row['review_rate'] * 100:>6.0f}%{mark}")

    mistakes = [
        f"{rfq} line {exp['line']}: expected {exp['expected_part_number']} {exp['quantity']} {exp['unit']}, "
        f"got {(got or {}).get('ridgeline_part_number')} {(got or {}).get('quantity')} {(got or {}).get('unit')}"
        for rfq, exp, got in pairs
        if not (_part_ok(exp, got) and _extraction_ok(exp, got))
    ]
    if mistakes:
        print("\nLines not fully correct:\n  " + "\n  ".join(mistakes))

    results = {
        "threshold": REVIEW_BELOW,
        "extraction_accuracy": _ratio(extraction_ok, total),
        "match_precision": operating["match_precision"],
        "match_recall": operating["match_recall"],
        "additional_metrics": {
            "lines_evaluated": total,
            "rfqs_evaluated": sorted({r for r, _, _ in pairs}),
            "auto_accepted": operating["auto_accepted"],
            "auto_accepted_correct": operating["auto_accepted_correct"],
            "auto_accept_accuracy": operating["auto_accept_accuracy"],
            "review_rate": operating["review_rate"],
            "unmatchable_lines": len(expected_null),
            "unmatchable_lines_left_null": sum(1 for _, got in expected_null if got and not got.get("ridgeline_part_number")),
            "threshold_sweep": sweep,
            "lines_not_fully_correct": mistakes,
        },
    }
    RESULTS.parent.mkdir(exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {RESULTS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
