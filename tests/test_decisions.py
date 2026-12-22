"""Synthetic contract tests for decision resolution (``decisions.py``).

Every record, account and ledger identifier here is fabricated for testing.
No real statements, private snapshots or network services are used.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from table2firefly.decisions import resolve, resolve_strict
from table2firefly.models import RECORD_COLUMNS, RESOLVED_DECISION_COLUMNS, Problem, digest

NAMESPACE = "synthetic-ledger"
CHECKED_AT = "2026-12-21T12:00:00+08:00"
SCOPE = "synthetic offline ledger snapshot"
EXPECTED_T2F_COLUMNS = {
    "t2f_type",
    "t2f_source",
    "t2f_destination",
    "t2f_description",
    "t2f_amount",
    "t2f_currency_code",
    "t2f_date",
    "t2f_book_date",
    "t2f_time_padded",
    "t2f_category_id",
    "t2f_budget_id",
    "t2f_tags",
    "t2f_notes",
    "t2f_foreign_amount",
    "t2f_foreign_currency_code",
    "t2f_amount_from",
    "t2f_foreign_from",
    "t2f_date_from",
    "t2f_book_from",
}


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


def ledger(*checks: dict[str, Any], namespace: str = NAMESPACE) -> dict[str, Any]:
    return {
        "ledger_namespace": namespace,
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
        "checks": list(checks),
        "accounts_complete": True,
    }


def check_not_found(decision_id: str, record_ids: list[str], **extra: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "record_ids": list(record_ids),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }
    value.update(extra)
    return value


def check_matched(
    decision_id: str,
    record_ids: list[str],
    *,
    group_id: str = "501",
    journal_id: str = "502",
    amount: str = "30.00",
    currency_code: str = "CNY",
    direction: str = "out",
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "record_ids": list(record_ids),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "matched",
        "group_id": group_id,
        "journal_id": journal_id,
        "amount": amount,
        "currency_code": currency_code,
        "direction": direction,
    }
    value.update(extra)
    return value


def transaction(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "amount_from": "r1.amount",
        "date_from": "r1.occurred_at",
        "description": "Synthetic stationery",
        "category_id": "301",
        "budget_id": "401",
        "tags": ["synthetic"],
        "notes": "",
    }
    value.update(changes)
    return value


def import_decision(
    decision_id: str = "d1",
    members: dict[str, str] | None = None,
    *,
    anchor: str | None = None,
    tx: dict[str, Any] | None = None,
    reason_code: str = "same_purchase",
    reason: str = "synthetic evidence explanation",
    links: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    if members is None:
        members = {"r1": "primary"}
    if anchor is None:
        anchor = next(iter(members), "r1")
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "action": "import",
        "members": dict(members) if isinstance(members, dict) else members,
        "anchor": anchor,
        "reason_code": reason_code,
        "reason": reason,
        "transaction": transaction() if tx is None else tx,
    }
    if links is not None:
        value["links"] = links
    value.update(extra)
    return value


def existing_decision(
    decision_id: str = "d1",
    members: dict[str, str] | None = None,
    *,
    group_id: str = "501",
    journal_id: str | None = "502",
    reason_code: str = "matched_existing",
    reason: str = "synthetic existing match",
    links: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "action": "existing",
        "members": {"r1": "primary"} if members is None else dict(members),
        "reason_code": reason_code,
        "reason": reason,
        "existing_group_id": group_id,
    }
    if journal_id is not None:
        value["existing_journal_id"] = journal_id
    if links is not None:
        value["links"] = links
    value.update(extra)
    return value


def exclude_decision(
    decision_id: str = "d1",
    members: dict[str, str] | None = None,
    *,
    reason_code: str = "no_movement",
    reason: str = "synthetic no movement basis",
    duplicate_of: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "action": "exclude",
        "members": {"r1": "primary"} if members is None else dict(members),
        "reason_code": reason_code,
        "reason": reason,
    }
    if duplicate_of is not None:
        value["duplicate_of"] = duplicate_of
    value.update(extra)
    return value


def pending_decision(
    decision_id: str = "d1",
    members: dict[str, str] | None = None,
    *,
    reason_code: str = "needs_confirmation",
    reason: str = "synthetic unresolved question",
    links: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "action": "pending",
        "members": {"r1": "primary"} if members is None else dict(members),
        "reason_code": reason_code,
        "reason": reason,
    }
    if links is not None:
        value["links"] = links
    value.update(extra)
    return value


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


def single_import(
    *rows: dict[str, str],
    decision: dict[str, Any] | None = None,
    check: dict[str, Any] | None = None,
    ledger_namespace: str = NAMESPACE,
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    records = list(rows) if rows else [record("r1")]
    dec = import_decision() if decision is None else decision
    ids = [item["record_id"] for item in records]
    chk = check_not_found(dec["decision_id"], ids) if check is None else check
    return resolve(records, [dec], ledger(chk, namespace=ledger_namespace))


def tx_by_id(transactions: list[dict[str, Any]], decision_id: str = "d1") -> dict[str, Any]:
    matches = [item for item in transactions if item["decision_id"] == decision_id]
    assert len(matches) == 1
    return matches[0]


def row_by_ref(rows: list[dict[str, str]], ref: str) -> dict[str, str]:
    matches = [row for row in rows if row["ref"] == ref]
    assert len(matches) == 1
    return matches[0]


# ---------------------------------------------------------------------------
# Valid imports, projections and coverage
# ---------------------------------------------------------------------------


def test_single_record_import_projects_all_fields_and_preserves_inputs() -> None:
    source = record(
        "r1",
        item_raw="Synthetic notebook",
        occurred_at="2026-10-01T09:30:00",
        time_precision="second",
        amount="12.30",
        currency="CNY",
    )
    snapshot = [dict(source)]
    decision = import_decision(
        tx=transaction(
            amount_from="r1.amount",
            date_from="r1.occurred_at",
            source={"id": "101"},
            destination={"id": "201"},
            description="Synthetic notebook",
            category_id="301",
            budget_id="401",
            tags=["synthetic", "with space"],
            notes="synthetic notes",
        )
    )
    original_decision = dict(decision)
    original_decision["members"] = dict(decision["members"])
    original_decision["transaction"] = dict(decision["transaction"])
    original_decision["transaction"]["tags"] = list(decision["transaction"]["tags"])

    rows, txs = single_import(source, decision=decision)

    assert source == snapshot[0]
    assert decision["members"] == original_decision["members"]
    assert decision["transaction"] == original_decision["transaction"]
    assert len(rows) == 1
    assert (
        set(rows[0]) == set(RECORD_COLUMNS) | set(RESOLVED_DECISION_COLUMNS) | EXPECTED_T2F_COLUMNS
    )
    row = rows[0]
    assert row["record_id"] == "syn-record-r1"
    assert row["decision_id"] == "d1"
    assert row["action"] == "import"
    assert row["member_role"] == "primary"
    assert row["anchor_ref"] == "r1"
    assert row["transaction_ref"] == "r1"
    assert row["existing_group_id"] == ""
    assert row["existing_journal_id"] == ""
    assert row["reason_code"] == "same_purchase"
    assert row["reason"] == "synthetic evidence explanation"
    assert row["links_json"] == "[]"
    assert row["validation_state"] == "importable"

    assert len(txs) == 1
    tx = txs[0]
    assert list(tx) == [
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
    ]
    assert tx["decision_id"] == "d1"
    assert tx["record_ids"] == ["syn-record-r1"]
    assert tx["external_id"] == "t2f1_" + digest(["t2f1", NAMESPACE, "syn-record-r1"])
    assert row["external_id"] == tx["external_id"]
    assert tx["identity_scope"] == "batch_only"
    assert tx["type"] == "withdrawal"
    assert tx["source"] == {"id": "101"}
    assert tx["destination"] == {"id": "201"}
    assert tx["date"] == "2026-10-01 09:30:00"
    assert tx["book_date"] == ""
    assert tx["time_padded"] is False
    assert tx["amount"] == "12.30"
    assert tx["currency_code"] == "CNY"
    assert tx["foreign_amount"] == ""
    assert tx["foreign_currency_code"] == ""
    assert tx["description"] == "Synthetic notebook"
    assert tx["category_id"] == "301"
    assert tx["budget_id"] == "401"
    assert tx["tags"] == ["synthetic", "with space"]
    assert tx["notes"] == "synthetic notes"


def test_bank_actual_amount_is_booking_basis_and_not_summed_with_same_event() -> None:
    bank = bank_record(
        "r17",
        amount="30.00",
        occurred_at="2026-10-01",
        time_precision="day",
        booked_at="2026-10-02",
        book_precision="day",
        status_raw="交易成功",
    )
    platform = record(
        "r23",
        amount="30.00",
        currency="CNY",
        direction="neutral",
        occurred_at="2026-10-01T09:32:00",
        time_precision="second",
        status_raw="交易成功",
    )
    decision = import_decision(
        members={"r17": "primary", "r23": "same_event"},
        anchor="r23",
        tx=transaction(amount_from="r17.actual_amount", date_from="r23.occurred_at"),
    )
    check = check_not_found("d1", ["syn-record-r17", "syn-record-r23"])
    rows, txs = resolve([bank, platform], [decision], ledger(check))

    assert len(txs) == 1
    tx = txs[0]
    assert tx["record_ids"] == ["syn-record-r17", "syn-record-r23"]
    assert tx["amount"] == "30.00"
    assert tx["currency_code"] == "CNY"
    assert tx["foreign_amount"] == ""
    assert tx["date"] == "2026-10-01 09:32:00"
    assert tx["time_padded"] is False
    assert tx["external_id"] == "t2f1_" + digest(["t2f1", NAMESPACE, "syn-record-r23"])
    primary_row = row_by_ref(rows, "r17")
    support_row = row_by_ref(rows, "r23")
    assert primary_row["member_role"] == "primary"
    assert primary_row["external_id"] == tx["external_id"]
    assert support_row["member_role"] == "same_event"
    assert support_row["external_id"] == ""
    assert support_row["anchor_ref"] == ""
    assert support_row["transaction_ref"] == "r17"
    assert support_row["validation_state"] == "importable"


def test_day_precision_is_padded_only_in_projection_and_book_date_keeps_date_precision() -> None:
    bank = bank_record(
        "r1",
        occurred_at="2026-10-01",
        time_precision="day",
        booked_at="2026-10-03",
        book_precision="day",
    )
    decision = import_decision(
        tx=transaction(
            amount_from="r1.actual_amount", date_from="r1.occurred_at", book_from="r1.booked_at"
        )
    )
    rows, txs = single_import(bank, decision=decision)
    tx = txs[0]
    assert tx["date"] == "2026-10-01 00:00:00"
    assert tx["book_date"] == "2026-10-03 00:00:00"
    assert tx["time_padded"] is True
    assert rows[0]["occurred_at"] == "2026-10-01"
    assert rows[0]["booked_at"] == "2026-10-03"
    assert rows[0]["time_precision"] == "day"


def test_second_precision_with_book_date_keeps_unpadded_time() -> None:
    row = record(
        "r1",
        occurred_at="2026-10-01T09:30:15",
        time_precision="second",
        booked_at="2026-10-02",
        book_precision="day",
    )
    decision = import_decision(tx=transaction(amount_from="r1.amount", book_from="r1.booked_at"))
    _, txs = single_import(row, decision=decision)
    tx = txs[0]
    assert tx["date"] == "2026-10-01 09:30:15"
    assert tx["book_date"] == "2026-10-02 00:00:00"
    assert tx["time_padded"] is True


def test_dual_currency_import_keeps_both_sides_without_summing_or_reformatting() -> None:
    bank = record(
        "r1",
        source="icbc_fx",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
        occurred_at="2026-10-01T09:30:00",
        time_precision="second",
        direction="out",
    )
    decision = import_decision(
        tx=transaction(
            amount_from="r1.amount",
            foreign_from="r1.actual_amount",
            source={"id": "101"},
            destination={"id": "201"},
        )
    )
    _, txs = single_import(bank, decision=decision)
    tx = txs[0]
    assert tx["amount"] == "10.00"
    assert tx["currency_code"] == "USD"
    assert tx["foreign_amount"] == "72.00"
    assert tx["foreign_currency_code"] == "CNY"


def test_actual_takes_priority_over_same_currency_original_amount() -> None:
    row = record("r1", amount="10.00", currency="USD", actual_amount="10.00", actual_currency="USD")
    decision = import_decision(tx=transaction(amount_from="r1.actual_amount", foreign_from=""))
    _, txs = single_import(row, decision=decision)
    assert txs[0]["amount"] == "10.00"
    assert txs[0]["currency_code"] == "USD"
    assert txs[0]["foreign_amount"] == ""

    row2 = record(
        "r1", amount="31.00", currency="CNY", actual_amount="30.00", actual_currency="CNY"
    )
    expect_problem(
        lambda: single_import(
            row2,
            decision=import_decision(tx=transaction(amount_from="r1.amount")),
        ),
        5,
        code="amount_basis_conflict",
        field="amount",
    )


def test_actual_priority_on_same_event_corroboration() -> None:
    primary = bank_record("r1", amount="30.00", occurred_at="2026-10-01T09:30:00")
    corroborator = record(
        "r2",
        amount="31.00",
        currency="CNY",
        actual_amount="30.00",
        actual_currency="CNY",
        direction="out",
        occurred_at="2026-10-01",
        time_precision="day",
    )
    decision = import_decision(
        members={"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.actual_amount"),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve([primary, corroborator], [decision], ledger(check))
    assert len(txs) == 1
    assert txs[0]["amount"] == "30.00"


def test_new_counterparty_shape_passes_through_without_renaming() -> None:
    decision = import_decision(
        tx=transaction(
            source={"id": "101"},
            destination={"name": "示例新商户", "type": "expense"},
        )
    )
    _, txs = single_import(record("r1"), decision=decision)
    assert txs[0]["source"] == {"id": "101"}
    assert txs[0]["destination"] == {"name": "示例新商户", "type": "expense"}


def test_deposit_and_transfer_valid_directions() -> None:
    income = record("r1", direction="in", amount="50.00", currency="CNY")
    deposit = import_decision(
        tx=transaction(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r1.amount",
        )
    )
    _, txs = single_import(income, decision=deposit)
    assert txs[0]["type"] == "deposit"
    assert txs[0]["amount"] == "50.00"
    assert txs[0]["source"] == {"id": "301"}
    assert txs[0]["destination"] == {"id": "101"}

    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    in_leg = record("r2", direction="in", amount="25.00", currency="CNY")
    transfer = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
        ),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve([out_leg, in_leg], [transfer], ledger(check))
    assert txs[0]["type"] == "transfer"
    assert txs[0]["amount"] == "25.00"
    assert txs[0]["currency_code"] == "CNY"


def test_same_currency_transfer_both_legs_equal_and_opposite() -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    in_leg = record("r2", direction="in", amount="25.00", currency="CNY")
    transfer = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(type="transfer", source={"id": "101"}, destination={"id": "102"}),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve([out_leg, in_leg], [transfer], ledger(check))
    assert txs[0]["record_ids"] == ["syn-record-r1", "syn-record-r2"]
    assert txs[0]["foreign_amount"] == ""


@pytest.mark.parametrize(
    "in_amount, expected_exit, expected_code",
    [
        pytest.param("24.99", 5, "transfer_side_amount_conflict", id="amount"),
        pytest.param("25.00", 5, "transfer_side_direction_conflict", id="out-not-in"),
        pytest.param("25.00", 6, "transfer_side_direction_unproven", id="unknown-direction"),
    ],
)
def test_transfer_other_leg_must_be_opposite_equal_side(
    in_amount: str, expected_exit: int, expected_code: str
) -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    direction = "in"
    if expected_code == "transfer_side_direction_conflict":
        direction = "out"
    elif expected_code == "transfer_side_direction_unproven":
        direction = "unknown"
    in_leg = record("r2", direction=direction, amount=in_amount, currency="CNY")
    transfer = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(type="transfer", source={"id": "101"}, destination={"id": "102"}),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([out_leg, in_leg], [transfer], ledger(check)),
        expected_exit,
        code=expected_code,
        field="direction" if "direction" in expected_code else "amount",
    )


def test_transfer_single_leg_and_dual_currency_transfer() -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    single = import_decision(
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
        )
    )
    _, txs = single_import(out_leg, decision=single)
    assert txs[0]["type"] == "transfer"
    assert len(txs) == 1

    out_usd = record("r1", direction="out", amount="10.00", currency="USD")
    in_cny = record("r2", direction="in", amount="72.00", currency="CNY")
    dual = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r2.amount",
        ),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve([out_usd, in_cny], [dual], ledger(check))
    tx = txs[0]
    assert tx["amount"] == "10.00"
    assert tx["currency_code"] == "USD"
    assert tx["foreign_amount"] == "72.00"
    assert tx["foreign_currency_code"] == "CNY"


def test_transfer_with_second_currency_requires_declared_foreign_side() -> None:
    out_usd = record("r1", direction="out", amount="10.00", currency="USD")
    in_cny = record("r2", direction="in", amount="72.00", currency="CNY")
    transfer = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
        ),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([out_usd, in_cny], [transfer], ledger(check)),
        6,
        code="transfer_side_currency_undeclared",
        field="foreign_from",
    )


def test_transfer_other_leg_and_context_rules() -> None:
    out_leg = record("r1", direction="out", amount="25.00", currency="CNY")
    same = record("r2", direction="out", amount="25.00", currency="CNY")
    transfer = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(type="transfer", source={"id": "101"}, destination={"id": "102"}),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([out_leg, same], [transfer], ledger(check)),
        5,
        code="transfer_side_direction_conflict",
        field="direction",
    )

    withdrawal = import_decision(
        members={"r1": "primary", "r2": "other_leg"},
        tx=transaction(),
    )
    expect_problem(
        lambda: resolve(
            [out_leg, record("r2", direction="in", amount="25.00")], [withdrawal], ledger(check)
        ),
        5,
        code="other_leg_not_transfer",
        field="members",
    )

    context_with_money = import_decision(
        members={"r1": "primary", "r2": "context"},
        tx=transaction(),
    )
    check2 = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve(
            [out_leg, record("r2", amount="1.00", currency="CNY", direction="neutral")],
            [context_with_money],
            ledger(check2),
        ),
        5,
        code="context_has_amount",
        field="members",
    )

    context_zero = import_decision(
        members={"r1": "primary", "r2": "context"},
        tx=transaction(),
    )
    check3 = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve(
        [out_leg, record("r2", amount="0.00", currency="CNY", direction="neutral")],
        [context_zero],
        ledger(check3),
    )
    assert len(txs) == 1


def test_reject_unproven_neutral_or_unknown_primary_direction() -> None:
    for direction in ("neutral", "unknown", ""):
        row = record("r1", direction=direction, amount="30.00", currency="CNY")
        expect_problem(
            lambda row=row: single_import(row),
            6,
            code="direction_unproven",
            field="direction",
        )


def test_reject_direction_conflicting_with_transaction_type() -> None:
    for tx_type, row in (
        ("withdrawal", record("r1", direction="in")),
        ("deposit", record("r1", direction="out")),
        ("transfer", record("r1", direction="in")),
    ):
        decision = import_decision(tx=transaction(type=tx_type))
        check = check_not_found("d1", ["syn-record-r1"])
        expect_problem(
            lambda decision=decision, row=row, check=check: resolve(
                [row], [decision], ledger(check)
            ),
            5,
            code="direction_conflict",
            field="direction",
        )


def test_same_event_direction_and_amount_conflicts_are_rejected() -> None:
    primary = record("r1", direction="out", amount="30.00", currency="CNY")
    opposite = record("r2", direction="in", amount="30.00", currency="CNY")
    decision = import_decision(
        members={"r1": "primary", "r2": "same_event"},
        tx=transaction(),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, opposite], [decision], ledger(check)),
        5,
        code="same_event_direction_conflict",
        field="direction",
    )

    mismatch = record("r2", direction="out", amount="30.01", currency="CNY")
    check2 = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, mismatch], [decision], ledger(check2)),
        5,
        code="same_event_amount_conflict",
        field="amount",
    )

    no_shared_currency = record("r2", direction="out", amount="30.00", currency="USD")
    check3 = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, no_shared_currency], [decision], ledger(check3)),
        6,
        code="same_event_amount_unproven",
        field="amount",
    )


# ---------------------------------------------------------------------------
# Evidence/reference integrity
# ---------------------------------------------------------------------------


def test_reject_unknown_decision_keys_and_wrong_types() -> None:
    expect_problem(
        lambda: single_import(decision=import_decision(approved=True)),
        5,
        code="unknown_field",
        field="decision",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(reason_code=7)),  # type: ignore[arg-type]
        5,
        code="invalid_type",
        field="reason_code",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(members=["r1"])),  # type: ignore[arg-type]
        5,
        code="invalid_type",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(members={"r1": "other"})),
        5,
        code="invalid_member_role",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(members={})),
        5,
        code="missing_field",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(members={"r1": "primary", "r2": "primary"})),
        5,
        code="invalid_members",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(members={"r1": "same_event"})),
        5,
        code="invalid_members",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(decision_id="../d1")),
        5,
        code="invalid_decision_id",
        field="decision_id",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(action="update")),
        5,
        code="invalid_action",
        field="action",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(reason="")),
        5,
        code="missing_field",
        field="reason",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(reason_code="other")),
        5,
        code="invalid_reason_code",
        field="reason_code",
    )


def test_reject_unknown_transaction_keys_and_bad_account_shapes() -> None:
    expect_problem(
        lambda: single_import(decision=import_decision(tx=transaction(surprise="x"))),
        5,
        code="unknown_field",
        field="transaction",
    )
    bad_txs = [
        transaction(source={"id": 101}),
        transaction(source={"id": "101", "type": "asset"}),
        transaction(source={"name": "Synthetic", "type": "expense", "id": "101"}),
        transaction(source={"name": "Synthetic", "type": "asset"}),
        transaction(source={"name": "", "type": "expense"}),
        transaction(source={"name": "Synthetic", "type": "wizard"}),
        transaction(category_id=301),
        transaction(budget_id=401),
        transaction(tags="not-a-list"),
        transaction(tags=["x", "x"]),
        transaction(tags=[""]),
        transaction(tags=[" x"]),
        transaction(tags=["a,b"]),
        transaction(description=""),
        transaction(description="line1\nline2"),
        transaction(notes=5),
    ]
    for tx in bad_txs:
        expect_problem(
            lambda tx=tx: single_import(decision=import_decision(tx=tx)),
            5,
        )


def test_reject_bad_references_and_coverage() -> None:
    expect_problem(
        lambda: single_import(
            decision=import_decision(anchor="r9"), check=check_not_found("d1", ["syn-record-r1"])
        ),
        5,
        code="unknown_record_ref",
        field="anchor",
    )
    unknown_member = import_decision(
        members={"r1": "primary", "r9": "same_event"},
        anchor="r1",
    )
    expect_problem(
        lambda: resolve(
            [record("r1")], [unknown_member], ledger(check_not_found("d1", ["syn-record-r1"]))
        ),
        5,
        code="unknown_record_ref",
        field="members",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(tx=transaction(amount_from="r9.amount"))),
        5,
        code="unknown_record_ref",
        field="amount_from",
    )
    expect_problem(
        lambda: single_import(decision=import_decision(tx=transaction(date_from="r1.booked_at"))),
        6,
        code="date_basis_unsupported",
        field="date_from",
    )
    primary_other = import_decision(
        members={"r1": "same_event", "r2": "primary"},
        tx=transaction(amount_from="r1.amount"),
    )
    recs = [record("r1"), record("r2")]
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve(recs, [primary_other], ledger(check)),
        5,
        code="amount_source_not_primary",
        field="amount_from",
    )
    expect_problem(
        lambda: resolve([record("r1")], [], ledger()),
        5,
        code="uncovered_record",
        field="members",
    )
    recs2 = [record("r1"), record("r2")]
    dec = import_decision(members={"r1": "primary"}, tx=transaction())
    check2 = check_not_found("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve(recs2, [dec], ledger(check2)),
        5,
        code="uncovered_record",
    )
    check3 = check_not_found("d1", ["syn-record-r2"])
    expect_problem(
        lambda: resolve([record("r1")], [dec], ledger(check3)),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )


def test_reject_duplicate_claims_and_duplicate_decision_ids() -> None:
    d1 = import_decision("d1", {"r1": "primary"}, tx=transaction())
    d2 = existing_decision("d2", {"r1": "primary"})
    check = check_not_found("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve(
            [record("r1")], [d1, d2], ledger(check, check_matched("d2", ["syn-record-r1"]))
        ),
        5,
        code="duplicate_claim",
        field="members",
    )
    d2 = import_decision("d1", {"r2": "primary"}, tx=transaction(amount_from="r2.amount"))
    check1 = check_not_found("d1", ["syn-record-r1"])
    check2 = check_not_found("d1", ["syn-record-r2"])
    expect_problem(
        lambda: resolve([record("r1"), record("r2")], [d1, d2], ledger(check1)),
        5,
        code="duplicate_decision_id",
        field="decision_id",
    )
    assert check2["decision_id"] == "d1"


# ---------------------------------------------------------------------------
# Date and time representability
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, expected_code",
    [
        pytest.param({"occurred_at": "2026-10-01"}, 6, id="day-with-second"),
        pytest.param(
            {"occurred_at": "2026-10-01T09:30:00", "time_precision": "day"}, 6, id="second-with-day"
        ),
        pytest.param(
            {"occurred_at": "2026-10-01T09:30:00", "time_precision": "unknown"}, 6, id="unknown"
        ),
        pytest.param(
            {"occurred_at": "2026-10-01T09:30:00", "time_precision": "minute"}, 6, id="minute"
        ),
        pytest.param(
            {"occurred_at": "2026-10-01T09:30:00", "time_precision": "subsecond"}, 6, id="subsecond"
        ),
        pytest.param({"occurred_at": "2026-02-30", "time_precision": "day"}, 6, id="invalid-day"),
        pytest.param({"occurred_at": "2026-10-01T24:00:00"}, 6, id="invalid-second"),
        pytest.param({"occurred_at": ""}, 6, id="missing"),
        pytest.param({"timezone": ""}, 6, id="missing-zone"),
        pytest.param({"timezone": "UTC"}, 6, id="unsupported-zone"),
        pytest.param({"occurred_at": "1983-12-31T23:59:59"}, 6, id="too-old"),
    ],
)
def test_time_precision_timezone_and_calendar_failures(
    fields: dict[str, str], expected_code: int
) -> None:
    row = record("r1")
    row.update(fields)
    expect_problem(lambda: single_import(row), expected_code)


def test_book_date_is_bounded_and_formatted() -> None:
    row = record(
        "r1",
        booked_at="2038-01-16",
        book_precision="day",
        occurred_at="2038-01-15T10:00:00",
        time_precision="second",
    )
    decision = import_decision(tx=transaction(book_from="r1.booked_at"))
    _, txs = single_import(row, decision=decision)
    assert txs[0]["book_date"] == "2038-01-16 00:00:00"

    too_late = record("r1", booked_at="2038-01-17", book_precision="day")
    expect_problem(
        lambda: single_import(too_late, decision=decision),
        6,
        code="date_out_of_range",
        field="booked_at",
    )
    too_early = record("r1", booked_at="1983-12-31", book_precision="day")
    expect_problem(
        lambda: single_import(too_early, decision=decision),
        6,
        code="date_out_of_range",
        field="booked_at",
    )


# ---------------------------------------------------------------------------
# Amount parsing and evidence pair integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, code",
    [
        (
            {"amount": "30.00", "actual_amount": "1.00", "actual_currency": ""},
            "evidence_amount_pair_incomplete",
        ),
        ({"actual_amount": "", "actual_currency": "CNY"}, "evidence_amount_pair_incomplete"),
        ({"amount": "-30.00"}, "evidence_amount_invalid"),
        ({"amount": "3e1"}, "evidence_amount_invalid"),
        ({"amount": "NaN"}, "evidence_amount_invalid"),
        ({"amount": "Infinity"}, "evidence_amount_invalid"),
        ({"amount": "30,00"}, "evidence_amount_invalid"),
        ({"amount": "30.00", "currency": "cny"}, "evidence_currency_invalid"),
        ({"foreign_amount": "1.00", "foreign_currency": ""}, "evidence_amount_pair_incomplete"),
    ],
)
def test_evidence_amount_and_currency_pairs_must_be_complete(
    fields: dict[str, str], code: str
) -> None:
    row = record("r1")
    row.update(fields)
    expect_problem(lambda: single_import(row), 6, code=code)


def test_zero_and_missing_import_amount_are_not_silently_imported() -> None:
    zero = record("r1", amount="0.00", currency="CNY", direction="neutral")
    expect_problem(lambda: single_import(zero), 6, code="direction_unproven")
    zero_out = record("r1", amount="0.00", currency="CNY", direction="out")
    expect_problem(lambda: single_import(zero_out), 6, code="amount_not_positive", field="amount")
    missing = record("r1", amount="", currency="")
    expect_problem(lambda: single_import(missing), 6, code="amount_unproven", field="amount_from")


def test_foreign_from_rules() -> None:
    row = record(
        "r1", amount="10.00", currency="USD", foreign_amount="10.00", foreign_currency="USD"
    )
    same_ccy = import_decision(
        tx=transaction(amount_from="r1.amount", foreign_from="r1.foreign_amount")
    )
    expect_problem(
        lambda: single_import(row, decision=same_ccy),
        5,
        code="foreign_currency_not_distinct",
        field="foreign_from",
    )
    zero_foreign = record(
        "r1", amount="10.00", currency="USD", foreign_amount="0.00", foreign_currency="CNY"
    )
    decision = import_decision(
        tx=transaction(amount_from="r1.amount", foreign_from="r1.foreign_amount")
    )
    expect_problem(
        lambda: single_import(zero_foreign, decision=decision),
        6,
        code="amount_not_positive",
        field="foreign_amount",
    )
    bad_field = import_decision(tx=transaction(amount_from="r1.amount", foreign_from="r1.currency"))
    expect_problem(
        lambda: single_import(record("r1"), decision=bad_field),
        5,
        code="invalid_source_ref",
        field="foreign_from",
    )


# ---------------------------------------------------------------------------
# Existing matches and check bindings
# ---------------------------------------------------------------------------


def test_existing_match_and_refund_link_do_not_reduce_or_rewrite_original_import() -> None:
    purchase = record(
        "r1", direction="out", amount="30.00", currency="CNY", occurred_at="2026-10-01T09:30:00"
    )
    refund = record(
        "r2",
        direction="in",
        amount="5.00",
        currency="CNY",
        occurred_at="2026-10-02T10:00:00",
        status_raw="退款成功",
    )
    import_dec = import_decision(
        "d1",
        {"r1": "primary"},
        tx=transaction(amount_from="r1.amount"),
    )
    existing = existing_decision(
        "d2",
        {"r2": "primary"},
        group_id="501",
        journal_id="502",
        links=[{"kind": "refund_of", "target": "d1"}],
    )
    checks = (
        check_not_found("d1", ["syn-record-r1"]),
        check_matched(
            "d2",
            ["syn-record-r1", "syn-record-r2"],
            group_id="501",
            journal_id="502",
            amount="5.00",
            currency_code="CNY",
            direction="in",
        ),
    )
    # The check must bind only d2's own record IDs, never the linked target.
    bad_checks = (
        checks[0],
        check_matched(
            "d2",
            ["syn-record-r2"],
            group_id="501",
            journal_id="502",
            amount="5.00",
            currency_code="CNY",
            direction="in",
        ),
    )
    rows, txs = resolve([purchase, refund], [import_dec, existing], ledger(*bad_checks))
    assert len(txs) == 1
    assert txs[0]["amount"] == "30.00"
    assert txs[0]["currency_code"] == "CNY"
    assert "r2" not in txs[0]["record_ids"]
    assert rows[0]["member_role"] == "primary"
    existing_row = row_by_ref(rows, "r2")
    assert existing_row["existing_group_id"] == "501"
    assert existing_row["existing_journal_id"] == "502"
    assert existing_row["links_json"] == '[{"kind":"refund_of","target":"d1"}]'
    assert existing_row["validation_state"] == "existing"
    assert existing_row["transaction_ref"] == ""
    assert existing_row["external_id"] == ""


def test_existing_allows_omitted_journal_id_but_binds_check_journal() -> None:
    row = record("r1", direction="out", amount="30.00", currency="CNY")
    decision = existing_decision("d1", journal_id=None)
    check = check_matched("d1", ["syn-record-r1"], journal_id="777")
    rows, txs = resolve([row], [decision], ledger(check))
    assert txs == []
    assert rows[0]["existing_group_id"] == "501"
    assert rows[0]["existing_journal_id"] == "777"
    assert rows[0]["decision_id"] == "d1"
    assert rows[0]["member_role"] == "primary"
    assert rows[0]["validation_state"] == "existing"


def test_existing_match_requires_check_and_evidence_agreement() -> None:
    row = record("r1", direction="out", amount="30.00", currency="CNY")
    decision = existing_decision("d1")

    expect_problem(
        lambda: resolve([row], [decision], ledger()),
        5,
        code="missing_check",
        field="checks",
    )
    expect_problem(
        lambda: resolve([row], [decision], ledger(check_not_found("d1", ["syn-record-r1"]))),
        5,
        code="check_result_mismatch",
        field="result",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], direction="in"))
        ),
        5,
        code="existing_direction_mismatch",
        field="direction",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], amount="30.01"))
        ),
        5,
        code="existing_amount_mismatch",
        field="amount",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], currency_code="USD"))
        ),
        6,
        code="existing_amount_unproven",
        field="currency_code",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], group_id="999"))
        ),
        5,
        code="check_group_mismatch",
        field="existing_group_id",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], journal_id="999"))
        ),
        5,
        code="check_journal_mismatch",
        field="existing_journal_id",
    )
    expect_problem(
        lambda: resolve([row], [decision], ledger(check_matched("d1", ["syn-record-other"]))),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1", "syn-record-extra"]))
        ),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )


def test_existing_same_event_corroboration_and_other_leg_rejection() -> None:
    primary = record("r1", direction="out", amount="30.00", currency="CNY")
    corroborator = record("r2", direction="neutral", amount="30.00", currency="CNY")
    existing = existing_decision("d1", {"r1": "primary", "r2": "same_event"})
    check = check_matched("d1", ["syn-record-r1", "syn-record-r2"], amount="30.00", direction="out")
    rows, txs = resolve([primary, corroborator], [existing], ledger(check))
    assert txs == []
    assert row_by_ref(rows, "r1")["existing_group_id"] == "501"
    assert row_by_ref(rows, "r2")["existing_group_id"] == ""
    assert row_by_ref(rows, "r2")["links_json"] == "[]"

    other_leg = existing_decision("d1", {"r1": "primary", "r2": "other_leg"})
    other = record("r2", direction="in", amount="30.00", currency="CNY")
    expect_problem(
        lambda: resolve([primary, other], [other_leg], ledger(check)),
        5,
        code="other_leg_not_transfer",
        field="members",
    )


def test_existing_neutral_primary_is_pending_not_existing() -> None:
    row = record("r1", direction="neutral", amount="30.00", currency="CNY")
    decision = existing_decision("d1")
    check = check_matched("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve([row], [decision], ledger(check)),
        6,
        code="direction_unproven",
        field="direction",
    )


def test_import_check_must_be_not_found_and_checks_are_strict() -> None:
    row = record("r1")
    decision = import_decision()
    expect_problem(
        lambda: resolve([row], [decision], ledger(check_matched("d1", ["syn-record-r1"]))),
        5,
        code="check_result_mismatch",
        field="result",
    )
    expect_problem(
        lambda: resolve([row], [decision], ledger()),
        5,
        code="missing_check",
        field="checks",
    )
    expect_problem(
        lambda: resolve(
            [row],
            [decision],
            ledger(
                check_not_found("d1", ["syn-record-r1"]), check_not_found("d1", ["syn-record-r1"])
            ),
        ),
        5,
        code="duplicate_check",
        field="checks",
    )
    expect_problem(
        lambda: resolve(
            [row],
            [decision],
            ledger(
                check_not_found("d1", ["syn-record-r1"]), check_not_found("d9", ["syn-record-r1"])
            ),
        ),
        5,
        code="unbound_check",
        field="decision_id",
    )
    expect_problem(
        lambda: resolve(
            [row],
            [decision],
            ledger(check_not_found("d1", ["syn-record-r1"], checked_at="2026-12-21T12:00:00")),
        ),
        5,
        code="invalid_check",
        field="checked_at",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_not_found("d1", ["syn-record-r1"], scope=""))
        ),
        5,
        code="invalid_check",
        field="scope",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_not_found("d1", ["syn-record-r1"], extra=1))
        ),
        5,
        code="invalid_check",
        field="checks",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_not_found("d1", ["syn-record-r1"], result="unchecked"))
        ),
        5,
        code="invalid_check",
        field="result",
    )
    expect_problem(
        lambda: resolve([row], [decision], ledger(check_not_found("d1", "syn-record-r1"))),
        5,
        code="invalid_check",
        field="record_ids",
    )
    expect_problem(
        lambda: resolve(
            [row], [decision], ledger(check_matched("d1", ["syn-record-r1"], group_id=501))
        ),
        5,
        code="invalid_check",
        field="group_id",
    )


def test_existing_and_import_check_result_and_ids_must_be_paired() -> None:
    row = record("r1")
    existing = existing_decision("d1")
    expect_problem(
        lambda: resolve([row], [existing], ledger(check_not_found("d1", ["syn-record-r1"]))),
        5,
        code="check_result_mismatch",
        field="result",
    )
    import_dec = import_decision("d1")
    expect_problem(
        lambda: resolve([row], [import_dec], ledger(check_matched("d1", ["syn-record-r1"]))),
        5,
        code="check_result_mismatch",
        field="result",
    )
    dup_ids = check_matched("d1", ["syn-record-r1", "syn-record-r1"])
    expect_problem(
        lambda: resolve([row], [existing], ledger(dup_ids)),
        5,
        code="invalid_check",
        field="record_ids",
    )


# ---------------------------------------------------------------------------
# Exclusions: no movement and duplicate evidence
# ---------------------------------------------------------------------------


def test_zero_amount_no_movement_exclusion_is_projected_without_import() -> None:
    row = record("r1", amount="0.00", currency="CNY", direction="neutral", status_raw="交易成功")
    decision = exclude_decision(
        "d1",
        {"r1": "primary"},
        reason_code="no_movement",
        reason="explicit zero amount",
    )
    rows, txs = resolve([row], [decision], ledger())
    assert txs == []
    assert rows[0]["decision_id"] == "d1"
    assert rows[0]["action"] == "exclude"
    assert rows[0]["member_role"] == "primary"
    assert rows[0]["anchor_ref"] == ""
    assert rows[0]["transaction_ref"] == ""
    assert rows[0]["external_id"] == ""
    assert rows[0]["existing_group_id"] == ""
    assert rows[0]["existing_journal_id"] == ""
    assert rows[0]["links_json"] == "[]"
    assert rows[0]["reason_code"] == "no_movement"
    assert rows[0]["validation_state"] == "excluded"
    assert rows[0]["record_id"] == "syn-record-r1"
    assert row["amount"] == "0.00"


@pytest.mark.parametrize("status", ["交易关闭", "已撤销"])
def test_explicit_closed_or_cancelled_nonzero_status_can_be_excluded_only_without_out_evidence(
    status: str,
) -> None:
    row = record("r1", amount="30.00", currency="CNY", direction="neutral", status_raw=status)
    decision = exclude_decision("d1", reason_code="no_movement", reason="explicit closed status")
    rows, txs = resolve([row], [decision], ledger())
    assert txs == []
    assert rows[0]["validation_state"] == "excluded"

    unsafe = record("r1", amount="30.00", currency="CNY", direction="out", status_raw=status)
    expect_problem(
        lambda: resolve([unsafe], [decision], ledger()),
        5,
        code="exclude_not_proven",
        field="reason_code",
    )


def test_no_movement_requires_zero_or_exact_closed_status() -> None:
    decision = exclude_decision(
        "d1", reason_code="no_movement", reason="unsupported no-movement claim"
    )
    cases = [
        record("r1", amount="30.00", currency="CNY", direction="neutral", status_raw="退款成功"),
        record(
            "r1", amount="30.00", currency="CNY", direction="neutral", status_raw="交易关闭但已扣款"
        ),
        record("r1", amount="", currency="", direction="neutral", status_raw=""),
        record("r1", direction="neutral"),
        record(
            "r1",
            amount="",
            currency="",
            direction="out",
            status_raw="交易成功",
        ),
        record(
            "r1",
            amount="0.00",
            currency="CNY",
            actual_amount="0.01",
            actual_currency="CNY",
            direction="out",
            status_raw="交易成功",
        ),
    ]
    for row in cases:
        expect_problem(
            lambda row=row: resolve([row], [decision], ledger()), 5, code="exclude_not_proven"
        )

    closed_unknown_amount = record(
        "r1", amount="", currency="", direction="neutral", status_raw="交易关闭"
    )
    rows, txs = resolve([closed_unknown_amount], [decision], ledger())
    assert txs == []
    assert rows[0]["action"] == "exclude"

    redundant = exclude_decision("d1", reason_code="no_movement", duplicate_of="d9")
    expect_problem(
        lambda: resolve([record("r1", amount="0.00", direction="neutral")], [redundant], ledger()),
        5,
        code="invalid_duplicate_of",
        field="duplicate_of",
    )


def test_duplicate_evidence_exclusion_targets_import_without_touching_amount() -> None:
    primary = record(
        "r1", direction="out", amount="30.00", currency="CNY", occurred_at="2026-10-01T09:30:00"
    )
    duplicate = record(
        "r2",
        direction="out",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01",
        time_precision="day",
    )
    import_dec = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    exclude = exclude_decision(
        "d2",
        {"r2": "primary"},
        reason_code="duplicate_evidence",
        reason="same purchase already represented",
        duplicate_of="d1",
    )
    checks = (check_not_found("d1", ["syn-record-r1"]),)
    rows, txs = resolve([primary, duplicate], [import_dec, exclude], ledger(*checks))
    assert len(txs) == 1
    assert txs[0]["amount"] == "30.00"
    assert txs[0]["record_ids"] == ["syn-record-r1"]
    excluded_row = row_by_ref(rows, "r2")
    assert excluded_row["decision_id"] == "d2"
    assert excluded_row["action"] == "exclude"
    assert excluded_row["validation_state"] == "excluded"
    assert excluded_row["links_json"] == '[{"kind":"duplicate_of","target":"d1"}]'
    assert excluded_row["external_id"] == ""


def test_duplicate_evidence_requires_explicit_matching_amount_currency_direction_and_time() -> None:
    target = record(
        "r1", direction="out", amount="30.00", currency="CNY", occurred_at="2026-10-01T09:30:00"
    )
    cases = [
        record("r2", direction="out", amount="30.01", currency="CNY", occurred_at="2026-10-01"),
        record("r2", direction="out", amount="30.00", currency="USD", occurred_at="2026-10-01"),
        record("r2", direction="in", amount="30.00", currency="CNY", occurred_at="2026-10-01"),
        record("r2", direction="neutral", amount="30.00", currency="CNY", occurred_at="2026-10-01"),
        record("r2", direction="out", amount="30.00", currency="CNY", occurred_at="2026-10-02"),
        record("r2", amount="", currency="", direction="out"),
    ]
    for duplicate in cases:
        import_dec = import_decision(
            "d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount")
        )
        exclude = exclude_decision(
            "d2",
            {"r2": "primary"},
            reason_code="duplicate_evidence",
            duplicate_of="d1",
        )
        check = check_not_found("d1", ["syn-record-r1"])
        expect_problem(
            lambda duplicate=duplicate, import_dec=import_dec, exclude=exclude, check=check: (
                resolve([target, duplicate], [import_dec, exclude], ledger(check))
            ),
            5,
        )


def test_duplicate_evidence_must_target_resolved_import_or_existing() -> None:
    r1 = record("r1", direction="out", amount="30.00")
    r2 = record("r2", direction="out", amount="30.00")

    exclude_only = exclude_decision(
        "d2", {"r2": "primary"}, reason_code="duplicate_evidence", duplicate_of="d9"
    )
    expect_problem(
        lambda: resolve(
            [r1, r2], [exclude_decision("d1", {"r1": "primary"}), exclude_only], ledger()
        ),
        5,
        code="invalid_duplicate_of",
        field="duplicate_of",
    )

    pending = pending_decision("d1", {"r1": "primary"})
    expect_problem(
        lambda: resolve([r1, r2], [pending, exclude_only], ledger()),
        5,
        code="invalid_duplicate_of",
        field="duplicate_of",
    )

    self_ref = exclude_decision(
        "d1", {"r1": "primary"}, reason_code="duplicate_evidence", duplicate_of="d1"
    )
    expect_problem(
        lambda: resolve([r1], [self_ref], ledger()),
        5,
        code="invalid_duplicate_of",
        field="duplicate_of",
    )


def test_duplicate_evidence_can_target_existing_match() -> None:
    row = record("r1", direction="out", amount="30.00", currency="CNY")
    dup = record("r2", direction="out", amount="30.00", currency="CNY")
    existing = existing_decision("d1", {"r1": "primary"})
    exclude = exclude_decision(
        "d2", {"r2": "primary"}, reason_code="duplicate_evidence", duplicate_of="d1"
    )
    check = check_matched("d1", ["syn-record-r1"])
    rows, txs = resolve([row, dup], [existing, exclude], ledger(check))
    assert txs == []
    assert row_by_ref(rows, "r2")["links_json"] == '[{"kind":"duplicate_of","target":"d1"}]'


def test_exclude_rejects_unknown_extra_fields_and_other_reason_codes() -> None:
    zero = record("r1", amount="0.00", direction="neutral")
    expect_problem(
        lambda: resolve([zero], [exclude_decision("d1", reason_code="other")], ledger()),
        5,
        code="invalid_reason_code",
        field="reason_code",
    )
    expect_problem(
        lambda: resolve([zero], [exclude_decision("d1", approved=True)], ledger()),
        5,
        code="unknown_field",
    )
    expect_problem(
        lambda: resolve(
            [zero],
            [
                exclude_decision(
                    "d1",
                    reason_code="no_movement",
                    links=[{"kind": "cancellation_of", "target": "d2"}],
                )
            ],
            ledger(),
        ),
        5,
        code="unknown_field",
    )
    no_dup = exclude_decision("d1", reason_code="duplicate_evidence")
    expect_problem(
        lambda: resolve([zero], [no_dup], ledger()),
        5,
        code="missing_field",
        field="duplicate_of",
    )


# ---------------------------------------------------------------------------
# Links, cycles and pending
# ---------------------------------------------------------------------------


def test_links_validate_targets_shape_cycles_and_refund_direction() -> None:
    r1 = record("r1", direction="out", amount="30.00", currency="CNY")
    r2 = record("r2", direction="in", amount="5.00", currency="CNY")
    import_dec = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    refund = existing_decision(
        "d2",
        {"r2": "primary"},
        group_id="501",
        journal_id="502",
        links=[{"kind": "refund_of", "target": "d1"}],
    )
    checks = (
        check_not_found("d1", ["syn-record-r1"]),
        check_matched("d2", ["syn-record-r2"], amount="5.00", direction="in"),
    )
    rows, txs = resolve([r1, r2], [import_dec, refund], ledger(*checks))
    assert len(txs) == 1
    assert row_by_ref(rows, "r2")["links_json"] == '[{"kind":"refund_of","target":"d1"}]'

    bad_kind = existing_decision(
        "d2", {"r2": "primary"}, links=[{"kind": "free_text", "target": "d1"}]
    )
    expect_problem(
        lambda: resolve([r1, r2], [import_dec, bad_kind], ledger(*checks)),
        5,
        code="invalid_links",
        field="links",
    )
    bad_shape = existing_decision(
        "d2", {"r2": "primary"}, links=[{"kind": "refund_of", "target": "d1", "x": 1}]
    )
    expect_problem(
        lambda: resolve([r1, r2], [import_dec, bad_shape], ledger(*checks)),
        5,
        code="invalid_links",
        field="links",
    )
    missing_target = existing_decision(
        "d2", {"r2": "primary"}, links=[{"kind": "refund_of", "target": "d9"}]
    )
    expect_problem(
        lambda: resolve([r1, r2], [import_dec, missing_target], ledger(*checks)),
        5,
        code="link_target_invalid",
        field="links",
    )
    self_link = existing_decision(
        "d2", {"r2": "primary"}, links=[{"kind": "refund_of", "target": "d2"}]
    )
    expect_problem(
        lambda: resolve([r1, r2], [import_dec, self_link], ledger(*checks)),
        5,
        code="link_target_invalid",
        field="links",
    )
    r3 = record("r3", direction="out", amount="30.00", currency="CNY")
    target_pending = existing_decision(
        "d2", {"r2": "primary"}, links=[{"kind": "refund_of", "target": "d3"}]
    )
    pending = pending_decision("d3", {"r3": "primary"})
    expect_problem(
        lambda: resolve([r1, r2, r3], [import_dec, target_pending, pending], ledger(*checks)),
        5,
        code="link_target_invalid",
        field="links",
    )

    same_direction_existing = existing_decision(
        "d2",
        {"r2": "primary"},
        links=[{"kind": "refund_of", "target": "d1"}],
    )
    wrong = record("r2", direction="out", amount="5.00", currency="CNY")
    checks_wrong = (
        check_not_found("d1", ["syn-record-r1"]),
        check_matched("d2", ["syn-record-r2"], amount="5.00", direction="out"),
    )
    expect_problem(
        lambda: resolve([r1, wrong], [import_dec, same_direction_existing], ledger(*checks_wrong)),
        5,
        code="refund_link_direction_conflict",
        field="links",
    )


def test_link_cycle_is_rejected() -> None:
    r1 = record("r1", direction="out", amount="30.00", currency="CNY")
    r2 = record("r2", direction="in", amount="5.00", currency="CNY")
    import_dec = import_decision(
        "d1",
        {"r1": "primary"},
        tx=transaction(amount_from="r1.amount"),
        links=[{"kind": "cancellation_of", "target": "d2"}],
    )
    refund = existing_decision(
        "d2",
        {"r2": "primary"},
        links=[{"kind": "refund_of", "target": "d1"}],
    )
    checks = (
        check_not_found("d1", ["syn-record-r1"]),
        check_matched("d2", ["syn-record-r2"], amount="5.00", direction="in"),
    )
    expect_problem(
        lambda: resolve([r1, r2], [import_dec, refund], ledger(*checks)),
        5,
        code="link_cycle",
        field="links",
    )


def test_duplicate_of_and_links_cycles_are_checked_even_with_pending() -> None:
    r1 = record("r1", direction="out", amount="30.00")
    r2 = record("r2", direction="in", amount="5.00")
    r3 = record("r3", direction="out", amount="30.00")
    a = existing_decision("d1", {"r1": "primary"}, links=[{"kind": "refund_of", "target": "d2"}])
    b = existing_decision("d2", {"r2": "primary"}, links=[{"kind": "refund_of", "target": "d1"}])
    pending = pending_decision("d3", {"r3": "primary"})
    checks = (
        check_matched("d1", ["syn-record-r1"]),
        check_matched("d2", ["syn-record-r2"], amount="5.00", direction="in"),
    )
    expect_problem(
        lambda: resolve([r1, r2, r3], [a, b, pending], ledger(*checks)),
        5,
        code="link_cycle",
        field="links",
    )


def test_pending_blocks_with_exit_six_after_structural_checks_and_priority_rules() -> None:
    row = record("r1")
    pending = pending_decision("d1", {"r1": "primary"})
    expect_problem(
        lambda: resolve([row], [pending], ledger()),
        6,
        code="pending_unresolved",
        field="action",
    )
    bad_pending_code = pending_decision("d1", {"r1": "primary"}, reason_code="other")
    expect_problem(
        lambda: resolve([row], [bad_pending_code], ledger()),
        5,
        code="invalid_reason_code",
        field="reason_code",
    )
    malformed_pending = pending_decision("d1", {"r1": "primary"}, unexpected=1)
    expect_problem(
        lambda: resolve([row], [malformed_pending], ledger()),
        5,
        code="unknown_field",
    )
    # Invalid decision errors (5) take priority over pending (6).
    pending2 = pending_decision("d2", {"r9": "primary"})
    expect_problem(
        lambda: resolve([row], [pending, pending2], ledger()),
        5,
        code="unknown_record_ref",
    )
    # Pending with covered members plus an extra uncovered record is incomplete (5).
    expect_problem(
        lambda: resolve([row, record("r2")], [pending], ledger()),
        5,
        code="uncovered_record",
    )


# ---------------------------------------------------------------------------
# Stable identity, ordering and reproducibility
# ---------------------------------------------------------------------------


def test_external_id_is_namespace_and_anchor_record_driven_not_ref_or_description() -> None:
    anchor = record(
        "r1", record_id="stable-anchor-id", source_file="a.csv", occurred_at="2026-10-01T09:30:00"
    )
    decision_a = import_decision(
        "d1",
        {"r1": "primary"},
        anchor="r1",
        tx=transaction(description="First synthetic description", notes="one"),
    )
    _, txs_a = single_import(anchor, decision=decision_a)
    ext_a = txs_a[0]["external_id"]
    assert ext_a == "t2f1_" + digest(["t2f1", NAMESPACE, "stable-anchor-id"])

    renamed_ref = record(
        "r99",
        record_id="stable-anchor-id",
        source_file="other.csv",
        occurred_at="2026-10-01T09:30:00",
    )
    decision_b = import_decision(
        "different-decision",
        {"r99": "primary"},
        anchor="r99",
        tx=transaction(
            amount_from="r99.amount",
            date_from="r99.occurred_at",
            description="Other description",
            notes="two",
        ),
        reason="other synthetic reason",
    )
    check_b = check_not_found("different-decision", ["stable-anchor-id"])
    _, txs_b = resolve([renamed_ref], [decision_b], ledger(check_b))
    assert txs_b[0]["external_id"] == ext_a

    other_namespace = "synthetic-other-ledger"
    check_c = check_not_found("d1", ["stable-anchor-id"])
    _, txs_c = resolve([anchor], [decision_a], ledger(check_c, namespace=other_namespace))
    assert txs_c[0]["external_id"] == "t2f1_" + digest(
        ["t2f1", other_namespace, "stable-anchor-id"]
    )
    assert txs_c[0]["external_id"] != ext_a

    anchor_other = record("r1", record_id="another-anchor-id")
    check_d = check_not_found("d1", ["another-anchor-id"])
    _, txs_d = resolve([anchor_other], [decision_a], ledger(check_d))
    assert txs_d[0]["external_id"] == "t2f1_" + digest(["t2f1", NAMESPACE, "another-anchor-id"])
    assert txs_d[0]["external_id"] != ext_a


def test_anchor_may_differ_from_primary_and_transactions_sort_by_date_then_external_id() -> None:
    a = record("r1", record_id="record-a", occurred_at="2026-10-03T09:00:00", amount="3.00")
    b = record("r2", record_id="record-b", occurred_at="2026-10-01T09:00:00", amount="1.00")
    c = record("r3", record_id="record-c", occurred_at="2026-10-02T09:00:00", amount="2.00")
    d1 = import_decision(
        "d-z",
        {"r1": "primary", "r2": "same_event"},
        anchor="r1",
        tx=transaction(amount_from="r1.amount", date_from="r1.occurred_at"),
    )
    # r2 is same_event but has different date/amount; this must not be swallowed.
    check1 = check_not_found("d-z", ["record-a", "record-b"])
    expect_problem(lambda: resolve([a, b, c], [d1], ledger(check1)), 5)

    da = import_decision(
        "d-b",
        {"r1": "primary"},
        anchor="r1",
        tx=transaction(amount_from="r1.amount", date_from="r1.occurred_at"),
    )
    db = import_decision(
        "d-a",
        {"r2": "primary"},
        anchor="r2",
        tx=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
    )
    dc = import_decision(
        "d-c",
        {"r3": "primary"},
        anchor="r3",
        tx=transaction(amount_from="r3.amount", date_from="r3.occurred_at"),
    )
    checks = (
        check_not_found("d-b", ["record-a"]),
        check_not_found("d-a", ["record-b"]),
        check_not_found("d-c", ["record-c"]),
    )
    rows, txs = resolve([a, b, c], [da, db, dc], ledger(*checks))
    assert [tx["decision_id"] for tx in txs] == ["d-a", "d-c", "d-b"]
    assert [row["ref"] for row in rows] == ["r1", "r2", "r3"]
    assert [tx["record_ids"] for tx in txs] == [["record-b"], ["record-c"], ["record-a"]]


def test_runs_are_reproducible_across_decision_and_member_enumeration_order() -> None:
    r1 = record("r1", record_id="id-1", occurred_at="2026-10-02T10:00:00", amount="10.00")
    r2 = record(
        "r2",
        record_id="id-2",
        occurred_at="2026-10-01T10:00:00",
        amount="20.00",
        direction="in",
    )
    d1 = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    d2 = import_decision(
        "d2",
        {"r2": "primary"},
        tx=transaction(
            type="deposit",
            source={"id": "301"},
            destination={"id": "101"},
            amount_from="r2.amount",
            date_from="r2.occurred_at",
        ),
        links=[{"kind": "cancellation_of", "target": "d1"}, {"kind": "refund_of", "target": "d1"}],
    )
    checks = (
        check_not_found("d1", ["id-1"]),
        check_not_found("d2", ["id-2"]),
    )
    rows_one, txs_one = resolve([r1, r2], [d1, d2], ledger(*checks))
    # Reorder decisions; the link order is normalized in links_json.
    rows_two, txs_two = resolve([r1, r2], [d2, d1], ledger(*reversed(checks)))
    assert rows_one == rows_two
    assert txs_one == txs_two
    assert [tx["decision_id"] for tx in txs_one] == ["d2", "d1"]

    # A corroborating member with a neutral direction is retained when consistent.
    r1b = record("r1", record_id="id-1", occurred_at="2026-10-02T10:00:00", amount="10.00")
    r3 = record(
        "r3",
        record_id="id-3",
        occurred_at="2026-10-02",
        time_precision="day",
        amount="10.00",
        direction="neutral",
    )
    multi = import_decision(
        "dm",
        {"r1": "primary", "r3": "same_event"},
        tx=transaction(amount_from="r1.amount"),
    )
    check_multi = check_not_found("dm", ["id-1", "id-3"])
    rows_m, txs_m = resolve([r1b, r3], [multi], ledger(check_multi))
    assert len(txs_m) == 1
    assert txs_m[0]["amount"] == "10.00"
    assert row_by_ref(rows_m, "r3")["member_role"] == "same_event"


def test_empty_batch_or_no_import_decisions_returns_empty_transactions() -> None:
    rows, txs = resolve([], [], ledger())
    assert rows == [] and txs == []
    zero = record("r1", amount="0.00", direction="neutral")
    rows, txs = resolve([zero], [exclude_decision()], ledger())
    assert len(rows) == 1 and txs == []
    expect_problem(lambda: resolve([], [pending_decision("d1")], ledger()), 5)


def test_problem_does_not_echo_external_bad_values() -> None:
    sentinel = "SENTINEL-secret-42"
    bad = import_decision("d1", {"r1": "primary"}, tx=transaction(description=sentinel * 100))
    problem = expect_problem(lambda: single_import(decision=bad), 5)
    assert sentinel not in problem.code
    assert sentinel not in problem.ref
    assert sentinel not in problem.field
    assert sentinel not in str(problem)
    bad2 = import_decision(
        "d1", {"r1": "primary"}, tx=transaction(amount_from=f"../{sentinel}.amount")
    )
    problem2 = expect_problem(lambda: single_import(decision=bad2), 5)
    assert sentinel not in problem2.code
    assert sentinel not in problem2.ref
    assert sentinel not in problem2.field
    assert sentinel not in str(problem2)


# ---------------------------------------------------------------------------
# First-release usability follow-ups
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("direction", ["out", "in", "neutral", "unknown"])
def test_explicit_zero_no_movement_allows_out_in_labels(direction: str) -> None:
    row = record(
        "r1",
        amount="0.00",
        currency="CNY",
        direction=direction,
        status_raw="交易成功",
    )
    decision = exclude_decision(
        "d1",
        {"r1": "primary"},
        reason_code="no_movement",
        reason="explicit zero amount",
    )
    rows, txs = resolve([row], [decision], ledger())
    assert txs == []
    assert rows[0]["action"] == "exclude"
    assert rows[0]["validation_state"] == "excluded"


def test_zero_no_movement_requires_all_amount_fields_explicitly_zero() -> None:
    decision = exclude_decision(
        "d1",
        {"r1": "primary"},
        reason_code="no_movement",
        reason="explicit zero amount",
    )
    all_zero = record(
        "r1",
        amount="0.00",
        currency="CNY",
        actual_amount="0.0",
        actual_currency="CNY",
        foreign_amount="0.000",
        foreign_currency="USD",
        direction="in",
        status_raw="交易成功",
    )
    rows, txs = resolve([all_zero], [decision], ledger())
    assert txs == []
    assert rows[0]["action"] == "exclude"

    missing_amount = record(
        "r1",
        amount="",
        currency="",
        actual_amount="",
        actual_currency="",
        foreign_amount="",
        foreign_currency="",
        direction="out",
        status_raw="交易成功",
    )
    expect_problem(
        lambda: resolve([missing_amount], [decision], ledger()),
        5,
        code="exclude_not_proven",
        field="reason_code",
    )
    partial_pair = record(
        "r1",
        amount="0.00",
        currency="CNY",
        actual_amount="0.00",
        actual_currency="",
        direction="out",
        status_raw="交易成功",
    )
    expect_problem(
        lambda: resolve([partial_pair], [decision], ledger()),
        5,
        code="exclude_not_proven",
        field="reason_code",
    )


def test_nonzero_closed_record_with_explicit_direction_cannot_be_excluded() -> None:
    decision = exclude_decision(
        "d1",
        {"r1": "primary"},
        reason_code="no_movement",
        reason="closed record with explicit direction",
    )
    for direction in ("in", "out"):
        row = record(
            "r1",
            amount="30.00",
            currency="CNY",
            direction=direction,
            status_raw="交易关闭",
        )
        expect_problem(
            lambda row=row: resolve([row], [decision], ledger()),
            5,
            code="exclude_not_proven",
            field="reason_code",
        )


def test_two_existing_decisions_cannot_share_group_or_journal() -> None:
    r1 = record("r1")
    r2 = record("r2")
    same_group_d1 = existing_decision("d1", {"r1": "primary"}, group_id="501", journal_id="502")
    same_group_d2 = existing_decision("d2", {"r2": "primary"}, group_id="501", journal_id="503")
    checks = (
        check_matched("d1", ["syn-record-r1"], group_id="501", journal_id="502"),
        check_matched("d2", ["syn-record-r2"], group_id="501", journal_id="503"),
    )
    expect_problem(
        lambda: resolve([r1, r2], [same_group_d1, same_group_d2], ledger(*checks)),
        5,
        code="duplicate_existing_group",
        field="existing_group_id",
    )

    same_journal_d2 = existing_decision("d2", {"r2": "primary"}, group_id="503", journal_id="502")
    checks_same_journal = (
        check_matched("d1", ["syn-record-r1"], group_id="501", journal_id="502"),
        check_matched("d2", ["syn-record-r2"], group_id="503", journal_id="502"),
    )
    expect_problem(
        lambda: resolve([r1, r2], [same_group_d1, same_journal_d2], ledger(*checks_same_journal)),
        5,
        code="duplicate_existing_journal",
        field="existing_journal_id",
    )

    omitted_journal_d2 = existing_decision("d2", {"r2": "primary"}, group_id="503", journal_id=None)
    expect_problem(
        lambda: resolve(
            [r1, r2],
            [same_group_d1, omitted_journal_d2],
            ledger(*checks_same_journal),
        ),
        5,
        code="duplicate_existing_journal",
        field="existing_journal_id",
    )

    distinct_d2 = existing_decision("d2", {"r2": "primary"}, group_id="503", journal_id="504")
    checks_distinct = (
        check_matched("d1", ["syn-record-r1"], group_id="501", journal_id="502"),
        check_matched("d2", ["syn-record-r2"], group_id="503", journal_id="504"),
    )
    rows, txs = resolve([r1, r2], [same_group_d1, distinct_d2], ledger(*checks_distinct))
    assert txs == []
    assert [row["decision_id"] for row in rows] == ["d1", "d2"]


def test_duplicate_evidence_cannot_ignore_extra_unexplained_currency() -> None:
    target = record("r1", direction="out", amount="30.00", currency="CNY")
    duplicate = record(
        "r2",
        direction="out",
        amount="30.00",
        currency="CNY",
        actual_amount="10.00",
        actual_currency="USD",
    )
    import_dec = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    exclude = exclude_decision(
        "d2",
        {"r2": "primary"},
        reason_code="duplicate_evidence",
        reason="synthetic duplicate",
        duplicate_of="d1",
    )
    check = check_not_found("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve([target, duplicate], [import_dec, exclude], ledger(check)),
        5,
        code="duplicate_currency_undeclared",
        field="duplicate_of",
    )


def test_primary_record_with_two_currencies_requires_both_sides_explained() -> None:
    primary = record(
        "r1",
        source="icbc_fx",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
        direction="out",
    )
    one_side = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    check = check_not_found("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve([primary], [one_side], ledger(check)),
        6,
        code="primary_currency_unexplained",
        field="foreign_from",
    )

    both_sides = import_decision(
        "d1",
        {"r1": "primary"},
        tx=transaction(
            amount_from="r1.amount",
            foreign_from="r1.actual_amount",
        ),
    )
    _, txs = resolve([primary], [both_sides], ledger(check))
    assert txs[0]["amount"] == "10.00"
    assert txs[0]["currency_code"] == "USD"
    assert txs[0]["foreign_amount"] == "72.00"
    assert txs[0]["foreign_currency_code"] == "CNY"

    corroborator = record("r2", direction="out", amount="73.00", currency="CNY")
    mismatched = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount", foreign_from="r2.amount"),
    )
    check_two = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, corroborator], [mismatched], ledger(check_two)),
        6,
        code="primary_currency_unexplained",
        field="foreign_from",
    )


def test_dual_currency_withdrawal_and_transfer_foreign_from_roles() -> None:
    dual = record(
        "r1",
        source="icbc_fx",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
        direction="out",
    )
    expense = import_decision(
        "d1",
        {"r1": "primary"},
        tx=transaction(
            type="withdrawal",
            source={"id": "101"},
            destination={"id": "201"},
            amount_from="r1.actual_amount",
            foreign_from="r1.amount",
        ),
    )
    check = check_not_found("d1", ["syn-record-r1"])
    _, txs = resolve([dual], [expense], ledger(check))
    assert txs[0]["amount"] == "72.00"
    assert txs[0]["currency_code"] == "CNY"
    assert txs[0]["foreign_amount"] == "10.00"
    assert txs[0]["foreign_currency_code"] == "USD"

    transfer = import_decision(
        "d1",
        {"r1": "primary"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r1.actual_amount",
        ),
    )
    _, txs = resolve([dual], [transfer], ledger(check))
    assert txs[0]["type"] == "transfer"
    assert txs[0]["amount"] == "10.00"
    assert txs[0]["currency_code"] == "USD"
    assert txs[0]["foreign_amount"] == "72.00"
    assert txs[0]["foreign_currency_code"] == "CNY"

    primary = record("r1", direction="out", amount="72.00", currency="CNY")
    corroborator = record("r2", direction="out", amount="10.00", currency="USD")
    dual_expense = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount", foreign_from="r2.amount"),
    )
    check_two = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    _, txs = resolve([primary, corroborator], [dual_expense], ledger(check_two))
    assert txs[0]["amount"] == "72.00"
    assert txs[0]["foreign_amount"] == "10.00"
    assert txs[0]["foreign_currency_code"] == "USD"


def test_foreign_from_cannot_use_context_and_transfer_needs_other_leg_or_primary() -> None:
    primary = record("r1", direction="out", amount="10.00", currency="USD")
    context_foreign = record("r2", direction="neutral", amount="72.00", currency="CNY")
    transfer_ctx = import_decision(
        "d1",
        {"r1": "primary", "r2": "context"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r2.amount",
        ),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, context_foreign], [transfer_ctx], ledger(check)),
        5,
        code="foreign_from_invalid_role",
        field="foreign_from",
    )

    expense_ctx = import_decision(
        "d1",
        {"r1": "primary", "r2": "context"},
        tx=transaction(amount_from="r1.amount", foreign_from="r2.amount"),
    )
    expect_problem(
        lambda: resolve([primary, context_foreign], [expense_ctx], ledger(check)),
        5,
        code="foreign_from_invalid_role",
        field="foreign_from",
    )

    same_event_foreign = record("r2", direction="out", amount="72.00", currency="CNY")
    transfer_same_event = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount_from="r1.amount",
            foreign_from="r2.amount",
        ),
    )
    check_same = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, same_event_foreign], [transfer_same_event], ledger(check_same)),
        5,
        code="foreign_from_invalid_role",
        field="foreign_from",
    )


def test_resolved_t2f_business_columns_are_on_primary_import_row_only() -> None:
    r1 = record(
        "r1",
        source="icbc_fx",
        amount="10.00",
        currency="USD",
        actual_amount="72.00",
        actual_currency="CNY",
        direction="out",
        occurred_at="2026-10-01T09:30:00",
        time_precision="second",
        booked_at="2026-10-03",
        book_precision="day",
        status_raw="交易成功",
    )
    r2 = record(
        "r2",
        amount="72.00",
        currency="CNY",
        direction="out",
        occurred_at="2026-10-01T09:30:00",
        time_precision="second",
    )
    r3 = record("r3", amount="30.00", currency="CNY", direction="out")
    r4 = record(
        "r4",
        amount="0.00",
        currency="CNY",
        direction="out",
        status_raw="交易成功",
    )
    import_dec = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        anchor="r2",
        tx=transaction(
            type="withdrawal",
            source={"id": "101"},
            destination={"name": "Synthetic Shop", "type": "expense"},
            amount_from="r1.actual_amount",
            foreign_from="r1.amount",
            date_from="r1.occurred_at",
            book_from="r1.booked_at",
            description="Synthetic dual stationery",
            category_id="301",
            budget_id="401",
            tags=["tag one", "标签二"],
            notes='note, "quoted"',
        ),
    )
    existing_dec = existing_decision("d2", {"r3": "primary"}, group_id="501", journal_id="502")
    exclude_dec = exclude_decision(
        "d3",
        {"r4": "primary"},
        reason_code="no_movement",
        reason="explicit zero amount",
    )
    checks = (
        check_not_found("d1", ["syn-record-r1", "syn-record-r2"]),
        check_matched("d2", ["syn-record-r3"], group_id="501", journal_id="502"),
    )
    rows, txs = resolve(
        [r1, r2, r3, r4],
        [import_dec, existing_dec, exclude_dec],
        ledger(*checks),
    )
    expected_keys = set(RECORD_COLUMNS) | set(RESOLVED_DECISION_COLUMNS) | EXPECTED_T2F_COLUMNS
    assert all(set(row) == expected_keys for row in rows)

    primary = row_by_ref(rows, "r1")
    expected_primary = {
        "t2f_type": "withdrawal",
        "t2f_source": '{"id":"101"}',
        "t2f_destination": '{"name":"Synthetic Shop","type":"expense"}',
        "t2f_description": "Synthetic dual stationery",
        "t2f_amount": "72.00",
        "t2f_currency_code": "CNY",
        "t2f_date": "2026-10-01 09:30:00",
        "t2f_book_date": "2026-10-03 00:00:00",
        "t2f_time_padded": "true",
        "t2f_category_id": "301",
        "t2f_budget_id": "401",
        "t2f_tags": '["tag one","标签二"]',
        "t2f_notes": 'note, "quoted"',
        "t2f_foreign_amount": "10.00",
        "t2f_foreign_currency_code": "USD",
        "t2f_amount_from": "r1.actual_amount",
        "t2f_foreign_from": "r1.amount",
        "t2f_date_from": "r1.occurred_at",
        "t2f_book_from": "r1.booked_at",
    }
    assert {column: primary[column] for column in EXPECTED_T2F_COLUMNS} == expected_primary

    for ref in ("r2", "r3", "r4"):
        row = row_by_ref(rows, ref)
        assert {column: row[column] for column in EXPECTED_T2F_COLUMNS} == {
            column: "" for column in EXPECTED_T2F_COLUMNS
        }

    originals = {"r1": r1, "r2": r2, "r3": r3, "r4": r4}
    for ref, original in originals.items():
        row = row_by_ref(rows, ref)
        for column in RECORD_COLUMNS:
            assert row[column] == original[column]

    assert len(txs) == 1
    assert txs[0]["amount"] == "72.00"
    assert txs[0]["currency_code"] == "CNY"
    assert txs[0]["foreign_amount"] == "10.00"
    assert txs[0]["foreign_currency_code"] == "USD"


# ---------------------------------------------------------------------------
# Second-release strict validation follow-ups
# ---------------------------------------------------------------------------


def test_same_event_rejects_undeclared_extra_currency() -> None:
    primary = record("r1", direction="out", amount="30.00", currency="CNY")
    corroborator = record(
        "r2",
        direction="out",
        amount="30.00",
        currency="CNY",
        foreign_amount="10.00",
        foreign_currency="USD",
    )
    decision = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount"),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, corroborator], [decision], ledger(check)),
        6,
        code="same_event_currency_undeclared",
        field="amount",
    )

    declared = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount", foreign_from="r2.foreign_amount"),
    )
    _, txs = resolve([primary, corroborator], [declared], ledger(check))
    assert txs[0]["amount"] == "30.00"
    assert txs[0]["currency_code"] == "CNY"
    assert txs[0]["foreign_amount"] == "10.00"
    assert txs[0]["foreign_currency_code"] == "USD"

    existing = existing_decision("d1", {"r1": "primary", "r2": "same_event"})
    existing_check = check_matched("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve([primary, corroborator], [existing], ledger(existing_check)),
        6,
        code="same_event_currency_undeclared",
        field="amount",
    )


def test_existing_rejects_unexplained_second_currency() -> None:
    primary = record(
        "r1",
        direction="out",
        amount="30.00",
        currency="CNY",
        foreign_amount="10.00",
        foreign_currency="USD",
    )
    decision = existing_decision("d1")
    check = check_matched("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve([primary], [decision], ledger(check)),
        6,
        code="existing_currency_unexplained",
        field="currency_code",
    )


def test_duplicate_evidence_requires_dates_on_both_records() -> None:
    target = record(
        "r1",
        direction="out",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01T09:30:00",
    )
    missing_duplicate = record(
        "r2", direction="out", amount="30.00", currency="CNY", occurred_at=""
    )
    import_dec = import_decision("d1", {"r1": "primary"}, tx=transaction(amount_from="r1.amount"))
    exclude = exclude_decision(
        "d2",
        {"r2": "primary"},
        reason_code="duplicate_evidence",
        duplicate_of="d1",
    )
    import_check = check_not_found("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve([target, missing_duplicate], [import_dec, exclude], ledger(import_check)),
        5,
        code="duplicate_time_unproven",
        field="occurred_at",
    )

    target_without_date = record(
        "r1", direction="out", amount="30.00", currency="CNY", occurred_at=""
    )
    duplicate = record(
        "r2",
        direction="out",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01T09:30:00",
    )
    existing_dec = existing_decision("d1", {"r1": "primary"})
    exclude_existing = exclude_decision(
        "d2",
        {"r2": "primary"},
        reason_code="duplicate_evidence",
        duplicate_of="d1",
    )
    existing_check = check_matched("d1", ["syn-record-r1"])
    expect_problem(
        lambda: resolve(
            [target_without_date, duplicate],
            [existing_dec, exclude_existing],
            ledger(existing_check),
        ),
        5,
        code="duplicate_time_unproven",
        field="occurred_at",
    )


def test_strict_same_event_date_policy_is_opt_in_for_v2() -> None:
    primary = record(
        "r1",
        direction="out",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01T09:30:00",
    )
    different_day = record(
        "r2",
        direction="neutral",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-02T09:30:00",
    )
    decision = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount"),
    )
    check = check_not_found("d1", ["syn-record-r1", "syn-record-r2"])

    # /1 keeps accepting legitimate cross-day corroboration with unchanged output.
    rows, txs = resolve([primary, different_day], [decision], ledger(check))
    assert len(txs) == 1
    assert txs[0]["amount"] == "30.00"
    assert txs[0]["currency_code"] == "CNY"
    assert txs[0]["record_ids"] == ["syn-record-r1", "syn-record-r2"]
    assert txs[0]["external_id"] == "t2f1_" + digest(["t2f1", NAMESPACE, "syn-record-r1"])
    assert row_by_ref(rows, "r2")["member_role"] == "same_event"

    expect_problem(
        lambda: resolve_strict([primary, different_day], [decision], ledger(check)),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )

    missing_date = record("r2", direction="neutral", amount="30.00", currency="CNY", occurred_at="")
    expect_problem(
        lambda: resolve_strict([primary, missing_date], [decision], ledger(check)),
        6,
        code="same_event_date_unproven",
        field="occurred_at",
    )

    primary_without_date = record(
        "r1", direction="out", amount="30.00", currency="CNY", occurred_at=""
    )
    member_with_date = record(
        "r2",
        direction="neutral",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01T09:30:00",
    )
    decision_from_member = import_decision(
        "d1",
        {"r1": "primary", "r2": "same_event"},
        tx=transaction(amount_from="r1.amount", date_from="r2.occurred_at"),
    )
    expect_problem(
        lambda: resolve_strict(
            [primary_without_date, member_with_date],
            [decision_from_member],
            ledger(check),
        ),
        6,
        code="same_event_date_unproven",
        field="occurred_at",
    )

    same_day = record(
        "r2",
        direction="neutral",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-01",
        time_precision="day",
    )
    assert resolve([primary, same_day], [decision], ledger(check)) == resolve_strict(
        [primary, same_day], [decision], ledger(check)
    )

    existing_member = record(
        "r2",
        direction="neutral",
        amount="30.00",
        currency="CNY",
        occurred_at="2026-10-02T09:30:00",
    )
    existing = existing_decision("d1", {"r1": "primary", "r2": "same_event"})
    existing_check = check_matched("d1", ["syn-record-r1", "syn-record-r2"])
    expect_problem(
        lambda: resolve_strict([primary, existing_member], [existing], ledger(existing_check)),
        5,
        code="same_event_date_conflict",
        field="occurred_at",
    )
