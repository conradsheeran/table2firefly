"""Synthetic contract tests for /2.1 purchase proof helpers.

All records, identifiers, accounts and merchants are fabricated.  Nothing reads
real statements, private snapshots, batches or samples.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from table2firefly.models import RECORD_COLUMNS, Problem, digest
from table2firefly.purchase_proofs import (
    independent_pair,
    order_part,
    platform_card_identity,
    resolve_set,
    set_anchor,
    validate_independence,
    validate_set_shape,
)

FIREFLY_KEYS = {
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
META_KEYS = {"_item_id", "_part"}


def expect_problem(call: Any, exit_code: int) -> Problem:
    with pytest.raises(Problem) as caught:
        call()
    assert caught.value.exit_code == exit_code
    assert isinstance(caught.value.code, str) and caught.value.code
    return caught.value


def _base(ref: str, source: str, file_id: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": f"rec-{ref}",
            "ref": ref,
            "file_id": file_id,
            "source": source,
            "variant": "synthetic",
            "source_file": f"synthetic-{source}.dat",
            "timezone": "Asia/Shanghai",
            "flags_json": "[]",
            "raw_cells_json": "[]",
        }
    )
    return row


def platform_row(
    ref: str,
    *,
    source: str = "alipay",
    file_id: str = "platform-file-1",
    day: str = "2026-10-01",
    time_text: str = "09:30:00",
    amount: str = "40.00",
    currency: str = "CNY",
    direction: str = "out",
    method: str = "工商银行储蓄卡(1111)",
    status: str = "交易成功",
    merchant: str = "合成商户A",
    transaction_id: str | None = None,
    order_id: str | None = None,
    flags_json: str = "[]",
    related_id: str = "",
    record_id: str | None = None,
    **fields: str,
) -> dict[str, str]:
    row = _base(ref, source, file_id)
    row.update(
        {
            "record_id": record_id or f"rec-{ref}",
            "occurred_at": f"{day}T{time_text}",
            "time_precision": "second",
            "amount": amount,
            "currency": currency,
            "direction": direction,
            "method_raw": method,
            "status_raw": status,
            "counterparty_raw": merchant,
            "transaction_id": f"TX-{ref}" if transaction_id is None else transaction_id,
            "order_id": f"ORD-{ref}" if order_id is None else order_id,
            "flags_json": flags_json,
            "related_id": related_id,
            "record_no": "1",
            "line_start": "5",
            "line_end": "5",
        }
    )
    row.update(fields)
    return row


def bank_row(
    ref: str,
    *,
    source: str = "icbc_cny",
    file_id: str = "bank-file-1",
    day: str = "2026-10-01",
    time_text: str = "09:00:00",
    amount: str = "40.00",
    currency: str = "CNY",
    direction: str = "out",
    line: str = "10",
    balance: str = "9960.00",
    balance_currency: str = "CNY",
    account_raw: str = "",
    record_id: str | None = None,
    **fields: str,
) -> dict[str, str]:
    row = _base(ref, source, file_id)
    row.update(
        {
            "record_id": record_id or f"rec-{ref}",
            "occurred_at": f"{day}T{time_text}" if time_text else day,
            "time_precision": "second" if time_text else "day",
            "actual_amount": amount,
            "actual_currency": currency,
            "direction": direction,
            "line_start": line,
            "line_end": line,
            "record_no": line,
            "balance": balance,
            "balance_currency": balance_currency,
            "account_raw": account_raw,
        }
    )
    row.update(fields)
    return row


def records(*rows: dict[str, str]) -> dict[str, dict[str, str]]:
    return {row["ref"]: row for row in rows}


def txn(
    ref: str,
    *,
    asset: str = "101",
    tx_type: str = "withdrawal",
    amount_field: str = "amount",
    date_field: str = "occurred_at",
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "type": tx_type,
        "source": {"id": asset},
        "destination": {"id": "201"},
        "amount_from": f"{ref}.{amount_field}",
        "date_from": f"{ref}.{date_field}",
        "description": "合成平台消费",
    }
    value.update(extra)
    return value


def order(ref: str, **kwargs: Any) -> dict[str, Any]:
    return {"ref": ref, "transaction": txn(ref, **kwargs)}


def set_item(
    *,
    item_id: str = "s1",
    refs: list[str] | None = None,
    bank_refs: list[str] | None = None,
    orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    bank_refs = ["b1", "b2"] if bank_refs is None else bank_refs
    orders = [order("o1"), order("o2")] if orders is None else orders
    return {
        "item_id": item_id,
        "kind": "equivalent_set",
        "refs": list(bank_refs) + [entry["ref"] for entry in orders] if refs is None else refs,
        "bank_refs": bank_refs,
        "orders": orders,
    }


def default_set_records() -> dict[str, dict[str, str]]:
    return records(
        bank_row("b1", amount="40.00", line="10", balance="9960.00"),
        bank_row("b2", amount="60.00", line="11", balance="9900.00"),
        platform_row("o1", amount="40.00", time_text="09:30:00", merchant="合成商户A"),
        platform_row("o2", amount="60.00", time_text="10:45:00", merchant="合成商户B"),
    )


def independence_case(
    *, ref: str = "r1", source: str = "alipay", **fields: str
) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    row = platform_row(ref, source=source, **fields)
    item = {
        "item_id": f"i-{ref}",
        "kind": "new",
        "refs": [ref],
        "primary": ref,
        "anchor": ref,
        "independence": {"order_ref": ref},
        "transaction": txn(ref),
    }
    return item, records(row)


def pair_case() -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, str]]]:
    left, left_rows = independence_case(ref="r1", time_text="09:00:00")
    right, right_rows = independence_case(ref="r2", time_text="10:00:00")
    return left, right, records(*left_rows.values(), *right_rows.values())


# ---------------------------------------------------------------------------
# Shape, anchor and part
# ---------------------------------------------------------------------------


def test_set_shape_accepts_exact_contract_and_shape_mutations_fail() -> None:
    validate_set_shape(set_item())

    def extra_primary(item: dict[str, Any], _rows: Any) -> None:
        item["primary"] = "o1"

    def one_order(item: dict[str, Any], _rows: Any) -> None:
        item["orders"] = [order("o1")]
        item["bank_refs"] = ["b1"]
        item["refs"] = ["b1", "o1"]

    def bank_count(item: dict[str, Any], _rows: Any) -> None:
        item["orders"] = [order("o1")]
        item["refs"] = ["b1", "b2", "o1"]

    def overlap(item: dict[str, Any], _rows: Any) -> None:
        item["bank_refs"] = ["b1", "o1"]

    def missing_ref(item: dict[str, Any], _rows: Any) -> None:
        item["refs"] = ["b1", "o1", "o2"]

    def bad_amount_ref(item: dict[str, Any], _rows: Any) -> None:
        item["orders"][0]["transaction"] = txn("o2")

    def bad_date(item: dict[str, Any], _rows: Any) -> None:
        item["orders"][0]["transaction"] = txn("o1", date_field="booked_at")

    def foreign(item: dict[str, Any], _rows: Any) -> None:
        item["orders"][0]["transaction"] = txn("o1", foreign_from="o2.amount")

    def deposit(item: dict[str, Any], _rows: Any) -> None:
        item["orders"][0]["transaction"] = txn("o1", tx_type="deposit")

    def extra_order_key(item: dict[str, Any], _rows: Any) -> None:
        item["orders"][0]["note"] = "x"

    for case in (
        extra_primary,
        one_order,
        bank_count,
        overlap,
        missing_ref,
        bad_amount_ref,
        bad_date,
        foreign,
        deposit,
        extra_order_key,
    ):
        bad = copy.deepcopy(set_item())
        case(bad, None)
        expect_problem(lambda bad=bad: validate_set_shape(bad), 5)


def test_set_anchor_and_order_part_are_deterministic() -> None:
    rows = default_set_records()
    rows["o1"]["record_id"] = "rec-z"
    rows["o2"]["record_id"] = "rec-a"
    assert set_anchor(set_item(), rows) == "o2"
    assert order_part(rows["o2"]) == "order_" + digest(["t2f-order/1", "rec-a"])
    expect_problem(lambda: order_part({**rows["o2"], "record_id": ""}), 5)
    duplicate = copy.deepcopy(rows)
    duplicate["o1"]["record_id"] = duplicate["o2"]["record_id"]
    expect_problem(lambda: set_anchor(set_item(), duplicate), 5)


# ---------------------------------------------------------------------------
# resolve_set
# ---------------------------------------------------------------------------


def test_resolve_set_emits_movement_transactions_and_preserves_inputs() -> None:
    rows = default_set_records()
    item = set_item()
    snapshot = copy.deepcopy((item, rows))
    out = resolve_set(item, rows, "d1")
    assert (item, rows) == snapshot
    assert len(out) == 2
    all_ids = sorted(row["record_id"] for row in rows.values())
    for tx, order_ref, amount in zip(out, ("o1", "o2"), ("40.00", "60.00"), strict=True):
        assert set(tx) == FIREFLY_KEYS | META_KEYS
        assert tx["decision_id"] == "d1"
        assert tx["record_ids"] == all_ids
        assert tx["_item_id"] == "s1"
        assert tx["_part"] == order_part(rows[order_ref])
        assert tx["amount"] == amount
        assert tx["currency_code"] == "CNY"
        assert tx["type"] == "withdrawal"
        assert tx["source"] == {"id": "101"}
        assert tx["external_id"] == ""
        assert tx["identity_scope"] == "batch_only"


def test_resolve_set_accepts_wechat_success_normalized_time_and_bank_variants() -> None:
    rows = records(
        bank_row("b1", amount="40.00", line="10", balance="9960.00"),
        bank_row("b2", amount="60.00", line="11", balance="9900.00"),
        platform_row(
            "o1",
            source="wechat",
            file_id="wechat-file-1",
            amount="40.00",
            status="支付成功",
            method="工商银行储蓄卡(1111)",
            flags_json='["time_seconds_normalized"]',
            time_text="09:30:00",
            merchant="合成商户A",
        ),
        platform_row(
            "o2",
            source="wechat",
            file_id="wechat-file-1",
            amount="60.00",
            status="支付成功",
            method="中国工商银行(1111)",
            flags_json='["time_seconds_normalized"]',
            time_text="09:30:00",
            merchant="合成商户B",
        ),
    )
    assert [tx["amount"] for tx in resolve_set(set_item(), rows, "d1")] == ["40.00", "60.00"]


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_resolve_set_rejects_credit_card_in_any_order(reverse: bool) -> None:
    rows = default_set_records()
    rows["o1"]["method_raw"] = "工商银行(1111)"
    rows["o2"]["method_raw"] = "工商银行信用卡(1111)"
    orders = [order("o1"), order("o2")]
    if reverse:
        orders.reverse()
    expect_problem(lambda: resolve_set(set_item(orders=orders), rows, "d1"), 5)


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_resolve_set_unknown_and_debit_card_candidate_scan_is_order_independent(
    reverse: bool,
) -> None:
    rows = default_set_records()
    rows["o1"]["method_raw"] = "工商银行(1111)"
    rows["o2"]["method_raw"] = "工商银行储蓄卡(1111)"
    rows["x1"] = platform_row(
        "x1", amount="40.00", method="工商银行(1111)", transaction_id="TX-X", order_id="ORD-X"
    )
    orders = [order("o1"), order("o2")]
    if reverse:
        orders.reverse()
    item = set_item(orders=orders)
    candidates: set[str] = set()
    expect_problem(lambda: resolve_set(item, rows, "d1", candidate_refs=candidates), 6)
    assert candidates == {"x1"}
    rows.pop("x1")
    assert len(resolve_set(item, rows, "d1")) == 2


HARD_SET_CASES = [
    ("different_day", lambda item, rows: rows["o2"].update(occurred_at="2026-10-02T10:45:00")),
    ("bank_direction", lambda item, rows: rows["b2"].update(direction="in")),
    ("bank_source_invalid", lambda item, rows: rows["b2"].update(source="alipay")),
    ("amount_multiset", lambda item, rows: rows["o2"].update(amount="59.00")),
    ("currency", lambda item, rows: rows["o2"].update(currency="USD")),
    ("asset_mismatch", lambda item, rows: item["orders"].__setitem__(1, order("o2", asset="102"))),
    ("bank_file", lambda item, rows: rows["b2"].update(file_id="other-bank")),
    ("refund", lambda item, rows: rows["o2"].update(status_raw="退款成功")),
    (
        "duplicate_tx_id",
        lambda item, rows: rows["o2"].update(transaction_id=rows["o1"]["transaction_id"]),
    ),
    ("duplicate_order_id", lambda item, rows: rows["o2"].update(order_id=rows["o1"]["order_id"])),
    (
        "instrument_conflict",
        lambda item, rows: rows["o2"].update(method_raw="建设银行储蓄卡(2222)"),
    ),
    ("placeholder_id", lambda item, rows: rows["o2"].update(order_id="-")),
    ("related_id", lambda item, rows: rows["o1"].update(related_id=rows["o2"]["transaction_id"])),
    ("duplicate_bank_line", lambda item, rows: rows["b2"].update(line_start="10", line_end="10")),
    ("balance_currency_conflict", lambda item, rows: rows["b2"].update(balance_currency="USD")),
    ("balance_conflict", lambda item, rows: rows["b2"].update(balance_raw="1.00")),
    ("account_tail_conflict", lambda item, rows: rows["b1"].update(account_raw="6222******9999")),
    (
        "bank_source_mismatch",
        lambda item, rows: rows["o1"].update(method_raw="建设银行储蓄卡(1111)"),
    ),
    (
        "credit_card_with_bank",
        lambda item, rows: rows["o1"].update(method_raw="工商银行信用卡(1111)"),
    ),
    (
        "generic_plus_closed",
        lambda item, rows: (
            rows["o1"].update(method_raw="余额宝"),
            rows["o2"].update(status_raw="交易关闭"),
        ),
    ),
    (
        "hard_over_soft",
        lambda item, rows: (
            rows["o1"].update(method_raw="余额宝"),
            rows["o2"].update(occurred_at="2026-10-02T10:45:00"),
        ),
    ),
]


@pytest.mark.parametrize("name,mutate", HARD_SET_CASES, ids=[case[0] for case in HARD_SET_CASES])
def test_resolve_set_hard_contradictions_exit_five(name: str, mutate: Any) -> None:
    item = set_item(orders=[order("o1"), order("o2")])
    rows = default_set_records()
    mutate(item, rows)
    expect_problem(lambda: resolve_set(item, rows, "d1"), 5)


SOFT_SET_CASES = [
    ("generic_instrument", lambda item, rows: rows["o1"].update(method_raw="合成方式")),
    (
        "same_time_same_merchant",
        lambda item, rows: rows["o2"].update(
            occurred_at=rows["o1"]["occurred_at"], counterparty_raw=rows["o1"]["counterparty_raw"]
        ),
    ),
    ("missing_tx_id", lambda item, rows: rows["o2"].update(transaction_id="")),
    ("missing_balance_currency", lambda item, rows: rows["b2"].update(balance_currency="")),
    (
        "same_balances_distinct_lines",
        lambda item, rows: rows["b2"].update(balance=rows["b1"]["balance"]),
    ),
    (
        "missing_row_identity",
        lambda item, rows: [
            rows[ref].update(line_start="", line_end="", record_no="", sheet_row="")
            for ref in ("b1", "b2")
        ],
    ),
    ("missing_balance", lambda item, rows: rows["b2"].update(balance="")),
    (
        "bank_candidate_unclaimed",
        lambda item, rows: rows.update(
            x1=bank_row("x1", amount="40.00", line="12", balance="9920.00")
        ),
    ),
    (
        "platform_candidate_unclaimed",
        lambda item, rows: rows.update(
            x1=platform_row("x1", amount="40.00", transaction_id="TX-X", order_id="ORD-X")
        ),
    ),
    (
        "other_platform_candidate",
        lambda item, rows: rows.update(
            x1=platform_row(
                "x1",
                source="wechat",
                status="支付成功",
                file_id="wechat-x",
                amount="40.00",
                transaction_id="TX-X",
                order_id="ORD-X",
            )
        ),
    ),
    (
        "bank_candidate_other_file",
        lambda item, rows: rows.update(
            x1=bank_row("x1", amount="40.00", file_id="other-bank", line="12", balance="9920.00")
        ),
    ),
    ("three_digit_tail", lambda item, rows: rows["o1"].update(method_raw="工商银行储蓄卡(111)")),
    (
        "mixed_payment",
        lambda item, rows: rows["o1"].update(method_raw="工商银行储蓄卡(1111)+余额宝"),
    ),
    ("short_bank_account_tail", lambda item, rows: rows["b1"].update(account_raw="6222****111")),
    (
        "unmapped_source",
        lambda item, rows: item["orders"].__setitem__(
            0, order("o1", source={"name": "合成资产", "type": "expense"})
        ),
    ),
]


@pytest.mark.parametrize("name,mutate", SOFT_SET_CASES, ids=[case[0] for case in SOFT_SET_CASES])
def test_resolve_set_insufficient_evidence_exits_six(name: str, mutate: Any) -> None:
    item = set_item()
    rows = default_set_records()
    mutate(item, rows)
    expect_problem(lambda: resolve_set(item, rows, "d1"), 6)


def test_shape_accepts_name_source_but_resolve_requires_mapped_asset() -> None:
    item = set_item(
        orders=[order("o1", source={"name": "合成资产", "type": "expense"}), order("o2")]
    )
    validate_set_shape(item)
    expect_problem(lambda: resolve_set(item, default_set_records(), "d1"), 6)


def test_resolve_set_bank_specific_account_matches_payment_card_tail() -> None:
    rows = default_set_records()
    for ref in ("b1", "b2"):
        rows[ref]["account_raw"] = "622200******1111"
    assert len(resolve_set(set_item(), rows, "d1")) == 2
    rows["b2"]["account_raw"] = "622200******2222"
    expect_problem(lambda: resolve_set(set_item(), rows, "d1"), 5)


def test_resolve_set_other_bank_candidate_is_not_same_scope() -> None:
    rows = default_set_records()
    rows["x1"] = bank_row(
        "x1", source="ccb", amount="40.00", file_id="ccb-file", line="12", balance="9920.00"
    )
    assert len(resolve_set(set_item(), rows, "d1")) == 2


def test_resolve_set_collects_all_candidate_refs_without_mutating_inputs() -> None:
    item = set_item()
    rows = default_set_records()
    rows["x1"] = platform_row(
        "x1",
        source="wechat",
        status="支付成功",
        file_id="wechat-x",
        amount="40.00",
        transaction_id="TX-X1",
        order_id="ORD-X1",
    )
    rows["x2"] = bank_row("x2", amount="60.00", file_id="bank-other", line="12", balance="9920.00")
    snapshot = copy.deepcopy((item, rows))
    candidates: set[str] = set()
    expect_problem(lambda: resolve_set(item, rows, "d1", candidate_refs=candidates), 6)
    assert candidates == {"x1", "x2"}
    assert (item, rows) == snapshot


def test_candidate_refs_does_not_include_duplicate_contradiction() -> None:
    item = set_item()
    rows = default_set_records()
    rows["x1"] = platform_row(
        "x1",
        amount="40.00",
        transaction_id=rows["o1"]["transaction_id"],
        order_id="ORD-X1",
    )
    candidates: set[str] = set()
    expect_problem(lambda: resolve_set(item, rows, "d1", candidate_refs=candidates), 5)
    assert candidates == set()


# ---------------------------------------------------------------------------
# validate_independence
# ---------------------------------------------------------------------------


def test_validate_independence_accepts_platform_success_purchase() -> None:
    item, rows = independence_case()
    snapshot = copy.deepcopy((item, rows))
    validate_independence(item, rows)
    assert (item, rows) == snapshot


def _change_item(change: Any) -> Any:
    def apply(item: dict[str, Any], rows: dict[str, dict[str, str]]) -> None:
        change(item)

    return apply


def _change_row(change: Any) -> Any:
    def apply(item: dict[str, Any], rows: dict[str, dict[str, str]]) -> None:
        change(rows["r1"])

    return apply


INDEPENDENCE_HARD_CASES = [
    ("kind", _change_item(lambda item: item.update(kind="net"))),
    ("extra_key", _change_item(lambda item: item.update(extra=1))),
    ("two_refs", _change_item(lambda item: item.update(refs=["r1", "r2"]))),
    ("primary", _change_item(lambda item: item.update(primary="r2"))),
    ("anchor", _change_item(lambda item: item.update(anchor="r2"))),
    ("order_ref", _change_item(lambda item: item.update(independence={"order_ref": "r2"}))),
    (
        "independence_extra",
        _change_item(lambda item: item.update(independence={"order_ref": "r1", "x": 1})),
    ),
    ("no_independence", _change_item(lambda item: item.pop("independence"))),
    ("foreign", _change_item(lambda item: item["transaction"].update(foreign_from="r1.amount"))),
    (
        "booked_date",
        _change_item(lambda item: item["transaction"].update(date_from="r1.booked_at")),
    ),
    ("bank_source", _change_row(lambda row: row.update(source="icbc_cny"))),
    ("refund", _change_row(lambda row: row.update(status_raw="已全额退款"))),
    ("placeholder", _change_row(lambda row: row.update(order_id="-"))),
]


@pytest.mark.parametrize(
    "name,mutate", INDEPENDENCE_HARD_CASES, ids=[case[0] for case in INDEPENDENCE_HARD_CASES]
)
def test_validate_independence_rejects_bad_shape_and_evidence(name: str, mutate: Any) -> None:
    item, rows = independence_case()
    mutate(item, rows)
    expect_problem(lambda: validate_independence(item, rows), 5)


INDEPENDENCE_SOFT_CASES = [
    ("generic_instrument", _change_row(lambda row: row.update(method_raw="合成方式"))),
    ("missing_tx", _change_row(lambda row: row.update(transaction_id=""))),
]


@pytest.mark.parametrize(
    "name,mutate", INDEPENDENCE_SOFT_CASES, ids=[case[0] for case in INDEPENDENCE_SOFT_CASES]
)
def test_validate_independence_unproven_evidence_exits_six(name: str, mutate: Any) -> None:
    item, rows = independence_case()
    mutate(item, rows)
    expect_problem(lambda: validate_independence(item, rows), 6)


def test_validate_independence_detects_batch_duplicates_and_bank_conflicts() -> None:
    item, rows = independence_case(amount="40.00", method="建设银行储蓄卡(1111)")
    rows["b1"] = bank_row("b1", source="icbc_cny", amount="40.00", file_id="b")
    validate_independence(item, rows)

    item, rows = independence_case(amount="40.00")
    rows["b1"] = bank_row("b1", source="icbc_cny", amount="40.00", file_id="b")
    expect_problem(lambda: validate_independence(item, rows), 6)

    item, rows = independence_case(amount="40.00")
    rows["b1"] = bank_row(
        "b1", source="icbc_cny", amount="40.00", file_id="b", account_raw="6222******9999"
    )
    validate_independence(item, rows)

    item, rows = independence_case()
    other = platform_row("r2", amount="99.00", transaction_id="TX-OTHER", order_id="ORD-O")
    rows["r2"] = other
    validate_independence(item, rows)
    rows["r2"]["transaction_id"] = rows["r1"]["transaction_id"]
    expect_problem(lambda: validate_independence(item, rows), 5)


def test_validate_independence_collects_bank_candidate_refs() -> None:
    item, rows = independence_case(amount="40.00")
    rows["b1"] = bank_row("b1", amount="40.00", file_id="b1")
    rows["b2"] = bank_row("b2", amount="40.00", file_id="b2")
    candidates: set[str] = set()
    expect_problem(lambda: validate_independence(item, rows, candidate_refs=candidates), 6)
    assert candidates == {"b1", "b2"}


# ---------------------------------------------------------------------------
# independent_pair
# ---------------------------------------------------------------------------


def test_independent_pair_accepts_distinct_time_merchant_and_name_variants() -> None:
    left, right, rows = pair_case()
    validate_independence(left, rows)
    validate_independence(right, rows)
    assert independent_pair(left, right, rows) is True

    rows["r2"]["occurred_at"] = rows["r1"]["occurred_at"]
    rows["r2"]["counterparty_raw"] = "合成商户B"
    assert independent_pair(left, right, rows) is True

    rows["r2"]["counterparty_raw"] = rows["r1"]["counterparty_raw"]
    rows["r1"]["method_raw"] = "工商银行储蓄卡(1111)"
    rows["r2"]["method_raw"] = "中国工商银行(1111)"
    rows["r2"]["occurred_at"] = "2026-10-01T10:00:00"
    assert independent_pair(left, right, rows) is True


PAIR_FALSE_CASES = [
    (
        "same_time_same_merchant",
        lambda left, right, rows: rows["r2"].update(
            occurred_at=rows["r1"]["occurred_at"], counterparty_raw=rows["r1"]["counterparty_raw"]
        ),
    ),
    (
        "unreliable_time_same_merchant",
        lambda left, right, rows: rows["r2"].update(
            occurred_at="2026-10-01",
            time_precision="day",
            counterparty_raw=rows["r1"]["counterparty_raw"],
        ),
    ),
    (
        "different_instrument_tail",
        lambda left, right, rows: rows["r2"].update(method_raw="工商银行储蓄卡(2222)"),
    ),
    (
        "different_card_type",
        lambda left, right, rows: (
            rows["r1"].update(method_raw="工商银行储蓄卡(1111)"),
            rows["r2"].update(method_raw="工商银行信用卡(1111)"),
        ),
    ),
    ("different_file", lambda left, right, rows: rows["r2"].update(file_id="platform-file-2")),
    ("different_asset", lambda left, right, rows: right.update(transaction=txn("r2", asset="102"))),
    (
        "duplicate_tx_id",
        lambda left, right, rows: rows["r2"].update(transaction_id=rows["r1"]["transaction_id"]),
    ),
    (
        "duplicate_order_id",
        lambda left, right, rows: rows["r2"].update(order_id=rows["r1"]["order_id"]),
    ),
    ("missing_tx_id", lambda left, right, rows: rows["r2"].update(transaction_id="")),
    ("generic_instrument", lambda left, right, rows: rows["r2"].update(method_raw="合成方式")),
    ("refund", lambda left, right, rows: rows["r2"].update(status_raw="已退款")),
    (
        "different_source",
        lambda left, right, rows: (
            right.update(independence={"order_ref": "r2"}),
            rows["r2"].update(source="wechat"),
        ),
    ),
    (
        "related_ids",
        lambda left, right, rows: rows["r2"].update(
            transaction_id=rows["r1"]["transaction_id"] + "_1"
        ),
    ),
]


@pytest.mark.parametrize(
    "name,mutate", PAIR_FALSE_CASES, ids=[case[0] for case in PAIR_FALSE_CASES]
)
def test_independent_pair_rejects_insufficient_or_conflicting_evidence(
    name: str, mutate: Any
) -> None:
    left, right, rows = pair_case()
    mutate(left, right, rows)
    assert independent_pair(left, right, rows) is False


# ---------------------------------------------------------------------------
# Fail-closed candidate scan, FX bank scan, ASCII locators, closure & identity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method",
    [
        "",
        "银行卡",
        "储蓄卡",
        "工商银行储蓄卡(1111)+余额宝",
        "工商银行储蓄卡(1111)+红包",
        "工商银行储蓄卡(111)",
        "未知渠道",
    ],
)
def test_resolve_set_fail_closed_platform_candidate_scan(method: str) -> None:
    item = set_item()
    rows = default_set_records()
    rows["x1"] = platform_row(
        "x1",
        amount="40.00",
        method=method,
        transaction_id="TX-X1",
        order_id="ORD-X1",
    )
    candidates: set[str] = set()
    problem = expect_problem(lambda: resolve_set(item, rows, "d1", candidate_refs=candidates), 6)
    assert problem.code == "set_candidate_unclaimed"
    assert candidates == {"x1"}


@pytest.mark.parametrize(
    "method",
    [
        "余额宝",
        "花呗",
        "账户余额",
        "零钱",
        "零钱通",
        "支付宝余额",
        "微信零钱",
        "建设银行储蓄卡(1111)",
        "工商银行储蓄卡(2222)",
        "工商银行信用卡(1111)",
    ],
)
def test_resolve_set_excludes_provably_different_platform_instruments(method: str) -> None:
    item = set_item()
    rows = default_set_records()
    rows["x1"] = platform_row(
        "x1",
        amount="40.00",
        method=method,
        transaction_id="TX-X1",
        order_id="ORD-X1",
    )
    candidates: set[str] = set()
    out = resolve_set(item, rows, "d1", candidate_refs=candidates)
    assert len(out) == 2
    assert candidates == set()


def test_scan_external_catches_multi_currency_icbc_fx_rows() -> None:
    fx_row = bank_row(
        "fx1",
        source="icbc_fx",
        file_id="icbc-fx-file-1",
        amount="40.00",
        currency="CNY",
        line="20",
        balance="9920.00",
        foreign_amount="5.50",
        foreign_currency="USD",
    )

    set_rows = default_set_records()
    set_rows["fx1"] = copy.deepcopy(fx_row)
    set_candidates: set[str] = set()
    problem = expect_problem(
        lambda: resolve_set(set_item(), set_rows, "d1", candidate_refs=set_candidates), 6
    )
    assert problem.code == "set_candidate_unclaimed"
    assert set_candidates == {"fx1"}

    amount_only_fx = bank_row(
        "fx2",
        source="icbc_fx",
        file_id="icbc-fx-file-1",
        amount="",
        currency="",
        line="21",
        balance="9880.00",
        foreign_amount="5.50",
        foreign_currency="USD",
    )
    amount_only_fx["amount"] = "40.00"
    amount_only_fx["currency"] = "CNY"
    set_rows_amt = default_set_records()
    set_rows_amt["fx2"] = amount_only_fx
    set_candidates_amt: set[str] = set()
    problem_amt = expect_problem(
        lambda: resolve_set(set_item(), set_rows_amt, "d1", candidate_refs=set_candidates_amt), 6
    )
    assert problem_amt.code == "set_candidate_unclaimed"
    assert set_candidates_amt == {"fx2"}

    foreign_only_match = bank_row(
        "fx3",
        source="icbc_fx",
        file_id="icbc-fx-file-1",
        amount="99.00",
        currency="CNY",
        line="22",
        balance="9800.00",
        foreign_amount="40.00",
        foreign_currency="USD",
    )
    set_rows_ignore = default_set_records()
    set_rows_ignore["fx3"] = foreign_only_match
    assert len(resolve_set(set_item(), set_rows_ignore, "d1")) == 2

    ind_item, ind_rows = independence_case(amount="40.00")
    ind_rows["fx1"] = copy.deepcopy(fx_row)
    ind_candidates: set[str] = set()
    ind_problem = expect_problem(
        lambda: validate_independence(ind_item, ind_rows, candidate_refs=ind_candidates), 6
    )
    assert ind_problem.code == "independence_bank_conflict"
    assert ind_candidates == {"fx1"}


@pytest.mark.parametrize(
    "fields",
    [
        {"line_start": "²", "line_end": "²"},
        {"line_start": "10", "line_end": "²"},
        {"line_start": "", "line_end": "", "sheet_row": "²", "record_no": ""},
        {"line_start": "", "line_end": "", "sheet_row": "²", "record_no": "10"},
        {"line_start": "", "line_end": "", "sheet_row": "", "record_no": "²"},
    ],
    ids=["line_start", "line_end", "sheet_row", "sheet_row_with_record_no", "record_no"],
)
def test_bank_facts_rejects_non_ascii_digits_with_problem_six(fields: dict[str, str]) -> None:
    rows = default_set_records()
    rows["b1"].update(fields)
    problem = expect_problem(lambda: resolve_set(set_item(), rows, "d1"), 6)
    assert problem.code == "bank_row_identity_unproven"


def test_resolve_set_collects_candidates_when_order_or_bank_amount_missing() -> None:
    rows = default_set_records()
    rows["o1"]["amount"] = ""
    rows["o1"]["currency"] = ""
    rows["x1"] = platform_row("x1", amount="40.00", transaction_id="TX-X1", order_id="ORD-X1")
    candidates: set[str] = set()
    expect_problem(lambda: resolve_set(set_item(), rows, "d1", candidate_refs=candidates), 6)
    assert candidates == {"x1"}

    rows_bank = default_set_records()
    rows_bank["b1"]["actual_amount"] = ""
    rows_bank["b1"]["actual_currency"] = ""
    rows_bank["x2"] = bank_row(
        "x2", amount="40.00", file_id="bank-other", line="12", balance="9920.00"
    )
    bank_candidates: set[str] = set()
    expect_problem(
        lambda: resolve_set(set_item(), rows_bank, "d1", candidate_refs=bank_candidates), 6
    )
    assert bank_candidates == {"x2"}


def test_platform_card_identity_canonicalizes_aliases_and_preserves_card_type() -> None:
    debit_a = platform_row("r1", method="工商银行储蓄卡(1111)")
    debit_b = platform_row("r2", method="中国工商银行储蓄卡(1111)")
    debit_c = platform_row("r3", method="工行借记卡尾号1111")
    unknown_type = platform_row("r4", method="中国工商银行(1111)")
    credit = platform_row("r5", method="工商银行信用卡(1111)")

    expected_debit = ("alipay", "platform-file-1", "工商银行", "1111", "debit")
    assert platform_card_identity(debit_a) == expected_debit
    assert platform_card_identity(debit_b) == expected_debit
    assert platform_card_identity(debit_c) == expected_debit
    assert platform_card_identity(unknown_type) == (
        "alipay",
        "platform-file-1",
        "工商银行",
        "1111",
        "",
    )
    assert platform_card_identity(credit) == (
        "alipay",
        "platform-file-1",
        "工商银行",
        "1111",
        "credit",
    )

    wechat_a = platform_row("w1", source="wechat", file_id="wf-1", method="建设银行(2222)")
    wechat_b = platform_row("w2", source="wechat", file_id="wf-1", method="建行(2222)")
    assert platform_card_identity(wechat_a) == ("wechat", "wf-1", "建设银行", "2222", "")
    assert platform_card_identity(wechat_b) == ("wechat", "wf-1", "建设银行", "2222", "")

    for bad_file in ("", "unknown", "none", "placeholder"):
        assert platform_card_identity(platform_row("g1", file_id=bad_file)) is None
    assert platform_card_identity(bank_row("b1")) is None
    for non_card in ("", "余额宝", "银行卡", "工商银行储蓄卡(1111)+余额宝", "工商银行储蓄卡(111)"):
        assert platform_card_identity(platform_row("m1", method=non_card)) is None
