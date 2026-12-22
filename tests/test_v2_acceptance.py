"""Independent synthetic end-to-end acceptance tests for the 0.2.0 /2 path.

Only fabricated CCB/Alipay statements, ledger snapshots, rules, decisions and
readback files under pytest ``tmp_path`` are used.  Nothing reads the real
``samples/``, ``private/`` or ``batches/`` trees, and no network is touched.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from table2firefly import history as history_mod
from table2firefly.models import digest
from v2_fixtures import (
    HEX64_RE,
    alipay_entry,
    ccb_entry,
    check_matched,
    check_not_found,
    create_alipay_batch,
    create_batch,
    create_mixed_batch,
    init_history,
    journal,
    journal_side,
    make_ledger,
    run_cli,
    v2_header,
    write_decisions,
    write_ledger,
    write_readback,
    write_rules,
)

BUSINESS_FIELDS = (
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
)

NS = "synthetic-ledger-v2"


# ---------------------------------------------------------------------------
# Shared CLI helpers
# ---------------------------------------------------------------------------


def _prepare(
    workspace: Path,
    info: dict[str, Any],
    ledger: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    label: str = "v1",
    history: dict[str, Any] | None = None,
    rules_text: str = "synthetic acceptance rules v2\n",
    rules: dict[str, Any] | None = None,
    ledger_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    workspace.mkdir(parents=True, exist_ok=True)
    if ledger_info is None:
        ledger_info = write_ledger(workspace, ledger, label=f"ledger-{label}")
    if rules is None:
        rules = write_rules(workspace, rules_text)
    if history is None:
        history = init_history(workspace, ledger_info["path"], label=f"history-{label}")
    decisions_dir = info["batch_dir"] / "decisions" / label
    write_decisions(
        decisions_dir,
        v2_header(info["batch_id"], ledger_info["digest"], rules["digest"]),
        events,
    )
    return {
        "workspace": workspace,
        "info": info,
        "ledger": ledger,
        "ledger_info": ledger_info,
        "rules": rules,
        "history": history,
        "decisions_dir": decisions_dir,
        "label": label,
    }


def _common_args(ctx: dict[str, Any], history_digest: str, *, partial: bool) -> list[str]:
    args = [
        "--v2",
        "--input",
        str(ctx["info"]["input"]),
        "--batch",
        str(ctx["info"]["batch_dir"]),
        "--expect-batch",
        ctx["info"]["batch_id"],
        "--decisions",
        str(ctx["decisions_dir"]),
        "--ledger",
        str(ctx["ledger_info"]["path"]),
        "--rules",
        str(ctx["rules"]["path"]),
        "--history",
        str(ctx["history"]["path"]),
        "--expect-history",
        history_digest,
        "--json",
    ]
    if partial:
        args.insert(1, "--partial")
    return args


def _validate(
    ctx: dict[str, Any],
    *,
    partial: bool = False,
    history_digest: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    head = history_digest if history_digest is not None else ctx["history"]["digest"]
    args = ["validate", *_common_args(ctx, head, partial=partial)]
    if dry_run:
        args.insert(1, "--dry-run")
    code, envelope, _raw = run_cli(*args)
    return code, envelope


def _export(
    ctx: dict[str, Any],
    expect_revision: str,
    *,
    partial: bool = False,
    history_digest: str | None = None,
    recorded_at: str = "2026-10-05T12:00:00+08:00",
) -> tuple[int, dict[str, Any]]:
    head = history_digest if history_digest is not None else ctx["history"]["digest"]
    code, envelope, _raw = run_cli(
        "export",
        *_common_args(ctx, head, partial=partial),
        "--expect-revision",
        expect_revision,
        "--recorded-at",
        recorded_at,
    )
    return code, envelope


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _csv_rows(path: Path) -> list[dict[str, str]]:
    text = path.read_bytes().decode("utf-8")
    parsed = list(csv.reader(io.StringIO(text, newline="")))
    header = parsed[0]
    return [dict(zip(header, row, strict=True)) for row in parsed[1:]]


def _observed(transaction: dict[str, Any]) -> dict[str, Any]:
    return {key: transaction[key] for key in BUSINESS_FIELDS}


def _readback_item(
    external_id: str,
    status: str,
    transaction: dict[str, Any] | None = None,
    *,
    detail: str = "",
) -> dict[str, Any]:
    item: dict[str, Any] = {"external_id": external_id, "status": status}
    if transaction is not None:
        item["observed"] = _observed(transaction)
    if detail:
        item["detail"] = detail
    return item


def _readback(
    ledger: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    observed_at: str,
    complete: bool = True,
    trusted: bool = True,
    scope: str = "合成账本完整回读范围",
) -> dict[str, Any]:
    return {
        "schema": "t2f-readback/1",
        "ledger_namespace": ledger["ledger_namespace"],
        "observed_at": observed_at,
        "complete": complete,
        "trusted": trusted,
        "scope": scope,
        "items": items,
    }


def _record_readback(
    ctx: dict[str, Any],
    readback_obj: dict[str, Any],
    *,
    expect_history: str,
    recorded_at: str,
    label: str = "readback",
) -> tuple[int, dict[str, Any]]:
    path = write_readback(ctx["workspace"], readback_obj, label=label)
    code, envelope, _raw = run_cli(
        "history-readback",
        "--history",
        str(ctx["history"]["path"]),
        "--ledger",
        str(ctx["ledger_info"]["path"]),
        "--readback",
        str(path),
        "--expect-history",
        expect_history,
        "--recorded-at",
        recorded_at,
        "--json",
    )
    return code, envelope


def _new_event(
    event_id: str,
    ref: str,
    *,
    item_id: str = "i1",
    description: str,
    source: str = "101",
    destination: str = "201",
    tx_type: str = "withdrawal",
    amount_field: str = "actual_amount",
    category_id: str = "501",
    budget_id: str = "601",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "decision_id": event_id,
        "members": [ref],
        "items": [
            {
                "item_id": item_id,
                "kind": "new",
                "refs": [ref],
                "primary": ref,
                "anchor": ref,
                "transaction": {
                    "type": tx_type,
                    "source": {"id": source},
                    "destination": {"id": destination},
                    "amount_from": f"{ref}.{amount_field}",
                    "date_from": f"{ref}.occurred_at",
                    "description": description,
                    "category_id": category_id,
                    "budget_id": budget_id,
                    "tags": list(tags or []),
                    "notes": "",
                },
            }
        ],
        "links": [],
        "reason_code": "single_record",
        "reason": "合成验收决定",
        "links_complete": True,
    }


# ---------------------------------------------------------------------------
# 1) Merged debit 100 = existing 60 + new 40, plus non-conservation rejection
# ---------------------------------------------------------------------------


def _merge_entries(merged_amount: str) -> list[dict[str, str]]:
    return [
        ccb_entry(
            day="2026-10-02",
            time="10:00:00",
            direction="out",
            amount="60.00",
            summary="已有商品",
            counterparty="合成商户",
        ),
        ccb_entry(
            day="2026-10-02",
            time="10:00:04",
            direction="out",
            amount="40.00",
            summary="新增商品",
            counterparty="合成商户",
        ),
        ccb_entry(
            day="2026-10-02",
            time="10:00:05",
            direction="out",
            amount=merged_amount,
            summary="合并扣款",
            counterparty="合成商户",
        ),
    ]


def _merge_event_and_ledger(
    info: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str]]:
    by_summary = {row["memo_raw"]: row["ref"] for row in info["rows"]}
    r_old = by_summary["已有商品"]
    r_new = by_summary["新增商品"]
    r_merged = by_summary["合并扣款"]
    refs = {"existing": r_old, "new": r_new, "merged": r_merged}
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_matched(
                "c-e60",
                "d1",
                "e60",
                [rid[r_old]],
                group_id="601",
                journals=[
                    journal(
                        "602",
                        tx_type="withdrawal",
                        day="2026-10-02",
                        sides=[
                            journal_side("101", "out", "60.00"),
                            journal_side("201", "in", "60.00"),
                        ],
                    )
                ],
            ),
            check_not_found("c-n40", "d1", "n40", [rid[r_new]]),
        ]
    )
    events = [
        {
            "decision_id": "d1",
            "members": [r_old, r_new, r_merged],
            "items": [
                {
                    "item_id": "e60",
                    "kind": "existing",
                    "refs": [r_old],
                    "primary": r_old,
                    "existing_group_id": "601",
                    "existing_journal_id": "602",
                },
                {
                    "item_id": "n40",
                    "kind": "new",
                    "refs": [r_new],
                    "primary": r_new,
                    "anchor": r_new,
                    "transaction": {
                        "type": "withdrawal",
                        "source": {"id": "101"},
                        "destination": {"id": "201"},
                        "amount_from": f"{r_new}.actual_amount",
                        "date_from": f"{r_new}.occurred_at",
                        "description": "合成商品B",
                        "category_id": "501",
                        "budget_id": "601",
                        "tags": ["合并"],
                        "notes": "",
                    },
                },
                {
                    "item_id": "w100",
                    "kind": "write_off",
                    "refs": [r_merged],
                    "primary": r_merged,
                    "offsets": ["e60", "n40"],
                    "amount_from": f"{r_merged}.actual_amount",
                    "relation": "same",
                },
            ],
            "links": [],
            "reason_code": "merged_purchase",
            "reason": "合成合并扣款：既有 60.00 与新增 40.00 共同对应 100.00",
            "links_complete": True,
        }
    ]
    return events, ledger, refs


def test_merged_debit_100_equals_existing_60_plus_new_40(tmp_path: Path) -> None:
    workspace = tmp_path / "merge-ok"
    info = create_batch(workspace, _merge_entries("100.00"), label="merge")
    events, ledger, refs = _merge_event_and_ledger(info)
    ctx = _prepare(workspace, info, ledger, events)

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    assert env["status"] == "passed"
    assert env["counts"]["transactions"] == 1
    assert env["counts"]["selected_events"] == 1
    revision = env["revision_id"]
    assert isinstance(revision, str) and HEX64_RE.fullmatch(revision)

    code, exp = _export(ctx, revision, recorded_at="2026-10-05T12:00:00+08:00")
    assert code == 0, exp
    assert exp["status"] == "exported"
    assert exp["data"]["official_artifacts"] == [
        f"exports/{revision}/transactions.csv",
        f"exports/{revision}/import.json",
    ]
    export_dir = info["batch_dir"] / "exports" / revision
    rows = _csv_rows(export_dir / "transactions.csv")
    assert len(rows) == 1
    row = rows[0]
    assert row["description"] == "合成商品B"
    assert row["amount"] == "-40.00"
    assert row["currency_code"] == "CNY"
    expected_external = "t2f1_" + digest(["t2f1", NS, info["record_id_by_ref"][refs["new"]]])
    assert row["external_id"] == expected_external
    assert "60.00" not in row["amount"]
    assert "100.00" not in row["amount"]

    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    assert len(reconcile) == 1
    assert reconcile[0]["decision_id"] == "d1"
    assert reconcile[0]["item_id"] == "n40"
    assert reconcile[0]["amount"] == "40.00"
    assert reconcile[0]["record_ids"] == [info["record_id_by_ref"][refs["new"]]]
    assert reconcile[0]["external_id"] == expected_external


def test_merged_debit_non_conservation_is_a_hard_error(tmp_path: Path) -> None:
    workspace = tmp_path / "merge-bad"
    info = create_batch(workspace, _merge_entries("100.01"), label="merge-bad")
    events, ledger, _refs = _merge_event_and_ledger(info)
    ctx = _prepare(workspace, info, ledger, events)

    code, env = _validate(ctx)
    assert code == 5, env["diagnostics"]
    assert env["status"] == "error"
    assert env["diagnostics"][0]["code"] == "write_off_amount_mismatch"
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()


def test_existing_withdrawal_journal_requires_both_real_sides(tmp_path: Path) -> None:
    workspace = tmp_path / "merge-single-side"
    info = create_batch(workspace, _merge_entries("100.00"), label="single-side")
    events, valid_ledger, _refs = _merge_event_and_ledger(info)
    ctx = _prepare(workspace, info, valid_ledger, events)
    _events, bad_ledger, _refs = _merge_event_and_ledger(info)
    bad_ledger["checks"][0]["journals"][0]["sides"] = [journal_side("101", "out", "60.00")]
    bad_info = write_ledger(workspace, bad_ledger, label="ledger-bad")
    ctx["ledger_info"] = bad_info
    ctx["ledger"] = bad_ledger
    write_decisions(
        ctx["decisions_dir"],
        v2_header(info["batch_id"], bad_info["digest"], ctx["rules"]["digest"]),
        events,
    )

    code, env = _validate(ctx)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "invalid_check"
    assert env["diagnostics"][0]["field"] == "sides"
    assert not (info["batch_dir"] / "reviews").exists()


# ---------------------------------------------------------------------------
# 2) Net refunds: 100 - 10 - 20 = only 70; duplicate, booked, full refund
# ---------------------------------------------------------------------------


def _net_entries(
    third_amount: str = "20.00",
    full_refund: bool = False,
    *,
    method: str = "合成卡(8888)",
):
    entries = [
        alipay_entry(
            moment="2026-10-03 10:00:00",
            direction="支出",
            amount="100.00",
            item="原始消费",
            counterparty="合成商户",
            method=method,
        ),
        alipay_entry(
            moment="2026-10-03 10:00:05",
            direction="收入",
            amount="10.00",
            item="退款",
            status="退款成功",
            counterparty="合成商户",
            method=method,
        ),
    ]
    if full_refund:
        entries.append(
            alipay_entry(
                moment="2026-10-03 10:00:06",
                direction="收入",
                amount="90.00",
                item="退款",
                status="退款成功",
                counterparty="合成商户",
                method=method,
            )
        )
    else:
        entries.append(
            alipay_entry(
                moment="2026-10-03 10:00:06",
                direction="收入",
                amount=third_amount,
                item="退款",
                status="退款成功",
                counterparty="合成商户",
                method=method,
            )
        )
    return entries


def _net_event(offsets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if offsets is None:
        basis = {"field": "status_raw", "equals": "退款成功", "semantic": "refund"}
        offsets = [
            {"ref": "r2", "amount_from": "r2.amount", "basis": dict(basis)},
            {"ref": "r3", "amount_from": "r3.amount", "basis": dict(basis)},
        ]
    return {
        "decision_id": "d1",
        "members": ["r1", "r2", "r3"],
        "items": [
            {
                "item_id": "n1",
                "kind": "net",
                "refs": ["r1", "r2", "r3"],
                "primary": "r1",
                "anchor": "r1",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "201"},
                    "amount_from": "r1.amount",
                    "date_from": "r1.occurred_at",
                    "description": "合成净额消费",
                    "category_id": "501",
                    "budget_id": "601",
                    "tags": ["净额"],
                    "notes": "",
                },
                "offsets": offsets,
            }
        ],
        "links": [],
        "reason_code": "partial_refunds",
        "reason": "合成部分退款：100.00 冲减 10.00 与 20.00 后净额 70.00",
        "links_complete": True,
    }


def test_net_partial_refunds_output_only_70(tmp_path: Path) -> None:
    workspace = tmp_path / "net-ok"
    info = create_alipay_batch(workspace, _net_entries(), label="net")
    rid = info["record_id_by_ref"]
    ledger = make_ledger([check_not_found("c-net", "d1", "n1", [rid["r1"], rid["r2"], rid["r3"]])])
    ctx = _prepare(workspace, info, ledger, [_net_event()])

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    revision = env["revision_id"]
    assert env["counts"]["transactions"] == 1
    code, exp = _export(ctx, revision, recorded_at="2026-10-05T12:00:00+08:00")
    assert code == 0, exp

    export_dir = info["batch_dir"] / "exports" / revision
    rows = _csv_rows(export_dir / "transactions.csv")
    assert len(rows) == 1
    assert rows[0]["amount"] == "-70.00"
    assert rows[0]["description"] == "合成净额消费"
    expected_external = "t2f1_" + digest(["t2f1", NS, rid["r1"]])
    assert rows[0]["external_id"] == expected_external
    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    assert len(reconcile) == 1
    assert reconcile[0]["amount"] == "70.00"
    assert reconcile[0]["record_ids"] == sorted([rid["r1"], rid["r2"], rid["r3"]])


def test_net_duplicate_or_over_refund_offsets_are_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "net-duplicate"
    info = create_alipay_batch(workspace, _net_entries(), label="net-duplicate")
    rid = info["record_id_by_ref"]
    check = check_not_found("c-net", "d1", "n1", [rid["r1"], rid["r2"], rid["r3"]])

    basis = {"field": "status_raw", "equals": "退款成功", "semantic": "refund"}
    duplicate_offsets = [
        {"ref": "r2", "amount_from": "r2.amount", "basis": dict(basis)},
        {"ref": "r2", "amount_from": "r2.amount", "basis": dict(basis)},
        {"ref": "r3", "amount_from": "r3.amount", "basis": dict(basis)},
    ]
    ctx = _prepare(
        workspace,
        info,
        make_ledger([check]),
        [_net_event(duplicate_offsets)],
        label="duplicate",
    )
    code, env = _validate(ctx)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] in {"invalid_offsets", "net_offset_invalid"}

    over_offsets = [
        {"ref": "r2", "amount_from": "r2.amount", "basis": dict(basis)},
        {"ref": "r3", "amount_from": "r3.amount", "basis": dict(basis)},
    ]
    info_over = create_alipay_batch(workspace, _net_entries(third_amount="95.00"), label="net-over")
    rid_over = info_over["record_id_by_ref"]
    check_over = check_not_found(
        "c-net", "d1", "n1", [rid_over["r1"], rid_over["r2"], rid_over["r3"]]
    )
    ctx_over = _prepare(
        workspace,
        info_over,
        make_ledger([check_over]),
        [_net_event(over_offsets)],
        label="over",
    )
    code, env = _validate(ctx_over)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "net_over_refund"
    assert not (info_over["batch_dir"] / "exports").exists()


def test_net_full_refund_outputs_zero_and_no_official_files(tmp_path: Path) -> None:
    workspace = tmp_path / "net-full"
    info = create_alipay_batch(workspace, _net_entries(full_refund=True), label="net-full")
    rid = info["record_id_by_ref"]
    ledger = make_ledger([check_not_found("c-net", "d1", "n1", [rid["r1"], rid["r2"], rid["r3"]])])
    ctx = _prepare(workspace, info, ledger, [_net_event()])

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    assert env["status"] == "nothing_to_import"
    assert env["counts"]["transactions"] == 0
    revision = env["revision_id"]
    code, exp = _export(ctx, revision, recorded_at="2026-10-05T12:00:00+08:00")
    assert code == 0, exp
    assert exp["status"] == "nothing_to_import"
    assert exp["data"]["official_artifacts"] == []
    export_dir = info["batch_dir"] / "exports" / revision
    assert not (export_dir / "transactions.csv").exists()
    assert (export_dir / "reconcile.jsonl").read_bytes() == b""


def test_same_file_distinct_card_tails_cannot_zero_out_equal_refund(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "net-different-tools"
    entries = [
        alipay_entry(
            moment="2026-10-03 10:00:00",
            direction="支出",
            amount="100.00",
            item="原始消费",
            counterparty="合成商户",
            method="合成卡(8888)",
        ),
        alipay_entry(
            moment="2026-10-03 10:00:05",
            direction="收入",
            amount="100.00",
            item="退款",
            status="退款成功",
            counterparty="合成商户",
            method="合成卡(9999)",
        ),
    ]
    info = create_alipay_batch(workspace, entries, label="different-tools")
    rid = info["record_id_by_ref"]
    ledger = make_ledger([check_not_found("c-net", "d1", "n1", [rid["r1"], rid["r2"]])])
    event = {
        "decision_id": "d1",
        "members": ["r1", "r2"],
        "items": [
            {
                "item_id": "n1",
                "kind": "net",
                "refs": ["r1", "r2"],
                "primary": "r1",
                "anchor": "r1",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "201"},
                    "amount_from": "r1.amount",
                    "date_from": "r1.occurred_at",
                    "description": "合成等额退款",
                    "category_id": "501",
                    "budget_id": "601",
                    "tags": ["净额"],
                    "notes": "",
                },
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
        ],
        "links": [],
        "reason_code": "partial_refunds",
        "reason": "同一原件两个不同明确卡尾工具，不得按等额零输出吞掉",
        "links_complete": True,
    }
    ctx = _prepare(workspace, info, ledger, [event], label="different-tools")
    h0 = ctx["history"]["digest"]

    for partial in (False, True):
        code, env = _validate(ctx, partial=partial, history_digest=h0)
        assert code == 5, env["diagnostics"]
        assert env["status"] == "error"
        assert env["diagnostics"][0]["code"] == "net_account_mismatch"
        assert not (info["batch_dir"] / "reviews").exists()
        assert not (info["batch_dir"] / "exports").exists()

        code, status_env, _raw = run_cli(
            "history-status",
            "--history",
            str(ctx["history"]["path"]),
            "--ledger",
            str(ctx["ledger_info"]["path"]),
            "--expect-history",
            h0,
            "--json",
        )
        assert code == 0
        assert status_env["data"]["history_digest"] == h0
        assert status_env["data"]["sequence"] == 1
        assert status_env["data"]["items"] == []


def test_net_refund_cannot_reuse_an_already_matched_ledger_record(tmp_path: Path) -> None:
    workspace = tmp_path / "net-booked"
    info = create_alipay_batch(workspace, _net_entries(), label="net-booked")
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_matched(
                "c-booked",
                "d1",
                "n1",
                [rid["r1"], rid["r2"], rid["r3"]],
                group_id="701",
                journals=[
                    journal(
                        "702",
                        tx_type="withdrawal",
                        day="2026-10-03",
                        sides=[
                            journal_side("101", "out", "100.00"),
                            journal_side("201", "in", "100.00"),
                        ],
                    )
                ],
            )
        ]
    )
    ctx = _prepare(workspace, info, ledger, [_net_event()])

    code, env = _validate(ctx)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "check_result_mismatch"
    assert not (info["batch_dir"] / "reviews").exists()


# ---------------------------------------------------------------------------
# 3) Withdrawal 100 / received 99 / explicit fee 1
# ---------------------------------------------------------------------------


def _row_money(row: dict[str, str]) -> tuple[str, str]:
    if row["actual_amount"]:
        return row["actual_amount"], "actual_amount"
    return row["amount"], "amount"


def _withdrawal_fixture(
    workspace: Path,
    *,
    label: str,
    include_fee: bool = True,
    wallet_method: str = "合成钱包(8888)",
    bank_method: str = "合成银行(9999)",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str]]:
    wallet_entries = [
        alipay_entry(
            moment="2026-10-04 10:00:00",
            direction="支出",
            amount="100.00",
            item="提现",
            counterparty="合成银行",
            method=wallet_method,
        )
    ]
    if include_fee:
        wallet_entries.append(
            alipay_entry(
                moment="2026-10-04 10:00:02",
                direction="支出",
                amount="1.00",
                item="提现手续费",
                counterparty="合成银行",
                method=wallet_method,
            )
        )
    statements = [
        {
            "kind": "alipay",
            "name": f"合成钱包-{label}.csv",
            "account": f"wallet-{label}@example.invalid",
            "entries": wallet_entries,
        },
        {
            "kind": "alipay",
            "name": f"合成银行-{label}.csv",
            "account": f"bank-{label}@example.invalid",
            "entries": [
                alipay_entry(
                    moment="2026-10-04 10:00:05",
                    direction="收入",
                    amount="99.00",
                    item="提现到账",
                    counterparty="合成钱包",
                    method=bank_method,
                )
            ],
        },
    ]
    info = create_mixed_batch(workspace, statements, label=f"withdraw-{label}")
    rows = info["rows"]
    deduct_row = next(
        row for row in rows if row["direction"] == "out" and _row_money(row)[0] == "100.00"
    )
    receive_row = next(
        row for row in rows if row["direction"] == "in" and _row_money(row)[0] == "99.00"
    )
    r_deduct = deduct_row["ref"]
    r_receive = receive_row["ref"]
    _, deduct_field = _row_money(deduct_row)
    _, receive_field = _row_money(receive_row)
    refs = [r_deduct, r_receive]
    fees: list[dict[str, Any]] = []
    if include_fee:
        fee_row = next(
            row for row in rows if row["direction"] == "out" and _row_money(row)[0] == "1.00"
        )
        r_fee = fee_row["ref"]
        _, fee_field = _row_money(fee_row)
        refs.append(r_fee)
        fees.append(
            {
                "ref": r_fee,
                "amount_from": f"{r_fee}.{fee_field}",
                "basis": {
                    "field": "item_raw",
                    "equals": "提现手续费",
                    "semantic": "fee",
                },
            }
        )
    rid = info["record_id_by_ref"]
    ref_by_role = {"deduct": r_deduct, "receive": r_receive}
    if include_fee:
        ref_by_role["fee"] = refs[-1]
    ledger = make_ledger([check_not_found("c-w", "d1", "w1", [rid[ref] for ref in refs])])
    event = {
        "decision_id": "d1",
        "members": refs,
        "items": [
            {
                "item_id": "w1",
                "kind": "withdrawal",
                "refs": refs,
                "primary": r_deduct,
                "anchor": r_deduct,
                "transaction": {
                    "type": "transfer",
                    "source": {"id": "101"},
                    "destination": {"id": "102"},
                    "amount_from": f"{r_deduct}.{deduct_field}",
                    "date_from": f"{r_deduct}.occurred_at",
                    "description": "合成提现",
                    "category_id": "",
                    "budget_id": "",
                    "tags": ["提现"],
                    "notes": "",
                },
                "received_from": f"{r_receive}.{receive_field}",
                "fees": fees,
                **(
                    {
                        "fee_destination": {"id": "202"},
                        "fee_description": "合成提现手续费",
                        "fee_category_id": "501",
                    }
                    if include_fee
                    else {}
                ),
            }
        ],
        "links": [],
        "reason_code": "withdrawal_fee",
        "reason": "合成提现守恒：扣款 100.00 = 到账 99.00 + 手续费 1.00",
        "links_complete": True,
    }
    return info, ledger, event, ref_by_role


def test_withdrawal_100_conserves_received_99_and_fee_1(tmp_path: Path) -> None:
    workspace = tmp_path / "withdraw-ok"
    info, ledger, event, _roles = _withdrawal_fixture(workspace, label="ok")
    rid = info["record_id_by_ref"]
    ctx = _prepare(workspace, info, ledger, [event])

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    assert env["counts"]["transactions"] == 2
    revision = env["revision_id"]
    code, exp = _export(ctx, revision, recorded_at="2026-10-05T12:00:00+08:00")
    assert code == 0, exp

    export_dir = info["batch_dir"] / "exports" / revision
    rows = _csv_rows(export_dir / "transactions.csv")
    assert len(rows) == 2
    by_amount = {row["amount"]: row for row in rows}
    assert set(by_amount) == {"-1.00", "-99.00"}
    main_row = by_amount["-99.00"]
    fee_row = by_amount["-1.00"]
    assert main_row["description"] == "合成提现"
    assert fee_row["description"] == "合成提现手续费"
    assert fee_row["description"] != main_row["description"]
    assert main_row["asset_id"] == "101"
    assert main_row["opposing_id"] == "102"
    assert fee_row["asset_id"] == "101"
    assert fee_row["opposing_id"] == "202"
    assert main_row["category_id"] == ""
    assert main_row["budget_id"] == ""
    assert fee_row["category_id"] == "501"
    assert fee_row["budget_id"] == ""
    assert main_row["notes"] == ""
    assert fee_row["notes"] == ""
    external_ids = [row["external_id"] for row in rows]
    assert len(set(external_ids)) == 2
    assert all(external_id.startswith("t2f2_") for external_id in external_ids)
    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    assert len(reconcile) == 2
    by_reconcile_amount = {entry["amount"]: entry for entry in reconcile}
    assert set(by_reconcile_amount) == {"1.00", "99.00"}
    main_tx = by_reconcile_amount["99.00"]
    fee_tx = by_reconcile_amount["1.00"]
    assert main_tx["type"] == "transfer"
    assert main_tx["source"] == {"id": "101"}
    assert main_tx["destination"] == {"id": "102"}
    assert main_tx["description"] == "合成提现"
    assert fee_tx["type"] == "withdrawal"
    assert fee_tx["source"] == {"id": "101"}
    assert fee_tx["destination"] == {"id": "202"}
    assert fee_tx["description"] == "合成提现手续费"
    assert fee_tx["description"] != main_tx["description"]
    assert fee_tx["category_id"] == "501"
    assert fee_tx["budget_id"] == ""
    assert fee_tx["tags"] == ["提现"]
    assert fee_tx["notes"] == ""
    assert fee_tx["foreign_amount"] == ""
    assert fee_tx["foreign_currency_code"] == ""
    assert all(entry["record_ids"] == sorted(rid.values()) for entry in reconcile)


def test_withdrawal_missing_fee_destination_is_not_released(tmp_path: Path) -> None:
    workspace = tmp_path / "withdraw-no-fee-destination"
    info, ledger, event, _roles = _withdrawal_fixture(workspace, label="no-fee-dest")
    item = dict(event["items"][0])
    item.pop("fee_destination")
    bad_event = {**event, "items": [item]}
    ctx = _prepare(workspace, info, ledger, [bad_event])

    code, env = _validate(ctx)
    assert code == 6, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "account_unmapped"
    assert env["status"] == "error"
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()


def test_generic_method_does_not_prove_refund_or_withdrawal_same_account(
    tmp_path: Path,
) -> None:
    net_workspace = tmp_path / "net-generic"
    net_entries = _net_entries(method="合成方式")
    net_info = create_alipay_batch(net_workspace, net_entries, label="net-generic")
    net_rid = net_info["record_id_by_ref"]
    net_ledger = make_ledger(
        [
            check_not_found(
                "c-net",
                "d1",
                "n1",
                [net_rid["r1"], net_rid["r2"], net_rid["r3"]],
            )
        ]
    )
    net_ctx = _prepare(net_workspace, net_info, net_ledger, [_net_event()])
    code, net_env = _validate(net_ctx)
    assert code == 6, net_env["diagnostics"]
    assert net_env["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (net_info["batch_dir"] / "reviews").exists()
    assert not (net_info["batch_dir"] / "exports").exists()

    withdrawal_workspace = tmp_path / "withdraw-generic"
    wd_info, wd_ledger, wd_event, _roles = _withdrawal_fixture(
        withdrawal_workspace,
        label="generic",
        wallet_method="合成方式",
        bank_method="合成方式",
    )
    wd_ctx = _prepare(withdrawal_workspace, wd_info, wd_ledger, [wd_event])
    code, wd_env = _validate(wd_ctx)
    assert code == 6, wd_env["diagnostics"]
    assert wd_env["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (wd_info["batch_dir"] / "reviews").exists()
    assert not (wd_info["batch_dir"] / "exports").exists()


def test_withdrawal_without_fee_evidence_stays_proof_pending(tmp_path: Path) -> None:
    workspace = tmp_path / "withdraw-missing-fee"
    info, ledger, event, _roles = _withdrawal_fixture(
        workspace, label="missing-fee", include_fee=False
    )
    ctx = _prepare(workspace, info, ledger, [event])

    code, env = _validate(ctx)
    assert code == 6, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()


def test_basis_literal_cannot_bypass_constrained_semantics(tmp_path: Path) -> None:
    workspace = tmp_path / "basis-bypass"
    entries = [
        alipay_entry(
            moment="2026-10-04 11:00:00",
            direction="不计收支",
            amount="50.00",
            item="合成收益",
            status="交易成功",
        )
    ]
    info = create_alipay_batch(workspace, entries, label="basis")
    rid = info["record_id_by_ref"]
    ledger = make_ledger([check_not_found("c1", "d1", "i1", [rid["r1"]])])
    events = [
        {
            "decision_id": "d1",
            "members": ["r1"],
            "items": [
                {
                    "item_id": "i1",
                    "kind": "new",
                    "refs": ["r1"],
                    "primary": "r1",
                    "anchor": "r1",
                    "basis": {
                        "field": "status_raw",
                        "equals": "交易成功",
                        "semantic": "fund_income",
                    },
                    "transaction": {
                        "type": "deposit",
                        "source": {"id": "301"},
                        "destination": {"id": "101"},
                        "amount_from": "r1.amount",
                        "date_from": "r1.occurred_at",
                        "description": "合成收益",
                    },
                }
            ],
            "links": [],
            "reason_code": "fund_income",
            "reason": "合成 basis 语义反例",
            "links_complete": True,
        }
    ]
    ctx = _prepare(workspace, info, ledger, events)

    code, env = _validate(ctx)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "basis_semantic_invalid"
    assert not (info["batch_dir"] / "reviews").exists()


# ---------------------------------------------------------------------------
# 4) Independent pending, linked pending, strict rejection and partial closure
# ---------------------------------------------------------------------------


def _partial_batch(workspace: Path, label: str = "partial") -> dict[str, Any]:
    entries = [
        ccb_entry(
            day="2026-10-10",
            time="10:00:00",
            direction="out",
            amount="40.00",
            summary="完整消费",
            counterparty="完整商户",
        ),
        ccb_entry(
            day="2026-10-11",
            time="10:00:00",
            direction="out",
            amount="70.00",
            summary="待核消费",
            counterparty="待核商户",
        ),
        ccb_entry(
            day="2026-10-12",
            time="10:00:00",
            direction="out",
            amount="55.00",
            summary="关联消费",
            counterparty="关联商户",
        ),
    ]
    info = create_batch(workspace, entries, label=label)
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_not_found("c1", "d1", "i1", [rid["r1"]]),
            *([check_not_found("c3", "d3", "i3", [rid["r3"]])] if "r3" in rid else []),
        ]
    )
    events = [
        _new_event("d1", "r1", description="完整消费", category_id="501", budget_id="601"),
        {
            "decision_id": "d2",
            "members": ["r2"],
            "items": [
                {
                    "item_id": "p1",
                    "kind": "pending",
                    "refs": ["r2"],
                    "code": "needs_facts",
                    "reason": "合成证据不足，待补充",
                    "causes": ["fact_unconfirmed"],
                }
            ],
            "links": [],
            "reason_code": "pending_evidence",
            "reason": "合成独立待核活动",
            "links_complete": True,
        },
        {
            "decision_id": "d3",
            "members": ["r3"],
            "items": [
                {
                    "item_id": "i3",
                    "kind": "new",
                    "refs": ["r3"],
                    "primary": "r3",
                    "anchor": "r3",
                    "transaction": {
                        "type": "withdrawal",
                        "source": {"id": "101"},
                        "destination": {"id": "201"},
                        "amount_from": "r3.actual_amount",
                        "date_from": "r3.occurred_at",
                        "description": "关联消费",
                        "category_id": "501",
                        "budget_id": "601",
                        "tags": [],
                        "notes": "",
                    },
                }
            ],
            "links": [{"kind": "depends_on", "target": "d2"}],
            "reason_code": "depends_on_pending",
            "reason": "合成关联待核活动",
            "links_complete": True,
        },
    ]
    return {"info": info, "ledger": ledger, "events": events}


def test_strict_rejects_pending_while_partial_exports_only_complete_closure(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "partial-ok"
    data = _partial_batch(workspace)
    info = data["info"]
    ctx = _prepare(workspace, info, data["ledger"], data["events"])

    code, strict_env = _validate(ctx)
    assert code == 6, strict_env
    assert strict_env["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()

    code, partial_env = _validate(ctx, partial=True)
    assert code == 0, partial_env["diagnostics"]
    assert partial_env["status"] == "partial"
    assert partial_env["data"]["mode"] == "partial"
    assert partial_env["counts"]["selected_events"] == 1
    assert partial_env["counts"]["deferred_events"] == 2
    assert partial_env["counts"]["transactions"] == 1
    assert partial_env["data"]["deferred"]["causes"]["fact_unconfirmed"] == 1
    assert partial_env["data"]["deferred"]["dependency_deferred"] == 1
    assert partial_env["data"]["deferred"]["readback_frozen"] == 0
    diagnostic_codes = {(d["ref"], d["code"]) for d in partial_env["diagnostics"]}
    assert ("d2", "fact_unconfirmed") in diagnostic_codes
    assert ("d3", "dependency_closure") in diagnostic_codes
    revision = partial_env["revision_id"]

    code, exp = _export(
        ctx,
        revision,
        partial=True,
        recorded_at="2026-10-05T12:00:00+08:00",
    )
    assert code == 0, exp
    assert exp["status"] == "partial"
    export_dir = info["batch_dir"] / "exports" / revision
    rows = _csv_rows(export_dir / "transactions.csv")
    assert len(rows) == 1
    assert rows[0]["amount"] == "-40.00"
    assert rows[0]["description"] == "完整消费"
    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    assert len(reconcile) == 1
    assert reconcile[0]["decision_id"] == "d1"

    report = json.loads(
        (info["batch_dir"] / "reviews" / revision / "report.json").read_text(encoding="utf-8")
    )
    assert report["status"] == "partial"
    assert report["mode"] == "partial"
    assert report["counts"]["deferred_events"] == 2
    items_report = json.loads(
        (info["batch_dir"] / "reviews" / revision / "items.json").read_text(encoding="utf-8")
    )
    deferred_by_id = {entry["event_id"]: entry for entry in items_report["deferred"]}
    assert set(deferred_by_id) == {"d2", "d3"}
    assert deferred_by_id["d2"]["causes"] == ["fact_unconfirmed"]
    assert deferred_by_id["d3"]["closure_from"] == ["d2"]
    assert deferred_by_id["d3"]["readback_frozen"] is False


def test_partial_still_rejects_an_unselected_hard_error(tmp_path: Path) -> None:
    workspace = tmp_path / "partial-hard"
    entries = [
        ccb_entry(
            day="2026-10-10",
            time="10:00:00",
            direction="out",
            amount="40.00",
            summary="完整消费",
            counterparty="完整商户",
        ),
        ccb_entry(
            day="2026-10-11",
            time="10:00:00",
            direction="out",
            amount="100.00",
            summary="合并扣款",
            counterparty="硬错商户",
        ),
        ccb_entry(
            day="2026-10-11",
            time="10:00:05",
            direction="out",
            amount="60.00",
            summary="商品甲",
            counterparty="硬错商户",
        ),
        ccb_entry(
            day="2026-10-11",
            time="10:00:05",
            direction="out",
            amount="39.99",
            summary="商品乙",
            counterparty="硬错商户",
        ),
    ]
    info = create_batch(workspace, entries, label="partial-hard")
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_not_found("c1", "d1", "i1", [rid["r1"]]),
            check_not_found("c60", "d2", "n60", [rid["r3"]]),
            check_not_found("c39", "d2", "n39", [rid["r4"]]),
        ]
    )
    events = [
        _new_event("d1", "r1", description="完整消费"),
        {
            "decision_id": "d2",
            "members": ["r2", "r3", "r4"],
            "items": [
                {
                    "item_id": "n60",
                    "kind": "new",
                    "refs": ["r3"],
                    "primary": "r3",
                    "anchor": "r3",
                    "transaction": {
                        "type": "withdrawal",
                        "source": {"id": "101"},
                        "destination": {"id": "201"},
                        "amount_from": "r3.actual_amount",
                        "date_from": "r3.occurred_at",
                        "description": "商品甲",
                    },
                },
                {
                    "item_id": "n39",
                    "kind": "new",
                    "refs": ["r4"],
                    "primary": "r4",
                    "anchor": "r4",
                    "transaction": {
                        "type": "withdrawal",
                        "source": {"id": "101"},
                        "destination": {"id": "201"},
                        "amount_from": "r4.actual_amount",
                        "date_from": "r4.occurred_at",
                        "description": "商品乙",
                    },
                },
                {
                    "item_id": "w100",
                    "kind": "write_off",
                    "refs": ["r2"],
                    "primary": "r2",
                    "offsets": ["n60", "n39"],
                    "amount_from": "r2.actual_amount",
                    "relation": "same",
                },
            ],
            "pending": {
                "code": "needs_facts",
                "reason": "合成待核活动仍含确定不守恒",
                "causes": ["fact_unconfirmed"],
            },
            "links": [],
            "reason_code": "pending_but_broken",
            "reason": "合成未选中的硬错反例",
            "links_complete": True,
        },
    ]
    ctx = _prepare(workspace, info, ledger, events)

    code, env = _validate(ctx, partial=True)
    assert code == 5, env["diagnostics"]
    assert env["diagnostics"][0]["code"] == "write_off_amount_mismatch"
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()


def test_partial_couples_strong_overlap_candidates_and_requires_links_scope(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "partial-overlap"
    entries = [
        ccb_entry(
            day="2026-10-14",
            time="10:00:00",
            direction="out",
            amount="40.00",
            summary="重叠消费甲",
            counterparty="重叠商户",
        ),
        ccb_entry(
            day="2026-10-14",
            time="10:05:00",
            direction="out",
            amount="40.00",
            summary="重叠消费乙",
            counterparty="重叠商户",
        ),
    ]
    info = create_batch(workspace, entries, label="overlap")
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_not_found("c1", "d1", "i1", [rid["r1"]]),
            check_not_found("c2", "d2", "i2", [rid["r2"]]),
        ]
    )
    events = [
        _new_event("d1", "r1", item_id="i1", description="重叠甲"),
        _new_event("d2", "r2", item_id="i2", description="重叠乙"),
    ]
    ctx = _prepare(workspace, info, ledger, events)

    code, strict_env = _validate(ctx)
    assert code == 6, strict_env
    code, partial_env = _validate(ctx, partial=True)
    assert code == 0, partial_env["diagnostics"]
    assert partial_env["counts"]["deferred_events"] == 2
    assert partial_env["counts"]["selected_events"] == 0
    assert partial_env["counts"]["transactions"] == 0
    assert partial_env["data"]["deferred"]["causes"]["fact_unconfirmed"] == 2
    deferred_ids = {entry["ref"] for entry in partial_env["diagnostics"]}
    assert deferred_ids == {"d1", "d2"}

    code, exp = _export(
        ctx,
        partial_env["revision_id"],
        partial=True,
        recorded_at="2026-10-15T12:00:00+08:00",
    )
    assert code == 0, exp
    export_dir = info["batch_dir"] / "exports" / partial_env["revision_id"]
    assert not (export_dir / "transactions.csv").exists()

    no_scope_workspace = tmp_path / "partial-no-scope"
    no_scope_info = create_batch(no_scope_workspace, entries[:1], label="no-scope")
    no_scope_rid = no_scope_info["record_id_by_ref"]
    no_scope_ledger = make_ledger([check_not_found("c1", "d1", "i1", [no_scope_rid["r1"]])])
    no_scope_event = _new_event("d1", "r1", item_id="i1", description="缺范围")
    del no_scope_event["links_complete"]
    no_scope_ctx = _prepare(no_scope_workspace, no_scope_info, no_scope_ledger, [no_scope_event])
    for partial in (False, True):
        code, env = _validate(no_scope_ctx, partial=partial)
        assert code == 6, env
        assert env["diagnostics"][0]["code"] == "links_scope_undeclared"
    assert not (no_scope_info["batch_dir"] / "reviews").exists()


# ---------------------------------------------------------------------------
# 5) Same-parent replay, incomplete/unknown readback freeze, partial success
# ---------------------------------------------------------------------------


def _three_history_entries() -> list[dict[str, str]]:
    return [
        ccb_entry(
            day="2026-10-06",
            time="10:00:00",
            direction="out",
            amount="100.00",
            summary="已落账消费",
            counterparty="合成商户甲",
        ),
        ccb_entry(
            day="2026-10-07",
            time="10:00:05",
            direction="out",
            amount="40.00",
            summary="确证缺失消费",
            counterparty="合成商户乙",
        ),
        ccb_entry(
            day="2026-10-08",
            time="10:00:10",
            direction="out",
            amount="70.00",
            summary="回读未知消费",
            counterparty="合成商户丙",
        ),
    ]


def _three_history_events(info: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rid = info["record_id_by_ref"]
    checks = [
        check_not_found("c1", "d1", "i1", [rid["r1"]]),
        check_not_found("c2", "d2", "i2", [rid["r2"]]),
        *([check_not_found("c3", "d3", "i3", [rid["r3"]])] if "r3" in rid else []),
    ]
    ledger = make_ledger(checks)
    events = [
        _new_event("d1", "r1", item_id="i1", description="落账项"),
        _new_event("d2", "r2", item_id="i2", description="缺失项"),
    ]
    if "r3" in rid:
        events.append(_new_event("d3", "r3", item_id="i3", description="未知项"))
    return events, ledger


def test_same_parent_export_replay_reuses_commit_and_bytes(tmp_path: Path) -> None:
    workspace = tmp_path / "replay"
    info = create_batch(workspace, _three_history_entries()[:2], label="replay")
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_not_found("c1", "d1", "i1", [rid["r1"]]),
            check_not_found("c2", "d2", "i2", [rid["r2"]]),
        ]
    )
    events = [
        _new_event("d1", "r1", item_id="i1", description="回放项甲"),
        _new_event("d2", "r2", item_id="i2", description="回放项乙"),
    ]
    ctx = _prepare(workspace, info, ledger, events)
    h0 = ctx["history"]["digest"]

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    revision = env["revision_id"]
    code, first = _export(ctx, revision, history_digest=h0)
    assert code == 0, first
    h1 = first["data"]["history_digest"]
    assert HEX64_RE.fullmatch(h1) and h1 != h0
    export_dir = info["batch_dir"] / "exports" / revision
    before = {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())}

    code, replay = _export(
        ctx,
        revision,
        history_digest=h0,
        recorded_at="2026-10-05T12:06:00+08:00",
    )
    assert code == 0, replay
    assert replay["status"] == "exported"
    assert replay["data"]["history_reused"] is True
    assert replay["data"]["history_digest"] == h1
    assert replay["revision_id"] == revision
    assert {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())} == before

    code, status_env, _raw = run_cli(
        "history-status",
        "--history",
        str(ctx["history"]["path"]),
        "--ledger",
        str(ctx["ledger_info"]["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h1
    assert status_env["data"]["sequence"] == 2
    assert [item["status"] for item in status_env["data"]["items"]] == ["issued", "issued"]


def test_incomplete_readback_freezes_and_never_claims_nothing_to_import(tmp_path: Path) -> None:
    workspace = tmp_path / "readback-incomplete"
    info = create_batch(workspace, _three_history_entries()[:2], label="incomplete")
    events, ledger = _three_history_events(info)
    ctx = _prepare(workspace, info, ledger, events[:2])

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    revision = env["revision_id"]
    code, first = _export(ctx, revision, recorded_at="2026-10-06T12:00:00+08:00")
    assert code == 0, first
    h1 = first["data"]["history_digest"]
    export_dir = info["batch_dir"] / "exports" / revision
    reviews_before = sorted(path.name for path in (info["batch_dir"] / "reviews").iterdir())
    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    by_desc = {entry["description"]: entry for entry in reconcile}
    ext1 = by_desc["落账项"]["external_id"]
    ext2 = by_desc["缺失项"]["external_id"]

    readback_obj = _readback(
        ledger,
        [
            _readback_item(ext1, "absent", detail="未完成回读"),
            _readback_item(ext2, "absent", detail="未完成回读"),
        ],
        observed_at="2026-10-08T12:00:00+08:00",
        complete=False,
        trusted=True,
    )
    code, rb_env = _record_readback(
        ctx,
        readback_obj,
        expect_history=h1,
        recorded_at="2026-10-08T12:00:00+08:00",
    )
    assert code == 0, rb_env
    h2 = rb_env["data"]["history_digest"]

    code, blocked = _validate(ctx, history_digest=h2)
    assert code == 6, blocked
    assert blocked["diagnostics"][0]["code"] == "readback_frozen"
    assert sorted(path.name for path in (info["batch_dir"] / "reviews").iterdir()) == (
        reviews_before
    )

    code, partial_env = _validate(ctx, partial=True, history_digest=h2)
    assert partial_env["data"]["deferred"]["readback_frozen"] == 2
    assert partial_env["counts"]["deferred_events"] == 2
    assert partial_env["counts"]["transactions"] == 0

    code, status_env, _raw = run_cli(
        "history-status",
        "--history",
        str(ctx["history"]["path"]),
        "--ledger",
        str(ctx["ledger_info"]["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h2
    frozen = {
        item["external_id"]: item.get("freeze_reason") for item in status_env["data"]["items"]
    }
    assert frozen == {ext1: "incomplete_readback", ext2: "incomplete_readback"}


def test_partial_success_next_revision_only_supplements_confirmed_missing_item(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "partial-success"
    info = create_batch(workspace, _three_history_entries(), label="success")
    rid = info["record_id_by_ref"]
    events, ledger = _three_history_events(info)
    ctx = _prepare(workspace, info, ledger, events)
    h0 = ctx["history"]["digest"]

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    revision1 = env["revision_id"]
    code, first = _export(ctx, revision1, history_digest=h0)
    assert code == 0, first
    h1 = first["data"]["history_digest"]
    export_dir1 = info["batch_dir"] / "exports" / revision1
    first_bytes = {path.name: path.read_bytes() for path in sorted(export_dir1.iterdir())}
    reconcile = _jsonl(export_dir1 / "reconcile.jsonl")
    by_desc = {entry["description"]: entry for entry in reconcile}
    ext_by_desc = {description: entry["external_id"] for description, entry in by_desc.items()}
    assert set(ext_by_desc) == {"落账项", "缺失项", "未知项"}

    readback_obj = _readback(
        ledger,
        [
            _readback_item(
                ext_by_desc["落账项"],
                "active",
                by_desc["落账项"],
            ),
            _readback_item(ext_by_desc["缺失项"], "absent", detail="确证未落账"),
            _readback_item(ext_by_desc["未知项"], "unknown", detail="回读未完成"),
        ],
        observed_at="2026-10-09T12:00:00+08:00",
    )
    code, rb_env = _record_readback(
        ctx,
        readback_obj,
        expect_history=h1,
        recorded_at="2026-10-09T12:00:00+08:00",
    )
    assert code == 0, rb_env
    h2 = rb_env["data"]["history_digest"]

    # Once active, the recorded transaction may not be reissued as a new item.
    code, active_block = _validate(ctx, partial=True, history_digest=h2)
    assert code == 5, active_block
    assert active_block["diagnostics"][0]["code"] == "history_item_active"

    # Revision 2: active item becomes read-only existing; missing stays new;
    # unknown stays new and frozen.
    ledger2 = make_ledger(
        [
            check_matched(
                "c1b",
                "d1",
                "i1",
                [rid["r1"]],
                group_id="701",
                journals=[
                    journal(
                        "702",
                        tx_type="withdrawal",
                        day="2026-10-06",
                        sides=[
                            journal_side("101", "out", "100.00"),
                            journal_side("201", "in", "100.00"),
                        ],
                    )
                ],
            ),
            check_not_found("c2", "d2", "i2", [rid["r2"]]),
            *([check_not_found("c3", "d3", "i3", [rid["r3"]])] if "r3" in rid else []),
        ]
    )
    events2 = [
        {
            "decision_id": "d1",
            "members": ["r1"],
            "items": [
                {
                    "item_id": "i1",
                    "kind": "existing",
                    "refs": ["r1"],
                    "primary": "r1",
                    "existing_group_id": "701",
                    "existing_journal_id": "702",
                }
            ],
            "links": [],
            "reason_code": "matched_existing",
            "reason": "回读确证已落账，保持只读",
            "links_complete": True,
        },
        _new_event("d2", "r2", item_id="i2", description="缺失项"),
        _new_event("d3", "r3", item_id="i3", description="未知项"),
    ]
    ctx2 = _prepare(
        workspace,
        info,
        ledger2,
        events2,
        label="v2",
        history=ctx["history"],
        rules=ctx["rules"],
    )

    code, env2 = _validate(ctx2, partial=True, history_digest=h2)
    assert code == 0, env2
    assert env2["status"] == "partial"
    assert env2["counts"]["transactions"] == 1
    assert env2["counts"]["deferred_events"] == 1
    assert env2["data"]["deferred"]["readback_frozen"] == 1
    revision2 = env2["revision_id"]
    assert revision2 != revision1

    code, second = _export(
        ctx2,
        revision2,
        partial=True,
        history_digest=h2,
        recorded_at="2026-10-10T12:00:00+08:00",
    )
    assert code == 0, second
    assert second["status"] == "partial"
    h3 = second["data"]["history_digest"]
    assert h3 not in {h1, h2}

    export_dir2 = info["batch_dir"] / "exports" / revision2
    rows2 = _csv_rows(export_dir2 / "transactions.csv")
    assert len(rows2) == 1
    assert rows2[0]["amount"] == "-40.00"
    assert rows2[0]["description"] == "缺失项"
    assert rows2[0]["external_id"] == ext_by_desc["缺失项"]
    exported_ids = {row["external_id"] for row in rows2}
    assert ext_by_desc["落账项"] not in exported_ids
    assert ext_by_desc["未知项"] not in exported_ids

    # First revision artifacts remain byte-identical.
    assert {path.name: path.read_bytes() for path in sorted(export_dir1.iterdir())} == first_bytes

    code, status_env, _raw = run_cli(
        "history-status",
        "--history",
        str(ctx["history"]["path"]),
        "--ledger",
        str(ctx2["ledger_info"]["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h3
    statuses = {item["external_id"]: item for item in status_env["data"]["items"]}
    assert statuses[ext_by_desc["落账项"]]["status"] == "active"
    assert statuses[ext_by_desc["缺失项"]]["status"] == "issued"
    assert statuses[ext_by_desc["未知项"]]["status"] == "frozen"
    assert statuses[ext_by_desc["未知项"]]["freeze_reason"] == "unknown"


def test_withdrawal_two_rows_only_one_posted_resumes_the_missing_fee_row(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "withdraw-two-rows"
    info, ledger, event, _roles = _withdrawal_fixture(workspace, label="two-rows")
    rid = info["record_id_by_ref"]
    ctx = _prepare(workspace, info, ledger, [event])

    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    assert env["counts"]["transactions"] == 2
    revision1 = env["revision_id"]
    code, first = _export(ctx, revision1, recorded_at="2026-10-05T12:00:00+08:00")
    assert code == 0, first
    h1 = first["data"]["history_digest"]
    export_dir1 = info["batch_dir"] / "exports" / revision1
    first_bytes = {path.name: path.read_bytes() for path in sorted(export_dir1.iterdir())}
    reconcile = _jsonl(export_dir1 / "reconcile.jsonl")
    by_amount = {entry["amount"]: entry for entry in reconcile}
    main_tx = by_amount["99.00"]
    fee_tx = by_amount["1.00"]
    assert main_tx["external_id"].startswith("t2f2_")
    assert fee_tx["external_id"].startswith("t2f2_")
    assert main_tx["external_id"] != fee_tx["external_id"]
    assert sorted(entry["record_ids"] for entry in reconcile) == [
        sorted(rid.values()),
        sorted(rid.values()),
    ]

    readback_obj = _readback(
        ledger,
        [
            _readback_item(main_tx["external_id"], "active", main_tx),
            _readback_item(fee_tx["external_id"], "absent", detail="手续费行确证缺失"),
        ],
        observed_at="2026-10-09T12:00:00+08:00",
    )
    code, rb_env = _record_readback(
        ctx,
        readback_obj,
        expect_history=h1,
        recorded_at="2026-10-09T12:00:00+08:00",
    )
    assert code == 0, rb_env
    h2 = rb_env["data"]["history_digest"]

    # Same evidence/identities in a new revision: the active main row must not
    # be reissued, while the confirmed missing fee row is supplemented with its
    # original external_id.
    retry_event = {**event, "reason": "同组只入一行后补导缺失手续费行"}
    ctx2 = _prepare(
        workspace,
        info,
        ledger,
        [retry_event],
        label="v2",
        history=ctx["history"],
        rules=ctx["rules"],
        ledger_info=ctx["ledger_info"],
    )
    code, env2 = _validate(ctx2, history_digest=h2)
    assert code == 0, env2
    assert env2["counts"]["transactions"] == 1
    revision2 = env2["revision_id"]
    assert revision2 != revision1

    code, second = _export(
        ctx2,
        revision2,
        history_digest=h2,
        recorded_at="2026-10-10T12:00:00+08:00",
    )
    assert code == 0, second
    assert second["status"] == "exported"
    export_dir2 = info["batch_dir"] / "exports" / revision2
    rows2 = _csv_rows(export_dir2 / "transactions.csv")
    assert len(rows2) == 1
    assert rows2[0]["amount"] == "-1.00"
    assert rows2[0]["external_id"] == fee_tx["external_id"]
    assert main_tx["external_id"] not in {row["external_id"] for row in rows2}
    assert {path.name: path.read_bytes() for path in sorted(export_dir1.iterdir())} == first_bytes

    code, status_env, _raw = run_cli(
        "history-status",
        "--history",
        str(ctx["history"]["path"]),
        "--ledger",
        str(ctx["ledger_info"]["path"]),
        "--json",
    )
    assert code == 0
    statuses = {item["external_id"]: item for item in status_env["data"]["items"]}
    assert statuses[main_tx["external_id"]]["status"] == "active"
    assert statuses[fee_tx["external_id"]]["status"] == "issued"


def test_history_identity_formula_matches_exported_ids(tmp_path: Path) -> None:
    workspace = tmp_path / "identity"
    info = create_batch(workspace, _three_history_entries()[:2], label="identity")
    rid = info["record_id_by_ref"]
    ledger = make_ledger(
        [
            check_not_found("c1", "d1", "i1", [rid["r1"]]),
            check_not_found("c2", "d2", "i2", [rid["r2"]]),
        ]
    )
    events = [
        _new_event("d1", "r1", item_id="i1", description="标识项甲"),
        _new_event("d2", "r2", item_id="i2", description="标识项乙"),
    ]
    ctx = _prepare(workspace, info, ledger, events)
    code, env = _validate(ctx)
    assert code == 0, env["diagnostics"]
    code, exp = _export(ctx, env["revision_id"])
    assert code == 0, exp
    rows = _csv_rows(info["batch_dir"] / "exports" / env["revision_id"] / "transactions.csv")
    exported = {row["external_id"] for row in rows}
    expected = {
        history_mod.identity_external_id(NS, rid["r1"]),
        history_mod.identity_external_id(NS, rid["r2"]),
    }
    assert exported == expected
    assert all(HEX64_RE.fullmatch(value.removeprefix("t2f1_")) for value in exported)
