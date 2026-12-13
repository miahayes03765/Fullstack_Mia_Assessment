"""Compare quote outputs with answer keys and write evaluation metrics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from app.config import BASE_DIR, EVALUATION_DIR, OUTPUT_DIR

ANSWER_KEY_DIR = BASE_DIR / "answer_key"
KEYED_OUTPUTS = (
    "rfq_01_email.json",
    "rfq_02_clearwater.json",
    "rfq_03_tricounty.json",
)
THRESHOLD = 0.8


def evaluate_outputs(
    output_dir: Path = OUTPUT_DIR,
    answer_key_dir: Path = ANSWER_KEY_DIR,
    evaluation_dir: Path = EVALUATION_DIR,
) -> dict[str, Any]:
    comparisons: list[dict[str, Any]] = []
    extraction_hits = 0
    extraction_total = 0
    predicted_matches = 0
    correct_matches = 0
    expected_matches = 0
    customer_hits = 0
    customer_total = 0

    for filename in KEYED_OUTPUTS:
        expected = json.loads((answer_key_dir / filename).read_text(encoding="utf-8"))
        actual_path = output_dir / filename
        actual = json.loads(actual_path.read_text(encoding="utf-8")) if actual_path.is_file() else {}
        customer_total += 1
        customer_ok = actual.get("customer_id") == expected.get("customer_id")
        if customer_ok:
            customer_hits += 1

        expected_lines = expected.get("lines") or []
        actual_lines = actual.get("lines") or []
        extraction_total += max(len(expected_lines), len(actual_lines))
        for index, expected_line in enumerate(expected_lines):
            actual_line = actual_lines[index] if index < len(actual_lines) else {}
            quantity_ok = _same_number(actual_line.get("quantity"), expected_line.get("quantity"))
            unit_ok = (actual_line.get("unit") or None) == (expected_line.get("unit") or None)
            extracted_ok = bool(actual_line) and quantity_ok and unit_ok
            if extracted_ok:
                extraction_hits += 1

            expected_part = expected_line.get("expected_part_number")
            predicted_part = actual_line.get("ridgeline_part_number")
            if expected_part:
                expected_matches += 1
            if predicted_part:
                predicted_matches += 1
            part_ok = predicted_part == expected_part
            if predicted_part and expected_part and predicted_part == expected_part:
                correct_matches += 1

            comparisons.append(
                {
                    "rfq_id": expected.get("rfq_id"),
                    "line": expected_line.get("line"),
                    "as_written": actual_line.get("as_written") or expected_line.get("as_written"),
                    "expected_quantity": expected_line.get("quantity"),
                    "actual_quantity": actual_line.get("quantity"),
                    "quantity_ok": quantity_ok,
                    "expected_unit": expected_line.get("unit"),
                    "actual_unit": actual_line.get("unit"),
                    "unit_ok": unit_ok,
                    "expected_part_number": expected_part,
                    "actual_part_number": predicted_part,
                    "part_ok": part_ok,
                    "expected_match_method": expected_line.get("match_method"),
                    "actual_match_method": actual_line.get("match_method"),
                    "method_ok": (actual_line.get("match_method") or None) == (expected_line.get("match_method") or None),
                    "expected_flags": expected_line.get("flags") or [],
                    "actual_flags": actual_line.get("flags") or [],
                    "flags_ok": set(actual_line.get("flags") or []) == set(expected_line.get("flags") or []),
                    "customer_ok": customer_ok,
                    "correct": extracted_ok and part_ok,
                    "note": actual_line.get("note"),
                }
            )
        for extra_index in range(len(expected_lines), len(actual_lines)):
            extra = actual_lines[extra_index]
            comparisons.append(
                {
                    "rfq_id": expected.get("rfq_id"),
                    "line": extra.get("line"),
                    "as_written": extra.get("as_written"),
                    "expected_quantity": None,
                    "actual_quantity": extra.get("quantity"),
                    "quantity_ok": False,
                    "expected_unit": None,
                    "actual_unit": extra.get("unit"),
                    "unit_ok": False,
                    "expected_part_number": None,
                    "actual_part_number": extra.get("ridgeline_part_number"),
                    "part_ok": False,
                    "expected_match_method": None,
                    "actual_match_method": extra.get("match_method"),
                    "method_ok": False,
                    "expected_flags": [],
                    "actual_flags": extra.get("flags") or [],
                    "flags_ok": False,
                    "customer_ok": customer_ok,
                    "correct": False,
                    "note": "extra line not present in the answer key",
                }
            )

    extraction_accuracy = _ratio(extraction_hits, extraction_total)
    match_precision = _ratio(correct_matches, predicted_matches)
    match_recall = _ratio(correct_matches, expected_matches)
    line_accuracy = _ratio(sum(1 for row in comparisons if row["correct"]), len(comparisons))
    results = {
        "threshold": THRESHOLD,
        "extraction_accuracy": extraction_accuracy,
        "match_precision": match_precision,
        "match_recall": match_recall,
        "additional_metrics": {
            "line_accuracy": line_accuracy,
            "customer_accuracy": _ratio(customer_hits, customer_total),
            "keyed_lines": len(comparisons),
            "correct_lines": sum(1 for row in comparisons if row["correct"]),
            "passed": extraction_accuracy >= THRESHOLD and match_precision >= THRESHOLD and match_recall >= THRESHOLD,
        },
    }

    unkeyed = _unkeyed_summary(output_dir)
    report = {
        "results": results,
        "comparisons": comparisons,
        "unkeyed_outputs": unkeyed,
    }
    evaluation_dir.mkdir(parents=True, exist_ok=True)
    (evaluation_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    (evaluation_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def format_report(report: dict[str, Any]) -> str:
    results = report["results"]
    metrics = results["additional_metrics"]
    lines = [
        "Ridgeline quote desk evaluation",
        f"threshold: {results['threshold']}",
        f"extraction_accuracy: {results['extraction_accuracy']:.3f}",
        f"match_precision: {results['match_precision']:.3f}",
        f"match_recall: {results['match_recall']:.3f}",
        f"line_accuracy: {metrics['line_accuracy']:.3f}",
        f"customer_accuracy: {metrics['customer_accuracy']:.3f}",
        f"correct_lines: {metrics['correct_lines']}/{metrics['keyed_lines']}",
        f"passed: {metrics['passed']}",
        "",
        "Keyed line comparison",
        "rfq | line | qty | unit | part | method | flags | result",
    ]
    for row in report["comparisons"]:
        status = "PASS" if row["correct"] else "FAIL"
        lines.append(
            f"{row['rfq_id']} | {row['line']} | "
            f"{row['actual_quantity']} vs {row['expected_quantity']} {'ok' if row['quantity_ok'] else 'diff'} | "
            f"{row['actual_unit']} vs {row['expected_unit']} {'ok' if row['unit_ok'] else 'diff'} | "
            f"{row['actual_part_number']} vs {row['expected_part_number']} {'ok' if row['part_ok'] else 'diff'} | "
            f"{row['actual_match_method']} vs {row['expected_match_method']} {'ok' if row['method_ok'] else 'diff'} | "
            f"{row['actual_flags']} vs {row['expected_flags']} {'ok' if row['flags_ok'] else 'diff'} | "
            f"{status} | {row['as_written']}"
        )
    lines.append("")
    lines.append("Unkeyed outputs")
    for item in report["unkeyed_outputs"]:
        lines.append(
            f"{item['rfq_id']} | customer {item['customer_id']} | lines {item['line_count']} | "
            f"review {item['needs_review_count']} | parts {item['matched_parts']}"
        )
        for line in item["lines"]:
            lines.append(
                f"  {line['line']}: {line['as_written']} | qty {line['quantity']} {line['unit']} | "
                f"{line['ridgeline_part_number']} | {line['match_method']} | flags {line['flags']}"
            )
    return "\n".join(lines) + "\n"


def _unkeyed_summary(output_dir: Path) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for path in sorted(output_dir.glob("rfq_*.json")):
        if path.name in KEYED_OUTPUTS:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        lines = data.get("lines") or []
        summary.append(
            {
                "rfq_id": data.get("rfq_id"),
                "customer_id": data.get("customer_id"),
                "customer_name": data.get("customer_name"),
                "line_count": len(lines),
                "needs_review_count": sum(1 for line in lines if line.get("needs_review")),
                "matched_parts": [line.get("ridgeline_part_number") for line in lines],
                "lines": lines,
                "non_item_rows": data.get("non_item_rows") or [],
            }
        )
    return summary


def _same_number(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    try:
        return float(left) == float(right)
    except (TypeError, ValueError):
        return False


def _ratio(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 0.0
    return round(numerator / denominator, 4)
