"""Cross-source merge acceptance test through the real CLI.

Synthetic CCB debit + Alipay payment from the same day and amount must become
one Firefly transaction using the payment time and bank amount.  No real
statement, ``samples/`` or ``private/`` input is read anywhere in this test.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from table2firefly.models import digest

HASH_RE = re.compile(r"^[0-9a-f]{64}$")

CCB_PREAMBLE = (
    "开户机构：测试营业部 ",
    "币    种： 人民币",
    "账　　号：123456*********7890",
)
CCB_HEADER = (
    "记账日",
    "交易日期",
    "交易时间",
    "支出",
    "收入",
    "账户余额",
    "币种",
    "摘要",
    "对方账号",
    "对方户名",
    "交易地点",
)
CCB_ROW = "20260102,20260102,14:30:00,30.50,,969.50,人民币,测试支出,,,测试网点"

ALIPAY_HEADER = (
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
)
ALIPAY_TRANSACTION_ID = "202601020000000000000000000000000001"
ALIPAY_ROW = [
    "2026-01-02 14:30:05\t",
    "测试分类",
    "测试对方甲",
    "6222****0001\t",
    "测试商品甲",
    "支出\t",
    "30.50\t",
    "测试方式",
    "交易成功",
    f"{ALIPAY_TRANSACTION_ID}\t",
    "M-0001\t",
    "测试备注",
    "",
]

FIREFLY_COLUMNS = [
    "date",
    "description",
    "amount",
    "currency_code",
    "asset_id",
    "opposing_id",
    "opposing_name",
    "foreign_amount",
    "foreign_currency_code",
    "category_id",
    "budget_id",
    "tags",
    "notes",
    "book_date",
    "external_id",
]
FIREFLY_ROLES = [
    "date_transaction",
    "description",
    "amount",
    "currency-code",
    "account-id",
    "opposing-id",
    "opposing-name",
    "amount_foreign",
    "foreign-currency-code",
    "category-id",
    "budget-id",
    "tags-comma",
    "note",
    "date_book",
    "external-id",
]


def _csv_line(cells: Sequence[str]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(list(cells))
    return buffer.getvalue()[:-2]


def _ccb_statement() -> bytes:
    lines = [*CCB_PREAMBLE, ",".join(CCB_HEADER), CCB_ROW]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _alipay_preamble() -> list[str]:
    return [
        "-" * 84,
        "导出信息：测试导出",
        "姓名：测试姓名",
        "支付宝账户：test@example.invalid",
        "起始时间：2026-01-01 00:00:00 终止时间：2026-01-31 23:59:59",
        "导出时间：2026-02-01 00:00:00",
        "导出时间：2026-02-01 00:00:01",
        "共1笔记录",
        "收入：0笔 0.00元",
        "支出：1笔 30.50元",
        "不计收支：0笔 0.00元",
        "",
        "字段说明：",
        "1. 第一条虚构说明；",
        "2. 第二条虚构说明；",
        "3. 第三条虚构说明；",
        "4. 第四条虚构说明；",
        "5. 第五条虚构说明：测试、测试；",
        "6. 第六条虚构说明；",
        "7. 第七条虚构说明；",
        "8. 第八条虚构说明。",
        "",
        "-" * 24 + "测试支付宝账单测试" + "-" * 24,
    ]


def _alipay_statement() -> bytes:
    pre_text = "\r\n".join(_alipay_preamble()) + "\r\n"
    lines = [_csv_line(ALIPAY_HEADER), _csv_line(ALIPAY_ROW)]
    body = "\n".join(lines) + "\n"
    return (pre_text + body).encode("gbk")


def _ledger(record_ids: list[str]) -> dict[str, Any]:
    return {
        "ledger_namespace": "demo-ledger",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "示例资产", "currency_code": "CNY"},
            {"id": "201", "type": "expense", "name": "示例商店", "currency_code": None},
        ],
        "currencies": [{"code": "CNY", "decimal_places": 2}],
        "categories": [{"id": "301", "name": "示例分类"}],
        "budgets": [{"id": "401", "name": "示例预算"}],
        "checks": [
            {
                "decision_id": "d1",
                "record_ids": record_ids,
                "checked_at": "2026-01-02T12:00:00+08:00",
                "scope": "示例账本相关资产、候选日期区间及相邻记账日，已核完所有结果页",
                "result": "not_found",
            }
        ],
        "accounts_complete": True,
    }


def _run_cli(cwd: Path, *args: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "table2firefly", *args, "--json"],
        cwd=cwd,
        capture_output=True,
        check=False,
        timeout=60,
    )
    stdout = completed.stdout.decode("utf-8")
    assert completed.returncode == 0, (
        completed.returncode,
        stdout,
        completed.stderr.decode("utf-8", errors="replace"),
    )
    lines = stdout.splitlines()
    assert len(lines) == 1
    envelope = json.loads(lines[0])
    assert isinstance(envelope, dict)
    assert envelope["schema"] == "t2f-cli/1"
    assert envelope["exit_code"] == 0
    return envelope


def _csv_rows(path: Path) -> list[list[str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def _jsonl(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert lines and all(line.strip() for line in lines)
    return [json.loads(line) for line in lines]


def test_ccb_and_alipay_same_event_flow_through_cli(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    (input_dir / "bank_ccb.txt").write_bytes(_ccb_statement())
    (input_dir / "alipay.csv").write_bytes(_alipay_statement())

    batch_dir = tmp_path / "batch"
    converted = _run_cli(tmp_path, "convert", "--input", str(input_dir), "--out", str(batch_dir))
    assert converted["command"] == "convert"
    assert converted["status"] == "converted"
    assert converted["counts"]["files"] == 2
    assert converted["counts"]["records"] == 2
    batch_id = converted["batch_id"]
    assert HASH_RE.fullmatch(batch_id)

    with (batch_dir / "evidence" / "records.csv").open("r", encoding="utf-8", newline="") as handle:
        evidence = list(csv.DictReader(handle))
    assert len(evidence) == 2
    assert [row["ref"] for row in evidence] == ["r1", "r2"]
    by_source = {row["source"]: row for row in evidence}
    assert set(by_source) == {"ccb", "alipay"}
    ccb_row = by_source["ccb"]
    alipay_row = by_source["alipay"]
    ccb_ref = ccb_row["ref"]
    alipay_ref = alipay_row["ref"]
    ccb_id = ccb_row["record_id"]
    alipay_id = alipay_row["record_id"]
    assert (ccb_ref, alipay_ref) == ("r1", "r2")
    assert ccb_id.startswith("t2frec1_") and alipay_id.startswith("t2frec1_")
    assert ccb_id != alipay_id

    assert ccb_row["source_file"] == "bank_ccb.txt"
    assert ccb_row["occurred_at"] == "2026-01-02T14:30:00"
    assert ccb_row["time_precision"] == "second"
    assert ccb_row["booked_at"] == "2026-01-02"
    assert ccb_row["actual_amount"] == "30.50"
    assert ccb_row["actual_currency"] == "CNY"
    assert ccb_row["direction"] == "out"

    assert alipay_row["source_file"] == "alipay.csv"
    assert alipay_row["occurred_at"] == "2026-01-02T14:30:05"
    assert alipay_row["time_precision"] == "second"
    assert alipay_row["amount"] == "30.50"
    assert alipay_row["currency"] == "CNY"
    assert alipay_row["direction"] == "out"
    assert alipay_row["transaction_id"] == ALIPAY_TRANSACTION_ID

    ledger = _ledger([ccb_id, alipay_id])
    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    ledger_digest = _run_cli(tmp_path, "ledger-digest", "--ledger", str(ledger_path))["data"][
        "ledger_digest"
    ]
    assert ledger_digest == digest(ledger)

    decisions_dir = batch_dir / "decisions" / "v1"
    decisions_dir.mkdir(parents=True)
    header = {
        "schema": "t2f-decisions/1",
        "batch_id": batch_id,
        "ledger_digest": ledger_digest,
        "rules_ref": "demo-rules-v1",
    }
    decision = {
        "decision_id": "d1",
        "action": "import",
        "members": {ccb_ref: "primary", alipay_ref: "same_event"},
        "anchor": alipay_ref,
        "reason_code": "same_purchase",
        "reason": "已核实支付方式、时间和银行扣款属于同笔购买",
        "transaction": {
            "type": "withdrawal",
            "source": {"id": "101"},
            "destination": {"id": "201"},
            "amount_from": f"{ccb_ref}.actual_amount",
            "date_from": f"{alipay_ref}.occurred_at",
            "description": "示例文具",
            "category_id": "301",
            "budget_id": "401",
            "tags": ["示例"],
        },
    }
    shard = decisions_dir / "p01.jsonl"
    shard.write_text(
        "\n".join(
            json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            for item in (header, decision)
        )
        + "\n",
        encoding="utf-8",
    )

    common_args = (
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(ledger_path),
    )
    validated = _run_cli(tmp_path, "validate", *common_args)
    assert validated["command"] == "validate"
    assert validated["status"] == "passed"
    assert validated["batch_id"] == batch_id
    revision_id = validated["revision_id"]
    assert HASH_RE.fullmatch(revision_id)
    expected_counts = {
        "files": 2,
        "records": 2,
        "covered": 2,
        "decisions": 1,
        "import": 1,
        "existing": 0,
        "exclude": 0,
        "pending": 0,
    }
    assert validated["counts"] == expected_counts

    review_dir = batch_dir / "reviews" / revision_id
    report = json.loads((review_dir / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert report["batch_id"] == batch_id
    assert report["revision_id"] == revision_id
    assert report["counts"] == expected_counts

    expected_external_id = "t2f1_" + digest(["t2f1", "demo-ledger", alipay_id])
    resolved = _csv_rows(review_dir / "resolved.csv")
    resolved_header = resolved[0]
    resolved_by_ref = {
        row[resolved_header.index("ref")]: dict(zip(resolved_header, row, strict=True))
        for row in resolved[1:]
    }
    assert list(resolved_by_ref) == ["r1", "r2"]
    assert resolved_by_ref[ccb_ref]["record_id"] == ccb_id
    assert resolved_by_ref[alipay_ref]["record_id"] == alipay_id
    primary_row = resolved_by_ref[ccb_ref]
    support_row = resolved_by_ref[alipay_ref]
    assert primary_row["member_role"] == "primary"
    assert primary_row["anchor_ref"] == alipay_ref
    assert primary_row["transaction_ref"] == ccb_ref
    assert primary_row["external_id"] == expected_external_id
    assert primary_row["validation_state"] == "importable"
    assert support_row["member_role"] == "same_event"
    assert support_row["anchor_ref"] == ""
    assert support_row["transaction_ref"] == ccb_ref
    assert support_row["external_id"] == ""
    assert support_row["validation_state"] == "importable"
    for row in resolved_by_ref.values():
        assert row["decision_id"] == "d1"
        assert row["action"] == "import"
    assert primary_row["source"] == "ccb"
    assert primary_row["actual_amount"] == "30.50"
    assert support_row["source"] == "alipay"
    assert support_row["amount"] == "30.50"
    assert support_row["occurred_at"] == "2026-01-02T14:30:05"

    transactions = _jsonl(review_dir / "transactions.jsonl")
    assert len(transactions) == 1
    tx = transactions[0]
    assert tx["decision_id"] == "d1"
    assert len(tx["record_ids"]) == 2
    assert set(tx["record_ids"]) == {ccb_id, alipay_id}
    assert tx["external_id"] == expected_external_id
    assert tx["identity_scope"] == "batch_only"
    assert tx["type"] == "withdrawal"
    assert tx["source"] == {"id": "101"}
    assert tx["destination"] == {"id": "201"}
    assert tx["date"] == "2026-01-02 14:30:05"
    assert tx["book_date"] == ""
    assert tx["time_padded"] is False
    assert tx["amount"] == "30.50"
    assert tx["currency_code"] == "CNY"
    assert tx["foreign_amount"] == ""
    assert tx["foreign_currency_code"] == ""
    assert tx["description"] == "示例文具"
    assert tx["category_id"] == "301"
    assert tx["budget_id"] == "401"
    assert tx["tags"] == ["示例"]
    assert tx["notes"] == ""

    exported = _run_cli(
        tmp_path,
        "export",
        *common_args,
        "--expect-revision",
        revision_id,
    )
    assert exported["command"] == "export"
    assert exported["status"] == "exported"
    assert exported["batch_id"] == batch_id
    assert exported["revision_id"] == revision_id
    assert exported["counts"] == expected_counts
    export_dir = batch_dir / "exports" / revision_id
    expected_artifacts = {
        f"exports/{revision_id}/transactions.csv",
        f"exports/{revision_id}/import.json",
        f"exports/{revision_id}/reconcile.jsonl",
        f"exports/{revision_id}/checksums.json",
    }
    assert set(exported["artifacts"]) == expected_artifacts
    assert set(exported["data"]["official_artifacts"]) == {
        f"exports/{revision_id}/transactions.csv",
        f"exports/{revision_id}/import.json",
    }

    csv_bytes = (export_dir / "transactions.csv").read_bytes()
    assert not csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_text = csv_bytes.decode("utf-8")
    assert "\n" not in csv_text.replace("\r\n", "")
    csv_rows = _csv_rows(export_dir / "transactions.csv")
    assert csv_rows == [
        FIREFLY_COLUMNS,
        [
            "2026-01-02 14:30:05",
            "示例文具",
            "-30.50",
            "CNY",
            "101",
            "201",
            "",
            "",
            "",
            "301",
            "401",
            "示例",
            "",
            "",
            expected_external_id,
        ],
    ]

    config = json.loads((export_dir / "import.json").read_text(encoding="utf-8"))
    assert config["version"] == 3
    assert config["flow"] == "file"
    assert config["delimiter"] == "comma"
    assert config["headers"] is True
    assert config["conversion"] is False
    assert config["default_account"] == 101
    assert type(config["default_account"]) is int
    assert config["rules"] is False
    assert config["skip_form"] is False
    assert config["add_import_tag"] is False
    assert config["roles"] == FIREFLY_ROLES
    assert len(config["roles"]) == len(FIREFLY_COLUMNS) == 15
    assert config["do_mapping"] == [False] * 15
    assert config["mapping"] == {}
    assert config["duplicate_detection_method"] == "cell"
    assert config["ignore_duplicate_lines"] is False
    assert config["ignore_duplicate_transactions"] is False
    assert config["unique_column_index"] == 14
    assert config["unique_column_type"] == "external-id"
    assert config["date"] == "Y-m-d H:i:s"
    assert config["webhooks"] is False

    reconcile = _jsonl(export_dir / "reconcile.jsonl")
    assert len(reconcile) == 1
    entry = reconcile[0]
    assert entry["row"] == 2
    assert entry["external_id"] == expected_external_id
    assert entry["decision_id"] == "d1"
    assert len(entry["record_ids"]) == 2
    assert set(entry["record_ids"]) == {ccb_id, alipay_id}
    assert entry["amount"] == "30.50"
    assert entry["currency_code"] == "CNY"
    assert entry["date"] == "2026-01-02 14:30:05"
    assert entry["source"] == {"id": "101"}
    assert entry["destination"] == {"id": "201"}

    checksums = json.loads((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["revision_id"] == revision_id
    assert checksums["batch_id"] == batch_id
    assert checksums["status"] == "exported"
    export_names = ("transactions.csv", "import.json", "reconcile.jsonl")
    assert set(checksums["files"]) == set(export_names)
    for name in export_names:
        payload = (export_dir / name).read_bytes()
        assert checksums["files"][name] == {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
        }

    tracked = [
        batch_dir / "evidence" / "records.csv",
        batch_dir / "evidence" / "manifest.json",
        review_dir / "report.json",
        review_dir / "resolved.csv",
        review_dir / "transactions.jsonl",
        export_dir / "transactions.csv",
        export_dir / "import.json",
        export_dir / "reconcile.jsonl",
        export_dir / "checksums.json",
    ]
    first_payloads = {path: path.read_bytes() for path in tracked}

    reconverted = _run_cli(tmp_path, "convert", "--input", str(input_dir), "--out", str(batch_dir))
    assert reconverted["batch_id"] == batch_id
    revalidated = _run_cli(tmp_path, "validate", *common_args)
    assert revalidated["revision_id"] == revision_id
    reexported = _run_cli(
        tmp_path,
        "export",
        *common_args,
        "--expect-revision",
        revision_id,
    )
    assert reexported["revision_id"] == revision_id
    for path, payload in first_payloads.items():
        assert path.read_bytes() == payload

    repeat_batch = tmp_path / "batch_repeat"
    repeat_converted = _run_cli(
        tmp_path, "convert", "--input", str(input_dir), "--out", str(repeat_batch)
    )
    assert repeat_converted["batch_id"] == batch_id
    repeat_args = (
        "--input",
        str(input_dir),
        "--batch",
        str(repeat_batch),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(ledger_path),
    )
    repeat_validated = _run_cli(tmp_path, "validate", *repeat_args)
    assert repeat_validated["revision_id"] == revision_id
    repeat_exported = _run_cli(
        tmp_path,
        "export",
        *repeat_args,
        "--expect-revision",
        revision_id,
    )
    assert repeat_exported["revision_id"] == revision_id
    repeat_paths = [
        repeat_batch / "evidence" / "records.csv",
        repeat_batch / "evidence" / "manifest.json",
        repeat_batch / "reviews" / revision_id / "report.json",
        repeat_batch / "reviews" / revision_id / "resolved.csv",
        repeat_batch / "reviews" / revision_id / "transactions.jsonl",
        repeat_batch / "exports" / revision_id / "transactions.csv",
        repeat_batch / "exports" / revision_id / "import.json",
        repeat_batch / "exports" / revision_id / "reconcile.jsonl",
        repeat_batch / "exports" / revision_id / "checksums.json",
    ]
    for original, repeated in zip(tracked, repeat_paths, strict=True):
        assert repeated.read_bytes() == first_payloads[original]
