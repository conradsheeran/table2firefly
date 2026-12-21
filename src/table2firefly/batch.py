"""Reproducible evidence batches.

A batch is rebuilt deterministically from the original input files: scan the
exact user-specified scope (read-only), parse each file through ``sources.parse``,
normalise into the fixed evidence columns, sort into a canonical order, attach
short refs and publish ``evidence/records.csv`` plus ``evidence/manifest.json``.
``rebuild_batch`` reconstructs everything from the originals and compares it to
the stored batch and the user-held batch digest.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import (
    EVIDENCE_SCHEMA,
    MANIFEST_SCHEMA,
    RECORD_COLUMN_SET,
    RECORD_COLUMNS,
    TARGET_TIMEZONE,
    Problem,
    canonical,
    digest,
    load_json,
)
from .storage import ScannedFile, read_file_bytes, scan_input

PARSER_VERSION = "1"
BATCH_MODE = "convert"

MAX_INPUT_FILES = 1000
MAX_INPUT_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_INPUT_BYTES = 256 * 1024 * 1024
MAX_RECORDS = 1_000_000
MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_RECORDS_CSV_BYTES = 512 * 1024 * 1024

SOURCE_ENUM: frozenset[str] = frozenset({"icbc_cny", "icbc_fx", "ccb", "alipay", "wechat"})
REQUIRED_META_KEYS: tuple[str, ...] = (
    "source",
    "variant",
    "encoding",
    "header",
    "header_row",
    "preamble",
    "footer",
    "controls",
)
PRECISION_VALUES: frozenset[str] = frozenset({"day", "minute", "second", "subsecond", "unknown"})
PRECISION_RANK: dict[str, int] = {"day": 0, "minute": 1, "second": 2, "subsecond": 3, "unknown": 4}
DIRECTION_VALUES: frozenset[str] = frozenset({"", "in", "out", "neutral", "unknown"})

RECORD_ID_PREFIX = "t2frec1_"
_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}:\d{2}))?$")

ParserFn = Callable[[bytes], tuple[dict[str, Any], list[dict[str, str]]]]


@dataclass(frozen=True)
class BatchBuild:
    batch_id: str
    rows: list[dict[str, str]]
    manifest: dict[str, Any]
    records_csv: bytes
    manifest_bytes: bytes
    file_count: int
    total_bytes: int


def _default_parse(data: bytes) -> tuple[dict[str, Any], list[dict[str, str]]]:
    from . import sources

    return sources.parse(data)


def record_id_for(file_id: str, sheet: str, record_no: str) -> str:
    return RECORD_ID_PREFIX + digest(["t2f-record/1", file_id, sheet, record_no])


def _reject_nul_and_surrogates(value: str, field: str) -> None:
    if "\x00" in value:
        raise Problem("invalid_record_text", 3, field=field)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Problem("invalid_record_text", 3, field=field) from None


def _check_time_shape(value: str, field: str) -> bool:
    """Validate ``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM:SS``; return True if timed."""
    match = _TIME_RE.match(value)
    if match is None:
        raise Problem("invalid_timestamp", 3, field=field)
    day_text, time_text = match.group(1), match.group(2)
    try:
        date.fromisoformat(day_text)
        if time_text is not None:
            time.fromisoformat(time_text)
    except ValueError:
        raise Problem("invalid_timestamp", 3, field=field) from None
    return time_text is not None


def _normalize_time_value(value: str, tz_name: str, field: str) -> tuple[str, str, bool]:
    """Validate and project a local time value to the target timezone.

    Returns ``(normalized_value, derived_or_empty_precision, projected)``.
    Date-only values stay date-only (they represent a day interval, never an
    implicit midnight).
    """
    if value == "":
        return "", "", False
    has_time = _check_time_shape(value, field)
    if tz_name == TARGET_TIMEZONE:
        return value, ("second" if has_time else "day"), False
    if not has_time:
        # A date-only day interval cannot be projected without guessing a clock
        # time; keep the calendar date as given.
        return value, "day", False
    try:
        source_zone = ZoneInfo(tz_name)
        target_zone = ZoneInfo(TARGET_TIMEZONE)
    except ZoneInfoNotFoundError, ValueError:
        raise Problem("invalid_timezone", 3, field="timezone") from None
    parsed = datetime.fromisoformat(value)
    projected = parsed.replace(tzinfo=source_zone).astimezone(target_zone)
    return projected.strftime("%Y-%m-%dT%H:%M:%S"), "second", True


def _normalize_precision(provided: str, derived: str, *, allow_empty: bool, field: str) -> str:
    if provided != "":
        if provided not in PRECISION_VALUES:
            raise Problem("invalid_precision", 3, field=field)
        return provided
    if derived != "":
        return derived
    if allow_empty:
        return ""
    return "unknown"


def _load_raw_cells(text: str) -> str:
    try:
        obj = load_json(text)
    except ValueError:
        raise Problem("invalid_raw_cells", 3, field="raw_cells_json") from None
    if not isinstance(obj, list):
        raise Problem("invalid_raw_cells", 3, field="raw_cells_json")
    try:
        return canonical(obj)
    except ValueError:
        raise Problem("invalid_raw_cells", 3, field="raw_cells_json") from None


def _load_flags(text: str) -> set[str]:
    try:
        obj = load_json(text)
    except ValueError:
        raise Problem("invalid_flags", 3, field="flags_json") from None
    if not isinstance(obj, list) or not all(isinstance(item, str) for item in obj):
        raise Problem("invalid_flags", 3, field="flags_json")
    for item in obj:
        _reject_nul_and_surrogates(item, "flags_json")
    return set(obj)


def _normalize_record(
    raw: dict[str, Any],
    meta: dict[str, Any],
    *,
    file_id: str,
    source_file: str,
    order_in_file: int,
) -> dict[str, str]:
    del order_in_file  # record_no is provided by the source module
    for key in raw:
        if key not in RECORD_COLUMN_SET:
            raise Problem("invalid_record_field", 3, field="record")
    row: dict[str, str] = {}
    for column in RECORD_COLUMNS:
        value = raw.get(column, "")
        if not isinstance(value, str):
            raise Problem("invalid_record_field", 3, field=column)
        _reject_nul_and_surrogates(value, column)
        row[column] = value

    if row["record_no"] == "":
        raise Problem("missing_record_no", 3, field="record_no")
    if row["sheet"] == "" and meta.get("source") == "wechat":
        raise Problem("missing_sheet", 3, field="sheet")

    row["source"] = meta["source"]
    row["variant"] = meta["variant"]
    row["source_file"] = source_file
    row["file_id"] = file_id
    row["record_id"] = record_id_for(file_id, row["sheet"], row["record_no"])
    row["ref"] = ""

    if row["direction"] not in DIRECTION_VALUES:
        raise Problem("invalid_direction", 3, field="direction")

    tz_name = row["timezone"] if row["timezone"] != "" else TARGET_TIMEZONE
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError, ValueError:
        raise Problem("invalid_timezone", 3, field="timezone") from None

    occurred_at, occurred_derived, occurred_projected = _normalize_time_value(
        row["occurred_at"], tz_name, "occurred_at"
    )
    booked_at, booked_derived, booked_projected = _normalize_time_value(
        row["booked_at"], tz_name, "booked_at"
    )
    row["occurred_at"] = occurred_at
    row["booked_at"] = booked_at
    row["time_precision"] = _normalize_precision(
        row["time_precision"],
        occurred_derived,
        allow_empty=False,
        field="time_precision",
    )
    if occurred_at == "":
        row["time_precision"] = "unknown"
    row["book_precision"] = _normalize_precision(
        row["book_precision"],
        booked_derived,
        allow_empty=True,
        field="book_precision",
    )
    if booked_at == "":
        row["book_precision"] = ""
    row["timezone"] = TARGET_TIMEZONE if (occurred_projected or booked_projected) else tz_name

    raw_cells_text = row["raw_cells_json"] if row["raw_cells_json"] != "" else "[]"
    row["raw_cells_json"] = _load_raw_cells(raw_cells_text)

    flags_text = row["flags_json"] if row["flags_json"] != "" else "[]"
    flags = _load_flags(flags_text)
    if occurred_at == "":
        flags.add("missing_occurred_at")
    row["flags_json"] = canonical(sorted(flags))
    return row


def sort_key(row: dict[str, str]) -> tuple[int, str, str, int, str]:
    """Canonical evidence order: local day, interval start, precision, record_id.

    Missing occurrence time sorts last and is flagged.  A date-only value uses
    its day interval lower bound for ordering only; the stored value is untouched.
    """
    occurred = row.get("occurred_at", "")
    record_id = row.get("record_id", "")
    if occurred == "":
        return (1, "", "", 0, record_id)
    precision = row.get("time_precision", "unknown")
    rank = PRECISION_RANK.get(precision, 4)
    if "T" in occurred:
        return (0, occurred[:10], occurred, rank, record_id)
    return (0, occurred, occurred + "T00:00:00", rank, record_id)


def records_csv_bytes(rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(
        buffer,
        delimiter=",",
        quotechar='"',
        doublequote=True,
        quoting=csv.QUOTE_MINIMAL,
        lineterminator="\r\n",
    )
    writer.writerow(RECORD_COLUMNS)
    for row in rows:
        writer.writerow([row[column] for column in RECORD_COLUMNS])
    return buffer.getvalue().encode("utf-8")


def parse_records_csv(data: bytes) -> list[dict[str, str]]:
    """Strictly read evidence CSV bytes (UTF-8, no BOM, fixed header/width)."""
    if data.startswith(b"\xef\xbb\xbf"):
        raise Problem("invalid_evidence_csv", 4, field="header")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("invalid_evidence_csv", 4, field="encoding") from None
    if "\x00" in text:
        raise Problem("invalid_evidence_csv", 4, field="row")
    stream = io.StringIO(text, newline="")
    try:
        reader = csv.reader(stream, delimiter=",", quotechar='"', strict=True)
        rows: list[dict[str, str]] = []
        header_seen = False
        for raw_row in reader:
            if not header_seen:
                if raw_row != list(RECORD_COLUMNS):
                    raise Problem("invalid_evidence_csv", 4, field="header")
                header_seen = True
                continue
            if len(raw_row) != len(RECORD_COLUMNS):
                raise Problem("invalid_evidence_csv", 4, field="row")
            rows.append(dict(zip(RECORD_COLUMNS, raw_row, strict=True)))
    except csv.Error:
        raise Problem("invalid_evidence_csv", 4, field="row") from None
    if not header_seen:
        raise Problem("invalid_evidence_csv", 4, field="header")
    return rows


def _validate_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, dict):
        raise Problem("parse_contract", 3, field="metadata")
    for key in REQUIRED_META_KEYS:
        if key not in meta:
            raise Problem("invalid_metadata", 3, field="metadata")
    try:
        canonical(meta)
    except ValueError:
        raise Problem("invalid_metadata", 3, field="metadata") from None
    source = meta.get("source")
    if not isinstance(source, str) or source not in SOURCE_ENUM:
        raise Problem("unknown_source", 3, field="source")
    variant = meta.get("variant")
    if not isinstance(variant, str) or variant == "" or "\x00" in variant:
        raise Problem("invalid_metadata", 3, field="variant")
    return meta


def _call_parser(parser: ParserFn, data: bytes) -> tuple[dict[str, Any], list[Any]]:
    try:
        parsed = parser(data)
    except Problem:
        raise
    except Exception:
        raise Problem("parse_failed", 3) from None
    if not isinstance(parsed, (tuple, list)) or len(parsed) != 2:
        raise Problem("parse_contract", 3, field="parse")
    meta, records = parsed
    meta = _validate_meta(meta)
    if not isinstance(records, list):
        raise Problem("parse_contract", 3, field="records")
    return meta, records


def build_batch(
    input_path: str,
    *,
    parser: ParserFn | None = None,
) -> BatchBuild:
    """Scan, parse and normalize the exact input scope into an evidence batch."""
    parse_fn: ParserFn = parser if parser is not None else _default_parse
    scanned: list[ScannedFile] = scan_input(input_path)
    if len(scanned) > MAX_INPUT_FILES:
        raise Problem("too_many_files", 3, field="input")

    seen_file_ids: set[str] = set()
    file_entries: list[dict[str, Any]] = []
    all_rows: list[dict[str, str]] = []
    total_bytes = 0

    for item in scanned:
        data = read_file_bytes(
            item.path,
            max_bytes=MAX_INPUT_FILE_BYTES,
            missing_exit=2,
            limit_exit=3,
            field="input",
        )
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_INPUT_BYTES:
            raise Problem("input_too_large", 3, field="input")
        file_id = hashlib.sha256(data).hexdigest()
        if file_id in seen_file_ids:
            raise Problem("duplicate_input_file", 7, field="input")
        seen_file_ids.add(file_id)

        meta, records = _call_parser(parse_fn, data)
        if len(records) > MAX_RECORDS or len(all_rows) + len(records) > MAX_RECORDS:
            raise Problem("too_many_records", 3, field="records")

        file_records: list[dict[str, str]] = []
        for index, raw in enumerate(records):
            if not isinstance(raw, dict):
                raise Problem("invalid_record_field", 3, field="record")
            row = _normalize_record(
                raw,
                meta,
                file_id=file_id,
                source_file=item.rel,
                order_in_file=index,
            )
            file_records.append(row)
        all_rows.extend(file_records)
        file_entries.append(
            {
                "file_id": file_id,
                "source_file": item.rel,
                "bytes": len(data),
                "source": meta["source"],
                "variant": meta["variant"],
                "record_count": len(file_records),
                "metadata": meta,
            }
        )

    seen_record_ids: set[str] = set()
    for row in all_rows:
        record_id = row["record_id"]
        if record_id in seen_record_ids:
            raise Problem("duplicate_record_id", 3, field="record_id")
        seen_record_ids.add(record_id)

    all_rows.sort(key=sort_key)
    for index, row in enumerate(all_rows):
        row["ref"] = f"r{index + 1}"

    records_csv = records_csv_bytes(all_rows)
    manifest_without_id: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "mode": BATCH_MODE,
        "timezone": TARGET_TIMEZONE,
        "parser_version": PARSER_VERSION,
        "evidence_schema": EVIDENCE_SCHEMA,
        "columns": list(RECORD_COLUMNS),
        "record_count": len(all_rows),
        "records_digest": digest(all_rows),
        "records_csv_digest": hashlib.sha256(records_csv).hexdigest(),
        "files": sorted(file_entries, key=lambda entry: entry["source_file"]),
    }
    batch_id = digest(manifest_without_id)
    manifest = dict(manifest_without_id)
    manifest["batch_id"] = batch_id
    manifest_bytes = (canonical(manifest) + "\n").encode("utf-8")
    return BatchBuild(
        batch_id=batch_id,
        rows=all_rows,
        manifest=manifest,
        records_csv=records_csv,
        manifest_bytes=manifest_bytes,
        file_count=len(file_entries),
        total_bytes=total_bytes,
    )


def _load_manifest_bytes(data: bytes) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
        obj = load_json(text)
    except UnicodeDecodeError, ValueError:
        raise Problem("invalid_manifest", 4, field="manifest") from None
    if not isinstance(obj, dict):
        raise Problem("invalid_manifest", 4, field="manifest")
    return obj


def validate_manifest(manifest: dict[str, Any]) -> None:
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise Problem("invalid_manifest", 4, field="schema")
    if manifest.get("mode") != BATCH_MODE:
        raise Problem("invalid_manifest", 4, field="mode")
    if manifest.get("timezone") != TARGET_TIMEZONE:
        raise Problem("invalid_manifest", 4, field="timezone")
    if manifest.get("parser_version") != PARSER_VERSION:
        raise Problem("invalid_manifest", 4, field="parser_version")
    if manifest.get("evidence_schema") != EVIDENCE_SCHEMA:
        raise Problem("invalid_manifest", 4, field="evidence_schema")
    if manifest.get("columns") != list(RECORD_COLUMNS):
        raise Problem("invalid_manifest", 4, field="columns")
    record_count = manifest.get("record_count")
    if not isinstance(record_count, int) or isinstance(record_count, bool) or record_count < 0:
        raise Problem("invalid_manifest", 4, field="record_count")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise Problem("invalid_manifest", 4, field="files")
    file_total = 0
    seen_files: set[str] = set()
    seen_ids: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise Problem("invalid_manifest", 4, field="files")
        file_id = entry.get("file_id")
        source_file = entry.get("source_file")
        count = entry.get("record_count")
        if not isinstance(file_id, str) or len(file_id) != 64 or file_id in seen_ids:
            raise Problem("invalid_manifest", 4, field="files")
        if (
            not isinstance(source_file, str)
            or source_file == ""
            or source_file in seen_files
            or "\\" in source_file
            or source_file.startswith("/")
            or ".." in source_file.split("/")
        ):
            raise Problem("invalid_manifest", 4, field="files")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise Problem("invalid_manifest", 4, field="files")
        for required in ("bytes", "source", "variant", "metadata"):
            if required not in entry:
                raise Problem("invalid_manifest", 4, field="files")
        if not isinstance(entry["metadata"], dict):
            raise Problem("invalid_manifest", 4, field="files")
        seen_ids.add(file_id)
        seen_files.add(source_file)
        file_total += count
    if file_total != record_count:
        raise Problem("invalid_manifest", 4, field="record_count")
    batch_id = manifest.get("batch_id")
    if not isinstance(batch_id, str) or len(batch_id) != 64:
        raise Problem("invalid_manifest", 4, field="batch_id")
    without_id = {key: value for key, value in manifest.items() if key != "batch_id"}
    try:
        expected = digest(without_id)
    except ValueError:
        raise Problem("invalid_manifest", 4, field="manifest") from None
    if expected != batch_id:
        raise Problem("manifest_digest_mismatch", 4, field="batch_id")


def validate_rows(rows: list[dict[str, str]], manifest: dict[str, Any], records_csv: bytes) -> None:
    if len(rows) != manifest.get("record_count"):
        raise Problem("evidence_mismatch", 4, field="record_count")
    if hashlib.sha256(records_csv).hexdigest() != manifest.get("records_csv_digest"):
        raise Problem("evidence_mismatch", 4, field="records_csv_digest")
    if digest(rows) != manifest.get("records_digest"):
        raise Problem("evidence_mismatch", 4, field="records_digest")
    seen: set[str] = set()
    previous_key: tuple[int, str, str, int, str] | None = None
    for index, row in enumerate(rows):
        expected_ref = f"r{index + 1}"
        if row.get("ref") != expected_ref:
            raise Problem("evidence_mismatch", 4, field="ref")
        record_id = row.get("record_id", "")
        if record_id == "" or record_id in seen:
            raise Problem("evidence_mismatch", 4, field="record_id")
        seen.add(record_id)
        key = sort_key(row)
        if previous_key is not None and key < previous_key:
            raise Problem("evidence_mismatch", 4, field="order")
        previous_key = key


def _evidence_paths(batch_dir: str) -> tuple[str, str]:
    import os

    root = os.path.join(batch_dir, "evidence")
    return os.path.join(root, "records.csv"), os.path.join(root, "manifest.json")


def load_batch(batch_dir: str) -> BatchBuild:
    """Load a stored evidence batch and verify its internal digests."""
    manifest_path = _evidence_paths(batch_dir)[1]
    records_path = _evidence_paths(batch_dir)[0]
    manifest_bytes = read_file_bytes(
        manifest_path,
        max_bytes=MAX_MANIFEST_BYTES,
        missing_exit=4,
        limit_exit=4,
        field="manifest",
    )
    records_csv = read_file_bytes(
        records_path,
        max_bytes=MAX_RECORDS_CSV_BYTES,
        missing_exit=4,
        limit_exit=4,
        field="records",
    )
    manifest = _load_manifest_bytes(manifest_bytes)
    validate_manifest(manifest)
    rows = parse_records_csv(records_csv)
    validate_rows(rows, manifest, records_csv)
    files = manifest["files"]
    total_bytes = sum(entry["bytes"] for entry in files if isinstance(entry.get("bytes"), int))
    batch_id = manifest["batch_id"]
    assert isinstance(batch_id, str)
    return BatchBuild(
        batch_id=batch_id,
        rows=rows,
        manifest=manifest,
        records_csv=records_csv,
        manifest_bytes=manifest_bytes,
        file_count=len(files),
        total_bytes=total_bytes,
    )


def rebuild_batch(
    input_path: str,
    batch_dir: str,
    expect_batch_id: str,
    *,
    parser: ParserFn | None = None,
) -> BatchBuild:
    """Rebuild evidence from originals and compare with batch dir and receipt."""
    rebuilt = build_batch(input_path, parser=parser)
    if rebuilt.batch_id != expect_batch_id:
        raise Problem("batch_digest_mismatch", 4, field="expect_batch")
    stored = load_batch(batch_dir)
    if stored.batch_id != expect_batch_id:
        raise Problem("batch_digest_mismatch", 4, field="batch_id")
    if stored.manifest != rebuilt.manifest:
        raise Problem("evidence_mismatch", 4, field="manifest")
    if stored.records_csv != rebuilt.records_csv:
        raise Problem("evidence_mismatch", 4, field="records")
    return rebuilt


def evidence_files(build: BatchBuild) -> dict[str, bytes]:
    return {"records.csv": build.records_csv, "manifest.json": build.manifest_bytes}
