"""Project accepted transactions to Data Importer v2.3.12 files.

This module is a pure local projection: it performs no network or ledger I/O.
The CSV and JSON are candidates for the manual Data Importer upload step; the
module does not submit them or claim that any transaction has been posted.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, NoReturn, TypeGuard

from .models import TARGET_TIMEZONE, Problem

_CORE_VERSION = "6.7.23"
_IMPORTER_VERSION = "2.3.12"
_ACCOUNT_TYPES = frozenset({"asset", "expense", "revenue"})
_TRANSACTION_TYPES = frozenset({"withdrawal", "deposit", "transfer"})
_MAX_ACCOUNT_ID = 100000
_MAX_ACCOUNT_NAME = 255
_MIN_DATE = date(1984, 1, 1)
_MAX_BOOK_DATE = date(2038, 1, 16)
_MAX_AMOUNT = Decimal("10019092020")
_MAX_DESCRIPTION = 1000
_MAX_NOTES = 32768
_MAX_TAGS = 255
_MAX_TAG_LENGTH = 255
_MAX_EXTERNAL_ID = 255

_POSITIVE_ID_RE = re.compile(r"[1-9][0-9]*")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_AMOUNT_RE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_DATETIME_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})")

_CSV_HEADER = (
    "date",
    "description",
    "amount",
    "currency_code",
    "asset_id",
    "opposing_id",
    "opposing_name",
    "foreign_amount",
    "foreign_currency_code",
    "category_id",
    "budget_id",
    "tags",
    "notes",
    "book_date",
    "external_id",
)

_ROLES = (
    "date_transaction",
    "description",
    "amount",
    "currency-code",
    "account-id",
    "opposing-id",
    "opposing-name",
    "amount_foreign",
    "foreign-currency-code",
    "category-id",
    "budget-id",
    "tags-comma",
    "note",
    "date_book",
    "external-id",
)

_LEDGER_REQUIRED = (
    "ledger_namespace",
    "target_versions",
    "timezone",
    "default_asset_id",
    "accounts",
    "currencies",
    "categories",
    "budgets",
    "checks",
)
_LEDGER_KEYS = frozenset((*_LEDGER_REQUIRED, "accounts_complete"))
_VERSION_KEYS = frozenset({"core", "importer"})
_ACCOUNT_KEYS = frozenset({"id", "type", "name", "currency_code"})
_CURRENCY_KEYS = frozenset({"code", "decimal_places"})
_CATALOG_ITEM_KEYS = frozenset({"id", "name"})

_TRANSACTION_KEYS = (
    "decision_id",
    "record_ids",
    "external_id",
    "identity_scope",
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
_TRANSACTION_KEY_SET = frozenset(_TRANSACTION_KEYS)


@dataclass(frozen=True)
class _Catalog:
    accounts: dict[str, dict[str, Any]]
    currencies: dict[str, int]
    categories: frozenset[str]
    budgets: frozenset[str]
    accounts_complete: bool
    reserved_name_keys: frozenset[str]


@dataclass(frozen=True)
class _ResolvedAccount:
    account: dict[str, Any] | None
    new_name: str


def _raise(code: str, exit_code: int, *, ref: str = "", field: str = "") -> NoReturn:
    raise Problem(code, exit_code, ref=ref, field=field)


def _is_str(value: object) -> TypeGuard[str]:
    return type(value) is str


def _is_list(value: object) -> TypeGuard[list[Any]]:
    return type(value) is list


def _is_dict(value: object) -> TypeGuard[dict[str, Any]]:
    return type(value) is dict


def _is_bool(value: object) -> TypeGuard[bool]:
    return type(value) is bool


def _is_int(value: object) -> TypeGuard[int]:
    return type(value) is int


def _positive_id(value: object, *, code: str, exit_code: int, field: str, ref: str = "") -> str:
    if not _is_str(value) or _POSITIVE_ID_RE.fullmatch(value) is None:
        _raise(code, exit_code, ref=ref, field=field)
    return value


def _is_safe_text(value: str) -> bool:
    """Reject text that known importer cleaning or PHP CSV parsing would alter."""
    if not value or value != value.strip():
        return False
    for char in value:
        if char != " " and char.isspace():
            return False
        category = unicodedata.category(char)
        if category.startswith("C") or category in {"Zl", "Zp"}:
            return False
    if value.endswith("\\"):
        return False
    return '\\"' not in value


def _valid_external_id(value: object) -> TypeGuard[str]:
    if not _is_str(value) or not 1 <= len(value) <= _MAX_EXTERNAL_ID:
        return False
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in value):
        return False
    if value.endswith("\\"):
        return False
    return '\\"' not in value


def _name_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def _parse_projected_datetime(
    value: object,
    *,
    field: str,
    ref: str,
    max_day: date | None = None,
) -> str:
    if not _is_str(value):
        _raise("date_invalid", 6, ref=ref, field=field)
    match = _DATETIME_RE.fullmatch(value)
    if match is None:
        _raise("date_invalid", 6, ref=ref, field=field)
    try:
        parsed = datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6)),
        )
    except ValueError:
        _raise("date_invalid", 6, ref=ref, field=field)
    parsed_day = parsed.date()
    if parsed_day < _MIN_DATE or (max_day is not None and parsed_day > max_day):
        _raise("date_out_of_range", 6, ref=ref, field=field)
    return value


def _format_amount(raw: object, decimal_places: int, *, ref: str, field: str = "amount") -> str:
    if not _is_str(raw) or _AMOUNT_RE.fullmatch(raw) is None:
        _raise("amount_invalid", 6, ref=ref, field=field)
    scale = 100 if decimal_places == 2 else 1
    try:
        with localcontext() as context:
            context.prec = max(50, len(raw) + 10)
            value = Decimal(raw)
            if not value.is_finite() or value <= 0 or value >= _MAX_AMOUNT:
                _raise("amount_out_of_range", 6, ref=ref, field=field)
            scaled = value * scale
            if scaled != scaled.to_integral_value():
                _raise("amount_precision", 6, ref=ref, field=field)
            units = int(scaled)
    except InvalidOperation:
        _raise("amount_invalid", 6, ref=ref, field=field)
    if scale == 100:
        return f"{units // 100}.{units % 100:02d}"
    return str(units)


def _validate_currency(
    value: object, catalog: _Catalog, *, field: str, ref: str
) -> tuple[str, int]:
    if not _is_str(value) or _CURRENCY_RE.fullmatch(value) is None:
        _raise("currency_invalid", 6, ref=ref, field=field)
    places = catalog.currencies.get(value)
    if places is None:
        _raise("unknown_currency", 6, ref=ref, field=field)
    return value, places


def _validate_simple_catalog(
    value: object, *, field: str, code: str
) -> tuple[frozenset[str], frozenset[str]]:
    if not _is_list(value):
        _raise(code, 2, field=field)
    seen: set[str] = set()
    name_keys: set[str] = set()
    for item in value:
        if not _is_dict(item) or set(item) != _CATALOG_ITEM_KEYS:
            _raise(code, 2, field=field)
        item_id = _positive_id(item["id"], code=code, exit_code=2, field=field)
        if item_id in seen:
            _raise("duplicate_catalog_id", 2, field=field)
        name = item["name"]
        if not _is_str(name) or not name.strip():
            _raise(code, 2, field=field)
        seen.add(item_id)
        name_keys.add(_name_key(name))
    return frozenset(seen), frozenset(name_keys)


def _validate_ledger_catalog(ledger: object) -> _Catalog:
    if not _is_dict(ledger):
        _raise("ledger_not_object", 2, field="ledger")
    for key in ledger:
        if key not in _LEDGER_KEYS:
            _raise("unknown_ledger_field", 2, field="ledger")
    for key in _LEDGER_REQUIRED:
        if key not in ledger:
            _raise("missing_ledger_field", 2, field=key)

    namespace = ledger["ledger_namespace"]
    if not _is_str(namespace) or not _is_safe_text(namespace):
        _raise("ledger_namespace_invalid", 2, field="ledger_namespace")

    versions = ledger["target_versions"]
    if not _is_dict(versions) or set(versions) != _VERSION_KEYS:
        _raise("target_versions_invalid", 2, field="target_versions")
    if not _is_str(versions["core"]) or versions["core"] != _CORE_VERSION:
        _raise("target_version_mismatch", 2, field="target_versions.core")
    if not _is_str(versions["importer"]) or versions["importer"] != _IMPORTER_VERSION:
        _raise("target_version_mismatch", 2, field="target_versions.importer")

    timezone_name = ledger["timezone"]
    if not _is_str(timezone_name) or timezone_name != TARGET_TIMEZONE:
        _raise("timezone_mismatch", 2, field="timezone")

    raw_currencies = ledger["currencies"]
    if not _is_list(raw_currencies):
        _raise("currencies_invalid", 2, field="currencies")
    currencies: dict[str, int] = {}
    for item in raw_currencies:
        if not _is_dict(item) or set(item) != _CURRENCY_KEYS:
            _raise("currency_invalid", 2, field="currencies")
        code = item["code"]
        if not _is_str(code) or _CURRENCY_RE.fullmatch(code) is None:
            _raise("currency_invalid", 2, field="currencies")
        if code in currencies:
            _raise("duplicate_currency", 2, field="currencies")
        places = item["decimal_places"]
        if not _is_int(places) or places < 0:
            _raise("currency_invalid", 2, field="currencies")
        if places not in (0, 2):
            _raise("unsupported_currency_precision", 6, field="currencies")
        currencies[code] = places

    raw_accounts = ledger["accounts"]
    if not _is_list(raw_accounts):
        _raise("accounts_invalid", 2, field="accounts")
    accounts: dict[str, dict[str, Any]] = {}
    account_name_keys: set[str] = set()
    for item in raw_accounts:
        if not _is_dict(item) or set(item) != _ACCOUNT_KEYS:
            _raise("account_invalid", 2, field="accounts")
        account_id = _positive_id(item["id"], code="account_invalid", exit_code=2, field="accounts")
        if account_id in accounts:
            _raise("duplicate_account", 2, field="accounts")
        account_type = item["type"]
        if not _is_str(account_type) or account_type not in _ACCOUNT_TYPES:
            _raise("account_invalid", 2, field="accounts")
        name = item["name"]
        if not _is_str(name) or not name.strip():
            _raise("account_invalid", 2, field="accounts")
        account_name_keys.add(_name_key(name))
        currency_code = item["currency_code"]
        if currency_code is None:
            if account_type == "asset":
                _raise("account_invalid", 2, field="accounts")
        elif not _is_str(currency_code) or currency_code not in currencies:
            _raise("account_invalid", 2, field="accounts")
        accounts[account_id] = {
            "id": account_id,
            "type": account_type,
            "name": name,
            "currency_code": currency_code,
        }

    default_id = _positive_id(
        ledger["default_asset_id"],
        code="default_asset_invalid",
        exit_code=2,
        field="default_asset_id",
    )
    if len(default_id) > 6 or (len(default_id) == 6 and default_id > str(_MAX_ACCOUNT_ID)):
        _raise("default_asset_invalid", 2, field="default_asset_id")
    default_account = accounts.get(default_id)
    if default_account is None or default_account["type"] != "asset":
        _raise("default_asset_invalid", 2, field="default_asset_id")

    categories, category_name_keys = _validate_simple_catalog(
        ledger["categories"], field="categories", code="category_invalid"
    )
    budgets, budget_name_keys = _validate_simple_catalog(
        ledger["budgets"], field="budgets", code="budget_invalid"
    )

    checks = ledger["checks"]
    if not _is_list(checks):
        _raise("checks_invalid", 2, field="checks")
    if "accounts_complete" in ledger and not _is_bool(ledger["accounts_complete"]):
        _raise("accounts_complete_invalid", 2, field="accounts_complete")

    return _Catalog(
        accounts=accounts,
        currencies=currencies,
        categories=categories,
        budgets=budgets,
        accounts_complete=ledger.get("accounts_complete") is True,
        reserved_name_keys=frozenset(account_name_keys | category_name_keys | budget_name_keys),
    )


def validate_ledger(ledger: dict[str, Any]) -> None:
    """Validate a strict offline ledger snapshot; exit 2 for config errors."""
    _validate_ledger_catalog(ledger)


def _transaction_list(value: object) -> list[Any]:
    if not _is_list(value):
        _raise("transactions_invalid", 6, field="transactions")
    if not value:
        _raise("no_transactions", 6, field="transactions")
    return value


def _validate_transaction_shape(item: object, *, ref: str) -> dict[str, Any]:
    if not _is_dict(item):
        _raise("transaction_not_object", 6, ref=ref, field="transaction")
    for key in item:
        if key not in _TRANSACTION_KEY_SET:
            _raise("unknown_transaction_field", 6, ref=ref, field="transaction")
    for key in _TRANSACTION_KEYS:
        if key not in item:
            _raise("missing_transaction_field", 6, ref=ref, field=key)
    return item


def _resolve_account_ref(
    value: object,
    *,
    side: str,
    catalog: _Catalog,
    ref: str,
    allow_new_type: str | None,
    new_counterparties: dict[str, tuple[str, str]],
) -> _ResolvedAccount:
    if not _is_dict(value):
        _raise("account_ref_invalid", 6, ref=ref, field=side)
    keys = set(value)
    if keys == {"id"}:
        account_id = _positive_id(
            value["id"],
            code="account_id_invalid",
            exit_code=6,
            field=f"{side}.id",
            ref=ref,
        )
        account = catalog.accounts.get(account_id)
        if account is None:
            _raise("unknown_account", 6, ref=ref, field=f"{side}.id")
        return _ResolvedAccount(account=account, new_name="")
    if keys == {"name", "type"}:
        name = value["name"]
        if not _is_str(name) or not 1 <= len(name) <= _MAX_ACCOUNT_NAME or not _is_safe_text(name):
            _raise("account_ref_invalid", 6, ref=ref, field=f"{side}.name")
        if allow_new_type is None:
            _raise(
                "new_counterparty_unsupported",
                6,
                ref=ref,
                field=f"{side}.name",
            )
        account_type = value["type"]
        if not _is_str(account_type) or account_type != allow_new_type:
            _raise("new_account_type_unsupported", 6, ref=ref, field=f"{side}.type")
        if not catalog.accounts_complete:
            _raise("accounts_incomplete", 6, ref=ref, field="accounts_complete")
        name_key = _name_key(name)
        if name_key in catalog.reserved_name_keys:
            _raise("account_name_conflict", 6, ref=ref, field=f"{side}.name")
        previous = new_counterparties.get(name_key)
        if previous is not None:
            previous_name, previous_type = previous
            if previous_type != account_type or previous_name != name:
                _raise("account_name_conflict", 6, ref=ref, field=f"{side}.name")
        new_counterparties[name_key] = (name, account_type)
        return _ResolvedAccount(account=None, new_name=name)
    _raise("account_ref_invalid", 6, ref=ref, field=side)


def _project_transaction(
    tx: dict[str, Any],
    catalog: _Catalog,
    *,
    ref: str,
    seen_external_ids: set[str],
    new_counterparties: dict[str, tuple[str, str]],
) -> list[str]:
    if not _is_str(tx["decision_id"]) or not _is_safe_text(tx["decision_id"]):
        _raise("decision_id_invalid", 6, ref=ref, field="decision_id")

    record_ids = tx["record_ids"]
    if not _is_list(record_ids) or not record_ids:
        _raise("record_ids_invalid", 6, ref=ref, field="record_ids")
    seen_record_ids: set[str] = set()
    for record_id in record_ids:
        if not _is_str(record_id) or not _is_safe_text(record_id):
            _raise("record_ids_invalid", 6, ref=ref, field="record_ids")
        if record_id in seen_record_ids:
            _raise("record_ids_invalid", 6, ref=ref, field="record_ids")
        seen_record_ids.add(record_id)

    external_id = tx["external_id"]
    if not _valid_external_id(external_id):
        _raise("external_id_invalid", 6, ref=ref, field="external_id")
    if external_id in seen_external_ids:
        _raise("duplicate_external_id", 6, ref=ref, field="external_id")
    seen_external_ids.add(external_id)

    scope = tx["identity_scope"]
    if not _is_str(scope) or scope != "batch_only":
        _raise("identity_scope_unsupported", 6, ref=ref, field="identity_scope")

    kind = tx["type"]
    if not _is_str(kind) or kind not in _TRANSACTION_TYPES:
        _raise("transaction_type_invalid", 6, ref=ref, field="type")

    currency_code, main_places = _validate_currency(
        tx["currency_code"], catalog, field="currency_code", ref=ref
    )
    amount_text = _format_amount(tx["amount"], main_places, ref=ref)

    date_text = _parse_projected_datetime(tx["date"], field="date", ref=ref)
    book_date = tx["book_date"]
    if not _is_str(book_date):
        _raise("date_invalid", 6, ref=ref, field="book_date")
    if book_date:
        _parse_projected_datetime(book_date, field="book_date", ref=ref, max_day=_MAX_BOOK_DATE)
    if not _is_bool(tx["time_padded"]):
        _raise("time_padded_invalid", 6, ref=ref, field="time_padded")

    source_ref = _resolve_account_ref(
        tx["source"],
        side="source",
        catalog=catalog,
        ref=ref,
        allow_new_type="revenue" if kind == "deposit" else None,
        new_counterparties=new_counterparties,
    )
    source = source_ref.account
    new_source_name = source_ref.new_name
    destination_ref = _resolve_account_ref(
        tx["destination"],
        side="destination",
        catalog=catalog,
        ref=ref,
        allow_new_type="expense" if kind == "withdrawal" else None,
        new_counterparties=new_counterparties,
    )
    destination = destination_ref.account
    new_destination_name = destination_ref.new_name

    if kind == "withdrawal":
        source_role, destination_role = "asset", "expense"
    elif kind == "deposit":
        source_role, destination_role = "revenue", "asset"
    else:
        source_role = destination_role = "asset"

    if source is None:
        if kind != "deposit":
            _raise("account_ref_invalid", 6, ref=ref, field="source")
    elif source["type"] != source_role:
        _raise("account_type_mismatch", 6, ref=ref, field="source.id")
    if destination is None:
        if kind != "withdrawal":
            _raise("account_ref_invalid", 6, ref=ref, field="destination")
    elif destination["type"] != destination_role:
        _raise("account_type_mismatch", 6, ref=ref, field="destination.id")
    if kind == "transfer":
        if source is None or destination is None:
            _raise("account_ref_invalid", 6, ref=ref, field="destination")
        if source["id"] == destination["id"]:
            _raise("same_account_transfer", 6, ref=ref, field="destination.id")

    if kind == "deposit":
        if destination is None:
            _raise("account_ref_invalid", 6, ref=ref, field="destination")
        main_asset = destination
    else:
        if source is None:
            _raise("account_ref_invalid", 6, ref=ref, field="source")
        main_asset = source
    if main_asset["currency_code"] != currency_code:
        _raise("account_currency_mismatch", 6, ref=ref, field="currency_code")

    foreign_amount_raw = tx["foreign_amount"]
    if not _is_str(foreign_amount_raw):
        _raise("foreign_amount_invalid", 6, ref=ref, field="foreign_amount")
    foreign_currency_raw = tx["foreign_currency_code"]
    if not _is_str(foreign_currency_raw):
        _raise("foreign_currency_invalid", 6, ref=ref, field="foreign_currency_code")
    if bool(foreign_amount_raw) != bool(foreign_currency_raw):
        field = "foreign_amount" if not foreign_amount_raw else "foreign_currency_code"
        _raise("foreign_currency_pair_incomplete", 6, ref=ref, field=field)
    has_foreign = bool(foreign_amount_raw)
    foreign_currency = ""
    foreign_amount_text = ""
    if has_foreign:
        foreign_currency, foreign_places = _validate_currency(
            foreign_currency_raw,
            catalog,
            field="foreign_currency_code",
            ref=ref,
        )
        foreign_amount_text = _format_amount(
            foreign_amount_raw,
            foreign_places,
            ref=ref,
            field="foreign_amount",
        )

    opposing_name = ""
    opposing_id = ""
    foreign_out_amount = ""
    foreign_out_currency = ""
    if kind == "withdrawal":
        if source is None:
            _raise("account_ref_invalid", 6, ref=ref, field="source")
        asset_id = source["id"]
        if new_destination_name:
            opposing_name = new_destination_name
            if has_foreign:
                _raise(
                    "new_counterparty_dual_currency_unsupported",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
        else:
            if destination is None:
                _raise("account_ref_invalid", 6, ref=ref, field="destination")
            opposing_id = destination["id"]
        if has_foreign:
            if currency_code != "CNY":
                _raise("dual_currency_unsupported", 6, ref=ref, field="currency_code")
            if foreign_currency != "USD":
                _raise(
                    "dual_currency_unsupported",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
            foreign_out_amount = foreign_amount_text
            foreign_out_currency = foreign_currency
        signed_amount = f"-{amount_text}"
    elif kind == "deposit":
        if destination is None:
            _raise("account_ref_invalid", 6, ref=ref, field="destination")
        asset_id = destination["id"]
        if new_source_name:
            opposing_name = new_source_name
        else:
            if source is None:
                _raise("account_ref_invalid", 6, ref=ref, field="source")
            opposing_id = source["id"]
        if has_foreign:
            if new_source_name:
                _raise(
                    "new_counterparty_dual_currency_unsupported",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
            if currency_code != "CNY":
                _raise("dual_currency_unsupported", 6, ref=ref, field="currency_code")
            if foreign_currency != "USD":
                _raise(
                    "dual_currency_unsupported",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
            foreign_out_amount = foreign_amount_text
            foreign_out_currency = foreign_currency
        signed_amount = amount_text
    else:
        if source is None or destination is None:
            _raise("account_ref_invalid", 6, ref=ref, field="destination")
        asset_id = source["id"]
        opposing_id = destination["id"]
        if has_foreign:
            if source["currency_code"] == destination["currency_code"]:
                _raise(
                    "same_currency_transfer_foreign_unsupported",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
            if (
                foreign_currency != destination["currency_code"]
                or foreign_currency == currency_code
            ):
                _raise(
                    "foreign_currency_account_mismatch",
                    6,
                    ref=ref,
                    field="foreign_currency_code",
                )
            foreign_out_amount = foreign_amount_text
            foreign_out_currency = foreign_currency
        elif source["currency_code"] != destination["currency_code"]:
            _raise(
                "cross_currency_transfer_missing_foreign",
                6,
                ref=ref,
                field="foreign_amount",
            )
        signed_amount = f"-{amount_text}"

    description = tx["description"]
    if (
        not _is_str(description)
        or len(description) > _MAX_DESCRIPTION
        or not _is_safe_text(description)
    ):
        _raise("description_invalid", 6, ref=ref, field="description")

    notes = tx["notes"]
    if not _is_str(notes) or len(notes) > _MAX_NOTES:
        _raise("notes_invalid", 6, ref=ref, field="notes")
    if notes and not _is_safe_text(notes):
        _raise("notes_invalid", 6, ref=ref, field="notes")

    raw_tags = tx["tags"]
    if not _is_list(raw_tags) or len(raw_tags) > _MAX_TAGS:
        _raise("tags_invalid", 6, ref=ref, field="tags")
    seen_tags: set[str] = set()
    seen_folded_tags: set[str] = set()
    normalized_tags: list[str] = []
    for tag in raw_tags:
        if (
            not _is_str(tag)
            or not tag
            or len(tag) > _MAX_TAG_LENGTH
            or "," in tag
            or not _is_safe_text(tag)
        ):
            _raise("tag_invalid", 6, ref=ref, field="tags")
        folded = tag.casefold()
        if tag in seen_tags or folded in seen_folded_tags:
            _raise("duplicate_tag", 6, ref=ref, field="tags")
        seen_tags.add(tag)
        seen_folded_tags.add(folded)
        normalized_tags.append(tag)
    tags_cell = ",".join(normalized_tags)

    category_id = tx["category_id"]
    if not _is_str(category_id):
        _raise("category_invalid", 6, ref=ref, field="category_id")
    if category_id:
        _positive_id(
            category_id,
            code="category_invalid",
            exit_code=6,
            field="category_id",
            ref=ref,
        )
        if category_id not in catalog.categories:
            _raise("unknown_category", 6, ref=ref, field="category_id")

    budget_id = tx["budget_id"]
    if not _is_str(budget_id):
        _raise("budget_invalid", 6, ref=ref, field="budget_id")
    if budget_id:
        if kind != "withdrawal":
            _raise("budget_not_allowed", 6, ref=ref, field="budget_id")
        _positive_id(
            budget_id,
            code="budget_invalid",
            exit_code=6,
            field="budget_id",
            ref=ref,
        )
        if budget_id not in catalog.budgets:
            _raise("unknown_budget", 6, ref=ref, field="budget_id")

    return [
        date_text,
        description,
        signed_amount,
        currency_code,
        asset_id,
        opposing_id,
        opposing_name,
        foreign_out_amount,
        foreign_out_currency,
        category_id,
        budget_id,
        tags_cell,
        notes,
        book_date,
        external_id,
    ]


def _encode_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(
        buffer,
        delimiter=",",
        quotechar='"',
        quoting=csv.QUOTE_ALL,
        lineterminator="\r\n",
        doublequote=True,
    )
    writer.writerow(_CSV_HEADER)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _make_config(default_account: int) -> dict[str, Any]:
    return {
        "version": 3,
        "flow": "file",
        "delimiter": "comma",
        "headers": True,
        "conversion": False,
        "default_account": default_account,
        "rules": False,
        "skip_form": False,
        "add_import_tag": False,
        "roles": list(_ROLES),
        "do_mapping": [False] * len(_ROLES),
        "mapping": {},
        "duplicate_detection_method": "cell",
        "ignore_duplicate_lines": False,
        "ignore_duplicate_transactions": False,
        "unique_column_index": 14,
        "unique_column_type": "external-id",
        "date": "Y-m-d H:i:s",
        "webhooks": False,
    }


def render(
    transactions: list[dict[str, Any]], ledger: dict[str, Any]
) -> tuple[bytes, dict[str, Any]]:
    """Validate and project transactions, returning UTF-8 CSV bytes and JSON config."""
    catalog = _validate_ledger_catalog(ledger)
    checked_transactions = _transaction_list(transactions)

    rows: list[list[str]] = []
    seen_external_ids: set[str] = set()
    new_counterparties: dict[str, tuple[str, str]] = {}
    for index, item in enumerate(checked_transactions, start=1):
        ref = f"tx{index}"
        tx = _validate_transaction_shape(item, ref=ref)
        rows.append(
            _project_transaction(
                tx,
                catalog,
                ref=ref,
                seen_external_ids=seen_external_ids,
                new_counterparties=new_counterparties,
            )
        )

    csv_bytes = _encode_csv(rows)
    config = _make_config(int(ledger["default_asset_id"]))
    return csv_bytes, config
