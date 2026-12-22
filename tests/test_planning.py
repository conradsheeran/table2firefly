"""Synthetic contract tests for the /2 planner (``planning.py``).

All records, accounts, journals and history states are fabricated.  No real
statements, ledger snapshots or network services are used.
"""

from __future__ import annotations

from typing import Any

import pytest

from table2firefly import history as history_module
from table2firefly.models import RECORD_COLUMNS, Problem, digest
from table2firefly.planning import (
    DECISIONS_V2_SCHEMA,
    PLAN_CAUSES,
    plan,
    validate_header,
)

NS = "synthetic-v2-ledger"
CHECKED_AT = "2026-12-21T12:00:00+08:00"
SCOPE = "synthetic offline ledger snapshot"
BATCH_ID = "a" * 64
RULES_DIGEST = "b" * 64
RULE_REF = "synthetic-rules-v1"


def record(ref: str, **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": f"syn-v2-record-{ref}",
            "ref": ref,
            "file_id": "syn-v2-file-1",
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


def ledger(
    *checks: dict[str, Any],
    accounts_complete: bool = True,
    extra_accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    accounts = [
        {"id": "101", "type": "asset", "name": "Synthetic Asset A", "currency_code": "CNY"},
        {"id": "102", "type": "asset", "name": "Synthetic Asset B", "currency_code": "CNY"},
        {"id": "201", "type": "expense", "name": "Synthetic Shop", "currency_code": None},
        {"id": "301", "type": "revenue", "name": "Synthetic Employer", "currency_code": None},
    ]
    if extra_accounts:
        accounts.extend(extra_accounts)
    return {
        "schema": "t2f-ledger/2",
        "ledger_namespace": NS,
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": accounts,
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
        ],
        "categories": [
            {"id": "601", "name": "Synthetic category"},
            {"id": "602", "name": "Synthetic refunds"},
        ],
        "budgets": [{"id": "701", "name": "Synthetic budget"}],
        "checks": list(checks),
        "accounts_complete": accounts_complete,
    }


def check_not_found(decision_id: str, item_id: str, record_ids: list[str]) -> dict[str, Any]:
    return {
        "check_id": f"chk-{decision_id}-{item_id}",
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": list(record_ids),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }


def side(
    account_id: str, direction: str, amount: str, currency: str = "CNY", **extra: Any
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "account_id": account_id,
        "direction": direction,
        "amount": amount,
        "currency_code": currency,
    }
    value.update(extra)
    return value


def journal(
    journal_id: str,
    sides: list[dict[str, Any]],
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


def check_matched(
    decision_id: str,
    item_id: str,
    record_ids: list[str],
    *,
    group_id: str = "501",
    journals: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "check_id": f"chk-{decision_id}-{item_id}",
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": list(record_ids),
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "matched",
        "group_id": group_id,
        "journals": journals,
    }


def transaction(**overrides: Any) -> dict[str, Any]:
    tx: dict[str, Any] = {
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "amount_from": "r1.amount",
        "date_from": "r1.occurred_at",
        "description": "Synthetic purchase",
    }
    tx.update(overrides)
    return tx


def event(
    decision_id: str,
    members: list[str],
    items: list[dict[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "members": list(members),
        "items": items,
        "links": [],
        "links_complete": True,
        "reason": "synthetic decision",
    }
    value.update(extra)
    return value


def new_item(
    item_id: str = "i1",
    refs: list[str] | None = None,
    *,
    anchor: str | None = None,
    primary: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    refs = refs or ["r1"]
    item: dict[str, Any] = {
        "item_id": item_id,
        "kind": "new",
        "refs": list(refs),
        "primary": primary or refs[0],
        "anchor": anchor or refs[0],
        "transaction": transaction(
            amount_from=f"{primary or refs[0]}.amount",
            date_from=f"{primary or refs[0]}.occurred_at",
        ),
    }
    item.update(extra)
    return item


def empty_history() -> dict[str, Any]:
    return {
        "schema": "t2f-history-state/1",
        "ledger_namespace": NS,
        "items": {},
    }


def header(ledger_obj: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema": DECISIONS_V2_SCHEMA,
        "batch_id": BATCH_ID,
        "ledger_digest": digest(ledger_obj),
        "rules_ref": RULE_REF,
        "rules_digest": RULES_DIGEST,
    }
    value.update(overrides)
    return value


def expect_problem(fn: Any, exit_code: int, code: str | None = None) -> Problem:
    with pytest.raises(Problem) as info:
        fn()
    assert info.value.exit_code == exit_code
    if code is not None:
        assert info.value.code == code
    return info.value


# ---------------------------------------------------------------------------
# Header, basic strict plan, audit and renderer compatibility
# ---------------------------------------------------------------------------


def test_header_validation_and_basic_strict_plan() -> None:
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    hdr = header(led)
    validate_header(hdr, ledger_digest=digest(led), batch_id=BATCH_ID)
    expect_problem(
        lambda: validate_header(dict(hdr, schema="t2f-decisions/1")),
        5,
        "unsupported_decisions_schema",
    )
    expect_problem(
        lambda: validate_header(dict(hdr, rules_digest="xyz")),
        5,
        "invalid_header",
    )
    expect_problem(
        lambda: validate_header(hdr, ledger_digest="c" * 64),
        5,
        "ledger_digest_mismatch",
    )
    expect_problem(
        lambda: validate_header(hdr, batch_id="d" * 64),
        5,
        "batch_id_mismatch",
    )

    records = [record("r1")]
    ev = event("e1", ["r1"], [new_item()])
    out = plan(records, [ev], led, empty_history(), header=hdr, batch_id=BATCH_ID)
    assert out["schema"] == "t2f-plan/1"
    assert out["mode"] == "strict"
    assert out["rules_ref"] == RULE_REF
    assert out["rules_digest"] == RULES_DIGEST
    assert out["ledger_digest"] == digest(led)
    assert out["counts"] == {
        "records": 1,
        "events": 1,
        "items": 1,
        "selected_events": 1,
        "deferred_events": 0,
        "selected_items": 1,
        "deferred_items": 0,
        "transactions": 1,
    }
    expected_external = "t2f1_" + digest(["t2f1", NS, "syn-v2-record-r1"])
    assert len(out["transactions"]) == 1
    tx = out["transactions"][0]
    assert tx["external_id"] == expected_external
    assert tx["decision_id"] == "e1"
    assert tx["record_ids"] == ["syn-v2-record-r1"]
    assert tx["amount"] == "30.00"
    assert tx["currency_code"] == "CNY"
    assert tx["date"] == "2026-10-01 09:30:00"
    assert tx["identity_scope"] == "batch_only"
    assert set(tx) == {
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
    assert out["evidence"] == [
        {
            "record_id": "syn-v2-record-r1",
            "ref": "r1",
            "event_id": "e1",
            "item_id": "i1",
            "status": "selected",
            "causes": [],
            "closure_from": [],
            "readback_frozen": False,
        }
    ]
    item = out["items"][0]
    assert item["event_id"] == "e1"
    assert item["item_id"] == "i1"
    assert item["kind"] == "new"
    assert item["external_id"] == expected_external
    assert item["outputs"] == [{"external_id": expected_external, "part": ""}]
    assert item["anchor_record_id"] == "syn-v2-record-r1"
    assert item["check_id"] == "chk-e1-i1"


# ---------------------------------------------------------------------------
# Structural / coverage / scope hard errors and pending classification
# ---------------------------------------------------------------------------


def test_links_scope_missing_or_false_blocks_strict_and_partial() -> None:
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    records = [record("r1")]
    no_scope = event("e1", ["r1"], [new_item()])
    no_scope.pop("links_complete")
    problem = expect_problem(
        lambda: plan(records, [no_scope], led, empty_history(), partial=True),
        6,
        "links_scope_undeclared",
    )
    assert problem.ref == "e1"
    assert problem.field == "links_complete"
    false_scope = event("e1", ["r1"], [new_item()], links_complete=False)
    expect_problem(
        lambda: plan(records, [false_scope], led, empty_history(), partial=True),
        6,
        "links_scope_incomplete",
    )


def test_coverage_item_partition_and_link_graph_errors() -> None:
    led = ledger()
    records = [record("r1"), record("r2")]
    uncovered = event("e1", ["r1"], [])
    uncovered["pending"] = {
        "code": "needs_review",
        "reason": "Wait",
        "causes": ["fact_unconfirmed"],
    }
    expect_problem(
        lambda: plan(records, [uncovered], led, empty_history(), partial=True),
        5,
        "uncovered_record",
    )
    duplicate_claim = [
        event(
            "e1",
            ["r1"],
            [new_item()],
        ),
        event(
            "e2",
            ["r1", "r2"],
            [
                new_item("i2", ["r1", "r2"], anchor="r2"),
            ],
        ),
    ]
    expect_problem(
        lambda: plan(records, duplicate_claim, led, empty_history(), partial=True),
        5,
        "duplicate_claim",
    )
    bad_partition = event(
        "e1",
        ["r1", "r2"],
        [new_item("i1", ["r1"], anchor="r1")],
    )
    expect_problem(
        lambda: plan(records, [bad_partition], led, empty_history(), partial=True),
        5,
        "item_coverage_mismatch",
    )
    dangling = event(
        "e1",
        ["r1"],
        [new_item()],
        links=[{"kind": "refund_of", "target": "missing"}],
        links_complete=True,
    )
    dangling_records = [record("r1"), record("r2")]
    e2 = event("e2", ["r2"], [new_item("i2", ["r2"], anchor="r2")])
    expect_problem(
        lambda: plan(dangling_records, [dangling, e2], led, empty_history(), partial=True),
        5,
        "link_target_invalid",
    )
    cycle_a = event(
        "e1",
        ["r1"],
        [new_item()],
        links=[{"kind": "refund_of", "target": "e2"}],
    )
    cycle_b = event(
        "e2",
        ["r2"],
        [new_item("i2", ["r2"])],
        links=[{"kind": "refund_of", "target": "e1"}],
    )
    expect_problem(
        lambda: plan(records, [cycle_a, cycle_b], led, empty_history(), partial=True),
        5,
        "link_cycle",
    )


def test_pending_causes_multi_select_and_closure_in_partial() -> None:
    records = [
        record("r1"),
        record("r2", amount="12.00"),
        record("r3", amount="18.00"),
    ]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e3", "i3", ["syn-v2-record-r3"]),
    )
    e1 = event("e1", ["r1"], [new_item()])
    e2 = event(
        "e2",
        ["r2"],
        [],
        pending={
            "code": "needs_confirmation",
            "reason": "Needs bank and account confirmation",
            "causes": ["account_unmapped", "fact_unconfirmed"],
        },
    )
    e3 = event(
        "e3",
        ["r3"],
        [new_item("i3", ["r3"])],
        links=[{"kind": "depends_on", "target": "e2"}],
    )
    strict_problem = expect_problem(
        lambda: plan(records, [e1, e2, e3], led, empty_history()),
        6,
    )
    assert strict_problem.ref == "e2"
    assert strict_problem.code == "account_unmapped"

    out = plan(records, [e1, e2, e3], led, empty_history(), partial=True)
    assert out["mode"] == "partial"
    assert out["counts"]["selected_events"] == 1
    assert out["counts"]["deferred_events"] == 2
    assert [tx["decision_id"] for tx in out["transactions"]] == ["e1"]
    assert out["selected"][0]["event_id"] == "e1"
    by_event = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(by_event) == {"e2", "e3"}
    assert by_event["e2"]["causes"] == ["account_unmapped", "fact_unconfirmed"]
    assert by_event["e2"]["closure_from"] == []
    assert by_event["e2"]["codes"] == ["needs_confirmation"]
    assert by_event["e3"]["causes"] == []
    assert by_event["e3"]["closure_from"] == ["e2"]
    evidence = {entry["ref"]: entry for entry in out["evidence"]}
    assert evidence["r1"]["status"] == "selected"
    assert evidence["r2"]["status"] == "deferred"
    assert evidence["r2"]["item_id"] == ""
    assert evidence["r3"]["status"] == "deferred"
    assert evidence["r3"]["causes"] == []
    assert evidence["r3"]["closure_from"] == ["e2"]
    assert all(code in PLAN_CAUSES for msg in by_event.values() for code in msg["causes"])


def test_missing_check_is_fact_unconfirmed_not_a_hard_error() -> None:
    records = [record("r1")]
    led = ledger()
    ev = event("e1", ["r1"], [new_item()])
    strict = expect_problem(
        lambda: plan(records, [ev], led, empty_history()), 6, "fact_unconfirmed"
    )
    assert strict.ref == "e1"
    out = plan(records, [ev], led, empty_history(), partial=True)
    assert out["deferred"] == [
        {
            "event_id": "e1",
            "causes": ["fact_unconfirmed"],
            "closure_from": [],
            "readback_frozen": False,
            "codes": ["missing_check"],
            "reason_code": "",
            "reason": "synthetic decision",
        }
    ]
    assert out["transactions"] == []
    assert out["counts"]["deferred_items"] == 1


def test_hard_contradiction_blocks_even_partial() -> None:
    records = [record("r1", direction="in")]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    ev = event("e1", ["r1"], [new_item()])
    expect_problem(
        lambda: plan(records, [ev], led, empty_history(), partial=True),
        5,
        "direction_conflict",
    )


# ---------------------------------------------------------------------------
# Existing matches, multi-journal, transfer sides
# ---------------------------------------------------------------------------


def test_existing_transfer_sides_share_one_journal_and_bidirectional_binding() -> None:
    records = [record("r1", amount="30.00")]
    transfer = journal(
        "502",
        [side("101", "out", "30.00"), side("102", "in", "30.00")],
        type="transfer",
    )
    led = ledger(check_matched("e1", "i1", ["syn-v2-record-r1"], journals=[transfer]))
    existing = {
        "item_id": "i1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
        "existing_journal_id": "502",
    }
    out = plan(
        records,
        [event("e1", ["r1"], [existing])],
        led,
        empty_history(),
    )
    assert out["transactions"] == []
    assert out["counts"]["selected_events"] == 1
    audit = out["items"][0]
    assert audit["kind"] == "existing"
    assert audit["existing_group_id"] == "501"
    assert audit["existing_journal_id"] == "502"
    assert audit["check_id"] == "chk-e1-i1"

    # Wrong group id is a hard bidirectional mismatch.
    wrong = dict(existing, existing_group_id="999")
    expect_problem(
        lambda: plan(records, [event("e1", ["r1"], [wrong])], led, empty_history()),
        5,
    )


def test_multi_journal_without_selection_is_fact_unconfirmed() -> None:
    records = [record("r1", amount="30.00")]
    journals = [
        journal("502", [side("101", "out", "30.00"), side("201", "in", "30.00")]),
        journal("503", [side("101", "out", "30.00"), side("201", "in", "30.00")]),
    ]
    led = ledger(check_matched("e1", "i1", ["syn-v2-record-r1"], journals=journals))
    ambiguous = {
        "item_id": "i1",
        "kind": "existing",
        "refs": ["r1"],
        "primary": "r1",
        "existing_group_id": "501",
    }
    out = plan(
        records,
        [event("e1", ["r1"], [ambiguous])],
        led,
        empty_history(),
        partial=True,
    )
    assert out["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert out["deferred"][0]["codes"] == ["existing_journal_ambiguous"]
    selected = dict(ambiguous, existing_journal_id="503")
    out2 = plan(
        records,
        [event("e1", ["r1"], [selected])],
        led,
        empty_history(),
    )
    assert out2["items"][0]["existing_journal_id"] == "503"
    assert out2["transactions"] == []


# ---------------------------------------------------------------------------
# Shared anchors, mixed existing+new write_off, netting, fees, neutral basis
# ---------------------------------------------------------------------------


def test_shared_anchor_produces_independent_t2f2_identities() -> None:
    records = [record("r1", amount="30.00"), record("r2", amount="12.00")]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e1", "i2", ["syn-v2-record-r2"]),
    )
    items = [
        new_item("i1", ["r1"], anchor="r1"),
        new_item(
            "i2",
            ["r2"],
            anchor="r1",
            transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
        ),
    ]
    out = plan(records, [event("e1", ["r1", "r2"], items)], led, empty_history())
    assert len(out["transactions"]) == 2
    ids = [tx["external_id"] for tx in out["transactions"]]
    assert all(external_id.startswith("t2f2_") for external_id in ids)
    assert len(set(ids)) == 2
    expected_i2 = "t2f2_" + digest(["t2f2", NS, "syn-v2-record-r1", "i2"])
    assert expected_i2 in ids
    audits = {entry["item_id"]: entry for entry in out["items"]}
    assert audits["i1"]["anchor_record_id"] == "syn-v2-record-r1"
    assert audits["i2"]["external_id"] in ids


def test_write_off_same_conserves_existing_plus_new_total() -> None:
    records = [
        record("r1", amount="60.00"),
        record("r2", amount="40.00"),
        record("r3", amount="100.00"),
    ]
    matched = check_matched(
        "e1",
        "i1",
        ["syn-v2-record-r1"],
        journals=[
            journal(
                "502",
                [side("101", "out", "60.00"), side("201", "in", "60.00")],
            )
        ],
    )
    led = ledger(matched, check_not_found("e1", "i2", ["syn-v2-record-r2"]))
    items = [
        {
            "item_id": "i1",
            "kind": "existing",
            "refs": ["r1"],
            "primary": "r1",
            "existing_group_id": "501",
            "existing_journal_id": "502",
        },
        new_item(
            "i2",
            ["r2"],
            transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
        ),
        {
            "item_id": "i3",
            "kind": "write_off",
            "refs": ["r3"],
            "primary": "r3",
            "offsets": ["i1", "i2"],
            "amount_from": "r3.amount",
            "relation": "same",
        },
    ]
    out = plan(records, [event("e1", ["r1", "r2", "r3"], items)], led, empty_history())
    assert out["counts"]["selected_events"] == 1
    assert out["counts"]["transactions"] == 1
    assert [tx["amount"] for tx in out["transactions"]] == ["40.00"]
    assert out["items"][0]["kind"] == "existing"
    assert out["items"][2]["kind"] == "write_off"
    assert out["items"][2]["offsets"] == ["i1", "i2"]
    assert out["items"][2]["relation"] == "same"


def test_net_item_conserves_refunds_and_zero_net_still_needs_ledger_check() -> None:
    records = [
        record("r1", amount="100.00", account_raw="acct-net-1"),
        record(
            "r2",
            amount="10.00",
            direction="in",
            status_raw="退款成功",
            account_raw="acct-net-1",
        ),
        record(
            "r3",
            amount="20.00",
            direction="in",
            status_raw="退款成功",
            account_raw="acct-net-1",
        ),
        record(
            "r4",
            amount="100.00",
            counterparty_raw="Second Shop",
            account_raw="acct-net-2",
        ),
        record(
            "r5",
            amount="100.00",
            direction="in",
            status_raw="退款成功",
            account_raw="acct-net-2",
        ),
    ]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"]),
        check_not_found("e2", "i2", ["syn-v2-record-r4", "syn-v2-record-r5"]),
    )
    basis = {"field": "status_raw", "equals": "退款成功", "semantic": "refund"}

    def net_event(
        event_id: str, item_id: str, refs: list[str], offsets: list[dict[str, Any]]
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "item_id": item_id,
            "kind": "net",
            "refs": refs,
            "primary": refs[0],
            "anchor": refs[0],
            "transaction": transaction(
                amount_from=f"{refs[0]}.amount",
                date_from=f"{refs[0]}.occurred_at",
            ),
            "offsets": offsets,
        }
        return event(event_id, refs, [item])

    e1 = net_event(
        "e1",
        "i1",
        ["r1", "r2", "r3"],
        [
            {"ref": "r2", "amount_from": "r2.amount", "basis": basis},
            {"ref": "r3", "amount_from": "r3.amount", "basis": basis},
        ],
    )
    e2 = net_event(
        "e2",
        "i2",
        ["r4", "r5"],
        [{"ref": "r5", "amount_from": "r5.amount", "basis": basis}],
    )
    out = plan(records, [e1, e2], led, empty_history())
    assert len(out["transactions"]) == 1
    tx = out["transactions"][0]
    assert tx["decision_id"] == "e1"
    assert tx["amount"] == "70.00"
    # Zero-net event is selected but emits nothing; its check is still required.
    assert any(entry["event_id"] == "e2" for entry in out["selected"])
    audit_i2 = next(item for item in out["items"] if item["item_id"] == "i2")
    assert audit_i2["outputs"] == []
    assert audit_i2["external_id"] == ""
    led_no_check = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"])
    )
    out_partial = plan(records, [e1, e2], led_no_check, empty_history(), partial=True)
    deferred = next(entry for entry in out_partial["deferred"] if entry["event_id"] == "e2")
    assert deferred["causes"] == ["fact_unconfirmed"]
    assert deferred["codes"] == ["missing_check"]


def test_withdrawal_fee_item_outputs_main_and_fee_with_parts() -> None:
    records = [
        record("r1", amount="100.00", account_raw="bank-1"),
        record(
            "r2",
            amount="99.00",
            direction="in",
            account_raw="wallet-1",
        ),
        record(
            "r3",
            amount="1.00",
            status_raw="手续费",
            account_raw="bank-1",
        ),
    ]
    led = ledger(
        check_not_found(
            "e1",
            "i1",
            ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"],
        ),
        extra_accounts=[
            {"id": "202", "type": "expense", "name": "Fee Shop", "currency_code": None}
        ],
    )
    item = {
        "item_id": "i1",
        "kind": "withdrawal",
        "refs": ["r1", "r2", "r3"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": transaction(amount_from="r1.amount"),
        "received_from": "r2.amount",
        "fee_destination": {"id": "202"},
        "fee_description": "提现手续费",
        "fees": [
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": {"field": "status_raw", "equals": "手续费", "semantic": "fee"},
            }
        ],
    }
    out = plan(records, [event("e1", ["r1", "r2", "r3"], [item])], led, empty_history())
    assert len(out["transactions"]) == 2
    assert sorted(tx["amount"] for tx in out["transactions"]) == ["1.00", "99.00"]
    ids = {tx["external_id"] for tx in out["transactions"]}
    assert len(ids) == 2
    assert all(external_id.startswith("t2f2_") for external_id in ids)
    audit = out["items"][0]
    assert audit["external_id"] == ""
    assert sorted(output["part"] for output in audit["outputs"]) == ["fee", "main"]
    assert set(audit["external_ids"]) == ids
    # Without an explicit fee declaration the 1.00 difference is proof-pending.
    recs2 = [records[0], records[1]]
    led2 = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1", "syn-v2-record-r2"]))
    no_fee = dict(item, refs=["r1", "r2"], fees=[])
    out_partial = plan(
        recs2,
        [event("e1", ["r1", "r2"], [no_fee])],
        led2,
        empty_history(),
        partial=True,
    )
    assert out_partial["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert out_partial["deferred"][0]["codes"] == ["fee_not_declared"]


def test_neutral_direction_requires_constrained_basis() -> None:
    records = [
        record(
            "r1",
            amount="15.00",
            direction="neutral",
            status_raw="基金分红",
        )
    ]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    tx = transaction(
        type="deposit",
        source={"id": "301"},
        destination={"id": "101"},
        amount_from="r1.amount",
        description="Fund income",
    )
    item = {
        "item_id": "i1",
        "kind": "new",
        "refs": ["r1"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": tx,
        "basis": {
            "field": "status_raw",
            "equals": "基金分红",
            "semantic": "fund_income",
        },
    }
    out = plan(records, [event("e1", ["r1"], [item])], led, empty_history())
    assert out["transactions"][0]["type"] == "deposit"
    assert out["transactions"][0]["amount"] == "15.00"
    bad = dict(item, basis={"field": "status_raw", "equals": "其他", "semantic": "fund_income"})
    expect_problem(
        lambda: plan(records, [event("e1", ["r1"], [bad])], led, empty_history(), partial=True),
        5,
        "basis_mismatch",
    )
    no_basis = dict(item)
    no_basis.pop("basis")
    out_partial = plan(
        records,
        [event("e1", ["r1"], [no_basis])],
        led,
        empty_history(),
        partial=True,
    )
    assert out_partial["deferred"][0]["causes"] == ["fact_unconfirmed"]
    assert out_partial["deferred"][0]["codes"] == ["direction_unproven"]


def test_write_off_opposite_cancels_new_target_and_emits_nothing() -> None:
    records = [
        record("r1", amount="100.00", account_raw="acct-rev-1"),
        record(
            "r2",
            amount="100.00",
            direction="in",
            account_raw="acct-rev-1",
        ),
    ]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    items = [
        new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount")),
        {
            "item_id": "i2",
            "kind": "write_off",
            "refs": ["r2"],
            "primary": "r2",
            "offsets": ["i1"],
            "amount_from": "r2.amount",
            "relation": "opposite",
        },
    ]
    out = plan(records, [event("e1", ["r1", "r2"], items)], led, empty_history())
    assert out["selected"][0]["transaction_count"] == 0
    assert out["transactions"] == []
    audit_i1 = next(entry for entry in out["items"] if entry["item_id"] == "i1")
    assert audit_i1["outputs"] == []


# ---------------------------------------------------------------------------
# Conservative coupling, history readback, representability causes
# ---------------------------------------------------------------------------


def test_links_couple_components_and_strong_candidates_auto_couple() -> None:
    records = [
        record("r1", amount="11.00", counterparty_raw="Shop X"),
        record("r2", amount="22.00", counterparty_raw="Shop Y"),
    ]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e2", "i2", ["syn-v2-record-r2"]),
    )
    e1 = event(
        "e1",
        ["r1"],
        [new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount"))],
        links=[{"kind": "refund_of", "target": "e2"}],
    )
    e2 = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
            )
        ],
    )
    out = plan(records, [e1, e2], led, empty_history())
    assert sorted(entry["event_id"] for entry in out["selected"]) == ["e1", "e2"]
    assert len(out["transactions"]) == 2

    # Same-day, same-amount, same-account/merchant events are auto-coupled.
    same_records = [
        record("r1", amount="25.00", counterparty_raw="Same Shop"),
        record("r2", amount="25.00", counterparty_raw="Same Shop"),
    ]
    same_led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e2", "i2", ["syn-v2-record-r2"]),
    )
    s1 = event(
        "e1",
        ["r1"],
        [new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount"))],
    )
    s2 = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
            )
        ],
    )
    out_partial = plan(same_records, [s1, s2], same_led, empty_history(), partial=True)
    by_event = {entry["event_id"]: entry for entry in out_partial["deferred"]}
    assert set(by_event) == {"e1", "e2"}
    assert all(entry["causes"] == ["fact_unconfirmed"] for entry in by_event.values())
    assert all("strong_overlap_candidate" in entry["codes"] for entry in by_event.values())
    expect_problem(
        lambda: plan(same_records, [s1, s2], same_led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def test_duplicate_of_link_is_conservatively_deferred() -> None:
    records = [record("r1", amount="7.00"), record("r2", amount="8.00")]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e2", "i2", ["syn-v2-record-r2"]),
    )
    e1 = event(
        "e1",
        ["r1"],
        [new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount"))],
        links=[{"kind": "duplicate_of", "target": "e2"}],
    )
    e2 = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
            )
        ],
    )
    out = plan(records, [e1, e2], led, empty_history(), partial=True)
    by_event = {entry["event_id"]: entry for entry in out["deferred"]}
    assert by_event["e1"]["causes"] == ["fact_unconfirmed"]
    assert "suspected_duplicate" in by_event["e1"]["codes"]
    assert by_event["e2"]["causes"] == []
    assert by_event["e2"]["closure_from"] == ["e1"]
    assert out["transactions"] == []


def test_history_readback_states_block_as_independent_status() -> None:
    records = [record("r1")]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    ev = event("e1", ["r1"], [new_item()])
    if history_module is not None:
        out_none = plan(records, [ev], led, None, partial=True)
        entry = out_none["deferred"][0]
        assert entry["causes"] == []
        assert entry["readback_frozen"] is True
        assert entry["codes"] == ["history_uninitialized"]
        problem = expect_problem(lambda: plan(records, [ev], led, None), 6, "readback_frozen")
        assert problem.ref == "e1"
    # An empty verified history state permits normal selection.
    out = plan(records, [ev], led, empty_history())
    assert out["selected"][0]["event_id"] == "e1"


def test_account_mapping_failure_is_account_unmapped_cause() -> None:
    records = [record("r1", amount="30.00")]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        accounts_complete=False,
    )
    tx = transaction(
        destination={"name": "New Shop", "type": "expense"},
        amount_from="r1.amount",
    )
    item = new_item(transaction=tx)
    out = plan(records, [event("e1", ["r1"], [item])], led, empty_history(), partial=True)
    entry = out["deferred"][0]
    assert entry["causes"] == ["account_unmapped"]
    assert "accounts_incomplete" in entry["codes"]
    expect_problem(
        lambda: plan(records, [event("e1", ["r1"], [item])], led, empty_history()),
        6,
        "account_unmapped",
    )


def test_unsupported_combination_is_pending_unsupported_expression() -> None:
    records = [
        record(
            "r1",
            amount="30.00",
            currency="CNY",
            foreign_amount="10.00",
            foreign_currency="USD",
        )
    ]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    tx = transaction(
        destination={"name": "Brand New Shop", "type": "expense"},
        amount_from="r1.amount",
        foreign_from="r1.foreign_amount",
    )
    item = new_item(transaction=tx)
    out = plan(
        records,
        [event("e1", ["r1"], [item])],
        led,
        empty_history(),
        partial=True,
    )
    entry = out["deferred"][0]
    assert entry["causes"] == ["unsupported_expression"]
    assert "new_counterparty_dual_currency_unsupported" in entry["codes"]
    assert out["transactions"] == []
    expect_problem(
        lambda: plan(records, [event("e1", ["r1"], [item])], led, empty_history()),
        6,
        "unsupported_expression",
    )


def test_no_movement_requires_explicit_zero_or_objective_no_evidence() -> None:
    neutral_closed = [
        record(
            "r1",
            amount="5.00",
            direction="neutral",
            status_raw="交易关闭",
        )
    ]
    item = {
        "item_id": "i1",
        "kind": "no_movement",
        "refs": ["r1"],
        "primary": "r1",
    }
    ev = event("e1", ["r1"], [item], reason="verify closed neutral row")
    expect_problem(
        lambda: plan(neutral_closed, [ev], ledger(), empty_history(), partial=True),
        5,
        "no_movement_counter_evidence",
    )
    missing_proof = [record("r1", amount="", currency="", direction="neutral")]
    out = plan(
        missing_proof,
        [ev],
        ledger(),
        empty_history(),
        partial=True,
    )
    entry = out["deferred"][0]
    assert entry["causes"] == ["fact_unconfirmed"]
    assert entry["codes"] == ["no_movement_unproven"]

    explicit_zero = [
        record(
            "r1",
            amount="0.00",
            direction="neutral",
            status_raw="交易关闭",
        )
    ]
    ok = plan(explicit_zero, [ev], ledger(), empty_history())
    assert ok["selected"][0]["event_id"] == "e1"
    assert ok["transactions"] == []


def test_write_off_opposite_is_one_to_one_and_account_proven() -> None:
    records = [
        record("r1", amount="60.00", account_raw="acct-a"),
        record("r2", amount="40.00", account_raw="acct-a"),
        record("r3", amount="100.00", direction="in", account_raw="acct-a"),
    ]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e1", "i2", ["syn-v2-record-r2"]),
    )
    items = [
        new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount")),
        new_item(
            "i2",
            ["r2"],
            transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
        ),
        {
            "item_id": "w1",
            "kind": "write_off",
            "refs": ["r3"],
            "primary": "r3",
            "offsets": ["i1", "i2"],
            "amount_from": "r3.amount",
            "relation": "opposite",
        },
    ]
    ev = event("e1", ["r1", "r2", "r3"], items)
    expect_problem(
        lambda: plan(records, [ev], led, empty_history(), partial=True),
        5,
        "write_off_target_invalid",
    )

    single = {
        "item_id": "w1",
        "kind": "write_off",
        "refs": ["r2"],
        "primary": "r2",
        "offsets": ["i1"],
        "amount_from": "r2.amount",
        "relation": "opposite",
    }
    single_records = [
        record("r1", amount="100.00", account_raw="acct-a"),
        record("r2", amount="100.00", direction="in", account_raw="acct-b"),
    ]
    single_led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    single_event = event(
        "e1",
        ["r1", "r2"],
        [
            new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount")),
            single,
        ],
    )
    expect_problem(
        lambda: plan(single_records, [single_event], single_led, empty_history(), partial=True),
        5,
        "write_off_account_mismatch",
    )


def test_active_output_is_omitted_while_absent_sibling_is_retried() -> None:
    records = [
        record("r1", amount="100.00", account_raw="bank-1"),
        record("r2", amount="99.00", direction="in", account_raw="wallet-1"),
        record("r3", amount="1.00", status_raw="手续费", account_raw="bank-1"),
    ]
    led = ledger(
        check_not_found(
            "e1",
            "i1",
            ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"],
        ),
        extra_accounts=[
            {"id": "202", "type": "expense", "name": "Fee Shop", "currency_code": None}
        ],
    )
    item = {
        "item_id": "i1",
        "kind": "withdrawal",
        "refs": ["r1", "r2", "r3"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": transaction(amount_from="r1.amount"),
        "received_from": "r2.amount",
        "fee_destination": {"id": "202"},
        "fee_description": "提现手续费",
        "fees": [
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": {"field": "status_raw", "equals": "手续费", "semantic": "fee"},
            }
        ],
    }
    ev = event("e1", ["r1", "r2", "r3"], [item])
    first = plan(records, [ev], led, empty_history())
    assert len(first["transactions"]) == 2
    by_amount = {tx["amount"]: tx for tx in first["transactions"]}
    main_tx = by_amount["99.00"]
    fee_tx = by_amount["1.00"]
    history_state = {
        "schema": "t2f-history-state/1",
        "ledger_namespace": NS,
        "items": {},
    }
    for tx, status, part in (
        (main_tx, "active", "main"),
        (fee_tx, "absent", "fee"),
    ):
        external_id = tx["external_id"]
        history_state["items"][external_id] = {
            "external_id": external_id,
            "status": status,
            "freeze_reason": "",
            "anchor_record_id": "syn-v2-record-r1",
            "decision_id": "e1",
            "item_id": "i1",
            "part": part,
            "record_ids": tx["record_ids"],
            "business_fingerprint": history_module.business_fingerprint(tx),
            "candidate_fingerprint": history_module.candidate_fingerprint(tx),
        }
    out = plan(records, [ev], led, history_state)
    assert len(out["transactions"]) == 1
    assert out["transactions"][0]["amount"] == "1.00"
    assert out["transactions"][0]["external_id"] == fee_tx["external_id"]
    audit = out["items"][0]
    assert audit["outputs"] == [{"external_id": fee_tx["external_id"], "part": "fee"}]
    assert audit["omitted_active"] == [{"external_id": main_tx["external_id"], "part": "main"}]
    assert out["counts"]["transactions"] == 1


def test_pending_raw_evidence_couples_strong_candidate_new_event() -> None:
    records = [
        record(
            "r1",
            amount="25.00",
            account_raw="acct-pending",
            counterparty_raw="Shared Shop",
            status_raw="交易关闭",
        ),
        record(
            "r2",
            amount="25.00",
            account_raw="acct-pending",
            counterparty_raw="Shared Shop",
        ),
    ]
    led = ledger(check_not_found("e2", "i2", ["syn-v2-record-r2"]))
    pending_event = event(
        "e1",
        ["r1"],
        [
            {
                "item_id": "i1",
                "kind": "pending",
                "refs": ["r1"],
                "code": "needs_review",
                "reason": "Pending item keeps raw evidence for candidate screening",
                "causes": ["fact_unconfirmed"],
            }
        ],
    )
    fresh_event = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
            )
        ],
    )
    out = plan(records, [pending_event, fresh_event], led, empty_history(), partial=True)
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e1", "e2"}
    assert deferred["e2"]["causes"] == ["fact_unconfirmed"]
    assert "strong_overlap_candidate" in deferred["e2"]["codes"]
    assert out["transactions"] == []
    expect_problem(
        lambda: plan(records, [pending_event, fresh_event], led, empty_history()),
        6,
        "fact_unconfirmed",
    )

    # Reliable order/source identifiers couple even when date/amount differ.
    order_records = [
        record(
            "r1",
            amount="11.00",
            occurred_at="2026-10-01T09:00:00",
            order_id="ORD-SHARED-1",
        ),
        record(
            "r2",
            amount="12.00",
            occurred_at="2026-10-02T09:00:00",
            order_id="ORD-SHARED-1",
        ),
    ]
    order_pending = event(
        "e1",
        ["r1"],
        [
            {
                "item_id": "i1",
                "kind": "pending",
                "refs": ["r1"],
                "code": "needs_review",
                "reason": "Pending item shares a reliable order id",
                "causes": ["fact_unconfirmed"],
            }
        ],
    )
    order_new = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(amount_from="r2.amount", date_from="r2.occurred_at"),
            )
        ],
    )
    order_out = plan(
        order_records,
        [order_pending, order_new],
        ledger(check_not_found("e2", "i2", ["syn-v2-record-r2"])),
        empty_history(),
        partial=True,
    )
    order_deferred = {entry["event_id"]: entry for entry in order_out["deferred"]}
    assert set(order_deferred) == {"e1", "e2"}
    assert "strong_overlap_candidate" in order_deferred["e2"]["codes"]


def _state_snapshot_item(
    *,
    external_id: str,
    status: str,
    anchor_record_id: str,
    record_ids: list[str],
    decision_id: str = "old",
    item_id: str = "old-item",
    part: str = "",
    evidence_fingerprints: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "external_id": external_id,
        "status": status,
        "freeze_reason": "",
        "anchor_record_id": anchor_record_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "part": part,
        "record_ids": record_ids,
        "business_fingerprint": "c" * 64,
        "candidate_fingerprint": "d" * 64,
        "weak_fingerprint": "e" * 64,
        "evidence_fingerprints": list(evidence_fingerprints or []),
    }


def test_zero_output_event_cannot_bypass_active_history_anchor() -> None:
    records = [
        record("r1", amount="100.00", account_raw="acct-net"),
        record(
            "r2",
            amount="100.00",
            direction="in",
            status_raw="退款成功",
            account_raw="acct-net",
        ),
    ]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1", "syn-v2-record-r2"]))
    external_id = "t2f1_" + digest(["t2f1", NS, "syn-v2-record-r1"])
    state = {
        "schema": "t2f-history-state/1",
        "ledger_namespace": NS,
        "items": {
            external_id: _state_snapshot_item(
                external_id=external_id,
                status="active",
                anchor_record_id="syn-v2-record-r1",
                record_ids=["syn-v2-record-r1", "syn-v2-record-r2"],
                decision_id="e1",
                item_id="i1",
            )
        },
    }
    item = {
        "item_id": "i1",
        "kind": "net",
        "refs": ["r1", "r2"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": transaction(amount_from="r1.amount"),
        "offsets": [
            {
                "ref": "r2",
                "amount_from": "r2.amount",
                "basis": {
                    "field": "status_raw",
                    "equals": "退款成功",
                    "semantic": "refund",
                },
            }
        ],
    }
    ev = event("e1", ["r1", "r2"], [item])
    problem = expect_problem(
        lambda: plan(records, [ev], led, state, partial=True),
        5,
    )
    assert problem.code in {"history_conflict", "history_item_active"}


def test_history_evidence_fingerprint_detects_swapped_source_mapping() -> None:
    records = [
        record(
            "r1",
            amount="30.00",
            currency="CNY",
            direction="out",
            account_raw="acct-src",
            counterparty_raw="Shop",
        )
    ]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    old_external = "t2f1_" + digest(["t2f1", NS, "old-anchor-record"])
    old_fp = history_module.evidence_candidate_fingerprint(records[0])
    assert old_fp is not None
    state = {
        "schema": "t2f-history-state/1",
        "ledger_namespace": NS,
        "items": {
            old_external: _state_snapshot_item(
                external_id=old_external,
                status="issued",
                anchor_record_id="old-anchor-record",
                record_ids=["old-evidence-record"],
                evidence_fingerprints=[old_fp],
            )
        },
    }
    ev = event(
        "e1",
        ["r1"],
        [
            new_item(
                transaction=transaction(
                    source={"id": "102"},
                    destination={"id": "201"},
                )
            )
        ],
    )
    out = plan(records, [ev], led, state, partial=True)
    entry = out["deferred"][0]
    assert entry["event_id"] == "e1"
    assert entry["causes"] == []
    assert entry["readback_frozen"] is True
    assert "history_overlap_candidate" in entry["codes"]
    expect_problem(
        lambda: plan(records, [ev], led, state),
        6,
        "readback_frozen",
    )


def test_withdrawal_fee_destination_missing_is_account_unmapped_cause() -> None:
    records = [
        record("r1", amount="100.00", account_raw="bank-1"),
        record("r2", amount="99.00", direction="in", account_raw="wallet-1"),
        record("r3", amount="1.00", status_raw="手续费", account_raw="bank-1"),
    ]
    led = ledger(
        check_not_found(
            "e1",
            "i1",
            ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"],
        ),
        extra_accounts=[
            {"id": "202", "type": "expense", "name": "Fee Shop", "currency_code": None}
        ],
    )
    item = {
        "item_id": "i1",
        "kind": "withdrawal",
        "refs": ["r1", "r2", "r3"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": transaction(amount_from="r1.amount"),
        "received_from": "r2.amount",
        "fees": [
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": {"field": "status_raw", "equals": "手续费", "semantic": "fee"},
            }
        ],
    }
    ev = event("e1", ["r1", "r2", "r3"], [item])
    out = plan(records, [ev], led, empty_history(), partial=True)
    entry = out["deferred"][0]
    assert entry["causes"] == ["account_unmapped"]
    assert "account_unmapped" in entry["codes"]
    expect_problem(
        lambda: plan(records, [ev], led, empty_history()),
        6,
        "account_unmapped",
    )


def test_bare_settles_link_is_pending_from_settlement_module() -> None:
    records = [
        record("r1", amount="50.00", occurred_at="2026-10-01T09:00:00"),
        record(
            "r2",
            amount="20.00",
            occurred_at="2026-10-02T09:00:00",
            direction="in",
            counterparty_raw="Repayment",
        ),
    ]
    led = ledger(
        check_not_found("e1", "i1", ["syn-v2-record-r1"]),
        check_not_found("e2", "i2", ["syn-v2-record-r2"]),
    )
    e1 = event(
        "e1",
        ["r1"],
        [new_item("i1", ["r1"], transaction=transaction(amount_from="r1.amount"))],
        links=[{"kind": "settles", "target": "e2"}],
    )
    e2 = event(
        "e2",
        ["r2"],
        [
            new_item(
                "i2",
                ["r2"],
                transaction=transaction(
                    type="deposit",
                    source={"id": "301"},
                    destination={"id": "101"},
                    amount_from="r2.amount",
                    date_from="r2.occurred_at",
                ),
            )
        ],
    )
    out = plan(records, [e1, e2], led, empty_history(), partial=True)
    deferred = {entry["event_id"]: entry for entry in out["deferred"]}
    assert set(deferred) == {"e1", "e2"}
    assert deferred["e1"]["causes"] == ["fact_unconfirmed"]
    assert "settlement_allocation_unproven" in deferred["e1"]["codes"]
    assert deferred["e2"]["causes"] == []
    assert deferred["e2"]["closure_from"] == ["e1"]
    assert out["transactions"] == []
    expect_problem(
        lambda: plan(records, [e1, e2], led, empty_history()),
        6,
        "fact_unconfirmed",
    )


def test_same_group_distinct_verified_journals_are_claimed_independently() -> None:
    records = [
        record("r1", amount="30.00", occurred_at="2026-10-01T09:00:00"),
        record("r2", amount="20.00", occurred_at="2026-10-02T09:00:00"),
    ]
    j502 = journal(
        "502",
        [side("101", "out", "30.00"), side("201", "in", "30.00")],
    )
    j503 = journal(
        "503",
        [side("101", "out", "20.00"), side("201", "in", "20.00")],
    )
    led = ledger(
        check_matched(
            "e1",
            "i1",
            ["syn-v2-record-r1"],
            group_id="501",
            journals=[j502, j503],
        ),
        check_matched(
            "e1",
            "i2",
            ["syn-v2-record-r2"],
            group_id="501",
            journals=[j502, j503],
        ),
    )
    items = [
        {
            "item_id": "i1",
            "kind": "existing",
            "refs": ["r1"],
            "primary": "r1",
            "existing_group_id": "501",
            "existing_journal_id": "502",
        },
        {
            "item_id": "i2",
            "kind": "existing",
            "refs": ["r2"],
            "primary": "r2",
            "existing_group_id": "501",
            "existing_journal_id": "503",
        },
    ]
    out = plan(records, [event("e1", ["r1", "r2"], items)], led, empty_history())
    assert out["transactions"] == []
    audits = {entry["item_id"]: entry for entry in out["items"]}
    assert audits["i1"]["existing_journal_id"] == "502"
    assert audits["i2"]["existing_journal_id"] == "503"
    assert out["counts"]["selected_events"] == 1


def test_stale_readback_freeze_keeps_event_pending() -> None:
    records = [record("r1", amount="30.00")]
    led = ledger(check_not_found("e1", "i1", ["syn-v2-record-r1"]))
    ev = event("e1", ["r1"], [new_item()])
    first = plan(records, [ev], led, empty_history())
    tx = first["transactions"][0]
    external_id = tx["external_id"]
    state = {
        "schema": "t2f-history-state/1",
        "ledger_namespace": NS,
        "items": {
            external_id: {
                "external_id": external_id,
                "status": "frozen",
                "freeze_reason": "stale_readback",
                "anchor_record_id": "syn-v2-record-r1",
                "decision_id": "e1",
                "item_id": "i1",
                "part": "",
                "record_ids": tx["record_ids"],
                "business_fingerprint": history_module.business_fingerprint(tx),
                "candidate_fingerprint": history_module.candidate_fingerprint(tx),
            }
        },
    }
    out = plan(records, [ev], led, state, partial=True)
    entry = out["deferred"][0]
    assert entry["event_id"] == "e1"
    assert entry["causes"] == []
    assert entry["readback_frozen"] is True
    assert entry["codes"] == ["history_stale_readback"]
    assert out["transactions"] == []
    expect_problem(
        lambda: plan(records, [ev], led, state),
        6,
        "readback_frozen",
    )


def test_net_account_proof_rejects_generic_platform_file_and_explicit_mismatch() -> None:
    def net_records(*, method: str = "银行卡", account: str | None = None) -> list[dict[str, str]]:
        common: dict[str, str] = {"source": "alipay", "file_id": "syn-v2-file-1"}
        if account is not None:
            common["account_raw"] = account
        return [
            record("r1", amount="100.00", method_raw=method, **common),
            record(
                "r2",
                amount="10.00",
                direction="in",
                status_raw="退款成功",
                method_raw=method,
                **common,
            ),
            record(
                "r3",
                amount="20.00",
                direction="in",
                status_raw="退款成功",
                method_raw=method,
                **common,
            ),
        ]

    led = ledger(
        check_not_found(
            "e1",
            "i1",
            ["syn-v2-record-r1", "syn-v2-record-r2", "syn-v2-record-r3"],
        )
    )
    item = {
        "item_id": "i1",
        "kind": "net",
        "refs": ["r1", "r2", "r3"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": transaction(amount_from="r1.amount"),
        "offsets": [
            {
                "ref": "r2",
                "amount_from": "r2.amount",
                "basis": {
                    "field": "status_raw",
                    "equals": "退款成功",
                    "semantic": "refund",
                },
            },
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": {
                    "field": "status_raw",
                    "equals": "退款成功",
                    "semantic": "refund",
                },
            },
        ],
    }
    ev = event("e1", ["r1", "r2", "r3"], [item])
    generic = net_records()
    out = plan(generic, [ev], led, empty_history(), partial=True)
    entry = out["deferred"][0]
    assert entry["causes"] == ["fact_unconfirmed"]
    assert "net_account_unproven" in entry["codes"]
    expect_problem(
        lambda: plan(generic, [ev], led, empty_history()),
        6,
        "fact_unconfirmed",
    )

    # Explicit differing account identities are a hard mismatch even in one file.
    explicit = net_records(account="acct-platform-a")
    explicit[2] = record(
        "r3",
        amount="20.00",
        direction="in",
        status_raw="退款成功",
        source="alipay",
        file_id="syn-v2-file-1",
        method_raw="银行卡",
        account_raw="acct-platform-b",
    )
    expect_problem(
        lambda: plan(explicit, [ev], led, empty_history(), partial=True),
        5,
        "net_account_mismatch",
    )
    # A locatable wallet tool inside one platform file is accepted proof.
    locator = net_records(method="余额宝")
    out_ok = plan(locator, [ev], led, empty_history())
    assert out_ok["transactions"][0]["amount"] == "70.00"


def test_settlement_uses_canonical_existing_matched_proof_and_ledger() -> None:
    records = [
        record("r1", amount="100.00", occurred_at="2026-10-01T09:00:00"),
        record(
            "r2",
            amount="100.00",
            occurred_at="2026-10-05T09:00:00",
            counterparty_raw="Credit Card",
        ),
    ]
    led = ledger(
        check_matched(
            "e_buy",
            "i_buy",
            ["syn-v2-record-r1"],
            group_id="601",
            journals=[
                journal(
                    "602",
                    [
                        side("103", "out", "100.00"),
                        side("201", "in", "100.00"),
                    ],
                )
            ],
        ),
        check_not_found("e_pay", "i_pay", ["syn-v2-record-r2"]),
        extra_accounts=[
            {"id": "103", "type": "asset", "name": "Credit Asset", "currency_code": "CNY"}
        ],
    )
    buy_event = event(
        "e_buy",
        ["r1"],
        [
            {
                "item_id": "i_buy",
                "kind": "existing",
                "refs": ["r1"],
                "primary": "r1",
                "existing_group_id": "601",
                "existing_journal_id": "602",
            }
        ],
    )
    pay_event = event(
        "e_pay",
        ["r2"],
        [
            {
                "item_id": "i_pay",
                "kind": "new",
                "refs": ["r2"],
                "primary": "r2",
                "anchor": "r2",
                "transaction": transaction(
                    type="transfer",
                    source={"id": "101"},
                    destination={"id": "103"},
                    amount_from="r2.amount",
                    date_from="r2.occurred_at",
                    description="Credit repayment",
                ),
            }
        ],
        links=[{"kind": "settles", "target": "e_buy"}],
        settlement={
            "allocations": [
                {
                    "item_id": "i_pay",
                    "target": "e_buy",
                    "target_item": "i_buy",
                    "amount_from": "r2.amount",
                }
            ]
        },
    )
    out = plan(records, [buy_event, pay_event], led, empty_history())
    assert out["deferred"] == []
    assert out["counts"]["transactions"] == 1
    tx = out["transactions"][0]
    assert tx["decision_id"] == "e_pay"
    assert tx["type"] == "transfer"
    assert tx["amount"] == "100.00"
    assert out["selected"][0]["event_id"] == "e_buy"
    assert out["selected"][1]["event_id"] == "e_pay"

    # Callers cannot inject a proof/ledger through the decision document.
    bad_event = dict(pay_event, existing_proof={"result": "matched"})
    expect_problem(
        lambda: plan(records, [buy_event, bad_event], led, empty_history()),
        5,
        "unknown_field",
    )
    bad_item = dict(pay_event)
    bad_item["items"] = [dict(pay_event["items"][0], existing_proof={"result": "matched"})]
    expect_problem(
        lambda: plan(records, [buy_event, bad_item], led, empty_history()),
        5,
        "unknown_field",
    )
