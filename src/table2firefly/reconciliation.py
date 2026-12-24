"""Aggregate fund-income reconciliation for /2 ``reconciliation_only`` items.

Pure offline shape/resolution for ``aggregate_fund_income`` (0.2.1): Alipay
neutral fund/wealth-wallet income, exact raw basis literal, asset-account and
currency binding with fixed-precision text, and exact selected-item totals.
Hard contradictions exit 5 before insufficient evidence (exit 6); a missing
asset-account mapping is ``account_unmapped`` (6). No I/O, network or approvals.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, cast

from .models import Problem
from .money_proofs import (
    format_time,
    is_currency,
    is_id,
    is_key,
    parse_record_money,
    require_record_row,
)

ITEM_KIND = "reconciliation_only"
POLICY = "aggregate_fund_income"
RESULT = "asset_reviewed"
_KEYS = frozenset(
    ["item_id", "kind", "refs", "primary", "amount_from", "asset_account_id", "policy", "basis"]
)
_BASIS_KEYS = frozenset({"field", "equals", "semantic"})
_INCOME_SUFFIXES = ("收益发放", "收益到账", "收益入账", "收益")
_SEPARATORS = ("", "-", "—", " ")
_WALLET_PRODUCTS = frozenset({"余额宝", "零钱通", "理财通"})
_FORBIDDEN = (
    "赎回",
    "申购",
    "转入",
    "转出",
    "退款",
    "手续费",
    "服务费",
    "费用",
    "提现",
    "消费",
    "分红",
)
_PLACEHOLDER_IDS = frozenset(
    {
        "",
        "-",
        "--",
        "—",
        "/",
        "n/a",
        "na",
        "null",
        "none",
        "unknown",
        "未知",
        "无",
        "0",
        "placeholder",
        "占位",
        "待定",
    }
)
_MAX_AMOUNT = Decimal("10019092020")
_AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _is_item_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value == value.strip()
        and _CONTROL_RE.search(value) is None
    )


def _is_placeholder_id(value: str) -> bool:
    text = value.strip()
    if text.casefold() in _PLACEHOLDER_IDS:
        return True
    if not text or set(text) <= {"0"}:
        return True
    if len(text) >= 4 and len(set(text.casefold())) == 1:
        return True
    return all(char in "*-_/0 " for char in text)


def _digit_count(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    scale = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    return len(value.as_tuple().digits) + scale


def validate_shape(item: dict[str, Any]) -> None:
    """Validate the exact frozen shape of a ``reconciliation_only`` item."""
    if not isinstance(item, dict) or set(item) != _KEYS:
        field = "item"
        if isinstance(item, dict):
            missing = sorted(_KEYS - set(item))
            if missing:
                field = missing[0]
        raise Problem("invalid_reconciliation", 5, field=field)
    item_id = item.get("item_id")
    ref = item_id if isinstance(item_id, str) else ""
    if not _is_item_id(item_id):
        raise Problem("invalid_reconciliation", 5, ref=ref, field="item_id")
    assert isinstance(item_id, str)
    if item.get("kind") != ITEM_KIND:
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="kind")
    refs = item.get("refs")
    if not isinstance(refs, list) or len(refs) != 1 or not is_key(refs[0]):
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="refs")
    ref_name = refs[0]
    assert isinstance(ref_name, str)
    if item.get("primary") != ref_name:
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="primary")
    if item.get("amount_from") != f"{ref_name}.amount":
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="amount_from")
    if not is_id(item.get("asset_account_id")):
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="asset_account_id")
    if item.get("policy") != POLICY:
        raise Problem("invalid_reconciliation", 5, ref=item_id, field="policy")
    basis = item.get("basis")
    if not isinstance(basis, dict) or set(basis) != _BASIS_KEYS:
        raise Problem("invalid_basis", 5, ref=item_id, field="basis")
    field_name, equals, semantic = (basis.get("field"), basis.get("equals"), basis.get("semantic"))
    if not isinstance(equals, str) or not 0 < len(equals) <= 255 or "\x00" in equals:
        raise Problem("invalid_basis", 5, ref=item_id, field="basis")
    if field_name != "item_raw" or semantic != "fund_income" or "收益" not in equals:
        raise Problem("basis_semantic_invalid", 5, ref=item_id, field="basis")


def _is_supported_product(name: str) -> bool:
    return name in _WALLET_PRODUCTS or (len(name) > 2 and name.endswith("基金"))


def _allowed_item_texts(product: str) -> set[str]:
    return {
        product + separator + suffix for separator in _SEPARATORS for suffix in _INCOME_SUFFIXES
    }


def _check_hard(
    row: dict[str, str],
    item: dict[str, Any],
    ref: str,
    source: str,
    records_by_ref: dict[str, dict[str, str]],
) -> None:
    direction = row.get("direction", "")
    if direction in {"in", "out"}:
        raise Problem("reconciliation_direction_conflict", 5, ref=ref, field="direction")
    if row.get("direction_raw", "").strip() not in {"", "不计收支"}:
        raise Problem("evidence_raw_conflict", 5, ref=ref, field="direction_raw")
    if row.get("related_id", "").strip():
        raise Problem("reconciliation_event_conflict", 5, ref=ref, field="related_id")
    if row.get("related_id_raw", "").strip():
        raise Problem("reconciliation_event_conflict", 5, ref=ref, field="related_id_raw")

    item_raw = row.get("item_raw", "")
    item_text = item_raw.strip()
    method = row.get("method_raw", "").strip()
    counterparty = row.get("counterparty_raw", "").strip()
    for field_name, text in (
        ("item_raw", item_text),
        ("method_raw", method),
        ("counterparty_raw", counterparty),
    ):
        if any(marker in text for marker in _FORBIDDEN):
            raise Problem("reconciliation_event_conflict", 5, ref=ref, field=field_name)

    status = row.get("status_raw", "").strip()
    if status != "" and status != "交易成功":
        raise Problem("reconciliation_status_conflict", 5, ref=ref, field="status_raw")
    category = row.get("category_raw", "").strip()
    if category != "" and category != "投资理财":
        raise Problem("reconciliation_category_conflict", 5, ref=ref, field="category_raw")

    if method != "" and counterparty != "" and method != counterparty:
        field_name = "method_raw" if not _is_supported_product(method) else "counterparty_raw"
        raise Problem("reconciliation_product_conflict", 5, ref=ref, field=field_name)
    if (
        method != ""
        and method == counterparty
        and _is_supported_product(method)
        and item_text != ""
        and item_text not in _allowed_item_texts(method)
    ):
        raise Problem("reconciliation_event_conflict", 5, ref=ref, field="item_raw")

    if item_raw != "" and item_raw != item["basis"]["equals"]:
        raise Problem("basis_mismatch", 5, ref=ref, field="item_raw")

    transaction_id = row.get("transaction_id", "").strip()
    raw_transaction = row.get("transaction_id_raw", "").strip(" \t")
    if raw_transaction != "" and raw_transaction != transaction_id:
        raise Problem("evidence_raw_conflict", 5, ref=ref, field="transaction_id_raw")
    order_id = row.get("order_id", "").strip()
    raw_order = row.get("order_id_raw", "").strip(" \t")
    if raw_order != "" and order_id != "" and raw_order != order_id:
        raise Problem("evidence_raw_conflict", 5, ref=ref, field="order_id_raw")
    has_real_order_id = order_id != "" and not _is_placeholder_id(order_id)
    for other_ref, other in records_by_ref.items():
        if other_ref == ref or not isinstance(other, dict):
            continue
        other_id = other.get("transaction_id", "")
        if (
            other.get("source", "") == source
            and transaction_id != ""
            and isinstance(other_id, str)
            and other_id.strip() == transaction_id
        ):
            raise Problem("reconciliation_duplicate_source_id", 5, ref=ref, field="transaction_id")
        other_related = other.get("related_id", "")
        other_related_raw = other.get("related_id_raw", "")
        if transaction_id != "" and any(
            isinstance(value, str) and value.strip() == transaction_id
            for value in (other_related, other_related_raw)
        ):
            raise Problem("reconciliation_duplicate_source_id", 5, ref=ref, field="related_id")
        other_order = other.get("order_id", "")
        other_order_raw = other.get("order_id_raw", "")
        if has_real_order_id and any(
            isinstance(value, str) and value.strip() == order_id
            for value in (other_order, other_order_raw)
        ):
            raise Problem("reconciliation_duplicate_source_id", 5, ref=ref, field="order_id")


def _money_parts(row: dict[str, str], ref: str) -> tuple[Decimal | None, str | None]:
    money = parse_record_money(row, ref)
    if len(money.currencies()) > 1 or "foreign_amount" in money.pairs:
        raise Problem("reconciliation_currency_conflict", 5, ref=ref, field="currency_code")
    pair = money.pairs.get("amount")
    actual = money.pairs.get("actual_amount")
    if pair is not None:
        if actual is not None and (actual.value != pair.value or actual.currency != pair.currency):
            raise Problem("amount_basis_conflict", 5, ref=ref, field="actual_amount")
        if pair.value >= _MAX_AMOUNT:
            raise Problem("reconciliation_amount_out_of_range", 5, ref=ref, field="amount")
        return pair.value, pair.currency
    return None, None


def _find_ledger_account(ledger: dict[str, Any], asset_account_id: str) -> dict[str, Any] | None:
    accounts = ledger.get("accounts") if isinstance(ledger, dict) else None
    if isinstance(accounts, list):
        for entry in accounts:
            if isinstance(entry, dict) and entry.get("id") == asset_account_id:
                return entry
    return None


def _find_currency_places(ledger: dict[str, Any], currency: str) -> int | None:
    currencies = ledger.get("currencies") if isinstance(ledger, dict) else None
    if isinstance(currencies, list):
        for entry in currencies:
            if isinstance(entry, dict) and entry.get("code") == currency:
                places = entry.get("decimal_places")
                if isinstance(places, int) and not isinstance(places, bool) and places >= 0:
                    return places
    return None


def _quantize_exact(value: Decimal, places: int, ref: str) -> str:
    with localcontext() as context:
        context.prec = max(50, _digit_count(value) + places + 10)
        quantum = Decimal(1).scaleb(-places)
        quantized = value.quantize(quantum)
        if quantized != value:
            raise Problem("reconciliation_amount_precision", 5, ref=ref, field="amount")
        return format(quantized, "f")


def resolve(
    item: dict[str, Any],
    records_by_ref: dict[str, dict[str, str]],
    ledger: dict[str, Any],
) -> dict[str, str]:
    """Resolve one validated item to fixed-precision amount and currency text."""
    validate_shape(item)
    ref = item["refs"][0]
    account = _find_ledger_account(ledger, item["asset_account_id"])
    if not isinstance(records_by_ref, dict) or records_by_ref.get(ref) is None:
        if account is not None and account.get("type") != "asset":
            raise Problem("reconciliation_account_invalid", 5, ref=ref, field="asset_account_id")
        raise Problem("reconciliation_record_unproven", 6, ref=ref, field="records_by_ref")
    row = require_record_row(records_by_ref[ref], ref)
    source = row.get("source", "")
    _check_hard(row, item, ref, source, records_by_ref)
    if account is not None and account.get("type") != "asset":
        raise Problem("reconciliation_account_invalid", 5, ref=ref, field="asset_account_id")
    account_currency = account.get("currency_code") if account is not None else None
    has_account_currency = isinstance(account_currency, str) and account_currency != ""

    money_error: Problem | None = None
    value: Decimal | None = None
    currency: str | None = None
    try:
        value, currency = _money_parts(row, ref)
    except Problem as exc:
        if exc.exit_code != 6:
            raise
        money_error = exc

    raw_currency = row.get("currency", "")
    effective_currency = (
        currency if currency is not None else (raw_currency if is_currency(raw_currency) else None)
    )
    if (
        has_account_currency
        and effective_currency is not None
        and account_currency != effective_currency
    ):
        raise Problem("reconciliation_currency_mismatch", 5, ref=ref, field="currency_code")

    places: int | None = None
    amount_text: str | None = None
    if value is not None and currency is not None:
        places = _find_currency_places(ledger, currency)
        if places is not None:
            amount_text = _quantize_exact(value, places, ref)

    if money_error is not None:
        raise money_error

    if value is not None and currency is not None:
        if account is None:
            raise Problem("account_unmapped", 6, ref=ref, field="asset_account_id")
        if not has_account_currency:
            raise Problem("account_unmapped", 6, ref=ref, field="currency_code")
        if places is None:
            raise Problem("currency_unmapped", 6, ref=ref, field="currency_code")

    if source != "alipay":
        raise Problem("reconciliation_source_unsupported", 6, ref=ref, field="source")

    if row.get("direction", "") != "neutral":
        raise Problem("reconciliation_direction_unproven", 6, ref=ref, field="direction")
    if row.get("status_raw", "").strip() == "":
        raise Problem("reconciliation_status_unproven", 6, ref=ref, field="status_raw")
    if row.get("category_raw", "").strip() == "":
        raise Problem("reconciliation_category_unproven", 6, ref=ref, field="category_raw")
    if row.get("item_raw", "") == "":
        raise Problem("basis_unproven", 6, ref=ref, field="item_raw")
    if row.get("item_raw", "").strip() == "":
        raise Problem("reconciliation_income_unproven", 6, ref=ref, field="item_raw")
    if row.get("method_raw", "").strip() == "":
        raise Problem("reconciliation_product_unproven", 6, ref=ref, field="method_raw")
    if row.get("counterparty_raw", "").strip() == "":
        raise Problem("reconciliation_product_unproven", 6, ref=ref, field="counterparty_raw")
    if not _is_supported_product(row.get("method_raw", "").strip()):
        raise Problem("reconciliation_product_unproven", 6, ref=ref, field="method_raw")
    transaction_id = row.get("transaction_id", "").strip()
    if _is_placeholder_id(transaction_id):
        raise Problem("reconciliation_source_id_unproven", 6, ref=ref, field="transaction_id")
    if value is None or currency is None:
        raise Problem("amount_unproven", 6, ref=ref, field="amount")
    if value == 0:
        raise Problem("amount_not_positive", 6, ref=ref, field="amount")
    format_time(row, ref, "occurred_at", "time_precision", book=False)
    assert amount_text is not None
    return {"amount": amount_text, "currency_code": currency}


def summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum selected reconciliation-only audit items per currency, no rounding."""
    if not isinstance(items, list):
        raise Problem("invalid_reconciliation_summary", 5, field="items")
    selected: list[tuple[str, Decimal]] = []
    for entry in cast(list[Any], items):
        if not isinstance(entry, dict):
            continue
        if entry.get("status") != "selected" or entry.get("kind") != ITEM_KIND:
            continue
        reconciliation = entry.get("reconciliation")
        if not isinstance(reconciliation, dict):
            raise Problem("invalid_reconciliation_summary", 5, field="reconciliation")
        amount_text = reconciliation.get("amount")
        currency = reconciliation.get("currency_code")
        if not isinstance(amount_text, str) or _AMOUNT_RE.fullmatch(amount_text) is None:
            raise Problem("invalid_reconciliation_summary", 5, field="amount")
        try:
            value = Decimal(amount_text)
        except InvalidOperation:
            raise Problem("invalid_reconciliation_summary", 5, field="amount") from None
        if not value.is_finite():
            raise Problem("invalid_reconciliation_summary", 5, field="amount")
        if not is_currency(currency):
            raise Problem("invalid_reconciliation_summary", 5, field="currency_code")
        selected.append((currency, value))
    if not selected:
        return {"items": 0, "records": 0, "amounts": {}}
    max_digits = max(_digit_count(value) for _, value in selected)
    with localcontext() as context:
        context.prec = max(50, max_digits + len(selected) + 20)
        totals: dict[str, Decimal] = {}
        for currency, value in selected:
            totals[currency] = totals.get(currency, Decimal(0)) + value
        amounts = {currency: format(totals[currency], "f") for currency in sorted(totals)}
    return {"items": len(selected), "records": len(selected), "amounts": amounts}
