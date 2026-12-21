"""Synthetic interface tests for the WeChat Pay XLSX source parser."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Sequence
from decimal import Decimal
from xml.sax.saxutils import escape

import pytest

from table2firefly.models import RECORD_COLUMN_SET, Problem, canonical
from table2firefly.sources.wechat import parse_wechat

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_DOC = f"{REL_NS}/"
REL_PKG_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_PKG = f"{REL_PKG_NS}/"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"

HEADER = (
    "交易时间",
    "交易类型",
    "交易对方",
    "商品",
    "收/支",
    "金额(元)",
    "支付方式",
    "当前状态",
    "交易单号",
    "商户单号",
    "备注",
)

Spec = tuple[str, str] | None
Row = tuple[Spec, ...]

MONEY_HEADER = "yyyy-mm-dd hh:mm:ss"
MONEY_FORMAT = "¥#,##0.00"
SHEET_NAME = "合成账单"
_ATTR_ESCAPES = {'"': "&quot;"}


def _preamble_lines(
    *,
    record_count: int = 0,
    income_count: int = 0,
    income_amount: str = "0.00",
    expense_count: int = 0,
    expense_amount: str = "0.00",
    neutral_count: int = 0,
    neutral_amount: str = "0.00",
) -> list[str]:
    return [
        "微信支付账单明细",
        "微信昵称：[测试用户]",
        "导出类型：[全部]",
        "",
        f"共{record_count}笔记录",
        f"收入：{income_count}笔 {income_amount}元",
        f"支出：{expense_count}笔 {expense_amount}元",
        f"中性交易：{neutral_count}笔 {neutral_amount}元",
        "注：合成测试数据",
    ]


def _data_row(**overrides: Spec) -> Row:
    defaults: dict[str, Spec] = {
        "occurred": ("n", "46024.5"),
        "kind": ("s", "测试类型"),
        "counterparty": ("s", "测试商户"),
        "item": ("s", "测试商品"),
        "direction": ("s", "支出"),
        "amount": ("n", "12.34"),
        "method": ("s", "零钱"),
        "status": ("s", "支付成功"),
        "transaction_id": ("s", "90000000000000000000000000000001"),
        "order_id": ("s", "0001234567890123456789012345678901"),
        "memo": ("s", "/"),
    }
    values = defaults | overrides
    return (
        values["occurred"],
        values["kind"],
        values["counterparty"],
        values["item"],
        values["direction"],
        values["amount"],
        values["method"],
        values["status"],
        values["transaction_id"],
        values["order_id"],
        values["memo"],
    )


def _auto_preamble(rows: Sequence[Row]) -> list[str]:
    counts = {"收入": 0, "支出": 0, "/": 0}
    totals = {key: Decimal(0) for key in counts}
    for row in rows:
        direction_spec = row[4]
        if (
            direction_spec is None
            or direction_spec[0] not in ("s", "inline", "str")
            or direction_spec[1] not in counts
        ):
            continue
        direction = direction_spec[1]
        counts[direction] += 1
        amount_spec = row[5]
        if amount_spec is not None and amount_spec[0] == "n" and amount_spec[1] != "":
            totals[direction] += Decimal(amount_spec[1])
    return _preamble_lines(
        record_count=len(rows),
        income_count=counts["收入"],
        income_amount=f"{totals['收入']:.2f}",
        expense_count=counts["支出"],
        expense_amount=f"{totals['支出']:.2f}",
        neutral_count=counts["/"],
        neutral_amount=f"{totals['/']:.2f}",
    )


class _SharedStrings:
    def __init__(self) -> None:
        self.items: list[str] = []
        self.index: dict[str, int] = {}
        self.references = 0

    def add(self, text: str) -> int:
        self.references += 1
        if text not in self.index:
            self.index[text] = len(self.items)
            self.items.append(text)
        return self.index[text]

    def xml(self) -> str:
        items = "".join(f"<si><t>{escape(item)}</t></si>" for item in self.items)
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<sst xmlns="{MAIN}" count="{self.references}" '
            f'uniqueCount="{len(self.items)}">{items}</sst>'
        )


def _style_xml(
    *,
    date_format: str = MONEY_HEADER,
    money_format: str = MONEY_FORMAT,
    cell_xfs: Sequence[tuple[int, str]] | None = None,
) -> str:
    num_fmts = (
        f'<numFmts count="2">'
        f'<numFmt numFmtId="164" '
        f'formatCode="{escape(date_format, _ATTR_ESCAPES)}"/>'
        f'<numFmt numFmtId="165" '
        f'formatCode="{escape(money_format, _ATTR_ESCAPES)}"/>'
        f"</numFmts>"
    )
    xfs = cell_xfs or (
        (0, ""),
        (164, ' applyNumberFormat="1"'),
        (0, ""),
        (165, ' applyNumberFormat="1"'),
    )
    xf_xml = ""
    for num_fmt_id, extra in xfs:
        xf_xml += f'<xf numFmtId="{num_fmt_id}" xfId="0"{extra}/>'
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{MAIN}">{num_fmts}'
        '<fonts count="1"><font/></fonts><fills count="1"><fill/></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xfs)}">{xf_xml}</cellXfs>'
        "</styleSheet>"
    )


def _cell_xml(
    shared: _SharedStrings,
    ref: str,
    col: int,
    spec: Spec,
    *,
    style_override: int | None = None,
) -> str:
    if spec is None:
        return ""
    ctype, value = spec[0], spec[1]
    if style_override is not None:
        style = style_override
    elif col == 1:
        style = 1
    elif col == 6:
        style = 3
    else:
        style = 2
    if ctype == "s":
        index = shared.add(value)
        return f'<c r="{ref}" s="{style}" t="s"><v>{index}</v></c>'
    if ctype == "n":
        if value == "":
            return f'<c r="{ref}" s="{style}"/>'
        return f'<c r="{ref}" s="{style}"><v>{escape(value)}</v></c>'
    if ctype == "inline":
        return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    if ctype in ("str", "b", "e"):
        return f'<c r="{ref}" s="{style}" t="{ctype}"><v>{escape(value)}</v></c>'
    raise AssertionError(f"unsupported test cell type: {ctype}")


def _statement(
    rows: Sequence[Row],
    *,
    preamble: Sequence[str] | None = None,
    hidden_indices: frozenset[int] = frozenset(),
    date1904: bool = False,
    sheet_name: str = SHEET_NAME,
    sheet_state: str | None = None,
    header: Sequence[str | None] = HEADER,
) -> bytes:
    if preamble is None:
        preamble = _auto_preamble(rows)
    shared = _SharedStrings()
    sheet_rows: list[str] = []
    for index, line in enumerate(preamble, start=1):
        if line == "":
            continue
        ref = f"A{index}"
        index_value = shared.add(line)
        sheet_rows.append(
            f'<row r="{index}" spans="1:11"><c r="{ref}" s="0" t="s"><v>{index_value}</v></c></row>'
        )

    header_row = len(preamble) + 1
    header_cells = [
        _cell_xml(
            shared,
            f"{chr(65 + col)}{header_row}",
            col + 1,
            ("s", label),
            style_override=0,
        )
        if label is not None
        else ""
        for col, label in enumerate(header)
    ]
    sheet_rows.append(f'<row r="{header_row}" spans="1:11">{"".join(header_cells)}</row>')

    data_start = header_row + 1
    for offset, row in enumerate(rows):
        sheet_row = data_start + offset
        cell_xml = [
            _cell_xml(shared, f"{chr(65 + col)}{sheet_row}", col + 1, spec)
            for col, spec in enumerate(row)
        ]
        hidden = ' hidden="1"' if offset in hidden_indices else ""
        sheet_rows.append(f'<row r="{sheet_row}" spans="1:11"{hidden}>{"".join(cell_xml)}</row>')

    last_row = data_start + len(rows) - 1 if rows else header_row
    merges = "".join(f'<mergeCell ref="A{index}:K{index}"/>' for index in range(1, header_row))
    merges_xml = (
        f'<mergeCells count="{header_row - 1}">{merges}</mergeCells>' if header_row > 1 else ""
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL_NS}">'
        f'<dimension ref="A1:K{last_row}"/>'
        '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
        '<sheetFormatPr defaultRowHeight="15"/>'
        '<cols><col min="1" max="11" width="18" customWidth="1"/></cols>'
        f"<sheetData>{''.join(sheet_rows)}</sheetData>"
        f"{merges_xml}"
        '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" '
        'header="0.3" footer="0.3"/>'
        "</worksheet>"
    )

    date_attr = ' date1904="1"' if date1904 else ""
    state_attr = f' state="{sheet_state}"' if sheet_state is not None else ""
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL_NS}">'
        '<fileVersion appName="xl"/>'
        f"<workbookPr{date_attr}/>"
        "<bookViews><workbookView/></bookViews>"
        f'<sheets><sheet name="{escape(sheet_name, _ATTR_ESCAPES)}" '
        f'sheetId="1"{state_attr} r:id="rId1"/></sheets>'
        '<calcPr calcId="191029"/>'
        "</workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{REL_DOC}worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{REL_DOC}theme" Target="theme/theme1.xml"/>'
        f'<Relationship Id="rId3" Type="{REL_DOC}styles" Target="styles.xml"/>'
        f'<Relationship Id="rId4" Type="{REL_DOC}sharedStrings" '
        'Target="sharedStrings.xml"/>'
        "</Relationships>"
    )
    package_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_PKG_NS}">'
        f'<Relationship Id="rId1" Type="{REL_DOC}officeDocument" '
        'Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/package/2006/relationships/'
        'metadata/core-properties" Target="docProps/core.xml"/>'
        f'<Relationship Id="rId3" Type="{REL_DOC}extended-properties" '
        'Target="docProps/app.xml"/>'
        "</Relationships>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{CT}">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'extended-properties+xml"/>'
        "</Types>"
    )

    parts: dict[str, str] = {
        "[Content_Types].xml": content_types,
        "_rels/.rels": package_rels,
        "xl/workbook.xml": workbook_xml,
        "xl/_rels/workbook.xml.rels": workbook_rels,
        "xl/worksheets/sheet1.xml": sheet_xml,
        "xl/theme/theme1.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<theme xmlns="http://schemas.openxmlformats.org/theme/2006/main"/>'
        ),
        "xl/styles.xml": _style_xml(),
        "xl/sharedStrings.xml": shared.xml(),
        "docProps/core.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
            'package/2006/metadata/core-properties"/>'
        ),
        "docProps/app.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/'
            'officeDocument/2006/extended-properties"/>'
        ),
    }
    return _zip_bytes({name: value.encode("utf-8") for name, value in parts.items()})


def _zip_bytes(parts: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _replace_part(data: bytes, name: str, content: bytes) -> bytes:
    parts = _parts(data)
    parts[name] = content
    return _zip_bytes(parts)


def _replace_xml_text(data: bytes, name: str, old: str, new: str) -> bytes:
    text = _parts(data)[name].decode("utf-8")
    assert old in text
    return _replace_part(data, name, text.replace(old, new, 1).encode("utf-8"))


def _add_part(data: bytes, name: str, content: bytes) -> bytes:
    parts = _parts(data)
    parts[name] = content
    return _zip_bytes(parts)


def _problem(data: bytes) -> Problem:
    with pytest.raises(Problem) as caught:
        parse_wechat(data)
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


def _standard_rows() -> tuple[Row, ...]:
    return (
        _data_row(occurred=("n", "46024.127835648148")),
        _data_row(
            occurred=("n", "46024.5"),
            kind=("s", "转账"),
            counterparty=("s", "合成付款方"),
            item=("s", "合成收入"),
            direction=("s", "收入"),
            amount=("n", "100.5"),
            method=("s", "零钱"),
            status=("s", "已存入零钱"),
            transaction_id=("s", "90000000000000000000000000000002"),
            order_id=("n", ""),
            memo=("s", "合成备注"),
        ),
        _data_row(
            occurred=("n", "46025.25"),
            kind=("s", "零钱提现"),
            counterparty=("s", "合成收款方"),
            item=("s", "合成提现"),
            direction=("s", "/"),
            amount=("n", "5"),
            method=("s", "零钱"),
            status=("s", "提现已到账"),
            transaction_id=("s", "90000000000000000000000000000003"),
            order_id=("s", "/"),
            memo=("s", "/"),
        ),
    )


def test_metadata_records_controls_and_raw_cells() -> None:
    rows = _standard_rows()
    meta, records = parse_wechat(_statement(rows, hidden_indices=frozenset({1})))
    assert meta["source"] == "wechat"
    assert meta["variant"] == "xlsx"
    assert meta["encoding"] == "utf-8"
    assert meta["container"] == "OOXML"
    assert meta["date_system"] == "1900"
    assert meta["sheet"] == SHEET_NAME
    assert meta["sheet_count"] == 1
    assert meta["sheet_state"] == "visible"
    assert meta["header"] == list(HEADER)
    assert meta["header_row"] == 10
    assert meta["footer"] == []
    assert meta["record_count"] == 3
    assert meta["last_sheet_row"] == 13
    assert meta["preamble"] == _auto_preamble(rows)
    assert meta["preamble"][3] == ""
    assert meta["preamble_cells"][0][0] == {
        "type": "s",
        "value": "微信支付账单明细",
        "style": 0,
    }
    assert meta["preamble_cells"][3][0] is None
    assert len(meta["preamble_cells"]) == 9
    assert meta["header_cells"][0] == {
        "type": "s",
        "value": "交易时间",
        "style": 0,
    }
    assert meta["merged_cells"] == [f"A{index}:K{index}" for index in range(1, 10)]
    assert meta["hidden_rows"] == [12]
    assert [entry["kind"] for entry in meta["row_layout"]] == [
        "preamble",
        "preamble",
        "preamble",
        "blank",
        "preamble",
        "preamble",
        "preamble",
        "preamble",
        "preamble",
        "header",
        "record",
        "record",
        "record",
    ]
    assert meta["row_layout"][11] == {"sheet_row": 12, "kind": "record", "hidden": True}
    assert meta["controls"] == {
        "record_count": {
            "line_row": 5,
            "raw": "共3笔记录",
            "stated_count": "3",
            "observed_count": "3",
            "status": "matched",
        },
        "income": {
            "line_row": 6,
            "raw": "收入：1笔 100.50元",
            "stated_count": "1",
            "observed_count": "1",
            "stated_amount": "100.50",
            "observed_amount": "100.50",
            "status": "matched",
        },
        "expense": {
            "line_row": 7,
            "raw": "支出：1笔 12.34元",
            "stated_count": "1",
            "observed_count": "1",
            "stated_amount": "12.34",
            "observed_amount": "12.34",
            "status": "matched",
        },
        "neutral": {
            "line_row": 8,
            "raw": "中性交易：1笔 5.00元",
            "stated_count": "1",
            "observed_count": "1",
            "stated_amount": "5.00",
            "observed_amount": "5.00",
            "status": "matched",
        },
    }
    assert meta["currency"] == "CNY"
    assert meta["currency_basis"] == "confirmed_profile"
    assert meta["timezone"] == "Asia/Shanghai"
    assert meta["timezone_basis"] == "confirmed_profile"
    assert meta["styles"]["custom_num_fmts"] == [
        {"id": "164", "kind": "datetime_seconds", "format_code": MONEY_HEADER},
        {"id": "165", "kind": "decimal_2", "format_code": MONEY_FORMAT},
    ]
    assert meta["styles"]["cell_xfs"] == [
        {"index": "0", "num_fmt_id": "0", "kind": "general"},
        {"index": "1", "num_fmt_id": "164", "kind": "datetime_seconds"},
        {"index": "2", "num_fmt_id": "0", "kind": "general"},
        {"index": "3", "num_fmt_id": "165", "kind": "decimal_2"},
    ]
    assert meta["flags"] == [
        "missing_order_id",
        "order_id_placeholder",
        "row_hidden",
        "time_seconds_normalized",
    ]
    assert meta["shared_strings_count"] > 0
    json.dumps(meta, ensure_ascii=False, allow_nan=False)
    _assert_no_float(meta)

    assert len(records) == 3
    for record in records:
        assert set(record) <= RECORD_COLUMN_SET
        assert all(isinstance(value, str) for value in record.values())
        json.loads(record["raw_cells_json"])
        json.loads(record["flags_json"])

    first = records[0]
    assert first["record_no"] == "1"
    assert first["sheet"] == SHEET_NAME
    assert first["sheet_row"] == "11"
    assert first["occurred_raw"] == "46024.127835648148"
    assert first["occurred_at"] == "2026-01-02T03:04:05"
    assert first["time_precision"] == "second"
    assert first["timezone"] == "Asia/Shanghai"
    assert first["amount_raw"] == "12.34"
    assert first["amount"] == "12.34"
    assert first["currency"] == "CNY"
    assert first["direction_raw"] == "支出"
    assert first["direction"] == "out"
    assert first["transaction_id_raw"] == "90000000000000000000000000000001"
    assert first["transaction_id"] == "90000000000000000000000000000001"
    assert first["order_id_raw"] == "0001234567890123456789012345678901"
    assert first["order_id"] == "0001234567890123456789012345678901"
    assert first["memo_raw"] == "/"
    assert first["flags_json"] == '["time_seconds_normalized"]'
    raw_first = json.loads(first["raw_cells_json"])
    assert raw_first[0] == {"type": "n", "value": "46024.127835648148", "style": 1}
    assert raw_first[5] == {"type": "n", "value": "12.34", "style": 3}
    assert raw_first[9] == {
        "type": "s",
        "value": "0001234567890123456789012345678901",
        "style": 2,
    }
    assert first["raw_cells_json"] == canonical(raw_first)

    second = records[1]
    assert second["record_no"] == "2"
    assert second["sheet_row"] == "12"
    assert second["occurred_at"] == "2026-01-02T12:00:00"
    assert second["amount_raw"] == "100.5"
    assert second["amount"] == "100.50"
    assert second["direction"] == "in"
    assert second["order_id_raw"] == ""
    assert "order_id" not in second
    assert second["flags_json"] == '["missing_order_id","row_hidden"]'
    assert json.loads(second["raw_cells_json"])[9] == {
        "type": "n",
        "value": "",
        "style": 2,
    }

    third = records[2]
    assert third["occurred_at"] == "2026-01-03T06:00:00"
    assert third["amount_raw"] == "5"
    assert third["amount"] == "5.00"
    assert third["direction_raw"] == "/"
    assert third["direction"] == "neutral"
    assert third["order_id_raw"] == "/"
    assert "order_id" not in third
    assert third["flags_json"] == '["order_id_placeholder"]'
    assert json.loads(third["raw_cells_json"])[5]["value"] == "5"


def test_header_only_statement_has_no_records() -> None:
    meta, records = parse_wechat(_statement(()))
    assert records == []
    assert meta["record_count"] == 0
    assert meta["controls"]["record_count"]["status"] == "matched"
    assert all(
        meta["controls"][key]["status"] == "matched" for key in ("income", "expense", "neutral")
    )


def test_1904_date_system_and_1900_leap_bug() -> None:
    meta, records = parse_wechat(_statement((_data_row(occurred=("n", "0")),), date1904=True))
    assert meta["date_system"] == "1904"
    assert records[0]["occurred_at"] == "1904-01-01T00:00:00"

    meta_1900, records_1900 = parse_wechat(_statement((_data_row(occurred=("n", "61")),)))
    assert meta_1900["date_system"] == "1900"
    assert records_1900[0]["occurred_at"] == "1900-03-01T00:00:00"

    problem = _problem(_statement((_data_row(occurred=("n", "60")),)))
    assert problem.code == "WECHAT_TIME"


def test_time_precision_anomaly_is_flagged_not_rounded() -> None:
    meta, records = parse_wechat(_statement((_data_row(occurred=("n", "46024.500006")),)))
    record = records[0]
    assert record["occurred_raw"] == "46024.500006"
    assert "occurred_at" not in record
    assert record["time_precision"] == "unknown"
    assert json.loads(record["flags_json"]) == ["time_precision_anomaly"]
    assert meta["flags"] == ["time_precision_anomaly"]
    assert meta["controls"]["record_count"]["status"] == "matched"


def test_missing_direction_and_unreliable_order_id_are_preserved() -> None:
    row = _data_row(
        direction=None,
        order_id=("n", "12345678901234567890"),
        memo=None,
    )
    meta, records = parse_wechat(_statement((row,)))
    record = records[0]
    assert record["direction_raw"] == ""
    assert record["direction"] == "unknown"
    assert record["order_id_raw"] == "12345678901234567890"
    assert "order_id" not in record
    assert record["memo_raw"] == ""
    assert json.loads(record["flags_json"]) == [
        "missing_direction",
        "missing_memo",
        "order_id_numeric_unreliable",
    ]
    assert json.loads(record["raw_cells_json"])[9] == {
        "type": "n",
        "value": "12345678901234567890",
        "style": 2,
    }
    assert meta["controls"]["record_count"]["status"] == "matched"
    for key in ("income", "expense", "neutral"):
        assert meta["controls"][key]["status"] == "unverifiable"
        assert meta["controls"][key]["observed_amount"] is None
    assert meta["flags"] == [
        "control_unverifiable",
        "missing_direction",
        "missing_memo",
        "order_id_numeric_unreliable",
    ]


def test_missing_amount_is_preserved_with_unverifiable_controls() -> None:
    meta, records = parse_wechat(_statement((_data_row(amount=None),)))
    record = records[0]
    assert record["direction"] == "out"
    assert record["amount_raw"] == ""
    assert "amount" not in record
    assert record["flags_json"] == '["missing_amount"]'
    assert json.loads(record["raw_cells_json"])[5] is None
    assert meta["controls"]["expense"]["status"] == "unverifiable"
    assert meta["controls"]["expense"]["observed_count"] == "1"
    assert meta["controls"]["expense"]["observed_amount"] is None
    assert meta["controls"]["income"]["status"] == "matched"
    assert "control_unverifiable" in meta["flags"]


def test_inline_string_and_absent_order_cells_keep_original_types() -> None:
    row = _data_row(
        counterparty=("inline", "内联商户"),
        item=("inline", "内联商品"),
        order_id=None,
        memo=("inline", ""),
    )
    meta, records = parse_wechat(_statement((row,)))
    record = records[0]
    assert record["counterparty_raw"] == "内联商户"
    assert record["item_raw"] == "内联商品"
    assert record["order_id_raw"] == ""
    assert "order_id" not in record
    assert record["memo_raw"] == ""
    assert record["flags_json"] == '["missing_memo","missing_order_id"]'
    raw = json.loads(record["raw_cells_json"])
    assert raw[2] == {"type": "inlineStr", "value": "内联商户", "style": 2}
    assert raw[9] is None
    assert meta["controls"]["record_count"]["status"] == "matched"


@pytest.mark.parametrize(
    ("overrides", "preamble", "code"),
    [
        (
            {"amount": ("n", "12.345")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_AMOUNT",
        ),
        (
            {"amount": ("n", "-1.00")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_AMOUNT",
        ),
        (
            {"amount": ("n", "NaN")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_AMOUNT",
        ),
        (
            {"amount": ("s", "12.34")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_CELL",
        ),
        (
            {"occurred": ("n", "not-a-serial")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_TIME",
        ),
        (
            {"occurred": ("n", "-1")},
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
            "WECHAT_TIME",
        ),
    ],
)
def test_invalid_values_are_rejected(
    overrides: dict[str, Spec], preamble: list[str], code: str
) -> None:
    problem = _problem(_statement((_data_row(**overrides),), preamble=preamble))
    assert problem.code == code


@pytest.mark.parametrize(
    ("column", "old", "new", "code"),
    [
        ("A", '<c r="A11" s="1"><v>', '<c r="A11" s="0"><v>', "WECHAT_STYLES"),
        ("F", '<c r="F11" s="3"><v>', '<c r="F11" s="2"><v>', "WECHAT_STYLES"),
        ("J", '<c r="J11" s="2" t="s"><v>', '<c r="J11" s="2" t="b"><v>', "WECHAT_CELL"),
        (
            "I",
            '<c r="I11" s="2" t="s"><v>',
            '<c r="I11" s="2" t="s"><v>99999',
            "WECHAT_SHARED_STRINGS",
        ),
    ],
)
def test_cell_style_type_and_shared_string_index_are_strict(
    column: str, old: str, new: str, code: str
) -> None:
    del column
    data = _replace_xml_text(_statement((_data_row(),)), "xl/worksheets/sheet1.xml", old, new)
    assert _problem(data).code == code


@pytest.mark.parametrize(
    ("preamble", "code"),
    [
        (
            _preamble_lines(record_count=2, expense_count=1, expense_amount="12.34"),
            "WECHAT_CONTROLS",
        ),
        (
            _preamble_lines(record_count=1, expense_count=1, expense_amount="12.35"),
            "WECHAT_CONTROLS",
        ),
        (
            _preamble_lines(record_count=1, expense_count=2, expense_amount="12.34"),
            "WECHAT_CONTROLS",
        ),
        (
            [line for line in _auto_preamble((_data_row(),)) if "支出：" not in line],
            "WECHAT_CONTROLS",
        ),
    ],
)
def test_control_mismatch_or_missing_control_is_rejected(preamble: list[str], code: str) -> None:
    problem = _problem(_statement((_data_row(),), preamble=preamble))
    assert problem.code == code


def test_formula_is_rejected() -> None:
    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/worksheets/sheet1.xml",
        '<c r="A11" s="1"><v>',
        '<c r="A11" s="1"><f>1+1</f><v>',
    )
    assert _problem(data).code == "WECHAT_FORMULA"


def test_external_relationship_and_external_target_are_rejected() -> None:
    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/_rels/workbook.xml.rels",
        'Target="styles.xml"',
        'Target="http://example.invalid/styles.xml" TargetMode="External"',
    )
    assert _problem(data).code == "WECHAT_EXTERNAL"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/_rels/workbook.xml.rels",
        'Target="styles.xml"',
        'Target="https://example.invalid/styles.xml"',
    )
    assert _problem(data).code in ("WECHAT_EXTERNAL", "WECHAT_RELATIONSHIP")


def test_unsupported_workbook_sheet_and_parts_are_rejected() -> None:
    data = _statement((_data_row(),), sheet_state="hidden")
    assert _problem(data).code == "WECHAT_WORKSHEET"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/workbook.xml",
        "<workbookPr/>",
        '<workbookPr/><definedNames><definedName name="x">1</definedName></definedNames>',
    )
    assert _problem(data).code == "WECHAT_UNSUPPORTED"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/worksheets/sheet1.xml",
        "</sheetData>",
        '</sheetData><autoFilter ref="A10:K11"/>',
    )
    assert _problem(data).code == "WECHAT_UNSUPPORTED"

    data = _add_part(_statement((_data_row(),)), "xl/vbaProject.bin", b"macro-placeholder")
    assert _problem(data).code == "WECHAT_UNSUPPORTED"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/_rels/workbook.xml.rels",
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>',
        "",
    )
    assert _problem(data).code == "WECHAT_RELATIONSHIP"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/worksheets/sheet1.xml",
        '<mergeCell ref="A1:K1"/>',
        '<mergeCell ref="A11:K11"/>',
    )
    assert _problem(data).code == "WECHAT_LAYOUT"


def test_header_preamble_and_layout_are_strict() -> None:
    data = _statement(
        (_data_row(),),
        header=(*(HEADER[:-1]), "备注X"),
    )
    assert _problem(data).code == "WECHAT_HEADER"

    data = _statement(
        (_data_row(),),
        preamble=("非微信账单标题", *_preamble_lines(record_count=1)[1:]),
    )
    assert _problem(data).code == "WECHAT_PREAMBLE"

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/worksheets/sheet1.xml",
        '<c r="K11" s="2" t="s">',
        '<c r="L11" s="2" t="s">',
    )
    assert _problem(data).code in ("WECHAT_LAYOUT", "WECHAT_SHEET")

    data = _replace_xml_text(
        _statement((_data_row(),)),
        "xl/worksheets/sheet1.xml",
        "</sheetData>",
        '<row r="12" spans="1:11"><c r="A12" s="0" t="s"><v>0</v></c></row></sheetData>',
    )
    assert _problem(data).code in ("WECHAT_CELL", "WECHAT_LAYOUT")


def test_xml_security_and_archive_limits() -> None:
    valid = _statement((_data_row(),))
    shared = _parts(valid)["xl/sharedStrings.xml"].decode("utf-8")
    poisoned = shared.replace(
        "<sst ", '<!DOCTYPE sst [<!ENTITY xxe SYSTEM "file:///SENTINEL_XML">]><sst ', 1
    )
    problem = _problem(_replace_part(valid, "xl/sharedStrings.xml", poisoned.encode("utf-8")))
    assert problem.code == "WECHAT_XML"
    for value in (problem.code, problem.ref, problem.field, str(problem)):
        assert "SENTINEL_XML" not in value

    parts = _parts(valid)
    many = dict(parts)
    for index in range(250):
        many[f"extra/{index}.txt"] = b"x"
    assert _problem(_zip_bytes(many)).code == "WECHAT_ARCHIVE_LIMIT"

    huge = dict(parts)
    huge["xl/huge.bin"] = b"0" * (8 * 1024 * 1024 + 1)
    assert _problem(_zip_bytes(huge)).code == "WECHAT_ARCHIVE_LIMIT"

    traversal = dict(parts)
    traversal["../evil.txt"] = b"x"
    assert _problem(_zip_bytes(traversal)).code == "WECHAT_ARCHIVE_ENTRY"

    assert _problem(b"").code == "WECHAT_INPUT"
    assert _problem(b"not a zip").code == "WECHAT_ARCHIVE"
    assert _problem(b"PK\x03\x04truncated").code == "WECHAT_ARCHIVE"


def test_problem_does_not_echo_untrusted_values() -> None:
    sentinel = "SENTINEL_WECHAT_DO_NOT_ECHO"
    bad_header = _statement((_data_row(),), header=(*(HEADER[:-1]), sentinel))
    problem = _problem(bad_header)
    for value in (problem.code, problem.ref, problem.field, str(problem), repr(problem)):
        assert sentinel not in value

    bad_amount = _statement(
        (
            _data_row(
                amount=("n", sentinel),
            ),
        ),
        preamble=_preamble_lines(record_count=1, expense_count=1, expense_amount="12.34"),
    )
    problem = _problem(bad_amount)
    for value in (problem.code, problem.ref, problem.field, str(problem), repr(problem)):
        assert sentinel not in value
