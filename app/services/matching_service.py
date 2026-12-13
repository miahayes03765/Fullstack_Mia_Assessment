"""Match extracted RFQ lines to catalog parts without prices or quote approval."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.schemas.rfq import RFQLine
from app.services.catalog import CrossReference, Product, load_cross_references, load_products, products_by_part
from app.services.extraction_service import ExtractionResult

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.80
PART_RE = re.compile(r"\b(RL\d+)\b", re.IGNORECASE)
INVALID_PART_RE = re.compile(r"\bRL[A-Z0-9-]*\b", re.IGNORECASE)
COMPETITOR_RE = re.compile(r"\b((?:APX|NF|MRD)[-A-Z0-9]+)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"[a-z0-9]+(?:[./-][a-z0-9]+)?", re.IGNORECASE)


@dataclass(frozen=True)
class MatchDecision:
    """Matching output fields for one extracted line."""

    ridgeline_part_number: Optional[str]
    match_method: Optional[str]
    confidence: Optional[float]
    needs_review: bool
    flags: list[str]
    note: Optional[str]


class MatchingCatalog:
    """Authoritative product and cross-reference data. Prices are not loaded into matches."""

    def __init__(
        self,
        products: Optional[list[Product]] = None,
        references: Optional[list[CrossReference]] = None,
    ) -> None:
        self.products = products if products is not None else load_products()
        self.references = references if references is not None else load_cross_references()
        self.by_part = products_by_part(self.products)
        self.by_competitor: dict[str, list[CrossReference]] = {}
        for row in self.references:
            self.by_competitor.setdefault(row.competitor_part_number.upper(), []).append(row)


def match_line(
    line: RFQLine,
    description: Optional[str] = None,
    catalog: Optional[MatchingCatalog] = None,
) -> RFQLine:
    """Match one extracted line and preserve the original request fields."""
    store = catalog or MatchingCatalog()
    decision = decide_match(line, description, store)
    flags = list(dict.fromkeys([*line.flags, *decision.flags]))
    note = _merge_notes(line.note, decision.note)
    needs_review = bool(flags) or decision.needs_review or line.needs_review
    matched = RFQLine(
        line=line.line,
        as_written=line.as_written,
        quantity=line.quantity,
        unit=line.unit,
        ridgeline_part_number=decision.ridgeline_part_number,
        match_method=decision.match_method if decision.ridgeline_part_number else None,
        confidence=decision.confidence if decision.ridgeline_part_number else decision.confidence,
        needs_review=needs_review,
        flags=flags,
        note=note,
    )
    logger.info(
        "line %s matched part=%s method=%s confidence=%s review=%s flags=%s",
        matched.line,
        matched.ridgeline_part_number,
        matched.match_method,
        matched.confidence,
        matched.needs_review,
        matched.flags,
    )
    return matched


def match_extraction(result: ExtractionResult, catalog: Optional[MatchingCatalog] = None) -> list[RFQLine]:
    """Match every extracted line independently and keep original order."""
    store = catalog or MatchingCatalog()
    matched: list[RFQLine] = []
    for index, line in enumerate(result.lines):
        description = result.descriptions[index] if index < len(result.descriptions) else None
        matched.append(match_line(line, description, store))
    return matched


def decide_match(line: RFQLine, description: Optional[str], catalog: MatchingCatalog) -> MatchDecision:
    if "stub" in line.flags:
        return MatchDecision(None, None, None, True, [], None)

    query = _query_text(line, description)
    if _needs_history(line.as_written):
        return _unresolved(
            ["needs_human_review"],
            "Requested product depends on a previous order or usual item and was not guessed.",
        )

    explicit = PART_RE.search(line.as_written) or PART_RE.search(description or "")
    if explicit:
        return _match_ridgeline_part(explicit.group(1).upper(), catalog)

    invalid = INVALID_PART_RE.search(line.as_written)
    if invalid and not PART_RE.fullmatch(invalid.group(0)):
        return _unresolved(
            ["needs_human_review", "invalid_part_number"],
            f"{invalid.group(0)} is not a valid Ridgeline part number.",
        )

    competitor = _competitor_part(line.as_written, description)
    if competitor:
        referenced = _match_cross_reference(competitor, query, catalog)
        if referenced is not None:
            return referenced

    return _match_description(query, catalog)


def _match_ridgeline_part(part_number: str, catalog: MatchingCatalog) -> MatchDecision:
    if not re.fullmatch(r"RL\d+", part_number):
        return _unresolved(
            ["needs_human_review", "invalid_part_number"],
            f"{part_number} is not a valid Ridgeline part number.",
        )
    product = catalog.by_part.get(part_number)
    if product is None:
        return _unresolved(
            ["needs_human_review", "not_carried"],
            f"{part_number} does not exist in the product catalog.",
        )
    return _resolve_product(product, catalog, "ridgeline_part_number", 0.99, None)


def _match_cross_reference(
    competitor: str,
    query: str,
    catalog: MatchingCatalog,
) -> Optional[MatchDecision]:
    matches = catalog.by_competitor.get(competitor.upper(), [])
    if not matches:
        return None
    if len(matches) > 1:
        chosen = _disambiguate_references(matches, query, catalog)
        if chosen is None:
            return _unresolved(
                ["needs_human_review", "ambiguous_match"],
                f"{competitor} maps to more than one Ridgeline part.",
            )
        matches = [chosen]

    row = matches[0]
    product = catalog.by_part.get(row.ridgeline_part_number.upper())
    if product is None:
        return _unresolved(
            ["needs_human_review", "not_carried"],
            f"{competitor} maps to {row.ridgeline_part_number}, which does not exist in the product catalog.",
        )
    note = None
    flags: list[str] = []
    if row.notes:
        note = f"Cross-reference note: {row.notes}"
        if row.notes.lower() in {"close sub", "dup? maria to confirm"}:
            flags.append("needs_human_review")
    decision = _resolve_product(product, catalog, "cross_reference", 0.95, note)
    if flags:
        decision = MatchDecision(
            decision.ridgeline_part_number,
            decision.match_method,
            decision.confidence,
            True,
            list(dict.fromkeys([*decision.flags, *flags])),
            decision.note,
        )
    return decision


def _match_description(query: str, catalog: MatchingCatalog) -> MatchDecision:
    normalized = _normalize(query)
    if not normalized:
        return _unresolved(["needs_human_review", "unresolved_product"], "No description was available to match.")

    survivors: list[Product] = []
    conflicts = 0
    for product in catalog.products:
        conflict = _attribute_conflict(normalized, product)
        if conflict:
            conflicts += 1
            continue
        if _attribute_support(normalized, product):
            survivors.append(product)

    if not survivors:
        partial = [
            product
            for product in catalog.products
            if not _attribute_conflict(normalized, product) and _shares_identifier(normalized, product)
        ]
        if len(partial) > 1:
            names = ", ".join(product.part_number for product in partial[:5])
            return _unresolved(
                ["needs_human_review", "ambiguous_match"],
                f"Multiple catalog products remain after attribute comparison: {names}.",
            )
        flags = ["not_carried", "needs_human_review"]
        return _unresolved(flags, "No catalog product matches the requested description and attributes.")

    if len(survivors) > 1:
        names = ", ".join(product.part_number for product in survivors[:5])
        return _unresolved(
            ["needs_human_review", "ambiguous_match"],
            f"Multiple catalog products remain after attribute comparison: {names}.",
        )

    product = survivors[0]
    confidence = _description_confidence(normalized, product)
    if confidence < CONFIDENCE_THRESHOLD:
        return _unresolved(
            ["needs_human_review", "unresolved_product"],
            "Description match confidence is below 0.80, so no part was selected.",
        )
    note = None
    if COMPETITOR_RE.search(query):
        note = "Competitor part was not in the cross-reference. Matched from the description."
    return _resolve_product(product, catalog, "description", confidence, note)


def _resolve_product(
    product: Product,
    catalog: MatchingCatalog,
    method: str,
    confidence: float,
    note: Optional[str],
) -> MatchDecision:
    status = product.status.strip().lower()
    flags: list[str] = []
    chosen = product
    review = False

    if status == "discontinued":
        replacement_id = product.replaced_by.strip().upper()
        replacement = catalog.by_part.get(replacement_id) if replacement_id else None
        if replacement is None or replacement.status.strip().lower() != "active":
            return MatchDecision(
                None,
                None,
                None,
                True,
                ["needs_human_review", "unavailable", "discontinued"],
                f"{product.part_number} is discontinued and has no active replacement.",
            )
        chosen = replacement
        flags.append("discontinued_replaced")
        review = True
        note = (
            f"{product.part_number} is discontinued and replaced by {replacement.part_number}."
            + (f" {note}" if note else "")
        )
    elif status != "active":
        flags.extend(["unavailable", "needs_human_review"])
        review = True
        note = f"{product.part_number} is marked {product.status} and is unavailable." + (f" {note}" if note else "")

    if confidence < CONFIDENCE_THRESHOLD:
        flags.append("needs_human_review")
        review = True

    return MatchDecision(
        chosen.part_number,
        method,
        round(confidence, 2),
        review or bool(flags),
        flags,
        note,
    )


def _disambiguate_references(
    matches: list[CrossReference],
    query: str,
    catalog: MatchingCatalog,
) -> Optional[CrossReference]:
    normalized = _normalize(query)
    kept: list[CrossReference] = []
    for row in matches:
        product = catalog.by_part.get(row.ridgeline_part_number.upper())
        if product is None:
            continue
        if _attribute_conflict(normalized, product):
            continue
        if _attribute_support(normalized, product) or _token_overlap(normalized, product) >= 2:
            kept.append(row)
    if len(kept) == 1:
        return kept[0]
    return None


def _attribute_conflict(query: str, product: Product) -> bool:
    description = _normalize(product.description)
    checks = (
        (_bearing_size(query), _bearing_size(description)),
        (_seal_type(query), _seal_type(description)),
        (_belt_code(query), _belt_code(description)),
        (_grade(query), _grade(description)),
        (_thread(query), _thread(description)),
        (_length(query), _product_length(description)),
        (_horsepower(query), _horsepower(description)),
        (_micron(query), _micron(description)),
        (
            _ring_size(query) if ("o-ring" in query or "o-rings" in query or "oring" in query) else None,
            _ring_size(description) if "o-ring" in description else None,
        ),
        (_glove_size(query), _glove_size(description)),
        (_size_inches(query), _catalog_size(description)),
    )
    for requested, actual in checks:
        if requested and actual and requested != actual:
            return True
    if "sealed" in query and _seal_type(description) == "zz":
        return True
    if "shield" in query and _seal_type(description) == "2rs":
        return True
    if ("food grade" in query or "food-grade" in query) and "food-grade" not in description and "food grade" not in description:
        return True
    if "brass" in query and "stainless" in description:
        return True
    if "stainless" in query and "brass" in description:
        return True
    if "cellulose" in query and "glass" in description:
        return True
    if "glass" in query and "cellulose" in description:
        return True
    if "nitrile" in query and "glove" in query and "cut-resistant" in description:
        return True
    return False


def _attribute_support(query: str, product: Product) -> bool:
    description = _normalize(product.description)
    required = [
        _bearing_size(query),
        _belt_code(query),
        _thread(query),
        _horsepower(query),
        _ring_size(query) if ("o-ring" in query or "oring" in query or "o ring" in query) else None,
    ]
    present = [item for item in required if item]
    if present and not all(
        item in description or item.replace("-", "") in description.replace("-", "") for item in present
    ):
        return False

    if _bearing_size(query) and not (_seal_type(query) or "sealed" in query or "shield" in query):
        return False
    if _bearing_size(query) and "sealed" in query and _seal_type(description) != "2rs":
        return False
    if _belt_code(query) and _belt_code(query) != _belt_code(description):
        return False
    if _thread(query) and _grade(query) and _length(query):
        return (
            _thread(query) == _thread(description)
            and _grade(query) == _grade(description)
            and _length(query) == _product_length(description)
        )
    bolt_diameter = re.search(r"\b(\d+/\d+)\b", query)
    if ("bolt" in query or "screw" in query) and bolt_diameter and _grade(query) and _length(query):
        return (
            "hex cap screw" in description
            and bolt_diameter.group(1) in description
            and _grade(query) == _grade(description)
            and _length(query) == _product_length(description)
        )
    if _horsepower(query):
        return _horsepower(query) == _horsepower(description) and "motor" in description
    if _ring_size(query) and ("o-ring" in query or "o-rings" in query):
        return _ring_size(query) == _ring_size(description)
    if _micron(query) and "filter" in query or _micron(query) and "element" in query:
        return _micron(query) == _micron(description) and (
            ("cellulose" in query and "cellulose" in description)
            or ("glass" in query and "glass" in description)
            or ("cellulose" not in query and "glass" not in query)
        )
    if "gasket" in query and _size_inches(query):
        return "gasket" in description and _size_inches(query) == _catalog_size(description)
    if "valve" in query and _size_inches(query):
        material_ok = True
        if "brass" in query:
            material_ok = "brass" in description
        if "stainless" in query or "316" in query:
            material_ok = "stainless" in description
        port_ok = True
        if "full port" in query or re.search(r"\bfp\b", query):
            port_ok = "full port" in description
        return "valve" in description and _size_inches(query) == _catalog_size(description) and material_ok and port_ok
    if "glove" in query and _glove_size(query):
        if "nitrile" in query and "disposable nitrile" not in description:
            return False
        return _glove_size(query) == _glove_size(description)
    if "grease" in query and ("food" in query):
        return "food-grade" in description and "case of" in description

    if present:
        return _token_overlap(query, product) >= 1
    return False


def _description_confidence(query: str, product: Product) -> float:
    description = _normalize(product.description)
    confidence = 0.84
    if _bearing_size(query) and _seal_type(description):
        confidence = 0.90
    elif _belt_code(query) or _thread(query) or _horsepower(query) or _ring_size(query):
        confidence = 0.90
    elif _size_inches(query) or _micron(query):
        confidence = 0.86
    overlap = _token_overlap(query, product)
    if overlap >= 3:
        confidence = min(0.92, confidence + 0.02)
    if description and query and description in query:
        confidence = min(0.92, confidence + 0.01)
    return round(confidence, 2)


def _query_text(line: RFQLine, description: Optional[str]) -> str:
    parts = [line.as_written, description or ""]
    note = line.note or ""
    if "same as above" in line.as_written.lower() and note:
        parts.append(note)
    corrected = re.search(r"changes the motor from .* to (\d+(?:\.\d+)?)\s*HP", note, re.IGNORECASE)
    if corrected:
        parts.append(f"corrected {corrected.group(1)} HP")
    return " ".join(part for part in parts if part)


def _competitor_part(as_written: str, description: Optional[str]) -> Optional[str]:
    if as_written.lower().startswith("same as"):
        return None
    match = COMPETITOR_RE.search(as_written) or COMPETITOR_RE.search(description or "")
    return match.group(1).upper() if match else None


def _needs_history(text: str) -> bool:
    lowered = text.lower()
    return "last order" in lowered or "the usual" in lowered


def _shares_identifier(query: str, product: Product) -> bool:
    description = _normalize(product.description)
    identifiers = (
        _bearing_size(query),
        _belt_code(query),
        _thread(query),
        _horsepower(query),
    )
    return any(item and item in description for item in identifiers)


def _looks_unknown(query: str) -> bool:
    return any(term in query for term in ("chlorine", "test kit", "forklift tire", "forklift"))


def _unresolved(flags: list[str], note: str) -> MatchDecision:
    return MatchDecision(None, None, None, True, flags, note)


def _merge_notes(original: Optional[str], added: Optional[str]) -> Optional[str]:
    if original and added and added not in original:
        return f"{original} {added}"
    return added or original


def _normalize(text: str) -> str:
    cleaned = text.lower().replace('"', " ").replace("in.", " in ")
    cleaned = cleaned.replace("×", "x").replace("hyd.", "hydraulic")
    cleaned = cleaned.replace("grade8", "grade 8").replace("gr8", "grade 8")
    cleaned = cleaned.replace("grade5", "grade 5").replace("gr5", "grade 5").replace("gr 5", "grade 5")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _token_overlap(query: str, product: Product) -> int:
    query_tokens = {token for token in TOKEN_RE.findall(query) if len(token) > 1}
    product_tokens = {token for token in TOKEN_RE.findall(_normalize(product.description)) if len(token) > 1}
    return len(query_tokens & product_tokens)


def _bearing_size(text: str) -> Optional[str]:
    match = re.search(r"\b(6\d{3})\b", text)
    return match.group(1) if match else None


def _seal_type(text: str) -> Optional[str]:
    if "2rs" in text:
        return "2rs"
    if re.search(r"\bzz\b", text):
        return "zz"
    return None


def _belt_code(text: str) -> Optional[str]:
    match = re.search(r"\b([ab]\d{2})\b", text)
    return match.group(1) if match else None


def _grade(text: str) -> Optional[str]:
    match = re.search(r"\bgrade\s*([58])\b", text)
    return match.group(1) if match else None


def _thread(text: str) -> Optional[str]:
    match = re.search(r"\b(\d+/\d+-\d+)\b", text)
    return match.group(1) if match else None


def _length(text: str) -> Optional[str]:
    match = re.search(r"\bx\s*(\d+\s+\d+/\d+|\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\b", text)
    if not match:
        return None
    return match.group(1).replace(" ", "-")


def _product_length(text: str) -> Optional[str]:
    match = re.search(r"\bx\s*(\d+(?:-\d+/\d+)?)\s*in\b", text)
    return match.group(1) if match else None


def _horsepower(text: str) -> Optional[str]:
    corrected = re.search(r"corrected\s+(\d+(?:\.\d+)?)\s*hp\b", text)
    if corrected:
        return corrected.group(1)
    match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*hp\b", text)
    return match.group(1) if match else None


def _micron(text: str) -> Optional[str]:
    match = re.search(r"\b(\d+)\s*micron\b", text)
    return match.group(1) if match else None


def _ring_size(text: str) -> Optional[str]:
    match = re.search(r"\bas568-(\d{3})\b", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(?:o-rings?|oring)\s+(\d{3})\b", text)
    return match.group(1) if match else None


def _glove_size(text: str) -> Optional[str]:
    if "glove" not in text:
        return None
    match = re.search(r"\bsize\s*(xl|l|m|s)\b", text)
    if match:
        return match.group(1)
    match = re.search(r"\bgloves?\s+(xl|l|m|s)\b", text)
    return match.group(1) if match else None


def _size_inches(text: str) -> Optional[str]:
    match = re.search(r"\bbut\s+(\d+(?:/\d+)?)\b", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d+(?:/\d+)?)\s*(?:\"|in\b)", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d+/\d+)\s+(?:brass|stainless|flange)", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d+)\s*(?:\"|in)?\s*flange", text)
    return match.group(1) if match else None


def _catalog_size(text: str) -> Optional[str]:
    match = re.search(r"(?<![\d/-])(\d+/\d+|\d+(?:\.\d+)?)\s*in\b", text)
    return match.group(1) if match else None


def write_matching_log(lines: list[RFQLine], path: Path, rfq_id: str) -> None:
    """Append matching results for review. Prices are never written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else "RFQ matching log\n"
    rows = [existing.rstrip(), "", f"RFQ {rfq_id}"]
    for line in lines:
        rows.append(
            f"  line {line.line}: {line.as_written!r} part={line.ridgeline_part_number} "
            f"method={line.match_method} confidence={line.confidence} "
            f"review={line.needs_review} flags={line.flags} note={line.note!r}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
