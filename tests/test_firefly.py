"""Contract tests for the Firefly III file projection (firefly.py)."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable

import pytest

from table2firefly.firefly import render, validate_ledger
from table2firefly.models import Problem

HEADER = [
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
]

ROLES = [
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
]

EXPECTED_CONFIG = {
    "version": 3,
    "flow": "file",
    "delimiter": "comma",
    "headers": True,
    "conversion": False,
    "default_account": 101,
    "rules": False,
    "skip_form": False,
    "add_import_tag": False,
    "roles": ROLES,
    "do_mapping": [False] * 15,
    "mapping": {},
    "duplicate_detection_method": "cell",
    "ignore_duplicate_lines": False,
    "ignore_duplicate_transactions": False,
    "unique_column_index": 14,
    "unique_column_type": "external-id",
    "date": "Y-m-d H:i:s",
    "webhooks": False,
}


def _ledger() -> dict:
    return {
        "ledger_namespace": "test-ledger",
        "target_versions": {"core": "6.7.23", "importer": "2.3.12"},
        "timezone": "Asia/Shanghai",
        "default_asset_id": "101",
        "accounts": [
            {"id": "101", "type": "asset", "name": "A CNY", "currency_code": "CNY"},
            {"id": "102", "type": "asset", "name": "B CNY", "currency_code": "CNY"},
            {"id": "103", "type": "asset", "name": "A USD", "currency_code": "USD"},
            {"id": "104", "type": "asset", "name": "B USD", "currency_code": "USD"},
            {"id": "105", "type": "asset", "name": "A JPY", "currency_code": "JPY"},
            {"id": "106", "type": "asset", "name": "B JPY", "currency_code": "JPY"},
            {"id": "201", "type": "expense", "name": "Shop", "currency_code": None},
            {"id": "202", "type": "expense", "name": "Other shop", "currency_code": None},
            {"id": "301", "type": "revenue", "name": "Employer", "currency_code": None},
        ],
        "currencies": [
            {"code": "CNY", "decimal_places": 2},
            {"code": "USD", "decimal_places": 2},
            {"code": "JPY", "decimal_places": 0},
        ],
        "categories": [
            {"id": "401", "name": "Food"},
            {"id": "402", "name": "Travel"},
        ],
        "budgets": [
            {"id": "501", "name": "Monthly"},
            {"id": "502", "name": "Annual"},
        ],
        "checks": [],
        "accounts_complete": True,
    }


def _tx(**changes: object) -> dict:
    value: dict = {
        "decision_id": "d1",
        "record_ids": ["r1"],
        "external_id": "ext-1",
        "identity_scope": "batch_only",
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "date": "2026-10-01 09:30:00",
        "book_date": "",
        "time_padded": False,
        "amount": "12.30",
        "currency_code": "CNY",
        "foreign_amount": "",
        "foreign_currency_code": "",
        "description": "示例商户",
        "category_id": "401",
        "budget_id": "501",
        "tags": ["日常", "含 空格"],
        "notes": "备注，含逗号和“引号”",
    }
    value.update(changes)
    return value


def _expect_problem(
    call: Callable[[], object],
    exit_code: int,
    *,
    field: str | None = None,
    code: str | None = None,
) -> Problem:
    with pytest.raises(Problem) as caught:
        call()
    problem = caught.value
    assert problem.exit_code == exit_code
    assert isinstance(problem.code, str) and problem.code
    assert isinstance(problem.ref, str)
    assert isinstance(problem.field, str)
    if field is not None:
        assert problem.field == field
    if code is not None:
        assert problem.code == code
    return problem


def _render_ok(transactions: list[dict], ledger: dict | None = None) -> tuple[bytes, dict]:
    return render(transactions, _ledger() if ledger is None else ledger)


def _parse_csv(data: bytes) -> list[list[str]]:
    assert not data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8")
    assert "\n" not in text.replace("\r\n", "")
    return list(csv.reader(io.StringIO(text, newline="")))


# ---------------------------------------------------------------------------
# validate_ledger
# ---------------------------------------------------------------------------


def test_valid_ledger_and_checks_only_need_to_be_a_list() -> None:
    ledger = _ledger()
    assert validate_ledger(ledger) is None

    ledger["checks"] = [{"anything": 1}, None, 2, "opaque"]
    assert validate_ledger(ledger) is None

    del ledger["accounts_complete"]
    assert validate_ledger(ledger) is None

    ledger["accounts"][6]["currency_code"] = "CNY"
    assert validate_ledger(ledger) is None


@pytest.mark.parametrize("bad", [[], "ledger", None, 1])
def test_ledger_rejects_non_object(bad: object) -> None:
    _expect_problem(lambda: validate_ledger(bad), 2)  # type: ignore[arg-type]


def test_ledger_rejects_missing_and_unknown_root_keys() -> None:
    base = _ledger()
    for key in base:
        if key == "accounts_complete":
            continue
        ledger = _ledger()
        del ledger[key]
        _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)

    ledger = _ledger()
    ledger["extra"] = "value"
    _expect_problem(lambda: validate_ledger(ledger), 2)


@pytest.mark.parametrize(
    "value",
    ["", " ", " SECRET_NAMESPACE ", "SECRET_NAMESPACE\n", 1, None],
)
def test_ledger_rejects_bad_namespace(value: object) -> None:
    ledger = _ledger()
    ledger["ledger_namespace"] = value
    problem = _expect_problem(lambda: validate_ledger(ledger), 2)
    assert "SECRET_NAMESPACE" not in str(problem)
    assert "SECRET_NAMESPACE" not in problem.code
    assert "SECRET_NAMESPACE" not in problem.ref
    assert "SECRET_NAMESPACE" not in problem.field


@pytest.mark.parametrize(
    "versions",
    [
        {"core": "6.7.24", "importer": "2.3.12"},
        {"core": "6.7.23", "importer": "2.3.13"},
        {"core": "6.7.23"},
        {"importer": "2.3.12"},
        {"core": "6.7.23", "importer": "2.3.12", "extra": "x"},
        ["6.7.23", "2.3.12"],
        None,
        {"core": 6, "importer": 2},
        {"core": True, "importer": "2.3.12"},
    ],
)
def test_ledger_requires_exact_target_versions(versions: object) -> None:
    ledger = _ledger()
    ledger["target_versions"] = versions
    _expect_problem(lambda: validate_ledger(ledger), 2)


@pytest.mark.parametrize("zone", ["UTC", "Asia/Shanghai ", "Asia/Shanghai\x00", None, 8])
def test_ledger_requires_shanghai_timezone(zone: object) -> None:
    ledger = _ledger()
    ledger["timezone"] = zone
    _expect_problem(lambda: validate_ledger(ledger), 2)


@pytest.mark.parametrize(
    "default_id",
    ["0", "-1", "0101", "abc", "", 101, None, "999", "201", "100001"],
)
def test_ledger_validates_default_asset(default_id: object) -> None:
    ledger = _ledger()
    if default_id == "100001":
        ledger["accounts"].append(
            {"id": "100001", "type": "asset", "name": "Too high", "currency_code": "CNY"}
        )
    ledger["default_asset_id"] = default_id
    _expect_problem(lambda: validate_ledger(ledger), 2)


def test_ledger_accepts_default_asset_at_upper_form_bound() -> None:
    ledger = _ledger()
    ledger["accounts"].append(
        {"id": "100000", "type": "asset", "name": "Upper", "currency_code": "CNY"}
    )
    ledger["default_asset_id"] = "100000"
    assert validate_ledger(ledger) is None


def test_ledger_validates_accounts_structure() -> None:
    bad_accounts = [
        {},
        [None],
        [{"id": "101", "type": "asset", "name": "A"}],
        [{"id": "101", "type": "asset", "name": "A", "currency_code": "CNY", "x": 1}],
        [{"id": 101, "type": "asset", "name": "A", "currency_code": "CNY"}],
        [{"id": "0", "type": "asset", "name": "A", "currency_code": "CNY"}],
        [{"id": "01", "type": "asset", "name": "A", "currency_code": "CNY"}],
        [{"id": "101", "type": "cash", "name": "A", "currency_code": "CNY"}],
        [{"id": "101", "type": "asset", "name": "", "currency_code": "CNY"}],
        [{"id": "101", "type": "asset", "name": 1, "currency_code": "CNY"}],
        [{"id": "101", "type": "asset", "name": "A", "currency_code": None}],
        [{"id": "101", "type": "asset", "name": "A", "currency_code": "EUR"}],
        [
            {"id": "201", "type": "expense", "name": "E", "currency_code": "EUR"},
        ],
        [
            {"id": "101", "type": "asset", "name": "A", "currency_code": "CNY"},
            {"id": "101", "type": "expense", "name": "E", "currency_code": None},
        ],
    ]
    for accounts in bad_accounts:
        ledger = _ledger()
        ledger["accounts"] = accounts
        _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)


def test_ledger_validates_currencies() -> None:
    bad_currencies = [
        {},
        [None],
        [{"code": "CNY"}],
        [{"code": "CNY", "decimal_places": 2, "extra": 1}],
        [{"code": "CNY", "decimal_places": True}],
        [{"code": "CNY", "decimal_places": "2"}],
        [{"code": "CNY", "decimal_places": -1}],
        [{"code": "cny", "decimal_places": 2}],
        [{"code": "CN", "decimal_places": 2}],
        [{"code": 156, "decimal_places": 2}],
        [{"code": "CNY", "decimal_places": 2}, {"code": "CNY", "decimal_places": 2}],
    ]
    for currencies in bad_currencies:
        ledger = _ledger()
        ledger["currencies"] = currencies
        _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)

    ledger = _ledger()
    ledger["currencies"].append({"code": "BHD", "decimal_places": 3})
    _expect_problem(lambda: validate_ledger(ledger), 6)


def test_ledger_validates_categories_and_budgets() -> None:
    for key in ("categories", "budgets"):
        for bad in [
            {},
            [None],
            [{"id": "401"}],
            [{"id": "401", "name": "X", "extra": 1}],
            [{"id": 401, "name": "X"}],
            [{"id": "0401", "name": "X"}],
            [{"id": "401", "name": ""}],
            [{"id": "401", "name": 4}],
            [{"id": "401", "name": "X"}, {"id": "401", "name": "Y"}],
        ]:
            ledger = _ledger()
            ledger[key] = bad
            _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)


def test_ledger_validates_checks_and_accounts_complete() -> None:
    for bad in ({}, "checks", None, 1):
        ledger = _ledger()
        ledger["checks"] = bad
        _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)

    for bad in (0, 1, "true", None, []):
        ledger = _ledger()
        ledger["accounts_complete"] = bad
        _expect_problem(lambda ledger=ledger: validate_ledger(ledger), 2)


# ---------------------------------------------------------------------------
# Projection: config, CSV envelope, roles and three transaction types
# ---------------------------------------------------------------------------


def test_config_and_csv_projection_for_three_existing_id_types() -> None:
    withdrawal = _tx()
    deposit = _tx(
        decision_id="d2",
        record_ids=["r2"],
        external_id="ext-2",
        type="deposit",
        source={"id": "301"},
        destination={"id": "102"},
        date="2026-10-02 08:00:00",
        book_date="2026-10-02 00:00:00",
        amount="25.5",
        category_id="",
        budget_id="",
        tags=[],
        notes="",
        description="Salary",
    )
    transfer = _tx(
        decision_id="d3",
        record_ids=["r3"],
        external_id="ext-3",
        type="transfer",
        source={"id": "101"},
        destination={"id": "102"},
        date="2026-10-03 12:00:00",
        amount="100",
        category_id="",
        budget_id="",
        tags=[],
        notes="",
        description="Move funds",
    )

    csv_bytes, config = _render_ok([withdrawal, deposit, transfer])

    assert config == EXPECTED_CONFIG
    assert type(config["version"]) is int
    assert type(config["default_account"]) is int
    assert config["headers"] is True
    assert config["conversion"] is False
    assert config["roles"] == ROLES
    assert len(config["do_mapping"]) == 15
    assert config["mapping"] == {}
    assert config["unique_column_index"] == 14
    assert config["date"] == "Y-m-d H:i:s"
    assert config["webhooks"] is False
    assert "source" not in config
    assert "created_at" not in config
    assert "token" not in config

    rows = _parse_csv(csv_bytes)
    assert rows == [
        HEADER,
        [
            "2026-10-01 09:30:00",
            "示例商户",
            "-12.30",
            "CNY",
            "101",
            "201",
            "",
            "",
            "",
            "401",
            "501",
            "日常,含 空格",
            "备注，含逗号和“引号”",
            "",
            "ext-1",
        ],
        [
            "2026-10-02 08:00:00",
            "Salary",
            "25.50",
            "CNY",
            "102",
            "301",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "2026-10-02 00:00:00",
            "ext-2",
        ],
        [
            "2026-10-03 12:00:00",
            "Move funds",
            "-100.00",
            "CNY",
            "101",
            "102",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "ext-3",
        ],
    ]

    expected_header = (
        b'"date","description","amount","currency_code","asset_id",'
        b'"opposing_id","opposing_name","foreign_amount","foreign_currency_code",'
        b'"category_id","budget_id","tags","notes","book_date","external_id"\r\n'
    )
    assert csv_bytes.startswith(expected_header)
    assert csv_bytes.endswith(b"\r\n")
    assert b"\n" not in csv_bytes.replace(b"\r\n", b"")
    text = csv_bytes.decode("utf-8")
    assert '"101","201","","","","401","501"' in text
    assert '"ext-3"\r\n' in text


def test_csv_quotes_all_cells_and_preserves_quotes_commas_and_formula_text() -> None:
    description = '=1+2, "quoted" and 中文'
    notes = '+SUM(A1), second line\\path "ok"'
    # The backslash precedes a letter, not a quote, and is not trailing.
    tx = _tx(description=description, notes=notes, tags=['a"b', "two words"])

    csv_bytes, _config = _render_ok([tx])
    rows = _parse_csv(csv_bytes)
    assert rows[1][1] == description
    assert rows[1][12] == notes
    assert rows[1][11] == 'a"b,two words'

    text = csv_bytes.decode("utf-8")
    data_line = text.split("\r\n")[1]
    assert data_line.startswith('"')
    assert data_line.endswith('"')
    assert '"=1+2, ""quoted"" and 中文"' in data_line
    assert '"=1+2' in data_line
    assert '""quoted""' in data_line
    assert '"a""b,two words"' in data_line

    # Every physical field is quoted, including all empty optional cells.
    field_count = data_line.count('","') + 1
    assert field_count == 15


def test_render_is_deterministic_and_returns_fresh_config_lists() -> None:
    tx = _tx()
    first_bytes, first_config = _render_ok([tx])
    second_bytes, second_config = _render_ok([tx])
    assert first_bytes == second_bytes
    assert first_config == second_config == EXPECTED_CONFIG

    first_config["roles"].append("mutated")
    first_config["do_mapping"].append(True)
    first_config["mapping"]["x"] = True
    third_bytes, third_config = _render_ok([tx])
    assert third_config == EXPECTED_CONFIG
    assert third_bytes == first_bytes


def test_render_preserves_input_order_do_not_resort() -> None:
    later = _tx(external_id="ext-z", date="2026-12-01 00:00:00")
    earlier = _tx(external_id="ext-a", date="2026-01-01 00:00:00")
    _csv_bytes, _config = _render_ok([later, earlier])
    rows = _parse_csv(_render_ok([later, earlier])[0])
    assert [row[-1] for row in rows[1:]] == ["ext-z", "ext-a"]


def test_usd_single_currency_accounts_are_supported_for_all_types() -> None:
    cases = [
        (
            _tx(currency_code="USD", amount="7.5", source={"id": "103"}, destination={"id": "201"}),
            "-7.50",
            "103",
            "201",
        ),
        (
            _tx(
                currency_code="USD",
                amount="7.5",
                type="deposit",
                source={"id": "301"},
                destination={"id": "104"},
                budget_id="",
            ),
            "7.50",
            "104",
            "301",
        ),
        (
            _tx(
                currency_code="USD",
                amount="7.5",
                type="transfer",
                source={"id": "103"},
                destination={"id": "104"},
                budget_id="",
            ),
            "-7.50",
            "103",
            "104",
        ),
    ]
    for tx, expected_amount, asset_id, opposing_id in cases:
        csv_bytes, config = _render_ok([tx])
        assert config["default_account"] == 101
        row = _parse_csv(csv_bytes)[1]
        assert row[2] == expected_amount
        assert row[3] == "USD"
        assert row[4] == asset_id
        assert row[5] == opposing_id
        assert row[6] == ""


def test_zero_decimal_currency_uses_no_fraction() -> None:
    tx = _tx(currency_code="JPY", amount="100.00", source={"id": "105"}, destination={"id": "201"})
    row = _parse_csv(_render_ok([tx])[0])[1]
    assert row[2] == "-100"
    assert row[3] == "JPY"
    assert row[4] == "105"

    state = _tx(currency_code="JPY", amount="100.5", source={"id": "105"})
    _expect_problem(lambda: _render_ok([state]), 6, field="amount")


# ---------------------------------------------------------------------------
# Amounts
# ---------------------------------------------------------------------------


def test_amount_canonical_decimal_formatting() -> None:
    for raw, expected in [
        ("12.3", "-12.30"),
        ("12.30", "-12.30"),
        ("12.340", "-12.34"),
        ("12.3400", "-12.34"),
        ("10019092019.99", "-10019092019.99"),
    ]:
        row = _parse_csv(_render_ok([_tx(amount=raw)])[0])[1]
        assert row[2] == expected


@pytest.mark.parametrize(
    "amount",
    [
        "0",
        "0.00",
        "-1.00",
        "+1.00",
        "1e2",
        "1E2",
        "1,000.00",
        " 1.00",
        "1.00 ",
        ".50",
        "1.",
        "01.00",
        "12.34.5",
        "NaN",
        "Infinity",
        "-Infinity",
        "１２.３０",
        "12.345",
        "12.3450",
        "10019092020",
        "10019092020.00",
        "10019092019.999",
        "999999999999999999999999999999999999999999999999999",
        12.3,
        1,
        None,
        True,
        "",
    ],
)
def test_bad_amounts_are_rejected_exactly(amount: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(amount=amount)]), 6, field="amount")


# ---------------------------------------------------------------------------
# Dates and optional book_date
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "date_value",
    [
        "",
        "2026-10-01",
        "2026-10-01T09:30:00",
        "2026-10-01 09:30:00+08:00",
        "2026-10-01 09:30:00.000",
        "2026-10-01 9:30:00",
        "2026-1-01 09:30:00",
        "2026-02-29 00:00:00",
        "2026-13-01 00:00:00",
        "2026-00-10 00:00:00",
        "2026-10-00 00:00:00",
        "2026-10-32 00:00:00",
        "2026-10-01 24:00:00",
        "2026-10-01 09:60:00",
        "2026-10-01 09:30:60",
        "1983-12-31 23:59:59",
        "0000-01-01 00:00:00",
        "2026-10-01 09:30:00 ",
        "2026-10-01 09:30:00\n",
        123,
        None,
    ],
)
def test_bad_transaction_dates(date_value: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(date=date_value)]), 6, field="date")


def test_valid_dates_and_leap_day() -> None:
    for raw in ["1984-01-01 00:00:00", "2024-02-29 23:59:59", "9999-12-31 23:59:59"]:
        row = _parse_csv(_render_ok([_tx(date=raw)])[0])[1]
        assert row[0] == raw


def test_book_date_optional_and_bounded_separately() -> None:
    for raw in [
        "1984-01-01 00:00:00",
        "2038-01-16 23:59:59",
        "2026-09-30 23:59:59",
    ]:
        row = _parse_csv(_render_ok([_tx(book_date=raw)])[0])[1]
        assert row[13] == raw

    for bad in [
        "1983-12-31 23:59:59",
        "2038-01-17 00:00:00",
        "2026-02-29 00:00:00",
        "2026-10-01",
        "2026-10-01 09:30:00+08:00",
        "2026-10-01 09:30:00 ",
        0,
        None,
    ]:
        _expect_problem(lambda bad=bad: _render_ok([_tx(book_date=bad)]), 6, field="book_date")


def test_time_padded_is_strict_boolean_and_does_not_alter_date() -> None:
    assert _parse_csv(_render_ok([_tx(time_padded=True)])[0])[1][0] == "2026-10-01 09:30:00"
    for bad in [0, 1, "true", "false", None, []]:
        _expect_problem(lambda bad=bad: _render_ok([_tx(time_padded=bad)]), 6, field="time_padded")


# ---------------------------------------------------------------------------
# Text projection: description, notes, tags, external ID
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "description",
    [
        "",
        " ",
        " leading",
        "trailing ",
        "tab\there",
        "line\nbreak",
        "carriage\rreturn",
        "nul\x00here",
        "vertical\x0btab",
        "soft\u00a0space",
        "ideographic\u3000space",
        "zero\u200bwidth",
        "bom\ufeffhere",
        'backslash\\"quote',
        "trailing-backslash\\",
        "x" * 1001,
        1,
        None,
        ["text"],
    ],
)
def test_bad_descriptions_are_blocked(description: object) -> None:
    problem = _expect_problem(
        lambda: _render_ok([_tx(description=description)]), 6, field="description"
    )
    if isinstance(description, str) and len(description) > 20:
        assert description[:20] not in problem.code
        assert description[:20] not in problem.ref
        assert description[:20] not in problem.field


def test_description_boundary_and_safe_unicode() -> None:
    for description in [
        "x" * 1000,
        "a\\b",
        'quoted "text", with comma',
        "中文说明（含括号）！",
    ]:
        row = _parse_csv(_render_ok([_tx(description=description)])[0])[1]
        assert row[1] == description


@pytest.mark.parametrize(
    "notes",
    [
        " leading",
        "trailing ",
        "tab\there",
        "line\nbreak",
        "carriage\rreturn",
        "nul\x00here",
        "vertical\x0btab",
        "soft\u00a0space",
        "ideographic\u3000space",
        "zero\u200bwidth",
        "bom\ufeffhere",
        'backslash\\"quote',
        "trailing-backslash\\",
        "x" * 32769,
        0,
        None,
        ["text"],
    ],
)
def test_bad_notes_are_blocked(notes: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(notes=notes)]), 6, field="notes")


def test_notes_empty_and_maximum_length_are_allowed() -> None:
    for notes in ["", '备注 with comma, and "quotes"', "x" * 32768]:
        row = _parse_csv(_render_ok([_tx(notes=notes)])[0])[1]
        assert row[12] == notes


@pytest.mark.parametrize(
    "tags",
    [
        "not-a-list",
        ("a", "b"),
        {"a": True},
        None,
        [1],
        [None],
        [""],
        [" leading"],
        ["trailing "],
        ["has,comma"],
        ["has\ttab"],
        ["has\nline"],
        ["has\u3000space"],
        ['backslash\\"quote'],
        ["trailing\\"],
        ["dup", "dup"],
        ["Case", "case"],
        [[ru] for ru in ["nested"]],
        ["x" * 256],
        [f"t{i}" for i in range(256)],
    ],
)
def test_bad_tags_are_blocked(tags: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(tags=tags)]), 6, field="tags")


def test_tag_boundaries_and_order_are_preserved() -> None:
    tags = ["x" * 255, "含 空格", 'quote"tag', "emoji😀"]
    row = _parse_csv(_render_ok([_tx(tags=tags)])[0])[1]
    assert row[11] == ",".join(tags)

    many = [f"tag{i}" for i in range(255)]
    row = _parse_csv(_render_ok([_tx(tags=many)])[0])[1]
    assert row[11] == ",".join(many)


@pytest.mark.parametrize(
    "external_id",
    [
        "",
        "x" * 256,
        "中文标识",
        "has space",
        "has\ttab",
        "has\nline",
        "has\x00nul",
        'backslash\\"quote',
        "trailing\\",
        None,
        123,
        True,
    ],
)
def test_bad_external_ids_are_blocked(external_id: object) -> None:
    problem = _expect_problem(
        lambda: _render_ok([_tx(external_id=external_id)]), 6, field="external_id"
    )
    if isinstance(external_id, str) and external_id:
        assert external_id not in problem.code
        assert external_id not in problem.ref
        assert external_id not in problem.field


def test_external_id_boundary_ascii_and_unique_in_batch() -> None:
    long_id = "a" * 255
    row = _parse_csv(_render_ok([_tx(external_id=long_id)])[0])[1]
    assert row[14] == long_id

    problem = _expect_problem(
        lambda: _render_ok([_tx(external_id="dup-id"), _tx(external_id="dup-id")]),
        6,
        field="external_id",
    )
    assert problem.ref == "tx2"
    assert "dup-id" not in problem.code
    assert "dup-id" not in problem.ref

    # The uniqueness check is case-sensitive and exact, matching cell lookup.
    assert len(_parse_csv(_render_ok([_tx(external_id="id"), _tx(external_id="ID")])[0])) == 3


def test_identity_scope_must_be_batch_only() -> None:
    assert _parse_csv(_render_ok([_tx(identity_scope="batch_only")])[0])[1][14] == "ext-1"
    for bad in ["global", "", None, 1]:
        _expect_problem(
            lambda bad=bad: _render_ok([_tx(identity_scope=bad)]),
            6,
            field="identity_scope",
        )


# ---------------------------------------------------------------------------
# Categories, budgets, accounts, counterparties and dual currency
# ---------------------------------------------------------------------------


def test_categories_and_budgets_use_existing_ids_only() -> None:
    for tx in [
        _tx(category_id="", budget_id=""),
        _tx(category_id="402", budget_id="502"),
        _tx(
            type="deposit",
            source={"id": "301"},
            destination={"id": "102"},
            category_id="402",
            budget_id="",
        ),
        _tx(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            category_id="401",
            budget_id="",
        ),
    ]:
        _render_ok([tx])

    for bad in ["999", "0401", "0", "abc", 401, None]:
        _expect_problem(lambda bad=bad: _render_ok([_tx(category_id=bad)]), 6, field="category_id")
        _expect_problem(lambda bad=bad: _render_ok([_tx(budget_id=bad)]), 6, field="budget_id")

    _expect_problem(lambda: _render_ok([_tx(budget_id="999")]), 6, field="budget_id")

    for tx in [
        _tx(type="deposit", source={"id": "301"}, destination={"id": "102"}, budget_id="501"),
        _tx(type="transfer", source={"id": "101"}, destination={"id": "102"}, budget_id="501"),
    ]:
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6, field="budget_id")


def test_existing_id_roles_and_account_types_are_enforced() -> None:
    bad_cases = [
        _tx(source={"id": "201"}),  # withdrawal source must be asset
        _tx(source={"id": "301"}),
        _tx(destination={"id": "101"}),  # withdrawal destination must be expense
        _tx(destination={"id": "301"}),
        _tx(type="deposit", source={"id": "101"}, destination={"id": "102"}),
        _tx(type="deposit", source={"id": "201"}, destination={"id": "102"}),
        _tx(type="deposit", source={"id": "301"}, destination={"id": "201"}),
        _tx(type="deposit", source={"id": "301"}, destination={"id": "301"}),
        _tx(type="transfer", source={"id": "201"}, destination={"id": "102"}),
        _tx(type="transfer", source={"id": "101"}, destination={"id": "301"}),
        _tx(type="transfer", source={"id": "101"}, destination={"id": "101"}),
    ]
    for tx in bad_cases:
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)

    for bad_id in ["999", "0101", "0", 101, None]:
        _expect_problem(
            lambda bad_id=bad_id: _render_ok([_tx(source={"id": bad_id})]),
            6,
            field="source.id",
        )
        _expect_problem(
            lambda bad_id=bad_id: _render_ok([_tx(destination={"id": bad_id})]),
            6,
            field="destination.id",
        )


@pytest.mark.parametrize(
    "source,destination",
    [
        ({"name": "New shop", "type": "expense"}, {"id": "201"}),
        ({"id": "101", "name": "Mixed", "type": "expense"}, {"id": "201"}),
        ({"id": "101"}, {"id": "201", "extra": "x"}),
        ({"name": "Only name"}, {"id": "201"}),
        ({"type": "expense"}, {"id": "201"}),
        ({}, {"id": "201"}),
        ([], {"id": "201"}),
        ("101", {"id": "201"}),
    ],
)
def test_new_counterparties_and_malformed_account_refs_are_blocked(
    source: object, destination: object
) -> None:
    _expect_problem(lambda: _render_ok([_tx(source=source, destination=destination)]), 6)


def test_new_assets_and_mismatched_new_counterparty_types_remain_blocked() -> None:
    deposit_destination = _tx(
        type="deposit",
        source={"id": "301"},
        destination={"name": "新资产", "type": "asset"},
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([deposit_destination]), 6, field="destination.name")

    transfer = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"name": "新资产", "type": "asset"},
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([transfer]), 6, field="destination.name")

    transfer_source = _tx(
        type="transfer",
        source={"name": "新收入方", "type": "revenue"},
        destination={"id": "102"},
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([transfer_source]), 6, field="source.name")

    withdraw_source = _tx(
        source={"name": "新来源", "type": "expense"},
        destination={"id": "201"},
    )
    _expect_problem(lambda: _render_ok([withdraw_source]), 6, field="source.name")

    for destination_type in ("asset", "revenue"):
        withdraw_destination = _tx(destination={"name": "新来源", "type": destination_type})
        _expect_problem(
            lambda tx=withdraw_destination: _render_ok([tx]),
            6,
            field="destination.type",
        )

    for source_type in ("asset", "expense"):
        deposit_source = _tx(
            type="deposit",
            source={"name": "新来源", "type": source_type},
            destination={"id": "102"},
            budget_id="",
        )
        _expect_problem(
            lambda tx=deposit_source: _render_ok([tx]),
            6,
            field="source.type",
        )


def test_currency_must_exist_and_match_main_asset_account() -> None:
    for bad in ["EUR", "cny", "CN", "", 156, None, True]:
        _expect_problem(
            lambda bad=bad: _render_ok([_tx(currency_code=bad)]),
            6,
            field="currency_code",
        )

    # USD asset cannot be posted with CNY, and CNY asset cannot be posted with USD.
    _expect_problem(
        lambda: _render_ok(
            [_tx(currency_code="CNY", source={"id": "103"}, destination={"id": "201"})]
        ),
        6,
        field="currency_code",
    )
    _expect_problem(
        lambda: _render_ok(
            [_tx(currency_code="USD", source={"id": "101"}, destination={"id": "201"})]
        ),
        6,
        field="currency_code",
    )


def test_cross_currency_transfer_without_foreign_is_blocked() -> None:
    for currency in ("CNY", "USD"):
        tx = _tx(
            type="transfer",
            source={"id": "101"},
            destination={"id": "103"},
            currency_code=currency,
            budget_id="",
        )
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)


def test_unverified_or_incomplete_dual_currency_fields_remain_blocked() -> None:
    for changes in [
        {
            "foreign_amount": "2.00",
            "foreign_currency_code": "USD",
            "currency_code": "USD",
            "source": {"id": "103"},
        },
        {"foreign_amount": "2.00", "foreign_currency_code": ""},
        {"foreign_amount": "", "foreign_currency_code": "USD"},
        {"foreign_amount": 2, "foreign_currency_code": ""},
        {"foreign_amount": "", "foreign_currency_code": None},
    ]:
        _expect_problem(lambda changes=changes: _render_ok([_tx(**changes)]), 6)

    # Single-currency USD account without dual-currency fields remains supported.
    _render_ok([_tx(currency_code="USD", source={"id": "103"}, destination={"id": "201"})])


def test_new_expense_counterparty_name_projects_for_single_currency_withdrawal() -> None:
    tx = _tx(
        destination={"name": "新商户", "type": "expense"},
        amount="6.50",
    )
    csv_bytes, config = _render_ok([tx])
    assert config == EXPECTED_CONFIG
    row = _parse_csv(csv_bytes)[1]
    assert row == [
        "2026-10-01 09:30:00",
        "示例商户",
        "-6.50",
        "CNY",
        "101",
        "",
        "新商户",
        "",
        "",
        "401",
        "501",
        "日常,含 空格",
        "备注，含逗号和“引号”",
        "",
        "ext-1",
    ]

    usd = _tx(
        currency_code="USD",
        source={"id": "103"},
        destination={"name": "美元新商户", "type": "expense"},
        amount="7.5",
    )
    usd_row = _parse_csv(_render_ok([usd])[0])[1]
    assert usd_row[2] == "-7.50"
    assert usd_row[3:7] == ["USD", "103", "", "美元新商户"]
    assert usd_row[7:9] == ["", ""]


def test_new_income_counterparty_name_projects_for_single_currency_deposit() -> None:
    tx = _tx(
        type="deposit",
        source={"name": "新收入方", "type": "revenue"},
        destination={"id": "102"},
        amount="6.50",
        budget_id="",
    )
    csv_bytes, config = _render_ok([tx])
    assert config == EXPECTED_CONFIG
    row = _parse_csv(csv_bytes)[1]
    assert row == [
        "2026-10-01 09:30:00",
        "示例商户",
        "6.50",
        "CNY",
        "102",
        "",
        "新收入方",
        "",
        "",
        "401",
        "",
        "日常,含 空格",
        "备注，含逗号和“引号”",
        "",
        "ext-1",
    ]

    usd = _tx(
        type="deposit",
        source={"name": "美元新收入方", "type": "revenue"},
        destination={"id": "104"},
        currency_code="USD",
        amount="7.5",
        budget_id="",
    )
    usd_row = _parse_csv(_render_ok([usd])[0])[1]
    assert usd_row[2:7] == ["7.50", "USD", "104", "", "美元新收入方"]
    assert usd_row[7:9] == ["", ""]

    for name in ("入", "收" * 255, "New Income"):
        named = _tx(
            type="deposit",
            source={"name": name, "type": "revenue"},
            destination={"id": "102"},
            budget_id="",
        )
        named_row = _parse_csv(_render_ok([named])[0])[1]
        assert named_row[5] == ""
        assert named_row[6] == name


def test_new_counterparty_names_cannot_mix_income_and_expense_in_one_batch() -> None:
    expense = _tx(
        destination={"name": "Shared Party", "type": "expense"},
        external_id="ext-1",
    )
    income = _tx(
        type="deposit",
        source={"name": "Shared Party", "type": "revenue"},
        destination={"id": "102"},
        budget_id="",
        external_id="ext-2",
        record_ids=["r2"],
    )
    _expect_problem(
        lambda: _render_ok([expense, income]),
        6,
        field="source.name",
    )
    _expect_problem(
        lambda: _render_ok([income, expense]),
        6,
        field="destination.name",
    )


def test_new_expense_name_requires_complete_accounts_but_existing_ids_do_not() -> None:
    new_transactions = [
        _tx(destination={"name": "新商户", "type": "expense"}),
        _tx(
            type="deposit",
            source={"name": "新收入方", "type": "revenue"},
            destination={"id": "102"},
            budget_id="",
        ),
    ]
    for new_tx in new_transactions:
        for complete in (False, None):
            ledger = _ledger()
            ledger["accounts_complete"] = complete
            if complete is None:
                _expect_problem(lambda ledger=ledger, new_tx=new_tx: render([new_tx], ledger), 2)
            else:
                _expect_problem(
                    lambda ledger=ledger, new_tx=new_tx: render([new_tx], ledger),
                    6,
                    field="accounts_complete",
                )

        ledger = _ledger()
        del ledger["accounts_complete"]
        _expect_problem(
            lambda ledger=ledger, new_tx=new_tx: render([new_tx], ledger),
            6,
            field="accounts_complete",
        )
    # Existing account IDs never depend on the optional completeness flag.
    _render_ok([_tx()], ledger)


@pytest.mark.parametrize(
    "new_name",
    [
        "Shop",
        "shop",
        "SHOP",
        "Ｓｈｏｐ",
        "Other shop",
        "other shop",
        "A cny",
        "a cny",
        "Employer",
        "employer",
        "food",
        "FOOD",
        "Ｍｏｎｔｈｌｙ",
        "monthly",
    ],
)
def test_new_expense_name_conflicts_with_existing_output_names(new_name: str) -> None:
    _expect_problem(
        lambda: _render_ok([_tx(destination={"name": new_name, "type": "expense"})]),
        6,
        field="destination.name",
    )
    income = _tx(
        type="deposit",
        source={"name": new_name, "type": "revenue"},
        destination={"id": "102"},
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([income]), 6, field="source.name")


def test_new_expense_name_uses_unicode_normalization_and_casefold_collision() -> None:
    ledger = _ledger()
    ledger["accounts"].append(
        {"id": "203", "type": "expense", "name": "Café", "currency_code": None}
    )
    for variant in ("Cafe\u0301", "CAFÉ", "cafe\u0301"):
        _expect_problem(
            lambda variant=variant: render(
                [_tx(destination={"name": variant, "type": "expense"})], ledger
            ),
            6,
            field="destination.name",
        )
        income = _tx(
            type="deposit",
            source={"name": variant, "type": "revenue"},
            destination={"id": "102"},
            budget_id="",
        )
        _expect_problem(
            lambda income=income, ledger=ledger: render([income], ledger),
            6,
            field="source.name",
        )


def test_new_expense_name_conflicts_across_new_names_in_one_batch() -> None:
    first = _tx(
        destination={"name": "New Shop", "type": "expense"},
        external_id="ext-1",
    )
    second = _tx(
        destination={"name": "new shop", "type": "expense"},
        external_id="ext-2",
        record_ids=["r2"],
    )
    _expect_problem(lambda: _render_ok([first, second]), 6, field="destination.name")


@pytest.mark.parametrize(
    "new_name",
    [
        "",
        " ",
        " New Shop",
        "New Shop ",
        "New\nShop",
        "New\tShop",
        "New\x00Shop",
        "New\u00a0Shop",
        'New\\"Shop',
        "New Shop\\",
        "商" * 256,
        1,
        None,
        ["New Shop"],
    ],
)
def test_new_expense_name_must_be_legal_projected_text(new_name: object) -> None:
    _expect_problem(
        lambda: _render_ok([_tx(destination={"name": new_name, "type": "expense"})]),
        6,
        field="destination.name",
    )
    income = _tx(
        type="deposit",
        source={"name": new_name, "type": "revenue"},
        destination={"id": "102"},
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([income]), 6, field="source.name")


def test_new_expense_name_length_boundaries_and_plain_internal_space_work() -> None:
    for name in ("店", "商" * 255, "New Shop"):
        row = _parse_csv(_render_ok([_tx(destination={"name": name, "type": "expense"})])[0])[1]
        assert row[5] == ""
        assert row[6] == name


@pytest.mark.parametrize(
    "destination",
    [
        {"name": "新商户", "type": "revenue"},
        {"name": "新商户", "type": "asset"},
        {"name": "新商户", "type": None},
        {"name": "新商户", "type": 1},
        {"name": "新商户"},
        {"type": "expense"},
        {"name": "新商户", "type": "expense", "id": "101"},
        {"id": "201", "name": "新商户", "type": "expense"},
    ],
)
def test_new_name_account_shapes_and_types_are_strict(destination: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(destination=destination)]), 6)


def test_new_expense_name_cannot_auto_create_other_entities() -> None:
    destination = {"name": "新商户", "type": "expense"}
    for changes, field in [
        ({"category_id": "402"}, None),
        ({"category_id": "999"}, "category_id"),
        ({"category_id": "新分类"}, "category_id"),
        ({"budget_id": "999"}, "budget_id"),
        ({"budget_id": "新预算"}, "budget_id"),
    ]:
        tx = _tx(destination=destination, **changes)
        if field is None:
            _render_ok([tx])
        else:
            _expect_problem(lambda tx=tx: _render_ok([tx]), 6, field=field)


def test_new_expense_name_with_dual_currency_is_blocked() -> None:
    for changes in [
        {"foreign_amount": "3.00", "foreign_currency_code": "USD"},
        {"foreign_amount": "3.00", "foreign_currency_code": ""},
        {"foreign_amount": "", "foreign_currency_code": "USD"},
    ]:
        tx = _tx(
            destination={"name": "新商户", "type": "expense"},
            **changes,
        )
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)


def test_cross_currency_transfer_cny_to_usd_projects_both_sides() -> None:
    tx = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"id": "103"},
        amount="72",
        currency_code="CNY",
        foreign_amount="10",
        foreign_currency_code="USD",
        description="跨币转账",
        category_id="",
        budget_id="",
        tags=[],
        notes="",
    )
    csv_bytes, config = _render_ok([tx])
    assert config == EXPECTED_CONFIG
    row = _parse_csv(csv_bytes)[1]
    assert row == [
        "2026-10-01 09:30:00",
        "跨币转账",
        "-72.00",
        "CNY",
        "101",
        "103",
        "",
        "10.00",
        "USD",
        "",
        "",
        "",
        "",
        "",
        "ext-1",
    ]


def test_cross_currency_transfer_uses_each_currency_precision() -> None:
    tx = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"id": "105"},
        amount="72.00",
        currency_code="CNY",
        foreign_amount="1000",
        foreign_currency_code="JPY",
        budget_id="",
        category_id="",
        tags=[],
        notes="",
    )
    row = _parse_csv(_render_ok([tx])[0])[1]
    assert row[2] == "-72.00"
    assert row[3] == "CNY"
    assert row[7] == "1000"
    assert row[8] == "JPY"

    fractional = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"id": "105"},
        currency_code="CNY",
        foreign_amount="1000.5",
        foreign_currency_code="JPY",
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([fractional]), 6, field="foreign_amount")


def test_cross_currency_transfer_requires_matching_distinct_target_currency() -> None:
    base = {
        "type": "transfer",
        "source": {"id": "101"},
        "destination": {"id": "103"},
        "amount": "72.00",
        "currency_code": "CNY",
        "foreign_amount": "10.00",
        "budget_id": "",
    }
    for foreign_currency in ("CNY", "JPY", "EUR", "usd", ""):
        tx = _tx(**{**base, "foreign_currency_code": foreign_currency})
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)

    missing_amount = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"id": "103"},
        amount="72.00",
        currency_code="CNY",
        foreign_amount="",
        foreign_currency_code="USD",
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([missing_amount]), 6)


@pytest.mark.parametrize(
    "bad_foreign_amount",
    [
        "0",
        "0.00",
        "-10.00",
        "+10.00",
        "1e2",
        "1,000.00",
        " 10.00",
        "10.00 ",
        ".50",
        "10.",
        "010.00",
        "10.005",
        "10019092020",
        10.0,
        None,
    ],
)
def test_cross_currency_foreign_amount_is_exact_positive_decimal(
    bad_foreign_amount: object,
) -> None:
    tx = _tx(
        type="transfer",
        source={"id": "101"},
        destination={"id": "103"},
        amount="72.00",
        currency_code="CNY",
        foreign_amount=bad_foreign_amount,
        foreign_currency_code="USD",
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([tx]), 6, field="foreign_amount")


def test_same_currency_transfer_forbids_foreign_fields() -> None:
    for foreign_amount, foreign_currency in [
        ("10.00", "USD"),
        ("72.00", "CNY"),
        ("10.00", ""),
        ("", "USD"),
    ]:
        tx = _tx(
            type="transfer",
            source={"id": "101"},
            destination={"id": "102"},
            amount="72.00",
            currency_code="CNY",
            foreign_amount=foreign_amount,
            foreign_currency_code=foreign_currency,
            budget_id="",
        )
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)


def test_dual_currency_verified_cny_usd_withdrawal_projects_foreign_fields() -> None:
    tx = _tx(
        source={"id": "101"},
        destination={"id": "201"},
        amount="20",
        currency_code="CNY",
        foreign_amount="3",
        foreign_currency_code="USD",
        category_id="",
        budget_id="",
        tags=[],
        notes="",
    )
    csv_bytes, config = _render_ok([tx])
    assert config == EXPECTED_CONFIG
    row = _parse_csv(csv_bytes)[1]
    assert row == [
        "2026-10-01 09:30:00",
        "示例商户",
        "-20.00",
        "CNY",
        "101",
        "201",
        "",
        "3.00",
        "USD",
        "",
        "",
        "",
        "",
        "",
        "ext-1",
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {
            "source": {"id": "103"},
            "currency_code": "USD",
            "foreign_amount": "3.00",
            "foreign_currency_code": "USD",
        },
        {
            "source": {"id": "103"},
            "currency_code": "USD",
            "foreign_amount": "20.00",
            "foreign_currency_code": "CNY",
        },
        {
            "foreign_amount": "3.00",
            "foreign_currency_code": "JPY",
        },
        {
            "foreign_amount": "3.00",
            "foreign_currency_code": "CNY",
        },
        {
            "foreign_amount": "3.00",
            "foreign_currency_code": "EUR",
        },
        {
            "foreign_amount": "3.00",
            "foreign_currency_code": "usd",
        },
    ],
)
def test_dual_currency_withdrawal_rejects_unverified_pairs(
    changes: dict[str, object],
) -> None:
    _expect_problem(lambda: _render_ok([_tx(**changes)]), 6)


@pytest.mark.parametrize(
    "bad_foreign_amount",
    ["0", "0.00", "-3.00", "+3.00", "3.005", "1e2", "3,000.00", " 3.00", "3.00 ", 3.0],
)
def test_dual_currency_foreign_amount_is_validated_exactly(
    bad_foreign_amount: object,
) -> None:
    tx = _tx(
        amount="20.00",
        currency_code="CNY",
        foreign_amount=bad_foreign_amount,
        foreign_currency_code="USD",
    )
    _expect_problem(lambda: _render_ok([tx]), 6, field="foreign_amount")


def test_dual_currency_verified_cny_usd_deposit_projects_foreign_fields() -> None:
    tx = _tx(
        type="deposit",
        source={"id": "301"},
        destination={"id": "102"},
        amount="20",
        currency_code="CNY",
        foreign_amount="3",
        foreign_currency_code="USD",
        budget_id="",
        category_id="",
        tags=[],
        notes="",
    )
    csv_bytes, config = _render_ok([tx])
    assert config == EXPECTED_CONFIG
    row = _parse_csv(csv_bytes)[1]
    assert row == [
        "2026-10-01 09:30:00",
        "示例商户",
        "20.00",
        "CNY",
        "102",
        "301",
        "",
        "3.00",
        "USD",
        "",
        "",
        "",
        "",
        "",
        "ext-1",
    ]


def test_dual_currency_deposit_rejects_unverified_pairs_and_new_names() -> None:
    base = _tx(
        type="deposit",
        source={"id": "301"},
        destination={"id": "102"},
        amount="20.00",
        currency_code="CNY",
        foreign_amount="3.00",
        foreign_currency_code="USD",
        budget_id="",
    )
    for changes in [
        {"foreign_currency_code": ""},
        {"foreign_amount": ""},
        {"foreign_currency_code": "CNY"},
        {"foreign_currency_code": "JPY"},
        {"foreign_currency_code": "EUR"},
        {"foreign_currency_code": "usd"},
        {
            "destination": {"id": "103"},
            "currency_code": "USD",
            "foreign_currency_code": "CNY",
        },
        {
            "destination": {"id": "103"},
            "currency_code": "USD",
            "foreign_currency_code": "USD",
        },
    ]:
        tx = _tx(**{**base, **changes})
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6)

    new_name_dual = _tx(
        destination={"name": "新商户", "type": "expense"},
        amount="20.00",
        currency_code="CNY",
        foreign_amount="3.00",
        foreign_currency_code="USD",
    )
    _expect_problem(lambda: _render_ok([new_name_dual]), 6)

    new_income_dual = _tx(
        type="deposit",
        source={"name": "新收入方", "type": "revenue"},
        destination={"id": "102"},
        amount="20.00",
        currency_code="CNY",
        foreign_amount="3.00",
        foreign_currency_code="USD",
        budget_id="",
    )
    _expect_problem(lambda: _render_ok([new_income_dual]), 6)


# ---------------------------------------------------------------------------
# Strict transaction shape, types and ledger errors through render
# ---------------------------------------------------------------------------


def test_empty_and_non_list_transactions_are_rejected() -> None:
    for bad in [[], (), {}, None, "tx"]:
        _expect_problem(lambda bad=bad: _render_ok(bad), 6)  # type: ignore[arg-type]


def test_every_transaction_field_is_required_and_unknown_fields_are_rejected() -> None:
    base = _tx()
    for key in base:
        tx = _tx()
        del tx[key]
        _expect_problem(lambda tx=tx: _render_ok([tx]), 6, field=key)

    tx = _tx()
    tx["unknown"] = "value"
    _expect_problem(lambda: _render_ok([tx]), 6)

    tx = _tx()
    tx["SECRET_FIELD_VALUE"] = "SECRET_VALUE"
    problem = _expect_problem(lambda: _render_ok([tx]), 6)
    assert "SECRET_FIELD_VALUE" not in problem.code + problem.ref + problem.field
    assert "SECRET_VALUE" not in problem.code + problem.ref + problem.field


def test_record_ids_and_decision_id_are_strict() -> None:
    for bad in ["", " ", "d1\n", "d1\t", None, 1]:
        _expect_problem(lambda bad=bad: _render_ok([_tx(decision_id=bad)]), 6, field="decision_id")

    for bad in [[], ["r1", "r1"], ["r1", ""], ("r1",), [1], None, "r1"]:
        _expect_problem(lambda bad=bad: _render_ok([_tx(record_ids=bad)]), 6, field="record_ids")

    _render_ok([_tx(record_ids=["r1", "r2"])])


@pytest.mark.parametrize(
    "field,bad",
    [
        ("type", "expense"),
        ("type", None),
        ("type", 1),
        ("source", "101"),
        ("destination", None),
        ("date", 20261001),
        ("book_date", None),
        ("time_padded", 0),
        ("amount", 12.3),
        ("currency_code", None),
        ("foreign_amount", None),
        ("foreign_currency_code", None),
        ("description", None),
        ("category_id", None),
        ("budget_id", None),
        ("tags", None),
        ("notes", None),
    ],
)
def test_scalar_fields_reject_wrong_types(field: str, bad: object) -> None:
    _expect_problem(lambda: _render_ok([_tx(**{field: bad})]), 6, field=field)


def test_invalid_ledger_fails_before_projection_with_ledger_exit_code() -> None:
    ledger = _ledger()
    ledger["target_versions"]["core"] = "6.7.22"
    problem = _expect_problem(lambda: render([_tx()], ledger), 2)
    assert problem.field == "target_versions.core"

    ledger = _ledger()
    ledger["currencies"].append({"code": "BHD", "decimal_places": 3})
    _expect_problem(lambda: render([_tx()], ledger), 6)


def test_diagnostic_never_contains_external_text() -> None:
    sentinel = "SECRET_CARD_6222021234567890"
    problem = _expect_problem(
        lambda: _render_ok([_tx(description=f"bad\n{sentinel}")]), 6, field="description"
    )
    for attr in (problem.code, problem.ref, problem.field, str(problem)):
        assert sentinel not in attr


def test_config_is_json_serialisable_with_strict_types() -> None:
    _csv_bytes, config = _render_ok([_tx()])
    serialised = json.dumps(config, ensure_ascii=False, allow_nan=False)
    round_tripped = json.loads(serialised)
    assert round_tripped == EXPECTED_CONFIG
    for key, value in config.items():
        if isinstance(value, bool):
            assert type(value) is bool
        if key == "mapping":
            assert type(value) is dict
        if key == "roles":
            assert type(value) is list and all(type(item) is str for item in value)
        if key == "do_mapping":
            assert type(value) is list and all(item is False for item in value)
