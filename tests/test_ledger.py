"""Synthetic contract tests for /2 ledger snapshots (``ledger.py``).

Every account, journal, record ID and amount here is fabricated.  No real
statement, private snapshot, batch or network service is used.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest

from table2firefly import firefly
from table2firefly.ledger import (
    LEDGER_SCHEMA_V2,
    check_batch,
    check_item,
    project_ledger_v1,
    validate_ledger,
)
from table2firefly.models import Problem

NAMESPACE = "synthetic-ledger"
CHECKED_AT = "2026-01-03T12:00:00+08:00"
SCOPE = "synthetic offline ledger scope"


def _base_catalog() -> dict[str, Any]:
    return {
        "ledger_namespace": NAMESPACE,
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "Synthetic A CNY", "currency_code": "CNY"},
            {"id": "102", "type": "asset", "name": "Synthetic B CNY", "currency_code": "CNY"},
            {"id": "103", "type": "asset", "name": "Synthetic A USD", "currency_code": "USD"},
            {"id": "104", "type": "asset", "name": "Synthetic A EUR", "currency_code": "EUR"},
            {
                "id": "201",
                "type": "expense",
                "name": "Synthetic Shop",
                "currency_code": None,
            },
            {
                "id": "301",
                "type": "revenue",
                "name": "Synthetic Employer",
                "currency_code": None,
            },
        ],
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
            {"code": "EUR", "decimal_places": 2},
            {"code": "JPY", "decimal_places": 0},
        ],
        "categories": [{"id": "401", "name": "Synthetic category"}],
        "budgets": [{"id": "501", "name": "Synthetic budget"}],
        "checks": [],
    }


def ledger_v1(*checks: dict[str, Any], accounts_complete: bool | None = True) -> dict[str, Any]:
    value = _base_catalog()
    value["checks"] = list(checks)
    if accounts_complete is not None:
        value["accounts_complete"] = accounts_complete
    return value


def ledger_v2(*checks: dict[str, Any], accounts_complete: bool | None = True) -> dict[str, Any]:
    value = ledger_v1(*checks, accounts_complete=accounts_complete)
    value["schema"] = LEDGER_SCHEMA_V2
    return value


def side(
    account_id: str = "101",
    direction: str = "out",
    amount: str = "30.00",
    currency_code: str = "CNY",
    *,
    foreign_amount: str | None = None,
    foreign_currency_code: str | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "account_id": account_id,
        "direction": direction,
        "amount": amount,
        "currency_code": currency_code,
    }
    if foreign_amount is not None:
        value["foreign_amount"] = foreign_amount
    if foreign_currency_code is not None:
        value["foreign_currency_code"] = foreign_currency_code
    return value


def journal(
    journal_id: str = "502",
    tx_type: str = "withdrawal",
    day: str = "2026-01-02",
    precision: str = "second",
    sides: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "journal_id": journal_id,
        "type": tx_type,
        "date": day,
        "precision": precision,
        "sides": sides if sides is not None else [side(), side("201", "in")],
    }


def check_not_found(
    check_id: str = "c1",
    decision_id: str = "d1",
    item_id: str = "i1",
    record_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": ["rec-r1"] if record_ids is None else record_ids,
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "not_found",
    }


def check_matched(
    check_id: str = "c2",
    decision_id: str = "d2",
    item_id: str = "i2",
    record_ids: list[str] | None = None,
    *,
    group_id: str = "601",
    journals: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": ["rec-r2"] if record_ids is None else record_ids,
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "matched",
        "group_id": group_id,
        "journals": [journal()] if journals is None else journals,
    }


def enriched_item(
    item_id: str,
    kind: str,
    refs: list[str],
    record_ids: list[str],
    event_id: str,
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "event_id": event_id,
        "item_id": item_id,
        "kind": kind,
        "refs": list(refs),
        "record_ids": list(record_ids),
    }
    value.update(extra)
    return value


def event(
    decision_id: str,
    members: list[str],
    items: list[dict[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "decision_id": decision_id,
        "members": list(members),
        "items": list(items),
        "links": [],
        "reason": "synthetic reason",
    }
    value.update(extra)
    return value


def _expect_problem(
    call: Callable[[], object],
    exit_code: int,
    *,
    code: str | None = None,
    field: str | None = None,
    ref: str | None = None,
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
    if ref is not None:
        assert problem.ref == ref
    return problem


# ---------------------------------------------------------------------------
# validate_ledger and snapshot compatibility
# ---------------------------------------------------------------------------


def test_valid_v2_and_legacy_v1_snapshots_are_accepted() -> None:
    assert validate_ledger(ledger_v2()) is None
    assert validate_ledger(ledger_v2(accounts_complete=None)) is None
    assert validate_ledger(ledger_v1()) is None
    assert validate_ledger(ledger_v1(accounts_complete=None)) is None

    # Legacy checks stay opaque to legacy /1 validation, exactly like firefly.
    legacy = ledger_v1({"anything": 1})
    assert validate_ledger(legacy) is None


@pytest.mark.parametrize("bad", [[], "ledger", None, 1])
def test_non_object_ledger_is_rejected_like_firefly(bad: object) -> None:
    _expect_problem(lambda: validate_ledger(bad), 2)  # type: ignore[arg-type]


@pytest.mark.parametrize("schema", ["t2f-ledger/1", "t2f-ledger/3", "", 2, None, True])
def test_unknown_schema_is_rejected(schema: object) -> None:
    value = ledger_v2()
    value["schema"] = schema
    _expect_problem(lambda: validate_ledger(value), 2, code="unknown_ledger_schema", field="schema")


def test_v2_root_keys_and_catalog_rules_reuse_firefly_diagnostics() -> None:
    extra = ledger_v2()
    extra["extra"] = "value"
    _expect_problem(lambda: validate_ledger(extra), 2, code="unknown_ledger_field")

    missing = ledger_v2()
    del missing["currencies"]
    _expect_problem(lambda: validate_ledger(missing), 2, code="missing_ledger_field")

    wrong_version = ledger_v2()
    wrong_version["target_versions"] = {"core": "6.7.24", "importer": "2.3.12"}
    _expect_problem(lambda: validate_ledger(wrong_version), 2, code="target_version_mismatch")

    bad_precision = ledger_v2()
    bad_precision["currencies"] = [{"code": "CNY", "decimal_places": 3}]
    _expect_problem(lambda: validate_ledger(bad_precision), 6)

    bad_accounts_complete = ledger_v2()
    bad_accounts_complete["accounts_complete"] = "yes"
    _expect_problem(lambda: validate_ledger(bad_accounts_complete), 2)


def test_project_ledger_v1_drops_only_schema_and_preserves_optional_keys() -> None:
    value = ledger_v2(check_not_found(), accounts_complete=None)
    before = deepcopy(value)
    projected = project_ledger_v1(value)
    assert "schema" not in projected
    assert "accounts_complete" not in projected
    assert projected["checks"] == value["checks"]
    assert value == before  # no input mutation
    validate_ledger(projected)
    assert project_ledger_v1(value) == project_ledger_v1(projected)

    with_complete = ledger_v2(accounts_complete=True)
    projected_complete = project_ledger_v1(with_complete)
    assert projected_complete["accounts_complete"] is True

    legacy = ledger_v1(accounts_complete=None)
    assert project_ledger_v1(legacy) == legacy

    bad = ledger_v2()
    bad["schema"] = "t2f-ledger/9"
    _expect_problem(lambda: project_ledger_v1(bad), 2, code="unknown_ledger_schema")


def test_project_ledger_v1_feeds_existing_firefly_render() -> None:
    ledger = ledger_v2()
    tx = {
        "decision_id": "d1",
        "record_ids": ["rec-r1"],
        "external_id": "t2f1_" + "a" * 64,
        "identity_scope": "batch_only",
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "date": "2026-01-02 09:30:00",
        "book_date": "",
        "time_padded": False,
        "amount": "30.00",
        "currency_code": "CNY",
        "foreign_amount": "",
        "foreign_currency_code": "",
        "description": "Synthetic",
        "category_id": "401",
        "budget_id": "501",
        "tags": ["synthetic"],
        "notes": "",
    }
    csv_bytes, config = firefly.render([tx], project_ledger_v1(ledger))
    assert csv_bytes.startswith(b'"date","description"')
    assert config["default_account"] == 101


# ---------------------------------------------------------------------------
# /2 check shape validation
# ---------------------------------------------------------------------------


def test_valid_v2_checks_include_multi_journal_transfer_and_foreign_sides() -> None:
    not_found = check_not_found()
    single = check_matched()
    multi = check_matched(
        check_id="c3",
        decision_id="d3",
        item_id="i3",
        record_ids=["rec-r3"],
        group_id="602",
        journals=[
            journal(
                "602",
                "deposit",
                "2026-01-03",
                "day",
                [
                    side("301", "out", "10.00", "USD"),
                    side("103", "in", "10.00", "USD"),
                ],
            ),
            journal(
                "603",
                "transfer",
                "2026-01-04",
                "second",
                [
                    side(
                        "101",
                        "out",
                        "72.00",
                        "CNY",
                        foreign_amount="10.00",
                        foreign_currency_code="USD",
                    ),
                    side("103", "in", "10.00", "USD"),
                ],
            ),
        ],
    )
    # EUR non-CNY currency and a multi-journal group: not limited by CSV import
    # capabilities for already-existing transactions.
    eur = check_matched(
        check_id="c4",
        decision_id="d4",
        item_id="i4",
        record_ids=["rec-r4"],
        group_id="603",
        journals=[
            journal(
                "604",
                "withdrawal",
                "2026-01-05",
                "second",
                [side("104", "out", "9.00", "EUR"), side("201", "in", "9.00", "EUR")],
            )
        ],
    )
    validate_ledger(ledger_v2(not_found, single, multi, eur))


def test_check_shape_and_unknown_override_fields_are_hard_errors() -> None:
    bad_values: list[Any] = [None, [], "check", 1]
    for bad in bad_values:
        _expect_problem(lambda bad=bad: validate_ledger(ledger_v2(bad)), 5)

    for key, value in (
        ("check_id", "1bad"),
        ("check_id", 5),
        ("decision_id", "1bad"),
        ("item_id", ""),
        ("item_id", " i1"),
        ("record_ids", []),
        ("record_ids", ["rec-r1", "rec-r1"]),
        ("record_ids", [""]),
        ("record_ids", "rec-r1"),
        ("checked_at", "2026-01-03T12:00:00"),
        ("checked_at", "not-a-time"),
        ("scope", ""),
        ("scope", "   "),
        ("scope", "x" * 2001),
        ("result", "unknown"),
    ):
        raw = check_not_found()
        raw[key] = value
        _expect_problem(lambda raw=raw: validate_ledger(ledger_v2(raw)), 5)

    unknown = check_not_found()
    unknown["override"] = True
    _expect_problem(lambda: validate_ledger(ledger_v2(unknown)), 5, code="invalid_check")

    extra_matched_field = check_not_found()
    extra_matched_field["group_id"] = "601"
    _expect_problem(lambda: validate_ledger(ledger_v2(extra_matched_field)), 5)


def test_matched_check_exact_keys_and_journal_shape() -> None:
    missing_group = check_matched()
    del missing_group["group_id"]
    _expect_problem(lambda: validate_ledger(ledger_v2(missing_group)), 5)

    old_check_level_type = check_matched()
    old_check_level_type["type"] = "withdrawal"
    _expect_problem(lambda: validate_ledger(ledger_v2(old_check_level_type)), 5)

    for key, value in (
        ("group_id", "0"),
        ("group_id", 601),
        ("journals", []),
        ("journals", "502"),
    ):
        raw = check_matched()
        raw[key] = value
        _expect_problem(lambda raw=raw: validate_ledger(ledger_v2(raw)), 5)

    for key, value in (
        ("journal_id", "0"),
        ("type", "refund"),
        ("date", "2026-1-2"),
        ("date", "2026-02-30"),
        ("precision", "minute"),
        ("sides", []),
        ("sides", "out"),
        ("extra", 1),
    ):
        raw_journal = journal()
        raw_journal[key] = value
        raw = check_matched(journals=[raw_journal])
        _expect_problem(lambda raw=raw: validate_ledger(ledger_v2(raw)), 5)

    missing_journal_key = journal()
    del missing_journal_key["sides"]
    raw = check_matched(journals=[missing_journal_key])
    _expect_problem(lambda: validate_ledger(ledger_v2(raw)), 5)


def test_side_shape_values_and_ledger_catalog_membership() -> None:
    for key, value in (
        ("account_id", "0"),
        ("account_id", 101),
        ("direction", "both"),
        ("amount", "0"),
        ("amount", "-1.00"),
        ("amount", "1e2"),
        ("amount", "1.2.3"),
        ("currency_code", "cny"),
        ("currency_code", "CN"),
        ("currency_code", "GBP"),
        ("foreign_amount", ""),
        ("foreign_currency_code", "GBP"),
    ):
        raw_side = side()
        raw_side[key] = value
        raw = check_matched(journals=[journal(sides=[raw_side, side("201", "in")])])
        _expect_problem(lambda raw=raw: validate_ledger(ledger_v2(raw)), 5)

    unknown_account = side("999")
    raw = check_matched(journals=[journal(sides=[unknown_account, side("201", "in")])])
    _expect_problem(
        lambda: validate_ledger(ledger_v2(raw)),
        5,
        code="account_mapping_missing",
        field="account_id",
    )

    incomplete_pair = side(foreign_amount="3.00")
    raw = check_matched(journals=[journal(sides=[incomplete_pair, side("201", "in")])])
    _expect_problem(lambda: validate_ledger(ledger_v2(raw)), 5, field="foreign_currency_code")

    same_foreign_currency = side(foreign_amount="3.00", foreign_currency_code="CNY")
    raw = check_matched(journals=[journal(sides=[same_foreign_currency, side("201", "in")])])
    _expect_problem(lambda: validate_ledger(ledger_v2(raw)), 5, field="foreign_currency_code")

    extra_side_key = side()
    extra_side_key["approved"] = "override"
    raw = check_matched(journals=[journal(sides=[extra_side_key, side("201", "in")])])
    _expect_problem(lambda: validate_ledger(ledger_v2(raw)), 5)


def test_transfer_journal_requires_out_and_in_sides_on_distinct_accounts() -> None:
    transfer_one_side = journal("502", "transfer", sides=[side("101", "out", "72.00", "CNY")])
    _expect_problem(
        lambda: validate_ledger(ledger_v2(check_matched(journals=[transfer_one_side]))),
        5,
        field="sides",
    )

    same_account = journal(
        "502",
        "transfer",
        sides=[side("101", "out", "30.00"), side("101", "in", "30.00")],
    )
    _expect_problem(
        lambda: validate_ledger(ledger_v2(check_matched(journals=[same_account]))),
        5,
        field="sides",
    )

    good = journal(
        "502",
        "transfer",
        sides=[
            side(
                "101",
                "out",
                "72.00",
                "CNY",
                foreign_amount="10.00",
                foreign_currency_code="USD",
            ),
            side("103", "in", "10.00", "USD"),
        ],
    )
    validate_ledger(ledger_v2(check_matched(journals=[good])))


def test_duplicate_side_slot_and_journal_ids_are_hard_errors() -> None:
    duplicated_slot = journal(sides=[side("101", "out"), side("101", "out", "1.00")])
    _expect_problem(
        lambda: validate_ledger(ledger_v2(check_matched(journals=[duplicated_slot]))),
        5,
        field="sides",
    )

    duplicate_journal_in_check = check_matched(
        journals=[
            journal("502"),
            journal(
                "502",
                "deposit",
                sides=[
                    side("301", "out", "10.00", "USD"),
                    side("103", "in", "10.00", "USD"),
                ],
            ),
        ]
    )
    _expect_problem(
        lambda: validate_ledger(ledger_v2(duplicate_journal_in_check)),
        5,
        code="duplicate_existing_journal",
        field="journal_id",
    )

    duplicate_check_id = ledger_v2(
        check_not_found("c1", "d1", "i1"),
        check_not_found("c1", "d2", "i2", ["rec-r2"]),
    )
    _expect_problem(
        lambda: validate_ledger(duplicate_check_id),
        5,
        code="duplicate_check_id",
        field="check_id",
    )

    duplicate_binding = ledger_v2(
        check_not_found("c1", "d1", "i1"),
        check_not_found("c2", "d1", "i1"),
    )
    _expect_problem(
        lambda: validate_ledger(duplicate_binding),
        5,
        code="duplicate_check",
        field="item_id",
    )

    partial_group = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601"),
        check_matched("c2", "d2", "i2", ["rec-r2"], group_id="601", journals=[journal("503")]),
    )
    _expect_problem(
        lambda: validate_ledger(partial_group),
        5,
        code="group_journals_mismatch",
        field="journals",
    )

    duplicate_journal_global = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601"),
        check_matched("c2", "d2", "i2", ["rec-r2"], group_id="602"),
    )
    _expect_problem(
        lambda: validate_ledger(duplicate_journal_global),
        5,
        code="duplicate_existing_journal",
        field="journal_id",
    )


# ---------------------------------------------------------------------------
# check_item
# ---------------------------------------------------------------------------


def _simple_new_event() -> tuple[dict[str, Any], dict[str, Any]]:
    item = enriched_item("i1", "new", ["r1"], ["rec-r1"], "d1")
    return item, event("d1", ["r1"], [item])


def _simple_existing_event(
    item_id: str = "i2",
    decision_id: str = "d2",
    ref: str = "r2",
    *,
    group_id: str = "601",
    journal_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    extra: dict[str, Any] = {"existing_group_id": group_id}
    if journal_id is not None:
        extra["existing_journal_id"] = journal_id
    item = enriched_item(item_id, "existing", [ref], [f"rec-{ref}"], decision_id, **extra)
    return item, event(decision_id, [ref], [item])


def test_check_item_not_found_proof_and_missing_check() -> None:
    item, ev = _simple_new_event()
    ledger = ledger_v2(check_not_found())
    proof = check_item(item, ev, ledger)
    assert proof == {
        "result": "not_found",
        "check_id": "c1",
        "decision_id": "d1",
        "item_id": "i1",
        "record_ids": ["rec-r1"],
    }

    _expect_problem(
        lambda: check_item(item, ev, ledger_v2()),
        6,
        code="missing_check",
        ref="d1",
        field="item_id",
    )

    # Record IDs are normalised sorted in the proof.
    unsorted = ledger_v2(check_not_found(record_ids=["rec-z", "rec-a"]))
    item2 = enriched_item("i1", "new", ["r1"], ["rec-a", "rec-z"], "d1")
    ev2 = event("d1", ["r1"], [item2])
    proof2 = check_item(item2, ev2, unsorted)
    assert proof2 is not None
    assert proof2["record_ids"] == ["rec-a", "rec-z"]


def test_check_item_matched_proof_sorts_journals_and_sides() -> None:
    item, ev = _simple_existing_event(journal_id="602")
    journals = [
        journal(
            "610",
            "transfer",
            "2026-01-03",
            "day",
            [
                side("103", "in", "10.00", "USD"),
                side(
                    "101",
                    "out",
                    "72.00",
                    "CNY",
                    foreign_amount="10.00",
                    foreign_currency_code="USD",
                ),
            ],
        ),
        journal(
            "602",
            "withdrawal",
            "2026-01-02",
            "second",
            [side("201", "in"), side("101", "out")],
        ),
    ]
    ledger = ledger_v2(check_matched(journals=journals))
    proof = check_item(item, ev, ledger)
    assert proof is not None
    assert proof["result"] == "matched"
    assert proof["group_id"] == "601"
    assert [entry["journal_id"] for entry in proof["journals"]] == ["602", "610"]
    first_sides = proof["journals"][0]["sides"]
    assert first_sides == [
        {"account_id": "101", "direction": "out", "amount": "30.00", "currency_code": "CNY"},
        {"account_id": "201", "direction": "in", "amount": "30.00", "currency_code": "CNY"},
    ]
    foreign_sides = proof["journals"][1]["sides"]
    assert foreign_sides[0] == {
        "account_id": "101",
        "direction": "out",
        "amount": "72.00",
        "currency_code": "CNY",
        "foreign_amount": "10.00",
        "foreign_currency_code": "USD",
    }
    assert foreign_sides[1]["account_id"] == "103"


def test_check_item_result_record_group_and_journal_binding_mismatches() -> None:
    item, ev = _simple_new_event()
    _expect_problem(
        lambda: check_item(item, ev, ledger_v2(check_matched("c1", "d1", "i1"))),
        5,
        code="check_result_mismatch",
        field="result",
    )
    _expect_problem(
        lambda: check_item(item, ev, ledger_v2(check_not_found(record_ids=["rec-other"]))),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )

    existing_item, existing_ev = _simple_existing_event()
    _expect_problem(
        lambda: check_item(
            existing_item, existing_ev, ledger_v2(check_not_found("c2", "d2", "i2"))
        ),
        5,
        code="check_result_mismatch",
    )
    _expect_problem(
        lambda: check_item(
            existing_item,
            existing_ev,
            ledger_v2(check_matched(group_id="999")),
        ),
        5,
        code="check_group_mismatch",
        field="existing_group_id",
    )

    explicit_item, explicit_ev = _simple_existing_event(journal_id="777")
    _expect_problem(
        lambda: check_item(explicit_item, explicit_ev, ledger_v2(check_matched())),
        5,
        code="check_journal_mismatch",
        field="existing_journal_id",
    )


def test_check_item_ambiguous_matched_side_requires_explicit_journal_for_multi_journal() -> None:
    multi = check_matched(
        journals=[
            journal("602", "withdrawal"),
            journal(
                "603",
                "deposit",
                sides=[
                    side("301", "out", "10.00", "USD"),
                    side("103", "in", "10.00", "USD"),
                ],
            ),
        ]
    )
    item, ev = _simple_existing_event()
    _expect_problem(
        lambda: check_item(item, ev, ledger_v2(multi)),
        6,
        code="ambiguous_matched_side",
        field="existing_journal_id",
    )

    explicit_item, explicit_ev = _simple_existing_event(journal_id="603")
    proof = check_item(explicit_item, explicit_ev, ledger_v2(multi))
    assert proof is not None
    assert [entry["journal_id"] for entry in proof["journals"]] == ["602", "603"]

    single_item, single_ev = _simple_existing_event()
    assert check_item(single_item, single_ev, ledger_v2(check_matched())) is not None


def test_check_item_no_check_kinds_return_none_and_reject_extra_checks() -> None:
    for kind in ("write_off", "no_movement", "pending"):
        item = enriched_item("i1", kind, ["r1"], ["rec-r1"], "d1")
        ev = event("d1", ["r1"], [item])
        assert check_item(item, ev, ledger_v2()) is None
        _expect_problem(
            lambda item=item, ev=ev: check_item(item, ev, ledger_v2(check_not_found())),
            5,
            code="unbound_check",
            field="item_id",
        )


def test_check_item_shape_and_enrichment_bindings_are_hard_errors() -> None:
    item, ev = _simple_new_event()
    bad_event_id = dict(item, event_id="d9")
    ev_with_item = event("d1", ["r1"], [bad_event_id])
    _expect_problem(
        lambda: check_item(bad_event_id, ev_with_item, ledger_v2(check_not_found())),
        5,
        code="check_binding_mismatch",
        field="event_id",
    )

    for key, value in (
        ("event_id", None),
        ("item_id", ""),
        ("kind", "unknown"),
        ("refs", []),
        ("refs", ["r1", "r1"]),
        ("record_ids", []),
        ("record_ids", ["rec-r1", "rec-r1"]),
    ):
        bad = dict(item)
        bad[key] = value
        event_items = [bad]
        bad_ev = event("d1", ["r1"], event_items)
        _expect_problem(
            lambda bad=bad, bad_ev=bad_ev: check_item(bad, bad_ev, ledger_v2(check_not_found())),
            5,
        )

    foreign_ref = dict(item, refs=["r2"])
    foreign_ev = event("d1", ["r1"], [foreign_ref])
    _expect_problem(
        lambda: check_item(foreign_ref, foreign_ev, ledger_v2(check_not_found())),
        5,
        code="check_binding_mismatch",
        field="refs",
    )

    # Item must be the enriched copy of the item listed in the event.
    other_listing = dict(item, kind="existing")
    ev_other = event("d1", ["r1"], [other_listing])
    _expect_problem(
        lambda: check_item(item, ev_other, ledger_v2(check_not_found())),
        5,
        code="check_binding_mismatch",
    )

    no_listing = event("d1", ["r1"], [enriched_item("i9", "new", ["r1"], ["rec-r9"], "d1")])
    _expect_problem(
        lambda: check_item(item, no_listing, ledger_v2(check_not_found())),
        5,
        code="check_binding_mismatch",
    )

    existing_item, existing_ev = _simple_existing_event()
    bad_group = dict(existing_item)
    del bad_group["existing_group_id"]
    bad_group_ev = event("d2", ["r2"], [bad_group])
    _expect_problem(
        lambda: check_item(bad_group, bad_group_ev, ledger_v2(check_matched())),
        5,
        field="existing_group_id",
    )

    bad_journal = dict(existing_item, existing_journal_id="0")
    bad_journal_ev = event("d2", ["r2"], [bad_journal])
    _expect_problem(
        lambda: check_item(bad_journal, bad_journal_ev, ledger_v2(check_matched())),
        5,
        field="existing_journal_id",
    )


def test_check_item_requires_v2_snapshot_for_per_item_facts() -> None:
    item, ev = _simple_new_event()
    _expect_problem(
        lambda: check_item(item, ev, ledger_v1()),
        6,
        code="ledger_facts_insufficient",
        field="schema",
    )
    bad_schema = ledger_v2()
    bad_schema["schema"] = "t2f-ledger/9"
    _expect_problem(lambda: check_item(item, ev, bad_schema), 2, code="unknown_ledger_schema")


# ---------------------------------------------------------------------------
# check_batch
# ---------------------------------------------------------------------------


def test_check_batch_returns_proofs_and_omits_missing_check_items() -> None:
    new_item, new_ev = _simple_new_event()
    existing_item, existing_ev = _simple_existing_event()
    missing_item = enriched_item("i3", "new", ["r3"], ["rec-r3"], "d3")
    missing_ev = event("d3", ["r3"], [missing_item])

    ledger = ledger_v2(
        check_not_found("c1", "d1", "i1", ["rec-r1"]),
        check_matched("c2", "d2", "i2", ["rec-r2"]),
    )
    proofs = check_batch([new_ev, existing_ev, missing_ev], ledger)
    assert set(proofs) == {"d1/i1", "d2/i2"}
    assert proofs["d1/i1"]["result"] == "not_found"
    assert proofs["d2/i2"]["result"] == "matched"


def test_check_batch_omits_ambiguous_multi_journal_existing_item() -> None:
    multi = check_matched(
        journals=[
            journal("602", "withdrawal"),
            journal(
                "603",
                "deposit",
                sides=[
                    side("301", "out", "10.00", "USD"),
                    side("103", "in", "10.00", "USD"),
                ],
            ),
        ]
    )
    item, ev = _simple_existing_event()
    assert check_batch([ev], ledger_v2(multi)) == {}
    _expect_problem(
        lambda: check_item(item, ev, ledger_v2(multi)),
        6,
        code="ambiguous_matched_side",
        field="existing_journal_id",
    )

    explicit_item, explicit_ev = _simple_existing_event(journal_id="603")
    assert check_batch([explicit_ev], ledger_v2(multi))["d2/i2"]["group_id"] == "601"
    assert explicit_item["existing_journal_id"] == "603"


def test_check_batch_allows_net_item_extra_fields_and_requires_full_evidence() -> None:
    net_item = enriched_item(
        "i1",
        "new",
        ["r1", "r2", "r3"],
        ["rec-r1", "rec-r2", "rec-r3"],
        "d1",
        offsets=["i9"],
        received_from=["r2"],
        fee_items=["f1"],
        basis={"kind": "net"},
    )
    ev = event("d1", ["r1", "r2", "r3"], [net_item])
    full_check = check_not_found("c1", "d1", "i1", ["rec-r3", "rec-r1", "rec-r2"])
    proofs = check_batch([ev], ledger_v2(full_check))
    assert proofs["d1/i1"]["record_ids"] == ["rec-r1", "rec-r2", "rec-r3"]

    partial = check_not_found("c1", "d1", "i1", ["rec-r1"])
    _expect_problem(
        lambda: check_batch([ev], ledger_v2(partial)),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )


def test_check_batch_accepts_write_off_netting_items_with_full_coverage() -> None:
    new_item = enriched_item("i1", "new", ["r1"], ["rec-r1"], "d1")
    write_off = enriched_item(
        "i2",
        "write_off",
        ["r2", "r3"],
        ["rec-r2", "rec-r3"],
        "d1",
        offsets=["i1"],
        relation="opposite",
    )
    ev = event("d1", ["r1", "r2", "r3"], [new_item, write_off])
    proofs = check_batch([ev], ledger_v2(check_not_found("c1", "d1", "i1", ["rec-r1"])))
    assert set(proofs) == {"d1/i1"}

    # Every absorbed original record is still protected against duplicate claims.
    duplicate_event = event(
        "d2",
        ["r4"],
        [enriched_item("i4", "new", ["r4"], ["rec-r2"], "d2")],
    )
    _expect_problem(
        lambda: check_batch(
            [ev, duplicate_event],
            ledger_v2(
                check_not_found("c1", "d1", "i1", ["rec-r1"]),
                check_not_found("c2", "d2", "i4", ["rec-r2"]),
            ),
        ),
        5,
        code="duplicate_check_record_ids",
    )


def test_check_batch_event_pending_may_have_no_items() -> None:
    pending_event = event(
        "d1",
        ["r1"],
        [],
        pending={"code": "needs_confirmation", "reason": "synthetic"},
    )
    assert check_batch([pending_event], ledger_v2()) == {}
    _expect_problem(
        lambda: check_batch([event("d1", ["r1"], [])], ledger_v2()),
        5,
        code="invalid_event",
    )


def test_check_batch_rejects_unbound_extra_checks_and_checks_on_no_check_items() -> None:
    new_item, new_ev = _simple_new_event()
    ledger = ledger_v2(
        check_not_found("c1", "d1", "i1", ["rec-r1"]),
        check_not_found("c2", "d9", "i9", ["rec-r9"]),
    )
    _expect_problem(lambda: check_batch([new_ev], ledger), 5, code="unbound_check", field="item_id")

    pending_item = enriched_item("i1", "pending", ["r1"], ["rec-r1"], "d1")
    pending_ev = event("d1", ["r1"], [pending_item])
    _expect_problem(
        lambda: check_batch([pending_ev], ledger_v2(check_not_found())),
        5,
        code="unbound_check",
        field="item_id",
    )


def test_check_batch_rejects_duplicate_checks_and_global_claims() -> None:
    new_item, new_ev = _simple_new_event()
    # Duplicate check_id and duplicate binding are rejected globally.
    _expect_problem(
        lambda: check_batch(
            [new_ev],
            ledger_v2(
                check_not_found("c1", "d1", "i1", ["rec-r1"]),
                check_not_found("c1", "d2", "i2", ["rec-r2"]),
            ),
        ),
        5,
        code="duplicate_check_id",
    )

    existing_a, ev_a = _simple_existing_event("i2", "d2", "r2", group_id="601")
    existing_b, ev_b = _simple_existing_event("i3", "d3", "r3", group_id="601")
    _expect_problem(
        lambda: check_batch(
            [ev_a, ev_b],
            ledger_v2(
                check_matched("c2", "d2", "i2", ["rec-r2"], group_id="601"),
                check_matched("c3", "d3", "i3", ["rec-r3"], group_id="601"),
            ),
        ),
        5,
        code="duplicate_existing_journal",
        field="existing_journal_id",
    )

    existing_c, ev_c = _simple_existing_event("i4", "d4", "r4", group_id="602", journal_id="502")
    existing_d, ev_d = _simple_existing_event("i5", "d5", "r5", group_id="603", journal_id="502")
    _expect_problem(
        lambda: check_batch(
            [ev_a, ev_c, ev_d],
            ledger_v2(
                check_matched("c2", "d2", "i2", ["rec-r2"], group_id="601"),
                check_matched("c4", "d4", "i4", ["rec-r4"], group_id="602"),
                check_matched(
                    "c5",
                    "d5",
                    "i5",
                    ["rec-r5"],
                    group_id="603",
                    journals=[journal("502")],
                ),
            ),
        ),
        5,
        code="duplicate_existing_journal",
    )
    # existing_a/b/c/d variables exist solely to keep event fixtures explicit.
    assert existing_a and existing_b and existing_c and existing_d
    assert ev_a and ev_b and ev_c and ev_d


def test_check_batch_detects_cross_check_record_overlap_and_result_mismatch() -> None:
    item_a, ev_a = _simple_new_event()
    item_b = enriched_item("i2", "new", ["r2"], ["rec-r1"], "d2")
    ev_b = event("d2", ["r2"], [item_b])
    _expect_problem(
        lambda: check_batch(
            [ev_a, ev_b],
            ledger_v2(
                check_not_found("c1", "d1", "i1", ["rec-r1"]),
                check_not_found("c2", "d2", "i2", ["rec-r1"]),
            ),
        ),
        5,
        code="duplicate_check_record_ids",
    )

    existing_item, existing_ev = _simple_existing_event()
    _expect_problem(
        lambda: check_batch(
            [existing_ev],
            ledger_v2(check_not_found("c2", "d2", "i2", ["rec-r2"])),
        ),
        5,
        code="check_result_mismatch",
    )


def test_check_batch_rejects_duplicate_event_item_and_member_claims() -> None:
    item_a = enriched_item("i1", "new", ["r1"], ["rec-r1"], "d1")
    item_b = enriched_item("i2", "new", ["r1"], ["rec-r2"], "d1")
    duplicate_refs = event("d1", ["r1"], [item_a, item_b])
    _expect_problem(
        lambda: check_batch(
            [duplicate_refs],
            ledger_v2(
                check_not_found("c1", "d1", "i1", ["rec-r1"]),
                check_not_found("c2", "d1", "i2", ["rec-r2"]),
            ),
        ),
        5,
        code="duplicate_member_claim",
    )

    missing_member = event("d1", ["r1", "r2"], [item_a])
    _expect_problem(
        lambda: check_batch([missing_member], ledger_v2(check_not_found())),
        5,
        code="uncovered_member",
    )

    uncovered = event("d1", ["r1", "r2"], [item_a])
    _expect_problem(
        lambda: check_batch([uncovered], ledger_v2(check_not_found())),
        5,
        code="uncovered_member",
    )

    # Duplicate item ids inside an event are hard errors even when ref sets differ.
    item_dup_id_a = enriched_item("i1", "new", ["r1"], ["rec-r1"], "d1")
    item_dup_id_b = enriched_item("i1", "new", ["r2"], ["rec-r2"], "d1")
    duplicate_item_id = event("d1", ["r1", "r2"], [item_dup_id_a, item_dup_id_b])
    _expect_problem(
        lambda: check_batch([duplicate_item_id], ledger_v2()),
        5,
        code="duplicate_item_id",
    )


# ---------------------------------------------------------------------------
# Complete /2 journal sides, account roles, balances and primary/foreign split
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tx_type", "sides"),
    [
        ("withdrawal", [side("101", "out", "100.00", "CNY")]),
        (
            "withdrawal",
            [side("101", "out", "100.00", "CNY"), side("201", "out", "100.00", "CNY")],
        ),
        (
            "withdrawal",
            [side("101", "out", "100.00", "CNY"), side("201", "in", "99.99", "CNY")],
        ),
        (
            "withdrawal",
            [side("201", "out", "100.00", "CNY"), side("101", "in", "100.00", "CNY")],
        ),
        (
            "withdrawal",
            [side("101", "out", "100.00", "CNY"), side("301", "in", "100.00", "CNY")],
        ),
        ("deposit", [side("103", "in", "10.00", "USD")]),
        (
            "deposit",
            [side("301", "out", "10.00", "USD"), side("103", "out", "10.00", "USD")],
        ),
        (
            "deposit",
            [side("301", "out", "10.00", "USD"), side("103", "in", "9.99", "USD")],
        ),
        (
            "deposit",
            [side("101", "out", "30.00", "CNY"), side("201", "in", "30.00", "CNY")],
        ),
        (
            "deposit",
            [side("301", "out", "10.00", "CNY"), side("103", "in", "10.00", "CNY")],
        ),
        (
            "transfer",
            [side("101", "out", "30.00", "CNY"), side("201", "in", "30.00", "CNY")],
        ),
        (
            "transfer",
            [side("101", "out", "30.00", "CNY"), side("102", "in", "29.00", "CNY")],
        ),
        (
            "transfer",
            [side("101", "out", "30.00", "CNY"), side("103", "in", "30.00", "CNY")],
        ),
    ],
)
def test_every_journal_requires_complete_sides_roles_and_exact_balance(
    tx_type: str, sides: list[dict[str, Any]]
) -> None:
    bad_journal = journal("502", tx_type, sides=sides)
    _expect_problem(
        lambda: validate_ledger(ledger_v2(check_matched(journals=[bad_journal]))),
        5,
        code="invalid_check",
        field="sides",
    )


def test_primary_foreign_currency_accounting_accepts_and_rejects_correctly() -> None:
    def checked(sides: list[dict[str, Any]], tx_type: str = "withdrawal") -> dict[str, Any]:
        return ledger_v2(check_matched(journals=[journal("502", tx_type, sides=sides)]))

    foreign_one_side = [
        side(
            "101",
            "out",
            "100.00",
            "CNY",
            foreign_amount="15.00",
            foreign_currency_code="USD",
        ),
        side("201", "in", "100.00", "CNY"),
    ]
    validate_ledger(checked(foreign_one_side))

    foreign_both_sides = [
        side(
            "101",
            "out",
            "100.00",
            "CNY",
            foreign_amount="15.00",
            foreign_currency_code="USD",
        ),
        side(
            "201",
            "in",
            "100.00",
            "CNY",
            foreign_amount="15.00",
            foreign_currency_code="USD",
        ),
    ]
    validate_ledger(checked(foreign_both_sides))

    conflicting_foreign = [
        side(
            "101",
            "out",
            "100.00",
            "CNY",
            foreign_amount="15.00",
            foreign_currency_code="USD",
        ),
        side(
            "201",
            "in",
            "100.00",
            "CNY",
            foreign_amount="16.00",
            foreign_currency_code="USD",
        ),
    ]
    _expect_problem(lambda: validate_ledger(checked(conflicting_foreign)), 5)

    # Dual-currency expense: primary sides differ, linked by the explicit foreign quote.
    linked_dual = [
        side(
            "101",
            "out",
            "100.00",
            "CNY",
            foreign_amount="15.00",
            foreign_currency_code="USD",
        ),
        side("201", "in", "15.00", "USD"),
    ]
    validate_ledger(checked(linked_dual))

    unlinked_dual = [
        side("101", "out", "100.00", "CNY"),
        side("201", "in", "15.00", "USD"),
    ]
    _expect_problem(lambda: validate_ledger(checked(unlinked_dual)), 5)

    mismatched_foreign_amount = [
        side(
            "101",
            "out",
            "100.00",
            "CNY",
            foreign_amount="14.00",
            foreign_currency_code="USD",
        ),
        side("201", "in", "15.00", "USD"),
    ]
    _expect_problem(lambda: validate_ledger(checked(mismatched_foreign_amount)), 5)

    # Swapping main and foreign currencies on an asset side contradicts the account currency.
    swapped_primary = [
        side(
            "101",
            "out",
            "15.00",
            "USD",
            foreign_amount="100.00",
            foreign_currency_code="CNY",
        ),
        side("201", "in", "100.00", "CNY"),
    ]
    _expect_problem(lambda: validate_ledger(checked(swapped_primary)), 5)

    # Cross-currency transfer can be linked from either side, but never without a quote.
    linked_transfer = [
        side(
            "101",
            "out",
            "72.00",
            "CNY",
            foreign_amount="10.00",
            foreign_currency_code="USD",
        ),
        side("103", "in", "10.00", "USD"),
    ]
    validate_ledger(checked(linked_transfer, "transfer"))

    reverse_linked_transfer = [
        side("101", "out", "72.00", "CNY"),
        side(
            "103",
            "in",
            "10.00",
            "USD",
            foreign_amount="72.00",
            foreign_currency_code="CNY",
        ),
    ]
    validate_ledger(checked(reverse_linked_transfer, "transfer"))

    unlinked_transfer = [
        side("101", "out", "72.00", "CNY"),
        side("103", "in", "10.00", "USD"),
    ]
    _expect_problem(lambda: validate_ledger(checked(unlinked_transfer, "transfer")), 5)

    wrong_quote_transfer = [
        side(
            "101",
            "out",
            "72.00",
            "CNY",
            foreign_amount="10.00",
            foreign_currency_code="EUR",
        ),
        side("103", "in", "10.00", "USD"),
    ]
    _expect_problem(lambda: validate_ledger(checked(wrong_quote_transfer, "transfer")), 5)

    # Multiple same-currency sides balance by exact per-currency totals.
    multi_sides = [
        side("101", "out", "60.00", "CNY"),
        side("102", "out", "40.00", "CNY"),
        side("201", "in", "100.00", "CNY"),
    ]
    validate_ledger(checked(multi_sides))

    multi_sides_bad = [
        side("101", "out", "60.00", "CNY"),
        side("102", "out", "39.00", "CNY"),
        side("201", "in", "100.00", "CNY"),
    ]
    _expect_problem(lambda: validate_ledger(checked(multi_sides_bad)), 5)


def test_v1_single_side_matched_summary_cannot_be_used_as_v2() -> None:
    legacy_shape = {
        "check_id": "c2",
        "decision_id": "d2",
        "item_id": "i2",
        "record_ids": ["rec-r2"],
        "checked_at": CHECKED_AT,
        "scope": SCOPE,
        "result": "matched",
        "group_id": "601",
        "amount": "30.00",
        "currency_code": "CNY",
        "direction": "out",
    }
    _expect_problem(lambda: validate_ledger(ledger_v2(legacy_shape)), 5, code="invalid_check")

    one_sided_v2 = check_matched(
        journals=[
            journal(
                "502",
                "withdrawal",
                sides=[side("101", "out", "30.00", "CNY")],
            )
        ]
    )
    _expect_problem(lambda: validate_ledger(ledger_v2(one_sided_v2)), 5, code="invalid_check")


def test_net_and_withdrawal_kinds_use_new_not_found_semantics() -> None:
    for kind in ("net", "withdrawal"):
        item = enriched_item("i1", kind, ["r1"], ["rec-r1"], "d1")
        ev = event("d1", ["r1"], [item])
        ledger = ledger_v2(check_not_found())
        proof = check_item(item, ev, ledger)
        assert proof is not None
        assert proof["result"] == "not_found"
        assert set(check_batch([ev], ledger)) == {"d1/i1"}

        _expect_problem(
            lambda kind=kind: check_item(
                enriched_item("i1", kind, ["r1"], ["rec-r1"], "d1"),
                event("d1", ["r1"], [enriched_item("i1", kind, ["r1"], ["rec-r1"], "d1")]),
                ledger_v2(check_matched("c2", "d1", "i1", ["rec-r1"], group_id="601")),
            ),
            5,
            code="check_result_mismatch",
        )


def test_same_group_full_view_allows_distinct_explicit_journal_claims() -> None:
    journals = [
        journal("502"),
        journal(
            "503",
            "withdrawal",
            sides=[side("101", "out", "30.00", "CNY"), side("201", "in", "30.00", "CNY")],
        ),
    ]
    first_item = enriched_item(
        "i1",
        "existing",
        ["r1"],
        ["rec-r1"],
        "d1",
        existing_group_id="601",
        existing_journal_id="502",
    )
    second_item = enriched_item(
        "i2",
        "existing",
        ["r2"],
        ["rec-r2"],
        "d2",
        existing_group_id="601",
        existing_journal_id="503",
    )
    events = [
        event("d1", ["r1"], [first_item]),
        event("d2", ["r2"], [second_item]),
    ]
    # Same group may be reused only with an identical complete normalized view.
    ledger = ledger_v2(
        check_matched(
            "c1",
            "d1",
            "i1",
            ["rec-r1"],
            group_id="601",
            journals=list(reversed(journals)),
        ),
        check_matched(
            "c2",
            "d2",
            "i2",
            ["rec-r2"],
            group_id="601",
            journals=journals,
        ),
    )
    assert validate_ledger(ledger) is None
    proofs = check_batch(events, ledger)
    assert set(proofs) == {"d1/i1", "d2/i2"}
    assert proofs["d1/i1"]["group_id"] == "601"
    assert proofs["d2/i2"]["group_id"] == "601"
    assert [entry["journal_id"] for entry in proofs["d1/i1"]["journals"]] == ["502", "503"]
    assert proofs["d1/i1"]["journals"] == proofs["d2/i2"]["journals"]

    # Repeating the same journal across two items of one group is still rejected.
    duplicate_claim_item = dict(second_item, existing_journal_id="502")
    duplicate_claim_event = event("d2", ["r2"], [duplicate_claim_item])
    _expect_problem(
        lambda: check_batch([events[0], duplicate_claim_event], ledger),
        5,
        code="duplicate_existing_journal",
        field="existing_journal_id",
    )

    # A journal id not present in the verified group view is a hard mismatch.
    foreign_journal_item = dict(second_item, existing_journal_id="777")
    foreign_journal_event = event("d2", ["r2"], [foreign_journal_item])
    _expect_problem(
        lambda: check_batch([events[0], foreign_journal_event], ledger),
        5,
        code="check_journal_mismatch",
        field="existing_journal_id",
    )

    # Partial group structure on one check is rejected globally.
    partial_ledger = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601", journals=[journals[0]]),
        check_matched("c2", "d2", "i2", ["rec-r2"], group_id="601", journals=journals),
    )
    _expect_problem(
        lambda: validate_ledger(partial_ledger),
        5,
        code="group_journals_mismatch",
        field="journals",
    )

    # A journal id may not be moved to another group.
    cross_group_ledger = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601", journals=[journals[0]]),
        check_matched("c2", "d2", "i2", ["rec-r2"], group_id="602", journals=[journals[0]]),
    )
    _expect_problem(
        lambda: validate_ledger(cross_group_ledger),
        5,
        code="duplicate_existing_journal",
        field="journal_id",
    )


def test_transfer_journal_sides_cannot_be_split_into_two_claims() -> None:
    out_only = journal(
        "502",
        "transfer",
        sides=[
            side(
                "101",
                "out",
                "72.00",
                "CNY",
                foreign_amount="10.00",
                foreign_currency_code="USD",
            )
        ],
    )
    in_only = journal("503", "transfer", sides=[side("103", "in", "10.00", "USD")])
    split_ledger = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601", journals=[out_only, in_only])
    )
    _expect_problem(lambda: validate_ledger(split_ledger), 5, code="invalid_check", field="sides")

    # A valid transfer is one journal with two sides; two items cannot both claim it.
    transfer = journal(
        "502",
        "transfer",
        sides=[
            side(
                "101",
                "out",
                "72.00",
                "CNY",
                foreign_amount="10.00",
                foreign_currency_code="USD",
            ),
            side("103", "in", "10.00", "USD"),
        ],
    )
    claim_one = enriched_item(
        "i1",
        "existing",
        ["r1"],
        ["rec-r1"],
        "d1",
        existing_group_id="601",
        existing_journal_id="502",
    )
    claim_two = enriched_item(
        "i2",
        "existing",
        ["r2"],
        ["rec-r2"],
        "d2",
        existing_group_id="601",
        existing_journal_id="502",
    )
    ledger = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601", journals=[transfer]),
        check_matched("c2", "d2", "i2", ["rec-r2"], group_id="601", journals=[transfer]),
    )
    assert validate_ledger(ledger) is None
    _expect_problem(
        lambda: check_batch(
            [event("d1", ["r1"], [claim_one]), event("d2", ["r2"], [claim_two])],
            ledger,
        ),
        5,
        code="duplicate_existing_journal",
        field="existing_journal_id",
    )


def test_equal_amounts_across_independent_items_are_not_duplicate_consumption() -> None:
    item_a, ev_a = _simple_new_event()
    item_b = enriched_item("i2", "new", ["r2"], ["rec-r2"], "d2")
    ev_b = event("d2", ["r2"], [item_b])
    ledger = ledger_v2(
        check_not_found("c1", "d1", "i1", ["rec-r1"]),
        check_not_found("c2", "d2", "i2", ["rec-r2"]),
    )
    assert set(check_batch([ev_a, ev_b], ledger)) == {"d1/i1", "d2/i2"}

    existing_b = check_matched(
        "c2",
        "d2",
        "i2",
        ["rec-r2"],
        group_id="602",
        journals=[journal("503")],
    )
    existing_item_a, existing_ev_a = _simple_existing_event(
        "i1", "d1", "r1", group_id="601", journal_id="502"
    )
    existing_item_b = enriched_item(
        "i2",
        "existing",
        ["r2"],
        ["rec-r2"],
        "d2",
        existing_group_id="602",
        existing_journal_id="503",
    )
    existing_ev_b = event("d2", ["r2"], [existing_item_b])
    existing_ledger = ledger_v2(
        check_matched("c1", "d1", "i1", ["rec-r1"], group_id="601", journals=[journal("502")]),
        existing_b,
    )
    assert set(check_batch([existing_ev_a, existing_ev_b], existing_ledger)) == {
        "d1/i1",
        "d2/i2",
    }
    assert existing_item_a["item_id"] == "i1"
