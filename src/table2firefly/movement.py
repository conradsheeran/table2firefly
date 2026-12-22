"""/2 economic-event to funding-item deterministic amount proofs.

Public entry point: ``resolve_event(event, records_by_ref) -> list[dict]``.
Each emitted transaction carries the 19 ``firefly.render`` keys plus
``_item_id`` and ``_part`` for planning identity injection.  ``external_id`` is
a placeholder.

Kinds: ``new`` (direct/corroborated), ``net`` (constrained cumulative refund
net with basis locators), ``withdrawal`` (explicit gross/received/fee proof),
``write_off`` (same-direction conservation with new/existing targets, or
opposite-direction cancellation of new targets), ``existing``, ``no_movement``
and ``pending``.  Objective validation only: exact Decimal conservation, no
formulas, no floats, no keyword heuristics, no ledger I/O.  Hard errors
(contradiction/structure) exit 5; unproven evidence/proof exits 6; hard errors
are raised first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

from .models import Problem
from .money_proofs import (
    AMOUNT_FIELDS,
    CLOSED_STATUSES,
    EXPLICIT_DIRECTIONS,
    RecordMoney,
    format_time,
    is_id,
    is_key,
    is_str,
    parse_record_money,
    parse_source_ref,
    record_day_for_same_event,
    record_direction,
    require_record_row,
)

_PENDING_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_MAX_REASON = 2000
_MAX_NAME = 255
_MAX_DESCRIPTION = 1000
_MAX_NOTES = 32768
_MAX_TAGS = 255
_MAX_TAG_LEN = 255
_AMOUNT_FIELD_SET = frozenset(AMOUNT_FIELDS)

_EVENT_REQUIRED = frozenset({"decision_id", "members", "items", "links", "reason"})
_EVENT_OPTIONAL = frozenset({"reason_code", "pending", "links_complete"})
_EVENT_KEYS = _EVENT_REQUIRED | _EVENT_OPTIONAL
_PENDING_KEYS = frozenset({"code", "reason", "causes"})
_CAUSES = frozenset({"fact_unconfirmed", "account_unmapped", "unsupported_expression"})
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
_KINDS = frozenset({"new", "existing", "net", "withdrawal", "write_off", "no_movement", "pending"})
_NEW_LIKE = frozenset({"new", "net", "withdrawal"})
_ITEM_COMMON = frozenset({"item_id", "kind", "refs", "primary"})
_ITEM_KEYS = {
    "new": _ITEM_COMMON | {"anchor", "transaction", "basis"},
    "net": _ITEM_COMMON | {"anchor", "transaction", "offsets", "basis"},
    "withdrawal": _ITEM_COMMON
    | {
        "anchor",
        "transaction",
        "fees",
        "received_from",
        "basis",
        "fee_destination",
        "fee_description",
        "fee_category_id",
    },
    "existing": _ITEM_COMMON | {"existing_group_id", "existing_journal_id"},
    "write_off": _ITEM_COMMON | {"offsets", "amount_from", "relation"},
    "no_movement": _ITEM_COMMON,
    "pending": frozenset({"item_id", "kind", "refs", "code", "reason", "causes"}),
}
_TX_TYPES = frozenset({"withdrawal", "deposit", "transfer"})
_NEW_COUNTERPARTY_TYPES = frozenset({"expense", "revenue"})
_TX_REQUIRED = frozenset(
    {"type", "source", "destination", "amount_from", "date_from", "description"}
)
_TX_OPTIONAL = frozenset({"book_from", "foreign_from", "category_id", "budget_id", "tags", "notes"})
_TX_KEYS = _TX_REQUIRED | _TX_OPTIONAL
_RELATIONS = frozenset({"same", "opposite"})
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
_OFFSET_BASIS_SEMANTICS = frozenset({"refund", "reversal", "cancellation"})
_FEE_BASIS_SEMANTICS = frozenset({"fee"})
_DIRECTION_BASIS_SEMANTICS = frozenset(
    {"fund_income", "fund_internal", "wallet_transfer", "credit_repayment"}
)
_FEE_VALUES = frozenset(
    {
        "手续费",
        "提现手续费",
        "服务费",
        "提现费",
        "跨行手续费",
        "取现手续费",
        "转账手续费",
        "提现服务费",
    }
)
_DIRECTION_BASIS_FIELDS = frozenset(
    {"status_raw", "item_raw", "kind_raw", "category_raw", "method_raw"}
)
_BASIS_TYPE_RULES: dict[str, frozenset[str]] = {
    "fund_income": frozenset({"deposit"}),
    "fund_internal": frozenset({"transfer"}),
    "wallet_transfer": frozenset({"transfer", "withdrawal"}),
    "credit_repayment": frozenset({"transfer"}),
}
_PLATFORM_SOURCES = frozenset({"alipay", "wechat"})
_SINGLE_ACCOUNT_BANK_SOURCES = frozenset({"icbc_cny", "icbc_fx", "ccb"})
_GENERIC_METHOD_VALUES = frozenset(
    {
        "",
        "/",
        "其他",
        "未知",
        "无",
        "-",
        "—",
        "N/A",
        "其他方式",
        "银行卡",
        "储蓄卡",
        "信用卡",
        "支付宝",
        "微信",
        "微信支付",
        "支付宝余额",
        "余额",
        "银行",
        "银联",
        "快捷支付",
        "钱包",
        "合成方式",
        "合成钱包方式",
        "合成银行方式",
    }
)
_SPECIFIC_WALLET_TOKENS = (
    "余额宝",
    "零钱",
    "花呗",
    "借呗",
    "月付",
    "白条",
    "分付",
    "账户余额",
)
_TAIL_IDENTIFIER_RE = re.compile(
    r"(?:[*＊•]{2,}\s*\d{3,4}|尾号\s*\d{3,4}|[（(]\s*\d{3,4}\s*[)）]|\d{4})\s*$"
)


@dataclass
class _Errors:
    five: list[Problem]
    six: list[Problem]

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
class _BasisSpec:
    field: str
    equals: str
    semantic: str


@dataclass(frozen=True)
class _OffsetSpec:
    ref: str
    amount_from: _SourceRef
    basis: _BasisSpec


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
class _ItemSpec:
    item_id: str
    kind: str
    refs: tuple[str, ...]
    primary: str | None
    anchor: str | None
    transaction: _TxSpec | None
    existing_group_id: str | None
    existing_journal_id: str | None
    offsets: tuple[str, ...]
    amount_from: _SourceRef | None
    relation: str | None
    net_offsets: tuple[_OffsetSpec, ...] = ()
    fees: tuple[_OffsetSpec, ...] = ()
    received_from: _SourceRef | None = None
    basis: _BasisSpec | None = None
    fee_destination: dict[str, str] | None = None
    fee_description: str | None = None
    fee_category_id: str = ""


@dataclass(frozen=True)
class _NewResult:
    item_id: str
    part: str
    transaction: dict[str, Any]
    main_value: Decimal
    main_currency: str
    main_direction: str
    emit: bool = True
    plain_for_write_off: bool = False


class _RecordStore:
    def __init__(self, raw: Any) -> None:
        if not isinstance(raw, dict):
            raise Problem("invalid_records", 5, field="records")
        self._raw = raw
        self._rows: dict[str, dict[str, str]] = {}
        self._money: dict[str, RecordMoney] = {}
        self._directions: dict[str, str] = {}

    def row(self, ref: str) -> dict[str, str]:
        cached = self._rows.get(ref)
        if cached is not None:
            return cached
        if not is_key(ref) or ref not in self._raw:
            raise Problem("unknown_record_ref", 5, ref="", field="refs")
        row = require_record_row(self._raw[ref], ref)
        self._rows[ref] = row
        return row

    def money(self, ref: str) -> RecordMoney:
        cached = self._money.get(ref)
        if cached is None:
            cached = parse_record_money(self.row(ref), ref)
            self._money[ref] = cached
        return cached

    def direction(self, ref: str) -> str:
        cached = self._directions.get(ref)
        if cached is None:
            cached = record_direction(self.row(ref), ref)
            self._directions[ref] = cached
        return cached


# ---------------------------------------------------------------------------
# Exact decimal helpers
# ---------------------------------------------------------------------------


def _decimal_precision(values: list[Decimal]) -> int:
    precision = 50
    for value in values:
        precision = max(precision, len(value.as_tuple().digits) + abs(value.adjusted()) + 20)
    return min(precision, 1000)


def _sum_decimals(values: list[Decimal]) -> Decimal:
    with localcontext() as context:
        context.prec = _decimal_precision(values)
        total = Decimal(0)
        for value in values:
            total += value
        return total


def _sub_decimals(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _decimal_precision([left, right])
        return left - right


def _decimal_text(value: Decimal) -> str:
    with localcontext() as context:
        context.prec = _decimal_precision([value])
        return format(value, "f")


# ---------------------------------------------------------------------------
# Structural parsing (hard errors only)
# ---------------------------------------------------------------------------


def _parse_account(raw: Any, field_name: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, field=field_name)
    keys = set(raw)
    if keys == {"id"}:
        account_id = raw.get("id")
        if not is_id(account_id):
            raise Problem("invalid_account", 5, field=field_name)
        return {"id": account_id}
    if keys == {"name", "type"}:
        name = raw.get("name")
        kind = raw.get("type")
        if (
            not is_str(name)
            or name.strip() == ""
            or len(name) > _MAX_NAME
            or "\x00" in name
            or not is_str(kind)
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
            not is_str(tag)
            or tag == ""
            or len(tag) > _MAX_TAG_LEN
            or tag != tag.strip()
            or "," in tag
            or "\x00" in tag
            or tag in seen
        ):
            raise Problem("invalid_tags", 5, field="tags")
        seen.add(tag)
        tags.append(tag)
    return tuple(tags)


def _parse_source_ref(value: Any, field_name: str, allowed: frozenset[str]) -> tuple[str, str]:
    return parse_source_ref(value, field_name, allowed)


def _parse_transaction(raw: Any) -> _TxSpec:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, field="transaction")
    for key in raw:
        if not is_str(key) or key not in _TX_KEYS:
            raise Problem("unknown_field", 5, field="transaction")
    for required in sorted(_TX_REQUIRED):
        if required not in raw:
            raise Problem("missing_field", 5, field=required)

    tx_type = raw.get("type")
    if not is_str(tx_type) or tx_type not in _TX_TYPES:
        raise Problem("invalid_type", 5, field="type")
    source = _parse_account(raw.get("source"), "source")
    destination = _parse_account(raw.get("destination"), "destination")

    amount_ref = _parse_source_ref(raw.get("amount_from"), "amount_from", _AMOUNT_FIELD_SET)
    date_ref = _parse_source_ref(
        raw.get("date_from"), "date_from", frozenset({"occurred_at", "booked_at"})
    )

    book_ref: _SourceRef | None = None
    if "book_from" in raw and raw.get("book_from") != "":
        parsed = parse_source_ref(raw.get("book_from"), "book_from", frozenset({"booked_at"}))
        book_ref = _SourceRef(*parsed)
    foreign_ref: _SourceRef | None = None
    if "foreign_from" in raw and raw.get("foreign_from") != "":
        parsed = parse_source_ref(raw.get("foreign_from"), "foreign_from", _AMOUNT_FIELD_SET)
        foreign_ref = _SourceRef(*parsed)

    description = raw.get("description")
    if not is_str(description):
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
    if not is_str(category_id):
        raise Problem("invalid_type", 5, field="category_id")
    if category_id != "" and not is_id(category_id):
        raise Problem("invalid_category_id", 5, field="category_id")

    budget_id = raw.get("budget_id", "")
    if not is_str(budget_id):
        raise Problem("invalid_type", 5, field="budget_id")
    if budget_id != "" and not is_id(budget_id):
        raise Problem("invalid_budget_id", 5, field="budget_id")

    tags = _parse_tags(raw.get("tags", []))

    notes = raw.get("notes", "")
    if not is_str(notes):
        raise Problem("invalid_type", 5, field="notes")
    if len(notes) > _MAX_NOTES or "\x00" in notes:
        raise Problem("invalid_notes", 5, field="notes")

    return _TxSpec(
        type=tx_type,
        source=source,
        destination=destination,
        amount_from=_SourceRef(*amount_ref),
        date_from=_SourceRef(*date_ref),
        book_from=book_ref,
        foreign_from=foreign_ref,
        description=description,
        category_id=category_id,
        budget_id=budget_id,
        tags=tags,
        notes=notes,
    )


def _parse_pending(raw: dict[str, Any], *, ref: str, field: str) -> None:
    for key in raw:
        if not is_str(key) or key not in _PENDING_KEYS:
            raise Problem("unknown_field", 5, ref=ref, field=field)
    for required in ("code", "reason", "causes"):
        if required not in raw:
            raise Problem("missing_field", 5, ref=ref, field=required)
    code = raw.get("code")
    if not is_str(code) or code == "other" or _PENDING_REASON_RE.fullmatch(code) is None:
        raise Problem("invalid_pending_code", 5, ref=ref, field="code")
    reason = raw.get("reason")
    if not is_str(reason):
        raise Problem("invalid_type", 5, ref=ref, field="reason")
    if reason.strip() == "":
        raise Problem("missing_field", 5, ref=ref, field="reason")
    if len(reason) > _MAX_REASON or "\x00" in reason:
        raise Problem("invalid_pending_reason", 5, ref=ref, field="reason")
    causes = raw.get("causes")
    if not isinstance(causes, list) or not causes:
        raise Problem("invalid_causes", 5, ref=ref, field="causes")
    seen: set[str] = set()
    for cause in causes:
        if not is_str(cause) or cause not in _CAUSES or cause in seen:
            raise Problem("invalid_causes", 5, ref=ref, field="causes")
        seen.add(cause)


def _parse_links(raw: Any, decision_id: str) -> None:
    if not isinstance(raw, list):
        raise Problem("invalid_links", 5, ref=decision_id, field="links")
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"kind", "target"}:
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        kind = item.get("kind")
        target = item.get("target")
        if (
            not is_str(kind)
            or kind not in _LINK_KINDS
            or not is_key(target)
            or target == decision_id
        ):
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        pair = (kind, target)
        if pair in seen:
            raise Problem("invalid_links", 5, ref=decision_id, field="links")
        seen.add(pair)


def _parse_members(raw: Any, decision_id: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise Problem("invalid_type", 5, ref=decision_id, field="members")
    if not raw:
        raise Problem("missing_field", 5, ref=decision_id, field="members")
    members: list[str] = []
    seen: set[str] = set()
    for ref in raw:
        if not is_key(ref) or ref in seen:
            raise Problem("invalid_record_ref", 5, ref=decision_id, field="members")
        seen.add(ref)
        members.append(ref)
    return tuple(members)


def _parse_basis(raw: Any, *, item_id: str, allowed_semantics: frozenset[str]) -> _BasisSpec:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, ref=item_id, field="basis")
    for key in raw:
        if not is_str(key) or key not in {"field", "equals", "semantic"}:
            raise Problem("unknown_field", 5, ref=item_id, field="basis")
    for required in ("field", "equals", "semantic"):
        if required not in raw:
            raise Problem("missing_field", 5, ref=item_id, field=required)
    field_name = raw.get("field")
    if not is_str(field_name) or field_name not in _BASIS_FIELDS:
        raise Problem("invalid_basis", 5, ref=item_id, field="field")
    equals = raw.get("equals")
    if not is_str(equals):
        raise Problem("invalid_type", 5, ref=item_id, field="equals")
    semantic = raw.get("semantic")
    if not is_str(semantic) or semantic not in allowed_semantics:
        raise Problem("invalid_basis", 5, ref=item_id, field="semantic")
    return _BasisSpec(field=field_name, equals=equals, semantic=semantic)


def _parse_evidence_list(
    raw: Any,
    *,
    item_id: str,
    field: str,
    error_code: str,
    refs_set: frozenset[str],
    primary: str,
    allowed_semantics: frozenset[str],
    allow_empty: bool,
) -> tuple[_OffsetSpec, ...]:
    if not isinstance(raw, list):
        raise Problem("invalid_type", 5, ref=item_id, field=field)
    if not raw:
        if allow_empty:
            return ()
        raise Problem(error_code, 5, ref=item_id, field=field)
    entries: list[_OffsetSpec] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"ref", "amount_from", "basis"}:
            raise Problem(error_code, 5, ref=item_id, field=field)
        ref = entry.get("ref")
        if not is_key(ref) or ref in seen or ref not in refs_set or ref == primary:
            raise Problem(error_code, 5, ref=item_id, field=field)
        seen.add(ref)
        amount_ref = _parse_source_ref(entry.get("amount_from"), "amount_from", _AMOUNT_FIELD_SET)
        if amount_ref[0] != ref:
            raise Problem(error_code, 5, ref=item_id, field=field)
        basis = _parse_basis(
            entry.get("basis"),
            item_id=item_id,
            allowed_semantics=allowed_semantics,
        )
        entries.append(_OffsetSpec(ref=ref, amount_from=_SourceRef(*amount_ref), basis=basis))
    return tuple(entries)


def _parse_item(
    raw: Any,
    *,
    decision_id: str,
    member_set: frozenset[str],
) -> _ItemSpec:
    if not isinstance(raw, dict):
        raise Problem("invalid_type", 5, ref=decision_id, field="items")
    item_id = raw.get("item_id")
    if not is_key(item_id):
        raise Problem("invalid_item_id", 5, ref=decision_id, field="item_id")
    kind = raw.get("kind")
    if not is_str(kind) or kind not in _KINDS:
        raise Problem("invalid_kind", 5, ref=item_id, field="kind")
    allowed = _ITEM_KEYS[kind]
    for key in raw:
        if not is_str(key) or key not in allowed:
            raise Problem("unknown_field", 5, ref=item_id, field="item")

    refs_raw = raw.get("refs")
    if not isinstance(refs_raw, list):
        raise Problem("invalid_type", 5, ref=item_id, field="refs")
    if not refs_raw:
        raise Problem("missing_field", 5, ref=item_id, field="refs")
    refs: list[str] = []
    seen: set[str] = set()
    for ref in refs_raw:
        if not is_key(ref) or ref in seen:
            raise Problem("invalid_record_ref", 5, ref=item_id, field="refs")
        if ref not in member_set:
            raise Problem("ref_not_member", 5, ref=item_id, field="refs")
        seen.add(ref)
        refs.append(ref)
    refs_set = frozenset(refs)

    if kind == "pending":
        _parse_pending(
            {key: raw[key] for key in ("code", "reason", "causes") if key in raw},
            ref=item_id,
            field="item",
        )
        return _ItemSpec(
            item_id=item_id,
            kind=kind,
            refs=tuple(refs),
            primary=None,
            anchor=None,
            transaction=None,
            existing_group_id=None,
            existing_journal_id=None,
            offsets=(),
            amount_from=None,
            relation=None,
        )

    if "primary" not in raw:
        raise Problem("missing_field", 5, ref=item_id, field="primary")
    primary = raw.get("primary")
    if not is_key(primary):
        raise Problem("invalid_reference", 5, ref=item_id, field="primary")
    if primary not in refs_set:
        raise Problem("primary_not_member", 5, ref=item_id, field="primary")

    anchor: str | None = None
    transaction: _TxSpec | None = None
    existing_group_id: str | None = None
    existing_journal_id: str | None = None
    offsets: tuple[str, ...] = ()
    amount_from: _SourceRef | None = None
    relation: str | None = None
    net_offsets: tuple[_OffsetSpec, ...] = ()
    fees: tuple[_OffsetSpec, ...] = ()
    received_from: _SourceRef | None = None
    basis: _BasisSpec | None = None
    fee_destination: dict[str, str] | None = None
    fee_description: str | None = None
    fee_category_id: str = ""

    if kind in _NEW_LIKE:
        if "anchor" not in raw:
            raise Problem("missing_field", 5, ref=item_id, field="anchor")
        anchor_raw = raw.get("anchor")
        if not is_key(anchor_raw):
            raise Problem("invalid_reference", 5, ref=item_id, field="anchor")
        if anchor_raw not in member_set:
            raise Problem("unknown_record_ref", 5, ref=item_id, field="anchor")
        anchor = anchor_raw
        if "transaction" not in raw:
            raise Problem("missing_field", 5, ref=item_id, field="transaction")
        transaction = _parse_transaction(raw.get("transaction"))
        if transaction.amount_from.ref not in refs_set:
            raise Problem("unknown_record_ref", 5, ref=item_id, field="amount_from")
        if transaction.amount_from.ref != primary:
            raise Problem("amount_source_not_primary", 5, ref=item_id, field="amount_from")
        for source, field_name in (
            (transaction.date_from, "date_from"),
            (transaction.book_from, "book_from"),
            (transaction.foreign_from, "foreign_from"),
        ):
            if source is not None and source.ref not in refs_set:
                raise Problem("unknown_record_ref", 5, ref=item_id, field=field_name)
        if "basis" in raw:
            basis = _parse_basis(
                raw.get("basis"),
                item_id=item_id,
                allowed_semantics=_DIRECTION_BASIS_SEMANTICS,
            )
        if kind == "net":
            if "offsets" not in raw:
                raise Problem("missing_field", 5, ref=item_id, field="offsets")
            net_offsets = _parse_evidence_list(
                raw.get("offsets"),
                item_id=item_id,
                field="offsets",
                error_code="net_offset_invalid",
                refs_set=refs_set,
                primary=primary,
                allowed_semantics=_OFFSET_BASIS_SEMANTICS,
                allow_empty=False,
            )
        elif kind == "withdrawal":
            if "received_from" not in raw:
                raise Problem("missing_field", 5, ref=item_id, field="received_from")
            rr, rf = parse_source_ref(raw.get("received_from"), "received_from", _AMOUNT_FIELD_SET)
            if rr not in refs_set:
                raise Problem("unknown_record_ref", 5, ref=item_id, field="received_from")
            received_from = _SourceRef(rr, rf)
            if "fees" not in raw:
                raise Problem("missing_field", 5, ref=item_id, field="fees")
            fees = _parse_evidence_list(
                raw.get("fees"),
                item_id=item_id,
                field="fees",
                error_code="fee_items_invalid",
                refs_set=refs_set,
                primary=primary,
                allowed_semantics=_FEE_BASIS_SEMANTICS,
                allow_empty=True,
            )
            if "fee_destination" in raw:
                raw_destination = raw.get("fee_destination")
                if raw_destination not in (None, ""):
                    parsed_destination = _parse_account(raw_destination, "fee_destination")
                    if "type" in parsed_destination and parsed_destination["type"] != "expense":
                        raise Problem(
                            "invalid_fee_destination", 5, ref=item_id, field="fee_destination"
                        )
                    fee_destination = parsed_destination
            if "fee_description" in raw:
                raw_description = raw.get("fee_description")
                if not is_str(raw_description):
                    raise Problem("invalid_type", 5, ref=item_id, field="fee_description")
                if (
                    raw_description.strip() == ""
                    or len(raw_description) > _MAX_DESCRIPTION
                    or "\n" in raw_description
                    or "\r" in raw_description
                    or "\x00" in raw_description
                ):
                    raise Problem("invalid_description", 5, ref=item_id, field="fee_description")
                fee_description = raw_description
            if "fee_category_id" in raw:
                raw_fee_category = raw.get("fee_category_id")
                if not is_str(raw_fee_category):
                    raise Problem("invalid_type", 5, ref=item_id, field="fee_category_id")
                if raw_fee_category != "" and not is_id(raw_fee_category):
                    raise Problem(
                        "invalid_fee_category_id", 5, ref=item_id, field="fee_category_id"
                    )
                fee_category_id = raw_fee_category
    elif kind == "existing":
        if "existing_group_id" not in raw:
            raise Problem("missing_field", 5, ref=item_id, field="existing_group_id")
        group_raw = raw.get("existing_group_id")
        if not is_id(group_raw):
            raise Problem("invalid_existing_group_id", 5, ref=item_id, field="existing_group_id")
        existing_group_id = group_raw
        if "existing_journal_id" in raw:
            journal_raw = raw.get("existing_journal_id")
            if not is_id(journal_raw):
                raise Problem(
                    "invalid_existing_journal_id", 5, ref=item_id, field="existing_journal_id"
                )
            existing_journal_id = journal_raw
    elif kind == "write_off":
        offsets_raw = raw.get("offsets")
        if not isinstance(offsets_raw, list) or not offsets_raw:
            raise Problem("invalid_type", 5, ref=item_id, field="offsets")
        parsed_offsets: list[str] = []
        seen_offsets: set[str] = set()
        for target in offsets_raw:
            if not is_key(target) or target in seen_offsets:
                raise Problem("invalid_offsets", 5, ref=item_id, field="offsets")
            seen_offsets.add(target)
            parsed_offsets.append(target)
        offsets = tuple(parsed_offsets)
        if "amount_from" not in raw:
            raise Problem("missing_field", 5, ref=item_id, field="amount_from")
        amt = parse_source_ref(raw.get("amount_from"), "amount_from", _AMOUNT_FIELD_SET)
        if amt[0] not in refs_set:
            raise Problem("unknown_record_ref", 5, ref=item_id, field="amount_from")
        if amt[0] != primary:
            raise Problem("amount_source_not_primary", 5, ref=item_id, field="amount_from")
        amount_from = _SourceRef(*amt)
        if "relation" not in raw:
            raise Problem("missing_field", 5, ref=item_id, field="relation")
        relation_raw = raw.get("relation")
        if not is_str(relation_raw) or relation_raw not in _RELATIONS:
            raise Problem("invalid_relation", 5, ref=item_id, field="relation")
        relation = relation_raw

    return _ItemSpec(
        item_id=item_id,
        kind=kind,
        refs=tuple(refs),
        primary=primary,
        anchor=anchor,
        transaction=transaction,
        existing_group_id=existing_group_id,
        existing_journal_id=existing_journal_id,
        offsets=offsets,
        amount_from=amount_from,
        relation=relation,
        net_offsets=net_offsets,
        fees=fees,
        received_from=received_from,
        basis=basis,
        fee_destination=fee_destination,
        fee_description=fee_description,
        fee_category_id=fee_category_id,
    )


def _parse_event(event: Any, store: _RecordStore) -> tuple[str, tuple[_ItemSpec, ...], bool]:
    if not isinstance(event, dict):
        raise Problem("invalid_event", 5, field="event")
    for key in event:
        if not is_str(key) or key not in _EVENT_KEYS:
            raise Problem("unknown_field", 5, field="event")
    for required in ("decision_id", "members", "items", "links", "reason"):
        if required not in event:
            raise Problem("missing_field", 5, field=required)
    decision_id = event.get("decision_id")
    if not is_key(decision_id):
        raise Problem("invalid_decision_id", 5, field="decision_id")
    reason = event.get("reason")
    if not is_str(reason):
        raise Problem("invalid_type", 5, ref=decision_id, field="reason")
    if reason.strip() == "":
        raise Problem("missing_field", 5, ref=decision_id, field="reason")
    if len(reason) > _MAX_REASON or "\x00" in reason:
        raise Problem("invalid_reason", 5, ref=decision_id, field="reason")
    if "reason_code" in event:
        reason_code = event.get("reason_code")
        if (
            not is_str(reason_code)
            or reason_code == "other"
            or _PENDING_REASON_RE.fullmatch(reason_code) is None
        ):
            raise Problem("invalid_reason_code", 5, ref=decision_id, field="reason_code")
    if "links_complete" in event and type(event.get("links_complete")) is not bool:
        raise Problem("invalid_type", 5, ref=decision_id, field="links_complete")
    has_pending = "pending" in event
    if has_pending:
        pending_raw = event.get("pending")
        if not isinstance(pending_raw, dict):
            raise Problem("invalid_type", 5, ref=decision_id, field="pending")
        _parse_pending(pending_raw, ref=decision_id, field="pending")

    members = _parse_members(event.get("members"), decision_id)
    member_set = frozenset(members)
    _parse_links(event.get("links"), decision_id)
    items_raw = event.get("items")
    if not isinstance(items_raw, list):
        raise Problem("invalid_type", 5, ref=decision_id, field="items")
    if not items_raw:
        if has_pending:
            return decision_id, (), True
        raise Problem("empty_items", 5, ref=decision_id, field="items")

    parsed_items: list[_ItemSpec] = []
    item_ids: set[str] = set()
    for raw in items_raw:
        item = _parse_item(raw, decision_id=decision_id, member_set=member_set)
        if item.item_id in item_ids:
            raise Problem("duplicate_item_id", 5, ref=item.item_id, field="item_id")
        item_ids.add(item.item_id)
        parsed_items.append(item)
    items = tuple(parsed_items)
    by_item_id = {item.item_id: item for item in items}

    # Write-off offsets target a new or existing item, globally at most once.
    targeted: set[str] = set()
    for item in items:
        if item.kind != "write_off":
            continue
        for target in item.offsets:
            target_item = by_item_id.get(target)
            if target_item is None or target_item.kind not in {"new", "existing"}:
                raise Problem("write_off_target_invalid", 5, ref=item.item_id, field="offsets")
            if target in targeted:
                raise Problem("write_off_target_duplicate", 5, ref=item.item_id, field="offsets")
            targeted.add(target)

    owner: dict[str, str] = {}
    for item in items:
        for ref in item.refs:
            if ref in owner:
                raise Problem("duplicate_claim", 5, ref=item.item_id, field="refs")
            owner[ref] = item.item_id
    for member in members:
        if member not in owner:
            raise Problem("uncovered_record", 5, ref=member, field="members")

    seen_record_ids: set[str] = set()
    for member in members:
        row = store.row(member)
        record_id = row.get("record_id", "")
        if record_id in seen_record_ids:
            raise Problem("duplicate_record_id", 5, ref=member, field="record_id")
        seen_record_ids.add(record_id)
    return decision_id, items, False


# ---------------------------------------------------------------------------
# Proof validation
# ---------------------------------------------------------------------------


def _check_currency_amount_conflicts(
    ref: str, money: RecordMoney, field_name: str, pair: Any
) -> None:
    for other_field in AMOUNT_FIELDS:
        if other_field == field_name:
            continue
        other = money.pairs.get(other_field)
        if other is not None and other.currency == pair.currency and other.value != pair.value:
            raise Problem("amount_basis_conflict", 5, ref=ref, field=field_name)


_GENERIC_ACCOUNT_VALUES = frozenset({"", "/", "其他", "未知", "未知账户", "无", "-", "—", "N/A"})


def _specific_account_raw(row: dict[str, str]) -> str | None:
    value = row.get("account_raw", "").strip()
    if value in _GENERIC_ACCOUNT_VALUES:
        return None
    return value


def _platform_locator(row: dict[str, str]) -> str | None:
    method = row.get("method_raw", "").strip()
    if method in _GENERIC_METHOD_VALUES:
        return None
    if _TAIL_IDENTIFIER_RE.search(method) is not None:
        return method
    if any(token in method for token in _SPECIFIC_WALLET_TOKENS):
        return method
    return None


def _record_identity(store: _RecordStore, ref: str) -> tuple[str, ...] | None:
    row = store.row(ref)
    account = _specific_account_raw(row)
    if account is not None:
        return ("account", account)
    source = row.get("source", "").strip()
    file_id = row.get("file_id", "").strip()
    if source in _GENERIC_ACCOUNT_VALUES or file_id in _GENERIC_ACCOUNT_VALUES:
        return None
    if source in _SINGLE_ACCOUNT_BANK_SOURCES:
        return ("bank", source, file_id)
    if source in _PLATFORM_SOURCES:
        locator = _platform_locator(row)
        if locator is None:
            return None
        return ("platform", source, file_id, locator)
    return None


def _require_same_account(
    store: _RecordStore,
    primary_ref: str,
    other_ref: str,
    *,
    mismatch_code: str,
    unproven_code: str,
    error_ref: str,
) -> None:
    primary_row = store.row(primary_ref)
    other_row = store.row(other_ref)
    raw_account_primary = primary_row.get("account_raw", "").strip()
    raw_account_other = other_row.get("account_raw", "").strip()
    if (
        raw_account_primary != ""
        and raw_account_other != ""
        and raw_account_primary != raw_account_other
    ):
        raise Problem(mismatch_code, 5, ref=error_ref, field="account_raw")
    raw_method_primary = primary_row.get("method_raw", "").strip()
    raw_method_other = other_row.get("method_raw", "").strip()
    if (
        raw_method_primary != ""
        and raw_method_other != ""
        and raw_method_primary != raw_method_other
    ):
        raise Problem(mismatch_code, 5, ref=error_ref, field="account_raw")

    account_primary = _specific_account_raw(primary_row)
    account_other = _specific_account_raw(other_row)
    if account_primary is not None and account_primary == account_other:
        return

    source = primary_row.get("source", "").strip()
    file_primary = primary_row.get("file_id", "").strip()
    file_other = other_row.get("file_id", "").strip()
    same_file = (
        source == other_row.get("source", "").strip()
        and file_primary not in _GENERIC_ACCOUNT_VALUES
        and file_primary == file_other
    )
    if same_file and source in _SINGLE_ACCOUNT_BANK_SOURCES:
        return
    if same_file and source in _PLATFORM_SOURCES:
        if account_primary is not None or account_other is not None:
            raise Problem(unproven_code, 6, ref=other_ref, field="account_raw")
        locator_primary = _platform_locator(primary_row)
        locator_other = _platform_locator(other_row)
        if locator_primary is not None and locator_primary == locator_other:
            return
    raise Problem(unproven_code, 6, ref=other_ref, field="account_raw")


def _require_distinct_received_identity(
    store: _RecordStore, primary_ref: str, received_ref: str, error_ref: str
) -> None:
    primary_identity = _record_identity(store, primary_ref)
    if primary_identity is None:
        raise Problem("fee_unproven", 6, ref=primary_ref, field="account_raw")
    received_identity = _record_identity(store, received_ref)
    if received_identity is None:
        raise Problem("fee_unproven", 6, ref=received_ref, field="account_raw")
    if primary_identity == received_identity:
        raise Problem("fee_conservation_mismatch", 5, ref=error_ref, field="account_raw")


def _check_money_consistency(ref: str, money: RecordMoney) -> None:
    seen: dict[str, tuple[str, Decimal]] = {}
    for field_name in AMOUNT_FIELDS:
        pair = money.pairs.get(field_name)
        if pair is None:
            continue
        previous = seen.get(pair.currency)
        if previous is not None and previous[1] != pair.value:
            raise Problem("amount_basis_conflict", 5, ref=ref, field=field_name)
        seen[pair.currency] = (field_name, pair.value)


def _resolve_selected(
    ref: str,
    money: RecordMoney,
    source: _SourceRef,
    decision_field: str,
    *,
    missing_code: str = "amount_unproven",
) -> Any:
    pair = money.pairs.get(source.field)
    if pair is None:
        raise Problem(missing_code, 6, ref=ref, field=decision_field)
    _check_currency_amount_conflicts(ref, money, source.field, pair)
    if pair.value == 0:
        raise Problem("amount_not_positive", 6, ref=ref, field=source.field)
    return pair


def _basis_semantic_ok(semantic: str, field: str, value: str) -> bool:
    if semantic == "refund":
        return field == "status_raw" and (
            value in {"退款成功", "已全额退款", "对方已退还", "已退回"}
            or value.startswith("已退款")
        )
    if semantic == "reversal":
        return field == "status_raw" and value in {
            "已撤销",
            "冲正",
            "已冲正",
            "交易撤销",
            "撤销",
        }
    if semantic == "cancellation":
        return field == "status_raw" and value in {
            "交易关闭",
            "已取消",
            "已关闭",
            "取消",
        }
    if semantic == "fee":
        return field in _DIRECTION_BASIS_FIELDS and value in _FEE_VALUES
    if semantic == "fund_income":
        return field in {"status_raw", "item_raw", "kind_raw", "category_raw"} and any(
            marker in value for marker in ("收益", "利息", "分红")
        )
    if semantic == "fund_internal":
        return field in _DIRECTION_BASIS_FIELDS and any(
            marker in value
            for marker in (
                "余额宝",
                "零钱通",
                "理财",
                "基金",
                "转入",
                "转出",
                "内部",
                "转存",
                "赎回",
                "申购",
                "定投",
            )
        )
    if semantic == "credit_repayment":
        return field in _DIRECTION_BASIS_FIELDS and any(
            marker in value for marker in ("还款", "信用卡", "花呗", "白条", "信贷", "借呗")
        )
    if semantic == "wallet_transfer":
        return field in _DIRECTION_BASIS_FIELDS and any(
            marker in value for marker in ("零钱", "钱包", "余额", "充值", "提现")
        )
    return False


def _verify_basis(
    ref: str,
    basis: _BasisSpec,
    store: _RecordStore,
    *,
    tx_type: str | None = None,
) -> None:
    raw = store.row(ref).get(basis.field, "")
    if raw == "":
        raise Problem("basis_unproven", 6, ref=ref, field=basis.field)
    if raw != basis.equals:
        raise Problem("basis_mismatch", 5, ref=ref, field=basis.field)
    if not _basis_semantic_ok(basis.semantic, basis.field, raw):
        raise Problem("basis_semantic_invalid", 5, ref=ref, field="basis")
    if tx_type is not None:
        allowed_types = _BASIS_TYPE_RULES.get(basis.semantic)
        if allowed_types is None or tx_type not in allowed_types:
            raise Problem("basis_semantic_invalid", 5, ref=ref, field="basis")


def _is_context_like(money: RecordMoney, direction: str) -> bool:
    if direction in EXPLICIT_DIRECTIONS:
        return False
    if not money.pairs:
        return True
    return all(pair.value == 0 for pair in money.pairs.values())


def _same_event_day(primary_ref: str, member_ref: str, store: _RecordStore) -> None:
    primary_day = record_day_for_same_event(store.row(primary_ref), primary_ref)
    member_day = record_day_for_same_event(store.row(member_ref), member_ref)
    if primary_day != member_day:
        raise Problem("same_event_date_conflict", 5, ref=member_ref, field="occurred_at")


def _check_new_member(
    member_ref: str,
    *,
    store: _RecordStore,
    primary_ref: str,
    primary_direction: str,
    tx_type: str,
    main_currency: str,
    main_value: Decimal,
    foreign_currency: str | None,
    foreign_value: Decimal | None,
) -> None:
    member_dir = store.direction(member_ref)
    member_money = store.money(member_ref)
    _check_money_consistency(member_ref, member_money)
    declared = {main_currency}
    if foreign_currency is not None:
        declared.add(foreign_currency)

    if _is_context_like(member_money, member_dir):
        _same_event_day(primary_ref, member_ref, store)
        return

    if tx_type == "transfer" and member_dir == "in":
        matched = False
        for currency in member_money.currencies():
            pair = member_money.canonical_for(currency)
            assert pair is not None
            if currency == main_currency:
                if pair.value != main_value:
                    raise Problem(
                        "transfer_side_amount_conflict", 5, ref=member_ref, field="amount"
                    )
                matched = True
            elif foreign_currency is not None and currency == foreign_currency:
                assert foreign_value is not None
                if pair.value != foreign_value:
                    raise Problem(
                        "transfer_side_amount_conflict", 5, ref=member_ref, field="amount"
                    )
                matched = True
        if not matched and not member_money.pairs:
            _same_event_day(primary_ref, member_ref, store)
            raise Problem("transfer_side_amount_unproven", 6, ref=member_ref, field="amount")
        _same_event_day(primary_ref, member_ref, store)
        for currency in member_money.currencies():
            if currency not in declared:
                raise Problem("same_event_currency_undeclared", 6, ref=member_ref, field="amount")
        if not matched:
            raise Problem("transfer_side_amount_unproven", 6, ref=member_ref, field="amount")
        return

    if member_dir in EXPLICIT_DIRECTIONS and member_dir != primary_direction:
        raise Problem("same_event_direction_conflict", 5, ref=member_ref, field="direction")
    if not member_money.pairs:
        _same_event_day(primary_ref, member_ref, store)
        for currency in member_money.currencies():
            if currency not in declared:
                raise Problem("same_event_currency_undeclared", 6, ref=member_ref, field="amount")
        raise Problem("same_event_amount_unproven", 6, ref=member_ref, field="amount")

    sides: dict[str, Decimal] = {main_currency: main_value}
    if tx_type != "transfer" and foreign_currency is not None and foreign_value is not None:
        sides[foreign_currency] = foreign_value
    matched = False
    for currency in member_money.currencies():
        pair = member_money.canonical_for(currency)
        assert pair is not None
        expected = sides.get(currency)
        if expected is not None:
            if pair.value != expected:
                raise Problem("same_event_amount_conflict", 5, ref=member_ref, field="amount")
            matched = True
    _same_event_day(primary_ref, member_ref, store)
    for currency in member_money.currencies():
        if currency not in declared:
            raise Problem("same_event_currency_undeclared", 6, ref=member_ref, field="amount")
    if not matched:
        raise Problem("same_event_amount_unproven", 6, ref=member_ref, field="amount")


def _resolve_net_value(
    item: _ItemSpec,
    store: _RecordStore,
    primary_ref: str,
    primary_direction: str,
    main_pair: Any,
) -> Decimal:
    values: list[Decimal] = []
    for offset in item.net_offsets:
        ref = offset.ref
        raw_direction = store.direction(ref)
        if raw_direction not in EXPLICIT_DIRECTIONS:
            raise Problem("direction_unproven", 6, ref=ref, field="direction")
        if raw_direction == primary_direction:
            raise Problem("net_offset_invalid", 5, ref=ref, field="offsets")
        money = store.money(ref)
        pair = money.pairs.get(offset.amount_from.field)
        if pair is None:
            raise Problem("net_offset_invalid", 5, ref=ref, field="offsets")
        _check_currency_amount_conflicts(ref, money, offset.amount_from.field, pair)
        if pair.currency != main_pair.currency or pair.value == 0:
            raise Problem("net_offset_invalid", 5, ref=ref, field="offsets")
        for currency in money.currencies():
            if currency != main_pair.currency:
                raise Problem("net_offset_invalid", 5, ref=ref, field="offsets")
        _require_same_account(
            store,
            primary_ref,
            ref,
            mismatch_code="net_account_mismatch",
            unproven_code="net_account_unproven",
            error_ref=ref,
        )
        _verify_basis(ref, offset.basis, store)
        _same_event_day(primary_ref, ref, store)
        values.append(pair.value)
    total = _sum_decimals(values)
    if total > main_pair.value:
        raise Problem("net_over_refund", 5, ref=item.item_id, field="offsets")
    return _sub_decimals(main_pair.value, total)


def _resolve_tx_times(tx: _TxSpec, store: _RecordStore) -> tuple[str, str, bool]:
    if tx.date_from.field != "occurred_at":
        raise Problem("date_basis_unsupported", 6, field="date_from")
    date_row = store.row(tx.date_from.ref)
    date_text, date_padded = format_time(
        date_row, tx.date_from.ref, "occurred_at", "time_precision", book=False
    )
    book_text = ""
    book_padded = False
    if tx.book_from is not None:
        book_row = store.row(tx.book_from.ref)
        book_text, book_padded = format_time(
            book_row, tx.book_from.ref, "booked_at", "book_precision", book=True
        )
    return date_text, book_text, date_padded or book_padded


def _transaction_base(
    item: _ItemSpec,
    tx: _TxSpec,
    decision_id: str,
    record_ids: list[str],
    *,
    date_text: str,
    book_text: str,
    time_padded: bool,
) -> dict[str, Any]:
    return {
        "decision_id": decision_id,
        "record_ids": record_ids,
        "external_id": "",
        "identity_scope": "batch_only",
        "type": tx.type,
        "source": dict(tx.source),
        "destination": dict(tx.destination),
        "date": date_text,
        "book_date": book_text,
        "time_padded": time_padded,
        "amount": "",
        "currency_code": "",
        "foreign_amount": "",
        "foreign_currency_code": "",
        "description": tx.description,
        "category_id": tx.category_id,
        "budget_id": tx.budget_id,
        "tags": list(tx.tags),
        "notes": tx.notes,
        "_item_id": item.item_id,
        "_part": "",
    }


def _validate_new_like(
    item: _ItemSpec, store: _RecordStore, decision_id: str
) -> tuple[_NewResult, ...]:
    tx = item.transaction
    assert tx is not None and item.primary is not None
    primary_ref = item.primary
    if item.kind == "withdrawal" and tx.type not in {"transfer", "withdrawal"}:
        raise Problem("fee_proof_invalid", 5, ref=item.item_id, field="type")
    expected_direction = {"withdrawal": "out", "deposit": "in", "transfer": "out"}[tx.type]
    raw_primary_direction = store.direction(primary_ref)
    if raw_primary_direction in EXPLICIT_DIRECTIONS:
        if raw_primary_direction != expected_direction:
            raise Problem("direction_conflict", 5, ref=primary_ref, field="direction")
        primary_direction = raw_primary_direction
        if item.basis is not None:
            _verify_basis(primary_ref, item.basis, store, tx_type=tx.type)
    else:
        if item.basis is None:
            raise Problem("direction_unproven", 6, ref=primary_ref, field="direction")
        _verify_basis(primary_ref, item.basis, store, tx_type=tx.type)
        primary_direction = expected_direction

    primary_money = store.money(primary_ref)
    main_pair = _resolve_selected(primary_ref, primary_money, tx.amount_from, "amount_from")

    foreign_pair = None
    if tx.foreign_from is not None:
        foreign_ref = tx.foreign_from.ref
        foreign_dir = store.direction(foreign_ref)
        if foreign_ref != primary_ref:
            if tx.type == "transfer":
                if foreign_dir != "in":
                    raise Problem(
                        "foreign_from_invalid_role", 5, ref=item.item_id, field="foreign_from"
                    )
            else:
                preview = store.money(foreign_ref)
                if _is_context_like(preview, foreign_dir):
                    raise Problem(
                        "foreign_from_invalid_role", 5, ref=item.item_id, field="foreign_from"
                    )
        foreign_money = store.money(foreign_ref)
        foreign_pair = _resolve_selected(
            foreign_ref, foreign_money, tx.foreign_from, "foreign_from"
        )
        if foreign_pair.currency == main_pair.currency:
            raise Problem(
                "foreign_currency_not_distinct", 5, ref=item.item_id, field="foreign_from"
            )

    primary_currencies = primary_money.currencies()
    if len(primary_currencies) > 1:
        if len(primary_currencies) > 2 or foreign_pair is None:
            raise Problem("primary_currency_unexplained", 6, ref=primary_ref, field="foreign_from")
        declared_currencies = {main_pair.currency, foreign_pair.currency}
        if declared_currencies != set(primary_currencies):
            raise Problem("primary_currency_unexplained", 6, ref=primary_ref, field="foreign_from")
        for currency in primary_currencies:
            expected = primary_money.canonical_for(currency)
            assert expected is not None
            chosen = main_pair if currency == main_pair.currency else foreign_pair
            if chosen.value != expected.value:
                raise Problem(
                    "primary_currency_unexplained", 6, ref=primary_ref, field="foreign_from"
                )

    record_ids = sorted(store.row(ref)["record_id"] for ref in item.refs)

    handled: set[str] = set()
    if item.kind == "net":
        handled = {offset.ref for offset in item.net_offsets}
    elif item.kind == "withdrawal":
        handled = {fee.ref for fee in item.fees}
        assert item.received_from is not None
        handled.add(item.received_from.ref)
    if tx.foreign_from is not None and tx.foreign_from.ref in handled:
        code = "fee_items_invalid" if item.kind == "withdrawal" else "net_offset_invalid"
        raise Problem(code, 5, ref=item.item_id, field="foreign_from")

    foreign_currency = foreign_pair.currency if foreign_pair is not None else None
    foreign_value = foreign_pair.value if foreign_pair is not None else None
    for ref in item.refs:
        if ref == primary_ref or ref in handled:
            continue
        _check_new_member(
            ref,
            store=store,
            primary_ref=primary_ref,
            primary_direction=primary_direction,
            tx_type=tx.type,
            main_currency=main_pair.currency,
            main_value=main_pair.value,
            foreign_currency=foreign_currency,
            foreign_value=foreign_value,
        )

    foreign_amount_text = foreign_pair.amount if foreign_pair is not None else ""
    foreign_currency_text = foreign_pair.currency if foreign_pair is not None else ""

    if item.kind == "new":
        date_text, book_text, time_padded = _resolve_tx_times(tx, store)
        transaction = _transaction_base(
            item,
            tx,
            decision_id,
            record_ids,
            date_text=date_text,
            book_text=book_text,
            time_padded=time_padded,
        )
        transaction["amount"] = main_pair.amount
        transaction["currency_code"] = main_pair.currency
        transaction["foreign_amount"] = foreign_amount_text
        transaction["foreign_currency_code"] = foreign_currency_text
        return (
            _NewResult(
                item_id=item.item_id,
                part="",
                transaction=transaction,
                main_value=main_pair.value,
                main_currency=main_pair.currency,
                main_direction=primary_direction,
                emit=True,
                plain_for_write_off=True,
            ),
        )

    if item.kind == "net":
        net_value = _resolve_net_value(item, store, primary_ref, primary_direction, main_pair)
        date_text, book_text, time_padded = _resolve_tx_times(tx, store)
        transaction = _transaction_base(
            item,
            tx,
            decision_id,
            record_ids,
            date_text=date_text,
            book_text=book_text,
            time_padded=time_padded,
        )
        transaction["amount"] = _decimal_text(net_value)
        transaction["currency_code"] = main_pair.currency
        transaction["foreign_amount"] = foreign_amount_text
        transaction["foreign_currency_code"] = foreign_currency_text
        if net_value == 0:
            transaction["amount"] = "0"
        return (
            _NewResult(
                item_id=item.item_id,
                part="",
                transaction=transaction,
                main_value=net_value,
                main_currency=main_pair.currency,
                main_direction=primary_direction,
                emit=net_value > 0,
                plain_for_write_off=False,
            ),
        )

    # withdrawal: gross primary out, received in, explicit fees out.
    assert item.received_from is not None
    rref = item.received_from.ref
    if rref == primary_ref:
        raise Problem("fee_unproven", 6, ref=item.item_id, field="received_from")
    rdir = store.direction(rref)
    if rdir not in EXPLICIT_DIRECTIONS:
        raise Problem("fee_unproven", 6, ref=rref, field="direction")
    if rdir != "in":
        raise Problem("fee_conservation_mismatch", 5, ref=item.item_id, field="received_from")
    rmoney = store.money(rref)
    rpair = rmoney.pairs.get(item.received_from.field)
    if rpair is None:
        raise Problem("fee_unproven", 6, ref=rref, field="received_from")
    _check_currency_amount_conflicts(rref, rmoney, item.received_from.field, rpair)
    if rpair.value == 0:
        raise Problem("fee_unproven", 6, ref=rref, field="received_from")
    declared = {main_pair.currency}
    if foreign_pair is not None:
        declared.add(foreign_pair.currency)
    if rpair.currency != main_pair.currency:
        raise Problem("fee_conservation_mismatch", 5, ref=item.item_id, field="received_from")
    for currency in rmoney.currencies():
        if currency not in declared:
            raise Problem("same_event_currency_undeclared", 6, ref=rref, field="amount")
    _require_distinct_received_identity(store, primary_ref, rref, item.item_id)
    _same_event_day(primary_ref, rref, store)

    fee_pairs: list[Any] = []
    for fee in item.fees:
        fref = fee.ref
        fdir = store.direction(fref)
        if fdir not in EXPLICIT_DIRECTIONS:
            raise Problem("fee_unproven", 6, ref=fref, field="direction")
        if fdir != "out":
            raise Problem("fee_conservation_mismatch", 5, ref=item.item_id, field="fees")
        fmoney = store.money(fref)
        fpair = fmoney.pairs.get(fee.amount_from.field)
        if fpair is None:
            raise Problem("fee_unproven", 6, ref=fref, field="fees")
        _check_currency_amount_conflicts(fref, fmoney, fee.amount_from.field, fpair)
        if fpair.value == 0:
            raise Problem("fee_unproven", 6, ref=fref, field="fees")
        if fpair.currency != main_pair.currency:
            raise Problem("fee_conservation_mismatch", 5, ref=item.item_id, field="fees")
        for currency in fmoney.currencies():
            if currency not in declared:
                raise Problem("same_event_currency_undeclared", 6, ref=fref, field="amount")
        _require_same_account(
            store,
            primary_ref,
            fref,
            mismatch_code="fee_account_mismatch",
            unproven_code="fee_unproven",
            error_ref=item.item_id,
        )
        _verify_basis(fref, fee.basis, store)
        _same_event_day(primary_ref, fref, store)
        fee_pairs.append((fpair, fref))

    if fee_pairs:
        total_fees = _sum_decimals([pair[0].value for pair in fee_pairs])
        difference = _sub_decimals(main_pair.value, rpair.value)
        if main_pair.value <= rpair.value or total_fees != difference:
            raise Problem("fee_conservation_mismatch", 5, ref=item.item_id, field="fees")
    elif main_pair.value != rpair.value:
        raise Problem("fee_not_declared", 6, ref=item.item_id, field="fees")
    if fee_pairs:
        if item.fee_destination is None:
            raise Problem("account_unmapped", 6, ref=item.item_id, field="fee_destination")
        if item.fee_destination == tx.source or (
            tx.type == "transfer" and item.fee_destination == tx.destination
        ):
            raise Problem("fee_destination_invalid", 5, ref=item.item_id, field="fee_destination")

    results: list[_NewResult] = []
    multi = bool(fee_pairs)
    date_text, book_text, time_padded = _resolve_tx_times(tx, store)
    main_tx = _transaction_base(
        item,
        tx,
        decision_id,
        record_ids,
        date_text=date_text,
        book_text=book_text,
        time_padded=time_padded,
    )
    main_tx["amount"] = rpair.amount
    main_tx["currency_code"] = main_pair.currency
    main_tx["foreign_amount"] = foreign_amount_text
    main_tx["foreign_currency_code"] = foreign_currency_text
    main_tx["_part"] = "main" if multi else ""
    results.append(
        _NewResult(
            item_id=item.item_id,
            part=main_tx["_part"],
            transaction=main_tx,
            main_value=main_pair.value,
            main_currency=main_pair.currency,
            main_direction=primary_direction,
            emit=True,
            plain_for_write_off=False,
        )
    )
    for index, (fpair, fref) in enumerate(fee_pairs):
        part = "fee" if index == 0 else f"fee{index + 1}"
        if item.fee_description is not None:
            fee_desc = item.fee_description
        else:
            raw_desc = store.row(fref).get("item_raw", "")
            if (
                raw_desc.strip() == ""
                or len(raw_desc) > _MAX_DESCRIPTION
                or "\n" in raw_desc
                or "\r" in raw_desc
                or "\x00" in raw_desc
            ):
                raise Problem(
                    "fee_description_unproven", 6, ref=item.item_id, field="fee_description"
                )
            fee_desc = raw_desc
        assert item.fee_destination is not None
        fee_tx = _transaction_base(
            item,
            tx,
            decision_id,
            record_ids,
            date_text=date_text,
            book_text=book_text,
            time_padded=time_padded,
        )
        fee_tx["type"] = "withdrawal"
        fee_tx["source"] = dict(tx.source)
        fee_tx["destination"] = dict(item.fee_destination)
        fee_tx["description"] = fee_desc
        fee_tx["category_id"] = item.fee_category_id
        fee_tx["budget_id"] = ""
        fee_tx["tags"] = list(tx.tags)
        fee_tx["notes"] = ""
        fee_tx["amount"] = fpair.amount
        fee_tx["currency_code"] = main_pair.currency
        fee_tx["foreign_amount"] = ""
        fee_tx["foreign_currency_code"] = ""
        fee_tx["_part"] = part
        results.append(
            _NewResult(
                item_id=item.item_id,
                part=part,
                transaction=fee_tx,
                main_value=fpair.value,
                main_currency=main_pair.currency,
                main_direction="out",
                emit=True,
                plain_for_write_off=False,
            )
        )
    return tuple(results)


def _validate_write_off_refs(
    item: _ItemSpec,
    store: _RecordStore,
    primary_ref: str,
    primary_direction: str,
    main_currency: str,
    main_value: Decimal,
) -> None:
    for ref in item.refs:
        if ref == primary_ref:
            continue
        member_dir = store.direction(ref)
        member_money = store.money(ref)
        _check_money_consistency(ref, member_money)
        if _is_context_like(member_money, member_dir):
            _same_event_day(primary_ref, ref, store)
            continue
        if member_dir in EXPLICIT_DIRECTIONS and member_dir != primary_direction:
            raise Problem("same_event_direction_conflict", 5, ref=ref, field="direction")
        matched = False
        if not member_money.pairs:
            _same_event_day(primary_ref, ref, store)
            raise Problem("same_event_amount_unproven", 6, ref=ref, field="amount")
        for currency in member_money.currencies():
            pair = member_money.canonical_for(currency)
            assert pair is not None
            if currency == main_currency:
                if pair.value != main_value:
                    raise Problem("same_event_amount_conflict", 5, ref=ref, field="amount")
                matched = True
        _same_event_day(primary_ref, ref, store)
        for currency in member_money.currencies():
            if currency != main_currency:
                raise Problem("same_event_currency_undeclared", 6, ref=ref, field="amount")
        if not matched:
            raise Problem("same_event_amount_unproven", 6, ref=ref, field="amount")


def _existing_target_side(target: _ItemSpec, store: _RecordStore) -> tuple[Decimal, str, str]:
    assert target.primary is not None
    direction = store.direction(target.primary)
    if direction not in EXPLICIT_DIRECTIONS:
        raise Problem("write_off_target_unproven", 6, ref=target.item_id, field="offsets")
    money = store.money(target.primary)
    _check_money_consistency(target.primary, money)
    currencies = money.currencies()
    if len(currencies) != 1:
        raise Problem("write_off_target_unproven", 6, ref=target.item_id, field="offsets")
    currency = currencies[0]
    pair = money.canonical_for(currency)
    assert pair is not None
    return pair.value, currency, direction


def _validate_write_off(
    item: _ItemSpec,
    items_by_id: dict[str, _ItemSpec],
    store: _RecordStore,
    new_results: dict[str, tuple[_NewResult, ...]],
) -> set[str]:
    assert item.primary is not None and item.amount_from is not None and item.relation is not None
    primary_ref = item.primary
    if item.relation == "opposite" and len(item.offsets) != 1:
        raise Problem("write_off_target_invalid", 5, ref=item.item_id, field="offsets")
    primary_direction = store.direction(primary_ref)
    if primary_direction not in EXPLICIT_DIRECTIONS:
        raise Problem("write_off_direction_unproven", 6, ref=item.item_id, field="direction")
    primary_money = store.money(primary_ref)
    main_pair = _resolve_selected(primary_ref, primary_money, item.amount_from, "amount_from")
    _validate_write_off_refs(
        item, store, primary_ref, primary_direction, main_pair.currency, main_pair.value
    )

    targets: list[tuple[str, Decimal, str, str, str]] = []
    for target_id in item.offsets:
        target_item = items_by_id[target_id]
        if target_item.kind == "new":
            outcome = new_results.get(target_id)
            if outcome is None:
                return set()
            result = outcome[0]
            if not result.plain_for_write_off:
                raise Problem("write_off_target_unproven", 6, ref=item.item_id, field="offsets")
            targets.append(
                (
                    target_id,
                    result.main_value,
                    result.main_currency,
                    result.main_direction,
                    target_item.kind,
                )
            )
        else:
            if item.relation == "opposite":
                raise Problem("write_off_target_invalid", 5, ref=item.item_id, field="offsets")
            value, currency, direction = _existing_target_side(target_item, store)
            targets.append((target_id, value, currency, direction, target_item.kind))

    currencies = {target[2] for target in targets}
    directions = {target[3] for target in targets}
    if len(currencies) != 1:
        raise Problem("write_off_currency_mismatch", 5, ref=item.item_id, field="offsets")
    if len(directions) != 1:
        raise Problem("write_off_direction_conflict", 5, ref=item.item_id, field="offsets")
    target_currency = next(iter(currencies))
    target_direction = next(iter(directions))
    if main_pair.currency != target_currency:
        raise Problem("write_off_currency_mismatch", 5, ref=item.item_id, field="amount_from")
    expected = (
        target_direction
        if item.relation == "same"
        else ("in" if target_direction == "out" else "out")
    )
    if primary_direction != expected:
        raise Problem("write_off_direction_conflict", 5, ref=item.item_id, field="relation")
    total = _sum_decimals([target[1] for target in targets])
    if main_pair.value != total:
        raise Problem("write_off_amount_mismatch", 5, ref=item.item_id, field="amount_from")
    if item.relation == "opposite":
        target_item = items_by_id[item.offsets[0]]
        assert target_item.primary is not None
        _require_same_account(
            store,
            target_item.primary,
            primary_ref,
            mismatch_code="write_off_account_mismatch",
            unproven_code="write_off_account_unproven",
            error_ref=item.item_id,
        )
        return {targets[0][0]}
    return set()


def _validate_no_movement(item: _ItemSpec, store: _RecordStore) -> None:
    for ref in item.refs:
        row = store.row(ref)
        direction = store.direction(ref)
        money = store.money(ref)
        if any(pair.value > 0 for pair in money.pairs.values()):
            raise Problem("no_movement_counter_evidence", 5, ref=item.item_id, field="refs")
        if money.pairs:
            # Explicit zero amount (all parsed pairs are zero).
            continue
        if row.get("status_raw", "").strip() in CLOSED_STATUSES and (
            direction not in EXPLICIT_DIRECTIONS
        ):
            # Narrow reliable non-occurrence exception: closed/cancelled with no
            # money pairs and no explicit direction, and no counter-evidence.
            continue
        raise Problem("no_movement_unproven", 6, ref=item.item_id, field="refs")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def resolve_event(
    event: dict[str, Any], records_by_ref: dict[str, dict[str, str]]
) -> list[dict[str, Any]]:
    """Validate one /2 economic event and project its emitting items."""
    store = _RecordStore(records_by_ref)
    decision_id, items, no_items_pending = _parse_event(event, store)
    if no_items_pending:
        return []

    errors = _Errors(five=[], six=[])
    new_results: dict[str, tuple[_NewResult, ...]] = {}
    for item in items:
        if item.kind not in _NEW_LIKE:
            continue
        try:
            new_results[item.item_id] = _validate_new_like(item, store, decision_id)
        except Problem as problem:
            errors.add(problem)
    for item in items:
        if item.kind != "no_movement":
            continue
        try:
            _validate_no_movement(item, store)
        except Problem as problem:
            errors.add(problem)
    by_item_id = {item.item_id: item for item in items}
    cancelled: set[str] = set()
    for item in items:
        if item.kind != "write_off":
            continue
        try:
            cancelled |= _validate_write_off(item, by_item_id, store, new_results)
        except Problem as problem:
            errors.add(problem)
    errors.raise_first()

    output: list[dict[str, Any]] = []
    for item in items:
        if item.kind not in _NEW_LIKE or item.item_id in cancelled:
            continue
        for result in new_results[item.item_id]:
            if result.emit:
                output.append(result.transaction)
    return output
