"""v0.2 CLI integration: strict /2 planning, history and export.

The 0.1 pipeline stays in :mod:`table2firefly.cli` and is not reused for new
semantics.  This module owns only argument wiring, strict loading, revision
binding, artifact layout, history lifecycle calls and safe envelopes.  All
domain decisions and checks stay in ``planning``, ``ledger``, ``movement`` and
``history``.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import batch as batch_mod
from . import cli as cli_mod
from . import firefly, storage
from .batch import BatchBuild, rebuild_batch
from .models import (
    RECORD_COLUMNS,
    TARGET_TIMEZONE,
    Problem,
    canonical,
    digest,
    load_json,
)

V2_DECISIONS_SCHEMA = "t2f-decisions/2"
V2_LEDGER_SCHEMA = "t2f-ledger/2"
PLAN_SCHEMA = "t2f-plan/1"
V2_REVIEW_SCHEMA = "t2f-review/2"
V2_ITEMS_SCHEMA = "t2f-items/1"
V2_CHECKSUMS_SCHEMA = "t2f-checksums/2"
V2_REVISION_SCHEMA = "t2f-revision/2"
V2_EXPORT_CONTRACT = "t2f-export/2"

MAX_RULES_BYTES = 16 * 1024 * 1024
MAX_LEGACY_RECEIPTS_BYTES = 64 * 1024 * 1024
MAX_READBACK_BYTES = 64 * 1024 * 1024

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_AMOUNT_TEXT_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_V2_EVENT_SAFE_RE = re.compile(r"^(?:r|tx|d|e|ev)[1-9][0-9]{0,5}$")
_RECONCILIATION_KIND = "reconciliation_only"
_RECONCILIATION_EXTENSIONS = frozenset({"equivalent_set", _RECONCILIATION_KIND})
_DEFERRED_CAUSES = frozenset({"fact_unconfirmed", "account_unmapped", "unsupported_expression"})
_CAUSE_HINTS = {
    "fact_unconfirmed": "confirm the missing factual basis before exporting",
    "account_unmapped": "map the account in the ledger snapshot before exporting",
    "unsupported_expression": "use an exportable representation or keep it deferred",
    "readback_frozen": "resolve the frozen readback before retrying export",
    "dependency_closure": "resolve dependencies or keep the event deferred",
    "deferred_event": "resolve or defer this event explicitly with --partial",
}

_RESOLVED_V2_COLUMNS: tuple[str, ...] = (
    "event_id",
    "item_id",
    "item_kind",
    "status",
    "causes",
    "closure_from",
    "readback_frozen",
    "external_id",
)

_PLAN_KEYS = frozenset(
    {
        "schema",
        "mode",
        "ledger_digest",
        "rules_ref",
        "rules_digest",
        "counts",
        "evidence",
        "items",
        "selected",
        "deferred",
        "transactions",
    }
)
_PLAN_OPTIONAL_KEYS = frozenset({_RECONCILIATION_KIND})
_COUNT_KEYS = (
    "records",
    "events",
    "items",
    "selected_events",
    "deferred_events",
    "selected_items",
    "deferred_items",
    "transactions",
)


@dataclass(frozen=True)
class _LoadedV2Decisions:
    events: list[dict[str, Any]]
    header: dict[str, Any]
    rules_ref: str
    rules_digest: str
    shard_count: int


@dataclass(frozen=True)
class _V2Plan:
    build: BatchBuild
    ledger: dict[str, Any]
    loaded: _LoadedV2Decisions
    plan: dict[str, Any]
    revision_id: str
    ledger_digest: str
    rules_digest: str
    namespace: str
    plan_digest: str
    mode: str
    status: str
    diagnostics: list[dict[str, Any]]
    has_transactions: bool
    history_state: Any
    history_head_digest: str
    replay_candidate: bool


# ---------------------------------------------------------------------------
# Imports kept lazy so 0.1 commands work even when v2 modules are unavailable
# ---------------------------------------------------------------------------


def _import_ledger() -> Any:
    from . import ledger

    return ledger


def _import_planning() -> Any:
    from . import planning

    return planning


def _import_history() -> Any:
    from . import history

    return history


def _import_reconciliation() -> Any:
    from . import reconciliation

    return reconciliation


# ---------------------------------------------------------------------------
# Strict loading helpers
# ---------------------------------------------------------------------------


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_rules_digest(path_arg: str) -> str:
    data = storage.read_file_bytes(
        path_arg,
        max_bytes=MAX_RULES_BYTES,
        missing_exit=2,
        limit_exit=2,
        field="rules",
    )
    return _sha256_bytes(data)


def _read_strict_json_file(
    path_arg: str,
    *,
    max_bytes: int,
    field: str,
    invalid_code: str,
    invalid_exit: int,
    missing_exit: int = 2,
) -> Any:
    data = storage.read_file_bytes(
        path_arg,
        max_bytes=max_bytes,
        missing_exit=missing_exit,
        limit_exit=missing_exit,
        field=field,
    )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem(invalid_code, invalid_exit, field=field) from None
    try:
        return load_json(text)
    except ValueError:
        raise Problem(invalid_code, invalid_exit, field=field) from None


def _require_option(args: argparse.Namespace, name: str) -> str:
    value = getattr(args, name, "")
    if not isinstance(value, str) or value == "":
        raise Problem("invalid_arguments", 2, field=name)
    return value


def _reject_overlapping_history(args: argparse.Namespace) -> None:
    history_path = args.history
    candidates: list[tuple[str, str]] = [
        ("input", args.input),
        ("decisions", args.decisions),
        ("ledger", args.ledger),
        ("rules", args.rules),
    ]
    batch_path = getattr(args, "batch", "")
    if isinstance(batch_path, str) and batch_path:
        candidates.append(("batch", batch_path))
    for field, path in candidates:
        if storage.paths_overlap(history_path, path):
            raise Problem("path_overlap", 7, field=f"history.{field}")


def _load_decisions_v2(
    decisions_arg: str,
    *,
    expected_batch_id: str,
    ledger_digest: str,
    rules_digest: str,
    planning: Any,
) -> _LoadedV2Decisions:
    entries = storage.list_directory_entries(decisions_arg, missing_exit=5, field="decisions")
    shards = [entry for entry in entries if entry.name.endswith(".jsonl")]
    if not shards:
        raise Problem("no_decision_shards", 5, field="decisions")
    if len(shards) > cli_mod.MAX_DECISION_SHARDS:
        raise Problem("decisions_too_large", 5, field="decisions")

    events: list[dict[str, Any]] = []
    common_header: dict[str, Any] | None = None
    total_bytes = 0
    for shard_index, shard in enumerate(shards, start=1):
        data = storage.read_file_bytes(
            shard,
            max_bytes=cli_mod.MAX_DECISION_FILE_BYTES,
            missing_exit=5,
            limit_exit=5,
            field="decisions",
        )
        total_bytes += len(data)
        if total_bytes > cli_mod.MAX_DECISION_TOTAL_BYTES:
            raise Problem("decisions_too_large", 5, field="decisions")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise cli_mod._LocatedProblem(
                "invalid_decision_encoding",
                5,
                field="decisions",
                shard=shard_index,
                line=1,
            ) from None
        lines = cli_mod._split_jsonl_lines(text)
        if not lines:
            raise cli_mod._LocatedProblem(
                "invalid_header",
                5,
                field="header",
                shard=shard_index,
                line=1,
            )
        try:
            header = load_json(lines[0])
        except ValueError:
            raise cli_mod._LocatedProblem(
                "invalid_header",
                5,
                field="header",
                shard=shard_index,
                line=1,
            ) from None
        if not isinstance(header, dict):
            raise cli_mod._LocatedProblem(
                "invalid_header",
                5,
                field="header",
                shard=shard_index,
                line=1,
            )
        try:
            planning.validate_header(
                header,
                ledger_digest=ledger_digest,
                batch_id=expected_batch_id,
            )
        except Problem as problem:
            raise cli_mod._LocatedProblem(
                problem.code,
                problem.exit_code,
                ref=problem.ref,
                field=problem.field,
                shard=shard_index,
                line=1,
            ) from None
        if header.get("rules_digest") != rules_digest:
            raise cli_mod._LocatedProblem(
                "rules_digest_mismatch",
                5,
                field="rules_digest",
                shard=shard_index,
                line=1,
            )
        if common_header is None:
            common_header = header
        elif canonical(header) != canonical(common_header):
            differing = "header"
            for key in sorted(header):
                if header.get(key) != common_header.get(key):
                    differing = key
                    break
            raise cli_mod._LocatedProblem(
                "decision_header_mismatch",
                5,
                field=differing,
                shard=shard_index,
                line=1,
            )

        for line_number, line in enumerate(lines[1:], start=2):
            if line.strip() == "":
                raise cli_mod._LocatedProblem(
                    "invalid_decision_line",
                    5,
                    field="line",
                    shard=shard_index,
                    line=line_number,
                )
            try:
                event = load_json(line)
            except ValueError:
                raise cli_mod._LocatedProblem(
                    "invalid_decision_json",
                    5,
                    field="line",
                    shard=shard_index,
                    line=line_number,
                ) from None
            if not isinstance(event, dict):
                raise cli_mod._LocatedProblem(
                    "invalid_decision_line",
                    5,
                    field="line",
                    shard=shard_index,
                    line=line_number,
                )
            events.append(event)

    assert common_header is not None
    rules_ref = common_header.get("rules_ref")
    if not isinstance(rules_ref, str):
        raise Problem("invalid_header", 5, field="rules_ref")
    return _LoadedV2Decisions(
        events=events,
        header=common_header,
        rules_ref=rules_ref,
        rules_digest=rules_digest,
        shard_count=len(shards),
    )


# ---------------------------------------------------------------------------
# Plan validation and outputs
# ---------------------------------------------------------------------------


def _plan_error(field: str) -> Problem:
    return Problem("plan_contract", 6, field=field)


def _validate_reconciliation_extension(
    plan: dict[str, Any],
    items: list[dict[str, Any]],
    counts: dict[str, Any],
    build: BatchBuild,
) -> None:
    reconciliation_items = [item for item in items if item.get("kind") == _RECONCILIATION_KIND]
    if not reconciliation_items:
        if _RECONCILIATION_KIND in plan or _RECONCILIATION_KIND in counts:
            raise _plan_error(_RECONCILIATION_KIND)
        return
    if _RECONCILIATION_KIND not in plan or _RECONCILIATION_KIND not in counts:
        raise _plan_error(_RECONCILIATION_KIND)
    selected_count = counts[_RECONCILIATION_KIND]
    if (
        not isinstance(selected_count, int)
        or isinstance(selected_count, bool)
        or selected_count < 0
    ):
        raise _plan_error(f"counts.{_RECONCILIATION_KIND}")

    summary = plan.get(_RECONCILIATION_KIND)
    if not isinstance(summary, dict):
        raise _plan_error(_RECONCILIATION_KIND)
    selected_items: list[dict[str, Any]] = []
    for item in reconciliation_items:
        for key in ("external_id", "anchor_record_id", "anchor"):
            if key in item and item.get(key) != "":
                raise _plan_error(
                    "items.anchor_record_id" if key != "external_id" else "items.external_id"
                )
        for key in ("outputs", "omitted_active", "external_ids"):
            if key in item and item.get(key) != []:
                raise _plan_error(f"items.{key}")
        if item.get("status") == "selected":
            selected_items.append(item)
            reconciliation = item.get("reconciliation")
            if not isinstance(reconciliation, dict) or not reconciliation:
                raise _plan_error("items.reconciliation")
            amount = reconciliation.get("amount")
            currency = reconciliation.get("currency_code")
            if (
                not isinstance(amount, str)
                or len(amount) > 100
                or _AMOUNT_TEXT_RE.fullmatch(amount) is None
                or not isinstance(currency, str)
                or _CURRENCY_RE.fullmatch(currency) is None
            ):
                raise _plan_error("items.reconciliation")
    if len(selected_items) != selected_count:
        raise _plan_error(f"counts.{_RECONCILIATION_KIND}")

    rec_event_ids = {
        item.get("event_id")
        for item in reconciliation_items
        if isinstance(item.get("event_id"), str)
    }
    rec_refs = {
        ref
        for item in reconciliation_items
        if isinstance(item.get("refs"), list)
        for ref in item["refs"]
        if isinstance(ref, str)
    }
    rec_record_ids = {row["record_id"] for row in build.rows if row.get("ref") in rec_refs}
    for transaction in plan.get("transactions", []):
        if not isinstance(transaction, dict):
            continue
        record_ids = transaction.get("record_ids")
        if transaction.get("decision_id") in rec_event_ids or (
            isinstance(record_ids, list)
            and any(record_id in rec_record_ids for record_id in record_ids)
        ):
            raise _plan_error("transactions")

    try:
        recomputed = _import_reconciliation().summarize(items)
    except Problem:
        raise _plan_error(_RECONCILIATION_KIND) from None
    except TypeError, ValueError, KeyError:
        raise _plan_error(_RECONCILIATION_KIND) from None
    if not isinstance(recomputed, dict):
        raise _plan_error(_RECONCILIATION_KIND)
    if type(recomputed.get("items")) is not int or recomputed.get("items") != selected_count:
        raise _plan_error(_RECONCILIATION_KIND)
    try:
        if canonical(summary) != canonical(recomputed):
            raise _plan_error(_RECONCILIATION_KIND)
    except ValueError:
        raise _plan_error(_RECONCILIATION_KIND) from None


def _validate_plan(
    plan: Any,
    build: BatchBuild,
    *,
    loaded: _LoadedV2Decisions,
    ledger_digest: str,
    partial: bool,
) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise _plan_error("plan")
    plan_keys = frozenset(plan)
    if not plan_keys >= _PLAN_KEYS:
        raise _plan_error("plan")
    if not plan_keys <= (_PLAN_KEYS | _PLAN_OPTIONAL_KEYS):
        raise _plan_error("plan")
    if plan.get("schema") != PLAN_SCHEMA:
        raise _plan_error("schema")
    if plan.get("ledger_digest") != ledger_digest:
        raise _plan_error("ledger_digest")
    if plan.get("rules_ref") != loaded.rules_ref:
        raise _plan_error("rules_ref")
    if plan.get("rules_digest") != loaded.rules_digest:
        raise _plan_error("rules_digest")
    counts = plan.get("counts")
    if not isinstance(counts, dict):
        raise _plan_error("counts")
    for key in _COUNT_KEYS:
        value = counts.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise _plan_error("counts")
    if _RECONCILIATION_KIND in counts:
        value = counts[_RECONCILIATION_KIND]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise _plan_error("counts")
    evidence = plan.get("evidence")
    if not isinstance(evidence, list) or len(evidence) != len(build.rows):
        raise _plan_error("evidence")
    for source_row, entry in zip(build.rows, evidence, strict=True):
        if not isinstance(entry, dict):
            raise _plan_error("evidence")
        if entry.get("record_id") != source_row["record_id"]:
            raise _plan_error("evidence.record_id")
        if entry.get("ref") != source_row["ref"]:
            raise _plan_error("evidence.ref")
        if entry.get("status") not in ("selected", "deferred"):
            raise _plan_error("evidence.status")
        if not isinstance(entry.get("causes"), list) or not all(
            isinstance(item, str) for item in entry["causes"]
        ):
            raise _plan_error("evidence.causes")
        if not isinstance(entry.get("closure_from"), list) or not all(
            isinstance(item, str) for item in entry["closure_from"]
        ):
            raise _plan_error("evidence.closure_from")
        if type(entry.get("readback_frozen")) is not bool:
            raise _plan_error("evidence.readback_frozen")

    items = plan.get("items")
    if not isinstance(items, list):
        raise _plan_error("items")
    seen_items: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            raise _plan_error("items")
        event_id = item.get("event_id")
        item_id = item.get("item_id")
        if not isinstance(event_id, str) or not isinstance(item_id, str):
            raise _plan_error("items")
        item_key = (event_id, item_id)
        if item_key in seen_items:
            raise _plan_error("items")
        seen_items.add(item_key)

    _validate_reconciliation_extension(plan, items, counts, build)

    selected = plan.get("selected")
    deferred = plan.get("deferred")
    if not isinstance(selected, list) or not isinstance(deferred, list):
        raise _plan_error("selected")
    for entry in deferred:
        if not isinstance(entry, dict):
            raise _plan_error("deferred")
    transactions = plan.get("transactions")
    if not isinstance(transactions, list):
        raise _plan_error("transactions")
    seen_external: set[str] = set()
    for transaction in transactions:
        if not isinstance(transaction, dict):
            raise _plan_error("transactions")
        external_id = transaction.get("external_id")
        if not isinstance(external_id, str) or external_id == "":
            raise _plan_error("transactions.external_id")
        if external_id in seen_external:
            raise _plan_error("transactions.external_id")
        seen_external.add(external_id)
        decision_id = transaction.get("decision_id")
        if not isinstance(decision_id, str) or decision_id == "":
            raise _plan_error("transactions.decision_id")
    if len(transactions) != counts["transactions"]:
        raise _plan_error("counts.transactions")
    if partial:
        if plan.get("mode") != "partial":
            raise _plan_error("mode")
    else:
        if plan.get("mode") != "strict":
            raise _plan_error("mode")
        if deferred or counts["deferred_events"]:
            raise _plan_error("deferred")
    if len(transactions) > 0 and counts["selected_events"] == 0:
        raise _plan_error("counts.selected_events")
    return plan


def _safe_event_ref(value: Any) -> str:
    if (
        isinstance(value, str)
        and len(value) <= cli_mod._MAX_SAFE_REF_LEN
        and _V2_EVENT_SAFE_RE.match(value) is not None
    ):
        return value
    return ""


def _deferred_diagnostics(plan: dict[str, Any]) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in plan["deferred"]:
        event_id = entry.get("event_id")
        ref = _safe_event_ref(event_id)
        raw_causes = entry.get("causes")
        causes = (
            [item for item in raw_causes if item in _DEFERRED_CAUSES]
            if isinstance(raw_causes, list)
            else []
        )
        if causes:
            diagnostic_codes = [("causes", cause) for cause in sorted(set(causes))]
        elif entry.get("readback_frozen") is True:
            diagnostic_codes = [("readback_frozen", "readback_frozen")]
        elif isinstance(entry.get("closure_from"), list) and entry["closure_from"]:
            diagnostic_codes = [("closure_from", "dependency_closure")]
        else:
            diagnostic_codes = [("causes", "deferred_event")]
        for field_name, code in diagnostic_codes:
            marker = (ref, code)
            if marker in seen and ref != "":
                continue
            seen.add(marker)
            diagnostics.append(
                {
                    "code": code,
                    "ref": ref,
                    "field": field_name,
                    "shard": 0,
                    "line": 0,
                    "hint": _CAUSE_HINTS.get(code, _CAUSE_HINTS["deferred_event"]),
                }
            )
    return diagnostics


def _plan_status(plan: dict[str, Any], *, partial: bool) -> str:
    has_transactions = bool(plan["transactions"])
    deferred_events = plan["counts"]["deferred_events"]
    if has_transactions:
        if partial and deferred_events > 0:
            return "partial"
        return "passed"
    if partial and deferred_events > 0:
        # A partial plan that still has pending events is not a complete
        # nothing_to_import resolution; keep the pending status explicit.
        return "partial"
    return "nothing_to_import"


def _mode_label(partial: bool) -> str:
    return "partial" if partial else "strict"


def _deferred_state_summary(plan: dict[str, Any]) -> dict[str, Any]:
    causes: dict[str, int] = {cause: 0 for cause in sorted(_DEFERRED_CAUSES)}
    readback_frozen = 0
    dependency_deferred = 0
    for entry in plan["deferred"]:
        raw_causes = entry.get("causes")
        if isinstance(raw_causes, list):
            for cause in raw_causes:
                if cause in causes:
                    causes[cause] += 1
        if entry.get("readback_frozen") is True:
            readback_frozen += 1
        closure_from = entry.get("closure_from")
        if isinstance(closure_from, list) and closure_from:
            dependency_deferred += 1
    return {
        "causes": causes,
        "readback_frozen": readback_frozen,
        "dependency_deferred": dependency_deferred,
    }


def _resolved_v2_csv_bytes(
    build: BatchBuild,
    plan: dict[str, Any],
) -> bytes:
    item_lookup: dict[tuple[str, str], dict[str, Any]] = {}
    for item in plan["items"]:
        item_lookup[(item["event_id"], item["item_id"])] = item
    deferred_causes: dict[str, list[str]] = {}
    for entry in plan["deferred"]:
        event_id = entry.get("event_id")
        raw_causes = entry.get("causes")
        if isinstance(event_id, str) and isinstance(raw_causes, list):
            deferred_causes[event_id] = [str(item) for item in raw_causes if isinstance(item, str)]

    columns = list(RECORD_COLUMNS) + list(_RESOLVED_V2_COLUMNS)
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
    for source_row, evidence in zip(build.rows, plan["evidence"], strict=True):
        event_id = evidence.get("event_id", "")
        item_id = evidence.get("item_id", "")
        event_id_text = event_id if isinstance(event_id, str) else ""
        item_id_text = item_id if isinstance(item_id, str) else ""
        item = item_lookup.get((event_id_text, item_id_text), {})
        item_kind = item.get("kind", "") if isinstance(item, dict) else ""
        external_id = item.get("external_id", "") if isinstance(item, dict) else ""
        status = evidence.get("status", "")
        raw_causes = evidence.get("causes")
        if isinstance(raw_causes, list):
            causes_list = [str(item) for item in raw_causes if isinstance(item, str)]
        else:
            causes_list = deferred_causes.get(event_id_text, [])
        closure_raw = evidence.get("closure_from")
        closure_list = (
            [str(item) for item in closure_raw if isinstance(item, str)]
            if isinstance(closure_raw, list)
            else []
        )
        readback_frozen = evidence.get("readback_frozen")
        cells = [source_row[column] for column in RECORD_COLUMNS]
        cells.extend(
            [
                event_id_text,
                item_id_text,
                item_kind if isinstance(item_kind, str) else "",
                status if isinstance(status, str) else "",
                ",".join(sorted(set(causes_list))),
                ",".join(sorted(set(closure_list))),
                "true" if readback_frozen is True else "false",
                external_id if isinstance(external_id, str) else "",
            ]
        )
        writer.writerow(cells)
    return buffer.getvalue().encode("utf-8")


def _transactions_jsonl(transactions: list[dict[str, Any]]) -> bytes:
    try:
        return b"".join((canonical(tx) + "\n").encode("utf-8") for tx in transactions)
    except ValueError:
        raise Problem("plan_contract", 6, field="transactions") from None


def _items_report_bytes(
    build: BatchBuild,
    revision_id: str,
    mode: str,
    plan: dict[str, Any],
) -> bytes:
    payload: dict[str, Any] = {
        "schema": V2_ITEMS_SCHEMA,
        "batch_id": build.batch_id,
        "revision_id": revision_id,
        "mode": mode,
        "counts": plan["counts"],
        "evidence": plan["evidence"],
        "items": plan["items"],
        "selected": plan["selected"],
        "deferred": plan["deferred"],
    }
    if _RECONCILIATION_KIND in plan:
        payload[_RECONCILIATION_KIND] = plan[_RECONCILIATION_KIND]
    return (canonical(payload) + "\n").encode("utf-8")


def _review_report_bytes(
    build: BatchBuild,
    *,
    revision_id: str,
    ledger_digest: str,
    rules_ref: str,
    rules_digest: str,
    expect_history: str,
    mode: str,
    status: str,
    plan: dict[str, Any],
    plan_digest: str,
    diagnostics: list[dict[str, Any]],
) -> bytes:
    report: dict[str, Any] = {
        "schema": V2_REVIEW_SCHEMA,
        "batch_id": build.batch_id,
        "revision_id": revision_id,
        "ledger_digest": ledger_digest,
        "rules_ref": rules_ref,
        "rules_digest": rules_digest,
        "parent_history_digest": expect_history,
        "mode": mode,
        "status": status,
        "counts": plan["counts"],
        "plan_digest": plan_digest,
        "diagnostics": diagnostics,
        "artifacts": ["resolved.csv", "items.json", "transactions.jsonl"],
    }
    if _RECONCILIATION_KIND in plan:
        report[_RECONCILIATION_KIND] = plan[_RECONCILIATION_KIND]
    return (canonical(report) + "\n").encode("utf-8")


def _reconcile_v2_bytes(
    transactions: list[dict[str, Any]],
    plan_items: list[dict[str, Any]],
) -> bytes:
    item_by_external: dict[str, str] = {}
    for item in plan_items:
        item_id = item.get("item_id")
        if not isinstance(item_id, str):
            continue
        outputs = item.get("outputs")
        if isinstance(outputs, list):
            for output in outputs:
                if isinstance(output, dict) and isinstance(output.get("external_id"), str):
                    external_id = output["external_id"]
                    if external_id:
                        item_by_external[external_id] = item_id
        external_id = item.get("external_id")
        if isinstance(external_id, str) and external_id:
            item_by_external[external_id] = item_id
        external_ids = item.get("external_ids")
        if isinstance(external_ids, list):
            for value in external_ids:
                if isinstance(value, str) and value:
                    item_by_external[value] = item_id
    lines: list[bytes] = []
    for row_number, tx in enumerate(transactions, start=2):
        external_id = tx.get("external_id", "")
        record: dict[str, Any] = {"row": row_number}
        record.update(tx)
        if isinstance(external_id, str) and external_id in item_by_external:
            record["item_id"] = item_by_external[external_id]
        try:
            lines.append((canonical(record) + "\n").encode("utf-8"))
        except ValueError:
            raise Problem("plan_contract", 6, field="transactions") from None
    return b"".join(lines)


def _checksums_v2_bytes(
    build: BatchBuild,
    *,
    revision_id: str,
    ledger_digest: str,
    history_digest: str,
    history_parent: str,
    status: str,
    mode: str,
    counts: dict[str, Any],
    files: dict[str, bytes],
) -> bytes:
    entries: dict[str, Any] = {}
    for name in sorted(files):
        payload = files[name]
        entries[name] = {
            "sha256": _sha256_bytes(payload),
            "bytes": len(payload),
        }
    checksums = {
        "schema": V2_CHECKSUMS_SCHEMA,
        "batch_id": build.batch_id,
        "revision_id": revision_id,
        "ledger_digest": ledger_digest,
        "history_digest": history_digest,
        "history_parent": history_parent,
        "mode": mode,
        "status": status,
        "counts": counts,
        "files": entries,
    }
    return (canonical(checksums) + "\n").encode("utf-8")


def _revision_id_v2(
    build: BatchBuild,
    *,
    ledger_digest: str,
    loaded: _LoadedV2Decisions,
    mode: str,
    plan: dict[str, Any],
    parent_history_digest: str,
) -> str:
    decision_strings = sorted(canonical(event) for event in loaded.events)
    return digest(
        {
            "schema": V2_REVISION_SCHEMA,
            "contract": V2_EXPORT_CONTRACT,
            "batch_id": build.batch_id,
            "ledger_digest": ledger_digest,
            "header": loaded.header,
            "decisions_digest": digest(decision_strings),
            "mode": mode,
            "parent_history_digest": parent_history_digest,
            "plan_digest": digest(plan),
            "options": {
                "timezone": TARGET_TIMEZONE,
                "parser_version": batch_mod.PARSER_VERSION,
                "plan_schema": PLAN_SCHEMA,
                "rules_digest": loaded.rules_digest,
            },
        }
    )


# ---------------------------------------------------------------------------
# Shared v2 evaluation
# ---------------------------------------------------------------------------


def _load_history_baseline(
    history_mod: Any,
    root: str,
    namespace: str,
    expect_history: str,
) -> tuple[Any, str, bool]:
    """Return (state to plan against, current head, replay_candidate).

    Fresh work must pin the current head.  Only an expected digest that is an
    ancestor of the current head may be reconstructed, and that path is then
    accepted solely if an already-issued commit proves the exact same revision
    and artifacts (checked separately before any review or export is written).
    """
    head_state = history_mod.load_state(root, namespace)
    head_digest = getattr(head_state, "history_digest", "")
    if not isinstance(head_digest, str) or _HEX64_RE.fullmatch(head_digest) is None:
        raise Problem("history_invalid", 5, field="history_digest")
    if expect_history == head_digest:
        return head_state, head_digest, False
    loader = getattr(history_mod, "load_state_at", None)
    if loader is None:
        raise Problem("history_baseline_mismatch", 4, field="expect_history")
    ancestor_state = loader(root, namespace, expect_history)
    return ancestor_state, head_digest, True


def _events_use_new_expression(events: list[dict[str, Any]]) -> bool:
    for event in events:
        items = event.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("kind") in _RECONCILIATION_EXTENSIONS:
                return True
            if "independence" in item:
                return True
    return False


def _evaluate_v2(args: argparse.Namespace) -> _V2Plan:
    if getattr(args, "draft", False):
        raise Problem("invalid_arguments", 2, field="draft")
    _require_option(args, "rules")
    _require_option(args, "history")
    expect_history = _require_option(args, "expect_history")
    if _HEX64_RE.fullmatch(expect_history) is None:
        raise Problem("invalid_arguments", 2, field="expect_history")

    storage.reject_overlap(args.input, args.batch, what="batch")
    _reject_overlapping_history(args)

    build = rebuild_batch(args.input, args.batch, args.expect_batch)
    ledger, ledger_digest = cli_mod._read_ledger(args.ledger)
    ledger_mod = _import_ledger()
    ledger_mod.validate_ledger(ledger)
    namespace = ledger.get("ledger_namespace")
    if not isinstance(namespace, str) or namespace == "":
        raise Problem("invalid_ledger", 2, field="ledger_namespace")
    rules_digest = _load_rules_digest(args.rules)
    planning = _import_planning()
    loaded = _load_decisions_v2(
        args.decisions,
        expected_batch_id=build.batch_id,
        ledger_digest=ledger_digest,
        rules_digest=rules_digest,
        planning=planning,
    )
    history_mod = _import_history()
    history_state, history_head_digest, replay_candidate = _load_history_baseline(
        history_mod,
        args.history,
        namespace,
        expect_history,
    )

    partial = bool(getattr(args, "partial", False))
    mode = _mode_label(partial)

    def evaluate(*, legacy: bool = False) -> tuple[dict[str, Any], str]:
        plan_args: dict[str, Any] = {
            "partial": partial,
            "header": loaded.header,
            "batch_id": build.batch_id,
        }
        if legacy:
            plan_args["_legacy_candidates"] = True
        plan_raw = planning.plan(
            [dict(row) for row in build.rows],
            [dict(event) for event in loaded.events],
            ledger,
            history_state,
            **plan_args,
        )
        plan = _validate_plan(
            plan_raw,
            build,
            loaded=loaded,
            ledger_digest=ledger_digest,
            partial=partial,
        )
        if replay_candidate and not plan["transactions"]:
            # Zero-row exports have no issued history commit to replay and must
            # always pin the current history head.
            raise Problem("history_baseline_mismatch", 4, field="expect_history")
        revision_id = _revision_id_v2(
            build,
            ledger_digest=ledger_digest,
            loaded=loaded,
            mode=mode,
            plan=plan,
            parent_history_digest=expect_history,
        )
        return plan, revision_id

    plan, revision_id = evaluate()
    if replay_candidate and partial and not _events_use_new_expression(loaded.events):
        issued = history_mod.issued_revision_at(
            args.history,
            namespace,
            expect_history,
            build.batch_id,
        )
        if (
            isinstance(issued, str)
            and _HEX64_RE.fullmatch(issued) is not None
            and revision_id != issued
        ):
            try:
                legacy_plan, legacy_revision = evaluate(legacy=True)
            except Problem:
                pass
            else:
                if legacy_revision == issued:
                    plan, revision_id = legacy_plan, legacy_revision

    status = _plan_status(plan, partial=partial)
    diagnostics = _deferred_diagnostics(plan) if plan["deferred"] else []
    plan_digest = digest(plan)
    return _V2Plan(
        build=build,
        ledger=ledger,
        loaded=loaded,
        plan=plan,
        revision_id=revision_id,
        ledger_digest=ledger_digest,
        rules_digest=rules_digest,
        namespace=namespace,
        plan_digest=plan_digest,
        mode=mode,
        status=status,
        diagnostics=diagnostics,
        has_transactions=bool(plan["transactions"]),
        history_state=history_state,
        history_head_digest=history_head_digest,
        replay_candidate=replay_candidate,
    )


def _render_v2_transactions(
    transactions: list[dict[str, Any]],
    ledger: dict[str, Any],
) -> tuple[bytes, dict[str, Any]]:
    if not transactions:
        return b"", {}
    ledger_mod = _import_ledger()
    v1_ledger = ledger_mod.project_ledger_v1(ledger)
    rendered = firefly.render(transactions, v1_ledger)
    if (
        not isinstance(rendered, (tuple, list))
        or len(rendered) != 2
        or not isinstance(rendered[0], (bytes, bytearray))
        or not isinstance(rendered[1], dict)
    ):
        raise Problem("render_contract", 6, field="render")
    rendered_csv = bytes(rendered[0])
    rendered_config = rendered[1]
    try:
        canonical(rendered_config)
    except ValueError:
        raise Problem("render_contract", 6, field="config") from None
    return rendered_csv, rendered_config


def _review_files(evaluated: _V2Plan, *, expect_history: str) -> dict[str, bytes]:
    build = evaluated.build
    loaded = evaluated.loaded
    plan = evaluated.plan
    return {
        "report.json": _review_report_bytes(
            build,
            revision_id=evaluated.revision_id,
            ledger_digest=evaluated.ledger_digest,
            rules_ref=loaded.rules_ref,
            rules_digest=loaded.rules_digest,
            expect_history=expect_history,
            mode=evaluated.mode,
            status=evaluated.status,
            plan=plan,
            plan_digest=evaluated.plan_digest,
            diagnostics=evaluated.diagnostics,
        ),
        "resolved.csv": _resolved_v2_csv_bytes(build, plan),
        "items.json": _items_report_bytes(
            build,
            evaluated.revision_id,
            evaluated.mode,
            plan,
        ),
        "transactions.jsonl": _transactions_jsonl(plan["transactions"]),
    }


def _export_payload(evaluated: _V2Plan) -> dict[str, bytes]:
    transactions = evaluated.plan["transactions"]
    rendered_csv, rendered_config = _render_v2_transactions(transactions, evaluated.ledger)
    reconcile_bytes = _reconcile_v2_bytes(transactions, evaluated.plan["items"])
    if not transactions:
        return {"reconcile.jsonl": reconcile_bytes}
    return {
        "transactions.csv": rendered_csv,
        "import.json": (canonical(rendered_config) + "\n").encode("utf-8"),
        "reconcile.jsonl": reconcile_bytes,
    }


def _verify_issued_replay(
    history_mod: Any,
    args: argparse.Namespace,
    evaluated: _V2Plan,
    expect_history: str,
) -> None:
    """Prove an ancestor baseline is an exact issued replay before publishing.

    ``record_export`` never appends here because ``expect_history`` is not the
    current head; it either returns ``reused=True`` for the identical issued
    revision/artifacts or raises a baseline/replay conflict.
    """
    commit = history_mod.record_export(
        args.history,
        evaluated.namespace,
        expect_history=expect_history,
        batch_id=evaluated.build.batch_id,
        revision_id=evaluated.revision_id,
        items=_history_issue_items(
            history_mod,
            evaluated.plan,
            evaluated.build,
            evaluated.loaded,
        ),
        recorded_at="1970-01-01T00:00:00+00:00",
        export_files=_export_payload(evaluated),
    )
    if not bool(getattr(commit, "reused", False)):
        raise Problem("history_baseline_mismatch", 4, field="expect_history")


# ---------------------------------------------------------------------------
# validate / export
# ---------------------------------------------------------------------------


def cmd_validate(args: argparse.Namespace) -> dict[str, Any]:
    dry_run = bool(getattr(args, "dry_run", False))
    evaluated = _evaluate_v2(args)
    expect_history = _require_option(args, "expect_history")
    if evaluated.replay_candidate:
        _verify_issued_replay(
            _import_history(),
            args,
            evaluated,
            expect_history,
        )
    artifacts = [
        f"reviews/{evaluated.revision_id}/report.json",
        f"reviews/{evaluated.revision_id}/resolved.csv",
        f"reviews/{evaluated.revision_id}/items.json",
        f"reviews/{evaluated.revision_id}/transactions.jsonl",
    ]
    data: dict[str, Any] = {
        "reused": False,
        "dry_run": dry_run,
        "replay": evaluated.replay_candidate,
        "mode": evaluated.mode,
        "plan_digest": evaluated.plan_digest,
        "parent_history_digest": expect_history,
        "deferred": _deferred_state_summary(evaluated.plan),
    }
    if dry_run:
        return cli_mod._envelope(
            "validate",
            evaluated.status,
            0,
            batch_id=evaluated.build.batch_id,
            revision_id=evaluated.revision_id,
            counts=evaluated.plan["counts"],
            diagnostics=evaluated.diagnostics,
            artifacts=[],
            data=data,
        )
    review_files = _review_files(evaluated, expect_history=expect_history)
    reused = cli_mod._publish_review(
        args.batch,
        evaluated.revision_id,
        review_files,
    )
    data["reused"] = reused
    return cli_mod._envelope(
        "validate",
        evaluated.status,
        0,
        batch_id=evaluated.build.batch_id,
        revision_id=evaluated.revision_id,
        counts=evaluated.plan["counts"],
        diagnostics=evaluated.diagnostics,
        artifacts=artifacts,
        data=data,
    )


def _history_issue_items(
    history_mod: Any,
    plan: dict[str, Any],
    build: BatchBuild,
    loaded: _LoadedV2Decisions,
) -> list[dict[str, Any]]:
    anchor_by_item: dict[tuple[str, str], str] = {}
    for event in loaded.events:
        event_id = event.get("decision_id")
        raw_items = event.get("items")
        if not isinstance(event_id, str) or not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if (
                isinstance(item, dict)
                and item.get("kind") == "new"
                and isinstance(item.get("item_id"), str)
                and isinstance(item.get("anchor"), str)
            ):
                anchor_by_item[(event_id, item["item_id"])] = item["anchor"]

    record_by_ref = {row["ref"]: row["record_id"] for row in build.rows}
    external_to_issue: dict[str, tuple[str, str, str]] = {}
    for item in plan["items"]:
        if not isinstance(item, dict):
            continue
        event_id = item.get("event_id")
        item_id = item.get("item_id")
        if not isinstance(event_id, str) or not isinstance(item_id, str):
            continue
        outputs: list[tuple[str, str]] = []
        raw_outputs = item.get("outputs")
        if isinstance(raw_outputs, list):
            for output in raw_outputs:
                if not isinstance(output, dict):
                    continue
                external_id = output.get("external_id")
                part = output.get("part", "")
                if not isinstance(external_id, str) or not external_id:
                    continue
                if not isinstance(part, str):
                    raise Problem("plan_contract", 6, field="items.outputs")
                outputs.append((external_id, part))
        if not outputs:
            listed: list[str] = []
            single = item.get("external_id")
            if isinstance(single, str) and single:
                listed.append(single)
            external_ids = item.get("external_ids")
            if isinstance(external_ids, list):
                listed.extend(value for value in external_ids if isinstance(value, str) and value)
            outputs = [(external_id, "") for external_id in listed]
        if not outputs:
            continue
        anchor_record_id = item.get("anchor_record_id")
        if not isinstance(anchor_record_id, str) or anchor_record_id == "":
            anchor_ref = anchor_by_item.get((event_id, item_id))
            anchor_record_id = record_by_ref.get(anchor_ref, "") if anchor_ref else ""
        if not anchor_record_id:
            continue
        for external_id, part in outputs:
            if external_id in external_to_issue:
                raise Problem("plan_contract", 6, field="items.outputs")
            external_to_issue[external_id] = (anchor_record_id, item_id, part)

    rows_by_record_id = {row["record_id"]: row for row in build.rows}
    issue_items: list[dict[str, Any]] = []
    for transaction in plan["transactions"]:
        external_id = transaction.get("external_id")
        if not isinstance(external_id, str) or external_id not in external_to_issue:
            raise Problem("plan_contract", 6, field="transactions")
        anchor_record_id, item_id, part = external_to_issue[external_id]
        record_ids = transaction.get("record_ids")
        if not isinstance(record_ids, list) or not all(
            isinstance(record_id, str) for record_id in record_ids
        ):
            raise Problem("plan_contract", 6, field="transactions.record_ids")
        source_evidence: list[dict[str, str]] = []
        for record_id in record_ids:
            row = rows_by_record_id.get(record_id)
            if row is None:
                raise Problem("plan_contract", 6, field="transactions.record_ids")
            source_evidence.append(row)
        issue_items.append(
            history_mod.make_issue_item(
                transaction,
                anchor_record_id=anchor_record_id,
                item_id=item_id,
                part=part or None,
                source_evidence=source_evidence,
            )
        )
    return issue_items


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    evaluated = _evaluate_v2(args)
    expect_history = _require_option(args, "expect_history")
    expect_revision = _require_option(args, "expect_revision")
    if expect_revision != evaluated.revision_id:
        raise Problem("revision_mismatch", 4, field="expect_revision")

    build = evaluated.build
    loaded = evaluated.loaded
    plan = evaluated.plan
    transactions = plan["transactions"]
    has_transactions = bool(transactions)
    replay = evaluated.replay_candidate
    export_payload = _export_payload(evaluated)

    history_mod = _import_history()
    history_digest = expect_history
    history_parent = expect_history
    history_reused = False
    if has_transactions:
        issue_items = _history_issue_items(history_mod, plan, build, loaded)
        recorded_at = getattr(args, "recorded_at", None)
        if not isinstance(recorded_at, str) or recorded_at == "":
            recorded_at = _utc_now_iso()
        commit = history_mod.record_export(
            args.history,
            evaluated.namespace,
            expect_history=expect_history,
            batch_id=build.batch_id,
            revision_id=evaluated.revision_id,
            items=issue_items,
            recorded_at=recorded_at,
            export_files=export_payload,
        )
        if replay and not bool(getattr(commit, "reused", False)):
            raise Problem("history_baseline_mismatch", 4, field="expect_history")
        history_digest = commit.history_digest
        history_reused = bool(commit.reused)
        parent = getattr(commit, "previous_history_digest", expect_history)
        if isinstance(parent, str) and parent:
            history_parent = parent
        export_files: dict[str, bytes] = dict(export_payload)
        export_status = "partial" if evaluated.status == "partial" else "exported"
    else:
        export_files = export_payload
        export_status = evaluated.status

    checksums_bytes = _checksums_v2_bytes(
        build,
        revision_id=evaluated.revision_id,
        ledger_digest=evaluated.ledger_digest,
        history_digest=history_digest,
        history_parent=history_parent,
        status=export_status,
        mode=evaluated.mode,
        counts=plan["counts"],
        files=export_files,
    )
    export_files["checksums.json"] = checksums_bytes
    reused = cli_mod._publish_export(args.batch, evaluated.revision_id, export_files)
    if has_transactions:
        official_artifacts = (
            []
            if replay
            else [
                f"exports/{evaluated.revision_id}/transactions.csv",
                f"exports/{evaluated.revision_id}/import.json",
            ]
        )
        artifacts = [
            f"exports/{evaluated.revision_id}/transactions.csv",
            f"exports/{evaluated.revision_id}/import.json",
            f"exports/{evaluated.revision_id}/reconcile.jsonl",
            f"exports/{evaluated.revision_id}/checksums.json",
        ]
    else:
        official_artifacts = []
        artifacts = [
            f"exports/{evaluated.revision_id}/reconcile.jsonl",
            f"exports/{evaluated.revision_id}/checksums.json",
        ]
    return cli_mod._envelope(
        "export",
        export_status,
        0,
        batch_id=build.batch_id,
        revision_id=evaluated.revision_id,
        counts=plan["counts"],
        diagnostics=evaluated.diagnostics,
        artifacts=artifacts,
        data={
            "reused": reused,
            "replay": replay,
            "reupload_allowed": bool(not replay and has_transactions),
            "official_artifacts": official_artifacts,
            "mode": evaluated.mode,
            "plan_digest": evaluated.plan_digest,
            "parent_history_digest": expect_history,
            "history_digest": history_digest,
            "history_reused": history_reused,
            "deferred": _deferred_state_summary(plan),
        },
    )


# ---------------------------------------------------------------------------
# ledger-digest --v2 and history lifecycle
# ---------------------------------------------------------------------------


def cmd_ledger_digest_v2(args: argparse.Namespace) -> dict[str, Any]:
    ledger, ledger_digest = cli_mod._read_ledger(args.ledger)
    ledger_mod = _import_ledger()
    ledger_mod.validate_ledger(ledger)
    return cli_mod._envelope(
        "ledger-digest",
        "ok",
        0,
        counts={},
        artifacts=[],
        data={"ledger_digest": ledger_digest},
    )


def _load_v2_ledger_namespace(
    ledger_path: str,
) -> tuple[dict[str, Any], str, str]:
    ledger, ledger_digest = cli_mod._read_ledger(ledger_path)
    ledger_mod = _import_ledger()
    ledger_mod.validate_ledger(ledger)
    namespace = ledger.get("ledger_namespace")
    if not isinstance(namespace, str) or namespace == "":
        raise Problem("invalid_ledger", 2, field="ledger_namespace")
    return ledger, ledger_digest, namespace


def _state_history_digest(state: Any, history_mod: Any, root: str, namespace: str) -> str:
    value = getattr(state, "history_digest", None)
    if isinstance(value, str) and value:
        return value
    value = getattr(state, "digest", None)
    if isinstance(value, str) and value:
        return value
    head = history_mod.head_digest(root, namespace)
    if isinstance(head, str):
        return head
    raise Problem("history_invalid", 5, field="history")


def _state_items_summary(state: Any) -> list[dict[str, Any]]:
    raw_items = getattr(state, "items", None)
    if not isinstance(raw_items, dict):
        return []
    summary: list[dict[str, Any]] = []
    for external_id in sorted(raw_items):
        item = raw_items[external_id]
        entry: dict[str, Any] = {"external_id": str(external_id)}
        for name in (
            "status",
            "freeze_reason",
            "item_id",
            "part",
            "decision_id",
            "anchor_record_id",
            "last_issued_at",
            "last_history_digest",
            "retry_count",
            "batch_id",
            "revision_id",
            "group_id",
            "fingerprint",
        ):
            value = getattr(item, name, None)
            if value is None and isinstance(item, dict):
                value = item.get(name)
            if isinstance(value, (str, int, bool)) and value != "":
                entry[name] = value
            elif isinstance(value, (list, tuple)) and all(
                isinstance(element, str) for element in value
            ):
                entry[name] = list(value)
        summary.append(entry)
    return summary


def _reject_history_overlap(args: argparse.Namespace, *paths: str) -> None:
    for path in paths:
        if storage.paths_overlap(args.history, path):
            raise Problem("path_overlap", 7, field="history")


def cmd_history_init(args: argparse.Namespace) -> dict[str, Any]:
    history_mod = _import_history()
    ledger, ledger_digest, namespace = _load_v2_ledger_namespace(args.ledger)
    del ledger, ledger_digest
    _reject_history_overlap(args, args.ledger)
    mode = args.mode
    if mode not in ("empty", "legacy"):
        raise Problem("history_invalid", 2, field="mode")
    legacy_receipts: Any = ()
    if hasattr(args, "legacy_receipts"):
        _reject_history_overlap(args, args.legacy_receipts)
        legacy_receipts = _read_strict_json_file(
            args.legacy_receipts,
            max_bytes=MAX_LEGACY_RECEIPTS_BYTES,
            field="legacy_receipts",
            invalid_code="history_invalid",
            invalid_exit=5,
        )
    state = history_mod.initialize(
        args.history,
        namespace,
        mode=mode,
        recorded_at=args.recorded_at,
        legacy_receipts=legacy_receipts,
    )
    history_digest = _state_history_digest(state, history_mod, args.history, namespace)
    items_summary = _state_items_summary(state)
    return cli_mod._envelope(
        "history-init",
        "initialized",
        0,
        counts={"items": len(items_summary)},
        artifacts=[],
        data={
            "history_digest": history_digest,
            "mode": mode,
            "legacy": bool(getattr(state, "legacy", mode == "legacy")),
            "sequence": getattr(state, "sequence", 0),
            "commit_count": getattr(state, "commit_count", 0),
            "items": items_summary,
        },
    )


def cmd_history_status(args: argparse.Namespace) -> dict[str, Any]:
    history_mod = _import_history()
    ledger, ledger_digest, namespace = _load_v2_ledger_namespace(args.ledger)
    del ledger, ledger_digest
    _reject_history_overlap(args, args.ledger)
    expected = getattr(args, "expect_history", "")
    if expected == "":
        expected = None
    elif _HEX64_RE.fullmatch(expected) is None:
        raise Problem("invalid_arguments", 2, field="expect_history")
    state = history_mod.load_state(
        args.history,
        namespace,
        expect_digest=expected,
    )
    history_digest = _state_history_digest(state, history_mod, args.history, namespace)
    items_summary = _state_items_summary(state)
    return cli_mod._envelope(
        "history-status",
        "ok",
        0,
        counts={"items": len(items_summary)},
        artifacts=[],
        data={
            "history_digest": history_digest,
            "mode": getattr(state, "mode", ""),
            "legacy": bool(getattr(state, "legacy", False)),
            "sequence": getattr(state, "sequence", 0),
            "commit_count": getattr(state, "commit_count", 0),
            "items": items_summary,
        },
    )


def cmd_history_readback(args: argparse.Namespace) -> dict[str, Any]:
    history_mod = _import_history()
    ledger, ledger_digest, namespace = _load_v2_ledger_namespace(args.ledger)
    del ledger, ledger_digest
    _reject_history_overlap(args, args.ledger, args.readback)
    expect_history = _require_option(args, "expect_history")
    if _HEX64_RE.fullmatch(expect_history) is None:
        raise Problem("invalid_arguments", 2, field="expect_history")
    readback = _read_strict_json_file(
        args.readback,
        max_bytes=MAX_READBACK_BYTES,
        field="readback",
        invalid_code="history_readback_invalid",
        invalid_exit=5,
    )
    if not isinstance(readback, dict):
        raise Problem("history_readback_invalid", 5, field="readback")
    recorded_at = getattr(args, "recorded_at", None)
    if not isinstance(recorded_at, str) or recorded_at == "":
        recorded_at = None
    commit = history_mod.record_readback(
        args.history,
        namespace,
        readback,
        expect_history=expect_history,
        recorded_at=recorded_at,
    )
    history_digest = getattr(commit, "history_digest", "")
    if not isinstance(history_digest, str) or _HEX64_RE.fullmatch(history_digest) is None:
        raise Problem("history_invalid", 5, field="history_digest")
    parent = getattr(commit, "previous_history_digest", expect_history)
    items_summary = _state_items_summary(getattr(commit, "state", None))
    return cli_mod._envelope(
        "history-readback",
        "recorded",
        0,
        counts={"items": len(items_summary)},
        artifacts=[],
        data={
            "history_digest": history_digest,
            "history_parent": parent if isinstance(parent, str) else "",
            "reused": bool(getattr(commit, "reused", False)),
            "sequence": getattr(commit, "sequence", 0),
            "items": items_summary,
        },
    )
