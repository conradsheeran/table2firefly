"""Read-only parser for the observed CCB text (TXT) statement layout.

The parser recognises the template by its decoded content only: strict UTF-8
without BOM, CRLF records, three metadata lines, the exact ordered header and
comma-separated eleven-column rows.  Money is handled as exact integer cents;
no floating point arithmetic is used.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, NoReturn

from ..models import Problem

_SOURCE = "ccb"
_VARIANT = "txt"
_TIMEZONE = "Asia/Shanghai"
_CURRENCY = "CNY"
_CURRENCY_RAW = "人民币"

_HEADER: tuple[str, ...] = (
    "记账日",
    "交易日期",
    "交易时间",
    "支出",
    "收入",
    "账户余额",
    "币种",
    "摘要",
    "对方账号",
    "对方户名",
    "交易地点",
)

_BOMS: tuple[bytes, ...] = (
    b"\xef\xbb\xbf",
    b"\xff\xfe\x00\x00",
    b"\x00\x00\xfe\xff",
    b"\xff\xfe",
    b"\xfe\xff",
)

# Metadata keys are fixed labels in the observed template.  Their values are
# non-empty content and may vary in length and characters; raw lines are kept
# unchanged in ``preamble``.
_META_ORG_RE = re.compile(r"^开户机构\uff1a(\S(?:.*\S)?) ?$")
_META_CURRENCY_RE = re.compile(r"^币 {4}种\uff1a ?(\S(?:.*\S)?) ?$")
_META_ACCOUNT_RE = re.compile(r"^账\u3000\u3000号\uff1a(\S(?:.*\S)?)$")

_DATE_RE = re.compile(r"^[0-9]{8}$")
_TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")
_MONEY_RE = re.compile(r"^(?:0|[1-9][0-9]*)\.[0-9]{2}$")
_BALANCE_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)\.[0-9]{2}$")


def _fail(code: str, field: str = "") -> NoReturn:
    raise Problem(code, 3, field=field)


def _decode(data: bytes) -> str:
    if not isinstance(data, (bytes, bytearray)):
        _fail("CCB_INPUT")
    raw = bytes(data)
    if not raw:
        _fail("CCB_EMPTY", "input")
    if raw.startswith(_BOMS):
        _fail("CCB_ENCODING", "bom")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        _fail("CCB_ENCODING", "encoding")
    if "\ufeff" in text or "\ufffd" in text:
        _fail("CCB_ENCODING", "encoding")
    for ch in text:
        code = ord(ch)
        if (code < 32 and ch not in "\r\n") or code == 127 or ch in "\u0085\u2028\u2029":
            _fail("CCB_ENCODING", "control")
    crlf = text.count("\r\n")
    if not text.endswith("\r\n") or crlf != text.count("\n") or crlf != text.count("\r"):
        _fail("CCB_LINE_ENDINGS", "line_endings")
    return text


def _parse_date(raw: str, field: str) -> date:
    if not _DATE_RE.fullmatch(raw):
        _fail("CCB_DATE", field)
    try:
        return date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
    except ValueError:
        _fail("CCB_DATE", field)


def _parse_positive_cents(raw: str, field: str) -> int:
    if not _MONEY_RE.fullmatch(raw):
        _fail("CCB_AMOUNT", field)
    whole, fraction = raw.split(".")
    try:
        cents = int(whole) * 100 + int(fraction)
    except ValueError:
        _fail("CCB_AMOUNT", field)
    if cents <= 0:
        _fail("CCB_AMOUNT", field)
    return cents


def _parse_balance_cents(raw: str, field: str) -> int:
    if not _BALANCE_RE.fullmatch(raw):
        _fail("CCB_BALANCE", field)
    negative = raw.startswith("-")
    body = raw[1:] if negative else raw
    whole, fraction = body.split(".")
    try:
        cents = int(whole) * 100 + int(fraction)
    except ValueError:
        _fail("CCB_BALANCE", field)
    if negative:
        if cents == 0:
            _fail("CCB_BALANCE", field)
        cents = -cents
    return cents


def _format_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    value = -cents if cents < 0 else cents
    return f"{sign}{value // 100}.{value % 100:02d}"


def parse_ccb(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Parse one observed CCB TXT statement.

    Returns metadata and records in original file order.  Unrecognised layouts,
    malformed values and broken balance chains raise ``Problem(..., 3)`` without
    including input values in the diagnostic.
    """
    text = _decode(data)
    lines = text[:-2].split("\r\n")
    if len(lines) < 5:
        _fail("CCB_STRUCTURE", "lines")
    if any(line == "" for line in lines):
        _fail("CCB_STRUCTURE", "blank_line")
    org_ok = _META_ORG_RE.fullmatch(lines[0]) is not None
    currency_match = _META_CURRENCY_RE.fullmatch(lines[1])
    account_ok = _META_ACCOUNT_RE.fullmatch(lines[2]) is not None
    if not org_ok or currency_match is None or not account_ok:
        _fail("CCB_PREAMBLE", "preamble")
    preamble_currency = currency_match.group(1)
    if lines[3] != ",".join(_HEADER):
        _fail("CCB_HEADER", "header")

    records: list[dict[str, str]] = []
    first_balance: str | None = None
    last_balance = ""
    previous_balance: int | None = None
    expense_total = 0
    income_total = 0
    expense_count = 0
    income_count = 0
    pairs_checked = 0

    for offset, line in enumerate(lines[4:]):
        line_no = 5 + offset
        if '"' in line:
            _fail("CCB_COLUMNS", "columns")
        cells = line.split(",")
        if len(cells) != len(_HEADER):
            _fail("CCB_COLUMNS", "columns")

        booked_date = _parse_date(cells[0], "booked_raw")
        trade_date = _parse_date(cells[1], "occurred_raw")
        if not _TIME_RE.fullmatch(cells[2]):
            _fail("CCB_TIME", "occurred_raw")

        if (cells[3] == "") == (cells[4] == ""):
            _fail("CCB_DIRECTION", "direction")
        if cells[3] != "":
            expense = _parse_positive_cents(cells[3], "debit_raw")
            income = 0
            direction = "out"
            actual_amount = cells[3]
            expense_total += expense
            expense_count += 1
        else:
            expense = 0
            income = _parse_positive_cents(cells[4], "credit_raw")
            direction = "in"
            actual_amount = cells[4]
            income_total += income
            income_count += 1

        balance = _parse_balance_cents(cells[5], "balance_raw")
        if cells[6] != _CURRENCY_RAW or cells[6] != preamble_currency:
            _fail("CCB_CURRENCY", "currency_raw")

        if previous_balance is not None:
            if previous_balance + income - expense != balance:
                _fail("CCB_BALANCE_CHAIN", "balance_raw")
            pairs_checked += 1
        else:
            first_balance = cells[5]
        previous_balance = balance
        last_balance = cells[5]

        records.append(
            {
                "record_no": str(offset + 1),
                "line_start": str(line_no),
                "line_end": str(line_no),
                "booked_raw": cells[0],
                "occurred_raw": cells[1],
                "debit_raw": cells[3],
                "credit_raw": cells[4],
                "balance_raw": cells[5],
                "currency_raw": cells[6],
                "memo_raw": cells[7],
                "counterparty_account_raw": cells[8],
                "counterparty_raw": cells[9],
                "raw_cells_json": json.dumps(cells, ensure_ascii=False, separators=(",", ":")),
                "occurred_at": f"{trade_date.isoformat()}T{cells[2]}",
                "time_precision": "second",
                "booked_at": booked_date.isoformat(),
                "book_precision": "day",
                "timezone": _TIMEZONE,
                "actual_amount": actual_amount,
                "actual_currency": _CURRENCY,
                "direction": direction,
                "balance": cells[5],
                "balance_currency": _CURRENCY,
                "flags_json": "[]",
            }
        )

    record_count = len(records)
    controls: dict[str, Any] = {
        "totals": "not_provided",
        "record_count": record_count,
        "expense_count": expense_count,
        "income_count": income_count,
        "expense_total": _format_cents(expense_total),
        "income_total": _format_cents(income_total),
        "net_total": _format_cents(income_total - expense_total),
        "first_balance": first_balance if first_balance is not None else "",
        "last_balance": last_balance,
        "balance_pairs_checked": pairs_checked,
        "balance_pairs_matched": pairs_checked,
        "balance_chain": "verified" if pairs_checked else "not_applicable",
    }
    meta: dict[str, Any] = {
        "source": _SOURCE,
        "variant": _VARIANT,
        "encoding": "utf-8",
        "bom": False,
        "line_ending": "CRLF",
        "delimiter": ",",
        "trailing_newline": True,
        "preamble": lines[:3],
        "header": list(_HEADER),
        "header_row": 4,
        "footer": [],
        "controls": controls,
        "record_count": record_count,
        "line_count": len(lines),
        "data_line_start": 5,
        "data_line_end": 4 + record_count,
        "currency": _CURRENCY,
        "timezone": _TIMEZONE,
    }
    return meta, records
