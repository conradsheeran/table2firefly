"""Command line interface for table2firefly.

Commands:
  convert       build evidence from an exact read-only input scope
  view          safe paged projection of evidence, explicit refs or uncovered refs
  validate      rebuild, resolve decisions and verify Firefly representability
  export        re-validate, check --expect-revision and publish official files
  ledger-digest print the strict-JSON ledger digest for a decision shard header

Every invocation writes exactly one machine JSON object to stdout.  Diagnostic
messages contain only fixed codes, program-generated short refs/ordinals and
fixed field names: never raw input values, file names, paths or tracebacks.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NoReturn

from . import __version__, storage
from . import batch as batch_mod
from .batch import BatchBuild, build_batch, load_batch, rebuild_batch
from .models import (
    CHECKSUMS_SCHEMA,
    CLI_SCHEMA,
    DECISION_HEADER_KEYS,
    DECISIONS_SCHEMA,
    RECORD_COLUMN_SET,
    RECORD_COLUMNS,
    RESOLVED_DECISION_COLUMNS,
    REVIEW_SCHEMA,
    TARGET_TIMEZONE,
    VALID_ACTIONS,
    Problem,
    canonical,
    digest,
    load_json,
)

MAX_LEDGER_BYTES = 16 * 1024 * 1024
MAX_DECISION_FILE_BYTES = 32 * 1024 * 1024
MAX_DECISION_TOTAL_BYTES = 128 * 1024 * 1024
MAX_DECISION_SHARDS = 1000
DEFAULT_VIEW_LIMIT = 100
MAX_VIEW_LIMIT = 1000
EXPORT_CONTRACT = "t2f-export/1"
REVISION_SCHEMA = "t2f-revision/1"

_REF_RE = re.compile(r"^r[1-9][0-9]*$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REF_RE = re.compile(r"^(?:r|tx|d)[1-9][0-9]{0,5}$")
_V2_SAFE_REF_RE = re.compile(r"^(?:r|tx|d|e|ev)[1-9][0-9]{0,5}$")
_SAFE_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){0,3}$")
_FILTER_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_MAX_SAFE_REF_LEN = 8
_MAX_SAFE_FIELD_LEN = 64

# Default view never includes source file names, account numbers, raw cells or
# free text.  record_id is always included so decisions can reference checks.
_VIEW_SAFE_FIELDS: tuple[str, ...] = (
    "ref",
    "record_id",
    "source",
    "variant",
    "occurred_at",
    "time_precision",
    "timezone",
    "booked_at",
    "book_precision",
    "amount",
    "currency",
    "actual_amount",
    "actual_currency",
    "direction",
    "foreign_amount",
    "foreign_currency",
    "direction_raw",
    "status_raw",
    "counterparty_raw",
    "item_raw",
    "method_raw",
)

_HINTS: dict[str, str] = {
    "invalid_arguments": "check the command line options and rerun",
    "invalid_date_range": "use --from-date not later than --to-date",
    "path_not_found": "check the supplied path and rerun",
    "input_not_found": "check the input path and rerun",
    "unsafe_path": "use real files and directories, not links or junctions",
    "unsafe_input": "use regular files only",
    "path_overlap": "choose disjoint input, batch and output paths",
    "input_too_large": "reduce the input size or split the batch",
    "too_many_files": "reduce the number of input files",
    "too_many_records": "reduce the number of records",
    "duplicate_input_file": "select each distinct source file once",
    "no_input_files": "provide a directory containing source files or a single file",
    "unrecognized_statement": "check the input or add a supported source layout",
    "parse_failed": "check the input and supported template",
    "parse_contract": "fix the source adapter output shape",
    "invalid_metadata": "fix the source adapter metadata",
    "unknown_source": "use a supported source identifier",
    "invalid_record_field": "fix the source adapter record fields",
    "invalid_record_text": "fix the source adapter record text",
    "missing_record_no": "provide a record number from the source adapter",
    "missing_sheet": "provide the worksheet name from the source adapter",
    "invalid_timestamp": "fix the normalized timestamp from the source adapter",
    "invalid_precision": "use a supported time precision",
    "invalid_direction": "use in, out, neutral or unknown",
    "invalid_timezone": "use the confirmed source timezone",
    "invalid_raw_cells": "provide a JSON array of raw cells",
    "invalid_flags": "provide a JSON array of flag strings",
    "duplicate_record_id": "fix duplicate source positions",
    "read_failed": "check file permissions and rerun",
    "path_unreadable": "check file permissions and rerun",
    "write_failed": "free disk space or fix permissions and rerun",
    "output_conflict": "choose a new output path; existing differing output is never overwritten",
    "batch_digest_mismatch": "use the batch id from the original convert receipt",
    "evidence_mismatch": "restore the original input and batch evidence",
    "manifest_digest_mismatch": "restore the original manifest or rebuild the batch",
    "invalid_manifest": "restore the original manifest or rebuild the batch",
    "invalid_evidence_csv": "restore the original records.csv or rebuild the batch",
    "invalid_ledger": "fix the ledger snapshot JSON",
    "ledger_too_large": "use a smaller ledger snapshot",
    "no_decision_shards": "add at least one .jsonl decision shard",
    "invalid_decision_encoding": "encode decision shards as UTF-8 JSONL",
    "invalid_decision_json": "fix the JSON syntax on the reported shard line",
    "invalid_decision_header": "use the four required header keys exactly",
    "unsupported_decision_schema": "use schema t2f-decisions/1",
    "decision_batch_mismatch": "bind the shard header to the current batch id",
    "decision_ledger_mismatch": "bind the shard header to the current ledger digest",
    "decision_rules_mismatch": "use the same rules_ref in every shard header of the batch",
    "invalid_decision_line": "write one JSON object per line",
    "draft_not_exportable": (
        "run validate without --draft to publish a review and obtain a revision id"
    ),
    "uncovered_record": "claim this record in a decision or keep the batch out of export",
    "pending_decisions": "resolve pending records before exporting",
    "invalid_decision_action": "use import, existing, exclude or pending",
    "decision_action_conflict": "use one action per decision id",
    "evidence_mutated": "keep evidence columns unchanged in the resolver output",
    "resolve_contract": "fix the decision resolver output shape",
    "resolution_coverage": "return every evidence record exactly once",
    "import_count_mismatch": "return exactly one transaction per import decision",
    "render_contract": "fix the Firefly projection output shape",
    "revision_mismatch": "use the revision id returned by validate for the same inputs",
    "invalid_header": "use the exact t2f-decisions/2 shard header keys and types",
    "unsupported_decisions_schema": "use schema t2f-decisions/2 with --v2",
    "ledger_digest_mismatch": "bind the shard header to the current ledger digest",
    "batch_id_mismatch": "bind the shard header to the current batch id",
    "decision_header_mismatch": "use the same header values in every v2 shard",
    "rules_digest_mismatch": "bind --rules content to the rules_digest in the header",
    "plan_contract": "fix the v2 planning output shape",
    "fact_unconfirmed": "confirm the missing factual basis before exporting",
    "account_unmapped": "map the account in the ledger snapshot before exporting",
    "unsupported_expression": "use an exportable representation or keep it deferred",
    "readback_frozen": "resolve the frozen readback before retrying export",
    "deferred_event": "resolve or defer this event explicitly with --partial",
    "history_invalid": "use a valid history mode, timestamp, receipt or readback",
    "history_readback_invalid": "provide a strict t2f-readback/1 JSON object",
    "history_uninitialized": "initialize the history store with history-init",
    "history_already_initialized": "use the existing history store or a new path",
    "history_tampered": "restore the immutable history store from a trusted copy",
    "history_digest_mismatch": "use the current history digest for this operation",
    "history_baseline_mismatch": "bind expect-history to the current history head",
    "history_replay_conflict": "reuse the original batch, revision and content on replay",
    "history_item_invalid": "fix the planned history issue item shape",
    "history_identity_invalid": "derive external ids from the ledger namespace and anchor",
    "history_identity_conflict": "resolve conflicting identity or anchor reuse",
    "history_record_overlap": "do not issue overlapping record sets twice",
    "history_item_active": "record the existing transaction status instead of reissuing",
    "history_item_frozen": "resolve the readback freeze before exporting again",
    "history_retry_not_confirmed": "obtain a readback before retrying an issued item",
    "history_unknown_external_id": "reference an external id recorded in history",
    "internal_error": "report an unexpected internal failure without sensitive data",
}
_GENERIC_HINT = "fix the reported issue and rerun"


class _LocatedProblem(Problem):
    """CLI-located problem: shard ordinal and 1-based line (never a file name)."""

    def __init__(
        self,
        code: str,
        exit_code: int,
        *,
        ref: str = "",
        field: str = "",
        shard: int = 0,
        line: int = 0,
    ) -> None:
        super().__init__(code, exit_code, ref=ref, field=field)
        self.shard = shard
        self.line = line


# ---------------------------------------------------------------------------
# Envelope and output helpers
# ---------------------------------------------------------------------------


def _diagnostic(
    code: str,
    *,
    ref: str = "",
    field: str = "",
    shard: int = 0,
    line: int = 0,
) -> dict[str, Any]:
    return {
        "code": str(code),
        "ref": str(ref),
        "field": str(field),
        "shard": int(shard),
        "line": int(line),
        "hint": _HINTS.get(code, _GENERIC_HINT),
    }


def _envelope(
    command: str,
    status: str,
    exit_code: int,
    *,
    batch_id: str = "",
    revision_id: str = "",
    counts: dict[str, Any] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    artifacts: list[str] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema": CLI_SCHEMA,
        "command": command,
        "status": status,
        "exit_code": int(exit_code),
        "batch_id": batch_id,
        "revision_id": revision_id,
        "counts": counts if counts is not None else {},
        "diagnostics": diagnostics if diagnostics is not None else [],
        "artifacts": artifacts if artifacts is not None else [],
        "data": data if data is not None else {},
    }


def _safe_ref(value: Any, *, v2: bool = False) -> str:
    """Allow only short program-generated refs (rN, txN, dN), never external IDs."""
    pattern = _V2_SAFE_REF_RE if v2 else _SAFE_REF_RE
    if (
        isinstance(value, str)
        and len(value) <= _MAX_SAFE_REF_LEN
        and pattern.match(value) is not None
    ):
        return value
    return ""


def _safe_field(value: Any) -> str:
    """Allow only fixed identifier-like field names."""
    if (
        isinstance(value, str)
        and len(value) <= _MAX_SAFE_FIELD_LEN
        and _SAFE_FIELD_RE.match(value) is not None
    ):
        return value
    return ""


def _problem_diagnostics(problem: Problem, *, v2: bool = False) -> list[dict[str, Any]]:
    # Problem.ref/field may originate in collaboration modules and can carry a
    # user-supplied decision id or similar text.  Never echo it: keep only short
    # program refs and fixed field names; safe shard/line ordinals still follow.
    return [
        _diagnostic(
            problem.code,
            ref=_safe_ref(problem.ref, v2=v2),
            field=_safe_field(problem.field),
            shard=int(getattr(problem, "shard", 0)),
            line=int(getattr(problem, "line", 0)),
        )
    ]


def _write_envelope(envelope: dict[str, Any]) -> None:
    # ASCII-escaped JSON keeps stdout one object on any Windows console code page.
    text = json.dumps(
        envelope,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    payload = (text + "\n").encode("ascii")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(payload)
        buffer.flush()
    else:  # pragma: no cover - in-memory streams in embedding contexts
        sys.stdout.write(payload.decode("ascii"))
        sys.stdout.flush()


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


class _ArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # Never print argparse's message: it can echo paths or invalid values.
        raise Problem("invalid_arguments", 2)


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit a single machine JSON object on stdout (always on)",
    )


def _build_parser() -> _ArgParser:
    parser = _ArgParser(prog="table2firefly", description="Local statement evidence adapter")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--json", action="store_true", default=False, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_ArgParser)

    convert = sub.add_parser("convert", help="build evidence from an input file or directory")
    convert.add_argument("--input", required=True)
    convert.add_argument("--out", required=True)
    _add_json_flag(convert)

    view = sub.add_parser("view", help="paged, explicit or uncovered read-only evidence view")
    view.add_argument("--batch", required=True)
    view.add_argument("--limit", type=int, default=DEFAULT_VIEW_LIMIT)
    view.add_argument("--cursor", default="")
    view.add_argument("--refs", action="append", default=[], metavar="REF[,REF...]")
    view.add_argument("--include-sensitive", action="store_true")
    view.add_argument("--decisions", default="")
    view.add_argument("--uncovered", action="store_true")
    view.add_argument("--source", default="")
    view.add_argument("--from-date", default="")
    view.add_argument("--to-date", default="")
    _add_json_flag(view)

    validate = sub.add_parser("validate", help="rebuild, resolve and verify representability")
    validate.add_argument("--input", required=True)
    validate.add_argument("--batch", required=True)
    validate.add_argument("--expect-batch", required=True)
    validate.add_argument("--decisions", required=True)
    validate.add_argument("--ledger", required=True)
    validate.add_argument("--draft", action="store_true")
    validate.add_argument("--v2", action="store_true", default=argparse.SUPPRESS)
    validate.add_argument("--partial", action="store_true", default=argparse.SUPPRESS)
    validate.add_argument("--rules", default=argparse.SUPPRESS)
    validate.add_argument("--history", default=argparse.SUPPRESS)
    validate.add_argument("--expect-history", default=argparse.SUPPRESS)
    validate.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    _add_json_flag(validate)

    export = sub.add_parser("export", help="re-validate and publish official import files")
    export.add_argument("--input", required=True)
    export.add_argument("--batch", required=True)
    export.add_argument("--expect-batch", required=True)
    export.add_argument("--decisions", required=True)
    export.add_argument("--ledger", required=True)
    export.add_argument("--expect-revision", required=True)
    export.add_argument("--v2", action="store_true", default=argparse.SUPPRESS)
    export.add_argument("--partial", action="store_true", default=argparse.SUPPRESS)
    export.add_argument("--rules", default=argparse.SUPPRESS)
    export.add_argument("--history", default=argparse.SUPPRESS)
    export.add_argument("--expect-history", default=argparse.SUPPRESS)
    export.add_argument("--recorded-at", default=argparse.SUPPRESS)
    _add_json_flag(export)

    ledger_digest = sub.add_parser("ledger-digest", help="print the strict ledger snapshot digest")
    ledger_digest.add_argument("--ledger", required=True)
    ledger_digest.add_argument("--v2", action="store_true", default=argparse.SUPPRESS)
    _add_json_flag(ledger_digest)

    history_init = sub.add_parser("history-init", help="initialize an immutable v2 history store")
    history_init.add_argument("--history", required=True)
    history_init.add_argument("--ledger", required=True)
    history_init.add_argument("--mode", required=True)
    history_init.add_argument("--recorded-at", required=True)
    history_init.add_argument("--legacy-receipts", default=argparse.SUPPRESS)
    _add_json_flag(history_init)

    history_status = sub.add_parser("history-status", help="read v2 history state without writing")
    history_status.add_argument("--history", required=True)
    history_status.add_argument("--ledger", required=True)
    history_status.add_argument("--expect-history", default=argparse.SUPPRESS)
    _add_json_flag(history_status)

    history_readback = sub.add_parser(
        "history-readback", help="record a verified v2 import readback"
    )
    history_readback.add_argument("--history", required=True)
    history_readback.add_argument("--ledger", required=True)
    history_readback.add_argument("--readback", required=True)
    history_readback.add_argument("--expect-history", required=True)
    history_readback.add_argument("--recorded-at", default=argparse.SUPPRESS)
    _add_json_flag(history_readback)

    return parser


def _detect_command(argv: list[str]) -> str:
    known = {
        "convert",
        "view",
        "validate",
        "export",
        "ledger-digest",
        "history-init",
        "history-status",
        "history-readback",
    }
    for token in argv:
        if token in known:
            return token
    return ""


# ---------------------------------------------------------------------------
# Ledger and decision shard loading
# ---------------------------------------------------------------------------


def _read_ledger(path_arg: str) -> tuple[dict[str, Any], str]:
    data = storage.read_file_bytes(
        path_arg,
        max_bytes=MAX_LEDGER_BYTES,
        missing_exit=2,
        limit_exit=2,
        field="ledger",
    )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("invalid_ledger", 2, field="ledger") from None
    try:
        ledger = load_json(text)
    except ValueError:
        raise Problem("invalid_ledger", 2, field="ledger") from None
    if not isinstance(ledger, dict):
        raise Problem("invalid_ledger", 2, field="ledger")
    return ledger, digest(ledger)


@dataclass(frozen=True)
class _LoadedDecisions:
    decisions: list[dict[str, Any]]
    covered_refs: set[str]
    rules_refs: tuple[str, ...]
    shard_count: int


def _split_jsonl_lines(text: str) -> list[str]:
    raw_lines = text.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in raw_lines]


def _load_decisions_dir(
    decisions_arg: str, *, expected_batch_id: str, ledger_digest: str
) -> _LoadedDecisions:
    entries = storage.list_directory_entries(decisions_arg, missing_exit=5, field="decisions")
    shards = [entry for entry in entries if entry.name.endswith(".jsonl")]
    if not shards:
        raise Problem("no_decision_shards", 5, field="decisions")
    if len(shards) > MAX_DECISION_SHARDS:
        raise Problem("decisions_too_large", 5, field="decisions")

    decisions: list[dict[str, Any]] = []
    covered: set[str] = set()
    rules_ref_value: str | None = None
    total_bytes = 0
    for shard_index, shard in enumerate(shards, start=1):
        data = storage.read_file_bytes(
            shard,
            max_bytes=MAX_DECISION_FILE_BYTES,
            missing_exit=5,
            limit_exit=5,
            field="decisions",
        )
        total_bytes += len(data)
        if total_bytes > MAX_DECISION_TOTAL_BYTES:
            raise Problem("decisions_too_large", 5, field="decisions")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise _LocatedProblem(
                "invalid_decision_encoding", 5, field="decisions", shard=shard_index, line=1
            ) from None
        lines = _split_jsonl_lines(text)
        if not lines:
            raise _LocatedProblem(
                "invalid_decision_header", 5, field="header", shard=shard_index, line=1
            )
        try:
            header = load_json(lines[0])
        except ValueError:
            raise _LocatedProblem(
                "invalid_decision_json", 5, field="header", shard=shard_index, line=1
            ) from None
        if not isinstance(header, dict) or set(header.keys()) != DECISION_HEADER_KEYS:
            raise _LocatedProblem(
                "invalid_decision_header", 5, field="header", shard=shard_index, line=1
            )
        for key in DECISION_HEADER_KEYS:
            if not isinstance(header[key], str):
                raise _LocatedProblem(
                    "invalid_decision_header", 5, field=key, shard=shard_index, line=1
                )
        if header["schema"] != DECISIONS_SCHEMA:
            raise _LocatedProblem(
                "unsupported_decision_schema", 5, field="schema", shard=shard_index, line=1
            )
        if header["batch_id"] != expected_batch_id:
            raise _LocatedProblem(
                "decision_batch_mismatch", 5, field="batch_id", shard=shard_index, line=1
            )
        if header["ledger_digest"] != ledger_digest:
            raise _LocatedProblem(
                "decision_ledger_mismatch", 5, field="ledger_digest", shard=shard_index, line=1
            )
        if header["rules_ref"] == "" or "\x00" in header["rules_ref"]:
            raise _LocatedProblem(
                "invalid_decision_header", 5, field="rules_ref", shard=shard_index, line=1
            )
        if rules_ref_value is None:
            rules_ref_value = header["rules_ref"]
        elif header["rules_ref"] != rules_ref_value:
            raise _LocatedProblem(
                "decision_rules_mismatch", 5, field="rules_ref", shard=shard_index, line=1
            )

        for line_number, line in enumerate(lines[1:], start=2):
            if line.strip() == "":
                raise _LocatedProblem(
                    "invalid_decision_line", 5, field="line", shard=shard_index, line=line_number
                )
            try:
                decision = load_json(line)
            except ValueError:
                raise _LocatedProblem(
                    "invalid_decision_json",
                    5,
                    field="line",
                    shard=shard_index,
                    line=line_number,
                ) from None
            if not isinstance(decision, dict):
                raise _LocatedProblem(
                    "invalid_decision_line",
                    5,
                    field="line",
                    shard=shard_index,
                    line=line_number,
                )
            decisions.append(decision)
            members = decision.get("members")
            if isinstance(members, dict):
                for member_ref in members:
                    if isinstance(member_ref, str):
                        covered.add(member_ref)

    return _LoadedDecisions(
        decisions=decisions,
        covered_refs=covered,
        rules_refs=(rules_ref_value,) if rules_ref_value is not None else (),
        shard_count=len(shards),
    )


def _covered_refs_best_effort(decisions_arg: str, *, expected_batch_id: str) -> set[str]:
    """Collect member refs for the read-only view; malformed draft lines are ignored.

    Only shards whose first line binds this exact batch (schema and batch_id) are
    considered, so shards from other batches cannot hide same-named short refs.
    """
    entries = storage.list_directory_entries(decisions_arg, missing_exit=5, field="decisions")
    covered: set[str] = set()
    for entry in entries:
        if not entry.name.endswith(".jsonl"):
            continue
        data = storage.read_file_bytes(
            entry,
            max_bytes=MAX_DECISION_FILE_BYTES,
            missing_exit=5,
            limit_exit=5,
            field="decisions",
        )
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        lines = _split_jsonl_lines(text)
        if not lines:
            continue
        try:
            header = load_json(lines[0])
        except ValueError:
            continue
        if (
            not isinstance(header, dict)
            or header.get("schema") != DECISIONS_SCHEMA
            or header.get("batch_id") != expected_batch_id
        ):
            continue
        for line in lines[1:]:
            if line.strip() == "":
                continue
            try:
                obj = load_json(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("members"), dict):
                for member_ref in obj["members"]:
                    if isinstance(member_ref, str):
                        covered.add(member_ref)
    return covered


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------


def _cmd_convert(args: argparse.Namespace) -> dict[str, Any]:
    storage.reject_overlap(args.input, args.out, what="out")
    build = build_batch(args.input)
    out_dir = storage.ensure_directory(args.out)
    created = storage.publish_directory(out_dir / "evidence", batch_mod.evidence_files(build))
    reused = not created
    counts = {"files": build.file_count, "records": len(build.rows)}
    return _envelope(
        "convert",
        "converted",
        0,
        batch_id=build.batch_id,
        counts=counts,
        artifacts=["evidence/records.csv", "evidence/manifest.json"],
        data={"reused": reused},
    )


# ---------------------------------------------------------------------------
# view
# ---------------------------------------------------------------------------


def _parse_ref_token(token: str, *, field: str, code: str = "invalid_arguments") -> str:
    value = token.strip()
    if not _REF_RE.match(value):
        raise Problem(code, 2, field=field)
    return value


def _ref_number(ref: str) -> int:
    return int(ref[1:])


def _parse_requested_refs(raw_refs: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_refs:
        tokens = raw.split(",")
        for token in tokens:
            ref = _parse_ref_token(token, field="refs")
            if ref not in seen:
                seen.add(ref)
                result.append(ref)
    if not result:
        raise Problem("invalid_arguments", 2, field="refs")
    return result


def _flags_list(row: dict[str, str]) -> list[str]:
    try:
        value = load_json(row.get("flags_json", "[]"))
    except ValueError:
        return []
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return []


def _view_item(row: dict[str, str], *, full: bool) -> dict[str, Any]:
    if full:
        return {column: row[column] for column in RECORD_COLUMNS}
    item: dict[str, Any] = {}
    for field in _VIEW_SAFE_FIELDS:
        if field in row:
            item[field] = row[field]
    item["flags"] = _flags_list(row)
    return item


def _parse_filter_date(value: str, field: str) -> date | None:
    if value == "":
        return None
    if _FILTER_DATE_RE.match(value) is None:
        raise Problem("invalid_arguments", 2, field=field)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Problem("invalid_arguments", 2, field=field) from None


def _cmd_view(args: argparse.Namespace) -> dict[str, Any]:
    if args.limit < 1 or args.limit > MAX_VIEW_LIMIT:
        raise Problem("invalid_arguments", 2, field="limit")
    has_filter = bool(args.source or args.from_date or args.to_date)
    if args.refs and (args.uncovered or has_filter):
        raise Problem("invalid_arguments", 2, field="refs")
    if args.uncovered and not args.decisions:
        raise Problem("invalid_arguments", 2, field="decisions")
    if args.cursor and not _REF_RE.match(args.cursor):
        raise Problem("invalid_arguments", 2, field="cursor")
    source_filter = ""
    if args.source:
        if args.source not in batch_mod.SOURCE_ENUM:
            raise Problem("invalid_arguments", 2, field="source")
        source_filter = args.source
    from_date = _parse_filter_date(args.from_date, "from_date")
    to_date = _parse_filter_date(args.to_date, "to_date")
    if from_date is not None and to_date is not None and from_date > to_date:
        raise Problem("invalid_date_range", 2, field="from_date")

    build: BatchBuild = load_batch(args.batch)
    rows = build.rows
    by_ref = {row["ref"]: row for row in rows}

    if args.refs:
        requested = _parse_requested_refs(args.refs)
        for ref in requested:
            if ref not in by_ref:
                raise Problem("invalid_arguments", 2, field="refs")
        full = bool(args.include_sensitive)
        items = [_view_item(by_ref[ref], full=full) for ref in requested]
        return _envelope(
            "view",
            "ok",
            0,
            batch_id=build.batch_id,
            counts={"records": len(rows), "returned": len(items)},
            data={
                "items": items,
                "next_cursor": None,
                "total": len(rows),
                "returned": len(items),
                "mode": "refs",
                "uncovered_count": None,
            },
        )

    uncovered_count: int | None = None
    candidates = rows
    mode = "page"
    if args.uncovered:
        covered = _covered_refs_best_effort(args.decisions, expected_batch_id=build.batch_id)
        candidates = [row for row in rows if row["ref"] not in covered]
        uncovered_count = len(candidates)
        mode = "uncovered"

    if source_filter:
        candidates = [row for row in candidates if row["source"] == source_filter]
    if from_date is not None or to_date is not None:

        def in_date_range(row: dict[str, str]) -> bool:
            occurred = row.get("occurred_at", "")
            if occurred == "":
                return False
            day_text = occurred[:10]
            if _FILTER_DATE_RE.match(day_text) is None:
                return False
            try:
                day = date.fromisoformat(day_text)
            except ValueError:
                return False
            if from_date is not None and day < from_date:
                return False
            return not (to_date is not None and day > to_date)

        candidates = [row for row in candidates if in_date_range(row)]
    filtered_total = len(candidates)

    start = 0
    if args.cursor:
        cursor_number = _ref_number(args.cursor)
        start = sum(1 for row in candidates if _ref_number(row["ref"]) <= cursor_number)
        start = min(start, len(candidates))
    page = candidates[start : start + args.limit]
    next_cursor = page[-1]["ref"] if start + len(page) < len(candidates) and page else None
    full = bool(args.include_sensitive)
    items = [_view_item(row, full=full) for row in page]
    return _envelope(
        "view",
        "ok",
        0,
        batch_id=build.batch_id,
        counts={"records": len(rows), "returned": len(items)},
        data={
            "items": items,
            "next_cursor": next_cursor,
            "total": len(rows),
            "returned": len(items),
            "mode": mode,
            "uncovered_count": uncovered_count,
            "filtered_total": filtered_total,
        },
    )


# ---------------------------------------------------------------------------
# validate / export shared pipeline
# ---------------------------------------------------------------------------


@dataclass
class _Solution:
    build: BatchBuild
    ledger: dict[str, Any]
    ledger_digest: str
    loaded: _LoadedDecisions
    resolved_rows: list[dict[str, Any]]
    resolved_extra_keys: list[str]
    transactions: list[dict[str, Any]]
    counts: dict[str, Any]
    revision_id: str
    review_files: dict[str, bytes]
    export_files: dict[str, bytes]
    official_artifacts: list[str]
    status: str

    @property
    def has_import(self) -> bool:
        return bool(self.transactions)


def _cell(value: Any, *, field: str, ref: str) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    try:
        return canonical(value)
    except ValueError:
        raise Problem("resolve_contract", 5, ref=ref, field=field) from None


def _evidence_equal(left: Any, right: str) -> bool:
    return isinstance(left, str) and left == right


def _validate_resolved(
    result: Any, build: BatchBuild
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], dict[str, str], dict[str, Any]]:
    if not isinstance(result, (tuple, list)) or len(result) != 2:
        raise Problem("resolve_contract", 5, field="resolve")
    resolved_raw, transactions_raw = result
    if not isinstance(resolved_raw, list):
        raise Problem("resolve_contract", 5, field="resolved")
    if not isinstance(transactions_raw, list):
        raise Problem("resolve_contract", 5, field="transactions")

    evidence_by_id = {row["record_id"]: row for row in build.rows}
    rows_by_id: dict[str, dict[str, Any]] = {}
    extra_key_set: frozenset[str] | None = None
    for item in resolved_raw:
        if not isinstance(item, dict):
            raise Problem("resolve_contract", 5, field="resolved")
        record_id = item.get("record_id")
        if not isinstance(record_id, str) or record_id not in evidence_by_id:
            raise Problem("resolution_coverage", 5, field="record_id")
        if record_id in rows_by_id:
            row_ref = evidence_by_id[record_id]["ref"]
            raise Problem("resolution_coverage", 5, ref=row_ref, field="record_id")
        original = evidence_by_id[record_id]
        row_ref = original["ref"]
        for column in RECORD_COLUMNS:
            if column not in item or not _evidence_equal(item[column], original[column]):
                raise Problem("evidence_mutated", 5, ref=row_ref, field=column)
        extras = frozenset(key for key in item if key not in RECORD_COLUMN_SET)
        if extra_key_set is None:
            extra_key_set = extras
        elif extras != extra_key_set:
            raise Problem("resolve_contract", 5, ref=row_ref, field="resolved")
        rows_by_id[record_id] = item

    if len(rows_by_id) != len(build.rows):
        missing_ref = ""
        for evidence_row in build.rows:
            if evidence_row["record_id"] not in rows_by_id:
                missing_ref = evidence_row["ref"]
                break
        raise Problem("resolution_coverage", 5, ref=missing_ref, field="record_id")

    ordered = [rows_by_id[row["record_id"]] for row in build.rows]
    extra_keys = sorted(extra_key_set or frozenset())

    action_by_decision: dict[str, str] = {}
    first_ref_by_action: dict[str, str] = {}
    for row in ordered:
        record_id = row["record_id"]
        row_ref = evidence_by_id[record_id]["ref"]
        decision_id = row.get("decision_id", "")
        action = row.get("action", "")
        if not isinstance(decision_id, str) or decision_id == "":
            raise Problem("resolve_contract", 5, ref=row_ref, field="decision_id")
        if not isinstance(action, str) or action not in VALID_ACTIONS:
            raise Problem("invalid_decision_action", 5, ref=row_ref, field="action")
        previous = action_by_decision.get(decision_id)
        if previous is not None and previous != action:
            raise Problem("decision_action_conflict", 5, ref=row_ref, field="action")
        action_by_decision[decision_id] = action
        first_ref_by_action.setdefault(action, row_ref)

    if "pending" in first_ref_by_action:
        raise Problem("pending_decisions", 6, ref=first_ref_by_action["pending"], field="action")

    transactions: list[dict[str, Any]] = []
    for item in transactions_raw:
        if not isinstance(item, dict):
            raise Problem("resolve_contract", 5, field="transactions")
        transactions.append(dict(item))
    transactions.sort(
        key=lambda tx: (
            tx.get("date", "") if isinstance(tx.get("date"), str) else "",
            tx.get("external_id", "") if isinstance(tx.get("external_id"), str) else "",
        )
    )

    import_decisions = {did for did, action in action_by_decision.items() if action == "import"}
    tx_decisions: list[str] = []
    for index, tx in enumerate(transactions, start=1):
        did = tx.get("decision_id")
        if not isinstance(did, str):
            raise Problem("resolve_contract", 5, ref=f"tx{index}", field="decision_id")
        tx_decisions.append(did)
    if len(tx_decisions) != len(set(tx_decisions)) or set(tx_decisions) != import_decisions:
        raise Problem("import_count_mismatch", 5, field="transactions")

    action_counts = {action: 0 for action in ("import", "existing", "exclude", "pending")}
    for action in action_by_decision.values():
        action_counts[action] += 1
    counts = {
        "files": build.file_count,
        "records": len(build.rows),
        "covered": len(ordered),
        "decisions": len(action_by_decision),
        "import": action_counts["import"],
        "existing": action_counts["existing"],
        "exclude": action_counts["exclude"],
        "pending": action_counts["pending"],
    }
    return ordered, extra_keys, transactions, action_by_decision, counts


def _revision_id(build: BatchBuild, ledger_digest: str, loaded: _LoadedDecisions) -> str:
    decision_strings = sorted(canonical(decision) for decision in loaded.decisions)
    return digest(
        {
            "schema": REVISION_SCHEMA,
            "batch_id": build.batch_id,
            "ledger_digest": ledger_digest,
            "decisions_digest": digest(decision_strings),
            "rules_refs": list(loaded.rules_refs),
            "contract": EXPORT_CONTRACT,
            "options": {
                "timezone": TARGET_TIMEZONE,
                "parser_version": batch_mod.PARSER_VERSION,
            },
        }
    )


def _resolved_csv_bytes(resolved_rows: list[dict[str, Any]], extra_keys: list[str]) -> bytes:
    columns = list(RECORD_COLUMNS) + list(RESOLVED_DECISION_COLUMNS)
    for key in extra_keys:
        if key not in RESOLVED_DECISION_COLUMNS:
            columns.append(key)
    buffer = io.StringIO(newline="")
    writer = csv.writer(
        buffer,
        delimiter=",",
        quotechar='"',
        doublequote=True,
        quoting=csv.QUOTE_MINIMAL,
        lineterminator="\r\n",
    )
    writer.writerow(columns)
    for row in resolved_rows:
        ref = row.get("ref", "") if isinstance(row.get("ref"), str) else ""
        cells: list[str] = []
        for column in columns:
            cells.append(_cell(row.get(column, ""), field=column, ref=ref))
        writer.writerow(cells)
    return buffer.getvalue().encode("utf-8")


def _review_report(
    build: BatchBuild,
    revision_id: str,
    ledger_digest: str,
    status: str,
    counts: dict[str, Any],
) -> bytes:
    report = {
        "schema": REVIEW_SCHEMA,
        "batch_id": build.batch_id,
        "revision_id": revision_id,
        "ledger_digest": ledger_digest,
        "status": status,
        "counts": counts,
        "diagnostics": [],
        "artifacts": ["resolved.csv", "transactions.jsonl"],
    }
    return (canonical(report) + "\n").encode("utf-8")


def _reconcile_bytes(transactions: list[dict[str, Any]]) -> bytes:
    lines: list[bytes] = []
    for row_number, tx in enumerate(transactions, start=2):
        record: dict[str, Any] = {"row": row_number}
        for key, value in tx.items():
            record[key] = value
        try:
            lines.append((canonical(record) + "\n").encode("utf-8"))
        except ValueError:
            raise Problem("render_contract", 6, field="transactions") from None
    return b"".join(lines)


def _checksums_bytes(
    build: BatchBuild,
    revision_id: str,
    ledger_digest: str,
    status: str,
    counts: dict[str, Any],
    files: dict[str, bytes],
) -> bytes:
    entries: dict[str, Any] = {}
    for name in sorted(files):
        payload = files[name]
        entries[name] = {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
        }
    checksums = {
        "schema": CHECKSUMS_SCHEMA,
        "batch_id": build.batch_id,
        "revision_id": revision_id,
        "ledger_digest": ledger_digest,
        "status": status,
        "counts": counts,
        "files": entries,
    }
    return (canonical(checksums) + "\n").encode("utf-8")


def _evaluate(
    args: argparse.Namespace,
    *,
    draft: bool,
    command: str,
) -> _Solution | dict[str, Any]:
    """Shared strict pipeline for validate and export.

    Returns either a complete solution or a ready failure envelope (draft
    uncovered/complete, or uncovered records on a non-draft export).
    """
    storage.reject_overlap(args.input, args.batch, what="batch")
    build = rebuild_batch(args.input, args.batch, args.expect_batch)
    ledger, ledger_digest = _read_ledger(args.ledger)

    from . import firefly  # collaboration module, imported when needed

    firefly.validate_ledger(ledger)

    loaded = _load_decisions_dir(
        args.decisions, expected_batch_id=build.batch_id, ledger_digest=ledger_digest
    )

    uncovered = [row["ref"] for row in build.rows if row["ref"] not in loaded.covered_refs]
    if uncovered:
        diagnostics = [
            _diagnostic("uncovered_record", ref=ref, field="members") for ref in uncovered
        ]
        uncovered_counts = {
            "files": build.file_count,
            "records": len(build.rows),
            "uncovered": len(uncovered),
        }
        if draft:
            return _envelope(
                "validate",
                "draft",
                6,
                batch_id=build.batch_id,
                counts=uncovered_counts,
                diagnostics=diagnostics,
            )
        return _envelope(
            command,
            "error",
            5,
            batch_id=build.batch_id,
            counts=uncovered_counts,
            diagnostics=diagnostics,
        )

    from . import decisions  # collaboration module, imported when needed

    evidence_copy = [dict(row) for row in build.rows]
    result = decisions.resolve(evidence_copy, list(loaded.decisions), ledger)
    (
        resolved_rows,
        extra_keys,
        transactions,
        action_by_decision,
        counts,
    ) = _validate_resolved(result, build)

    has_import = bool(transactions)
    rendered_csv: bytes = b""
    render_config: dict[str, Any] = {}
    if has_import:
        render_result = firefly.render(transactions, ledger)
        if (
            not isinstance(render_result, (tuple, list))
            or len(render_result) != 2
            or not isinstance(render_result[0], (bytes, bytearray))
            or not isinstance(render_result[1], dict)
        ):
            raise Problem("render_contract", 6, field="render")
        rendered_csv = bytes(render_result[0])
        render_config = render_result[1]
        try:
            canonical(render_config)
        except ValueError:
            raise Problem("render_contract", 6, field="config") from None

    if draft:
        # A draft never publishes a passing review or yields a usable revision,
        # even when it happens to cover every record.
        return _envelope(
            "validate",
            "draft",
            6,
            batch_id=build.batch_id,
            counts=counts,
            diagnostics=[_diagnostic("draft_not_exportable", field="draft")],
        )

    revision_id = _revision_id(build, ledger_digest, loaded)
    status = "passed" if has_import else "nothing_to_import"

    resolved_csv = _resolved_csv_bytes(resolved_rows, extra_keys)
    transactions_jsonl = b"".join((canonical(tx) + "\n").encode("utf-8") for tx in transactions)
    review_files = {
        "report.json": _review_report(build, revision_id, ledger_digest, status, counts),
        "resolved.csv": resolved_csv,
        "transactions.jsonl": transactions_jsonl,
    }

    export_files: dict[str, bytes] = {}
    official_artifacts: list[str] = []
    if has_import:
        reconcile = _reconcile_bytes(transactions)
        import_json = (canonical(render_config) + "\n").encode("utf-8")
        export_status = "exported"
        export_files = {
            "transactions.csv": rendered_csv,
            "import.json": import_json,
            "reconcile.jsonl": reconcile,
        }
        export_files["checksums.json"] = _checksums_bytes(
            build, revision_id, ledger_digest, export_status, counts, export_files
        )
        official_artifacts = [
            f"exports/{revision_id}/transactions.csv",
            f"exports/{revision_id}/import.json",
        ]
    else:
        export_status = "nothing_to_import"
        local = {"reconcile.jsonl": b""}
        local["checksums.json"] = _checksums_bytes(
            build, revision_id, ledger_digest, export_status, counts, local
        )
        export_files = local

    solution_status = "passed" if has_import else "nothing_to_import"

    return _Solution(
        build=build,
        ledger=ledger,
        ledger_digest=ledger_digest,
        loaded=loaded,
        resolved_rows=resolved_rows,
        resolved_extra_keys=extra_keys,
        transactions=transactions,
        counts=counts,
        revision_id=revision_id,
        review_files=review_files,
        export_files=export_files,
        official_artifacts=official_artifacts,
        status=solution_status,
    )


def _publish_review(batch_dir: str, revision_id: str, review_files: dict[str, bytes]) -> bool:
    target = Path(os.path.abspath(batch_dir)) / "reviews" / revision_id
    return not storage.publish_directory(target, review_files)


def _publish_export(batch_dir: str, revision_id: str, export_files: dict[str, bytes]) -> bool:
    target = Path(os.path.abspath(batch_dir)) / "exports" / revision_id
    return not storage.publish_directory(target, export_files)


def _reject_v1_v2_options(args: argparse.Namespace) -> None:
    for name in (
        "partial",
        "rules",
        "history",
        "expect_history",
        "dry_run",
        "recorded_at",
    ):
        if hasattr(args, name):
            raise Problem("invalid_arguments", 2, field=name)


def _cmd_validate(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "v2", False):
        from . import v2_cli

        return v2_cli.cmd_validate(args)
    _reject_v1_v2_options(args)
    result = _evaluate(args, draft=bool(args.draft), command="validate")
    if isinstance(result, dict):
        return result
    reused = _publish_review(args.batch, result.revision_id, result.review_files)
    artifacts = [
        f"reviews/{result.revision_id}/report.json",
        f"reviews/{result.revision_id}/resolved.csv",
        f"reviews/{result.revision_id}/transactions.jsonl",
    ]
    return _envelope(
        "validate",
        result.status,
        0,
        batch_id=result.build.batch_id,
        revision_id=result.revision_id,
        counts=result.counts,
        artifacts=artifacts,
        data={"reused": reused},
    )


def _cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "v2", False):
        from . import v2_cli

        return v2_cli.cmd_export(args)
    _reject_v1_v2_options(args)
    result = _evaluate(args, draft=False, command="export")
    if isinstance(result, dict):
        return result
    if args.expect_revision != result.revision_id:
        raise Problem("revision_mismatch", 4, field="expect_revision")
    reused = _publish_export(args.batch, result.revision_id, result.export_files)
    if result.has_import:
        status = "exported"
        artifacts = [
            f"exports/{result.revision_id}/transactions.csv",
            f"exports/{result.revision_id}/import.json",
            f"exports/{result.revision_id}/reconcile.jsonl",
            f"exports/{result.revision_id}/checksums.json",
        ]
    else:
        status = "nothing_to_import"
        artifacts = [
            f"exports/{result.revision_id}/reconcile.jsonl",
            f"exports/{result.revision_id}/checksums.json",
        ]
    return _envelope(
        "export",
        status,
        0,
        batch_id=result.build.batch_id,
        revision_id=result.revision_id,
        counts=result.counts,
        artifacts=artifacts,
        data={"reused": reused, "official_artifacts": result.official_artifacts},
    )


# ---------------------------------------------------------------------------
# ledger-digest
# ---------------------------------------------------------------------------


def _cmd_ledger_digest(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "v2", False):
        from . import v2_cli

        return v2_cli.cmd_ledger_digest_v2(args)
    _ledger, ledger_digest = _read_ledger(args.ledger)
    return _envelope(
        "ledger-digest",
        "ok",
        0,
        counts={},
        artifacts=[],
        data={"ledger_digest": ledger_digest},
    )


def _cmd_history_init(args: argparse.Namespace) -> dict[str, Any]:
    from . import v2_cli

    return v2_cli.cmd_history_init(args)


def _cmd_history_status(args: argparse.Namespace) -> dict[str, Any]:
    from . import v2_cli

    return v2_cli.cmd_history_status(args)


def _cmd_history_readback(args: argparse.Namespace) -> dict[str, Any]:
    from . import v2_cli

    return v2_cli.cmd_history_readback(args)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


_HANDLERS = {
    "convert": _cmd_convert,
    "view": _cmd_view,
    "validate": _cmd_validate,
    "export": _cmd_export,
    "ledger-digest": _cmd_ledger_digest,
    "history-init": _cmd_history_init,
    "history-status": _cmd_history_status,
    "history-readback": _cmd_history_readback,
}


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command = _detect_command(arguments)
    v2_mode = False
    try:
        parser = _build_parser()
        args = parser.parse_args(arguments)
        command = str(args.command)
        v2_mode = bool(getattr(args, "v2", False)) or command in {
            "history-init",
            "history-status",
            "history-readback",
        }
        envelope = _HANDLERS[command](args)
    except Problem as problem:
        envelope = _envelope(
            command,
            "error",
            problem.exit_code,
            diagnostics=_problem_diagnostics(problem, v2=v2_mode),
        )
    except Exception:  # never leak raw exceptions or tracebacks
        envelope = _envelope(
            command,
            "error",
            1,
            diagnostics=[_diagnostic("internal_error")],
        )
    _write_envelope(envelope)
    return int(envelope["exit_code"])


def entry() -> int:
    return main()
