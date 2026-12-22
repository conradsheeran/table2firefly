"""Resolve declarative decisions against immutable synthetic/evidence records.

The public entry point is :func:`resolve`.  It consumes already-validated batch
records (the fixed evidence columns), strict decision objects and the minimal
offline ledger snapshot.  It verifies coverage, references, evidence-backed
amounts/directions/times, ``checks`` bindings and exclusion/link safety, then
projects the per-record resolved view and the import transactions.

This first version deliberately supports only a provable subset.  Any evidence
that cannot be represented without guessing is blocked with a ``Problem``
(exit code 6 for unproven/unrepresentable or pending input, 5 for invalid
decisions, coverage, references, contradictions or unsafe exclusions).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from .models import (
    RECORD_COLUMNS,
    RESOLVED_DECISION_COLUMNS,
    TARGET_TIMEZONE,
    Problem,
    canonical,
    digest,
)

# ---------------------------------------------------------------------------
# Fixed vocabularies and syntax
# ---------------------------------------------------------------------------

_ACTIONS = frozenset({"import", "existing", "exclude", "pending"})
_ROLES = frozenset({"primary", "same_event", "other_leg", "context"})
_TX_TYPES = frozenset({"withdrawal", "deposit", "transfer"})
# New counterparties are only income/expense counterparts; assets require an ID.
_NEW_COUNTERPARTY_TYPES = frozenset({"expense", "revenue"})
_LEDGER_ACCOUNT_TYPES = frozenset({"asset", "expense", "revenue"})

_IMPORT_REASONS = frozenset(
    {
        "same_purchase",
        "single_record",
        "single_evidence",
        "same_event",
        "transfer",
        "refund",
        "reimbursement",
    }
)
_EXISTING_REASONS = frozenset({"matched_existing"})
_NO_MOVEMENT = "no_movement"
_DUPLICATE_EVIDENCE = "duplicate_evidence"
_EXCLUDE_REASONS = frozenset({_NO_MOVEMENT, _DUPLICATE_EVIDENCE})
_LINK_KINDS = frozenset({"refund_of", "cancellation_of"})
_EXPLICIT_DIRECTIONS = frozenset({"in", "out"})
_DIRECTIONS = frozenset({"", "in", "out", "neutral", "unknown"})

_AMOUNT_FIELDS = ("actual_amount", "amount", "foreign_amount")
_AMOUNT_FIELD_SET = frozenset(_AMOUNT_FIELDS)
_PAIR_CURRENCY = {
    "amount": "currency",
    "actual_amount": "actual_currency",
    "foreign_amount": "foreign_currency",
}
_CLOSED_STATUSES = frozenset({"交易关闭", "已撤销"})
_MAX_REASON = 2000
_MAX_SCOPE = 2000
_MAX_NAME = 255
_MAX_DESCRIPTION = 1000
_MAX_NOTES = 32768
_MAX_TAGS = 255
_MAX_TAG_LEN = 255
_MAX_AMOUNT_TEXT = 100

_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}:\d{2}))?$")
_PENDING_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

_MIN_MAIN_DATE = date(1984, 1, 1)
_MAX_BOOK_DATE = date(2038, 1, 16)

_TX_REQUIRED_KEYS = frozenset(
    {"type", "source", "destination", "amount_from", "date_from", "description"}
)
_TX_OPTIONAL_KEYS = frozenset(
    {
        "book_from",
        "foreign_from",
        "category_id",
        "budget_id",
        "tags",
        "notes",
    }
)
_TX_KEYS = _TX_REQUIRED_KEYS | _TX_OPTIONAL_KEYS
_CHECK_BASE_KEYS = frozenset({"decision_id", "record_ids", "checked_at", "scope", "result"})
_CHECK_MATCHED_KEYS = frozenset({"group_id", "journal_id", "amount", "currency_code", "direction"})
_DECISION_COLUMN_SET = frozenset(RESOLVED_DECISION_COLUMNS)
_T2F_COLUMNS = (
    "t2f_type",
    "t2f_source",
    "t2f_destination",
    "t2f_description",
    "t2f_amount",
    "t2f_currency_code",
    "t2f_date",
    "t2f_book_date",
    "t2f_time_padded",
    "t2f_category_id",
    "t2f_budget_id",
    "t2f_tags",
    "t2f_notes",
    "t2f_foreign_amount",
    "t2f_foreign_currency_code",
    "t2f_amount_from",
    "t2f_foreign_from",
    "t2f_date_from",
    "t2f_book_from",
)
_RESERVED_COLUMN_SET = _DECISION_COLUMN_SET | frozenset(_T2F_COLUMNS)


# ---------------------------------------------------------------------------
# Internal data model
# ---------------------------------------------------------------------------


@dataclass
class _Errors:
    five: list[Problem] = field(default_factory=list)
    six: list[Problem] = field(default_factory=list)

    def add(self, problem: Problem) -> None:
        if problem.exit_code == 5:
            self.five.append(problem)
        else:
            self.six.append(problem)

    def raise_first(self) -> None:
        if self.five:
            raise self.five[0]
        if self.six:
            raise self.six[0]


@dataclass(frozen=True)
class _SourceRef:
    ref: str
    field: str


@dataclass(frozen=True)
class _TxSpec:
    type: str
    source: dict[str, str]
    destination: dict[str, str]
    amount_from: _SourceRef
    date_from: _SourceRef
    book_from: _SourceRef | None
    foreign_from: _SourceRef | None
    description: str
    category_id: str
    budget_id: str
    tags: tuple[str, ...]
    notes: str


@dataclass(frozen=True)
class _Decision:
    decision_id: str
    action: str
    members: dict[str, str]
    primary_ref: str
    reason_code: str
    reason: str
    links: tuple[tuple[str, str], ...]
    anchor: str | None
    transaction: _TxSpec | None
    existing_group_id: str | None
    existing_journal_id: str | None
    duplicate_of: str | None


@dataclass(frozen=True)
class _Check:
    decision_id: str
    record_ids: tuple[str, ...]
    result: str
    group_id: str | None
    journal_id: str | None
    amount_value: Decimal | None
    currency_code: str | None
    direction: str | None


@dataclass(frozen=True)
class _Record:
    index: int
    ref: str
    record_id: str
    row: dict[str, str]


@dataclass(frozen=True)
class _MoneyPair:
    field: str
    amount: str
    currency: str
    value: Decimal


@dataclass(frozen=True)
class _RecordMoney:
    pairs: dict[str, _MoneyPair]

    def canonical_for(self, currency: str) -> _MoneyPair | None:
        """Return the highest-priority pair for ``currency``.

        Priority is actual (booked) amount, then the original transaction
        amount, then a declared foreign amount.  This prevents a lower-priority
        value from silently overriding the actual/original figure.
        """
        for field_name in _AMOUNT_FIELDS:
            pair = self.pairs.get(field_name)
            if pair is not None and pair.currency == currency:
                return pair
        return None

    def currencies(self) -> tuple[str, ...]:
        return tuple(sorted({pair.currency for pair in self.pairs.values()}))


@dataclass(frozen=True)
class _Side:
    currency: str
    value: Decimal
    direction: str


@dataclass(frozen=True)
class _ImportResult:
    transaction: dict[str, Any]
    links: tuple[tuple[str, str], ...]
    direction: str
    sides: tuple[_Side, ...]
    primary_record: _Record


@dataclass(frozen=True)
class _ExistingResult:
    links: tuple[tuple[str, str], ...]
    direction: str
    sides: tuple[_Side, ...]
    group_id: str
    journal_id: str
    primary_record: _Record


@dataclass(frozen=True)
class _ExcludeResult:
    links: tuple[tuple[str, str], ...]


_Result = _ImportResult | _ExistingResult | _ExcludeResult


@dataclass
class _Context:
    records: list[_Record]
    by_ref: dict[str, _Record]
    by_id: dict[str, _Record]
    decisions: dict[str, _Decision]
    base_keys: tuple[str, ...]
    ledger_namespace: str
    ledger_timezone: str
    money_cache: dict[str, _RecordMoney] = field(default_factory=dict)
    strict_same_event_dates: bool = False

    def money(self, rec: _Record) -> _RecordMoney:
        cached = self.money_cache.get(rec.ref)
        if cached is None:
            cached = _parse_record_money(rec)
            self.money_cache[rec.ref] = cached
        return cached


# ---------------------------------------------------------------------------
# Small validation helpers
# ---------------------------------------------------------------------------


def _is_key(value: Any) -> bool:
    return isinstance(value, str) and _KEY_RE.fullmatch(value) is not None


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _is_currency(value: Any) -> bool:
    return isinstance(value, str) and _CURRENCY_RE.fullmatch(value) is not None


def _parse_decimal(
    value: Any,
    *,
    exit_code: int,
    code: str,
    ref: str,
    field_name: str,
    positive: bool,
) -> Decimal:
    if not isinstance(value, str) or len(value) > _MAX_AMOUNT_TEXT:
        raise Problem(code, exit_code, ref=ref, field=field_name)
    if _AMOUNT_RE.fullmatch(value) is None:
        raise Problem(code, exit_code, ref=ref, field=field_name)
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise Problem(code, exit_code, ref=ref, field=field_name) from None
    if not parsed.is_finite() or parsed < 0:
        raise Problem(code, exit_code, ref=ref, field=field_name)
    if positive and parsed == 0:
        raise Problem("amount_not_positive", exit_code, ref=ref, field=field_name)
    return parsed


def _parse_source_ref(value: Any, field_name: str, allowed: frozenset[str]) -> _SourceRef:
    if not isinstance(value, str):
        raise Problem("invalid_type", 5, field=field_name)
    parts = value.split(".")
    if len(parts) != 2 or not _is_key(parts[0]) or parts[1] not in allowed:
        raise Problem("invalid_source_ref", 5, field=field_name)
    return _SourceRef(ref=parts[0], field=parts[1])


# ---------------------------------------------------------------------------
# Structural parsing: decisions, transactions, checks
# ---------------------------------------------------------------------------


def _parse_members(raw: Any, decision_id: str) -> tuple[dict[str, str], str]:
    if raw is None:
        raise Problem("missing_field", 5, ref=decision_id, field="members")
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, ref=decision_id, field="members")
    if not raw:
        raise Problem("missing_field", 5, ref=decision_id, field="members")
    members: dict[str, str] = {}
    for ref, role in raw.items():
        if not _is_key(ref) or not isinstance(role, str) or role not in _ROLES:
            raise Problem("invalid_member_role", 5, ref=decision_id, field="members")
        members[ref] = role
    primaries = [ref for ref, role in members.items() if role == "primary"]
    if len(primaries) != 1:
        raise Problem("invalid_members", 5, ref=decision_id, field="members")
    return members, primaries[0]


def _parse_links(raw: Any, decision_id: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, list):
        raise Problem("invalid_links", 5, ref=decision_id, field="links")
    links: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"kind", "target"}:
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        kind = item.get("kind")
        target = item.get("target")
        if (
            not isinstance(kind, str)
            or kind not in _LINK_KINDS
            or not isinstance(target, str)
            or not target
        ):
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        pair = (kind, target)
        if pair in seen:
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        seen.add(pair)
        links.append(pair)
    links.sort()
    return tuple(links)


def _parse_account(raw: Any, field_name: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, field=field_name)
    keys = set(raw)
    if keys == {"id"}:
        account_id = raw.get("id")
        if not _is_id(account_id):
            raise Problem("invalid_account", 5, field=field_name)
        assert isinstance(account_id, str)
        return {"id": account_id}
    if keys == {"name", "type"}:
        name = raw.get("name")
        kind = raw.get("type")
        if (
            not isinstance(name, str)
            or name.strip() == ""
            or len(name) > _MAX_NAME
            or "\x00" in name
            or not isinstance(kind, str)
            or kind not in _NEW_COUNTERPARTY_TYPES
        ):
            raise Problem("invalid_account", 5, field=field_name)
        return {"name": name, "type": kind}
    raise Problem("invalid_account", 5, field=field_name)


def _parse_tags(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise Problem("invalid_type", 5, field="tags")
    if len(raw) > _MAX_TAGS:
        raise Problem("invalid_tags", 5, field="tags")
    tags: list[str] = []
    seen: set[str] = set()
    for tag in raw:
        if (
            not isinstance(tag, str)
            or tag == ""
            or len(tag) > _MAX_TAG_LEN
            or tag != tag.strip()
            or "," in tag
            or "\x00" in tag
        ):
            raise Problem("invalid_tags", 5, field="tags")
        if tag in seen:
            raise Problem("invalid_tags", 5, field="tags")
        seen.add(tag)
        tags.append(tag)
    return tuple(tags)


def _parse_transaction(raw: Any) -> _TxSpec:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, field="transaction")
    for key in raw:
        if not isinstance(key, str) or key not in _TX_KEYS:
            raise Problem("unknown_field", 5, field="transaction")
    for required in sorted(_TX_REQUIRED_KEYS):
        if required not in raw:
            raise Problem("missing_field", 5, field=required)

    tx_type = raw.get("type")
    if not isinstance(tx_type, str) or tx_type not in _TX_TYPES:
        raise Problem("invalid_type", 5, field="type")
    source = _parse_account(raw.get("source"), "source")
    destination = _parse_account(raw.get("destination"), "destination")

    amount_from = _parse_source_ref(raw.get("amount_from"), "amount_from", _AMOUNT_FIELD_SET)
    date_from = _parse_source_ref(
        raw.get("date_from"), "date_from", frozenset({"occurred_at", "booked_at"})
    )

    book_from: _SourceRef | None = None
    if "book_from" in raw and raw.get("book_from") != "":
        book_from = _parse_source_ref(raw.get("book_from"), "book_from", frozenset({"booked_at"}))
    foreign_from: _SourceRef | None = None
    if "foreign_from" in raw and raw.get("foreign_from") != "":
        foreign_from = _parse_source_ref(raw.get("foreign_from"), "foreign_from", _AMOUNT_FIELD_SET)

    description = raw.get("description")
    if not isinstance(description, str):
        raise Problem("invalid_type", 5, field="description")
    if (
        description.strip() == ""
        or len(description) > _MAX_DESCRIPTION
        or "\n" in description
        or "\r" in description
        or "\x00" in description
    ):
        raise Problem("invalid_description", 5, field="description")

    category_id = raw.get("category_id", "")
    if not isinstance(category_id, str):
        raise Problem("invalid_type", 5, field="category_id")
    if category_id != "" and not _is_id(category_id):
        raise Problem("invalid_category_id", 5, field="category_id")

    budget_id = raw.get("budget_id", "")
    if not isinstance(budget_id, str):
        raise Problem("invalid_type", 5, field="budget_id")
    if budget_id != "" and not _is_id(budget_id):
        raise Problem("invalid_budget_id", 5, field="budget_id")

    tags = _parse_tags(raw.get("tags", []))

    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        raise Problem("invalid_type", 5, field="notes")
    if len(notes) > _MAX_NOTES or "\x00" in notes:
        raise Problem("invalid_notes", 5, field="notes")

    return _TxSpec(
        type=tx_type,
        source=source,
        destination=destination,
        amount_from=amount_from,
        date_from=date_from,
        book_from=book_from,
        foreign_from=foreign_from,
        description=description,
        category_id=category_id,
        budget_id=budget_id,
        tags=tags,
        notes=notes,
    )


def _parse_decision(raw: Any) -> _Decision:
    if not isinstance(raw, dict):
        raise Problem("invalid_decision", 5, field="decision")
    decision_id = raw.get("decision_id")
    if not _is_key(decision_id):
        raise Problem("invalid_decision_id", 5, field="decision_id")
    assert isinstance(decision_id, str)

    action = raw.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        raise Problem("invalid_action", 5, ref=decision_id, field="action")

    allowed_keys = {
        "import": {
            "decision_id",
            "action",
            "members",
            "anchor",
            "reason_code",
            "reason",
            "transaction",
            "links",
        },
        "existing": {
            "decision_id",
            "action",
            "members",
            "reason_code",
            "reason",
            "existing_group_id",
            "existing_journal_id",
            "links",
        },
        "exclude": {
            "decision_id",
            "action",
            "members",
            "reason_code",
            "reason",
            "duplicate_of",
        },
        "pending": {
            "decision_id",
            "action",
            "members",
            "reason_code",
            "reason",
            "links",
        },
    }[action]
    for key in raw:
        if not isinstance(key, str) or key not in allowed_keys:
            raise Problem("unknown_field", 5, ref=decision_id, field="decision")

    for required in ("members", "reason_code", "reason"):
        if required not in raw:
            raise Problem("missing_field", 5, ref=decision_id, field=required)

    members, primary_ref = _parse_members(raw.get("members"), decision_id)

    reason_code = raw.get("reason_code")
    if not isinstance(reason_code, str):
        raise Problem("invalid_type", 5, ref=decision_id, field="reason_code")
    if reason_code == "":
        raise Problem("missing_field", 5, ref=decision_id, field="reason_code")
    if action == "import":
        if reason_code not in _IMPORT_REASONS:
            raise Problem("invalid_reason_code", 5, ref=decision_id, field="reason_code")
    elif action == "existing":
        if reason_code not in _EXISTING_REASONS:
            raise Problem("invalid_reason_code", 5, ref=decision_id, field="reason_code")
    elif action == "exclude":
        if reason_code not in _EXCLUDE_REASONS:
            raise Problem("invalid_reason_code", 5, ref=decision_id, field="reason_code")
    else:
        if reason_code == "other" or _PENDING_REASON_RE.fullmatch(reason_code) is None:
            raise Problem("invalid_reason_code", 5, ref=decision_id, field="reason_code")

    reason = raw.get("reason")
    if not isinstance(reason, str):
        raise Problem("invalid_type", 5, ref=decision_id, field="reason")
    if reason.strip() == "":
        raise Problem("missing_field", 5, ref=decision_id, field="reason")
    if len(reason) > _MAX_REASON or "\x00" in reason:
        raise Problem("invalid_reason", 5, ref=decision_id, field="reason")

    links: tuple[tuple[str, str], ...] = ()
    if "links" in raw:
        links = _parse_links(raw.get("links"), decision_id)

    anchor: str | None = None
    transaction: _TxSpec | None = None
    existing_group_id: str | None = None
    existing_journal_id: str | None = None
    duplicate_of: str | None = None

    if action == "import":
        if "anchor" not in raw:
            raise Problem("missing_field", 5, ref=decision_id, field="anchor")
        anchor_raw = raw.get("anchor")
        if not _is_key(anchor_raw):
            raise Problem("invalid_reference", 5, ref=decision_id, field="anchor")
        assert isinstance(anchor_raw, str)
        anchor = anchor_raw
        if "transaction" not in raw:
            raise Problem("missing_field", 5, ref=decision_id, field="transaction")
        transaction = _parse_transaction(raw.get("transaction"))
    elif action == "existing":
        if "existing_group_id" not in raw:
            raise Problem("missing_field", 5, ref=decision_id, field="existing_group_id")
        group_raw = raw.get("existing_group_id")
        if not _is_id(group_raw):
            raise Problem(
                "invalid_existing_group_id", 5, ref=decision_id, field="existing_group_id"
            )
        assert isinstance(group_raw, str)
        existing_group_id = group_raw
        if "existing_journal_id" in raw and raw.get("existing_journal_id") != "":
            journal_raw = raw.get("existing_journal_id")
            if not _is_id(journal_raw):
                raise Problem(
                    "invalid_existing_journal_id",
                    5,
                    ref=decision_id,
                    field="existing_journal_id",
                )
            assert isinstance(journal_raw, str)
            existing_journal_id = journal_raw
    elif action == "exclude":
        if reason_code == _NO_MOVEMENT:
            if "duplicate_of" in raw:
                raise Problem("invalid_duplicate_of", 5, ref=decision_id, field="duplicate_of")
        else:
            if "duplicate_of" not in raw or raw.get("duplicate_of") == "":
                raise Problem("missing_field", 5, ref=decision_id, field="duplicate_of")
            duplicate_raw = raw.get("duplicate_of")
            if not isinstance(duplicate_raw, str):
                raise Problem("invalid_duplicate_of", 5, ref=decision_id, field="duplicate_of")
            if not _is_key(duplicate_raw):
                raise Problem("invalid_duplicate_of", 5, ref=decision_id, field="duplicate_of")
            duplicate_of = duplicate_raw

    return _Decision(
        decision_id=decision_id,
        action=action,
        members=members,
        primary_ref=primary_ref,
        reason_code=reason_code,
        reason=reason,
        links=links,
        anchor=anchor,
        transaction=transaction,
        existing_group_id=existing_group_id,
        existing_journal_id=existing_journal_id,
        duplicate_of=duplicate_of,
    )


def _parse_check(raw: Any) -> _Check:
    if not isinstance(raw, dict):
        raise Problem("invalid_check", 5, field="checks")
    for key in raw:
        if not isinstance(key, str):
            raise Problem("invalid_check", 5, field="checks")
    result = raw.get("result")
    if not isinstance(result, str) or result not in {"not_found", "matched"}:
        raise Problem("invalid_check", 5, field="result")
    expected_keys = set(_CHECK_BASE_KEYS)
    if result == "matched":
        expected_keys |= _CHECK_MATCHED_KEYS
    if set(raw) != expected_keys:
        if set(raw) - expected_keys:
            raise Problem("invalid_check", 5, field="checks")
        missing = expected_keys - set(raw)
        raise Problem("invalid_check", 5, field=sorted(missing)[0])

    decision_id = raw.get("decision_id")
    if not _is_key(decision_id):
        raise Problem("invalid_check", 5, field="decision_id")
    assert isinstance(decision_id, str)

    record_ids_raw = raw.get("record_ids")
    if not isinstance(record_ids_raw, list) or not record_ids_raw:
        raise Problem("invalid_check", 5, field="record_ids")
    record_ids: list[str] = []
    seen: set[str] = set()
    for item in record_ids_raw:
        if not isinstance(item, str) or item == "" or item in seen:
            raise Problem("invalid_check", 5, field="record_ids")
        seen.add(item)
        record_ids.append(item)

    checked_at = raw.get("checked_at")
    if not isinstance(checked_at, str) or "T" not in checked_at or len(checked_at) > 64:
        raise Problem("invalid_check", 5, field="checked_at")
    try:
        parsed_at = datetime.fromisoformat(checked_at)
    except ValueError:
        raise Problem("invalid_check", 5, field="checked_at") from None
    if parsed_at.tzinfo is None or parsed_at.utcoffset() is None:
        raise Problem("invalid_check", 5, field="checked_at")

    scope = raw.get("scope")
    if (
        not isinstance(scope, str)
        or scope.strip() == ""
        or len(scope) > _MAX_SCOPE
        or "\x00" in scope
    ):
        raise Problem("invalid_check", 5, field="scope")

    group_id: str | None = None
    journal_id: str | None = None
    amount_value: Decimal | None = None
    currency_code: str | None = None
    direction: str | None = None

    if result == "matched":
        group_raw = raw.get("group_id")
        if not _is_id(group_raw):
            raise Problem("invalid_check", 5, field="group_id")
        assert isinstance(group_raw, str)
        group_id = group_raw
        journal_raw = raw.get("journal_id")
        if not _is_id(journal_raw):
            raise Problem("invalid_check", 5, field="journal_id")
        assert isinstance(journal_raw, str)
        journal_id = journal_raw
        amount_raw = raw.get("amount")
        amount_value = _parse_decimal(
            amount_raw,
            exit_code=5,
            code="invalid_check",
            ref="",
            field_name="amount",
            positive=True,
        )
        currency_raw = raw.get("currency_code")
        if not _is_currency(currency_raw):
            raise Problem("invalid_check", 5, field="currency_code")
        assert isinstance(currency_raw, str)
        currency_code = currency_raw
        direction_raw = raw.get("direction")
        if not isinstance(direction_raw, str) or direction_raw not in _EXPLICIT_DIRECTIONS:
            raise Problem("invalid_check", 5, field="direction")
        direction = direction_raw

    return _Check(
        decision_id=decision_id,
        record_ids=tuple(record_ids),
        result=result,
        group_id=group_id,
        journal_id=journal_id,
        amount_value=amount_value,
        currency_code=currency_code,
        direction=direction,
    )


# ---------------------------------------------------------------------------
# Records and evidence primitives
# ---------------------------------------------------------------------------


def _index_records(
    records: Any,
) -> tuple[list[_Record], dict[str, _Record], dict[str, _Record], tuple[str, ...]]:
    if not isinstance(records, list):
        raise Problem("invalid_records", 5, field="records")
    base_keys: list[str] = list(RECORD_COLUMNS)
    extra_keys: set[str] = set()
    for raw in records:
        if not isinstance(raw, dict):
            raise Problem("invalid_record", 5, field="records")
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise Problem("invalid_record", 5, field="records")
            if key in _RESERVED_COLUMN_SET:
                raise Problem("invalid_record", 5, field="records")
            if key not in base_keys:
                extra_keys.add(key)
    base_keys.extend(sorted(extra_keys))
    base_key_set = set(base_keys)

    indexed: list[_Record] = []
    by_ref: dict[str, _Record] = {}
    by_id: dict[str, _Record] = {}
    for index, raw in enumerate(records):
        row = {key: raw.get(key, "") for key in base_keys}
        assert set(row) == base_key_set
        ref = row["ref"]
        record_id = row["record_id"]
        if not _is_key(ref):
            raise Problem("invalid_record_ref", 5, field="ref")
        if record_id == "" or len(record_id) > 512 or "\x00" in record_id:
            raise Problem("invalid_record_id", 5, field="record_id")
        if ref in by_ref:
            raise Problem("duplicate_record_ref", 5, ref=ref, field="ref")
        if record_id in by_id:
            raise Problem("duplicate_record_id", 5, ref=ref, field="record_id")
        rec = _Record(index=index, ref=ref, record_id=record_id, row=row)
        indexed.append(rec)
        by_ref[ref] = rec
        by_id[record_id] = rec
    return indexed, by_ref, by_id, tuple(base_keys)


def _read_ledger(ledger: Any) -> tuple[str, str, list[Any]]:
    if not isinstance(ledger, dict):
        raise Problem("invalid_ledger", 5, field="ledger")
    namespace = ledger.get("ledger_namespace")
    if not isinstance(namespace, str) or namespace == "" or "\x00" in namespace:
        raise Problem("invalid_ledger", 5, field="ledger_namespace")
    timezone_name = ledger.get("timezone", TARGET_TIMEZONE)
    if not isinstance(timezone_name, str) or timezone_name == "":
        raise Problem("invalid_ledger", 5, field="timezone")
    if timezone_name != TARGET_TIMEZONE:
        raise Problem("invalid_ledger", 5, field="timezone")
    checks = ledger.get("checks", [])
    if not isinstance(checks, list):
        raise Problem("invalid_ledger", 5, field="checks")
    return namespace, timezone_name, checks


def _parse_record_money(rec: _Record) -> _RecordMoney:
    pairs: dict[str, _MoneyPair] = {}
    for field_name in _AMOUNT_FIELDS:
        currency_field = _PAIR_CURRENCY[field_name]
        raw_amount = rec.row.get(field_name, "")
        raw_currency = rec.row.get(currency_field, "")
        if raw_amount == "" and raw_currency == "":
            continue
        if raw_amount == "" or raw_currency == "":
            missing_field = field_name if raw_amount == "" else currency_field
            raise Problem(
                "evidence_amount_pair_incomplete",
                6,
                ref=rec.ref,
                field=missing_field,
            )
        value = _parse_decimal(
            raw_amount,
            exit_code=6,
            code="evidence_amount_invalid",
            ref=rec.ref,
            field_name=field_name,
            positive=False,
        )
        if not _is_currency(raw_currency):
            raise Problem("evidence_currency_invalid", 6, ref=rec.ref, field=currency_field)
        pairs[field_name] = _MoneyPair(
            field=field_name,
            amount=raw_amount,
            currency=raw_currency,
            value=value,
        )
    return _RecordMoney(pairs=pairs)


def _record_direction(rec: _Record) -> str:
    direction = rec.row.get("direction", "")
    if direction not in _DIRECTIONS:
        raise Problem("evidence_direction_invalid", 6, ref=rec.ref, field="direction")
    return direction


def _resolve_selected(
    rec: _Record,
    money: _RecordMoney,
    source: _SourceRef,
    decision_field: str,
    *,
    positive: bool,
) -> _MoneyPair:
    pair = money.pairs.get(source.field)
    if pair is None:
        raise Problem("amount_unproven", 6, ref=rec.ref, field=decision_field)
    for higher_field in _AMOUNT_FIELDS:
        if higher_field == source.field:
            break
        higher = money.pairs.get(higher_field)
        if higher is not None and higher.currency == pair.currency and higher.value != pair.value:
            raise Problem("amount_basis_conflict", 5, ref=rec.ref, field=source.field)
    if positive and pair.value == 0:
        raise Problem("amount_not_positive", 6, ref=rec.ref, field=source.field)
    return pair


def _format_time(
    rec: _Record,
    value_field: str,
    precision_field: str,
    *,
    ledger_timezone: str,
    book: bool,
) -> tuple[str, bool]:
    value = rec.row.get(value_field, "")
    if value == "":
        raise Problem("time_missing", 6, ref=rec.ref, field=value_field)
    match = _TIME_RE.fullmatch(value)
    if match is None:
        raise Problem("time_invalid", 6, ref=rec.ref, field=value_field)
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
        raise Problem("time_invalid", 6, ref=rec.ref, field=value_field) from None

    expected_precision = "day" if clock_text is None else "second"
    if rec.row.get(precision_field, "") != expected_precision:
        raise Problem("time_precision_conflict", 6, ref=rec.ref, field=precision_field)
    if rec.row.get("timezone", "") != ledger_timezone:
        raise Problem("timezone_unsupported", 6, ref=rec.ref, field="timezone")
    if day_value < _MIN_MAIN_DATE or (book and day_value > _MAX_BOOK_DATE):
        raise Problem("date_out_of_range", 6, ref=rec.ref, field=value_field)

    if clock_text is None:
        return f"{day_text} 00:00:00", True
    return f"{day_text} {clock_text}", False


def _record_day(rec: _Record) -> date | None:
    value = rec.row.get("occurred_at", "")
    if value == "":
        return None
    match = _TIME_RE.fullmatch(value)
    if match is None:
        raise Problem("time_invalid", 6, ref=rec.ref, field="occurred_at")
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        raise Problem("time_invalid", 6, ref=rec.ref, field="occurred_at") from None


def _check_same_event_date(primary: _Record, member: _Record) -> None:
    """Strict /2 policy: same-event members must share the primary's local day."""
    primary_day = _record_day(primary)
    if primary_day is None:
        raise Problem("same_event_date_unproven", 6, ref=primary.ref, field="occurred_at")
    member_day = _record_day(member)
    if member_day is None:
        raise Problem("same_event_date_unproven", 6, ref=member.ref, field="occurred_at")
    if primary_day != member_day:
        raise Problem("same_event_date_conflict", 5, ref=member.ref, field="occurred_at")


def _check_corroborating_member(
    rec: _Record,
    money: _RecordMoney,
    direction: str,
    *,
    expected_direction: str,
    sides: tuple[tuple[str, Decimal], ...],
) -> None:
    """Ensure a same_event record corroborates, rather than extends, the event.

    Neutral/unknown members may corroborate when their money matches; a clear
    opposite direction or a differing same-currency amount is a conflict.
    """
    if direction in _EXPLICIT_DIRECTIONS and direction != expected_direction:
        raise Problem("same_event_direction_conflict", 5, ref=rec.ref, field="direction")
    if not money.pairs:
        raise Problem("same_event_amount_unproven", 6, ref=rec.ref, field="amount")
    side_map = dict(sides)
    matched = False
    undeclared = False
    for currency in money.currencies():
        pair = money.canonical_for(currency)
        assert pair is not None
        expected = side_map.get(currency)
        if expected is None:
            undeclared = True
            continue
        if pair.value != expected:
            raise Problem("same_event_amount_conflict", 5, ref=rec.ref, field="amount")
        matched = True
    if not matched:
        raise Problem("same_event_amount_unproven", 6, ref=rec.ref, field="amount")
    if undeclared:
        raise Problem("same_event_currency_undeclared", 6, ref=rec.ref, field="amount")


def _check_context_member(rec: _Record, money: _RecordMoney, direction: str) -> None:
    if any(pair.value > 0 for pair in money.pairs.values()):
        raise Problem("context_has_amount", 5, ref=rec.ref, field="members")
    if direction in _EXPLICIT_DIRECTIONS:
        raise Problem("context_has_direction", 5, ref=rec.ref, field="members")


def _check_other_leg_member(
    rec: _Record,
    money: _RecordMoney,
    direction: str,
    main_pair: _MoneyPair,
    foreign_pair: _MoneyPair | None,
) -> None:
    if direction in ("", "neutral", "unknown"):
        raise Problem("transfer_side_direction_unproven", 6, ref=rec.ref, field="direction")
    if direction != "in":
        raise Problem("transfer_side_direction_conflict", 5, ref=rec.ref, field="direction")
    if not money.pairs:
        raise Problem("transfer_side_amount_unproven", 6, ref=rec.ref, field="amount")
    matched = False
    for currency in money.currencies():
        pair = money.canonical_for(currency)
        assert pair is not None
        if currency == main_pair.currency:
            if pair.value != main_pair.value:
                raise Problem("transfer_side_amount_conflict", 5, ref=rec.ref, field="amount")
            matched = True
        elif foreign_pair is not None and currency == foreign_pair.currency:
            if pair.value != foreign_pair.value:
                raise Problem("transfer_side_amount_conflict", 5, ref=rec.ref, field="amount")
            matched = True
        elif foreign_pair is None:
            raise Problem("transfer_side_currency_undeclared", 6, ref=rec.ref, field="foreign_from")
        else:
            raise Problem("transfer_side_currency_conflict", 5, ref=rec.ref, field="amount")
    if not matched:
        raise Problem("transfer_side_amount_unproven", 6, ref=rec.ref, field="amount")


# ---------------------------------------------------------------------------
# Domain validation
# ---------------------------------------------------------------------------


def _ensure_known_members(d: _Decision, ctx: _Context) -> None:
    for ref in d.members:
        if ref not in ctx.by_ref:
            raise Problem("unknown_record_ref", 5, ref=d.decision_id, field="members")


def _ensure_import_refs(d: _Decision, tx: _TxSpec, ctx: _Context) -> None:
    if d.primary_ref not in ctx.by_ref:
        raise Problem("unknown_record_ref", 5, ref=d.decision_id, field="members")
    if d.anchor is None or d.anchor not in d.members:
        raise Problem("unknown_record_ref", 5, ref=d.decision_id, field="anchor")
    if tx.amount_from.ref not in d.members:
        raise Problem("unknown_record_ref", 5, ref=d.decision_id, field="amount_from")
    if tx.amount_from.ref != d.primary_ref:
        raise Problem("amount_source_not_primary", 5, ref=d.decision_id, field="amount_from")
    for source, field_name in (
        (tx.date_from, "date_from"),
        (tx.book_from, "book_from"),
        (tx.foreign_from, "foreign_from"),
    ):
        if source is not None and source.ref not in d.members:
            raise Problem("unknown_record_ref", 5, ref=d.decision_id, field=field_name)


def _validate_import(d: _Decision, tx: _TxSpec, ctx: _Context) -> _ImportResult:
    _ensure_known_members(d, ctx)
    _ensure_import_refs(d, tx, ctx)
    primary = ctx.by_ref[d.primary_ref]
    primary_direction = _record_direction(primary)
    if primary_direction not in _EXPLICIT_DIRECTIONS:
        raise Problem("direction_unproven", 6, ref=primary.ref, field="direction")
    expected_direction = {
        "withdrawal": "out",
        "deposit": "in",
        "transfer": "out",
    }[tx.type]
    if primary_direction != expected_direction:
        raise Problem("direction_conflict", 5, ref=primary.ref, field="direction")

    primary_money = ctx.money(primary)
    main_pair = _resolve_selected(
        primary,
        primary_money,
        tx.amount_from,
        "amount_from",
        positive=True,
    )

    foreign_pair: _MoneyPair | None = None
    if tx.foreign_from is not None:
        foreign_rec = ctx.by_ref[tx.foreign_from.ref]
        foreign_role = d.members[tx.foreign_from.ref]
        if foreign_role == "context" or (
            tx.type == "transfer" and foreign_role not in {"primary", "other_leg"}
        ):
            raise Problem("foreign_from_invalid_role", 5, ref=d.decision_id, field="foreign_from")
        foreign_money = ctx.money(foreign_rec)
        foreign_pair = _resolve_selected(
            foreign_rec,
            foreign_money,
            tx.foreign_from,
            "foreign_from",
            positive=True,
        )
        if foreign_pair.currency == main_pair.currency:
            raise Problem(
                "foreign_currency_not_distinct", 5, ref=d.decision_id, field="foreign_from"
            )

    primary_currencies = primary_money.currencies()
    if len(primary_currencies) > 1:
        if len(primary_currencies) > 2 or foreign_pair is None:
            raise Problem("primary_currency_unexplained", 6, ref=primary.ref, field="foreign_from")
        declared_currencies = {main_pair.currency, foreign_pair.currency}
        if declared_currencies != set(primary_currencies):
            raise Problem("primary_currency_unexplained", 6, ref=primary.ref, field="foreign_from")
        for currency in primary_currencies:
            expected = primary_money.canonical_for(currency)
            assert expected is not None
            chosen = main_pair if currency == main_pair.currency else foreign_pair
            if chosen.value != expected.value:
                raise Problem(
                    "primary_currency_unexplained", 6, ref=primary.ref, field="foreign_from"
                )

    if tx.date_from.field != "occurred_at":
        raise Problem("date_basis_unsupported", 6, ref=d.decision_id, field="date_from")
    date_rec = ctx.by_ref[tx.date_from.ref]
    date_text, date_padded = _format_time(
        date_rec,
        "occurred_at",
        "time_precision",
        ledger_timezone=ctx.ledger_timezone,
        book=False,
    )
    book_text = ""
    book_padded = False
    if tx.book_from is not None:
        book_rec = ctx.by_ref[tx.book_from.ref]
        book_text, book_padded = _format_time(
            book_rec,
            "booked_at",
            "book_precision",
            ledger_timezone=ctx.ledger_timezone,
            book=True,
        )

    for ref, role in d.members.items():
        if ref == d.primary_ref:
            continue
        rec = ctx.by_ref[ref]
        money = ctx.money(rec)
        direction = _record_direction(rec)
        if role == "context":
            _check_context_member(rec, money, direction)
        elif role == "other_leg":
            if tx.type != "transfer":
                raise Problem("other_leg_not_transfer", 5, ref=rec.ref, field="members")
            _check_other_leg_member(rec, money, direction, main_pair, foreign_pair)
        elif role == "same_event":
            if tx.type == "transfer":
                sides: tuple[tuple[str, Decimal], ...] = ((main_pair.currency, main_pair.value),)
            else:
                side_list = [(main_pair.currency, main_pair.value)]
                if foreign_pair is not None:
                    side_list.append((foreign_pair.currency, foreign_pair.value))
                sides = tuple(side_list)
            _check_corroborating_member(
                rec,
                money,
                direction,
                expected_direction=primary_direction,
                sides=sides,
            )
            if ctx.strict_same_event_dates:
                _check_same_event_date(primary, rec)

    assert d.anchor is not None
    anchor_rec = ctx.by_ref[d.anchor]
    external_id = "t2f1_" + digest(["t2f1", ctx.ledger_namespace, anchor_rec.record_id])
    record_ids = [rec.record_id for rec in ctx.records if rec.ref in d.members]
    transaction: dict[str, Any] = {
        "decision_id": d.decision_id,
        "record_ids": record_ids,
        "external_id": external_id,
        "identity_scope": "batch_only",
        "type": tx.type,
        "source": dict(tx.source),
        "destination": dict(tx.destination),
        "date": date_text,
        "book_date": book_text,
        "time_padded": date_padded or book_padded,
        "amount": main_pair.amount,
        "currency_code": main_pair.currency,
        "foreign_amount": foreign_pair.amount if foreign_pair is not None else "",
        "foreign_currency_code": (foreign_pair.currency if foreign_pair is not None else ""),
        "description": tx.description,
        "category_id": tx.category_id,
        "budget_id": tx.budget_id,
        "tags": list(tx.tags),
        "notes": tx.notes,
    }

    sides_out = [_Side(main_pair.currency, main_pair.value, primary_direction)]
    if foreign_pair is not None:
        foreign_direction = "in" if tx.type == "transfer" else primary_direction
        sides_out.append(_Side(foreign_pair.currency, foreign_pair.value, foreign_direction))
    return _ImportResult(
        transaction=transaction,
        links=d.links,
        direction=primary_direction,
        sides=tuple(sides_out),
        primary_record=primary,
    )


def _validate_existing(d: _Decision, check: _Check, ctx: _Context) -> _ExistingResult:
    _ensure_known_members(d, ctx)
    if d.primary_ref not in ctx.by_ref:
        raise Problem("unknown_record_ref", 5, ref=d.decision_id, field="members")
    primary = ctx.by_ref[d.primary_ref]
    primary_direction = _record_direction(primary)
    if primary_direction not in _EXPLICIT_DIRECTIONS:
        raise Problem("direction_unproven", 6, ref=primary.ref, field="direction")
    if check.direction is None or primary_direction != check.direction:
        raise Problem("existing_direction_mismatch", 5, ref=primary.ref, field="direction")
    if check.currency_code is None or check.amount_value is None:
        raise Problem("check_unbound", 5, ref=d.decision_id, field="checks")
    primary_money = ctx.money(primary)
    if not primary_money.pairs:
        raise Problem("existing_amount_unproven", 6, ref=primary.ref, field="amount")
    pair = primary_money.canonical_for(check.currency_code)
    if pair is None:
        raise Problem("existing_amount_unproven", 6, ref=primary.ref, field="currency_code")
    if pair.value != check.amount_value:
        raise Problem("existing_amount_mismatch", 5, ref=primary.ref, field="amount")
    for currency in primary_money.currencies():
        if currency != check.currency_code:
            raise Problem(
                "existing_currency_unexplained", 6, ref=primary.ref, field="currency_code"
            )

    for ref, role in d.members.items():
        if ref == d.primary_ref:
            continue
        rec = ctx.by_ref[ref]
        money = ctx.money(rec)
        direction = _record_direction(rec)
        if role == "context":
            _check_context_member(rec, money, direction)
        elif role == "other_leg":
            raise Problem("other_leg_not_transfer", 5, ref=rec.ref, field="members")
        elif role == "same_event":
            _check_corroborating_member(
                rec,
                money,
                direction,
                expected_direction=check.direction,
                sides=((check.currency_code, check.amount_value),),
            )
            if ctx.strict_same_event_dates:
                _check_same_event_date(primary, rec)

    assert d.existing_group_id is not None
    assert check.journal_id is not None
    journal_id = d.existing_journal_id if d.existing_journal_id is not None else check.journal_id
    return _ExistingResult(
        links=d.links,
        direction=check.direction,
        sides=(_Side(check.currency_code, check.amount_value, check.direction),),
        group_id=d.existing_group_id,
        journal_id=journal_id,
        primary_record=primary,
    )


def _validate_exclude(d: _Decision, ctx: _Context, results: dict[str, _Result]) -> _ExcludeResult:
    _ensure_known_members(d, ctx)
    if d.reason_code == _NO_MOVEMENT:
        for ref in d.members:
            rec = ctx.by_ref[ref]
            try:
                money = ctx.money(rec)
                direction = _record_direction(rec)
            except Problem:
                raise Problem("exclude_not_proven", 5, ref=rec.ref, field="reason_code") from None
            status = rec.row.get("status_raw", "").strip()
            closed = status in _CLOSED_STATUSES
            zero = bool(money.pairs) and all(pair.value == 0 for pair in money.pairs.values())
            no_direction = direction not in _EXPLICIT_DIRECTIONS
            if zero or (closed and no_direction):
                continue
            raise Problem("exclude_not_proven", 5, ref=rec.ref, field="reason_code")
        return _ExcludeResult(links=())

    target_id = d.duplicate_of
    target_result = results.get(target_id) if target_id is not None else None
    if not isinstance(target_result, (_ImportResult, _ExistingResult)):
        raise Problem("invalid_duplicate_of", 5, ref=d.decision_id, field="duplicate_of")
    declared = {side.currency: side for side in target_result.sides}
    for ref in d.members:
        rec = ctx.by_ref[ref]
        try:
            money = ctx.money(rec)
            direction = _record_direction(rec)
        except Problem:
            raise Problem("exclude_not_proven", 5, ref=rec.ref, field="reason_code") from None
        if direction not in _EXPLICIT_DIRECTIONS or not money.pairs:
            raise Problem("duplicate_not_proven", 5, ref=rec.ref, field="duplicate_of")
        matched = False
        for currency in money.currencies():
            pair = money.canonical_for(currency)
            assert pair is not None
            side = declared.get(currency)
            if side is None:
                raise Problem("duplicate_currency_undeclared", 5, ref=rec.ref, field="duplicate_of")
            if pair.value != side.value:
                raise Problem("duplicate_not_proven", 5, ref=rec.ref, field="duplicate_of")
            if direction == side.direction:
                matched = True
        if not matched:
            raise Problem("duplicate_not_proven", 5, ref=rec.ref, field="duplicate_of")
        target_day = _record_day(target_result.primary_record)
        if target_day is None:
            raise Problem(
                "duplicate_time_unproven",
                5,
                ref=target_result.primary_record.ref,
                field="occurred_at",
            )
        rec_day = _record_day(rec)
        if rec_day is None:
            raise Problem("duplicate_time_unproven", 5, ref=rec.ref, field="occurred_at")
        if target_day != rec_day:
            raise Problem("duplicate_time_conflict", 5, ref=rec.ref, field="occurred_at")
    assert target_id is not None
    return _ExcludeResult(links=(("duplicate_of", target_id),))


# ---------------------------------------------------------------------------
# Link graph and cross-decision checks
# ---------------------------------------------------------------------------


def _t2f_primary_values(spec: _TxSpec, tx: dict[str, Any]) -> dict[str, str]:
    foreign_from = spec.foreign_from
    book_from = spec.book_from
    return {
        "t2f_type": tx["type"],
        "t2f_source": canonical(tx["source"]),
        "t2f_destination": canonical(tx["destination"]),
        "t2f_description": tx["description"],
        "t2f_amount": tx["amount"],
        "t2f_currency_code": tx["currency_code"],
        "t2f_date": tx["date"],
        "t2f_book_date": tx["book_date"],
        "t2f_time_padded": "true" if tx["time_padded"] else "false",
        "t2f_category_id": tx["category_id"],
        "t2f_budget_id": tx["budget_id"],
        "t2f_tags": canonical(tx["tags"]),
        "t2f_notes": tx["notes"],
        "t2f_foreign_amount": tx["foreign_amount"],
        "t2f_foreign_currency_code": tx["foreign_currency_code"],
        "t2f_amount_from": f"{spec.amount_from.ref}.{spec.amount_from.field}",
        "t2f_foreign_from": (
            f"{foreign_from.ref}.{foreign_from.field}" if foreign_from is not None else ""
        ),
        "t2f_date_from": f"{spec.date_from.ref}.{spec.date_from.field}",
        "t2f_book_from": f"{book_from.ref}.{book_from.field}" if book_from is not None else "",
    }


def _adjacency(decisions: list[_Decision], by_id: dict[str, _Decision]) -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for decision in decisions:
        targets = [target for _, target in decision.links if target in by_id]
        if decision.duplicate_of is not None and decision.duplicate_of in by_id:
            targets.append(decision.duplicate_of)
        graph[decision.decision_id] = targets
    return graph


def _find_cycle(decisions: list[_Decision], by_id: dict[str, _Decision]) -> str | None:
    graph = _adjacency(decisions, by_id)
    state: dict[str, int] = {node: 0 for node in graph}

    def visit(node: str) -> str | None:
        state[node] = 1
        for target in graph.get(node, []):
            target_state = state.get(target, 0)
            if target_state == 1:
                return node
            if target_state == 0:
                found = visit(target)
                if found is not None:
                    return found
        state[node] = 2
        return None

    for node in sorted(graph):
        if state[node] == 0:
            found = visit(node)
            if found is not None:
                return found
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def resolve(
    records: list[dict[str, str]],
    decisions: list[dict[str, Any]],
    ledger: dict[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Resolve decisions against evidence, returning (resolved rows, transactions)."""
    return _resolve(records, decisions, ledger, strict_same_event_dates=False)


def resolve_strict(
    records: list[dict[str, str]],
    decisions: list[dict[str, Any]],
    ledger: dict[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Resolve with the strict /2 same-event date policy.

    ``resolve`` preserves schema ``t2f-decisions/1`` replay compatibility,
    including legitimate cross-day ``same_event`` corroboration.  Schema
    ``t2f-decisions/2`` callers route here so every ``same_event`` member must
    have an occurrence day equal to the primary record's occurrence day.
    """
    return _resolve(records, decisions, ledger, strict_same_event_dates=True)


def _resolve(
    records: list[dict[str, str]],
    decisions: list[dict[str, Any]],
    ledger: dict[str, Any],
    *,
    strict_same_event_dates: bool,
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    indexed, by_ref, by_id, base_keys = _index_records(records)
    namespace, ledger_timezone, raw_checks = _read_ledger(ledger)
    if not isinstance(decisions, list):
        raise Problem("invalid_decisions", 5, field="decisions")

    errors = _Errors()
    parsed: list[_Decision] = []
    for raw in decisions:
        try:
            parsed.append(_parse_decision(raw))
        except Problem as problem:
            errors.add(problem)

    unique_decisions: list[_Decision] = []
    by_decision: dict[str, _Decision] = {}
    for decision in parsed:
        if decision.decision_id in by_decision:
            errors.add(
                Problem(
                    "duplicate_decision_id",
                    5,
                    ref=decision.decision_id,
                    field="decision_id",
                )
            )
            continue
        by_decision[decision.decision_id] = decision
        unique_decisions.append(decision)

    ctx = _Context(
        records=indexed,
        by_ref=by_ref,
        by_id=by_id,
        decisions=by_decision,
        base_keys=base_keys,
        ledger_namespace=namespace,
        ledger_timezone=ledger_timezone,
        strict_same_event_dates=strict_same_event_dates,
    )

    # Coverage: each record must be claimed exactly once.
    owners: dict[str, _Decision] = {}
    for decision in unique_decisions:
        for ref in decision.members:
            if ref not in by_ref:
                errors.add(
                    Problem(
                        "unknown_record_ref",
                        5,
                        ref=decision.decision_id,
                        field="members",
                    )
                )
            elif ref in owners:
                errors.add(Problem("duplicate_claim", 5, ref=ref, field="members"))
            else:
                owners[ref] = decision
    for rec in indexed:
        if rec.ref not in owners:
            errors.add(Problem("uncovered_record", 5, ref=rec.ref, field="members"))
            break

    # Internal references must stay inside each decision's member set.
    for decision in unique_decisions:
        if decision.action != "import" or decision.transaction is None:
            continue
        tx = decision.transaction
        if decision.anchor is not None and decision.anchor not in decision.members:
            errors.add(
                Problem(
                    "unknown_record_ref",
                    5,
                    ref=decision.decision_id,
                    field="anchor",
                )
            )
        for source, field_name in (
            (tx.amount_from, "amount_from"),
            (tx.date_from, "date_from"),
            (tx.book_from, "book_from"),
            (tx.foreign_from, "foreign_from"),
        ):
            if source is None:
                continue
            if source.ref not in decision.members:
                errors.add(
                    Problem(
                        "unknown_record_ref",
                        5,
                        ref=decision.decision_id,
                        field=field_name,
                    )
                )
            elif field_name == "amount_from" and source.ref != decision.primary_ref:
                errors.add(
                    Problem(
                        "amount_source_not_primary",
                        5,
                        ref=decision.decision_id,
                        field="amount_from",
                    )
                )

    # Links and duplicate targets must point at resolved movement decisions.
    for decision in unique_decisions:
        for _, target in decision.links:
            target_decision = by_decision.get(target)
            if (
                target == decision.decision_id
                or target_decision is None
                or target_decision.action not in {"import", "existing"}
            ):
                errors.add(
                    Problem(
                        "link_target_invalid",
                        5,
                        ref=decision.decision_id,
                        field="links",
                    )
                )
        if decision.duplicate_of is not None:
            target_decision = by_decision.get(decision.duplicate_of)
            if (
                decision.duplicate_of == decision.decision_id
                or target_decision is None
                or target_decision.action not in {"import", "existing"}
            ):
                errors.add(
                    Problem(
                        "invalid_duplicate_of",
                        5,
                        ref=decision.decision_id,
                        field="duplicate_of",
                    )
                )

    cycle_node = _find_cycle(unique_decisions, by_decision)
    if cycle_node is not None:
        errors.add(Problem("link_cycle", 5, ref=cycle_node, field="links"))

    # Parse and bind ledger checks.
    check_map: dict[str, _Check] = {}
    for raw_check in raw_checks:
        try:
            parsed_check = _parse_check(raw_check)
        except Problem as problem:
            errors.add(problem)
            continue
        if parsed_check.decision_id in check_map:
            errors.add(Problem("duplicate_check", 5, field="checks"))
            continue
        check_map[parsed_check.decision_id] = parsed_check

    expected_check_ids = {
        decision.decision_id
        for decision in unique_decisions
        if decision.action in {"import", "existing"}
    }
    for extra_id in sorted(set(check_map) - expected_check_ids):
        errors.add(Problem("unbound_check", 5, ref=extra_id, field="decision_id"))

    # Two existing decisions must not claim the same ledger group or journal;
    # multiple evidence records for one existing transaction belong to one group.
    seen_existing_groups: set[str] = set()
    seen_existing_journals: set[str] = set()
    for decision in unique_decisions:
        if decision.action != "existing":
            continue
        assert decision.existing_group_id is not None
        if decision.existing_group_id in seen_existing_groups:
            errors.add(
                Problem(
                    "duplicate_existing_group",
                    5,
                    ref=decision.decision_id,
                    field="existing_group_id",
                )
            )
        else:
            seen_existing_groups.add(decision.existing_group_id)
        journal_id = decision.existing_journal_id
        if journal_id is None:
            check = check_map.get(decision.decision_id)
            if check is not None and check.result == "matched":
                journal_id = check.journal_id
        if journal_id is not None:
            if journal_id in seen_existing_journals:
                errors.add(
                    Problem(
                        "duplicate_existing_journal",
                        5,
                        ref=decision.decision_id,
                        field="existing_journal_id",
                    )
                )
            else:
                seen_existing_journals.add(journal_id)

    bound_checks: dict[str, _Check] = {}
    for decision in unique_decisions:
        if decision.action not in {"import", "existing"}:
            continue
        check = check_map.get(decision.decision_id)
        if check is None:
            errors.add(Problem("missing_check", 5, ref=decision.decision_id, field="checks"))
            continue
        group_ids: list[str] = []
        for ref in decision.members:
            member_record = by_ref.get(ref)
            if member_record is not None:
                group_ids.append(member_record.record_id)
        if len(check.record_ids) != len(group_ids) or set(check.record_ids) != set(group_ids):
            errors.add(
                Problem(
                    "check_record_ids_mismatch",
                    5,
                    ref=decision.decision_id,
                    field="record_ids",
                )
            )
            continue
        if decision.action == "import":
            if check.result != "not_found":
                errors.add(
                    Problem(
                        "check_result_mismatch",
                        5,
                        ref=decision.decision_id,
                        field="result",
                    )
                )
                continue
            bound_checks[decision.decision_id] = check
        else:
            if check.result != "matched":
                errors.add(
                    Problem(
                        "check_result_mismatch",
                        5,
                        ref=decision.decision_id,
                        field="result",
                    )
                )
                continue
            if check.group_id != decision.existing_group_id:
                errors.add(
                    Problem(
                        "check_group_mismatch",
                        5,
                        ref=decision.decision_id,
                        field="existing_group_id",
                    )
                )
                continue
            if (
                decision.existing_journal_id is not None
                and check.journal_id != decision.existing_journal_id
            ):
                errors.add(
                    Problem(
                        "check_journal_mismatch",
                        5,
                        ref=decision.decision_id,
                        field="existing_journal_id",
                    )
                )
                continue
            bound_checks[decision.decision_id] = check

    results: dict[str, _Result] = {}
    for decision in unique_decisions:
        if decision.action == "import":
            assert decision.transaction is not None
            try:
                results[decision.decision_id] = _validate_import(
                    decision, decision.transaction, ctx
                )
            except Problem as problem:
                errors.add(problem)
        elif decision.action == "existing":
            check = bound_checks.get(decision.decision_id)
            if check is None:
                continue
            try:
                results[decision.decision_id] = _validate_existing(decision, check, ctx)
            except Problem as problem:
                errors.add(problem)

    for decision in unique_decisions:
        if decision.action != "exclude":
            continue
        try:
            results[decision.decision_id] = _validate_exclude(decision, ctx, results)
        except Problem as problem:
            errors.add(problem)

    # refund_of direction consistency; links never alter amounts or coverage.
    for decision in unique_decisions:
        if decision.action not in {"import", "existing"}:
            continue
        own = results.get(decision.decision_id)
        if not isinstance(own, (_ImportResult, _ExistingResult)):
            continue
        for kind, target in decision.links:
            if kind != "refund_of":
                continue
            target_result = results.get(target)
            if (
                isinstance(target_result, (_ImportResult, _ExistingResult))
                and own.direction == target_result.direction
            ):
                errors.add(
                    Problem(
                        "refund_link_direction_conflict",
                        5,
                        ref=decision.decision_id,
                        field="links",
                    )
                )

    # External identifiers must be unique across imports.
    seen_external: set[str] = set()
    for decision in unique_decisions:
        result = results.get(decision.decision_id)
        if isinstance(result, _ImportResult):
            external_id = result.transaction["external_id"]
            assert isinstance(external_id, str)
            if external_id in seen_external:
                errors.add(
                    Problem(
                        "duplicate_external_id",
                        5,
                        ref=decision.decision_id,
                        field="external_id",
                    )
                )
            seen_external.add(external_id)

    errors.raise_first()

    pending_ids = [
        decision.decision_id for decision in unique_decisions if decision.action == "pending"
    ]
    if pending_ids:
        raise Problem("pending_unresolved", 6, ref=pending_ids[0], field="action")

    # ------------------------------------------------------------------
    # Projection (only reachable after all checks passed)
    # ------------------------------------------------------------------
    rows: list[dict[str, str]] = []
    for rec in indexed:
        decision = owners[rec.ref]
        result = results.get(decision.decision_id)
        role = decision.members[rec.ref]
        primary = role == "primary"

        row: dict[str, str] = {key: rec.row.get(key, "") for key in base_keys}
        link_pairs = result.links if isinstance(result, _ExcludeResult) else decision.links
        links_json = canonical([{"kind": kind, "target": target} for kind, target in link_pairs])

        anchor_ref = ""
        existing_group_id = ""
        existing_journal_id = ""
        transaction_ref = ""
        external_id = ""
        validation_state = "excluded"
        t2f_values = {column: "" for column in _T2F_COLUMNS}

        if decision.action == "import":
            assert isinstance(result, _ImportResult)
            assert decision.anchor is not None
            transaction_ref = decision.primary_ref
            if primary:
                anchor_ref = decision.anchor
                transaction_external = result.transaction["external_id"]
                assert isinstance(transaction_external, str)
                external_id = transaction_external
                assert decision.transaction is not None
                t2f_values = _t2f_primary_values(decision.transaction, result.transaction)
            validation_state = "importable"
        elif decision.action == "existing":
            assert isinstance(result, _ExistingResult)
            if primary:
                existing_group_id = result.group_id
                existing_journal_id = result.journal_id
            validation_state = "existing"

        row["decision_id"] = decision.decision_id
        row["action"] = decision.action
        row["member_role"] = role
        row["anchor_ref"] = anchor_ref
        row["reason_code"] = decision.reason_code
        row["reason"] = decision.reason
        row["links_json"] = links_json
        row["existing_group_id"] = existing_group_id
        row["existing_journal_id"] = existing_journal_id
        row["transaction_ref"] = transaction_ref
        row["external_id"] = external_id
        row["validation_state"] = validation_state
        for column in _T2F_COLUMNS:
            row[column] = t2f_values[column]
        rows.append(row)

    transactions: list[dict[str, Any]] = []
    for decision in unique_decisions:
        result = results.get(decision.decision_id)
        if isinstance(result, _ImportResult):
            transactions.append(result.transaction)
    transactions.sort(key=lambda item: (item["date"], item["external_id"]))
    return rows, transactions
