"""Synthetic tests for /2 credit settlement and fund-internal proofs.

Only invented records, account snapshots and decisions are used.  No real
statements, ``private/`` snapshots or batches are read, and no network I/O
is performed.
"""

from __future__ import annotations

from typing import Any

import pytest

from table2firefly import firefly
from table2firefly import ledger as ledger_module
from table2firefly.models import RECORD_COLUMNS, Problem
from table2firefly.planning import plan
from table2firefly.settlement import validate_settlements

NS = "settlement-synthetic-ledger"
CHECKED_AT = "2026-12-22T12:00:00+08:00"
SCOPE = "synthetic offline ledger snapshot"


def record(ref: str, **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": f"syn-settlement-record-{ref}",
            "ref": ref,
            "file_id": "syn-file-1",
            "source": "alipay",
            "variant": "synthetic",
            "source_file": "synthetic.csv",
            "occurred_at": "2026-10-01T09:30:00",
            "time_precision": "second",
            "timezone": "Asia/Shanghai",
            "amount": "50.00",
            "currency": "CNY",
            "direction": "out",
            "counterparty_raw": f"Synthetic entity {ref}",
            "raw_cells_json": "[]",
            "flags_json": "[]",
        }
    )
    row.update(fields)
    return row


def ledger(
    *checks: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": "t2f-ledger/2",
        "ledger_namespace": NS,
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "Synthetic Bank A", "currency_code": "CNY"},
            {"id": "102", "type": "asset", "name": "Synthetic Bank B", "currency_code": "CNY"},
            {"id": "103", "type": "asset", "name": "Synthetic Credit", "currency_code": "CNY"},
            {
                "id": "104",
                "type": "asset",
                "name": "Synthetic Other Credit",
                "currency_code": "CNY",
            },
            {"id": "105", "type": "asset", "name": "Synthetic USD Credit", "currency_code": "USD"},
            {"id": "201", "type": "expense", "name": "Synthetic Shop A", "currency_code": None},
            {"id": "202", "type": "expense", "name": "Synthetic Shop B", "currency_code": None},
            {"id": "301", "type": "revenue", "name": "Synthetic Income", "currency_code": None},
        ],
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
        ],
        "categories": [{"id": "601", "name": "Synthetic category"}],
        "budgets": [{"id": "701", "name": "Synthetic budget"}],
        "checks": list(checks),
        "accounts_complete": True,
    }


def check_not_found(decision_id: str, item_id: str, refs: list[str]) -> dict[str, Any]:
    return {
        "check_id": f"chk-{decision_id}-{item_id}",
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": sorted(f"syn-settlement-record-{ref}" for ref in refs),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }


def check_matched(
    decision_id: str,
    item_id: str,
    refs: list[str],
    *,
    group_id: str = "501",
    journals: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "check_id": f"chk-{decision_id}-{item_id}",
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": sorted(f"syn-settlement-record-{ref}" for ref in refs),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "matched",
        "group_id": group_id,
        "journals": journals,
    }


def side(
    account_id: str,
    direction: str,
    amount: str,
    currency: str = "CNY",
) -> dict[str, str]:
    return {
        "account_id": account_id,
        "direction": direction,
        "amount": amount,
        "currency_code": currency,
    }


def journal(
    journal_id: str,
    sides: list[dict[str, str]],
    *,
    type: str = "withdrawal",
    date: str = "2026-10-01",
    precision: str = "second",
) -> dict[str, Any]:
    return {
        "journal_id": journal_id,
        "type": type,
        "date": date,
        "precision": precision,
        "sides": sides,
    }


def existing_item(
    item_id: str,
    refs: list[str],
    *,
    group_id: str,
    journal_id: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "item_id": item_id,
        "kind": "existing",
        "refs": list(refs),
        "primary": refs[0],
        "existing_group_id": group_id,
    }
    if journal_id is not None:
        item["existing_journal_id"] = journal_id
    return item


def empty_history() -> dict[str, Any]:
    return {"schema": "t2f-history-state/1", "ledger_namespace": NS, "items": {}}


def transaction(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "type": "withdrawal",
        "source": {"id": "103"},
        "destination": {"id": "201"},
        "amount_from": "r1.amount",
        "date_from": "r1.occurred_at",
        "description": "Synthetic purchase",
    }
    value.update(overrides)
    return value


def new_item(
    item_id: str,
    refs: list[str],
    *,
    transaction_spec: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "item_id": item_id,
        "kind": "new",
        "refs": list(refs),
        "primary": refs[0],
        "anchor": refs[0],
        "transaction": transaction_spec
        if transaction_spec is not None
        else transaction(amount_from=f"{refs[0]}.amount", date_from=f"{refs[0]}.occurred_at"),
    }
    item.update(extra)
    return item


def event(
    decision_id: str,
    members: list[str],
    items: list[dict[str, Any]],
    *,
    links: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "members": list(members),
        "items": items,
        "links": [] if links is None else links,
        "links_complete": True,
        "reason": "synthetic settlement explanation",
    }
    value.update(extra)
    return value


def expect_problem(fn: Any, exit_code: int, code: str | None = None) -> Problem:
    with pytest.raises(Problem) as info:
        fn()
    assert info.value.exit_code == exit_code
    if code is not None:
        assert info.value.code == code
    return info.value


def purchase_item(
    item_id: str,
    refs: list[str],
    *,
    credit_account: str = "103",
    expense_account: str = "201",
    amount_from: str | None = None,
    description: str = "Synthetic credit purchase",
) -> dict[str, Any]:
    source_ref = refs[0]
    return new_item(
        item_id,
        refs,
        transaction_spec=transaction(
            type="withdrawal",
            source={"id": credit_account},
            destination={"id": expense_account},
            amount_from=amount_from or f"{source_ref}.amount",
            date_from=f"{source_ref}.occurred_at",
            description=description,
        ),
    )


def repayment_item(
    item_id: str,
    refs: list[str],
    *,
    bank_account: str = "101",
    credit_account: str = "103",
    amount_from: str | None = None,
    description: str = "Synthetic credit repayment principal",
) -> dict[str, Any]:
    source_ref = refs[0]
    return new_item(
        item_id,
        refs,
        transaction_spec=transaction(
            type="transfer",
            source={"id": bank_account},
            destination={"id": credit_account},
            amount_from=amount_from or f"{source_ref}.amount",
            date_from=f"{source_ref}.occurred_at",
            description=description,
        ),
    )


def allocation(
    item_id: str,
    target: str,
    target_item: str,
    amount_from: str,
) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "target": target,
        "target_item": target_item,
        "amount_from": amount_from,
    }


def render_transactions(out: dict[str, Any], led: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    return firefly.render(
        out["transactions"],
        ledger_module.project_ledger_v1(led),
    )


# ---------------------------------------------------------------------------
# Credit settlement: positive allocation / balance / fee separation
# ---------------------------------------------------------------------------


def test_one_repayment_allocates_two_purchases_through_real_plan_and_render() -> None:
    records = [
        record("r_pay", amount="100.00", direction="out", occurred_at="2026-10-20T10:00:00"),
        record("r_buy1", amount="60.00", direction="out", occurred_at="2026-10-02T10:00:00"),
        record("r_buy2", amount="40.00", direction="out", occurred_at="2026-10-03T10:00:00"),
    ]
    led = ledger(
        check_not_found("e_pay", "i_pay", ["r_pay"]),
        check_not_found("e_buy1", "i_buy1", ["r_buy1"]),
        check_not_found("e_buy2", "i_buy2", ["r_buy2"]),
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [
            repayment_item("i_pay", ["r_pay"], amount_from="r_pay.amount"),
        ],
        links=[
            {"kind": "settles", "target": "e_buy1"},
            {"kind": "settles", "target": "e_buy2"},
        ],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy1", "i_buy1", "r_buy1.amount"),
                allocation("i_pay", "e_buy2", "i_buy2", "r_buy2.amount"),
            ]
        },
    )
    e_buy1 = event(
        "e_buy1",
        ["r_buy1"],
        [purchase_item("i_buy1", ["r_buy1"], amount_from="r_buy1.amount")],
    )
    e_buy2 = event(
        "e_buy2",
        ["r_buy2"],
        [purchase_item("i_buy2", ["r_buy2"], amount_from="r_buy2.amount")],
    )
    out = plan(records, [e_pay, e_buy1, e_buy2], led, empty_history())
    txs = out["transactions"]
    assert sorted((tx["type"], tx["amount"]) for tx in txs) == [
        ("transfer", "100.00"),
        ("withdrawal", "40.00"),
        ("withdrawal", "60.00"),
    ]
    repayment = next(tx for tx in txs if tx["type"] == "transfer")
    assert repayment["source"] == {"id": "101"}
    assert repayment["destination"] == {"id": "103"}
    purchases = [tx for tx in txs if tx["type"] == "withdrawal"]
    assert all(tx["source"] == {"id": "103"} for tx in purchases)
    assert sorted(tx["amount"] for tx in purchases) == ["40.00", "60.00"]
    csv_bytes, _config = render_transactions(out, led)
    text = csv_bytes.decode("utf-8")
    assert "Synthetic credit repayment principal" in text
    assert text.count("Synthetic credit purchase") == 2


def test_two_repayments_allocate_one_purchase_many_to_one() -> None:
    records = [
        record("r_buy", amount="100.00", direction="out"),
        record("r_pay1", amount="30.00", direction="out"),
        record("r_pay2", amount="70.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay1", "i_pay1", ["r_pay1"]),
        check_not_found("e_pay2", "i_pay2", ["r_pay2"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    e_pay1 = event(
        "e_pay1",
        ["r_pay1"],
        [repayment_item("i_pay1", ["r_pay1"], bank_account="101")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay1", "e_buy", "i_buy", "r_pay1.amount"),
            ]
        },
    )
    e_pay2 = event(
        "e_pay2",
        ["r_pay2"],
        [repayment_item("i_pay2", ["r_pay2"], bank_account="102")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay2", "e_buy", "i_buy", "r_pay2.amount"),
            ]
        },
    )
    out = plan(records, [e_buy, e_pay1, e_pay2], led, empty_history())
    txs = out["transactions"]
    assert sorted(
        (tx["type"], tx["source"]["id"], tx["destination"]["id"], tx["amount"]) for tx in txs
    ) == [
        ("transfer", "101", "103", "30.00"),
        ("transfer", "102", "103", "70.00"),
        ("withdrawal", "103", "201", "100.00"),
    ]
    render_transactions(out, led)


def test_partial_repayment_leaves_proven_purchase_balance() -> None:
    records = [
        record("r_buy", amount="100.00", direction="out"),
        record("r_pay", amount="40.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_pay.amount"),
            ]
        },
    )
    out = plan(records, [e_buy, e_pay], led, empty_history())
    assert out["counts"]["selected_events"] == 2
    assert sorted((tx["type"], tx["amount"]) for tx in out["transactions"]) == [
        ("transfer", "40.00"),
        ("withdrawal", "100.00"),
    ]
    render_transactions(out, led)


def test_repayment_fee_stays_separate_from_principal_allocation() -> None:
    records = [
        record("r_buy", amount="100.00", direction="out"),
        record("r_pay", amount="100.00", direction="out"),
        record("r_fee", amount="5.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
        check_not_found("e_pay", "i_fee", ["r_fee"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    fee_tx = transaction(
        type="withdrawal",
        source={"id": "101"},
        destination={"id": "201"},
        amount_from="r_fee.amount",
        date_from="r_fee.occurred_at",
        description="Synthetic repayment fee",
    )
    e_pay = event(
        "e_pay",
        ["r_pay", "r_fee"],
        [
            repayment_item("i_pay", ["r_pay"]),
            new_item("i_fee", ["r_fee"], transaction_spec=fee_tx),
        ],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    out = plan(records, [e_buy, e_pay], led, empty_history())
    assert sorted((tx["type"], tx["amount"]) for tx in out["transactions"]) == [
        ("transfer", "100.00"),
        ("withdrawal", "100.00"),
        ("withdrawal", "5.00"),
    ]
    render_transactions(out, led)


# ---------------------------------------------------------------------------
# Credit settlement: negative / pending / hard contradictions
# ---------------------------------------------------------------------------


def test_bare_settles_link_is_pending_and_does_not_export_double_expense() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
    )
    out = plan(records, [e_buy, e_pay], led, empty_history(), partial=True)
    assert out["transactions"] == []
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e_buy", "e_pay"}
    assert deferred["e_pay"]["causes"] == ["fact_unconfirmed"]
    assert "settlement_allocation_unproven" in deferred["e_pay"]["codes"]
    assert deferred["e_buy"]["closure_from"] == ["e_pay"]
    expect_problem(
        lambda: plan(records, [e_buy, e_pay], led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def test_repayment_must_be_transfer_not_second_expense() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    wrong_pay = new_item(
        "i_pay",
        ["r_pay"],
        transaction_spec=transaction(
            type="withdrawal",
            source={"id": "101"},
            destination={"id": "201"},
            amount_from="r_pay.amount",
            date_from="r_pay.occurred_at",
            description="Synthetic mistaken repayment expense",
        ),
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [wrong_pay],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, e_pay], led, empty_history()),
        5,
        "settlement_role_invalid",
    )


def test_settlement_account_and_currency_must_match() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    wrong_account = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"], bank_account="101", credit_account="104")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, wrong_account], led, empty_history()),
        5,
        "settlement_account_mismatch",
    )

    # Currency mismatch is checked on a validated view where both roles use
    # the same account id but different principal currencies.
    buy_view = _settlement_view(
        "e_buy",
        "r_buy",
        "i_buy",
        "withdrawal",
        "103",
        "201",
        "50.00",
        "CNY",
    )
    pay_view = _settlement_view(
        "e_pay",
        "r_pay",
        "i_pay",
        "transfer",
        "101",
        "103",
        "50.00",
        "USD",
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={"items": [("i_pay", "e_buy", "i_buy", "r_buy.amount")]},
    )
    expect_problem(
        lambda: validate_settlements([buy_view, pay_view], {row["ref"]: row for row in records}),
        5,
        "settlement_currency_mismatch",
    )


def test_allocation_duplicate_and_overallocated_are_hard_errors() -> None:
    records = [
        record("r_buy1", amount="50.00", direction="out"),
        record("r_buy2", amount="50.00", direction="out"),
        record("r_pay", amount="90.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy1", "i_buy1", ["r_buy1"]),
        check_not_found("e_buy2", "i_buy2", ["r_buy2"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy1 = event(
        "e_buy1",
        ["r_buy1"],
        [purchase_item("i_buy1", ["r_buy1"], amount_from="r_buy1.amount")],
    )
    e_buy2 = event(
        "e_buy2",
        ["r_buy2"],
        [purchase_item("i_buy2", ["r_buy2"], amount_from="r_buy2.amount")],
    )
    over = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[
            {"kind": "settles", "target": "e_buy1"},
            {"kind": "settles", "target": "e_buy2"},
        ],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy1", "i_buy1", "r_buy1.amount"),
                allocation("i_pay", "e_buy2", "i_buy2", "r_buy2.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy1, e_buy2, over], led, empty_history()),
        5,
        "settlement_overallocated",
    )

    duplicate = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy1"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy1", "i_buy1", "r_buy1.amount"),
                allocation("i_pay", "e_buy1", "i_buy1", "r_buy1.amount"),
            ]
        },
    )
    duplicate_records = [
        record("r_buy1", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
    ]
    duplicate_led = ledger(
        check_not_found("e_buy1", "i_buy1", ["r_buy1"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy1_small = event(
        "e_buy1",
        ["r_buy1"],
        [purchase_item("i_buy1", ["r_buy1"], amount_from="r_buy1.amount")],
    )
    expect_problem(
        lambda: plan(
            duplicate_records,
            [e_buy1_small, duplicate],
            duplicate_led,
            empty_history(),
        ),
        5,
        "settlement_allocation_duplicate",
    )


def test_unallocated_repayment_principal_is_pending_not_silent() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="100.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    out = plan(records, [e_buy, e_pay], led, empty_history(), partial=True)
    assert out["transactions"] == []
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert deferred["e_pay"]["causes"] == ["fact_unconfirmed"]
    assert "settlement_principal_unallocated" in deferred["e_pay"]["codes"]
    assert deferred["e_buy"]["closure_from"] == ["e_pay"]
    expect_problem(
        lambda: plan(records, [e_buy, e_pay], led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def test_settlement_requires_settles_link_and_owned_evidence() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
        record("r_other", amount="7.00", direction="out"),
    ]
    led = ledger(
        check_not_found("e_buy", "i_buy", ["r_buy"]),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
        check_not_found("e_other", "i_other", ["r_other"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    e_other = event(
        "e_other",
        ["r_other"],
        [
            purchase_item(
                "i_other",
                ["r_other"],
                amount_from="r_other.amount",
                description="Synthetic unrelated purchase",
            )
        ],
    )
    e_pay_no_link = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, e_other, e_pay_no_link], led, empty_history()),
        5,
        "settlement_link_missing",
    )

    e_pay_unowned = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_other.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, e_other, e_pay_unowned], led, empty_history()),
        5,
        "settlement_amount_not_owned",
    )


# ---------------------------------------------------------------------------
# Fund-internal proof: non-zero paired source records, no single-neutral swallow
# ---------------------------------------------------------------------------


def test_fund_internal_two_leg_proof_projects_asset_transfer() -> None:
    records = [
        record(
            "r_out",
            amount="500.00",
            direction="out",
            occurred_at="2026-10-04T09:00:00",
            kind_raw="转出",
        ),
        record(
            "r_in",
            amount="500.00",
            direction="in",
            occurred_at="2026-10-04T15:00:00",
            kind_raw="转入",
        ),
    ]
    led = ledger(check_not_found("e1", "i1", ["r_out", "r_in"]))
    fund_item = new_item(
        "i1",
        ["r_out", "r_in"],
        transaction_spec=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r_out.amount",
            date_from="r_out.occurred_at",
            description="Synthetic fund internal transfer",
        ),
        basis={"field": "kind_raw", "equals": "转出", "semantic": "fund_internal"},
    )
    fund_event = event(
        "e1",
        ["r_out", "r_in"],
        [fund_item],
        fund_internal={
            "item_id": "i1",
            "from": {"ref": "r_out", "amount_from": "r_out.amount"},
            "to": {"ref": "r_in", "amount_from": "r_in.amount"},
        },
    )
    out = plan(records, [fund_event], led, empty_history())
    assert len(out["transactions"]) == 1
    tx = out["transactions"][0]
    assert tx["type"] == "transfer"
    assert tx["source"] == {"id": "101"}
    assert tx["destination"] == {"id": "102"}
    assert tx["amount"] == "500.00"
    render_transactions(out, led)


def test_single_neutral_fund_internal_is_pending_without_paired_records() -> None:
    records = [
        record(
            "r1",
            amount="500.00",
            direction="neutral",
            kind_raw="转入",
        )
    ]
    led = ledger(check_not_found("e1", "i1", ["r1"]))
    fund_item = new_item(
        "i1",
        ["r1"],
        transaction_spec=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            description="Synthetic suspicious internal transfer",
        ),
        basis={"field": "kind_raw", "equals": "转入", "semantic": "fund_internal"},
    )
    fund_event = event("e1", ["r1"], [fund_item])
    out = plan(records, [fund_event], led, empty_history(), partial=True)
    assert out["transactions"] == []
    assert out["deferred"][0]["event_id"] == "e1"
    assert out["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert "fund_internal_unproven" in out["deferred"][0]["codes"]
    expect_problem(
        lambda: plan(records, [fund_event], led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def _settlement_view(
    event_id: str,
    ref: str,
    item_id: str,
    tx_type: str,
    source_id: str,
    destination_id: str,
    amount: str,
    currency: str,
    *,
    links: list[dict[str, str]] | None = None,
    settlement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    outputs = [
        {
            "part": "",
            "transaction": {
                "type": tx_type,
                "source": {"id": source_id},
                "destination": {"id": destination_id},
                "amount": amount,
                "currency_code": currency,
            },
        }
    ]
    event_view: dict[str, Any] = {
        "decision_id": event_id,
        "members": [ref],
        "items": [
            {
                "item_id": item_id,
                "kind": "new",
                "refs": [ref],
                "primary": ref,
                "transaction": {
                    "type": tx_type,
                    "source": {"id": source_id},
                    "destination": {"id": destination_id},
                    "amount_from": f"{ref}.amount",
                    "date_from": f"{ref}.occurred_at",
                },
                "outputs": outputs,
            }
        ],
        "links": [] if links is None else links,
    }
    if settlement is not None:
        event_view["settlement"] = {
            "allocations": [
                allocation(item, target, target_item, amount_from)
                for item, target, target_item, amount_from in settlement["items"]
            ]
        }
    return event_view


def test_fund_internal_requires_opposite_exact_source_legs() -> None:
    records = [
        record(
            "r_out",
            amount="500.00",
            direction="out",
            occurred_at="2026-10-04T09:00:00",
        ),
        record(
            "r_in",
            amount="499.00",
            direction="in",
            occurred_at="2026-10-04T15:00:00",
        ),
    ]
    # Direct module view: movement would reject the mismatched amount first;
    # the settlement proof independently checks exact paired legs.
    fund_view = {
        "decision_id": "e1",
        "members": ["r_out", "r_in"],
        "items": [
            {
                "item_id": "i1",
                "kind": "new",
                "refs": ["r_out", "r_in"],
                "primary": "r_out",
                "transaction": transaction(
                    type="transfer",
                    source={"id": "101"},
                    destination={"id": "102"},
                    amount_from="r_out.amount",
                    date_from="r_out.occurred_at",
                ),
                "outputs": [
                    {
                        "part": "",
                        "transaction": {
                            "type": "transfer",
                            "source": {"id": "101"},
                            "destination": {"id": "102"},
                            "amount": "500.00",
                            "currency_code": "CNY",
                        },
                    }
                ],
            }
        ],
        "links": [],
        "fund_internal": {
            "item_id": "i1",
            "from": {"ref": "r_out", "amount_from": "r_out.amount"},
            "to": {"ref": "r_in", "amount_from": "r_in.amount"},
        },
    }
    expect_problem(
        lambda: validate_settlements([fund_view], {row["ref"]: row for row in records}),
        5,
        "fund_internal_leg_mismatch",
    )

    wrong_direction_records = [
        record("r_out", amount="500.00", direction="out"),
        record("r_in", amount="500.00", direction="out"),
    ]
    led = ledger(check_not_found("e1", "i1", ["r_out", "r_in"]))
    fund_item = new_item(
        "i1",
        ["r_out", "r_in"],
        transaction_spec=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r_out.amount",
            date_from="r_out.occurred_at",
            description="Synthetic wrong-direction internal transfer",
        ),
    )
    wrong_event = event(
        "e1",
        ["r_out", "r_in"],
        [fund_item],
        fund_internal={
            "item_id": "i1",
            "from": {"ref": "r_out", "amount_from": "r_out.amount"},
            "to": {"ref": "r_in", "amount_from": "r_in.amount"},
        },
    )
    expect_problem(
        lambda: plan(wrong_direction_records, [wrong_event], led, empty_history()),
        5,
        "fund_internal_leg_mismatch",
    )


def test_fund_internal_proof_must_reference_owned_distinct_legs() -> None:
    records = [
        record("r_out", amount="500.00", direction="out"),
    ]
    led = ledger(check_not_found("e1", "i1", ["r_out"]))
    fund_item = new_item(
        "i1",
        ["r_out"],
        transaction_spec=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r_out.amount",
            date_from="r_out.occurred_at",
            description="Synthetic incomplete internal proof",
        ),
    )
    fund_event = event(
        "e1",
        ["r_out"],
        [fund_item],
        fund_internal={
            "item_id": "i1",
            "from": {"ref": "r_out", "amount_from": "r_out.amount"},
            "to": {"ref": "r_missing", "amount_from": "r_missing.amount"},
        },
    )
    expect_problem(
        lambda: plan(records, [fund_event], led, empty_history()),
        5,
        "fund_internal_leg_invalid",
    )


def test_fund_internal_declaration_without_output_is_pending() -> None:
    # A validated declaration with no emitted transfer cannot be silently
    # accepted as an internal movement proof.
    records = [
        record("r_out", amount="500.00", direction="out"),
        record("r_in", amount="500.00", direction="in"),
    ]
    fund_view = {
        "decision_id": "e1",
        "members": ["r_out", "r_in"],
        "items": [
            {
                "item_id": "i1",
                "kind": "new",
                "refs": ["r_out", "r_in"],
                "primary": "r_out",
                "transaction": transaction(
                    type="transfer",
                    source={"id": "101"},
                    destination={"id": "102"},
                    amount_from="r_out.amount",
                    date_from="r_out.occurred_at",
                ),
                "outputs": [],
            }
        ],
        "links": [],
        "fund_internal": {
            "item_id": "i1",
            "from": {"ref": "r_out", "amount_from": "r_out.amount"},
            "to": {"ref": "r_in", "amount_from": "r_in.amount"},
        },
    }
    pending = validate_settlements([fund_view], {row["ref"]: row for row in records})
    assert pending["e1"]["causes"] == ["fact_unconfirmed"]
    assert "fund_internal_unproven" in pending["e1"]["codes"]


# ---------------------------------------------------------------------------
# Existing matched credit consumption / repayment (canonical proof + ledger)
# ---------------------------------------------------------------------------


def test_existing_credit_consumption_with_new_repayment_exports_only_repayment() -> None:
    records = [
        record(
            "r_buy",
            amount="100.00",
            direction="out",
            occurred_at="2026-10-02T10:00:00",
            counterparty_raw="Synthetic Credit Shop A",
        ),
        record(
            "r_pay",
            amount="100.00",
            direction="out",
            occurred_at="2026-10-20T10:00:00",
            counterparty_raw="Synthetic Credit Shop B",
        ),
    ]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["r_buy"],
            group_id="601",
            journals=[
                journal(
                    "602",
                    [
                        side("103", "out", "100.00"),
                        side("201", "in", "60.00"),
                        side("202", "in", "40.00"),
                    ],
                    type="withdrawal",
                    date="2026-10-02",
                )
            ],
        ),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [existing_item("i_buy", ["r_buy"], group_id="601", journal_id="602")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    out = plan(records, [e_buy, e_pay], led, empty_history())
    assert out["deferred"] == []
    assert len(out["transactions"]) == 1
    tx = out["transactions"][0]
    assert tx["decision_id"] == "e_pay"
    assert tx["type"] == "transfer"
    assert tx["source"] == {"id": "101"}
    assert tx["destination"] == {"id": "103"}
    assert tx["amount"] == "100.00"
    assert "Synthetic credit purchase" not in tx["description"]
    existing_audit = next(entry for entry in out["items"] if entry["event_id"] == "e_buy")
    assert existing_audit["status"] == "selected"
    assert existing_audit["outputs"] == []
    assert existing_audit["external_id"] == ""
    assert existing_audit["external_ids"] == []
    selected = {entry["event_id"]: entry for entry in out["selected"]}
    assert selected["e_buy"]["transaction_count"] == 0
    assert selected["e_pay"]["transaction_count"] == 1
    csv_bytes, _config = render_transactions(out, led)
    text = csv_bytes.decode("utf-8")
    assert text.count("Synthetic credit repayment principal") == 1
    assert "Synthetic purchase" not in text


def test_existing_credit_repayment_with_new_consumption_exports_only_purchase() -> None:
    records = [
        record(
            "r_pay",
            amount="50.00",
            direction="out",
            occurred_at="2026-10-05T10:00:00",
            counterparty_raw="Synthetic Existing Repayment",
        ),
        record(
            "r_buy",
            amount="50.00",
            direction="out",
            occurred_at="2026-10-06T10:00:00",
            counterparty_raw="Synthetic New Purchase",
        ),
    ]
    led = ledger(
        check_matched(
            "e_pay",
            "i_pay",
            ["r_pay"],
            group_id="611",
            journals=[
                journal(
                    "612",
                    [
                        side("101", "out", "50.00"),
                        side("103", "in", "50.00"),
                    ],
                    type="transfer",
                    date="2026-10-05",
                )
            ],
        ),
        check_not_found("e_buy", "i_buy", ["r_buy"]),
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [existing_item("i_pay", ["r_pay"], group_id="611", journal_id="612")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [purchase_item("i_buy", ["r_buy"], amount_from="r_buy.amount")],
    )
    out = plan(records, [e_buy, e_pay], led, empty_history())
    assert len(out["transactions"]) == 1
    tx = out["transactions"][0]
    assert tx["decision_id"] == "e_buy"
    assert tx["type"] == "withdrawal"
    assert tx["source"] == {"id": "103"}
    assert tx["destination"] == {"id": "201"}
    assert tx["amount"] == "50.00"
    csv_bytes, _config = render_transactions(out, led)
    text = csv_bytes.decode("utf-8")
    assert text.count("Synthetic credit purchase") == 1
    assert "Synthetic credit repayment principal" not in text


def test_existing_credit_wrong_account_is_hard_error() -> None:
    records = [
        record("r_buy", amount="100.00", direction="out"),
        record("r_pay", amount="100.00", direction="out"),
    ]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["r_buy"],
            group_id="621",
            journals=[
                journal(
                    "622",
                    [
                        side("104", "out", "100.00"),
                        side("201", "in", "100.00"),
                    ],
                    date="2026-10-01",
                )
            ],
        ),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [existing_item("i_buy", ["r_buy"], group_id="621", journal_id="622")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"], credit_account="103")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, e_pay], led, empty_history()),
        5,
        "settlement_account_mismatch",
    )


def test_ambiguous_existing_credit_proof_is_pending_and_not_exported() -> None:
    records = [
        record(
            "r_buy",
            amount="100.00",
            direction="out",
            occurred_at="2026-10-01T09:00:00",
        ),
        record(
            "r_pay",
            amount="100.00",
            direction="out",
            occurred_at="2026-10-05T09:00:00",
            counterparty_raw="Synthetic unambiguous repayment",
        ),
    ]
    shared_sides = [
        side("103", "out", "100.00"),
        side("201", "in", "100.00"),
    ]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["r_buy"],
            group_id="631",
            journals=[
                journal("632", shared_sides, date="2026-10-01"),
                journal("633", shared_sides, date="2026-10-01"),
            ],
        ),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    ambiguous_buy = event(
        "e_buy",
        ["r_buy"],
        [existing_item("i_buy", ["r_buy"], group_id="631")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"], credit_account="103")],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    out = plan(records, [ambiguous_buy, e_pay], led, empty_history(), partial=True)
    assert out["transactions"] == []
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e_buy", "e_pay"}
    assert "existing_journal_ambiguous" in deferred["e_buy"]["codes"]
    assert "settlement_existing_proof_unproven" in deferred["e_pay"]["codes"]
    assert deferred["e_buy"]["closure_from"] == ["e_pay"]
    expect_problem(
        lambda: plan(records, [ambiguous_buy, e_pay], led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def test_existing_credit_duplicate_allocation_is_rejected() -> None:
    records = [
        record("r_buy", amount="50.00", direction="out"),
        record("r_pay", amount="50.00", direction="out"),
    ]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["r_buy"],
            group_id="641",
            journals=[
                journal(
                    "642",
                    [
                        side("103", "out", "50.00"),
                        side("201", "in", "50.00"),
                    ],
                )
            ],
        ),
        check_not_found("e_pay", "i_pay", ["r_pay"]),
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [existing_item("i_buy", ["r_buy"], group_id="641", journal_id="642")],
    )
    e_pay = event(
        "e_pay",
        ["r_pay"],
        [repayment_item("i_pay", ["r_pay"])],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
                allocation("i_pay", "e_buy", "i_buy", "r_buy.amount"),
            ]
        },
    )
    expect_problem(
        lambda: plan(records, [e_buy, e_pay], led, empty_history()),
        5,
        "settlement_allocation_duplicate",
    )


def test_existing_matched_item_without_settlement_remains_read_only() -> None:
    records = [record("r_buy", amount="100.00", direction="out")]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["r_buy"],
            group_id="651",
            journals=[
                journal(
                    "652",
                    [
                        side("103", "out", "100.00"),
                        side("201", "in", "100.00"),
                    ],
                )
            ],
        )
    )
    e_buy = event(
        "e_buy",
        ["r_buy"],
        [existing_item("i_buy", ["r_buy"], group_id="651", journal_id="652")],
    )
    out = plan(records, [e_buy], led, empty_history())
    assert out["transactions"] == []
    assert out["selected"][0]["event_id"] == "e_buy"
    entry = out["items"][0]
    assert entry["status"] == "selected"
    assert entry["outputs"] == []
    assert entry["external_id"] == ""
    assert entry["external_ids"] == []
