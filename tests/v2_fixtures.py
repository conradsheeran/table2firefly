"""Pure synthetic fixtures for the 0.2.0 independent acceptance tests.

Only invented CCB TXT rows, ledger snapshots, decision objects and readback
objects are built here.  Nothing reads ``samples/``, ``private/``, ``batches/``
or the network.  Every caller supplies a pytest ``tmp_path``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from typing import Any

from table2firefly import cli
from table2firefly.batch import build_batch
from table2firefly.models import CLI_SCHEMA, RECORD_COLUMNS, canonical, digest

CCB_PREAMBLE = (
    "开户机构：合成营业部 ",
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

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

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


def alipay_entry(
    *,
    moment: str,
    direction: str,
    amount: str,
    item: str,
    counterparty: str = "合成对方",
    category: str = "合成分类",
    method: str = "合成方式",
    status: str = "交易成功",
    transaction_id: str = "",
    order_id: str = "",
    memo: str = "",
) -> dict[str, str]:
    """Describe one synthetic Alipay detail row (``direction`` is 支出/收入/不计收支)."""
    return {
        "moment": moment,
        "direction": direction,
        "amount": amount,
        "item": item,
        "counterparty": counterparty,
        "category": category,
        "method": method,
        "status": status,
        "transaction_id": transaction_id,
        "order_id": order_id,
        "memo": memo,
    }


def write_alipay_statement(
    input_dir: Path,
    entries: list[dict[str, str]],
    *,
    name: str = "合成支付宝.csv",
    account: str = "synthetic@example.invalid",
) -> Path:
    """Write a strict GBK/CRLF synthetic Alipay CSV with matching controls."""
    input_dir.mkdir(parents=True, exist_ok=True)
    income_count = 0
    income_total = Decimal("0")
    expense_count = 0
    expense_total = Decimal("0")
    neutral_count = 0
    neutral_total = Decimal("0")
    for entry in entries:
        amount = Decimal(entry["amount"])
        if entry["direction"] == "收入":
            income_count += 1
            income_total += amount
        elif entry["direction"] == "支出":
            expense_count += 1
            expense_total += amount
        elif entry["direction"] == "不计收支":
            neutral_count += 1
            neutral_total += amount
        else:
            raise ValueError("direction must be 支出, 收入 or 不计收支")
    preamble = [
        "-" * 84,
        "导出信息：合成导出",
        "姓名：合成用户",
        f"支付宝账户：{account}",
        "起始时间：2026-10-01 00:00:00 终止时间：2026-10-31 23:59:59",
        "导出时间：2026-11-01 00:00:00",
        "导出时间：2026-11-01 00:00:01",
        f"共{len(entries)}笔记录",
        f"收入：{income_count}笔 {income_total:.2f}元",
        f"支出：{expense_count}笔 {expense_total:.2f}元",
        f"不计收支：{neutral_count}笔 {neutral_total:.2f}元",
        "",
        "字段说明：",
        *[f"{index}. 合成说明{index}；" for index in range(1, 9)],
        "",
        "-" * 24 + "合成支付宝账单" + "-" * 24,
    ]
    detail: list[str] = [_csv_line(list(ALIPAY_HEADER))]
    for index, entry in enumerate(entries, start=1):
        cells = [
            entry["moment"],
            entry["category"],
            entry["counterparty"],
            "",
            entry["item"],
            entry["direction"],
            entry["amount"],
            entry["method"],
            entry["status"],
            entry["transaction_id"] or f"202610{index:020d}",
            entry["order_id"] or f"M-{index:04d}",
            entry["memo"],
            "",
        ]
        detail.append(_csv_line(cells))
    text = "\r\n".join([*preamble, *detail]) + "\r\n"
    path = input_dir / name
    path.write_bytes(text.encode("gbk"))
    return path


def create_alipay_batch(
    workspace: Path,
    entries: list[dict[str, str]],
    *,
    label: str = "alipay",
) -> dict[str, Any]:
    """Convert a synthetic Alipay statement through the real CLI and read evidence."""
    input_dir = workspace / f"input-{label}"
    write_alipay_statement(input_dir, entries, name=f"合成-{label}.csv")
    batch_dir = workspace / f"batch-{label}"
    code, envelope, _raw = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0, envelope
    assert envelope["status"] == "converted"
    assert envelope["counts"] == {"files": 1, "records": len(entries)}
    batch_id = envelope["batch_id"]
    assert isinstance(batch_id, str) and HEX64_RE.fullmatch(batch_id)
    built = build_batch(str(input_dir))
    rows = [dict(row) for row in built.rows]
    assert len(rows) == len(entries)
    return {
        "input": input_dir,
        "batch_dir": batch_dir,
        "batch_id": batch_id,
        "rows": rows,
        "by_ref": {row["ref"]: row for row in rows},
        "record_id_by_ref": {row["ref"]: row["record_id"] for row in rows},
        "ref_by_record_id": {row["record_id"]: row["ref"] for row in rows},
    }


def v2_header(
    batch_id: str,
    ledger_digest: str,
    rules_digest: str,
    *,
    rules_ref: str = "synthetic-rules-v2",
) -> dict[str, str]:
    return {
        "schema": "t2f-decisions/2",
        "batch_id": batch_id,
        "ledger_digest": ledger_digest,
        "rules_ref": rules_ref,
        "rules_digest": rules_digest,
    }


def init_history(
    workspace: Path,
    ledger_path: Path,
    *,
    label: str = "history",
    recorded_at: str = "2026-10-01T00:00:00+08:00",
) -> dict[str, Any]:
    history_path = workspace / "private" / label
    code, envelope, _raw = run_cli(
        "history-init",
        "--history",
        str(history_path),
        "--ledger",
        str(ledger_path),
        "--mode",
        "empty",
        "--recorded-at",
        recorded_at,
        "--json",
    )
    assert code == 0, envelope
    digest = envelope["data"]["history_digest"]
    assert isinstance(digest, str) and HEX64_RE.fullmatch(digest)
    return {"path": history_path, "digest": digest, "envelope": envelope}


def ccb_entry(
    *,
    day: str,
    time: str = "09:00:00",
    direction: str = "out",
    amount: str = "100.00",
    summary: str = "合成消费",
    counterparty: str = "合成商户",
    account: str = "",
    location: str = "合成网点",
    booked_day: str | None = None,
) -> dict[str, str]:
    """Describe one synthetic CCB row using ISO day and exact decimal text."""
    return {
        "day": day,
        "booked_day": booked_day or day,
        "time": time,
        "direction": direction,
        "amount": amount,
        "summary": summary,
        "counterparty": counterparty,
        "account": account,
        "location": location,
    }


def _decimal_text(value: Decimal) -> str:
    return f"{value:.2f}"


def write_ccb_statement(
    input_dir: Path,
    entries: list[dict[str, str]],
    *,
    name: str = "合成账单.txt",
    opening_balance: str = "10000.00",
    account: str = "123456*********7890",
) -> Path:
    """Write a strict UTF-8/CRLF CCB TXT statement with a valid balance chain."""
    input_dir.mkdir(parents=True, exist_ok=True)
    balance = Decimal(opening_balance)
    rows: list[str] = []
    for entry in entries:
        amount = Decimal(entry["amount"])
        if entry["direction"] == "out":
            expense = entry["amount"]
            income = ""
            balance -= amount
        elif entry["direction"] == "in":
            expense = ""
            income = entry["amount"]
            balance += amount
        else:
            raise ValueError("direction must be in or out")
        day = entry["day"].replace("-", "")
        booked = entry["booked_day"].replace("-", "")
        cells = (
            booked,
            day,
            entry["time"],
            expense,
            income,
            _decimal_text(balance),
            "人民币",
            entry["summary"],
            entry["account"],
            entry["counterparty"],
            entry["location"],
        )
        if any("," in cell or "\r" in cell or "\n" in cell for cell in cells):
            raise ValueError("synthetic cells must not contain CSV separators")
        rows.append(",".join(cells))
    preamble = (
        CCB_PREAMBLE[0],
        CCB_PREAMBLE[1],
        f"账　　号：{account}",
    )
    text = "\r\n".join([*preamble, ",".join(CCB_HEADER), *rows]) + "\r\n"
    path = input_dir / name
    path.write_bytes(text.encode("utf-8"))
    return path


def run_cli(*args: str) -> tuple[int, dict[str, Any], str]:
    """Invoke the real CLI entry point and check its one-object envelope."""
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(args))
    raw = out.getvalue()
    assert err.getvalue() == "", err.getvalue()
    assert raw.endswith("\n")
    assert len(raw.splitlines()) == 1, raw
    envelope = json.loads(raw)
    assert isinstance(envelope, dict)
    assert envelope["schema"] == CLI_SCHEMA
    assert envelope["exit_code"] == code
    assert envelope["command"] in {
        "convert",
        "view",
        "validate",
        "export",
        "ledger-digest",
        "history-init",
        "history-status",
        "history-readback",
    }
    return code, envelope, raw


def create_batch(
    workspace: Path,
    entries: list[dict[str, str]],
    *,
    label: str = "batch",
) -> dict[str, Any]:
    """Write one synthetic statement, convert it through the real CLI, and read evidence."""
    input_dir = workspace / f"input-{label}"
    write_ccb_statement(input_dir, entries, name=f"合成-{label}.txt")
    batch_dir = workspace / f"batch-{label}"
    code, envelope, _raw = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0, envelope
    assert envelope["status"] == "converted"
    assert envelope["counts"] == {"files": 1, "records": len(entries)}
    batch_id = envelope["batch_id"]
    assert isinstance(batch_id, str) and HEX64_RE.fullmatch(batch_id)
    built = build_batch(str(input_dir))
    rows = [dict(row) for row in built.rows]
    assert len(rows) == len(entries)
    return {
        "input": input_dir,
        "batch_dir": batch_dir,
        "batch_id": batch_id,
        "rows": rows,
        "by_ref": {row["ref"]: row for row in rows},
        "record_id_by_ref": {row["ref"]: row["record_id"] for row in rows},
        "ref_by_record_id": {row["record_id"]: row["ref"] for row in rows},
    }


def create_mixed_batch(
    workspace: Path,
    statements: list[dict[str, Any]],
    *,
    label: str = "mixed",
) -> dict[str, Any]:
    """Write several synthetic statements (possibly different accounts) and convert."""
    input_dir = workspace / f"input-{label}"
    input_dir.mkdir(parents=True, exist_ok=True)
    expected_records = 0
    for statement in statements:
        kind = statement["kind"]
        entries = statement["entries"]
        expected_records += len(entries)
        if kind == "ccb":
            write_ccb_statement(
                input_dir,
                entries,
                name=statement["name"],
                account=statement.get("account", "123456*********7890"),
            )
        elif kind == "alipay":
            write_alipay_statement(
                input_dir,
                entries,
                name=statement["name"],
                account=statement.get("account", "synthetic@example.invalid"),
            )
        else:
            raise ValueError("unsupported synthetic statement kind")
    batch_dir = workspace / f"batch-{label}"
    code, envelope, _raw = run_cli(
        "convert", "--input", str(input_dir), "--out", str(batch_dir), "--json"
    )
    assert code == 0, envelope
    assert envelope["status"] == "converted"
    assert envelope["counts"] == {"files": len(statements), "records": expected_records}
    batch_id = envelope["batch_id"]
    assert isinstance(batch_id, str) and HEX64_RE.fullmatch(batch_id)
    built = build_batch(str(input_dir))
    rows = [dict(row) for row in built.rows]
    assert len(rows) == expected_records
    return {
        "input": input_dir,
        "batch_dir": batch_dir,
        "batch_id": batch_id,
        "rows": rows,
        "by_ref": {row["ref"]: row for row in rows},
        "record_id_by_ref": {row["ref"]: row["record_id"] for row in rows},
        "ref_by_record_id": {row["record_id"]: row["ref"] for row in rows},
    }


def read_records_csv(batch_dir: Path) -> list[dict[str, str]]:
    text = (batch_dir / "evidence" / "records.csv").read_bytes().decode("utf-8")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    assert rows[0] == list(RECORD_COLUMNS)
    return [dict(zip(RECORD_COLUMNS, row, strict=True)) for row in rows[1:]]


def make_ledger(
    checks: list[dict[str, Any]] | None = None,
    *,
    accounts_complete: bool = True,
    extra_accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a strict synthetic ``t2f-ledger/2`` snapshot."""
    accounts: list[dict[str, Any]] = [
        {"id": "101", "type": "asset", "name": "合成银行卡", "currency_code": "CNY"},
        {"id": "102", "type": "asset", "name": "合成零钱", "currency_code": "CNY"},
        {"id": "103", "type": "asset", "name": "合成美元账户", "currency_code": "USD"},
        {"id": "201", "type": "expense", "name": "合成商户", "currency_code": None},
        {"id": "202", "type": "expense", "name": "合成平台", "currency_code": None},
        {"id": "301", "type": "revenue", "name": "合成收入来源", "currency_code": None},
        {"id": "302", "type": "revenue", "name": "合成退款来源", "currency_code": None},
    ]
    if extra_accounts:
        accounts.extend(extra_accounts)
    return {
        "schema": "t2f-ledger/2",
        "ledger_namespace": "synthetic-ledger-v2",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": accounts,
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
        ],
        "categories": [
            {"id": "501", "name": "合成分类"},
            {"id": "502", "name": "合成退款分类"},
        ],
        "budgets": [{"id": "601", "name": "合成预算"}],
        "checks": list(checks or []),
        "accounts_complete": accounts_complete,
    }


def check_not_found(
    check_id: str,
    decision_id: str,
    item_id: str,
    record_ids: list[str],
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": list(record_ids),
        "checked_at": "2026-10-05T12:00:00+08:00",
        "scope": "合成账本全部账户，查询 2026-09-01 至 2026-10-31 及相邻记账日",
        "result": "not_found",
    }


def journal_side(
    account_id: str,
    direction: str,
    amount: str,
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
        value["foreign_currency_code"] = foreign_currency_code
    return value


def journal(
    journal_id: str,
    *,
    tx_type: str = "withdrawal",
    day: str = "2026-10-02",
    precision: str = "second",
    sides: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "journal_id": journal_id,
        "type": tx_type,
        "date": day,
        "precision": precision,
        "sides": sides
        if sides is not None
        else [
            journal_side("101", "out", "100.00", "CNY"),
            journal_side("201", "in", "100.00", "CNY"),
        ],
    }


def check_matched(
    check_id: str,
    decision_id: str,
    item_id: str,
    record_ids: list[str],
    *,
    group_id: str,
    journals: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "decision_id": decision_id,
        "item_id": item_id,
        "record_ids": list(record_ids),
        "checked_at": "2026-10-05T12:00:00+08:00",
        "scope": "合成账本全部账户，查询 2026-09-01 至 2026-10-31 及相邻记账日",
        "result": "matched",
        "group_id": group_id,
        "journals": journals,
    }


def write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical(value) + "\n", encoding="utf-8")
    return path


def write_ledger(
    workspace: Path, ledger: dict[str, Any], *, label: str = "ledger"
) -> dict[str, Any]:
    path = write_json(workspace / "private" / f"{label}.json", ledger)
    return {"path": path, "digest": digest(ledger), "value": ledger}


def write_rules(workspace: Path, text: str, *, label: str = "rules") -> dict[str, Any]:
    path = workspace / "private" / f"{label}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    path.write_bytes(data)
    return {"path": path, "digest": hashlib.sha256(data).hexdigest()}


def write_decisions(
    directory: Path,
    header: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    name: str = "part1.jsonl",
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    lines = [canonical(header), *(canonical(event) for event in events)]
    path = directory / name
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return path


def write_readback(workspace: Path, readback: dict[str, Any], *, label: str = "readback") -> Path:
    return write_json(workspace / "private" / f"{label}.json", readback)
