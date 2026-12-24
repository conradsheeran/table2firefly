"""Append-only local issuance history for Firefly III transactions.

History is scoped to one ``ledger_namespace`` and records immutable release
commits across batches and revisions.  An export commit records identity,
evidence attribution, business fingerprint and the parent history digest of
every issued transaction.  Issuance is not posting: only an explicit, complete
and trusted ledger readback may mark an item active or absent.

Layout under one caller-controlled ``history_root``::

    <root>/lock
    <root>/namespaces/<digest(["t2f-history-ns/1", namespace])>/
        commits/<history_digest>/manifest.json
        index.json                       # rebuildable cache, never authoritative

Each commit directory is published atomically with
``storage.publish_directory`` and is never overwritten.  All writes happen
under an exclusive cross-process lock; ``expect_history`` pins the exact parent
baseline so concurrent writers cannot both sign the same parent.  The commit
is durable before the caller publishes its export files, so a crash cannot
leave an export published without history registration.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import os
import re
import stat
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import storage
from .models import Problem, canonical, digest, load_json

HISTORY_SCHEMA = "t2f-history/1"
HISTORY_STATE_SCHEMA = "t2f-history-state/1"
HISTORY_INDEX_SCHEMA = "t2f-history-index/1"
READBACK_SCHEMA = "t2f-readback/1"
GENESIS_PARENT = "0" * 64
IDENTITY_VERSION = "t2f1"

_MAX_HISTORY_FILE_BYTES = 16 * 1024 * 1024
_MAX_COMMITS = 100_000
_MAX_TOKEN_LEN = 512
_LOCK_TIMEOUT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.01

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ORDER_PART_RE = re.compile(r"^order_[0-9a-f]{64}$")
_EXTERNAL_ID_RE = re.compile(r"^t2f[12]_[0-9a-f]{64}$")
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_BUSINESS_FIELDS: tuple[str, ...] = (
    "type",
    "source",
    "destination",
    "date",
    "book_date",
    "time_padded",
    "amount",
    "currency_code",
    "foreign_amount",
    "foreign_currency_code",
    "description",
    "category_id",
    "budget_id",
    "tags",
    "notes",
)
_STRING_BUSINESS_FIELDS: tuple[str, ...] = (
    "date",
    "book_date",
    "amount",
    "currency_code",
    "foreign_amount",
    "foreign_currency_code",
    "description",
    "category_id",
    "budget_id",
    "notes",
)
_ITEM_KEYS = frozenset(
    {
        "external_id",
        "item_id",
        "identity_version",
        "anchor_record_id",
        "decision_id",
        "record_ids",
        "business_fingerprint",
        "candidate_fingerprint",
        "weak_fingerprint",
        "evidence_fingerprints",
        "part",
    }
)
_ITEM_REQUIRED_KEYS = _ITEM_KEYS - {
    "item_id",
    "part",
    "weak_fingerprint",
    "evidence_fingerprints",
}
_READBACK_STATUSES = frozenset({"active", "absent", "conflict", "soft_deleted", "unknown"})
_STICKY_FREEZES = frozenset({"conflict", "soft_deleted"})
_READBACK_KEYS = frozenset(
    {
        "schema",
        "ledger_namespace",
        "observed_at",
        "complete",
        "trusted",
        "scope",
        "expires_at",
        "items",
    }
)
_READBACK_REQUIRED_KEYS = _READBACK_KEYS - {"expires_at"}
_READBACK_ITEM_KEYS = frozenset({"external_id", "status", "observed", "detail"})
_GENESIS_KEYS = frozenset(
    {
        "schema",
        "kind",
        "ledger_namespace",
        "sequence",
        "parent_history_digest",
        "recorded_at",
        "mode",
        "legacy_receipts",
        "history_digest",
    }
)
_ISSUE_KEYS = frozenset(
    {
        "schema",
        "kind",
        "ledger_namespace",
        "sequence",
        "parent_history_digest",
        "recorded_at",
        "batch_id",
        "revision_id",
        "items",
        "export_files",
        "history_digest",
    }
)
_READBACK_COMMIT_KEYS = frozenset(
    {
        "schema",
        "kind",
        "ledger_namespace",
        "sequence",
        "parent_history_digest",
        "recorded_at",
        "readback_digest",
        "readback",
        "history_digest",
    }
)

_FREEZE_PENDING_CODES: dict[str, str] = {
    "unknown": "history_unknown",
    "conflict": "history_conflict_readback",
    "soft_deleted": "history_soft_deleted",
    "incomplete_readback": "history_incomplete_readback",
    "untrusted_readback": "history_untrusted_readback",
    "stale_readback": "history_stale_readback",
    "expired_readback": "history_expired_readback",
    "legacy_unverified": "history_legacy_unverified",
    "future_readback": "history_future_readback",
}


def _fail(code: str, exit_code: int, field: str = "") -> None:
    raise Problem(code, exit_code, field=field)


def _valid_token(value: object, *, max_len: int = _MAX_TOKEN_LEN) -> bool:
    if not isinstance(value, str) or not value or len(value) > max_len:
        return False
    if value != value.strip():
        return False
    for char in value:
        if char in "\r\n\t":
            return False
        if unicodedata.category(char).startswith("C"):
            return False
    return True


def _require_token(
    value: object,
    *,
    field: str,
    code: str = "history_invalid",
    exit_code: int = 2,
) -> str:
    if not _valid_token(value):
        raise Problem(code, exit_code, field=field)
    assert isinstance(value, str)
    return value


def _validate_namespace(
    value: object,
    *,
    code: str = "history_invalid",
    exit_code: int = 2,
) -> str:
    return _require_token(value, field="ledger_namespace", code=code, exit_code=exit_code)


def _require_hex(
    value: object,
    *,
    field: str,
    code: str = "history_invalid",
    exit_code: int = 2,
) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise Problem(code, exit_code, field=field)
    return value


def _is_order_prefix_part(part: object) -> bool:
    return isinstance(part, str) and part.startswith("order_")


def _is_valid_order_part(part: object) -> bool:
    return isinstance(part, str) and _ORDER_PART_RE.fullmatch(part) is not None


def _parse_instant(
    value: object,
    *,
    field: str,
    code: str = "history_invalid",
    exit_code: int = 2,
) -> datetime:
    if not isinstance(value, str) or _ISO_RE.fullmatch(value) is None:
        raise Problem(code, exit_code, field=field)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise Problem(code, exit_code, field=field) from None
    if parsed.tzinfo is None:
        raise Problem(code, exit_code, field=field)
    return parsed


def _require_instant(
    value: object,
    *,
    field: str,
    code: str = "history_invalid",
    exit_code: int = 2,
) -> str:
    _parse_instant(value, field=field, code=code, exit_code=exit_code)
    assert isinstance(value, str)
    return value


def _validate_account_ref(
    value: object,
    *,
    field: str,
    code: str,
    exit_code: int,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise Problem(code, exit_code, field=field)
    keys = set(value)
    if keys == {"id"}:
        account_id = value["id"]
        if not isinstance(account_id, str) or not account_id:
            raise Problem(code, exit_code, field=field)
    elif keys == {"name", "type"}:
        name = value["name"]
        account_type = value["type"]
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(account_type, str)
            or not account_type
        ):
            raise Problem(code, exit_code, field=field)
    else:
        raise Problem(code, exit_code, field=field)
    return dict(value)


def _business_projection(
    transaction: Mapping[str, Any],
    *,
    code: str = "history_item_invalid",
    exit_code: int = 5,
) -> dict[str, Any]:
    if not isinstance(transaction, Mapping):
        raise Problem(code, exit_code, field="transaction")
    out: dict[str, Any] = {}
    for key in _BUSINESS_FIELDS:
        if key not in transaction:
            raise Problem(code, exit_code, field=key)
        out[key] = transaction[key]
    if out["type"] not in {"withdrawal", "deposit", "transfer"}:
        raise Problem(code, exit_code, field="type")
    out["source"] = _validate_account_ref(
        out["source"], field="source", code=code, exit_code=exit_code
    )
    out["destination"] = _validate_account_ref(
        out["destination"], field="destination", code=code, exit_code=exit_code
    )
    for key in _STRING_BUSINESS_FIELDS:
        if not isinstance(out[key], str):
            raise Problem(code, exit_code, field=key)
    if not out["date"]:
        raise Problem(code, exit_code, field="date")
    if not isinstance(out["time_padded"], bool):
        raise Problem(code, exit_code, field="time_padded")
    tags = out["tags"]
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise Problem(code, exit_code, field="tags")
    try:
        canonical(out)
    except ValueError:
        raise Problem(code, exit_code, field="transaction") from None
    return {key: out[key] for key in _BUSINESS_FIELDS}


def business_fingerprint(transaction: Mapping[str, Any]) -> str:
    """Return the deterministic business fingerprint of a projected transaction."""
    projection = _business_projection(transaction)
    return digest({"schema": "t2f-business/1", "fields": projection})


def candidate_fingerprint(transaction: Mapping[str, Any]) -> str:
    """Coarse overlap key used only to report candidates, never to deduplicate."""
    if not isinstance(transaction, Mapping):
        raise Problem("history_item_invalid", 5, field="transaction")
    for key in ("type", "source", "destination", "amount", "currency_code", "date"):
        if key not in transaction:
            raise Problem("history_item_invalid", 5, field=key)
    if transaction["type"] not in {"withdrawal", "deposit", "transfer"}:
        raise Problem("history_item_invalid", 5, field="type")
    source = _validate_account_ref(
        transaction["source"],
        field="source",
        code="history_item_invalid",
        exit_code=5,
    )
    destination = _validate_account_ref(
        transaction["destination"],
        field="destination",
        code="history_item_invalid",
        exit_code=5,
    )
    for key in ("amount", "currency_code", "date"):
        if not isinstance(transaction[key], str) or not transaction[key]:
            raise Problem("history_item_invalid", 5, field=key)
    date_value = transaction["date"]
    if len(date_value) < 10:
        raise Problem("history_item_invalid", 5, field="date")
    return digest(
        {
            "schema": "t2f-candidate/1",
            "type": transaction["type"],
            "source": source,
            "destination": destination,
            "amount": transaction["amount"],
            "currency_code": transaction["currency_code"],
            "date": date_value[:10],
        }
    )


def _weak_candidate_fingerprint(transaction: Mapping[str, Any]) -> str:
    if not isinstance(transaction, Mapping):
        raise Problem("history_item_invalid", 5, field="transaction")
    for key in ("type", "amount", "currency_code", "date"):
        value = transaction.get(key)
        if not isinstance(value, str) or not value:
            raise Problem("history_item_invalid", 5, field=key)
    if transaction["type"] not in {"withdrawal", "deposit", "transfer"}:
        raise Problem("history_item_invalid", 5, field="type")
    if len(transaction["date"]) < 10:
        raise Problem("history_item_invalid", 5, field="date")
    return digest(
        {
            "schema": "t2f-weak-candidate/1",
            "type": transaction["type"],
            "amount": transaction["amount"],
            "currency_code": transaction["currency_code"],
            "day": transaction["date"][:10],
        }
    )


_AMOUNT_CURRENCY_PAIRS: tuple[tuple[str, str], ...] = (
    ("actual_amount", "actual_currency"),
    ("amount", "currency"),
    ("foreign_amount", "foreign_currency"),
)


def evidence_candidate_fingerprint(evidence: Mapping[str, Any]) -> str | None:
    """Stable source-evidence overlap key aligned with planning's evidence key.

    Uses raw source evidence (never mapped account IDs) so changing the account
    mapping cannot hide a cross-original overlap.  Returns ``None`` when the
    evidence lacks enough reliable fields to build a key.
    """
    if not isinstance(evidence, Mapping):
        raise Problem("history_item_invalid", 5, field="evidence")
    source = evidence.get("source", "")
    occurred = evidence.get("occurred_at", "")
    if occurred == "":
        occurred = evidence.get("date", "")
    direction = evidence.get("direction", "")
    account_raw = evidence.get("account_raw", "")
    counterparty_raw = evidence.get("counterparty_raw", "")
    if not all(
        isinstance(value, str)
        for value in (source, occurred, direction, account_raw, counterparty_raw)
    ):
        return None
    assert isinstance(source, str)
    assert isinstance(occurred, str)
    assert isinstance(direction, str)
    assert isinstance(account_raw, str)
    assert isinstance(counterparty_raw, str)
    day = occurred[:10]
    amount = ""
    currency = ""
    for amount_field, currency_field in _AMOUNT_CURRENCY_PAIRS:
        raw_amount = evidence.get(amount_field, "")
        raw_currency = evidence.get(currency_field, "")
        if (
            isinstance(raw_amount, str)
            and raw_amount != ""
            and isinstance(raw_currency, str)
            and raw_currency != ""
        ):
            amount = raw_amount
            currency = raw_currency
            break
    if not source or not day or not amount or not currency:
        return None
    return digest(
        {
            "schema": "t2f-evidence-candidate/1",
            "source": source,
            "day": day,
            "amount": amount,
            "currency": currency,
            "direction": direction,
            "account_raw": account_raw,
            "counterparty_raw": counterparty_raw,
        }
    )


def evidence_candidate_fingerprints(
    rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    if not isinstance(rows, (list, tuple)):
        raise Problem("history_item_invalid", 5, field="source_evidence")
    fingerprints: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise Problem("history_item_invalid", 5, field="source_evidence")
        fingerprint = evidence_candidate_fingerprint(row)
        if fingerprint is not None:
            fingerprints.add(fingerprint)
    return sorted(fingerprints)


def _normalize_evidence_fingerprints(
    value: object,
    *,
    code: str = "history_item_invalid",
    exit_code: int = 5,
) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise Problem(code, exit_code, field="evidence_fingerprints")
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str) or _HEX64_RE.fullmatch(raw) is None:
            raise Problem(code, exit_code, field="evidence_fingerprints")
        seen.add(raw)
    return sorted(seen)


def identity_external_id(
    ledger_namespace: str,
    anchor_record_id: str,
    item_id: str | None = None,
    part: str | None = None,
) -> str:
    """Return the stable external id.

    Ordinary standalone items keep the three-tuple ``t2f1_`` formula with no
    ``item_id``.  Only co-anchored or multi-output items use the ``t2f2_``
    formula, with an optional movement part discriminator.
    """
    namespace = _validate_namespace(ledger_namespace)
    anchor = _require_token(anchor_record_id, field="anchor_record_id")
    if item_id is None or item_id == "":
        return "t2f1_" + digest(["t2f1", namespace, anchor])
    item = _require_token(item_id, field="item_id")
    components: list[Any] = ["t2f2", namespace, anchor, item]
    if part is not None and part != "":
        components.append(_require_token(part, field="part"))
    return "t2f2_" + digest(components)


def _expected_external_id(
    ledger_namespace: str,
    anchor_record_id: str,
    item_id: str,
    external_id: str,
    part: str = "",
) -> str:
    """Return the strict expected external id for t2f1 or t2f2 regimes."""
    if external_id.startswith("t2f2_"):
        if not item_id:
            raise Problem("history_identity_invalid", 5, field="item_id")
        return identity_external_id(
            ledger_namespace,
            anchor_record_id,
            item_id,
            part or None,
        )
    return identity_external_id(ledger_namespace, anchor_record_id)


def _normalize_record_ids(
    value: object,
    *,
    field: str = "record_ids",
    code: str = "history_item_invalid",
    exit_code: int = 5,
) -> list[str]:
    if not isinstance(value, (list, tuple)) or not value:
        raise Problem(code, exit_code, field=field)
    seen: set[str] = set()
    for raw in value:
        record_id = _require_token(
            raw,
            field=field,
            code=code,
            exit_code=exit_code,
        )
        if record_id in seen:
            raise Problem(code, exit_code, field=field)
        seen.add(record_id)
    return sorted(seen)


def make_issue_item(
    transaction: Mapping[str, Any],
    *,
    anchor_record_id: str,
    item_id: str | None = None,
    part: str | None = None,
    evidence_fingerprints: Sequence[str] | None = None,
    source_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a normalized history issue item from a projected transaction."""
    if not isinstance(transaction, Mapping):
        raise Problem("history_item_invalid", 5, field="transaction")
    external_id = transaction.get("external_id")
    if not isinstance(external_id, str) or _EXTERNAL_ID_RE.fullmatch(external_id) is None:
        raise Problem("history_item_invalid", 5, field="external_id")
    anchor = _require_token(
        anchor_record_id,
        field="anchor_record_id",
        code="history_item_invalid",
        exit_code=5,
    )
    item_token = ""
    if item_id is not None:
        item_token = _require_token(
            item_id, field="item_id", code="history_item_invalid", exit_code=5
        )
    part_token = ""
    if part is not None:
        part_token = _require_token(part, field="part", code="history_item_invalid", exit_code=5)
    decision_id = _require_token(
        transaction.get("decision_id"),
        field="decision_id",
        code="history_item_invalid",
        exit_code=5,
    )
    record_ids = _normalize_record_ids(transaction.get("record_ids"))
    fp = business_fingerprint(transaction)
    cfp = candidate_fingerprint(transaction)
    weak = _weak_candidate_fingerprint(transaction)
    evidence_keys = set(
        _normalize_evidence_fingerprints(
            evidence_fingerprints,
            code="history_item_invalid",
            exit_code=5,
        )
    )
    if source_evidence is not None:
        evidence_keys.update(evidence_candidate_fingerprints(source_evidence))
    return {
        "external_id": external_id,
        "item_id": item_token,
        "part": part_token,
        "identity_version": IDENTITY_VERSION,
        "anchor_record_id": anchor,
        "decision_id": decision_id,
        "record_ids": record_ids,
        "business_fingerprint": fp,
        "candidate_fingerprint": cfp,
        "weak_fingerprint": weak,
        "evidence_fingerprints": sorted(evidence_keys),
    }


def _normalize_item(
    item: object,
    ledger_namespace: str,
    *,
    code: str = "history_item_invalid",
    exit_code: int = 5,
) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise Problem(code, exit_code, field="item")
    for key in item:
        if key not in _ITEM_KEYS:
            raise Problem(code, exit_code, field="item")
    for key in _ITEM_REQUIRED_KEYS:
        if key not in item:
            raise Problem(code, exit_code, field=key)
    external_id = item["external_id"]
    if not isinstance(external_id, str) or _EXTERNAL_ID_RE.fullmatch(external_id) is None:
        raise Problem(code, exit_code, field="external_id")
    if item["identity_version"] != IDENTITY_VERSION:
        raise Problem(code, exit_code, field="identity_version")
    anchor = _require_token(
        item["anchor_record_id"], field="anchor_record_id", code=code, exit_code=exit_code
    )
    decision_id = _require_token(
        item["decision_id"], field="decision_id", code=code, exit_code=exit_code
    )
    item_raw = item.get("item_id", "")
    if not isinstance(item_raw, str):
        raise Problem(code, exit_code, field="item_id")
    item_token = ""
    if item_raw:
        item_token = _require_token(item_raw, field="item_id", code=code, exit_code=exit_code)
    part_raw = item.get("part", "")
    if not isinstance(part_raw, str):
        raise Problem(code, exit_code, field="part")
    part_token = ""
    if part_raw:
        part_token = _require_token(part_raw, field="part", code=code, exit_code=exit_code)
    record_ids = _normalize_record_ids(
        item["record_ids"], field="record_ids", code=code, exit_code=exit_code
    )
    fp = item["business_fingerprint"]
    cfp = item["candidate_fingerprint"]
    if not isinstance(fp, str) or _HEX64_RE.fullmatch(fp) is None:
        raise Problem(code, exit_code, field="business_fingerprint")
    if not isinstance(cfp, str) or _HEX64_RE.fullmatch(cfp) is None:
        raise Problem(code, exit_code, field="candidate_fingerprint")
    try:
        expected = _expected_external_id(
            ledger_namespace, anchor, item_token, external_id, part_token
        )
    except Problem:
        raise Problem(code, exit_code, field="external_id") from None
    if external_id != expected:
        raise Problem("history_identity_invalid", 5, field="external_id")
    weak_raw = item.get("weak_fingerprint", "")
    if not isinstance(weak_raw, str) or (weak_raw and _HEX64_RE.fullmatch(weak_raw) is None):
        raise Problem(code, exit_code, field="weak_fingerprint")
    evidence_keys = _normalize_evidence_fingerprints(
        item.get("evidence_fingerprints"),
        code=code,
        exit_code=exit_code,
    )
    return {
        "external_id": external_id,
        "item_id": item_token,
        "part": part_token,
        "identity_version": IDENTITY_VERSION,
        "anchor_record_id": anchor,
        "decision_id": decision_id,
        "record_ids": record_ids,
        "business_fingerprint": fp,
        "candidate_fingerprint": cfp,
        "weak_fingerprint": weak_raw,
        "evidence_fingerprints": evidence_keys,
    }


def _normalize_issue_items(
    items: object,
    ledger_namespace: str,
    *,
    code: str = "history_item_invalid",
    exit_code: int = 5,
) -> list[dict[str, Any]]:
    if not isinstance(items, (list, tuple)) or not items:
        raise Problem(code, exit_code, field="items")
    normalized = [
        _normalize_item(item, ledger_namespace, code=code, exit_code=exit_code) for item in items
    ]
    seen: set[str] = set()
    for item in normalized:
        if item["external_id"] in seen:
            raise Problem(code, exit_code, field="external_id")
        seen.add(item["external_id"])
    normalized.sort(key=lambda item: item["external_id"])
    return normalized


def normalize_readback(
    readback: object,
    *,
    expected_namespace: str | None = None,
) -> dict[str, Any]:
    """Validate a ``t2f-readback/1`` object and return its normalized form."""
    code = "history_readback_invalid"
    if not isinstance(readback, Mapping):
        raise Problem(code, 5, field="readback")
    for key in readback:
        if key not in _READBACK_KEYS:
            raise Problem(code, 5, field="readback")
    for key in _READBACK_REQUIRED_KEYS:
        if key not in readback:
            raise Problem(code, 5, field=key)
    if readback["schema"] != READBACK_SCHEMA:
        raise Problem(code, 5, field="schema")
    namespace = _validate_namespace(readback["ledger_namespace"], code=code, exit_code=5)
    if expected_namespace is not None:
        expected = _validate_namespace(expected_namespace, code=code, exit_code=5)
        if namespace != expected:
            raise Problem("history_namespace_mismatch", 5, field="ledger_namespace")
    observed_at = _require_instant(
        readback["observed_at"],
        field="observed_at",
        code=code,
        exit_code=5,
    )
    complete = readback["complete"]
    trusted = readback["trusted"]
    if type(complete) is not bool:
        raise Problem(code, 5, field="complete")
    if type(trusted) is not bool:
        raise Problem(code, 5, field="trusted")
    scope = readback["scope"]
    if not isinstance(scope, str) or len(scope) > 4096:
        raise Problem(code, 5, field="scope")
    expires_raw = readback.get("expires_at")
    expires_at = ""
    if expires_raw is not None and expires_raw != "":
        expires_at = _require_instant(expires_raw, field="expires_at", code=code, exit_code=5)
    raw_items = readback["items"]
    if not isinstance(raw_items, (list, tuple)):
        raise Problem(code, 5, field="items")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_item in raw_items:
        if not isinstance(raw_item, Mapping):
            raise Problem(code, 5, field="items")
        for key in raw_item:
            if key not in _READBACK_ITEM_KEYS:
                raise Problem(code, 5, field="items")
        if "external_id" not in raw_item or "status" not in raw_item:
            raise Problem(code, 5, field="items")
        external_id = raw_item["external_id"]
        if not isinstance(external_id, str) or _EXTERNAL_ID_RE.fullmatch(external_id) is None:
            raise Problem(code, 5, field="external_id")
        if external_id in seen:
            raise Problem(code, 5, field="external_id")
        seen.add(external_id)
        status = raw_item["status"]
        if not isinstance(status, str) or status not in _READBACK_STATUSES:
            raise Problem(code, 5, field="status")
        observed_raw = raw_item.get("observed")
        observed: dict[str, Any] | None = None
        if observed_raw is not None:
            observed = _business_projection(observed_raw, code=code, exit_code=5)
        detail = raw_item.get("detail", "")
        if not isinstance(detail, str) or len(detail) > 2000:
            raise Problem(code, 5, field="detail")
        items.append(
            {
                "external_id": external_id,
                "status": status,
                "observed": observed,
                "detail": detail,
            }
        )
    items.sort(key=lambda item: item["external_id"])
    return {
        "schema": READBACK_SCHEMA,
        "ledger_namespace": namespace,
        "observed_at": observed_at,
        "complete": complete,
        "trusted": trusted,
        "scope": scope,
        "expires_at": expires_at,
        "items": items,
    }


def _normalize_export_files_meta(
    meta: object,
    *,
    code: str = "history_invalid",
    exit_code: int = 5,
) -> dict[str, dict[str, Any]]:
    if not isinstance(meta, Mapping):
        raise Problem(code, exit_code, field="export_files")
    out: dict[str, dict[str, Any]] = {}
    for name, info in meta.items():
        if (
            not isinstance(name, str)
            or _SAFE_FILENAME_RE.fullmatch(name) is None
            or name in {".", ".."}
            or not isinstance(info, Mapping)
            or set(info) != {"sha256", "bytes"}
        ):
            raise Problem(code, exit_code, field="export_files")
        sha = info["sha256"]
        size = info["bytes"]
        if not isinstance(sha, str) or _HEX64_RE.fullmatch(sha) is None:
            raise Problem(code, exit_code, field="export_files")
        if type(size) is not int or size < 0:
            raise Problem(code, exit_code, field="export_files")
        out[name] = {"sha256": sha, "bytes": size}
    return dict(sorted(out.items()))


def _normalize_export_files_bytes(
    files: Mapping[str, bytes] | None,
) -> dict[str, dict[str, Any]]:
    if files is None:
        return {}
    if not isinstance(files, Mapping):
        raise Problem("history_invalid", 5, field="export_files")
    meta: dict[str, dict[str, Any]] = {}
    for name, payload in files.items():
        if (
            not isinstance(name, str)
            or _SAFE_FILENAME_RE.fullmatch(name) is None
            or name in {".", ".."}
        ):
            raise Problem("history_invalid", 5, field="export_files")
        if not isinstance(payload, (bytes, bytearray)):
            raise Problem("history_invalid", 5, field="export_files")
        data = bytes(payload)
        meta[name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
    return dict(sorted(meta.items()))


def _normalize_legacy_receipts(
    receipts: object,
    ledger_namespace: str,
    *,
    code: str = "history_invalid",
    exit_code: int = 5,
) -> list[dict[str, Any]]:
    if receipts is None:
        return []
    if not isinstance(receipts, (list, tuple)):
        raise Problem(code, exit_code, field="legacy_receipts")
    out: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    seen_external: set[str] = set()
    seen_records: dict[str, str] = {}
    for raw in receipts:
        if not isinstance(raw, Mapping) or set(raw) != {"batch_id", "revision_id", "items"}:
            raise Problem(code, exit_code, field="legacy_receipts")
        batch_id = _require_hex(
            raw["batch_id"],
            field="batch_id",
            code=code,
            exit_code=exit_code,
        )
        revision_id = _require_hex(
            raw["revision_id"],
            field="revision_id",
            code=code,
            exit_code=exit_code,
        )
        pair = (batch_id, revision_id)
        if pair in seen_pairs:
            raise Problem(code, exit_code, field="legacy_receipts")
        seen_pairs.add(pair)
        raw_items = raw["items"]
        if not isinstance(raw_items, (list, tuple)) or not raw_items:
            raise Problem(code, exit_code, field="items")
        items: list[dict[str, Any]] = []
        for raw_item in raw_items:
            item = _normalize_item(raw_item, ledger_namespace, code=code, exit_code=exit_code)
            if item["external_id"] in seen_external:
                raise Problem("history_item_invalid", 5, field="external_id")
            seen_external.add(item["external_id"])
            for record_id in item["record_ids"]:
                if record_id in seen_records:
                    raise Problem("history_record_overlap", 5, field="record_ids")
                seen_records[record_id] = item["external_id"]
            items.append(item)
        items.sort(key=lambda item: item["external_id"])
        out.append({"batch_id": batch_id, "revision_id": revision_id, "items": items})
    out.sort(key=lambda receipt: (receipt["batch_id"], receipt["revision_id"]))
    return out


@dataclass(frozen=True)
class HistoryState:
    ledger_namespace: str
    history_digest: str
    sequence: int
    mode: str
    legacy: bool
    items: dict[str, dict[str, Any]]
    commit_count: int = 0

    @property
    def head_digest(self) -> str:
        return self.history_digest

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": HISTORY_STATE_SCHEMA,
            "ledger_namespace": self.ledger_namespace,
            "history_digest": self.history_digest,
            "sequence": self.sequence,
            "mode": self.mode,
            "legacy": self.legacy,
            "commit_count": self.commit_count,
            "items": {
                external_id: _copy_state_item(self.items[external_id])
                for external_id in sorted(self.items)
            },
        }


@dataclass(frozen=True)
class CommitResult:
    kind: str
    history_digest: str
    previous_history_digest: str
    sequence: int
    reused: bool
    state: HistoryState
    candidates: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "history_digest": self.history_digest,
            "previous_history_digest": self.previous_history_digest,
            "sequence": self.sequence,
            "reused": self.reused,
            "candidates": [dict(candidate) for candidate in self.candidates],
        }


def _copy_state_item(item: Mapping[str, Any]) -> dict[str, Any]:
    copy = dict(item)
    copy["record_ids"] = list(item["record_ids"])
    copy["evidence_record_ids"] = list(item["evidence_record_ids"])
    copy["evidence_fingerprints"] = list(item.get("evidence_fingerprints", []))
    if isinstance(item.get("readback"), dict):
        copy["readback"] = dict(item["readback"])
    return copy


def _new_state_item(
    item: Mapping[str, Any],
    *,
    commit_digest: str,
    recorded_at: str,
    status: str,
    freeze_reason: str,
) -> dict[str, Any]:
    return {
        "external_id": item["external_id"],
        "item_id": item.get("item_id", ""),
        "part": item.get("part", ""),
        "identity_version": IDENTITY_VERSION,
        "anchor_record_id": item["anchor_record_id"],
        "decision_id": item["decision_id"],
        "record_ids": list(item["record_ids"]),
        "evidence_record_ids": list(item["record_ids"]),
        "business_fingerprint": item["business_fingerprint"],
        "candidate_fingerprint": item["candidate_fingerprint"],
        "weak_fingerprint": item.get("weak_fingerprint", ""),
        "status": status,
        "freeze_reason": freeze_reason,
        "last_issued_at": recorded_at,
        "last_history_digest": commit_digest,
        "retry_count": 0,
        "readback": None,
        "last_observed_at": "",
        "evidence_fingerprints": list(item.get("evidence_fingerprints", [])),
    }


_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(key: str) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _is_reparse(st: os.stat_result) -> bool:
    attr = getattr(storage, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(st, "st_file_attributes", 0) & attr)


def _reject_unsafe_existing(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        raise Problem("path_unreadable", 7, field="history") from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISREG(st.st_mode):
        raise Problem("unsafe_path", 7, field="history")


def _existing_root(root: str | os.PathLike[str]) -> Path:
    root_path = Path(os.path.abspath(os.fspath(root)))
    storage.reject_link_chain(root_path)
    try:
        st = os.lstat(root_path)
    except FileNotFoundError:
        raise Problem("history_uninitialized", 7, field="history") from None
    except OSError:
        raise Problem("path_unreadable", 7, field="history") from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISDIR(st.st_mode):
        raise Problem("unsafe_path", 7, field="history")
    return root_path


def _lock_fd(fd: int) -> None:
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
    if os.name == "nt":
        msvcrt = importlib.import_module("msvcrt")
        lock_nb = getattr(msvcrt, "LK_NBLCK", 2)
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, lock_nb, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise Problem("history_lock_timeout", 7, field="history") from None
                time.sleep(_LOCK_POLL_SECONDS)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        msvcrt = importlib.import_module("msvcrt")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, getattr(msvcrt, "LK_UNLCK", 0), 1)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _exclusive_lock(root: str | os.PathLike[str], *, create: bool = True) -> Iterator[Path]:
    root_path = Path(os.path.abspath(os.fspath(root)))
    thread_lock = _thread_lock_for(storage.normalized_abs(root_path))
    if not thread_lock.acquire(timeout=_LOCK_TIMEOUT_SECONDS):
        raise Problem("history_lock_timeout", 7, field="history")
    fd: int | None = None
    locked = False
    try:
        if create:
            storage.reject_link_chain(root_path)
            root_dir = storage.ensure_directory(root_path)
        else:
            root_dir = _existing_root(root_path)
        lock_path = root_dir / "lock"
        _reject_unsafe_existing(lock_path)
        try:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            raise Problem("write_failed", 7, field="history") from None
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            _lock_fd(fd)
            locked = True
            yield root_dir
        finally:
            if fd is not None:
                if locked:
                    with contextlib.suppress(OSError):
                        _unlock_fd(fd)
                os.close(fd)
    finally:
        thread_lock.release()


def _namespace_dir(root_path: Path, ledger_namespace: str) -> Path:
    return root_path / "namespaces" / digest(["t2f-history-ns/1", ledger_namespace])


def _seal(record: dict[str, Any]) -> dict[str, Any]:
    body = dict(record)
    body["history_digest"] = digest(body)
    return body


def _publish_commit(root_path: Path, ledger_namespace: str, sealed: dict[str, Any]) -> bool:
    target = _namespace_dir(root_path, ledger_namespace) / "commits" / sealed["history_digest"]
    payload = (canonical(sealed) + "\n").encode("utf-8")
    return storage.publish_directory(target, {"manifest.json": payload})


def _index_payload(state: HistoryState) -> bytes:
    record = {
        "schema": HISTORY_INDEX_SCHEMA,
        "ledger_namespace": state.ledger_namespace,
        "history_digest": state.history_digest,
        "sequence": state.sequence,
        "commit_count": state.commit_count,
    }
    return (canonical(record) + "\n").encode("utf-8")


def _write_index(root_path: Path, ledger_namespace: str, state: HistoryState) -> None:
    ns_dir = _namespace_dir(root_path, ledger_namespace)
    storage.reject_link_chain(ns_dir)
    index_path = ns_dir / "index.json"
    _reject_unsafe_existing(index_path)
    data = _index_payload(state)
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=ns_dir)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, index_path)
        temp_name = None
    except OSError:
        raise Problem("write_failed", 7, field="history") from None
    finally:
        if temp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)


def _validate_commit_object(obj: object, ledger_namespace: str) -> dict[str, Any]:
    try:
        return _validate_commit_inner(obj, ledger_namespace)
    except Problem as problem:
        if problem.code == "history_tampered":
            raise
        raise Problem("history_tampered", 4, field="history") from None
    except ValueError, TypeError, KeyError, UnicodeError:
        raise Problem("history_tampered", 4, field="history") from None


def _validate_commit_inner(obj: object, ledger_namespace: str) -> dict[str, Any]:
    if not isinstance(obj, Mapping):
        raise Problem("history_tampered", 4, field="history")
    if obj.get("schema") != HISTORY_SCHEMA:
        raise Problem("history_tampered", 4, field="history")
    kind = obj.get("kind")
    if kind == "genesis":
        expected_keys = _GENESIS_KEYS
    elif kind == "issue":
        expected_keys = _ISSUE_KEYS
    elif kind == "readback":
        expected_keys = _READBACK_COMMIT_KEYS
    else:
        raise Problem("history_tampered", 4, field="history")
    if set(obj) != expected_keys:
        raise Problem("history_tampered", 4, field="history")
    stored_digest = obj.get("history_digest")
    if not isinstance(stored_digest, str) or _HEX64_RE.fullmatch(stored_digest) is None:
        raise Problem("history_tampered", 4, field="history")
    body = {key: value for key, value in obj.items() if key != "history_digest"}
    if digest(body) != stored_digest:
        raise Problem("history_tampered", 4, field="history")
    namespace = _validate_namespace(
        obj.get("ledger_namespace"), code="history_tampered", exit_code=4
    )
    if namespace != ledger_namespace:
        raise Problem("history_tampered", 4, field="history")
    sequence = obj.get("sequence")
    if type(sequence) is not int or sequence < 1:
        raise Problem("history_tampered", 4, field="history")
    parent = obj.get("parent_history_digest")
    if not isinstance(parent, str) or _HEX64_RE.fullmatch(parent) is None:
        raise Problem("history_tampered", 4, field="history")
    _parse_instant(
        obj.get("recorded_at"), field="recorded_at", code="history_tampered", exit_code=4
    )
    if kind == "genesis":
        mode = obj.get("mode")
        if mode not in {"empty", "legacy"}:
            raise Problem("history_tampered", 4, field="history")
        receipts = _normalize_legacy_receipts(
            obj.get("legacy_receipts"),
            ledger_namespace,
            code="history_tampered",
            exit_code=4,
        )
        if canonical(receipts) != canonical(obj.get("legacy_receipts")):
            raise Problem("history_tampered", 4, field="history")
        if mode == "empty" and receipts:
            raise Problem("history_tampered", 4, field="history")
    elif kind == "issue":
        _require_hex(obj.get("batch_id"), field="batch_id", code="history_tampered", exit_code=4)
        _require_hex(
            obj.get("revision_id"), field="revision_id", code="history_tampered", exit_code=4
        )
        raw_items = obj.get("items")
        items = _normalize_issue_items(
            raw_items,
            ledger_namespace,
            code="history_tampered",
            exit_code=4,
        )
        if canonical(items) != canonical(raw_items):
            raise Problem("history_tampered", 4, field="history")
        files = _normalize_export_files_meta(
            obj.get("export_files"),
            code="history_tampered",
            exit_code=4,
        )
        if canonical(files) != canonical(obj.get("export_files")):
            raise Problem("history_tampered", 4, field="history")
    else:
        readback_raw = obj.get("readback")
        readback = normalize_readback(
            readback_raw,
            expected_namespace=ledger_namespace,
        )
        if canonical(readback) != canonical(readback_raw):
            raise Problem("history_tampered", 4, field="history")
        observed_dt = _parse_instant(
            readback["observed_at"],
            field="observed_at",
            code="history_tampered",
            exit_code=4,
        )
        recorded_dt = _parse_instant(
            obj.get("recorded_at"),
            field="recorded_at",
            code="history_tampered",
            exit_code=4,
        )
        if observed_dt > recorded_dt:
            raise Problem("history_tampered", 4, field="history")
        readback_digest = obj.get("readback_digest")
        if (
            not isinstance(readback_digest, str)
            or _HEX64_RE.fullmatch(readback_digest) is None
            or digest(readback) != readback_digest
        ):
            raise Problem("history_tampered", 4, field="history")
    return dict(obj)


def _load_chain(root_path: Path, ledger_namespace: str) -> list[dict[str, Any]]:
    ns_dir = _namespace_dir(root_path, ledger_namespace)
    storage.reject_link_chain(ns_dir)
    try:
        ns_st = os.lstat(ns_dir)
    except FileNotFoundError:
        raise Problem("history_uninitialized", 7, field="history") from None
    except OSError:
        raise Problem("path_unreadable", 7, field="history") from None
    if stat.S_ISLNK(ns_st.st_mode) or _is_reparse(ns_st):
        raise Problem("unsafe_path", 7, field="history")
    if not stat.S_ISDIR(ns_st.st_mode):
        raise Problem("history_tampered", 4, field="history")
    commits_dir = ns_dir / "commits"
    storage.reject_link_chain(commits_dir)
    try:
        commits_st = os.lstat(commits_dir)
    except FileNotFoundError:
        raise Problem("history_tampered", 4, field="history") from None
    except OSError:
        raise Problem("path_unreadable", 7, field="history") from None
    if stat.S_ISLNK(commits_st.st_mode) or _is_reparse(commits_st):
        raise Problem("unsafe_path", 7, field="history")
    if not stat.S_ISDIR(commits_st.st_mode):
        raise Problem("history_tampered", 4, field="history")
    entries = storage.list_directory_entries(commits_dir, missing_exit=4, field="history")
    if len(entries) > _MAX_COMMITS:
        raise Problem("history_too_large", 4, field="history")
    commits: list[dict[str, Any]] = []
    for entry in entries:
        name = entry.name
        if name.startswith(".tmp-"):
            continue
        if _HEX64_RE.fullmatch(name) is None:
            raise Problem("history_tampered", 4, field="history")
        storage.reject_link_chain(entry)
        try:
            st = os.lstat(entry)
        except OSError:
            raise Problem("history_tampered", 4, field="history") from None
        if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISDIR(st.st_mode):
            raise Problem("history_tampered", 4, field="history")
        manifest_path = entry / "manifest.json"
        try:
            data = storage.read_file_bytes(
                manifest_path,
                max_bytes=_MAX_HISTORY_FILE_BYTES,
                missing_exit=4,
                limit_exit=4,
                field="history",
            )
        except Problem as problem:
            if problem.code in {"path_not_found", "read_failed", "input_too_large"}:
                raise Problem("history_tampered", 4, field="history") from None
            raise
        try:
            obj = load_json(data.decode("utf-8"))
        except UnicodeDecodeError, ValueError:
            raise Problem("history_tampered", 4, field="history") from None
        record = _validate_commit_object(obj, ledger_namespace)
        if record["history_digest"] != name:
            raise Problem("history_tampered", 4, field="history")
        commits.append(record)
    if not commits:
        raise Problem("history_tampered", 4, field="history")
    commits.sort(key=lambda record: record["sequence"])
    expected_parent = GENESIS_PARENT
    for index, record in enumerate(commits, start=1):
        if record["sequence"] != index:
            raise Problem("history_tampered", 4, field="history")
        if record["parent_history_digest"] != expected_parent:
            raise Problem("history_tampered", 4, field="history")
        if index == 1 and record["kind"] != "genesis":
            raise Problem("history_tampered", 4, field="history")
        if index > 1 and record["kind"] == "genesis":
            raise Problem("history_tampered", 4, field="history")
        expected_parent = record["history_digest"]
    return commits


def _readback_quality(
    readback: Mapping[str, Any],
    item: Mapping[str, Any],
    recorded_at: str,
) -> str:
    if not readback.get("complete", False) or not str(readback.get("scope", "")).strip():
        return "incomplete_readback"
    if not readback.get("trusted", False):
        return "untrusted_readback"
    try:
        observed = _parse_instant(
            readback.get("observed_at"),
            field="observed_at",
            code="history_tampered",
            exit_code=4,
        )
        at_value = _parse_instant(
            recorded_at,
            field="recorded_at",
            code="history_tampered",
            exit_code=4,
        )
        last_issued = _parse_instant(
            item.get("last_issued_at"),
            field="last_issued_at",
            code="history_tampered",
            exit_code=4,
        )
        expires_raw = readback.get("expires_at", "")
        if expires_raw:
            expires = _parse_instant(
                expires_raw,
                field="expires_at",
                code="history_tampered",
                exit_code=4,
            )
            if expires <= observed or expires <= at_value:
                return "expired_readback"
    except Problem:
        return "stale_readback"
    if observed > at_value:
        return "future_readback"
    if observed <= last_issued:
        return "stale_readback"
    return ""


def _absence_valid_for_retry(item: Mapping[str, Any], recorded_at: str) -> str:
    readback = item.get("readback")
    if not isinstance(readback, Mapping):
        return "retry_not_confirmed"
    return _readback_quality(readback, item, recorded_at)


def _evidence_group(item: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """Shared-evidence group for t2f2 multi-output parts of one event item."""
    external_id = item.get("external_id", "")
    if not isinstance(external_id, str) or not external_id.startswith("t2f2_"):
        return None
    decision_id = item.get("decision_id", "")
    item_id = item.get("item_id", "")
    anchor = item.get("anchor_record_id", "")
    if (
        isinstance(decision_id, str)
        and decision_id
        and isinstance(item_id, str)
        and item_id
        and isinstance(anchor, str)
        and anchor
    ):
        return (decision_id, item_id, anchor)
    return None


def _same_evidence_group(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_group = _evidence_group(left)
    if left_group is None:
        return False
    return left_group == _evidence_group(right)


def _evidence_groups(
    items: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str, str], list[Mapping[str, Any]]]:
    groups: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for item in items:
        group = _evidence_group(item)
        if group is not None:
            groups.setdefault(group, []).append(item)
    return groups


def _equivalent_groups(
    groups: Mapping[tuple[str, str, str], Sequence[Mapping[str, Any]]],
) -> dict[tuple[str, str, str], list[Mapping[str, Any]]]:
    return {
        key: list(members)
        for key, members in groups.items()
        if any(_is_valid_order_part(member.get("part", "")) for member in members)
    }


def _equivalent_pair_key(member: Mapping[str, Any]) -> tuple[str, str]:
    return (str(member.get("item_id", "")), str(member.get("anchor_record_id", "")))


def _validate_new_order_parts(items: Sequence[Mapping[str, Any]]) -> None:
    for item in items:
        part = item.get("part", "")
        if _is_order_prefix_part(part) and not _is_valid_order_part(part):
            raise Problem("history_item_invalid", 5, field="part")


def _equivalent_members_error(members: Sequence[Mapping[str, Any]]) -> str | None:
    if any(not _is_valid_order_part(member.get("part", "")) for member in members):
        return "part"
    first = members[0]
    base_records = list(first.get("record_ids", []))
    base_evidence = list(first.get("evidence_fingerprints", []))
    if any(list(member.get("record_ids", [])) != base_records for member in members[1:]):
        return "record_ids"
    if any(
        list(member.get("evidence_fingerprints", [])) != base_evidence for member in members[1:]
    ):
        return "evidence_fingerprints"
    return None


def _check_equivalent_issue_set(
    items_state: Mapping[str, Mapping[str, Any]],
    items: Sequence[Mapping[str, Any]],
) -> list[tuple[str, int, str]]:
    """Strict 0.2.1 equivalent_set rules for newly issued items."""
    errors: list[tuple[str, int, str]] = []
    state_groups = _evidence_groups(list(items_state.values()))
    issue_groups = _evidence_groups(items)
    equivalent_state = _equivalent_groups(state_groups)
    state_by_pair: dict[tuple[str, str], tuple[str, str, str]] = {
        _equivalent_pair_key(members[0]): key for key, members in equivalent_state.items()
    }
    for key in sorted(issue_groups):
        members = issue_groups[key]
        state_members = state_groups.get(key, [])
        pair = _equivalent_pair_key(members[0])
        state_key = state_by_pair.get(pair)
        if state_key is not None and state_key != key:
            # Reorganising an equivalent set under a new decision id is forbidden.
            errors.append(("history_identity_conflict", 5, "decision_id"))
            continue
        equivalent = any(
            _is_valid_order_part(member.get("part", "")) for member in (*state_members, *members)
        )
        if not equivalent:
            continue
        all_members = [*state_members, *members]
        error_field = _equivalent_members_error(all_members)
        if error_field is not None:
            errors.append(("history_identity_conflict", 5, error_field))
            continue
        if state_members:
            original_ids = {str(member.get("external_id", "")) for member in state_members}
            if any(member.get("external_id", "") not in original_ids for member in members):
                errors.append(("history_identity_conflict", 5, "external_id"))
    return errors


def _record_owner(
    items_state: Mapping[str, Mapping[str, Any]],
    record_id: str,
    *,
    exclude: str = "",
    exclude_group: object = None,
) -> str | None:
    for external_id in sorted(items_state):
        if external_id == exclude:
            continue
        owner = items_state[external_id]
        if record_id not in owner.get("evidence_record_ids", []):
            continue
        owner_group = _evidence_group(owner)
        if exclude_group is not None and owner_group == exclude_group:
            continue
        return external_id
    return None


def _check_issue_set(
    items_state: Mapping[str, Mapping[str, Any]],
    ledger_namespace: str,
    items: Sequence[Mapping[str, Any]],
    *,
    recorded_at: str,
    enforce_equivalent: bool = False,
) -> list[tuple[str, int, str]]:
    errors: list[tuple[str, int, str]] = []
    if enforce_equivalent:
        errors.extend(_check_equivalent_issue_set(items_state, items))
    for item in items:
        external_id = item["external_id"]
        try:
            expected = _expected_external_id(
                ledger_namespace,
                item["anchor_record_id"],
                item.get("item_id", ""),
                external_id,
                item.get("part", ""),
            )
        except Problem:
            errors.append(("history_identity_conflict", 5, "external_id"))
            continue
        if external_id != expected:
            errors.append(("history_identity_conflict", 5, "external_id"))
            continue
        existing = items_state.get(external_id)
        if existing is None:
            group = _evidence_group(item)
            anchor_taken = any(
                items_state[other_external].get("anchor_record_id") == item["anchor_record_id"]
                and not (
                    group is not None and _evidence_group(items_state[other_external]) == group
                )
                for other_external in sorted(items_state)
            )
            if anchor_taken:
                errors.append(("history_conflict", 5, "anchor_record_id"))
                continue
            for record_id in item["record_ids"]:
                if (
                    _record_owner(
                        items_state,
                        record_id,
                        exclude_group=group,
                    )
                    is not None
                ):
                    errors.append(("history_record_overlap", 5, "record_ids"))
                    break
            continue
        shared_id_mismatch = external_id.startswith("t2f2_") and (
            existing.get("item_id", "") != item.get("item_id", "")
            or existing.get("part", "") != item.get("part", "")
        )
        if (
            existing.get("business_fingerprint") != item["business_fingerprint"]
            or existing.get("anchor_record_id") != item["anchor_record_id"]
            or shared_id_mismatch
        ):
            errors.append(("history_identity_conflict", 5, "external_id"))
            continue
        status = existing.get("status")
        if status == "active":
            errors.append(("history_item_active", 5, "external_id"))
        elif status == "frozen":
            reason = existing.get("freeze_reason") or "frozen"
            errors.append(("history_item_frozen", 6, reason))
        elif status == "issued":
            errors.append(("history_retry_not_confirmed", 6, "status"))
        elif status == "absent":
            reason = _absence_valid_for_retry(existing, recorded_at)
            if reason:
                errors.append(("history_item_frozen", 6, reason))
                continue
            group = _evidence_group(item)
            for record_id in item["record_ids"]:
                if (
                    _record_owner(
                        items_state,
                        record_id,
                        exclude=external_id,
                        exclude_group=group,
                    )
                    is not None
                ):
                    errors.append(("history_record_overlap", 5, "record_ids"))
                    break
        else:
            errors.append(("history_invalid", 5, "status"))
    seen_external: set[str] = set()
    seen_records: dict[str, tuple[str, tuple[str, str, str] | None]] = {}
    anchors: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        external_id = item["external_id"]
        if external_id in seen_external:
            errors.append(("history_item_invalid", 5, "external_id"))
        seen_external.add(external_id)
        anchors.setdefault(item["anchor_record_id"], []).append(item)
        item_group = _evidence_group(item)
        for record_id in item["record_ids"]:
            prior = seen_records.get(record_id)
            if prior is not None and prior[0] != external_id:
                if item_group is None or prior[1] != item_group:
                    errors.append(("history_record_overlap", 5, "record_ids"))
            elif prior is None:
                seen_records[record_id] = (external_id, item_group)
    for anchor in sorted(anchors):
        anchor_group = anchors[anchor]
        if len(anchor_group) > 1 and any(
            not item["external_id"].startswith("t2f2_") or not item.get("item_id", "")
            for item in anchor_group
        ):
            errors.append(("history_identity_conflict", 5, "anchor_record_id"))
    return errors


def _apply_issue(
    items_state: dict[str, dict[str, Any]],
    commit: Mapping[str, Any],
) -> None:
    for item in commit["items"]:
        external_id = item["external_id"]
        existing = items_state.get(external_id)
        if existing is None:
            items_state[external_id] = _new_state_item(
                item,
                commit_digest=commit["history_digest"],
                recorded_at=commit["recorded_at"],
                status="issued",
                freeze_reason="",
            )
            continue
        existing["decision_id"] = item["decision_id"]
        existing["part"] = item.get("part", "")
        existing["record_ids"] = list(item["record_ids"])
        existing["evidence_record_ids"] = sorted(
            set(existing.get("evidence_record_ids", [])) | set(item["record_ids"])
        )
        existing["weak_fingerprint"] = item.get("weak_fingerprint", "")
        existing["evidence_fingerprints"] = sorted(
            set(existing.get("evidence_fingerprints", []))
            | set(item.get("evidence_fingerprints", []))
        )
        existing["last_issued_at"] = commit["recorded_at"]
        existing["last_history_digest"] = commit["history_digest"]
        existing["retry_count"] = int(existing.get("retry_count", 0)) + 1
        existing["status"] = "issued"
        existing["freeze_reason"] = ""
        existing["readback"] = None


def _same_readback_observation(
    item: Mapping[str, Any],
    observation: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> bool:
    status_in = observation["status"]
    if previous.get("status") != status_in:
        return False
    if status_in != "active":
        return True
    observed = observation.get("observed")
    if observed is None:
        return False
    try:
        fingerprint = business_fingerprint(observed)
    except Problem:
        return False
    return fingerprint == item.get("business_fingerprint")


def _apply_readback(
    items_state: dict[str, dict[str, Any]],
    readback: Mapping[str, Any],
    *,
    commit_digest: str,
    readback_digest: str,
    recorded_at: str,
) -> None:
    observed_at_text = readback["observed_at"]
    observed_at = _parse_instant(
        observed_at_text,
        field="observed_at",
        code="history_tampered",
        exit_code=4,
    )
    for observation in readback["items"]:
        external_id = observation["external_id"]
        item = items_state.get(external_id)
        if item is None:
            raise Problem("history_unknown_external_id", 5, field="external_id")
        status_in = observation["status"]
        observed = observation.get("observed")
        rb_info = {
            "history_digest": commit_digest,
            "readback_digest": readback_digest,
            "recorded_at": recorded_at,
            "observed_at": observed_at_text,
            "complete": readback["complete"],
            "trusted": readback["trusted"],
            "scope": readback["scope"],
            "expires_at": readback["expires_at"],
            "detail": observation.get("detail", ""),
            "status": status_in,
        }
        previous_last_raw = item.get("last_observed_at", "")
        if isinstance(previous_last_raw, str) and previous_last_raw:
            previous_last = _parse_instant(
                previous_last_raw,
                field="last_observed_at",
                code="history_tampered",
                exit_code=4,
            )
            if observed_at < previous_last:
                # A per-item observation is monotonic: an older readback can
                # never thaw or overwrite a newer observation.
                continue
            if observed_at == previous_last:
                previous_rb = item.get("readback")
                if not isinstance(previous_rb, Mapping):
                    continue
                if not _same_readback_observation(item, observation, previous_rb):
                    item["status"] = "frozen"
                    item["freeze_reason"] = "conflict"
                    item["readback"] = rb_info
                continue
        quality = _readback_quality(readback, item, recorded_at)
        already_active = item.get("status") == "active"
        sticky = item.get("status") == "frozen" and item.get("freeze_reason") in _STICKY_FREEZES
        new_status = item.get("status", "issued")
        new_reason = item.get("freeze_reason", "")
        new_readback = item.get("readback")
        if status_in == "conflict":
            new_status, new_reason, new_readback = "frozen", "conflict", rb_info
        elif status_in == "soft_deleted":
            new_status, new_reason, new_readback = "frozen", "soft_deleted", rb_info
        elif status_in == "unknown":
            if not already_active and not sticky:
                new_status, new_reason, new_readback = "frozen", "unknown", rb_info
        elif status_in == "absent":
            if already_active:
                new_status, new_reason, new_readback = "frozen", "conflict", rb_info
            elif sticky:
                pass
            elif quality:
                new_status, new_reason, new_readback = "frozen", quality, rb_info
            else:
                new_status, new_reason, new_readback = "absent", "", rb_info
        elif status_in == "active":
            if sticky:
                pass
            elif quality:
                if not already_active:
                    new_status, new_reason, new_readback = "frozen", quality, rb_info
            elif observed is None:
                if not already_active:
                    new_status, new_reason, new_readback = "frozen", "conflict", rb_info
            else:
                try:
                    observed_fp = business_fingerprint(observed)
                except Problem:
                    observed_fp = ""
                if observed_fp != item.get("business_fingerprint"):
                    new_status, new_reason, new_readback = "frozen", "conflict", rb_info
                else:
                    new_status, new_reason, new_readback = "active", "", rb_info
        item["status"] = new_status
        item["freeze_reason"] = new_reason
        item["readback"] = new_readback
        if quality == "future_readback":
            # A future observation is frozen but does not advance the
            # per-item observation watermark.
            item["freeze_reason"] = "future_readback"
            item["status"] = "frozen"
        else:
            item["last_observed_at"] = observed_at_text


def _state_from_chain(
    chain: Sequence[dict[str, Any]],
    ledger_namespace: str,
) -> HistoryState:
    if not chain or chain[0].get("kind") != "genesis":
        raise Problem("history_tampered", 4, field="history")
    genesis = chain[0]
    mode = genesis["mode"]
    items_state: dict[str, dict[str, Any]] = {}
    for receipt in genesis["legacy_receipts"]:
        for item in receipt["items"]:
            if item["external_id"] in items_state:
                raise Problem("history_tampered", 4, field="history")
            items_state[item["external_id"]] = _new_state_item(
                item,
                commit_digest=genesis["history_digest"],
                recorded_at=genesis["recorded_at"],
                status="frozen",
                freeze_reason="legacy_unverified",
            )
    for commit in chain[1:]:
        kind = commit["kind"]
        if kind == "issue":
            errors = _check_issue_set(
                items_state,
                ledger_namespace,
                commit["items"],
                recorded_at=commit["recorded_at"],
            )
            if errors:
                raise Problem("history_tampered", 4, field="history")
            _apply_issue(items_state, commit)
        elif kind == "readback":
            for observation in commit["readback"]["items"]:
                if observation["external_id"] not in items_state:
                    raise Problem("history_tampered", 4, field="history")
            _apply_readback(
                items_state,
                commit["readback"],
                commit_digest=commit["history_digest"],
                readback_digest=commit["readback_digest"],
                recorded_at=commit["recorded_at"],
            )
        else:
            raise Problem("history_tampered", 4, field="history")
    last = chain[-1]
    return HistoryState(
        ledger_namespace=ledger_namespace,
        history_digest=last["history_digest"],
        sequence=last["sequence"],
        mode=mode,
        legacy=mode == "legacy",
        items=items_state,
        commit_count=len(chain),
    )


def _candidate_pairs(
    state_items: Mapping[str, Mapping[str, Any]],
    planned: Sequence[Mapping[str, Any]],
    *,
    only_external_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for external_id in sorted(state_items):
        item = state_items[external_id]
        entries[external_id] = {
            "candidate_fingerprint": item.get("candidate_fingerprint", ""),
            "weak_fingerprint": item.get("weak_fingerprint", ""),
            "evidence_fingerprints": set(item.get("evidence_fingerprints", [])),
            "anchor_record_id": item.get("anchor_record_id", ""),
            "evidence_record_ids": set(item.get("evidence_record_ids", [])),
        }
    for item in planned:
        external_id = item["external_id"]
        existing = entries.get(external_id)
        if existing is None:
            entries[external_id] = {
                "candidate_fingerprint": item.get("candidate_fingerprint", ""),
                "weak_fingerprint": item.get("weak_fingerprint", ""),
                "evidence_fingerprints": set(item.get("evidence_fingerprints", [])),
                "anchor_record_id": item.get("anchor_record_id", ""),
                "evidence_record_ids": set(
                    item.get("record_ids", item.get("evidence_record_ids", []))
                ),
            }
        else:
            existing["evidence_record_ids"] |= set(
                item.get("record_ids", item.get("evidence_record_ids", []))
            )
            existing["evidence_fingerprints"] |= set(item.get("evidence_fingerprints", []))
    ids = sorted(entries)
    pairs: list[dict[str, Any]] = []
    for left_index in range(len(ids)):
        for right_index in range(left_index + 1, len(ids)):
            left = ids[left_index]
            right = ids[right_index]
            if only_external_ids is not None and not (
                left in only_external_ids or right in only_external_ids
            ):
                continue
            left_info = entries[left]
            right_info = entries[right]
            if left_info["anchor_record_id"] and (
                left_info["anchor_record_id"] == right_info["anchor_record_id"]
            ):
                continue
            if left_info["evidence_record_ids"] & right_info["evidence_record_ids"]:
                continue
            left_keys = set(left_info["evidence_fingerprints"])
            if left_info["candidate_fingerprint"]:
                left_keys.add(left_info["candidate_fingerprint"])
            right_keys = set(right_info["evidence_fingerprints"])
            if right_info["candidate_fingerprint"]:
                right_keys.add(right_info["candidate_fingerprint"])
            common = sorted(left_keys & right_keys)
            if common:
                pairs.append(
                    {
                        "candidate_fingerprint": common[0],
                        "candidate_keys": common,
                        "external_ids": [left, right],
                        "requires_reconciliation": True,
                        "basis": "strong",
                        "unproven": False,
                    }
                )
                continue
            if (
                (not left_info["evidence_fingerprints"] or not right_info["evidence_fingerprints"])
                and left_info["weak_fingerprint"]
                and (left_info["weak_fingerprint"] == right_info["weak_fingerprint"])
            ):
                weak = left_info["weak_fingerprint"]
                pairs.append(
                    {
                        "candidate_fingerprint": weak,
                        "candidate_keys": [weak],
                        "external_ids": [left, right],
                        "requires_reconciliation": True,
                        "basis": "weak_unproven",
                        "unproven": True,
                    }
                )
    return pairs


def overlap_candidates(state: HistoryState) -> list[dict[str, Any]]:
    """Return fuzzy overlap candidates; never auto-merge or silently drop them."""
    return _candidate_pairs(state.items, ())


def _namespace_has_history(ns_dir: Path) -> bool:
    storage.reject_link_chain(ns_dir)
    try:
        st = os.lstat(ns_dir)
    except FileNotFoundError:
        return False
    except OSError:
        raise Problem("path_unreadable", 7, field="history") from None
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st):
        raise Problem("unsafe_path", 7, field="history")
    if not stat.S_ISDIR(st.st_mode):
        raise Problem("history_invalid", 7, field="history")
    entries = storage.list_directory_entries(ns_dir, missing_exit=7, field="history")
    if not entries:
        return False
    if len(entries) == 1 and entries[0].name == "commits":
        commits_dir = entries[0]
        storage.reject_link_chain(commits_dir)
        try:
            child_st = os.lstat(commits_dir)
        except OSError:
            return True
        if not stat.S_ISDIR(child_st.st_mode) or stat.S_ISLNK(child_st.st_mode):
            return True
        try:
            children = storage.list_directory_entries(commits_dir, missing_exit=7, field="history")
        except Problem:
            return True
        real_children = [child for child in children if not child.name.startswith(".tmp-")]
        return bool(real_children)
    return True


def initialize(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    *,
    mode: str,
    recorded_at: str,
    legacy_receipts: object = (),
    expect_digest: str | None = None,
) -> HistoryState:
    """Explicitly initialize a namespace as clean empty or explicit legacy."""
    namespace = _validate_namespace(ledger_namespace)
    if mode not in {"empty", "legacy"}:
        raise Problem("history_invalid", 2, field="mode")
    recorded = _require_instant(
        recorded_at, field="recorded_at", code="history_invalid", exit_code=2
    )
    receipts = _normalize_legacy_receipts(
        legacy_receipts,
        namespace,
        code="history_invalid",
        exit_code=5,
    )
    if mode == "empty" and receipts:
        raise Problem("history_invalid", 5, field="legacy_receipts")
    record = {
        "schema": HISTORY_SCHEMA,
        "kind": "genesis",
        "ledger_namespace": namespace,
        "sequence": 1,
        "parent_history_digest": GENESIS_PARENT,
        "recorded_at": recorded,
        "mode": mode,
        "legacy_receipts": receipts,
    }
    sealed = _seal(record)
    state = _state_from_chain([sealed], namespace)
    with _exclusive_lock(root) as root_path:
        ns_dir = _namespace_dir(root_path, namespace)
        if _namespace_has_history(ns_dir):
            raise Problem("history_already_initialized", 7, field="history")
        if expect_digest is not None and expect_digest != state.history_digest:
            raise Problem("history_digest_mismatch", 4, field="expect_digest")
        created = _publish_commit(root_path, namespace, sealed)
        if not created:
            raise Problem("history_conflict", 7, field="history")
        _write_index(root_path, namespace, state)
    return state


def load_state(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    *,
    expect_digest: str | None = None,
) -> HistoryState:
    """Load and fully verify the chain; never falls back to empty history."""
    namespace = _validate_namespace(ledger_namespace)
    root_path = _existing_root(root)
    chain = _load_chain(root_path, namespace)
    state = _state_from_chain(chain, namespace)
    if expect_digest is not None and expect_digest != state.history_digest:
        raise Problem("history_digest_mismatch", 4, field="expect_digest")
    return state


def head_digest(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    *,
    expect_digest: str | None = None,
) -> str:
    return load_state(root, ledger_namespace, expect_digest=expect_digest).history_digest


def load_state_at(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    history_digest: str,
) -> HistoryState:
    """Load the verified state at an ancestor commit (for idempotent replay)."""
    namespace = _validate_namespace(ledger_namespace)
    target = _require_hex(
        history_digest,
        field="expect_history",
        code="history_digest_mismatch",
        exit_code=4,
    )
    root_path = _existing_root(root)
    chain = _load_chain(root_path, namespace)
    prefix: list[dict[str, Any]] = []
    for record in chain:
        prefix.append(record)
        if record["history_digest"] == target:
            return _state_from_chain(prefix, namespace)
    raise Problem("history_digest_mismatch", 4, field="expect_history")


def issued_revision_at(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    parent_digest: str,
    batch_id: str,
) -> str | None:
    """Read-only: find a revision issued directly on ``parent_digest`` for ``batch_id``."""
    namespace = _validate_namespace(ledger_namespace)
    parent = _require_hex(
        parent_digest,
        field="parent_digest",
        code="history_digest_mismatch",
        exit_code=4,
    )
    batch = _require_hex(batch_id, field="batch_id", code="history_invalid", exit_code=2)
    root_path = _existing_root(root)
    chain = _load_chain(root_path, namespace)
    _state_from_chain(chain, namespace)
    for record in chain:
        if (
            record["kind"] == "issue"
            and record["parent_history_digest"] == parent
            and record["batch_id"] == batch
        ):
            return str(record["revision_id"])
    return None


def rebuild_index(
    root: str | os.PathLike[str],
    ledger_namespace: str,
) -> HistoryState:
    namespace = _validate_namespace(ledger_namespace)
    root_path = _existing_root(root)
    with _exclusive_lock(root_path, create=False) as root_dir:
        chain = _load_chain(root_dir, namespace)
        state = _state_from_chain(chain, namespace)
        _write_index(root_dir, namespace, state)
    return state


def _expect_history_value(value: object) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise Problem("history_digest_mismatch", 4, field="expect_history")
    return value


def record_export(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    *,
    expect_history: str,
    batch_id: str,
    revision_id: str,
    items: Sequence[Mapping[str, Any]],
    recorded_at: str,
    export_files: Mapping[str, bytes] | None = None,
) -> CommitResult:
    """Append an immutable export manifest commit under the pinned baseline."""
    namespace = _validate_namespace(ledger_namespace)
    expect = _expect_history_value(expect_history)
    batch = _require_hex(batch_id, field="batch_id", code="history_invalid", exit_code=2)
    revision = _require_hex(revision_id, field="revision_id", code="history_invalid", exit_code=2)
    recorded = _require_instant(
        recorded_at, field="recorded_at", code="history_invalid", exit_code=2
    )
    normalized_items = _normalize_issue_items(items, namespace)
    files_meta = _normalize_export_files_bytes(export_files)
    with _exclusive_lock(root) as root_path:
        chain = _load_chain(root_path, namespace)
        state = _state_from_chain(chain, namespace)
        existing: dict[str, Any] | None = None
        for commit in chain:
            if (
                commit["kind"] == "issue"
                and commit["batch_id"] == batch
                and commit["revision_id"] == revision
            ):
                existing = commit
                break
        if existing is not None:
            same = existing["items"] == normalized_items and existing["export_files"] == files_meta
            if not same:
                raise Problem("history_replay_conflict", 5, field="revision_id")
            if expect not in {
                existing["parent_history_digest"],
                existing["history_digest"],
            }:
                raise Problem("history_baseline_mismatch", 4, field="expect_history")
            existing_ids = {item["external_id"] for item in existing["items"]}
            candidates = _candidate_pairs(state.items, (), only_external_ids=existing_ids)
            return CommitResult(
                kind="issue",
                history_digest=existing["history_digest"],
                previous_history_digest=existing["parent_history_digest"],
                sequence=existing["sequence"],
                reused=True,
                state=state,
                candidates=tuple(candidates),
            )
        if expect != state.history_digest:
            raise Problem("history_baseline_mismatch", 4, field="expect_history")
        _validate_new_order_parts(normalized_items)
        errors = _check_issue_set(
            state.items,
            namespace,
            normalized_items,
            recorded_at=recorded,
            enforce_equivalent=True,
        )
        if errors:
            code, exit_code, field = errors[0]
            raise Problem(code, exit_code, field=field)
        record = {
            "schema": HISTORY_SCHEMA,
            "kind": "issue",
            "ledger_namespace": namespace,
            "sequence": state.sequence + 1,
            "parent_history_digest": state.history_digest,
            "recorded_at": recorded,
            "batch_id": batch,
            "revision_id": revision,
            "items": normalized_items,
            "export_files": files_meta,
        }
        sealed = _seal(record)
        new_state = _state_from_chain([*chain, sealed], namespace)
        created = _publish_commit(root_path, namespace, sealed)
        if not created:
            raise Problem("history_conflict", 7, field="history")
        _write_index(root_path, namespace, new_state)
        planned_ids = {item["external_id"] for item in normalized_items}
        candidates = _candidate_pairs(state.items, normalized_items, only_external_ids=planned_ids)
        return CommitResult(
            kind="issue",
            history_digest=sealed["history_digest"],
            previous_history_digest=sealed["parent_history_digest"],
            sequence=sealed["sequence"],
            reused=False,
            state=new_state,
            candidates=tuple(candidates),
        )


def record_readback(
    root: str | os.PathLike[str],
    ledger_namespace: str,
    readback: object,
    *,
    expect_history: str,
    recorded_at: str | None = None,
) -> CommitResult:
    """Append a verified readback observation; readbacks never edit old commits."""
    namespace = _validate_namespace(ledger_namespace)
    expect = _expect_history_value(expect_history)
    normalized = normalize_readback(readback, expected_namespace=namespace)
    recorded_raw = normalized["observed_at"] if recorded_at is None else recorded_at
    recorded = _require_instant(
        recorded_raw, field="recorded_at", code="history_invalid", exit_code=2
    )
    observed_dt = _parse_instant(
        normalized["observed_at"],
        field="observed_at",
        code="history_readback_invalid",
        exit_code=5,
    )
    recorded_dt = _parse_instant(
        recorded,
        field="recorded_at",
        code="history_invalid",
        exit_code=2,
    )
    if observed_dt > recorded_dt:
        raise Problem("history_readback_invalid", 5, field="observed_at")
    readback_digest = digest(normalized)
    with _exclusive_lock(root) as root_path:
        chain = _load_chain(root_path, namespace)
        state = _state_from_chain(chain, namespace)
        existing: dict[str, Any] | None = None
        for commit in chain:
            if commit["kind"] == "readback" and commit["readback_digest"] == readback_digest:
                existing = commit
                break
        if existing is not None:
            if canonical(existing["readback"]) != canonical(normalized):
                raise Problem("history_replay_conflict", 5, field="readback")
            if expect not in {
                existing["parent_history_digest"],
                existing["history_digest"],
                state.history_digest,
            }:
                raise Problem("history_baseline_mismatch", 4, field="expect_history")
            return CommitResult(
                kind="readback",
                history_digest=existing["history_digest"],
                previous_history_digest=existing["parent_history_digest"],
                sequence=existing["sequence"],
                reused=True,
                state=state,
            )
        if expect != state.history_digest:
            raise Problem("history_baseline_mismatch", 4, field="expect_history")
        for observation in normalized["items"]:
            if observation["external_id"] not in state.items:
                raise Problem("history_unknown_external_id", 5, field="external_id")
        record = {
            "schema": HISTORY_SCHEMA,
            "kind": "readback",
            "ledger_namespace": namespace,
            "sequence": state.sequence + 1,
            "parent_history_digest": state.history_digest,
            "recorded_at": recorded,
            "readback_digest": readback_digest,
            "readback": normalized,
        }
        sealed = _seal(record)
        new_state = _state_from_chain([*chain, sealed], namespace)
        created = _publish_commit(root_path, namespace, sealed)
        if not created:
            raise Problem("history_conflict", 7, field="history")
        _write_index(root_path, namespace, new_state)
        return CommitResult(
            kind="readback",
            history_digest=sealed["history_digest"],
            previous_history_digest=sealed["parent_history_digest"],
            sequence=sealed["sequence"],
            reused=False,
            state=new_state,
        )


def _planned_fail(code: str, event_id: str, field: str) -> None:
    raise Problem(code, 5, ref=event_id, field=field)


def _normalize_planned(
    planned_new: object,
    ledger_namespace: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(planned_new, (list, tuple)):
        raise Problem("history_invalid", 5, field="planned_new")
    out: list[dict[str, Any]] = []
    evidence_only_out: list[dict[str, Any]] = []
    seen_external: set[str] = set()
    seen_records: dict[str, tuple[str, tuple[str, str, str] | None]] = {}
    anchors: dict[str, list[dict[str, Any]]] = {}
    evidence_only_keys = {
        "evidence_only",
        "event_id",
        "record_ids",
        "item_id",
        "anchor_record_id",
        "kind",
        "evidence_fingerprints",
    }
    for raw in planned_new:
        if not isinstance(raw, Mapping):
            raise Problem("history_invalid", 5, field="planned_new")
        event_id_raw = raw.get("event_id")
        if not isinstance(event_id_raw, str) or not _valid_token(event_id_raw):
            raise Problem("history_invalid", 5, field="event_id")
        event_id = event_id_raw
        evidence_only_flag = raw.get("evidence_only", False)
        if type(evidence_only_flag) is not bool:
            raise Problem("history_invalid", 5, field="evidence_only")
        if evidence_only_flag:
            for key in raw:
                if key not in evidence_only_keys:
                    _planned_fail("history_invalid", event_id, key)
            item_raw = raw.get("item_id", "")
            if not isinstance(item_raw, str) or (item_raw and not _valid_token(item_raw)):
                _planned_fail("history_invalid", event_id, "item_id")
            anchor_raw = raw.get("anchor_record_id", "")
            if not isinstance(anchor_raw, str) or (anchor_raw and not _valid_token(anchor_raw)):
                _planned_fail("history_invalid", event_id, "anchor_record_id")
            kind_raw = raw.get("kind", "")
            if not isinstance(kind_raw, str):
                _planned_fail("history_invalid", event_id, "kind")
            if "evidence_fingerprints" in raw and kind_raw != "reconciliation_only":
                _planned_fail("history_invalid", event_id, "evidence_fingerprints")
            try:
                covered_records = _normalize_record_ids(
                    raw.get("record_ids"),
                    code="history_invalid",
                    exit_code=5,
                )
            except Problem:
                _planned_fail("history_invalid", event_id, "record_ids")
            try:
                entry_fingerprints = _normalize_evidence_fingerprints(
                    raw.get("evidence_fingerprints"),
                    code="history_invalid",
                    exit_code=5,
                )
            except Problem:
                _planned_fail("history_invalid", event_id, "evidence_fingerprints")
            if kind_raw == "existing":
                continue
            group = (
                (event_id, item_raw, anchor_raw)
                if item_raw and anchor_raw and kind_raw != "reconciliation_only"
                else None
            )
            evidence_only_out.append(
                {
                    "event_id": event_id,
                    "item_id": item_raw,
                    "anchor_record_id": anchor_raw,
                    "kind": kind_raw,
                    "record_ids": covered_records,
                    "evidence_fingerprints": entry_fingerprints,
                    "group": group,
                }
            )
            continue
        for key in ("external_id", "anchor_record_id", "transaction"):
            if key not in raw:
                _planned_fail("history_invalid", event_id, key)
        item_raw = raw.get("item_id", "")
        if not isinstance(item_raw, str):
            _planned_fail("history_invalid", event_id, "item_id")
        item_id = item_raw
        if item_id and not _valid_token(item_id):
            _planned_fail("history_invalid", event_id, "item_id")
        part_raw = raw.get("part", "")
        if not isinstance(part_raw, str):
            _planned_fail("history_invalid", event_id, "part")
        part = part_raw
        if part and not _valid_token(part):
            _planned_fail("history_invalid", event_id, "part")
        if _is_order_prefix_part(part) and not _is_valid_order_part(part):
            _planned_fail("history_invalid", event_id, "part")
        external_id = raw["external_id"]
        if not isinstance(external_id, str) or _EXTERNAL_ID_RE.fullmatch(external_id) is None:
            _planned_fail("history_invalid", event_id, "external_id")
        anchor_raw = raw["anchor_record_id"]
        if not _valid_token(anchor_raw):
            _planned_fail("history_invalid", event_id, "anchor_record_id")
        anchor = anchor_raw
        transaction = raw["transaction"]
        if not isinstance(transaction, Mapping):
            _planned_fail("history_invalid", event_id, "transaction")
        tx_external = transaction.get("external_id")
        if tx_external is not None and tx_external != "" and tx_external != external_id:
            _planned_fail("history_conflict", event_id, "external_id")
        try:
            expected = _expected_external_id(ledger_namespace, anchor, item_id, external_id, part)
        except Problem:
            _planned_fail("history_identity_conflict", event_id, "external_id")
        if external_id != expected:
            _planned_fail("history_identity_conflict", event_id, "external_id")
        record_ids_raw = raw.get("record_ids")
        if record_ids_raw is None:
            record_ids_raw = transaction.get("record_ids")
        try:
            record_ids = _normalize_record_ids(record_ids_raw, code="history_invalid", exit_code=5)
        except Problem:
            _planned_fail("history_invalid", event_id, "record_ids")
        try:
            business = business_fingerprint(transaction)
            candidate = candidate_fingerprint(transaction)
            weak = _weak_candidate_fingerprint(transaction)
            evidence_keys = set(
                _normalize_evidence_fingerprints(
                    raw.get("evidence_fingerprints"),
                    code="history_invalid",
                    exit_code=5,
                )
            )
            source_evidence_raw = raw.get("source_evidence")
            if source_evidence_raw is not None:
                evidence_keys.update(evidence_candidate_fingerprints(source_evidence_raw))
        except Problem:
            _planned_fail("history_invalid", event_id, "transaction")
        if external_id in seen_external:
            _planned_fail("history_conflict", event_id, "external_id")
        seen_external.add(external_id)
        planned_group: tuple[str, str, str] | None = None
        if external_id.startswith("t2f2_") and item_id and anchor:
            planned_group = (event_id, item_id, anchor)
        for record_id in record_ids:
            prior = seen_records.get(record_id)
            if (
                prior is not None
                and prior[0] != external_id
                and (planned_group is None or prior[1] != planned_group)
            ):
                _planned_fail("history_conflict", event_id, "record_ids")
            seen_records[record_id] = (external_id, planned_group)
        item = {
            "event_id": event_id,
            "item_id": item_id,
            "part": part,
            "external_id": external_id,
            "anchor_record_id": anchor,
            "decision_id": event_id,
            "record_ids": record_ids,
            "business_fingerprint": business,
            "candidate_fingerprint": candidate,
            "weak_fingerprint": weak,
            "evidence_fingerprints": sorted(evidence_keys),
        }
        anchors.setdefault(anchor, []).append(item)
        out.append(item)
    for anchor in sorted(anchors):
        anchor_group = anchors[anchor]
        if len(anchor_group) > 1 and any(
            not item["external_id"].startswith("t2f2_") or not item["item_id"]
            for item in anchor_group
        ):
            _planned_fail(
                "history_identity_conflict",
                anchor_group[0]["event_id"],
                "anchor_record_id",
            )
    return out, evidence_only_out


def _state_from_snapshot(data: Mapping[str, Any]) -> HistoryState:
    code = "history_invalid"
    if "schema" in data and data.get("schema") != HISTORY_STATE_SCHEMA:
        raise Problem(code, 5, field="schema")
    namespace = _validate_namespace(data.get("ledger_namespace"), code=code, exit_code=5)
    raw_items = data.get("items")
    if not isinstance(raw_items, Mapping):
        raise Problem(code, 5, field="items")
    history_digest = data.get("history_digest", "")
    if not isinstance(history_digest, str) or (
        history_digest and _HEX64_RE.fullmatch(history_digest) is None
    ):
        raise Problem(code, 5, field="history_digest")
    sequence = data.get("sequence", 1)
    if type(sequence) is not int or sequence < 1:
        raise Problem(code, 5, field="sequence")
    mode = data.get("mode", "empty")
    if mode not in {"empty", "legacy"}:
        raise Problem(code, 5, field="mode")
    legacy = data.get("legacy", mode == "legacy")
    if type(legacy) is not bool:
        raise Problem(code, 5, field="legacy")
    commit_count = data.get("commit_count", 0)
    if type(commit_count) is not int or commit_count < 0:
        raise Problem(code, 5, field="commit_count")
    items: dict[str, dict[str, Any]] = {}
    for key, raw in raw_items.items():
        if not isinstance(key, str) or not isinstance(raw, Mapping):
            raise Problem(code, 5, field="items")
        external_id = raw.get("external_id", key)
        if (
            not isinstance(external_id, str)
            or external_id != key
            or _EXTERNAL_ID_RE.fullmatch(external_id) is None
        ):
            raise Problem(code, 5, field="items")
        status = raw.get("status")
        if status not in {"issued", "active", "absent", "frozen"}:
            raise Problem(code, 5, field="status")
        freeze_reason = raw.get("freeze_reason", "")
        if not isinstance(freeze_reason, str):
            raise Problem(code, 5, field="freeze_reason")
        anchor = raw.get("anchor_record_id", "")
        if not _valid_token(anchor):
            raise Problem(code, 5, field="anchor_record_id")
        item_id = raw.get("item_id", "")
        if not isinstance(item_id, str):
            raise Problem(code, 5, field="item_id")
        part = raw.get("part", "")
        if not isinstance(part, str):
            raise Problem(code, 5, field="part")
        try:
            expected = _expected_external_id(namespace, anchor, item_id, external_id, part)
            record_ids = _normalize_record_ids(raw.get("record_ids"), code=code, exit_code=5)
            evidence_raw = raw.get("evidence_record_ids", record_ids)
            evidence = _normalize_record_ids(evidence_raw, code=code, exit_code=5)
        except Problem:
            raise Problem(code, 5, field="items") from None
        if external_id != expected:
            raise Problem(code, 5, field="external_id")
        fp = raw.get("business_fingerprint")
        cfp = raw.get("candidate_fingerprint")
        if (
            not isinstance(fp, str)
            or _HEX64_RE.fullmatch(fp) is None
            or not isinstance(cfp, str)
            or _HEX64_RE.fullmatch(cfp) is None
        ):
            raise Problem(code, 5, field="items")
        readback_raw = raw.get("readback")
        readback: dict[str, Any] | None = None
        if readback_raw is not None:
            if not isinstance(readback_raw, Mapping):
                raise Problem(code, 5, field="readback")
            readback = dict(readback_raw)
        last_issued_at = raw.get("last_issued_at", "")
        if not isinstance(last_issued_at, str):
            raise Problem(code, 5, field="last_issued_at")
        retry_count = raw.get("retry_count", 0)
        if type(retry_count) is not int or retry_count < 0:
            raise Problem(code, 5, field="retry_count")
        decision_id = raw.get("decision_id", "")
        if not isinstance(decision_id, str):
            raise Problem(code, 5, field="decision_id")
        last_history_digest = raw.get("last_history_digest", "")
        if not isinstance(last_history_digest, str):
            raise Problem(code, 5, field="last_history_digest")
        weak = raw.get("weak_fingerprint", "")
        if not isinstance(weak, str) or (weak and _HEX64_RE.fullmatch(weak) is None):
            raise Problem(code, 5, field="weak_fingerprint")
        evidence_fps = _normalize_evidence_fingerprints(
            raw.get("evidence_fingerprints"),
            code=code,
            exit_code=5,
        )
        last_observed_at = raw.get("last_observed_at", "")
        if not isinstance(last_observed_at, str):
            raise Problem(code, 5, field="last_observed_at")
        items[external_id] = {
            "external_id": external_id,
            "item_id": item_id,
            "part": part,
            "identity_version": IDENTITY_VERSION,
            "anchor_record_id": anchor,
            "decision_id": decision_id,
            "record_ids": record_ids,
            "evidence_record_ids": sorted(set(evidence) | set(record_ids)),
            "business_fingerprint": fp,
            "candidate_fingerprint": cfp,
            "weak_fingerprint": weak,
            "evidence_fingerprints": evidence_fps,
            "status": status,
            "freeze_reason": freeze_reason,
            "last_issued_at": last_issued_at,
            "last_history_digest": last_history_digest,
            "retry_count": retry_count,
            "readback": readback,
            "last_observed_at": last_observed_at,
        }
    return HistoryState(
        ledger_namespace=namespace,
        history_digest=history_digest,
        sequence=sequence,
        mode=mode,
        legacy=legacy,
        items=items,
        commit_count=commit_count,
    )


def _check_planned_equivalent_sets(
    groups: Mapping[tuple[str, str, str], Sequence[Mapping[str, Any]]],
    state: HistoryState,
) -> None:
    state_groups = _evidence_groups(list(state.items.values()))
    equivalent_state = _equivalent_groups(state_groups)
    state_by_pair = {
        _equivalent_pair_key(members[0]): key for key, members in equivalent_state.items()
    }
    for key in sorted(groups):
        members = groups[key]
        if not any(_is_order_prefix_part(member.get("part", "")) for member in members):
            continue
        error_field = _equivalent_members_error(members)
        if error_field is not None:
            _planned_fail("history_identity_conflict", members[0]["event_id"], error_field)
    for key in sorted(groups):
        members = groups[key]
        state_members = state_groups.get(key, [])
        state_key = state_by_pair.get(_equivalent_pair_key(members[0]))
        if state_key is not None and state_key != key:
            _planned_fail("history_identity_conflict", members[0]["event_id"], "decision_id")
        planned_equivalent = any(
            _is_order_prefix_part(member.get("part", "")) for member in members
        )
        state_equivalent = any(
            _is_valid_order_part(member.get("part", "")) for member in state_members
        )
        if not (planned_equivalent or state_equivalent):
            continue
        all_members: list[Mapping[str, Any]] = [*state_members, *members]
        error_field = _equivalent_members_error(all_members)
        if error_field is not None:
            _planned_fail("history_identity_conflict", members[0]["event_id"], error_field)
        if state_members:
            original_ids = {str(member.get("external_id", "")) for member in state_members}
            for member in members:
                if member["external_id"] not in original_ids:
                    _planned_fail("history_identity_conflict", member["event_id"], "external_id")
            if original_ids - {member["external_id"] for member in members}:
                _planned_fail("history_identity_conflict", members[0]["event_id"], "external_id")


def _preflight_core(
    history: object,
    ledger: Mapping[str, Any],
    planned_new: object,
    *,
    allow_active_exclusion: bool,
    legacy_candidates: bool = False,
    direct_preflight: bool = False,
) -> dict[str, Any]:
    if not isinstance(ledger, Mapping):
        raise Problem("history_invalid", 5, field="ledger")
    ledger_namespace = _validate_namespace(
        ledger.get("ledger_namespace"), code="history_invalid", exit_code=5
    )
    if history is None:
        planned, evidence_only = _normalize_planned(planned_new, ledger_namespace)
        pending_none: dict[str, set[str]] = {}
        for item in planned:
            pending_none.setdefault(item["event_id"], set()).add("history_uninitialized")
        for entry in evidence_only:
            pending_none.setdefault(entry["event_id"], set()).add("history_uninitialized")
        return {
            "pending": {
                event_id: sorted(codes) for event_id, codes in sorted(pending_none.items())
            },
            "exclude_external_ids": [],
            "excluded": {},
        }
    if isinstance(history, HistoryState):
        state = history
    elif isinstance(history, Mapping):
        state = _state_from_snapshot(history)
    else:
        raise Problem("history_invalid", 5, field="history")
    if state.ledger_namespace != ledger_namespace:
        raise Problem("history_namespace_mismatch", 5, field="ledger_namespace")
    planned, evidence_only = _normalize_planned(planned_new, ledger_namespace)
    pending: dict[str, set[str]] = {}

    def add_pending(event_id: str, code: str) -> None:
        pending.setdefault(event_id, set()).add(code)

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in planned:
        group = _evidence_group(item)
        if group is not None:
            groups.setdefault(group, []).append(item)
    _check_planned_equivalent_sets(groups, state)
    equivalent_state_keys = set(_equivalent_groups(_evidence_groups(list(state.items.values()))))
    dispositions: dict[str, str] = {}
    active_entries: list[dict[str, Any]] = []
    for item in planned:
        external_id = item["external_id"]
        event_id = item["event_id"]
        existing = state.items.get(external_id)
        if existing is not None:
            shared_id_mismatch = external_id.startswith("t2f2_") and (
                existing.get("item_id", "") != item.get("item_id", "")
                or existing.get("part", "") != item.get("part", "")
            )
            if (
                existing.get("business_fingerprint") != item["business_fingerprint"]
                or existing.get("anchor_record_id") != item["anchor_record_id"]
                or shared_id_mismatch
            ):
                _planned_fail("history_identity_conflict", event_id, "external_id")
            status = existing.get("status")
            if status == "active":
                active_entries.append(item)
                dispositions[external_id] = "active"
                continue
            if status == "issued":
                add_pending(event_id, "history_issued")
                dispositions[external_id] = "pending"
            elif status == "frozen":
                reason = existing.get("freeze_reason") or "frozen"
                add_pending(
                    event_id,
                    _FREEZE_PENDING_CODES.get(reason, "history_frozen"),
                )
                dispositions[external_id] = "pending"
            elif status == "absent":
                planned_group = _evidence_group(item)
                for record_id in item["record_ids"]:
                    owner = _record_owner(
                        state.items,
                        record_id,
                        exclude=external_id,
                        exclude_group=planned_group,
                    )
                    if owner is not None:
                        _planned_fail("history_conflict", event_id, "record_ids")
                dispositions[external_id] = "retry"
            else:
                _planned_fail("history_invalid", event_id, "status")
        else:
            planned_group = _evidence_group(item)
            anchor_taken = any(
                state.items[other].get("anchor_record_id") == item["anchor_record_id"]
                and not (
                    planned_group is not None
                    and _evidence_group(state.items[other]) == planned_group
                )
                for other in sorted(state.items)
            )
            if anchor_taken:
                _planned_fail("history_conflict", event_id, "anchor_record_id")
            for record_id in item["record_ids"]:
                if (
                    _record_owner(
                        state.items,
                        record_id,
                        exclude_group=planned_group,
                    )
                    is not None
                ):
                    _planned_fail("history_conflict", event_id, "record_ids")
            dispositions[external_id] = "new"
    excluded: dict[str, dict[str, Any]] = {}
    for item in active_entries:
        external_id = item["external_id"]
        event_id = item["event_id"]
        group = _evidence_group(item)
        can_exclude = False
        if allow_active_exclusion and group is not None:
            siblings = [
                sibling
                for sibling in groups.get(group, [])
                if sibling["external_id"] != external_id
            ]
            allowed_siblings = {"retry"} if group in equivalent_state_keys else {"new", "retry"}
            if any(
                dispositions.get(sibling["external_id"]) in allowed_siblings for sibling in siblings
            ):
                can_exclude = True
        if not can_exclude:
            _planned_fail("history_item_active", event_id, "external_id")
        excluded[external_id] = {
            "event_id": event_id,
            "item_id": item.get("item_id", ""),
            "part": item.get("part", ""),
            "status": "active_read_only",
        }
    planned_by_external: dict[str, dict[str, Any]] = {}
    planned_event_ids: dict[str, list[str]] = {}
    planned_records: dict[str, tuple[str, tuple[str, str, str] | None]] = {}
    for item in planned:
        external_id = item["external_id"]
        item_group = _evidence_group(item)
        for record_id in item["record_ids"]:
            planned_records.setdefault(record_id, (external_id, item_group))
        if external_id in excluded:
            continue
        planned_by_external[external_id] = item
        planned_event_ids.setdefault(external_id, []).append(item["event_id"])
    for entry in evidence_only:
        event_id = entry["event_id"]
        group = entry["group"]
        anchor = entry["anchor_record_id"]
        if anchor:
            for other in sorted(state.items):
                other_item = state.items[other]
                if group is not None and _evidence_group(other_item) == group:
                    continue
                if other_item.get("anchor_record_id") == anchor or anchor in other_item.get(
                    "evidence_record_ids", []
                ):
                    _planned_fail("history_conflict", event_id, "anchor_record_id")
        for record_id in entry["record_ids"]:
            if _record_owner(state.items, record_id, exclude_group=group) is not None:
                _planned_fail("history_conflict", event_id, "record_ids")
            prior = planned_records.get(record_id)
            if prior is not None and (group is None or prior[1] != group):
                _planned_fail("history_conflict", event_id, "record_ids")
            planned_records[record_id] = (f"evidence:{event_id}", group)
        entry_fingerprints = set(entry.get("evidence_fingerprints", []))
        if entry_fingerprints and any(
            entry_fingerprints & set(state.items[other].get("evidence_fingerprints", []))
            for other in state.items
        ):
            add_pending(event_id, "history_overlap_candidate")
    batch_pairs: set[tuple[str, str]] = set()
    for pair in _candidate_pairs(state.items, planned):
        left, right = pair["external_ids"]
        pure_batch = left not in state.items and right not in state.items
        if pure_batch:
            if legacy_candidates:
                code = "history_overlap_candidate"
            elif direct_preflight:
                code = "strong_overlap_candidate"
            else:
                batch_pairs.add((left, right) if left <= right else (right, left))
                continue
        else:
            code = "history_overlap_candidate"
        for external_id in (left, right):
            if external_id in planned_by_external:
                for event_id in planned_event_ids.get(external_id, []):
                    add_pending(event_id, code)
    result: dict[str, Any] = {
        "pending": {event_id: sorted(codes) for event_id, codes in sorted(pending.items())},
        "exclude_external_ids": sorted(excluded),
        "excluded": {external_id: excluded[external_id] for external_id in sorted(excluded)},
    }
    if batch_pairs:
        result["batch_pairs"] = [list(pair) for pair in sorted(batch_pairs)]
    return result


def preflight(
    history: object,
    ledger: Mapping[str, Any],
    planned_new: object,
    *,
    _legacy_candidates: bool = False,
) -> dict[str, list[str]]:
    """Read-only check of planned new items against loaded history state.

    Returns event_id -> sorted pending codes for unresolved readback states.
    Hard conflicts raise ``Problem`` (5); malformed state raises ``Problem``.
    ``history=None`` reports ``history_uninitialized`` for every planned event.
    Pure-batch candidate pairs use ``strong_overlap_candidate``; legacy replay
    restores ``history_overlap_candidate``.
    """
    result = _preflight_core(
        history,
        ledger,
        planned_new,
        allow_active_exclusion=False,
        legacy_candidates=_legacy_candidates,
        direct_preflight=True,
    )
    return result["pending"]


def preflight_plan(
    history: object,
    ledger: Mapping[str, Any],
    planned_new: object,
    *,
    _legacy_candidates: bool = False,
) -> dict[str, Any]:
    """Part-aware preflight returning pending codes and read-only exclusions.

    Active outputs of a multi-output t2f2 item group are excluded only when a
    sibling output in the same event/item/anchor group is new or a confirmed
    absent retry; equivalent_set groups require a trusted absent retry and the
    complete original group in the plan.  Pure-batch candidate pairs are
    reported separately as ``batch_pairs`` instead of pending codes.
    """
    return _preflight_core(
        history,
        ledger,
        planned_new,
        allow_active_exclusion=True,
        legacy_candidates=_legacy_candidates,
        direct_preflight=False,
    )


def check_evidence(
    history: object,
    ledger: Mapping[str, Any],
    evidence_by_event: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """Read-only ownership check for zero-output or related evidence record ids.

    Hard conflicts raise ``Problem("history_conflict", 5, ref=event_id)`` when
    any record id is owned by a history item (or another planned event).
    ``history=None`` reports ``history_uninitialized`` for every event.
    """
    if not isinstance(ledger, Mapping):
        raise Problem("history_invalid", 5, field="ledger")
    ledger_namespace = _validate_namespace(
        ledger.get("ledger_namespace"), code="history_invalid", exit_code=5
    )
    if not isinstance(evidence_by_event, Mapping):
        raise Problem("history_invalid", 5, field="evidence")
    normalized: dict[str, list[str]] = {}
    for event_id_raw, record_ids_raw in evidence_by_event.items():
        if not isinstance(event_id_raw, str) or not _valid_token(event_id_raw):
            raise Problem("history_invalid", 5, field="event_id")
        try:
            normalized[event_id_raw] = _normalize_record_ids(
                record_ids_raw,
                code="history_invalid",
                exit_code=5,
            )
        except Problem:
            raise Problem(
                "history_invalid",
                5,
                ref=event_id_raw,
                field="record_ids",
            ) from None
    if history is None:
        return {event_id: ["history_uninitialized"] for event_id in sorted(normalized)}
    if isinstance(history, HistoryState):
        state = history
    elif isinstance(history, Mapping):
        state = _state_from_snapshot(history)
    else:
        raise Problem("history_invalid", 5, field="history")
    if state.ledger_namespace != ledger_namespace:
        raise Problem("history_namespace_mismatch", 5, field="ledger_namespace")
    owners: dict[str, str] = {}
    for event_id in sorted(normalized):
        for record_id in normalized[event_id]:
            prior = owners.get(record_id)
            if prior is not None and prior != event_id:
                raise Problem("history_conflict", 5, ref=event_id, field="record_ids")
            owners[record_id] = event_id
            if _record_owner(state.items, record_id) is not None:
                raise Problem("history_conflict", 5, ref=event_id, field="record_ids")
    return {}
