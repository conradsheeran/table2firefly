"""Pure /2 planner: decisions -> selected renderable transactions + audits.

This module owns the /2 decision/event/item contract and the whole-batch plan:
structural validation, unique record ownership, finite-proof orchestration
(``movement.resolve_event``), ledger check binding (``ledger.check_batch``),
history readback preflight (``history.preflight``), conservative candidate
coupling and explicit partial selection.

It performs no I/O and never mutates its inputs.  All errors are reported via
:class:`Problem` with fixed diagnostic codes; ``/1`` semantics in
``decisions.py`` are untouched.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn

from .models import (
    RECORD_COLUMNS,
    RESOLVED_DECISION_COLUMNS,
    TARGET_TIMEZONE,
    Problem,
    canonical,
    digest,
)

PLAN_SCHEMA = "t2f-plan/1"
DECISIONS_V2_SCHEMA = "t2f-decisions/2"
PLAN_CAUSES = ("account_unmapped", "fact_unconfirmed", "unsupported_expression")
CAUSE_FACT = "fact_unconfirmed"
CAUSE_ACCOUNT = "account_unmapped"
CAUSE_UNSUPPORTED = "unsupported_expression"

_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}:\d{2}))?$")
_PENDING_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_MAX_REASON = 2000
_MAX_SCOPE = 2000
_MAX_NAME = 255
_MAX_DESCRIPTION = 1000
_MAX_NOTES = 32768
_MAX_TAGS = 255
_MAX_TAG_LEN = 255
_MAX_AMOUNT_TEXT = 100
_MAX_BASIS_EQUALS = 255
_MAX_SCOPE_TEXT = 255

_MIN_MAIN_DATE = date(1984, 1, 1)
_MAX_BOOK_DATE = date(2038, 1, 16)

_KINDS = frozenset({"new", "existing", "net", "withdrawal", "write_off", "no_movement", "pending"})
_NEW_LIKE_KINDS = frozenset({"new", "net", "withdrawal"})
_CHECK_KINDS = frozenset({"new", "net", "withdrawal", "existing"})
_EXISTING_ID_RE = _ID_RE

_AMOUNT_FIELDS = ("actual_amount", "amount", "foreign_amount")
_AMOUNT_FIELD_SET = frozenset(_AMOUNT_FIELDS)
_PAIR_CURRENCY = {
    "amount": "currency",
    "actual_amount": "actual_currency",
    "foreign_amount": "foreign_currency",
}
_DIRECTIONS = frozenset({"", "in", "out", "neutral", "unknown"})
_EXPLICIT_DIRECTIONS = frozenset({"in", "out"})
_CLOSED_STATUSES = frozenset({"交易关闭", "已撤销"})

_LINK_KINDS = frozenset(
    {
        "refund_of",
        "cancellation_of",
        "settles",
        "shares_total_with",
        "depends_on",
        "duplicate_of",
    }
)
_COUPLED_LINK_CAUSES = frozenset({"duplicate_of", "shares_total_with"})

_BASIS_FIELDS = frozenset(
    {
        "status_raw",
        "kind_raw",
        "item_raw",
        "method_raw",
        "category_raw",
        "direction_raw",
        "account_raw",
    }
)
_FUND_BASIS_SEMANTICS = frozenset(
    {"fund_income", "fund_internal", "wallet_transfer", "credit_repayment"}
)
_OFFSET_BASIS_SEMANTICS = frozenset({"refund", "reversal", "cancellation"})
_FEE_BASIS_SEMANTICS = frozenset({"fee"})

_TX_TYPES = frozenset({"withdrawal", "deposit", "transfer"})
_NEW_COUNTERPARTY_TYPES = frozenset({"expense", "revenue"})
_TX_REQUIRED_KEYS = frozenset(
    {"type", "source", "destination", "amount_from", "date_from", "description"}
)
_TX_OPTIONAL_KEYS = frozenset(
    {"book_from", "foreign_from", "category_id", "budget_id", "tags", "notes"}
)
_TX_KEYS = _TX_REQUIRED_KEYS | _TX_OPTIONAL_KEYS

_FIREFLY_TX_KEYS = frozenset(
    {
        "decision_id",
        "record_ids",
        "external_id",
        "identity_scope",
        "type",
        "source",
        "destination",
        "date",
        "book_date",
        "time_padded",
        "amount",
        "currency_code",
        "foreign_amount",
        "foreign_currency_code",
        "description",
        "category_id",
        "budget_id",
        "tags",
        "notes",
    }
)
_TX_META_ITEM = "_item_id"
_TX_META_PART = "_part"

_ACCOUNT_UNMAPPED_CODES = frozenset(
    {
        "accounts_incomplete",
        "account_name_conflict",
        "new_counterparty_unsupported",
        "new_account_type_unsupported",
        "unknown_account",
    }
)
_UNSUPPORTED_EXPRESSION_CODES = frozenset(
    {
        "dual_currency_unsupported",
        "new_counterparty_dual_currency_unsupported",
        "same_currency_transfer_foreign_unsupported",
        "foreign_currency_account_mismatch",
        "cross_currency_transfer_missing_foreign",
    }
)
_RESERVED_COLUMN_SET = frozenset(RESOLVED_DECISION_COLUMNS)


# ---------------------------------------------------------------------------
# Internal model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SourceRef:
    ref: str
    field: str


@dataclass(frozen=True)
class _TransactionSpec:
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


@dataclass
class _Item:
    item_id: str
    kind: str
    refs: tuple[str, ...]
    primary: str
    normalized: dict[str, Any]
    anchor: str = ""
    anchor_record_id: str = ""
    tx_spec: _TransactionSpec | None = None
    existing_group_id: str = ""
    existing_journal_id: str = ""
    chosen_journal_id: str = ""
    offsets: tuple[str, ...] = ()
    fee_items: tuple[str, ...] = ()
    relation: str = ""
    code: str = ""
    reason: str = ""
    causes: tuple[str, ...] = ()
    record_ids: tuple[str, ...] = ()
    check_id: str = ""
    matched_proof: dict[str, Any] | None = None
    emitted: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    external_id: str = ""
    external_ids: list[str] = field(default_factory=list)
    omitted_active: list[dict[str, str]] = field(default_factory=list)


@dataclass
class _Event:
    decision_id: str
    members: tuple[str, ...]
    items: list[_Item]
    links: tuple[tuple[str, str], ...]
    reason: str
    reason_code: str
    pending: dict[str, Any] | None
    links_complete: bool
    links_complete_declared: bool
    normalized: dict[str, Any]
    settlement: Any = None
    fund_internal: Any = None
    causes: set[str] = field(default_factory=set)
    codes: set[str] = field(default_factory=set)
    readback_frozen: bool = False
    readback_codes: set[str] = field(default_factory=set)
    closure_from: list[str] = field(default_factory=list)
    deferred: bool = False
    transactions: list[dict[str, Any]] = field(default_factory=list)
    tx_global_ok: bool = True
    ref_owner: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _MoneyPair:
    field: str
    amount: str
    currency: str
    value: Decimal


@dataclass(frozen=True)
class _Record:
    index: int
    ref: str
    record_id: str
    row: dict[str, str]


class _Insufficient(Exception):
    def __init__(self, code: str, ref: str = "") -> None:
        self.code = code
        self.ref = ref


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _raise(code: str, exit_code: int = 5, *, ref: str = "", field: str = "") -> NoReturn:
    raise Problem(code, exit_code, ref=ref, field=field)


def _is_key(value: Any) -> bool:
    return isinstance(value, str) and _KEY_RE.fullmatch(value) is not None


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _is_currency(value: Any) -> bool:
    return isinstance(value, str) and _CURRENCY_RE.fullmatch(value) is not None


def _parse_source_ref(value: Any, field_name: str, allowed: frozenset[str]) -> _SourceRef:
    if not isinstance(value, str):
        _raise("invalid_type", 5, field=field_name)
    parts = value.split(".")
    if len(parts) != 2 or not _is_key(parts[0]) or parts[1] not in allowed:
        _raise("invalid_source_ref", 5, field=field_name)
    return _SourceRef(ref=parts[0], field=parts[1])


def _parse_decimal(value: Any, *, ref: str, field_name: str, positive: bool) -> Decimal:
    if not isinstance(value, str) or len(value) > _MAX_AMOUNT_TEXT:
        raise _Insufficient("evidence_amount_invalid", ref)
    if _AMOUNT_RE.fullmatch(value) is None:
        raise _Insufficient("evidence_amount_invalid", ref)
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise _Insufficient("evidence_amount_invalid", ref) from None
    if not parsed.is_finite() or parsed < 0:
        raise _Insufficient("evidence_amount_invalid", ref)
    if positive and parsed == 0:
        raise _Insufficient("amount_not_positive", ref)
    return parsed


# ---------------------------------------------------------------------------
# Header validation
# ---------------------------------------------------------------------------


_HEADER_KEYS = frozenset({"schema", "batch_id", "ledger_digest", "rules_ref", "rules_digest"})


def validate_header(
    header: dict[str, Any],
    *,
    ledger_digest: str | None = None,
    batch_id: str | None = None,
) -> None:
    """Validate a /2 decision shard header (strict keys, formats, bindings)."""
    if not isinstance(header, dict):
        _raise("invalid_header", 5, field="header")
    for key in header:
        if not isinstance(key, str) or key not in _HEADER_KEYS:
            _raise("invalid_header", 5, field="header")
    for key in sorted(_HEADER_KEYS):
        if key not in header:
            _raise("invalid_header", 5, field=key)
    if header.get("schema") != DECISIONS_V2_SCHEMA:
        _raise("unsupported_decisions_schema", 5, field="schema")
    for key in ("batch_id", "ledger_digest", "rules_digest"):
        value = header.get(key)
        if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
            _raise("invalid_header", 5, field=key)
    rules_ref = header.get("rules_ref")
    if (
        not isinstance(rules_ref, str)
        or rules_ref == ""
        or rules_ref.strip() != rules_ref
        or len(rules_ref) > _MAX_SCOPE_TEXT
        or "\x00" in rules_ref
    ):
        _raise("invalid_header", 5, field="rules_ref")
    if ledger_digest is not None and header.get("ledger_digest") != ledger_digest:
        _raise("ledger_digest_mismatch", 5, field="ledger_digest")
    if batch_id is not None and header.get("batch_id") != batch_id:
        _raise("batch_id_mismatch", 5, field="batch_id")


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


def _index_records(records: Any) -> tuple[list[_Record], dict[str, _Record]]:
    if not isinstance(records, list):
        _raise("invalid_records", 5, field="records")
    base_keys: list[str] = list(RECORD_COLUMNS)
    extra_keys: set[str] = set()
    for raw in records:
        if not isinstance(raw, dict):
            _raise("invalid_record", 5, field="records")
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str):
                _raise("invalid_record", 5, field="records")
            if key in _RESERVED_COLUMN_SET:
                _raise("invalid_record", 5, field="records")
            if key not in base_keys:
                extra_keys.add(key)
    base_keys.extend(sorted(extra_keys))
    key_set = set(base_keys)
    indexed: list[_Record] = []
    by_ref: dict[str, _Record] = {}
    seen_ids: set[str] = set()
    for index, raw in enumerate(records):
        row = {key: raw.get(key, "") for key in base_keys}
        assert set(row) == key_set
        ref = row.get("ref", "")
        record_id = row.get("record_id", "")
        if not _is_key(ref):
            _raise("invalid_record_ref", 5, field="ref")
        if record_id == "" or len(record_id) > 512 or "\x00" in record_id:
            _raise("invalid_record_id", 5, field="record_id")
        if ref in by_ref:
            _raise("duplicate_record_ref", 5, ref=ref, field="ref")
        if record_id in seen_ids:
            _raise("duplicate_record_id", 5, ref=ref, field="record_id")
        seen_ids.add(record_id)
        rec = _Record(index=index, ref=ref, record_id=record_id, row=row)
        indexed.append(rec)
        by_ref[ref] = rec
    return indexed, by_ref


# ---------------------------------------------------------------------------
# Structural event/item parsing
# ---------------------------------------------------------------------------


def _parse_causes(raw: Any, *, ref: str, field_name: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw:
        _raise("invalid_causes", 5, ref=ref, field=field_name)
    causes: list[str] = []
    for value in raw:
        if not isinstance(value, str) or value not in PLAN_CAUSES or value in causes:
            _raise("invalid_causes", 5, ref=ref, field=field_name)
        causes.append(value)
    return tuple(sorted(causes))


def _parse_pending_code_reason(
    raw: dict[str, Any],
    *,
    ref: str,
    allow_causes: bool,
) -> dict[str, Any]:
    code = raw.get("code")
    if not isinstance(code, str) or code == "other" or _PENDING_CODE_RE.fullmatch(code) is None:
        _raise("invalid_pending_code", 5, ref=ref, field="code")
    reason = raw.get("reason")
    if (
        not isinstance(reason, str)
        or reason.strip() == ""
        or len(reason) > _MAX_REASON
        or "\x00" in reason
    ):
        _raise("invalid_reason", 5, ref=ref, field="reason")
    causes = _parse_causes(raw.get("causes"), ref=ref, field_name="causes")
    result: dict[str, Any] = {"code": code, "reason": reason}
    if allow_causes:
        result["causes"] = list(causes)
    return result


def _parse_basis(
    raw: Any,
    *,
    ref: str,
    field_name: str,
    semantics: frozenset[str],
) -> dict[str, str]:
    if not isinstance(raw, dict) or set(raw) != {"field", "equals", "semantic"}:
        _raise("invalid_basis", 5, ref=ref, field=field_name)
    basis_field = raw.get("field")
    equals = raw.get("equals")
    semantic = raw.get("semantic")
    if not isinstance(basis_field, str) or basis_field not in _BASIS_FIELDS:
        _raise("invalid_basis", 5, ref=ref, field=field_name)
    if (
        not isinstance(equals, str)
        or equals == ""
        or len(equals) > _MAX_BASIS_EQUALS
        or "\x00" in equals
    ):
        _raise("invalid_basis", 5, ref=ref, field=field_name)
    if not isinstance(semantic, str) or semantic not in semantics:
        _raise("invalid_basis", 5, ref=ref, field=field_name)
    return {"field": basis_field, "equals": equals, "semantic": semantic}


def _parse_offsets(
    raw: Any,
    *,
    refs: tuple[str, ...],
    primary: str,
    ref: str,
    field_name: str,
    semantics: frozenset[str],
) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        _raise("invalid_offsets", 5, ref=ref, field=field_name)
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"ref", "amount_from", "basis"}:
            _raise("invalid_offsets", 5, ref=ref, field=field_name)
        off_ref = entry.get("ref")
        if not _is_key(off_ref) or off_ref not in refs:
            _raise("unknown_record_ref", 5, ref=ref, field=field_name)
        assert isinstance(off_ref, str)
        if off_ref == primary or off_ref in seen:
            _raise("invalid_offsets", 5, ref=ref, field=field_name)
        seen.add(off_ref)
        amount_from = _parse_source_ref(entry.get("amount_from"), field_name, _AMOUNT_FIELD_SET)
        if amount_from.ref != off_ref:
            _raise("invalid_source_ref", 5, ref=ref, field=field_name)
        basis = _parse_basis(
            entry.get("basis"), ref=ref, field_name=field_name, semantics=semantics
        )
        result.append(
            {
                "ref": off_ref,
                "amount_from": f"{amount_from.ref}.{amount_from.field}",
                "basis": basis,
            }
        )
    return result


def _parse_account(raw: Any, field_name: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        _raise("invalid_type", 5, field=field_name)
    keys = set(raw)
    if keys == {"id"}:
        account_id = raw.get("id")
        if not _is_id(account_id):
            _raise("invalid_account", 5, field=field_name)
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
            _raise("invalid_account", 5, field=field_name)
        return {"name": name, "type": kind}
    _raise("invalid_account", 5, field=field_name)


def _parse_tags(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        _raise("invalid_type", 5, field="tags")
    if len(raw) > _MAX_TAGS:
        _raise("invalid_tags", 5, field="tags")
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
            _raise("invalid_tags", 5, field="tags")
        if tag in seen:
            _raise("invalid_tags", 5, field="tags")
        seen.add(tag)
        tags.append(tag)
    return tuple(tags)


def _parse_transaction(raw: Any) -> _TransactionSpec:
    if not isinstance(raw, dict):
        _raise("invalid_transaction", 5, field="transaction")
    for key in raw:
        if not isinstance(key, str) or key not in _TX_KEYS:
            _raise("unknown_field", 5, field="transaction")
    for required in sorted(_TX_REQUIRED_KEYS):
        if required not in raw:
            _raise("missing_field", 5, field=required)
    tx_type = raw.get("type")
    if not isinstance(tx_type, str) or tx_type not in _TX_TYPES:
        _raise("invalid_type", 5, field="type")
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
    if (
        not isinstance(description, str)
        or description.strip() == ""
        or len(description) > _MAX_DESCRIPTION
        or "\n" in description
        or "\r" in description
        or "\x00" in description
    ):
        _raise("invalid_description", 5, field="description")
    category_id = raw.get("category_id", "")
    if not isinstance(category_id, str):
        _raise("invalid_type", 5, field="category_id")
    if category_id != "" and not _is_id(category_id):
        _raise("invalid_category_id", 5, field="category_id")
    budget_id = raw.get("budget_id", "")
    if not isinstance(budget_id, str):
        _raise("invalid_type", 5, field="budget_id")
    if budget_id != "" and not _is_id(budget_id):
        _raise("invalid_budget_id", 5, field="budget_id")
    tags = _parse_tags(raw.get("tags", []))
    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        _raise("invalid_type", 5, field="notes")
    if len(notes) > _MAX_NOTES or "\x00" in notes:
        _raise("invalid_notes", 5, field="notes")
    return _TransactionSpec(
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


def _parse_item(
    raw: Any,
    *,
    event_id: str,
    members: tuple[str, ...],
) -> _Item:
    if not isinstance(raw, dict):
        _raise("invalid_item", 5, ref=event_id, field="items")
    item_id = raw.get("item_id")
    if not _is_key(item_id):
        _raise("invalid_item_id", 5, ref=event_id, field="item_id")
    assert isinstance(item_id, str)
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _KINDS:
        _raise("invalid_kind", 5, ref=event_id, field="kind")
    refs_raw = raw.get("refs")
    if not isinstance(refs_raw, list) or not refs_raw:
        _raise("invalid_refs", 5, ref=event_id, field="refs")
    refs: list[str] = []
    seen_refs: set[str] = set()
    for ref in refs_raw:
        if not _is_key(ref) or ref not in members or ref in seen_refs:
            _raise("invalid_refs", 5, ref=event_id, field="refs")
        assert isinstance(ref, str)
        seen_refs.add(ref)
        refs.append(ref)
    refs_tuple = tuple(refs)

    base_allowed = {"item_id", "kind", "refs"}
    if kind == "pending":
        allowed = base_allowed | {"code", "reason", "causes"}
        for key in raw:
            if not isinstance(key, str) or key not in allowed:
                _raise("unknown_field", 5, ref=event_id, field="items")
        for required in ("code", "reason", "causes"):
            if required not in raw:
                _raise("missing_field", 5, ref=event_id, field=required)
        pending = _parse_pending_code_reason(raw, ref=event_id, allow_causes=True)
        causes = tuple(pending.pop("causes"))
        code = str(pending["code"])
        reason = str(pending["reason"])
        pending_norm: dict[str, Any] = {
            "item_id": item_id,
            "kind": "pending",
            "refs": list(refs_tuple),
            "code": code,
            "reason": reason,
            "causes": list(causes),
        }
        return _Item(
            item_id=item_id,
            kind="pending",
            refs=refs_tuple,
            primary="",
            normalized=pending_norm,
            code=code,
            reason=reason,
            causes=causes,
        )

    allowed = base_allowed | {"primary"}
    if kind in _NEW_LIKE_KINDS:
        allowed |= {"anchor", "transaction", "basis"}
        if kind == "net":
            allowed |= {"offsets"}
        if kind == "withdrawal":
            allowed |= {
                "fees",
                "received_from",
                "fee_destination",
                "fee_description",
                "fee_category_id",
            }
    elif kind == "existing":
        allowed |= {"existing_group_id", "existing_journal_id"}
    elif kind == "write_off":
        allowed |= {"offsets", "amount_from", "relation"}
    elif kind == "no_movement":
        pass
    for key in raw:
        if not isinstance(key, str) or key not in allowed:
            _raise("unknown_field", 5, ref=event_id, field="items")
    for required in ("primary",) + (
        ("anchor", "transaction")
        if kind in _NEW_LIKE_KINDS
        else ("existing_group_id",)
        if kind == "existing"
        else ()
    ):
        if required not in raw:
            _raise("missing_field", 5, ref=event_id, field=required)

    primary = raw.get("primary")
    if not _is_key(primary) or primary not in seen_refs:
        _raise("invalid_primary", 5, ref=event_id, field="primary")
    assert isinstance(primary, str)
    base_norm: dict[str, Any] = {
        "item_id": item_id,
        "kind": kind,
        "refs": list(refs_tuple),
        "primary": primary,
    }
    normalized: dict[str, Any] = dict(base_norm)

    if kind in _NEW_LIKE_KINDS:
        anchor = raw.get("anchor")
        if not _is_key(anchor) or anchor not in members:
            _raise("invalid_anchor", 5, ref=event_id, field="anchor")
        assert isinstance(anchor, str)
        tx_spec = _parse_transaction(raw.get("transaction"))
        for source, field_name in (
            (tx_spec.amount_from, "amount_from"),
            (tx_spec.date_from, "date_from"),
            (tx_spec.book_from, "book_from"),
            (tx_spec.foreign_from, "foreign_from"),
        ):
            if source is None:
                continue
            if source.ref not in seen_refs:
                _raise("unknown_record_ref", 5, ref=event_id, field=field_name)
        if tx_spec.amount_from.ref != primary:
            _raise("amount_source_not_primary", 5, ref=event_id, field="amount_from")
        basis = None
        if "basis" in raw:
            basis = _parse_basis(
                raw.get("basis"),
                ref=event_id,
                field_name="basis",
                semantics=_FUND_BASIS_SEMANTICS,
            )
        tx_raw = raw.get("transaction")
        assert isinstance(tx_raw, dict)
        normalized["primary"] = primary
        normalized["anchor"] = anchor
        normalized["transaction"] = tx_raw
        if basis is not None:
            normalized["basis"] = basis
        offsets_refs: tuple[str, ...] = ()
        if kind == "net":
            if "offsets" not in raw:
                _raise("missing_field", 5, ref=event_id, field="offsets")
            offsets = _parse_offsets(
                raw.get("offsets"),
                refs=refs_tuple,
                primary=primary,
                ref=event_id,
                field_name="offsets",
                semantics=_OFFSET_BASIS_SEMANTICS,
            )
            normalized["offsets"] = offsets
            offsets_refs = tuple(entry["ref"] for entry in offsets)
        elif kind == "withdrawal":
            for required in ("fees", "received_from"):
                if required not in raw:
                    _raise("missing_field", 5, ref=event_id, field=required)
            fees_raw = raw.get("fees")
            if not isinstance(fees_raw, list):
                _raise("invalid_offsets", 5, ref=event_id, field="fees")
            if fees_raw:
                fees = _parse_offsets(
                    fees_raw,
                    refs=refs_tuple,
                    primary=primary,
                    ref=event_id,
                    field_name="fees",
                    semantics=_FEE_BASIS_SEMANTICS,
                )
            else:
                fees = []
            normalized["fees"] = fees
            offsets_refs = tuple(entry["ref"] for entry in fees)
            received_from = _parse_source_ref(
                raw.get("received_from"), "received_from", _AMOUNT_FIELD_SET
            )
            if received_from.ref not in seen_refs:
                _raise("unknown_record_ref", 5, ref=event_id, field="received_from")
            normalized["received_from"] = f"{received_from.ref}.{received_from.field}"
            for key in ("fee_destination", "fee_description", "fee_category_id"):
                if key in raw:
                    normalized[key] = raw.get(key)
        item = _Item(
            item_id=item_id,
            kind=kind,
            refs=refs_tuple,
            primary=primary,
            normalized=normalized,
            anchor=anchor,
            tx_spec=tx_spec,
            offsets=offsets_refs,
        )
        return item

    if kind == "existing":
        group = raw.get("existing_group_id")
        if not _is_id(group):
            _raise("invalid_existing_group_id", 5, ref=event_id, field="existing_group_id")
        assert isinstance(group, str)
        journal = ""
        if "existing_journal_id" in raw:
            journal_raw = raw.get("existing_journal_id")
            if not _is_id(journal_raw):
                _raise(
                    "invalid_existing_journal_id",
                    5,
                    ref=event_id,
                    field="existing_journal_id",
                )
            assert isinstance(journal_raw, str)
            journal = journal_raw
            normalized["existing_journal_id"] = journal
        normalized["primary"] = primary
        normalized["existing_group_id"] = group
        return _Item(
            item_id=item_id,
            kind=kind,
            refs=refs_tuple,
            primary=primary,
            normalized=normalized,
            existing_group_id=group,
            existing_journal_id=journal,
        )

    if kind == "write_off":
        for required in ("offsets", "amount_from", "relation"):
            if required not in raw:
                _raise("missing_field", 5, ref=event_id, field=required)
        offsets_raw = raw.get("offsets")
        if not isinstance(offsets_raw, list) or not offsets_raw:
            _raise("write_off_target_invalid", 5, ref=event_id, field="offsets")
        targets: list[str] = []
        for target in offsets_raw:
            if not _is_key(target) or target == item_id or target in targets:
                _raise("write_off_target_invalid", 5, ref=event_id, field="offsets")
            assert isinstance(target, str)
            targets.append(target)
        amount_from = _parse_source_ref(raw.get("amount_from"), "amount_from", _AMOUNT_FIELD_SET)
        if amount_from.ref not in seen_refs:
            _raise("unknown_record_ref", 5, ref=event_id, field="amount_from")
        if amount_from.ref != primary:
            _raise("amount_source_not_primary", 5, ref=event_id, field="amount_from")
        relation = raw.get("relation")
        if not isinstance(relation, str) or relation not in {"same", "opposite"}:
            _raise("write_off_relation_invalid", 5, ref=event_id, field="relation")
        if relation == "opposite" and len(targets) != 1:
            _raise("write_off_target_invalid", 5, ref=event_id, field="offsets")
        normalized["primary"] = primary
        normalized["offsets"] = targets
        normalized["amount_from"] = f"{amount_from.ref}.{amount_from.field}"
        normalized["relation"] = relation
        return _Item(
            item_id=item_id,
            kind=kind,
            refs=refs_tuple,
            primary=primary,
            normalized=normalized,
            offsets=tuple(targets),
            relation=relation,
        )

    normalized["primary"] = primary
    return _Item(
        item_id=item_id,
        kind=kind,
        refs=refs_tuple,
        primary=primary,
        normalized=normalized,
    )


def _parse_event(raw: Any) -> _Event:
    if not isinstance(raw, dict):
        _raise("invalid_event", 5, field="event")
    allowed = {
        "decision_id",
        "members",
        "items",
        "links",
        "reason",
        "reason_code",
        "pending",
        "links_complete",
        "settlement",
        "fund_internal",
    }
    for key in raw:
        if not isinstance(key, str) or key not in allowed:
            _raise("unknown_field", 5, field="event")
    for required in ("decision_id", "members", "items", "links", "reason"):
        if required not in raw:
            _raise("missing_field", 5, field=required)
    decision_id = raw.get("decision_id")
    if not _is_key(decision_id):
        _raise("invalid_event_id", 5, field="decision_id")
    assert isinstance(decision_id, str)

    members_raw = raw.get("members")
    if not isinstance(members_raw, list) or not members_raw:
        _raise("invalid_members", 5, ref=decision_id, field="members")
    members: list[str] = []
    seen_members: set[str] = set()
    for ref in members_raw:
        if not _is_key(ref) or ref in seen_members:
            _raise("invalid_members", 5, ref=decision_id, field="members")
        assert isinstance(ref, str)
        seen_members.add(ref)
        members.append(ref)
    members_tuple = tuple(members)

    reason = raw.get("reason")
    if (
        not isinstance(reason, str)
        or reason.strip() == ""
        or len(reason) > _MAX_REASON
        or "\x00" in reason
    ):
        _raise("invalid_reason", 5, ref=decision_id, field="reason")
    reason_code = ""
    if "reason_code" in raw:
        rc = raw.get("reason_code")
        if not isinstance(rc, str) or rc == "other" or _PENDING_CODE_RE.fullmatch(rc) is None:
            _raise("invalid_reason_code", 5, ref=decision_id, field="reason_code")
        reason_code = rc

    links_raw = raw.get("links")
    if not isinstance(links_raw, list):
        _raise("invalid_links", 5, ref=decision_id, field="links")
    links: list[tuple[str, str]] = []
    seen_links: set[tuple[str, str]] = set()
    for entry in links_raw:
        if not isinstance(entry, dict) or set(entry) != {"kind", "target"}:
            _raise("invalid_links", 5, ref=decision_id, field="links")
        kind = entry.get("kind")
        target = entry.get("target")
        if (
            not isinstance(kind, str)
            or kind not in _LINK_KINDS
            or not _is_key(target)
            or target == decision_id
        ):
            _raise("invalid_links", 5, ref=decision_id, field="links")
        assert isinstance(target, str)
        pair = (kind, target)
        if pair in seen_links:
            _raise("invalid_links", 5, ref=decision_id, field="links")
        seen_links.add(pair)
        links.append(pair)
    links.sort()

    pending: dict[str, Any] | None = None
    if "pending" in raw:
        pending_raw = raw.get("pending")
        if not isinstance(pending_raw, dict) or set(pending_raw) != {"code", "reason", "causes"}:
            _raise("invalid_pending", 5, ref=decision_id, field="pending")
        pending = _parse_pending_code_reason(pending_raw, ref=decision_id, allow_causes=True)
        pending["causes"] = list(
            _parse_causes(pending_raw.get("causes"), ref=decision_id, field_name="causes")
        )

    links_complete_declared = "links_complete" in raw
    links_complete = False
    if links_complete_declared:
        lc = raw.get("links_complete")
        if type(lc) is not bool:
            _raise("invalid_type", 5, ref=decision_id, field="links_complete")
        links_complete = lc

    items_raw = raw.get("items")
    if not isinstance(items_raw, list):
        _raise("invalid_items", 5, ref=decision_id, field="items")
    if not items_raw and pending is None:
        _raise("invalid_items", 5, ref=decision_id, field="items")
    items: list[_Item] = []
    item_ids: set[str] = set()
    for raw_item in items_raw:
        item = _parse_item(raw_item, event_id=decision_id, members=members_tuple)
        if item.item_id in item_ids:
            _raise("duplicate_item_id", 5, ref=decision_id, field="item_id")
        item_ids.add(item.item_id)
        items.append(item)

    item_by_id = {item.item_id: item for item in items}
    owners: dict[str, str] = {}
    for item in items:
        for ref in item.refs:
            if ref in owners:
                _raise("item_coverage_mismatch", 5, ref=decision_id, field="items")
            owners[ref] = item.item_id
    if items and set(owners) != set(members_tuple):
        _raise("item_coverage_mismatch", 5, ref=decision_id, field="items")
    if items:
        for item in items:
            if item.kind == "write_off":
                for target in item.offsets:
                    target_item = item_by_id.get(target)
                    if target_item is None or target_item.kind not in {"new", "existing"}:
                        _raise("write_off_target_invalid", 5, ref=decision_id, field="offsets")
                if item.relation == "opposite" and any(
                    item_by_id[target].kind != "new" for target in item.offsets
                ):
                    _raise("write_off_target_invalid", 5, ref=decision_id, field="relation")
        seen_targets: set[str] = set()
        for item in items:
            if item.kind != "write_off":
                continue
            for target in item.offsets:
                if target in seen_targets:
                    _raise("write_off_target_duplicate", 5, ref=decision_id, field="offsets")
                seen_targets.add(target)

    normalized: dict[str, Any] = {
        "decision_id": decision_id,
        "members": list(members_tuple),
        "items": [item.normalized for item in items],
        "links": [{"kind": kind, "target": target} for kind, target in links],
        "reason": reason,
    }
    if reason_code:
        normalized["reason_code"] = reason_code
    if pending is not None:
        normalized["pending"] = pending
    if links_complete_declared:
        normalized["links_complete"] = links_complete
    settlement_value = raw.get("settlement") if "settlement" in raw else None
    fund_internal_value = raw.get("fund_internal") if "fund_internal" in raw else None
    if "settlement" in raw:
        normalized["settlement"] = settlement_value
    if "fund_internal" in raw:
        normalized["fund_internal"] = fund_internal_value
    return _Event(
        decision_id=decision_id,
        members=members_tuple,
        items=items,
        links=tuple(links),
        reason=reason,
        reason_code=reason_code,
        pending=pending,
        links_complete=links_complete,
        links_complete_declared=links_complete_declared,
        normalized=normalized,
        settlement=settlement_value,
        fund_internal=fund_internal_value,
        ref_owner=owners,
    )


# ---------------------------------------------------------------------------
# Evidence primitives
# ---------------------------------------------------------------------------


def _parse_record_money(row: dict[str, str], ref: str) -> dict[str, _MoneyPair]:
    pairs: dict[str, _MoneyPair] = {}
    for field_name in _AMOUNT_FIELDS:
        currency_field = _PAIR_CURRENCY[field_name]
        raw_amount = row.get(field_name, "")
        raw_currency = row.get(currency_field, "")
        if raw_amount == "" and raw_currency == "":
            continue
        if raw_amount == "" or raw_currency == "":
            raise _Insufficient("evidence_amount_pair_incomplete", ref) from None
        value = _parse_decimal(raw_amount, ref=ref, field_name=field_name, positive=False)
        if not _is_currency(raw_currency):
            raise _Insufficient("evidence_currency_invalid", ref) from None
        pairs[field_name] = _MoneyPair(
            field=field_name, amount=raw_amount, currency=raw_currency, value=value
        )
    return pairs


def _record_direction(row: dict[str, str], ref: str) -> str:
    direction = row.get("direction", "")
    if direction not in _DIRECTIONS:
        raise _Insufficient("evidence_direction_invalid", ref)
    return direction


def _pick_pair(pairs: dict[str, _MoneyPair], currency: str) -> _MoneyPair | None:
    for field_name in _AMOUNT_FIELDS:
        pair = pairs.get(field_name)
        if pair is not None and pair.currency == currency:
            return pair
    return None


def _validate_no_movement(item: _Item, records_by_ref: dict[str, dict[str, str]]) -> None:
    for ref in item.refs:
        row = records_by_ref[ref]
        try:
            pairs = _parse_record_money(row, ref)
            direction = _record_direction(row, ref)
        except _Insufficient as exc:
            raise _Insufficient(exc.code, ref) from None
        if any(pair.value > 0 for pair in pairs.values()):
            _raise("no_movement_counter_evidence", 5, ref=ref, field="amount")
        zero = bool(pairs) and all(pair.value == 0 for pair in pairs.values())
        if zero:
            continue
        status = row.get("status_raw", "").strip()
        closed = status in _CLOSED_STATUSES
        no_direction = direction not in _EXPLICIT_DIRECTIONS
        if not pairs and closed and no_direction:
            continue
        raise _Insufficient("no_movement_unproven", ref)


def _validate_existing_evidence(
    item: _Item,
    proof: dict[str, Any],
    records_by_ref: dict[str, dict[str, str]],
    event_id: str,
) -> str:
    journals_raw = proof.get("journals")
    if not isinstance(journals_raw, list) or not journals_raw:
        _raise("invalid_check", 5, ref=event_id, field="journals")
    journals: list[dict[str, Any]] = []
    for raw_journal in journals_raw:
        if not isinstance(raw_journal, dict) or not isinstance(raw_journal.get("journal_id"), str):
            _raise("invalid_check", 5, ref=event_id, field="journals")
        journals.append(raw_journal)
    if proof.get("group_id") != item.existing_group_id:
        _raise("check_group_mismatch", 5, ref=event_id, field="existing_group_id")
    primary_row = records_by_ref[item.primary]
    direction = _record_direction(primary_row, item.primary)
    if direction not in _EXPLICIT_DIRECTIONS:
        raise _Insufficient("direction_unproven", item.primary)
    pairs = _parse_record_money(primary_row, item.primary)
    if not pairs:
        raise _Insufficient("existing_amount_unproven", item.primary)
    by_currency: dict[str, Decimal] = {}
    for pair in pairs.values():
        previous = by_currency.get(pair.currency)
        if previous is not None and previous != pair.value:
            _raise(
                "amount_basis_conflict",
                5,
                ref=item.primary,
                field=pair.field,
            )
        by_currency[pair.currency] = pair.value

    journal_ids = {str(journal["journal_id"]) for journal in journals}

    if item.existing_journal_id:
        if item.existing_journal_id not in journal_ids:
            _raise("check_journal_mismatch", 5, ref=event_id, field="existing_journal_id")
        candidates = [
            journal for journal in journals if journal["journal_id"] == item.existing_journal_id
        ]
        explicit_journal = True
    else:
        candidates = list(journals)
        explicit_journal = False

    def journal_matches(journal: dict[str, Any]) -> bool:
        sides = journal.get("sides")
        if not isinstance(sides, list):
            return False
        for side in sides:
            if not isinstance(side, dict):
                continue
            if side.get("direction") != direction:
                continue
            currency = side.get("currency_code")
            if not isinstance(currency, str):
                continue
            pair = _pick_pair(pairs, currency)
            if pair is None:
                continue
            try:
                side_value = Decimal(str(side.get("amount", "")))
            except InvalidOperation:
                continue
            if side_value == pair.value and str(side.get("amount")) == pair.amount:
                return True
        return False

    matching = [journal for journal in candidates if journal_matches(journal)]
    if explicit_journal:
        journal = candidates[0]
        if not matching:
            sides = journal.get("sides", [])
            if not any(
                isinstance(side, dict) and side.get("direction") == direction for side in sides
            ):
                _raise(
                    "existing_direction_mismatch",
                    5,
                    ref=event_id,
                    field="existing_journal_id",
                )
            _raise(
                "existing_amount_mismatch",
                5,
                ref=event_id,
                field="existing_journal_id",
            )
        chosen = journal
    else:
        if len(matching) > 1:
            raise _Insufficient("existing_journal_ambiguous", event_id)
        if not matching:
            if not any(
                isinstance(side, dict) and side.get("direction") == direction
                for journal in journals
                for side in (journal.get("sides") or [])
                if isinstance(journal.get("sides"), list)
            ):
                _raise(
                    "existing_direction_mismatch",
                    5,
                    ref=event_id,
                    field="existing_group_id",
                )
            _raise(
                "existing_amount_mismatch",
                5,
                ref=event_id,
                field="existing_group_id",
            )
        chosen = matching[0]

    allowed_currencies: set[str] = set()
    chosen_sides = chosen.get("sides")
    if isinstance(chosen_sides, list):
        for side in chosen_sides:
            if not isinstance(side, dict):
                continue
            for key in ("currency_code", "foreign_currency_code"):
                value = side.get(key)
                if isinstance(value, str) and value:
                    allowed_currencies.add(value)
    for pair in pairs.values():
        if pair.currency not in allowed_currencies:
            raise _Insufficient("existing_currency_unexplained", item.primary)
    journal_id = chosen.get("journal_id")
    assert isinstance(journal_id, str)
    return journal_id


# ---------------------------------------------------------------------------
# Normalized event copies for ledger/movement
# ---------------------------------------------------------------------------


def _enrich_event(event: _Event, record_id_of_ref: dict[str, str]) -> dict[str, Any]:
    copy: dict[str, Any] = {
        "decision_id": event.decision_id,
        "members": list(event.members),
        "links": [{"kind": kind, "target": target} for kind, target in event.links],
        "reason": event.reason,
    }
    if event.reason_code:
        copy["reason_code"] = event.reason_code
    if event.pending is not None:
        copy["pending"] = dict(event.pending)
    if event.links_complete_declared:
        copy["links_complete"] = event.links_complete
    enriched_items: list[dict[str, Any]] = []
    for item in event.items:
        item_copy = dict(item.normalized)
        # Ledger /2 checks bind new/existing items; net/withdrawal use the same
        # not_found check semantics as new and are projected only for that view.
        if item.kind in {"net", "withdrawal"}:
            item_copy["kind"] = "new"
        item_copy["event_id"] = event.decision_id
        item_copy["record_ids"] = sorted(record_id_of_ref[ref] for ref in item.refs)
        enriched_items.append(item_copy)
    copy["items"] = enriched_items
    return copy


def _proof_for_item(
    item: _Item,
    event: _Event,
    enriched_event: dict[str, Any],
    proofs: dict[str, dict[str, Any]],
    ledger_module: Any,
    ledger: dict[str, Any],
) -> dict[str, Any] | None:
    key = f"{event.decision_id}/{item.item_id}"
    proof = proofs.get(key)
    if proof is not None:
        return proof
    enriched_item = next(it for it in enriched_event["items"] if it.get("item_id") == item.item_id)
    try:
        return ledger_module.check_item(enriched_item, enriched_event, ledger)
    except Problem as exc:
        if exc.exit_code == 6:
            code = exc.code
            if code == "ambiguous_matched_side":
                code = "existing_journal_ambiguous"
            raise _Insufficient(code, event.decision_id) from None
        raise


def _evidence_fingerprints(
    history_module: Any,
    records_by_ref: dict[str, dict[str, str]],
    refs: tuple[str, ...],
) -> list[str]:
    fingerprints: set[str] = set()
    for ref in refs:
        row = records_by_ref.get(ref)
        if row is None:
            continue
        value = history_module.evidence_candidate_fingerprint(row)
        if isinstance(value, str) and value:
            fingerprints.add(value)
    return sorted(fingerprints)


# ---------------------------------------------------------------------------
# Plan entry point
# ---------------------------------------------------------------------------


def plan(
    records: list[dict[str, str]],
    decisions: list[dict[str, Any]],
    ledger: dict[str, Any],
    history: Any = None,
    *,
    partial: bool = False,
    header: dict[str, Any] | None = None,
    batch_id: str | None = None,
) -> dict[str, Any]:
    """Validate and plan a complete /2 decision set.

    ``partial=False`` (default) raises ``Problem(..., 6)`` when any event is
    deferred.  ``partial=True`` selects every fully resolved, closed component
    and reports the rest.  Hard errors always raise ``Problem(..., 5)`` (or the
    underlying exit code for configuration/evidence/history tampering).
    """
    from . import firefly, movement, settlement
    from . import history as history_module
    from . import ledger as ledger_module

    indexed, record_by_ref = _index_records(records)
    record_id_of_ref = {ref: rec.record_id for ref, rec in record_by_ref.items()}
    records_by_ref = {rec.ref: dict(rec.row) for rec in indexed}

    if not isinstance(ledger, dict):
        _raise("invalid_ledger", 5, field="ledger")
    ledger_module.validate_ledger(ledger)
    namespace = ledger.get("ledger_namespace")
    timezone_name = ledger.get("timezone")
    if (
        not isinstance(namespace, str)
        or namespace == ""
        or "\x00" in namespace
        or timezone_name != TARGET_TIMEZONE
    ):
        _raise("invalid_ledger", 2, field="ledger")
    ledger_digest = digest(ledger)
    if header is not None:
        validate_header(header, ledger_digest=ledger_digest, batch_id=batch_id)
        rules_ref = str(header["rules_ref"])
        rules_digest = str(header["rules_digest"])
    else:
        rules_ref = ""
        rules_digest = ""

    if not isinstance(decisions, list):
        _raise("invalid_decisions", 5, field="decisions")
    events: list[_Event] = []
    by_event_id: dict[str, _Event] = {}
    claimed_refs: dict[str, str] = {}
    for raw_event in decisions:
        event = _parse_event(raw_event)
        if event.decision_id in by_event_id:
            _raise("duplicate_decision_id", 5, ref=event.decision_id, field="decision_id")
        by_event_id[event.decision_id] = event
        events.append(event)
        for ref in event.members:
            if ref not in record_by_ref:
                _raise("unknown_record_ref", 5, ref=event.decision_id, field="members")
            if ref in claimed_refs:
                _raise("duplicate_claim", 5, ref=ref, field="members")
            claimed_refs[ref] = event.decision_id
    for rec in indexed:
        if rec.ref not in claimed_refs:
            _raise("uncovered_record", 5, ref=rec.ref, field="members")

    # Link graph validation (targets, cycles) before any pending classification.
    for event in events:
        for _kind, target in event.links:
            if target not in by_event_id:
                _raise("link_target_invalid", 5, ref=event.decision_id, field="links")
    _check_link_cycles(events, by_event_id)

    # Relation scope must be explicitly complete; empty links alone never release.
    for event in sorted(events, key=lambda ev: ev.decision_id):
        if not event.links_complete:
            code = (
                "links_scope_incomplete"
                if event.links_complete_declared
                else "links_scope_undeclared"
            )
            raise Problem(code, 6, ref=event.decision_id, field="links_complete")

    # Ledger-side check binding for every event (including events later deferred).
    enriched_events = {
        event.decision_id: _enrich_event(event, record_id_of_ref) for event in events
    }
    try:
        proofs = ledger_module.check_batch(
            [enriched_events[ev.decision_id] for ev in sorted(events, key=lambda e: e.decision_id)],
            ledger,
        )
    except Problem as exc:
        if exc.exit_code == 6 and exc.code == "ambiguous_matched_side":
            proofs = {}
        else:
            raise
    if not isinstance(proofs, dict):
        _raise("invalid_checks", 5, field="checks")

    ledger_v1 = ledger_module.project_ledger_v1(ledger)

    # Per-event proof validation and movement resolution.
    all_planned_new: list[dict[str, Any]] = []
    all_tx_for_global: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda ev: ev.decision_id):
        if event.pending is not None:
            event.causes.update(event.pending["causes"])
            event.codes.add(str(event.pending["code"]))
        for kind, _target in event.links:
            if kind in _COUPLED_LINK_CAUSES:
                event.causes.add(CAUSE_FACT)
                event.codes.add(
                    "suspected_duplicate" if kind == "duplicate_of" else "shared_total_unconfirmed"
                )
        for item in event.items:
            if item.kind == "pending":
                event.causes.update(item.causes)
                event.codes.add(item.code)
            elif item.kind == "no_movement":
                try:
                    _validate_no_movement(item, records_by_ref)
                except _Insufficient as exc:
                    event.causes.add(CAUSE_FACT)
                    event.codes.add(exc.code)

        # Existing items: bind proofs and verify primary evidence.
        for item in event.items:
            if item.kind != "existing":
                continue
            try:
                proof = _proof_for_item(
                    item, event, enriched_events[event.decision_id], proofs, ledger_module, ledger
                )
            except _Insufficient as exc:
                event.causes.add(CAUSE_FACT)
                event.codes.add(exc.code)
                continue
            if proof is None:
                event.causes.add(CAUSE_FACT)
                event.codes.add("missing_check")
                continue
            if proof.get("result") != "matched":
                _raise("check_result_mismatch", 5, ref=event.decision_id, field="checks")
            item.check_id = str(proof.get("check_id", ""))
            item.matched_proof = copy.deepcopy(proof)
            try:
                item.chosen_journal_id = _validate_existing_evidence(
                    item, proof, records_by_ref, event.decision_id
                )
            except _Insufficient as exc:
                event.causes.add(CAUSE_FACT)
                event.codes.add(exc.code)

        # New-like items: ledger proof binding (all new-like kinds need not_found).
        for item in event.items:
            if item.kind not in _NEW_LIKE_KINDS:
                continue
            try:
                proof = _proof_for_item(
                    item, event, enriched_events[event.decision_id], proofs, ledger_module, ledger
                )
            except _Insufficient as exc:
                event.causes.add(CAUSE_FACT)
                event.codes.add(exc.code)
                continue
            if proof is None:
                event.causes.add(CAUSE_FACT)
                event.codes.add("missing_check")
                continue
            if proof.get("result") != "not_found":
                _raise("check_result_mismatch", 5, ref=event.decision_id, field="checks")
            item.check_id = str(proof.get("check_id", ""))

        # Movement resolves emitting new-like items and validates conservation.
        movement_items = [
            item for item in event.items if item.kind in _NEW_LIKE_KINDS or item.kind == "write_off"
        ]
        if movement_items:
            try:
                raw_txs = movement.resolve_event(_movement_event(event), records_by_ref)
            except Problem as exc:
                if exc.exit_code == 6:
                    if exc.code in {"account_unmapped"}:
                        event.causes.add(CAUSE_ACCOUNT)
                    else:
                        event.causes.add(CAUSE_FACT)
                    event.codes.add(exc.code)
                    raw_txs = []
                else:
                    if exc.exit_code == 2:
                        raise
                    raise Problem(
                        exc.code,
                        5,
                        ref=exc.ref or event.decision_id,
                        field=exc.field,
                    ) from None
            if not isinstance(raw_txs, list):
                _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
            item_by_id = {item.item_id: item for item in event.items}
            per_item: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            for raw_tx in raw_txs:
                if not isinstance(raw_tx, dict):
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                item_id = raw_tx.get(_TX_META_ITEM)
                part_raw = raw_tx.get(_TX_META_PART, "")
                if not isinstance(item_id, str) or item_id not in item_by_id:
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                if not isinstance(part_raw, str):
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                part = part_raw
                owner_item = item_by_id[item_id]
                if owner_item.kind not in _NEW_LIKE_KINDS:
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                tx = {
                    key: value
                    for key, value in raw_tx.items()
                    if key not in (_TX_META_ITEM, _TX_META_PART)
                }
                if set(tx) != _FIREFLY_TX_KEYS:
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                per_item.setdefault(item_id, []).append((part, tx))
            for item_id, outputs in per_item.items():
                parts = [part for part, _tx in outputs]
                if any(part == "" for part in parts) and len(parts) != 1:
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                if len(set(parts)) != len(parts):
                    _raise("movement_output_invalid", 5, ref=event.decision_id, field="items")
                item_by_id[item_id].emitted = outputs

        # Assign external identities and build firefly-shaped transactions.
        emitting_items_by_anchor: dict[str, list[_Item]] = {}
        for item in event.items:
            if item.kind in _NEW_LIKE_KINDS:
                anchor_rec = record_by_ref[item.anchor]
                item.anchor_record_id = anchor_rec.record_id
                emitting_items_by_anchor.setdefault(item.anchor_record_id, []).append(item)
        for anchor_record_id, anchor_items in emitting_items_by_anchor.items():
            sole = len(anchor_items) == 1
            for item in sorted(anchor_items, key=lambda it: it.item_id):
                if not item.emitted:
                    continue
                multi = len(item.emitted) > 1 or any(part != "" for part, _ in item.emitted)
                if sole and not multi and len(item.emitted) == 1:
                    external_id = "t2f1_" + digest(["t2f1", namespace, anchor_record_id])
                    part, tx = item.emitted[0]
                    tx["external_id"] = external_id
                    item.external_ids = [external_id]
                    item.external_id = external_id
                else:
                    ids: list[str] = []
                    for part, tx in sorted(item.emitted, key=lambda pair: pair[0]):
                        tuple_obj: list[str] = [
                            "t2f2",
                            namespace,
                            anchor_record_id,
                            item.item_id,
                        ]
                        if part:
                            tuple_obj.append(part)
                        external_id = "t2f2_" + digest(tuple_obj)
                        tx["external_id"] = external_id
                        ids.append(external_id)
                    item.external_ids = sorted(ids)
                    item.external_id = ids[0] if len(ids) == 1 else ""
                for _part, tx in item.emitted:
                    tx["decision_id"] = event.decision_id
                    tx["record_ids"] = sorted(record_id_of_ref[ref] for ref in item.refs)
                    event.transactions.append(tx)
                    if tx.get("identity_scope") != "batch_only":
                        _raise(
                            "movement_output_invalid",
                            5,
                            ref=event.decision_id,
                            field="items",
                        )

        # Per-event representability: map account/unsupported failures to causes.
        if event.transactions:
            for item in event.items:
                for part, tx in item.emitted:
                    all_planned_new.append(
                        {
                            "event_id": event.decision_id,
                            "item_id": item.item_id,
                            "part": part,
                            "external_id": str(tx["external_id"]),
                            "anchor_record_id": item.anchor_record_id,
                            "record_ids": list(tx["record_ids"]),
                            "evidence_fingerprints": _evidence_fingerprints(
                                history_module, records_by_ref, item.refs
                            ),
                            "transaction": dict(tx),
                        }
                    )
            try:
                firefly.render([dict(tx) for tx in event.transactions], ledger_v1)
            except Problem as exc:
                if exc.code in _ACCOUNT_UNMAPPED_CODES:
                    event.causes.add(CAUSE_ACCOUNT)
                    event.codes.add(exc.code)
                    event.tx_global_ok = False
                elif exc.code in _UNSUPPORTED_EXPRESSION_CODES:
                    event.causes.add(CAUSE_UNSUPPORTED)
                    event.codes.add(exc.code)
                    event.tx_global_ok = False
                else:
                    if exc.exit_code == 2:
                        raise
                    raise Problem(exc.code, 5, ref=event.decision_id, field=exc.field) from None
            all_tx_for_global.extend(dict(tx) for tx in event.transactions if event.tx_global_ok)

    # Global representability across events (including deferred ones where possible).
    if all_tx_for_global:
        try:
            firefly.render(all_tx_for_global, ledger_v1)
        except Problem as exc:
            if exc.exit_code == 2:
                raise
            raise Problem(exc.code, 5, ref=exc.ref, field=exc.field) from None

    # Settlement / fund-internal semantic validation (built-in /2 module).
    settlement_view: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda ev: ev.decision_id):
        view = _movement_event(event)
        if event.settlement is not None:
            view["settlement"] = event.settlement
        if event.fund_internal is not None:
            view["fund_internal"] = event.fund_internal
        view_items: list[dict[str, Any]] = []
        for item in event.items:
            item_view = dict(item.normalized)
            item_view["check_id"] = item.check_id
            item_view["existing_journal_id"] = item.chosen_journal_id or item.existing_journal_id
            item_view["record_ids"] = sorted(record_id_of_ref[ref] for ref in item.refs)
            item_view["outputs"] = [
                {"part": part, "transaction": dict(tx)} for part, tx in item.emitted
            ]
            if item.kind == "existing":
                item_view["existing_proof"] = (
                    copy.deepcopy(item.matched_proof) if item.matched_proof is not None else None
                )
            view_items.append(item_view)
        view["items"] = view_items
        view["transactions"] = [dict(tx) for tx in event.transactions]
        view["causes"] = sorted(event.causes)
        view["codes"] = sorted(event.codes)
        settlement_view.append(view)
    additions = settlement.validate_settlements(settlement_view, records_by_ref, ledger=ledger)
    if not isinstance(additions, dict):
        _raise("settlement_invalid", 5, field="settlement")
    for event_id, delta in additions.items():
        if not isinstance(event_id, str) or event_id not in by_event_id:
            _raise("settlement_invalid", 5, field="settlement")
        if not isinstance(delta, dict):
            _raise("settlement_invalid", 5, field="settlement")
        causes_raw = delta.get("causes", [])
        codes_raw = delta.get("codes", [])
        if not isinstance(causes_raw, list) or any(
            not isinstance(cause, str) or cause not in PLAN_CAUSES for cause in causes_raw
        ):
            _raise("settlement_invalid", 5, field="settlement")
        if not isinstance(codes_raw, list) or any(
            not isinstance(code, str) or code == "" for code in codes_raw
        ):
            _raise("settlement_invalid", 5, field="settlement")
        event = by_event_id[event_id]
        event.causes.update(causes_raw)
        event.codes.update(codes_raw)

    # Zero-output items (write_off/no_movement/pending and non-emitting
    # new-like items) still participate in historical conflict preflight.
    zero_evidence_entries: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda ev: ev.decision_id):
        if not event.items:
            zero_evidence_entries.append(
                {
                    "evidence_only": True,
                    "event_id": event.decision_id,
                    "item_id": "",
                    "kind": "pending",
                    "anchor_record_id": "",
                    "record_ids": sorted(record_id_of_ref[ref] for ref in event.members),
                }
            )
            continue
        for item in sorted(event.items, key=lambda it: it.item_id):
            if item.kind == "existing":
                continue
            if item.kind in _NEW_LIKE_KINDS and item.emitted:
                continue
            anchor_record_id = item.anchor_record_id if item.kind in _NEW_LIKE_KINDS else ""
            zero_evidence_entries.append(
                {
                    "evidence_only": True,
                    "event_id": event.decision_id,
                    "item_id": "",
                    "kind": item.kind,
                    "anchor_record_id": anchor_record_id,
                    "record_ids": sorted(record_id_of_ref[ref] for ref in item.refs),
                }
            )
    planned_preflight = [*all_planned_new, *zero_evidence_entries]

    # History readback preflight (authoritative HistoryState model).
    resolved_history = history_module.preflight_plan(history, ledger, planned_preflight)
    if not isinstance(resolved_history, dict):
        _raise("history_invalid", 5, field="history")
    pending_raw = resolved_history.get("pending", {})
    excluded_raw = resolved_history.get("exclude_external_ids", [])
    if not isinstance(pending_raw, dict):
        _raise("history_invalid", 5, field="history")
    if not isinstance(excluded_raw, list) or any(
        not isinstance(external_id, str) or external_id == "" for external_id in excluded_raw
    ):
        _raise("history_invalid", 5, field="history")
    active_omitted_external_ids = set(excluded_raw)
    merged_pending: dict[str, set[str]] = {}
    for event_id, codes in pending_raw.items():
        if not isinstance(event_id, str) or event_id not in by_event_id:
            _raise("history_invalid", 5, field="history")
        if not isinstance(codes, list) or any(not isinstance(code, str) for code in codes):
            _raise("history_invalid", 5, field="history")
        merged_pending.setdefault(event_id, set()).update(codes)
    for event_id, codes in merged_pending.items():
        if codes:
            event = by_event_id[event_id]
            event.readback_frozen = True
            event.readback_codes.update(codes)
    if active_omitted_external_ids:
        emitted_ids = {
            str(tx.get("external_id", "")) for event in events for tx in event.transactions
        }
        unknown_excluded = active_omitted_external_ids - emitted_ids
        if unknown_excluded:
            first_excluded = sorted(unknown_excluded)[0]
            event_ref = next(
                (
                    str(entry.get("event_id", ""))
                    for entry in all_planned_new
                    if entry.get("external_id") == first_excluded
                ),
                "",
            )
            raise Problem("history_item_active", 5, ref=event_ref, field="external_id")
        _omit_active_outputs(events, active_omitted_external_ids)

    # Conservative automatic coupling for strong cross-event candidates.
    _couple_strong_candidates(events, indexed)

    # Component closure: links + automatic candidate edges.
    _apply_closure(events, by_event_id)

    deferred = sorted((event for event in events if event.deferred), key=lambda ev: ev.decision_id)
    if not partial and deferred:
        root_candidates = sorted(
            (event for event in deferred if event.causes or event.readback_frozen),
            key=lambda ev: ev.decision_id,
        )
        chosen = root_candidates[0] if root_candidates else deferred[0]
        if chosen.causes:
            code = sorted(chosen.causes)[0]
        elif chosen.readback_frozen:
            code = "readback_frozen"
        else:
            code = "dependency_closure"
        raise Problem(code, 6, ref=chosen.decision_id, field="items")

    selected_events = sorted(
        (event for event in events if not event.deferred), key=lambda ev: ev.decision_id
    )
    selected_transactions = sorted(
        (tx for event in selected_events for tx in event.transactions),
        key=lambda tx: (str(tx.get("date", "")), str(tx.get("external_id", ""))),
    )

    evidence_audit: list[dict[str, Any]] = []
    for rec in indexed:
        owner_id = claimed_refs[rec.ref]
        owner_event = by_event_id[owner_id]
        evidence_audit.append(
            {
                "record_id": rec.record_id,
                "ref": rec.ref,
                "event_id": owner_id,
                "item_id": owner_event.ref_owner.get(rec.ref, ""),
                "status": "deferred" if owner_event.deferred else "selected",
                "causes": sorted(owner_event.causes),
                "closure_from": sorted(owner_event.closure_from),
                "readback_frozen": owner_event.readback_frozen,
            }
        )

    items_audit: list[dict[str, Any]] = []
    for event in sorted(events, key=lambda ev: ev.decision_id):
        for item in sorted(event.items, key=lambda it: it.item_id):
            items_audit.append(
                {
                    "event_id": event.decision_id,
                    "item_id": item.item_id,
                    "kind": item.kind,
                    "refs": list(item.refs),
                    "primary": item.primary,
                    "status": "deferred" if event.deferred else "selected",
                    "causes": sorted(event.causes),
                    "closure_from": sorted(event.closure_from),
                    "readback_frozen": event.readback_frozen,
                    "check_id": item.check_id,
                    "external_id": item.external_id,
                    "external_ids": sorted(item.external_ids),
                    "outputs": [
                        {
                            "external_id": str(tx["external_id"]),
                            "part": part,
                        }
                        for part, tx in sorted(
                            item.emitted,
                            key=lambda pair: (pair[0], str(pair[1].get("external_id", ""))),
                        )
                    ],
                    "omitted_active": sorted(
                        item.omitted_active,
                        key=lambda entry: (entry["part"], entry["external_id"]),
                    ),
                    "anchor_record_id": item.anchor_record_id,
                    "existing_group_id": item.existing_group_id,
                    "existing_journal_id": item.chosen_journal_id or item.existing_journal_id,
                    "offsets": list(item.offsets),
                    "relation": item.relation,
                    "code": item.code,
                    "reason": item.reason,
                }
            )

    selected_audit = [
        {
            "event_id": event.decision_id,
            "item_ids": sorted(item.item_id for item in event.items),
            "transaction_count": len(event.transactions),
            "reason_code": event.reason_code,
            "reason": event.reason,
        }
        for event in selected_events
    ]
    deferred_audit = [
        {
            "event_id": event.decision_id,
            "causes": sorted(event.causes),
            "closure_from": sorted(event.closure_from),
            "readback_frozen": event.readback_frozen,
            "codes": sorted(event.codes | event.readback_codes),
            "reason_code": event.reason_code,
            "reason": event.reason,
        }
        for event in deferred
    ]

    total_items = sum(len(event.items) for event in events)
    selected_items = sum(len(event.items) for event in selected_events)
    deferred_items = sum(len(event.items) for event in deferred)
    return {
        "schema": PLAN_SCHEMA,
        "mode": "partial" if partial else "strict",
        "ledger_digest": ledger_digest,
        "rules_ref": rules_ref,
        "rules_digest": rules_digest,
        "counts": {
            "records": len(indexed),
            "events": len(events),
            "items": total_items,
            "selected_events": len(selected_events),
            "deferred_events": len(deferred),
            "selected_items": selected_items,
            "deferred_items": deferred_items,
            "transactions": len(selected_transactions),
        },
        "evidence": evidence_audit,
        "items": items_audit,
        "selected": selected_audit,
        "deferred": deferred_audit,
        "transactions": selected_transactions,
    }


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------


def _omit_active_outputs(events: list[_Event], active_external_ids: set[str]) -> None:
    for event in events:
        for item in event.items:
            if not item.emitted:
                continue
            kept: list[tuple[str, dict[str, Any]]] = []
            for part, tx in item.emitted:
                external_id = str(tx.get("external_id", ""))
                if external_id in active_external_ids:
                    item.omitted_active.append({"external_id": external_id, "part": part})
                    continue
                kept.append((part, tx))
            item.emitted = kept
            item.external_ids = sorted(str(tx.get("external_id", "")) for _p, tx in kept)
            if len(kept) == 1 and kept[0][0] == "":
                item.external_id = str(kept[0][1].get("external_id", ""))
            else:
                item.external_id = ""
        event.transactions = [
            tx
            for tx in event.transactions
            if str(tx.get("external_id", "")) not in active_external_ids
        ]


def _movement_event(event: _Event) -> dict[str, Any]:
    return {
        "decision_id": event.decision_id,
        "members": list(event.members),
        "items": [dict(item.normalized) for item in event.items],
        "links": [{"kind": kind, "target": target} for kind, target in event.links],
        "reason": event.reason,
        **({"reason_code": event.reason_code} if event.reason_code else {}),
        **({"pending": dict(event.pending)} if event.pending is not None else {}),
        **({"links_complete": event.links_complete} if event.links_complete_declared else {}),
    }


def _check_link_cycles(events: list[_Event], by_event_id: dict[str, _Event]) -> None:
    state: dict[str, int] = {event.decision_id: 0 for event in events}

    def visit(node: str) -> str | None:
        state[node] = 1
        event = by_event_id[node]
        for _kind, target in event.links:
            target_state = state.get(target, 0)
            if target_state == 1:
                return node
            if target_state == 0:
                found = visit(target)
                if found is not None:
                    return found
        state[node] = 2
        return None

    for event in sorted(events, key=lambda ev: ev.decision_id):
        if state[event.decision_id] == 0:
            found = visit(event.decision_id)
            if found is not None:
                _raise("link_cycle", 5, ref=found, field="links")


def _candidate_keys(
    event: _Event, records_by_ref: dict[str, dict[str, str]]
) -> set[tuple[str, ...]]:
    keys: set[tuple[str, ...]] = set()
    scan_refs: set[str] = set()
    for item in event.items:
        if item.kind in _NEW_LIKE_KINDS or item.kind == "pending":
            scan_refs.update(item.refs)
    if not event.items:
        scan_refs.update(event.members)
    for ref in sorted(scan_refs):
        row = records_by_ref[ref]
        amount = ""
        currency = ""
        for field_name in _AMOUNT_FIELDS:
            raw_amount = row.get(field_name, "")
            raw_currency = row.get(_PAIR_CURRENCY[field_name], "")
            if raw_amount != "" and raw_currency != "":
                amount = raw_amount
                currency = raw_currency
                break
        occurred = row.get("occurred_at", "")
        day = occurred[:10]
        direction = row.get("direction", "")
        if amount != "" and currency != "" and day != "":
            keys.add(
                (
                    "evidence",
                    row.get("source", ""),
                    day,
                    amount,
                    currency,
                    direction,
                    row.get("account_raw", ""),
                    row.get("counterparty_raw", ""),
                )
            )
        source = row.get("source", "")
        for id_field in ("transaction_id", "order_id"):
            identifier = row.get(id_field, "")
            if identifier != "":
                keys.add(("source_ref", source, id_field, identifier))
    for tx in event.transactions:
        keys.add(
            (
                "transaction",
                str(tx.get("type", "")),
                canonical(tx.get("source")),
                canonical(tx.get("destination")),
                str(tx.get("amount", "")),
                str(tx.get("currency_code", "")),
                str(tx.get("date", ""))[:10],
            )
        )
    return keys


def _couple_strong_candidates(events: list[_Event], records: list[_Record]) -> None:
    records_by_ref = {rec.ref: rec.row for rec in records}
    owner: dict[tuple[str, ...], list[str]] = {}
    for event in events:
        event._candidate_keys_cache = _candidate_keys(event, records_by_ref)  # type: ignore[attr-defined]
        for key in event._candidate_keys_cache:  # type: ignore[attr-defined]
            owner.setdefault(key, []).append(event.decision_id)
    event_by_id = {event.decision_id: event for event in events}
    for event_ids in owner.values():
        unique = sorted(set(event_ids))
        if len(unique) < 2:
            continue
        for event_id in unique:
            event = event_by_id[event_id]
            event.causes.add(CAUSE_FACT)
            event.codes.add("strong_overlap_candidate")
            event._overlap_edges = sorted(  # type: ignore[attr-defined]
                set(getattr(event, "_overlap_edges", [])) | (set(unique) - {event_id})
            )


def _apply_closure(events: list[_Event], by_event_id: dict[str, _Event]) -> None:
    adjacency: dict[str, set[str]] = {event.decision_id: set() for event in events}
    for event in events:
        for _kind, target in event.links:
            adjacency[event.decision_id].add(target)
            adjacency[target].add(event.decision_id)
        for target in getattr(event, "_overlap_edges", []):
            adjacency[event.decision_id].add(target)
            adjacency[target].add(event.decision_id)
    visited: set[str] = set()
    for start in sorted(adjacency):
        if start in visited:
            continue
        stack = [start]
        component: list[str] = []
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            component.append(node)
            stack.extend(sorted(adjacency[node]))
        roots = sorted(
            node
            for node in component
            if by_event_id[node].causes or by_event_id[node].readback_frozen
        )
        for node in component:
            event = by_event_id[node]
            event.closure_from = [root for root in roots if root != node]
            event.deferred = bool(event.causes or event.readback_frozen or roots)
