"""Read-only parser for the confirmed WeChat Pay XLSX (OOXML) statement.

The parser recognises the template by its workbook structure and content:
one visible worksheet, the documented preamble with four control lines, the
exact eleven-column header, a 1900/1904 workbook date system, a date-time
cell style with seconds and a two-decimal amount style.  Archives are read
without extraction, formulas and external relationships are rejected, and
all monetary calculations use ``Decimal`` or integer cents (never floats).
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Any, NoReturn
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree as DefusedET  # type: ignore[import-untyped]
from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]

from ..models import Problem, canonical

_SOURCE = "wechat"
_VARIANT = "xlsx"
_ENCODING = "utf-8"
_TIMEZONE = "Asia/Shanghai"
_CURRENCY = "CNY"

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"

_HEADER: tuple[str, ...] = (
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
_COLUMN_COUNT = len(_HEADER)
_DATE_FORMAT = "yyyy-mm-dd hh:mm:ss"
_TITLE = "微信支付账单明细"

# Resource limits for untrusted ZIP archives.
_MAX_INPUT_BYTES = 64 * 1024 * 1024
_MAX_ENTRIES = 256
_MAX_ENTRY_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_MAX_SHEET_ROWS = 1_048_576
_MAX_SHEET_COLUMNS = 16_384

_STRING_CELL_TYPES = frozenset({"s", "inlineStr", "str"})
_TIME_TOLERANCE = Fraction(1, 1000)  # 1 millisecond, in seconds

_CELL_REF_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)$")
_RANGE_REF_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*):([A-Z]{1,3})([1-9][0-9]*)$")
_DIMENSION_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)(?::([A-Z]{1,3})([1-9][0-9]*))?$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_INTEGER_RE = re.compile(r"^[1-9][0-9]*$")
_SERIAL_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_MONEY_RE = re.compile(r"^[0-9]+(?:\.[0-9]{1,2})?$")
_RECORD_COUNT_RE = re.compile(r"^共([0-9]+)笔记录$")
_CATEGORY_CONTROL_RE = re.compile(r"^(收入|支出|中性交易)：([0-9]+)笔 ([0-9]+(?:\.[0-9]{1,2})?)元$")

_REL_TYPE_PREFIXES = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "http://schemas.openxmlformats.org/package/2006/relationships/",
)
_PKG_REL_TYPES = frozenset(
    {"officeDocument", "core-properties", "extended-properties", "custom-properties"}
)
_WB_REL_TYPES = frozenset({"worksheet", "styles", "sharedStrings", "theme"})
_CONTROL_KEYS = {
    "收入": "income",
    "支出": "expense",
    "中性交易": "neutral",
}
_WORKSHEET_CHILDREN = frozenset(
    {
        "dimension",
        "sheetViews",
        "sheetFormatPr",
        "cols",
        "sheetData",
        "mergeCells",
        "pageMargins",
    }
)
_WORKBOOK_CHILDREN = frozenset({"fileVersion", "workbookPr", "bookViews", "sheets", "calcPr"})
_STYLE_CHILDREN = frozenset(
    {
        "numFmts",
        "fonts",
        "fills",
        "borders",
        "cellStyleXfs",
        "cellXfs",
        "cellStyles",
        "dxfs",
        "tableStyles",
    }
)


def _fail(code: str, field: str = "") -> NoReturn:
    raise Problem(code, 3, field=field)


def _q(local: str) -> str:
    return f"{{{_MAIN}}}{local}"


def _main_local(elem: Element, code: str, field: str) -> str:
    tag = elem.tag
    prefix = f"{{{_MAIN}}}"
    if not isinstance(tag, str) or not tag.startswith(prefix):
        _fail(code, field)
    return tag[len(prefix) :]


def _column_index(letters: str) -> int:
    value = 0
    for char in letters:
        value = value * 26 + (ord(char) - 64)
    return value


def _parse_bool(raw: str | None, code: str, field: str) -> bool:
    if raw is None:
        return False
    if raw in ("1", "true"):
        return True
    if raw in ("0", "false"):
        return False
    _fail(code, field)


@dataclass(frozen=True)
class _Cell:
    ctype: str
    value: str
    style: int


@dataclass(frozen=True)
class _ParsedRow:
    number: int
    hidden: bool
    cells: dict[int, _Cell]


@dataclass(frozen=True)
class _Rel:
    rid: str
    rel_type: str
    target: str


@dataclass(frozen=True)
class _StyleFormat:
    num_fmt_id: int
    kind: str
    format_code: str


@dataclass(frozen=True)
class _Range:
    start_col: int
    start_row: int
    end_col: int
    end_row: int
    ref: str


@dataclass(frozen=True)
class _ControlLine:
    row: int
    raw: str
    count: int
    amount_cents: int | None


@dataclass(frozen=True)
class _BuiltRecord:
    record: dict[str, str]
    direction: str
    amount_cents: int | None
    flags: frozenset[str]


class _Package:
    """Bounded read-only access to the ZIP entries, without extraction."""

    def __init__(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            _fail("WECHAT_INPUT", "input")
        raw = bytes(data)
        if not raw:
            _fail("WECHAT_INPUT", "input")
        if len(raw) > _MAX_INPUT_BYTES:
            _fail("WECHAT_ARCHIVE_LIMIT", "input")
        if not raw.startswith(b"PK\x03\x04"):
            _fail("WECHAT_ARCHIVE", "input")
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(raw), "r")
            infos = self._zip.infolist()
        except zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError:
            _fail("WECHAT_ARCHIVE", "input")
        self._infos: dict[str, zipfile.ZipInfo] = {}
        self._read_total = 0
        try:
            if not infos or len(infos) > _MAX_ENTRIES:
                _fail("WECHAT_ARCHIVE_LIMIT", "entries")
            declared_total = 0
            for info in infos:
                name = info.filename
                self._validate_entry_name(name)
                if name in self._infos:
                    _fail("WECHAT_ARCHIVE_ENTRY", "entries")
                if info.flag_bits & 0x1:
                    _fail("WECHAT_ARCHIVE_ENCRYPTED", "entries")
                if info.compress_type not in (
                    zipfile.ZIP_STORED,
                    zipfile.ZIP_DEFLATED,
                ):
                    _fail("WECHAT_ARCHIVE_ENTRY", "entries")
                if info.file_size > _MAX_ENTRY_BYTES:
                    _fail("WECHAT_ARCHIVE_LIMIT", "entries")
                declared_total += info.file_size
                if declared_total > _MAX_TOTAL_BYTES:
                    _fail("WECHAT_ARCHIVE_LIMIT", "entries")
                self._infos[name] = info
        except BaseException:
            self._zip.close()
            raise

    @staticmethod
    def _validate_entry_name(name: str) -> None:
        if not name or name.startswith("/") or "\\" in name or "\x00" in name:
            _fail("WECHAT_ARCHIVE_ENTRY", "entries")
        parts = name.split("/")
        if any(part in ("", ".", "..") for part in parts):
            _fail("WECHAT_ARCHIVE_ENTRY", "entries")
        if ":" in parts[0] or any(ord(ch) < 32 for ch in name):
            _fail("WECHAT_ARCHIVE_ENTRY", "entries")

    def close(self) -> None:
        self._zip.close()

    def names(self) -> set[str]:
        return set(self._infos)

    def has_part(self, name: str) -> bool:
        return name in self._infos

    def read(self, name: str) -> bytes:
        info = self._infos.get(name)
        if info is None:
            _fail("WECHAT_PART", "parts")
        try:
            with self._zip.open(info, "r") as stream:
                data = stream.read(_MAX_ENTRY_BYTES + 1)
        except Exception:
            _fail("WECHAT_ARCHIVE_ENTRY", "parts")
        if len(data) > _MAX_ENTRY_BYTES:
            _fail("WECHAT_ARCHIVE_LIMIT", "entries")
        if len(data) != info.file_size:
            _fail("WECHAT_ARCHIVE_ENTRY", "parts")
        self._read_total += len(data)
        if self._read_total > _MAX_TOTAL_BYTES:
            _fail("WECHAT_ARCHIVE_LIMIT", "entries")
        return data


def _parse_xml(pkg: _Package, part: str, field: str) -> Element:
    raw = pkg.read(part)
    try:
        return DefusedET.fromstring(
            raw,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except DefusedXmlException, ParseError, ValueError, TypeError:
        _fail("WECHAT_XML", field)


def _rels_part_for(part: str) -> str:
    directory, filename = posixpath.split(part)
    if directory:
        return f"{directory}/_rels/{filename}.rels"
    return f"_rels/{filename}.rels"


def _resolve_target(base_part: str, target: str) -> str:
    if (
        not target
        or target.startswith("/")
        or "://" in target
        or target.startswith("//")
        or "\\" in target
        or "\x00" in target
        or "?" in target
        or "#" in target
    ):
        _fail("WECHAT_RELATIONSHIP", "relationships")
    base_dir = posixpath.dirname(base_part) if base_part else ""
    resolved = posixpath.normpath(posixpath.join(base_dir, target))
    if resolved in ("", ".", "..") or resolved.startswith("../") or resolved.startswith("/"):
        _fail("WECHAT_RELATIONSHIP", "relationships")
    return resolved


def _rel_type_local(raw: str) -> str:
    for prefix in _REL_TYPE_PREFIXES:
        if raw.startswith(prefix):
            local = raw[len(prefix) :]
            if not local or local.endswith("/"):
                break
            tail = local.rsplit("/", 1)[-1]
            if tail and "\\" not in tail:
                return tail
            break
    _fail("WECHAT_RELATIONSHIP", "relationships")


def _parse_relationships(pkg: _Package, part: str) -> list[_Rel]:
    root = _parse_xml(pkg, part, "relationships")
    if root.tag != f"{{{_REL_PKG}}}Relationships":
        _fail("WECHAT_RELATIONSHIP", "relationships")
    rels: list[_Rel] = []
    seen: set[str] = set()
    for child in root:
        if child.tag != f"{{{_REL_PKG}}}Relationship":
            _fail("WECHAT_RELATIONSHIP", "relationships")
        rid = child.get("Id")
        typ = child.get("Type")
        target = child.get("Target")
        mode = child.get("TargetMode")
        if not rid or rid in seen or not typ or not target:
            _fail("WECHAT_RELATIONSHIP", "relationships")
        if mode is not None and mode not in ("Internal", "External"):
            _fail("WECHAT_RELATIONSHIP", "relationships")
        if mode == "External" or "://" in target or target.startswith("//"):
            _fail("WECHAT_EXTERNAL", "relationships")
        seen.add(rid)
        rels.append(_Rel(rid, _rel_type_local(typ), target))
    return rels


def _parse_content_types(pkg: _Package) -> None:
    root = _parse_xml(pkg, "[Content_Types].xml", "content_types")
    if root.tag != f"{{{_CONTENT_TYPES}}}Types":
        _fail("WECHAT_PACKAGE", "content_types")
    for child in root:
        if child.tag not in (
            f"{{{_CONTENT_TYPES}}}Default",
            f"{{{_CONTENT_TYPES}}}Override",
        ):
            _fail("WECHAT_PACKAGE", "content_types")
        content_type = (child.get("ContentType") or "").lower()
        if any(
            token in content_type
            for token in ("macroenabled", "vbaproject", "activex", "externallink", "oleobject")
        ):
            _fail("WECHAT_UNSUPPORTED", "content_types")


# ---------------------------------------------------------------------------
# Styles, shared strings and workbook
# ---------------------------------------------------------------------------


def _first_format_section(code: str) -> str:
    sections: list[str] = []
    buffer: list[str] = []
    quoted = False
    brackets = 0
    index = 0
    while index < len(code):
        char = code[index]
        if char == '"':
            quoted = not quoted
            buffer.append(char)
            index += 1
            continue
        if not quoted:
            if char == "[":
                brackets += 1
            elif char == "]" and brackets:
                brackets -= 1
            elif char == ";" and brackets == 0:
                sections.append("".join(buffer))
                buffer = []
                index += 1
                continue
        buffer.append(char)
        index += 1
    sections.append("".join(buffer))
    return sections[0]


def _clean_format_section(section: str) -> str:
    cleaned: list[str] = []
    index = 0
    while index < len(section):
        char = section[index]
        if char == '"':
            index += 1
            while index < len(section):
                if section[index] == '"':
                    if index + 1 < len(section) and section[index + 1] == '"':
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if char == "\\":
            index += 2
            continue
        if char in "_*":
            index += 2
            continue
        if char == "[":
            end = section.find("]", index + 1)
            if end < 0:
                return ""
            index = end + 1
            continue
        cleaned.append(char)
        index += 1
    return "".join(cleaned)


def _is_datetime_seconds_format(code: str) -> bool:
    return code.strip().lower() == _DATE_FORMAT


def _is_decimal_2_format(code: str) -> bool:
    section = _first_format_section(code)
    cleaned = _clean_format_section(section).lower()
    if not cleaned or any(token in cleaned for token in ("%", "e+", "e-", "@")):
        return False
    if any(char in cleaned for char in "ydhs"):
        return False
    if cleaned.count(".") != 1:
        return False
    prefix, suffix = cleaned.split(".", 1)
    if not suffix.startswith("00"):
        return False
    if any(char in suffix[2:] for char in "0#?"):
        return False
    return "0" in prefix and any(char in prefix for char in "0#?")


def _classify_format(num_fmt_id: int, format_code: str) -> str:
    if _is_datetime_seconds_format(format_code):
        return "datetime_seconds"
    if _is_decimal_2_format(format_code):
        return "decimal_2"
    return "other"


def _parse_styles(pkg: _Package, part: str) -> tuple[list[_StyleFormat], dict[str, Any]]:
    root = _parse_xml(pkg, part, "styles")
    if root.tag != _q("styleSheet"):
        _fail("WECHAT_STYLES", "styles")
    seen_sections: set[str] = set()
    sections: dict[str, Element] = {}
    for child in root:
        local = _main_local(child, "WECHAT_STYLES", "styles")
        if local not in _STYLE_CHILDREN or local in seen_sections:
            _fail("WECHAT_UNSUPPORTED", "styles")
        seen_sections.add(local)
        sections[local] = child
    xfs_elem = sections.get("cellXfs")
    if xfs_elem is None:
        _fail("WECHAT_STYLES", "styles")

    custom: dict[int, str] = {}
    num_fmts = sections.get("numFmts")
    if num_fmts is not None:
        for child in num_fmts:
            if _main_local(child, "WECHAT_STYLES", "styles") != "numFmt":
                _fail("WECHAT_STYLES", "styles")
            raw_id = child.get("numFmtId")
            code = child.get("formatCode")
            if raw_id is None or code is None or not _DIGITS_RE.fullmatch(raw_id):
                _fail("WECHAT_STYLES", "styles")
            num_fmt_id = int(raw_id)
            if num_fmt_id < 164 or num_fmt_id in custom or code == "":
                _fail("WECHAT_STYLES", "styles")
            custom[num_fmt_id] = code

    formats: list[_StyleFormat] = []
    for xf in xfs_elem:
        if _main_local(xf, "WECHAT_STYLES", "styles") != "xf":
            _fail("WECHAT_STYLES", "styles")
        for xf_child in xf:
            if _main_local(xf_child, "WECHAT_STYLES", "styles") not in (
                "alignment",
                "protection",
            ):
                _fail("WECHAT_STYLES", "styles")
        raw_id = xf.get("numFmtId", "0")
        if not _DIGITS_RE.fullmatch(raw_id):
            _fail("WECHAT_STYLES", "styles")
        num_fmt_id = int(raw_id)
        if num_fmt_id in custom:
            code = custom[num_fmt_id]
            kind = _classify_format(num_fmt_id, code)
        elif num_fmt_id <= 163:
            code = ""
            kind = "general" if num_fmt_id == 0 else "builtin"
        else:
            _fail("WECHAT_STYLES", "styles")
        formats.append(_StyleFormat(num_fmt_id, kind, code))
    if not formats:
        _fail("WECHAT_STYLES", "styles")

    used_custom = sorted({fmt.num_fmt_id for fmt in formats if fmt.format_code})
    meta = {
        "custom_num_fmts": [
            {
                "id": str(num_fmt_id),
                "kind": _classify_format(num_fmt_id, custom[num_fmt_id]),
                "format_code": custom[num_fmt_id],
            }
            for num_fmt_id in used_custom
        ],
        "cell_xfs": [
            {
                "index": str(index),
                "num_fmt_id": str(fmt.num_fmt_id),
                "kind": fmt.kind,
            }
            for index, fmt in enumerate(formats)
        ],
    }
    return formats, meta


def _string_item_text(item: Element, code: str, field: str) -> str:
    parts: list[str] = []
    for child in item:
        local = _main_local(child, code, field)
        if local == "t":
            parts.append(child.text or "")
        elif local == "r":
            text_child: Element | None = None
            for run_child in child:
                run_local = _main_local(run_child, code, field)
                if run_local == "rPr":
                    continue
                if run_local == "t" and text_child is None:
                    text_child = run_child
                    continue
                _fail(code, field)
            if text_child is not None:
                parts.append(text_child.text or "")
        elif local in ("rPh", "phoneticPr"):
            continue
        else:
            _fail(code, field)
    return "".join(parts)


def _parse_shared_strings(pkg: _Package, part: str) -> list[str]:
    root = _parse_xml(pkg, part, "shared_strings")
    if root.tag != _q("sst"):
        _fail("WECHAT_SHARED_STRINGS", "shared_strings")
    strings: list[str] = []
    for child in root:
        if _main_local(child, "WECHAT_SHARED_STRINGS", "shared_strings") != "si":
            _fail("WECHAT_SHARED_STRINGS", "shared_strings")
        strings.append(_string_item_text(child, "WECHAT_SHARED_STRINGS", "shared_strings"))
    unique_raw = root.get("uniqueCount")
    if unique_raw is not None and (
        not _DIGITS_RE.fullmatch(unique_raw) or int(unique_raw) != len(strings)
    ):
        _fail("WECHAT_SHARED_STRINGS", "shared_strings")
    return strings


def _parse_workbook(pkg: _Package, part: str) -> tuple[str, str, str]:
    root = _parse_xml(pkg, part, "workbook")
    if root.tag != _q("workbook"):
        _fail("WECHAT_WORKBOOK", "workbook")
    counts: dict[str, int] = {}
    children: dict[str, Element] = {}
    for child in root:
        local = _main_local(child, "WECHAT_WORKBOOK", "workbook")
        if local not in _WORKBOOK_CHILDREN:
            _fail("WECHAT_UNSUPPORTED", "workbook")
        counts[local] = counts.get(local, 0) + 1
        children[local] = child
    if counts.get("sheets") != 1 or any(count > 1 for count in counts.values()):
        _fail("WECHAT_WORKBOOK", "workbook")

    date_system = "1900"
    workbook_pr = children.get("workbookPr")
    if workbook_pr is not None:
        date_1904 = workbook_pr.get("date1904")
        if date_1904 in ("1", "true"):
            date_system = "1904"
        elif date_1904 not in (None, "0", "false"):
            _fail("WECHAT_WORKBOOK", "workbook")

    sheets_elem = children["sheets"]
    sheet_elems = list(sheets_elem)
    if len(sheet_elems) != 1:
        _fail("WECHAT_WORKSHEET", "worksheet")
    sheet = sheet_elems[0]
    if _main_local(sheet, "WECHAT_WORKSHEET", "worksheet") != "sheet":
        _fail("WECHAT_WORKSHEET", "worksheet")
    name = sheet.get("name")
    sheet_id = sheet.get("sheetId")
    rel_id = sheet.get(f"{{{_REL_DOC}}}id")
    state = sheet.get("state")
    if not name or "\x00" in name:
        _fail("WECHAT_WORKBOOK", "workbook")
    if sheet_id is None or not _INTEGER_RE.fullmatch(sheet_id) or int(sheet_id) <= 0:
        _fail("WECHAT_WORKBOOK", "workbook")
    if not rel_id:
        _fail("WECHAT_RELATIONSHIP", "workbook")
    if state not in (None, "visible"):
        _fail("WECHAT_WORKSHEET", "worksheet")
    return name, rel_id, date_system


# ---------------------------------------------------------------------------
# Worksheet cells and rows
# ---------------------------------------------------------------------------


def _parse_cell(
    elem: Element,
    row_number: int,
    previous_col: int,
    shared_strings: list[str],
    style_count: int,
) -> tuple[int, _Cell]:
    ref = elem.get("r")
    if ref is None:
        _fail("WECHAT_SHEET", "cell")
    match = _CELL_REF_RE.fullmatch(ref)
    if match is None:
        _fail("WECHAT_SHEET", "cell")
    col = _column_index(match.group(1))
    ref_row = int(match.group(2))
    if ref_row != row_number or col > _MAX_SHEET_COLUMNS:
        _fail("WECHAT_SHEET", "cell")
    if col > _COLUMN_COUNT:
        _fail("WECHAT_LAYOUT", "columns")
    if col <= previous_col:
        _fail("WECHAT_SHEET", "cell")

    raw_style = elem.get("s", "0")
    if not _DIGITS_RE.fullmatch(raw_style):
        _fail("WECHAT_CELL", "cell_style")
    style = int(raw_style)
    if style >= style_count:
        _fail("WECHAT_STYLES", "cell_style")

    value_elem: Element | None = None
    inline_elem: Element | None = None
    for child in elem:
        tag = child.tag
        if tag == _q("f"):
            _fail("WECHAT_FORMULA", "formula")
        if tag == _q("v"):
            if value_elem is not None:
                _fail("WECHAT_CELL", "cell")
            value_elem = child
        elif tag == _q("is"):
            if inline_elem is not None:
                _fail("WECHAT_CELL", "cell")
            inline_elem = child
        else:
            _fail("WECHAT_LAYOUT", "cell")

    ctype = elem.get("t", "n")
    if ctype == "n":
        if inline_elem is not None:
            _fail("WECHAT_CELL", "cell")
        value = (value_elem.text or "") if value_elem is not None else ""
    elif ctype == "s":
        if inline_elem is not None:
            _fail("WECHAT_CELL", "cell")
        raw_index = (value_elem.text or "") if value_elem is not None else ""
        if raw_index == "":
            value = ""
        else:
            if not _DIGITS_RE.fullmatch(raw_index):
                _fail("WECHAT_SHARED_STRINGS", "shared_strings")
            index = int(raw_index)
            if index >= len(shared_strings):
                _fail("WECHAT_SHARED_STRINGS", "shared_strings")
            value = shared_strings[index]
    elif ctype == "inlineStr":
        if value_elem is not None:
            _fail("WECHAT_CELL", "cell")
        value = "" if inline_elem is None else _string_item_text(inline_elem, "WECHAT_CELL", "cell")
    elif ctype in ("str", "b", "e"):
        if inline_elem is not None:
            _fail("WECHAT_CELL", "cell")
        value = (value_elem.text or "") if value_elem is not None else ""
    else:
        _fail("WECHAT_CELL", "cell_type")
    return col, _Cell(ctype, value, style)


def _parse_sheet(
    pkg: _Package,
    part: str,
    shared_strings: list[str],
    style_count: int,
) -> tuple[list[_ParsedRow], list[_Range], str | None]:
    root = _parse_xml(pkg, part, "sheet")
    if root.tag != _q("worksheet"):
        _fail("WECHAT_SHEET", "sheet")
    sections: dict[str, Element] = {}
    for child in root:
        local = _main_local(child, "WECHAT_SHEET", "sheet")
        if local not in _WORKSHEET_CHILDREN or local in sections:
            _fail("WECHAT_UNSUPPORTED", "sheet")
        sections[local] = child
    sheet_data = sections.get("sheetData")
    if sheet_data is None:
        _fail("WECHAT_LAYOUT", "sheet")
    cols_elem = sections.get("cols")
    if cols_elem is not None:
        for col_elem in cols_elem:
            if _main_local(col_elem, "WECHAT_SHEET", "sheet") != "col":
                _fail("WECHAT_SHEET", "sheet")

    rows: list[_ParsedRow] = []
    previous_row = 0
    for row_elem in sheet_data:
        if row_elem.tag != _q("row"):
            _fail("WECHAT_SHEET", "sheet")
        raw_row = row_elem.get("r")
        if raw_row is None or not _INTEGER_RE.fullmatch(raw_row):
            _fail("WECHAT_SHEET", "sheet")
        row_number = int(raw_row)
        if row_number <= previous_row or row_number > _MAX_SHEET_ROWS:
            _fail("WECHAT_SHEET", "sheet")
        previous_row = row_number
        hidden = _parse_bool(row_elem.get("hidden"), "WECHAT_SHEET", "sheet")
        cells: dict[int, _Cell] = {}
        previous_col = 0
        for cell_elem in row_elem:
            if cell_elem.tag != _q("c"):
                _fail("WECHAT_SHEET", "sheet")
            col, cell = _parse_cell(
                cell_elem, row_number, previous_col, shared_strings, style_count
            )
            cells[col] = cell
            previous_col = col
        rows.append(_ParsedRow(row_number, hidden, cells))

    ranges: list[_Range] = []
    merges = sections.get("mergeCells")
    if merges is not None:
        for merge in merges:
            if merge.tag != _q("mergeCell"):
                _fail("WECHAT_SHEET", "sheet")
            ref = merge.get("ref")
            if ref is None:
                _fail("WECHAT_SHEET", "sheet")
            match = _RANGE_REF_RE.fullmatch(ref)
            if match is None:
                _fail("WECHAT_SHEET", "sheet")
            start_col = _column_index(match.group(1))
            start_row = int(match.group(2))
            end_col = _column_index(match.group(3))
            end_row = int(match.group(4))
            if (
                start_col < 1
                or end_col > _COLUMN_COUNT
                or start_col > end_col
                or start_row > end_row
                or end_row > _MAX_SHEET_ROWS
                or (start_col == end_col and start_row == end_row)
            ):
                _fail("WECHAT_SHEET", "sheet")
            current = _Range(start_col, start_row, end_col, end_row, ref)
            for other in ranges:
                if not (
                    current.end_row < other.start_row
                    or other.end_row < current.start_row
                    or current.end_col < other.start_col
                    or other.end_col < current.start_col
                ):
                    _fail("WECHAT_SHEET", "sheet")
            ranges.append(current)

    dimension_ref: str | None = None
    dimension = sections.get("dimension")
    if dimension is not None:
        ref = dimension.get("ref")
        match = _DIMENSION_RE.fullmatch(ref) if ref is not None else None
        if match is None or match.group(3) is None or match.group(4) is None:
            _fail("WECHAT_LAYOUT", "dimension")
        if (
            match.group(1) != "A"
            or match.group(2) != "1"
            or _column_index(match.group(3)) != _COLUMN_COUNT
        ):
            _fail("WECHAT_LAYOUT", "dimension")
        dimension_ref = ref
    return rows, ranges, dimension_ref


# ---------------------------------------------------------------------------
# Values, time and money
# ---------------------------------------------------------------------------


def _format_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    value = -cents if cents < 0 else cents
    return f"{sign}{value // 100}.{value % 100:02d}"


def _parse_money_cents(raw: str, code: str, field: str) -> int:
    if not _MONEY_RE.fullmatch(raw):
        _fail(code, field)
    try:
        with localcontext() as context:
            context.prec = max(50, len(raw) + 10)
            value = Decimal(raw)
            if not value.is_finite() or value < 0:
                _fail(code, field)
            scaled = value * Decimal(100)
            integral = scaled.to_integral_value()
            if scaled != integral:
                _fail(code, field)
            return int(integral)
    except InvalidOperation:
        _fail(code, field)


def _excel_base_date(day_index: int, date_system: str) -> date:
    if day_index < 0:
        _fail("WECHAT_TIME", "occurred_raw")
    try:
        if date_system == "1904":
            return date(1904, 1, 1) + timedelta(days=day_index)
        if day_index < 1 or day_index == 60:
            _fail("WECHAT_TIME", "occurred_raw")
        epoch = date(1899, 12, 31) if day_index < 60 else date(1899, 12, 30)
        return epoch + timedelta(days=day_index)
    except OverflowError:
        _fail("WECHAT_TIME", "occurred_raw")


def _parse_excel_time(raw: str, date_system: str) -> tuple[str | None, bool, bool]:
    """Return ``(timestamp, rounded_nonzero_fraction, precision_anomaly)``."""
    if not _SERIAL_RE.fullmatch(raw):
        _fail("WECHAT_TIME", "occurred_raw")
    try:
        serial = Fraction(Decimal(raw))
    except InvalidOperation, ValueError:
        _fail("WECHAT_TIME", "occurred_raw")
    day_index = serial.numerator // serial.denominator
    base = _excel_base_date(day_index, date_system)
    day_fraction = serial - day_index
    seconds_fraction = day_fraction * 86400
    whole_seconds = seconds_fraction.numerator // seconds_fraction.denominator
    remainder = seconds_fraction - whole_seconds
    distance = min(remainder, 1 - remainder)
    if distance >= _TIME_TOLERANCE:
        return None, False, True
    rounded_up = remainder > Fraction(1, 2)
    final_seconds = whole_seconds + (1 if rounded_up else 0)
    try:
        moment = datetime(base.year, base.month, base.day) + timedelta(seconds=final_seconds)
    except OverflowError:
        _fail("WECHAT_TIME", "occurred_raw")
    timestamp = (
        f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
        f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}"
    )
    return timestamp, remainder != 0, False


# ---------------------------------------------------------------------------
# Template layout and records
# ---------------------------------------------------------------------------


def _raw_cells(cells: dict[int, _Cell]) -> list[Any]:
    raw: list[Any] = []
    for col in range(1, _COLUMN_COUNT + 1):
        cell = cells.get(col)
        if cell is None:
            raw.append(None)
        else:
            raw.append({"type": cell.ctype, "value": cell.value, "style": cell.style})
    return raw


def _is_header_row(row: _ParsedRow) -> bool:
    if set(row.cells) != set(range(1, _COLUMN_COUNT + 1)):
        return False
    return all(
        row.cells[col].ctype in _STRING_CELL_TYPES and row.cells[col].value == label
        for col, label in enumerate(_HEADER, start=1)
    )


def _read_string_cell(
    cells: dict[int, _Cell],
    col: int,
    flags: set[str],
    missing_flag: str,
    field: str,
) -> str:
    cell = cells.get(col)
    if cell is None:
        flags.add(missing_flag)
        return ""
    if cell.ctype not in _STRING_CELL_TYPES:
        _fail("WECHAT_CELL", field)
    if cell.value == "":
        flags.add(missing_flag)
    return cell.value


def _build_record(
    row: _ParsedRow,
    record_no: int,
    sheet_name: str,
    date_system: str,
    formats: list[_StyleFormat],
) -> _BuiltRecord:
    cells = row.cells
    flags: set[str] = set()
    if row.hidden:
        flags.add("row_hidden")

    record: dict[str, str] = {
        "record_no": str(record_no),
        "sheet": sheet_name,
        "sheet_row": str(row.number),
    }

    time_cell = cells.get(1)
    occurred_at: str | None = None
    precision = "unknown"
    if time_cell is not None:
        if time_cell.ctype != "n":
            _fail("WECHAT_CELL", "occurred_raw")
        if formats[time_cell.style].kind != "datetime_seconds":
            _fail("WECHAT_STYLES", "occurred_raw")
    occurred_raw = time_cell.value if time_cell is not None else ""
    if time_cell is None or occurred_raw == "":
        flags.add("missing_occurred_at")
    else:
        occurred_at, rounded, anomaly = _parse_excel_time(occurred_raw, date_system)
        if anomaly:
            flags.add("time_precision_anomaly")
        else:
            precision = "second"
            if rounded:
                flags.add("time_seconds_normalized")
    record["occurred_raw"] = occurred_raw
    if occurred_at is not None:
        record["occurred_at"] = occurred_at
    record["time_precision"] = precision
    record["timezone"] = _TIMEZONE

    record["kind_raw"] = _read_string_cell(cells, 2, flags, "missing_kind", "kind_raw")
    record["counterparty_raw"] = _read_string_cell(
        cells, 3, flags, "missing_counterparty", "counterparty_raw"
    )
    record["item_raw"] = _read_string_cell(cells, 4, flags, "missing_item", "item_raw")
    direction_raw = _read_string_cell(cells, 5, flags, "missing_direction", "direction_raw")
    record["direction_raw"] = direction_raw
    if direction_raw == "收入":
        direction = "in"
    elif direction_raw == "支出":
        direction = "out"
    elif direction_raw == "/":
        direction = "neutral"
    else:
        direction = "unknown"
        if direction_raw != "":
            flags.add("direction_unrecognized")
    record["direction"] = direction

    amount_cents: int | None = None
    amount_cell = cells.get(6)
    if amount_cell is not None:
        if amount_cell.ctype != "n":
            _fail("WECHAT_CELL", "amount_raw")
        if formats[amount_cell.style].kind != "decimal_2":
            _fail("WECHAT_STYLES", "amount_raw")
    amount_raw = amount_cell.value if amount_cell is not None else ""
    if amount_cell is None or amount_raw == "":
        flags.add("missing_amount")
    else:
        amount_cents = _parse_money_cents(amount_raw, "WECHAT_AMOUNT", "amount_raw")
        record["amount"] = _format_cents(amount_cents)
    record["amount_raw"] = amount_raw
    record["currency"] = _CURRENCY

    record["method_raw"] = _read_string_cell(cells, 7, flags, "missing_method", "method_raw")
    record["status_raw"] = _read_string_cell(cells, 8, flags, "missing_status", "status_raw")

    transaction_id_raw = _read_string_cell(
        cells, 9, flags, "missing_transaction_id", "transaction_id_raw"
    )
    record["transaction_id_raw"] = transaction_id_raw
    if transaction_id_raw != "":
        record["transaction_id"] = transaction_id_raw

    order_cell = cells.get(10)
    order_id: str | None = None
    if order_cell is None:
        order_raw = ""
        flags.add("missing_order_id")
    elif order_cell.ctype in _STRING_CELL_TYPES:
        order_raw = order_cell.value
        if order_raw == "":
            flags.add("missing_order_id")
        elif len(order_raw) == 1 and not order_raw.isdigit():
            flags.add("order_id_placeholder")
        else:
            order_id = order_raw
    elif order_cell.ctype == "n":
        order_raw = order_cell.value
        if order_raw == "":
            flags.add("missing_order_id")
        else:
            flags.add("order_id_numeric_unreliable")
    else:
        _fail("WECHAT_CELL", "order_id_raw")
    record["order_id_raw"] = order_raw
    if order_id is not None:
        record["order_id"] = order_id

    record["memo_raw"] = _read_string_cell(cells, 11, flags, "missing_memo", "memo_raw")
    record["raw_cells_json"] = canonical(_raw_cells(cells))
    record["flags_json"] = canonical(sorted(flags))
    return _BuiltRecord(record, direction, amount_cents, frozenset(flags))


def _extract_controls(
    preamble_rows: list[_ParsedRow],
) -> tuple[list[str], dict[str, _ControlLine], list[Any]]:
    lines: list[str] = []
    raw_rows: list[Any] = []
    found: dict[str, _ControlLine] = {}
    for row in preamble_rows:
        for col, cell in row.cells.items():
            if cell.ctype not in _STRING_CELL_TYPES:
                _fail("WECHAT_PREAMBLE", "preamble")
            if col != 1 and cell.value != "":
                _fail("WECHAT_PREAMBLE", "preamble")
        cell_a = row.cells.get(1)
        text = cell_a.value if cell_a is not None else ""
        lines.append(text)
        raw_rows.append(_raw_cells(row.cells))
        match = _RECORD_COUNT_RE.fullmatch(text)
        if match is not None:
            if "record_count" in found:
                _fail("WECHAT_CONTROLS", "controls")
            found["record_count"] = _ControlLine(row.number, text, int(match.group(1)), None)
            continue
        match = _CATEGORY_CONTROL_RE.fullmatch(text)
        if match is not None:
            key = _CONTROL_KEYS[match.group(1)]
            if key in found:
                _fail("WECHAT_CONTROLS", "controls")
            amount_cents = _parse_money_cents(match.group(3), "WECHAT_CONTROLS", "controls")
            found[key] = _ControlLine(row.number, text, int(match.group(2)), amount_cents)
    if not lines or lines[0] != _TITLE:
        _fail("WECHAT_PREAMBLE", "preamble")
    if set(found) != {"record_count", "income", "expense", "neutral"}:
        _fail("WECHAT_CONTROLS", "controls")
    return lines, found, raw_rows


def _build_controls(
    controls: dict[str, _ControlLine],
    built: list[_BuiltRecord],
) -> tuple[dict[str, Any], bool]:
    counts = {"in": 0, "out": 0, "neutral": 0}
    sums = {"in": 0, "out": 0, "neutral": 0}
    missing_amount = {"in": False, "out": False, "neutral": False}
    unknown_count = 0
    for item in built:
        if item.direction in counts:
            counts[item.direction] += 1
            if item.amount_cents is None:
                missing_amount[item.direction] = True
            else:
                sums[item.direction] += item.amount_cents
        else:
            unknown_count += 1

    total = controls["record_count"]
    if total.count != len(built):
        _fail("WECHAT_CONTROLS", "controls")
    result: dict[str, Any] = {
        "record_count": {
            "line_row": total.row,
            "raw": total.raw,
            "stated_count": str(total.count),
            "observed_count": str(len(built)),
            "status": "matched",
        }
    }
    direction_for = {"income": "in", "expense": "out", "neutral": "neutral"}
    all_matched = True
    for key, direction in direction_for.items():
        control = controls[key]
        if control.amount_cents is None:
            _fail("WECHAT_CONTROLS", "controls")
        if unknown_count == 0:
            if counts[direction] != control.count:
                _fail("WECHAT_CONTROLS", "controls")
            count_matched = True
        else:
            if counts[direction] > control.count:
                _fail("WECHAT_CONTROLS", "controls")
            count_matched = False
        amount_complete = unknown_count == 0 and not missing_amount[direction]
        if amount_complete:
            if sums[direction] != control.amount_cents:
                _fail("WECHAT_CONTROLS", "controls")
            amount_matched = True
        else:
            amount_matched = False
        matched = count_matched and amount_matched
        all_matched = all_matched and matched
        result[key] = {
            "line_row": control.row,
            "raw": control.raw,
            "stated_count": str(control.count),
            "observed_count": str(counts[direction]),
            "stated_amount": _format_cents(control.amount_cents),
            "observed_amount": (_format_cents(sums[direction]) if amount_complete else None),
            "status": "matched" if matched else "unverifiable",
        }
    return result, all_matched


# ---------------------------------------------------------------------------
# Package assembly and public entry point
# ---------------------------------------------------------------------------


def _parse_package(pkg: _Package) -> tuple[dict[str, Any], list[dict[str, str]]]:
    _parse_content_types(pkg)

    package_rels = _parse_relationships(pkg, "_rels/.rels")
    package_targets: set[str] = set()
    workbook_part: str | None = None
    package_types_seen: set[str] = set()
    for rel in package_rels:
        if rel.rel_type not in _PKG_REL_TYPES or rel.rel_type in package_types_seen:
            _fail("WECHAT_UNSUPPORTED", "relationships")
        package_types_seen.add(rel.rel_type)
        resolved = _resolve_target("", rel.target)
        if not pkg.has_part(resolved):
            _fail("WECHAT_PART", "parts")
        package_targets.add(resolved)
        if rel.rel_type == "officeDocument":
            workbook_part = resolved
    if workbook_part is None:
        _fail("WECHAT_PACKAGE", "workbook")

    workbook_rels_part = _rels_part_for(workbook_part)
    if not pkg.has_part(workbook_rels_part):
        _fail("WECHAT_PART", "parts")
    workbook_rels = _parse_relationships(pkg, workbook_rels_part)
    workbook_by_type: dict[str, list[tuple[str, str]]] = {
        rel_type: [] for rel_type in _WB_REL_TYPES
    }
    for rel in workbook_rels:
        if rel.rel_type not in _WB_REL_TYPES:
            _fail("WECHAT_UNSUPPORTED", "relationships")
        resolved = _resolve_target(workbook_part, rel.target)
        if not pkg.has_part(resolved):
            _fail("WECHAT_PART", "parts")
        workbook_by_type[rel.rel_type].append((rel.rid, resolved))
    for rel_type in ("worksheet", "styles", "sharedStrings"):
        if len(workbook_by_type[rel_type]) != 1:
            _fail("WECHAT_RELATIONSHIP", "relationships")
    if len(workbook_by_type["theme"]) > 1:
        _fail("WECHAT_UNSUPPORTED", "relationships")

    allowed_parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        workbook_part,
        workbook_rels_part,
        *package_targets,
    }
    for pairs in workbook_by_type.values():
        allowed_parts.update(target for _rid, target in pairs)
    if pkg.names() - allowed_parts:
        _fail("WECHAT_UNSUPPORTED", "parts")

    sheet_name, sheet_rel_id, date_system = _parse_workbook(pkg, workbook_part)
    sheet_rels = {rid: target for rid, target in workbook_by_type["worksheet"]}
    if sheet_rel_id not in sheet_rels:
        _fail("WECHAT_RELATIONSHIP", "relationships")
    sheet_part = sheet_rels[sheet_rel_id]
    styles_part = workbook_by_type["styles"][0][1]
    shared_part = workbook_by_type["sharedStrings"][0][1]

    formats, styles_meta = _parse_styles(pkg, styles_part)
    shared_strings = _parse_shared_strings(pkg, shared_part)
    parsed_rows, merged_ranges, dimension_ref = _parse_sheet(
        pkg, sheet_part, shared_strings, len(formats)
    )

    rows_by_number: dict[int, _ParsedRow] = {row.number: row for row in parsed_rows}
    header_matches = [row for row in parsed_rows if _is_header_row(row)]
    if len(header_matches) != 1:
        _fail("WECHAT_HEADER", "header")
    header_row = header_matches[0]
    header_number = header_row.number
    if header_number < 2:
        _fail("WECHAT_PREAMBLE", "preamble")

    last_row = parsed_rows[-1].number if parsed_rows else header_number
    if last_row < header_number:
        _fail("WECHAT_LAYOUT", "rows")
    if dimension_ref is not None:
        match = _DIMENSION_RE.fullmatch(dimension_ref)
        if match is None or int(match.group(4) or "0") != last_row:
            _fail("WECHAT_LAYOUT", "dimension")

    for merged in merged_ranges:
        if merged.end_row >= header_number:
            _fail("WECHAT_LAYOUT", "merged_cells")

    data_rows = [row for row in parsed_rows if row.number > header_number]
    expected_row = header_number + 1
    for row in data_rows:
        if row.number != expected_row or not row.cells:
            _fail("WECHAT_LAYOUT", "rows")
        expected_row += 1

    preamble_rows: list[_ParsedRow] = []
    for row_number in range(1, header_number):
        existing = rows_by_number.get(row_number)
        if existing is None:
            existing = _ParsedRow(row_number, False, {})
        preamble_rows.append(existing)
    preamble_lines, control_lines, preamble_cells = _extract_controls(preamble_rows)

    built_records: list[_BuiltRecord] = []
    for index, row in enumerate(data_rows, start=1):
        built_records.append(_build_record(row, index, sheet_name, date_system, formats))
    records = [item.record for item in built_records]
    controls_meta, controls_all_matched = _build_controls(control_lines, built_records)

    row_layout: list[dict[str, Any]] = []
    hidden_rows: list[int] = []
    for row_number in range(1, last_row + 1):
        layout_row = rows_by_number.get(row_number)
        hidden = bool(layout_row is not None and layout_row.hidden)
        if hidden:
            hidden_rows.append(row_number)
        if row_number < header_number:
            has_content = layout_row is not None and any(
                cell.value != "" for cell in layout_row.cells.values()
            )
            kind = "preamble" if has_content else "blank"
        elif row_number == header_number:
            kind = "header"
        else:
            kind = "record"
        row_layout.append({"sheet_row": row_number, "kind": kind, "hidden": hidden})

    meta_flags: set[str] = set()
    for item in built_records:
        meta_flags.update(item.flags)
    if not controls_all_matched:
        meta_flags.add("control_unverifiable")

    meta: dict[str, Any] = {
        "source": _SOURCE,
        "variant": _VARIANT,
        "encoding": _ENCODING,
        "container": "OOXML",
        "date_system": date_system,
        "sheet": sheet_name,
        "sheet_count": 1,
        "sheet_state": "visible",
        "header": list(_HEADER),
        "header_row": header_number,
        "header_cells": _raw_cells(header_row.cells),
        "preamble": preamble_lines,
        "preamble_cells": preamble_cells,
        "footer": [],
        "controls": controls_meta,
        "record_count": len(records),
        "last_sheet_row": last_row,
        "row_layout": row_layout,
        "hidden_rows": hidden_rows,
        "merged_cells": [item.ref for item in merged_ranges],
        "shared_strings_count": len(shared_strings),
        "styles": styles_meta,
        "currency": _CURRENCY,
        "currency_basis": "confirmed_profile",
        "timezone": _TIMEZONE,
        "timezone_basis": "confirmed_profile",
        "flags": sorted(meta_flags),
    }
    return meta, records


def parse_wechat(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Parse one confirmed WeChat Pay OOXML workbook from bytes.

    Returns metadata and records in original worksheet order.  Unsupported
    layouts, unsafe XML/ZIP features, formulas, external relationships and
    malformed values raise ``Problem(..., 3)`` without echoing input data.
    """
    try:
        pkg = _Package(data)
        try:
            return _parse_package(pkg)
        finally:
            pkg.close()
    except Problem:
        raise
    except Exception:
        raise Problem("WECHAT_PARSE", 3) from None
