"""Synthetic tests for /2 aggregate fund-income reconciliation (0.2.1).

Only invented records, accounts, checks and amounts are used here.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest

from table2firefly import reconciliation
from table2firefly.ledger import (
    LEDGER_SCHEMA_V2,
    check_batch,
    check_item,
    validate_ledger,
)
from table2firefly.models import RECORD_COLUMNS, Problem


def _record(ref: str = "r1", **fields: str) -> dict[str, str]:
    row = {column: "" for column in RECORD_COLUMNS}
    row.update(
        {
            "record_id": f"syn-record-{ref}",
            "ref": ref,
            "file_id": "syn-file-1",
            "source": "alipay",
            "variant": "synthetic",
            "source_file": "synthetic.csv",
            "occurred_at": "2026-10-01T09:30:00",
            "time_precision": "second",
            "timezone": "Asia/Shanghai",
            "amount": "0.07",
            "currency": "CNY",
            "direction": "neutral",
            "direction_raw": "不计收支",
            "transaction_id": "syn-tx-0001",
            "transaction_id_raw": "syn-tx-0001",
            "order_id": "",
            "order_id_raw": "",
            "category_raw": "投资理财",
            "counterparty_raw": "合成基金",
            "item_raw": "合成基金收益发放",
            "method_raw": "合成基金",
            "status_raw": "交易成功",
            "raw_cells_json": "[]",
            "flags_json": "[]",
        }
    )
    row.update(fields)
    return row


def _ledger(
    checks: list[dict[str, Any]] | None = None,
    *,
    accounts: list[dict[str, Any]] | None = None,
    currencies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema": LEDGER_SCHEMA_V2,
        "ledger_namespace": "synthetic-ledger",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": accounts
        if accounts is not None
        else [
            {"id": "101", "type": "asset", "name": "完全不相关名称", "currency_code": "CNY"},
            {"id": "102", "type": "asset", "name": "合成美元账户", "currency_code": "USD"},
            {"id": "201", "type": "expense", "name": "合成商户", "currency_code": None},
            {"id": "301", "type": "revenue", "name": "合成来源", "currency_code": None},
        ],
        "currencies": currencies
        if currencies is not None
        else [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
            {"code": "JPY", "decimal_places": 0},
        ],
        "categories": [{"id": "501", "name": "合成分类"}],
        "budgets": [{"id": "601", "name": "合成预算"}],
        "checks": list(checks or []),
        "accounts_complete": True,
    }


def _item(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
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
    value.update(overrides)
    return value


def _enriched(
    kind: str,
    refs: list[str],
    record_ids: list[str],
    event_id: str = "e1",
    **extra: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "event_id": event_id,
        "item_id": "i1",
        "kind": kind,
        "refs": list(refs),
        "record_ids": list(record_ids),
    }
    value.update(extra)
    return value


def _event(
    items: list[dict[str, Any]], *, decision_id: str = "e1", members: list[str] | None = None
) -> dict[str, Any]:
    return {
        "decision_id": decision_id,
        "members": members if members is not None else ["r1"],
        "items": list(items),
        "links": [],
        "links_complete": True,
        "reason": "synthetic",
    }


def _check_not_found(
    *,
    check_id: str = "c1",
    decision_id: str = "e1",
    item_id: str = "i1",
    record_ids: list[str] | None = None,
    order_record_ids: Any = None,
    include_order: bool = False,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": ["syn-record-r1"] if record_ids is None else list(record_ids),
        "checked_at": "2026-10-02T12:00:00+08:00",
        "scope": "synthetic offline ledger scope",
        "result": "not_found",
    }
    if include_order:
        value["order_record_ids"] = order_record_ids
    return value


def _check_asset_reviewed(
    *,
    asset_account_id: Any = "101",
    policy: Any = "aggregate_fund_income",
) -> dict[str, Any]:
    return {
        "check_id": "ca",
        "decision_id": "e1",
        "item_id": "i1",
        "record_ids": ["syn-record-r1"],
        "checked_at": "2026-10-02T12:00:00+08:00",
        "scope": "synthetic offline ledger scope",
        "result": "asset_reviewed",
        "asset_account_id": asset_account_id,
        "policy": policy,
    }


def _check_matched() -> dict[str, Any]:
    return {
        "check_id": "cm",
        "decision_id": "e1",
        "item_id": "i1",
        "record_ids": ["syn-record-r1"],
        "checked_at": "2026-10-02T12:00:00+08:00",
        "scope": "synthetic offline ledger scope",
        "result": "matched",
        "group_id": "601",
        "journals": [
            {
                "journal_id": "502",
                "type": "withdrawal",
                "date": "2026-10-01",
                "precision": "second",
                "sides": [
                    {
                        "account_id": "101",
                        "direction": "out",
                        "amount": "1.00",
                        "currency_code": "CNY",
                    },
                    {
                        "account_id": "201",
                        "direction": "in",
                        "amount": "1.00",
                        "currency_code": "CNY",
                    },
                ],
            }
        ],
    }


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
    assert isinstance(problem.field, str)
    assert isinstance(problem.ref, str)
    if code is not None:
        assert problem.code == code
    if field is not None:
        assert problem.field == field
    if ref is not None:
        assert problem.ref == ref
    return problem


# ---------------------------------------------------------------------------
# validate_shape
# ---------------------------------------------------------------------------


def test_validate_shape_accepts_exact_item_and_rejects_extra_or_missing_fields() -> None:
    assert reconciliation.validate_shape(_item()) is None

    for extra in ("anchor", "transaction", "offsets", "outputs", "approved"):
        _expect_problem(
            lambda extra=extra: reconciliation.validate_shape(_item(**{extra: True})),
            5,
            code="invalid_reconciliation",
        )
    for key in ("item_id", "kind", "refs", "primary", "amount_from", "asset_account_id"):
        bad = _item()
        del bad[key]
        _expect_problem(
            lambda bad=bad: reconciliation.validate_shape(bad),
            5,
            code="invalid_reconciliation",
            field=key,
        )


def test_validate_shape_rejects_bad_item_refs_amount_account_policy_and_basis() -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        (_item(item_id=""), "item_id"),
        (_item(item_id=" i1"), "item_id"),
        (_item(item_id="i\x00"), "item_id"),
        (_item(kind="new"), "kind"),
        (_item(refs=[]), "refs"),
        (_item(refs=["r1", "r2"]), "refs"),
        (_item(refs=["1r"]), "refs"),
        (_item(primary="r2"), "primary"),
        (_item(amount_from="r2.amount"), "amount_from"),
        (_item(amount_from="r1.actual_amount"), "amount_from"),
        (_item(amount_from="r1.amount_raw"), "amount_from"),
        (_item(asset_account_id="0"), "asset_account_id"),
        (_item(asset_account_id=101), "asset_account_id"),
        (_item(policy="other"), "policy"),
    ]
    for item, field in cases:
        _expect_problem(
            lambda item=item: reconciliation.validate_shape(item),
            5,
            code="invalid_reconciliation",
            field=field,
        )

    bad_basis: list[dict[str, Any]] = [
        {"field": "item_raw", "equals": "合成基金收益发放"},
        {
            "field": "item_raw",
            "equals": "合成基金收益发放",
            "semantic": "fund_income",
            "approved": True,
        },
        {"field": "status_raw", "equals": "合成基金收益发放", "semantic": "fund_income"},
        {"field": "item_raw", "equals": "合成基金收益发放", "semantic": "other"},
        {"field": "item_raw", "equals": "", "semantic": "fund_income"},
        {"field": "item_raw", "equals": "合成基金发放", "semantic": "fund_income"},
    ]
    for basis in bad_basis:
        _expect_problem(lambda basis=basis: reconciliation.validate_shape(_item(basis=basis)), 5)


# ---------------------------------------------------------------------------
# ledger /2 asset_reviewed and equivalent_set checks
# ---------------------------------------------------------------------------


def test_asset_reviewed_check_binds_reconciliation_only_and_proof_is_canonical() -> None:
    check = _check_asset_reviewed()
    value = _ledger([check])
    assert validate_ledger(value) is None
    item = _enriched(
        "reconciliation_only",
        ["r1"],
        ["syn-record-r1"],
        asset_account_id="101",
        policy="aggregate_fund_income",
    )
    event = _event([item])
    expected = {
        "result": "asset_reviewed",
        "check_id": "ca",
        "decision_id": "e1",
        "item_id": "i1",
        "record_ids": ["syn-record-r1"],
        "checked_at": "2026-10-02T12:00:00+08:00",
        "scope": "synthetic offline ledger scope",
        "asset_account_id": "101",
        "policy": "aggregate_fund_income",
    }
    assert check_item(item, event, value) == expected
    assert check_batch([event], value) == {"e1/i1": expected}
    assert (
        check_batch(
            [
                _event(
                    [
                        _enriched(
                            "reconciliation_only",
                            ["r1"],
                            ["syn-record-r1"],
                            asset_account_id="101",
                            policy="aggregate_fund_income",
                        )
                    ]
                )
            ],
            _ledger(),
        )
        == {}
    )


def test_old_not_found_proof_is_unchanged_and_missing_reconciliation_check_is_six() -> None:
    new_item = _enriched("new", ["r1"], ["syn-record-r1"])
    new_event = _event([new_item])
    proof = check_item(new_item, new_event, _ledger([_check_not_found()]))
    assert proof == {
        "result": "not_found",
        "check_id": "c1",
        "decision_id": "e1",
        "item_id": "i1",
        "record_ids": ["syn-record-r1"],
    }
    recon_item = _enriched(
        "reconciliation_only",
        ["r1"],
        ["syn-record-r1"],
        asset_account_id="101",
        policy="aggregate_fund_income",
    )
    recon_event = _event([recon_item])
    _expect_problem(
        lambda: check_item(recon_item, recon_event, _ledger()),
        6,
        code="missing_check",
        field="item_id",
    )


def test_asset_reviewed_check_shape_and_known_role_errors() -> None:
    good = _check_asset_reviewed()
    mutations: list[dict[str, Any]] = []
    for key in ("policy", "asset_account_id", "checked_at", "scope"):
        bad = deepcopy(good)
        del bad[key]
        mutations.append(bad)
    for key, value in (
        ("policy", "other"),
        ("policy", 1),
        ("asset_account_id", "0"),
        ("asset_account_id", 101),
        ("asset_account_id", "201"),
        ("checked_at", "2026-10-02 12:00:00"),
        ("scope", ""),
        ("group_id", "601"),
        ("journals", []),
        ("order_record_ids", ["syn-record-r1"]),
        ("approved", True),
    ):
        bad = deepcopy(good)
        bad[key] = value
        mutations.append(bad)
    for bad in mutations:
        _expect_problem(lambda bad=bad: validate_ledger(_ledger([bad])), 5)

    unknown = _check_asset_reviewed(asset_account_id="999")
    assert validate_ledger(_ledger([unknown])) is None
    item = _enriched(
        "reconciliation_only",
        ["r1"],
        ["syn-record-r1"],
        asset_account_id="999",
        policy="aggregate_fund_income",
    )
    assert check_item(item, _event([item]), _ledger([unknown])) is not None
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="999"), {"r1": _record()}, _ledger()),
        6,
        code="account_unmapped",
        field="asset_account_id",
    )


def test_asset_reviewed_binding_mismatches_are_hard_errors() -> None:
    check = _check_asset_reviewed()
    ledger = _ledger([check])
    new_item = _enriched("new", ["r1"], ["syn-record-r1"])
    _expect_problem(
        lambda: check_item(new_item, _event([new_item]), ledger),
        5,
        code="check_result_mismatch",
        field="result",
    )
    existing_item = _enriched("existing", ["r1"], ["syn-record-r1"], existing_group_id="601")
    _expect_problem(
        lambda: check_item(existing_item, _event([existing_item]), ledger),
        5,
        code="check_result_mismatch",
    )
    recon = _enriched(
        "reconciliation_only",
        ["r1"],
        ["syn-record-r1"],
        asset_account_id="101",
        policy="aggregate_fund_income",
    )
    _expect_problem(
        lambda: check_item(recon, _event([recon]), _ledger([_check_not_found()])),
        5,
        code="check_result_mismatch",
    )
    _expect_problem(
        lambda: check_item(recon, _event([recon]), _ledger([_check_matched()])),
        5,
        code="check_result_mismatch",
    )
    wrong_asset = dict(recon, asset_account_id="102")
    _expect_problem(
        lambda: check_item(wrong_asset, _event([wrong_asset]), ledger),
        5,
        code="check_asset_account_mismatch",
        field="asset_account_id",
    )
    wrong_policy = dict(recon, policy="other")
    _expect_problem(
        lambda: check_item(wrong_policy, _event([wrong_policy]), ledger),
        5,
        code="check_policy_mismatch",
        field="policy",
    )
    wrong_records = dict(recon, record_ids=["syn-record-r1", "syn-record-r2"])
    _expect_problem(
        lambda: check_item(
            wrong_records,
            _event([wrong_records], members=["r1", "r2"]),
            ledger,
        ),
        5,
        code="check_record_ids_mismatch",
        field="record_ids",
    )
    missing_asset = dict(recon)
    del missing_asset["asset_account_id"]
    _expect_problem(
        lambda: check_item(missing_asset, _event([missing_asset]), ledger),
        5,
        field="asset_account_id",
    )


def test_equivalent_set_proof_takes_order_record_ids_from_check_not_item() -> None:
    check = _check_not_found(
        record_ids=["bank-rec", "order-2", "order-1"],
        include_order=True,
        order_record_ids=["order-2", "order-1"],
    )
    ledger = _ledger([check])
    assert validate_ledger(ledger) is None
    item = _enriched("equivalent_set", ["r1"], ["bank-rec", "order-2", "order-1"])
    event = _event([item])
    expected = {
        "result": "not_found",
        "check_id": "c1",
        "decision_id": "e1",
        "item_id": "i1",
        "record_ids": ["bank-rec", "order-1", "order-2"],
        "order_record_ids": ["order-1", "order-2"],
    }
    assert check_item(item, event, ledger) == expected
    assert check_batch([event], ledger) == {"e1/i1": expected}

    self_declared = dict(item, order_record_ids=["order-1"])
    assert check_item(self_declared, _event([self_declared]), ledger) == expected

    _expect_problem(
        lambda: check_item(item, event, _ledger()),
        6,
        code="missing_check",
    )

    without_order = _check_not_found(record_ids=["bank-rec", "order-2", "order-1"])
    _expect_problem(
        lambda: check_item(item, event, _ledger([without_order])),
        5,
        code="check_order_record_ids_mismatch",
        field="order_record_ids",
    )
    new_item = _enriched("new", ["r1"], ["bank-rec", "order-1"])
    _expect_problem(
        lambda: check_item(
            new_item,
            _event([new_item]),
            _ledger(
                [
                    _check_not_found(
                        record_ids=["bank-rec", "order-1"],
                        include_order=True,
                        order_record_ids=["order-1"],
                    )
                ]
            ),
        ),
        5,
        code="check_order_record_ids_mismatch",
        field="order_record_ids",
    )
    _expect_problem(
        lambda: check_item(item, event, _ledger([_check_matched()])),
        5,
        code="check_result_mismatch",
    )


def test_order_record_ids_check_shape_validation() -> None:
    for value in ([], ["order-1", "order-1"], ["other-rec"], [1], "order-1", None):
        check = _check_not_found(
            record_ids=["order-1", "order-2"],
            include_order=True,
            order_record_ids=value,
        )
        _expect_problem(lambda check=check: validate_ledger(_ledger([check])), 5)
    full_subset = _check_not_found(
        record_ids=["order-1", "order-2"],
        include_order=True,
        order_record_ids=["order-2", "order-1"],
    )
    validate_ledger(_ledger([full_subset]))
    for check in (_check_matched(), _check_asset_reviewed()):
        bad = dict(check, order_record_ids=["x"])
        _expect_problem(lambda bad=bad: validate_ledger(_ledger([bad])), 5)


# ---------------------------------------------------------------------------
# resolve: valid forms and boundaries
# ---------------------------------------------------------------------------


def test_resolve_returns_fixed_precision_and_ignores_asset_name() -> None:
    records = {"r1": _record()}
    assert reconciliation.resolve(_item(), records, _ledger()) == {
        "amount": "0.07",
        "currency_code": "CNY",
    }
    padded = _record(amount="0.070")
    assert reconciliation.resolve(_item(), {"r1": padded}, _ledger())["amount"] == "0.07"
    same_actual = _record(actual_amount="0.07", actual_currency="CNY")
    assert reconciliation.resolve(_item(), {"r1": same_actual}, _ledger())["amount"] == "0.07"


@pytest.mark.parametrize(
    ("product", "item_raw", "category", "amount"),
    [
        ("余额宝", "余额宝收益发放", "投资理财", "0.10"),
        ("零钱通", "零钱通收益", "投资理财", "1.20"),
        ("合成基金", "合成基金-收益到账", "投资理财", "2.00"),
        ("合成基金", "合成基金—收益入账", "投资理财", "3.00"),
        ("合成基金", "合成基金 收益", "投资理财", "4.00"),
        ("货币基金", "货币基金收益发放", "投资理财", "5.00"),
    ],
)
def test_resolve_accepts_supported_product_forms(
    product: str, item_raw: str, category: str, amount: str
) -> None:
    row = _record(
        method_raw=f" {product} ",
        counterparty_raw=f" {product}",
        item_raw=item_raw,
        category_raw=category,
        status_raw="交易成功",
        amount=amount,
        transaction_id="syn-tx-form",
        transaction_id_raw="syn-tx-form",
    )
    item = _item(basis={"field": "item_raw", "equals": item_raw, "semantic": "fund_income"})
    result = reconciliation.resolve(item, {"r1": row}, _ledger())
    assert result == {"amount": amount, "currency_code": "CNY"}


def test_resolve_allows_empty_order_and_same_id_other_source_but_not_same_source() -> None:
    row = _record(order_id="", transaction_id="tx-1", transaction_id_raw="tx-1")
    other_source = _record("r2", source="wechat", transaction_id="tx-1", transaction_id_raw="tx-1")
    assert reconciliation.resolve(_item(), {"r1": row, "r2": other_source}, _ledger()) == {
        "amount": "0.07",
        "currency_code": "CNY",
    }
    same_source = _record("r2", source="alipay", transaction_id="tx-1", transaction_id_raw="tx-1")
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row, "r2": same_source}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="transaction_id",
    )


# ---------------------------------------------------------------------------
# resolve: hard contradictions take priority
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "code", "field"),
    [
        ({"direction": "in"}, "reconciliation_direction_conflict", "direction"),
        ({"direction": "out"}, "reconciliation_direction_conflict", "direction"),
        ({"direction_raw": "收入"}, "evidence_raw_conflict", "direction_raw"),
        ({"status_raw": "交易关闭"}, "reconciliation_status_conflict", "status_raw"),
        ({"status_raw": "退款成功"}, "reconciliation_status_conflict", "status_raw"),
        ({"category_raw": "工资"}, "reconciliation_category_conflict", "category_raw"),
        ({"category_raw": "消费"}, "reconciliation_category_conflict", "category_raw"),
        ({"related_id": "other-tx"}, "reconciliation_event_conflict", "related_id"),
        ({"related_id_raw": "other-tx"}, "reconciliation_event_conflict", "related_id_raw"),
        ({"method_raw": "合成银行"}, "reconciliation_product_conflict", "method_raw"),
        ({"counterparty_raw": "其他基金"}, "reconciliation_product_conflict", "counterparty_raw"),
        ({"item_raw": "余额宝收益发放"}, "reconciliation_event_conflict", "item_raw"),
        ({"item_raw": "收益发放"}, "reconciliation_event_conflict", "item_raw"),
        ({"transaction_id_raw": "other-tx"}, "evidence_raw_conflict", "transaction_id_raw"),
        ({"order_id": "M-1", "order_id_raw": "M-2"}, "evidence_raw_conflict", "order_id_raw"),
    ],
)
def test_resolve_rejects_explicit_contradictions(
    fields: dict[str, str], code: str, field: str
) -> None:
    row = _record(**fields)
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row}, _ledger()),
        5,
        code=code,
        field=field,
    )


@pytest.mark.parametrize(
    "item_raw",
    [
        "合成基金赎回",
        "合成基金申购",
        "合成基金转入",
        "合成基金转出",
        "合成基金退款",
        "合成基金手续费",
        "合成基金服务费",
        "合成基金费用",
        "合成基金提现",
        "合成基金消费",
        "合成基金分红",
    ],
)
def test_resolve_rejects_counter_evidence_event_markers(item_raw: str) -> None:
    row = _record(item_raw=item_raw)
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row}, _ledger()),
        5,
        code="reconciliation_event_conflict",
    )


def test_resolve_rejects_basis_mismatch_and_reverse_related_or_same_order() -> None:
    row = _record()
    wrong_basis = _item(
        basis={
            "field": "item_raw",
            "equals": "余额宝收益发放",
            "semantic": "fund_income",
        }
    )
    _expect_problem(
        lambda: reconciliation.resolve(wrong_basis, {"r1": row}, _ledger()),
        5,
        code="basis_mismatch",
        field="item_raw",
    )

    related = _record(
        "r2",
        transaction_id="syn-tx-0002",
        transaction_id_raw="syn-tx-0002",
        related_id="syn-tx-0001",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row, "r2": related}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="related_id",
    )
    related_raw = _record(
        "r2",
        transaction_id="syn-tx-0002",
        transaction_id_raw="syn-tx-0002",
        related_id_raw="syn-tx-0001",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row, "r2": related_raw}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="related_id",
    )
    same_order = _record(
        "r2",
        transaction_id="syn-tx-0002",
        transaction_id_raw="syn-tx-0002",
        order_id="M-1",
        order_id_raw="M-1",
    )
    with_order = _record(order_id="M-1", order_id_raw="M-1")
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": with_order, "r2": same_order}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="order_id",
    )
    cross_order = _record(
        "r2",
        source="wechat",
        transaction_id="syn-tx-0002",
        transaction_id_raw="syn-tx-0002",
        order_id="M-1",
        order_id_raw="M-1",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": with_order, "r2": cross_order}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="order_id",
    )
    cross_related = _record(
        "r2",
        source="wechat",
        transaction_id="syn-tx-0002",
        transaction_id_raw="syn-tx-0002",
        related_id="syn-tx-0001",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row, "r2": cross_related}, _ledger()),
        5,
        code="reconciliation_duplicate_source_id",
        field="related_id",
    )
    empty_order_peer = _record("r2", transaction_id="syn-tx-0002", transaction_id_raw="syn-tx-0002")
    assert (
        reconciliation.resolve(_item(), {"r1": row, "r2": empty_order_peer}, _ledger())["amount"]
        == "0.07"
    )


def test_resolve_rejects_currency_and_amount_conflicts() -> None:
    cases: list[dict[str, str]] = [
        {"actual_amount": "0.08", "actual_currency": "CNY"},
        {"actual_amount": "0.07", "actual_currency": "USD"},
        {"foreign_amount": "0.07", "foreign_currency": "CNY"},
        {"foreign_amount": "0.01", "foreign_currency": "USD"},
        {"amount": "10019092020.00"},
    ]
    for fields in cases:
        row = _record(**fields)
        _expect_problem(lambda row=row: reconciliation.resolve(_item(), {"r1": row}, _ledger()), 5)
    precision = _record(amount="0.075")
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": precision}, _ledger()),
        5,
        code="reconciliation_amount_precision",
        field="amount",
    )
    wrong_currency = _record(currency="USD", amount="0.07")
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": wrong_currency}, _ledger()),
        5,
        code="reconciliation_currency_mismatch",
        field="currency_code",
    )
    _expect_problem(
        lambda: reconciliation.resolve(
            _item(),
            {"r1": _record(currency="USD", amount="0.07")},
            _ledger(
                accounts=[
                    {
                        "id": "101",
                        "type": "asset",
                        "name": "USD",
                        "currency_code": "CNY",
                    }
                ]
            ),
        ),
        5,
        code="reconciliation_currency_mismatch",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="201"), {"r1": _record()}, _ledger()),
        5,
        code="reconciliation_account_invalid",
    )


def test_resolve_hard_contradictions_beat_direction_unknown() -> None:
    basis_bad = _item(
        basis={
            "field": "item_raw",
            "equals": "余额宝收益发放",
            "semantic": "fund_income",
        }
    )
    _expect_problem(
        lambda: reconciliation.resolve(basis_bad, {"r1": _record(direction="unknown")}, _ledger()),
        5,
        code="basis_mismatch",
    )
    _expect_problem(
        lambda: reconciliation.resolve(
            _item(),
            {"r1": _record(direction="unknown", foreign_amount="0.01", foreign_currency="USD")},
            _ledger(),
        ),
        5,
        code="reconciliation_currency_conflict",
    )
    _expect_problem(
        lambda: reconciliation.resolve(
            _item(asset_account_id="102"),
            {"r1": _record(direction="unknown")},
            _ledger(),
        ),
        5,
        code="reconciliation_currency_mismatch",
    )


@pytest.mark.parametrize(
    "insufficient_fields",
    [
        {"direction": "unknown"},
        {"status_raw": ""},
        {"source": "wechat"},
        {"occurred_at": ""},
    ],
)
def test_resolve_amount_precision_beats_insufficient_evidence(
    insufficient_fields: dict[str, str],
) -> None:
    row = _record(amount="0.075", currency="CNY", **insufficient_fields)
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row}, _ledger()),
        5,
        code="reconciliation_amount_precision",
        field="amount",
    )


def test_resolve_amount_precision_beats_unmapped_account_when_currency_known() -> None:
    row = _record(amount="0.075", currency="CNY")
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="999"), {"r1": row}, _ledger()),
        5,
        code="reconciliation_amount_precision",
        field="amount",
    )


@pytest.mark.parametrize(
    "money_fields",
    [
        {"amount": "", "currency": ""},
        {"amount": "", "currency": "CNY"},
        {"amount": "0.07", "currency": ""},
        {"amount": "-0.07", "currency": "CNY"},
        {"amount": "abc", "currency": "CNY"},
    ],
)
def test_resolve_non_asset_account_beats_missing_or_invalid_money(
    money_fields: dict[str, str],
) -> None:
    row = _record(**money_fields)
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="201"), {"r1": row}, _ledger()),
        5,
        code="reconciliation_account_invalid",
        field="asset_account_id",
    )


def test_resolve_non_asset_account_and_currency_mismatch_precedence() -> None:
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="201"), {}, _ledger()),
        5,
        code="reconciliation_account_invalid",
        field="asset_account_id",
    )
    for bad_money in (
        {"amount": "", "currency": "USD"},
        {"amount": "-0.07", "currency": "USD"},
        {"amount": "abc", "currency": "USD"},
    ):
        _expect_problem(
            lambda bad_money=bad_money: reconciliation.resolve(
                _item(asset_account_id="101"), {"r1": _record(**bad_money)}, _ledger()
            ),
            5,
            code="reconciliation_currency_mismatch",
            field="currency_code",
        )
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="999"), {"r1": _record()}, _ledger()),
        6,
        code="account_unmapped",
        field="asset_account_id",
    )


def test_resolve_ignores_placeholder_order_id_duplicates_but_rejects_real_shared_order_id() -> None:
    alipay_slash = _record(
        order_id="/",
        order_id_raw="/\t",
        transaction_id="syn-tx-slash-1",
        transaction_id_raw="syn-tx-slash-1",
    )
    other_alipay_slash = _record(
        "r2",
        source="alipay",
        order_id="/",
        order_id_raw="/\t",
        transaction_id="syn-tx-slash-2",
        transaction_id_raw="syn-tx-slash-2",
    )
    wechat_slash_raw = _record(
        "r3",
        source="wechat",
        order_id="",
        order_id_raw="/",
        transaction_id="syn-tx-wx-1",
        transaction_id_raw="syn-tx-wx-1",
    )
    assert reconciliation.resolve(
        _item(), {"r1": alipay_slash, "r2": other_alipay_slash}, _ledger()
    ) == {"amount": "0.07", "currency_code": "CNY"}
    assert reconciliation.resolve(
        _item(), {"r1": alipay_slash, "r3": wechat_slash_raw}, _ledger()
    ) == {"amount": "0.07", "currency_code": "CNY"}

    for placeholder in ("-", "无", "0"):
        row = _record(
            order_id=placeholder,
            order_id_raw=placeholder,
            transaction_id="syn-tx-ph-1",
            transaction_id_raw="syn-tx-ph-1",
        )
        peer = _record(
            "r2",
            source="wechat",
            order_id="",
            order_id_raw=placeholder,
            transaction_id="syn-tx-ph-2",
            transaction_id_raw="syn-tx-ph-2",
        )
        assert reconciliation.resolve(_item(), {"r1": row, "r2": peer}, _ledger()) == {
            "amount": "0.07",
            "currency_code": "CNY",
        }

    raw_conflict = _record(order_id="/", order_id_raw="SYN-ORD-001")
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": raw_conflict}, _ledger()),
        5,
        code="evidence_raw_conflict",
        field="order_id_raw",
    )

    real_order = _record(
        order_id="SYN-ORD-001",
        order_id_raw="SYN-ORD-001",
        transaction_id="syn-tx-real-1",
        transaction_id_raw="syn-tx-real-1",
    )
    same_real_order = _record(
        "r2",
        source="wechat",
        order_id="",
        order_id_raw="SYN-ORD-001",
        transaction_id="syn-tx-real-2",
        transaction_id_raw="syn-tx-real-2",
    )
    _expect_problem(
        lambda: reconciliation.resolve(
            _item(), {"r1": real_order, "r2": same_real_order}, _ledger()
        ),
        5,
        code="reconciliation_duplicate_source_id",
        field="order_id",
    )


# ---------------------------------------------------------------------------
# resolve: insufficient evidence
# ---------------------------------------------------------------------------


def test_resolve_missing_evidence_and_schema_are_six_or_five() -> None:
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {}, _ledger()),
        6,
        code="reconciliation_record_unproven",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": "not-a-row"}, _ledger()),  # type: ignore[dict-item]
        5,
        code="invalid_record",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": _record(source="wechat")}, _ledger()),
        6,
        code="reconciliation_source_unsupported",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": _record(record_id="")}, _ledger()),
        5,
        code="invalid_record_id",
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": _record(ref="r2")}, _ledger()),
        5,
        code="invalid_record_ref",
    )


@pytest.mark.parametrize(
    ("fields", "code", "field"),
    [
        ({"direction": ""}, "reconciliation_direction_unproven", "direction"),
        ({"direction": "unknown"}, "reconciliation_direction_unproven", "direction"),
        ({"status_raw": ""}, "reconciliation_status_unproven", "status_raw"),
        ({"category_raw": ""}, "reconciliation_category_unproven", "category_raw"),
        ({"item_raw": ""}, "basis_unproven", "item_raw"),
        ({"method_raw": ""}, "reconciliation_product_unproven", "method_raw"),
        ({"counterparty_raw": ""}, "reconciliation_product_unproven", "counterparty_raw"),
        (
            {"method_raw": "合成方式", "counterparty_raw": "合成方式"},
            "reconciliation_product_unproven",
            "method_raw",
        ),
        (
            {"method_raw": "合成银行", "counterparty_raw": "合成银行"},
            "reconciliation_product_unproven",
            "method_raw",
        ),
        (
            {"transaction_id": "", "transaction_id_raw": ""},
            "reconciliation_source_id_unproven",
            "transaction_id",
        ),
        (
            {"transaction_id": "N/A", "transaction_id_raw": ""},
            "reconciliation_source_id_unproven",
            "transaction_id",
        ),
        (
            {"transaction_id": "0", "transaction_id_raw": ""},
            "reconciliation_source_id_unproven",
            "transaction_id",
        ),
        (
            {"transaction_id": "----", "transaction_id_raw": ""},
            "reconciliation_source_id_unproven",
            "transaction_id",
        ),
        ({"amount": "", "currency": ""}, "amount_unproven", "amount"),
        ({"amount": "0.00"}, "amount_not_positive", "amount"),
        ({"amount": "abc"}, "evidence_amount_invalid", "amount"),
        ({"occurred_at": ""}, "time_missing", "occurred_at"),
        ({"occurred_at": "2026-13-01T09:30:00"}, "time_invalid", "occurred_at"),
        ({"timezone": "UTC"}, "timezone_unsupported", "timezone"),
        ({"time_precision": "day"}, "time_precision_conflict", "time_precision"),
        ({"timezone": ""}, "timezone_unsupported", "timezone"),
    ],
)
def test_resolve_rejects_insufficient_evidence(
    fields: dict[str, str], code: str, field: str
) -> None:
    row = _record(**fields)
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": row}, _ledger()),
        6,
        code=code,
        field=field,
    )


def test_resolve_ledger_mapping_and_basis_empty_are_insufficient() -> None:
    _expect_problem(
        lambda: reconciliation.resolve(_item(asset_account_id="999"), {"r1": _record()}, _ledger()),
        6,
        code="account_unmapped",
    )
    no_currency = _ledger(
        accounts=[{"id": "101", "type": "asset", "name": "无币种", "currency_code": None}]
    )
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": _record()}, no_currency),
        6,
        code="account_unmapped",
    )
    no_catalog = _ledger(currencies=[{"code": "USD", "decimal_places": 2}])
    _expect_problem(
        lambda: reconciliation.resolve(_item(), {"r1": _record()}, no_catalog),
        6,
        code="currency_unmapped",
    )

    empty_item = _record(item_raw="")
    item = _item(
        basis={"field": "item_raw", "equals": "合成基金收益发放", "semantic": "fund_income"}
    )
    _expect_problem(
        lambda: reconciliation.resolve(item, {"r1": empty_item}, _ledger()),
        6,
        code="basis_unproven",
    )
    locked_item = _item(
        basis={"field": "item_raw", "equals": "合成基金收益发放", "semantic": "fund_income"}
    )
    locked_row = _record(item_raw="合成基金收益发放")
    assert reconciliation.resolve(locked_item, {"r1": locked_row}, _ledger())["amount"] == "0.07"


# ---------------------------------------------------------------------------
# summarize
# ---------------------------------------------------------------------------


def test_summarize_filters_selected_reconciliation_only_and_sums_exactly() -> None:
    items = [
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "refs": ["r1"],
            "reconciliation": {"amount": "0.07", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "refs": ["r2"],
            "reconciliation": {"amount": "0.08", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "1.20", "currency_code": "USD"},
        },
        {
            "status": "deferred",
            "kind": "reconciliation_only",
            "refs": ["r3"],
            "reconciliation": {"amount": "9.99", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "new",
            "refs": ["r4"],
            "reconciliation": {"amount": "5.00", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "0.10", "currency_code": "CNY"},
        },
    ]
    summary = reconciliation.summarize(items)
    assert summary == {
        "items": 4,
        "records": 4,
        "amounts": {"CNY": "0.25", "USD": "1.20"},
    }
    assert reconciliation.summarize([]) == {"items": 0, "records": 0, "amounts": {}}


def test_summarize_does_not_round_and_rejects_bad_payloads() -> None:
    items = [
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "0.070", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "0.005", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "0.10", "currency_code": "USD"},
        },
    ]
    assert reconciliation.summarize(items) == {
        "items": 3,
        "records": 3,
        "amounts": {"CNY": "0.075", "USD": "0.10"},
    }
    _expect_problem(lambda: reconciliation.summarize("x"), 5)  # type: ignore[arg-type]
    bad_cases: list[dict[str, Any]] = [
        {"status": "selected", "kind": "reconciliation_only"},
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "abc", "currency_code": "CNY"},
        },
        {
            "status": "selected",
            "kind": "reconciliation_only",
            "reconciliation": {"amount": "0.07", "currency_code": "cny"},
        },
    ]
    for entry in bad_cases:
        _expect_problem(lambda entry=entry: reconciliation.summarize([entry]), 5)
