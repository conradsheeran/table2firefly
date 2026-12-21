"""Read-only parser for the observed Alipay (including wealth) CSV layout.

The template is recognised by its 23-line preamble, exact 12 named columns plus
one trailing empty column, and its preface controls.  ``支出`` totals are checked
against the source's observed net basis: gross expense minus neutral
refund-success amounts.  Every original row remains evidence and is never
netted, reordered or dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ._csv_common import (
    CsvRow,
    DecodedCandidate,
    fail,
    flags_json,
    format_cents,
    is_blank_cells,
    loose_csv_rows,
    normalize_header,
    parse_csv_rows,
    parse_datetime_seconds,
    parse_money,
    raw_cells_json,
    trim_padding,
)

_SOURCE = "alipay"
_TIMEZONE = "Asia/Shanghai"
_CURRENCY = "CNY"

_HEADER: tuple[str, ...] = (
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
_DIRECTIONS: dict[str, str] = {
    "支出": "out",
    "收入": "in",
    "不计收支": "neutral",
}
_TOTAL_RE = re.compile(r"^共\s*([0-9]+)\s*笔(?:记录|交易|明细)?$")
_INCOME_RE = re.compile(r"^收入[：:]\s*([0-9]+)\s*笔\s*(\S+)\s*元$")
_EXPENSE_RE = re.compile(r"^支出[：:]\s*([0-9]+)\s*笔\s*(\S+)\s*元$")
_NEUTRAL_RE = re.compile(r"^不计收支[：:]\s*([0-9]+)\s*笔\s*(\S+)\s*元$")
_NOTE_RE = re.compile(r"^[0-9]+\.")


@dataclass(frozen=True)
class _PrefaceControls:
    total_count: int
    income_count: int
    income_text: str
    income_cents: int
    expense_count: int
    expense_text: str
    expense_cents: int
    neutral_count: int
    neutral_text: str
    neutral_cents: int


def detect(text: str) -> set[str]:
    """Return the Alipay template when its exact header row occurs."""
    for row in loose_csv_rows(text):
        if normalize_header(row.cells) == _HEADER:
            return {_SOURCE}
    return set()


def _has_colon(text: str) -> bool:
    return "：" in text or ":" in text


def _single_text(row: CsvRow, code: str = "ALIPAY_PREAMBLE") -> str:
    if len(row.cells) != 1 or row.line_start != row.line_end:
        fail(code, "preamble")
    return trim_padding(row.cells[0])


def _parse_preface_controls(
    row: CsvRow, pattern: re.Pattern[str], field: str
) -> tuple[int, str, int]:
    text = _single_text(row)
    match = pattern.fullmatch(text)
    if match is None:
        fail("ALIPAY_PREAMBLE", field)
    count = int(match.group(1))
    amount_text, amount_cents = parse_money(match.group(2), field=field, code="ALIPAY_CONTROL")
    return count, amount_text, amount_cents


def _validate_preamble(rows: list[CsvRow]) -> _PrefaceControls:
    if len(rows) != 23:
        fail("ALIPAY_PREAMBLE", "preamble")
    if any(row.line_start != row.line_end for row in rows):
        fail("ALIPAY_PREAMBLE", "preamble")

    for blank_index in (11, 21):
        if not is_blank_cells(rows[blank_index].cells):
            fail("ALIPAY_PREAMBLE", "preamble")

    first = _single_text(rows[0])
    if re.fullmatch(r"-{3,}", first) is None:
        fail("ALIPAY_PREAMBLE", "preamble")

    for index, keyword in ((1, "导出"), (5, "导出"), (6, "导出")):
        text = _single_text(rows[index])
        if keyword not in text or not _has_colon(text):
            fail("ALIPAY_PREAMBLE", "preamble")
    name_text = _single_text(rows[2])
    if "姓名" not in name_text or not _has_colon(name_text):
        fail("ALIPAY_PREAMBLE", "preamble")
    account_text = _single_text(rows[3])
    if "支付宝" not in account_text or "账户" not in account_text or not _has_colon(account_text):
        fail("ALIPAY_PREAMBLE", "preamble")
    period_text = _single_text(rows[4])
    if "起始" not in period_text or "时间" not in period_text or not _has_colon(period_text):
        fail("ALIPAY_PREAMBLE", "preamble")

    total_match = _TOTAL_RE.fullmatch(_single_text(rows[7]))
    if total_match is None:
        fail("ALIPAY_PREAMBLE", "preamble")
    total_count = int(total_match.group(1))
    income_count, income_text, income_cents = _parse_preface_controls(
        rows[8], _INCOME_RE, "preamble"
    )
    expense_count, expense_text, expense_cents = _parse_preface_controls(
        rows[9], _EXPENSE_RE, "preamble"
    )
    neutral_count, neutral_text, neutral_cents = _parse_preface_controls(
        rows[10], _NEUTRAL_RE, "preamble"
    )

    legend = _single_text(rows[12])
    if not _has_colon(legend):
        fail("ALIPAY_PREAMBLE", "preamble")
    for index in range(13, 21):
        note = _single_text(rows[index])
        if _NOTE_RE.match(note) is None:
            fail("ALIPAY_PREAMBLE", "preamble")
    footer_rule = _single_text(rows[22])
    if (
        not footer_rule.startswith("-")
        or not footer_rule.endswith("-")
        or "支付宝" not in footer_rule
    ):
        fail("ALIPAY_PREAMBLE", "preamble")

    return _PrefaceControls(
        total_count=total_count,
        income_count=income_count,
        income_text=income_text,
        income_cents=income_cents,
        expense_count=expense_count,
        expense_text=expense_text,
        expense_cents=expense_cents,
        neutral_count=neutral_count,
        neutral_text=neutral_text,
        neutral_cents=neutral_cents,
    )


def _canonical_id(raw: str) -> str:
    value = raw.rstrip("\t")
    if value.strip(" \t") == "":
        return ""
    return value


def _find_single_header(rows: list[CsvRow]) -> int:
    matches = [index for index, row in enumerate(rows) if normalize_header(row.cells) == _HEADER]
    if len(matches) != 1:
        fail("ALIPAY_HEADER", "header")
    return matches[0]


def parse_decoded(candidate: DecodedCandidate) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Validate and parse a decoded Alipay CSV candidate."""
    rows = parse_csv_rows(candidate.text, error_code="ALIPAY_COLUMNS")
    header_index = _find_single_header(rows)
    if header_index != 23:
        fail("ALIPAY_PREAMBLE", "preamble")
    preface = _validate_preamble(rows[:header_index])
    header_row = rows[header_index]
    if len(header_row.cells) != len(_HEADER):
        fail("ALIPAY_HEADER", "header")

    detail_rows: list[CsvRow] = []
    seen_blank = False
    for row in rows[header_index + 1 :]:
        if is_blank_cells(row.cells):
            seen_blank = True
            continue
        if seen_blank:
            fail("ALIPAY_COLUMNS", "columns")
        if len(row.cells) != len(_HEADER):
            fail("ALIPAY_COLUMNS", "columns")
        if trim_padding(row.cells[-1]) != "":
            fail("ALIPAY_COLUMNS", "columns")
        detail_rows.append(row)
    if not detail_rows:
        fail("ALIPAY_STRUCTURE", "records")

    records: list[dict[str, str]] = []
    flag_sets: list[set[str]] = []
    income_count = 0
    income_total = 0
    expense_count = 0
    expense_gross_total = 0
    neutral_count = 0
    neutral_total = 0
    neutral_refund_success_total = 0

    for record_no, row in enumerate(detail_rows, 1):
        cells = row.cells
        occurred_at = parse_datetime_seconds(cells[0], field="occurred_raw", code="ALIPAY_DATE")
        amount, amount_cents = parse_money(cells[6], field="amount_raw", code="ALIPAY_AMOUNT")
        direction_raw_text = trim_padding(cells[5])
        direction = _DIRECTIONS.get(direction_raw_text)
        flags: set[str] = set()
        if direction is None:
            direction = "unknown"
            flags.add("direction_unknown")
        else:
            if direction == "in":
                income_count += 1
                income_total += amount_cents
            elif direction == "out":
                expense_count += 1
                expense_gross_total += amount_cents
            elif direction == "neutral":
                neutral_count += 1
                neutral_total += amount_cents
                if trim_padding(cells[8]) == "退款成功":
                    neutral_refund_success_total += amount_cents

        transaction_id = _canonical_id(cells[9])
        if transaction_id == "":
            flags.add("missing_transaction_id")
        order_id = _canonical_id(cells[10])
        record: dict[str, str] = {
            "record_no": str(record_no),
            "line_start": str(row.line_start),
            "line_end": str(row.line_end),
            "occurred_raw": cells[0],
            "category_raw": cells[1],
            "counterparty_raw": cells[2],
            "counterparty_account_raw": cells[3],
            "item_raw": cells[4],
            "direction_raw": cells[5],
            "amount_raw": cells[6],
            "method_raw": cells[7],
            "status_raw": cells[8],
            "transaction_id_raw": cells[9],
            "order_id_raw": cells[10],
            "memo_raw": cells[11],
            "raw_cells_json": raw_cells_json(cells),
            "transaction_id": transaction_id,
            "order_id": order_id,
            "related_id": "",
            "occurred_at": occurred_at,
            "time_precision": "second",
            "timezone": _TIMEZONE,
            "amount": amount,
            "currency": _CURRENCY,
            "direction": direction,
            "flags_json": "[]",
        }
        records.append(record)
        flag_sets.append(flags)

    id_to_indices: dict[str, list[int]] = {}
    for index, record in enumerate(records):
        transaction_id = record["transaction_id"]
        if transaction_id != "":
            id_to_indices.setdefault(transaction_id, []).append(index)
    for index, record in enumerate(records):
        transaction_id = record["transaction_id"]
        if "_" not in transaction_id:
            continue
        prefix = transaction_id.split("_", 1)[0]
        if prefix == "":
            continue
        targets = [target for target in id_to_indices.get(prefix, []) if target != index]
        if len(targets) == 1:
            record["related_id"] = prefix
            flag_sets[index].add("prefix_match")
        elif len(targets) > 1:
            flag_sets[index].add("prefix_match_ambiguous")

    for record, flags in zip(records, flag_sets, strict=True):
        record["flags_json"] = flags_json(flags)

    observed_net_expense = expense_gross_total - neutral_refund_success_total
    if preface.total_count != len(records):
        fail("ALIPAY_CONTROL", "preamble")
    if preface.income_count != income_count or preface.income_cents != income_total:
        fail("ALIPAY_CONTROL", "preamble")
    if preface.neutral_count != neutral_count or preface.neutral_cents != neutral_total:
        fail("ALIPAY_CONTROL", "preamble")
    if preface.expense_count != expense_count or preface.expense_cents != observed_net_expense:
        fail("ALIPAY_CONTROL", "preamble")
    matched_gross = preface.expense_cents == expense_gross_total

    controls: dict[str, Any] = {
        "totals": "matched_observed_net",
        "record_count": len(records),
        "expense_count": expense_count,
        "income_count": income_count,
        "neutral_count": neutral_count,
        "gross_expense_total": format_cents(expense_gross_total),
        "expense_gross_total": format_cents(expense_gross_total),
        "expense_total": format_cents(expense_gross_total),
        "income_total": format_cents(income_total),
        "neutral_total": format_cents(neutral_total),
        "neutral_refund_success_total": format_cents(neutral_refund_success_total),
        "observed_net_expense_total": format_cents(observed_net_expense),
        "statement_total_count": preface.total_count,
        "statement_income_count": preface.income_count,
        "statement_income_total": preface.income_text,
        "statement_expense_count": preface.expense_count,
        "statement_expense_total": preface.expense_text,
        "statement_neutral_count": preface.neutral_count,
        "statement_neutral_total": preface.neutral_text,
        "matched_total_count": True,
        "matched_income": True,
        "matched_expense": True,
        "matched_neutral": True,
        "matched_gross": matched_gross,
        "matched_observed_net": True,
        "formula": "expense_gross - neutral_refund_success",
        "net_basis": "empirical_observed",
        "currency": _CURRENCY,
    }

    header_row_line = header_row.line_start
    data_line_end = detail_rows[-1].line_end
    meta: dict[str, Any] = {
        "source": _SOURCE,
        "variant": "csv",
        "encoding": candidate.encoding,
        "bom": candidate.bom,
        "encoding_equivalents": list(candidate.equivalents),
        "line_ending": candidate.line_ending,
        "delimiter": ",",
        "quotechar": '"',
        "trailing_newline": candidate.trailing_newline,
        "preamble": list(candidate.lines[: header_row_line - 1]),
        "header": list(_HEADER),
        "header_raw": list(header_row.cells),
        "header_row": header_row_line,
        "footer": list(candidate.lines[data_line_end:]),
        "controls": controls,
        "record_count": len(records),
        "line_count": candidate.line_count,
        "data_line_start": detail_rows[0].line_start,
        "data_line_end": data_line_end,
        "currency": _CURRENCY,
        "currency_basis": "confirmed_profile",
        "timezone": _TIMEZONE,
    }
    return meta, records


def parse_alipay(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Parse bytes already known to be the Alipay CSV template."""
    from . import _decode_for_template

    return _decode_for_template(data, _SOURCE)
