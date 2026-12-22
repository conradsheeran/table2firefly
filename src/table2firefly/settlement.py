"""Cross-event credit settlement and fund-internal proof validation for /2.

Public entry point: ``validate_settlements(events, records_by_ref, *, ledger=None) -> dict``.

The planner passes normalized event dictionaries after per-event movement,
ledger and Firefly representability validation, plus the validated ledger
snapshot.  Each event may carry an optional ``settlement`` allocation
declaration and/or a ``fund_internal`` paired-leg proof.  Existing items
carry the planner's canonical ``matched`` proof (or ``None`` when unproven) so
matched credit consumption/repayment journals can take part in settlement
without ever being reissued or rewritten.  This module is pure and performs
no I/O.

Hard contradictions raise :class:`Problem` with exit code 5.  Missing or
unconfirmed facts are returned as per-event pending additions; the planner
merges them into its ordinary causes/codes before dependency closure, so
strict and partial modes keep the same semantics.

Key rules:

* A bare ``links`` entry with ``kind == "settles"`` is never sufficient.
  Every ``settles`` edge must be backed by explicit structured allocation
  entries, otherwise the source event is pending
  (``settlement_allocation_unproven``).
* A credit repayment is principal-only account-to-account transfer from a
  bank asset account into the credit asset account.  A credit consumption is
  an expense withdrawal from that same credit asset account.  Allocations
  reference exact source-record amounts, use the same credit account and
  currency, cannot repeat or exceed either side, and must allocate the full
  repayment principal.  Unallocated consumption remains an outstanding
  balance; fees stay in separate items/records.
* Matched existing credit items must have a canonical matched proof, an
  unambiguous group/journal and complete journal sides verified against the
  ledger (asset -> expense withdrawal or asset -> asset transfer).  They
  produce no new transaction; ambiguity or missing proof stays pending.
* A non-zero fund-internal transfer is accepted only with explicit paired
  source records (out/in, same amount, currency and day) supporting a single
  asset-to-asset transfer.  A bare ``basis.semantic == "fund_internal"`` or a
  single neutral record is not enough and remains pending.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from .models import Problem
from .money_proofs import (
    AMOUNT_FIELDS,
    EXPLICIT_DIRECTIONS,
    is_currency,
    is_id,
    is_key,
    parse_record_money,
    parse_source_ref,
    record_day_for_same_event,
)

_AMOUNT_FIELD_SET = frozenset(AMOUNT_FIELDS)
_ALLOCATION_KEYS = frozenset({"item_id", "target", "target_item", "amount_from"})
_FUND_KEYS = frozenset({"item_id", "from", "to"})
_LEG_KEYS = frozenset({"ref", "amount_from"})
_ZERO = Decimal("0")


@dataclass(frozen=True)
class _Allocation:
    event_id: str
    item_id: str
    target: str
    target_item: str
    amount_ref: str
    amount_field: str


@dataclass(frozen=True)
class _Leg:
    ref: str
    field: str


@dataclass(frozen=True)
class _FundProof:
    event_id: str
    item_id: str
    source: _Leg
    destination: _Leg


@dataclass(frozen=True)
class _ExistingSide:
    account_id: str
    direction: str
    amount: Decimal
    currency: str
    foreign_amount: Decimal | None
    foreign_currency: str | None


@dataclass(frozen=True)
class _Role:
    event_id: str
    item_id: str
    role: str
    account_id: str
    currency: str
    amount: Decimal


class _Pending(Exception):
    def __init__(self, code: str, *, cause: str = "fact_unconfirmed", field_name: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.cause = cause
        self.field_name = field_name


class _Outcome:
    def __init__(self) -> None:
        self.pending: dict[str, dict[str, set[str]]] = {}
        self.hard: list[Problem] = []

    def add_pending(self, event_id: str, cause: str, code: str) -> None:
        entry = self.pending.setdefault(event_id, {"causes": set(), "codes": set()})
        entry["causes"].add(cause)
        entry["codes"].add(code)

    def add_hard(self, problem: Problem) -> None:
        self.hard.append(problem)

    def finish(self) -> dict[str, dict[str, list[str]]]:
        if self.hard:
            raise self.hard[0]
        return {
            event_id: {
                "causes": sorted(entry["causes"]),
                "codes": sorted(entry["codes"]),
            }
            for event_id, entry in sorted(self.pending.items())
        }


# ---------------------------------------------------------------------------
# Shape parsing (structural errors are hard exit 5)
# ---------------------------------------------------------------------------


def _invalid(code: str, event_id: str, field_name: str) -> Problem:
    return Problem(code, 5, ref=event_id, field=field_name)


def _parse_amount_ref(value: Any, *, event_id: str, code: str, field_name: str) -> tuple[str, str]:
    try:
        return parse_source_ref(value, field_name, _AMOUNT_FIELD_SET)
    except Problem:
        raise _invalid(code, event_id, field_name) from None


def _parse_settlement(event_id: str, raw: Any) -> list[_Allocation]:
    if not isinstance(raw, dict) or set(raw) != {"allocations"}:
        raise _invalid("invalid_settlement", event_id, "settlement")
    entries = raw.get("allocations")
    if not isinstance(entries, list) or not entries:
        raise _invalid("invalid_settlement", event_id, "settlement")
    parsed: list[_Allocation] = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _ALLOCATION_KEYS:
            raise _invalid("invalid_settlement", event_id, "settlement")
        item_id = entry.get("item_id")
        target = entry.get("target")
        target_item = entry.get("target_item")
        if (
            not is_key(item_id)
            or not is_key(target)
            or not is_key(target_item)
            or target == event_id
        ):
            raise _invalid("invalid_settlement", event_id, "settlement")
        amount_ref, amount_field = _parse_amount_ref(
            entry.get("amount_from"),
            event_id=event_id,
            code="invalid_settlement",
            field_name="amount_from",
        )
        parsed.append(
            _Allocation(
                event_id=event_id,
                item_id=item_id,
                target=target,
                target_item=target_item,
                amount_ref=amount_ref,
                amount_field=amount_field,
            )
        )
    return parsed


def _parse_leg(value: Any, *, event_id: str) -> _Leg:
    if not isinstance(value, dict) or set(value) != _LEG_KEYS:
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    ref = value.get("ref")
    if not is_key(ref):
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    amount_ref, amount_field = _parse_amount_ref(
        value.get("amount_from"),
        event_id=event_id,
        code="invalid_fund_internal",
        field_name="fund_internal",
    )
    if amount_ref != ref:
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    return _Leg(ref=ref, field=amount_field)


def _parse_fund_internal(event_id: str, raw: Any) -> _FundProof:
    if not isinstance(raw, dict) or set(raw) != _FUND_KEYS:
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    item_id = raw.get("item_id")
    if not is_key(item_id):
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    source = _parse_leg(raw.get("from"), event_id=event_id)
    destination = _parse_leg(raw.get("to"), event_id=event_id)
    if source.ref == destination.ref:
        raise _invalid("invalid_fund_internal", event_id, "fund_internal")
    return _FundProof(event_id=event_id, item_id=item_id, source=source, destination=destination)


# ---------------------------------------------------------------------------
# View helpers
# ---------------------------------------------------------------------------


def _index_events(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for event in sorted(events, key=lambda ev: str(ev.get("decision_id", ""))):
        event_id = event.get("decision_id")
        if not isinstance(event_id, str) or event_id == "" or event_id in indexed:
            raise Problem("invalid_event_view", 5, ref=str(event_id or ""), field="events")
        indexed[event_id] = event
    return indexed


def _items_by_id(event: dict[str, Any]) -> dict[str, dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    raw_items = event.get("items")
    if not isinstance(raw_items, list):
        return items
    for item in raw_items:
        if isinstance(item, dict):
            item_id = item.get("item_id")
            if isinstance(item_id, str) and item_id != "":
                items.setdefault(item_id, item)
    return items


def _item_refs(item: dict[str, Any]) -> tuple[str, ...]:
    refs = item.get("refs")
    if not isinstance(refs, list):
        return ()
    return tuple(ref for ref in refs if isinstance(ref, str))


def _iter_outputs(event: dict[str, Any], item: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    raw = item.get("outputs")
    if isinstance(raw, list):
        outputs: list[tuple[str, dict[str, Any]]] = []
        for entry in raw:
            if isinstance(entry, dict):
                part = entry.get("part", "")
                tx = entry.get("transaction")
                if isinstance(part, str) and isinstance(tx, dict):
                    outputs.append((part, tx))
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                part, tx = entry
                if isinstance(part, str) and isinstance(tx, dict):
                    outputs.append((part, tx))
        return outputs
    # Fallback for callers that hand in movement-shaped outputs directly.
    raw_emitted = item.get("emitted")
    if isinstance(raw_emitted, list):
        return [
            (str(entry[0]), entry[1])
            for entry in raw_emitted
            if isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[1], dict)
        ]
    # Single-item events can be mapped by their sole event transaction.
    transactions = event.get("transactions")
    if isinstance(transactions, list):
        items = _items_by_id(event)
        if len(items) == 1 and len(transactions) == 1 and isinstance(transactions[0], dict):
            return [("", transactions[0])]
    return []


def _output_tx(event: dict[str, Any], item: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    outputs = _iter_outputs(event, item)
    if not outputs:
        return None
    if len(outputs) != 1:
        event_id = str(event.get("decision_id", ""))
        raise _invalid("settlement_role_invalid", event_id, "settlement")
    part, tx = outputs[0]
    if part != "":
        event_id = str(event.get("decision_id", ""))
        raise _invalid("settlement_role_invalid", event_id, "settlement")
    return part, tx


def _tx_amount(tx: dict[str, Any], *, event_id: str, field_name: str) -> Decimal:
    text = tx.get("amount")
    if not isinstance(text, str) or text == "":
        raise _invalid("settlement_role_invalid", event_id, field_name)
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _invalid("settlement_role_invalid", event_id, field_name) from None
    if not value.is_finite() or value < _ZERO:
        raise _invalid("settlement_role_invalid", event_id, field_name)
    return value


def _tx_currency(tx: dict[str, Any], *, event_id: str, field_name: str) -> str:
    currency = tx.get("currency_code")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
        raise _invalid("settlement_role_invalid", event_id, field_name)
    return currency.upper()


def _require_side_id(side: Any, *, event_id: str, field_name: str, code: str) -> str:
    if not isinstance(side, dict) or not is_id(side.get("id")):
        raise _Pending(code, cause="account_unmapped", field_name=field_name)
    return str(side["id"])


# ---------------------------------------------------------------------------
# Existing matched credit consumption / repayment proof
# ---------------------------------------------------------------------------

_EXISTING_SIDE_KEYS = frozenset({"account_id", "direction", "amount", "currency_code"})
_EXISTING_FOREIGN_KEYS = frozenset({"foreign_amount", "foreign_currency_code"})


def _positive_decimal(text: Any, *, event_id: str) -> Decimal:
    if not isinstance(text, str) or text == "":
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof") from None
    if not value.is_finite() or value <= _ZERO:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    return value


def _parse_existing_side(raw: Any, *, event_id: str) -> _ExistingSide:
    if not isinstance(raw, dict):
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    keys = set(raw)
    if not keys >= _EXISTING_SIDE_KEYS or not keys <= (
        _EXISTING_SIDE_KEYS | _EXISTING_FOREIGN_KEYS
    ):
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    foreign_keys = keys & _EXISTING_FOREIGN_KEYS
    if foreign_keys and foreign_keys != _EXISTING_FOREIGN_KEYS:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    account_id = raw.get("account_id")
    direction = raw.get("direction")
    currency = raw.get("currency_code")
    if not is_id(account_id) or direction not in {"in", "out"} or not is_currency(currency):
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    amount = _positive_decimal(raw.get("amount"), event_id=event_id)
    foreign_amount: Decimal | None = None
    foreign_currency: str | None = None
    if foreign_keys:
        foreign_currency = raw.get("foreign_currency_code")
        if not is_currency(foreign_currency):
            raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
        foreign_amount = _positive_decimal(raw.get("foreign_amount"), event_id=event_id)
    return _ExistingSide(
        account_id=str(account_id),
        direction=str(direction),
        amount=amount,
        currency=str(currency),
        foreign_amount=foreign_amount,
        foreign_currency=foreign_currency,
    )


def _sum_sides(sides: list[_ExistingSide]) -> Decimal:
    with localcontext() as context:
        context.prec = 50
        total = Decimal(0)
        for side in sides:
            total += side.amount
        return total


def _check_existing_side_balance(
    out_sides: list[_ExistingSide],
    in_sides: list[_ExistingSide],
    *,
    declaration_event: str,
) -> None:
    def invalid() -> Problem:
        return Problem(
            "settlement_existing_proof_invalid",
            5,
            ref=declaration_event,
            field="existing_proof",
        )

    out_currencies = {side.currency for side in out_sides}
    in_currencies = {side.currency for side in in_sides}
    if out_currencies == in_currencies:
        for currency in sorted(out_currencies):
            out_total = _sum_sides([side for side in out_sides if side.currency == currency])
            in_total = _sum_sides([side for side in in_sides if side.currency == currency])
            if out_total != in_total:
                raise invalid()
        quotes = {
            (side.foreign_currency, side.foreign_amount)
            for side in [*out_sides, *in_sides]
            if side.foreign_amount is not None
        }
        if len(quotes) > 1:
            raise invalid()
        return

    if len(out_currencies) != 1 or len(in_currencies) != 1:
        raise invalid()
    out_currency = next(iter(out_currencies))
    in_currency = next(iter(in_currencies))
    total_out = _sum_sides(out_sides)
    total_in = _sum_sides(in_sides)
    out_quotes = [side for side in out_sides if side.foreign_amount is not None]
    in_quotes = [side for side in in_sides if side.foreign_amount is not None]
    if out_quotes and len(out_quotes) != len(out_sides):
        raise invalid()
    if in_quotes and len(in_quotes) != len(in_sides):
        raise invalid()
    out_linked = False
    if out_quotes:
        if any(side.foreign_currency != in_currency for side in out_quotes):
            raise invalid()
        with localcontext() as context:
            context.prec = 50
            foreign_total = Decimal(0)
            for side in out_quotes:
                assert side.foreign_amount is not None
                foreign_total += side.foreign_amount
        if foreign_total != total_in:
            raise invalid()
        out_linked = True
    in_linked = False
    if in_quotes:
        if any(side.foreign_currency != out_currency for side in in_quotes):
            raise invalid()
        with localcontext() as context:
            context.prec = 50
            foreign_total = Decimal(0)
            for side in in_quotes:
                assert side.foreign_amount is not None
                foreign_total += side.foreign_amount
        if foreign_total != total_out:
            raise invalid()
        in_linked = True
    if not (out_linked or in_linked):
        raise invalid()


def _select_existing_journal(
    event: dict[str, Any],
    item: dict[str, Any],
    *,
    declaration_event: str,
) -> dict[str, Any]:
    event_id = str(event.get("decision_id", ""))
    item_id = str(item.get("item_id", ""))
    proof = item.get("existing_proof")
    if not isinstance(proof, dict) or proof.get("result") != "matched":
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    check_id = proof.get("check_id")
    if not isinstance(check_id, str) or check_id == "":
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    if proof.get("decision_id") != event_id or proof.get("item_id") != item_id:
        raise Problem(
            "settlement_existing_proof_invalid",
            5,
            ref=declaration_event,
            field="existing_proof",
        )
    item_check_id = item.get("check_id")
    if isinstance(item_check_id, str) and item_check_id and item_check_id != check_id:
        raise Problem(
            "settlement_existing_proof_invalid",
            5,
            ref=declaration_event,
            field="existing_proof",
        )
    group_id = item.get("existing_group_id")
    if not isinstance(group_id, str) or group_id == "" or proof.get("group_id") != group_id:
        raise Problem(
            "settlement_existing_proof_invalid",
            5,
            ref=declaration_event,
            field="existing_proof",
        )
    journals_raw = proof.get("journals")
    if not isinstance(journals_raw, list) or not journals_raw:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    journals: dict[str, dict[str, Any]] = {}
    for journal in journals_raw:
        if not isinstance(journal, dict):
            raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
        journal_id = journal.get("journal_id")
        if not is_id(journal_id):
            raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
        assert isinstance(journal_id, str)
        if journal_id in journals:
            raise Problem(
                "settlement_existing_proof_invalid",
                5,
                ref=declaration_event,
                field="existing_proof",
            )
        journals[journal_id] = journal
    selected = item.get("existing_journal_id")
    if selected is None or selected == "":
        if len(journals) == 1:
            return next(iter(journals.values()))
        raise _Pending("settlement_existing_ambiguous", field_name="existing_journal_id")
    if not isinstance(selected, str) or selected not in journals:
        raise Problem(
            "settlement_existing_proof_invalid",
            5,
            ref=declaration_event,
            field="existing_proof",
        )
    return journals[selected]


def _ledger_catalog(
    ledger: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    if not isinstance(ledger, dict):
        raise _Pending("settlement_existing_ledger_unproven", field_name="ledger")
    raw_accounts = ledger.get("accounts")
    raw_currencies = ledger.get("currencies")
    if not isinstance(raw_accounts, list) or not isinstance(raw_currencies, list):
        raise _Pending("settlement_existing_ledger_unproven", field_name="ledger")
    accounts: dict[str, dict[str, Any]] = {}
    for account in raw_accounts:
        if isinstance(account, dict) and is_id(account.get("id")):
            accounts[str(account["id"])] = account
    currencies: set[str] = set()
    for currency in raw_currencies:
        if isinstance(currency, dict) and is_currency(currency.get("code")):
            currencies.add(str(currency["code"]))
    if not accounts or not currencies:
        raise _Pending("settlement_existing_ledger_unproven", field_name="ledger")
    return accounts, currencies


def _resolve_existing_role(
    event: dict[str, Any],
    item: dict[str, Any],
    *,
    role: str,
    declaration_event: str,
    ledger: dict[str, Any] | None,
) -> _Role:
    event_id = str(event.get("decision_id", ""))
    item_id = str(item.get("item_id", ""))
    journal = _select_existing_journal(event, item, declaration_event=declaration_event)
    accounts, currencies = _ledger_catalog(ledger)
    expected_type = "transfer" if role == "repayment" else "withdrawal"
    journal_id = journal.get("journal_id")
    if not is_id(journal_id):
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    if journal.get("type") != expected_type:
        raise Problem("settlement_role_invalid", 5, ref=declaration_event, field="existing_proof")
    date_text = journal.get("date")
    if not isinstance(date_text, str) or len(date_text) != 10:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    try:
        date.fromisoformat(date_text)
    except ValueError:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof") from None
    if journal.get("precision") not in {"day", "second"}:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    sides_raw = journal.get("sides")
    if not isinstance(sides_raw, list) or not sides_raw:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    sides: list[_ExistingSide] = []
    seen_sides: set[tuple[str, str]] = set()
    for raw_side in sides_raw:
        side = _parse_existing_side(raw_side, event_id=event_id)
        key = (side.account_id, side.direction)
        if key in seen_sides:
            raise Problem(
                "settlement_existing_proof_invalid",
                5,
                ref=declaration_event,
                field="existing_proof",
            )
        seen_sides.add(key)
        sides.append(side)

    out_sides = [side for side in sides if side.direction == "out"]
    in_sides = [side for side in sides if side.direction == "in"]
    if not out_sides or not in_sides:
        raise _Pending("settlement_existing_proof_unproven", field_name="existing_proof")
    expected_account_type = (
        {"out": "asset", "in": "expense"}
        if expected_type == "withdrawal"
        else {"out": "asset", "in": "asset"}
    )
    for side in sides:
        account = accounts.get(side.account_id)
        if account is None:
            raise _Pending("settlement_account_unmapped", cause="account_unmapped")
        if side.currency not in currencies:
            raise Problem(
                "settlement_currency_mismatch",
                5,
                ref=declaration_event,
                field="existing_proof",
            )
        account_type = account.get("type")
        if account_type != expected_account_type[side.direction]:
            raise Problem(
                "settlement_role_invalid", 5, ref=declaration_event, field="existing_proof"
            )
        if account_type == "asset":
            account_currency = account.get("currency_code")
            if not isinstance(account_currency, str) or account_currency != side.currency:
                raise Problem(
                    "settlement_currency_mismatch",
                    5,
                    ref=declaration_event,
                    field="existing_proof",
                )
    if expected_type == "transfer":
        out_accounts = {side.account_id for side in out_sides}
        in_accounts = {side.account_id for side in in_sides}
        if out_accounts & in_accounts:
            raise Problem(
                "settlement_role_invalid", 5, ref=declaration_event, field="existing_proof"
            )
    _check_existing_side_balance(out_sides, in_sides, declaration_event=declaration_event)

    if expected_type == "withdrawal":
        if len(out_sides) != 1:
            raise _Pending("settlement_existing_ambiguous", field_name="existing_proof")
        credit = out_sides[0]
    else:
        if len(in_sides) != 1:
            raise _Pending("settlement_existing_ambiguous", field_name="existing_proof")
        credit = in_sides[0]
    return _Role(
        event_id=event_id,
        item_id=item_id,
        role=role,
        account_id=credit.account_id,
        currency=credit.currency,
        amount=credit.amount,
    )


# ---------------------------------------------------------------------------
# Credit settlement roles and allocations
# ---------------------------------------------------------------------------


def _resolve_role(
    event: dict[str, Any],
    item: dict[str, Any],
    *,
    role: str,
    declaration_event: str,
    ledger: dict[str, Any] | None,
) -> _Role:
    event_id = str(event.get("decision_id", ""))
    item_id = str(item.get("item_id", ""))
    item_kind = item.get("kind")
    if item_kind == "pending":
        raise _Pending("settlement_item_unresolved", field_name="items")
    if item_kind == "existing":
        return _resolve_existing_role(
            event,
            item,
            role=role,
            declaration_event=declaration_event,
            ledger=ledger,
        )
    if item_kind not in {"new", "net"}:
        raise _invalid("settlement_role_invalid", declaration_event, "settlement")
    expected_type = "transfer" if role == "repayment" else "withdrawal"
    spec = item.get("transaction")
    if not isinstance(spec, dict) or spec.get("type") != expected_type:
        raise _invalid("settlement_role_invalid", declaration_event, "settlement")
    resolved = _output_tx(event, item)
    if resolved is None:
        raise _Pending("settlement_item_unresolved", field_name="outputs")
    _part, tx = resolved
    if tx.get("type") != expected_type:
        raise _invalid("settlement_role_invalid", declaration_event, "settlement")
    amount = _tx_amount(tx, event_id=declaration_event, field_name="amount")
    currency = _tx_currency(tx, event_id=declaration_event, field_name="currency_code")
    if role == "repayment":
        source_id = _require_side_id(
            tx.get("source"),
            event_id=declaration_event,
            field_name="source",
            code="settlement_account_unmapped",
        )
        account_id = _require_side_id(
            tx.get("destination"),
            event_id=declaration_event,
            field_name="destination",
            code="settlement_account_unmapped",
        )
        if source_id == account_id:
            raise _invalid("settlement_role_invalid", declaration_event, "settlement")
    else:
        account_id = _require_side_id(
            tx.get("source"),
            event_id=declaration_event,
            field_name="source",
            code="settlement_account_unmapped",
        )
        # The expense counterparty may be a new name; Firefly validates it.
    return _Role(
        event_id=event_id,
        item_id=item_id,
        role=role,
        account_id=account_id,
        currency=currency,
        amount=amount,
    )


def _record_pair(
    records_by_ref: dict[str, dict[str, str]],
    ref: str,
    field_name: str,
    *,
    event_id: str,
) -> tuple[str, Decimal]:
    row = records_by_ref.get(ref)
    if not isinstance(row, dict):
        raise _invalid("settlement_evidence_missing", event_id, "amount_from")
    try:
        money = parse_record_money(row, ref)
    except Problem as exc:
        if exc.exit_code == 6:
            raise _Pending("settlement_amount_unproven", field_name="amount_from") from None
        raise
    pair = money.pairs.get(field_name)
    if pair is None:
        raise _Pending("settlement_amount_unproven", field_name="amount_from")
    for other_field, other in money.pairs.items():
        if other_field == field_name:
            continue
        if other.currency == pair.currency and other.value != pair.value:
            raise Problem(
                "settlement_amount_conflict",
                5,
                ref=event_id,
                field="amount_from",
            )
    if pair.value <= _ZERO:
        raise Problem("settlement_amount_invalid", 5, ref=event_id, field="amount_from")
    return pair.currency, pair.value


def _check_settles_coverage(
    events_by_id: dict[str, dict[str, Any]],
    allocations: list[_Allocation],
    outcome: _Outcome,
) -> None:
    allocated_pairs: set[frozenset[str]] = set()
    for alloc in allocations:
        if alloc.target not in events_by_id:
            raise _invalid("settlement_target_invalid", alloc.event_id, "settlement")
        allocated_pairs.add(frozenset((alloc.event_id, alloc.target)))

    linked_pairs: set[frozenset[str]] = set()
    for event_id in sorted(events_by_id):
        event = events_by_id[event_id]
        links = event.get("links")
        if not isinstance(links, list):
            continue
        for link in links:
            if not isinstance(link, dict) or link.get("kind") != "settles":
                continue
            target = link.get("target")
            if not isinstance(target, str) or target not in events_by_id or target == event_id:
                raise _invalid("settlement_target_invalid", event_id, "links")
            pair = frozenset((event_id, target))
            linked_pairs.add(pair)
            if pair not in allocated_pairs:
                outcome.add_pending(event_id, "fact_unconfirmed", "settlement_allocation_unproven")

    for pair in allocated_pairs:
        if pair not in linked_pairs:
            source = sorted(pair)[0]
            outcome.add_hard(_invalid("settlement_link_missing", source, "links"))


@dataclass
class _AllocationState:
    repay_totals: dict[tuple[str, str], Decimal]
    consume_totals: dict[tuple[str, str], Decimal]
    repay_roles: dict[tuple[str, str], _Role]
    consume_roles: dict[tuple[str, str], _Role]
    blocked_repay: set[tuple[str, str]]
    blocked_consume: set[tuple[str, str]]
    used_refs: dict[str, _Allocation]
    seen_pairs: set[tuple[str, str, str, str]]
    role_cache: dict[tuple[str, str, str], _Role]

    @classmethod
    def create(cls) -> _AllocationState:
        return cls(
            repay_totals={},
            consume_totals={},
            repay_roles={},
            consume_roles={},
            blocked_repay=set(),
            blocked_consume=set(),
            used_refs={},
            seen_pairs=set(),
            role_cache={},
        )


def _get_role(
    state: _AllocationState,
    event: dict[str, Any],
    item: dict[str, Any],
    *,
    role: str,
    declaration_event: str,
    ledger: dict[str, Any] | None,
) -> _Role:
    event_id = str(event.get("decision_id", ""))
    item_id = str(item.get("item_id", ""))
    key = (event_id, item_id, role)
    cached = state.role_cache.get(key)
    if cached is not None:
        return cached
    resolved = _resolve_role(
        event,
        item,
        role=role,
        declaration_event=declaration_event,
        ledger=ledger,
    )
    state.role_cache[key] = resolved
    return resolved


def _process_allocation(
    alloc: _Allocation,
    *,
    events_by_id: dict[str, dict[str, Any]],
    records_by_ref: dict[str, dict[str, str]],
    state: _AllocationState,
    outcome: _Outcome,
    ledger: dict[str, Any] | None,
) -> None:
    pair_key = (alloc.event_id, alloc.item_id, alloc.target, alloc.target_item)
    if pair_key in state.seen_pairs:
        outcome.add_hard(_invalid("settlement_allocation_duplicate", alloc.event_id, "settlement"))
        return
    state.seen_pairs.add(pair_key)
    if alloc.amount_ref in state.used_refs:
        outcome.add_hard(_invalid("settlement_allocation_duplicate", alloc.event_id, "settlement"))
        return
    state.used_refs[alloc.amount_ref] = alloc

    source_event = events_by_id.get(alloc.event_id)
    target_event = events_by_id.get(alloc.target)
    if source_event is None or target_event is None:
        outcome.add_hard(_invalid("settlement_target_invalid", alloc.event_id, "settlement"))
        return
    source_item = _items_by_id(source_event).get(alloc.item_id)
    target_item = _items_by_id(target_event).get(alloc.target_item)
    if source_item is None or target_item is None:
        outcome.add_hard(_invalid("settlement_item_invalid", alloc.event_id, "settlement"))
        return
    owned_refs = set(_item_refs(source_item)) | set(_item_refs(target_item))
    if alloc.amount_ref not in owned_refs:
        outcome.add_hard(_invalid("settlement_amount_not_owned", alloc.event_id, "amount_from"))
        return

    source_key = (alloc.event_id, alloc.item_id)
    target_key = (alloc.target, alloc.target_item)
    try:
        currency, amount = _record_pair(
            records_by_ref,
            alloc.amount_ref,
            alloc.amount_field,
            event_id=alloc.event_id,
        )
        repay = _get_role(
            state,
            source_event,
            source_item,
            role="repayment",
            declaration_event=alloc.event_id,
            ledger=ledger,
        )
        consume = _get_role(
            state,
            target_event,
            target_item,
            role="consumption",
            declaration_event=alloc.event_id,
            ledger=ledger,
        )
        if repay.account_id != consume.account_id:
            raise Problem("settlement_account_mismatch", 5, ref=alloc.event_id, field="settlement")
        if repay.currency != consume.currency or currency != repay.currency:
            raise Problem("settlement_currency_mismatch", 5, ref=alloc.event_id, field="settlement")
        if amount > repay.amount or amount > consume.amount:
            raise Problem("settlement_overallocated", 5, ref=alloc.event_id, field="amount_from")
    except _Pending as pending:
        outcome.add_pending(alloc.event_id, pending.cause, pending.code)
        state.blocked_repay.add(source_key)
        state.blocked_consume.add(target_key)
        return
    except Problem as problem:
        outcome.add_hard(problem)
        return

    state.repay_roles[source_key] = repay
    state.consume_roles[target_key] = consume
    state.repay_totals[source_key] = state.repay_totals.get(source_key, _ZERO) + amount
    state.consume_totals[target_key] = state.consume_totals.get(target_key, _ZERO) + amount


def _check_allocation_totals(state: _AllocationState, outcome: _Outcome) -> None:
    for key, repay in sorted(state.repay_roles.items()):
        if key in state.blocked_repay:
            continue
        total = state.repay_totals.get(key, _ZERO)
        if total > repay.amount:
            outcome.add_hard(Problem("settlement_overallocated", 5, ref=key[0], field="amount"))
        elif total < repay.amount:
            outcome.add_pending(key[0], "fact_unconfirmed", "settlement_principal_unallocated")
    for key, consume in sorted(state.consume_roles.items()):
        if key in state.blocked_consume:
            continue
        total = state.consume_totals.get(key, _ZERO)
        if total > consume.amount:
            outcome.add_hard(Problem("settlement_overallocated", 5, ref=key[0], field="amount"))
        # A non-zero remainder is an outstanding consumption balance.  It is
        # never silently treated as a fee or as fully settled: fees must stay
        # in separate items, and full allocation to the purchase is only
        # proven when the exact allocation sum reaches its amount.


# ---------------------------------------------------------------------------
# Fund-internal proof
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _LegSide:
    ref: str
    field: str
    amount: Decimal
    currency: str
    direction: str
    day: Any
    record_id: str


def _validate_leg(
    leg: _Leg,
    *,
    records_by_ref: dict[str, dict[str, str]],
    event_id: str,
    expected_direction: str,
) -> _LegSide:
    row = records_by_ref.get(leg.ref)
    if not isinstance(row, dict):
        raise Problem("fund_internal_evidence_missing", 5, ref=event_id, field="fund_internal")
    try:
        money = parse_record_money(row, leg.ref)
    except Problem as exc:
        if exc.exit_code == 6:
            raise _Pending("fund_internal_unproven", field_name="fund_internal") from None
        raise
    pair = money.pairs.get(leg.field)
    if pair is None:
        raise _Pending("fund_internal_unproven", field_name="fund_internal")
    for other_field, other in money.pairs.items():
        if other_field == leg.field:
            continue
        if other.currency == pair.currency and other.value != pair.value:
            raise Problem("fund_internal_leg_mismatch", 5, ref=event_id, field="fund_internal")
    if pair.value <= _ZERO:
        raise _Pending("fund_internal_unproven", field_name="fund_internal")
    direction = row.get("direction", "")
    if direction not in EXPLICIT_DIRECTIONS:
        raise _Pending("fund_internal_direction_unproven", field_name="direction")
    if direction != expected_direction:
        raise Problem("fund_internal_leg_mismatch", 5, ref=event_id, field="fund_internal")
    try:
        day = record_day_for_same_event(row, leg.ref)
    except Problem as exc:
        if exc.exit_code == 6:
            raise _Pending("fund_internal_date_unproven", field_name="occurred_at") from None
        raise
    return _LegSide(
        ref=leg.ref,
        field=leg.field,
        amount=pair.value,
        currency=pair.currency,
        direction=direction,
        day=day,
        record_id=row.get("record_id", ""),
    )


def _validate_fund_proof(
    proof: _FundProof,
    events_by_id: dict[str, dict[str, Any]],
    records_by_ref: dict[str, dict[str, str]],
    outcome: _Outcome,
) -> None:
    event = events_by_id.get(proof.event_id)
    if event is None:
        outcome.add_hard(_invalid("fund_internal_item_invalid", proof.event_id, "fund_internal"))
        return
    item = _items_by_id(event).get(proof.item_id)
    if item is None:
        outcome.add_hard(_invalid("fund_internal_item_invalid", proof.event_id, "fund_internal"))
        return
    item_kind = item.get("kind")
    if item_kind == "pending":
        outcome.add_pending(proof.event_id, "fact_unconfirmed", "fund_internal_unproven")
        return
    if item_kind == "existing":
        outcome.add_pending(proof.event_id, "unsupported_expression", "fund_internal_unsupported")
        return
    if item_kind not in {"new", "net"}:
        outcome.add_hard(_invalid("fund_internal_role_invalid", proof.event_id, "fund_internal"))
        return
    spec = item.get("transaction")
    if not isinstance(spec, dict) or spec.get("type") != "transfer":
        outcome.add_hard(_invalid("fund_internal_role_invalid", proof.event_id, "fund_internal"))
        return
    if spec.get("amount_from") != f"{proof.source.ref}.{proof.source.field}":
        outcome.add_hard(_invalid("fund_internal_leg_mismatch", proof.event_id, "fund_internal"))
        return
    refs = set(_item_refs(item))
    if proof.source.ref not in refs or proof.destination.ref not in refs:
        outcome.add_hard(_invalid("fund_internal_leg_invalid", proof.event_id, "fund_internal"))
        return
    try:
        from_side = _validate_leg(
            proof.source,
            records_by_ref=records_by_ref,
            event_id=proof.event_id,
            expected_direction="out",
        )
        to_side = _validate_leg(
            proof.destination,
            records_by_ref=records_by_ref,
            event_id=proof.event_id,
            expected_direction="in",
        )
        if (
            from_side.amount != to_side.amount
            or from_side.currency != to_side.currency
            or from_side.day != to_side.day
            or (from_side.record_id != "" and from_side.record_id == to_side.record_id)
        ):
            raise Problem(
                "fund_internal_leg_mismatch", 5, ref=proof.event_id, field="fund_internal"
            )
        resolved = _output_tx(event, item)
        if resolved is None:
            raise _Pending("fund_internal_unproven", field_name="outputs")
        _part, tx = resolved
        if tx.get("type") != "transfer":
            raise Problem(
                "fund_internal_role_invalid", 5, ref=proof.event_id, field="fund_internal"
            )
        tx_amount = _tx_amount(tx, event_id=proof.event_id, field_name="fund_internal")
        tx_currency = _tx_currency(tx, event_id=proof.event_id, field_name="fund_internal")
        if tx_amount != from_side.amount or tx_currency != from_side.currency:
            raise Problem(
                "fund_internal_leg_mismatch", 5, ref=proof.event_id, field="fund_internal"
            )
        source_id = _require_side_id(
            tx.get("source"),
            event_id=proof.event_id,
            field_name="fund_internal",
            code="fund_internal_account_unmapped",
        )
        destination_id = _require_side_id(
            tx.get("destination"),
            event_id=proof.event_id,
            field_name="fund_internal",
            code="fund_internal_account_unmapped",
        )
        if source_id == destination_id:
            raise Problem(
                "fund_internal_scope_invalid", 5, ref=proof.event_id, field="fund_internal"
            )
    except _Pending as pending:
        outcome.add_pending(proof.event_id, pending.cause, pending.code)
        return
    except Problem as problem:
        outcome.add_hard(problem)
        return


def _has_positive_output(event: dict[str, Any], item: dict[str, Any]) -> bool:
    try:
        for _part, tx in _iter_outputs(event, item):
            amount = _tx_amount(tx, event_id=str(event.get("decision_id", "")), field_name="amount")
            if amount > _ZERO:
                return True
    except Problem:
        return False
    return False


def _check_implicit_fund_internal(
    events_by_id: dict[str, dict[str, Any]],
    proofs_by_item: dict[tuple[str, str], _FundProof],
    outcome: _Outcome,
) -> None:
    for event_id in sorted(events_by_id):
        event = events_by_id[event_id]
        for item_id, item in sorted(_items_by_id(event).items()):
            basis = item.get("basis")
            if not isinstance(basis, dict) or basis.get("semantic") != "fund_internal":
                continue
            if not _has_positive_output(event, item):
                continue
            if (event_id, item_id) not in proofs_by_item:
                outcome.add_pending(event_id, "fact_unconfirmed", "fund_internal_unproven")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def validate_settlements(
    events: list[dict[str, Any]],
    records_by_ref: dict[str, dict[str, str]],
    *,
    ledger: dict[str, Any] | None = None,
) -> dict[str, dict[str, list[str]]]:
    """Validate cross-event credit settlement and fund-internal proofs.

    Returns only pending additions keyed by event id.  Hard semantic
    contradictions raise :class:`Problem` with exit code 5.
    """
    if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
        raise Problem("invalid_event_view", 5, field="events")
    if not isinstance(records_by_ref, dict):
        raise Problem("invalid_records", 5, field="records")

    events_by_id = _index_events(events)
    allocations: list[_Allocation] = []
    proofs: list[_FundProof] = []
    for event_id in sorted(events_by_id):
        event = events_by_id[event_id]
        if "settlement" in event and event.get("settlement") is not None:
            allocations.extend(_parse_settlement(event_id, event["settlement"]))
        if "fund_internal" in event and event.get("fund_internal") is not None:
            proofs.append(_parse_fund_internal(event_id, event["fund_internal"]))

    outcome = _Outcome()
    _check_settles_coverage(events_by_id, allocations, outcome)

    state = _AllocationState.create()
    for alloc in sorted(
        allocations,
        key=lambda item: (
            item.event_id,
            item.item_id,
            item.target,
            item.target_item,
            item.amount_ref,
            item.amount_field,
        ),
    ):
        try:
            _process_allocation(
                alloc,
                events_by_id=events_by_id,
                records_by_ref=records_by_ref,
                state=state,
                outcome=outcome,
                ledger=ledger,
            )
        except Problem as problem:
            outcome.add_hard(problem)
    _check_allocation_totals(state, outcome)

    proofs_by_item: dict[tuple[str, str], _FundProof] = {}
    for proof in sorted(
        proofs,
        key=lambda item: (
            item.event_id,
            item.item_id,
            item.source.ref,
            item.destination.ref,
        ),
    ):
        key = (proof.event_id, proof.item_id)
        if key in proofs_by_item:
            outcome.add_hard(_invalid("fund_internal_duplicate", proof.event_id, "fund_internal"))
            continue
        proofs_by_item[key] = proof
        _validate_fund_proof(proof, events_by_id, records_by_ref, outcome)

    _check_implicit_fund_internal(events_by_id, proofs_by_item, outcome)
    return outcome.finish()
