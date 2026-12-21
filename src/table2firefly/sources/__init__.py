"""Content-based source recognition and dispatch.

No file name or extension is consulted.  Only ZIP magic is handed to the
WeChat OOXML parser; OLE compound files are rejected because the CCB TXT
parser, not an XLS reader, is in scope.  Text that does not match one of the
three observed CSV templates is delegated to the CCB TXT parser for its own
strict validation.
"""

from __future__ import annotations

from typing import Any

from . import alipay, icbc
from ._csv_common import DecodedCandidate, decode_candidates, fail

__all__ = ["parse"]

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGICS: tuple[bytes, ...] = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",
)


def _as_bytes(data: object) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return bytes(data)
    fail("SOURCE_INPUT", "input")


def _template_matches(candidate: DecodedCandidate) -> set[str]:
    found = icbc.detect(candidate.text)
    found |= alipay.detect(candidate.text)
    return found


def _parse_template(
    candidate: DecodedCandidate, template: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    if template in ("icbc_cny", "icbc_fx"):
        return icbc.parse_decoded(candidate, template)
    return alipay.parse_decoded(candidate)


def _decode_for_template(data: bytes, template: str) -> tuple[dict[str, Any], list[dict[str, str]]]:
    raw = _as_bytes(data)
    candidates = decode_candidates(raw)
    matches: list[tuple[DecodedCandidate, set[str]]] = []
    all_found: set[str] = set()
    for candidate in candidates:
        found = _template_matches(candidate)
        if found:
            matches.append((candidate, found))
            all_found |= found
    if len(all_found) > 1 or len(matches) > 1:
        fail("SOURCE_ENCODING_AMBIGUOUS", "encoding")
    if not matches or template not in all_found:
        fail("SOURCE_TEMPLATE", "header")
    candidate = matches[0][0]
    return _parse_template(candidate, template)


def _looks_like_text(candidates: list[DecodedCandidate]) -> bool:
    return any(candidate.text.strip(" \t\r\n") != "" for candidate in candidates)


def parse(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Recognise one source document from bytes and return metadata + records."""
    raw = _as_bytes(data)
    if raw.startswith(_OLE_MAGIC):
        fail("SOURCE_UNSUPPORTED_CONTAINER", "container")
    if raw.startswith(_ZIP_MAGICS):
        try:
            from .wechat import parse_wechat
        except ImportError:
            fail("SOURCE_UNSUPPORTED_CONTAINER", "zip")
        return parse_wechat(raw)
    if not raw:
        fail("SOURCE_EMPTY", "input")

    candidates = decode_candidates(raw)
    matches: list[tuple[DecodedCandidate, set[str]]] = []
    all_found: set[str] = set()
    for candidate in candidates:
        found = _template_matches(candidate)
        if found:
            matches.append((candidate, found))
            all_found |= found

    if matches:
        if len(all_found) > 1:
            fail("SOURCE_TEMPLATE_AMBIGUOUS", "header")
        if len(matches) > 1:
            fail("SOURCE_ENCODING_AMBIGUOUS", "encoding")
        candidate, found = matches[0]
        template = next(iter(found))
        return _parse_template(candidate, template)

    if not _looks_like_text(candidates):
        fail("SOURCE_UNRECOGNIZED", "input")
    try:
        from .ccb import parse_ccb
    except ImportError:
        fail("SOURCE_UNRECOGNIZED", "input")
    return parse_ccb(raw)
