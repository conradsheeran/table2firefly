"""Deterministic purchase-equivalence and independence proofs for /2.1 items.

Pure functions over supplied evidence rows only: no ledger I/O, no floating
point, no description/keyword heuristics and no mutation of inputs.  Hard
contradictions raise ``Problem(..., 5)``; insufficient evidence raises
``Problem(..., 6)`` and hard contradictions are reported first.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn

from . import movement
from .models import Problem, digest
from .money_proofs import (
    AMOUNT_FIELDS,
    EXPLICIT_DIRECTIONS,
    format_time,
    is_currency,
    is_id,
    is_key,
    is_str,
    parse_record_money,
    record_direction,
    require_record_row,
)

_SET_KEYS = frozenset({"item_id", "kind", "refs", "bank_refs", "orders"})
_NEW_KEYS = frozenset(
    {"item_id", "kind", "refs", "primary", "anchor", "transaction", "basis", "independence"}
)
_BANK_SOURCES = movement._SINGLE_ACCOUNT_BANK_SOURCES
_PLATFORM_SOURCES = movement._PLATFORM_SOURCES
_GENERIC_FILES = movement._GENERIC_ACCOUNT_VALUES | {"unknown", "none", "null", "placeholder"}
_GENERIC_MERCHANTS = frozenset(
    {
        "",
        "/",
        "-",
        "--",
        "—",
        "N/A",
        "NA",
        "无",
        "未知",
        "其他",
        "商户",
        "平台",
        "支付宝",
        "微信",
        "微信支付",
        "财付通",
    }
)
_PLACEHOLDER_IDS = frozenset({"-", "--", "/", "n/a", "na", "null", "none", "无", "未知", "—", "0"})
_SUCCESS_STATUSES = frozenset({"交易成功", "支付成功"})
_STATUS_BAD = ("退款", "退还", "关闭", "撤销", "取消", "失败")
_ALLOWED_FLAGS = frozenset({"time_seconds_normalized"})
_RELATION_FLAGS = frozenset({"prefix_match", "prefix_match_ambiguous"})
_BANK_ALIASES = {
    "工商银行": "工商银行",
    "中国工商银行": "工商银行",
    "工行": "工商银行",
    "建设银行": "建设银行",
    "中国建设银行": "建设银行",
    "建行": "建设银行",
}
_KNOWN_BANKS = frozenset(_BANK_ALIASES.values())
_SOURCE_BANK = {"icbc_cny": "工商银行", "icbc_fx": "工商银行", "ccb": "建设银行"}
_MIXED_SEPARATORS = ("+", "＋", "&", "、")
_PURE_WALLET_METHODS = frozenset(
    set(movement._SPECIFIC_WALLET_TOKENS)
    | {
        "零钱通",
        "支付宝余额",
        "微信零钱",
        "微信零钱通",
        "理财通",
        "小荷包",
        "支付宝小荷包",
    }
)
_DECIMAL_RE = re.compile(r"^-?[0-9]+(?:[.][0-9]+)?$")
_TAIL_RE = re.compile(
    r"(?:[（(][ ]*([0-9]{4})[ ]*[)）]|尾号[ ]*[:：]?[ ]*([0-9]{4})"
    r"|[*＊•]{2}[ ]*([0-9]{4}))[ ]*$"
)
_TAIL_ANY_RE = re.compile(
    r"(?:[（(][ ]*[0-9]{3,4}[ ]*[)）]|尾号[ ]*[:：]?[ ]*[0-9]{3,4}"
    r"|[*＊•]{2}[ ]*[0-9]{3,4})"
)
_DIGITS_RE = re.compile(r"([0-9]{4})[ ]*$")


def _fail(code: str, *, ref: str = "", field: str = "") -> NoReturn:
    raise Problem(code, 5, ref=ref, field=field)


class _Errors:
    def __init__(self) -> None:
        self.hard: list[Problem] = []
        self.soft: list[Problem] = []

    def add(self, problem: Problem) -> None:
        (self.hard if problem.exit_code == 5 else self.soft).append(problem)

    def note(self, code: str, exit_code: int, *, ref: str = "", field: str = "") -> None:
        self.add(Problem(code, exit_code, ref=ref, field=field))

    def raise_first(self) -> None:
        if self.hard:
            raise self.hard[0]
        if self.soft:
            raise self.soft[0]


# ---------------------------------------------------------------------------
# Shape, anchor and part
# ---------------------------------------------------------------------------


def _refs(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not value:
        _fail("invalid_record_ref", field=field)
    seen: set[str] = set()
    for ref in value:
        if not is_key(ref) or ref in seen:
            _fail("invalid_record_ref", field=field)
        seen.add(ref)
    return list(value)


def _order_tx(transaction: Any, ref: str) -> None:
    tx = movement._parse_transaction(transaction)
    if tx.type != "withdrawal":
        _fail("invalid_order_transaction", ref=ref, field="type")
    dest = tx.destination
    if set(dest) == {"name", "type"} and dest.get("type") != "expense":
        _fail("invalid_order_transaction", ref=ref, field="destination")
    if tx.amount_from.ref != ref or tx.amount_from.field != "amount":
        _fail("invalid_order_transaction", ref=ref, field="amount_from")
    if tx.date_from.ref != ref or tx.date_from.field != "occurred_at":
        _fail("invalid_order_transaction", ref=ref, field="date_from")
    if tx.foreign_from is not None:
        _fail("foreign_currency_forbidden", ref=ref, field="foreign_from")
    if tx.book_from is not None:
        _fail("speculative_date_forbidden", ref=ref, field="book_from")


def validate_set_shape(item: dict[str, Any]) -> None:
    """Validate the exact equivalent_set item shape (hard errors exit 5)."""
    if not isinstance(item, dict) or set(item) != _SET_KEYS:
        _fail("invalid_equivalent_set", field="item")
    if not is_key(item.get("item_id")):
        _fail("invalid_item_id", field="item_id")
    if item.get("kind") != "equivalent_set":
        _fail("invalid_kind", field="kind")
    refs = _refs(item.get("refs"), "refs")
    bank_refs = _refs(item.get("bank_refs"), "bank_refs")
    orders = item.get("orders")
    if not isinstance(orders, list) or len(orders) < 2:
        _fail("invalid_orders", field="orders")
    if len(bank_refs) != len(orders):
        _fail("equivalent_set_bank_count_mismatch", field="bank_refs")
    refs_set, bank_set = frozenset(refs), frozenset(bank_refs)
    if not bank_set <= refs_set:
        _fail("invalid_record_ref", field="bank_refs")
    order_set: set[str] = set()
    for entry in orders:
        if not isinstance(entry, dict) or set(entry) != {"ref", "transaction"}:
            _fail("invalid_orders", field="orders")
        ref = entry.get("ref")
        if not is_key(ref) or ref in order_set or ref in bank_set:
            _fail("invalid_orders", field="orders")
        if ref not in refs_set:
            _fail("equivalent_set_refs_incomplete", field="refs")
        order_set.add(ref)
        _order_tx(entry.get("transaction"), ref)
    if len(refs) != len(bank_refs) + len(orders) or bank_set | order_set != refs_set:
        _fail("equivalent_set_refs_overlap", field="refs")


def _fetch(ref: str, records: dict[str, dict[str, str]]) -> dict[str, str]:
    if not isinstance(records, dict) or ref not in records:
        raise Problem("unknown_record_ref", 5, field="refs")
    return require_record_row(records[ref], ref)


def set_anchor(item: dict[str, Any], records_by_ref: dict[str, dict[str, str]]) -> str:
    """Return the platform order ref with the smallest record_id."""
    validate_set_shape(item)
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in item["orders"]:
        ref = entry["ref"]
        record_id = _fetch(ref, records_by_ref)["record_id"]
        if record_id in seen:
            raise Problem("duplicate_record_id", 5, ref=ref, field="record_id")
        seen.add(record_id)
        pairs.append((record_id, ref))
    return min(pairs)[1]


def order_part(row: dict[str, str]) -> str:
    """Return the deterministic part label for one platform order."""
    record_id = row.get("record_id")
    if not is_str(record_id) or record_id == "" or len(record_id) > 512 or chr(0) in record_id:
        _fail("invalid_record_id", field="record_id")
    return "order_" + digest(["t2f-order/1", record_id])


# ---------------------------------------------------------------------------
# Evidence helpers (reuse movement/money_proofs parsing)
# ---------------------------------------------------------------------------


def _flags(row: dict[str, str], errors: _Errors | None) -> frozenset[str]:
    text = row.get("flags_json", "")
    if text in ("", "[]"):
        return frozenset()
    try:
        loaded = json.loads(text)
    except ValueError:
        loaded = None
    if not isinstance(loaded, list) or any(not is_str(item) for item in loaded):
        if errors is not None:
            errors.note("invalid_flags", 6, field="flags_json")
        return frozenset()
    return frozenset(loaded)


def _money(
    row: dict[str, str], ref: str, errors: _Errors | None, *, prefer: str | None = None
) -> tuple[Decimal, str, str] | None:
    try:
        money = parse_record_money(row, ref)
    except Problem as problem:
        if errors is not None:
            errors.add(problem)
        return None
    seen: dict[str, Decimal] = {}
    for field in AMOUNT_FIELDS:
        pair = money.pairs.get(field)
        if pair is None:
            continue
        if pair.currency in seen and seen[pair.currency] != pair.value:
            if errors is not None:
                errors.note("amount_basis_conflict", 5, ref=ref, field=field)
            return None
        seen[pair.currency] = pair.value
    if not money.pairs:
        if errors is not None:
            errors.note("amount_unproven", 6, ref=ref, field="amount")
        return None
    currencies = money.currencies()
    if len(currencies) > 1:
        if errors is not None:
            errors.note("multi_currency_forbidden", 5, ref=ref, field="currency")
        return None
    currency = currencies[0]
    pair = money.pairs.get(prefer) if prefer is not None else money.canonical_for(currency)
    if pair is None:
        if errors is not None:
            errors.note("amount_unproven", 6, ref=ref, field=prefer or "amount")
        return None
    if pair.value <= 0:
        if errors is not None:
            errors.note("amount_not_positive", 6, ref=ref, field=pair.field)
        return None
    return pair.value, pair.amount, currency


def _time(
    row: dict[str, str], ref: str, errors: _Errors | None, flags: frozenset[str] | None = None
) -> tuple[str | None, str | None]:
    try:
        text, padded = format_time(row, ref, "occurred_at", "time_precision", book=False)
    except Problem as problem:
        if errors is not None:
            errors.add(problem)
        return None, None
    active = flags if flags is not None else _flags(row, errors)
    reliable = (
        not padded
        and "time_precision_anomaly" not in active
        and "missing_occurred_at" not in active
    )
    return text[:10], text if reliable else None


def _out(row: dict[str, str], ref: str, errors: _Errors) -> None:
    try:
        direction = record_direction(row, ref)
    except Problem as problem:
        errors.add(problem)
        return
    if direction not in EXPLICIT_DIRECTIONS:
        errors.note("direction_unproven", 6, ref=ref, field="direction")
    elif direction != "out":
        errors.note("direction_conflict", 5, ref=ref, field="direction")


def _platform_flags(flags: frozenset[str], ref: str, errors: _Errors) -> None:
    if "order_id_placeholder" in flags:
        errors.note("placeholder_identifier", 5, ref=ref, field="flags_json")
    if flags & _RELATION_FLAGS:
        errors.note("relation_conflict", 5, ref=ref, field="flags_json")
    if flags - (_ALLOWED_FLAGS | _RELATION_FLAGS | {"order_id_placeholder"}):
        errors.note("evidence_flag_unproven", 6, ref=ref, field="flags_json")


def _status(row: dict[str, str], ref: str, errors: _Errors) -> None:
    status = row.get("status_raw", "").strip()
    if status in _SUCCESS_STATUSES:
        return
    if status != "" and any(marker in status for marker in _STATUS_BAD):
        errors.note("status_conflict", 5, ref=ref, field="status_raw")
    else:
        errors.note("status_unproven", 6, ref=ref, field="status_raw")


def _merchant(row: dict[str, str]) -> str | None:
    value = " ".join(row.get("counterparty_raw", "").split())
    return None if value in _GENERIC_MERCHANTS else value


def _placeholder(value: str) -> bool:
    stripped = value.strip()
    return stripped != "" and (stripped.lower() in _PLACEHOLDER_IDS or len(stripped) <= 1)


def _identifier(row: dict[str, str], field: str, ref: str, errors: _Errors) -> str | None:
    value = row.get(field, "").strip()
    if value == "":
        errors.note("identifier_unproven", 6, ref=ref, field=field)
        return None
    if _placeholder(value):
        errors.note("placeholder_identifier", 5, ref=ref, field=field)
        return None
    return value


def _prefix_related(left: str, right: str) -> bool:
    if left == "" or right == "" or left == right:
        return False
    return ("_" in left and left.split("_", 1)[0] == right) or (
        "_" in right and right.split("_", 1)[0] == left
    )


def _canonical_bank(text: str) -> str:
    cleaned = "".join(text.split()).strip(" -_/（(）)：:*＊•")
    return _BANK_ALIASES.get(cleaned, cleaned)


@dataclass(frozen=True)
class _Card:
    bank: str
    tail: str
    card_type: str


def _card(method_raw: str) -> _Card | None:
    text = method_raw.strip()
    if text == "" or text in movement._GENERIC_METHOD_VALUES:
        return None
    if any(token in text for token in movement._SPECIFIC_WALLET_TOKENS):
        return None
    if any(separator in text for separator in _MIXED_SEPARATORS):
        return None
    if len(_TAIL_ANY_RE.findall(text)) != 1:
        return None
    match = _TAIL_RE.search(text)
    if match is None:
        return None
    tail = next((group for group in match.groups() if group is not None), "")
    prefix = text[: match.start()].strip().rstrip(" -_/（(：:*＊•")
    if len({_BANK_ALIASES[alias] for alias in _BANK_ALIASES if alias in prefix}) > 1:
        return None
    card_type = ""
    if "信用卡" in prefix or "贷记卡" in prefix:
        card_type = "credit"
    elif "储蓄卡" in prefix or "借记卡" in prefix:
        card_type = "debit"
    for token in ("信用卡", "贷记卡", "储蓄卡", "借记卡", "银行卡", "卡"):
        if prefix.endswith(token):
            prefix = prefix[: -len(token)].strip().rstrip(" -_/（(：:*＊•")
            break
    bank = _canonical_bank(prefix)
    return _Card(bank, tail, card_type) if tail != "" and bank != "" else None


def _tails_match(left: str, right: str) -> bool:
    return left == right and len(left) == 4


def _cards_conflict(left: _Card, right: _Card) -> bool:
    if not _tails_match(left.tail, right.tail) or left.bank != right.bank:
        return True
    return bool(left.card_type and right.card_type and left.card_type != right.card_type)


def platform_card_identity(row: dict[str, str]) -> tuple[str, str, str, str, str] | None:
    """Return canonical ``(source, file_id, bank, tail, card_type)`` for a platform card row."""
    raw: object = row
    if not isinstance(raw, dict):
        return None
    source_raw = raw.get("source", "")
    file_id_raw = raw.get("file_id", "")
    method_raw = raw.get("method_raw", "")
    if not (is_str(source_raw) and is_str(file_id_raw) and is_str(method_raw)):
        return None
    source = source_raw.strip()
    file_id = file_id_raw.strip()
    if source not in _PLATFORM_SOURCES or file_id == "" or file_id in _GENERIC_FILES:
        return None
    card = _card(method_raw)
    if card is None:
        return None
    return (source, file_id, card.bank, card.tail, card.card_type)


def _ascii_int(value: str) -> int | None:
    if value == "" or not (value.isascii() and value.isdigit()):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _signed_decimal(text: str) -> Decimal | None:
    if text == "" or len(text) > 100 or _DECIMAL_RE.fullmatch(text) is None:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _account_tail(account: str) -> str | None:
    match = _DIGITS_RE.search(account)
    return match.group(1)[-4:] if match is not None else None


@dataclass(frozen=True)
class _PlatformFacts:
    ref: str
    row: dict[str, str]
    source: str
    file_id: str
    flags: frozenset[str]
    money: tuple[Decimal, str, str] | None
    day: str | None
    moment: str | None
    card: _Card | None
    tx_id: str | None
    order_id: str | None
    merchant: str | None


def _platform_facts(row: dict[str, str], ref: str, errors: _Errors) -> _PlatformFacts:
    flags = _flags(row, errors)
    _platform_flags(flags, ref, errors)
    source = row.get("source", "").strip()
    if source not in _PLATFORM_SOURCES:
        if source == "":
            errors.note("platform_source_unproven", 6, ref=ref, field="source")
        else:
            errors.note("platform_source_conflict", 5, ref=ref, field="source")
    _out(row, ref, errors)
    _status(row, ref, errors)
    money = _money(row, ref, errors, prefer="amount")
    day, moment = _time(row, ref, errors, flags)
    card = _card(row.get("method_raw", ""))
    if card is None:
        errors.note("payment_instrument_unproven", 6, ref=ref, field="method_raw")
    if row.get("related_id", "").strip() != "":
        errors.note("relation_conflict", 5, ref=ref, field="related_id")
    tx_id = _identifier(row, "transaction_id", ref, errors)
    order_id = _identifier(row, "order_id", ref, errors)
    if tx_id is not None and order_id is not None and _prefix_related(tx_id, order_id):
        errors.note("relation_conflict", 5, ref=ref, field="transaction_id")
    file_id = row.get("file_id", "").strip()
    if file_id in _GENERIC_FILES:
        errors.note("file_unproven", 6, ref=ref, field="file_id")
    return _PlatformFacts(
        ref, row, source, file_id, flags, money, day, moment, card, tx_id, order_id, _merchant(row)
    )


def _platform_group(
    facts: list[_PlatformFacts], errors: _Errors
) -> tuple[set[str], set[str], _Card | None]:
    sources = {f.source for f in facts if f.source in _PLATFORM_SOURCES}
    files = {f.file_id for f in facts if f.file_id not in _GENERIC_FILES}
    source_files = {f.row.get("source_file", "").strip() for f in facts} - {""}
    if len(sources) > 1:
        errors.note("platform_source_conflict", 5, field="source")
    if len(files) > 1:
        errors.note("platform_file_conflict", 5, field="file_id")
    if len(source_files) > 1:
        errors.note("platform_file_conflict", 5, field="source_file")
    cards = [f.card for f in facts if f.card is not None]
    if any(card.card_type == "credit" for card in cards):
        errors.note("payment_instrument_conflict", 5, field="method_raw")
    for index, left_card in enumerate(cards):
        for right_card in cards[index + 1 :]:
            if _cards_conflict(left_card, right_card):
                errors.note("payment_instrument_conflict", 5, field="method_raw")
                break
    for index, left_fact in enumerate(facts):
        for right_fact in facts[index + 1 :]:
            if left_fact.tx_id is not None and right_fact.tx_id is not None:
                if left_fact.tx_id == right_fact.tx_id:
                    errors.note(
                        "duplicate_identifier", 5, ref=right_fact.ref, field="transaction_id"
                    )
                elif _prefix_related(left_fact.tx_id, right_fact.tx_id):
                    errors.note("relation_conflict", 5, ref=right_fact.ref, field="transaction_id")
            if left_fact.order_id is not None and left_fact.order_id == right_fact.order_id:
                errors.note("duplicate_identifier", 5, ref=right_fact.ref, field="order_id")
    chosen = (
        min(
            cards,
            key=lambda card: (
                0 if card.card_type == "debit" else 1 if card.card_type == "" else 2,
                card.bank,
                card.tail,
            ),
        )
        if cards
        else None
    )
    return sources, files, chosen


@dataclass(frozen=True)
class _BankFacts:
    locator: tuple[Any, ...] | None
    balance: Decimal | None


def _bank_facts(row: dict[str, str], ref: str, currency: str | None, errors: _Errors) -> _BankFacts:
    sheet = row.get("sheet", "").strip()
    line = row.get("line_start", "").strip()
    sheet_row = row.get("sheet_row", "").strip()
    record_no = row.get("record_no", "").strip()
    locator: tuple[Any, ...] | None = None
    if line != "":
        end = row.get("line_end", "").strip() or line
        start_num = _ascii_int(line)
        end_num = _ascii_int(end)
        if start_num is not None and end_num is not None and start_num > 0 and end_num >= start_num:
            locator = ("line", sheet, start_num, end_num)
        else:
            errors.note("bank_row_identity_unproven", 6, ref=ref, field="line_start")
    elif sheet_row != "":
        sheet_row_num = _ascii_int(sheet_row)
        if sheet_row_num is not None and sheet_row_num > 0:
            locator = ("sheet_row", sheet, sheet_row_num)
        else:
            errors.note("bank_row_identity_unproven", 6, ref=ref, field="sheet_row")
    elif record_no != "":
        record_no_num = _ascii_int(record_no)
        if record_no_num is not None and record_no_num > 0:
            locator = ("record_no", sheet, record_no_num)
        else:
            errors.note("bank_row_identity_unproven", 6, ref=ref, field="record_no")
    else:
        errors.note("bank_row_identity_unproven", 6, ref=ref, field="line_start")
    balance_text = row.get("balance", "").strip()
    balance_currency = row.get("balance_currency", "").strip()
    balance: Decimal | None = None
    if balance_text != "":
        parsed = _signed_decimal(balance_text)
        if parsed is None:
            errors.note("balance_conflict", 5, ref=ref, field="balance")
        else:
            raw = row.get("balance_raw", "").strip()
            raw_value = _signed_decimal(raw) if raw != "" else None
            if raw_value is not None and raw_value != parsed:
                errors.note("balance_conflict", 5, ref=ref, field="balance_raw")
            if balance_currency == "":
                errors.note("balance_currency_unproven", 6, ref=ref, field="balance_currency")
            elif not is_currency(balance_currency) or (
                currency is not None and balance_currency != currency
            ):
                errors.note("balance_currency_conflict", 5, ref=ref, field="balance_currency")
            else:
                balance = parsed
    elif balance_currency != "" and (
        not is_currency(balance_currency) or (currency is not None and balance_currency != currency)
    ):
        errors.note("balance_currency_conflict", 5, ref=ref, field="balance_currency")
    else:
        errors.note("bank_independence_unproven", 6, ref=ref, field="balance")
    return _BankFacts(locator, balance)


def _bank_group(
    rows: dict[str, dict[str, str]],
    refs: list[str],
    money: dict[str, tuple[Decimal, str, str] | None],
    errors: _Errors,
) -> tuple[set[str], set[str], list[str]]:
    sources = {rows[ref].get("source", "").strip() for ref in refs}
    for ref in refs:
        source = rows[ref].get("source", "").strip()
        if source not in _BANK_SOURCES:
            errors.note(
                "bank_source_conflict" if source else "bank_source_unproven",
                5 if source else 6,
                ref=ref,
                field="source",
            )
    if len(sources) > 1:
        errors.note("bank_source_conflict", 5, field="source")
    files = {rows[ref].get("file_id", "").strip() for ref in refs} - _GENERIC_FILES
    source_files = {rows[ref].get("source_file", "").strip() for ref in refs} - {""}
    if len(files) > 1:
        errors.note("bank_file_conflict", 5, field="file_id")
    if len(source_files) > 1:
        errors.note("bank_file_conflict", 5, field="source_file")
    facts: list[_BankFacts] = []
    accounts: list[str] = []
    for ref in refs:
        row = rows[ref]
        file_id = row.get("file_id", "").strip()
        if file_id in _GENERIC_FILES:
            errors.note("file_unproven", 6, ref=ref, field="file_id")
        info = money[ref]
        facts.append(_bank_facts(row, ref, info[2] if info is not None else None, errors))
        account = movement._specific_account_raw(row)
        if account is not None:
            accounts.append(account)
    for index, left in enumerate(facts):
        if left.locator is None:
            continue
        for right_index in range(index + 1, len(facts)):
            right = facts[right_index]
            if right.locator is None or left.locator[0] != right.locator[0]:
                continue
            overlap = (
                left.locator[1] == right.locator[1]
                and not (left.locator[3] < right.locator[2] or right.locator[3] < left.locator[2])
                if left.locator[0] == "line"
                else left.locator == right.locator
            )
            if overlap:
                errors.note("bank_row_conflict", 5, ref=refs[right_index], field="line_start")
    balances = [fact.balance for fact in facts]
    if all(balance is not None for balance in balances):
        values = [balance for balance in balances if balance is not None]
        if len(set(values)) != len(values):
            errors.note("bank_independence_unproven", 6, field="balance")
    if len(set(accounts)) > 1:
        errors.note("bank_account_conflict", 5, field="account_raw")
    return {source for source in sources if source in _BANK_SOURCES}, files, accounts


def _same_bank_sources(sources: set[str]) -> set[str]:
    banks = {_SOURCE_BANK[source] for source in sources if source in _SOURCE_BANK}
    return {source for source in _BANK_SOURCES if _SOURCE_BANK[source] in banks}


def _different_bank_card(account: str | None, our_accounts: set[str], card: _Card | None) -> bool:
    if account is None:
        return False
    tail = _account_tail(account)
    if tail is None:
        return bool(our_accounts) and account.strip() not in our_accounts
    known = {_account_tail(value) for value in our_accounts} | ({card.tail} if card else set())
    known.discard(None)
    if not known:
        return False
    return not any(_tails_match(tail, value) for value in known if value is not None)


def _different_platform_instrument(method_raw: str, instrument: _Card) -> bool:
    card = _card(method_raw)
    if card is not None:
        return _cards_conflict(instrument, card)
    text = method_raw.strip()
    if text == "":
        return False
    if any(separator in text for separator in _MIXED_SEPARATORS):
        return False
    if "银行" in text or "卡" in text or any(alias in text for alias in _BANK_ALIASES):
        return False
    if any(ch.isdigit() for ch in text):
        return False
    return text in _PURE_WALLET_METHODS


def _external_bank_amount(
    row: dict[str, str], ext_ref: str, currency: str | None
) -> Decimal | None:
    try:
        money = parse_record_money(row, ext_ref)
    except Problem:
        return None
    if currency is None:
        currencies = money.currencies()
        if len(currencies) != 1:
            return None
        currency = currencies[0]
    for field in ("actual_amount", "amount"):
        pair = money.pairs.get(field)
        if pair is not None and pair.currency == currency:
            return pair.value if pair.value > 0 else None
    return None


def _scan_external(
    records: dict[str, dict[str, str]],
    claimed: set[str],
    *,
    day: str | None,
    currency: str | None,
    platform_sources: set[str],
    target_bank_sources: set[str],
    bank_files: set[str],
    our_txns: set[str],
    our_orders: set[str],
    instrument: _Card | None,
    order_amounts: set[Decimal],
    bank_amounts: set[Decimal],
    our_accounts: set[str],
    errors: _Errors,
    platform_candidates: bool,
    bank_candidate_code: str,
    candidate_refs: set[str] | None = None,
) -> None:
    for ext_ref, raw in records.items():
        if ext_ref in claimed or not isinstance(raw, dict):
            continue
        row = {key: value for key, value in raw.items() if is_str(key) and is_str(value)}
        source = row.get("source", "").strip()
        if source in _PLATFORM_SOURCES:
            ext_tx = row.get("transaction_id", "").strip()
            ext_order = row.get("order_id", "").strip()
            ext_related = row.get("related_id", "").strip()
            conflict = False
            if source in platform_sources:
                if ext_tx in our_txns or ext_order in our_orders:
                    errors.note("duplicate_identifier", 5, ref=ext_ref, field="identifier")
                    conflict = True
                if ext_related in our_txns or ext_related in our_orders:
                    errors.note("relation_conflict", 5, ref=ext_ref, field="related_id")
                    conflict = True
                if ext_tx and any(_prefix_related(ext_tx, value) for value in our_txns):
                    errors.note("relation_conflict", 5, ref=ext_ref, field="transaction_id")
                    conflict = True
            if (
                conflict
                or not platform_candidates
                or day is None
                or instrument is None
                or row.get("direction", "") != "out"
            ):
                continue
            ext_day, _ = _time(row, ext_ref, None)
            ext_money = _money(row, ext_ref, None, prefer="amount")
            if (
                ext_day == day
                and ext_money is not None
                and ext_money[0] in order_amounts
                and (currency is None or ext_money[2] == currency)
                and not _different_platform_instrument(row.get("method_raw", ""), instrument)
            ):
                if candidate_refs is not None:
                    candidate_refs.add(ext_ref)
                errors.note("set_candidate_unclaimed", 6, ref=ext_ref, field="refs")
        elif (
            source in _BANK_SOURCES
            and source in target_bank_sources
            and day is not None
            and row.get("direction", "") == "out"
        ):
            ext_day, _ = _time(row, ext_ref, None)
            ext_amount = _external_bank_amount(row, ext_ref, currency)
            if ext_day != day or ext_amount is None or ext_amount not in bank_amounts:
                continue
            same_file = row.get("file_id", "").strip() in bank_files
            account = movement._specific_account_raw(row)
            if same_file or not _different_bank_card(account, our_accounts, instrument):
                if candidate_refs is not None:
                    candidate_refs.add(ext_ref)
                errors.note(bank_candidate_code, 6, ref=ext_ref, field="refs")


# ---------------------------------------------------------------------------
# resolve_set
# ---------------------------------------------------------------------------


def resolve_set(
    item: dict[str, Any],
    records_by_ref: dict[str, dict[str, str]],
    decision_id: str,
    *,
    candidate_refs: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Resolve an equivalent_set item into one movement transaction per order."""
    validate_set_shape(item)
    if not is_key(decision_id):
        _fail("invalid_decision_id", field="decision_id")
    bank_refs: list[str] = list(item["bank_refs"])
    orders: list[dict[str, Any]] = list(item["orders"])
    order_refs = [entry["ref"] for entry in orders]
    refs: list[str] = list(item["refs"])
    errors = _Errors()
    rows = {ref: _fetch(ref, records_by_ref) for ref in refs}
    seen_ids: set[str] = set()
    for ref in refs:
        record_id = rows[ref]["record_id"]
        if record_id in seen_ids:
            errors.note("duplicate_record_id", 5, ref=ref, field="record_id")
        seen_ids.add(record_id)
    all_record_ids = sorted(rows[ref]["record_id"] for ref in refs)
    bank_money = {ref: _money(rows[ref], ref, errors) for ref in bank_refs}
    facts = [_platform_facts(rows[ref], ref, errors) for ref in order_refs]
    bank_times = {ref: _time(rows[ref], ref, errors) for ref in bank_refs}
    days = {day for day, _ in bank_times.values() if day is not None} | {
        fact.day for fact in facts if fact.day is not None
    }
    if len(days) > 1:
        errors.note("same_day_conflict", 5, field="occurred_at")
    currencies = {info[2] for info in bank_money.values() if info is not None} | {
        fact.money[2] for fact in facts if fact.money is not None
    }
    if len(currencies) > 1:
        errors.note("currency_mismatch", 5, field="currency")
    for ref in bank_refs:
        _out(rows[ref], ref, errors)
    bank_sources, bank_files, accounts = _bank_group(rows, bank_refs, bank_money, errors)
    platform_sources, _files, instrument = _platform_group(facts, errors)
    assets: set[str] = set()
    for entry in orders:
        parsed = movement._parse_transaction(entry["transaction"])
        source = parsed.source
        if set(source) == {"id"} and is_id(source.get("id")):
            assets.add(source["id"])
        else:
            errors.note("account_unmapped", 6, ref=entry["ref"], field="source")
    if len(assets) > 1:
        errors.note("asset_source_mismatch", 5, field="source")
    bank_source = next(iter(bank_sources)) if len(bank_sources) == 1 else None
    if instrument is not None and bank_source is not None:
        expected = _SOURCE_BANK[bank_source]
        if instrument.card_type == "credit":
            errors.note("payment_instrument_conflict", 5, field="method_raw")
        if instrument.bank in _KNOWN_BANKS:
            if instrument.bank != expected:
                errors.note("payment_instrument_conflict", 5, field="method_raw")
        else:
            errors.note("bank_source_unproven", 6, field="method_raw")
    for account in accounts:
        tail = _account_tail(account)
        if instrument is not None:
            if tail is None:
                errors.note("bank_account_unproven", 6, field="account_raw")
            elif not _tails_match(tail, instrument.tail):
                errors.note("bank_account_conflict", 5, field="account_raw")
    for index, left in enumerate(facts):
        for right in facts[index + 1 :]:
            different_time = (
                left.moment is not None and right.moment is not None and left.moment != right.moment
            )
            different_merchant = (
                left.merchant is not None
                and right.merchant is not None
                and left.merchant != right.merchant
            )
            if not (different_time or different_merchant):
                errors.note(
                    "independence_corroboration_unproven",
                    6,
                    ref=right.ref,
                    field="counterparty_raw",
                )
    bank_values = [info[0] for info in bank_money.values() if info is not None]
    order_values = [fact.money[0] for fact in facts if fact.money is not None]
    if len(bank_values) == len(bank_refs) and len(order_values) == len(order_refs):
        if sorted(bank_values) != sorted(order_values):
            errors.note("amount_multiset_mismatch", 5, field="orders")
        if movement._sum_decimals(bank_values) != movement._sum_decimals(order_values):
            errors.note("conservation_mismatch", 5, field="orders")
    day = next(iter(days)) if len(days) == 1 else None
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    tx_ids = {fact.tx_id for fact in facts if fact.tx_id is not None}
    order_ids = {fact.order_id for fact in facts if fact.order_id is not None}
    scan_amounts = set(order_values) | set(bank_values)
    _scan_external(
        records_by_ref,
        set(refs),
        day=day,
        currency=currency,
        platform_sources=platform_sources,
        target_bank_sources=_same_bank_sources(bank_sources),
        bank_files=bank_files,
        our_txns=tx_ids,
        our_orders=order_ids,
        instrument=instrument,
        order_amounts=scan_amounts,
        bank_amounts=scan_amounts,
        our_accounts={account.strip() for account in accounts},
        errors=errors,
        platform_candidates=True,
        bank_candidate_code="set_candidate_unclaimed",
        candidate_refs=candidate_refs,
    )
    synthetic_items = [
        {
            "item_id": f"q{index + 1}",
            "kind": "new",
            "refs": [ref],
            "primary": ref,
            "anchor": ref,
            "transaction": orders[index]["transaction"],
        }
        for index, ref in enumerate(order_refs)
    ]
    event = {
        "decision_id": decision_id,
        "members": order_refs,
        "items": synthetic_items,
        "links": [],
        "reason": "equivalent set platform order validation",
    }
    outputs: list[dict[str, Any]] = []
    try:
        outputs = movement.resolve_event(event, records_by_ref)
    except Problem as problem:
        errors.add(problem)
    if len(outputs) == len(order_refs) and len(order_values) == len(order_refs):
        output_values: list[Decimal] = []
        for tx, fact in zip(outputs, facts, strict=True):
            amount = _signed_decimal(str(tx.get("amount", "")))
            if (
                amount is None
                or fact.money is None
                or amount != fact.money[0]
                or tx.get("currency_code") != fact.money[2]
            ):
                errors.note("output_mismatch", 5, ref=fact.ref, field="amount")
            else:
                output_values.append(amount)
        if len(output_values) == len(order_values):
            if movement._sum_decimals(output_values) != movement._sum_decimals(order_values):
                errors.note("conservation_mismatch", 5, field="transactions")
            if len(bank_values) == len(bank_refs) and movement._sum_decimals(
                output_values
            ) != movement._sum_decimals(bank_values):
                errors.note("conservation_mismatch", 5, field="transactions")
    elif len(outputs) != len(order_refs) and not errors.hard and not errors.soft:
        errors.note("output_mismatch", 5, field="transactions")
    errors.raise_first()
    for tx, fact in zip(outputs, facts, strict=True):
        tx["record_ids"] = list(all_record_ids)
        tx["_item_id"] = item["item_id"]
        tx["_part"] = order_part(rows[fact.ref])
    return outputs


# ---------------------------------------------------------------------------
# Independence
# ---------------------------------------------------------------------------


def _independence_shape(
    item: dict[str, Any], records: dict[str, dict[str, str]]
) -> tuple[str, dict[str, str], dict[str, Any]]:
    if not isinstance(item, dict):
        _fail("invalid_item", field="item")
    if item.get("kind") != "new":
        _fail("invalid_kind", field="kind")
    if set(item) - _NEW_KEYS:
        _fail("unknown_field", field="item")
    if not is_key(item.get("item_id")):
        _fail("invalid_item_id", field="item_id")
    declaration = item.get("independence")
    if not isinstance(declaration, dict) or set(declaration) != {"order_ref"}:
        _fail("invalid_independence", field="independence")
    order_ref = declaration.get("order_ref")
    refs = item.get("refs")
    if (
        not is_key(order_ref)
        or not isinstance(refs, list)
        or refs != [order_ref]
        or item.get("primary") != order_ref
        or item.get("anchor") != order_ref
    ):
        _fail("invalid_independence", field="refs")
    transaction = item.get("transaction")
    if not isinstance(transaction, dict):
        _fail("invalid_transaction", field="transaction")
    _order_tx(transaction, order_ref)
    return order_ref, _fetch(order_ref, records), transaction


def validate_independence(
    item: dict[str, Any],
    records_by_ref: dict[str, dict[str, str]],
    *,
    candidate_refs: set[str] | None = None,
) -> None:
    """Validate a single-platform independent ``new`` item declaration."""
    errors = _Errors()
    order_ref, row, transaction = _independence_shape(item, records_by_ref)
    facts = _platform_facts(row, order_ref, errors)
    parsed = movement._parse_transaction(transaction)
    source = parsed.source
    if not (set(source) == {"id"} and is_id(source.get("id"))):
        errors.note("account_unmapped", 6, ref=order_ref, field="source")
    synthetic_item = {
        "item_id": item["item_id"],
        "kind": "new",
        "refs": [order_ref],
        "primary": order_ref,
        "anchor": order_ref,
        "transaction": transaction,
    }
    if "basis" in item:
        synthetic_item["basis"] = item["basis"]
    event = {
        "decision_id": "independence",
        "members": [order_ref],
        "items": [synthetic_item],
        "links": [],
        "reason": "independence platform expense validation",
    }
    try:
        movement.resolve_event(event, records_by_ref)
    except Problem as problem:
        errors.add(problem)
    target_banks = (
        {src for src in _BANK_SOURCES if _SOURCE_BANK[src] == facts.card.bank}
        if facts.card is not None and facts.card.bank in _KNOWN_BANKS
        else set()
    )
    _scan_external(
        records_by_ref,
        {order_ref},
        day=facts.day,
        currency=facts.money[2] if facts.money is not None else None,
        platform_sources={facts.source} if facts.source in _PLATFORM_SOURCES else set(),
        target_bank_sources=target_banks,
        bank_files=set(),
        our_txns={facts.tx_id} if facts.tx_id is not None else set(),
        our_orders={facts.order_id} if facts.order_id is not None else set(),
        instrument=facts.card,
        order_amounts=set(),
        bank_amounts={facts.money[0]} if facts.money is not None else set(),
        our_accounts=set(),
        errors=errors,
        platform_candidates=False,
        bank_candidate_code="independence_bank_conflict",
        candidate_refs=candidate_refs,
    )
    errors.raise_first()


def independent_pair(
    left: dict[str, Any], right: dict[str, Any], records_by_ref: dict[str, dict[str, str]]
) -> bool:
    """Compare two already-validated independent new items without rescanning."""
    try:
        lref, lrow, ltx = _independence_shape(left, records_by_ref)
        rref, rrow, rtx = _independence_shape(right, records_by_ref)
        errors = _Errors()
        lfacts = _platform_facts(lrow, lref, errors)
        rfacts = _platform_facts(rrow, rref, errors)
        if errors.hard or errors.soft:
            return False
        lparsed = movement._parse_transaction(ltx)
        rparsed = movement._parse_transaction(rtx)
        lsource, rsource = lparsed.source, rparsed.source
        if not (set(lsource) == {"id"} and is_id(lsource.get("id"))):
            return False
        if not (set(rsource) == {"id"} and is_id(rsource.get("id"))):
            return False
        if lsource["id"] != rsource["id"]:
            return False
        if (
            lfacts.source != rfacts.source
            or lfacts.source not in _PLATFORM_SOURCES
            or lfacts.file_id == ""
            or lfacts.file_id != rfacts.file_id
        ):
            return False
        lsf = lrow.get("source_file", "").strip()
        rsf = rrow.get("source_file", "").strip()
        if lsf != "" and rsf != "" and lsf != rsf:
            return False
        if lfacts.card is None or rfacts.card is None or _cards_conflict(lfacts.card, rfacts.card):
            return False
        lrecord, rrecord = lrow.get("record_id", ""), rrow.get("record_id", "")
        if lrecord == "" or lrecord == rrecord:
            return False
        if (
            lfacts.tx_id is None
            or rfacts.tx_id is None
            or lfacts.order_id is None
            or rfacts.order_id is None
            or lfacts.tx_id == rfacts.tx_id
            or lfacts.order_id == rfacts.order_id
            or _prefix_related(lfacts.tx_id, rfacts.tx_id)
            or _prefix_related(lfacts.order_id, rfacts.order_id)
        ):
            return False
        different_time = (
            lfacts.moment is not None
            and rfacts.moment is not None
            and lfacts.moment != rfacts.moment
        )
        different_merchant = (
            lfacts.merchant is not None
            and rfacts.merchant is not None
            and lfacts.merchant != rfacts.merchant
        )
        return different_time or different_merchant
    except Problem:
        return False
