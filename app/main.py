"""Entry point for the Ridgeline Quote Desk pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.config import OUTPUT_DIR, RFQ_DIR, ensure_directories
from app.services.pipeline import discover_rfq_files, inspect_outputs, run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process Ridgeline RFQ files into quote JSON.")
    parser.add_argument("--rfq-dir", type=Path, default=RFQ_DIR, help="Directory containing RFQ source files")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="Directory for quote JSON outputs")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Discover RFQs, run the pipeline, and report output inspection findings."""
    args = build_parser().parse_args(argv)
    ensure_directories()
    discovered = discover_rfq_files(args.rfq_dir)
    print(f"Discovered {len(discovered)} RFQ files in {args.rfq_dir}")
    for path in discovered:
        print(f"  {path.name}")

    results = run_pipeline(args.rfq_dir, args.output_dir)
    written = [result.output for result in results if result.output is not None]
    print(f"Wrote {len(written)} quote files to {args.output_dir}")
    for result in results:
        name = result.output.name if result.output is not None else "(not written)"
        print(f"  {result.source.name} [{result.detected_format}] -> {name}")
        for note in result.notes:
            print(f"    {note}")
        for error in result.errors:
            print(f"    error: {error}")

    findings = inspect_outputs(args.output_dir, results)
    print()
    if findings:
        print(f"Inspection found {len(findings)} issues")
        for finding in findings:
            print(f"  {finding}")
        return 1
    print("Inspection found no missing files or required fields.")
    print("Quotes were not sent. Prices were not generated. Answer keys were not read.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
