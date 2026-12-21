"""Read-only parsers for the observed ICBC CNY and foreign-currency CSV layouts.

Recognition uses only decoded content: the six-line preamble structure, the
exact ordered header and the footer totals.  Original cells stay untouched;
canonical values remove only observed whitespace padding and separators.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ._csv_common import (
    CsvRow,
    DecodedCandidate,
    fail,
    format_cents,
    is_blank_cells,
    loose_csv_rows,
    normalize_header,
    parse_csv_rows,
    parse_iso_date,
    parse_money,
    raw_cells_json,
    trim_padding,
)

_SOURCE_CNY = "icbc_cny"
_SOURCE_FX = "icbc_fx"
_TIMEZONE = "Asia/Shanghai"

_HEADER_CNY: tuple[str, ...] = (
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
_HEADER_FX: tuple[str, ...] = (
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

_CURRENCY_NAMES: dict[str, str] = {
    "人民币": "CNY",
    "美元": "USD",
    "港币": "HKD",
    "港元": "HKD",
    "欧元": "EUR",
    "日元": "JPY",
    "英镑": "GBP",
    "澳大利亚元": "AUD",
    "澳元": "AUD",
    "加拿大元": "CAD",
    "加元": "CAD",
    "新加坡元": "SGD",
    "瑞士法郎": "CHF",
    "新西兰元": "NZD",
}
_ISO_CODE_RE = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class _ParsedRow:
    record: dict[str, str]
    direction: str
    credit_cents: int
    debit_cents: int
    transaction_credit_cents: int
    transaction_debit_cents: int
    booked_currency: str
    transaction_currency: str
    balance_cents: int
    balance_text: str


def _header_for(source: str) -> tuple[str, ...]:
    return _HEADER_CNY if source == _SOURCE_CNY else _HEADER_FX


def detect(text: str) -> set[str]:
    """Return every ICBC template whose exact header occurs in decoded text."""
    found: set[str] = set()
    for row in loose_csv_rows(text):
        normalized = normalize_header(row.cells)
        if normalized == _HEADER_CNY:
            found.add(_SOURCE_CNY)
        elif normalized == _HEADER_FX:
            found.add(_SOURCE_FX)
    return found


def _validate_preamble(rows: list[CsvRow], source: str) -> None:
    if len(rows) != 6:
        fail("ICBC_PREAMBLE", "preamble")
    if any(row.line_start != row.line_end for row in rows):
        fail("ICBC_PREAMBLE", "preamble")
    if any(not is_blank_cells(rows[index].cells) for index in (1, 3, 5)):
        fail("ICBC_PREAMBLE", "preamble")

    title = normalize_header(rows[0].cells)
    if len(title) != 1 or "查询" not in title[0] or "明细" not in title[0]:
        fail("ICBC_PREAMBLE", "preamble")

    card = normalize_header(rows[2].cells)
    if len(card) != 2:
        fail("ICBC_PREAMBLE", "preamble")
    masked = card[0]
    if "*" not in masked or not any(ch.isdigit() for ch in masked):
        fail("ICBC_PREAMBLE", "preamble")
    if not card[1] or not card[1].endswith(("：", ":")):
        fail("ICBC_PREAMBLE", "preamble")

    account = normalize_header(rows[4].cells)
    if source == _SOURCE_CNY:
        if len(account) != 3 or not all(account):
            fail("ICBC_PREAMBLE", "preamble")
        joined = "".join(account)
        if "账户" not in joined or "活期" not in joined:
            fail("ICBC_PREAMBLE", "preamble")
        if not any(ch.isdigit() for ch in account[0]):
            fail("ICBC_PREAMBLE", "preamble")
    else:
        if len(account) != 1 or not account[0]:
            fail("ICBC_PREAMBLE", "preamble")
        if "账户" not in account[0] or "活期" in account[0]:
            fail("ICBC_PREAMBLE", "preamble")
        if not any(ch.isdigit() for ch in account[0]):
            fail("ICBC_PREAMBLE", "preamble")


def _normalize_currency(raw: str, field: str) -> str:
    value = trim_padding(raw)
    named = _CURRENCY_NAMES.get(value)
    if named is not None:
        return named
    if _ISO_CODE_RE.fullmatch(value) is not None:
        return value
    fail("ICBC_CURRENCY", field)


def _parse_side(raw: str, *, field: str) -> tuple[str, int] | None:
    if trim_padding(raw) == "":
        return None
    return parse_money(raw, field=field, code="ICBC_AMOUNT")


def _parse_two_sided(
    credit_raw: str,
    debit_raw: str,
    *,
    credit_field: str,
    debit_field: str,
) -> tuple[str, str, int, int, int]:
    credit = _parse_side(credit_raw, field=credit_field)
    debit = _parse_side(debit_raw, field=debit_field)
    credit_cents = 0 if credit is None else credit[1]
    debit_cents = 0 if debit is None else debit[1]
    credit_positive = credit_cents > 0
    debit_positive = debit_cents > 0
    if credit_positive == debit_positive:
        fail("ICBC_DIRECTION", "direction")
    if credit_positive:
        assert credit is not None
        return "in", credit[0], credit_cents, credit_cents, debit_cents
    assert debit is not None
    return "out", debit[0], debit_cents, credit_cents, debit_cents


def _parse_footer_amount(cells: tuple[str, ...], index: int, field: str) -> tuple[str, int]:
    return parse_money(cells[index], field=field, code="ICBC_CONTROL")


def _parse_footer(
    row: CsvRow,
    source: str,
) -> tuple[dict[str, tuple[str, int]], list[int]]:
    width = 12 if source == _SOURCE_CNY else 11
    cells = row.cells
    if len(cells) != width or "合计" not in trim_padding(cells[0]):
        fail("ICBC_STRUCTURE", "footer")
    allowed = {0, 9, 10} if source == _SOURCE_CNY else {0, 5, 6, 8, 9}
    normalized = tuple(trim_padding(cell) for cell in cells)
    for index, value in enumerate(normalized):
        if index not in allowed and value != "":
            fail("ICBC_STRUCTURE", "footer")
    if any(normalized[index] == "" for index in allowed):
        fail("ICBC_STRUCTURE", "footer")

    if source == _SOURCE_CNY:
        totals = {
            "booked_credit": _parse_footer_amount(cells, 9, "footer"),
            "booked_debit": _parse_footer_amount(cells, 10, "footer"),
        }
    else:
        totals = {
            "transaction_credit": _parse_footer_amount(cells, 5, "footer"),
            "transaction_debit": _parse_footer_amount(cells, 6, "footer"),
            "booked_credit": _parse_footer_amount(cells, 8, "footer"),
            "booked_debit": _parse_footer_amount(cells, 9, "footer"),
        }
    return totals, sorted(allowed)


def _parse_detail(
    row: CsvRow,
    *,
    source: str,
    record_no: int,
) -> _ParsedRow:
    cells = row.cells
    header_width = len(_header_for(source))
    if len(cells) != header_width + 1 or trim_padding(cells[-1]) != "":
        fail("ICBC_COLUMNS", "columns")

    occurred_at = parse_iso_date(cells[0], field="occurred_raw", code="ICBC_DATE")
    if source == _SOURCE_CNY:
        for index in (6, 7, 8):
            if trim_padding(cells[index]) != "-":
                fail("ICBC_PLACEHOLDER", "columns")
        booked_currency = _normalize_currency(cells[11], "booked_currency_raw")
        if booked_currency != "CNY":
            fail("ICBC_CURRENCY", "booked_currency_raw")
        direction, actual_amount, actual_cents, credit_cents, debit_cents = _parse_two_sided(
            cells[9],
            cells[10],
            credit_field="booked_credit_raw",
            debit_field="booked_debit_raw",
        )
        del actual_cents
        balance_text, balance_cents = parse_money(
            cells[12], field="balance_raw", code="ICBC_BALANCE", signed=True
        )
        record: dict[str, str] = {
            "record_no": str(record_no),
            "line_start": str(row.line_start),
            "line_end": str(row.line_end),
            "occurred_raw": cells[0],
            "debit_raw": cells[7],
            "credit_raw": cells[6],
            "currency_raw": cells[8],
            "booked_debit_raw": cells[10],
            "booked_credit_raw": cells[9],
            "booked_currency_raw": cells[11],
            "balance_raw": cells[12],
            "item_raw": cells[1],
            "memo_raw": cells[2],
            "counterparty_raw": cells[13],
            "counterparty_account_raw": cells[14],
            "raw_cells_json": raw_cells_json(cells),
            "occurred_at": occurred_at,
            "time_precision": "day",
            "timezone": _TIMEZONE,
            "amount": "",
            "currency": "",
            "actual_amount": actual_amount,
            "actual_currency": booked_currency,
            "direction": direction,
            "balance": balance_text,
            "balance_currency": booked_currency,
            "flags_json": "[]",
        }
        return _ParsedRow(
            record=record,
            direction=direction,
            credit_cents=credit_cents,
            debit_cents=debit_cents,
            transaction_credit_cents=0,
            transaction_debit_cents=0,
            booked_currency=booked_currency,
            transaction_currency="",
            balance_cents=balance_cents,
            balance_text=balance_text,
        )

    booked_at = parse_iso_date(cells[1], field="booked_raw", code="ICBC_DATE")
    transaction_currency = _normalize_currency(cells[7], "currency_raw")
    booked_currency = _normalize_currency(cells[10], "booked_currency_raw")
    (
        transaction_direction,
        amount,
        _transaction_active,
        transaction_credit_cents,
        transaction_debit_cents,
    ) = _parse_two_sided(
        cells[5],
        cells[6],
        credit_field="credit_raw",
        debit_field="debit_raw",
    )
    (
        booked_direction,
        actual_amount,
        _booked_active,
        credit_cents,
        debit_cents,
    ) = _parse_two_sided(
        cells[8],
        cells[9],
        credit_field="booked_credit_raw",
        debit_field="booked_debit_raw",
    )
    if transaction_direction != booked_direction:
        fail("ICBC_DIRECTION", "direction")
    balance_text, balance_cents = parse_money(
        cells[11], field="balance_raw", code="ICBC_BALANCE", signed=True
    )
    record = {
        "record_no": str(record_no),
        "line_start": str(row.line_start),
        "line_end": str(row.line_end),
        "occurred_raw": cells[0],
        "booked_raw": cells[1],
        "debit_raw": cells[6],
        "credit_raw": cells[5],
        "currency_raw": cells[7],
        "booked_debit_raw": cells[9],
        "booked_credit_raw": cells[8],
        "booked_currency_raw": cells[10],
        "balance_raw": cells[11],
        "item_raw": cells[2],
        "counterparty_raw": cells[12],
        "counterparty_account_raw": cells[13],
        "raw_cells_json": raw_cells_json(cells),
        "occurred_at": occurred_at,
        "time_precision": "day",
        "booked_at": booked_at,
        "book_precision": "day",
        "timezone": _TIMEZONE,
        "amount": amount,
        "currency": transaction_currency,
        "actual_amount": actual_amount,
        "actual_currency": booked_currency,
        "direction": booked_direction,
        "balance": balance_text,
        "balance_currency": booked_currency,
        "flags_json": "[]",
    }
    return _ParsedRow(
        record=record,
        direction=booked_direction,
        credit_cents=credit_cents,
        debit_cents=debit_cents,
        transaction_credit_cents=transaction_credit_cents,
        transaction_debit_cents=transaction_debit_cents,
        booked_currency=booked_currency,
        transaction_currency=transaction_currency,
        balance_cents=balance_cents,
        balance_text=balance_text,
    )


def _find_single_header(rows: list[CsvRow], source: str) -> int:
    header = _header_for(source)
    matches = [index for index, row in enumerate(rows) if normalize_header(row.cells) == header]
    if len(matches) != 1:
        fail("ICBC_HEADER", "header")
    return matches[0]


def _balance_chain(parsed: list[_ParsedRow]) -> tuple[str, str, int]:
    count = len(parsed)
    if count < 2:
        return "not_applicable", "not_applicable", 0
    signed = [row.credit_cents - row.debit_cents for row in parsed]
    balances = [row.balance_cents for row in parsed]
    descending = all(
        balances[index - 1] - balances[index] == signed[index - 1] for index in range(1, count)
    )
    ascending = all(
        balances[index] - balances[index - 1] == signed[index] for index in range(1, count)
    )
    if descending:
        return "verified", "descending", count - 1
    if ascending:
        return "verified", "ascending", count - 1
    fail("ICBC_BALANCE_CHAIN", "balance_raw")


def parse_decoded(
    candidate: DecodedCandidate, source: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Validate and parse a single decoded ICBC candidate."""
    if source not in (_SOURCE_CNY, _SOURCE_FX):
        fail("ICBC_TEMPLATE", "source")
    rows = parse_csv_rows(candidate.text, error_code="ICBC_COLUMNS")
    header_index = _find_single_header(rows, source)
    header = _header_for(source)
    if header_index != 6:
        fail("ICBC_PREAMBLE", "preamble")
    _validate_preamble(rows[:header_index], source)
    header_row = rows[header_index]
    if len(header_row.cells) != len(header):
        fail("ICBC_HEADER", "header")

    index = header_index + 1
    detail_rows: list[CsvRow] = []
    while index < len(rows):
        row = rows[index]
        if is_blank_cells(row.cells):
            break
        if len(row.cells) == len(header) + 1:
            if trim_padding(row.cells[-1]) != "":
                fail("ICBC_COLUMNS", "columns")
            detail_rows.append(row)
            index += 1
            continue
        break
    if not detail_rows:
        fail("ICBC_STRUCTURE", "records")

    while index < len(rows) and is_blank_cells(rows[index].cells):
        index += 1
    if index >= len(rows):
        fail("ICBC_STRUCTURE", "footer")
    footer_row = rows[index]
    if any(not is_blank_cells(row.cells) for row in rows[index + 1 :]):
        fail("ICBC_STRUCTURE", "footer")
    statement_totals, _allowed = _parse_footer(footer_row, source)

    parsed = [
        _parse_detail(row, source=source, record_no=record_no)
        for record_no, row in enumerate(detail_rows, 1)
    ]
    records = [item.record for item in parsed]

    if source == _SOURCE_FX:
        booked_currencies = {item.booked_currency for item in parsed}
        transaction_currencies = {item.transaction_currency for item in parsed}
        if len(booked_currencies) != 1:
            fail("ICBC_CURRENCY", "booked_currency_raw")
        if len(transaction_currencies) != 1:
            fail("ICBC_CURRENCY", "currency_raw")
        booked_currency = next(iter(booked_currencies))
        transaction_currency = next(iter(transaction_currencies))
    else:
        booked_currency = "CNY"
        transaction_currency = ""

    booked_credit_total = sum(item.credit_cents for item in parsed)
    booked_debit_total = sum(item.debit_cents for item in parsed)
    if source == _SOURCE_CNY:
        if statement_totals["booked_credit"][1] != booked_credit_total:
            fail("ICBC_CONTROL", "footer")
        if statement_totals["booked_debit"][1] != booked_debit_total:
            fail("ICBC_CONTROL", "footer")
    else:
        transaction_credit_total = sum(item.transaction_credit_cents for item in parsed)
        transaction_debit_total = sum(item.transaction_debit_cents for item in parsed)
        if statement_totals["transaction_credit"][1] != transaction_credit_total:
            fail("ICBC_CONTROL", "footer")
        if statement_totals["transaction_debit"][1] != transaction_debit_total:
            fail("ICBC_CONTROL", "footer")
        if statement_totals["booked_credit"][1] != booked_credit_total:
            fail("ICBC_CONTROL", "footer")
        if statement_totals["booked_debit"][1] != booked_debit_total:
            fail("ICBC_CONTROL", "footer")

    balance_chain, balance_order, pairs_checked = _balance_chain(parsed)
    income_count = sum(1 for item in parsed if item.direction == "in")
    expense_count = sum(1 for item in parsed if item.direction == "out")
    controls: dict[str, Any] = {
        "totals": "matched",
        "record_count": len(records),
        "expense_count": expense_count,
        "income_count": income_count,
        "expense_total": format_cents(booked_debit_total),
        "income_total": format_cents(booked_credit_total),
        "net_total": format_cents(booked_credit_total - booked_debit_total),
        "statement_income_total": statement_totals["booked_credit"][0],
        "statement_expense_total": statement_totals["booked_debit"][0],
        "statement_totals_matched": True,
        "first_balance": parsed[0].balance_text,
        "last_balance": parsed[-1].balance_text,
        "balance_pairs_checked": pairs_checked,
        "balance_pairs_matched": pairs_checked,
        "balance_chain": balance_chain,
        "balance_order": balance_order,
    }
    if source == _SOURCE_FX:
        controls.update(
            {
                "transaction_income_total": format_cents(transaction_credit_total),
                "transaction_expense_total": format_cents(transaction_debit_total),
                "statement_transaction_income_total": statement_totals["transaction_credit"][0],
                "statement_transaction_expense_total": statement_totals["transaction_debit"][0],
            }
        )

    header_row_line = header_row.line_start
    data_line_end = detail_rows[-1].line_end
    meta: dict[str, Any] = {
        "source": source,
        "variant": "csv",
        "encoding": candidate.encoding,
        "bom": candidate.bom,
        "encoding_equivalents": list(candidate.equivalents),
        "line_ending": candidate.line_ending,
        "delimiter": ",",
        "quotechar": '"',
        "trailing_newline": candidate.trailing_newline,
        "preamble": list(candidate.lines[: header_row_line - 1]),
        "header": list(header),
        "header_raw": list(header_row.cells),
        "header_row": header_row_line,
        "footer": list(candidate.lines[data_line_end:]),
        "footer_row": footer_row.line_start,
        "controls": controls,
        "record_count": len(records),
        "line_count": candidate.line_count,
        "data_line_start": detail_rows[0].line_start,
        "data_line_end": data_line_end,
        "currency": booked_currency,
        "timezone": _TIMEZONE,
        "currency_basis": "statement_columns",
    }
    if source == _SOURCE_FX:
        meta["transaction_currency"] = transaction_currency
    return meta, records


def parse_icbc_cny(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Parse bytes already known to be the ICBC CNY CSV template."""
    from . import _decode_for_template

    return _decode_for_template(data, _SOURCE_CNY)


def parse_icbc_fx(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Parse bytes already known to be the ICBC foreign-currency CSV template."""
    from . import _decode_for_template

    return _decode_for_template(data, _SOURCE_FX)
