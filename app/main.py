"""Entry point for the Ridgeline Quote Desk pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.config import EVALUATION_DIR, OUTPUT_DIR, RFQ_DIR, ensure_directories
from app.services.evaluate import evaluate_outputs, format_report
from app.services.pipeline import write_outputs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process Ridgeline RFQ files into quote JSON.")
    parser.add_argument("--rfq-dir", type=Path, default=RFQ_DIR, help="Directory containing RFQ source files")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="Directory for quote JSON outputs")
    parser.add_argument("--evaluate", action="store_true", help="Compare keyed outputs with answer keys")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ensure_directories()
    written = write_outputs(args.rfq_dir, args.output_dir)
    print(f"Wrote {len(written)} quote files to {args.output_dir}")
    for path in written:
        print(f"  {path.name}")
    if args.evaluate or True:
        report = evaluate_outputs(output_dir=args.output_dir)
        rendered = format_report(report)
        (EVALUATION_DIR / "report.txt").write_text(rendered, encoding="utf-8")
        print()
        print(rendered, end="")
        print("Evaluation written to evaluation/results.json, evaluation/report.json, and evaluation/report.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
