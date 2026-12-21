"""Shared domain primitives: diagnostics, canonical JSON, digests and schemas.

Only functions in this module define the shared wire representations used by all
table2firefly modules.  No amount arithmetic happens here; callers keep amounts as
strings, ``Decimal`` or integer cents.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

# ---------------------------------------------------------------------------
# Schema identifiers and fixed column sets
# ---------------------------------------------------------------------------

EVIDENCE_SCHEMA = "t2f-evidence/1"
MANIFEST_SCHEMA = "t2f-manifest/1"
DECISIONS_SCHEMA = "t2f-decisions/1"
CLI_SCHEMA = "t2f-cli/1"
REVIEW_SCHEMA = "t2f-review/1"
RECONCILE_SCHEMA = "t2f-reconcile/1"
CHECKSUMS_SCHEMA = "t2f-checksums/1"

TARGET_TIMEZONE = "Asia/Shanghai"

RECORD_COLUMNS: tuple[str, ...] = (
    # Program generated, read-only
    "record_id",
    "ref",
    "file_id",
    "source",
    "variant",
    "source_file",
    "sheet",
    "record_no",
    "line_start",
    "line_end",
    "sheet_row",
    # Raw evidence, read-only
    "transaction_id_raw",
    "order_id_raw",
    "related_id_raw",
    "account_raw",
    "counterparty_raw",
    "counterparty_account_raw",
    "item_raw",
    "method_raw",
    "memo_raw",
    "kind_raw",
    "status_raw",
    "category_raw",
    "occurred_raw",
    "booked_raw",
    "amount_raw",
    "actual_raw",
    "currency_raw",
    "direction_raw",
    "debit_raw",
    "credit_raw",
    "booked_debit_raw",
    "booked_credit_raw",
    "booked_currency_raw",
    "balance_raw",
    "foreign_amount_raw",
    "foreign_currency_raw",
    "raw_cells_json",
    # Program derived, read-only
    "transaction_id",
    "order_id",
    "related_id",
    "occurred_at",
    "time_precision",
    "booked_at",
    "book_precision",
    "timezone",
    "amount",
    "currency",
    "actual_amount",
    "actual_currency",
    "direction",
    "foreign_amount",
    "foreign_currency",
    "balance",
    "balance_currency",
    "flags_json",
)

RECORD_COLUMN_SET: frozenset[str] = frozenset(RECORD_COLUMNS)

# Extra columns appended to ``resolved.csv`` after the evidence columns.
RESOLVED_DECISION_COLUMNS: tuple[str, ...] = (
    "decision_id",
    "action",
    "member_role",
    "anchor_ref",
    "reason_code",
    "reason",
    "links_json",
    "existing_group_id",
    "existing_journal_id",
    "transaction_ref",
    "external_id",
    "validation_state",
)

DECISION_HEADER_KEYS: frozenset[str] = frozenset(
    {"schema", "batch_id", "ledger_digest", "rules_ref"}
)

VALID_ACTIONS: frozenset[str] = frozenset({"import", "existing", "exclude", "pending"})

# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


class Problem(Exception):
    """A safe, categorised failure.

    ``code`` is a fixed diagnostic code, ``exit_code`` is the documented CLI exit
    code and ``ref``/``field`` are program-generated short references or fixed
    field names.  Never place external input, file names or raw exception text
    into these attributes (or into ``str(problem)``).
    """

    def __init__(self, code: str, exit_code: int, *, ref: str = "", field: str = "") -> None:
        self.code = str(code)
        self.exit_code = int(exit_code)
        self.ref = str(ref)
        self.field = str(field)
        super().__init__(self.code)


# ---------------------------------------------------------------------------
# Canonical JSON and digests
# ---------------------------------------------------------------------------


def canonical(obj: Any) -> str:
    """Return compact, key-sorted JSON with UTF-8 semantics.

    Non-finite numbers and values that are not JSON-serialisable raise
    ``ValueError``.  No trailing newline is added.
    """
    try:
        return json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except TypeError, ValueError:
        raise ValueError("value is not canonical JSON") from None


def digest(obj: Any) -> str:
    """SHA-256 (lower-case hex) of the UTF-8 bytes of :func:`canonical`."""
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def _reject_float(_value: str) -> Any:
    raise ValueError("floating point numbers are not allowed")


def _reject_constant(_value: str) -> Any:
    raise ValueError("non-finite numbers are not allowed")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def load_json(text: str) -> Any:
    """Parse strict JSON: no duplicate keys, no floats, no NaN/Infinity.

    Raises ``ValueError`` (including ``json.JSONDecodeError``) for any failure.
    """
    if not isinstance(text, str):
        raise ValueError("JSON input must be text")
    try:
        return json.loads(
            text,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except ValueError:
        raise ValueError("invalid JSON") from None
    except RecursionError:
        raise ValueError("invalid JSON") from None
