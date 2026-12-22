"""Synthetic end-to-end tests for the explicit /2 CLI path.

Only fabricated CCB statements, ledger snapshots, rules text, decisions and
readbacks from ``v2_fixtures`` are used.  No sample, private snapshot, batch or
network resource is read.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
from pathlib import Path
from typing import Any

import v2_fixtures as fx
from table2firefly import cli as cli_mod
from table2firefly import v2_cli
from table2firefly.models import RECORD_COLUMNS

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


def _header(batch_id: str, ledger_digest: str, rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "t2f-decisions/2",
        "batch_id": batch_id,
        "ledger_digest": ledger_digest,
        "rules_ref": "synthetic-rules-v1",
        "rules_digest": rules["digest"],
    }


def _new_event(
    event_id: str,
    ref: str,
    *,
    item_id: str = "i1",
    tx_type: str = "withdrawal",
    source: str = "101",
    destination: str = "201",
    description: str = "合成消费",
    category_id: str = "",
    budget_id: str = "",
    tags: list[str] | None = None,
    notes: str = "",
    anchor: str | None = None,
    reason: str = "合成测试决定",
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
                "anchor": anchor or ref,
                "transaction": {
                    "type": tx_type,
                    "source": {"id": source},
                    "destination": {"id": destination},
                    "amount_from": f"{ref}.actual_amount",
                    "date_from": f"{ref}.occurred_at",
                    "description": description,
                    "category_id": category_id,
                    "budget_id": budget_id,
                    "tags": list(tags or []),
                    "notes": notes,
                },
            }
        ],
        "links": [],
        "reason_code": "single_record",
        "reason": reason,
        "links_complete": True,
    }


def _pending_event(
    event_id: str,
    ref: str,
    *,
    cause: str = "fact_unconfirmed",
    reason: str = "合成待确认原因",
) -> dict[str, Any]:
    return {
        "decision_id": event_id,
        "members": [ref],
        "items": [],
        "links": [],
        "reason": reason,
        "pending": {
            "code": "needs_confirmation",
            "reason": "合成待确认",
            "causes": [cause],
        },
        "links_complete": True,
    }


def _common_args(
    info: dict[str, Any],
    ledger: dict[str, Any],
    rules: dict[str, Any],
    decisions_dir: Path,
    history: Path,
    history_digest: str,
) -> list[str]:
    return [
        "--v2",
        "--input",
        str(info["input"]),
        "--batch",
        str(info["batch_dir"]),
        "--expect-batch",
        info["batch_id"],
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(ledger["path"]),
        "--rules",
        str(rules["path"]),
        "--history",
        str(history),
        "--expect-history",
        history_digest,
        "--json",
    ]


def _init_history(
    workspace: Path,
    ledger: dict[str, Any],
    *,
    label: str = "history",
    recorded_at: str = "2026-10-05T12:00:00+08:00",
) -> tuple[Path, str]:
    history = workspace / label
    code, envelope, _raw = fx.run_cli(
        "history-init",
        "--history",
        str(history),
        "--ledger",
        str(ledger["path"]),
        "--mode",
        "empty",
        "--recorded-at",
        recorded_at,
        "--json",
    )
    assert code == 0, envelope
    digest = envelope["data"]["history_digest"]
    assert isinstance(digest, str) and fx.HEX64_RE.fullmatch(digest)
    return history, digest


def _resolved_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    rows = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8"), newline="")))
    header = rows[0]
    return header, [dict(zip(header, row, strict=True)) for row in rows[1:]]


def _readback(
    info: dict[str, Any],
    ledger: dict[str, Any],
    observations: list[dict[str, Any]],
    *,
    observed_at: str = "2026-10-05T13:00:00+08:00",
    complete: bool = True,
    trusted: bool = True,
) -> dict[str, Any]:
    return {
        "schema": "t2f-readback/1",
        "ledger_namespace": ledger["value"]["ledger_namespace"],
        "observed_at": observed_at,
        "complete": complete,
        "trusted": trusted,
        "scope": "合成账本全部账户回读",
        "items": observations,
    }


def test_v2_full_flow_dry_run_history_replay_and_recovery(tmp_path: Path) -> None:
    workspace = tmp_path / "v2 工作区"
    workspace.mkdir()
    info = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="30.00",
                summary="合成早餐",
                counterparty="合成早餐店",
            ),
            fx.ccb_entry(
                day="2026-10-03",
                direction="in",
                amount="88.88",
                summary="合成工资",
                counterparty="合成公司",
            ),
        ],
    )
    rid1 = info["record_id_by_ref"]["r1"]
    rid2 = info["record_id_by_ref"]["r2"]
    ledger = fx.make_ledger(
        [
            fx.check_not_found("c1", "d1", "i1", [rid1]),
            fx.check_not_found("c2", "d2", "i2", [rid2]),
        ]
    )
    written_ledger = fx.write_ledger(workspace, ledger)
    rules = fx.write_rules(workspace, "synthetic rules v2\n")
    decisions_dir = info["batch_dir"] / "decisions" / "v2"
    events = [
        _new_event(
            "d1",
            "r1",
            item_id="i1",
            description="合成早餐",
            category_id="501",
            budget_id="601",
            tags=["合成 标签"],
            notes="合成备注",
        ),
        _new_event(
            "d2",
            "r2",
            item_id="i2",
            tx_type="deposit",
            source="301",
            destination="101",
            description="合成工资",
        ),
    ]
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        events,
    )
    history, h0 = _init_history(workspace, written_ledger)
    common = _common_args(info, written_ledger, rules, decisions_dir, history, h0)

    # Dry-run produces a full safe summary and zero writes.
    code, dry_env, dry_raw = fx.run_cli("validate", *common, "--dry-run")
    assert code == 0, dry_env
    assert dry_env["status"] == "passed"
    assert dry_env["exit_code"] == 0
    assert dry_env["data"]["dry_run"] is True
    assert dry_env["artifacts"] == []
    assert dry_env["counts"] == {
        "records": 2,
        "events": 2,
        "items": 2,
        "selected_events": 2,
        "deferred_events": 0,
        "selected_items": 2,
        "deferred_items": 0,
        "transactions": 2,
    }
    revision_id = dry_env["revision_id"]
    assert fx.HEX64_RE.fullmatch(revision_id)
    assert not (info["batch_dir"] / "reviews").exists()
    assert not (info["batch_dir"] / "exports").exists()
    code, status_env, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h0
    assert status_env["data"]["sequence"] == 1
    for secret in ("合成早餐", "合成工资", "合成公司", "合成早餐店", str(workspace)):
        assert secret not in dry_raw

    # Normal validate rebuilds the same revision and publishes review artifacts.
    code, validation, validation_raw = fx.run_cli("validate", *common)
    assert code == 0, validation
    assert validation["status"] == "passed"
    assert validation["revision_id"] == revision_id
    assert validation["data"]["dry_run"] is False
    assert validation["data"]["reused"] is False
    assert validation["data"]["replay"] is False
    review_dir = info["batch_dir"] / "reviews" / revision_id
    assert validation["artifacts"] == [
        f"reviews/{revision_id}/report.json",
        f"reviews/{revision_id}/resolved.csv",
        f"reviews/{revision_id}/items.json",
        f"reviews/{revision_id}/transactions.jsonl",
    ]
    report = json.loads((review_dir / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == "t2f-review/2"
    assert report["revision_id"] == revision_id
    assert report["status"] == "passed"
    assert report["counts"] == validation["counts"]
    assert report["parent_history_digest"] == h0
    assert report["diagnostics"] == []

    resolved_header, resolved_rows = _resolved_rows(review_dir / "resolved.csv")
    assert resolved_header[: len(RECORD_COLUMNS)] == list(RECORD_COLUMNS)
    assert resolved_header[len(RECORD_COLUMNS) :] == [
        "event_id",
        "item_id",
        "item_kind",
        "status",
        "causes",
        "closure_from",
        "readback_frozen",
        "external_id",
    ]
    assert [row["ref"] for row in resolved_rows] == ["r1", "r2"]
    assert [row["status"] for row in resolved_rows] == ["selected", "selected"]
    assert [row["event_id"] for row in resolved_rows] == ["d1", "d2"]
    evidence_rows = fx.read_records_csv(info["batch_dir"])
    for row, evidence in zip(resolved_rows, evidence_rows, strict=True):
        for column in RECORD_COLUMNS:
            assert row[column] == evidence[column]
        assert row["item_kind"] == "new"
        assert row["readback_frozen"] == "false"
        assert row["external_id"].startswith("t2f1_")
        assert len(row["external_id"]) == 5 + 64
    items_report = json.loads((review_dir / "items.json").read_text(encoding="utf-8"))
    assert items_report["schema"] == "t2f-items/1"
    assert len(items_report["items"]) == 2
    assert items_report["deferred"] == []
    assert all(item["outputs"] for item in items_report["items"])
    tx_lines = (review_dir / "transactions.jsonl").read_text(encoding="utf-8").splitlines()
    txs = [json.loads(line) for line in tx_lines]
    assert [tx["type"] for tx in txs] == ["withdrawal", "deposit"]
    assert [tx["amount"] for tx in txs] == ["30.00", "88.88"]
    assert all(tx["external_id"].startswith("t2f1_") for tx in txs)
    for secret in (
        "合成早餐",
        "合成工资",
        "合成公司",
        "合成早餐店",
        str(workspace),
    ):
        assert secret not in validation_raw

    # Identical validate reuses the review.
    code, again, _raw = fx.run_cli("validate", *common)
    assert code == 0
    assert again["revision_id"] == revision_id
    assert again["data"]["reused"] is True

    # Export refuses a stale revision before any write.
    code, wrong, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        "0" * 64,
        "--json",
    )
    assert code == 4
    assert wrong["diagnostics"][0]["code"] == "revision_mismatch"
    assert not (info["batch_dir"] / "exports").exists()

    # Successful export publishes official CSV/config and local reconciliation.
    code, exported, export_raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        revision_id,
        "--recorded-at",
        "2026-10-05T12:05:00+08:00",
    )
    assert code == 0, exported
    assert exported["status"] == "exported"
    assert exported["revision_id"] == revision_id
    assert exported["data"]["reused"] is False
    assert exported["data"]["replay"] is False
    assert exported["data"]["reupload_allowed"] is True
    assert exported["data"]["history_reused"] is False
    h1 = exported["data"]["history_digest"]
    assert fx.HEX64_RE.fullmatch(h1) and h1 != h0
    assert exported["data"]["parent_history_digest"] == h0
    export_dir = info["batch_dir"] / "exports" / revision_id
    assert exported["artifacts"] == [
        f"exports/{revision_id}/transactions.csv",
        f"exports/{revision_id}/import.json",
        f"exports/{revision_id}/reconcile.jsonl",
        f"exports/{revision_id}/checksums.json",
    ]
    assert exported["data"]["official_artifacts"] == [
        f"exports/{revision_id}/transactions.csv",
        f"exports/{revision_id}/import.json",
    ]
    csv_bytes = (export_dir / "transactions.csv").read_bytes()
    csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"), newline="")))
    assert len(csv_rows) == 3
    assert csv_rows[0][0] == "date" and csv_rows[0][-1] == "external_id"
    assert [row[2] for row in csv_rows[1:]] == ["-30.00", "88.88"]
    assert [row[14] for row in csv_rows[1:]] == [tx["external_id"] for tx in txs]
    config = json.loads((export_dir / "import.json").read_text(encoding="utf-8"))
    assert config["version"] == 3
    assert config["flow"] == "file"
    assert config["unique_column_type"] == "external-id"
    reconcile = [
        json.loads(line)
        for line in (export_dir / "reconcile.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["row"] for entry in reconcile] == [2, 3]
    assert [entry["item_id"] for entry in reconcile] == ["i1", "i2"]
    assert [entry["external_id"] for entry in reconcile] == [tx["external_id"] for tx in txs]
    assert reconcile[0]["record_ids"] == [rid1]
    checksums = json.loads((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["schema"] == "t2f-checksums/2"
    assert checksums["status"] == "exported"
    assert checksums["history_digest"] == h1
    assert checksums["history_parent"] == h0
    assert set(checksums["files"]) == {
        "transactions.csv",
        "import.json",
        "reconcile.jsonl",
    }
    for name in ("transactions.csv", "import.json", "reconcile.jsonl"):
        payload = (export_dir / name).read_bytes()
        assert checksums["files"][name] == {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
        }
    for secret in ("合成早餐", "合成工资", "合成备注", str(workspace)):
        assert secret not in export_raw

    code, after_export, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--json",
    )
    assert code == 0
    assert after_export["data"]["history_digest"] == h1
    assert after_export["data"]["sequence"] == 2
    assert [item["status"] for item in after_export["data"]["items"]] == ["issued", "issued"]

    # Replay with the original parent history recomputes the same plan/revision.
    code, replay_validate, _raw = fx.run_cli("validate", *common)
    assert code == 0
    assert replay_validate["revision_id"] == revision_id
    assert replay_validate["data"]["reused"] is True
    assert replay_validate["data"]["replay"] is True
    before_bytes = {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())}
    code, replay_export, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        revision_id,
        "--recorded-at",
        "2026-10-05T12:06:00+08:00",
    )
    assert code == 0, replay_export
    assert replay_export["status"] == "exported"
    assert replay_export["data"]["replay"] is True
    assert replay_export["data"]["reupload_allowed"] is False
    assert replay_export["data"]["official_artifacts"] == []
    assert replay_export["data"]["history_reused"] is True
    assert replay_export["data"]["history_digest"] == h1
    assert {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())} == before_bytes

    # Crash-window recovery: history commit exists but export dir is missing.
    shutil.rmtree(export_dir)
    code, recovered, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        revision_id,
        "--recorded-at",
        "2026-10-05T12:07:00+08:00",
    )
    assert code == 0, recovered
    assert recovered["data"]["replay"] is True
    assert recovered["data"]["reupload_allowed"] is False
    assert recovered["data"]["history_reused"] is True
    assert {path.name: path.read_bytes() for path in sorted(export_dir.iterdir())} == before_bytes


def test_v2_partial_and_empty_selection_never_issue_empty_csv(tmp_path: Path) -> None:
    workspace = tmp_path / "partial"
    workspace.mkdir()
    info = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="30.00",
                summary="合成选入",
                counterparty="合成商户A",
            ),
            fx.ccb_entry(
                day="2026-10-04",
                direction="out",
                amount="45.00",
                summary="合成待核",
                counterparty="合成商户B",
            ),
        ],
    )
    rid1 = info["record_id_by_ref"]["r1"]
    ledger = fx.make_ledger([fx.check_not_found("c1", "d1", "i1", [rid1])])
    written_ledger = fx.write_ledger(workspace, ledger)
    rules = fx.write_rules(workspace, "synthetic partial rules\n")
    decisions_dir = info["batch_dir"] / "decisions" / "v2"
    events = [
        _new_event("d1", "r1", description="合成选入"),
        _pending_event("d2", "r2"),
    ]
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        events,
    )
    history, h0 = _init_history(workspace, written_ledger)
    common = _common_args(info, written_ledger, rules, decisions_dir, history, h0)

    # Strict default blocks the full batch and writes nothing.
    code, strict_env, _raw = fx.run_cli("validate", *common)
    assert code == 6
    assert strict_env["status"] == "error"
    assert strict_env["diagnostics"][0]["code"] == "fact_unconfirmed"
    assert not (info["batch_dir"] / "reviews").exists()
    code, _env, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        "0" * 64,
        "--json",
    )
    assert code == 6
    assert not (info["batch_dir"] / "exports").exists()

    # Explicit --partial selects the closed resolvable event and reports deferral.
    code, partial, partial_raw = fx.run_cli("validate", *common, "--partial")
    assert code == 0, partial
    assert partial["status"] == "partial"
    assert partial["counts"]["selected_events"] == 1
    assert partial["counts"]["deferred_events"] == 1
    assert partial["counts"]["transactions"] == 1
    assert [diag["code"] for diag in partial["diagnostics"]] == ["fact_unconfirmed"]
    assert partial["data"]["mode"] == "partial"
    assert partial["data"]["deferred"]["causes"]["fact_unconfirmed"] == 1
    revision_id = partial["revision_id"]
    review_dir = info["batch_dir"] / "reviews" / revision_id
    resolved_header, resolved_rows = _resolved_rows(review_dir / "resolved.csv")
    assert len(resolved_rows) == 2
    by_ref = {row["ref"]: row for row in resolved_rows}
    assert by_ref["r1"]["status"] == "selected"
    assert by_ref["r2"]["status"] == "deferred"
    assert by_ref["r2"]["causes"] == "fact_unconfirmed"
    assert by_ref["r2"]["external_id"] == ""
    for secret in ("合成待确认原因", "合成待核", str(workspace)):
        assert secret not in partial_raw

    code, partial_export, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        revision_id,
        "--partial",
        "--recorded-at",
        "2026-10-05T12:10:00+08:00",
        "--json",
    )
    assert code == 0, partial_export
    assert partial_export["status"] == "partial"
    assert partial_export["diagnostics"][0]["code"] == "fact_unconfirmed"
    export_dir = info["batch_dir"] / "exports" / revision_id
    csv_rows = list(
        csv.reader(
            io.StringIO(
                (export_dir / "transactions.csv").read_bytes().decode("utf-8"),
                newline="",
            )
        )
    )
    assert len(csv_rows) == 2
    reconcile = (export_dir / "reconcile.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(reconcile) == 1
    checksums = json.loads((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["status"] == "partial"

    # Empty selection in a fresh workspace: pending status distinct from complete
    # nothing_to_import, and no CSV/config is issued.
    empty_ws = tmp_path / "empty"
    empty_ws.mkdir()
    empty_info = fx.create_batch(
        empty_ws,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="11.00",
                summary="合成甲",
                counterparty="合成商户甲",
            ),
            fx.ccb_entry(
                day="2026-10-05",
                direction="out",
                amount="22.00",
                summary="合成乙",
                counterparty="合成商户乙",
            ),
        ],
    )
    empty_ledger = fx.make_ledger([])
    empty_written = fx.write_ledger(empty_ws, empty_ledger)
    empty_rules = fx.write_rules(empty_ws, "synthetic empty rules\n")
    empty_dir = empty_info["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        empty_dir,
        _header(empty_info["batch_id"], empty_written["digest"], empty_rules),
        [
            _pending_event("d1", "r1", cause="account_unmapped"),
            _pending_event("d2", "r2", cause="unsupported_expression"),
        ],
    )
    empty_history, empty_h0 = _init_history(empty_ws, empty_written)
    empty_common = _common_args(
        empty_info,
        empty_written,
        empty_rules,
        empty_dir,
        empty_history,
        empty_h0,
    )
    code, empty_validate, empty_raw = fx.run_cli("validate", *empty_common, "--partial")
    assert code == 0, empty_validate
    assert empty_validate["status"] == "partial"
    assert empty_validate["counts"]["transactions"] == 0
    assert empty_validate["counts"]["deferred_events"] == 2
    assert empty_validate["data"]["replay"] is False
    empty_revision = empty_validate["revision_id"]
    empty_report = json.loads(
        (empty_info["batch_dir"] / "reviews" / empty_revision / "report.json").read_text(
            encoding="utf-8"
        )
    )
    assert empty_report["status"] == "partial"
    assert empty_report["counts"]["deferred_events"] == 2
    assert not (empty_info["batch_dir"] / "exports").exists()
    code, empty_export, _raw = fx.run_cli(
        "export",
        *empty_common,
        "--expect-revision",
        empty_revision,
        "--partial",
        "--json",
    )
    assert code == 0, empty_export
    assert empty_export["status"] == "partial"
    assert empty_export["data"]["official_artifacts"] == []
    assert empty_export["data"]["replay"] is False
    assert empty_export["data"]["reupload_allowed"] is False
    assert empty_export["artifacts"] == [
        f"exports/{empty_revision}/reconcile.jsonl",
        f"exports/{empty_revision}/checksums.json",
    ]
    empty_export_dir = empty_info["batch_dir"] / "exports" / empty_revision
    assert sorted(path.name for path in empty_export_dir.iterdir()) == [
        "checksums.json",
        "reconcile.jsonl",
    ]
    assert (empty_export_dir / "reconcile.jsonl").read_bytes() == b""
    empty_checksums = json.loads((empty_export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert empty_checksums["status"] == "partial"
    assert empty_checksums["history_digest"] == empty_h0
    assert empty_checksums["history_parent"] == empty_h0
    assert set(empty_checksums["files"]) == {"reconcile.jsonl"}
    code, empty_status, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(empty_history),
        "--ledger",
        str(empty_written["path"]),
        "--json",
    )
    assert code == 0
    assert empty_status["data"]["history_digest"] == empty_h0
    assert empty_status["data"]["sequence"] == 1
    assert "合成待确认" not in empty_raw


def test_v2_history_readback_freeze_and_absent_retry(tmp_path: Path) -> None:
    workspace = tmp_path / "history_lifecycle"
    workspace.mkdir()
    info = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="30.00",
                summary="合成冻结",
                counterparty="合成商户",
            )
        ],
    )
    rid = info["record_id_by_ref"]["r1"]
    ledger = fx.make_ledger([fx.check_not_found("c1", "d1", "i1", [rid])])
    written_ledger = fx.write_ledger(workspace, ledger)
    rules = fx.write_rules(workspace, "synthetic history rules\n")
    decisions_dir = info["batch_dir"] / "decisions" / "v1"
    event = _new_event("d1", "r1", description="合成冻结", reason="合成首次导出")
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        [event],
    )
    history, h0 = _init_history(workspace, written_ledger)
    common = _common_args(info, written_ledger, rules, decisions_dir, history, h0)
    code, validated, _raw = fx.run_cli("validate", *common)
    assert code == 0
    revision1 = validated["revision_id"]
    code, exported, _raw = fx.run_cli(
        "export",
        *common,
        "--expect-revision",
        revision1,
        "--recorded-at",
        "2026-10-05T12:05:00+08:00",
        "--json",
    )
    assert code == 0, exported
    h1 = exported["data"]["history_digest"]
    review_dir = info["batch_dir"] / "reviews" / revision1
    tx = json.loads((review_dir / "transactions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    external_id = tx["external_id"]

    # Unknown readback freezes the issued item; strict and partial empty block export.
    unknown_readback = fx.write_readback(
        workspace,
        _readback(
            info,
            written_ledger,
            [{"external_id": external_id, "status": "unknown", "detail": "合成未查清"}],
        ),
        label="unknown",
    )
    code, rb_env, _raw = fx.run_cli(
        "history-readback",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--readback",
        str(unknown_readback),
        "--expect-history",
        h1,
        "--json",
    )
    assert code == 0, rb_env
    h2 = rb_env["data"]["history_digest"]
    assert fx.HEX64_RE.fullmatch(h2) and h2 != h1
    code, status_env, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h2
    assert status_env["data"]["items"][0]["status"] == "frozen"
    assert status_env["data"]["items"][0]["freeze_reason"] == "unknown"
    frozen_common = _common_args(info, written_ledger, rules, decisions_dir, history, h2)
    code, frozen_env, _raw = fx.run_cli("validate", *frozen_common)
    assert code == 6
    assert frozen_env["diagnostics"][0]["code"] == "readback_frozen"
    code, frozen_partial, _raw = fx.run_cli("validate", *frozen_common, "--partial")
    assert code == 0, frozen_partial
    assert frozen_partial["status"] == "partial"
    assert frozen_partial["counts"]["transactions"] == 0
    assert frozen_partial["diagnostics"][0]["code"] == "readback_frozen"
    frozen_report = json.loads(
        (info["batch_dir"] / "reviews" / frozen_partial["revision_id"] / "report.json").read_text(
            encoding="utf-8"
        )
    )
    assert frozen_report["status"] == "partial"
    assert frozen_report["counts"]["deferred_events"] == 1

    # Complete trusted absence permits an explicit new revision/re-export.
    absent_readback = fx.write_readback(
        workspace,
        _readback(
            info,
            written_ledger,
            [{"external_id": external_id, "status": "absent", "detail": "合成确证缺失"}],
            observed_at="2026-10-05T13:30:00+08:00",
        ),
        label="absent",
    )
    code, absent_env, _raw = fx.run_cli(
        "history-readback",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--readback",
        str(absent_readback),
        "--expect-history",
        h2,
        "--json",
    )
    assert code == 0, absent_env
    h3 = absent_env["data"]["history_digest"]
    retry_event = dict(event, reason="合成确证缺失后补充导出")
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        [retry_event],
        name="part2.jsonl",
    )
    (decisions_dir / "part1.jsonl").unlink()
    retry_common = _common_args(info, written_ledger, rules, decisions_dir, history, h3)
    code, retry_validate, _raw = fx.run_cli("validate", *retry_common)
    assert code == 0, retry_validate
    revision2 = retry_validate["revision_id"]
    assert revision2 != revision1
    code, retry_export, _raw = fx.run_cli(
        "export",
        *retry_common,
        "--expect-revision",
        revision2,
        "--recorded-at",
        "2026-10-05T14:00:00+08:00",
        "--json",
    )
    assert code == 0, retry_export
    h4 = retry_export["data"]["history_digest"]
    assert h4 != h3

    # Active exact readback marks the item done; later attempts to reissue are hard errors.
    active_observed = {field: tx[field] for field in BUSINESS_FIELDS}
    active_readback = fx.write_readback(
        workspace,
        _readback(
            info,
            written_ledger,
            [
                {
                    "external_id": external_id,
                    "status": "active",
                    "observed": active_observed,
                    "detail": "合成已落账",
                }
            ],
            observed_at="2026-10-06T12:00:00+08:00",
        ),
        label="active",
    )
    code, active_env, _raw = fx.run_cli(
        "history-readback",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--readback",
        str(active_readback),
        "--expect-history",
        h4,
        "--json",
    )
    assert code == 0, active_env
    h5 = active_env["data"]["history_digest"]
    code, active_status, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history),
        "--ledger",
        str(written_ledger["path"]),
        "--json",
    )
    assert code == 0
    assert active_status["data"]["items"][0]["status"] == "active"
    code, active_common_env, _raw = fx.run_cli(
        "validate",
        *_common_args(info, written_ledger, rules, decisions_dir, history, h5),
    )
    assert code == 5
    assert active_common_env["diagnostics"][0]["code"] == "history_item_active"


def test_v1_rejects_v2_options_and_v2_strict_header_errors(tmp_path: Path) -> None:
    # /1 must keep its schema and reject every /2-only option with exit 2.
    v1_args = [
        "--input",
        "SECRET_INPUT",
        "--batch",
        "SECRET_BATCH",
        "--expect-batch",
        "0" * 64,
        "--decisions",
        "SECRET_DECISIONS",
        "--ledger",
        "SECRET_LEDGER",
    ]
    for option, field in (
        (("--partial",), "partial"),
        (("--rules", "SECRET_RULES"), "rules"),
        (("--history", "SECRET_HISTORY"), "history"),
        (("--expect-history", "0" * 64), "expect_history"),
        (("--dry-run",), "dry_run"),
    ):
        code, env, raw = fx.run_cli("validate", *v1_args, *option, "--json")
        assert code == 2, (option, env)
        assert env["diagnostics"][0]["code"] == "invalid_arguments"
        assert env["diagnostics"][0]["field"] == field
        assert "SECRET_" not in raw
    code, env, raw = fx.run_cli(
        "export", *v1_args, "--expect-revision", "0" * 64, "--partial", "--json"
    )
    assert code == 2
    assert env["diagnostics"][0]["field"] == "partial"
    assert "SECRET_" not in raw

    # /2 rejects --draft and missing mandatory v2 bindings.
    code, env, _raw = fx.run_cli("validate", *v1_args, "--v2", "--draft", "--json")
    assert code == 2
    assert env["diagnostics"][0]["field"] == "draft"
    code, env, _raw = fx.run_cli("validate", *v1_args, "--v2", "--json")
    assert code == 2
    assert env["diagnostics"][0]["field"] == "rules"
    code, env, _raw = fx.run_cli("validate", *v1_args, "--v2", "--rules", "SECRET_RULES", "--json")
    assert code == 2
    assert env["diagnostics"][0]["field"] == "history"

    # Invalid v2 ledger schema is a configuration error, and valid digest works.
    workspace = tmp_path / "errors"
    workspace.mkdir()
    bad_ledger = workspace / "bad_ledger.json"
    bad_ledger.write_text('{"schema":"t2f-ledger/9"}\n', encoding="utf-8")
    code, env, raw = fx.run_cli("ledger-digest", "--ledger", str(bad_ledger), "--v2", "--json")
    assert code == 2
    assert env["diagnostics"][0]["code"] == "unknown_ledger_schema"
    assert str(workspace) not in raw

    info = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="30.00",
                summary="合成头校验",
                counterparty="合成商户",
            )
        ],
    )
    rid = info["record_id_by_ref"]["r1"]
    ledger = fx.make_ledger([fx.check_not_found("c1", "d1", "i1", [rid])])
    written_ledger = fx.write_ledger(workspace, ledger)
    code, digest_env, _raw = fx.run_cli(
        "ledger-digest",
        "--ledger",
        str(written_ledger["path"]),
        "--v2",
        "--json",
    )
    assert code == 0
    assert digest_env["data"]["ledger_digest"] == written_ledger["digest"]
    rules = fx.write_rules(workspace, "synthetic strict rules\n")
    history, h0 = _init_history(workspace, written_ledger)
    decisions_dir = info["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        [_new_event("d1", "r1")],
    )
    common = _common_args(info, written_ledger, rules, decisions_dir, history, h0)

    # Wrong rules content fails the digest binding.
    other_rules = fx.write_rules(workspace, "different rules\n", label="other_rules")
    code, env, _raw = fx.run_cli(
        "validate",
        "--v2",
        "--input",
        str(info["input"]),
        "--batch",
        str(info["batch_dir"]),
        "--expect-batch",
        info["batch_id"],
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(written_ledger["path"]),
        "--rules",
        str(other_rules["path"]),
        "--history",
        str(history),
        "--expect-history",
        h0,
        "--json",
    )
    assert code == 5
    assert env["diagnostics"][0]["code"] == "rules_digest_mismatch"

    # Conflicting headers across shards are rejected explicitly.
    conflict_dir = info["batch_dir"] / "decisions" / "conflict"
    fx.write_decisions(
        conflict_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        [_new_event("d1", "r1")],
        name="part1.jsonl",
    )
    other_header = _header(info["batch_id"], written_ledger["digest"], rules)
    other_header["rules_ref"] = "other-rules-v1"
    fx.write_decisions(conflict_dir, other_header, [], name="part2.jsonl")
    code, env, _raw = fx.run_cli(
        "validate",
        *_common_args(info, written_ledger, rules, conflict_dir, history, h0),
    )
    assert code == 5
    assert env["diagnostics"][0]["code"] == "decision_header_mismatch"
    assert env["diagnostics"][0]["shard"] == 2
    assert env["diagnostics"][0]["line"] == 1

    # A wrong schema in an otherwise complete header is rejected explicitly.
    fx.write_decisions(
        decisions_dir,
        {
            **_header(info["batch_id"], written_ledger["digest"], rules),
            "schema": "t2f-decisions/1",
        },
        [],
    )
    code, env, _raw = fx.run_cli("validate", *common)
    assert code == 5
    assert env["diagnostics"][0]["code"] == "unsupported_decisions_schema"

    # Missing history store is reported explicitly (not treated as empty).
    final_history, final_h0 = _init_history(workspace, written_ledger, label="second_history")
    fx.write_decisions(
        decisions_dir,
        _header(info["batch_id"], written_ledger["digest"], rules),
        [_new_event("d1", "r1")],
    )
    code, env, _raw = fx.run_cli(
        "validate",
        *_common_args(
            info,
            written_ledger,
            rules,
            decisions_dir,
            workspace / "missing_history",
            final_h0,
        ),
    )
    assert code == 7
    assert env["diagnostics"][0]["code"] == "history_uninitialized"
    assert not (workspace / "missing_history").exists()
    del final_history


def _csv_line(cells: list[str]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(cells)
    return buffer.getvalue()[:-2]


def _alipay_statement(rows: list[list[str]], *, income: str, expense: str) -> bytes:
    header = [
        "交易时间",
        "交易分类",
        "交易对方",
        "对方账号",
        "商品说明",
        "收/支",
        "金额",
        "收/付款方式",
        "交易状态",
        "交易订单号",
        "商家订单号",
        "备注",
        "",
    ]
    preamble = [
        "-" * 84,
        "导出信息：合成导出",
        "姓名：合成用户",
        "支付宝账户：synthetic@example.invalid",
        "起始时间：2026-10-01 00:00:00 终止时间：2026-10-31 23:59:59",
        "导出时间：2026-11-01 00:00:00",
        "导出时间：2026-11-01 00:00:01",
        f"共{len(rows)}笔记录",
        f"收入：1笔 {income}元",
        f"支出：2笔 {expense}元",
        "不计收支：0笔 0.00元",
        "",
        "字段说明：",
        *[f"{index}. 合成说明{index}；" for index in range(1, 9)],
        "",
        "-" * 24 + "合成支付宝账单" + "-" * 24,
    ]
    lines = [
        *preamble,
        _csv_line(header),
        *[_csv_line(row) for row in rows],
    ]
    return ("\r\n".join(lines) + "\r\n").encode("gbk")


def test_v2_split_and_withdrawal_fee_outputs_reach_the_exporter(tmp_path: Path) -> None:
    # 1) One withdrawal item with an explicit fee produces main + fee CSV rows.
    fee_ws = tmp_path / "fee"
    fee_input = fee_ws / "alipay_input"
    fee_input.mkdir(parents=True)
    alipay_rows = [
        [
            "2026-10-02 09:00:00",
            "提现",
            "合成平台",
            "",
            "合成提现",
            "支出",
            "100.00",
            "合成银行卡 尾号1001",
            "交易成功",
            "TID1",
            "M1",
            "",
            "",
        ],
        [
            "2026-10-02 09:00:01",
            "提现",
            "合成银行",
            "",
            "合成到账",
            "收入",
            "99.00",
            "合成钱包 尾号2002",
            "交易成功",
            "TID2",
            "M2",
            "",
            "",
        ],
        [
            "2026-10-02 09:00:02",
            "提现",
            "合成银行",
            "",
            "合成手续费",
            "支出",
            "1.00",
            "合成银行卡 尾号1001",
            "手续费",
            "TID3",
            "M3",
            "",
            "",
        ],
    ]
    (fee_input / "合成支付宝.csv").write_bytes(
        _alipay_statement(alipay_rows, income="99.00", expense="101.00")
    )
    fee_batch = fee_ws / "batch-fee"
    code, converted, _raw = fx.run_cli(
        "convert", "--input", str(fee_input), "--out", str(fee_batch), "--json"
    )
    assert code == 0, converted
    fee_info = {
        "input": fee_input,
        "batch_dir": fee_batch,
        "batch_id": converted["batch_id"],
    }
    fee_evidence = fx.read_records_csv(fee_batch)
    assert [row["source"] for row in fee_evidence] == ["alipay", "alipay", "alipay"]
    assert [row["ref"] for row in fee_evidence] == ["r1", "r2", "r3"]
    fee_rids = [row["record_id"] for row in fee_evidence]
    fee_ledger = fx.make_ledger([fx.check_not_found("c1", "e1", "i1", fee_rids)])
    fee_written = fx.write_ledger(fee_ws, fee_ledger)
    fee_rules = fx.write_rules(fee_ws, "synthetic fee rules\n")
    fee_decisions = fee_batch / "decisions" / "v2"
    fee_item = {
        "item_id": "i1",
        "kind": "withdrawal",
        "refs": ["r1", "r2", "r3"],
        "primary": "r1",
        "anchor": "r1",
        "transaction": {
            "type": "withdrawal",
            "source": {"id": "101"},
            "destination": {"id": "201"},
            "amount_from": "r1.amount",
            "date_from": "r1.occurred_at",
            "description": "合成提现",
            "category_id": "",
            "budget_id": "",
            "tags": [],
            "notes": "",
        },
        "received_from": "r2.amount",
        "fee_destination": {"id": "202"},
        "fees": [
            {
                "ref": "r3",
                "amount_from": "r3.amount",
                "basis": {
                    "field": "status_raw",
                    "equals": "手续费",
                    "semantic": "fee",
                },
            }
        ],
    }
    fee_event = {
        "decision_id": "e1",
        "members": ["r1", "r2", "r3"],
        "items": [fee_item],
        "links": [],
        "reason_code": "single_record",
        "reason": "合成提现及手续费",
        "links_complete": True,
    }
    fx.write_decisions(
        fee_decisions,
        _header(fee_info["batch_id"], fee_written["digest"], fee_rules),
        [fee_event],
    )
    fee_history, fee_h0 = _init_history(fee_ws, fee_written)
    fee_common = _common_args(fee_info, fee_written, fee_rules, fee_decisions, fee_history, fee_h0)
    code, fee_validate, fee_raw = fx.run_cli("validate", *fee_common)
    assert code == 0, fee_validate
    assert fee_validate["counts"]["transactions"] == 2
    fee_revision = fee_validate["revision_id"]
    fee_review = fee_batch / "reviews" / fee_revision
    fee_items = json.loads((fee_review / "items.json").read_text(encoding="utf-8"))
    fee_outputs = fee_items["items"][0]["outputs"]
    assert sorted(output["part"] for output in fee_outputs) == ["fee", "main"]
    assert all(output["external_id"].startswith("t2f2_") for output in fee_outputs)
    fee_txs = [
        json.loads(line)
        for line in (fee_review / "transactions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(fee_txs) == 2
    assert {tx["external_id"] for tx in fee_txs} == {
        output["external_id"] for output in fee_outputs
    }
    assert "合成手续费" not in fee_raw
    code, fee_export, _raw = fx.run_cli(
        "export",
        *fee_common,
        "--expect-revision",
        fee_revision,
        "--recorded-at",
        "2026-10-05T12:05:00+08:00",
        "--json",
    )
    assert code == 0, fee_export
    fee_export_dir = fee_batch / "exports" / fee_revision
    fee_csv_rows = list(
        csv.reader(
            io.StringIO(
                (fee_export_dir / "transactions.csv").read_bytes().decode("utf-8"),
                newline="",
            )
        )
    )
    assert len(fee_csv_rows) == 3
    fee_amounts = {row[14]: row[2] for row in fee_csv_rows[1:]}
    part_by_external = {output["external_id"]: output["part"] for output in fee_outputs}
    fee_amount_by_part = {
        part_by_external[external_id]: amount for external_id, amount in fee_amounts.items()
    }
    assert fee_amount_by_part == {"main": "-99.00", "fee": "-1.00"}
    fee_reconcile = [
        json.loads(line)
        for line in (fee_export_dir / "reconcile.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["row"] for entry in fee_reconcile] == [2, 3]
    assert {entry["item_id"] for entry in fee_reconcile} == {"i1"}
    assert {entry["external_id"] for entry in fee_reconcile} == set(fee_amounts)
    assert all(entry["record_ids"] == sorted(fee_rids) for entry in fee_reconcile)
    code, fee_status, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(fee_history),
        "--ledger",
        str(fee_written["path"]),
        "--json",
    )
    assert code == 0
    assert len(fee_status["data"]["items"]) == 2
    assert {item["part"] for item in fee_status["data"]["items"]} == {"main", "fee"}
    assert all(item["status"] == "issued" for item in fee_status["data"]["items"])

    # Partial readback: main active with exact fields, fee confirmed absent.
    main_tx = next(
        tx
        for tx in fee_txs
        if next(
            output["part"] for output in fee_outputs if output["external_id"] == tx["external_id"]
        )
        == "main"
    )
    fee_tx = next(tx for tx in fee_txs if tx["external_id"] != main_tx["external_id"])
    observations = [
        {
            "external_id": main_tx["external_id"],
            "status": "active",
            "observed": {field: main_tx[field] for field in BUSINESS_FIELDS},
            "detail": "合成主笔已落账",
        },
        {
            "external_id": fee_tx["external_id"],
            "status": "absent",
            "detail": "合成手续费确证缺失",
        },
    ]
    fee_readback = fx.write_readback(
        fee_ws,
        _readback(
            fee_info,
            fee_written,
            observations,
            observed_at="2026-10-05T13:00:00+08:00",
        ),
        label="fee_readback",
    )
    code, fee_rb, _raw = fx.run_cli(
        "history-readback",
        "--history",
        str(fee_history),
        "--ledger",
        str(fee_written["path"]),
        "--readback",
        str(fee_readback),
        "--expect-history",
        fee_export["data"]["history_digest"],
        "--json",
    )
    assert code == 0, fee_rb
    code, fee_status2, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(fee_history),
        "--ledger",
        str(fee_written["path"]),
        "--json",
    )
    assert code == 0
    by_external = {item["external_id"]: item for item in fee_status2["data"]["items"]}
    assert by_external[main_tx["external_id"]]["status"] == "active"
    assert by_external[fee_tx["external_id"]]["status"] == "absent"

    # 2) Split items in one event share an anchor and emit independent t2f2 rows.
    split_ws = tmp_path / "split"
    split_ws.mkdir()
    split_info = fx.create_batch(
        split_ws,
        [
            fx.ccb_entry(
                day="2026-10-02",
                time="09:00:00",
                direction="out",
                amount="30.00",
                summary="合成拆项A",
                counterparty="合成商户",
            ),
            fx.ccb_entry(
                day="2026-10-02",
                time="09:01:00",
                direction="out",
                amount="12.00",
                summary="合成拆项B",
                counterparty="合成商户",
            ),
        ],
    )
    rid1 = split_info["record_id_by_ref"]["r1"]
    rid2 = split_info["record_id_by_ref"]["r2"]
    split_ledger = fx.make_ledger(
        [
            fx.check_not_found("c1", "e1", "i1", [rid1]),
            fx.check_not_found("c2", "e1", "i2", [rid2]),
        ]
    )
    split_written = fx.write_ledger(split_ws, split_ledger)
    split_rules = fx.write_rules(split_ws, "synthetic split rules\n")
    split_decisions = split_info["batch_dir"] / "decisions" / "v2"
    split_event = {
        "decision_id": "e1",
        "members": ["r1", "r2"],
        "items": [
            {
                "item_id": "i1",
                "kind": "new",
                "refs": ["r1"],
                "primary": "r1",
                "anchor": "r1",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "201"},
                    "amount_from": "r1.actual_amount",
                    "date_from": "r1.occurred_at",
                    "description": "合成拆项A",
                    "category_id": "",
                    "budget_id": "",
                    "tags": [],
                    "notes": "",
                },
            },
            {
                "item_id": "i2",
                "kind": "new",
                "refs": ["r2"],
                "primary": "r2",
                "anchor": "r1",
                "transaction": {
                    "type": "withdrawal",
                    "source": {"id": "101"},
                    "destination": {"id": "202"},
                    "amount_from": "r2.actual_amount",
                    "date_from": "r2.occurred_at",
                    "description": "合成拆项B",
                    "category_id": "",
                    "budget_id": "",
                    "tags": [],
                    "notes": "",
                },
            },
        ],
        "links": [],
        "reason_code": "single_record",
        "reason": "合成拆项",
        "links_complete": True,
    }
    fx.write_decisions(
        split_decisions,
        _header(split_info["batch_id"], split_written["digest"], split_rules),
        [split_event],
    )
    split_history, split_h0 = _init_history(split_ws, split_written)
    split_common = _common_args(
        split_info,
        split_written,
        split_rules,
        split_decisions,
        split_history,
        split_h0,
    )
    code, split_validate, _raw = fx.run_cli("validate", *split_common)
    assert code == 0, split_validate
    assert split_validate["counts"]["transactions"] == 2
    split_revision = split_validate["revision_id"]
    code, split_export, _raw = fx.run_cli(
        "export",
        *split_common,
        "--expect-revision",
        split_revision,
        "--recorded-at",
        "2026-10-05T12:05:00+08:00",
        "--json",
    )
    assert code == 0, split_export
    split_export_dir = split_info["batch_dir"] / "exports" / split_revision
    split_csv = list(
        csv.reader(
            io.StringIO(
                (split_export_dir / "transactions.csv").read_bytes().decode("utf-8"),
                newline="",
            )
        )
    )
    assert [row[2] for row in split_csv[1:]] == ["-30.00", "-12.00"]
    assert all(row[14].startswith("t2f2_") for row in split_csv[1:])
    split_reconcile = [
        json.loads(line)
        for line in (split_export_dir / "reconcile.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["item_id"] for entry in split_reconcile] == ["i1", "i2"]
    assert len({entry["external_id"] for entry in split_reconcile}) == 2
    code, split_status, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(split_history),
        "--ledger",
        str(split_written["path"]),
        "--json",
    )
    assert code == 0
    assert len(split_status["data"]["items"]) == 2
    assert all(item["status"] == "issued" for item in split_status["data"]["items"])


def test_v2_old_head_allowed_only_for_issued_replay_and_current_for_zero_rows(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "baseline"
    workspace.mkdir()
    rules = fx.write_rules(workspace, "synthetic baseline rules\n")

    # First batch: issued export advances history from H0 to H1.
    info1 = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-02",
                direction="out",
                amount="30.00",
                summary="合成首发",
                counterparty="合成商户",
            )
        ],
        label="first",
    )
    rid1 = info1["record_id_by_ref"]["r1"]
    ledger1 = fx.write_ledger(
        workspace,
        fx.make_ledger([fx.check_not_found("c1", "d1", "i1", [rid1])]),
        label="ledger-first",
    )
    decisions1 = info1["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        decisions1,
        _header(info1["batch_id"], ledger1["digest"], rules),
        [_new_event("d1", "r1", description="合成首发")],
    )
    history, h0 = _init_history(workspace, ledger1)
    common1 = _common_args(info1, ledger1, rules, decisions1, history, h0)
    code, validated1, _raw = fx.run_cli("validate", *common1)
    assert code == 0, validated1
    revision1 = validated1["revision_id"]
    code, exported1, _raw = fx.run_cli(
        "export",
        *common1,
        "--expect-revision",
        revision1,
        "--recorded-at",
        "2026-10-05T12:00:00+08:00",
        "--json",
    )
    assert code == 0, exported1
    assert exported1["data"]["reupload_allowed"] is True
    h1 = exported1["data"]["history_digest"]
    assert h1 != h0

    # Second batch: a valid but unissued plan cannot use the old H0 baseline.
    info2 = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-06",
                direction="out",
                amount="17.50",
                summary="合成新批",
                counterparty="合成新商户",
            )
        ],
        label="second",
    )
    rid2 = info2["record_id_by_ref"]["r1"]
    ledger2 = fx.write_ledger(
        workspace,
        fx.make_ledger([fx.check_not_found("c2", "d2", "i2", [rid2])]),
        label="ledger-second",
    )
    decisions2 = info2["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        decisions2,
        _header(info2["batch_id"], ledger2["digest"], rules),
        [_new_event("d2", "r1", item_id="i2", description="合成新批")],
    )
    common2_old = _common_args(info2, ledger2, rules, decisions2, history, h0)
    code, stale_validate, _raw = fx.run_cli("validate", *common2_old)
    assert code == 4, stale_validate
    assert stale_validate["diagnostics"][0]["code"] == "history_baseline_mismatch"
    assert not (info2["batch_dir"] / "reviews").exists()

    parsed = cli_mod._build_parser().parse_args(["validate", *common2_old])
    evaluated_old = v2_cli._evaluate_v2(parsed)
    code, stale_export, _raw = fx.run_cli(
        "export",
        *common2_old,
        "--expect-revision",
        evaluated_old.revision_id,
        "--recorded-at",
        "2026-10-05T12:10:00+08:00",
        "--json",
    )
    assert code == 4, stale_export
    assert stale_export["diagnostics"][0]["code"] == "history_baseline_mismatch"
    assert not (info2["batch_dir"] / "exports").exists()

    # Third batch: fully resolved existing item has zero output rows.
    info3 = fx.create_batch(
        workspace,
        [
            fx.ccb_entry(
                day="2026-10-07",
                direction="out",
                amount="17.50",
                summary="合成既有",
                counterparty="合成既有商户",
            )
        ],
        label="third",
    )
    rid3 = info3["record_id_by_ref"]["r1"]
    ledger3 = fx.write_ledger(
        workspace,
        fx.make_ledger(
            [
                fx.check_matched(
                    "c3",
                    "d3",
                    "i3",
                    [rid3],
                    group_id="701",
                    journals=[
                        fx.journal(
                            "702",
                            tx_type="withdrawal",
                            day="2026-10-07",
                            precision="second",
                            sides=[
                                fx.journal_side("101", "out", "17.50"),
                                fx.journal_side("201", "in", "17.50"),
                            ],
                        )
                    ],
                )
            ]
        ),
        label="ledger-third",
    )
    decisions3 = info3["batch_dir"] / "decisions" / "v2"
    fx.write_decisions(
        decisions3,
        _header(info3["batch_id"], ledger3["digest"], rules),
        [
            {
                "decision_id": "d3",
                "members": ["r1"],
                "items": [
                    {
                        "item_id": "i3",
                        "kind": "existing",
                        "refs": ["r1"],
                        "primary": "r1",
                        "existing_group_id": "701",
                        "existing_journal_id": "702",
                    }
                ],
                "links": [],
                "reason_code": "matched_existing",
                "reason": "合成已落账只读",
                "links_complete": True,
            }
        ],
    )
    code, zero_old, _raw = fx.run_cli(
        "validate",
        *_common_args(info3, ledger3, rules, decisions3, history, h0),
    )
    assert code == 4, zero_old
    assert zero_old["diagnostics"][0]["code"] == "history_baseline_mismatch"
    assert not (info3["batch_dir"] / "reviews").exists()

    # The same resolved zero-row plan succeeds only against the current head.
    common3_current = _common_args(info3, ledger3, rules, decisions3, history, h1)
    code, zero_current, _raw = fx.run_cli("validate", *common3_current)
    assert code == 0, zero_current
    assert zero_current["status"] == "nothing_to_import"
    assert zero_current["counts"]["transactions"] == 0
    assert zero_current["counts"]["deferred_events"] == 0
    zero_revision = zero_current["revision_id"]
    zero_report = json.loads(
        (info3["batch_dir"] / "reviews" / zero_revision / "report.json").read_text(encoding="utf-8")
    )
    assert zero_report["status"] == "nothing_to_import"
    code, zero_export, _raw = fx.run_cli(
        "export",
        *common3_current,
        "--expect-revision",
        zero_revision,
        "--recorded-at",
        "2026-10-05T12:20:00+08:00",
        "--json",
    )
    assert code == 0, zero_export
    assert zero_export["status"] == "nothing_to_import"
    assert zero_export["data"]["official_artifacts"] == []
    assert zero_export["data"]["replay"] is False
    assert zero_export["data"]["reupload_allowed"] is False
    assert not (info3["batch_dir"] / "exports" / zero_revision / "transactions.csv").exists()
    code, status_env, _raw = fx.run_cli(
        "history-status",
        "--history",
        str(history),
        "--ledger",
        str(ledger3["path"]),
        "--json",
    )
    assert code == 0
    assert status_env["data"]["history_digest"] == h1

    # A zero-row plan with an old ancestor is rejected even for export.
    code, zero_export_old, _raw = fx.run_cli(
        "export",
        *_common_args(info3, ledger3, rules, decisions3, history, h0),
        "--expect-revision",
        zero_revision,
        "--json",
    )
    assert code == 4, zero_export_old
    assert zero_export_old["diagnostics"][0]["code"] == "history_baseline_mismatch"
    assert not (info3["batch_dir"] / "exports" / ("0" * 64)).exists()
