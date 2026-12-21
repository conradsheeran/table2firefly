"""Synthetic interface tests for the CCB TXT source parser."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from table2firefly.models import RECORD_COLUMN_SET, Problem
from table2firefly.sources.ccb import parse_ccb

PREAMBLE = (
    "开户机构：测试营业部 ",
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
HEADER_LINE = ",".join(HEADER)

ROWS = (
    "20260102,20260102,09:00:01,,100.00,1100.00,人民币,测试收入,622202*********1234,测试商户,测试网点A",
    "20260102,20260102,09:00:01,30.50,,1069.50,人民币,测试支出,,,测试网点B",
    "20260104,20260103,12:00:02,,0.01,1069.51,人民币,利息 收入,1******5678,*测试,测试 地点",
    "20260104,20260104,08:30:59,69.51,,1000.00,人民币,转账,,测试姓名,网点-C 3",
    "20260105,20260104,09:10:00,1200.00,,-200.00,人民币,测试大额支出,1234567890123456,测试对象,测试网点D",
)


def _statement(
    rows: Sequence[str] = ROWS,
    *,
    preamble: Sequence[str] = PREAMBLE,
    header: str = HEADER_LINE,
    ending: str = "\r\n",
    trailing: bool = True,
) -> bytes:
    text = ending.join([*preamble, header, *rows])
    if trailing:
        text += ending
    return text.encode("utf-8")


def _row(**overrides: str) -> str:
    names = (
        "booked",
        "occurred",
        "time",
        "debit",
        "credit",
        "balance",
        "currency",
        "memo",
        "counterparty_account",
        "counterparty",
        "location",
    )
    fields = [
        "20260201",
        "20260201",
        "10:00:00",
        "",
        "10.00",
        "10.00",
        "人民币",
        "测试",
        "",
        "",
        "测试网点",
    ]
    for name, value in overrides.items():
        if name == "income":
            name = "credit"
        fields[names.index(name)] = value
    return ",".join(fields)


def _problem(data: bytes) -> Problem:
    with pytest.raises(Problem) as caught:
        parse_ccb(data)
    assert caught.value.exit_code == 3
    return caught.value


def _assert_no_float(value: object) -> None:
    assert not isinstance(value, float)
    if isinstance(value, dict):
        for item in value.values():
            _assert_no_float(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_float(item)


def test_metadata_and_records_of_synthetic_statement() -> None:
    meta, records = parse_ccb(_statement())
    assert meta["source"] == "ccb"
    assert meta["variant"] == "txt"
    assert meta["encoding"] == "utf-8"
    assert meta["bom"] is False
    assert meta["line_ending"] == "CRLF"
    assert meta["delimiter"] == ","
    assert meta["trailing_newline"] is True
    assert meta["preamble"] == list(PREAMBLE)
    assert meta["header"] == list(HEADER)
    assert meta["header_row"] == 4
    assert meta["footer"] == []
    assert meta["record_count"] == 5
    assert meta["line_count"] == 9
    assert meta["data_line_start"] == 5
    assert meta["data_line_end"] == 9
    assert meta["currency"] == "CNY"
    assert meta["timezone"] == "Asia/Shanghai"
    assert meta["controls"] == {
        "totals": "not_provided",
        "record_count": 5,
        "expense_count": 3,
        "income_count": 2,
        "expense_total": "1300.01",
        "income_total": "100.01",
        "net_total": "-1200.00",
        "first_balance": "1100.00",
        "last_balance": "-200.00",
        "balance_pairs_checked": 4,
        "balance_pairs_matched": 4,
        "balance_chain": "verified",
    }
    json.dumps(meta, ensure_ascii=False, allow_nan=False)
    _assert_no_float(meta)

    assert len(records) == 5
    for record in records:
        assert set(record) <= RECORD_COLUMN_SET
        assert all(isinstance(value, str) for value in record.values())
        json.loads(record["raw_cells_json"])
        assert record["flags_json"] == "[]"

    first = records[0]
    assert first["record_no"] == "1"
    assert first["line_start"] == "5"
    assert first["line_end"] == "5"
    assert first["booked_raw"] == "20260102"
    assert first["occurred_raw"] == "20260102"
    assert first["debit_raw"] == ""
    assert first["credit_raw"] == "100.00"
    assert first["balance_raw"] == "1100.00"
    assert first["currency_raw"] == "人民币"
    assert first["memo_raw"] == "测试收入"
    assert first["counterparty_account_raw"] == "622202*********1234"
    assert first["counterparty_raw"] == "测试商户"
    assert first["occurred_at"] == "2026-01-02T09:00:01"
    assert first["time_precision"] == "second"
    assert first["booked_at"] == "2026-01-02"
    assert first["book_precision"] == "day"
    assert first["timezone"] == "Asia/Shanghai"
    assert first["actual_amount"] == "100.00"
    assert first["actual_currency"] == "CNY"
    assert first["direction"] == "in"
    assert first["balance"] == "1100.00"
    assert first["balance_currency"] == "CNY"
    assert json.loads(first["raw_cells_json"]) == ROWS[0].split(",")

    second = records[1]
    assert second["record_no"] == "2"
    assert second["line_start"] == "6"
    assert second["debit_raw"] == "30.50"
    assert second["credit_raw"] == ""
    assert second["actual_amount"] == "30.50"
    assert second["direction"] == "out"
    assert second["counterparty_account_raw"] == ""
    assert second["counterparty_raw"] == ""

    third = records[2]
    assert third["booked_at"] == "2026-01-04"
    assert third["occurred_at"] == "2026-01-03T12:00:02"
    assert third["memo_raw"] == "利息 收入"
    assert third["counterparty_account_raw"] == "1******5678"
    assert third["counterparty_raw"] == "*测试"
    assert third["actual_amount"] == "0.01"
    assert third["direction"] == "in"
    assert json.loads(third["raw_cells_json"]) == ROWS[2].split(",")

    fourth = records[3]
    assert fourth["debit_raw"] == "69.51"
    assert fourth["credit_raw"] == ""
    assert fourth["counterparty_account_raw"] == ""
    assert fourth["counterparty_raw"] == "测试姓名"
    assert json.loads(fourth["raw_cells_json"])[10] == "网点-C 3"

    last = records[4]
    assert last["balance"] == "-200.00"
    assert last["actual_amount"] == "1200.00"
    assert last["direction"] == "out"
    assert json.loads(last["raw_cells_json"])[8] == "1234567890123456"


def test_single_row_has_no_chain_check_without_opening_balance() -> None:
    row = _row(income="1.00", balance="999.99")
    meta, records = parse_ccb(_statement([row]))
    assert len(records) == 1
    assert records[0]["line_start"] == "5"
    assert records[0]["line_end"] == "5"
    assert meta["controls"]["balance_pairs_checked"] == 0
    assert meta["controls"]["balance_pairs_matched"] == 0
    assert meta["controls"]["balance_chain"] == "not_applicable"
    assert meta["controls"]["first_balance"] == "999.99"
    assert meta["controls"]["last_balance"] == "999.99"


def test_zero_balance_is_valid_and_chain_reconciles() -> None:
    rows = [
        _row(time="00:00:00", income="5.00", balance="5.00"),
        _row(time="00:00:01", debit="5.00", credit="", balance="0.00"),
    ]
    meta, records = parse_ccb(_statement(rows))
    assert records[0]["occurred_at"] == "2026-02-01T00:00:00"
    assert records[1]["balance"] == "0.00"
    assert meta["controls"]["last_balance"] == "0.00"
    assert meta["controls"]["balance_chain"] == "verified"


def test_large_amounts_use_exact_integer_cents() -> None:
    big = "123456789012345678901234567890.01"
    rows = [
        _row(income=big, balance=big),
        _row(
            time="10:00:01",
            debit="0.01",
            credit="",
            balance="123456789012345678901234567890.00",
        ),
    ]
    meta, records = parse_ccb(_statement(rows))
    assert records[0]["actual_amount"] == big
    assert meta["controls"]["income_total"] == big
    assert meta["controls"]["expense_total"] == "0.01"
    assert meta["controls"]["net_total"] == "123456789012345678901234567890.00"
    assert meta["controls"]["balance_chain"] == "verified"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"debit": "1.00", "credit": "2.00"}, "CCB_DIRECTION"),
        ({"debit": "", "credit": ""}, "CCB_DIRECTION"),
        ({"debit": "0.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "", "credit": "0.00"}, "CCB_AMOUNT"),
        ({"debit": "-1.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "+1.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "01.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "1.0", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "1.000", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "1 000.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "1.00.00", "credit": ""}, "CCB_AMOUNT"),
        ({"debit": "NaN", "credit": ""}, "CCB_AMOUNT"),
        ({"credit": "Infinity"}, "CCB_AMOUNT"),
    ],
)
def test_invalid_debit_credit_or_direction(overrides: dict[str, str], code: str) -> None:
    problem = _problem(_statement([_row(**overrides)]))
    assert problem.code == code


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"balance": "10"}, "CCB_BALANCE"),
        ({"balance": "10.000"}, "CCB_BALANCE"),
        ({"balance": "010.00"}, "CCB_BALANCE"),
        ({"balance": "-0.00"}, "CCB_BALANCE"),
        ({"balance": "+10.00"}, "CCB_BALANCE"),
        ({"balance": " 10.00"}, "CCB_BALANCE"),
        ({"balance": "NaN"}, "CCB_BALANCE"),
        ({"booked": "20260230"}, "CCB_DATE"),
        ({"occurred": "20261301"}, "CCB_DATE"),
        ({"booked": "2026020"}, "CCB_DATE"),
        ({"time": "24:00:00"}, "CCB_TIME"),
        ({"time": "9:00:00"}, "CCB_TIME"),
        ({"time": "12:60:00"}, "CCB_TIME"),
        ({"time": "12:00:60"}, "CCB_TIME"),
        ({"time": "12:00"}, "CCB_TIME"),
        ({"currency": ""}, "CCB_CURRENCY"),
        ({"currency": "USD"}, "CCB_CURRENCY"),
        ({"currency": "人民币 "}, "CCB_CURRENCY"),
    ],
)
def test_invalid_balance_date_time_or_currency(overrides: dict[str, str], code: str) -> None:
    problem = _problem(_statement([_row(**overrides)]))
    assert problem.code == code


def test_broken_balance_chain_is_rejected() -> None:
    rows = [
        _row(income="10.00", balance="10.00"),
        _row(time="10:00:01", debit="3.00", credit="", balance="6.99"),
    ]
    problem = _problem(_statement(rows))
    assert problem.code == "CCB_BALANCE_CHAIN"
    assert problem.field == "balance_raw"


def test_encoding_and_line_endings_are_strict() -> None:
    valid = _statement()
    assert _problem(b"\xef\xbb\xbf" + valid).code == "CCB_ENCODING"
    gb = valid.decode("utf-8").encode("gb18030")
    assert _problem(gb).code == "CCB_ENCODING"
    assert _problem(valid.decode("utf-8").encode("utf-16")).code == "CCB_ENCODING"
    assert _problem(b"\xff" + valid).code == "CCB_ENCODING"
    assert _problem(b"").code == "CCB_EMPTY"
    assert _problem(_statement(ending="\n")).code == "CCB_LINE_ENDINGS"
    assert _problem(_statement(trailing=False)).code == "CCB_LINE_ENDINGS"
    assert _problem(valid.replace(b"\r\n", b"\n", 1)).code == "CCB_LINE_ENDINGS"
    assert _problem(valid.replace(b"\r\n", b"\r", 1)).code == "CCB_LINE_ENDINGS"
    assert _problem(valid.replace("测试".encode(), b"\x00", 1)).code == "CCB_ENCODING"
    tab_row = _row(memo="测试\t收入")
    assert _problem(_statement([tab_row])).code == "CCB_ENCODING"


def test_preamble_fixed_labels_accept_varied_values_and_account_lengths() -> None:
    short = (
        "开户机构：测试持有人",
        "币    种： 人民币",
        "账　　号：1*2",
    )
    longer = (
        "开户机构：测试持有人姓名较长 ",
        "币    种：人民币",
        "账　　号：" + "1234567890" * 4,
    )
    no_trailing_org_space = (
        "开户机构：测试持有人甲",
        "币    种： 人民币 ",
        "账　　号：" + "*" * 25 + "9",
    )
    for preamble in (short, longer, no_trailing_org_space):
        meta, records = parse_ccb(_statement([ROWS[0]], preamble=preamble))
        assert meta["preamble"] == list(preamble)
        assert len(records) == 1


def test_preamble_currency_must_match_every_row() -> None:
    conflicts = (
        (
            "开户机构：测试营业部 ",
            "币    种： 测试币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种： 美元",
            "账　　号：123456*********7890",
        ),
    )
    for preamble in conflicts:
        problem = _problem(_statement(ROWS, preamble=preamble))
        assert problem.code == "CCB_CURRENCY"
        assert problem.field == "currency_raw"


def test_counterparty_account_raw_is_preserved_without_identity_rules() -> None:
    values = ("6222 0222", "****", "6222-0222", "Account/ABC", "1" * 40)
    for value in values:
        row = _row(counterparty_account=value)
        _, records = parse_ccb(_statement([row]))
        assert records[0]["counterparty_account_raw"] == value
        assert json.loads(records[0]["raw_cells_json"])[8] == value


@pytest.mark.parametrize(
    "preamble",
    [
        (
            "开户银行：测试营业部 ",
            "币    种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "账户名称：测试营业部 ",
            "币    种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "姓名：测试用户 ",
            "币    种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币  种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "户    名： 测试户",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种： 人民币",
            "卡　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种： 人民币",
            "账    号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种： 人民币",
            "账号：123456*********7890",
        ),
        (
            "开户机构:测试营业部 ",
            "币    种： 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种: 人民币",
            "账　　号：123456*********7890",
        ),
        (
            "开户机构：测试营业部 ",
            "币    种： 人民币",
            "账　　号:123456*********7890",
        ),
        ("开户机构： ", "币    种： 人民币", "账　　号：123456*********7890"),
        ("开户机构：", "币    种： 人民币", "账　　号：123456*********7890"),
        ("开户机构：测试营业部 ", "币    种： ", "账　　号：123456*********7890"),
        ("开户机构：测试营业部 ", "币    种：  ", "账　　号：123456*********7890"),
        ("开户机构：测试营业部 ", "币    种： 人民币", "账　　号： "),
        ("开户机构：测试营业部 ", "币    种： 人民币", "账　　号："),
    ],
)
def test_preamble_wrong_labels_colons_and_empty_values_are_rejected(
    preamble: tuple[str, str, str],
) -> None:
    assert _problem(_statement([ROWS[0]], preamble=preamble)).code == "CCB_PREAMBLE"


def test_structure_preamble_header_and_footer_are_strict() -> None:
    assert _problem(_statement(ROWS, header=HEADER_LINE.replace("记账日", "记账日期"))).code == (
        "CCB_HEADER"
    )
    assert _problem(_statement(ROWS, header=HEADER_LINE + ",")).code == "CCB_HEADER"
    assert _problem(_statement(ROWS, header=HEADER_LINE.replace(",", "|", 1))).code == (
        "CCB_HEADER"
    )

    missing_header = "\r\n".join([*PREAMBLE, *ROWS]) + "\r\n"
    assert _problem(missing_header.encode("utf-8")).code == "CCB_HEADER"
    assert _problem(_statement([])).code == "CCB_STRUCTURE"
    assert _problem(_statement([ROWS[0], ""])).code == "CCB_STRUCTURE"
    assert _problem(_statement([ROWS[0].rsplit(",", 1)[0]])).code == "CCB_COLUMNS"
    assert _problem(_statement([ROWS[0] + ",extra"])).code == "CCB_COLUMNS"
    assert _problem(_statement([ROWS[0], "备注,说明"])).code == "CCB_COLUMNS"
    assert _problem(_statement() + b"\r\n").code == "CCB_STRUCTURE"
    quoted = '"' + ROWS[0] + '"'
    assert _problem(_statement([quoted])).code == "CCB_COLUMNS"
    comma_in_memo = _row(memo="测试,收入")
    assert _problem(_statement([comma_in_memo])).code == "CCB_COLUMNS"


def test_other_formats_and_binary_containers_are_not_recognised() -> None:
    other_csv = "交易时间,交易分类,交易对方\r\n2026-01-01,测试,测试\r\n".encode()
    assert _problem(other_csv).exit_code == 3
    other_eleven = (
        "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,"
        "交易订单号,商家订单号\r\n"
    ).encode()
    assert _problem(other_eleven).exit_code == 3
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    assert _problem(ole).exit_code == 3
    assert _problem(b'{"rows": []}').exit_code == 3
    assert _problem(b"\r\n" * 4).exit_code == 3


def test_problem_does_not_echo_untrusted_values() -> None:
    sentinel = "SENTINEL_20261221_DO_NOT_ECHO"
    bad_header = HEADER_LINE.replace("记账日", sentinel)
    problem = _problem(_statement(ROWS, header=bad_header))
    for value in (problem.code, problem.ref, problem.field, str(problem), repr(problem)):
        assert sentinel not in value

    bad_date = _row(booked=sentinel)
    problem = _problem(_statement([bad_date]))
    for value in (problem.code, problem.ref, problem.field, str(problem), repr(problem)):
        assert sentinel not in value
