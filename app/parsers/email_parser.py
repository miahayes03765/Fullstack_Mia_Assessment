"""Plain-text RFQ email parser, including forwarded message chains."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from app.parsers.common import (
    MAX_TEXT_BYTES,
    ParsedDocument,
    PathLike,
    error_document,
    read_bytes,
    validate_input_file,
)

SOURCE_FORMAT = "email"
ALLOWED_SUFFIXES = (".txt", ".eml")

HEADER_RE = re.compile(r"^([A-Za-z0-9-]+):\s?(.*)$")
SEPARATOR_RE = re.compile(
    r"^\s*(?:"
    r"-{2,}\s*(?:Forwarded message|Original message)\s*-{2,}"
    r"|Begin forwarded message:"
    r"|-{3,}\s*Original Message\s*-{3,}"
    r")\s*$",
    re.IGNORECASE,
)
INSTRUCTION_RE = re.compile(
    r"\b(make the|bump the|change|instead|qty|quantity|please quote|as is|not \d)\b",
    re.IGNORECASE,
)


def parse_email(path: PathLike) -> ParsedDocument:
    """Read a plain-text RFQ email and preserve chain context for later steps."""
    validated, failure = validate_input_file(path, SOURCE_FORMAT, ALLOWED_SUFFIXES, MAX_TEXT_BYTES)
    if failure is not None or validated is None:
        return failure or error_document(path, SOURCE_FORMAT, "email validation failed")

    raw, read_failure = read_bytes(validated, SOURCE_FORMAT)
    if read_failure is not None or raw is None:
        return read_failure or error_document(validated, SOURCE_FORMAT, "email could not be read")

    if b"\x00" in raw:
        return error_document(validated, SOURCE_FORMAT, "email file is malformed: binary content detected")
    if raw.startswith(b"%PDF") or raw.startswith(b"PK"):
        return error_document(validated, SOURCE_FORMAT, "email file is malformed: content is not plain text")

    text = _decode_text(raw)
    if text is None:
        return error_document(validated, SOURCE_FORMAT, "email file is malformed: text could not be decoded")
    if not text.strip():
        return error_document(validated, SOURCE_FORMAT, "email file is malformed: no readable text")

    try:
        messages = _split_messages(text)
    except Exception as exc:  # keep malformed chains from crashing the caller
        return error_document(validated, SOURCE_FORMAT, f"email extraction failed: {exc}")

    if not messages:
        return error_document(validated, SOURCE_FORMAT, "email extraction failed: no message content found")

    headers = dict(messages[0].get("headers") or {})
    context = _message_context(messages)
    later_instructions = _later_instructions(messages)
    warnings: list[str] = []
    if len(messages) > 1:
        warnings.append("forwarded email chain preserved in document order")

    return ParsedDocument(
        source_path=str(validated),
        source_format=SOURCE_FORMAT,
        status="ok",
        text=text,
        headers=headers,
        context=context,
        later_instructions=later_instructions,
        messages=messages,
        warnings=warnings,
        metadata={"message_count": len(messages), "filename": validated.name},
    )


def _decode_text(raw: bytes) -> Optional[str]:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _split_messages(text: str) -> list[dict[str, Any]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segments: list[list[str]] = [[]]
    for line in lines:
        if SEPARATOR_RE.match(line):
            segments.append([])
            continue
        segments[-1].append(line)

    messages: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        body_lines = list(segment)
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        if not body_lines:
            continue
        headers, body = _parse_headers(body_lines)
        role = "current"
        if index > 0:
            role = "original" if index == len(segments) - 1 else "forwarded"
        messages.append(
            {
                "index": len(messages),
                "role": role,
                "headers": headers,
                "body": body,
            }
        )
    if messages:
        messages[-1]["role"] = "original" if len(messages) > 1 else "current"
        messages[0]["role"] = "current"
    return messages


def _parse_headers(lines: list[str]) -> tuple[dict[str, str], str]:
    headers: dict[str, str] = {}
    current_key: Optional[str] = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            break
        if line[:1] in {" ", "\t"} and current_key:
            headers[current_key] = f"{headers[current_key]} {line.strip()}".strip()
            index += 1
            continue
        match = HEADER_RE.match(line)
        if not match:
            break
        current_key = match.group(1).strip()
        headers[current_key] = match.group(2).strip()
        index += 1
    body = "\n".join(lines[index:]).strip()
    return headers, body


def _message_context(messages: list[dict[str, Any]]) -> list[str]:
    context: list[str] = []
    for message in messages:
        subject = (message.get("headers") or {}).get("Subject")
        sender = (message.get("headers") or {}).get("From")
        label_parts = [f"message {message['index'] + 1}", str(message.get("role"))]
        if sender:
            label_parts.append(sender)
        if subject:
            label_parts.append(subject)
        context.append(" | ".join(label_parts))
        body = str(message.get("body") or "").strip()
        if body:
            context.append(body)
    return context


def _later_instructions(messages: list[dict[str, Any]]) -> list[str]:
    if len(messages) < 2:
        return [
            line.strip()
            for line in str(messages[0].get("body") or "").splitlines()
            if line.strip() and INSTRUCTION_RE.search(line)
        ]
    instructions: list[str] = []
    for message in messages[:-1]:
        body = str(message.get("body") or "").strip()
        if body:
            instructions.append(body)
    return instructions
