"""Offline ledger snapshot /2 validation and per-item ledger check binding.

This module owns:

* :func:`validate_ledger` -- strict validation of the /2 offline snapshot and
  backward-compatible acceptance of legacy /1 snapshots (no ``schema`` key);
* :func:`check_item` -- bind one enriched normalized event item to its ledger
  check and return a normalized proof;
* :func:`check_batch` -- bind all normalized events globally, enforce global
  journal/group/evidence uniqueness, and omit proof-pending (missing-check)
  items; and
* :func:`project_ledger_v1` -- the single entry point projecting either
  snapshot version to the /1-shaped dictionary accepted by ``firefly.render``.

No function here talks to a real ledger, network or filesystem.  Catalog,
currency, target-version and error semantics are reused from
:func:`firefly.validate_ledger`; legacy /1 snapshots never have missing fields
fabricated, and existing ledger verification is not constrained by the import
CSV's new-transaction capabilities.

Error classes follow the frozen /2 contract:

* configuration/catalog errors use :class:`Problem` exit code 2 (or 6 for an
  unsupported catalog precision inherited from firefly);
* hard check/binding/duplicate/contradiction errors use exit code 5;
* an existing item with multiple journals and no explicit
  ``existing_journal_id`` is an ambiguous matched side (exit 6); and
* a missing check is proof-pending: :func:`check_item` raises exit 6, while
  :func:`check_batch` omits the item from its proof map.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from . import firefly
from .models import Problem, canonical

LEDGER_SCHEMA_V2 = "t2f-ledger/2"

_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")

_TX_TYPES = frozenset({"withdrawal", "deposit", "transfer"})
_DIRECTIONS = frozenset({"in", "out"})
_PRECISIONS = frozenset({"day", "second"})
_RESULTS = frozenset({"not_found", "matched", "asset_reviewed"})
_ITEM_KINDS = frozenset(
    {
        "new",
        "existing",
        "net",
        "withdrawal",
        "write_off",
        "no_movement",
        "pending",
        "equivalent_set",
        "reconciliation_only",
    }
)
_ITEM_KINDS_WITH_CHECK = frozenset(
    {
        "new",
        "existing",
        "net",
        "withdrawal",
        "equivalent_set",
        "reconciliation_only",
    }
)
_ASSET_REVIEWED_POLICY = "aggregate_fund_income"

_BASE_CHECK_KEYS = frozenset(
    {"check_id", "decision_id", "item_id", "record_ids", "checked_at", "scope", "result"}
)
_MATCHED_CHECK_KEYS = frozenset({"group_id", "journals"})
_ASSET_REVIEWED_CHECK_KEYS = frozenset({"asset_account_id", "policy"})
_JOURNAL_KEYS = frozenset({"journal_id", "type", "date", "precision", "sides"})
_BASE_SIDE_KEYS = frozenset({"account_id", "direction", "amount", "currency_code"})
_FOREIGN_SIDE_KEYS = frozenset({"foreign_amount", "foreign_currency_code"})

_MAX_CHECKED_AT = 64
_MAX_SCOPE = 2000
_MAX_AMOUNT_TEXT = 100
_MAX_ITEM_ID = 128


@dataclass(frozen=True)
class _Side:
    account_id: str
    direction: str
    amount: str
    currency_code: str
    foreign_amount: str | None
    foreign_currency_code: str | None

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "account_id": self.account_id,
            "direction": self.direction,
            "amount": self.amount,
            "currency_code": self.currency_code,
        }
        if self.foreign_amount is not None:
            value["foreign_amount"] = self.foreign_amount
            value["foreign_currency_code"] = self.foreign_currency_code
        return value


@dataclass(frozen=True)
class _Journal:
    journal_id: str
    type: str
    date: str
    precision: str
    sides: tuple[_Side, ...]

    def as_proof_dict(self) -> dict[str, Any]:
        ordered_sides = sorted(
            self.sides,
            key=lambda side: (
                side.account_id,
                side.direction,
                side.currency_code,
                side.amount,
            ),
        )
        return {
            "journal_id": self.journal_id,
            "type": self.type,
            "date": self.date,
            "precision": self.precision,
            "sides": [side.as_dict() for side in ordered_sides],
        }


@dataclass(frozen=True)
class _Check:
    check_id: str
    decision_id: str
    item_id: str
    record_ids: tuple[str, ...]
    checked_at: str
    scope: str
    result: str
    group_id: str | None = None
    journals: tuple[_Journal, ...] = ()
    asset_account_id: str = ""
    policy: str = ""
    order_record_ids: tuple[str, ...] | None = None

    @property
    def journal_ids(self) -> frozenset[str]:
        return frozenset(journal.journal_id for journal in self.journals)


@dataclass(frozen=True)
class _LedgerView:
    checks: tuple[_Check, ...]
    by_binding: dict[tuple[str, str], _Check]


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------


def _is_key(value: Any) -> bool:
    return isinstance(value, str) and _KEY_RE.fullmatch(value) is not None


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _is_item_id(value: Any) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_ITEM_ID:
        return False
    if value != value.strip() or "\x00" in value:
        return False
    return not any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _is_currency(value: Any) -> bool:
    return isinstance(value, str) and _CURRENCY_RE.fullmatch(value) is not None


def _is_positive_amount(value: Any) -> bool:
    if not isinstance(value, str) or not value or len(value) > _MAX_AMOUNT_TEXT:
        return False
    if _AMOUNT_RE.fullmatch(value) is None:
        return False
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        return False
    return parsed.is_finite() and parsed > 0


def _is_day(value: Any) -> bool:
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _valid_checked_at(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > _MAX_CHECKED_AT or "T" not in value:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _validate_record_ids(value: Any, *, ref: str, code: str = "invalid_check") -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise Problem(code, 5, ref=ref, field="record_ids")
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or item == "" or item in seen:
            raise Problem(code, 5, ref=ref, field="record_ids")
        seen.add(item)
        result.append(item)
    return tuple(result)


def _validate_order_record_ids(
    value: Any, *, ref: str, record_ids: tuple[str, ...]
) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise Problem("invalid_check", 5, ref=ref, field="order_record_ids")
    full = set(record_ids)
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or item == "" or item in seen or item not in full:
            raise Problem("invalid_check", 5, ref=ref, field="order_record_ids")
        seen.add(item)
        result.append(item)
    return tuple(result)


# ---------------------------------------------------------------------------
# Snapshot validation
# ---------------------------------------------------------------------------


def _project_raw(ledger: dict[str, Any]) -> dict[str, Any]:
    """Drop the /2 schema marker; preserve all other keys verbatim."""
    return {key: value for key, value in ledger.items() if key != "schema"}


def _parse_side(
    raw: Any,
    *,
    ref: str,
    accounts: dict[str, dict[str, Any]],
    currencies: frozenset[str],
) -> _Side:
    if not isinstance(raw, dict):
        raise Problem("invalid_check", 5, ref=ref, field="sides")
    keys = set(raw)
    foreign_present = keys & _FOREIGN_SIDE_KEYS
    allowed = _BASE_SIDE_KEYS | _FOREIGN_SIDE_KEYS
    if keys - allowed:
        raise Problem("invalid_check", 5, ref=ref, field="sides")
    missing = _BASE_SIDE_KEYS - keys
    if missing:
        raise Problem("invalid_check", 5, ref=ref, field=sorted(missing)[0])
    if len(foreign_present) == 1:
        missing_foreign = sorted(_FOREIGN_SIDE_KEYS - foreign_present)[0]
        raise Problem("invalid_check", 5, ref=ref, field=missing_foreign)

    account_id = raw.get("account_id")
    if not _is_id(account_id):
        raise Problem("invalid_check", 5, ref=ref, field="account_id")
    assert isinstance(account_id, str)
    if account_id not in accounts:
        raise Problem("account_mapping_missing", 5, ref=ref, field="account_id")

    direction = raw.get("direction")
    if not isinstance(direction, str) or direction not in _DIRECTIONS:
        raise Problem("invalid_check", 5, ref=ref, field="direction")

    amount = raw.get("amount")
    if not _is_positive_amount(amount):
        raise Problem("invalid_check", 5, ref=ref, field="amount")
    assert isinstance(amount, str)

    currency_code = raw.get("currency_code")
    if not _is_currency(currency_code) or currency_code not in currencies:
        raise Problem("invalid_check", 5, ref=ref, field="currency_code")
    assert isinstance(currency_code, str)

    foreign_amount: str | None = None
    foreign_currency_code: str | None = None
    if foreign_present:
        raw_foreign_amount = raw.get("foreign_amount")
        if not _is_positive_amount(raw_foreign_amount):
            raise Problem("invalid_check", 5, ref=ref, field="foreign_amount")
        assert isinstance(raw_foreign_amount, str)
        raw_foreign_currency = raw.get("foreign_currency_code")
        if not _is_currency(raw_foreign_currency) or raw_foreign_currency not in currencies:
            raise Problem("invalid_check", 5, ref=ref, field="foreign_currency_code")
        assert isinstance(raw_foreign_currency, str)
        if raw_foreign_currency == currency_code:
            raise Problem("invalid_check", 5, ref=ref, field="foreign_currency_code")
        foreign_amount = raw_foreign_amount
        foreign_currency_code = raw_foreign_currency

    return _Side(
        account_id=account_id,
        direction=direction,
        amount=amount,
        currency_code=currency_code,
        foreign_amount=foreign_amount,
        foreign_currency_code=foreign_currency_code,
    )


def _validate_journal_accounting(
    tx_type: str,
    sides: list[_Side],
    accounts: dict[str, dict[str, Any]],
    *,
    ref: str,
) -> None:
    """Validate complete /2 sides, account roles and amount/currency balance.

    Every journal has at least one ``out`` and one ``in`` side.  Account roles
    follow the verified actual-flow mapping: withdrawal ``asset -> expense``,
    deposit ``revenue -> asset`` and transfer ``asset -> asset``.  An asset
    side's primary currency must match the asset account currency.

    Primary amounts must balance exactly per primary currency.  A foreign pair
    is pricing, not a second primary side: for same-currency journals every
    foreign quote on the journal must agree; for cross-currency journals the
    differing primary currencies must be linked by an explicit foreign quote
    equal to the opposite side total rather than compared directly.
    """
    out_sides = [side for side in sides if side.direction == "out"]
    in_sides = [side for side in sides if side.direction == "in"]
    if not out_sides or not in_sides:
        raise Problem("invalid_check", 5, ref=ref, field="sides")

    if tx_type == "withdrawal":
        expected_roles = {"out": "asset", "in": "expense"}
    elif tx_type == "deposit":
        expected_roles = {"out": "revenue", "in": "asset"}
    else:
        expected_roles = {"out": "asset", "in": "asset"}

    for side in sides:
        account = accounts[side.account_id]
        if account["type"] != expected_roles[side.direction]:
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        account_currency = account.get("currency_code")
        if (
            account["type"] == "asset"
            and isinstance(account_currency, str)
            and side.currency_code != account_currency
        ):
            raise Problem("invalid_check", 5, ref=ref, field="sides")

    if tx_type == "transfer":
        out_accounts = {side.account_id for side in out_sides}
        in_accounts = {side.account_id for side in in_sides}
        if out_accounts & in_accounts:
            raise Problem("invalid_check", 5, ref=ref, field="sides")

    def total(items: list[_Side], currency: str | None = None) -> Decimal:
        values = (
            Decimal(side.amount)
            for side in items
            if currency is None or side.currency_code == currency
        )
        return sum(values, Decimal(0))

    out_currencies = {side.currency_code for side in out_sides}
    in_currencies = {side.currency_code for side in in_sides}
    all_currencies = out_currencies | in_currencies

    if len(all_currencies) == 1:
        if total(out_sides) != total(in_sides):
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        foreign_quotes = {
            (side.foreign_currency_code, Decimal(side.foreign_amount))
            for side in sides
            if side.foreign_amount is not None and side.foreign_currency_code is not None
        }
        if len(foreign_quotes) > 1:
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        return

    if out_currencies == in_currencies:
        for currency in sorted(out_currencies):
            if total(out_sides, currency) != total(in_sides, currency):
                raise Problem("invalid_check", 5, ref=ref, field="sides")
        return

    # Cross-currency: one primary currency per direction, linked only through an
    # explicit foreign quote.  Different currencies are never summed directly.
    if len(out_currencies) != 1 or len(in_currencies) != 1:
        raise Problem("invalid_check", 5, ref=ref, field="sides")
    out_currency = next(iter(out_currencies))
    in_currency = next(iter(in_currencies))
    total_out = total(out_sides)
    total_in = total(in_sides)

    out_quotes = [side for side in out_sides if side.foreign_amount is not None]
    in_quotes = [side for side in in_sides if side.foreign_amount is not None]
    if out_quotes and len(out_quotes) != len(out_sides):
        raise Problem("invalid_check", 5, ref=ref, field="sides")
    if in_quotes and len(in_quotes) != len(in_sides):
        raise Problem("invalid_check", 5, ref=ref, field="sides")

    out_linked = False
    if out_quotes:
        if any(side.foreign_currency_code != in_currency for side in out_quotes):
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        out_foreign_total = sum(
            (
                Decimal(side.foreign_amount)
                for side in out_quotes
                if side.foreign_amount is not None
            ),
            Decimal(0),
        )
        if out_foreign_total != total_in:
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        out_linked = True

    in_linked = False
    if in_quotes:
        if any(side.foreign_currency_code != out_currency for side in in_quotes):
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        in_foreign_total = sum(
            (Decimal(side.foreign_amount) for side in in_quotes if side.foreign_amount is not None),
            Decimal(0),
        )
        if in_foreign_total != total_out:
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        in_linked = True

    if not (out_linked or in_linked):
        raise Problem("invalid_check", 5, ref=ref, field="sides")


def _parse_journal(
    raw: Any,
    *,
    ref: str,
    accounts: dict[str, dict[str, Any]],
    currencies: frozenset[str],
) -> _Journal:
    if not isinstance(raw, dict) or set(raw) != _JOURNAL_KEYS:
        raise Problem("invalid_check", 5, ref=ref, field="journals")

    journal_id = raw.get("journal_id")
    if not _is_id(journal_id):
        raise Problem("invalid_check", 5, ref=ref, field="journal_id")
    assert isinstance(journal_id, str)

    tx_type = raw.get("type")
    if not isinstance(tx_type, str) or tx_type not in _TX_TYPES:
        raise Problem("invalid_check", 5, ref=ref, field="type")

    day_text = raw.get("date")
    if not _is_day(day_text):
        raise Problem("invalid_check", 5, ref=ref, field="date")
    assert isinstance(day_text, str)

    precision = raw.get("precision")
    if not isinstance(precision, str) or precision not in _PRECISIONS:
        raise Problem("invalid_check", 5, ref=ref, field="precision")

    raw_sides = raw.get("sides")
    if not isinstance(raw_sides, list) or not raw_sides:
        raise Problem("invalid_check", 5, ref=ref, field="sides")
    sides: list[_Side] = []
    seen_side_slots: set[tuple[str, str]] = set()
    for raw_side in raw_sides:
        side = _parse_side(raw_side, ref=ref, accounts=accounts, currencies=currencies)
        slot = (side.account_id, side.direction)
        if slot in seen_side_slots:
            raise Problem("invalid_check", 5, ref=ref, field="sides")
        seen_side_slots.add(slot)
        sides.append(side)

    _validate_journal_accounting(tx_type, sides, accounts, ref=ref)

    return _Journal(
        journal_id=journal_id,
        type=tx_type,
        date=day_text,
        precision=precision,
        sides=tuple(sides),
    )


def _parse_check(
    raw: Any,
    *,
    accounts: dict[str, dict[str, Any]],
    currencies: frozenset[str],
) -> _Check:
    if not isinstance(raw, dict):
        raise Problem("invalid_check", 5, field="checks")

    decision_raw = raw.get("decision_id")
    ref = decision_raw if isinstance(decision_raw, str) and _is_key(decision_raw) else ""
    result = raw.get("result")
    if not isinstance(result, str) or result not in _RESULTS:
        raise Problem("invalid_check", 5, ref=ref, field="result")

    expected = set(_BASE_CHECK_KEYS)
    if result == "matched":
        expected |= _MATCHED_CHECK_KEYS
    elif result == "asset_reviewed":
        expected |= _ASSET_REVIEWED_CHECK_KEYS
    keys = set(raw)
    allowed = expected | ({"order_record_ids"} if result == "not_found" else set())
    if keys - allowed:
        raise Problem("invalid_check", 5, ref=ref, field="checks")
    missing = expected - keys
    if missing:
        raise Problem("invalid_check", 5, ref=ref, field=sorted(missing)[0])

    check_id = raw.get("check_id")
    if not _is_key(check_id):
        raise Problem("invalid_check", 5, ref=ref, field="check_id")
    assert isinstance(check_id, str)

    decision_id = raw.get("decision_id")
    if not _is_key(decision_id):
        raise Problem("invalid_check", 5, field="decision_id")
    assert isinstance(decision_id, str)

    item_id = raw.get("item_id")
    if not _is_item_id(item_id):
        raise Problem("invalid_check", 5, ref=decision_id, field="item_id")
    assert isinstance(item_id, str)

    record_ids = _validate_record_ids(raw.get("record_ids"), ref=decision_id)
    order_record_ids: tuple[str, ...] | None = None
    if result == "not_found" and "order_record_ids" in raw:
        order_record_ids = _validate_order_record_ids(
            raw.get("order_record_ids"), ref=decision_id, record_ids=record_ids
        )

    checked_at = raw.get("checked_at")
    if not _valid_checked_at(checked_at):
        raise Problem("invalid_check", 5, ref=decision_id, field="checked_at")
    assert isinstance(checked_at, str)

    scope = raw.get("scope")
    if (
        not isinstance(scope, str)
        or scope.strip() == ""
        or len(scope) > _MAX_SCOPE
        or "\x00" in scope
    ):
        raise Problem("invalid_check", 5, ref=decision_id, field="scope")

    group_id: str | None = None
    journals: list[_Journal] = []
    asset_account_id = ""
    policy = ""
    if result == "matched":
        raw_group_id = raw.get("group_id")
        if not _is_id(raw_group_id):
            raise Problem("invalid_check", 5, ref=decision_id, field="group_id")
        assert isinstance(raw_group_id, str)
        group_id = raw_group_id

        raw_journals = raw.get("journals")
        if not isinstance(raw_journals, list) or not raw_journals:
            raise Problem("invalid_check", 5, ref=decision_id, field="journals")
        seen_journal_ids: set[str] = set()
        for raw_journal in raw_journals:
            journal = _parse_journal(
                raw_journal,
                ref=decision_id,
                accounts=accounts,
                currencies=currencies,
            )
            if journal.journal_id in seen_journal_ids:
                raise Problem("duplicate_existing_journal", 5, ref=decision_id, field="journal_id")
            seen_journal_ids.add(journal.journal_id)
            journals.append(journal)
    elif result == "asset_reviewed":
        raw_asset_account_id = raw.get("asset_account_id")
        if not _is_id(raw_asset_account_id):
            raise Problem("invalid_check", 5, ref=decision_id, field="asset_account_id")
        assert isinstance(raw_asset_account_id, str)
        known_account = accounts.get(raw_asset_account_id)
        if known_account is not None and known_account.get("type") != "asset":
            raise Problem("invalid_check", 5, ref=decision_id, field="asset_account_id")
        raw_policy = raw.get("policy")
        if not isinstance(raw_policy, str) or raw_policy != _ASSET_REVIEWED_POLICY:
            raise Problem("invalid_check", 5, ref=decision_id, field="policy")
        asset_account_id = raw_asset_account_id
        policy = raw_policy

    return _Check(
        check_id=check_id,
        decision_id=decision_id,
        item_id=item_id,
        record_ids=record_ids,
        checked_at=checked_at,
        scope=scope,
        result=result,
        group_id=group_id,
        journals=tuple(journals),
        asset_account_id=asset_account_id,
        policy=policy,
        order_record_ids=order_record_ids,
    )


def _load_v2_view(ledger: Any) -> _LedgerView:
    """Validate a /2 snapshot and return parsed lookup structures."""
    if not isinstance(ledger, dict):
        # Reuse firefly's strict config-shape diagnostic (exit 2).
        firefly.validate_ledger(ledger)
        raise AssertionError("unreachable")
    if ledger.get("schema") != LEDGER_SCHEMA_V2:
        raise Problem("unknown_ledger_schema", 2, field="schema")

    projected = _project_raw(ledger)
    # Reuses root keys, catalog, currency, account/version and checks-list
    # validation with identical diagnostics and exit codes.
    firefly.validate_ledger(projected)

    accounts = {account["id"]: account for account in projected["accounts"]}
    currencies = frozenset(currency["code"] for currency in projected["currencies"])

    checks: list[_Check] = []
    by_binding: dict[tuple[str, str], _Check] = {}
    seen_check_ids: set[str] = set()
    group_views: dict[str, str] = {}
    journal_groups: dict[str, str] = {}
    for raw_check in projected["checks"]:
        check = _parse_check(raw_check, accounts=accounts, currencies=currencies)
        if check.check_id in seen_check_ids:
            raise Problem("duplicate_check_id", 5, ref=check.decision_id, field="check_id")
        seen_check_ids.add(check.check_id)
        binding = (check.decision_id, check.item_id)
        if binding in by_binding:
            raise Problem("duplicate_check", 5, ref=check.decision_id, field="item_id")
        by_binding[binding] = check
        if check.result == "matched":
            assert check.group_id is not None
            # Every matched check carries the full authoritative journal view of
            # its group.  Multiple items may claim different journals of one
            # group only when their complete normalized group views are strictly
            # identical; a partial or conflicting group structure is rejected.
            view_text = canonical(
                [
                    journal.as_proof_dict()
                    for journal in sorted(check.journals, key=lambda item: item.journal_id)
                ]
            )
            previous_view = group_views.get(check.group_id)
            if previous_view is None:
                group_views[check.group_id] = view_text
            elif previous_view != view_text:
                raise Problem("group_journals_mismatch", 5, ref=check.decision_id, field="journals")
            for journal in check.journals:
                previous_group = journal_groups.get(journal.journal_id)
                if previous_group is not None and previous_group != check.group_id:
                    raise Problem(
                        "duplicate_existing_journal",
                        5,
                        ref=check.decision_id,
                        field="journal_id",
                    )
                journal_groups[journal.journal_id] = check.group_id
        checks.append(check)

    return _LedgerView(checks=tuple(checks), by_binding=by_binding)


def validate_ledger(ledger: Any) -> None:
    """Validate a /2 ledger snapshot or a legacy /1 snapshot.

    Legacy /1 snapshots (without ``schema``) keep their original firefly
    validation semantics.  A ``schema`` key must be ``"t2f-ledger/2"``; other
    values raise ``Problem("unknown_ledger_schema", 2)``.
    """
    if not isinstance(ledger, dict):
        firefly.validate_ledger(ledger)
        return
    if "schema" not in ledger:
        firefly.validate_ledger(ledger)
        return
    _load_v2_view(ledger)


def project_ledger_v1(ledger: Any) -> dict[str, Any]:
    """Project a /1 or /2 snapshot to the /1 shape accepted by firefly.render.

    This is the single projection entry point.  It drops only the /2 ``schema``
    marker and preserves every other key (including ``checks`` and optional
    ``accounts_complete``) without fabricating missing fields.
    """
    if not isinstance(ledger, dict):
        firefly.validate_ledger(ledger)
        raise AssertionError("unreachable")
    schema = ledger.get("schema")
    if schema is not None and schema != LEDGER_SCHEMA_V2:
        raise Problem("unknown_ledger_schema", 2, field="schema")
    return _project_raw(ledger)


# ---------------------------------------------------------------------------
# Normalized event/item binding
# ---------------------------------------------------------------------------


def _event_parts(event: Any) -> tuple[str, list[str], list[Any]]:
    if not isinstance(event, dict):
        raise Problem("invalid_event", 5, field="event")
    decision_id = event.get("decision_id")
    if not _is_key(decision_id):
        raise Problem("invalid_event", 5, field="decision_id")
    assert isinstance(decision_id, str)
    members = event.get("members")
    if not isinstance(members, list) or not members:
        raise Problem("invalid_event", 5, ref=decision_id, field="members")
    seen: set[str] = set()
    member_list: list[str] = []
    for member in members:
        if not isinstance(member, str) or member == "" or member in seen:
            raise Problem("invalid_event", 5, ref=decision_id, field="members")
        seen.add(member)
        member_list.append(member)
    items = event.get("items")
    if not isinstance(items, list):
        raise Problem("invalid_event", 5, ref=decision_id, field="items")
    if not items and "pending" not in event:
        raise Problem("invalid_event", 5, ref=decision_id, field="items")
    return decision_id, member_list, items


def _validate_normalized_item(
    item: Any,
    *,
    decision_id: str,
    member_set: frozenset[str],
    event_items: list[Any],
) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    """Validate the enriched item shape needed for ledger binding.

    Returns ``(item_id, kind, refs, record_ids)``.
    """
    if not isinstance(item, dict):
        raise Problem("invalid_item", 5, ref=decision_id, field="item")
    event_id = item.get("event_id")
    if not isinstance(event_id, str) or event_id != decision_id:
        raise Problem("check_binding_mismatch", 5, ref=decision_id, field="event_id")

    item_id = item.get("item_id")
    if not _is_item_id(item_id):
        raise Problem("invalid_item", 5, ref=decision_id, field="item_id")
    assert isinstance(item_id, str)
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in _ITEM_KINDS:
        raise Problem("invalid_item", 5, ref=decision_id, field="kind")

    refs_raw = item.get("refs")
    if not isinstance(refs_raw, list) or not refs_raw:
        raise Problem("invalid_item", 5, ref=decision_id, field="refs")
    refs: list[str] = []
    seen_refs: set[str] = set()
    for ref in refs_raw:
        if not isinstance(ref, str) or ref == "" or ref in seen_refs or ref not in member_set:
            raise Problem("check_binding_mismatch", 5, ref=decision_id, field="refs")
        seen_refs.add(ref)
        refs.append(ref)

    record_ids = _validate_record_ids(item.get("record_ids"), ref=decision_id, code="invalid_item")

    listed = [
        entry
        for entry in event_items
        if isinstance(entry, dict) and entry.get("item_id") == item_id
    ]
    if len(listed) != 1:
        raise Problem("check_binding_mismatch", 5, ref=decision_id, field="item_id")
    listed_item = listed[0]
    for field_name in ("kind", "refs", "event_id", "record_ids"):
        if field_name in listed_item and listed_item[field_name] != item.get(field_name):
            raise Problem("check_binding_mismatch", 5, ref=decision_id, field=field_name)

    if kind == "existing":
        if not _is_id(item.get("existing_group_id")):
            raise Problem("invalid_item", 5, ref=decision_id, field="existing_group_id")
        if "existing_journal_id" in item and not _is_id(item.get("existing_journal_id")):
            raise Problem("invalid_item", 5, ref=decision_id, field="existing_journal_id")
    elif kind == "reconciliation_only":
        if not _is_id(item.get("asset_account_id")):
            raise Problem("invalid_item", 5, ref=decision_id, field="asset_account_id")
        item_policy = item.get("policy")
        if not isinstance(item_policy, str) or item_policy == "":
            raise Problem("invalid_item", 5, ref=decision_id, field="policy")

    return item_id, kind, tuple(refs), record_ids


def _proof_for_check(check: _Check) -> dict[str, Any]:
    proof: dict[str, Any] = {
        "result": check.result,
        "check_id": check.check_id,
        "decision_id": check.decision_id,
        "item_id": check.item_id,
        "record_ids": sorted(check.record_ids),
    }
    if check.result == "matched":
        assert check.group_id is not None
        proof["group_id"] = check.group_id
        proof["journals"] = [
            journal.as_proof_dict()
            for journal in sorted(check.journals, key=lambda journal: journal.journal_id)
        ]
    elif check.result == "asset_reviewed":
        assert check.asset_account_id and check.policy
        proof["checked_at"] = check.checked_at
        proof["scope"] = check.scope
        proof["asset_account_id"] = check.asset_account_id
        proof["policy"] = check.policy
    elif check.result == "not_found" and check.order_record_ids is not None:
        proof["order_record_ids"] = sorted(check.order_record_ids)
    return proof


def _bind_item(
    item: dict[str, Any],
    *,
    check: _Check,
    kind: str,
    record_ids: tuple[str, ...],
    decision_id: str,
    omit_ambiguous: bool = False,
) -> dict[str, Any] | None:
    if kind in {"new", "net", "withdrawal", "equivalent_set"}:
        expected_result = "not_found"
    elif kind == "existing":
        expected_result = "matched"
    else:
        expected_result = "asset_reviewed"
    if check.result != expected_result:
        raise Problem("check_result_mismatch", 5, ref=decision_id, field="result")
    if set(check.record_ids) != set(record_ids):
        raise Problem("check_record_ids_mismatch", 5, ref=decision_id, field="record_ids")
    if kind == "equivalent_set":
        if check.order_record_ids is None:
            raise Problem(
                "check_order_record_ids_mismatch",
                5,
                ref=decision_id,
                field="order_record_ids",
            )
    elif check.order_record_ids is not None:
        raise Problem(
            "check_order_record_ids_mismatch",
            5,
            ref=decision_id,
            field="order_record_ids",
        )
    if kind == "existing":
        assert check.group_id is not None
        if item.get("existing_group_id") != check.group_id:
            raise Problem("check_group_mismatch", 5, ref=decision_id, field="existing_group_id")
        existing_journal_id = item.get("existing_journal_id")
        journal_ids = check.journal_ids
        if existing_journal_id is not None:
            if existing_journal_id not in journal_ids:
                raise Problem(
                    "check_journal_mismatch", 5, ref=decision_id, field="existing_journal_id"
                )
        elif len(journal_ids) > 1:
            if omit_ambiguous:
                return None
            raise Problem("ambiguous_matched_side", 6, ref=decision_id, field="existing_journal_id")
    elif kind == "reconciliation_only":
        if item.get("asset_account_id") != check.asset_account_id:
            raise Problem(
                "check_asset_account_mismatch", 5, ref=decision_id, field="asset_account_id"
            )
        if item.get("policy") != check.policy:
            raise Problem("check_policy_mismatch", 5, ref=decision_id, field="policy")
    return _proof_for_check(check)


def _require_v2_view(ledger: Any) -> _LedgerView:
    if not isinstance(ledger, dict):
        firefly.validate_ledger(ledger)
        raise AssertionError("unreachable")
    if ledger.get("schema") != LEDGER_SCHEMA_V2:
        if "schema" in ledger:
            raise Problem("unknown_ledger_schema", 2, field="schema")
        # Legacy /1 snapshots have no per-item /2 checks; never invent them.
        raise Problem("ledger_facts_insufficient", 6, field="schema")
    return _load_v2_view(ledger)


def check_item(item: dict[str, Any], event: dict[str, Any], ledger: Any) -> dict[str, Any] | None:
    """Bind one enriched normalized item to its ledger check and return proof.

    A missing check for a ``new``/``existing`` item is proof-pending and raises
    ``Problem("missing_check", 6)``.  Items that must not carry a check
    (``write_off``, ``no_movement``, ``pending``) return ``None`` when they have
    no bound check; a check bound to such an item is a hard error.
    """
    view = _require_v2_view(ledger)
    decision_id, members, event_items = _event_parts(event)
    item_id, kind, _refs, record_ids = _validate_normalized_item(
        item,
        decision_id=decision_id,
        member_set=frozenset(members),
        event_items=event_items,
    )
    check = view.by_binding.get((decision_id, item_id))
    if kind not in _ITEM_KINDS_WITH_CHECK:
        if check is not None:
            raise Problem("unbound_check", 5, ref=decision_id, field="item_id")
        return None
    if check is None:
        raise Problem("missing_check", 6, ref=decision_id, field="item_id")
    proof = _bind_item(
        item,
        check=check,
        kind=kind,
        record_ids=record_ids,
        decision_id=decision_id,
    )
    assert proof is not None
    return proof


def check_batch(events: list[dict[str, Any]], ledger: Any) -> dict[str, dict[str, Any]]:
    """Bind all normalized events against a /2 snapshot.

    Missing checks for new/existing items are proof-pending and omitted from
    the returned proof map.  Hard errors include malformed/duplicate/unbound
    checks, contradictory results, duplicate existing group/journal claims and
    overlapping evidence record IDs across any items (including absorbed
    payments and refunds in merge/split/netting/write-off events).
    """
    view = _require_v2_view(ledger)
    if not isinstance(events, list):
        raise Problem("invalid_events", 5, field="events")

    proofs: dict[str, dict[str, Any]] = {}
    seen_decisions: set[str] = set()
    consumed_check_ids: set[str] = set()
    record_owner: dict[str, str] = {}
    journal_owner: dict[str, str] = {}

    for event in events:
        decision_id, members, event_items = _event_parts(event)
        if decision_id in seen_decisions:
            raise Problem("duplicate_decision_id", 5, ref=decision_id, field="decision_id")
        seen_decisions.add(decision_id)
        member_set = frozenset(members)

        seen_item_ids: set[str] = set()
        ref_owner: dict[str, str] = {}
        for raw_item in event_items:
            if not isinstance(raw_item, dict):
                raise Problem("invalid_item", 5, ref=decision_id, field="items")
            item_id_value = raw_item.get("item_id")
            if not _is_item_id(item_id_value):
                raise Problem("invalid_item", 5, ref=decision_id, field="item_id")
            assert isinstance(item_id_value, str)
            if item_id_value in seen_item_ids:
                raise Problem("duplicate_item_id", 5, ref=decision_id, field="item_id")
            seen_item_ids.add(item_id_value)
            refs_raw = raw_item.get("refs")
            if isinstance(refs_raw, list):
                for ref in refs_raw:
                    if isinstance(ref, str):
                        if ref in ref_owner:
                            raise Problem(
                                "duplicate_member_claim", 5, ref=decision_id, field="refs"
                            )
                        ref_owner[ref] = item_id_value
        if event_items and set(ref_owner) != set(member_set):
            raise Problem("uncovered_member", 5, ref=decision_id, field="members")

        for item in event_items:
            assert isinstance(item, dict)
            item_id, kind, _refs, record_ids = _validate_normalized_item(
                item,
                decision_id=decision_id,
                member_set=member_set,
                event_items=event_items,
            )
            binding_key = f"{decision_id}/{item_id}"
            if binding_key in proofs:
                raise Problem("duplicate_item_id", 5, ref=decision_id, field="item_id")

            for record_id in record_ids:
                if record_id in record_owner:
                    raise Problem(
                        "duplicate_check_record_ids", 5, ref=decision_id, field="record_ids"
                    )
                record_owner[record_id] = binding_key

            check = view.by_binding.get((decision_id, item_id))
            if kind not in _ITEM_KINDS_WITH_CHECK:
                if check is not None:
                    raise Problem("unbound_check", 5, ref=decision_id, field="item_id")
                continue

            if kind == "existing":
                existing_group = item.get("existing_group_id")
                assert isinstance(existing_group, str)
                existing_journal = item.get("existing_journal_id")
                if isinstance(existing_journal, str):
                    if existing_journal in journal_owner:
                        raise Problem(
                            "duplicate_existing_journal",
                            5,
                            ref=decision_id,
                            field="existing_journal_id",
                        )
                    journal_owner[existing_journal] = binding_key

            if check is None:
                # Proof-pending item: planning defers it; do not raise here.
                continue
            consumed_check_ids.add(check.check_id)
            proof = _bind_item(
                item,
                check=check,
                kind=kind,
                record_ids=record_ids,
                decision_id=decision_id,
                omit_ambiguous=True,
            )
            if proof is not None:
                if kind == "existing" and not isinstance(item.get("existing_journal_id"), str):
                    # Proof is returned without an explicit selection only for a
                    # single-journal group; that sole journal becomes a claim.
                    assert len(check.journals) == 1
                    sole_journal = check.journals[0].journal_id
                    if sole_journal in journal_owner:
                        raise Problem(
                            "duplicate_existing_journal",
                            5,
                            ref=decision_id,
                            field="existing_journal_id",
                        )
                    journal_owner[sole_journal] = binding_key
                proofs[binding_key] = proof

    for check in view.checks:
        if check.check_id not in consumed_check_ids:
            raise Problem("unbound_check", 5, ref=check.decision_id, field="item_id")
    return proofs
