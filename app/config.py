"""Project paths and runtime settings for the quote desk."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR
RFQ_DIR = BASE_DIR / "rfqs"
OUTPUT_DIR = BASE_DIR / "outputs"
EVALUATION_DIR = BASE_DIR / "evaluation"
PRODUCTS_CSV = BASE_DIR / "products.csv"
CUSTOMERS_CSV = BASE_DIR / "customers.csv"
CROSS_REFERENCE_CSV = BASE_DIR / "cross_reference.csv"

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

RFQ_FILES = (
    "rfq_01_email.txt",
    "rfq_02_clearwater.pdf",
    "rfq_03_tricounty.xlsx",
    "rfq_04_handwritten.png",
    "rfq_05_forwarded_chain.txt",
    "rfq_06_messy.txt",
)


def ensure_directories() -> None:
    """Create output folders used by the pipeline if they are missing."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    EVALUATION_DIR.mkdir(parents=True, exist_ok=True)
