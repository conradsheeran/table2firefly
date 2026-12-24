"""CLI-only synthetic regression tests for table2firefly 0.2.1.

Only fabricated Alipay/CCB rows, synthetic ledger snapshots, rules, in-memory
projections and pytest ``tmp_path`` workspaces are used.  No private/batches/
samples, real history/ledger, untracked audit files or network are accessed.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import v2_fixtures as fx
from table2firefly import history, v2_cli
from table2firefly import planning as planning_mod
from table2firefly.models import Problem, digest
from test_cli_v2 import _common_args, _header, _init_history, _resolved_rows


def _csv_rows(path: Path) -> list[dict[str, str]]:
    return _resolved_rows(path)[1]


def _income_entry(**overrides: str) -> dict[str, str]:
    values = {
        "moment": "2026-10-08 10:00:00",
        "amount": "12.34",
        "transaction_id": "2026100800000001",
        "order_id": "M-INCOME-0001",
    }
    values.update(overrides)
    return fx.alipay_entry(
        moment=values["moment"],
        direction="不计收支",
        amount=values["amount"],
        item="合成基金收益发放",
        counterparty="合成基金",
        category="投资理财",
        method="合成基金",
        status="交易成功",
        transaction_id=values["transaction_id"],
        order_id=values["order_id"],
    )


def _income_event(event_id: str, item_id: str, ref: str) -> dict[str, Any]:
    return {
        "decision_id": event_id,
        "members": [ref],
        "items": [
            {
                "item_id": item_id,
                "kind": "reconciliation_only",
                "refs": [ref],
                "primary": ref,
                "amount_from": f"{ref}.amount",
                "asset_account_id": "101",
                "policy": "aggregate_fund_income",
                "basis": {
                    "field": "item_raw",
                    "equals": "合成基金收益发放",
                    "semantic": "fund_income",
                },
            }
        ],
        "links": [],
        "reason_code": "fund_income_reconciliation",
        "reason": "合成基金收益按资产整体对账政策审核",
        "links_complete": True,
    }


def _income_check(check_id: str, decision_id: str, item_id: str, record_id: str) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": [record_id],
        "checked_at": "2026-10-12T14:00:00+08:00",
        "scope": "合成资产账户、产品和期间，已按整体对账政策审核全部收益记录",
        "result": "asset_reviewed",
        "asset_account_id": "101",
        "policy": "aggregate_fund_income",
    }


def test_reconciliation_only_cli_statistics_redaction_audit_and_no_issuance(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "reconciliation_cli"
    workspace.mkdir()
    info = fx.create_alipay_batch(
        workspace,
        [
            _income_entry(),
            _income_entry(
                moment="2026-10-09 11:00:00",
                amount="23.45",
                transaction_id="2026100900000002",
                order_id="M-INCOME-0002",
            ),
        ],
        label="income",
    )
    rids = info["record_id_by_ref"]
    ledger = fx.make_ledger([_income_check("chk-income", "e1", "i1", rids["r1"])])
    written = fx.write_ledger(workspace, ledger)
    rules = fx.write_rules(workspace, "synthetic cli v21 reconciliation rules\n")
    decisions = info["batch_dir"] / "decisions" / "v2"
    header = _header(info["batch_id"], written["digest"], rules)
    fx.write_decisions(
        decisions,
        header,
        [_income_event("e1", "i1", "r1"), _income_event("e2", "i2", "r2")],
    )
    history_path, h0 = _init_history(workspace, written, label="history-reconciliation")
    common = _common_args(info, written, rules, decisions, history_path, h0)

    code, strict, strict_raw = fx.run_cli("validate", *common)
    assert code == 6, strict
    assert strict["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (info["batch_dir"] / "reviews").exists()
    for sensitive in ("12.34", "23.45", str(workspace)):
        assert sensitive not in strict_raw

    code, partial, partial_raw = fx.run_cli("validate", *common, "--partial")
    assert code == 0, partial
    assert partial["status"] == "partial"
    assert partial["counts"] == {
        "records": 2,
        "events": 2,
        "items": 2,
        "selected_events": 1,
        "deferred_events": 1,
        "selected_items": 1,
        "deferred_items": 1,
        "transactions": 0,
        "reconciliation_only": 1,
    }
    for sensitive in ("12.34", "23.45", "合成基金", str(workspace), "amounts"):
        assert sensitive not in partial_raw
    revision_id = partial["revision_id"]
    review_dir = info["batch_dir"] / "reviews" / revision_id
    report = json.loads((review_dir / "report.json").read_text("utf-8"))
    expected_stats = {"items": 1, "records": 1, "amounts": {"CNY": "12.34"}}
    assert report["status"] == "partial"
    assert report["counts"]["reconciliation_only"] == 1
    assert report["reconciliation_only"] == expected_stats
    items_report = json.loads((review_dir / "items.json").read_text("utf-8"))
    assert items_report["counts"]["reconciliation_only"] == 1
    assert items_report["reconciliation_only"] == expected_stats
    by_item = {item["item_id"]: item for item in items_report["items"]}
    assert set(by_item) == {"i1", "i2"}
    assert by_item["i1"]["kind"] == "reconciliation_only"
    assert by_item["i1"]["status"] == "selected"
    reconciliation = by_item["i1"]["reconciliation"]
    assert isinstance(reconciliation, dict)
    assert reconciliation["amount"] == "12.34"
    assert reconciliation["currency_code"] == "CNY"
    assert by_item["i1"]["outputs"] == []
    assert by_item["i1"]["external_id"] == ""
    assert by_item["i1"]["anchor_record_id"] == ""
    assert by_item["i2"]["status"] == "deferred"
    assert (review_dir / "transactions.jsonl").read_bytes() == b""
    resolved = _csv_rows(review_dir / "resolved.csv")
    assert [(row["event_id"], row["item_kind"], row["status"]) for row in resolved] == [
        ("e1", "reconciliation_only", "selected"),
        ("e2", "reconciliation_only", "deferred"),
    ]
    assert all(row["external_id"] == "" for row in resolved)

    code, exported, export_raw = fx.run_cli(
        "export",
        *common,
        "--partial",
        "--expect-revision",
        revision_id,
        "--recorded-at",
        "2026-10-12T15:05:00+08:00",
    )
    assert code == 0, exported
    assert exported["status"] == "partial"
    assert exported["data"]["history_digest"] == h0
    assert exported["data"]["official_artifacts"] == []
    assert exported["data"]["reupload_allowed"] is False
    for sensitive in ("12.34", "23.45", str(workspace), "amounts"):
        assert sensitive not in export_raw
    export_dir = info["batch_dir"] / "exports" / revision_id
    assert sorted(path.name for path in export_dir.iterdir()) == [
        "checksums.json",
        "reconcile.jsonl",
    ]
    assert (export_dir / "reconcile.jsonl").read_bytes() == b""
    checksums = json.loads((export_dir / "checksums.json").read_text("utf-8"))
    assert checksums["status"] == "partial"
    assert checksums["counts"]["reconciliation_only"] == 1
    assert checksums["history_digest"] == h0
    code, status_env, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history_path),
        "--ledger",
        str(written["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h0
    assert status_env["data"]["sequence"] == 1
    assert status_env["data"]["items"] == []

    # Real synthetic plan: corrupting outputs/anchors/statistics is rejected,
    # while a deferred item without reviewed amount details remains legal.
    records = fx.read_records_csv(info["batch_dir"])
    history_snapshot = {
        "schema": "t2f-history-state/1",
        "ledger_namespace": "synthetic-ledger-v2",
        "items": {},
    }
    real_plan = planning_mod.plan(
        records,
        [_income_event("e1", "i1", "r1"), _income_event("e2", "i2", "r2")],
        ledger,
        history_snapshot,
        partial=True,
        header=header,
        batch_id=info["batch_id"],
    )
    build = SimpleNamespace(rows=records)
    loaded = SimpleNamespace(
        rules_ref=header["rules_ref"],
        rules_digest=header["rules_digest"],
    )

    def validate(plan: dict[str, Any]) -> Any:
        return v2_cli._validate_plan(
            plan,
            build,
            loaded=loaded,
            ledger_digest=digest(ledger),
            partial=True,
        )

    assert validate(real_plan) is real_plan
    bad = copy.deepcopy(real_plan)
    bad["reconciliation_only"]["amounts"] = {"CNY": "99.99"}
    with pytest.raises(Problem) as caught:
        validate(bad)
    assert caught.value.code == "plan_contract"
    assert caught.value.field == "reconciliation_only"
    assert "99.99" not in str(caught.value)
    for field_name, value, expected_field in (
        ("outputs", [{"external_id": "t2f2_" + "a" * 64, "part": "main"}], "items.outputs"),
        ("anchor_record_id", "rid1", "items.anchor_record_id"),
        ("external_id", "t2f2_" + "a" * 64, "items.external_id"),
    ):
        bad = copy.deepcopy(real_plan)
        bad["items"][0][field_name] = value
        with pytest.raises(Problem) as caught:
            validate(bad)
        assert caught.value.code == "plan_contract"
        assert caught.value.field == expected_field
    bad = copy.deepcopy(real_plan)
    bad["transactions"] = [
        {
            "external_id": "t2f2_" + "a" * 64,
            "decision_id": "e1",
            "record_ids": [rids["r1"]],
        }
    ]
    with pytest.raises(Problem) as caught:
        validate(bad)
    assert caught.value.code == "plan_contract"
    assert caught.value.field == "transactions"

    # A deferred reconciliation item may lack reviewed amount details.
    deferred = copy.deepcopy(real_plan)
    deferred["items"][1]["status"] = "deferred"
    deferred["items"][1].pop("reconciliation", None)
    assert validate(deferred) is deferred


def test_cli_equivalent_set_order_parts_flow_through_issue_and_reconcile() -> None:
    namespace = "synthetic-ledger-v2"
    anchor = "rid-order-a"
    item_id = "purchases"
    part_a = "order_" + "a" * 64
    part_b = "order_" + "b" * 64
    ext_a = history.identity_external_id(namespace, anchor, item_id, part_a)
    ext_b = history.identity_external_id(namespace, anchor, item_id, part_b)
    record_ids = ["rid-bank-a", "rid-bank-b", "rid-order-a", "rid-order-b"]

    def tx(ext: str, description: str) -> dict[str, Any]:
        return {
            "decision_id": "e-set",
            "record_ids": record_ids,
            "external_id": ext,
            "identity_scope": "batch_only",
            "type": "withdrawal",
            "source": {"id": "101"},
            "destination": {"id": "201"},
            "date": "2026-10-12",
            "book_date": "2026-10-12",
            "time_padded": False,
            "amount": "8.40",
            "currency_code": "CNY",
            "foreign_amount": "",
            "foreign_currency_code": "",
            "description": description,
            "category_id": "",
            "budget_id": "",
            "tags": [],
            "notes": "",
        }

    outputs = [
        {"external_id": ext_a, "part": part_a},
        {"external_id": ext_b, "part": part_b},
    ]
    plan = {
        "items": [
            {
                "event_id": "e-set",
                "item_id": item_id,
                "kind": "equivalent_set",
                "refs": ["r1", "r2", "r3", "r4"],
                "primary": "",
                "status": "selected",
                "outputs": outputs,
                "external_ids": sorted([ext_a, ext_b]),
                "anchor_record_id": anchor,
                "omitted_active": [],
            }
        ],
        "transactions": [
            tx(ext_a, "合成等价订单甲"),
            tx(ext_b, "合成等价订单乙"),
        ],
    }
    rows = [
        {"ref": ref, "record_id": record_id}
        for ref, record_id in zip(
            ["r1", "r2", "r3", "r4"],
            record_ids,
            strict=True,
        )
    ]
    build = SimpleNamespace(rows=rows)
    loaded = SimpleNamespace(
        events=[
            {
                "decision_id": "e-set",
                "members": ["r1", "r2", "r3", "r4"],
                "items": [{"item_id": item_id, "kind": "equivalent_set"}],
            }
        ]
    )
    issues = v2_cli._history_issue_items(history, plan, build, loaded)
    by_external = {issue["external_id"]: issue for issue in issues}
    assert set(by_external) == {ext_a, ext_b}
    assert {issue["part"] for issue in issues} == {part_a, part_b}
    assert all(issue["anchor_record_id"] == anchor for issue in issues)
    assert all(issue["record_ids"] == record_ids for issue in issues)
    reconcile = v2_cli._reconcile_v2_bytes(plan["transactions"], plan["items"])
    entries = [json.loads(line) for line in reconcile.decode("utf-8").splitlines()]
    assert [entry["item_id"] for entry in entries] == [item_id, item_id]
    assert [entry["external_id"] for entry in entries] == [ext_a, ext_b]


def test_legacy_partial_issued_revision_replays_exactly_only_with_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "legacy_replay"
    workspace.mkdir()
    info = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                time="09:00:00",
                direction="out",
                amount="30.00",
                summary="合成碰撞甲",
                counterparty="合成碰撞商户",
            ),
            fx.ccb_entry(
                day="2026-10-02",
                time="09:01:00",
                direction="out",
                amount="30.00",
                summary="合成碰撞乙",
                counterparty="合成碰撞商户",
            ),
            fx.ccb_entry(
                day="2026-10-03",
                time="09:02:00",
                direction="out",
                amount="17.50",
                summary="合成独立消费",
                counterparty="合成独立商户",
            ),
        ],
    )
    rids = info["record_id_by_ref"]
    ledger = fx.make_ledger(
        [fx.check_not_found(f"c{i}", f"e{i}", f"i{i}", [rids[f"r{i}"]]) for i in range(1, 4)]
    )
    written = fx.write_ledger(workspace, ledger)
    rules = fx.write_rules(workspace, "synthetic cli v21 legacy replay rules\n")
    decisions = info["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        decisions,
        _header(info["batch_id"], written["digest"], rules),
        [
            {
                "decision_id": f"e{i}",
                "members": [f"r{i}"],
                "items": [
                    {
                        "item_id": f"i{i}",
                        "kind": "new",
                        "refs": [f"r{i}"],
                        "primary": f"r{i}",
                        "anchor": f"r{i}",
                        "transaction": {
                            "type": "withdrawal",
                            "source": {"id": "101"},
                            "destination": {"id": "201"},
                            "amount_from": f"r{i}.actual_amount",
                            "date_from": f"r{i}.occurred_at",
                            "description": f"合成消费{i}",
                        },
                    }
                ],
                "links": [],
                "reason_code": "single_record",
                "reason": f"合成消费{i}",
                "links_complete": True,
            }
            for i in range(1, 4)
        ],
    )
    history_path, h0 = _init_history(workspace, written, label="history-legacy")
    common = _common_args(info, written, rules, decisions, history_path, h0)

    real_plan = planning_mod.plan
    legacy_mode = {"on": True}

    def with_legacy(*args: Any, **kwargs: Any) -> Any:
        if legacy_mode["on"]:
            kwargs["_legacy_candidates"] = True
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(planning_mod, "plan", with_legacy)

    # Simulate the old issuer: within-batch same-amount collision is indexed
    # by history as readback_frozen/history_overlap_candidate.
    code, old_validate, _raw = fx.run_cli("validate", *common, "--partial")
    assert code == 0, old_validate
    old_revision = old_validate["revision_id"]
    old_review = info["batch_dir"] / "reviews" / old_revision
    old_resolved = {row["ref"]: row for row in _csv_rows(old_review / "resolved.csv")}
    assert old_resolved["r1"]["readback_frozen"] == "true"
    assert old_resolved["r2"]["readback_frozen"] == "true"
    assert old_resolved["r3"]["status"] == "selected"
    code, old_export, _raw = fx.run_cli(
        "export",
        *common,
        "--partial",
        "--expect-revision",
        old_revision,
        "--recorded-at",
        "2026-10-12T15:10:00+08:00",
    )
    assert code == 0, old_export
    h1 = old_export["data"]["history_digest"]
    assert h1 != h0
    export_dir = info["batch_dir"] / "exports" / old_revision
    old_bytes = {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())}

    legacy_mode["on"] = False
    code, replay_validate, _raw = fx.run_cli("validate", *common, "--partial")
    assert code == 0, replay_validate
    assert replay_validate["revision_id"] == old_revision
    assert replay_validate["data"]["replay"] is True
    assert replay_validate["data"]["reused"] is True
    code, replay_export, _raw = fx.run_cli(
        "export",
        *common,
        "--partial",
        "--expect-revision",
        old_revision,
        "--recorded-at",
        "2026-10-12T16:00:00+08:00",
    )
    assert code == 0, replay_export
    assert replay_export["data"]["replay"] is True
    assert replay_export["data"]["history_reused"] is True
    assert replay_export["data"]["reupload_allowed"] is False
    assert replay_export["data"]["history_digest"] == h1
    assert {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())} == old_bytes

    # New work at the current head never uses legacy classification.
    current_common = _common_args(info, written, rules, decisions, history_path, h1)
    code, current, _raw = fx.run_cli("validate", *current_common, "--partial")
    assert code == 0, current
    assert current["revision_id"] != old_revision
    assert current["data"]["replay"] is False
    current_review = info["batch_dir"] / "reviews" / current["revision_id"]
    current_resolved = {row["ref"]: row for row in _csv_rows(current_review / "resolved.csv")}
    assert current_resolved["r1"]["readback_frozen"] == "false"
    assert current_resolved["r1"]["causes"] == "fact_unconfirmed"
