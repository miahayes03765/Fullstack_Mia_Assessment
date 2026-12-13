"""Catalog and customer lookups used by matching. Prices stay out of results."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import CROSS_REFERENCE_CSV, CUSTOMERS_CSV, PRODUCTS_CSV


def _dict_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        lines = [line for line in handle if line.strip()]
    return list(csv.DictReader(lines))


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    category: str
    unit: str
    status: str
    replaced_by: str


@dataclass(frozen=True)
class CrossReference:
    competitor: str
    competitor_part_number: str
    ridgeline_part_number: str
    notes: str


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str


def load_products(path: Path = PRODUCTS_CSV) -> list[Product]:
    products: list[Product] = []
    for row in _dict_rows(path):
            products.append(
                Product(
                    part_number=row["part_number"].strip(),
                    description=row["description"].strip(),
                    category=row["category"].strip(),
                    unit=row["unit"].strip(),
                    status=row["status"].strip(),
                    replaced_by=(row.get("replaced_by") or "").strip(),
                )
            )
    return products


def load_cross_references(path: Path = CROSS_REFERENCE_CSV) -> list[CrossReference]:
    rows: list[CrossReference] = []
    for row in _dict_rows(path):
            rows.append(
                CrossReference(
                    competitor=row["competitor"].strip(),
                    competitor_part_number=row["competitor_part_number"].strip(),
                    ridgeline_part_number=row["ridgeline_part_number"].strip(),
                    notes=(row.get("notes") or "").strip(),
                )
            )
    return rows


def load_customers(path: Path = CUSTOMERS_CSV) -> list[Customer]:
    customers: list[Customer] = []
    for row in _dict_rows(path):
            customers.append(Customer(customer_id=row["customer_id"].strip(), name=row["name"].strip()))
    return customers


def products_by_part(products: list[Product]) -> dict[str, Product]:
    return {product.part_number.upper(): product for product in products}


def find_customer(text: str, customers: Optional[list[Customer]] = None) -> tuple[Optional[str], Optional[str]]:
    """Identify a customer from document text or a known sender hint."""
    catalog = customers if customers is not None else load_customers()
    haystack = text.lower()
    for customer in catalog:
        if customer.name.lower() in haystack:
            return customer.customer_id, customer.name

    domain_hints = (
        ("mesafab", "Mesa Fabrication"),
        ("clearwaterbottling", "Clearwater Bottling Co."),
        ("lakeshorefoods", "Lakeshore Foods"),
        ("granitepeakmining", "Granite Peak Mining"),
        ("tricounty", "Tri-County Water District"),
        ("kowalski", "Kowalski Machine Works"),
    )
    for hint, name in domain_hints:
        if hint in haystack:
            for customer in catalog:
                if customer.name == name:
                    return customer.customer_id, customer.name
    return None, None
