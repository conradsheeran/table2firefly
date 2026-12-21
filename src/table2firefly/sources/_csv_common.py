"""Shared strict decoding, CSV row tracking and exact-money helpers.

Only the CSV/TXT text sources use this module.  Raw cell strings are never
mutated in place; canonical values are produced from explicitly bounded
padding removal and strict grammars.  Money arithmetic uses integer cents.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import NoReturn

from ..models import Problem

_UTF8_BOM = b"\xef\xbb\xbf"
_UNSUPPORTED_BOMS: tuple[bytes, ...] = (
    b"\xff\xfe\x00\x00",  # UTF-32 LE
    b"\x00\x00\xfe\xff",  # UTF-32 BE
    b"\xff\xfe",  # UTF-16 LE
    b"\xfe\xff",  # UTF-16 BE
)
_CODECS: tuple[str, ...] = ("utf-8", "gbk", "gb18030")

_MONEY_BODY = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)"
_UNSIGNED_MONEY_RE = re.compile(rf"^{_MONEY_BODY}\.[0-9]{{2}}$")
_SIGNED_MONEY_RE = re.compile(rf"^-?{_MONEY_BODY}\.[0-9]{{2}}$")
_ISO_DATE_RE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_SECONDS_DATETIME_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})$"
)


def fail(code: str, field: str = "", ref: str = "") -> NoReturn:
    """Raise a content failure without any external value in the diagnostic."""
    raise Problem(code, 3, ref=ref, field=field)


@dataclass(frozen=True)
class DecodedCandidate:
    text: str
    encoding: str
    bom: bool
    equivalents: tuple[str, ...]
    line_ending: str
    line_count: int
    trailing_newline: bool
    lines: tuple[str, ...]


@dataclass(frozen=True)
class CsvRow:
    cells: tuple[str, ...]
    line_start: int
    line_end: int


def trim_padding(value: str) -> str:
    """Remove only the padding observed in these CSV exports (spaces/tabs)."""
    return value.strip(" \t")


def is_blank_cells(cells: tuple[str, ...]) -> bool:
    return len(cells) == 0 or all(trim_padding(cell) == "" for cell in cells)


def _valid_characters(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if code == 0 or code == 127 or ch == "\ufffd":
            return False
        if code < 32 and ch not in "\t\n\r":
            return False
        if ch in "\u0085\u2028\u2029":
            return False
    return True


def _line_metadata(text: str) -> tuple[str, int, bool, tuple[str, ...]]:
    crlf = text.count("\r\n")
    cr = text.count("\r")
    lf = text.count("\n")
    bare_cr = cr - crlf
    bare_lf = lf - crlf
    if bare_cr:
        fail("SOURCE_LINE_ENDINGS", "line_endings")
    if crlf and bare_lf:
        line_ending = "mixed"
    elif crlf:
        line_ending = "CRLF"
    elif bare_lf:
        line_ending = "LF"
    else:
        line_ending = "none"

    trailing_newline = text.endswith("\n")
    if not text:
        lines: tuple[str, ...] = ()
    else:
        body = text[:-2] if text.endswith("\r\n") else text[:-1] if text.endswith("\n") else text
        lines = tuple(body.split("\r\n")) if "\r\n" in body else tuple(body.split("\n"))
        # A body may still contain both terminators; split it faithfully.
        if "\n" in body and "\r\n" in body:
            lines = tuple(re.split(r"\r\n|\n", body))
    return line_ending, len(lines), trailing_newline, lines


def _candidate(
    text: str, encoding: str, *, bom: bool, equivalents: tuple[str, ...]
) -> DecodedCandidate:
    if not _valid_characters(text):
        fail("SOURCE_ENCODING", "encoding")
    line_ending, line_count, trailing_newline, lines = _line_metadata(text)
    return DecodedCandidate(
        text=text,
        encoding=encoding,
        bom=bom,
        equivalents=equivalents,
        line_ending=line_ending,
        line_count=line_count,
        trailing_newline=trailing_newline,
        lines=lines,
    )


def decode_candidates(data: bytes) -> list[DecodedCandidate]:
    """Strictly decode bytes into distinct text candidates.

    BOM-marked UTF-8 is authoritative.  Without a BOM, UTF-8, GBK and GB18030
    are tried in that order; identical decoded text is grouped as equivalent,
    while distinct texts remain separate candidates for content recognition.
    """
    if not data:
        fail("SOURCE_EMPTY", "input")
    if any(data.startswith(marker) for marker in _UNSUPPORTED_BOMS):
        fail("SOURCE_ENCODING", "bom")
    if data.startswith(_UTF8_BOM):
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            fail("SOURCE_ENCODING", "encoding")
        return [
            _candidate(
                text,
                "utf-8-sig",
                bom=True,
                equivalents=("utf-8-sig",),
            )
        ]

    grouped: dict[str, tuple[str, list[str]]] = {}
    order: list[str] = []
    for codec in _CODECS:
        try:
            text = data.decode(codec, errors="strict")
        except UnicodeDecodeError:
            continue
        if not _valid_characters(text):
            continue
        if text not in grouped:
            grouped[text] = (codec, [codec])
            order.append(text)
        elif codec not in grouped[text][1]:
            grouped[text][1].append(codec)
    if not order:
        fail("SOURCE_ENCODING", "encoding")
    return [
        _candidate(
            text,
            grouped[text][0],
            bom=False,
            equivalents=tuple(grouped[text][1]),
        )
        for text in order
    ]


def parse_csv_rows(text: str, *, error_code: str) -> list[CsvRow]:
    """Parse standard comma CSV while tracking physical line spans (1-based)."""
    stream = io.StringIO(text, newline="")
    reader = csv.reader(
        stream,
        delimiter=",",
        quotechar='"',
        doublequote=True,
        strict=True,
    )
    rows: list[CsvRow] = []
    previous_line = 0
    try:
        for cells in reader:
            start = previous_line + 1
            end = reader.line_num
            previous_line = end
            rows.append(CsvRow(tuple(cells), start, end))
    except csv.Error:
        fail(error_code, "columns")
    return rows


def loose_csv_rows(text: str) -> list[CsvRow]:
    """Best-effort rows used only to look for a template header."""
    stream = io.StringIO(text, newline="")
    reader = csv.reader(
        stream,
        delimiter=",",
        quotechar='"',
        doublequote=True,
        strict=True,
    )
    rows: list[CsvRow] = []
    previous_line = 0
    try:
        for cells in reader:
            start = previous_line + 1
            end = reader.line_num
            previous_line = end
            rows.append(CsvRow(tuple(cells), start, end))
    except csv.Error:
        return rows
    return rows


def normalize_header(cells: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(trim_padding(cell) for cell in cells)


def parse_money(
    raw: str,
    *,
    field: str,
    code: str,
    signed: bool = False,
) -> tuple[str, int]:
    """Parse a strict two-decimal money value into (canonical text, cents)."""
    value = trim_padding(raw)
    pattern = _SIGNED_MONEY_RE if signed else _UNSIGNED_MONEY_RE
    if pattern.fullmatch(value) is None:
        fail(code, field)
    negative = value.startswith("-")
    body = value[1:] if negative else value
    whole, fraction = body.split(".")
    digits = whole.replace(",", "")
    cents = int(digits) * 100 + int(fraction)
    if negative:
        if cents == 0:
            fail(code, field)
        cents = -cents
    canonical = f"{'-' if negative else ''}{digits}.{fraction}"
    return canonical, cents


def format_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    value = -cents if cents < 0 else cents
    return f"{sign}{value // 100}.{value % 100:02d}"


def parse_iso_date(raw: str, *, field: str, code: str) -> str:
    value = trim_padding(raw)
    match = _ISO_DATE_RE.fullmatch(value)
    if match is None:
        fail(code, field)
    year, month, day = (int(part) for part in match.groups())
    try:
        parsed = date(year, month, day)
    except ValueError:
        fail(code, field)
    return parsed.isoformat()


def parse_datetime_seconds(raw: str, *, field: str, code: str) -> str:
    value = trim_padding(raw)
    match = _SECONDS_DATETIME_RE.fullmatch(value)
    if match is None:
        fail(code, field)
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    try:
        parsed = datetime(year, month, day, hour, minute, second)
    except ValueError:
        fail(code, field)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


def raw_cells_json(cells: tuple[str, ...]) -> str:
    return json.dumps(list(cells), ensure_ascii=False, separators=(",", ":"))


def flags_json(flags: set[str] | list[str]) -> str:
    return json.dumps(sorted(set(flags)), ensure_ascii=False, separators=(",", ":"))
