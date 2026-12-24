"""High-signal synthetic planning acceptance for 0.2.1 ``/2`` additions.

Only fabricated records, ledger snapshots and decisions are used; no real
statements, ``private/``, ``batches/``, ``samples/`` or network are touched.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

import v2_fixtures as fx
from table2firefly import history as history_module
from table2firefly.models import RECORD_COLUMNS, Problem, digest
from table2firefly.planning import DECISIONS_V2_SCHEMA, plan, validate_header

NS = "synthetic-ledger-v2"
BATCH_ID, RULES_DIGEST = "a" * 64, "b" * 64
RULE_REF = "synthetic-rules-v21"
CHECKED_AT = "2026-10-05T12:00:00+08:00"
INCOME_CHECKED_AT = "2026-11-15T12:00:00+08:00"
SCOPE = "合成账本全部相关账户与候选日期，已核完所有结果页"
INCOME_RAW = "合成基金收益发放"
METHOD = "中国工商银行储蓄卡(1234)"


def record(ref: str, **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        record_id=f"syn-v21-record-{ref}",
        ref=ref,
        file_id="f" * 64,
        source="alipay",
        variant="csv",
        source_file="合成验收.csv",
        record_no="1",
        occurred_at="2026-10-08T10:00:00",
        time_precision="second",
        timezone="Asia/Shanghai",
        amount="12.34",
        currency="CNY",
        direction="out",
        raw_cells_json="[]",
        flags_json="[]",
    )
    row.update(fields)
    return row


def event(
    eid: str, members: list[str], items: list[dict[str, Any]], reason: str = "合成验收决定"
) -> dict[str, Any]:
    return {
        "decision_id": eid,
        "members": members,
        "items": items,
        "links": [],
        "reason": reason,
        "links_complete": True,
    }


def empty_history() -> dict[str, Any]:
    return {"schema": "t2f-history-state/1", "ledger_namespace": NS, "items": {}}


def header(ledger: dict[str, Any]) -> dict[str, Any]:
    value = fx.v2_header(BATCH_ID, digest(ledger), RULES_DIGEST, rules_ref=RULE_REF)
    assert set(value) == {"schema", "batch_id", "ledger_digest", "rules_ref", "rules_digest"}
    assert value["schema"] == DECISIONS_V2_SCHEMA
    return value


def expect_problem(fn: Any, exit_code: int) -> Problem:
    with pytest.raises(Problem) as excinfo:
        fn()
    assert excinfo.value.exit_code == exit_code
    return excinfo.value


def deferred(out: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["event_id"]: entry for entry in out["deferred"]}


def nf_check(eid: str, item_id: str, record_ids: list[str]) -> dict[str, Any]:
    return fx.check_not_found(f"chk-{eid}-{item_id}", eid, item_id, record_ids)


def income_row(
    ref: str = "r1",
    amount: str = "12.34",
    *,
    txid: str = "2026100800000001",
    order: str = "M-INCOME-0001",
    at: str = "2026-10-08T10:00:00",
) -> dict[str, str]:
    return record(
        ref,
        source_file="合成基金收益.csv",
        occurred_at=at,
        amount=amount,
        direction="neutral",
        direction_raw="不计收支",
        transaction_id=txid,
        transaction_id_raw=f"{txid}\t",
        order_id=order,
        order_id_raw=f"{order}\t",
        item_raw=INCOME_RAW,
        counterparty_raw="合成基金",
        method_raw="合成基金",
        category_raw="投资理财",
        status_raw="交易成功",
    )


def income_event(eid: str = "e1", ref: str = "r1", item_id: str = "i1") -> dict[str, Any]:
    item = {
        "item_id": item_id,
        "kind": "reconciliation_only",
        "refs": [ref],
        "primary": ref,
        "amount_from": f"{ref}.amount",
        "asset_account_id": "101",
        "policy": "aggregate_fund_income",
        "basis": {"field": "item_raw", "equals": INCOME_RAW, "semantic": "fund_income"},
    }
    return event(eid, [ref], [item], "合成基金收益整体对账")


def income_check(eid: str, item_id: str, record_id: str) -> dict[str, Any]:
    return {
        "check_id": f"chk-{eid}-{item_id}",
        "decision_id": eid,
        "item_id": item_id,
        "record_ids": [record_id],
        "checked_at": INCOME_CHECKED_AT,
        "scope": SCOPE,
        "result": "asset_reviewed",
        "asset_account_id": "101",
        "policy": "aggregate_fund_income",
    }


def platform_row(
    ref: str = "r1",
    *,
    amount: str = "66.00",
    at: str = "2026-10-11T10:00:01",
    txid: str | None = None,
    order: str | None = None,
    merchant: str = "合成商户",
    method: str = METHOD,
    status: str = "交易成功",
    source: str = "alipay",
    file: str = "合成平台账单.csv",
    file_id: str = "a" * 64,
    no: str = "1",
) -> dict[str, str]:
    suffix = "".join(ch for ch in ref if ch.isdigit()) or "1"
    txn, oid = txid or f"2026{suffix.zfill(14)}", order or f"M{suffix.zfill(14)}"
    return record(
        ref,
        source=source,
        variant="csv" if source == "alipay" else "xlsx",
        file_id=file_id,
        source_file=file,
        record_no=no,
        occurred_at=at,
        amount=amount,
        direction_raw="支出",
        transaction_id=txn,
        transaction_id_raw=f"{txn}\t",
        order_id=oid,
        order_id_raw=f"{oid}\t",
        item_raw="合成平台消费",
        counterparty_raw=merchant,
        method_raw=method,
        category_raw="合成分类",
        status_raw=status,
    )


def new_item(
    item_id: str,
    refs: list[str],
    primary: str,
    desc: str,
    *,
    field: str = "amount",
    proof: bool = False,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "item_id": item_id,
        "kind": "new",
        "refs": list(refs),
        "primary": primary,
        "anchor": primary,
        "transaction": {
            "type": "withdrawal",
            "source": {"id": "101"},
            "destination": {"id": "201"},
            "amount_from": f"{primary}.{field}",
            "date_from": f"{primary}.occurred_at",
            "description": desc,
        },
    }
    if proof:
        item["independence"] = {"order_ref": primary}
    return item


def icbc_row(
    ref: str,
    amount: str,
    balance: str,
    no: str,
    *,
    day: str = "2026-10-09",
    file: str = "合成工行账单.csv",
    file_id: str = "1" * 64,
    merchant: str = "合成支付通道",
) -> dict[str, str]:
    return record(
        ref,
        source="icbc_cny",
        file_id=file_id,
        source_file=file,
        record_no=no,
        occurred_at=day,
        occurred_raw=day,
        time_precision="day",
        amount="",
        currency="",
        actual_amount=amount,
        actual_currency="CNY",
        balance=balance,
        balance_currency="CNY",
        counterparty_raw=merchant,
        item_raw="合成银行扣款",
    )


def test_reconciliation_only_counts_selected_and_aggregates() -> None:
    records = [
        income_row("r1", "12.34", txid="2026100800000001", order="M-1"),
        income_row("r2", "20.06", txid="2026100800000002", order="M-2", at="2026-10-09T10:00:00"),
        income_row("r3", "99.99", txid="2026100800000003", order="M-3", at="2026-10-10T10:00:00"),
    ]
    events = [
        income_event("e1", "r1", "i1"),
        income_event("e2", "r2", "i2"),
        income_event("e3", "r3", "i3"),
    ]
    ledger = fx.make_ledger(
        [
            income_check("e1", "i1", "syn-v21-record-r1"),
            income_check("e2", "i2", "syn-v21-record-r2"),
        ]
    )
    hdr = header(ledger)
    validate_header(hdr, ledger_digest=digest(ledger), batch_id=BATCH_ID)
    bad = expect_problem(
        lambda: validate_header(dict(hdr, extra={}), ledger_digest=digest(ledger)), 5
    )
    assert bad.code == "invalid_header"
    strict = expect_problem(lambda: plan(records, events, ledger, empty_history(), header=hdr), 6)
    assert strict.code == "fact_unconfirmed"
    out = plan(records, events, ledger, empty_history(), partial=True, header=hdr)
    assert out["transactions"] == [] and out["deferred"]
    assert (out["rules_ref"], out["rules_digest"]) == (RULE_REF, RULES_DIGEST)
    assert out["counts"]["reconciliation_only"] == 2
    assert out["reconciliation_only"] == {"items": 2, "records": 2, "amounts": {"CNY": "32.40"}}
    audit = {item["item_id"]: item for item in out["items"]}
    assert audit["i1"]["status"] == audit["i2"]["status"] == "selected"
    assert audit["i1"]["external_ids"] == audit["i2"]["external_ids"] == []
    assert audit["i1"]["outputs"] == audit["i2"]["outputs"] == []
    entry = deferred(out)["e3"]
    assert entry["causes"] == ["fact_unconfirmed"] and "missing_check" in entry["codes"]
    assert entry["readback_frozen"] is False


@pytest.mark.parametrize(
    ("variant", "code"),
    [
        ("ordinary_out", 5),
        ("bad_policy_check", 5),
        ("early_review", 5),
        ("missing_basis", 5),
        ("missing_check", 6),
        ("unproven_basis", 6),
    ],
)
def test_reconciliation_only_rejects_disguise_or_missing_proof(variant: str, code: int) -> None:
    row, ev = income_row(), income_event()
    checks = [income_check("e1", "i1", row["record_id"])]
    if variant == "ordinary_out":
        row["direction"], row["direction_raw"] = "out", "支出"
    elif variant == "bad_policy_check":
        checks[0]["policy"] = "per_transaction"
    elif variant == "early_review":
        checks[0]["checked_at"] = "2026-10-07T12:00:00+08:00"
    elif variant == "missing_basis":
        ev["items"][0].pop("basis")
    elif variant == "missing_check":
        checks = []
    elif variant == "unproven_basis":
        row["item_raw"] = ""
    ledger = fx.make_ledger(checks)
    problem = expect_problem(
        lambda: plan([row], [ev], ledger, empty_history(), header=header(ledger)), code
    )
    if code == 5:
        return
    assert problem.code == "fact_unconfirmed"
    out = plan([row], [ev], ledger, empty_history(), partial=True, header=header(ledger))
    assert out["transactions"] == [] and out["selected"] == []
    assert out["counts"].get("reconciliation_only", 0) == 0
    assert out["deferred"][0]["causes"] == ["fact_unconfirmed"]
    if variant == "missing_check":
        assert "missing_check" in out["deferred"][0]["codes"]


def test_reconciliation_only_historical_anchor_conflict_blocks() -> None:
    row = income_row()
    ledger = fx.make_ledger([income_check("e1", "i1", row["record_id"])])
    external = "t2f1_" + digest(["t2f1", NS, row["record_id"]])
    state = empty_history()
    state["items"][external] = {
        "external_id": external,
        "anchor_record_id": row["record_id"],
        "status": "active",
        "record_ids": [row["record_id"]],
        "business_fingerprint": "c" * 64,
        "candidate_fingerprint": "d" * 64,
    }
    expect_problem(lambda: plan([row], [income_event()], ledger, state, header=header(ledger)), 5)


@pytest.mark.parametrize("grouping", ["same_event", "cross_event"])
@pytest.mark.parametrize("difference", ["second", "merchant"])
def test_independence_releases_same_or_cross_event_pair_with_old_t2f1_ids(
    grouping: str, difference: str
) -> None:
    first = platform_row("r1", txid="2026101100000001", order="M-1101")
    second = {"txid": "2026101100000002", "order": "M-1102", "no": "2"}
    if difference == "second":
        second["at"] = "2026-10-11T10:00:42"
    else:
        second["merchant"] = "合成商户乙"
    records = [first, platform_row("r2", **second)]
    if grouping == "same_event":
        items = [
            new_item("i1", ["r1"], "r1", "独立订单甲", proof=True),
            new_item("i2", ["r2"], "r2", "独立订单乙", proof=True),
        ]
        events = [event("e1", ["r1", "r2"], items, "同事件独立订单")]
        checks = [
            nf_check("e1", "i1", ["syn-v21-record-r1"]),
            nf_check("e1", "i2", ["syn-v21-record-r2"]),
        ]
    else:
        events = [
            event("e1", ["r1"], [new_item("i1", ["r1"], "r1", "独立订单甲", proof=True)]),
            event("e2", ["r2"], [new_item("i2", ["r2"], "r2", "独立订单乙", proof=True)]),
        ]
        checks = [
            nf_check("e1", "i1", ["syn-v21-record-r1"]),
            nf_check("e2", "i2", ["syn-v21-record-r2"]),
        ]
    ledger = fx.make_ledger(checks)
    out = plan(records, events, ledger, empty_history(), header=header(ledger))
    assert out["deferred"] == [] and out["counts"]["transactions"] == 2
    assert {tx["external_id"] for tx in out["transactions"]} == {
        "t2f1_" + digest(["t2f1", NS, "syn-v21-record-r1"]),
        "t2f1_" + digest(["t2f1", NS, "syn-v21-record-r2"]),
    }


def test_same_event_two_new_items_same_bank_counterparty_is_not_readback_frozen() -> None:
    records = [
        icbc_row("r1", "45.00", "9911.00", "1", day="2026-10-12"),
        icbc_row("r2", "45.00", "9866.00", "2", day="2026-10-12"),
        platform_row(
            "r3",
            amount="45.00",
            at="2026-10-12T10:00:01",
            txid="2026101200000001",
            order="M-1201",
            merchant="合成商户甲",
        ),
        platform_row(
            "r4",
            amount="45.00",
            at="2026-10-12T10:00:09",
            txid="2026101200000002",
            order="M-1202",
            merchant="合成商户乙",
            no="2",
        ),
    ]
    items = [
        new_item("i1", ["r1", "r3"], "r1", "合成银行消费甲", field="actual_amount"),
        new_item("i2", ["r2", "r4"], "r2", "合成银行消费乙", field="actual_amount"),
    ]
    events = [event("e1", ["r1", "r2", "r3", "r4"], items, "同事件两笔疑似重复")]
    ledger = fx.make_ledger(
        [
            nf_check("e1", "i1", ["syn-v21-record-r1", "syn-v21-record-r3"]),
            nf_check("e1", "i2", ["syn-v21-record-r2", "syn-v21-record-r4"]),
        ]
    )
    strict = expect_problem(
        lambda: plan(records, events, ledger, empty_history(), header=header(ledger)), 6
    )
    assert strict.code == "fact_unconfirmed"
    out = plan(records, events, ledger, empty_history(), partial=True, header=header(ledger))
    assert out["transactions"] == [] and out["selected"] == []
    entry = deferred(out)["e1"]
    assert entry["causes"] == ["fact_unconfirmed"]
    assert "strong_overlap_candidate" in entry["codes"] and not entry["readback_frozen"]


@pytest.mark.parametrize(
    "variant",
    ["shared_txid", "same_second_same_merchant", "generic_method", "bank_third", "missing_check"],
)
def test_independence_failures_third_candidate_and_missing_check(variant: str) -> None:
    if variant == "bank_third":
        records = [
            platform_row(
                "r1",
                amount="58.00",
                at="2026-10-15T10:00:01",
                txid="2026101500000001",
                order="M-1501",
            ),
            platform_row(
                "r2",
                amount="58.00",
                at="2026-10-15T10:00:02",
                txid="2026101500000002",
                order="M-1502",
                no="2",
            ),
            icbc_row("r3", "58.00", "9942.00", "1", day="2026-10-15", merchant="合成银行商户"),
        ]
        items = [
            new_item("i1", ["r1"], "r1", "平台消费甲", proof=True),
            new_item("i2", ["r2"], "r2", "平台消费乙", proof=True),
        ]
        bank_item = new_item("ib", ["r3"], "r3", "合成银行扣款", field="actual_amount")
        events = [
            event("e-plat", ["r1", "r2"], items, "独立平台订单"),
            event("e-bank", ["r3"], [bank_item]),
        ]
        checks = [
            nf_check("e-plat", "i1", ["syn-v21-record-r1"]),
            nf_check("e-plat", "i2", ["syn-v21-record-r2"]),
            nf_check("e-bank", "ib", ["syn-v21-record-r3"]),
        ]
        expected = {"e-plat", "e-bank"}
    else:
        first = {"at": "2026-10-13T10:00:01", "txid": "2026101300000001", "order": "M-1301"}
        second: dict[str, Any] = {
            "at": "2026-10-13T10:00:02",
            "txid": "2026101300000002",
            "order": "M-1302",
        }
        if variant == "shared_txid":
            second["txid"] = first["txid"]
        elif variant == "same_second_same_merchant":
            second["at"] = first["at"]
        elif variant == "generic_method":
            first["method"] = second["method"] = "银行卡"
        records = [platform_row("r1", **first), platform_row("r2", **second, no="2")]
        events = [
            event("e1", ["r1"], [new_item("i1", ["r1"], "r1", "消费甲", proof=True)]),
            event("e2", ["r2"], [new_item("i2", ["r2"], "r2", "消费乙", proof=True)]),
        ]
        checks = [nf_check("e1", "i1", ["syn-v21-record-r1"])]
        if variant != "missing_check":
            checks.append(nf_check("e2", "i2", ["syn-v21-record-r2"]))
        expected = {"e1", "e2"}
    ledger = fx.make_ledger(checks)
    if variant == "shared_txid":
        expect_problem(
            lambda: plan(records, events, ledger, empty_history(), header=header(ledger)), 5
        )
        expect_problem(
            lambda: plan(
                records, events, ledger, empty_history(), partial=True, header=header(ledger)
            ),
            5,
        )
        return
    strict = expect_problem(
        lambda: plan(records, events, ledger, empty_history(), header=header(ledger)), 6
    )
    assert strict.code == "fact_unconfirmed"
    out = plan(records, events, ledger, empty_history(), partial=True, header=header(ledger))
    if variant == "missing_check":
        assert [tx["decision_id"] for tx in out["transactions"]] == ["e1"]
        entry = deferred(out)["e2"]
        assert entry["causes"] == ["fact_unconfirmed"] and "missing_check" in entry["codes"]
        return
    assert out["transactions"] == [] and out["selected"] == []
    entries = deferred(out)
    assert set(entries) == expected
    assert all(entry["causes"] == ["fact_unconfirmed"] for entry in entries.values())
    assert all("strong_overlap_candidate" in entry["codes"] for entry in entries.values())
    assert all(not entry["readback_frozen"] for entry in entries.values())


def order_tx(ref: str, desc: str) -> dict[str, Any]:
    return {
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "amount_from": f"{ref}.amount",
        "date_from": f"{ref}.occurred_at",
        "description": desc,
        "category_id": "501",
        "budget_id": "601",
    }


def equiv_case(
    prefix: str = "",
    *,
    eid: str = "e1",
    banks: tuple[str, str] = ("88.00", "52.00"),
    orders: tuple[str, str] = ("88.00", "52.00"),
    source: str = "alipay",
    merchants: tuple[str, str] = ("合成商户甲", "合成商户乙"),
    descs: tuple[str, str] = ("合成订单甲", "合成订单乙"),
    day: str = "2026-10-09",
    txids: tuple[str, str] = ("2026100910000001", "2026100910000002"),
) -> tuple[list[dict[str, str]], dict[str, Any], dict[str, Any]]:
    brefs, orefs = [f"{prefix}b1", f"{prefix}b2"], [f"{prefix}o1", f"{prefix}o2"]
    oids = tuple(f"M-{txid}" for txid in txids)
    remaining = Decimal("10000.00")
    balances = []
    for amount in banks:
        remaining -= Decimal(amount)
        balances.append(f"{remaining:.2f}")
    records = [
        icbc_row(brefs[0], banks[0], balances[0], "1", day=day),
        icbc_row(brefs[1], banks[1], balances[1], "2", day=day),
        platform_row(
            orefs[0],
            amount=orders[0],
            at=f"{day}T10:00:01",
            txid=txids[0],
            order=oids[0],
            merchant=merchants[0],
            source=source,
        ),
        platform_row(
            orefs[1],
            amount=orders[1],
            at=f"{day}T10:08:02",
            txid=txids[1],
            order=oids[1],
            merchant=merchants[1],
            source=source,
            no="2",
        ),
    ]
    item_id = f"set{prefix or '1'}"
    item = {
        "item_id": item_id,
        "kind": "equivalent_set",
        "refs": [*brefs, *orefs],
        "bank_refs": brefs,
        "orders": [
            {"ref": orefs[0], "transaction": order_tx(orefs[0], descs[0])},
            {"ref": orefs[1], "transaction": order_tx(orefs[1], descs[1])},
        ],
    }
    by_ref = {row["ref"]: row for row in records}
    check = {
        "check_id": f"chk-{eid}-{item_id}",
        "decision_id": eid,
        "item_id": item_id,
        "record_ids": sorted(row["record_id"] for row in records),
        "order_record_ids": sorted(by_ref[ref]["record_id"] for ref in orefs),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }
    return records, event(eid, [*brefs, *orefs], [item], "合成银行与平台等价集合"), check


def test_equivalent_set_stable_t2f2_ids_reorder_and_bindings() -> None:
    records, ev, check = equiv_case()
    ledger = fx.make_ledger([check])
    out = plan(records, [ev], ledger, empty_history(), header=header(ledger))
    assert out["deferred"] == [] and out["counts"]["transactions"] == 2
    assert "reconciliation_only" not in out
    by_ref = {row["ref"]: row for row in records}
    all_ids = sorted(row["record_id"] for row in records)
    anchor = min(by_ref["o1"]["record_id"], by_ref["o2"]["record_id"])
    parts = {
        amt: "order_" + digest(["t2f-order/1", by_ref[ref]["record_id"]])
        for amt, ref in (("88.00", "o1"), ("52.00", "o2"))
    }
    expected = {
        amt: "t2f2_" + digest(["t2f2", NS, anchor, "set1", part]) for amt, part in parts.items()
    }
    tx_by_amt = {tx["amount"]: tx for tx in out["transactions"]}
    for amt, tx in tx_by_amt.items():
        assert tx["external_id"] == expected[amt]
        assert (tx["type"], tx["currency_code"], tx["record_ids"]) == ("withdrawal", "CNY", all_ids)
        assert tx["description"] == ("合成订单甲" if amt == "88.00" else "合成订单乙")
        assert tx["date"] == ("2026-10-09 10:00:01" if amt == "88.00" else "2026-10-09 10:08:02")
    audit = out["items"][0]
    assert audit["kind"] == "equivalent_set" and audit["status"] == "selected"
    assert {o["external_id"]: o["part"] for o in audit["outputs"]} == {
        expected[amt]: parts[amt] for amt in ("88.00", "52.00")
    }
    assert audit["omitted_active"] == []
    reordered = copy.deepcopy(ev)
    for key in ("refs", "bank_refs", "orders"):
        reordered["items"][0][key].reverse()
    again = plan(
        list(reversed(records)), [reordered], ledger, empty_history(), header=header(ledger)
    )
    assert {tx["amount"]: (tx["external_id"], tx["date"]) for tx in again["transactions"]} == {
        amt: (tx["external_id"], tx["date"]) for amt, tx in tx_by_amt.items()
    }

    bad_cases: list[Any] = [
        ("multiset", equiv_case(banks=("60.00", "40.00"), orders=("50.00", "50.00")))
    ]
    bad = copy.deepcopy(check)
    bad.pop("order_record_ids")
    bad_cases.append(("missing_order_ids", (records, ev, bad)))
    bad = copy.deepcopy(check)
    bad["record_ids"] = bad["record_ids"][:2]
    bad_cases.append(("partial_record_ids", (records, ev, bad)))
    bad = copy.deepcopy(check)
    bad["order_record_ids"] = [check["order_record_ids"][0], records[0]["record_id"]]
    bad_cases.append(("wrong_order_ids", (records, ev, bad)))
    bad_ev = copy.deepcopy(ev)
    bad_ev["items"][0]["anchor"] = "o1"
    bad_cases.append(("handwritten_anchor", (records, bad_ev, check)))
    bad_ev = copy.deepcopy(ev)
    bad_ev["items"][0]["order_record_ids"] = list(check["order_record_ids"])
    bad_cases.append(("input_order_ids", (records, bad_ev, check)))
    bad_cases.append(("duplicate_txid", equiv_case(txids=("SAME-TX", "SAME-TX"))))
    for _name, (recs, bad_ev, bad_ck) in bad_cases:
        bad_ledger = fx.make_ledger([bad_ck])
        expect_problem(
            lambda recs=recs, bad_ev=bad_ev, bad_ledger=bad_ledger: plan(
                recs, [bad_ev], bad_ledger, empty_history(), header=header(bad_ledger)
            ),
            5,
        )


def history_state(
    out: dict[str, Any], records: list[dict[str, str]], statuses: dict[str, str]
) -> dict[str, Any]:
    audit = out["items"][0]
    by_ext = {tx["external_id"]: tx for tx in out["transactions"]}
    by_ref = {row["ref"]: row for row in records}
    evidence = sorted(
        {
            v
            for ref in audit["refs"]
            if (v := history_module.evidence_candidate_fingerprint(by_ref[ref]))
        }
    )
    items = {}
    for output in audit["outputs"]:
        ext, tx = output["external_id"], by_ext[output["external_id"]]
        items[ext] = {
            "external_id": ext,
            "item_id": audit["item_id"],
            "part": output["part"],
            "anchor_record_id": audit["anchor_record_id"],
            "decision_id": audit["event_id"],
            "record_ids": tx["record_ids"],
            "business_fingerprint": history_module.business_fingerprint(tx),
            "candidate_fingerprint": history_module.candidate_fingerprint(tx),
            "evidence_fingerprints": evidence,
            "status": statuses[ext],
        }
    return {"schema": "t2f-history-state/1", "ledger_namespace": NS, "items": items}


def test_equivalent_set_active_absent_retry_and_member_swap() -> None:
    records, ev, check = equiv_case()
    initial = plan(
        records,
        [ev],
        fx.make_ledger([check]),
        empty_history(),
        header=header(fx.make_ledger([check])),
    )
    by_amt = {tx["amount"]: tx for tx in initial["transactions"]}
    active, absent = by_amt["88.00"]["external_id"], by_amt["52.00"]["external_id"]
    state = history_state(initial, records, {active: "active", absent: "absent"})
    by_ref = {row["ref"]: row for row in records}
    active_rid, absent_rid = by_ref["o1"]["record_id"], by_ref["o2"]["record_id"]
    retry_check = copy.deepcopy(check)
    retry_check["order_record_ids"] = [absent_rid]
    retry_ledger = fx.make_ledger([retry_check])
    retry = plan(records, [ev], retry_ledger, state, header=header(retry_ledger))
    assert retry["deferred"] == [] and retry["counts"]["transactions"] == 1
    tx = retry["transactions"][0]
    assert (tx["external_id"], tx["amount"], tx["description"]) == (absent, "52.00", "合成订单乙")
    assert tx["record_ids"] == sorted(row["record_id"] for row in records)
    audit = retry["items"][0]
    assert audit["outputs"] == [
        {"external_id": absent, "part": "order_" + digest(["t2f-order/1", absent_rid])}
    ]
    assert audit["omitted_active"] == [
        {"external_id": active, "part": "order_" + digest(["t2f-order/1", active_rid])}
    ]
    for wrong in ([active_rid], [active_rid, absent_rid]):
        bad_check = copy.deepcopy(check)
        bad_check["order_record_ids"] = wrong
        bad_ledger = fx.make_ledger([bad_check])
        expect_problem(
            lambda bad_ledger=bad_ledger: plan(
                records, [ev], bad_ledger, state, header=header(bad_ledger)
            ),
            5,
        )
    swapped = copy.deepcopy(ev)
    orders = swapped["items"][0]["orders"]
    orders[0]["transaction"], orders[1]["transaction"] = (
        orders[1]["transaction"],
        orders[0]["transaction"],
    )
    expect_problem(
        lambda: plan(records, [swapped], retry_ledger, state, header=header(retry_ledger)), 5
    )


def test_mixed_scale_synthetic_plan_counts_totals_and_missing_review() -> None:
    records: list[dict[str, str]] = []
    events: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    consumption_total = Decimal("0")
    start = date(2026, 1, 1)
    for i in range(185):
        day = (start + timedelta(days=i)).isoformat()
        amt = Decimal("10.00") + Decimal(i) * Decimal("0.05")
        consumption_total += amt
        bref, pref = f"c{i + 1:03d}b", f"c{i + 1:03d}p"
        bank = record(
            bref,
            source="ccb",
            variant="txt",
            file_id="c" * 64,
            source_file="合成建行账单.txt",
            record_no=str(i * 2 + 1),
            occurred_at=day,
            time_precision="day",
            amount="",
            currency="",
            actual_amount=f"{amt:.2f}",
            actual_currency="CNY",
            counterparty_raw=f"合成商户{i + 1:03d}",
        )
        platform = platform_row(
            pref,
            amount=f"{amt:.2f}",
            at=f"{day}T10:00:{i % 60:02d}",
            txid=f"2026{i + 1:04d}0001",
            order=f"ORD-{i + 1:04d}",
            merchant=f"合成商户{i + 1:03d}",
            file="合成支付宝账单.csv",
            file_id="d" * 64,
            no=str(i * 2 + 2),
        )
        records.extend([bank, platform])
        eid = f"c{i + 1:03d}"
        events.append(
            event(
                eid,
                [bref, pref],
                [new_item("i1", [bref, pref], pref, f"合成消费{i + 1:03d}")],
                "合成同笔双凭证消费",
            )
        )
        checks.append(nf_check(eid, "i1", [bank["record_id"], platform["record_id"]]))

    zrefs = [f"z{i + 1:02d}" for i in range(11)]
    for ref in zrefs:
        records.append(
            record(
                ref,
                occurred_at="2026-07-15T12:00:00",
                amount="0.00",
                direction="neutral",
                direction_raw="不计收支",
                status_raw="交易关闭",
            )
        )
    events.append(
        event(
            "zeros",
            zrefs,
            [
                {"item_id": f"z{i + 1}", "kind": "no_movement", "refs": [ref], "primary": ref}
                for i, ref in enumerate(zrefs)
            ],
            "合成明确零额记录",
        )
    )

    for i, amt in enumerate(("71.11", "72.22"), 1):
        ref, day = f"e{i}", f"2026-08-0{i}"
        row = record(
            ref, occurred_at=f"{day}T08:00:00", amount=amt, counterparty_raw=f"合成已有商户{i}"
        )
        records.append(row)
        eid, item, group, journal = f"ex{i}", f"i{i}", str(700 + i), str(800 + i)
        existing = {
            "item_id": item,
            "kind": "existing",
            "refs": [ref],
            "primary": ref,
            "existing_group_id": group,
            "existing_journal_id": journal,
        }
        events.append(event(eid, [ref], [existing], "合成已匹配既有交易"))
        checks.append(
            fx.check_matched(
                f"chk-{eid}",
                eid,
                item,
                [row["record_id"]],
                group_id=group,
                journals=[
                    fx.journal(
                        journal,
                        day=day,
                        sides=[
                            fx.journal_side("101", "out", amt),
                            fx.journal_side("201", "in", amt),
                        ],
                    )
                ],
            )
        )

    equiv_total = Decimal("0")
    specs = [
        ("alipay", ("同", "同"), "2026-09-01", ("121.10", "121.10")),
        ("alipay", ("甲", "乙"), "2026-09-02", ("131.10", "131.10")),
        ("wechat", ("同", "同"), "2026-09-03", ("141.10", "141.10")),
        ("wechat", ("甲", "乙"), "2026-09-04", ("151.10", "151.10")),
    ]
    for i, (source, merchants, day, amts) in enumerate(specs, 1):
        recs, ev, ck = equiv_case(
            f"eq{i}",
            eid=f"eq{i}",
            banks=amts,
            orders=amts,
            source=source,
            merchants=merchants,
            descs=(f"合成等价{i}甲", f"合成等价{i}乙"),
            day=day,
            txids=(f"2026090{i}000001", f"2026090{i}000002"),
        )
        records.extend(recs)
        events.append(ev)
        checks.append(ck)
        equiv_total += sum((Decimal(value) for value in amts), Decimal("0"))

    income_rows: list[dict[str, str]] = []
    for i in range(10):
        ref = f"inc{i + 1:02d}"
        amt = Decimal("3.10") + Decimal(i) * Decimal("0.37")
        row = income_row(
            ref,
            f"{amt:.2f}",
            txid=f"20261101{i + 1:06d}",
            order=f"M-INC{i + 1:02d}",
            at=f"2026-11-{i + 1:02d}T09:00:00",
        )
        records.append(row)
        income_rows.append(row)
        eid = f"inc{i + 1:02d}"
        events.append(income_event(eid, ref, "i1"))
        checks.append(income_check(eid, "i1", row["record_id"]))

    assert (len(records), len(events), len(checks)) == (409, 202, 201)
    ledger = fx.make_ledger(checks)
    out = plan(records, events, ledger, empty_history(), header=header(ledger))
    assert out["counts"]["records"] == len(out["evidence"]) == 409
    assert len({entry["record_id"] for entry in out["evidence"]}) == 409
    assert all(entry["status"] == "selected" for entry in out["evidence"])
    assert out["deferred"] == [] and out["counts"]["deferred_events"] == 0
    assert out["counts"]["selected_events"] == len(out["selected"]) == 202
    ext = [tx["external_id"] for tx in out["transactions"]]
    assert out["counts"]["transactions"] == len(ext) == len(set(ext)) == 193
    assert sum(v.startswith("t2f1_") for v in ext) == 185
    assert sum(v.startswith("t2f2_") for v in ext) == 8
    income_evidence = sum((Decimal(row["amount"]) for row in income_rows), Decimal("0"))
    assert out["counts"]["reconciliation_only"] == 10
    assert out["reconciliation_only"] == {
        "items": 10,
        "records": 10,
        "amounts": {"CNY": f"{income_evidence:.2f}"},
    }
    items = out["items"]
    assert len([x for x in items if x["kind"] == "existing"]) == 2
    assert len([x for x in items if x["kind"] == "reconciliation_only"]) == 10
    assert len([x for x in items if x["kind"] == "no_movement"]) == 11
    assert all(
        x["external_ids"] == [] for x in items if x["kind"] in {"existing", "reconciliation_only"}
    )
    assert sum((Decimal(tx["amount"]) for tx in out["transactions"]), Decimal("0")) == (
        consumption_total + equiv_total
    )

    bad_ledger = copy.deepcopy(ledger)
    assert bad_ledger["checks"].pop()["result"] == "asset_reviewed"
    strict = expect_problem(
        lambda: plan(records, events, bad_ledger, empty_history(), header=header(bad_ledger)), 6
    )
    assert strict.code == "fact_unconfirmed"
    partial = plan(
        records, events, bad_ledger, empty_history(), partial=True, header=header(bad_ledger)
    )
    assert partial["counts"]["deferred_events"] == 1
    assert partial["counts"]["reconciliation_only"] == 9
    assert partial["reconciliation_only"]["items"] == 9
    assert partial["reconciliation_only"]["records"] == 9
    left = income_evidence - Decimal(income_rows[-1]["amount"])
    assert partial["reconciliation_only"]["amounts"]["CNY"] == f"{left:.2f}"
    assert deferred(partial)["inc10"]["causes"] == ["fact_unconfirmed"]
    assert len(partial["transactions"]) == 193

    candidate = platform_row(
        "cand1",
        amount="121.10",
        at="2026-09-01T10:03:00",
        txid="CAND-TX-1",
        order="CAND-ORD-1",
        merchant="同",
    )
    candidate_event = event(
        "cand1", ["cand1"], [new_item("i1", ["cand1"], "cand1", "合成第三候选")]
    )
    candidate_ledger = fx.make_ledger([*checks, nf_check("cand1", "i1", [candidate["record_id"]])])
    candidate_records = [*records, candidate]
    candidate_events = [*events, candidate_event]
    expect_problem(
        lambda: plan(
            candidate_records,
            candidate_events,
            candidate_ledger,
            empty_history(),
            header=header(candidate_ledger),
        ),
        6,
    )
    third_partial = plan(
        candidate_records,
        candidate_events,
        candidate_ledger,
        empty_history(),
        partial=True,
        header=header(candidate_ledger),
    )
    third_deferred = deferred(third_partial)
    assert {"cand1", "eq1"} <= set(third_deferred)
    assert third_deferred["cand1"]["causes"] == ["fact_unconfirmed"]
    assert "strong_overlap_candidate" in third_deferred["cand1"]["codes"]
    assert all(tx["decision_id"] not in {"cand1", "eq1"} for tx in third_partial["transactions"])
