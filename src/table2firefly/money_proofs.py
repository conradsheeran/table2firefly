"""Deterministic evidence primitives for /2 economic-event amount proofs.

Only strict parsing and projection of synthetic/evidence record fields lives
here: no ledger I/O, no formulas, no floating point and no semantic keyword
matching.  Amounts stay as exact ``Decimal`` plus the original decimal text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal, InvalidOperation
from typing import NoReturn, TypeGuard

from .models import RECORD_COLUMNS, RESOLVED_DECISION_COLUMNS, TARGET_TIMEZONE, Problem

AMOUNT_FIELDS: tuple[str, ...] = ("actual_amount", "amount", "foreign_amount")
PAIR_CURRENCY: dict[str, str] = {
    "amount": "currency",
    "actual_amount": "actual_currency",
    "foreign_amount": "foreign_currency",
}
EXPLICIT_DIRECTIONS: frozenset[str] = frozenset({"in", "out"})
DIRECTIONS: frozenset[str] = frozenset({"", "in", "out", "neutral", "unknown"})
CLOSED_STATUSES: frozenset[str] = frozenset({"交易关闭", "已撤销"})

KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}:\d{2}))?$")

MAX_AMOUNT_TEXT = 100
MIN_MAIN_DATE = date(1984, 1, 1)
MAX_BOOK_DATE = date(2038, 1, 16)
_RESERVED_ROW_KEYS = frozenset(RESOLVED_DECISION_COLUMNS)


def is_str(value: object) -> TypeGuard[str]:
    return type(value) is str


def is_key(value: object) -> TypeGuard[str]:
    return is_str(value) and KEY_RE.fullmatch(value) is not None


def is_id(value: object) -> TypeGuard[str]:
    return is_str(value) and ID_RE.fullmatch(value) is not None


def is_currency(value: object) -> TypeGuard[str]:
    return is_str(value) and CURRENCY_RE.fullmatch(value) is not None


def _raise(code: str, exit_code: int, *, ref: str = "", field: str = "") -> NoReturn:
    raise Problem(code, exit_code, ref=ref, field=field)


def require_record_row(value: object, ref: str) -> dict[str, str]:
    """Validate a record mapping and return a fixed-column string row."""
    if not isinstance(value, dict):
        _raise("invalid_record", 5, ref=ref, field="record")
    for key, item in value.items():
        if not is_str(key) or not is_str(item):
            _raise("invalid_record", 5, ref=ref, field="record")
        if key in _RESERVED_ROW_KEYS or key.startswith("t2f_"):
            _raise("invalid_record", 5, ref=ref, field="record")
    row = {column: value.get(column, "") for column in RECORD_COLUMNS}
    for key, item in value.items():
        if key not in row:
            row[key] = item
    row_ref = row.get("ref", "")
    if row_ref != "" and row_ref != ref:
        _raise("invalid_record_ref", 5, ref=ref, field="ref")
    record_id = row.get("record_id", "")
    if record_id == "" or len(record_id) > 512 or "\x00" in record_id:
        _raise("invalid_record_id", 5, ref=ref, field="record_id")
    return row


def parse_decimal_amount(text: object, *, ref: str, field: str) -> Decimal:
    if not is_str(text) or len(text) > MAX_AMOUNT_TEXT:
        _raise("evidence_amount_invalid", 6, ref=ref, field=field)
    if AMOUNT_RE.fullmatch(text) is None:
        _raise("evidence_amount_invalid", 6, ref=ref, field=field)
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        _raise("evidence_amount_invalid", 6, ref=ref, field=field)
    if not parsed.is_finite() or parsed < 0:
        _raise("evidence_amount_invalid", 6, ref=ref, field=field)
    return parsed


@dataclass(frozen=True)
class MoneyPair:
    field: str
    amount: str
    currency: str
    value: Decimal


@dataclass(frozen=True)
class RecordMoney:
    pairs: dict[str, MoneyPair]

    def canonical_for(self, currency: str) -> MoneyPair | None:
        """Highest-priority pair for ``currency``: actual, amount, foreign."""
        for field_name in AMOUNT_FIELDS:
            pair = self.pairs.get(field_name)
            if pair is not None and pair.currency == currency:
                return pair
        return None

    def currencies(self) -> tuple[str, ...]:
        return tuple(sorted({pair.currency for pair in self.pairs.values()}))


def parse_record_money(row: dict[str, str], ref: str) -> RecordMoney:
    pairs: dict[str, MoneyPair] = {}
    for field_name in AMOUNT_FIELDS:
        currency_field = PAIR_CURRENCY[field_name]
        raw_amount = row.get(field_name, "")
        raw_currency = row.get(currency_field, "")
        if raw_amount == "" and raw_currency == "":
            continue
        if raw_amount == "" or raw_currency == "":
            missing = field_name if raw_amount == "" else currency_field
            _raise("evidence_amount_pair_incomplete", 6, ref=ref, field=missing)
        value = parse_decimal_amount(raw_amount, ref=ref, field=field_name)
        if not is_currency(raw_currency):
            _raise("evidence_currency_invalid", 6, ref=ref, field=currency_field)
        pairs[field_name] = MoneyPair(
            field=field_name,
            amount=raw_amount,
            currency=raw_currency,
            value=value,
        )
    return RecordMoney(pairs=pairs)


def record_direction(row: dict[str, str], ref: str) -> str:
    direction = row.get("direction", "")
    if direction not in DIRECTIONS:
        _raise("evidence_direction_invalid", 6, ref=ref, field="direction")
    return direction


def parse_source_ref(value: object, field: str, allowed: frozenset[str]) -> tuple[str, str]:
    if not is_str(value):
        _raise("invalid_type", 5, field=field)
    parts = value.split(".")
    if len(parts) != 2 or not is_key(parts[0]) or parts[1] not in allowed:
        _raise("invalid_source_ref", 5, field=field)
    return parts[0], parts[1]


def format_time(
    row: dict[str, str],
    ref: str,
    value_field: str,
    precision_field: str,
    *,
    book: bool,
) -> tuple[str, bool]:
    value = row.get(value_field, "")
    if value == "":
        _raise("time_missing", 6, ref=ref, field=value_field)
    match = TIME_RE.fullmatch(value)
    if match is None:
        _raise("time_invalid", 6, ref=ref, field=value_field)
    day_text = match.group(1)
    clock_text = match.group(2)
    try:
        day_value = date.fromisoformat(day_text)
        if clock_text is not None:
            hour_text, minute_text, second_text = clock_text.split(":")
            hour, minute, second = int(hour_text), int(minute_text), int(second_text)
            if hour > 23 or minute > 59 or second > 59:
                raise ValueError("clock out of range")
            time.fromisoformat(clock_text)
    except ValueError:
        _raise("time_invalid", 6, ref=ref, field=value_field)

    expected_precision = "day" if clock_text is None else "second"
    if row.get(precision_field, "") != expected_precision:
        _raise("time_precision_conflict", 6, ref=ref, field=precision_field)
    if row.get("timezone", "") != TARGET_TIMEZONE:
        _raise("timezone_unsupported", 6, ref=ref, field="timezone")
    if day_value < MIN_MAIN_DATE or (book and day_value > MAX_BOOK_DATE):
        _raise("date_out_of_range", 6, ref=ref, field=value_field)
    if clock_text is None:
        return f"{day_text} 00:00:00", True
    return f"{day_text} {clock_text}", False


def record_day_for_same_event(row: dict[str, str], ref: str) -> date:
    value = row.get("occurred_at", "")
    if value == "":
        _raise("same_event_date_unproven", 6, ref=ref, field="occurred_at")
    match = TIME_RE.fullmatch(value)
    if match is None:
        _raise("same_event_date_unproven", 6, ref=ref, field="occurred_at")
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        _raise("same_event_date_unproven", 6, ref=ref, field="occurred_at")
