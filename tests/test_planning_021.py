"""Synthetic 0.2.1 planner integration regressions.

Only fabricated rows, ledger snapshots and decisions are used.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

import v2_fixtures as fx
from table2firefly.models import RECORD_COLUMNS, Problem, digest
from table2firefly.planning import plan

NS = "synthetic-ledger-v2"
BATCH_ID = "a" * 64
RULES_DIGEST = "b" * 64
RULE_REF = "synthetic-rules-021"
CHECKED_AT = "2026-10-05T12:00:00+08:00"
SCOPE = "合成账本候选范围与全部结果页"
BANK_FILE_ID = "1" * 64
PLATFORM_FILE_ID = "2" * 64
METHOD = "中国工商银行储蓄卡(1234)"


def record(ref: str, **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": f"syn-021-record-{ref}",
            "ref": ref,
            "file_id": "f" * 64,
            "source": "alipay",
            "variant": "csv",
            "source_file": "合成验收.csv",
            "record_no": "1",
            "occurred_at": "2026-10-11T10:00:01",
            "time_precision": "second",
            "timezone": "Asia/Shanghai",
            "amount": "66.00",
            "currency": "CNY",
            "direction": "out",
            "raw_cells_json": "[]",
            "flags_json": "[]",
        }
    )
    row.update(fields)
    return row


def platform_row(
    ref: str,
    *,
    amount: str = "66.00",
    at: str = "2026-10-11T10:00:01",
    txid: str | None = None,
    order_id: str | None = None,
    counterparty: str = "合成商户",
    method: str = METHOD,
    source: str = "alipay",
    file_id: str = PLATFORM_FILE_ID,
    source_file: str = "合成平台账单.csv",
    record_no: str = "1",
    status: str = "交易成功",
) -> dict[str, str]:
    suffix = "".join(ch for ch in ref if ch.isdigit()) or "1"
    txn = txid or f"2026{suffix.zfill(14)}"
    order = order_id or f"M{suffix.zfill(14)}"
    return record(
        ref,
        source=source,
        variant="csv" if source == "alipay" else "xlsx",
        file_id=file_id,
        source_file=source_file,
        record_no=record_no,
        occurred_at=at,
        amount=amount,
        direction="out",
        direction_raw="支出",
        transaction_id=txn,
        transaction_id_raw=f"{txn}\t",
        order_id=order,
        order_id_raw=f"{order}\t",
        item_raw="合成平台消费",
        counterparty_raw=counterparty,
        method_raw=method,
        category_raw="合成分类",
        status_raw=status,
    )


def bank_row(
    ref: str,
    amount: str,
    balance: str,
    record_no: str,
    *,
    occurred_at: str = "2026-10-09",
    file_id: str = BANK_FILE_ID,
    file: str = "合成工行账单.csv",
) -> dict[str, str]:
    return record(
        ref,
        source="icbc_cny",
        variant="xlsx",
        file_id=file_id,
        source_file=file,
        record_no=record_no,
        occurred_at=occurred_at,
        occurred_raw=occurred_at,
        time_precision="day",
        amount="",
        currency="",
        actual_amount=amount,
        actual_currency="CNY",
        balance=balance,
        balance_currency="CNY",
        direction="out",
        item_raw="合成银行扣款",
        counterparty_raw="合成支付通道",
    )


def new_item(
    item_id: str,
    ref: str,
    *,
    source_id: str = "101",
    independence: bool = True,
    description: str = "合成平台消费",
    amount_field: str = "amount",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "item_id": item_id,
        "kind": "new",
        "refs": [ref],
        "primary": ref,
        "anchor": ref,
        "transaction": {
            "type": "withdrawal",
            "source": {"id": source_id},
            "destination": {"id": "201"},
            "amount_from": f"{ref}.{amount_field}",
            "date_from": f"{ref}.occurred_at",
            "description": description,
        },
    }
    if independence:
        item["independence"] = {"order_ref": ref}
    return item


def event(decision_id: str, members: list[str], items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "decision_id": decision_id,
        "members": members,
        "items": items,
        "links": [],
        "reason": "合成规划决定",
        "links_complete": True,
    }


def not_found(
    decision_id: str,
    item_id: str,
    record_ids: list[str],
    *,
    order_record_ids: list[str] | None = None,
) -> dict[str, Any]:
    check: dict[str, Any] = {
        "check_id": f"chk-{decision_id}-{item_id}",
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": record_ids,
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }
    if order_record_ids is not None:
        check["order_record_ids"] = order_record_ids
    return check


def empty_history() -> dict[str, Any]:
    return {"schema": "t2f-history-state/1", "ledger_namespace": NS, "items": {}}


def header(ledger: dict[str, Any]) -> dict[str, Any]:
    return fx.v2_header(BATCH_ID, digest(ledger), RULES_DIGEST, rules_ref=RULE_REF)


def test_empty_history_same_amount_merchant_different_ids_needs_independence() -> None:
    records = [
        platform_row("r1", at="2026-10-11T10:00:01", txid="2026101100000001", order_id="M-1"),
        platform_row(
            "r2",
            at="2026-10-11T10:00:42",
            txid="2026101100000002",
            order_id="M-2",
            record_no="2",
        ),
    ]
    checks = [
        not_found("e1", "i1", ["syn-021-record-r1"]),
        not_found("e2", "i2", ["syn-021-record-r2"]),
    ]
    ledger = fx.make_ledger(checks)

    plain_events = [
        event("e1", ["r1"], [new_item("i1", "r1", independence=False)]),
        event("e2", ["r2"], [new_item("i2", "r2", independence=False)]),
    ]
    strict = pytest.raises(Problem)
    with strict as info:
        plan(records, plain_events, ledger, empty_history(), header=header(ledger))
    assert info.value.exit_code == 6 and info.value.code == "fact_unconfirmed"
    plain = plan(
        records, plain_events, ledger, empty_history(), partial=True, header=header(ledger)
    )
    assert plain["transactions"] == []
    assert {entry["event_id"] for entry in plain["deferred"]} == {"e1", "e2"}
    assert all(
        entry["causes"] == ["fact_unconfirmed"]
        and "strong_overlap_candidate" in entry["codes"]
        and not entry["readback_frozen"]
        for entry in plain["deferred"]
    )

    proven_events = [
        event("e1", ["r1"], [new_item("i1", "r1")]),
        event("e2", ["r2"], [new_item("i2", "r2")]),
    ]
    proven = plan(records, proven_events, ledger, empty_history(), header=header(ledger))
    assert proven["deferred"] == []
    assert len(proven["transactions"]) == 2
    assert {tx["external_id"] for tx in proven["transactions"]} == {
        "t2f1_" + digest(["t2f1", NS, "syn-021-record-r1"]),
        "t2f1_" + digest(["t2f1", NS, "syn-021-record-r2"]),
    }


def test_same_event_independence_with_duplicate_source_id_is_hard_rejected() -> None:
    records = [
        platform_row("r1", at="2026-10-13T10:00:01", txid="SAME-TX", order_id="M-1"),
        platform_row(
            "r2",
            at="2026-10-13T10:00:02",
            txid="SAME-TX",
            order_id="M-2",
            record_no="2",
        ),
    ]
    checks = [
        not_found("e1", "i1", ["syn-021-record-r1"]),
        not_found("e1", "i2", ["syn-021-record-r2"]),
    ]
    ledger = fx.make_ledger(checks)
    ev = event(
        "e1",
        ["r1", "r2"],
        [new_item("i1", "r1"), new_item("i2", "r2")],
    )
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                records,
                [ev],
                ledger,
                empty_history(),
                partial=partial,
                header=header(ledger),
            )
        assert info.value.exit_code == 5 and info.value.code == "duplicate_identifier"


def test_same_event_mixed_pending_cannot_release_independent_candidate() -> None:
    records = [
        platform_row("r1", at="2026-10-13T10:00:01", txid="2026101300000001", order_id="M-1"),
        platform_row(
            "r2",
            amount="9.00",
            at="2026-10-14T10:00:01",
            txid="2026101400000001",
            order_id="M-2",
            record_no="2",
        ),
        platform_row(
            "r3",
            at="2026-10-13T10:00:02",
            txid="2026101300000002",
            order_id="M-3",
            record_no="3",
            counterparty="合成商户乙",
        ),
    ]
    pending_item = {
        "item_id": "ip",
        "kind": "pending",
        "refs": ["r2"],
        "code": "needs_review",
        "reason": "同事件仍有待核项",
        "causes": ["fact_unconfirmed"],
    }
    events = [
        event("e1", ["r1", "r2"], [new_item("i1", "r1"), pending_item]),
        event("e2", ["r3"], [new_item("i2", "r3")]),
    ]
    checks = [
        not_found("e1", "i1", ["syn-021-record-r1"]),
        not_found("e2", "i2", ["syn-021-record-r3"]),
    ]
    ledger = fx.make_ledger(checks)
    out = plan(records, events, ledger, empty_history(), partial=True, header=header(ledger))
    assert out["transactions"] == [] and out["selected"] == []
    by_event = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(by_event) == {"e1", "e2"}
    assert all(entry["causes"] == ["fact_unconfirmed"] for entry in by_event.values())
    assert all("strong_overlap_candidate" in entry["codes"] for entry in by_event.values())


def _equivalent_case(
    ordinary_source_id: str,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], dict[str, Any]]:
    records = [
        bank_row("b1", "88.00", "9912.00", "1"),
        bank_row("b2", "52.00", "9860.00", "2"),
        platform_row(
            "o1",
            amount="88.00",
            at="2026-10-09T10:00:01",
            txid="2026100900000001",
            order_id="M-SET-1",
            counterparty="合成商户甲",
            source_file="合成平台账单.csv",
            record_no="1",
        ),
        platform_row(
            "o2",
            amount="52.00",
            at="2026-10-09T10:08:02",
            txid="2026100900000002",
            order_id="M-SET-2",
            counterparty="合成商户乙",
            source_file="合成平台账单.csv",
            record_no="2",
        ),
        bank_row(
            "r3",
            "5.00",
            "9907.00",
            "3",
        ),
    ]
    set_event = event(
        "e1",
        ["b1", "b2", "o1", "o2"],
        [
            {
                "item_id": "set1",
                "kind": "equivalent_set",
                "refs": ["b1", "b2", "o1", "o2"],
                "bank_refs": ["b1", "b2"],
                "orders": [
                    {
                        "ref": "o1",
                        "transaction": {
                            "type": "withdrawal",
                            "source": {"id": "101"},
                            "destination": {"id": "201"},
                            "amount_from": "o1.amount",
                            "date_from": "o1.occurred_at",
                            "description": "合成订单甲",
                        },
                    },
                    {
                        "ref": "o2",
                        "transaction": {
                            "type": "withdrawal",
                            "source": {"id": "101"},
                            "destination": {"id": "201"},
                            "amount_from": "o2.amount",
                            "date_from": "o2.occurred_at",
                            "description": "合成订单乙",
                        },
                    },
                ],
            }
        ],
    )
    other_event = event(
        "e2",
        ["r3"],
        [
            new_item(
                "i3",
                "r3",
                source_id=ordinary_source_id,
                independence=False,
                amount_field="actual_amount",
                description="合成银行普通扣款",
            )
        ],
    )
    checks = [
        not_found(
            "e1",
            "set1",
            [
                "syn-021-record-b1",
                "syn-021-record-b2",
                "syn-021-record-o1",
                "syn-021-record-o2",
            ],
            order_record_ids=["syn-021-record-o1", "syn-021-record-o2"],
        ),
        not_found("e2", "i3", ["syn-021-record-r3"]),
    ]
    ledger = fx.make_ledger(checks)
    return records, [set_event, other_event], ledger


def test_same_batch_source_mapping_conflict_with_ordinary_withdrawal() -> None:
    records, events, ledger = _equivalent_case("102")
    snapshot = copy.deepcopy(events)
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                records,
                events,
                ledger,
                empty_history(),
                partial=partial,
                header=header(ledger),
            )
        assert info.value.exit_code == 5
        assert info.value.code == "batch_source_mapping_conflict"
    assert events == snapshot

    ok_records, ok_events, ok_ledger = _equivalent_case("101")
    out = plan(
        ok_records,
        ok_events,
        ok_ledger,
        empty_history(),
        header=header(ok_ledger),
    )
    assert out["deferred"] == []
    assert out["counts"]["transactions"] == 3


def test_legacy_plan_has_no_new_021_fields_or_summary() -> None:
    records = [record("r1", amount="30.00", occurred_at="2026-10-01T09:30:00")]
    ledger = fx.make_ledger([not_found("e1", "i1", ["syn-021-record-r1"])])
    ev = event(
        "e1",
        ["r1"],
        [
            new_item(
                "i1",
                "r1",
                independence=False,
                description="合成旧式支出",
            )
        ],
    )
    first = plan(records, [ev], ledger, empty_history(), header=header(ledger))
    second = plan(
        records,
        [ev],
        ledger,
        empty_history(),
        header=header(ledger),
        _legacy_candidates=True,
    )
    assert first == second
    assert "reconciliation_only" not in first
    assert "reconciliation_only" not in first["counts"]
    assert set(first["counts"]) == {
        "records",
        "events",
        "items",
        "selected_events",
        "deferred_events",
        "selected_items",
        "deferred_items",
        "transactions",
    }
    audit = first["items"][0]
    assert not {"independence", "bank_refs", "orders", "reconciliation", "rules_digest"} & set(
        audit
    )


def test_reconciliation_only_requires_rules_header_binding_but_keeps_zero_anchor() -> None:
    income = record(
        "r1",
        source_file="合成基金收益.csv",
        occurred_at="2026-10-08T10:00:00",
        amount="12.34",
        currency="CNY",
        direction="neutral",
        direction_raw="不计收支",
        transaction_id="2026100800000001",
        transaction_id_raw="2026100800000001\t",
        order_id="M-INCOME-0001",
        order_id_raw="M-INCOME-0001\t",
        item_raw="合成基金收益发放",
        counterparty_raw="合成基金",
        method_raw="合成基金",
        category_raw="投资理财",
        status_raw="交易成功",
    )
    ledger = fx.make_ledger(
        [
            {
                "check_id": "chk-income",
                "decision_id": "e1",
                "item_id": "i1",
                "record_ids": ["syn-021-record-r1"],
                "checked_at": "2026-11-15T12:00:00+08:00",
                "scope": SCOPE,
                "result": "asset_reviewed",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
            }
        ]
    )
    income_event = event(
        "e1",
        ["r1"],
        [
            {
                "item_id": "i1",
                "kind": "reconciliation_only",
                "refs": ["r1"],
                "primary": "r1",
                "amount_from": "r1.amount",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
                "basis": {
                    "field": "item_raw",
                    "equals": "合成基金收益发放",
                    "semantic": "fund_income",
                },
            }
        ],
    )
    with pytest.raises(Problem) as info:
        plan([income], [income_event], ledger, empty_history())
    assert info.value.exit_code == 6 and info.value.code == "fact_unconfirmed"
    out = plan(
        [income],
        [income_event],
        ledger,
        empty_history(),
        partial=True,
    )
    assert out["transactions"] == [] and out["selected"] == []
    assert out["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert "rules_unbound" in out["deferred"][0]["codes"]
    assert out["counts"]["reconciliation_only"] == 0
    assert out["reconciliation_only"] == {"items": 0, "records": 0, "amounts": {}}
    audit = out["items"][0]
    assert audit["anchor_record_id"] == "" and audit["external_id"] == ""
    assert audit["reconciliation"]["amount"] == "12.34"
    assert audit["rules_digest"] == ""


def test_unclaimed_external_candidate_links_other_event_into_closure() -> None:
    import test_purchase_proofs as proof_fixtures

    rows = proof_fixtures.default_set_records()
    rows["extra"] = proof_fixtures.platform_row(
        "extra",
        amount="40.00",
        time_text="17:20:00",
        merchant="Other shop",
        record_no="9",
    )
    records = list(rows.values())
    set_event = event(
        "e1",
        ["b1", "b2", "o1", "o2"],
        [proof_fixtures.set_item()],
    )
    ordinary_event = event(
        "e2",
        ["extra"],
        [
            {
                "item_id": "i2",
                "kind": "new",
                "refs": ["extra"],
                "primary": "extra",
                "anchor": "extra",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "201"},
                    "amount_from": "extra.amount",
                    "date_from": "extra.occurred_at",
                    "description": "合成普通平台消费",
                },
            }
        ],
    )
    ledger = fx.make_ledger(
        [
            not_found(
                "e1",
                "s1",
                ["rec-b1", "rec-b2", "rec-o1", "rec-o2"],
                order_record_ids=["rec-o1", "rec-o2"],
            ),
            not_found("e2", "i2", ["rec-extra"]),
        ]
    )
    with pytest.raises(Problem) as info:
        plan(records, [set_event, ordinary_event], ledger, empty_history(), header=header(ledger))
    assert info.value.exit_code == 6 and info.value.code == "fact_unconfirmed"
    out = plan(
        records,
        [set_event, ordinary_event],
        ledger,
        empty_history(),
        partial=True,
        header=header(ledger),
    )
    assert out["transactions"] == [] and out["selected"] == []
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e1", "e2"}
    assert deferred["e1"]["causes"] == ["fact_unconfirmed"]
    assert "set_candidate_unclaimed" in deferred["e1"]["codes"]
    assert deferred["e2"]["causes"] == []
    assert deferred["e2"]["closure_from"] == ["e1"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"status_raw": ""},
        {"source": "wechat"},
    ],
)
def test_reconciliation_backdated_check_precedes_exit6_insufficiency(
    overrides: dict[str, str],
) -> None:
    income = record(
        "r1",
        source_file="合成基金收益.csv",
        occurred_at="2026-10-08T10:00:00",
        amount="12.34",
        currency="CNY",
        direction="neutral",
        direction_raw="不计收支",
        transaction_id="2026100800000001",
        transaction_id_raw="2026100800000001\t",
        order_id="M-INCOME-0001",
        order_id_raw="M-INCOME-0001\t",
        item_raw="合成基金收益发放",
        counterparty_raw="合成基金",
        method_raw="合成基金",
        category_raw="投资理财",
        status_raw="交易成功",
    )
    income.update(overrides)
    ledger = fx.make_ledger(
        [
            {
                "check_id": "chk-income-backdated",
                "decision_id": "e1",
                "item_id": "i1",
                "record_ids": ["syn-021-record-r1"],
                "checked_at": "2026-10-08T09:59:59+08:00",
                "scope": SCOPE,
                "result": "asset_reviewed",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
            }
        ]
    )
    income_event = event(
        "e1",
        ["r1"],
        [
            {
                "item_id": "i1",
                "kind": "reconciliation_only",
                "refs": ["r1"],
                "primary": "r1",
                "amount_from": "r1.amount",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
                "basis": {
                    "field": "item_raw",
                    "equals": "合成基金收益发放",
                    "semantic": "fund_income",
                },
            }
        ],
    )
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                [income],
                [income_event],
                ledger,
                empty_history(),
                partial=partial,
                header=header(ledger),
            )
        assert info.value.exit_code == 5
        assert info.value.code == "reconciliation_checked_at_precedes_income"


def test_reconciliation_missing_occurred_at_keeps_exit6_insufficiency() -> None:
    income = record(
        "r1",
        source_file="合成基金收益.csv",
        occurred_at="",
        time_precision="",
        amount="12.34",
        currency="CNY",
        direction="neutral",
        direction_raw="不计收支",
        transaction_id="2026100800000001",
        transaction_id_raw="2026100800000001\t",
        order_id="M-INCOME-0001",
        order_id_raw="M-INCOME-0001\t",
        item_raw="合成基金收益发放",
        counterparty_raw="合成基金",
        method_raw="合成基金",
        category_raw="投资理财",
        status_raw="交易成功",
    )
    ledger = fx.make_ledger(
        [
            {
                "check_id": "chk-income-missing-time",
                "decision_id": "e1",
                "item_id": "i1",
                "record_ids": ["syn-021-record-r1"],
                "checked_at": "2026-10-01T12:00:00+08:00",
                "scope": SCOPE,
                "result": "asset_reviewed",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
            }
        ]
    )
    income_event = event(
        "e1",
        ["r1"],
        [
            {
                "item_id": "i1",
                "kind": "reconciliation_only",
                "refs": ["r1"],
                "primary": "r1",
                "amount_from": "r1.amount",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
                "basis": {
                    "field": "item_raw",
                    "equals": "合成基金收益发放",
                    "semantic": "fund_income",
                },
            }
        ],
    )
    with pytest.raises(Problem) as info:
        plan([income], [income_event], ledger, empty_history(), header=header(ledger))
    assert info.value.exit_code == 6 and info.value.code == "fact_unconfirmed"
    out = plan(
        [income],
        [income_event],
        ledger,
        empty_history(),
        partial=True,
        header=header(ledger),
    )
    assert out["transactions"] == []
    assert out["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert "time_missing" in out["deferred"][0]["codes"]


def test_multicurrency_same_card_withdrawals_do_not_conflict() -> None:
    card = "6222******1111"
    method = "中国工商银行储蓄卡(1111)"
    b1 = bank_row("b1", "88.00", "9912.00", "1")
    b2 = bank_row("b2", "52.00", "9860.00", "2")
    b1["source"] = "icbc_fx"
    b2["source"] = "icbc_fx"
    b1["account_raw"] = card
    b2["account_raw"] = card
    o1 = platform_row(
        "o1",
        amount="88.00",
        at="2026-10-09T10:00:01",
        txid="2026100900000001",
        order_id="M-MC-1",
        counterparty="合成商户甲",
        method=method,
        record_no="1",
    )
    o2 = platform_row(
        "o2",
        amount="52.00",
        at="2026-10-09T10:08:02",
        txid="2026100900000002",
        order_id="M-MC-2",
        counterparty="合成商户乙",
        method=method,
        record_no="2",
    )
    usd_row = record(
        "r3",
        source="icbc_fx",
        variant="xlsx",
        file_id=BANK_FILE_ID,
        source_file="合成工行账单.csv",
        record_no="3",
        occurred_at="2026-10-12",
        occurred_raw="2026-10-12",
        time_precision="day",
        account_raw=card,
        amount="",
        currency="",
        actual_amount="15.00",
        actual_currency="USD",
        balance="500.00",
        balance_currency="USD",
        direction="out",
        item_raw="合成外币扣款",
        counterparty_raw="合成外币商户",
    )
    set_ev = event(
        "e1",
        ["b1", "b2", "o1", "o2"],
        [
            {
                "item_id": "set1",
                "kind": "equivalent_set",
                "refs": ["b1", "b2", "o1", "o2"],
                "bank_refs": ["b1", "b2"],
                "orders": [
                    {
                        "ref": "o1",
                        "transaction": {
                            "type": "withdrawal",
                            "source": {"id": "101"},
                            "destination": {"id": "201"},
                            "amount_from": "o1.amount",
                            "date_from": "o1.occurred_at",
                            "description": "合成订单甲",
                        },
                    },
                    {
                        "ref": "o2",
                        "transaction": {
                            "type": "withdrawal",
                            "source": {"id": "101"},
                            "destination": {"id": "201"},
                            "amount_from": "o2.amount",
                            "date_from": "o2.occurred_at",
                            "description": "合成订单乙",
                        },
                    },
                ],
            }
        ],
    )
    usd_ev = event(
        "e2",
        ["r3"],
        [
            new_item(
                "i3",
                "r3",
                source_id="102",
                independence=False,
                amount_field="actual_amount",
                description="合成美元消费",
            )
        ],
    )
    checks = [
        not_found(
            "e1",
            "set1",
            [
                "syn-021-record-b1",
                "syn-021-record-b2",
                "syn-021-record-o1",
                "syn-021-record-o2",
            ],
            order_record_ids=["syn-021-record-o1", "syn-021-record-o2"],
        ),
        not_found("e2", "i3", ["syn-021-record-r3"]),
    ]
    ledger = fx.make_ledger(checks)
    for account in ledger["accounts"]:
        if account["id"] == "102":
            account["currency_code"] = "USD"
    out = plan(
        [b1, b2, o1, o2, usd_row],
        [set_ev, usd_ev],
        ledger,
        empty_history(),
        header=header(ledger),
    )
    assert out["deferred"] == []
    assert out["counts"]["transactions"] == 3
    assert {tx["currency_code"] for tx in out["transactions"]} == {"CNY", "USD"}


def test_corroborated_new_withdrawal_checks_out_bank_ref_for_source_conflict() -> None:
    records, events, _ledger = _equivalent_case("102")
    records = [row for row in records if row["ref"] != "r3"]
    b3 = bank_row("b3", "25.00", "9835.00", "3", occurred_at="2026-10-12")
    o3 = platform_row(
        "o3",
        amount="25.00",
        at="2026-10-12T12:00:00",
        txid="2026101200000003",
        order_id="M-CORR-3",
        counterparty="合成佐证商户",
        method="银行卡",
        file_id="3" * 64,
        source_file="合成另一平台账单.csv",
        record_no="1",
    )
    records.extend([b3, o3])
    corroborated_event = event(
        "e2",
        ["b3", "o3"],
        [
            {
                "item_id": "i3",
                "kind": "new",
                "refs": ["b3", "o3"],
                "primary": "o3",
                "anchor": "o3",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "102"},
                    "destination": {"id": "201"},
                    "amount_from": "o3.amount",
                    "date_from": "o3.occurred_at",
                    "description": "合成银行佐证消费",
                },
            }
        ],
    )
    checks = [
        not_found(
            "e1",
            "set1",
            [
                "syn-021-record-b1",
                "syn-021-record-b2",
                "syn-021-record-o1",
                "syn-021-record-o2",
            ],
            order_record_ids=["syn-021-record-o1", "syn-021-record-o2"],
        ),
        not_found("e2", "i3", ["syn-021-record-b3", "syn-021-record-o3"]),
    ]
    ledger = fx.make_ledger(checks)
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                records,
                [events[0], corroborated_event],
                ledger,
                empty_history(),
                partial=partial,
                header=header(ledger),
            )
        assert info.value.exit_code == 5
        assert info.value.code == "batch_source_mapping_conflict"


def test_platform_card_alias_conflicts_but_debit_vs_credit_is_allowed() -> None:
    r1 = platform_row(
        "r1",
        amount="66.00",
        at="2026-10-11T10:00:01",
        txid="2026101100000001",
        order_id="M-ALIAS-1",
        counterparty="合成商户甲",
        method="工商银行储蓄卡(1111)",
        record_no="1",
    )
    r2_alias = platform_row(
        "r2",
        amount="35.00",
        at="2026-10-12T10:00:01",
        txid="2026101200000002",
        order_id="M-ALIAS-2",
        counterparty="合成商户乙",
        method="中国工商银行(1111)",
        record_no="2",
    )
    checks = [
        not_found("e1", "i1", ["syn-021-record-r1"]),
        not_found("e2", "i2", ["syn-021-record-r2"]),
    ]
    ledger_alias = fx.make_ledger(checks)
    events_alias = [
        event("e1", ["r1"], [new_item("i1", "r1", source_id="101", independence=True)]),
        event("e2", ["r2"], [new_item("i2", "r2", source_id="102", independence=False)]),
    ]
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                [r1, r2_alias],
                events_alias,
                ledger_alias,
                empty_history(),
                partial=partial,
                header=header(ledger_alias),
            )
        assert info.value.exit_code == 5
        assert info.value.code == "batch_source_mapping_conflict"

    r2_credit = platform_row(
        "r2",
        amount="35.00",
        at="2026-10-12T10:00:01",
        txid="2026101200000002",
        order_id="M-CREDIT-2",
        counterparty="合成商户乙",
        method="工商银行信用卡(1111)",
        record_no="2",
    )
    ledger_credit = fx.make_ledger(checks)
    for account in ledger_credit["accounts"]:
        if account["id"] == "103":
            account["currency_code"] = "CNY"
            account["name"] = "合成工行信用卡"
    events_credit = [
        event("e1", ["r1"], [new_item("i1", "r1", source_id="101", independence=True)]),
        event("e2", ["r2"], [new_item("i2", "r2", source_id="103", independence=False)]),
    ]
    out = plan(
        [r1, r2_credit],
        events_credit,
        ledger_credit,
        empty_history(),
        header=header(ledger_credit),
    )
    assert out["deferred"] == []
    assert out["counts"]["transactions"] == 2


def test_non_emitted_ordinary_withdrawal_still_triggers_source_mapping_conflict() -> None:
    records, events, ledger = _equivalent_case("102")
    for row in records:
        if row["ref"] == "r3":
            row["occurred_at"] = ""
            row["time_precision"] = ""
    for partial in (False, True):
        with pytest.raises(Problem) as info:
            plan(
                records,
                events,
                ledger,
                empty_history(),
                partial=partial,
                header=header(ledger),
            )
        assert info.value.exit_code == 5
        assert info.value.code == "batch_source_mapping_conflict"


@pytest.mark.parametrize("extra_method", ["工商银行储蓄卡(1111)+余额宝", ""])
def test_equivalent_set_mixed_or_blank_method_external_candidate_defers_both_events(
    extra_method: str,
) -> None:
    import test_purchase_proofs as proof_fixtures

    rows = proof_fixtures.default_set_records()
    rows["extra"] = proof_fixtures.platform_row(
        "extra",
        amount="40.00",
        time_text="17:20:00",
        merchant="Other shop",
        method=extra_method,
        record_no="9",
    )
    records = list(rows.values())
    set_event = event(
        "e1",
        ["b1", "b2", "o1", "o2"],
        [proof_fixtures.set_item()],
    )
    ordinary_event = event(
        "e2",
        ["extra"],
        [
            {
                "item_id": "i2",
                "kind": "new",
                "refs": ["extra"],
                "primary": "extra",
                "anchor": "extra",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "201"},
                    "amount_from": "extra.amount",
                    "date_from": "extra.occurred_at",
                    "description": "合成混合方式平台消费",
                },
            }
        ],
    )
    ledger = fx.make_ledger(
        [
            not_found(
                "e1",
                "s1",
                ["rec-b1", "rec-b2", "rec-o1", "rec-o2"],
                order_record_ids=["rec-o1", "rec-o2"],
            ),
            not_found("e2", "i2", ["rec-extra"]),
        ]
    )
    with pytest.raises(Problem) as info:
        plan(records, [set_event, ordinary_event], ledger, empty_history(), header=header(ledger))
    assert info.value.exit_code == 6 and info.value.code == "fact_unconfirmed"
    out = plan(
        records,
        [set_event, ordinary_event],
        ledger,
        empty_history(),
        partial=True,
        header=header(ledger),
    )
    assert out["transactions"] == [] and out["selected"] == []
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e1", "e2"}
    assert deferred["e1"]["causes"] == ["fact_unconfirmed"]
    assert "set_candidate_unclaimed" in deferred["e1"]["codes"]
    assert deferred["e2"]["causes"] == []
    assert deferred["e2"]["closure_from"] == ["e1"]
