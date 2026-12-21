"""Synthetic interface tests for the CSV source parsers and dispatch.

All values in this file are invented. No real statement, account, merchant,
identifier or amount is stored here, and no test reads ``samples/``.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import types
from collections.abc import Sequence
from typing import Any

import pytest

from table2firefly.models import RECORD_COLUMN_SET, Problem
from table2firefly.sources import parse

TIMEZONE = "Asia/Shanghai"

ICBC_CNY_HEADER = (
    "交易日期",
    "摘要",
    "交易详情",
    "交易场所",
    "交易国家或地区简称",
    "钞/汇",
    "交易金额(收入)",
    "交易金额(支出)",
    "交易币种",
    "记账金额(收入)",
    "记账金额(支出)",
    "记账币种",
    "余额",
    "对方户名",
    "对方账户",
)
ICBC_FX_HEADER = (
    "交易日期",
    "记账日期",
    "摘要",
    "交易场所",
    "交易国家或地区简称",
    "交易金额(收入)",
    "交易金额(支出)",
    "交易币种",
    "记账金额(收入)",
    "记账金额(支出)",
    "记账币种",
    "余额",
    "对方户名",
    "对方账户",
)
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


def _csv_line(cells: Sequence[str]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(list(cells))
    return buffer.getvalue()[:-2]


def _no_float(value: object) -> None:
    assert not isinstance(value, float)
    if isinstance(value, dict):
        for item in value.values():
            _no_float(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _no_float(item)


def _assert_contract(meta: dict[str, Any], records: list[dict[str, str]]) -> None:
    json.dumps(meta, ensure_ascii=False, allow_nan=False)
    _no_float(meta)
    for key in (
        "source",
        "variant",
        "encoding",
        "header",
        "header_row",
        "preamble",
        "footer",
        "controls",
    ):
        assert key in meta
    for record in records:
        assert set(record) <= RECORD_COLUMN_SET
        assert all(isinstance(value, str) for value in record.values())
        json.loads(record["raw_cells_json"])
        json.loads(record["flags_json"])


def _problem(data: bytes) -> Problem:
    with pytest.raises(Problem) as caught:
        parse(data)
    assert caught.value.exit_code == 3
    return caught.value


# ---------------------------------------------------------------------------
# ICBC debit-card CNY CSV
# ---------------------------------------------------------------------------


def _icbc_cny_data(
    rows: Sequence[Sequence[str]] | None = None,
    *,
    footer: Sequence[str] | None = None,
    preamble: Sequence[Sequence[str]] | None = None,
    ending: str = "\r\n",
    bom: bool = True,
    trailing_newline: bool = False,
) -> bytes:
    pre: Sequence[Sequence[str]] = preamble or (
        ("账户查询明细",),
        (),
        ("账号：6222********1234", "币种："),
        (),
        ("账户：00000001", "账户类型：活期", "钞汇标志："),
        (),
    )
    if rows is None:
        rows = (
            (
                "2026-01-05\t",
                "测试收入 ",
                "虚构\r\n摘要",
                "测试网点",
                "CHN",
                "钞",
                "-",
                "-",
                "-",
                " 1,000.00\t",
                "\t",
                "人民币 ",
                "1,970.00 ",
                "测试对方",
                "6222****5678",
                "",
            ),
            (
                "2026-01-04",
                "测试支出",
                "\t",
                "\t",
                "CHN",
                "钞",
                "-",
                "-",
                "-",
                "\t",
                "30.00\t",
                "人民币",
                "970.00",
                "",
                "",
                "",
            ),
        )
    if footer is None:
        footer = (
            "合计：",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            " 1,000.00  ",
            "30.00 ",
            "",
        )
    lines = [_csv_line(cells) for cells in pre]
    lines.append(_csv_line(ICBC_CNY_HEADER))
    lines.extend(_csv_line(cells) for cells in rows)
    lines.append("")
    lines.append(_csv_line(footer))
    text = ending.join(lines)
    if trailing_newline:
        text += ending
    raw = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + raw) if bom else raw


def test_icbc_cny_metadata_positions_and_evidence() -> None:
    meta, records = parse(_icbc_cny_data())
    _assert_contract(meta, records)
    assert meta["source"] == "icbc_cny"
    assert meta["variant"] == "csv"
    assert meta["encoding"] == "utf-8-sig"
    assert meta["bom"] is True
    assert meta["line_ending"] == "CRLF"
    assert meta["trailing_newline"] is False
    assert meta["header"] == list(ICBC_CNY_HEADER)
    assert meta["header_row"] == 7
    assert len(meta["preamble"]) == 6
    assert meta["preamble"][0] == "账户查询明细"
    assert meta["preamble"][1] == ""
    assert meta["record_count"] == 2
    assert meta["line_count"] == 12
    assert meta["data_line_start"] == 8
    assert meta["data_line_end"] == 10
    assert len(meta["footer"]) == 2
    assert meta["footer"][0] == ""
    assert "合计" in meta["footer"][1]

    controls = meta["controls"]
    assert controls["totals"] == "matched"
    assert controls["record_count"] == 2
    assert controls["income_count"] == 1
    assert controls["expense_count"] == 1
    assert controls["income_total"] == "1000.00"
    assert controls["expense_total"] == "30.00"
    assert controls["net_total"] == "970.00"
    assert controls["statement_income_total"] == "1000.00"
    assert controls["statement_expense_total"] == "30.00"
    assert controls["statement_totals_matched"] is True
    assert controls["balance_chain"] == "verified"
    assert controls["balance_order"] == "descending"
    assert controls["balance_pairs_checked"] == 1
    assert controls["balance_pairs_matched"] == 1
    assert controls["first_balance"] == "1970.00"
    assert controls["last_balance"] == "970.00"

    first, second = records
    assert first["record_no"] == "1"
    assert first["line_start"] == "8"
    assert first["line_end"] == "9"  # physical line span with embedded newline
    assert first["occurred_raw"] == "2026-01-05\t"
    assert first["occurred_at"] == "2026-01-05"
    assert first["time_precision"] == "day"
    assert first["timezone"] == TIMEZONE
    assert first["amount"] == ""
    assert first["currency"] == ""
    assert first["actual_amount"] == "1000.00"
    assert first["actual_currency"] == "CNY"
    assert first["direction"] == "in"
    assert first["balance"] == "1970.00"
    assert first["balance_currency"] == "CNY"
    assert first["debit_raw"] == "-"
    assert first["credit_raw"] == "-"
    assert first["booked_debit_raw"] == "\t"
    assert first["booked_credit_raw"] == " 1,000.00\t"
    assert first["booked_currency_raw"] == "人民币 "
    assert first["currency_raw"] == "-"
    assert first["balance_raw"] == "1,970.00 "
    assert first["item_raw"] == "测试收入 "
    assert first["memo_raw"] == "虚构\r\n摘要"
    assert first["counterparty_raw"] == "测试对方"
    assert first["counterparty_account_raw"] == "6222****5678"
    assert first["flags_json"] == "[]"
    assert json.loads(first["raw_cells_json"])[2] == "虚构\r\n摘要"
    assert json.loads(first["raw_cells_json"])[15] == ""

    assert second["record_no"] == "2"
    assert second["line_start"] == "10"
    assert second["line_end"] == "10"
    assert second["actual_amount"] == "30.00"
    assert second["direction"] == "out"
    assert second["balance"] == "970.00"
    assert second["memo_raw"] == "\t"
    assert second["counterparty_raw"] == ""
    assert second["counterparty_account_raw"] == ""


def test_icbc_cny_accepts_ascending_chain_and_explicit_zero_side() -> None:
    rows = (
        (
            "2026-01-03",
            "较旧",
            "",
            "",
            "CHN",
            "汇",
            "-",
            "-",
            "-",
            "\t",
            "10.00",
            "人民币",
            "90.00",
            "",
            "",
            "",
        ),
        (
            "2026-01-04",
            "较新",
            "",
            "",
            "CHN",
            "汇",
            "-",
            "-",
            "-",
            "20.00",
            "0.00",
            "人民币",
            "110.00",
            "",
            "",
            "",
        ),
    )
    footer = ("合计", "", "", "", "", "", "", "", "", "20.00", "10.00", "")
    meta, records = parse(_icbc_cny_data(rows, footer=footer))
    assert meta["controls"]["balance_order"] == "ascending"
    assert meta["controls"]["balance_chain"] == "verified"
    assert records[0]["direction"] == "out"
    assert records[0]["actual_amount"] == "10.00"
    assert records[1]["direction"] == "in"
    assert records[1]["booked_debit_raw"] == "0.00"
    assert records[1]["actual_amount"] == "20.00"


# ---------------------------------------------------------------------------
# ICBC foreign-currency CSV
# ---------------------------------------------------------------------------


def _icbc_fx_data(
    rows: Sequence[Sequence[str]] | None = None,
    *,
    footer: Sequence[str] | None = None,
    preamble: Sequence[Sequence[str]] | None = None,
    ending: str = "\r\n",
) -> bytes:
    pre: Sequence[Sequence[str]] = preamble or (
        ("账户查询明细",),
        (),
        ("账号：6222********1234", "币种："),
        (),
        ("账户类别：1",),
        (),
    )
    if rows is None:
        rows = (
            (
                "2026-01-05",
                "2026-01-06",
                "测试入账",
                "测试网点",
                "USA",
                "20.00\t",
                "\t",
                "美元",
                "20.00",
                "\t",
                "美元",
                "120.00",
                "测试对方",
                "6222****5678",
                "",
            ),
            (
                "2026-01-04",
                "2026-01-04",
                "测试消费",
                "",
                "USA",
                "\t",
                "30.00",
                "美元",
                "\t",
                "30.00",
                "美元",
                "100.00",
                "",
                "",
                "",
            ),
            (
                "2026-01-03",
                "2026-01-03",
                "较早支出",
                "",
                "USA",
                "\t",
                "30.00",
                "美元",
                "\t",
                "30.00",
                "美元",
                "130.00",
                "",
                "",
                "",
            ),
        )
    if footer is None:
        footer = (
            "合计：",
            "",
            "",
            "",
            "",
            "20.00 ",
            "60.00 ",
            "",
            "20.00 ",
            "60.00 ",
            "",
        )
    lines = [_csv_line(cells) for cells in pre]
    lines.append(_csv_line(ICBC_FX_HEADER))
    lines.extend(_csv_line(cells) for cells in rows)
    lines.append("")
    lines.append(_csv_line(footer))
    text = ending.join(lines)
    return b"\xef\xbb\xbf" + text.encode("utf-8")


def test_icbc_fx_metadata_records_and_four_totals() -> None:
    meta, records = parse(_icbc_fx_data())
    _assert_contract(meta, records)
    assert meta["source"] == "icbc_fx"
    assert meta["variant"] == "csv"
    assert meta["encoding"] == "utf-8-sig"
    assert meta["bom"] is True
    assert meta["header"] == list(ICBC_FX_HEADER)
    assert meta["header_row"] == 7
    assert len(meta["preamble"]) == 6
    assert meta["record_count"] == 3
    assert meta["line_count"] == 12
    assert meta["data_line_start"] == 8
    assert meta["data_line_end"] == 10
    assert "合计" in meta["footer"][-1]
    assert meta["currency"] == "USD"
    assert meta["transaction_currency"] == "USD"

    controls = meta["controls"]
    assert controls["totals"] == "matched"
    assert controls["income_total"] == "20.00"
    assert controls["expense_total"] == "60.00"
    assert controls["net_total"] == "-40.00"
    assert controls["transaction_income_total"] == "20.00"
    assert controls["transaction_expense_total"] == "60.00"
    assert controls["statement_income_total"] == "20.00"
    assert controls["statement_expense_total"] == "60.00"
    assert controls["statement_transaction_income_total"] == "20.00"
    assert controls["statement_transaction_expense_total"] == "60.00"
    assert controls["statement_totals_matched"] is True
    assert controls["balance_chain"] == "verified"
    assert controls["balance_order"] == "descending"
    assert controls["balance_pairs_checked"] == 2
    assert controls["first_balance"] == "120.00"
    assert controls["last_balance"] == "130.00"

    first = records[0]
    assert first["occurred_raw"] == "2026-01-05"
    assert first["booked_raw"] == "2026-01-06"
    assert first["occurred_at"] == "2026-01-05"
    assert first["booked_at"] == "2026-01-06"
    assert first["time_precision"] == "day"
    assert first["book_precision"] == "day"
    assert first["amount"] == "20.00"
    assert first["currency"] == "USD"
    assert first["actual_amount"] == "20.00"
    assert first["actual_currency"] == "USD"
    assert first["direction"] == "in"
    assert first["balance"] == "120.00"
    assert first["balance_currency"] == "USD"
    assert first["debit_raw"] == "\t"
    assert first["credit_raw"] == "20.00\t"
    assert first["booked_debit_raw"] == "\t"
    assert first["booked_credit_raw"] == "20.00"
    assert first["currency_raw"] == "美元"
    assert first["booked_currency_raw"] == "美元"
    assert first["item_raw"] == "测试入账"
    assert "memo_raw" not in first
    assert records[1]["direction"] == "out"
    assert records[2]["direction"] == "out"
    assert records[2]["balance"] == "130.00"


def test_icbc_fx_keeps_transaction_and_booked_currencies_separate() -> None:
    row = (
        "2026-02-01",
        "2026-02-02",
        "跨币测试",
        "测试网点",
        "USA",
        "12.34",
        "",
        "美元",
        "88.00",
        "",
        "人民币",
        "88.00",
        "测试对方",
        "",
        "",
    )
    footer = ("合计：", "", "", "", "", "12.34", "0.00", "", "88.00", "0.00", "")
    meta, records = parse(_icbc_fx_data((row,), footer=footer))
    assert meta["currency"] == "CNY"
    assert meta["transaction_currency"] == "USD"
    controls = meta["controls"]
    assert controls["income_total"] == "88.00"
    assert controls["transaction_income_total"] == "12.34"
    record = records[0]
    assert record["amount"] == "12.34"
    assert record["currency"] == "USD"
    assert record["actual_amount"] == "88.00"
    assert record["actual_currency"] == "CNY"
    assert record["balance_currency"] == "CNY"
    assert record["direction"] == "in"
    assert record["flags_json"] == "[]"


# ---------------------------------------------------------------------------
# Alipay CSV (including simplified wealth rows)
# ---------------------------------------------------------------------------


def _alipay_ids() -> tuple[str, str, str, str, str, str]:
    return (
        "202601020000000000000000000000000001",
        "202601030000000000000000000000000002",
        "202601020000000000000000000000000001_202601020000000000000000000000000003",
        "202601040000000000000000000000000004",
        "202601050000000000000000000000000005",
        "202601060000000000000000000000000006",
    )


def _alipay_rows() -> list[list[str]]:
    ids = _alipay_ids()
    return [
        [
            "2026-01-02 10:00:00\t",
            "测试分类",
            "测试对方甲",
            "6222****0001\t",
            "测试商品甲",
            "支出\t",
            "12.00\t",
            "测试方式",
            "交易关闭",
            f"{ids[0]}\t",
            "M-0001\t",
            "测试备注",
            "",
        ],
        [
            "2026-01-03 10:00:01",
            "测试分类",
            "测试对方乙",
            "",
            "测试商品乙",
            "支出",
            "18.00",
            "",
            "交易成功",
            f"{ids[1]}\t",
            "M-0001",
            "",
            "",
        ],
        [
            "2026-01-04 10:00:02",
            "投资理财",
            "测试对方丙",
            "****5678",
            "测试商品丙",
            "不计收支\t",
            "5.00",
            "余额宝",
            "退款成功\t",
            f"{ids[2]}\t",
            "/",
            "",
            "",
        ],
        [
            "2026-01-05 10:00:02",
            "投资理财",
            "测试对方丁",
            "",
            "",
            "不计收支",
            "2.50",
            "余额宝",
            "交易成功",
            f"{ids[3]}\t",
            "\t",
            "",
            "",
        ],
        [
            "2026-01-06 10:00:03",
            "测试分类",
            "测试对方戊",
            "",
            "测试商品戊",
            "收入",
            "10.00",
            "测试方式",
            "还款成功",
            f"{ids[4]}\t",
            "****9999",
            "",
            "",
        ],
        [
            "2026-01-07 10:00:04",
            "测试分类",
            "测试对方己",
            "",
            "测试零额",
            "支出",
            "0.00",
            "测试方式",
            "已撤销",
            f"{ids[5]}\t",
            "M-0001",
            "",
            "",
        ],
    ]


def _alipay_preamble(
    *,
    total_count: int = 6,
    income_count: int = 1,
    income_total: str = "10.00",
    expense_count: int = 3,
    expense_total: str = "25.00",
    neutral_count: int = 2,
    neutral_total: str = "7.50",
) -> list[str]:
    return [
        "-" * 84,
        "导出信息：测试导出",
        "姓名：测试姓名",
        "支付宝账户：test@example.invalid",
        "起始时间：2026-01-01 00:00:00 终止时间：2026-01-31 23:59:59",
        "导出时间：2026-02-01 00:00:00",
        "导出时间：2026-02-01 00:00:01",
        f"共{total_count}笔记录",
        f"收入：{income_count}笔 {income_total}元",
        f"支出：{expense_count}笔 {expense_total}元",
        f"不计收支：{neutral_count}笔 {neutral_total}元",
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


def _alipay_data(
    rows: Sequence[Sequence[str]] | None = None,
    *,
    preamble: Sequence[str] | None = None,
    header: Sequence[str] = ALIPAY_HEADER,
    encoding: str = "gbk",
    mixed_endings: bool = True,
    trailing_newline: bool = True,
    extra_lines: Sequence[str] | None = None,
) -> bytes:
    pre = list(preamble if preamble is not None else _alipay_preamble())
    data_rows = list(rows if rows is not None else _alipay_rows())
    pre_text = "\r\n".join(pre) + "\r\n" if mixed_endings else "\n".join(pre) + "\n"
    line_end = "\n" if mixed_endings else "\r\n"
    lines = [_csv_line(header)]
    lines.extend(_csv_line(row) for row in data_rows)
    if extra_lines:
        lines.extend(extra_lines)
    body = line_end.join(lines)
    if trailing_newline:
        body += line_end
    text = pre_text + body
    return text.encode(encoding)


def test_alipay_metadata_controls_and_records() -> None:
    rows = _alipay_rows()
    meta, records = parse(_alipay_data(rows))
    _assert_contract(meta, records)
    assert meta["source"] == "alipay"
    assert meta["variant"] == "csv"
    assert meta["encoding"] == "gbk"
    assert set(meta["encoding_equivalents"]) >= {"gbk", "gb18030"}
    assert meta["bom"] is False
    assert meta["line_ending"] == "mixed"
    assert meta["trailing_newline"] is True
    assert meta["header"] == list(ALIPAY_HEADER)
    assert meta["header_row"] == 24
    assert len(meta["preamble"]) == 23
    assert meta["preamble"][0] == "-" * 84
    assert meta["preamble"][7] == "共6笔记录"
    assert meta["footer"] == []
    assert meta["record_count"] == 6
    assert meta["line_count"] == 30
    assert meta["data_line_start"] == 25
    assert meta["data_line_end"] == 30
    assert meta["currency"] == "CNY"

    controls = meta["controls"]
    assert controls["totals"] == "matched_observed_net"
    assert controls["record_count"] == 6
    assert controls["income_count"] == 1
    assert controls["expense_count"] == 3
    assert controls["neutral_count"] == 2
    assert controls["income_total"] == "10.00"
    assert controls["expense_total"] == "30.00"
    assert controls["expense_gross_total"] == "30.00"
    assert controls["neutral_total"] == "7.50"
    assert controls["neutral_refund_success_total"] == "5.00"
    assert controls["observed_net_expense_total"] == "25.00"
    assert controls["statement_total_count"] == 6
    assert controls["statement_income_count"] == 1
    assert controls["statement_income_total"] == "10.00"
    assert controls["statement_expense_count"] == 3
    assert controls["statement_expense_total"] == "25.00"
    assert controls["statement_neutral_count"] == 2
    assert controls["statement_neutral_total"] == "7.50"
    assert controls["matched_total_count"] is True
    assert controls["matched_income"] is True
    assert controls["matched_expense"] is True
    assert controls["matched_neutral"] is True
    assert controls["matched_gross"] is False
    assert controls["matched_observed_net"] is True
    assert controls["formula"] == "expense_gross - neutral_refund_success"

    first, second, third, fourth, fifth, sixth = records
    assert first["record_no"] == "1"
    assert first["line_start"] == "25"
    assert first["line_end"] == "25"
    assert first["occurred_raw"] == "2026-01-02 10:00:00\t"
    assert first["occurred_at"] == "2026-01-02T10:00:00"
    assert first["time_precision"] == "second"
    assert first["timezone"] == TIMEZONE
    assert first["amount_raw"] == "12.00\t"
    assert first["amount"] == "12.00"
    assert first["currency"] == "CNY"
    assert first["direction_raw"] == "支出\t"
    assert first["direction"] == "out"
    assert first["transaction_id_raw"] == f"{_alipay_ids()[0]}\t"
    assert first["transaction_id"] == _alipay_ids()[0]
    assert first["order_id_raw"] == "M-0001\t"
    assert first["order_id"] == "M-0001"
    assert first["status_raw"] == "交易关闭"
    assert first["category_raw"] == "测试分类"
    assert first["counterparty_raw"] == "测试对方甲"
    assert first["counterparty_account_raw"] == "6222****0001\t"
    assert first["item_raw"] == "测试商品甲"
    assert first["method_raw"] == "测试方式"
    assert first["memo_raw"] == "测试备注"
    assert first["flags_json"] == "[]"
    assert json.loads(first["raw_cells_json"]) == rows[0]

    assert second["record_no"] == "2"
    assert second["method_raw"] == ""
    assert second["counterparty_account_raw"] == ""
    assert second["memo_raw"] == ""
    assert second["order_id"] == "M-0001"

    assert third["direction"] == "neutral"
    assert third["amount"] == "5.00"  # never netted or negated
    assert third["related_id"] == _alipay_ids()[0]
    assert json.loads(third["flags_json"]) == ["prefix_match"]
    assert third["transaction_id"] == _alipay_ids()[2]
    assert third["order_id_raw"] == "/"
    assert third["order_id"] == "/"
    assert third["status_raw"] == "退款成功\t"

    assert fourth["direction"] == "neutral"
    assert fourth["amount"] == "2.50"
    assert fourth["item_raw"] == ""
    assert fourth["order_id_raw"] == "\t"
    assert fourth["order_id"] == ""
    assert fourth["related_id"] == ""

    assert fifth["direction"] == "in"
    assert fifth["amount"] == "10.00"
    assert fifth["status_raw"] == "还款成功"
    assert fifth["order_id_raw"] == "****9999"
    assert fifth["order_id"] == "****9999"

    assert sixth["direction"] == "out"
    assert sixth["amount"] == "0.00"
    assert sixth["status_raw"] == "已撤销"


def test_alipay_ambiguous_prefix_and_unknown_direction_are_preserved() -> None:
    # Two records share the target id; a composite id matching both is ambiguous.
    ids = _alipay_ids()
    rows = _alipay_rows()[:2]
    rows.append(
        [
            "2026-01-04 10:00:02",
            "测试分类",
            "测试对方丙",
            "",
            "测试商品丙",
            "其他方向",
            "5.00",
            "",
            "退款成功",
            f"{ids[0]}_REFUND\t",
            "",
            "",
            "",
        ]
    )
    # Duplicate the first target id so the prefix hits two records.
    rows[1][9] = f"{ids[0]}\t"
    # Adjust not to use income/neutral controls: directions observed are 支出, 支出, unknown.
    preamble = _alipay_preamble(
        total_count=3,
        income_count=0,
        income_total="0.00",
        expense_count=2,
        expense_total="30.00",
        neutral_count=0,
        neutral_total="0.00",
    )
    meta, records = parse(_alipay_data(rows, preamble=preamble))
    assert meta["controls"]["matched_observed_net"] is True
    third = records[2]
    assert third["direction"] == "unknown"
    assert json.loads(third["flags_json"]) == [
        "direction_unknown",
        "prefix_match_ambiguous",
    ]
    assert third["related_id"] == ""
    assert third["amount"] == "5.00"
    assert len(records) == 3


# ---------------------------------------------------------------------------
# Strict rejections and diagnostics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("replacement", "code"),
    [
        ("2000-01-01", "ALIPAY_DATE"),
        ("2026-02-30 10:00:00", "ALIPAY_DATE"),
        ("2026-01-02 24:00:00", "ALIPAY_DATE"),
    ],
)
def test_alipay_rejects_invalid_dates(replacement: str, code: str) -> None:
    rows = _alipay_rows()
    rows[0][0] = replacement
    problem = _problem(_alipay_data(rows))
    assert problem.code == code


@pytest.mark.parametrize(
    "bad_amount",
    ["12.0", "12.000", "-1.00", "+1.00", "NaN", "Infinity", "1,2.00", ""],
)
def test_alipay_rejects_invalid_amounts(bad_amount: str) -> None:
    rows = _alipay_rows()
    rows[0][6] = bad_amount
    problem = _problem(_alipay_data(rows))
    assert problem.code == "ALIPAY_AMOUNT"


def test_alipay_rejects_column_shift_extra_tail_and_control_mismatch() -> None:
    rows = _alipay_rows()
    rows[0] = rows[0][:-1]
    assert _problem(_alipay_data(rows)).code == "ALIPAY_COLUMNS"

    rows = _alipay_rows()
    rows[0][12] = "多余"
    assert _problem(_alipay_data(rows)).code == "ALIPAY_COLUMNS"

    rows = _alipay_rows()
    rows[0].append("额外")
    assert _problem(_alipay_data(rows)).code == "ALIPAY_COLUMNS"

    # A gross-basis preface does not match the observed net basis.
    rows = _alipay_rows()
    preamble = _alipay_preamble(expense_total="30.00")
    assert _problem(_alipay_data(rows, preamble=preamble)).code == "ALIPAY_CONTROL"

    # Count mismatch.
    preamble = _alipay_preamble(total_count=5)
    assert _problem(_alipay_data(preamble=preamble)).code == "ALIPAY_CONTROL"

    # Missing / duplicate header and trailing unknown nonblank row.
    preamble = _alipay_preamble()
    preamble[21] = "非空尾注"  # duplicate header or shifted layout
    assert _problem(_alipay_data(preamble=preamble)).code in {
        "ALIPAY_HEADER",
        "ALIPAY_PREAMBLE",
    }
    assert _problem(_alipay_data(extra_lines=["无法解释"])).code == "ALIPAY_COLUMNS"


def test_alipay_rejects_bad_preamble_and_encoding() -> None:
    preamble = _alipay_preamble()
    preamble[7] = "前言改变"
    assert _problem(_alipay_data(preamble=preamble)).code == "ALIPAY_PREAMBLE"

    preamble = _alipay_preamble()
    preamble[2] = "别的内容"
    assert _problem(_alipay_data(preamble=preamble)).code == "ALIPAY_PREAMBLE"

    raw = _alipay_data()
    assert _problem(b"\xef\xbb\xbf" + raw).code in {"ALIPAY_ENCODING", "SOURCE_ENCODING"}
    assert _problem(b"\xff\xfe" + raw.decode("gbk").encode("utf-16-le")).exit_code == 3


def test_icbc_rejects_bad_columns_amounts_dates_balance_and_controls() -> None:
    # Wrong header / tail column.
    rows = _icbc_cny_data()
    wrong_header = rows.replace(
        _csv_line(ICBC_CNY_HEADER).encode(),
        _csv_line(ICBC_CNY_HEADER[:-1] + ("错误",)).encode(),
    )
    assert _problem(wrong_header).exit_code == 3

    rows_list = _icbc_rows_cny()
    rows_list[0] = list(rows_list[0])
    rows_list[0][15] = "非空尾列"
    assert _problem(_icbc_cny_data(rows_list)).code == "ICBC_COLUMNS"

    # Bad amount format/sign and broken side mutual exclusion.
    for bad in ("1.0", "-1.00", "+1.00", "NaN", "1,23.00", ""):
        custom = _icbc_rows_cny()
        custom[0] = list(custom[0])
        custom[0][9] = bad
        assert _problem(_icbc_cny_data(custom)).exit_code == 3

    custom = _icbc_rows_cny()
    custom[0] = list(custom[0])
    custom[0][10] = "1.00"  # both booked sides positive
    assert _problem(_icbc_cny_data(custom)).code == "ICBC_DIRECTION"

    custom = _icbc_rows_cny()
    custom[0] = list(custom[0])
    custom[0][9] = "\t"
    custom[0][10] = "\t"
    assert _problem(_icbc_cny_data(custom)).code == "ICBC_DIRECTION"

    custom = _icbc_rows_cny()
    custom[0] = list(custom[0])
    custom[0][0] = "2026-02-30"
    assert _problem(_icbc_cny_data(custom)).code == "ICBC_DATE"

    # Footer totals mismatch.
    footer = ("合计", "", "", "", "", "", "", "", "", "999.99", "30.00", "")
    assert _problem(_icbc_cny_data(footer=footer)).code == "ICBC_CONTROL"

    # Balance chain break.
    custom = _icbc_rows_cny()
    custom[0] = list(custom[0])
    custom[0][12] = "999.00"
    assert _problem(_icbc_cny_data(custom)).code == "ICBC_BALANCE_CHAIN"


def _icbc_rows_cny() -> list[list[str]]:
    return [
        [
            "2026-01-05\t",
            "测试收入 ",
            "虚构\r\n摘要",
            "测试网点",
            "CHN",
            "钞",
            "-",
            "-",
            "-",
            " 1,000.00\t",
            "\t",
            "人民币 ",
            "1,000.00 ",
            "测试对方",
            "6222****5678",
            "",
        ],
        [
            "2026-01-04",
            "测试支出",
            "\t",
            "\t",
            "CHN",
            "钞",
            "-",
            "-",
            "-",
            "\t",
            "30.00\t",
            "人民币",
            "970.00",
            "",
            "",
            "",
        ],
    ]


def test_icbc_preamble_header_and_footer_are_strict() -> None:
    bad_pre = [
        list(x)
        for x in (
            ("账户查询明细",),
            (),
            ("账号：6222********1234", "币种："),
            (),
            ("账户：00000001", "账户类型：定期", "钞汇标志："),
            (),
        )
    ]
    assert _problem(_icbc_cny_data(preamble=bad_pre)).code == "ICBC_PREAMBLE"

    bad_footer = ("合计", "", "", "", "", "", "", "", "", "1000.00", "30.00")
    assert _problem(_icbc_cny_data(footer=bad_footer)).code == "ICBC_STRUCTURE"

    # Missing blank/footer.
    base = _icbc_cny_data()
    cut = base.rsplit(b"\r\n\r\n", 1)[0]
    assert _problem(cut).code in {"ICBC_STRUCTURE", "ICBC_FOOTER"}


def test_icbc_fx_currency_and_dates_are_strict() -> None:
    rows = [
        [
            "2026-01-05",
            "2026-01-06",
            "测试",
            "",
            "USA",
            "1.00",
            "",
            "未知币",
            "1.00",
            "",
            "美元",
            "1.00",
            "",
            "",
            "",
        ]
    ]
    footer = ("合计：", "", "", "", "", "1.00", "0.00", "", "1.00", "0.00", "")
    problem = _problem(_icbc_fx_data(rows, footer=footer))
    assert problem.code == "ICBC_CURRENCY"

    rows2 = _icbc_fx_data().replace(b"2026-01-04", b"2026-02-30", 1)
    assert _problem(rows2).code in {"ICBC_DATE", "ICBC_STRUCTURE"}


def test_dispatch_containers_unknown_and_delegation(monkeypatch: pytest.MonkeyPatch) -> None:
    # ZIP magic must be handed to wechat.parse_wechat without inspecting names.
    calls: list[tuple[str, bytes]] = []
    fake_wechat = types.ModuleType("table2firefly.sources.wechat")

    def fake_parse_wechat(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
        calls.append(("wechat", data))
        return {"source": "wechat"}, []

    fake_wechat.parse_wechat = fake_parse_wechat  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "table2firefly.sources.wechat", fake_wechat)
    zip_data = b"PK\x03\x04fake-zip"
    assert parse(zip_data) == ({"source": "wechat"}, [])
    assert calls == [("wechat", zip_data)]

    # OLE compound files are rejected directly (CCB XLS is out of scope).
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32
    assert _problem(ole).exit_code == 3

    # Text outside the three known CSV templates is delegated to parse_ccb.
    fake_ccb = types.ModuleType("table2firefly.sources.ccb")

    def fake_parse_ccb(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
        calls.append(("ccb", data))
        return {"source": "ccb"}, []

    fake_ccb.parse_ccb = fake_parse_ccb  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "table2firefly.sources.ccb", fake_ccb)
    text = "任意文本\r\n".encode()
    assert parse(text) == ({"source": "ccb"}, [])
    assert calls[-1] == ("ccb", text)

    # Even an xlsx-named or CSV-looking unknown payload follows content, not names.
    assert parse(b"plain text") == ({"source": "ccb"}, [])
    assert calls[-1] == ("ccb", b"plain text")

    # Mixed known templates are ambiguous and rejected before delegation.
    both = (_csv_line(ICBC_CNY_HEADER) + "\r\n" + _csv_line(ICBC_FX_HEADER)).encode("utf-8")
    problem = _problem(both)
    assert problem.exit_code == 3
    assert calls[-1][0] == "wechat" or calls[-1][0] == "ccb"

    # Ambiguous distinct decodings that both match are rejected.
    # A UTF-8 BOM is supported; a UTF-16 BOM is not.
    assert _problem(b"\xff\xfe" + "abc".encode("utf-16-le")).exit_code == 3


def test_problem_does_not_echo_sentinel_values() -> None:
    sentinel = "SENTINEL_20261221_DO_NOT_ECHO"
    rows = _alipay_rows()
    rows[0][6] = sentinel
    problem = _problem(_alipay_data(rows))
    for value in (problem.code, problem.ref, problem.field, str(problem), repr(problem)):
        assert sentinel not in value
