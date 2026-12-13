# Ridgeline Quote Desk

Ridgeline Quote Desk reads customer RFQ files and writes one structured quote JSON file per request. The pipeline extracts line items, matches them to the Ridgeline catalog, and flags anything that needs a person to review. It does not generate prices, send quotes, or approve orders.

## Repository

https://github.com/miahayes03765/Fullstack_Mia_Assessment.git

The application is a modular Python package under `app/`.

| Path | Role |
| --- | --- |
| `app/main.py` | CLI entry point. Discovers RFQs, runs the pipeline, and inspects outputs. |
| `app/config.py` | Project paths, the six assessment RFQ names, and environment settings. |
| `app/schemas/rfq.py` | Pydantic models `RFQLine`, `RFQOutput`, and `MatchMethod`. |
| `app/parsers/` | Format parsers for email text, PDF, Excel, and images. |
| `app/services/extraction_service.py` | Converts a parsed document into ordered RFQ lines. |
| `app/services/matching_service.py` | Matches extracted lines to catalog parts. |
| `app/services/validation_service.py` | Validates quantities, units, match methods, and confidence. |
| `app/services/confidence_service.py` | Applies the review threshold and mandatory review rules. |
| `app/services/catalog.py` | Loads products, cross-references, and customers. |
| `app/services/pipeline.py` | Orchestrates parse, extract, validate, match, review, and JSON output. |
| `app/services/evaluate.py` | Offline comparison of keyed outputs against `answer_key/`. |
| `rfqs/` | Source RFQ files. |
| `products.csv`, `cross_reference.csv`, `customers.csv` | Authoritative catalog and customer data. |
| `outputs/` | One JSON result per RFQ. |
| `evaluation/` | Metrics, reports, and pipeline logs. |
| `tests/` | Schema, parser, extraction, matching, validation, and confidence tests. |
| `answer_key/` | Expected results for the three keyed RFQs. Used only by evaluation. |

Source RFQs:

- `rfq_01_email.txt`
- `rfq_02_clearwater.pdf`
- `rfq_03_tricounty.xlsx`
- `rfq_04_handwritten.png`
- `rfq_05_forwarded_chain.txt`
- `rfq_06_messy.txt`

## How to Run

Python 3.9 or later is required.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` if you want local environment values. The current pipeline does not call an external model. Keep real secrets out of git. `.env` is ignored.

Run the full pipeline from the repository root:

```bash
python -m app.main
```

Optional paths:

```bash
python -m app.main --rfq-dir rfqs --output-dir outputs
```

The command writes these files:

- `outputs/rfq_01_email.json`
- `outputs/rfq_02_clearwater.json`
- `outputs/rfq_03_tricounty.json`
- `outputs/rfq_04_handwritten.json`
- `outputs/rfq_05_forwarded_chain.json`
- `outputs/rfq_06_messy.json`

It also writes `evaluation/pipeline_log.txt`. Source RFQ files are left unchanged. A successful inspection exits with status 0 and reports that quotes were not sent, prices were not generated, and answer keys were not read.

Run the tests:

```bash
python -m pytest tests -q
```

Write evaluation metrics after the outputs exist:

```bash
python -c "from app.services.evaluate import evaluate_outputs, format_report; from pathlib import Path; report = evaluate_outputs(); Path('evaluation/report.txt').write_text(format_report(report), encoding='utf-8')"
```

That step reads `answer_key/` and writes `evaluation/results.json`, `evaluation/report.json`, and `evaluation/report.txt`.

Check submission format:

```bash
python check_submission.py
```

## Approach

Each RFQ is processed on its own. Discovery uses the six assessment file names in a stable order. Format detection uses the file suffix, then `parse_document` sends the file to the matching parser.

Parsing stays separate from extraction and matching.

- Email parsing reads plain text, keeps headers, and preserves forwarded chains plus later instructions.
- PDF parsing uses pypdf and extracts text page by page. Empty pages and scanned pages are recorded. OCR is not performed.
- Excel parsing uses openpyxl, keeps row order, maps item columns, omits pricing columns, and treats delivery notes as non-item rows.
- Image parsing is an intentional stub. It returns a preview-required result with `ocr_performed` set to false.

Shared parser checks require the file to exist, match an allowed type, and stay within size limits: 2 MB for text, 10 MB for PDF and Excel, and 15 MB for images. Malformed files return structured errors. Parsers refuse paths under `answer_key` and refuse to read `products.csv`.

Extraction turns the parsed document into validated `RFQLine` objects. It keeps original order and the original `as_written` text. Quantity and unit stay null when they cannot be identified reliably. Lines that cannot be parsed are kept and flagged. Non-item text is stored separately in `non_item_rows`. Forwarded corrections update quantity or matching context and leave the original line text in place. Missing information is left empty.

Matching is a separate step and follows this order:

1. A direct Ridgeline part number, verified against `products.csv`.
2. A competitor part number from `cross_reference.csv`, then verification that the mapped Ridgeline part exists.
3. Description matching from normalized text and product attributes. Candidates with conflicting critical attributes are rejected. More than one remaining candidate is treated as ambiguous and left unmatched.

Matching does not rely on fuzzy text similarity alone. Requests that depend on a previous order or an unspecified usual item are flagged for review. Discontinued products are inspected by status. A replacement is used only when `replaced_by` names an active catalog part, and the line is flagged `discontinued_replaced`. Unknown products stay unmatched. Unavailable products are flagged. Part numbers are taken only from the catalog.

Validation checks that a present quantity is positive, that units and match methods are allowed, and that confidence stays between 0 and 1. Unknown values become null. The original description is preserved. Invalid lines stay in the result with structured errors and review flags.

Confidence uses the score from matching. The default review threshold is 0.80 and can be overridden with `CONFIDENCE_THRESHOLD`. Mandatory review conditions override the score, including missing or ambiguous quantity, unknown products, conflicting specifications, discontinued substitutions, stubbed image processing, and unparsed lines. A confidence score is never treated as proof that a line is correct.

Customer identity is resolved from document text against `customers.csv`, using the customer name or a known sender hint. The stored identity must exist in that catalog. Otherwise `customer_id` and `customer_name` stay null.

Each output contains `rfq_id`, `customer_id`, `customer_name`, `lines`, and `non_item_rows`. Each line contains `line`, `as_written`, `quantity`, `unit`, `ridgeline_part_number`, `match_method`, `confidence`, `needs_review`, `flags`, and `note`. JSON is written deterministically, with stable names and rounded confidence values.

## Evaluation

Evaluation compares the three keyed outputs with `answer_key/rfq_01_email.json`, `answer_key/rfq_02_clearwater.json`, and `answer_key/rfq_03_tricounty.json`. The pipeline itself does not read those files.

Current keyed results in `evaluation/results.json`:

| Metric | Value |
| --- | --- |
| threshold | 0.8 |
| extraction_accuracy | 1.0 |
| match_precision | 1.0 |
| match_recall | 1.0 |
| line_accuracy | 1.0 |
| customer_accuracy | 1.0 |
| correct_lines | 19 of 19 |
| passed | true |

`evaluation/report.txt` records the line-by-line comparison. The keyed set covers description matches, a direct Ridgeline part number, competitor cross-references, a discontinued replacement, a previous-order reference left for review, and a chlorine test kit that is not carried.

The unkeyed outputs are written for review rather than scored against an answer key:

- `rfq_04_handwritten.json` is a single stub line with `needs_review` true, because the handwritten image needs manual preview and OCR was not performed.
- `rfq_05_forwarded_chain.json` keeps the original line text and applies later instructions: the motor is matched as 5 HP, and the gasket quantity becomes 40.
- `rfq_06_messy.json` matches the lines that can be identified and flags the rest. Ambiguous glove quantity, an unmatched competitor equivalent, forklift tires that are not carried, and missing o-ring quantity stay visible for review.

Lines that still need a person include the last-order grease request, the discontinued fitting replacement, unknown products, missing quantities, and the handwritten image stub.

## Production

The production shape is a controlled batch pipeline with review gates. Parsers, extraction, matching, validation, and confidence handling stay in separate modules. Catalog data is authoritative. Review flags stop automatic approval.

```mermaid
flowchart TB
  subgraph ingress [Ingress]
    RFQ["RFQ files"]
    CLI["app/main.py"]
  end

  subgraph gate [Input controls]
    CHECK["Existence, type, size, magic bytes"]
    BLOCK["Reject answer_key paths and parser reads of products.csv"]
  end

  subgraph modules [Processing modules]
    PARSE["Format parsers"]
    EXTRACT["extraction_service"]
    VALIDATE["validation_service"]
    MATCH["matching_service"]
    CONF["confidence_service"]
    SCHEMA["RFQLine and RFQOutput"]
  end

  subgraph catalog [Authoritative data]
    PRODUCTS["products.csv"]
    XREF["cross_reference.csv"]
    CUSTOMERS["customers.csv"]
  end

  subgraph egress [Egress]
    JSON["outputs JSON"]
    REVIEW["Human review"]
    LOG["evaluation logs"]
  end

  RFQ --> CLI --> CHECK --> BLOCK --> PARSE --> EXTRACT --> VALIDATE --> MATCH --> VALIDATE --> CONF --> SCHEMA
  PRODUCTS --> MATCH
  XREF --> MATCH
  CUSTOMERS --> SCHEMA
  SCHEMA --> JSON
  SCHEMA --> REVIEW
  CLI --> LOG
```

Controls already enforced by this repository:

- Writes cannot overwrite a source RFQ, land in the RFQ directory, or land in `answer_key/`. The output directory cannot be the RFQ source directory.
- Source files are hashed before processing and checked again afterward.
- Match results omit list prices. Excel pricing columns are dropped. Output inspection fails if price fields appear.
- Invalid, ambiguous, and unmatched lines are retained with `needs_review` set, so a reviewer can see them.
- A failure on one RFQ writes a review fallback for that file and processing continues.
- `.env` is gitignored. Secrets belong in the local environment, not in source files.
- Quotes are not sent. Prices are not generated. Stock availability is not assumed.

A deployed quote desk should add authenticated job execution, allowlisted input and output directories, isolated parser workers with time and memory limits, a price-free catalog extract for matching, rejection of macro-enabled workbooks, and redacted logs with retention limits. Model credentials should stay out of the process until an LLM matching path is actually used. Human review remains the approval step before any quote is released.

