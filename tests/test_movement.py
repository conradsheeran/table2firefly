"""Synthetic contract tests for /2 economic-event amount proofs (movement.py).

All records, identifiers and accounts are fabricated for testing.  No real
statements, private snapshots or network services are used.
"""

from __future__ import annotations

import copy
import csv
import io
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from table2firefly.firefly import render
from table2firefly.models import RECORD_COLUMNS, Problem
from table2firefly.movement import resolve_event

TX_KEYS = {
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
MOVEMENT_KEYS = TX_KEYS | META_KEYS


def firefly_ready(tx: dict[str, Any], external_id: str) -> dict[str, Any]:
    payload = {key: value for key, value in tx.items() if key not in META_KEYS}
    assert set(payload) == TX_KEYS
    payload["external_id"] = external_id
    return payload


def record(ref: str, *, record_id: str | None = None, **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": record_id or f"syn-record-{ref}",
            "ref": ref,
            "file_id": "syn-file-1",
            "source": "alipay",
            "variant": "synthetic",
            "source_file": "synthetic.csv",
            "occurred_at": "2026-10-01T09:30:00",
            "time_precision": "second",
            "timezone": "Asia/Shanghai",
            "amount": "30.00",
            "currency": "CNY",
            "direction": "out",
            "raw_cells_json": "[]",
            "flags_json": "[]",
        }
    )
    row.update(fields)
    return row


def bank_record(
    ref: str, *, amount: str = "30.00", currency: str = "CNY", **fields: str
) -> dict[str, str]:
    return record(
        ref,
        source="icbc_cny",
        amount="",
        currency="",
        actual_amount=amount,
        actual_currency=currency,
        **fields,
    )


def txn(**changes: Any) -> dict[str, Any]:
    amount_from = changes.get("amount_from", "r1.amount")
    source_ref = str(amount_from).split(".", 1)[0]
    value: dict[str, Any] = {
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "amount_from": amount_from,
        "date_from": f"{source_ref}.occurred_at",
        "description": "Synthetic stationery",
        "category_id": "301",
        "budget_id": "401",
        "tags": ["synthetic"],
        "notes": "",
    }
    value.update(changes)
    return value


def new_item(
    item_id: str | list[str] = "i1",
    refs: list[str] | None = None,
    *,
    primary: str | None = None,
    anchor: str | None = None,
    transaction: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    if isinstance(item_id, list):
        if refs is None:
            refs = item_id
        item_id = "i1"
    ref_list = list(refs) if refs is not None else ["r1"]
    primary_ref = primary if primary is not None else ref_list[0]
    value: dict[str, Any] = {
        "item_id": item_id,
        "kind": "new",
        "refs": ref_list,
        "primary": primary_ref,
        "anchor": anchor or primary_ref,
        "transaction": txn() if transaction is None else transaction,
    }
    value.update(extra)
    return value


def event(
    items: list[dict[str, Any]],
    *,
    decision_id: str = "d1",
    members: list[str] | None = None,
    links: list[dict[str, str]] | None = None,
    reason: str = "synthetic event explanation",
    **extra: Any,
) -> dict[str, Any]:
    refs: list[str] = []
    if members is None:
        for item in items:
            for ref in item.get("refs", []):
                if ref not in refs:
                    refs.append(ref)
        if not refs:
            refs = ["r1"]
    else:
        refs = list(members)
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "members": refs,
        "items": items,
        "links": [] if links is None else links,
        "reason": reason,
    }
    value.update(extra)
    return value


def records(*rows: dict[str, str]) -> dict[str, dict[str, str]]:
    return {row["ref"]: row for row in rows}


def expect_problem(
    call: Callable[[], object],
    exit_code: int,
    *,
    code: str | None = None,
    field: str | None = None,
) -> Problem:
    with pytest.raises(Problem) as caught:
        call()
    problem = caught.value
    assert problem.exit_code == exit_code
    assert isinstance(problem.code, str) and problem.code
    assert isinstance(problem.ref, str)
    assert isinstance(problem.field, str)
    if code is not None:
        assert problem.code == code
    if field is not None:
        assert problem.field == field
    return problem


def ledger() -> dict[str, Any]:
    return {
        "ledger_namespace": "synthetic-ledger",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "Synthetic A", "currency_code": "CNY"},
            {"id": "102", "type": "asset", "name": "Synthetic B", "currency_code": "CNY"},
            {"id": "201", "type": "expense", "name": "Synthetic Shop", "currency_code": None},
            {"id": "301", "type": "revenue", "name": "Synthetic Employer", "currency_code": None},
        ],
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
        ],
        "categories": [{"id": "301", "name": "Synthetic category"}],
        "budgets": [{"id": "401", "name": "Synthetic budget"}],
        "checks": [],
        "accounts_complete": True,
    }


# ---------------------------------------------------------------------------
# Direct items and projection shape
# ---------------------------------------------------------------------------


def test_direct_withdrawal_projects_exact_nineteen_key_transaction() -> None:
    row = record("r1", occurred_at="2026-10-01T09:30:00", time_precision="second")
    out = resolve_event(event([new_item()]), records(row))
    assert len(out) == 1
    tx = out[0]
    assert set(tx) == MOVEMENT_KEYS
    assert tx["_item_id"] == "i1"
    assert tx["_part"] == ""
    assert tx["decision_id"] == "d1"
    assert tx["record_ids"] == ["syn-record-r1"]
    assert tx["external_id"] == ""
    assert tx["identity_scope"] == "batch_only"
    assert tx["type"] == "withdrawal"
    assert tx["source"] == {"id": "101"}
    assert tx["destination"] == {"id": "201"}
    assert tx["amount"] == "30.00"
    assert tx["currency_code"] == "CNY"
    assert tx["date"] == "2026-10-01 09:30:00"
    assert tx["book_date"] == ""
    assert tx["time_padded"] is False
    assert tx["foreign_amount"] == ""
    assert tx["foreign_currency_code"] == ""
    assert tx["description"] == "Synthetic stationery"
    assert tx["category_id"] == "301"
    assert tx["budget_id"] == "401"
    assert tx["tags"] == ["synthetic"]
    assert tx["notes"] == ""

    csv_bytes, config = render([firefly_ready(tx, "t2f1_synthetic")], ledger())
    assert b"-30.00" in csv_bytes
    assert config["default_account"] == 101


def test_direct_item_projection_is_accepted_by_firefly_render_after_identity_injection() -> None:
    row = bank_record(
        "r1",
        amount="12.50",
        occurred_at="2026-10-01",
        time_precision="day",
        booked_at="2026-10-02",
        book_precision="day",
    )
    item = new_item(
        transaction=txn(
            amount_from="r1.actual_amount",
            book_from="r1.booked_at",
            budget_id="",
        )
    )
    out = resolve_event(event([item]), records(row))
    tx = out[0]
    assert tx["amount"] == "12.50"
    assert tx["date"] == "2026-10-01 00:00:00"
    assert tx["book_date"] == "2026-10-02 00:00:00"
    assert tx["time_padded"] is True

    injected = firefly_ready(tx, "t2f1_synthetic_bank")
    csv_bytes, _ = render([injected], ledger())
    assert b"-12.50" in csv_bytes
    assert b"2026-10-01 00:00:00" in csv_bytes


def test_items_preserve_order_and_record_ids_are_sorted() -> None:
    r1 = record("r1", record_id="zzz-rec", amount="10.00", currency="CNY", direction="out")
    r2 = record("r2", record_id="aaa-rec", amount="20.00", currency="CNY", direction="out")
    item1 = new_item(
        "i2",
        ["r1"],
        transaction=txn(amount_from="r1.amount", description="first item"),
    )
    item2 = new_item(
        "i1",
        ["r2"],
        transaction=txn(amount_from="r2.amount", description="second item"),
    )
    ev = event([item1, item2], members=["r2", "r1"])
    out = resolve_event(ev, records(r1, r2))
    assert [tx["description"] for tx in out] == ["first item", "second item"]
    assert out[0]["record_ids"] == ["zzz-rec"]
    assert out[0]["decision_id"] == "d1"

    corr1 = record("r3", record_id="zzz", direction="out", amount="10.00")
    corr2 = record("r4", record_id="aaa", direction="neutral", amount="10.00")
    item = new_item(
        "i1",
        ["r4", "r3"],
        primary="r3",
        transaction=txn(amount_from="r3.amount"),
    )
    out2 = resolve_event(event([item], members=["r3", "r4"]), records(corr1, corr2))
    assert out2[0]["record_ids"] == ["aaa", "zzz"]


def test_deposit_and_new_counterparty_shape_pass_through() -> None:
    income = record(
        "r1",
        direction="in",
        amount="50.00",
        currency="CNY",
        occurred_at="2026-10-01T09:30:15",
    )
    item = new_item(
        transaction=txn(
            type="deposit",
            source={"name": "Synthetic Employer", "type": "revenue"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        )
    )
    out = resolve_event(event([item]), records(income))
    assert out[0]["type"] == "deposit"
    assert out[0]["source"] == {"name": "Synthetic Employer", "type": "revenue"}
    assert out[0]["date"] == "2026-10-01 09:30:15"


# ---------------------------------------------------------------------------
# Evidence priority, corroboration, strict same-day/currency rules
# ---------------------------------------------------------------------------


def test_bank_actual_amount_priority_and_same_event_corroboration() -> None:
    bank = bank_record("r1", amount="30.00", occurred_at="2026-10-01T09:30:00")
    platform = record(
        "r2",
        amount="30.00",
        currency="CNY",
        direction="neutral",
        occurred_at="2026-10-01T09:31:00",
    )
    item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(amount_from="r1.actual_amount", date_from="r2.occurred_at"),
    )
    out = resolve_event(event([item]), records(bank, platform))
    assert len(out) == 1
    assert out[0]["amount"] == "30.00"
    assert out[0]["date"] == "2026-10-01 09:31:00"
    assert out[0]["record_ids"] == ["syn-record-r1", "syn-record-r2"]


def test_actual_amount_basis_conflict_and_zero_or_missing_amount() -> None:
    conflict = record(
        "r1", amount="31.00", actual_amount="30.00", currency="CNY", actual_currency="CNY"
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="r1.amount"))]), records(conflict)
        ),
        5,
        code="amount_basis_conflict",
        field="amount",
    )
    zero = record("r1", amount="0.00", currency="CNY", direction="out")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(zero)),
        6,
        code="amount_not_positive",
        field="amount",
    )
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(record("r1", amount="", currency=""))),
        6,
        code="amount_unproven",
        field="amount_from",
    )
    incomplete = record("r1", amount="10.00", currency="")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(incomplete)),
        6,
        code="evidence_amount_pair_incomplete",
        field="currency",
    )


def test_same_event_requires_matching_direction_amount_and_declared_currencies() -> None:
    primary = record("r1", direction="out", amount="30.00", currency="CNY")
    conflict_dir = record("r2", direction="in", amount="30.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(
            event([new_item(["r1", "r2"], transaction=txn(amount_from="r1.amount"))]),
            records(primary, conflict_dir),
        ),
        5,
        code="same_event_direction_conflict",
        field="direction",
    )
    mismatch = record("r2", direction="out", amount="30.01", currency="CNY")
    expect_problem(
        lambda: resolve_event(
            event([new_item(["r1", "r2"], transaction=txn(amount_from="r1.amount"))]),
            records(primary, mismatch),
        ),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )
    undeclared = record(
        "r2",
        direction="out",
        amount="30.00",
        currency="CNY",
        foreign_amount="10.00",
        foreign_currency="USD",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(["r1", "r2"], transaction=txn(amount_from="r1.amount"))]),
            records(primary, undeclared),
        ),
        6,
        code="same_event_currency_undeclared",
        field="amount",
    )
    declared_item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(amount_from="r1.amount", foreign_from="r2.foreign_amount"),
    )
    out = resolve_event(event([declared_item]), records(primary, undeclared))
    assert out[0]["foreign_amount"] == "10.00"
    assert out[0]["foreign_currency_code"] == "USD"


def test_same_event_strict_date_missing_and_conflict() -> None:
    primary = record("r1", occurred_at="2026-10-01T09:30:00")
    next_day = record("r2", direction="neutral", occurred_at="2026-10-02T09:30:00")
    expect_problem(
        lambda: resolve_event(event([new_item(["r1", "r2"])]), records(primary, next_day)),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )
    missing = record("r2", direction="neutral", occurred_at="")
    expect_problem(
        lambda: resolve_event(event([new_item(["r1", "r2"])]), records(primary, missing)),
        6,
        code="same_event_date_unproven",
        field="occurred_at",
    )
    primary_missing = record("r1", occurred_at="")
    day_member = record("r2", direction="neutral", occurred_at="2026-10-01T09:30:00")
    expect_problem(
        lambda: resolve_event(
            event([new_item(["r1", "r2"])]), records(primary_missing, day_member)
        ),
        6,
        code="same_event_date_unproven",
        field="occurred_at",
    )
    context_missing = record("r2", direction="neutral", amount="", currency="", occurred_at="")
    expect_problem(
        lambda: resolve_event(event([new_item(["r1", "r2"])]), records(primary, context_missing)),
        6,
        code="same_event_date_unproven",
        field="occurred_at",
    )


def test_context_member_requires_no_explicit_direction_and_no_positive_money() -> None:
    primary = record("r1", direction="out", amount="30.00", currency="CNY")
    context = record("r2", direction="neutral", amount="", currency="")
    out = resolve_event(event([new_item(["r1", "r2"])]), records(primary, context))
    assert len(out) == 1
    zero_context = record("r2", direction="unknown", amount="0.00", currency="CNY")
    out_zero = resolve_event(event([new_item(["r1", "r2"])]), records(primary, zero_context))
    assert len(out_zero) == 1
    with_money = record("r2", direction="neutral", amount="1.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([new_item(["r1", "r2"])]), records(primary, with_money)),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )
    explicit = record("r2", direction="out", amount="", currency="")
    expect_problem(
        lambda: resolve_event(event([new_item(["r1", "r2"])]), records(primary, explicit)),
        6,
        code="same_event_amount_unproven",
        field="amount",
    )


def test_primary_direction_required_and_must_match_type() -> None:
    for direction in ("neutral", "unknown", ""):
        row = record("r1", direction=direction)
        expect_problem(
            lambda row=row: resolve_event(event([new_item()]), records(row)),
            6,
            code="direction_unproven",
            field="direction",
        )
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(record("r1", direction="in"))),
        5,
        code="direction_conflict",
        field="direction",
    )
    deposit_item = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
        )
    )
    expect_problem(
        lambda: resolve_event(event([deposit_item]), records(record("r1", direction="out"))),
        5,
        code="direction_conflict",
        field="direction",
    )


# ---------------------------------------------------------------------------
# Dual currency, transfers and other legs
# ---------------------------------------------------------------------------


def test_dual_currency_primary_requires_declared_distinct_foreign_side() -> None:
    dual = record(
        "r1",
        source="icbc_fx",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
        direction="out",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="r1.amount"))]), records(dual)
        ),
        6,
        code="primary_currency_unexplained",
        field="foreign_from",
    )
    both = new_item(transaction=txn(amount_from="r1.amount", foreign_from="r1.actual_amount"))
    out = resolve_event(event([both]), records(dual))
    assert out[0]["amount"] == "10.00"
    assert out[0]["currency_code"] == "USD"
    assert out[0]["foreign_amount"] == "72.00"
    assert out[0]["foreign_currency_code"] == "CNY"

    same = record(
        "r1",
        amount="10.00",
        currency="USD",
        foreign_amount="10.00",
        foreign_currency="USD",
        direction="out",
    )
    same_item = new_item(transaction=txn(amount_from="r1.amount", foreign_from="r1.foreign_amount"))
    expect_problem(
        lambda: resolve_event(event([same_item]), records(same)),
        5,
        code="foreign_currency_not_distinct",
        field="foreign_from",
    )
    zero_fx = record(
        "r1",
        amount="10.00",
        currency="USD",
        foreign_amount="0.00",
        foreign_currency="CNY",
        direction="out",
    )
    expect_problem(
        lambda: resolve_event(
            event(
                [
                    new_item(
                        transaction=txn(amount_from="r1.amount", foreign_from="r1.foreign_amount")
                    )
                ]
            ),
            records(zero_fx),
        ),
        6,
        code="amount_not_positive",
        field="foreign_amount",
    )


def test_dual_currency_echo_uses_same_side_corroboration_without_summing() -> None:
    primary = record("r1", direction="out", amount="72.00", currency="CNY")
    corroborator = record("r2", direction="out", amount="10.00", currency="USD")
    item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(amount_from="r1.amount", foreign_from="r2.amount"),
    )
    out = resolve_event(event([item]), records(primary, corroborator))
    assert out[0]["amount"] == "72.00"
    assert out[0]["foreign_amount"] == "10.00"

    context_foreign = record("r2", direction="neutral", amount="72.00", currency="CNY")
    transfer_item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r2.amount",
        ),
    )
    expect_problem(
        lambda: resolve_event(
            event([transfer_item]),
            records(record("r1", amount="10.00", currency="USD"), context_foreign),
        ),
        5,
        code="foreign_from_invalid_role",
        field="foreign_from",
    )


def test_transfer_other_leg_explicit_in_matches_declared_sides_and_date() -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    in_leg = record("r2", direction="in", amount="25.00", currency="CNY")
    item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
        ),
    )
    out = resolve_event(event([item]), records(out_leg, in_leg))
    assert out[0]["type"] == "transfer"
    assert out[0]["amount"] == "25.00"

    wrong_amount = record("r2", direction="in", amount="24.99", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([item]), records(out_leg, wrong_amount)),
        5,
        code="transfer_side_amount_conflict",
        field="amount",
    )
    same_dir = record("r2", direction="out", amount="25.00", currency="CNY")
    assert len(resolve_event(event([item]), records(out_leg, same_dir))) == 1
    mismatched_same_dir = record("r2", direction="out", amount="24.99", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([item]), records(out_leg, mismatched_same_dir)),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )
    unknown_dir = record("r2", direction="unknown", amount="25.00", currency="CNY")
    assert len(resolve_event(event([item]), records(out_leg, unknown_dir))) == 1
    unknown_mismatch = record("r2", direction="unknown", amount="24.99", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([item]), records(out_leg, unknown_mismatch)),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )
    next_day = record(
        "r2", direction="in", amount="25.00", currency="CNY", occurred_at="2026-10-02T09:30:00"
    )
    expect_problem(
        lambda: resolve_event(event([item]), records(out_leg, next_day)),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )
    usd_leg = record("r2", direction="in", amount="10.00", currency="USD")
    expect_problem(
        lambda: resolve_event(event([item]), records(out_leg, usd_leg)),
        6,
        code="same_event_currency_undeclared",
        field="amount",
    )


def test_dual_currency_transfer_with_other_leg_foreign_side() -> None:
    out_usd = record("r1", direction="out", amount="10.00", currency="USD")
    in_cny = record("r2", direction="in", amount="72.00", currency="CNY")
    item = new_item(
        ["r1", "r2"],
        primary="r1",
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r2.amount",
        ),
    )
    out = resolve_event(event([item]), records(out_usd, in_cny))
    assert out[0]["amount"] == "10.00"
    assert out[0]["currency_code"] == "USD"
    assert out[0]["foreign_amount"] == "72.00"
    assert out[0]["foreign_currency_code"] == "CNY"


# ---------------------------------------------------------------------------
# Write-off conservation
# ---------------------------------------------------------------------------


def _two_new_items(**extra: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    r1 = record("r1", direction="out", amount="60.00", currency="CNY")
    r2 = record("r2", direction="out", amount="40.00", currency="CNY")
    r3 = record("r3", direction="out", amount="100.00", currency="CNY")
    i1 = new_item(
        "i1",
        ["r1"],
        transaction=txn(amount_from="r1.amount", description="goods A"),
    )
    i2 = new_item(
        "i2",
        ["r2"],
        transaction=txn(amount_from="r2.amount", description="goods B"),
    )
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r3"],
        "primary": "r3",
        "offsets": ["i1", "i2"],
        "amount_from": "r3.amount",
        "relation": "same",
        **extra,
    }
    return records(r1, r2, r3), {"i1": i1, "i2": i2, "w1": write}


def test_write_off_same_direction_conserves_sum_and_projects_new_items_only() -> None:
    recs, items = _two_new_items()
    ev = event([items["i1"], items["i2"], items["w1"]])
    out = resolve_event(ev, recs)
    assert [tx["description"] for tx in out] == ["goods A", "goods B"]
    assert [tx["amount"] for tx in out] == ["60.00", "40.00"]


def test_write_off_amount_mismatch_and_currency_or_direction_conflicts() -> None:
    recs, items = _two_new_items()
    bad_amount = copy.deepcopy(items["w1"])
    recs["r3"] = record("r3", direction="out", amount="100.01", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], bad_amount]), recs),
        5,
        code="write_off_amount_mismatch",
        field="amount_from",
    )
    recs, items = _two_new_items()
    recs["r3"] = record("r3", direction="in", amount="100.00", currency="CNY")
    opposite_multi = copy.deepcopy(items["w1"])
    opposite_multi["relation"] = "opposite"
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], opposite_multi]), recs),
        5,
        code="write_off_target_invalid",
        field="offsets",
    )
    same_bad = copy.deepcopy(items["w1"])
    recs["r3"] = record("r3", direction="in", amount="100.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], same_bad]), recs),
        5,
        code="write_off_direction_conflict",
        field="relation",
    )
    recs, items = _two_new_items()
    recs["r3"] = record("r3", direction="out", amount="100.00", currency="USD")
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], items["w1"]]), recs),
        5,
        code="write_off_currency_mismatch",
        field="amount_from",
    )
    recs, items = _two_new_items()
    recs["r3"] = record("r3", direction="neutral", amount="100.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], items["w1"]]), recs),
        6,
        code="write_off_direction_unproven",
        field="direction",
    )


def test_write_off_target_and_offset_shape_errors() -> None:
    recs, items = _two_new_items()
    expect_problem(
        lambda: resolve_event(
            event([items["i1"], items["i2"], dict(items["w1"], offsets=["i1", "i1"])]),
            recs,
        ),
        5,
        code="invalid_offsets",
        field="offsets",
    )
    existing = {
        "item_id": "e1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    i2 = new_item(
        "i2",
        ["r2"],
        transaction=txn(amount_from="r2.amount", description="goods B"),
    )
    expect_problem(
        lambda: resolve_event(
            event(
                [
                    existing,
                    i2,
                    {
                        "item_id": "w1",
                        "kind": "write_off",
                        "refs": ["r3"],
                        "primary": "r3",
                        "offsets": ["missing_item"],
                        "amount_from": "r3.amount",
                        "relation": "same",
                    },
                ],
                members=["r1", "r2", "r3"],
            ),
            recs,
        ),
        5,
        code="write_off_target_invalid",
        field="offsets",
    )
    w2 = copy.deepcopy(items["w1"])
    w2["item_id"] = "w2"
    w2["offsets"] = ["i1"]
    w1 = copy.deepcopy(items["w1"])
    w1["offsets"] = ["i1"]
    expect_problem(
        lambda: resolve_event(event([items["i1"], items["i2"], w1, w2]), recs),
        5,
        code="write_off_target_duplicate",
        field="offsets",
    )
    r4 = record("r4", direction="out", amount="60.00", currency="CNY")
    bad_primary = copy.deepcopy(items["w1"])
    bad_primary["refs"] = ["r3", "r4"]
    bad_primary["amount_from"] = "r4.amount"
    recs2 = dict(recs)
    recs2["r4"] = r4
    expect_problem(
        lambda: resolve_event(
            event([items["i1"], items["i2"], bad_primary], members=["r1", "r2", "r3", "r4"]),
            recs2,
        ),
        5,
        code="amount_source_not_primary",
        field="amount_from",
    )


def test_write_off_refs_corroboration_and_strict_rules() -> None:
    recs, items = _two_new_items()
    support = record("r4", direction="out", amount="100.00", currency="CNY")
    recs["r4"] = support
    w = copy.deepcopy(items["w1"])
    w["refs"] = ["r3", "r4"]
    out = resolve_event(
        event([items["i1"], items["i2"], w], members=["r1", "r2", "r3", "r4"]), recs
    )
    assert len(out) == 2
    wrong = record("r4", direction="out", amount="99.00", currency="CNY")
    recs["r4"] = wrong
    expect_problem(
        lambda: resolve_event(
            event([items["i1"], items["i2"], w], members=["r1", "r2", "r3", "r4"]), recs
        ),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )
    recs["r4"] = record(
        "r4", direction="out", amount="100.00", currency="CNY", occurred_at="2026-10-02T09:00:00"
    )
    expect_problem(
        lambda: resolve_event(
            event([items["i1"], items["i2"], w], members=["r1", "r2", "r3", "r4"]), recs
        ),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )


# ---------------------------------------------------------------------------
# Non-new dispositions, pending, links, anchors
# ---------------------------------------------------------------------------


def test_existing_and_no_movement_items_are_ignored_without_output() -> None:
    positive = record("r1", direction="out", amount="30.00", currency="CNY")
    zero = record("r1", direction="neutral", amount="0.00", currency="CNY")
    existing = {
        "item_id": "i1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    assert resolve_event(event([existing]), records(positive)) == []
    no_movement = {
        "item_id": "i1",
        "kind": "no_movement",
        "refs": ["r1"],
        "primary": "r1",
    }
    assert resolve_event(event([no_movement]), records(zero)) == []
    pending_item = {
        "item_id": "i1",
        "kind": "pending",
        "refs": ["r1"],
        "code": "needs_confirmation",
        "reason": "synthetic unresolved",
        "causes": ["fact_unconfirmed"],
    }
    assert resolve_event(event([pending_item]), records(positive)) == []


def test_no_movement_rejects_positive_amounts_and_keeps_narrow_exception() -> None:
    no_movement = {
        "item_id": "i1",
        "kind": "no_movement",
        "refs": ["r1"],
        "primary": "r1",
    }
    positive = record("r1", direction="out", amount="30.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(event([no_movement]), records(positive)),
        5,
        code="no_movement_counter_evidence",
        field="refs",
    )
    closed_positive = record(
        "r1", direction="neutral", amount="30.00", currency="CNY", status_raw="交易关闭"
    )
    expect_problem(
        lambda: resolve_event(event([no_movement]), records(closed_positive)),
        5,
        code="no_movement_counter_evidence",
        field="refs",
    )
    closed_zero_no_amount = record(
        "r1", direction="neutral", amount="", currency="", status_raw="已撤销"
    )
    assert resolve_event(event([no_movement]), records(closed_zero_no_amount)) == []
    closed_explicit_direction = record(
        "r1", direction="out", amount="", currency="", status_raw="交易关闭"
    )
    expect_problem(
        lambda: resolve_event(event([no_movement]), records(closed_explicit_direction)),
        6,
        code="no_movement_unproven",
        field="refs",
    )
    no_proof = record("r1", direction="neutral", amount="", currency="")
    expect_problem(
        lambda: resolve_event(event([no_movement]), records(no_proof)),
        6,
        code="no_movement_unproven",
        field="refs",
    )
    explicit_zero_out = record("r1", direction="out", amount="0.00", currency="CNY")
    assert resolve_event(event([no_movement]), records(explicit_zero_out)) == []


def test_pending_event_with_empty_items_returns_empty_and_requires_causes() -> None:
    ev = event(
        [],
        members=["r1"],
        pending={
            "code": "needs_confirmation",
            "reason": "synthetic unresolved",
            "causes": ["fact_unconfirmed"],
        },
    )
    assert resolve_event(ev, records(record("r1"))) == []
    bad = copy.deepcopy(ev)
    bad["pending"] = {"code": "needs_confirmation", "reason": "missing causes"}
    expect_problem(lambda: resolve_event(bad, records(record("r1"))), 5)
    duplicate_causes = copy.deepcopy(ev)
    duplicate_causes["pending"]["causes"] = ["fact_unconfirmed", "fact_unconfirmed"]
    expect_problem(lambda: resolve_event(duplicate_causes, records(record("r1"))), 5)
    bad_cause = copy.deepcopy(ev)
    bad_cause["pending"]["causes"] = ["other"]
    expect_problem(lambda: resolve_event(bad_cause, records(record("r1"))), 5)
    empty_without_pending = event([], members=["r1"])
    expect_problem(
        lambda: resolve_event(empty_without_pending, records(record("r1"))),
        5,
        code="empty_items",
        field="items",
    )


def test_pending_event_with_new_items_still_validates_and_outputs() -> None:
    row = record("r1")
    ev = event(
        [new_item()],
        pending={
            "code": "needs_confirmation",
            "reason": "synthetic unresolved",
            "causes": ["account_unmapped"],
        },
    )
    out = resolve_event(ev, records(row))
    assert len(out) == 1
    assert out[0]["amount"] == "30.00"


def test_pending_item_has_exact_keys_and_rejects_primary_or_missing_causes() -> None:
    row = record("r1")
    base = {
        "item_id": "i1",
        "kind": "pending",
        "refs": ["r1"],
        "code": "needs_confirmation",
        "reason": "synthetic unresolved",
        "causes": ["unsupported_expression"],
    }
    assert resolve_event(event([base]), records(row)) == []
    expect_problem(
        lambda: resolve_event(event([dict(base, primary="r1")]), records(row)),
        5,
        code="unknown_field",
        field="item",
    )
    no_causes = {key: value for key, value in base.items() if key != "causes"}
    expect_problem(
        lambda: resolve_event(event([no_causes]), records(row)),
        5,
        code="missing_field",
        field="causes",
    )
    wrong_code = dict(base, code="other")
    expect_problem(
        lambda: resolve_event(event([wrong_code]), records(row)),
        5,
        code="invalid_pending_code",
        field="code",
    )


def test_event_links_validation_and_links_complete_bool() -> None:
    row = record("r1")
    ev = event([new_item()], links=[{"kind": "refund_of", "target": "d0"}])
    assert len(resolve_event(ev, records(row))) == 1
    expect_problem(
        lambda: resolve_event(
            event([new_item()], links=[{"kind": "unknown", "target": "d0"}]),
            records(row),
        ),
        5,
        code="invalid_links",
        field="links",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item()], links=[{"kind": "refund_of", "target": "d1"}]),
            records(row),
        ),
        5,
        code="invalid_links",
        field="links",
    )
    expect_problem(
        lambda: resolve_event(
            event(
                [new_item()],
                links=[
                    {"kind": "refund_of", "target": "d0"},
                    {"kind": "refund_of", "target": "d0"},
                ],
            ),
            records(row),
        ),
        5,
        code="invalid_links",
        field="links",
    )
    missing_links = event([new_item()])
    del missing_links["links"]
    expect_problem(
        lambda: resolve_event(missing_links, records(row)),
        5,
        code="missing_field",
        field="links",
    )
    links_complete_ok = event([new_item()], links_complete=True)
    assert len(resolve_event(links_complete_ok, records(row))) == 1
    expect_problem(
        lambda: resolve_event(event([new_item()], links_complete="yes"), records(row)),
        5,
        code="invalid_type",
        field="links_complete",
    )


def test_shared_anchor_may_belong_to_another_item_member_and_duplicates_allowed() -> None:
    r1 = record("r1", amount="10.00", currency="CNY", direction="out")
    r2 = record("r2", amount="20.00", currency="CNY", direction="out")
    r3 = record("r3", amount="10.00", currency="CNY", direction="out")
    i1 = new_item(
        "i1",
        ["r1", "r3"],
        primary="r1",
        anchor="r2",
        transaction=txn(amount_from="r1.amount", description="item one"),
    )
    i2 = new_item(
        "i2",
        ["r2"],
        primary="r2",
        anchor="r2",
        transaction=txn(amount_from="r2.amount", description="item two"),
    )
    ev = event([i1, i2], members=["r1", "r2", "r3"])
    out = resolve_event(ev, records(r1, r2, r3))
    assert [tx["description"] for tx in out] == ["item one", "item two"]

    missing_anchor = new_item("i1", anchor="r9")
    expect_problem(
        lambda: resolve_event(event([missing_anchor]), records(r1)),
        5,
        code="unknown_record_ref",
        field="anchor",
    )


# ---------------------------------------------------------------------------
# Structural validation, hard-before-soft, safety
# ---------------------------------------------------------------------------


def test_event_and_item_shape_rejections() -> None:
    row = record("r1")
    expect_problem(
        lambda: resolve_event(dict(event([new_item()]), approved=True), records(row)),
        5,
        code="unknown_field",
        field="event",
    )
    expect_problem(
        lambda: resolve_event(event([dict(new_item(), amount="30.00")]), records(row)),
        5,
        code="unknown_field",
        field="item",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=dict(txn(), amount="30.00"))]), records(row)
        ),
        5,
        code="unknown_field",
        field="transaction",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="30.00"))]), records(row)
        ),
        5,
        code="invalid_source_ref",
        field="amount_from",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="r1.amount + 1"))]), records(row)
        ),
        5,
        code="invalid_source_ref",
        field="amount_from",
    )
    expect_problem(
        lambda: resolve_event(event([new_item()], reason="   "), records(row)),
        5,
        code="missing_field",
        field="reason",
    )
    expect_problem(
        lambda: resolve_event(event([new_item()], decision_id="1bad"), records(row)),
        5,
        code="invalid_decision_id",
        field="decision_id",
    )
    expect_problem(
        lambda: resolve_event(event([new_item()], reason_code="other"), records(row)),
        5,
        code="invalid_reason_code",
        field="reason_code",
    )


def test_partition_primary_and_reference_errors() -> None:
    r1 = record("r1", amount="10.00")
    r2 = record("r2", amount="20.00")
    i1 = new_item(
        "i1",
        ["r1", "r2"],
        transaction=txn(amount_from="r1.amount"),
    )
    i2 = new_item(
        "i2",
        ["r2"],
        transaction=txn(amount_from="r2.amount"),
    )
    expect_problem(
        lambda: resolve_event(event([i1, i2]), records(r1, r2)),
        5,
        code="duplicate_claim",
    )
    uncovered = event(
        [new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount"))],
        members=["r1", "r2"],
    )
    expect_problem(
        lambda: resolve_event(uncovered, records(r1, r2)),
        5,
        code="uncovered_record",
    )
    not_member = event(
        [
            new_item(
                "i1",
                ["r1", "r2"],
                transaction=txn(amount_from="r1.amount"),
            )
        ],
        members=["r1"],
    )
    expect_problem(
        lambda: resolve_event(not_member, records(r1, r2)),
        5,
        code="ref_not_member",
        field="refs",
    )
    primary_bad = new_item(
        "i1", ["r1", "r2"], primary="r1", transaction=txn(amount_from="r2.amount")
    )
    expect_problem(
        lambda: resolve_event(event([primary_bad]), records(r1, r2)),
        5,
        code="amount_source_not_primary",
        field="amount_from",
    )
    primary_missing = new_item("i1", ["r1"], primary="r9")
    expect_problem(
        lambda: resolve_event(event([primary_missing]), records(r1)),
        5,
        code="primary_not_member",
        field="primary",
    )
    date_outside = new_item(
        "i1",
        ["r1"],
        transaction=txn(date_from="r2.occurred_at"),
    )
    expect_problem(
        lambda: resolve_event(event([date_outside], members=["r1", "r2"]), records(r1, r2)),
        5,
        code="unknown_record_ref",
        field="date_from",
    )
    duplicate_item_ids = [
        new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount")),
        new_item("i1", ["r2"], transaction=txn(amount_from="r2.amount")),
    ]
    expect_problem(
        lambda: resolve_event(event(duplicate_item_ids), records(r1, r2)),
        5,
        code="duplicate_item_id",
    )
    duplicate_record_ids = [
        record("r1", record_id="same-id"),
        record("r2", record_id="same-id"),
    ]
    expect_problem(
        lambda: resolve_event(
            event(
                [
                    new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount")),
                    new_item("i2", ["r2"], transaction=txn(amount_from="r2.amount")),
                ]
            ),
            records(*duplicate_record_ids),
        ),
        5,
        code="duplicate_record_id",
    )
    expect_problem(
        lambda: resolve_event(event([new_item()]), {"r1": {"amount": 3.0}}),
        5,
        code="invalid_record",
        field="record",
    )


def test_hard_conflict_wins_over_unproven_in_same_event() -> None:
    r1 = record("r1", direction="neutral", amount="30.00", currency="CNY")
    r2 = record("r2", direction="out", amount="30.00", currency="CNY")
    r3 = record("r3", direction="out", amount="31.00", currency="CNY")
    expect_problem(
        lambda: resolve_event(
            event(
                [
                    new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount")),
                    new_item(
                        "i2",
                        ["r2", "r3"],
                        primary="r2",
                        transaction=txn(amount_from="r2.amount"),
                    ),
                ]
            ),
            records(r1, r2, r3),
        ),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )


def test_date_time_validation_and_book_date() -> None:
    row = record(
        "r1",
        occurred_at="2026-10-01",
        time_precision="day",
        booked_at="2026-10-03",
        book_precision="day",
    )
    item = new_item(transaction=txn(book_from="r1.booked_at"))
    out = resolve_event(event([item]), records(row))
    assert out[0]["date"] == "2026-10-01 00:00:00"
    assert out[0]["book_date"] == "2026-10-03 00:00:00"
    assert out[0]["time_padded"] is True

    booked_date_from = new_item(transaction=txn(date_from="r1.booked_at"))
    expect_problem(
        lambda: resolve_event(event([booked_date_from]), records(row)),
        6,
        code="date_basis_unsupported",
        field="date_from",
    )
    bad_precision = record("r1", occurred_at="2026-10-01", time_precision="second")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(bad_precision)),
        6,
        code="time_precision_conflict",
        field="time_precision",
    )
    bad_timezone = record("r1", timezone="UTC")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(bad_timezone)),
        6,
        code="timezone_unsupported",
        field="timezone",
    )
    missing_time = record("r1", occurred_at="")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(missing_time)),
        6,
        code="time_missing",
        field="occurred_at",
    )
    invalid_time = record("r1", occurred_at="2026-02-30T09:30:00")
    expect_problem(
        lambda: resolve_event(event([new_item()]), records(invalid_time)),
        6,
        code="time_invalid",
        field="occurred_at",
    )


def test_transaction_field_rules_mirror_v1() -> None:
    row = record("r1")
    recs = records(row)
    for bad_account in (
        {"id": "0"},
        {"id": "101", "extra": "x"},
        {"name": "Example", "type": "asset"},
        {"name": " ", "type": "expense"},
    ):
        expect_problem(
            lambda bad_account=bad_account: resolve_event(
                event([new_item(transaction=txn(destination=bad_account))]), recs
            ),
            5,
        )
    expect_problem(
        lambda: resolve_event(event([new_item(transaction=txn(description="bad\nline"))]), recs),
        5,
        code="invalid_description",
        field="description",
    )
    for tags in ([1], ["bad,comma"], [" spaced "], ["a", "a"]):
        expect_problem(
            lambda tags=tags: resolve_event(event([new_item(transaction=txn(tags=tags))]), recs),
            5,
        )
    expect_problem(
        lambda: resolve_event(event([new_item(transaction=txn(category_id="not-id"))]), recs),
        5,
        code="invalid_category_id",
        field="category_id",
    )
    expect_problem(
        lambda: resolve_event(event([new_item(transaction=txn(budget_id=7))]), recs),
        5,
        code="invalid_type",
        field="budget_id",
    )
    expect_problem(
        lambda: resolve_event(event([new_item(transaction=txn(notes="bad\x00note"))]), recs),
        5,
        code="invalid_notes",
        field="notes",
    )


def test_inputs_are_not_mutated() -> None:
    row = bank_record("r1")
    recs = records(row)
    ev = event(
        [new_item(transaction=txn(amount_from="r1.actual_amount"))],
        links=[{"kind": "refund_of", "target": "d0"}],
    )
    recs_before = copy.deepcopy(recs)
    ev_before = copy.deepcopy(ev)
    out = resolve_event(ev, recs)
    assert ev == ev_before
    assert recs == recs_before
    assert len(out) == 1


def test_link_kinds_cover_frozen_vocabulary() -> None:
    row = record("r1")
    kinds = [
        "refund_of",
        "cancellation_of",
        "settles",
        "shares_total_with",
        "depends_on",
        "duplicate_of",
    ]
    ev = event(
        [new_item()],
        links=[{"kind": kind, "target": f"d{index + 20}"} for index, kind in enumerate(kinds)],
    )
    assert len(resolve_event(ev, records(row))) == 1


# ---------------------------------------------------------------------------
# /2 extension: net, withdrawal, neutral basis, mixed write-off
# ---------------------------------------------------------------------------


def basis(
    field: str = "status_raw", equals: str = "退款成功", semantic: str = "refund"
) -> dict[str, str]:
    return {"field": field, "equals": equals, "semantic": semantic}


def net_item(
    item_id: str = "i1",
    refs: list[str] | None = None,
    *,
    primary: str | None = None,
    offsets: list[dict[str, Any]] | None = None,
    transaction: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    ref_list = list(refs) if refs is not None else ["r1", "r2", "r3"]
    primary_ref = primary if primary is not None else ref_list[0]
    value: dict[str, Any] = {
        "item_id": item_id,
        "kind": "net",
        "refs": ref_list,
        "primary": primary_ref,
        "anchor": primary_ref,
        "transaction": txn(
            amount_from=f"{primary_ref}.amount",
            date_from=f"{primary_ref}.occurred_at",
        )
        if transaction is None
        else transaction,
        "offsets": offsets
        if offsets is not None
        else [
            {"ref": "r2", "amount_from": "r2.amount", "basis": basis()},
            {"ref": "r3", "amount_from": "r3.amount", "basis": basis()},
        ],
    }
    value.update(extra)
    return value


def withdrawal_item(
    item_id: str = "i1",
    refs: list[str] | None = None,
    *,
    primary: str | None = None,
    transaction: dict[str, Any] | None = None,
    received_from: str = "r2.amount",
    fees: list[dict[str, Any]] | None = None,
    fee_destination: Any = None,
    fee_description: str | None = "Synthetic withdrawal fee",
    fee_category_id: str = "301",
    **extra: Any,
) -> dict[str, Any]:
    ref_list = list(refs) if refs is not None else ["r1", "r2", "r3"]
    primary_ref = primary if primary is not None else ref_list[0]
    value: dict[str, Any] = {
        "item_id": item_id,
        "kind": "withdrawal",
        "refs": ref_list,
        "primary": primary_ref,
        "anchor": primary_ref,
        "transaction": txn(
            amount_from=f"{primary_ref}.amount",
            date_from=f"{primary_ref}.occurred_at",
            description="Synthetic withdrawal",
        )
        if transaction is None
        else transaction,
        "received_from": received_from,
        "fees": fees
        if fees is not None
        else [
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": basis(equals="提现手续费", semantic="fee"),
            }
        ],
        "fee_destination": {"id": "201"} if fee_destination is None else fee_destination,
    }
    if fee_description is not None:
        value["fee_description"] = fee_description
    if fee_category_id != "":
        value["fee_category_id"] = fee_category_id
    value.update(extra)
    return value


def three_way_records(
    *,
    gross: str = "100.00",
    first: str = "10.00",
    second: str = "20.00",
) -> dict[str, dict[str, str]]:
    return records(
        record(
            "r1",
            direction="out",
            amount=gross,
            currency="CNY",
            status_raw="交易成功",
            account_raw="wallet-1",
        ),
        record(
            "r2",
            direction="in",
            amount=first,
            currency="CNY",
            status_raw="退款成功",
            account_raw="wallet-1",
        ),
        record(
            "r3",
            direction="in",
            amount=second,
            currency="CNY",
            status_raw="退款成功",
            account_raw="wallet-1",
        ),
    )


def withdrawal_records(
    *,
    gross: str = "100.00",
    received: str = "99.00",
    fee: str = "1.00",
    fee_status: str = "提现手续费",
) -> dict[str, dict[str, str]]:
    return records(
        record(
            "r1",
            direction="out",
            amount=gross,
            currency="CNY",
            status_raw="提现",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount=received,
            currency="CNY",
            status_raw="到账",
            account_raw="bank-acct",
        ),
        record(
            "r3",
            direction="out",
            amount=fee,
            currency="CNY",
            status_raw=fee_status,
            account_raw="platform-wallet",
        ),
    )


def test_net_partial_refunds_sum_to_exact_seventy() -> None:
    item = net_item()
    ev = event([item], members=["r1", "r2", "r3"])
    out = resolve_event(ev, three_way_records())
    assert len(out) == 1
    tx = out[0]
    assert set(tx) == MOVEMENT_KEYS
    assert tx["_item_id"] == "i1"
    assert tx["_part"] == ""
    assert tx["type"] == "withdrawal"
    assert tx["amount"] == "70.00"
    assert tx["currency_code"] == "CNY"
    assert tx["record_ids"] == ["syn-record-r1", "syn-record-r2", "syn-record-r3"]
    assert tx["external_id"] == ""
    assert tx["identity_scope"] == "batch_only"
    csv_bytes, _ = render([firefly_ready(tx, "t2f1_net")], ledger())
    assert b"-70.00" in csv_bytes


def test_net_full_refund_emits_zero_and_never_hides_other_positive_items() -> None:
    recs = three_way_records(gross="100.00", first="100.00", second="0.00")
    full = net_item(
        "i1",
        ["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.amount", "basis": basis()}],
    )
    other = record("r4", direction="out", amount="20.00", currency="CNY")
    recs["r4"] = other
    extra = new_item(
        "i2",
        ["r4"],
        transaction=txn(amount_from="r4.amount", description="unrelated positive"),
    )
    ev = event([full, extra], members=["r1", "r2", "r4"])
    out = resolve_event(ev, recs)
    assert [tx["_item_id"] for tx in out] == ["i2"]
    assert out[0]["amount"] == "20.00"


def test_net_zero_refund_emits_nothing() -> None:
    recs = three_way_records(gross="100.00", first="100.00", second="0.00")
    item = net_item(
        "i1",
        ["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.amount", "basis": basis()}],
    )
    assert resolve_event(event([item], members=["r1", "r2"]), recs) == []


def test_net_errors_reject_over_refund_same_direction_and_unproven_basis() -> None:
    recs = three_way_records(gross="100.00", first="60.00", second="50.00")
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="net_over_refund",
        field="offsets",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="out",
        amount="10.00",
        currency="CNY",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="neutral",
        amount="10.00",
        currency="CNY",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        6,
        code="direction_unproven",
        field="direction",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        status_raw="",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        6,
        code="basis_unproven",
        field="status_raw",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        status_raw="已撤销",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="basis_mismatch",
        field="status_raw",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        status_raw="交易成功",
        account_raw="wallet-1",
    )
    generic_offset = net_item(
        refs=["r1", "r2", "r3"],
        offsets=[
            {
                "ref": "r2",
                "amount_from": "r2.amount",
                "basis": basis(equals="交易成功", semantic="refund"),
            },
            {"ref": "r3", "amount_from": "r3.amount", "basis": basis()},
        ],
    )
    expect_problem(
        lambda: resolve_event(event([generic_offset], members=["r1", "r2", "r3"]), recs),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )


def test_net_errors_account_currency_extra_currency_duplicate_and_zero() -> None:
    base = three_way_records()
    base["r1"]["account_raw"] = "wallet-a"
    base["r2"]["account_raw"] = "wallet-b"
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), base),
        5,
        code="net_account_mismatch",
        field="account_raw",
    )
    recs = three_way_records()
    recs["r2"] = record("r2", direction="in", amount="10.00", currency="USD", status_raw="退款成功")
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        foreign_amount="1.00",
        foreign_currency="USD",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="0.00",
        currency="CNY",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )
    recs = three_way_records()
    duplicate = net_item(
        offsets=[
            {"ref": "r2", "amount_from": "r2.amount", "basis": basis()},
            {"ref": "r2", "amount_from": "r2.amount", "basis": basis()},
        ],
        refs=["r1", "r2"],
    )
    expect_problem(
        lambda: resolve_event(event([duplicate], members=["r1", "r2"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )
    wrong_field = net_item(
        offsets=[{"ref": "r2", "amount_from": "r2.foreign_amount", "basis": basis()}],
        refs=["r1", "r2"],
    )
    expect_problem(
        lambda: resolve_event(event([wrong_field], members=["r1", "r2"]), recs),
        5,
        code="net_offset_invalid",
        field="offsets",
    )


def test_net_offset_priority_conflict_and_missing_offsets() -> None:
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        amount="11.00",
        currency="CNY",
        actual_amount="10.00",
        actual_currency="CNY",
        direction="in",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        5,
        code="amount_basis_conflict",
        field="amount",
    )
    missing = net_item(
        refs=["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.amount", "basis": basis()}],
    )
    del missing["offsets"]
    expect_problem(
        lambda: resolve_event(event([missing], members=["r1", "r2"]), three_way_records()),
        5,
        code="missing_field",
        field="offsets",
    )


def test_net_uses_exact_decimal_without_float_rounding() -> None:
    recs = records(
        record(
            "r1",
            direction="out",
            amount="1.10",
            currency="CNY",
            account_raw="wallet-1",
        ),
        record(
            "r2",
            direction="in",
            amount="0.10",
            currency="CNY",
            status_raw="退款成功",
            account_raw="wallet-1",
        ),
    )
    item = net_item(
        refs=["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.amount", "basis": basis()}],
        transaction=txn(amount_from="r1.amount", date_from="r1.occurred_at"),
    )
    out = resolve_event(event([item], members=["r1", "r2"]), recs)
    assert out[0]["amount"] == "1.00"


def test_withdrawal_net_received_and_explicit_fee_emit_two_txs() -> None:
    ev = event([withdrawal_item()], members=["r1", "r2", "r3"])
    out = resolve_event(ev, withdrawal_records())
    assert [tx["_part"] for tx in out] == ["main", "fee"]
    assert [tx["amount"] for tx in out] == ["99.00", "1.00"]
    assert all(set(tx) == MOVEMENT_KEYS for tx in out)
    assert all(tx["_item_id"] == "i1" for tx in out)
    assert all(
        tx["record_ids"] == ["syn-record-r1", "syn-record-r2", "syn-record-r3"] for tx in out
    )
    assert all(tx["type"] == "withdrawal" for tx in out)
    assert all(tx["external_id"] == "" for tx in out)
    rendered, _ = render(
        [firefly_ready(out[0], "t2f1_main"), firefly_ready(out[1], "t2f1_fee")], ledger()
    )
    assert b"-99.00" in rendered
    assert b"-1.00" in rendered


def test_withdrawal_multiple_fees_get_distinct_parts_and_exact_sum() -> None:
    recs = records(
        record(
            "r1",
            direction="out",
            amount="10.30",
            currency="CNY",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="10.00",
            currency="CNY",
            account_raw="bank-acct",
        ),
        record(
            "r3",
            direction="out",
            amount="0.10",
            currency="CNY",
            status_raw="手续费",
            account_raw="platform-wallet",
        ),
        record(
            "r4",
            direction="out",
            amount="0.20",
            currency="CNY",
            status_raw="手续费",
            account_raw="platform-wallet",
        ),
    )
    item = withdrawal_item(
        refs=["r1", "r2", "r3", "r4"],
        fees=[
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": basis(equals="手续费", semantic="fee"),
            },
            {
                "ref": "r4",
                "amount_from": "r4.amount",
                "basis": basis(equals="手续费", semantic="fee"),
            },
        ],
    )
    out = resolve_event(event([item]), recs)
    assert [tx["_part"] for tx in out] == ["main", "fee", "fee2"]
    assert [tx["amount"] for tx in out] == ["10.00", "0.10", "0.20"]


def test_withdrawal_without_fees_requires_no_difference_and_single_part_empty() -> None:
    recs = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="100.00",
            currency="CNY",
            account_raw="bank-acct",
        ),
    )
    item = withdrawal_item(refs=["r1", "r2"], fees=[])
    out = resolve_event(event([item]), recs)
    assert len(out) == 1
    assert out[0]["_part"] == ""
    assert out[0]["amount"] == "100.00"

    diff_recs = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="99.00",
            currency="CNY",
            account_raw="bank-acct",
        ),
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item(refs=["r1", "r2"], fees=[])]), diff_recs),
        6,
        code="fee_not_declared",
        field="fees",
    )


def test_withdrawal_fee_conservation_and_direction_errors() -> None:
    base = withdrawal_records()
    wrong_fee = dict(base)
    wrong_fee["r3"] = record(
        "r3",
        direction="out",
        amount="2.00",
        currency="CNY",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), wrong_fee),
        5,
        code="fee_conservation_mismatch",
        field="fees",
    )
    over = dict(base)
    over["r2"] = record(
        "r2",
        direction="in",
        amount="100.50",
        currency="CNY",
        account_raw="bank-acct",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), over),
        5,
        code="fee_conservation_mismatch",
        field="fees",
    )
    wrong_received_dir = dict(base)
    wrong_received_dir["r2"] = record(
        "r2",
        direction="out",
        amount="99.00",
        currency="CNY",
        account_raw="bank-acct",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), wrong_received_dir
        ),
        5,
        code="fee_conservation_mismatch",
        field="received_from",
    )
    unproven_received = dict(base)
    unproven_received["r2"] = record(
        "r2",
        direction="neutral",
        amount="99.00",
        currency="CNY",
        account_raw="bank-acct",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), unproven_received
        ),
        6,
        code="fee_unproven",
        field="direction",
    )
    wrong_fee_dir = dict(base)
    wrong_fee_dir["r3"] = record(
        "r3",
        direction="in",
        amount="1.00",
        currency="CNY",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), wrong_fee_dir
        ),
        5,
        code="fee_conservation_mismatch",
        field="fees",
    )
    unproven_fee_dir = dict(base)
    unproven_fee_dir["r3"] = record(
        "r3",
        direction="neutral",
        amount="1.00",
        currency="CNY",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), unproven_fee_dir
        ),
        6,
        code="fee_unproven",
        field="direction",
    )


def test_withdrawal_fee_basis_and_membership_errors() -> None:
    base = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="99.00",
            currency="CNY",
            account_raw="bank-acct",
        ),
        record(
            "r3",
            direction="out",
            amount="1.00",
            currency="CNY",
            status_raw="",
            account_raw="platform-wallet",
        ),
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), base),
        6,
        code="basis_unproven",
        field="status_raw",
    )
    base["r3"] = record(
        "r3",
        direction="out",
        amount="1.00",
        currency="CNY",
        status_raw="手续费",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), base),
        5,
        code="basis_mismatch",
        field="status_raw",
    )
    bad_semantic = withdrawal_item(
        fees=[
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": basis(equals="手续费", semantic="refund"),
            }
        ]
    )
    expect_problem(
        lambda: resolve_event(event([bad_semantic], members=["r1", "r2", "r3"]), base),
        5,
        code="invalid_basis",
        field="semantic",
    )
    primary_fee = withdrawal_item(
        fees=[
            {
                "ref": "r1",
                "amount_from": "r1.amount",
                "basis": basis(equals="手续费", semantic="fee"),
            }
        ]
    )
    expect_problem(
        lambda: resolve_event(event([primary_fee], members=["r1", "r2", "r3"]), base),
        5,
        code="fee_items_invalid",
        field="fees",
    )
    primary_received = withdrawal_item(fees=[], received_from="r1.amount", refs=["r1"])
    recs = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            account_raw="platform-wallet",
        ),
    )
    expect_problem(
        lambda: resolve_event(event([primary_received], members=["r1"]), recs),
        6,
        code="fee_unproven",
        field="received_from",
    )


def test_withdrawal_errors_shape_currency_date_and_transaction_type() -> None:
    recs = withdrawal_records()
    deposit = withdrawal_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        )
    )
    expect_problem(
        lambda: resolve_event(event([deposit], members=["r1", "r2", "r3"]), recs),
        5,
        code="fee_proof_invalid",
        field="type",
    )
    missing_received = withdrawal_item()
    del missing_received["received_from"]
    expect_problem(
        lambda: resolve_event(event([missing_received], members=["r1", "r2", "r3"]), recs),
        5,
        code="missing_field",
        field="received_from",
    )
    missing_fees = withdrawal_item()
    del missing_fees["fees"]
    expect_problem(
        lambda: resolve_event(event([missing_fees], members=["r1", "r2", "r3"]), recs),
        5,
        code="missing_field",
        field="fees",
    )
    next_day = dict(recs)
    next_day["r3"] = record(
        "r3",
        direction="out",
        amount="1.00",
        currency="CNY",
        status_raw="提现手续费",
        occurred_at="2026-10-02T09:30:00",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), next_day),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )
    zero_fee = dict(recs)
    zero_fee["r3"] = record(
        "r3",
        direction="out",
        amount="0.00",
        currency="CNY",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    zero_fee["r2"] = record(
        "r2",
        direction="in",
        amount="100.00",
        currency="CNY",
        account_raw="bank-acct",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), zero_fee),
        6,
        code="fee_unproven",
        field="fees",
    )
    usd_fee = dict(recs)
    usd_fee["r3"] = record(
        "r3",
        direction="out",
        amount="1.00",
        currency="USD",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), usd_fee),
        5,
        code="fee_conservation_mismatch",
        field="fees",
    )


def test_neutral_primary_requires_verified_basis_and_is_not_guessed() -> None:
    income = record(
        "r1",
        direction="neutral",
        amount="2.50",
        currency="CNY",
        status_raw="收益发放",
    )
    item = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=basis(field="status_raw", equals="收益发放", semantic="fund_income"),
    )
    out = resolve_event(event([item]), records(income))
    assert out[0]["type"] == "deposit"
    assert out[0]["amount"] == "2.50"

    no_basis = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        )
    )
    expect_problem(
        lambda: resolve_event(event([no_basis]), records(income)),
        6,
        code="direction_unproven",
        field="direction",
    )
    empty_raw = record("r1", direction="neutral", amount="2.50", currency="CNY", status_raw="")
    expect_problem(
        lambda: resolve_event(event([item]), records(empty_raw)),
        6,
        code="basis_unproven",
        field="status_raw",
    )
    mismatch_raw = record(
        "r1", direction="neutral", amount="2.50", currency="CNY", status_raw="其他"
    )
    expect_problem(
        lambda: resolve_event(event([item]), records(mismatch_raw)),
        5,
        code="basis_mismatch",
        field="status_raw",
    )
    bad_field = copy.deepcopy(item)
    bad_field["basis"]["field"] = "memo_raw"
    expect_problem(
        lambda: resolve_event(event([bad_field]), records(income)),
        5,
        code="invalid_basis",
        field="field",
    )
    bad_semantic = copy.deepcopy(item)
    bad_semantic["basis"]["semantic"] = "personal_favorite"
    expect_problem(
        lambda: resolve_event(event([bad_semantic]), records(income)),
        5,
        code="invalid_basis",
        field="semantic",
    )


def test_neutral_internal_transfer_with_basis_projects_transfer() -> None:
    internal = record("r1", direction="neutral", amount="500.00", currency="CNY", kind_raw="转入")
    item = new_item(
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            budget_id="",
        ),
        basis=basis(field="kind_raw", equals="转入", semantic="fund_internal"),
    )
    out = resolve_event(event([item]), records(internal))
    assert out[0]["type"] == "transfer"
    assert out[0]["amount"] == "500.00"
    assert out[0]["source"] == {"id": "101"}
    assert out[0]["destination"] == {"id": "102"}
    csv_bytes, _ = render([firefly_ready(out[0], "t2f1_internal")], ledger())
    assert b"-500.00" in csv_bytes


def test_neutral_basis_on_credit_and_wallet_semantics_is_locatable() -> None:
    credit = record(
        "r1", direction="neutral", amount="50.00", currency="CNY", method_raw="信用卡还款"
    )
    item = new_item(
        transaction=txn(
            type="transfer",
            source={"id": "102"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=basis(field="method_raw", equals="信用卡还款", semantic="credit_repayment"),
    )
    out = resolve_event(event([item]), records(credit))
    assert out[0]["type"] == "transfer"
    assert out[0]["amount"] == "50.00"

    wallet = record(
        "r1",
        direction="neutral",
        amount="30.00",
        currency="CNY",
        method_raw="零钱",
        account_raw="wallet-1",
    )
    wallet_item = new_item(
        transaction=txn(
            type="withdrawal",
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=basis(field="method_raw", equals="零钱", semantic="wallet_transfer"),
    )
    out2 = resolve_event(event([wallet_item]), records(wallet))
    assert out2[0]["type"] == "withdrawal"


# ---------------------------------------------------------------------------
# Extension: mixed existing/new write-off and cancellation zero output
# ---------------------------------------------------------------------------


def test_mixed_write_off_conserves_existing_and_new_goods_total() -> None:
    total = record("r1", direction="out", amount="100.00", currency="CNY")
    goods_existing = record("r2", direction="out", amount="60.00", currency="CNY")
    goods_new = record("r3", direction="out", amount="40.00", currency="CNY")
    existing = {
        "item_id": "e1",
        "kind": "existing",
        "refs": ["r2"],
        "primary": "r2",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    fresh = new_item(
        "i1",
        ["r3"],
        transaction=txn(amount_from="r3.amount", description="goods B"),
    )
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r1"],
        "primary": "r1",
        "offsets": ["e1", "i1"],
        "amount_from": "r1.amount",
        "relation": "same",
    }
    ev = event([existing, fresh, write], members=["r1", "r2", "r3"])
    out = resolve_event(ev, records(total, goods_existing, goods_new))
    assert len(out) == 1
    assert out[0]["_item_id"] == "i1"
    assert out[0]["_part"] == ""
    assert out[0]["amount"] == "40.00"
    assert out[0]["record_ids"] == ["syn-record-r3"]

    wrong_total = record("r1", direction="out", amount="99.99", currency="CNY")
    expect_problem(
        lambda: resolve_event(ev, records(wrong_total, goods_existing, goods_new)),
        5,
        code="write_off_amount_mismatch",
        field="amount_from",
    )


def test_write_off_opposite_rejects_existing_and_unproven_multi_currency_existing() -> None:
    r1 = record("r1", direction="out", amount="100.00", currency="CNY")
    r2 = record("r2", direction="in", amount="100.00", currency="CNY")
    existing = {
        "item_id": "e1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    write_existing = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r2"],
        "primary": "r2",
        "offsets": ["e1"],
        "amount_from": "r2.amount",
        "relation": "opposite",
    }
    expect_problem(
        lambda: resolve_event(
            event([existing, write_existing], members=["r1", "r2"]), records(r1, r2)
        ),
        5,
        code="write_off_target_invalid",
        field="offsets",
    )
    dual_existing = record(
        "r1",
        direction="out",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
    )
    new_item_simple = new_item("i1", ["r3"], transaction=txn(amount_from="r3.amount"))
    r3 = record("r3", direction="out", amount="72.00", currency="CNY")
    write_mixed = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r4"],
        "primary": "r4",
        "offsets": ["e1", "i1"],
        "amount_from": "r4.amount",
        "relation": "same",
    }
    r4 = record("r4", direction="out", amount="144.00", currency="CNY")
    existing_dual = {
        "item_id": "e1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    expect_problem(
        lambda: resolve_event(
            event([existing_dual, new_item_simple, write_mixed], members=["r1", "r3", "r4"]),
            records(dual_existing, r3, r4),
        ),
        6,
        code="write_off_target_unproven",
        field="offsets",
    )


def test_full_refund_cancels_target_new_item_but_not_unrelated_positive() -> None:
    purchase = record(
        "r1",
        direction="out",
        amount="100.00",
        currency="CNY",
        account_raw="acct-1",
    )
    refund = record(
        "r2",
        direction="in",
        amount="100.00",
        currency="CNY",
        account_raw="acct-1",
    )
    other = record("r3", direction="out", amount="20.00", currency="CNY")
    buy = new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount", description="buy"))
    keep = new_item("i2", ["r3"], transaction=txn(amount_from="r3.amount", description="keep"))
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r2"],
        "primary": "r2",
        "offsets": ["i1"],
        "amount_from": "r2.amount",
        "relation": "opposite",
    }
    out = resolve_event(event([buy, keep, write]), records(purchase, refund, other))
    assert [tx["_item_id"] for tx in out] == ["i2"]
    assert out[0]["amount"] == "20.00"


def test_write_off_same_can_consume_multiple_targets_and_detects_mixed_direction() -> None:
    r1 = record("r1", direction="out", amount="100.00", currency="CNY")
    r2 = record("r2", direction="out", amount="60.00", currency="CNY")
    r3 = record("r3", direction="in", amount="100.00", currency="CNY")
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r1"],
        "primary": "r1",
        "offsets": ["i2", "i3"],
        "amount_from": "r1.amount",
        "relation": "same",
    }
    i2 = new_item("i2", ["r2"], transaction=txn(amount_from="r2.amount", description="part a"))
    i3 = new_item(
        "i3",
        ["r3"],
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r3.amount",
            date_from="r3.occurred_at",
            description="part b",
        ),
    )
    ev = event([i2, i3, write], members=["r1", "r2", "r3"])
    expect_problem(
        lambda: resolve_event(ev, records(r1, r2, r3)),
        5,
        code="write_off_direction_conflict",
        field="offsets",
    )


def test_existing_item_with_multi_currency_two_directions_returns_no_output() -> None:
    r1 = record(
        "r1",
        direction="out",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
    )
    r2 = record("r2", direction="in", amount="72.00", currency="CNY")
    existing = {
        "item_id": "e1",
        "kind": "existing",
        "refs": ["r1", "r2"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    assert resolve_event(event([existing], members=["r1", "r2"]), records(r1, r2)) == []


def test_credit_repayment_allocation_conserved_without_double_expense() -> None:
    purchase = record("r1", direction="out", amount="50.00", currency="CNY")
    repayment = record("r2", direction="out", amount="50.00", currency="CNY")
    allocation = record("r3", direction="out", amount="50.00", currency="CNY")
    credit = new_item(
        "i1",
        ["r1"],
        transaction=txn(amount_from="r1.amount", description="credit purchase"),
    )
    pay = new_item(
        "i2",
        ["r2"],
        transaction=txn(
            type="transfer",
            source={"id": "102"},
            destination={"id": "101"},
            amount_from="r2.amount",
            date_from="r2.occurred_at",
            description="repayment principal",
            budget_id="",
        ),
    )
    allocate = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r3"],
        "primary": "r3",
        "offsets": ["i1"],
        "amount_from": "r3.amount",
        "relation": "same",
    }
    out = resolve_event(
        event([credit, pay, allocate], members=["r1", "r2", "r3"]),
        records(purchase, repayment, allocation),
    )
    assert [tx["_item_id"] for tx in out] == ["i1", "i2"]
    assert [tx["type"] for tx in out] == ["withdrawal", "transfer"]
    assert [tx["amount"] for tx in out] == ["50.00", "50.00"]


def test_wallet_topup_transfer_and_wallet_payment_are_distinct_movements() -> None:
    bank_out = record("r1", direction="out", amount="100.00", currency="CNY")
    wallet_in = record("r2", direction="in", amount="100.00", currency="CNY")
    wallet_pay = record("r3", direction="out", amount="30.00", currency="CNY")
    topup = new_item(
        "i1",
        ["r1", "r2"],
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            description="wallet topup",
            budget_id="",
        ),
    )
    pay = new_item(
        "i2",
        ["r3"],
        transaction=txn(amount_from="r3.amount", description="wallet payment"),
    )
    out = resolve_event(
        event([topup, pay], members=["r1", "r2", "r3"]),
        records(bank_out, wallet_in, wallet_pay),
    )
    assert [tx["_item_id"] for tx in out] == ["i1", "i2"]
    assert [tx["type"] for tx in out] == ["transfer", "withdrawal"]
    assert [tx["amount"] for tx in out] == ["100.00", "30.00"]


def test_net_and_withdrawal_reject_removed_extra_fields() -> None:
    recs = three_way_records()
    bad = net_item(received_from="r2.amount")
    expect_problem(
        lambda: resolve_event(event([bad], members=["r1", "r2", "r3"]), recs),
        5,
        code="unknown_field",
        field="item",
    )
    recs2 = records(
        record("r1", direction="out", amount="100.00", currency="CNY"),
        record("r2", direction="in", amount="99.00", currency="CNY"),
        record("r3", direction="out", amount="1.00", currency="CNY", status_raw="提现手续费"),
    )
    bad_withdraw = withdrawal_item(offsets=[])
    expect_problem(
        lambda: resolve_event(event([bad_withdraw], members=["r1", "r2", "r3"]), recs2),
        5,
        code="unknown_field",
        field="item",
    )


def test_net_and_withdrawal_are_not_valid_write_off_targets() -> None:
    recs = records(
        record("r1", direction="out", amount="100.00", currency="CNY"),
        record("r2", direction="in", amount="100.00", currency="CNY"),
    )
    net = net_item(
        "i1",
        ["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.amount", "basis": basis()}],
    )
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r2"],
        "primary": "r2",
        "offsets": ["i1"],
        "amount_from": "r2.amount",
        "relation": "same",
    }
    expect_problem(
        lambda: resolve_event(event([net, write], members=["r1", "r2"]), recs),
        5,
        code="write_off_target_invalid",
        field="offsets",
    )


# ---------------------------------------------------------------------------
# Coordinator hardening: strict proofs, accounts, basis semantics, amounts
# ---------------------------------------------------------------------------


def test_actual_priority_rejects_unexplained_same_currency_difference() -> None:
    row = record(
        "r1",
        amount="103.00",
        currency="CNY",
        actual_amount="100.00",
        actual_currency="CNY",
        direction="out",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="r1.actual_amount"))]),
            records(row),
        ),
        5,
        code="amount_basis_conflict",
        field="actual_amount",
    )
    expect_problem(
        lambda: resolve_event(
            event([new_item(transaction=txn(amount_from="r1.amount"))]),
            records(row),
        ),
        5,
        code="amount_basis_conflict",
        field="amount",
    )
    equal = record(
        "r1",
        amount="30.00",
        currency="CNY",
        actual_amount="30.00",
        actual_currency="CNY",
        direction="out",
    )
    out = resolve_event(
        event([new_item(transaction=txn(amount_from="r1.actual_amount"))]),
        records(equal),
    )
    assert out[0]["amount"] == "30.00"


def test_write_off_opposite_is_one_to_one_with_same_account_proof() -> None:
    r1 = record("r1", direction="out", amount="60.00", currency="CNY", account_raw="a1")
    r2 = record("r2", direction="out", amount="40.00", currency="CNY", account_raw="a1")
    r3 = record("r3", direction="in", amount="100.00", currency="CNY", account_raw="a1")
    i1 = new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount"))
    i2 = new_item("i2", ["r2"], transaction=txn(amount_from="r2.amount"))
    isolated = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r3"],
        "primary": "r3",
        "offsets": ["i1", "i2"],
        "amount_from": "r3.amount",
        "relation": "opposite",
    }
    expect_problem(
        lambda: resolve_event(
            event([i1, i2, isolated], members=["r1", "r2", "r3"]),
            records(r1, r2, r3),
        ),
        5,
        code="write_off_target_invalid",
        field="offsets",
    )

    purchase = record(
        "r1",
        direction="out",
        amount="100.00",
        currency="CNY",
        account_raw="acct-1",
    )
    refund_no_account = record("r2", direction="in", amount="100.00", currency="CNY")
    buy = new_item("i1", ["r1"], transaction=txn(amount_from="r1.amount"))
    write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r2"],
        "primary": "r2",
        "offsets": ["i1"],
        "amount_from": "r2.amount",
        "relation": "opposite",
    }
    expect_problem(
        lambda: resolve_event(
            event([buy, write], members=["r1", "r2"]),
            records(purchase, refund_no_account),
        ),
        6,
        code="write_off_account_unproven",
        field="account_raw",
    )
    refund_other_account = record(
        "r2",
        direction="in",
        amount="100.00",
        currency="CNY",
        account_raw="acct-2",
    )
    expect_problem(
        lambda: resolve_event(
            event([buy, write], members=["r1", "r2"]),
            records(purchase, refund_other_account),
        ),
        5,
        code="write_off_account_mismatch",
        field="account_raw",
    )
    refund_same_account = record(
        "r2",
        direction="in",
        amount="100.00",
        currency="CNY",
        account_raw="acct-1",
    )
    assert (
        resolve_event(
            event([buy, write], members=["r1", "r2"]),
            records(purchase, refund_same_account),
        )
        == []
    )


def test_net_requires_same_nonempty_account_raw() -> None:
    recs = records(
        record("r1", direction="out", amount="100.00", currency="CNY", account_raw="a1"),
        record(
            "r2",
            direction="in",
            amount="10.00",
            currency="CNY",
            status_raw="退款成功",
            account_raw="",
        ),
        record(
            "r3",
            direction="in",
            amount="20.00",
            currency="CNY",
            status_raw="退款成功",
            account_raw="a1",
        ),
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), recs),
        6,
        code="net_account_unproven",
        field="account_raw",
    )
    no_primary_account = records(
        record("r1", direction="out", amount="100.00", currency="CNY", account_raw=""),
        record(
            "r2",
            direction="in",
            amount="10.00",
            currency="CNY",
            status_raw="退款成功",
            account_raw="a1",
        ),
        record(
            "r3",
            direction="in",
            amount="20.00",
            currency="CNY",
            status_raw="退款成功",
            account_raw="a1",
        ),
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), no_primary_account),
        6,
        code="net_account_unproven",
        field="account_raw",
    )


def test_withdrawal_requires_fee_and_received_account_proof() -> None:
    base = withdrawal_records()
    missing_fee_account = dict(base)
    missing_fee_account["r3"] = record(
        "r3", direction="out", amount="1.00", currency="CNY", status_raw="提现手续费"
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), missing_fee_account
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    different_fee_account = dict(base)
    different_fee_account["r3"] = record(
        "r3",
        direction="out",
        amount="1.00",
        currency="CNY",
        status_raw="提现手续费",
        account_raw="other-wallet",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), different_fee_account
        ),
        5,
        code="fee_account_mismatch",
        field="account_raw",
    )
    missing_primary_account = dict(base)
    missing_primary_account["r1"] = record(
        "r1", direction="out", amount="100.00", currency="CNY", status_raw="提现"
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), missing_primary_account
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    missing_received_account = dict(base)
    missing_received_account["r2"] = record(
        "r2",
        direction="in",
        amount="99.00",
        currency="CNY",
        status_raw="到账",
        file_id="",
        source="",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), missing_received_account
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    same_file_records = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            status_raw="提现",
            method_raw="余额宝",
            file_id="file-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="99.00",
            currency="CNY",
            status_raw="到账",
            source="icbc_cny",
            file_id="file-bank",
        ),
        record(
            "r3",
            direction="out",
            amount="1.00",
            currency="CNY",
            status_raw="提现手续费",
            method_raw="余额宝",
            file_id="file-wallet",
        ),
    )
    out = resolve_event(event([withdrawal_item()], members=["r1", "r2", "r3"]), same_file_records)
    assert [tx["_part"] for tx in out] == ["main", "fee"]
    generic_same_file = records(
        *(dict(row, method_raw="其他", file_id="file-shared") for row in same_file_records.values())
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), generic_same_file
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    bare_channel_same_file = records(
        *(
            dict(row, method_raw="招商银行", file_id="file-shared")
            for row in same_file_records.values()
        )
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), bare_channel_same_file
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    different_files_same_locator = records(
        dict(same_file_records["r1"], file_id="file-a"),
        same_file_records["r2"],
        dict(same_file_records["r3"], file_id="file-b"),
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]),
            different_files_same_locator,
        ),
        6,
        code="fee_unproven",
        field="account_raw",
    )
    different_fee_locator = records(
        same_file_records["r1"],
        same_file_records["r2"],
        dict(same_file_records["r3"], method_raw="招商银行(1234)"),
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), different_fee_locator
        ),
        5,
        code="fee_account_mismatch",
        field="account_raw",
    )
    same_received_identity = dict(base)
    same_received_identity["r2"] = record(
        "r2",
        direction="in",
        amount="99.00",
        currency="CNY",
        status_raw="到账",
        account_raw="platform-wallet",
    )
    expect_problem(
        lambda: resolve_event(
            event([withdrawal_item()], members=["r1", "r2", "r3"]), same_received_identity
        ),
        5,
        code="fee_conservation_mismatch",
        field="account_raw",
    )


def test_basis_rejects_generic_success_and_type_mismatch() -> None:
    success = record(
        "r1", direction="neutral", amount="30.00", currency="CNY", status_raw="交易成功"
    )
    internal_basis = basis(field="status_raw", equals="交易成功", semantic="fund_internal")
    item = new_item(
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=internal_basis,
    )
    expect_problem(
        lambda: resolve_event(event([item]), records(success)),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )
    income_basis = basis(field="status_raw", equals="交易成功", semantic="fund_income")
    income_item = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=income_basis,
    )
    expect_problem(
        lambda: resolve_event(event([income_item]), records(success)),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )
    internal_record = record(
        "r1", direction="neutral", amount="30.00", currency="CNY", kind_raw="转入"
    )
    wrong_type = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=basis(field="kind_raw", equals="转入", semantic="fund_internal"),
    )
    expect_problem(
        lambda: resolve_event(event([wrong_type]), records(internal_record)),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )
    wallet_record = record(
        "r1", direction="neutral", amount="30.00", currency="CNY", method_raw="零钱"
    )
    wallet_deposit = new_item(
        transaction=txn(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
        basis=basis(field="method_raw", equals="零钱", semantic="wallet_transfer"),
    )
    expect_problem(
        lambda: resolve_event(event([wallet_deposit]), records(wallet_record)),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )

    # Generic success status cannot be used as refund or fee evidence.
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        status_raw="交易成功",
        account_raw="wallet-1",
    )
    generic_offset = net_item(
        refs=["r1", "r2", "r3"],
        offsets=[
            {
                "ref": "r2",
                "amount_from": "r2.amount",
                "basis": basis(equals="交易成功", semantic="refund"),
            },
            {"ref": "r3", "amount_from": "r3.amount", "basis": basis()},
        ],
    )
    expect_problem(
        lambda: resolve_event(event([generic_offset], members=["r1", "r2", "r3"]), recs),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )
    wrecs = withdrawal_records(fee_status="交易成功")
    generic_fee = withdrawal_item(
        fees=[
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": basis(equals="交易成功", semantic="fee"),
            }
        ]
    )
    expect_problem(
        lambda: resolve_event(event([generic_fee], members=["r1", "r2", "r3"]), wrecs),
        5,
        code="basis_semantic_invalid",
        field="basis",
    )


def test_fee_and_net_offset_amount_difference_cannot_be_silently_selected() -> None:
    recs = three_way_records()
    recs["r2"] = record(
        "r2",
        amount="11.00",
        currency="CNY",
        actual_amount="10.00",
        actual_currency="CNY",
        direction="in",
        status_raw="退款成功",
        account_raw="wallet-1",
    )
    actual_offset = net_item(
        refs=["r1", "r2"],
        offsets=[{"ref": "r2", "amount_from": "r2.actual_amount", "basis": basis()}],
    )
    expect_problem(
        lambda: resolve_event(event([actual_offset], members=["r1", "r2"]), recs),
        5,
        code="amount_basis_conflict",
        field="actual_amount",
    )
    wrecs = withdrawal_records()
    wrecs["r3"] = record(
        "r3",
        amount="1.00",
        currency="CNY",
        actual_amount="0.90",
        actual_currency="CNY",
        direction="out",
        status_raw="提现手续费",
        account_raw="platform-wallet",
    )
    actual_fee = withdrawal_item(
        fees=[
            {
                "ref": "r3",
                "amount_from": "r3.actual_amount",
                "basis": basis(equals="提现手续费", semantic="fee"),
            }
        ]
    )
    expect_problem(
        lambda: resolve_event(event([actual_fee], members=["r1", "r2", "r3"]), wrecs),
        5,
        code="amount_basis_conflict",
        field="actual_amount",
    )


def test_single_leg_same_currency_transfer_retains_explicit_asset_flow() -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    item = new_item(
        ["r1"],
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
        ),
    )
    out = resolve_event(event([item]), records(out_leg))
    assert len(out) == 1
    assert out[0]["type"] == "transfer"
    assert out[0]["amount"] == "25.00"
    assert out[0]["source"] == {"id": "101"}
    assert out[0]["destination"] == {"id": "102"}


# ---------------------------------------------------------------------------
# Withdrawal independent fee destination and real render coverage
# ---------------------------------------------------------------------------


def parsed_csv_rows(csv_bytes: bytes) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    return [dict(row) for row in reader]


def transfer_with_fee_item(
    *,
    fee_destination: Any = None,
    fee_description: str | None = "Independent fee description",
    fee_category_id: str = "301",
) -> dict[str, Any]:
    return withdrawal_item(
        transaction=txn(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            description="Withdrawal to bank",
            category_id="301",
            budget_id="",
        ),
        fee_destination={"id": "201"} if fee_destination is None else fee_destination,
        fee_description=fee_description,
        fee_category_id=fee_category_id,
    )


def test_withdrawal_transfer_to_asset_plus_fee_to_expense_renders_both_rows() -> None:
    out = resolve_event(
        event([transfer_with_fee_item()], members=["r1", "r2", "r3"]),
        withdrawal_records(),
    )
    assert [tx["_part"] for tx in out] == ["main", "fee"]
    assert out[0]["type"] == "transfer"
    assert out[0]["destination"] == {"id": "102"}
    assert out[0]["amount"] == "99.00"
    assert out[1]["type"] == "withdrawal"
    assert out[1]["source"] == {"id": "101"}
    assert out[1]["destination"] == {"id": "201"}
    assert out[1]["amount"] == "1.00"
    assert out[1]["description"] == "Independent fee description"
    assert out[1]["category_id"] == "301"
    assert out[1]["budget_id"] == ""
    assert out[1]["notes"] == ""

    csv_bytes, _ = render(
        [
            firefly_ready(out[0], "t2f2_main"),
            firefly_ready(out[1], "t2f2_fee"),
        ],
        ledger(),
    )
    rows = parsed_csv_rows(csv_bytes)
    assert len(rows) == 2
    main_row = next(row for row in rows if row["description"] == "Withdrawal to bank")
    fee_row = next(row for row in rows if row["description"] == "Independent fee description")
    assert main_row["amount"] == "-99.00"
    assert main_row["asset_id"] == "101"
    assert main_row["opposing_id"] == "102"
    assert fee_row["amount"] == "-1.00"
    assert fee_row["asset_id"] == "101"
    assert fee_row["opposing_id"] == "201"
    assert fee_row["category_id"] == "301"
    assert fee_row["budget_id"] == ""


def test_withdrawal_fee_destination_missing_is_account_unmapped() -> None:
    item = transfer_with_fee_item()
    del item["fee_destination"]
    expect_problem(
        lambda: resolve_event(
            event([item], members=["r1", "r2", "r3"]),
            withdrawal_records(),
        ),
        6,
        code="account_unmapped",
        field="fee_destination",
    )
    empty = transfer_with_fee_item(fee_destination="")
    expect_problem(
        lambda: resolve_event(
            event([empty], members=["r1", "r2", "r3"]),
            withdrawal_records(),
        ),
        6,
        code="account_unmapped",
        field="fee_destination",
    )
    no_fees = withdrawal_item(fees=[], refs=["r1", "r2"])
    del no_fees["fee_destination"]
    recs = records(
        record(
            "r1",
            direction="out",
            amount="100.00",
            currency="CNY",
            account_raw="platform-wallet",
        ),
        record(
            "r2",
            direction="in",
            amount="100.00",
            currency="CNY",
            account_raw="bank-acct",
        ),
    )
    out = resolve_event(event([no_fees], members=["r1", "r2"]), recs)
    assert len(out) == 1
    assert out[0]["_part"] == ""


def test_withdrawal_fee_destination_cannot_be_source_or_transfer_asset_target() -> None:
    recs = withdrawal_records()
    for invalid_target in (
        {"id": "101"},
        {"id": "102"},
        {"name": "Synthetic revenue", "type": "revenue"},
    ):
        item = transfer_with_fee_item(fee_destination=invalid_target)
        expect_problem(
            lambda item=item: resolve_event(event([item], members=["r1", "r2", "r3"]), recs),
            # revenue shape fails account parse; source/asset-target fails explicit check
            5,
        )


def test_withdrawal_fee_destination_asset_account_is_rejected_by_render() -> None:
    custom_ledger = ledger()
    custom_ledger["accounts"].append(
        {"id": "103", "type": "asset", "name": "Synthetic C", "currency_code": "CNY"}
    )
    out = resolve_event(
        event(
            [transfer_with_fee_item(fee_destination={"id": "103"})],
            members=["r1", "r2", "r3"],
        ),
        withdrawal_records(),
    )
    assert out[1]["destination"] == {"id": "103"}
    with pytest.raises(Problem) as caught:
        render(
            [firefly_ready(out[0], "t2f2_main"), firefly_ready(out[1], "t2f2_fee")],
            custom_ledger,
        )
    assert caught.value.exit_code == 6
    assert caught.value.code == "account_type_mismatch"
    assert caught.value.field == "destination.id"


def test_withdrawal_fee_description_and_category_independent_rules() -> None:
    recs = withdrawal_records()
    recs["r3"]["item_raw"] = "提现手续费"
    fallback = transfer_with_fee_item(fee_description=None, fee_category_id="")
    out = resolve_event(event([fallback], members=["r1", "r2", "r3"]), recs)
    assert out[1]["description"] == "提现手续费"
    assert out[1]["category_id"] == ""

    recs_no_item = withdrawal_records()
    unproven = transfer_with_fee_item(fee_description=None)
    expect_problem(
        lambda: resolve_event(event([unproven], members=["r1", "r2", "r3"]), recs_no_item),
        6,
        code="fee_description_unproven",
        field="fee_description",
    )
    invalid_text = transfer_with_fee_item(fee_description="bad\nfee")
    expect_problem(
        lambda: resolve_event(event([invalid_text], members=["r1", "r2", "r3"]), recs),
        5,
        code="invalid_description",
        field="fee_description",
    )
    invalid_category = transfer_with_fee_item(fee_category_id="not-id")
    expect_problem(
        lambda: resolve_event(event([invalid_category], members=["r1", "r2", "r3"]), recs),
        5,
        code="invalid_fee_category_id",
        field="fee_category_id",
    )


def test_account_proof_rejects_generic_or_cross_file_method_claims() -> None:
    # Same locatable funding channel across different files is not enough.
    r1 = record(
        "r1",
        direction="out",
        amount="100.00",
        currency="CNY",
        method_raw="余额宝",
        file_id="file-a",
    )
    r2 = record(
        "r2",
        direction="in",
        amount="10.00",
        currency="CNY",
        status_raw="退款成功",
        method_raw="余额宝",
        file_id="file-b",
    )
    r3 = record(
        "r3",
        direction="in",
        amount="20.00",
        currency="CNY",
        status_raw="退款成功",
        method_raw="余额宝",
        file_id="file-b",
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), records(r1, r2, r3)),
        6,
        code="net_account_unproven",
        field="account_raw",
    )
    # Same platform file + same locatable funding instrument proves same account.
    same_file_r1 = dict(r1, file_id="same-file")
    same_file_r2 = dict(r2, file_id="same-file")
    same_file_r3 = dict(r3, file_id="same-file")
    out = resolve_event(
        event([net_item()], members=["r1", "r2", "r3"]),
        records(same_file_r1, same_file_r2, same_file_r3),
    )
    assert out[0]["amount"] == "70.00"
    # Same platform file with different funding tools cannot net.
    different_tool = records(
        same_file_r1,
        dict(same_file_r2, method_raw="招商银行(1234)"),
        dict(same_file_r3, method_raw="招商银行(1234)"),
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), different_tool),
        5,
        code="net_account_mismatch",
        field="account_raw",
    )
    # Same platform file, one record uses 余额宝 and others use a card tool.
    mixed_tool = records(
        same_file_r1,
        dict(same_file_r2, method_raw="招商银行(1234)"),
        same_file_r3,
    )
    expect_problem(
        lambda: resolve_event(event([net_item()], members=["r1", "r2", "r3"]), mixed_tool),
        5,
        code="net_account_mismatch",
        field="account_raw",
    )
    # Same file with generic or bare-channel methods gives no account proof.
    for generic_method in ("其他", "/", "银行卡", "招商银行"):
        generic = records(
            *(
                dict(row, file_id="same-file", method_raw=generic_method)
                for row in (same_file_r1, same_file_r2, same_file_r3)
            )
        )
        expect_problem(
            lambda generic=generic: resolve_event(
                event([net_item()], members=["r1", "r2", "r3"]), generic
            ),
            6,
            code="net_account_unproven",
            field="account_raw",
        )
    # Single-account bank template may rely on the immutable source file scope.
    bank_rows = records(
        *(
            record(
                row["ref"],
                direction=row["direction"],
                amount=row["amount"],
                currency="CNY",
                status_raw=row["status_raw"],
                source="icbc_cny",
                file_id="bank-file",
            )
            for row in (same_file_r1, same_file_r2, same_file_r3)
        )
    )
    bank_out = resolve_event(event([net_item()], members=["r1", "r2", "r3"]), bank_rows)
    assert bank_out[0]["amount"] == "70.00"
    # Specific non-empty account_raw mismatch stays a hard error even same file.
    mismatch_r2 = dict(same_file_r2, account_raw="acct-b")
    same_file_r1_acct = dict(same_file_r1, account_raw="acct-a")
    expect_problem(
        lambda: resolve_event(
            event([net_item()], members=["r1", "r2", "r3"]),
            records(same_file_r1_acct, mismatch_r2, same_file_r3),
        ),
        5,
        code="net_account_mismatch",
        field="account_raw",
    )


# ---------------------------------------------------------------------------
# Credit multiple purchases and one repayment allocation positive example
# ---------------------------------------------------------------------------


def test_many_credit_purchases_one_repayment_allocation_conserves_sum() -> None:
    purchase_a = record("r1", direction="out", amount="30.00", currency="CNY")
    purchase_b = record("r2", direction="out", amount="20.00", currency="CNY")
    repayment = record("r3", direction="out", amount="50.00", currency="CNY")
    allocation = record("r4", direction="out", amount="50.00", currency="CNY")
    purchase_item_a = new_item(
        "i1",
        ["r1"],
        transaction=txn(
            type="withdrawal",
            source={"id": "103"},
            destination={"id": "201"},
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            description="credit purchase A",
            budget_id="",
        ),
    )
    purchase_item_b = new_item(
        "i2",
        ["r2"],
        transaction=txn(
            type="withdrawal",
            source={"id": "103"},
            destination={"id": "201"},
            amount_from="r2.amount",
            date_from="r2.occurred_at",
            description="credit purchase B",
            budget_id="",
        ),
    )
    repayment_item = new_item(
        "i3",
        ["r3"],
        transaction=txn(
            type="transfer",
            source={"id": "102"},
            destination={"id": "103"},
            amount_from="r3.amount",
            date_from="r3.occurred_at",
            description="repayment principal",
            budget_id="",
        ),
    )
    allocation_write = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r4"],
        "primary": "r4",
        "offsets": ["i1", "i2"],
        "amount_from": "r4.amount",
        "relation": "same",
    }
    out = resolve_event(
        event(
            [purchase_item_a, purchase_item_b, repayment_item, allocation_write],
            members=["r1", "r2", "r3", "r4"],
        ),
        records(purchase_a, purchase_b, repayment, allocation),
    )
    assert [tx["_item_id"] for tx in out] == ["i1", "i2", "i3"]
    assert [tx["type"] for tx in out] == ["withdrawal", "withdrawal", "transfer"]
    assert [tx["amount"] for tx in out] == ["30.00", "20.00", "50.00"]
    assert sum(Decimal(tx["amount"]) for tx in out[:2]) == Decimal(out[2]["amount"])
