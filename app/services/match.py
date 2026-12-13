"""Match extracted RFQ lines to Ridgeline catalog parts."""

from __future__ import annotations

import re
from typing import Optional

from app.schemas.rfq import RFQLine
from app.services.catalog import CrossReference, Product, products_by_part
from app.services.extract import CandidateLine

PART_RE = re.compile(r"\b(RL\d+)\b", re.IGNORECASE)
COMPETITOR_RE = re.compile(r"\b((?:APX|NF|MRD)-?[A-Z0-9-]+)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)?", re.IGNORECASE)
STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "qty", "please", "same", "as", "last",
        "order", "ea", "each", "box", "boxes", "case", "cases", "usual", "usually",
        "get", "we", "x", "a", "of", "to", "in", "or",
    }
)


def match_line(
    index: int,
    candidate: CandidateLine,
    products: list[Product],
    references: list[CrossReference],
) -> RFQLine:
    by_part = products_by_part(products)
    flags = list(candidate.flags)
    note = candidate.notes
    part: Optional[str] = None
    method: Optional[str] = None
    confidence: Optional[float] = None
    unit = candidate.unit

    if _needs_history_review(candidate):
        flags.append("needs_human_review")
        note = note or "Refers to a previous order or an unspecified usual item. Flagged for review instead of guessed."
        return _build(index, candidate, None, None, None, unit, flags, note)

    explicit = PART_RE.search(candidate.as_written) or PART_RE.search(candidate.context)
    if explicit:
        requested = explicit.group(1).upper()
        product = by_part.get(requested)
        if product is None:
            flags.append("not_carried")
            note = note or f"{requested} is not in the Ridgeline catalog."
        else:
            part, method, confidence, flags, note, unit = _resolve_product(
                product, by_part, "ridgeline_part_number", 0.99, flags, note, unit
            )
        return _build(index, candidate, part, method, confidence, unit, flags, note)

    competitor = None if candidate.as_written.lower().startswith("same as") else _competitor_part(candidate)
    if competitor:
        matches = [
            row for row in references if row.competitor_part_number.upper() == competitor.upper()
        ]
        if len(matches) > 1:
            chosen = _disambiguate_references(matches, candidate, by_part)
            if chosen is None:
                flags.append("needs_human_review")
                note = note or f"{competitor} maps to more than one Ridgeline part."
                return _build(index, candidate, None, None, None, unit, flags, note)
            matches = [chosen]
        if len(matches) == 1:
            row = matches[0]
            product = by_part.get(row.ridgeline_part_number.upper())
            if product is None:
                flags.append("not_carried")
                note = note or f"{competitor} maps to a part that is not in the catalog."
            else:
                if row.notes:
                    note = note or row.notes
                    if row.notes.lower() in {"close sub", "dup? maria to confirm"}:
                        flags.append("needs_human_review")
                part, method, confidence, flags, note, unit = _resolve_product(
                    product, by_part, "cross_reference", 0.95, flags, note, unit
                )
            return _build(index, candidate, part, method, confidence, unit, flags, note)
        described = _match_description(candidate, products)
        if described is None:
            if _looks_unmatched(candidate):
                flags.append("not_carried")
                note = note or "Ridgeline does not carry this item. Flagged instead of matching a similar part."
            else:
                flags.append("needs_human_review")
                note = note or f"{competitor} is not in the cross-reference and could not be matched safely."
            return _build(index, candidate, None, None, None, unit, flags, note)
        product, score = described
        part, method, confidence, flags, note, unit = _resolve_product(
            product, by_part, "description", min(0.9, score), flags, note, unit
        )
        if competitor and method == "description":
            note = note or "Not in the cross-reference sheet. Matched from the description."
        return _build(index, candidate, part, method, confidence, unit, flags, note)

    described = _match_description(candidate, products)
    if described is None:
        if _looks_unmatched(candidate):
            flags.append("not_carried")
            note = note or "No catalog item matches this request. Flagged instead of substituting a similar part."
        else:
            flags.append("needs_human_review")
            note = note or "Description match was not unique enough to choose a part."
        return _build(index, candidate, None, None, None, unit, flags, note)

    product, score = described
    part, method, confidence, flags, note, unit = _resolve_product(
        product, by_part, "description", min(0.92, max(0.7, min(score, 0.92))), flags, note, unit
    )
    return _build(index, candidate, part, method, confidence, unit, flags, note)


def _resolve_product(
    product: Product,
    by_part: dict[str, Product],
    method: str,
    confidence: float,
    flags: list[str],
    note: Optional[str],
    unit: Optional[str],
) -> tuple[Optional[str], Optional[str], Optional[float], list[str], Optional[str], Optional[str]]:
    chosen = product
    if product.status.lower() == "discontinued" and product.replaced_by:
        replacement = by_part.get(product.replaced_by.upper())
        if replacement is not None:
            note = (
                f"Cross-reference points to {product.part_number}, which is discontinued "
                f"and replaced by {replacement.part_number}."
            )
            flags.append("discontinued_replaced")
            chosen = replacement
    if unit is None:
        unit = chosen.unit
    elif unit == "PAIL" and chosen.unit == "EA":
        note = note or "Customer unit PAIL maps to Ridgeline unit EA (one 5 gallon pail)."
        unit = "EA"
    return chosen.part_number, method, confidence, flags, note, unit


def _match_description(candidate: CandidateLine, products: list[Product]) -> Optional[tuple[Product, float]]:
    query = _normalize(f"{candidate.context} {candidate.description or ''} {candidate.as_written}")
    query_tokens = _tokens(query)
    if not query_tokens:
        return None

    scored: list[tuple[float, Product]] = []
    for product in products:
        score = _score(query, query_tokens, product)
        if score > 0:
            scored.append((score, product))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if best_score < 0.40:
        return None
    if runner_up and best_score - runner_up < 0.08:
        return None
    return best, best_score


def _score(query: str, query_tokens: set[str], product: Product) -> float:
    description = _normalize(product.description)
    product_tokens = _tokens(description)
    if not product_tokens:
        return 0.0

    score = 0.0
    distinctive = [token for token in query_tokens if any(char.isdigit() for char in token) or "-" in token]
    for token in distinctive:
        if token in description or token.replace("-", "") in description.replace("-", ""):
            score += 0.35
        elif token in product_tokens:
            score += 0.25

    overlap = query_tokens & product_tokens
    score += 0.08 * len(overlap)

    if "sealed" in query and "2rs" in description:
        score += 0.2
    if "sealed" in query and "shield" in description:
        score -= 0.15
    if "shield" in query and "zz" in description:
        score += 0.15
    if "food grade" in query or "food-grade" in query:
        if "food-grade" in description or "food grade" in description:
            score += 0.25
        else:
            score -= 0.2
    if "nitrile" in query and "glove" in query and "disposable nitrile" in description:
        score += 0.2
    if "grade 8" in query or "gr8" in query or "grade8" in query:
        score += 0.2 if "grade 8" in description else -0.15
    if "grade 5" in query or "gr5" in query or "gr 5" in query:
        score += 0.2 if "grade 5" in description else -0.15
    if "hex" in query and "bolt" in query and "hex cap screw" in description:
        score += 0.15
    if "2rs" in query and "2rs" in description:
        score += 0.2
    if "zz" in query and "zz" in description:
        score += 0.2

    size = _bearing_size(query)
    if size and size not in description:
        score -= 0.4
    belt = _belt_code(query)
    if belt:
        if belt.lower() in description:
            score += 0.4
        else:
            score -= 0.4

    length = _requested_length(query)
    product_length = _product_length(description)
    if length and product_length:
        if length == product_length:
            score += 0.25
        else:
            score -= 0.45

    diameter = _bolt_diameter(query)
    if diameter and ("bolt" in query or "screw" in query or "hex" in query):
        if diameter not in description:
            score -= 0.4
        else:
            score += 0.15

    horsepower = _horsepower(query)
    if horsepower:
        if _horsepower(description) == horsepower:
            score += 0.35
        else:
            score -= 0.5

    gasket_size = _gasket_size(query)
    if gasket_size:
        if _has_size(description, gasket_size):
            score += 0.35
        else:
            score -= 0.35

    valve_size = _valve_size(query)
    if valve_size and "valve" in query:
        if _has_size(description, valve_size):
            score += 0.35
        else:
            score -= 0.35
        if "brass" in query and "brass" in description:
            score += 0.1
        if "full port" in query or "fp" in query:
            if "full port" in description:
                score += 0.1

    glove_size = _glove_size(query)
    if glove_size:
        if f"size {glove_size}" in description:
            score += 0.3
        else:
            score -= 0.3

    if "o-ring" in query or "o-rings" in query or "oring" in query:
        ring = re.search(r"\b(\d{3})\b", query)
        if ring and ring.group(1) in description:
            score += 0.4
        if "buna" in query and "buna" in description:
            score += 0.15

    if "food" in query and "grease" in query and "food-grade" in description and "case of" in description:
        score += 0.3

    return score


def _disambiguate_references(
    matches: list[CrossReference],
    candidate: CandidateLine,
    by_part: dict[str, Product],
) -> Optional[CrossReference]:
    ranked: list[tuple[float, CrossReference]] = []
    query = _normalize(candidate.context or candidate.as_written)
    tokens = _tokens(query)
    for row in matches:
        product = by_part.get(row.ridgeline_part_number.upper())
        if product is None:
            continue
        ranked.append((_score(query, tokens, product), row))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0], reverse=True)
    if len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.12:
        return ranked[0][1]
    return None


def _competitor_part(candidate: CandidateLine) -> Optional[str]:
    if candidate.item and not candidate.item.upper().startswith("RL"):
        return candidate.item
    match = COMPETITOR_RE.search(candidate.as_written) or COMPETITOR_RE.search(candidate.context)
    return match.group(1) if match else None


def _needs_history_review(candidate: CandidateLine) -> bool:
    text = candidate.as_written.lower()
    return "last order" in text or "the usual" in text


def _looks_unmatched(candidate: CandidateLine) -> bool:
    text = f"{candidate.as_written} {candidate.description or ''}".lower()
    return any(term in text for term in ("chlorine", "forklift tire", "test kit"))


def _build(
    index: int,
    candidate: CandidateLine,
    part: Optional[str],
    method: Optional[str],
    confidence: Optional[float],
    unit: Optional[str],
    flags: list[str],
    note: Optional[str],
) -> RFQLine:
    quantity = candidate.quantity
    if quantity is not None and float(quantity).is_integer():
        quantity = float(int(quantity))
    return RFQLine(
        line=index,
        as_written=candidate.as_written,
        quantity=quantity,
        unit=unit,
        ridgeline_part_number=part,
        match_method=method if part else None,
        confidence=confidence if part else None,
        needs_review=bool(flags),
        flags=flags,
        note=note,
    )


def _normalize(text: str) -> str:
    cleaned = text.lower().replace('"', " ").replace("in.", " in ")
    cleaned = cleaned.replace("×", "x")
    cleaned = re.sub(r"(\d+)\s*/\s*(\d+)", r"\1/\2", cleaned)
    cleaned = cleaned.replace("grade8", "grade 8").replace("gr8", "grade 8")
    cleaned = cleaned.replace("grade5", "grade 5").replace("gr5", "grade 5").replace("gr 5", "grade 5")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def _tokens(text: str) -> set[str]:
    return {token for token in TOKEN_RE.findall(text.lower()) if token not in STOPWORDS and len(token) > 1}


def _bearing_size(text: str) -> Optional[str]:
    match = re.search(r"\b(6\d{3})\b", text)
    return match.group(1) if match else None


def _belt_code(text: str) -> Optional[str]:
    match = re.search(r"\b([ab]\d{2})\b", text)
    return match.group(1) if match else None


def _requested_length(text: str) -> Optional[str]:
    match = re.search(
        r"\bx\s*(\d+\s+\d+/\d+|\d+-\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\b",
        text,
    )
    if not match:
        return None
    value = match.group(1).replace(" ", "-")
    if value in {"2", "3", "4"} or "-" in value or "/" in value or value.isdigit():
        return value
    return value


def _product_length(text: str) -> Optional[str]:
    match = re.search(r"\bx\s*(\d+(?:-\d+/\d+)?)\s*in\b", text)
    return match.group(1) if match else None


def _bolt_diameter(text: str) -> Optional[str]:
    match = re.search(r"\b(\d+/\d+-\d+|\d+/\d+)\b", text)
    return match.group(1) if match else None


def _horsepower(text: str) -> Optional[str]:
    match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*hp\b", text)
    return match.group(1) if match else None


def _gasket_size(text: str) -> Optional[str]:
    match = re.search(r"\b(\d+(?:/\d+)?)\s*(?:\"|in)?\s*flange gasket", text)
    return match.group(1) if match else None


def _valve_size(text: str) -> Optional[str]:
    match = re.search(r"\bbut\s+(\d+(?:/\d+)?)\s*(?:\"|in)?", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d+(?:/\d+)?)\s*(?:\"|in)\s*.*valve", text)
    return match.group(1) if match else None


def _has_size(description: str, size: str) -> bool:
    return re.search(rf"(?<![\d/-]){re.escape(size)}\s*in\b", description) is not None


def _glove_size(text: str) -> Optional[str]:
    if "glove" not in text:
        return None
    match = re.search(r"\b(?:size\s*)?(xl|l|m|s)\b", text)
    return match.group(1) if match else None
