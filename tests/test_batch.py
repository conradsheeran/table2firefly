from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from table2firefly import batch as batch_mod
from table2firefly import storage
from table2firefly.batch import (
    RECORD_COLUMNS,
    build_batch,
    evidence_files,
    load_batch,
    parse_records_csv,
    rebuild_batch,
    records_csv_bytes,
)
from table2firefly.models import (
    EVIDENCE_SCHEMA,
    MANIFEST_SCHEMA,
    Problem,
    canonical,
    digest,
    load_json,
)

# ---------------------------------------------------------------------------
# Synthetic input helpers (no real statements, no sample files)
# ---------------------------------------------------------------------------

BASE_META = {
    "source": "icbc_cny",
    "variant": "icbc_cny_csv_v1",
    "encoding": "utf-8",
    "header": list(RECORD_COLUMNS),
    "header_row": 1,
    "preamble": [],
    "footer": [],
    "controls": {"note": "synthetic", "totals": ["1.00"]},
}


def synthetic_record(**overrides: str) -> dict[str, str]:
    rec = {
        "record_no": "1",
        "line_start": "2",
        "line_end": "2",
        "occurred_at": "2025-01-02T10:00:00",
        "time_precision": "second",
        "timezone": "Asia/Shanghai",
        "amount": "12.34",
        "currency": "CNY",
        "direction": "out",
        "raw_cells_json": '["2025-01-02","synthetic"]',
    }
    rec.update(overrides)
    return rec


def json_parser(data: bytes) -> tuple[dict, list[dict[str, str]]]:
    obj = json.loads(data.decode("utf-8"))
    meta = dict(BASE_META)
    meta.update(obj.get("meta", {}))
    return meta, [dict(item) for item in obj.get("records", [])]


def write_json_input(path: Path, records: list[dict[str, str]], meta: dict | None = None) -> None:
    payload = {"meta": meta or {}, "records": records}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def tmp_root(tmp_path: Path) -> Path:
    # Encode non-ASCII and spaces in the root to exercise Windows path handling.
    root = tmp_path / "合成 根"
    root.mkdir()
    return root


def _publish_evidence(root: Path, build: batch_mod.BatchBuild) -> Path:
    evidence_dir = root / "B" / "evidence"
    storage.publish_directory(evidence_dir, evidence_files(build))
    return root / "B"


# ---------------------------------------------------------------------------
# models: canonical JSON, digests, strict loader, Problem
# ---------------------------------------------------------------------------


def test_problem_attributes_and_message() -> None:
    err = Problem("bad_field", 5, ref="r3", field="amount")
    assert err.code == "bad_field"
    assert err.exit_code == 5
    assert err.ref == "r3"
    assert err.field == "amount"
    assert str(err) == "bad_field"


def test_canonical_is_compact_sorted_and_utf8() -> None:
    assert canonical({"b": 1, "a": "中文"}) == '{"a":"中文","b":1}'
    assert canonical([3, 2, 1]) == "[3,2,1]"
    with pytest.raises(ValueError):
        canonical({"x": float("nan")})
    with pytest.raises(ValueError):
        canonical({"x": float("inf")})
    with pytest.raises(ValueError):
        canonical({"x": object()})


def test_digest_matches_sha256_of_canonical_utf8() -> None:
    obj = {"b": [1, "中"], "a": {"z": True, "y": None}}
    expected = hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()
    assert digest(obj) == expected
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


def test_load_json_is_strict() -> None:
    assert load_json('{"a":[1,true,null,"中"]}') == {"a": [1, True, None, "中"]}
    for bad in (
        '{"a":1,"a":2}',
        '{"a":1.5}',
        '{"a":1e3}',
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":-Infinity}',
        "not json",
        "",
    ):
        with pytest.raises(ValueError):
            load_json(bad)
    with pytest.raises(ValueError):
        load_json(b'{"a":1}')  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Building evidence batches
# ---------------------------------------------------------------------------


def test_build_sorts_refs_and_fills_fixed_columns(tmp_path: Path) -> None:
    recs = [
        synthetic_record(record_no="2", occurred_at="2025-01-03", time_precision="day"),
        synthetic_record(record_no="1", occurred_at="2025-01-02T10:00:00"),
        synthetic_record(record_no="3", occurred_at=""),
        synthetic_record(record_no="4", occurred_at="2025-01-02", time_precision="day"),
    ]
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", recs)

    build = build_batch(str(input_dir), parser=json_parser)

    # date-only is lower bound 00:00:00 with day rank before second rank at same start
    assert [r["occurred_at"] for r in build.rows] == [
        "2025-01-02",
        "2025-01-02T10:00:00",
        "2025-01-03",
        "",
    ]
    assert [r["ref"] for r in build.rows] == ["r1", "r2", "r3", "r4"]
    assert [r["time_precision"] for r in build.rows] == ["day", "second", "day", "unknown"]
    assert load_json(build.rows[3]["flags_json"]) == ["missing_occurred_at"]
    for row in build.rows:
        assert list(row.keys()) == list(RECORD_COLUMNS) or set(row.keys()) == set(RECORD_COLUMNS)
        assert all(isinstance(v, str) for v in row.values())
        assert row["source"] == "icbc_cny"
        assert row["variant"] == "icbc_cny_csv_v1"
        assert row["source_file"] == "a.json"
        assert row["file_id"] == hashlib.sha256((input_dir / "a.json").read_bytes()).hexdigest()
        assert row["record_id"].startswith("t2frec1_")
        assert load_json(row["raw_cells_json"]) == ["2025-01-02", "synthetic"]
    assert build.rows[0]["amount"] == "12.34"
    assert build.rows[0]["balance"] == ""


def test_identical_rows_in_one_file_are_both_kept(tmp_path: Path) -> None:
    recs = [synthetic_record(record_no="1"), synthetic_record(record_no="2")]
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", recs)
    build = build_batch(str(input_dir), parser=json_parser)
    assert len(build.rows) == 2
    assert build.rows[0]["record_id"] != build.rows[1]["record_id"]
    assert build.rows[0]["occurred_at"] == build.rows[1]["occurred_at"]


def test_record_id_is_independent_of_path_and_rename(tmp_path: Path) -> None:
    rec = synthetic_record()
    in_a = tmp_path / "one"
    in_b = tmp_path / "two"
    write_json_input(in_a / "first.json", [rec])
    write_json_input(in_b / "renamed.json", [rec])
    build_a = build_batch(str(in_a), parser=json_parser)
    build_b = build_batch(str(in_b), parser=json_parser)
    assert build_a.rows[0]["record_id"] == build_b.rows[0]["record_id"]
    # Relative source name is part of the manifest (private), so batch ids differ.
    assert build_a.rows[0]["source_file"] == "first.json"
    assert build_b.rows[0]["source_file"] == "renamed.json"
    assert build_a.batch_id != build_b.batch_id


def test_build_is_reproducible_across_roots_and_creation_order(tmp_path: Path) -> None:
    r1 = synthetic_record(record_no="1", occurred_at="2025-02-01T08:00:00")
    r2 = synthetic_record(record_no="2", occurred_at="2025-02-01T08:00:00")
    root1 = tmp_path / "root one"
    root2 = tmp_path / "root two"
    write_json_input(root1 / "sub" / "b.json", [r2])
    write_json_input(root1 / "a.json", [r1])
    write_json_input(root2 / "a.json", [r1])
    write_json_input(root2 / "sub" / "b.json", [r2])

    build1 = build_batch(str(root1), parser=json_parser)
    build2 = build_batch(str(root2), parser=json_parser)
    assert build1.batch_id == build2.batch_id
    assert build1.records_csv == build2.records_csv
    assert build1.manifest_bytes == build2.manifest_bytes
    assert [r["source_file"] for r in build1.rows] == ["a.json", "sub/b.json"]
    assert build1.manifest["schema"] == MANIFEST_SCHEMA
    assert build1.manifest["evidence_schema"] == EVIDENCE_SCHEMA
    assert build1.manifest["batch_id"] == build1.batch_id
    assert build1.manifest["records_csv_digest"] == hashlib.sha256(build1.records_csv).hexdigest()
    assert build1.manifest["records_digest"] == digest(build1.rows)


def test_single_file_input_uses_file_name_as_relative_source(tmp_path: Path) -> None:
    path = tmp_path / "only.json"
    write_json_input(path, [synthetic_record()])
    build = build_batch(str(path), parser=json_parser)
    assert build.rows[0]["source_file"] == "only.json"
    assert build.file_count == 1


def test_duplicate_byte_files_are_rejected(tmp_path: Path) -> None:
    recs = [synthetic_record()]
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", recs)
    write_json_input(input_dir / "b.json", [synthetic_record(record_no="9")])
    # Force identical bytes by copying after creation.
    (input_dir / "b.json").write_bytes((input_dir / "a.json").read_bytes())
    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=json_parser)
    assert excinfo.value.code == "duplicate_input_file"
    assert excinfo.value.exit_code == 7


def test_empty_input_directory_and_missing_input(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(Problem) as excinfo:
        build_batch(str(empty), parser=json_parser)
    assert excinfo.value.exit_code == 3
    assert excinfo.value.code == "no_input_files"

    with pytest.raises(Problem) as excinfo:
        build_batch(str(tmp_path / "missing"), parser=json_parser)
    assert excinfo.value.exit_code == 2


def test_csv_encoding_framing_and_roundtrip(tmp_path: Path) -> None:
    tricky = '含,逗号 "引号"\n第二行\r\n结尾'
    rec = synthetic_record(
        record_no="1",
        memo_raw=tricky,
        raw_cells_json=json.dumps(["中文", tricky], ensure_ascii=False),
        flags_json='["z_flag","a_flag","z_flag"]',
    )
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", [rec])
    build = build_batch(str(input_dir), parser=json_parser)
    data = build.records_csv
    assert not data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8")
    assert text.startswith(",".join(RECORD_COLUMNS) + "\r\n")
    assert "含,逗号" in text
    rows = parse_records_csv(data)
    assert rows == build.rows
    assert rows[0]["memo_raw"] == tricky
    assert rows[0]["flags_json"] == '["a_flag","z_flag"]'
    assert rows[0]["raw_cells_json"] == canonical(json.loads(rec["raw_cells_json"]))
    # A raw LF must not appear outside CRLF delimiters; embedded newline is quoted.
    assert text.replace("\r\n", "").count("\n") == 1


def test_parse_records_csv_rejects_bad_evidence() -> None:
    good = records_csv_bytes([dict(synthetic_record(), **{c: "" for c in RECORD_COLUMNS})])
    assert len(parse_records_csv(good)) == 1
    with pytest.raises(Problem) as excinfo:
        parse_records_csv(b"\xef\xbb\xbf" + good)
    assert excinfo.value.exit_code == 4
    with pytest.raises(Problem):
        parse_records_csv(good.replace(b"ref,", b"REF,", 1))
    with pytest.raises(Problem):
        parse_records_csv(good + b"x\r\n")
    with pytest.raises(Problem):
        parse_records_csv(good.decode("utf-8").replace("ref", "REF", 1).encode("utf-8"))


def test_timezone_projection_and_date_only_preservation(tmp_path: Path) -> None:
    recs = [
        synthetic_record(
            record_no="1",
            occurred_at="2025-01-01T23:30:00",
            timezone="UTC",
            time_precision="",
        ),
        synthetic_record(
            record_no="2",
            occurred_at="2025-01-02",
            timezone="Asia/Shanghai",
            time_precision="",
        ),
    ]
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", recs)
    build = build_batch(str(input_dir), parser=json_parser)
    projected = [r for r in build.rows if r["record_no"] == "1"][0]
    assert projected["occurred_at"] == "2025-01-02T07:30:00"
    assert projected["timezone"] == "Asia/Shanghai"
    assert projected["time_precision"] == "second"
    date_only = [r for r in build.rows if r["record_no"] == "2"][0]
    assert date_only["occurred_at"] == "2025-01-02"
    assert date_only["time_precision"] == "day"


@pytest.mark.parametrize(
    "bad_record,code",
    [
        ({"record_no": ""}, "missing_record_no"),
        ({"occurred_at": "2025-13-40"}, "invalid_timestamp"),
        ({"occurred_at": "2025-01-01T25:00:00"}, "invalid_timestamp"),
        ({"time_precision": "hour"}, "invalid_precision"),
        ({"direction": "sideways"}, "invalid_direction"),
        ({"timezone": "Mars/Olympus"}, "invalid_timezone"),
        ({"flags_json": "not json"}, "invalid_flags"),
        ({"flags_json": "[1]"}, "invalid_flags"),
        ({"raw_cells_json": '{"a":1}'}, "invalid_raw_cells"),
        ({"raw_cells_json": "NaN"}, "invalid_raw_cells"),
        ({"amount": 12.34}, "invalid_record_field"),
        ({"memo_raw": "bad\x00byte"}, "invalid_record_text"),
    ],
)
def test_invalid_records_are_rejected_without_echo(
    tmp_path: Path, bad_record: dict, code: str
) -> None:
    rec = synthetic_record()
    rec.update(bad_record)
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", [rec])
    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=json_parser)
    assert excinfo.value.code == code
    assert excinfo.value.exit_code == 3
    assert "bad" not in str(excinfo.value)


def test_unknown_record_key_and_bad_parse_contract(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", [synthetic_record()])

    def extra_key(_data: bytes):
        return BASE_META, [dict(synthetic_record(), unexpected="x")]

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=extra_key)
    assert excinfo.value.code == "invalid_record_field"
    assert "unexpected" not in str(excinfo.value)

    def wrong_shape(_data: bytes):
        return "nope"

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=wrong_shape)
    assert excinfo.value.code == "parse_contract"

    def boom(_data: bytes):
        raise RuntimeError("secret external value")

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=boom)
    assert excinfo.value.code == "parse_failed"
    assert "secret" not in str(excinfo.value)

    def bad_meta(_data: bytes):
        meta = dict(BASE_META)
        del meta["controls"]
        return meta, []

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=bad_meta)
    assert excinfo.value.code == "invalid_metadata"

    def bad_source(_data: bytes):
        return dict(BASE_META, source="other_bank"), []

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=bad_source)
    assert excinfo.value.code == "unknown_source"


def test_source_problem_propagates(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    write_json_input(input_dir / "a.json", [synthetic_record()])

    def reject(_data: bytes):
        raise Problem("unrecognized_statement", 3)

    with pytest.raises(Problem) as excinfo:
        build_batch(str(input_dir), parser=reject)
    assert excinfo.value.code == "unrecognized_statement"
    assert excinfo.value.exit_code == 3


def test_metadata_controls_survive_to_manifest(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    meta = {"controls": {"totals": ["10.00"], "title": "私有标题"}, "preamble": ["说明"]}
    write_json_input(input_dir / "a.json", [synthetic_record()], meta=meta)
    build = build_batch(str(input_dir), parser=json_parser)
    entry = build.manifest["files"][0]
    assert entry["metadata"]["controls"] == {"totals": ["10.00"], "title": "私有标题"}
    assert entry["metadata"]["preamble"] == ["说明"]
    # Evidence CSV never carries metadata or paths.
    assert "私有标题".encode() not in build.records_csv


# ---------------------------------------------------------------------------
# Loading, publishing and rebuilding
# ---------------------------------------------------------------------------


def test_publish_reuse_and_conflict(tmp_path: Path) -> None:
    files = {"manifest.json": b"{}\n", "records.csv": b"a,b\r\n"}
    target = tmp_path / "B" / "evidence"
    assert storage.publish_directory(target, files) is True
    assert (target / "records.csv").read_bytes() == b"a,b\r\n"
    assert storage.publish_directory(target, files) is False
    assert sorted(p.name for p in target.iterdir()) == ["manifest.json", "records.csv"]
    with pytest.raises(Problem) as excinfo:
        storage.publish_directory(target, {"manifest.json": b"{}\n", "records.csv": b"changed"})
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "output_conflict"
    assert (target / "records.csv").read_bytes() == b"a,b\r\n"
    # No temporary directories left behind.
    assert [p.name for p in target.parent.iterdir() if p.name.startswith(".tmp-")] == []


def test_publish_rejects_extra_existing_files(tmp_path: Path) -> None:
    target = tmp_path / "out"
    target.mkdir()
    (target / "other.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(Problem) as excinfo:
        storage.publish_directory(target, {"manifest.json": b"{}\n"})
    assert excinfo.value.code == "output_conflict"
    assert (target / "other.txt").read_text(encoding="utf-8") == "keep"


def test_load_verify_and_rebuild_roundtrip(tmp_path: Path, tmp_root: Path) -> None:
    input_dir = tmp_root / "in"
    write_json_input(input_dir / "a.json", [synthetic_record(), synthetic_record(record_no="2")])
    build = build_batch(str(input_dir), parser=json_parser)
    batch_dir = _publish_evidence(tmp_root, build)

    loaded = load_batch(str(batch_dir))
    assert loaded.batch_id == build.batch_id
    assert loaded.rows == build.rows
    assert loaded.records_csv == build.records_csv

    rebuilt = rebuild_batch(str(input_dir), str(batch_dir), build.batch_id, parser=json_parser)
    assert rebuilt.batch_id == build.batch_id

    with pytest.raises(Problem) as excinfo:
        rebuild_batch(str(input_dir), str(batch_dir), "0" * 64, parser=json_parser)
    assert excinfo.value.exit_code == 4
    assert excinfo.value.code == "batch_digest_mismatch"


def test_tampering_evidence_or_manifest_is_detected(tmp_path: Path, tmp_root: Path) -> None:
    input_dir = tmp_root / "in"
    write_json_input(input_dir / "a.json", [synthetic_record()])
    build = build_batch(str(input_dir), parser=json_parser)
    batch_dir = _publish_evidence(tmp_root, build)

    evidence = batch_dir / "evidence"
    original_csv = (evidence / "records.csv").read_bytes()
    original_manifest = (evidence / "manifest.json").read_bytes()

    (evidence / "records.csv").write_bytes(original_csv.replace(b"12.34", b"12.35"))
    with pytest.raises(Problem) as excinfo:
        rebuild_batch(str(input_dir), str(batch_dir), build.batch_id, parser=json_parser)
    assert excinfo.value.exit_code == 4
    with pytest.raises(Problem):
        load_batch(str(batch_dir))
    (evidence / "records.csv").write_bytes(original_csv)

    (evidence / "manifest.json").write_bytes(
        original_manifest.replace(b"t2f-manifest/1", b"t2f-manifest/2")
    )
    with pytest.raises(Problem) as excinfo:
        rebuild_batch(str(input_dir), str(batch_dir), build.batch_id, parser=json_parser)
    assert excinfo.value.exit_code == 4
    (evidence / "manifest.json").write_bytes(original_manifest)

    # Changing originals after convert fails the rebuild even if batch is intact.
    write_json_input(input_dir / "a.json", [synthetic_record(amount="99.00")])
    with pytest.raises(Problem) as excinfo:
        rebuild_batch(str(input_dir), str(batch_dir), build.batch_id, parser=json_parser)
    assert excinfo.value.exit_code == 4


def test_deleting_or_adding_original_file_changes_batch(tmp_path: Path, tmp_root: Path) -> None:
    input_dir = tmp_root / "in"
    write_json_input(input_dir / "a.json", [synthetic_record()])
    write_json_input(input_dir / "b.json", [synthetic_record(record_no="2")])
    build = build_batch(str(input_dir), parser=json_parser)
    batch_dir = _publish_evidence(tmp_root, build)

    (input_dir / "b.json").unlink()
    with pytest.raises(Problem) as excinfo:
        rebuild_batch(str(input_dir), str(batch_dir), build.batch_id, parser=json_parser)
    assert excinfo.value.exit_code == 4


def test_missing_evidence_is_exit_4(tmp_path: Path) -> None:
    with pytest.raises(Problem) as excinfo:
        load_batch(str(tmp_path / "nothing"))
    assert excinfo.value.exit_code == 4


# ---------------------------------------------------------------------------
# Path safety: overlap, links, junctions
# ---------------------------------------------------------------------------


def test_paths_overlap_detection(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = a / "b"
    c = tmp_path / "ab"
    assert storage.paths_overlap(a, a)
    assert storage.paths_overlap(a, b)
    assert storage.paths_overlap(b, a)
    assert not storage.paths_overlap(a, c)
    assert not storage.paths_overlap(a, tmp_path / "other")
    with pytest.raises(Problem) as excinfo:
        storage.reject_overlap(a, b, what="out")
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "path_overlap"


def test_scan_rejects_symlink_inside_input(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("x", encoding="utf-8")
    link = input_dir / "link.txt"
    try:
        os.symlink(target, link)
    except OSError, NotImplementedError:
        pytest.skip("symlink creation not permitted on this system")
    with pytest.raises(Problem) as excinfo:
        storage.scan_input(input_dir)
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "unsafe_path"


def test_scan_rejects_directory_junction(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows junction test")
    import _winapi  # type: ignore[import-not-found]

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text("{}", encoding="utf-8")
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    junction = input_dir / "j"
    _winapi.CreateJunction(str(outside), str(junction))
    with pytest.raises(Problem) as excinfo:
        storage.scan_input(input_dir)
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "unsafe_path"


def test_scan_rejects_input_that_is_itself_a_link_or_junction(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows junction test")
    import _winapi  # type: ignore[import-not-found]

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.json").write_text("{}", encoding="utf-8")
    junction = tmp_path / "alias"
    _winapi.CreateJunction(str(outside), str(junction))
    with pytest.raises(Problem) as excinfo:
        storage.scan_input(junction)
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "unsafe_path"


def test_publish_rejects_link_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("untouched", encoding="utf-8")
    target = tmp_path / "out"
    try:
        os.symlink(outside, target, target_is_directory=True)
    except OSError, NotImplementedError:
        pytest.skip("directory symlink creation not permitted on this system")
    with pytest.raises(Problem) as excinfo:
        storage.publish_directory(target, {"manifest.json": b"{}\n"})
    assert excinfo.value.exit_code == 7
    assert excinfo.value.code == "unsafe_path"
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "untouched"


def test_scan_includes_hidden_and_all_regular_files(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    (input_dir / "visible.json").write_text("{}", encoding="utf-8")
    (input_dir / ".hidden.json").write_text("{}", encoding="utf-8")
    (input_dir / "nested").mkdir()
    (input_dir / "nested" / "deep.txt").write_text("{}", encoding="utf-8")
    names = [item.rel for item in storage.scan_input(input_dir)]
    assert names == [".hidden.json", "nested/deep.txt", "visible.json"]
