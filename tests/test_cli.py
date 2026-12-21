"""Synthetic end-to-end CLI tests (no real statements or sample files)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from table2firefly import batch as batch_mod
from table2firefly import cli, storage
from table2firefly.models import (
    CHECKSUMS_SCHEMA,
    CLI_SCHEMA,
    DECISIONS_SCHEMA,
    RECORD_COLUMNS,
    RESOLVED_DECISION_COLUMNS,
    REVIEW_SCHEMA,
    canonical,
    digest,
    load_json,
)

# ---------------------------------------------------------------------------
# Synthetic CCB TXT statement, ledger and decisions
# ---------------------------------------------------------------------------

PREAMBLE = (
    "开户机构：合成营业部 ",
    "币    种： 人民币",
    "账　　号：123456*********7890",
)
HEADER = (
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

# balance chain: first balance 1100.00; then +100.00-0? Let's keep consistent:
# row1 is first (no prior balance): balance 1100.00 after +100.00
# row2: 1100.00 - 30.50 = 1069.50
# row3: 1069.50 + 0.01 = 1069.51
# row4: 1069.51 - 69.51 = 1000.00
ROWS = (
    "20260102,20260102,09:00:01,,100.00,1100.00,人民币,合成工资,622202*********1234,合成公司,合成网点A",
    "20260102,20260102,10:00:00,30.50,,1069.50,人民币,合成早餐,,合成早餐店,合成网点B",
    "20260104,20260103,12:00:02,,0.01,1069.51,人民币,合成利息,1******5678,合成银行,合成网点C",
    "20260104,20260104,08:30:59,69.51,,1000.00,人民币,合成大额支出,1234567890123456,合成商户,合成网点D",
)


def write_statement(directory: Path, name: str = "合成账单.txt", rows=ROWS) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    text = "\r\n".join([*PREAMBLE, ",".join(HEADER), *rows]) + "\r\n"
    path = directory / name
    path.write_bytes(text.encode("utf-8"))
    return path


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


def _csv_line(cells: list[str]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(cells)
    return buffer.getvalue()[:-2]


def write_alipay_zero_statement(directory: Path, name: str = "合成零额.csv") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    preamble = [
        "-" * 84,
        "导出信息：合成导出",
        "姓名：合成用户",
        "支付宝账户：synthetic@example.invalid",
        "起始时间：2026-01-01 00:00:00 终止时间：2026-01-31 23:59:59",
        "导出时间：2026-02-01 00:00:00",
        "导出时间：2026-02-01 00:00:01",
        "共1笔记录",
        "收入：0笔 0.00元",
        "支出：0笔 0.00元",
        "不计收支：1笔 0.00元",
        "",
        "字段说明：",
        *[f"{index}. 合成说明{index}；" for index in range(1, 9)],
        "",
        "-" * 24 + "合成支付宝账单" + "-" * 24,
    ]
    row = [
        "2026-01-05 10:00:00",
        "投资理财",
        "合成对方",
        "",
        "合成零额",
        "不计收支",
        "0.00",
        "余额宝",
        "交易成功",
        "202601050000000000000000000000000001",
        "M-0001",
        "",
        "",
    ]
    lines = [*preamble, _csv_line(list(ALIPAY_HEADER)), _csv_line(row)]
    path = directory / name
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("gbk"))
    return path


def build_ledger(checks: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "ledger_namespace": "synthetic-ledger",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "合成银行卡", "currency_code": "CNY"},
            {"id": "201", "type": "expense", "name": "合成早餐店", "currency_code": None},
            {"id": "202", "type": "expense", "name": "合成商户", "currency_code": None},
            {"id": "301", "type": "revenue", "name": "合成公司", "currency_code": None},
            {"id": "302", "type": "revenue", "name": "合成银行", "currency_code": None},
        ],
        "currencies": [{"code": "CNY", "decimal_places": 2}],
        "categories": [{"id": "401", "name": "餐饮"}],
        "budgets": [{"id": "501", "name": "月度预算"}],
        "checks": checks,
        "accounts_complete": True,
    }


def ledger_for(decisions: list[dict[str, Any]], record_ids: dict[str, str]) -> dict[str, Any]:
    checks = [
        {
            "decision_id": decision["decision_id"],
            "record_ids": [record_ids[ref] for ref in decision["members"]],
            "checked_at": "2026-01-05T10:00:00+08:00",
            "scope": "合成账本全部账户，查询窗口 2026-01-01 至 2026-01-31",
            "result": "not_found",
        }
        for decision in decisions
        if decision.get("action") == "import"
    ]
    return build_ledger(checks)


def decision_for(ref: str, decision_id: str, *, kind: str) -> dict[str, Any]:
    if kind == "withdrawal":
        tx = {
            "type": "withdrawal",
            "source": {"id": "101"},
            "destination": {"id": "201" if ref == "r2" else "202"},
            "amount_from": f"{ref}.actual_amount",
            "date_from": f"{ref}.occurred_at",
            "description": "合成早餐" if ref == "r2" else "合成大额支出",
            "category_id": "401",
            "budget_id": "501",
            "tags": ["合成", "含 空格"],
            "notes": "合成备注，含逗号和“引号”",
        }
    else:
        tx = {
            "type": "deposit",
            "source": {"id": "301" if ref == "r1" else "302"},
            "destination": {"id": "101"},
            "amount_from": f"{ref}.actual_amount",
            "date_from": f"{ref}.occurred_at",
            "description": "合成工资" if ref == "r1" else "合成利息",
            "category_id": "",
            "budget_id": "",
            "tags": [],
            "notes": "",
        }
    return {
        "decision_id": decision_id,
        "action": "import",
        "members": {ref: "primary"},
        "anchor": ref,
        "reason_code": "same_purchase",
        "reason": "合成测试：确认同一笔消费",
        "transaction": tx,
    }


def write_shard(path: Path, header: dict[str, Any], decisions: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [canonical(header)] + [canonical(item) for item in decisions]
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def read_records_csv(batch_dir: Path) -> list[dict[str, str]]:
    text = (batch_dir / "evidence" / "records.csv").read_bytes().decode("utf-8")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    assert rows[0] == list(RECORD_COLUMNS)
    return [dict(zip(RECORD_COLUMNS, row, strict=True)) for row in rows[1:]]


def read_evidence_ids(batch_dir: Path) -> dict[str, str]:
    return {row["ref"]: row["record_id"] for row in read_records_csv(batch_dir)}


def full_decisions(record_ids: dict[str, str]) -> list[dict[str, Any]]:
    kinds = {"r1": "deposit", "r2": "withdrawal", "r3": "deposit", "r4": "withdrawal"}
    return [
        decision_for(ref, f"d{index}", kind=kinds[ref])
        for index, ref in enumerate(("r1", "r2", "r3", "r4"), start=1)
    ]


def header_for(batch_id: str, ledger_digest: str) -> dict[str, Any]:
    return {
        "schema": DECISIONS_SCHEMA,
        "batch_id": batch_id,
        "ledger_digest": ledger_digest,
        "rules_ref": "synthetic-rules-v1",
    }


def run_cli(*args: str) -> tuple[int, dict[str, Any], str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(args))
    raw = out.getvalue()
    assert raw.endswith("\n")
    assert len(raw.splitlines()) == 1, raw
    obj = json.loads(raw)
    assert isinstance(obj, dict)
    assert obj["schema"] == CLI_SCHEMA
    assert obj["exit_code"] == code
    return code, obj, raw, err.getvalue()


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "合成 工作区"
    root.mkdir()
    return root


@pytest.fixture()
def converted(workspace: Path) -> dict[str, Any]:
    input_dir = workspace / "input"
    write_statement(input_dir)
    batch_dir = workspace / "B"
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0, env
    return {"workspace": workspace, "input": input_dir, "batch": batch_dir, "env": env}


def prepare_decisions(
    batch_dir: Path,
    workspace: Path,
    *,
    decisions: list[dict[str, Any]] | None = None,
    ledger: dict[str, Any] | None = None,
    decisions_dir: Path | None = None,
) -> tuple[Path, Path, dict[str, Any], str]:
    record_ids = read_evidence_ids(batch_dir)
    if decisions is None:
        decisions = full_decisions(record_ids)
    if ledger is None:
        ledger = ledger_for(decisions, record_ids)
    ledger_path = workspace / "private" / "ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(canonical(ledger) + "\n", encoding="utf-8")
    ledger_digest = digest(ledger)
    if decisions_dir is None:
        decisions_dir = batch_dir / "decisions" / "v1"
    decisions_dir.mkdir(parents=True, exist_ok=True)
    write_shard(
        decisions_dir / "part1.jsonl",
        header_for(converted_batch_id(batch_dir), ledger_digest),
        decisions,
    )
    return ledger_path, decisions_dir, ledger, ledger_digest


def converted_batch_id(batch_dir: Path) -> str:
    manifest = load_json((batch_dir / "evidence" / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(manifest, dict)
    return str(manifest["batch_id"])


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------


def test_convert_builds_evidence_and_receipt(workspace: Path) -> None:
    input_dir = workspace / "input"
    write_statement(input_dir)
    batch_dir = workspace / "B"
    code, env, raw, err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0
    assert err == ""
    assert env["command"] == "convert"
    assert env["status"] == "converted"
    assert env["exit_code"] == 0
    assert env["counts"] == {"files": 1, "records": 4}
    assert env["artifacts"] == ["evidence/records.csv", "evidence/manifest.json"]
    assert env["data"] == {"reused": False}
    batch_id = env["batch_id"]
    assert len(batch_id) == 64 and all(c in "0123456789abcdef" for c in batch_id)
    assert env["revision_id"] == ""
    assert env["diagnostics"] == []
    assert (batch_dir / "evidence" / "records.csv").is_file()
    manifest_bytes = (batch_dir / "evidence" / "manifest.json").read_bytes()
    manifest = load_json(manifest_bytes.decode("utf-8"))
    assert isinstance(manifest, dict)
    assert manifest["batch_id"] == batch_id
    assert manifest["files"][0]["source"] == "ccb"
    assert manifest["files"][0]["variant"] == "txt"
    # stdout is safe: no sensitive statement values, no absolute paths.
    for secret in ("123456", "5678", "合成早餐", "合成公司", str(workspace)):
        assert secret not in raw
    # Original file remains read-only to the tool (bytes unchanged).
    assert "合成早餐".encode() in (input_dir / "合成账单.txt").read_bytes()


def test_convert_allows_txt_and_reuses_only_identical_output(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    input_dir: Path = converted["input"]
    evidence_before = (batch_dir / "evidence" / "records.csv").read_bytes()

    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0
    assert env["data"] == {"reused": True}
    assert (batch_dir / "evidence" / "records.csv").read_bytes() == evidence_before

    other = converted["workspace"] / "other_input"
    write_statement(other, rows=ROWS[:2])
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(other), "--out", str(batch_dir), "--json"
    )
    assert code == 7
    assert env["status"] == "error"
    assert env["diagnostics"][0]["code"] == "output_conflict"
    assert (batch_dir / "evidence" / "records.csv").read_bytes() == evidence_before
    # The old batch still self-verifies.
    code, view_env, _raw, _err = run_cli("view", "--batch", str(batch_dir), "--json")
    assert code == 0
    assert view_env["counts"]["records"] == 4


def test_convert_rejects_input_output_overlap(workspace: Path) -> None:
    input_dir = workspace / "input"
    write_statement(input_dir)
    inside = input_dir / "out"
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(inside), "--json"
    )
    assert code == 7
    assert env["diagnostics"][0]["code"] == "path_overlap"
    assert not inside.exists()
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(input_dir), "--json"
    )
    assert code == 7


def test_convert_rejects_output_file_and_bad_input(workspace: Path) -> None:
    input_dir = workspace / "input"
    write_statement(input_dir)
    out_file = workspace / "file.txt"
    out_file.write_text("keep", encoding="utf-8")
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(out_file), "--json"
    )
    assert code == 7
    assert out_file.read_text(encoding="utf-8") == "keep"

    missing = workspace / "missing"
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(missing), "--out", str(workspace / "B2"), "--json"
    )
    assert code == 2
    assert env["diagnostics"][0]["code"] == "input_not_found"


def test_convert_rejects_unknown_statement_content(workspace: Path) -> None:
    input_dir = workspace / "input"
    input_dir.mkdir()
    (input_dir / "notes.txt").write_text("SYNTHETIC_UNKNOWN_SECRET", encoding="utf-8")
    code, env, raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(workspace / "B"), "--json"
    )
    assert code == 3
    assert env["diagnostics"][0]["code"]
    assert "SYNTHETIC_UNKNOWN_SECRET" not in raw
    assert not (workspace / "B" / "evidence").exists()


# ---------------------------------------------------------------------------
# view
# ---------------------------------------------------------------------------


def test_view_default_page_is_safe_and_paged(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    code, env, raw, _err = run_cli("view", "--batch", str(batch_dir), "--json")
    assert code == 0
    assert env["status"] == "ok"
    assert env["batch_id"] == converted["env"]["batch_id"]
    data = env["data"]
    assert data["mode"] == "page"
    assert data["total"] == 4
    assert data["returned"] == 4
    assert data["next_cursor"] is None
    assert [item["ref"] for item in data["items"]] == ["r1", "r2", "r3", "r4"]
    for item in data["items"]:
        assert item["record_id"].startswith("t2frec1_")
        assert item["source"] == "ccb"
        assert "source_file" not in item
        assert "account_raw" not in item
        assert "counterparty_account_raw" not in item
        assert "raw_cells_json" not in item
        assert "memo_raw" not in item
        assert "balance" not in item
        assert "balance_currency" not in item
        assert isinstance(item["flags"], list)
    assert data["items"][0]["occurred_at"] == "2026-01-02T09:00:01"
    assert data["items"][0]["actual_amount"] == "100.00"
    assert data["items"][1]["direction"] == "out"
    assert data["items"][1]["counterparty_raw"] == "合成早餐店"
    # Default projection does not leak the original file name or account numbers.
    for secret in ("合成账单.txt", "622202", "1234567890123456"):
        assert secret not in raw

    code, page1, _raw, _err = run_cli("view", "--batch", str(batch_dir), "--limit", "2", "--json")
    assert code == 0
    assert [item["ref"] for item in page1["data"]["items"]] == ["r1", "r2"]
    assert page1["data"]["next_cursor"] == "r2"
    assert page1["counts"] == {"records": 4, "returned": 2}

    code, page2, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--limit", "2", "--cursor", "r2", "--json"
    )
    assert code == 0
    assert [item["ref"] for item in page2["data"]["items"]] == ["r3", "r4"]
    assert page2["data"]["next_cursor"] is None

    code, beyond, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--cursor", "r4", "--json"
    )
    assert code == 0
    assert beyond["data"]["items"] == []
    assert beyond["data"]["next_cursor"] is None


def test_view_refs_and_sensitive_are_explicit(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    code, env, raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--refs", "r3,r1,r3", "--json"
    )
    assert code == 0
    items = env["data"]["items"]
    assert env["data"]["mode"] == "refs"
    assert [item["ref"] for item in items] == ["r3", "r1"]
    assert items[0]["record_id"].startswith("t2frec1_")
    # --refs alone does not expose raw cells, accounts, source file names or balances.
    assert "raw_cells_json" not in items[0]
    assert "source_file" not in items[0]
    assert "account_raw" not in items[0]
    assert "balance" not in items[0]
    assert "622202" not in raw and "合成账单.txt" not in raw
    assert raw.count("\n") == 1

    code, env, raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--refs", "r3", "--include-sensitive", "--json"
    )
    assert code == 0
    item = env["data"]["items"][0]
    assert item["raw_cells_json"].startswith("[")
    assert item["source_file"] == "合成账单.txt"
    assert item["counterparty_account_raw"] == "1******5678"
    assert "balance" in item

    code, env, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--limit", "1", "--include-sensitive", "--json"
    )
    assert code == 0
    item = env["data"]["items"][0]
    assert item["source_file"] == "合成账单.txt"
    assert "622202" in item["counterparty_account_raw"]
    assert "raw_cells_json" in item
    assert "balance" in item

    for bad_ref in ("r0", "r5", "x1", ""):
        code, env, _raw, _err = run_cli(
            "view", "--batch", str(batch_dir), "--refs", bad_ref, "--json"
        )
        assert code == 2
        assert env["diagnostics"][0]["code"] == "invalid_arguments"


def test_view_uncovered_from_draft_decisions(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    record_ids = read_evidence_ids(batch_dir)
    ledger = ledger_for([decision_for("r2", "d1", kind="withdrawal")], record_ids)
    draft_dir = workspace / "draft"
    draft_dir.mkdir()
    header = header_for(converted["env"]["batch_id"], digest(ledger))
    # Partial, deliberately malformed trailing line: view is best effort for drafts.
    text = (
        "\n".join(
            [
                canonical(header),
                canonical(decision_for("r2", "d1", kind="withdrawal")),
                "{broken json SECRET_DRAFT_VALUE",
            ]
        )
        + "\n"
    )
    (draft_dir / "draft.jsonl").write_text(text, encoding="utf-8")
    # A shard bound to a different batch must not hide same-named refs of this batch.
    foreign_header = header_for("f" * 64, digest(ledger))
    foreign = [
        decision_for(ref, f"x{i}", kind="withdrawal")
        for i, ref in enumerate(("r1", "r3", "r4"), start=1)
    ]
    write_shard(draft_dir / "foreign.jsonl", foreign_header, foreign)
    # A shard with a broken header must not hide any ref either.
    (draft_dir / "broken.jsonl").write_text(
        '{"schema":"t2f-decisions/1","members":{"r1":"primary"}}\n', encoding="utf-8"
    )

    code, env, raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--decisions",
        str(draft_dir),
        "--uncovered",
        "--limit",
        "2",
        "--json",
    )
    assert code == 0
    data = env["data"]
    assert data["mode"] == "uncovered"
    assert data["uncovered_count"] == 3
    assert [item["ref"] for item in data["items"]] == ["r1", "r3"]
    assert data["next_cursor"] == "r3"
    assert "SECRET_DRAFT_VALUE" not in raw

    code, env, _raw, _err = run_cli("view", "--batch", str(batch_dir), "--uncovered", "--json")
    assert code == 2
    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--decisions",
        str(draft_dir),
        "--uncovered",
        "--refs",
        "r1",
        "--json",
    )
    assert code == 2


def test_view_rejects_bad_paging_and_tampered_batch(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    for extra in (("--limit", "0"), ("--limit", "1001"), ("--cursor", "bad")):
        code, env, _raw, _err = run_cli("view", "--batch", str(batch_dir), *extra, "--json")
        assert code == 2
        assert env["diagnostics"][0]["code"] == "invalid_arguments"

    records_path = batch_dir / "evidence" / "records.csv"
    original = records_path.read_bytes()
    records_path.write_bytes(original.replace(b"100.00", b"999.00"))
    code, env, _raw, _err = run_cli("view", "--batch", str(batch_dir), "--json")
    assert code == 4
    assert env["diagnostics"][0]["code"] in (
        "evidence_mismatch",
        "invalid_evidence_csv",
        "parse_failed",
    )
    records_path.write_bytes(original)


# ---------------------------------------------------------------------------
# ledger-digest
# ---------------------------------------------------------------------------


def test_ledger_digest_is_strict_and_read_only(workspace: Path) -> None:
    ledger_path, _decisions_dir, ledger, expected = prepare_decisions(
        _mini_batch(workspace), workspace
    )
    code, env, raw, _err = run_cli("ledger-digest", "--ledger", str(ledger_path), "--json")
    assert code == 0
    assert env["command"] == "ledger-digest"
    assert env["data"] == {"ledger_digest": expected}
    assert expected == digest(ledger)
    assert str(workspace) not in raw

    bad = workspace / "bad_ledger.json"
    for payload in (
        "{not json",
        '{"secret":1.5}',
        '{"secret":1,"secret":2}',
        '["secret"]',
        '{"secret":NaN}',
    ):
        bad.write_text(payload, encoding="utf-8")
        code, env, raw, _err = run_cli("ledger-digest", "--ledger", str(bad), "--json")
        assert code == 2
        assert env["diagnostics"][0]["code"] == "invalid_ledger"
        assert "secret" not in raw

    code, env, _raw, _err = run_cli(
        "ledger-digest", "--ledger", str(workspace / "missing.json"), "--json"
    )
    assert code == 2


def _mini_batch(workspace: Path) -> Path:
    input_dir = workspace / "mini_input"
    write_statement(input_dir)
    batch_dir = workspace / "mini_B"
    code, env, _raw, _err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0
    return batch_dir


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def test_validate_full_flow_and_determinism(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    decisions = full_decisions(record_ids)
    ledger_path, decisions_dir, ledger, ledger_digest = prepare_decisions(
        batch_dir, workspace, decisions=decisions
    )

    args = (
        "validate",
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
        "--json",
    )
    code, env, raw, err = run_cli(*args)
    assert code == 0, env
    assert err == ""
    assert env["command"] == "validate"
    assert env["status"] == "passed"
    assert env["batch_id"] == batch_id
    revision_id = env["revision_id"]
    assert len(revision_id) == 64 and all(c in "0123456789abcdef" for c in revision_id)
    assert env["counts"] == {
        "files": 1,
        "records": 4,
        "covered": 4,
        "decisions": 4,
        "import": 4,
        "existing": 0,
        "exclude": 0,
        "pending": 0,
    }
    assert env["artifacts"] == [
        f"reviews/{revision_id}/report.json",
        f"reviews/{revision_id}/resolved.csv",
        f"reviews/{revision_id}/transactions.jsonl",
    ]
    assert env["data"] == {"reused": False}
    review_dir = batch_dir / "reviews" / revision_id
    report = load_json((review_dir / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == REVIEW_SCHEMA
    assert report["revision_id"] == revision_id
    assert report["batch_id"] == batch_id
    assert report["status"] == "passed"
    assert report["counts"] == env["counts"]
    assert report["diagnostics"] == []

    resolved_bytes = (review_dir / "resolved.csv").read_bytes()
    assert not resolved_bytes.startswith(b"\xef\xbb\xbf")
    resolved_rows = list(csv.reader(io.StringIO(resolved_bytes.decode("utf-8"), newline="")))
    header = resolved_rows[0]
    assert header[: len(RECORD_COLUMNS)] == list(RECORD_COLUMNS)
    assert header[
        len(RECORD_COLUMNS) : len(RECORD_COLUMNS) + len(RESOLVED_DECISION_COLUMNS)
    ] == list(RESOLVED_DECISION_COLUMNS)
    assert len(resolved_rows) == 1 + 4
    assert all(len(row) == len(header) for row in resolved_rows[1:])
    by_ref = {
        row[header.index("ref")]: dict(zip(header, row, strict=True)) for row in resolved_rows[1:]
    }
    assert set(by_ref) == {"r1", "r2", "r3", "r4"}
    assert by_ref["r2"]["decision_id"] == "d2"
    assert by_ref["r2"]["action"] == "import"
    assert by_ref["r2"]["member_role"] == "primary"
    assert by_ref["r2"]["anchor_ref"] == "r2"
    assert by_ref["r2"]["external_id"].startswith("t2f1_")
    assert by_ref["r2"]["validation_state"]

    tx_lines = (review_dir / "transactions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(tx_lines) == 4
    txs = [load_json(line) for line in tx_lines]
    for tx in txs:
        assert isinstance(tx, dict)
        assert tx["external_id"].startswith("t2f1_")
        assert tx["identity_scope"] == "batch_only"
        assert "T" not in tx["date"]
        assert tx["currency_code"] == "CNY"
    # Sorted by date then external_id; dates are Shanghai local projected values.
    assert [tx["date"] for tx in txs] == [
        "2026-01-02 09:00:01",
        "2026-01-02 10:00:00",
        "2026-01-03 12:00:02",
        "2026-01-04 08:30:59",
    ]
    assert [tx["amount"] for tx in txs] == ["100.00", "30.50", "0.01", "69.51"]
    assert [tx["type"] for tx in txs] == ["deposit", "withdrawal", "deposit", "withdrawal"]
    # transaction rows align with resolved primary rows.
    for tx in txs:
        primary = next(
            row
            for row in by_ref.values()
            if row["decision_id"] == tx["decision_id"] and row["member_role"] == "primary"
        )
        assert primary["external_id"] == tx["external_id"]
        assert primary["record_id"] in tx["record_ids"]
    # stdout remains safe: no raw descriptions, paths or account fragments.
    for secret in ("合成早餐", "合成公司", "123456", str(workspace), str(batch_dir)):
        assert secret not in raw

    # Rerun is stable, reuses identical review and same revision.
    code2, env2, _raw2, _err2 = run_cli(*args)
    assert code2 == 0
    assert env2["revision_id"] == revision_id
    assert env2["data"] == {"reused": True}

    # Same decision set split/reordered across shards yields the same revision and bytes.
    alt_dir = batch_dir / "decisions" / "alt"
    alt_dir.mkdir(parents=True)
    header = header_for(batch_id, ledger_digest)
    reordered = list(reversed(decisions))
    write_shard(alt_dir / "zeta.jsonl", header, reordered[:2])
    write_shard(alt_dir / "alpha.jsonl", header, reordered[2:])
    code3, env3, _raw3, _err3 = run_cli(
        "validate",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(alt_dir),
        "--ledger",
        str(ledger_path),
        "--json",
    )
    assert code3 == 0, env3
    assert env3["revision_id"] == revision_id
    assert env3["data"] == {"reused": True}
    assert (review_dir / "transactions.jsonl").read_bytes() == ("\n".join(tx_lines) + "\n").encode(
        "utf-8"
    )


def test_validate_rejects_stale_evidence_and_receipt(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    ledger_path, decisions_dir, _ledger, _dg = prepare_decisions(batch_dir, workspace)

    base = [
        "validate",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(ledger_path),
        "--json",
    ]

    code, env, _raw, _err = run_cli(*base, "--expect-batch", "0" * 64)
    assert code == 4
    assert env["diagnostics"][0]["code"] == "batch_digest_mismatch"

    # Changed original input is caught by rebuilding from originals.
    statement = input_dir / "合成账单.txt"
    original = statement.read_bytes()
    statement.write_bytes(original.replace("合成早餐".encode(), "合成早点".encode()))
    code, env, _raw, _err = run_cli(*base, "--expect-batch", batch_id)
    assert code == 4
    statement.write_bytes(original)

    # Tampered evidence CSV fails even if manifest is untouched.
    records_path = batch_dir / "evidence" / "records.csv"
    ev_original = records_path.read_bytes()
    records_path.write_bytes(ev_original.replace(b"100.00", b"100.01"))
    code, env, _raw, _err = run_cli(*base, "--expect-batch", batch_id)
    assert code == 4
    records_path.write_bytes(ev_original)

    # Tampered manifest fails.
    manifest_path = batch_dir / "evidence" / "manifest.json"
    m_original = manifest_path.read_bytes()
    manifest_path.write_bytes(m_original.replace(b'"record_count":4', b'"record_count":5'))
    code, env, _raw, _err = run_cli(*base, "--expect-batch", batch_id)
    assert code == 4
    manifest_path.write_bytes(m_original)

    # Batch directory overlapping input is rejected before parsing.
    code, env, _raw, _err = run_cli(
        "validate",
        "--input",
        str(batch_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(ledger_path),
        "--json",
    )
    assert code == 7
    assert env["diagnostics"][0]["code"] == "path_overlap"


def test_validate_uncovered_and_draft(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    partial = [decision_for("r2", "d1", kind="withdrawal")]
    ledger_path, decisions_dir, _ledger, _dg = prepare_decisions(
        batch_dir, workspace, decisions=partial
    )
    args = [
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
        "--json",
    ]
    code, env, raw, _err = run_cli("validate", *args)
    assert code == 5
    assert env["status"] == "error"
    assert env["batch_id"] == batch_id
    assert [d["code"] for d in env["diagnostics"]] == ["uncovered_record"] * 3
    assert [d["ref"] for d in env["diagnostics"]] == ["r1", "r3", "r4"]
    assert not (batch_dir / "reviews").exists()

    code, env, raw, _err = run_cli("validate", "--draft", *args)
    assert code == 6
    assert env["status"] == "draft"
    assert [d["ref"] for d in env["diagnostics"]] == ["r1", "r3", "r4"]
    assert all(d["hint"] for d in env["diagnostics"])
    assert not (batch_dir / "reviews").exists()
    assert not (batch_dir / "exports").exists()

    # Even a complete draft never publishes a passing review or yields a revision.
    complete_dir = batch_dir / "decisions" / "complete-draft"
    complete_dir.mkdir(parents=True)
    full_decs = full_decisions(record_ids)
    complete_ledger = ledger_for(full_decs, record_ids)
    ledger_path.write_text(canonical(complete_ledger) + "\n", encoding="utf-8")
    ledger_digest = digest(complete_ledger)
    write_shard(
        complete_dir / "all.jsonl",
        header_for(batch_id, ledger_digest),
        full_decs,
    )
    code, env, _raw, _err = run_cli(
        "validate",
        "--draft",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(complete_dir),
        "--ledger",
        str(ledger_path),
        "--json",
    )
    assert code == 6
    assert env["status"] == "draft"
    assert env["revision_id"] == ""
    assert env["diagnostics"][0]["code"] == "draft_not_exportable"
    assert not (batch_dir / "reviews").exists()
    assert not (batch_dir / "exports").exists()


def test_validate_shard_header_and_json_errors_are_safe(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    decisions = full_decisions(record_ids)
    ledger_path, decisions_dir, ledger, ledger_digest = prepare_decisions(batch_dir, workspace)
    shard = decisions_dir / "part1.jsonl"

    def validate() -> tuple[int, dict[str, Any], str]:
        code, env, raw, _err = run_cli(
            "validate",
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
            "--json",
        )
        return code, env, raw

    bad_headers = [
        (
            dict(header_for(batch_id, ledger_digest), batch_id="f" * 64),
            "decision_batch_mismatch",
            "batch_id",
        ),
        (
            dict(header_for(batch_id, ledger_digest), ledger_digest="e" * 64),
            "decision_ledger_mismatch",
            "ledger_digest",
        ),
        (
            dict(header_for(batch_id, ledger_digest), schema="t2f-decisions/9"),
            "unsupported_decision_schema",
            "schema",
        ),
        (
            dict(header_for(batch_id, ledger_digest), rules_ref=""),
            "invalid_decision_header",
            "rules_ref",
        ),
        (
            dict(header_for(batch_id, ledger_digest), extra="SECRET_HEADER_VALUE"),
            "invalid_decision_header",
            "header",
        ),
    ]
    for header, code_name, field in bad_headers:
        write_shard(shard, header, decisions)
        code, env, raw = validate()
        assert code == 5, (code_name, env)
        diag = env["diagnostics"][0]
        assert diag["code"] == code_name
        assert diag["field"] == field
        assert diag["shard"] == 1 and diag["line"] == 1
        assert "SECRET_HEADER_VALUE" not in raw
        assert str(workspace) not in raw
        assert "part1.jsonl" not in raw

    # Duplicate JSON key in a decision line is rejected without echoing values.
    header = header_for(batch_id, ledger_digest)
    shard.write_text(
        canonical(header)
        + "\n"
        + '{"decision_id":"SECRET_ID","decision_id":"other","reason":"SECRET_REASON"}\n',
        encoding="utf-8",
    )
    code, env, raw = validate()
    assert code == 5
    diag = env["diagnostics"][0]
    assert diag["code"] == "invalid_decision_json"
    assert diag["shard"] == 1 and diag["line"] == 2
    assert "SECRET_ID" not in raw and "SECRET_REASON" not in raw

    # Float in JSONL is rejected (strict JSON).
    shard.write_text(canonical(header) + '\n{"decision_id":"d1","amount":1.5}\n', encoding="utf-8")
    code, env, raw = validate()
    assert code == 5
    assert env["diagnostics"][0]["code"] == "invalid_decision_json"

    # Missing shards directory.
    empty_dir = workspace / "empty_decisions"
    empty_dir.mkdir()
    code, env, raw, _err = run_cli(
        "validate",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(empty_dir),
        "--ledger",
        str(ledger_path),
        "--json",
    )
    assert code == 5
    assert env["diagnostics"][0]["code"] == "no_decision_shards"

    # rules_ref must be identical across every shard header of the batch.
    shard.write_bytes(
        ("\n".join([canonical(header)] + [canonical(d) for d in decisions]) + "\n").encode()
    )
    other_header = dict(header, rules_ref="synthetic-rules-v2")
    write_shard(decisions_dir / "part2.jsonl", other_header, [])
    code, env, raw = validate()
    assert code == 5
    diag = env["diagnostics"][0]
    assert diag["code"] == "decision_rules_mismatch"
    assert diag["field"] == "rules_ref"
    assert diag["shard"] == 2 and diag["line"] == 1
    (decisions_dir / "part2.jsonl").unlink()
    shard.write_bytes(
        ("\n".join([canonical(header)] + [canonical(d) for d in decisions]) + "\n").encode()
    )

    # Invalid ledger is exit 2 before decision errors.
    shard.write_bytes(
        ("\n".join([canonical(header)] + [canonical(d) for d in decisions]) + "\n").encode()
    )
    bad_ledger = workspace / "bad_ledger.json"
    bad_ledger.write_text('{"target_versions": {}}', encoding="utf-8")
    code, env, raw, _err = run_cli(
        "validate",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(decisions_dir),
        "--ledger",
        str(bad_ledger),
        "--json",
    )
    assert code == 2
    assert env["diagnostics"][0]["code"]


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def test_export_publishes_official_and_local_files(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    ledger_path, decisions_dir, ledger, ledger_digest = prepare_decisions(batch_dir, workspace)

    common = [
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
    ]
    # Get the validated revision first.
    code, venv, _raw, _err = run_cli("validate", *common, "--json")
    assert code == 0, venv
    revision_id = venv["revision_id"]

    # Wrong expect-revision fails before creating output.
    code, env, raw, _err = run_cli("export", *common, "--expect-revision", "0" * 64, "--json")
    assert code == 4
    assert env["diagnostics"][0]["code"] == "revision_mismatch"
    assert not (batch_dir / "exports").exists()

    code, env, raw, err = run_cli("export", *common, "--expect-revision", revision_id, "--json")
    assert code == 0, env
    assert err == ""
    assert env["status"] == "exported"
    assert env["revision_id"] == revision_id
    assert env["batch_id"] == batch_id
    assert env["counts"] == venv["counts"]
    assert env["artifacts"] == [
        f"exports/{revision_id}/transactions.csv",
        f"exports/{revision_id}/import.json",
        f"exports/{revision_id}/reconcile.jsonl",
        f"exports/{revision_id}/checksums.json",
    ]
    assert env["data"] == {
        "reused": False,
        "official_artifacts": [
            f"exports/{revision_id}/transactions.csv",
            f"exports/{revision_id}/import.json",
        ],
    }
    export_dir = batch_dir / "exports" / revision_id
    files = sorted(p.name for p in export_dir.iterdir())
    assert files == ["checksums.json", "import.json", "reconcile.jsonl", "transactions.csv"]

    csv_bytes = (export_dir / "transactions.csv").read_bytes()
    assert not csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"), newline="")))
    assert len(csv_rows) == 5
    assert csv_rows[0][0] == "date"
    assert csv_rows[0][-1] == "external_id"
    assert all(len(row) == 15 for row in csv_rows)
    assert [row[0] for row in csv_rows[1:]] == [
        "2026-01-02 09:00:01",
        "2026-01-02 10:00:00",
        "2026-01-03 12:00:02",
        "2026-01-04 08:30:59",
    ]
    assert [row[2] for row in csv_rows[1:]] == ["100.00", "-30.50", "0.01", "-69.51"]
    external_ids = [row[14] for row in csv_rows[1:]]
    assert len(set(external_ids)) == 4
    assert all(value.startswith("t2f1_") for value in external_ids)

    config = load_json((export_dir / "import.json").read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    assert config["version"] == 3
    assert config["flow"] == "file"
    assert config["unique_column_type"] == "external-id"
    assert config["roles"][-1] == "external-id"

    reconcile_lines = (export_dir / "reconcile.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(reconcile_lines) == 4
    reconciles = [load_json(line) for line in reconcile_lines]
    assert [item["row"] for item in reconciles] == [2, 3, 4, 5]
    assert [item["external_id"] for item in reconciles] == external_ids
    assert [item["record_ids"] for item in reconciles] == [
        [record_ids[ref]] for ref in ("r1", "r2", "r3", "r4")
    ]
    assert all(item["decision_id"].startswith("d") for item in reconciles)
    assert [item["amount"] for item in reconciles] == ["100.00", "30.50", "0.01", "69.51"]

    checksums = load_json((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["schema"] == CHECKSUMS_SCHEMA
    assert checksums["revision_id"] == revision_id
    assert set(checksums["files"]) == {"transactions.csv", "import.json", "reconcile.jsonl"}
    for name, entry in checksums["files"].items():
        payload = (export_dir / name).read_bytes()
        assert entry["sha256"] == hashlib.sha256(payload).hexdigest()
        assert entry["bytes"] == len(payload)

    # stdout safe.
    for secret in ("合成早餐", "合成公司", "123456", str(workspace), str(batch_dir)):
        assert secret not in raw

    # Identical rerun reuses without rewriting.
    code2, env2, _raw2, _err2 = run_cli(
        "export", *common, "--expect-revision", revision_id, "--json"
    )
    assert code2 == 0
    assert env2["data"]["reused"] is True
    assert (export_dir / "transactions.csv").read_bytes() == csv_bytes

    # Existing export with different bytes is a conflict and is not overwritten.
    reconcile_path = export_dir / "reconcile.jsonl"
    reconcile_path.write_bytes(b"tampered\r\n")
    code3, env3, raw3, _err3 = run_cli(
        "export", *common, "--expect-revision", revision_id, "--json"
    )
    assert code3 == 7
    assert env3["diagnostics"][0]["code"] == "output_conflict"
    assert reconcile_path.read_bytes() == b"tampered\r\n"


def test_existing_all_records_publishes_local_only_and_nothing_to_import(
    converted: dict[str, Any],
) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    specs = [
        ("r1", "in", "100.00"),
        ("r2", "out", "30.50"),
        ("r3", "in", "0.01"),
        ("r4", "out", "69.51"),
    ]
    decisions = []
    checks = []
    for index, (ref, direction, amount) in enumerate(specs, start=1):
        decision_id = f"e{index}"
        group_id = str(500 + index)
        journal_id = str(600 + index)
        decisions.append(
            {
                "decision_id": decision_id,
                "action": "existing",
                "members": {ref: "primary"},
                "existing_group_id": group_id,
                "existing_journal_id": journal_id,
                "reason_code": "matched_existing",
                "reason": "合成测试：已在账本核对",
            }
        )
        checks.append(
            {
                "decision_id": decision_id,
                "record_ids": [record_ids[ref]],
                "checked_at": "2026-01-05T10:00:00+08:00",
                "scope": "合成账本全部账户，查询窗口 2026-01-01 至 2026-01-31",
                "result": "matched",
                "group_id": group_id,
                "journal_id": journal_id,
                "amount": amount,
                "currency_code": "CNY",
                "direction": direction,
            }
        )
    ledger = build_ledger(checks)
    ledger_path = workspace / "private2" / "ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(canonical(ledger) + "\n", encoding="utf-8")
    decisions_dir = batch_dir / "decisions" / "existing"
    write_shard(decisions_dir / "all.jsonl", header_for(batch_id, digest(ledger)), decisions)

    common = [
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
    ]
    code, venv, _raw, _err = run_cli("validate", *common, "--json")
    assert code == 0, venv
    assert venv["status"] == "nothing_to_import"
    assert venv["counts"]["import"] == 0
    assert venv["counts"]["existing"] == 4
    assert venv["counts"]["records"] == 4
    revision_id = venv["revision_id"]
    assert len(revision_id) == 64
    review_dir = batch_dir / "reviews" / revision_id
    assert (review_dir / "transactions.jsonl").read_bytes() == b""
    report = load_json((review_dir / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "nothing_to_import"

    code, eenv, _raw, _err = run_cli("export", *common, "--expect-revision", revision_id, "--json")
    assert code == 0, eenv
    assert eenv["status"] == "nothing_to_import"
    assert eenv["revision_id"] == revision_id
    assert eenv["data"]["official_artifacts"] == []
    assert eenv["artifacts"] == [
        f"exports/{revision_id}/reconcile.jsonl",
        f"exports/{revision_id}/checksums.json",
    ]
    export_dir = batch_dir / "exports" / revision_id
    assert sorted(p.name for p in export_dir.iterdir()) == ["checksums.json", "reconcile.jsonl"]
    assert (export_dir / "reconcile.jsonl").read_bytes() == b""
    assert not (export_dir / "transactions.csv").exists()
    assert not (export_dir / "import.json").exists()
    checksums = load_json((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["schema"] == CHECKSUMS_SCHEMA
    assert checksums["status"] == "nothing_to_import"
    assert checksums["counts"]["import"] == 0
    assert set(checksums["files"]) == {"reconcile.jsonl"}


def test_pending_decision_blocks_export_with_exit_six(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    # r2 is pending; other records are excluded with proven zero/no movement is
    # not available for CCB, so use existing checks for the rest.
    specs = [
        ("r1", "in", "100.00"),
        ("r3", "in", "0.01"),
        ("r4", "out", "69.51"),
    ]
    decisions: list[dict[str, Any]] = [
        {
            "decision_id": "p1",
            "action": "pending",
            "members": {"r2": "primary"},
            "reason_code": "needs_confirmation",
            "reason": "合成测试：待确认",
        }
    ]
    checks = []
    for index, (ref, direction, amount) in enumerate(specs, start=1):
        decision_id = f"e{index}"
        group_id = str(500 + index)
        journal_id = str(600 + index)
        decisions.append(
            {
                "decision_id": decision_id,
                "action": "existing",
                "members": {ref: "primary"},
                "existing_group_id": group_id,
                "existing_journal_id": journal_id,
                "reason_code": "matched_existing",
                "reason": "合成测试：已在账本核对",
            }
        )
        checks.append(
            {
                "decision_id": decision_id,
                "record_ids": [record_ids[ref]],
                "checked_at": "2026-01-05T10:00:00+08:00",
                "scope": "合成账本全部账户",
                "result": "matched",
                "group_id": group_id,
                "journal_id": journal_id,
                "amount": amount,
                "currency_code": "CNY",
                "direction": direction,
            }
        )
    ledger = build_ledger(checks)
    ledger_path = workspace / "pending_ledger.json"
    ledger_path.write_text(canonical(ledger) + "\n", encoding="utf-8")
    decisions_dir = batch_dir / "decisions" / "pending"
    write_shard(decisions_dir / "p.jsonl", header_for(batch_id, digest(ledger)), decisions)
    common = [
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
        "--json",
    ]
    code, env, raw, _err = run_cli("validate", *common)
    assert code == 6
    assert env["diagnostics"][0]["code"] == "pending_unresolved"
    assert not (batch_dir / "reviews").exists()
    code, env, raw, _err = run_cli("export", *common, "--expect-revision", "0" * 64)
    assert code == 6
    assert env["diagnostics"][0]["code"] == "pending_unresolved"
    assert not (batch_dir / "exports").exists()


def test_export_does_not_trust_review_and_fails_on_bad_decisions(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    decisions = full_decisions(record_ids)
    ledger_path, decisions_dir, ledger, ledger_digest = prepare_decisions(batch_dir, workspace)

    common = [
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
    ]
    code, venv, _raw, _err = run_cli("validate", *common, "--json")
    assert code == 0
    revision_id = venv["revision_id"]

    # Changing a decision changes the revision; old revision cannot be exported.
    changed = [dict(item) for item in decisions]
    changed[1] = decision_for("r2", "d2", kind="withdrawal")
    changed[1]["transaction"] = dict(changed[1]["transaction"], description="合成早餐 改")
    write_shard(decisions_dir / "part1.jsonl", header_for(batch_id, ledger_digest), changed)
    code, env, _raw, _err = run_cli("export", *common, "--expect-revision", revision_id, "--json")
    assert code == 4
    assert env["diagnostics"][0]["code"] == "revision_mismatch"
    new_revision = None
    code, venv2, _raw, _err = run_cli("validate", *common, "--json")
    assert code == 0
    new_revision = venv2["revision_id"]
    assert new_revision != revision_id
    code, env, _raw, _err = run_cli("export", *common, "--expect-revision", new_revision, "--json")
    assert code == 0
    assert (batch_dir / "exports" / new_revision / "transactions.csv").is_file()

    # Restore and verify draft does not bypass export validation.
    write_shard(decisions_dir / "part1.jsonl", header_for(batch_id, ledger_digest), decisions)
    # Draft with uncovered records cannot export (export has no draft mode).
    partial_dir = batch_dir / "decisions" / "partial"
    partial_dir.mkdir()
    write_shard(partial_dir / "p.jsonl", header_for(batch_id, ledger_digest), decisions[:2])
    code, env, _raw, _err = run_cli(
        "export",
        "--input",
        str(input_dir),
        "--batch",
        str(batch_dir),
        "--expect-batch",
        batch_id,
        "--decisions",
        str(partial_dir),
        "--ledger",
        str(ledger_path),
        "--expect-revision",
        revision_id,
        "--json",
    )
    assert code == 5
    assert env["command"] == "export"
    assert [d["code"] for d in env["diagnostics"]] == ["uncovered_record"] * 2
    # No export directory was created for the partial revision.
    assert sorted(p.name for p in (batch_dir / "exports").iterdir()) == [new_revision]


# ---------------------------------------------------------------------------
# argument handling and process behavior
# ---------------------------------------------------------------------------


def test_invalid_arguments_emit_safe_json_only() -> None:
    code, env, raw, err = run_cli("convert", "--input", "SECRET_INPUT_PATH", "--json")
    assert code == 2
    assert env["diagnostics"][0]["code"] == "invalid_arguments"
    assert "SECRET_INPUT_PATH" not in raw
    assert err == ""
    code, env, raw, _err = run_cli("unknown-command", "--secret", "VALUE")
    assert code == 2
    assert env["diagnostics"][0]["code"] == "invalid_arguments"
    assert "VALUE" not in raw
    code, env, raw, _err = run_cli()
    assert code == 2
    assert env["command"] == ""


def test_module_entry_point_writes_single_json_object(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "table2firefly",
            "view",
            "--batch",
            str(batch_dir),
            "--limit",
            "1",
            "--json",
        ],
        capture_output=True,
        env=env,
        timeout=60,
    )
    stdout = proc.stdout.decode("utf-8")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    assert stderr == ""
    assert len(stdout.splitlines()) == 1
    assert stdout.endswith("\n")
    obj = json.loads(stdout)
    assert obj["schema"] == CLI_SCHEMA
    assert obj["command"] == "view"
    assert proc.returncode == 0
    assert obj["exit_code"] == 0
    assert obj["counts"]["returned"] == 1
    item = obj["data"]["items"][0]
    for hidden in (
        "source_file",
        "account_raw",
        "counterparty_account_raw",
        "raw_cells_json",
        "balance",
    ):
        assert hidden not in item
    assert "合成账单.txt" not in stdout
    assert "622202" not in stdout


# ---------------------------------------------------------------------------
# View filters, diagnostic sanitization and zero-amount all-excluded flow
# ---------------------------------------------------------------------------


def test_view_source_and_date_filters_preserve_refs(converted: dict[str, Any]) -> None:
    batch_dir: Path = converted["batch"]

    code, env, _raw, _err = run_cli("view", "--batch", str(batch_dir), "--source", "ccb", "--json")
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r1", "r2", "r3", "r4"]
    assert env["data"]["filtered_total"] == 4

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--from-date",
        "2026-01-02",
        "--to-date",
        "2026-01-02",
        "--json",
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r1", "r2"]
    assert env["data"]["filtered_total"] == 2
    assert env["data"]["next_cursor"] is None
    assert env["counts"] == {"records": 4, "returned": 2}

    code, env, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--from-date", "2026-01-03", "--json"
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r3", "r4"]

    code, env, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--to-date", "2026-01-02", "--json"
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r1", "r2"]

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--source",
        "ccb",
        "--from-date",
        "2026-01-03",
        "--to-date",
        "2026-01-04",
        "--json",
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r3", "r4"]

    code, env, _raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--source", "alipay", "--json"
    )
    assert code == 0
    assert env["data"]["items"] == []
    assert env["data"]["filtered_total"] == 0

    # Filters run before cursor pagination and keep original short refs.
    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--from-date",
        "2026-01-03",
        "--limit",
        "1",
        "--json",
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r3"]
    assert env["data"]["next_cursor"] == "r3"
    assert env["data"]["filtered_total"] == 2

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--from-date",
        "2026-01-03",
        "--cursor",
        "r3",
        "--limit",
        "1",
        "--json",
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r4"]
    assert env["data"]["next_cursor"] is None

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--from-date",
        "2026-01-03",
        "--cursor",
        "r2",
        "--limit",
        "1",
        "--json",
    )
    assert code == 0
    assert [item["ref"] for item in env["data"]["items"]] == ["r3"]
    assert env["data"]["next_cursor"] == "r3"

    for options, field in (
        (("--from-date", "2026-1-02"), "from_date"),
        (("--to-date", "2026-02-30"), "to_date"),
        (("--from-date", "20260102"), "from_date"),
        (("--to-date", "2026-01-02T00:00:00"), "to_date"),
    ):
        code, env, _raw, _err = run_cli("view", "--batch", str(batch_dir), *options, "--json")
        assert code == 2
        assert env["diagnostics"][0]["code"] == "invalid_arguments"
        assert env["diagnostics"][0]["field"] == field

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--from-date",
        "2026-01-04",
        "--to-date",
        "2026-01-02",
        "--json",
    )
    assert code == 2
    assert env["diagnostics"][0]["code"] == "invalid_date_range"

    code, env, raw, _err = run_cli(
        "view", "--batch", str(batch_dir), "--source", "SECRET_SOURCE", "--json"
    )
    assert code == 2
    assert env["diagnostics"][0]["field"] == "source"
    assert "SECRET_SOURCE" not in raw

    for options in (
        ("--source", "ccb"),
        ("--from-date", "2026-01-02"),
        ("--to-date", "2026-01-03"),
    ):
        code, env, _raw, _err = run_cli(
            "view", "--batch", str(batch_dir), "--refs", "r1", *options, "--json"
        )
        assert code == 2
        assert env["diagnostics"][0]["code"] == "invalid_arguments"
        assert env["diagnostics"][0]["field"] == "refs"


def test_view_filters_after_uncovered_and_missing_time_excluded(
    converted: dict[str, Any],
) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    batch_id = converted["env"]["batch_id"]
    draft_dir = workspace / "filter_draft"
    write_shard(
        draft_dir / "draft.jsonl",
        header_for(batch_id, "0" * 64),
        [
            decision_for("r1", "d1", kind="deposit"),
            decision_for("r3", "d2", kind="deposit"),
        ],
    )
    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(batch_dir),
        "--decisions",
        str(draft_dir),
        "--uncovered",
        "--source",
        "ccb",
        "--from-date",
        "2026-01-04",
        "--to-date",
        "2026-01-04",
        "--json",
    )
    assert code == 0
    data = env["data"]
    assert data["mode"] == "uncovered"
    assert data["uncovered_count"] == 2
    assert data["filtered_total"] == 1
    assert [item["ref"] for item in data["items"]] == ["r4"]

    # Synthetic batch with a date-only record, a timed record and a missing time.
    records = [
        {
            "record_no": "1",
            "occurred_at": "2026-01-02",
            "time_precision": "day",
            "amount": "1.00",
            "currency": "CNY",
            "direction": "out",
        },
        {
            "record_no": "2",
            "occurred_at": "",
            "time_precision": "unknown",
            "amount": "2.00",
            "currency": "CNY",
            "direction": "out",
        },
        {
            "record_no": "3",
            "occurred_at": "2026-01-03T10:00:00",
            "time_precision": "second",
            "amount": "3.00",
            "currency": "CNY",
            "direction": "out",
        },
    ]
    meta = {
        "source": "icbc_cny",
        "variant": "synthetic",
        "encoding": "utf-8",
        "header": ["合成列"],
        "header_row": 1,
        "preamble": [],
        "footer": [],
        "controls": {"note": "synthetic"},
    }

    def parse(_data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
        return dict(meta), [dict(record) for record in records]

    custom_input = workspace / "custom_input"
    custom_input.mkdir()
    (custom_input / "part.bin").write_bytes(b"synthetic")
    custom_build = batch_mod.build_batch(str(custom_input), parser=parse)
    custom_batch = workspace / "custom_B"
    storage.publish_directory(custom_batch / "evidence", batch_mod.evidence_files(custom_build))

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(custom_batch),
        "--from-date",
        "2026-01-02",
        "--to-date",
        "2026-01-02",
        "--json",
    )
    assert code == 0
    assert [item["occurred_at"] for item in env["data"]["items"]] == ["2026-01-02"]
    assert env["data"]["filtered_total"] == 1

    code, env, _raw, _err = run_cli(
        "view",
        "--batch",
        str(custom_batch),
        "--from-date",
        "2026-01-01",
        "--to-date",
        "2026-12-31",
        "--json",
    )
    assert code == 0
    assert [item["occurred_at"] for item in env["data"]["items"]] == [
        "2026-01-02",
        "2026-01-03T10:00:00",
    ]

    code, env, _raw, _err = run_cli("view", "--batch", str(custom_batch), "--json")
    assert code == 0
    assert env["data"]["filtered_total"] == 3
    assert "" in [item["occurred_at"] for item in env["data"]["items"]]


def test_problem_diagnostics_sanitizes_external_decision_ids(
    converted: dict[str, Any],
) -> None:
    batch_dir: Path = converted["batch"]
    workspace: Path = converted["workspace"]
    input_dir: Path = converted["input"]
    batch_id = converted["env"]["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    ledger = ledger_for([], record_ids)
    ledger_path = workspace / "sanitize_ledger.json"
    ledger_path.write_text(canonical(ledger) + "\n", encoding="utf-8")
    decisions_dir = batch_dir / "decisions" / "sanitize"
    decisions_dir.mkdir(parents=True)
    shard = decisions_dir / "s.jsonl"
    header = header_for(batch_id, digest(ledger))

    for decision_id, expected_ref in (
        ("SECRET_DECISION_42", ""),
        ("d77", "d77"),
        ("d1234567890123", ""),
    ):
        write_shard(
            shard,
            header,
            [
                {
                    "decision_id": decision_id,
                    "action": "update",
                    "members": {
                        "r1": "primary",
                        "r2": "same_event",
                        "r3": "same_event",
                        "r4": "context",
                    },
                }
            ],
        )
        code, env, raw, _err = run_cli(
            "validate",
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
            "--json",
        )
        assert code == 5
        diag = env["diagnostics"][0]
        assert diag["code"] == "invalid_action"
        assert diag["field"] == "action"
        assert diag["ref"] == expected_ref
        assert "SECRET_DECISION_42" not in raw


def test_zero_amount_exclusion_publishes_local_only_nothing_to_import(
    workspace: Path,
) -> None:
    input_dir = workspace / "alipay_input"
    write_alipay_zero_statement(input_dir)
    batch_dir = workspace / "B_zero"
    code, env, _raw, err = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0, env
    assert err == ""
    assert env["counts"] == {"files": 1, "records": 1}
    batch_id = env["batch_id"]
    record_ids = read_evidence_ids(batch_dir)
    assert list(record_ids) == ["r1"]
    row = read_records_csv(batch_dir)[0]
    assert row["source"] == "alipay"
    assert row["amount"] == "0.00"
    assert row["currency"] == "CNY"
    assert row["direction"] == "neutral"

    decisions = [
        {
            "decision_id": "d1",
            "action": "exclude",
            "members": {"r1": "primary"},
            "reason_code": "no_movement",
            "reason": "合成测试：零额且无资金移动",
        }
    ]
    ledger = ledger_for(decisions, record_ids)
    ledger_path = workspace / "zero_private" / "ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(canonical(ledger) + "\n", encoding="utf-8")
    decisions_dir = batch_dir / "decisions" / "v1"
    write_shard(decisions_dir / "all.jsonl", header_for(batch_id, digest(ledger)), decisions)

    common = [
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
    ]
    code, venv, _raw, _err = run_cli("validate", *common, "--json")
    assert code == 0, venv
    assert venv["status"] == "nothing_to_import"
    assert venv["counts"] == {
        "files": 1,
        "records": 1,
        "covered": 1,
        "decisions": 1,
        "import": 0,
        "existing": 0,
        "exclude": 1,
        "pending": 0,
    }
    revision_id = venv["revision_id"]
    review_dir = batch_dir / "reviews" / revision_id
    assert (review_dir / "transactions.jsonl").read_bytes() == b""
    report = load_json((review_dir / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "nothing_to_import"
    resolved_text = (review_dir / "resolved.csv").read_text(encoding="utf-8")
    resolved_rows = list(csv.reader(io.StringIO(resolved_text, newline="")))
    header = resolved_rows[0]
    assert header[: len(RECORD_COLUMNS)] == list(RECORD_COLUMNS)
    resolved = dict(zip(header, resolved_rows[1], strict=True))
    assert resolved["action"] == "exclude"
    assert resolved["validation_state"] == "excluded"
    assert resolved["reason_code"] == "no_movement"
    assert resolved["external_id"] == ""
    assert resolved["amount"] == "0.00"

    code, eenv, eraw, _err = run_cli("export", *common, "--expect-revision", revision_id, "--json")
    assert code == 0, eenv
    assert eenv["status"] == "nothing_to_import"
    assert eenv["revision_id"] == revision_id
    assert eenv["data"]["official_artifacts"] == []
    export_dir = batch_dir / "exports" / revision_id
    assert sorted(path.name for path in export_dir.iterdir()) == [
        "checksums.json",
        "reconcile.jsonl",
    ]
    assert not (export_dir / "transactions.csv").exists()
    assert not (export_dir / "import.json").exists()
    assert (export_dir / "reconcile.jsonl").read_bytes() == b""
    checksums = load_json((export_dir / "checksums.json").read_text(encoding="utf-8"))
    assert checksums["status"] == "nothing_to_import"
    assert set(checksums["files"]) == {"reconcile.jsonl"}
    assert "202601050000" not in eraw
