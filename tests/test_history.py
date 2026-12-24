"""Synthetic tests for the append-only local history ledger (history.py).

All data are fictional.  No test reads private/, batches/, samples/ or any
external service.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from table2firefly import history
from table2firefly.models import Problem, digest

NS = "demo-ledger"
T0 = "2026-01-01T00:00:00+08:00"
T1 = "2026-01-02T09:00:00+08:00"
T2 = "2026-01-03T09:00:00+08:00"
T3 = "2026-01-04T09:00:00+08:00"
T4 = "2026-01-05T09:00:00+08:00"


def _problem(call: Callable[[], object]) -> Problem:
    with pytest.raises(Problem) as caught:
        call()
    return caught.value


def _tx(
    *,
    namespace: str = NS,
    anchor: str = "anchor-a",
    external_id: str | None = None,
    item_id: str | None = None,
    part: str | None = None,
    **changes: object,
) -> dict[str, Any]:
    if external_id is None:
        external_id = history.identity_external_id(namespace, anchor, item_id, part)
    value: dict[str, Any] = {
        "decision_id": "d1",
        "record_ids": ["rec-1"],
        "external_id": external_id,
        "identity_scope": "batch_only",
        "type": "withdrawal",
        "source": {"id": "101"},
        "destination": {"id": "201"},
        "date": "2026-01-02 09:30:00",
        "book_date": "",
        "time_padded": False,
        "amount": "12.30",
        "currency_code": "CNY",
        "foreign_amount": "",
        "foreign_currency_code": "",
        "description": "Example shop",
        "category_id": "401",
        "budget_id": "501",
        "tags": ["demo"],
        "notes": "",
    }
    value.update(changes)
    return value


def _observed(transaction: dict[str, Any]) -> dict[str, Any]:
    return {
        key: transaction[key]
        for key in (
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
    }


def _item(transaction: dict[str, Any], *, anchor: str = "anchor-a", **kwargs: object) -> dict:
    return history.make_issue_item(transaction, anchor_record_id=anchor, **kwargs)


def _readback(
    namespace: str = NS,
    *,
    observed_at: str = T2,
    complete: bool = True,
    trusted: bool = True,
    scope: str = "full ledger range verified",
    expires_at: str | None = None,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema": "t2f-readback/1",
        "ledger_namespace": namespace,
        "observed_at": observed_at,
        "complete": complete,
        "trusted": trusted,
        "scope": scope,
        "items": items or [],
    }
    if expires_at is not None:
        value["expires_at"] = expires_at
    return value


def _init(root: Path, *, mode: str = "empty", receipts: object = (), ns: str = NS) -> Any:
    return history.initialize(
        root,
        ns,
        mode=mode,
        recorded_at=T0,
        legacy_receipts=receipts,
    )


def _export(
    root: Path,
    state: history.HistoryState,
    items: list[dict[str, Any]],
    *,
    batch: str = "b" * 64,
    revision: str = "d" * 64,
    recorded_at: str = T1,
    ns: str = NS,
    files: dict[str, bytes] | None = None,
) -> history.CommitResult:
    if files is None:
        files = {"transactions.csv": b"csv", "import.json": b"json", "reconcile.jsonl": b"r"}
    return history.record_export(
        root,
        ns,
        expect_history=state.history_digest,
        batch_id=batch,
        revision_id=revision,
        items=items,
        recorded_at=recorded_at,
        export_files=files,
    )


def _read(
    root: Path,
    state: history.HistoryState,
    readback: dict[str, Any],
    *,
    recorded_at: str | None = None,
    ns: str = NS,
) -> history.CommitResult:
    return history.record_readback(
        root,
        ns,
        readback,
        expect_history=state.history_digest,
        recorded_at=recorded_at,
    )


def test_primitives_identity_and_fingerprints() -> None:
    assert history.identity_external_id(NS, "anchor-a") == "t2f1_" + digest(
        ["t2f1", NS, "anchor-a"]
    )
    assert history.identity_external_id(NS, "anchor-a", "i1") == "t2f2_" + digest(
        ["t2f2", NS, "anchor-a", "i1"]
    )
    assert history.identity_external_id(NS, "anchor-a", "i1", "part") == "t2f2_" + digest(
        ["t2f2", NS, "anchor-a", "i1", "part"]
    )

    base = _tx()
    same_business = _tx(decision_id="other", record_ids=["rec-x"], external_id="t2f1_" + "a" * 64)
    changed_amount = _tx(amount="12.31")
    changed_time = _tx(date="2026-01-02 23:59:59")
    changed_day = _tx(date="2026-01-03 09:30:00")

    assert history.business_fingerprint(base) == history.business_fingerprint(same_business)
    assert history.business_fingerprint(base) != history.business_fingerprint(changed_amount)
    assert history.business_fingerprint(base) != history.business_fingerprint(changed_time)

    assert history.candidate_fingerprint(base) == history.candidate_fingerprint(changed_time)
    assert history.candidate_fingerprint(base) != history.candidate_fingerprint(changed_amount)
    assert history.candidate_fingerprint(base) != history.candidate_fingerprint(changed_day)

    item = _item(base)
    assert item["external_id"] == base["external_id"]
    assert item["identity_version"] == "t2f1"
    assert item["record_ids"] == ["rec-1"]
    assert item["business_fingerprint"] == history.business_fingerprint(base)

    bad = _problem(lambda: history.make_issue_item(_tx(), anchor_record_id=""))
    assert bad.code == "history_item_invalid"


def test_explicit_initialization_and_no_default_empty(tmp_path: Path) -> None:
    root = tmp_path / "history"
    missing = _problem(lambda: history.load_state(root, NS))
    assert missing.code == "history_uninitialized"
    assert missing.exit_code == 7
    assert _problem(lambda: history.head_digest(root, NS)).code == "history_uninitialized"
    direct_export = _problem(
        lambda: history.record_export(
            root,
            NS,
            expect_history=history.GENESIS_PARENT,
            batch_id="a" * 64,
            revision_id="b" * 64,
            items=[_item(_tx())],
            recorded_at=T1,
        )
    )
    assert direct_export.code == "history_uninitialized"

    state = _init(root)
    assert state.sequence == 1
    assert state.mode == "empty"
    assert state.legacy is False
    assert state.items == {}
    assert len(state.history_digest) == 64
    assert state.head_digest == state.history_digest
    assert history.load_state(root, NS).history_digest == state.history_digest

    already = _problem(lambda: _init(root))
    assert already.code == "history_already_initialized"
    assert already.exit_code == 7
    bad_mode = _problem(lambda: history.initialize(root, NS, mode="weird", recorded_at=T0))
    assert bad_mode.exit_code == 2
    bad_time = _problem(
        lambda: history.initialize(tmp_path / "h2", NS, mode="empty", recorded_at="2026-01-01")
    )
    assert bad_time.exit_code == 2


def test_export_commit_replay_conflicts_and_anchor_stability(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx = _tx(anchor="anchor-a", record_ids=["rec-1"])
    item = _item(tx)
    first = _export(root, state, [item])
    assert first.reused is False
    assert first.previous_history_digest == state.history_digest
    assert first.sequence == 2
    assert first.history_digest != state.history_digest
    stored = first.state.items[item["external_id"]]
    assert stored["status"] == "issued"
    assert stored["last_issued_at"] == T1
    assert stored["retry_count"] == 0

    wrong_pin = _problem(lambda: history.load_state(root, NS, expect_digest="f" * 64))
    assert wrong_pin.code == "history_digest_mismatch"
    assert wrong_pin.exit_code == 4

    replay = _export(
        root,
        first.state,
        [item],
        batch="b" * 64,
        revision="d" * 64,
        recorded_at=T4,
    )
    assert replay.reused is True
    assert replay.history_digest == first.history_digest
    assert replay.previous_history_digest == state.history_digest
    assert history.load_state(root, NS).commit_count == 2

    # Same revision id with different export bytes must conflict, never overwrite.
    conflict = _problem(
        lambda: _export(
            root,
            first.state,
            [item],
            files={"transactions.csv": b"different"},
        )
    )
    assert conflict.code == "history_replay_conflict"
    assert conflict.exit_code == 5

    stale_pin = _problem(
        lambda: history.record_export(
            root,
            NS,
            expect_history=state.history_digest,
            batch_id="c" * 64,
            revision_id="d" * 64,
            items=[item],
            recorded_at=T2,
        )
    )
    assert stale_pin.code == "history_baseline_mismatch"
    assert stale_pin.exit_code == 4

    # Re-issuing an unconfirmed item is not allowed without a readback.
    unconfirmed = _problem(
        lambda: _export(
            root, first.state, [item], batch="c" * 64, revision="d" * 64, recorded_at=T2
        )
    )
    assert unconfirmed.code == "history_retry_not_confirmed"
    assert unconfirmed.exit_code == 6

    # Same external id with different business content is an identity conflict.
    changed = _tx(anchor="anchor-a", record_ids=["rec-1"], amount="99.00")
    identity_conflict = _problem(
        lambda: _export(
            root,
            first.state,
            [_item(changed)],
            batch="c" * 64,
            revision="d" * 64,
            recorded_at=T2,
        )
    )
    assert identity_conflict.code == "history_identity_conflict"
    assert identity_conflict.exit_code == 5

    # A previous history anchor cannot be silently reused with a new identity.
    shared = _tx(anchor="anchor-a", item_id="i2", record_ids=["rec-2"])
    shared_item = _item(shared, anchor="anchor-a", item_id="i2")
    anchor_conflict = _problem(
        lambda: _export(
            root,
            first.state,
            [shared_item],
            batch="c" * 64,
            revision="d" * 64,
            recorded_at=T2,
        )
    )
    assert anchor_conflict.code == "history_conflict"
    assert anchor_conflict.exit_code == 5

    # Overlapping evidence records across different identities are split/merge conflicts.
    overlap = _tx(anchor="anchor-b", record_ids=["rec-1"])
    overlap_item = _item(overlap, anchor="anchor-b")
    overlap_problem = _problem(
        lambda: _export(
            root,
            first.state,
            [overlap_item],
            batch="c" * 64,
            revision="d" * 64,
            recorded_at=T2,
        )
    )
    assert overlap_problem.code == "history_record_overlap"


def test_shared_anchor_t2f2_items_allowed_together(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx1 = _tx(anchor="anchor-shared", item_id="i1", record_ids=["rec-1"])
    tx2 = _tx(anchor="anchor-shared", item_id="i2", record_ids=["rec-2"], amount="5.00")
    result = _export(
        root,
        state,
        [
            _item(tx1, anchor="anchor-shared", item_id="i1"),
            _item(tx2, anchor="anchor-shared", item_id="i2"),
        ],
    )
    assert set(result.state.items) == {tx1["external_id"], tx2["external_id"]}
    assert all(item["external_id"].startswith("t2f2_") for item in result.state.items.values())
    # Mixing a t2f1 and a t2f2 identity on the same anchor is rejected.
    mixed = _tx(anchor="anchor-mix", record_ids=["rec-9"])
    mixed2 = _tx(anchor="anchor-mix", item_id="i1", record_ids=["rec-10"], amount="7.00")
    problem = _problem(
        lambda: _export(
            root,
            result.state,
            [
                _item(mixed, anchor="anchor-mix"),
                _item(mixed2, anchor="anchor-mix", item_id="i1"),
            ],
            batch="c" * 64,
            revision="d" * 64,
            recorded_at=T2,
        )
    )
    assert problem.code == "history_identity_conflict"


def test_same_parent_concurrency_prevents_double_sign(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    barrier = threading.Barrier(2)
    outcomes: list[object] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        anchor = f"anchor-concurrent-{index}"
        tx = _tx(anchor=anchor, record_ids=[f"rec-{index}"])
        item = _item(tx, anchor=anchor)
        barrier.wait()
        try:
            outcome: object = history.record_export(
                root,
                NS,
                expect_history=state.history_digest,
                batch_id=("a" if index == 0 else "b") * 64,
                revision_id=("c" if index == 0 else "d") * 64,
                items=[item],
                recorded_at=T1,
            )
        except Problem as problem:
            outcome = problem
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    successes = [out for out in outcomes if isinstance(out, history.CommitResult)]
    failures = [out for out in outcomes if isinstance(out, Problem)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == "history_baseline_mismatch"
    stored = history.load_state(root, NS)
    assert stored.sequence == 2
    assert stored.commit_count == 2
    assert len(stored.items) == 1

    # Two identical concurrent retries both resolve to the same single commit.
    root2 = tmp_path / "history2"
    state2 = _init(root2)
    tx = _tx(anchor="anchor-replay", record_ids=["rec-same"])
    item = _item(tx, anchor="anchor-replay")
    barrier2 = threading.Barrier(2)
    outcomes2: list[history.CommitResult] = []

    def replay_worker() -> None:
        barrier2.wait()
        outcomes2.append(
            history.record_export(
                root2,
                NS,
                expect_history=state2.history_digest,
                batch_id="e" * 64,
                revision_id="f" * 64,
                items=[item],
                recorded_at=T1,
            )
        )

    threads2 = [threading.Thread(target=replay_worker) for _ in range(2)]
    for thread in threads2:
        thread.start()
    for thread in threads2:
        thread.join()
    assert {out.history_digest for out in outcomes2} == {outcomes2[0].history_digest}
    assert sorted(out.reused for out in outcomes2) == [False, True]


def test_readback_active_absent_partial_and_retry(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx1 = _tx(anchor="anchor-1", record_ids=["rec-1"])
    tx2 = _tx(anchor="anchor-2", record_ids=["rec-2"], amount="8.00")
    item1 = _item(tx1, anchor="anchor-1")
    item2 = _item(tx2, anchor="anchor-2")
    issued = _export(root, state, [item1, item2])
    assert issued.state.items[item1["external_id"]]["status"] == "issued"
    assert issued.state.items[item2["external_id"]]["status"] == "issued"

    readback = _readback(
        items=[
            {
                "external_id": item1["external_id"],
                "status": "active",
                "observed": _observed(tx1),
            },
            {"external_id": item2["external_id"], "status": "absent", "detail": "not found"},
        ]
    )
    observed = _read(root, issued.state, readback)
    assert observed.reused is False
    assert observed.state.items[item1["external_id"]]["status"] == "active"
    assert observed.state.items[item2["external_id"]]["status"] == "absent"

    # Replaying the exact readback is idempotent even with the new head pinned.
    replay_rb = _read(root, observed.state, readback)
    assert replay_rb.reused is True
    assert replay_rb.history_digest == observed.history_digest

    # Active item can no longer be imported/retried.
    active_problem = _problem(
        lambda: _export(
            root,
            observed.state,
            [item1],
            batch="a" * 64,
            revision="c" * 64,
            recorded_at=T3,
        )
    )
    assert active_problem.code == "history_item_active"
    assert active_problem.exit_code == 5

    # Only missing item is retried with its original external id.
    retried = _export(
        root,
        observed.state,
        [item2],
        batch="a" * 64,
        revision="c" * 64,
        recorded_at=T3,
    )
    assert retried.state.items[item1["external_id"]]["status"] == "active"
    item2_state = retried.state.items[item2["external_id"]]
    assert item2_state["status"] == "issued"
    assert item2_state["retry_count"] == 1
    assert item2_state["anchor_record_id"] == "anchor-2"

    # Partial posting retry that includes the active item is rejected entirely.
    both_problem = _problem(
        lambda: _export(
            root,
            retried.state,
            [item1, item2],
            batch="1" * 64,
            revision="2" * 64,
            recorded_at=T4,
        )
    )
    assert both_problem.code in {"history_item_active", "history_retry_not_confirmed"}

    # The old absence cannot authorize another retry after T3.
    old_absent = _problem(
        lambda: _export(
            root,
            retried.state,
            [item2],
            batch="3" * 64,
            revision="4" * 64,
            recorded_at=T4,
        )
    )
    assert old_absent.code == "history_retry_not_confirmed"
    assert old_absent.exit_code == 6


def test_freeze_reasons_and_readback_quality(tmp_path: Path) -> None:
    def issued_one(sub: str) -> tuple[Path, Any, dict[str, Any], dict[str, Any]]:
        root = tmp_path / sub
        state = _init(root)
        tx = _tx(anchor=f"anchor-{sub}", record_ids=[f"rec-{sub}"])
        item = _item(tx, anchor=f"anchor-{sub}")
        issued = _export(root, state, [item])
        return root, issued.state, tx, item

    def retry(root: Path, state: Any, item: dict[str, Any], at: str = T4) -> Problem:
        return _problem(
            lambda: _export(
                root,
                state,
                [item],
                batch="9" * 64,
                revision="8" * 64,
                recorded_at=at,
            )
        )

    # stale absent readback: observed before the latest possible issue time
    root, state, tx, item = issued_one("stale")
    stale = _read(
        root,
        state,
        _readback(
            observed_at="2026-01-01T12:00:00+08:00",
            items=[{"external_id": item["external_id"], "status": "absent"}],
        ),
    )
    assert stale.state.items[item["external_id"]]["status"] == "frozen"
    frozen = stale.state.items[item["external_id"]]
    assert frozen["freeze_reason"] == "stale_readback"
    problem = retry(root, stale.state, item)
    assert problem.code == "history_item_frozen"
    assert problem.exit_code == 6
    assert problem.field == "stale_readback"

    # incomplete, empty scope and untrusted readbacks freeze rather than retry
    for sub, kwargs in [
        ("incomplete", {"complete": False}),
        ("scope", {"scope": "   "}),
        ("untrusted", {"trusted": False}),
    ]:
        root, state, tx, item = issued_one(sub)
        result = _read(
            root,
            state,
            _readback(
                items=[{"external_id": item["external_id"], "status": "absent"}],
                **kwargs,
            ),
        )
        state_item = result.state.items[item["external_id"]]
        assert state_item["status"] == "frozen"
        assert state_item["freeze_reason"] in {
            "incomplete_readback",
            "untrusted_readback",
        }
        assert retry(root, result.state, item).code == "history_item_frozen"

    # readback with expires_at expired before the retry time
    root, state, tx, item = issued_one("expired-later")
    result = _read(
        root,
        state,
        _readback(
            observed_at=T2,
            expires_at=T3,
            items=[{"external_id": item["external_id"], "status": "absent"}],
        ),
        recorded_at=T2,
    )
    assert result.state.items[item["external_id"]]["status"] == "absent"
    expired_problem = retry(root, result.state, item, at=T4)
    assert expired_problem.code == "history_item_frozen"
    assert expired_problem.field == "expired_readback"

    # readback already expired when recorded
    root, state, tx, item = issued_one("expired-at-record")
    result = _read(
        root,
        state,
        _readback(
            observed_at=T2,
            expires_at=T2,
            items=[{"external_id": item["external_id"], "status": "absent"}],
        ),
        recorded_at=T2,
    )
    assert result.state.items[item["external_id"]]["freeze_reason"] == "expired_readback"

    # conflict and soft_deleted are sticky freezes
    for status in ("conflict", "soft_deleted"):
        root, state, tx, item = issued_one(f"sticky-{status}")
        result = _read(
            root,
            state,
            _readback(
                observed_at=T2, items=[{"external_id": item["external_id"], "status": status}]
            ),
        )
        assert result.state.items[item["external_id"]]["freeze_reason"] == status
        later = _read(
            root,
            result.state,
            _readback(
                observed_at=T3,
                items=[
                    {
                        "external_id": item["external_id"],
                        "status": "active",
                        "observed": _observed(tx),
                    }
                ],
            ),
            recorded_at=T3,
        )
        assert later.state.items[item["external_id"]]["status"] == "frozen"
        assert later.state.items[item["external_id"]]["freeze_reason"] == status
        assert retry(root, later.state, item).code == "history_item_frozen"

    # unknown is frozen and can be cleared by a later complete trusted absent readback
    root, state, tx, item = issued_one("unknown")
    unknown = _read(
        root,
        state,
        _readback(
            observed_at=T2, items=[{"external_id": item["external_id"], "status": "unknown"}]
        ),
    )
    assert unknown.state.items[item["external_id"]]["freeze_reason"] == "unknown"
    cleared = _read(
        root,
        unknown.state,
        _readback(observed_at=T3, items=[{"external_id": item["external_id"], "status": "absent"}]),
        recorded_at=T3,
    )
    assert cleared.state.items[item["external_id"]]["status"] == "absent"
    retried = _export(
        root,
        cleared.state,
        [item],
        batch="9" * 64,
        revision="8" * 64,
        recorded_at=T4,
    )
    assert retried.state.items[item["external_id"]]["status"] == "issued"


def test_active_readback_mismatch_and_bad_readbacks(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx = _tx(anchor="anchor-a", record_ids=["rec-1"])
    item = _item(tx)
    issued = _export(root, state, [item])

    # Active readback with different business content freezes as conflict.
    wrong = dict(tx)
    wrong["amount"] = "99.99"
    mismatched = _read(
        root,
        issued.state,
        _readback(
            observed_at=T2,
            items=[
                {
                    "external_id": item["external_id"],
                    "status": "active",
                    "observed": _observed(wrong),
                }
            ],
        ),
    )
    frozen = mismatched.state.items[item["external_id"]]
    assert frozen["status"] == "frozen"
    assert frozen["freeze_reason"] == "conflict"

    # Active readback without observed data is also a conflict, never active.
    root2 = tmp_path / "history2"
    state2 = _init(root2)
    issued2 = _export(root2, state2, [item])
    missing = _read(
        root2,
        issued2.state,
        _readback(
            observed_at=T2,
            items=[{"external_id": item["external_id"], "status": "active"}],
        ),
    )
    assert missing.state.items[item["external_id"]]["freeze_reason"] == "conflict"

    # Active readback observed before issue is stale, not active.
    root3 = tmp_path / "history3"
    state3 = _init(root3)
    issued3 = _export(root3, state3, [item])
    stale_active = _read(
        root3,
        issued3.state,
        _readback(
            observed_at="2026-01-01T12:00:00+08:00",
            items=[
                {
                    "external_id": item["external_id"],
                    "status": "active",
                    "observed": _observed(tx),
                }
            ],
        ),
    )
    assert stale_active.state.items[item["external_id"]]["freeze_reason"] == "stale_readback"

    # Malformed and unknown readbacks are rejected.
    unknown_id = "t2f1_" + "a" * 64
    assert (
        _problem(
            lambda: _read(
                root3,
                stale_active.state,
                _readback(observed_at=T3, items=[{"external_id": unknown_id, "status": "absent"}]),
            )
        ).code
        == "history_unknown_external_id"
    )
    assert (
        _problem(
            lambda: _read(
                root3,
                stale_active.state,
                _readback(namespace="other-ledger", observed_at=T3, items=[]),
            )
        ).code
        == "history_namespace_mismatch"
    )
    assert (
        _problem(
            lambda: history.record_readback(
                root3,
                NS,
                {"schema": "bad"},
                expect_history=stale_active.state.history_digest,
            )
        ).code
        == "history_readback_invalid"
    )
    duplicate = _readback(
        observed_at=T3,
        items=[
            {"external_id": item["external_id"], "status": "absent"},
            {"external_id": item["external_id"], "status": "absent"},
        ],
    )
    assert (
        _problem(lambda: _read(root3, stale_active.state, duplicate)).code
        == "history_readback_invalid"
    )


def test_legacy_initialization_is_explicit_and_frozen(tmp_path: Path) -> None:
    root = tmp_path / "history"
    tx = _tx(anchor="anchor-legacy", record_ids=["rec-legacy"])
    item = _item(tx, anchor="anchor-legacy")
    receipts = [{"batch_id": "a" * 64, "revision_id": "b" * 64, "items": [item]}]

    empty_conflict = _problem(
        lambda: _init(tmp_path / "empty-with-receipts", mode="empty", receipts=receipts)
    )
    assert empty_conflict.code == "history_invalid"
    assert empty_conflict.exit_code == 5

    state = _init(root, mode="legacy", receipts=receipts)
    assert state.mode == "legacy"
    assert state.legacy is True
    legacy_item = state.items[item["external_id"]]
    assert legacy_item["status"] == "frozen"
    assert legacy_item["freeze_reason"] == "legacy_unverified"

    blocked = _problem(
        lambda: _export(
            root,
            state,
            [item],
            batch="c" * 64,
            revision="d" * 64,
            recorded_at=T2,
        )
    )
    assert blocked.code == "history_item_frozen"
    assert blocked.exit_code == 6
    assert blocked.field == "legacy_unverified"

    # Explicit legacy mode with no receipts is allowed as an explicit acknowledgement.
    root2 = tmp_path / "legacy-empty"
    state2 = _init(root2, mode="legacy", receipts=())
    assert state2.legacy is True
    assert state2.items == {}

    # A fresh trusted absent readback after adoption permits retrying the same id.
    readback = _readback(
        observed_at=T2,
        items=[{"external_id": item["external_id"], "status": "absent"}],
    )
    observed = _read(root, state, readback, recorded_at=T2)
    assert observed.state.items[item["external_id"]]["status"] == "absent"
    retried = _export(
        root,
        observed.state,
        [item],
        batch="c" * 64,
        revision="d" * 64,
        recorded_at=T3,
    )
    assert retried.state.items[item["external_id"]]["status"] == "issued"
    assert retried.state.items[item["external_id"]]["retry_count"] == 1


def test_preflight_reports_pending_and_hard_conflicts(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    tx = _tx(anchor="anchor-p", record_ids=["rec-p"])
    item = _item(tx, anchor="anchor-p")
    plan = {
        "event_id": "e1",
        "item_id": "i1",
        "external_id": item["external_id"],
        "anchor_record_id": "anchor-p",
        "record_ids": ["rec-p"],
        "transaction": tx,
    }
    none_result = history.preflight(None, ledger, [plan])
    assert none_result == {"e1": ["history_uninitialized"]}

    root = tmp_path / "history"
    state = _init(root)
    assert history.preflight(state, ledger, [plan]) == {}
    assert history.preflight(state.to_dict(), ledger, [plan]) == {}
    issued = _export(root, state, [item])
    assert history.preflight(issued.state, ledger, [plan]) == {"e1": ["history_issued"]}

    bad_ns = _problem(
        lambda: history.preflight(issued.state, {"ledger_namespace": "other-ledger"}, [plan])
    )
    assert bad_ns.code == "history_namespace_mismatch"
    assert bad_ns.exit_code == 5

    absent_readback = _read(
        root,
        issued.state,
        _readback(
            observed_at=T2,
            items=[{"external_id": item["external_id"], "status": "absent"}],
        ),
    )
    assert history.preflight(absent_readback.state, ledger, [plan]) == {}

    # Active item is a hard conflict.
    active_readback = _read(
        root,
        absent_readback.state,
        _readback(
            observed_at=T3,
            items=[
                {
                    "external_id": item["external_id"],
                    "status": "active",
                    "observed": _observed(tx),
                }
            ],
        ),
        recorded_at=T3,
    )
    active_problem = _problem(lambda: history.preflight(active_readback.state, ledger, [plan]))
    assert active_problem.code == "history_item_active"
    assert active_problem.exit_code == 5
    assert active_problem.ref == "e1"

    # Frozen unknown code maps to a fixed pending code on a fresh chain.
    root_unknown = tmp_path / "history-unknown"
    unknown_initial = _init(root_unknown)
    unknown_issued = _export(root_unknown, unknown_initial, [item])
    unknown_state = _read(
        root_unknown,
        unknown_issued.state,
        _readback(
            observed_at=T3,
            items=[{"external_id": item["external_id"], "status": "unknown"}],
        ),
        recorded_at=T3,
    )
    assert history.preflight(unknown_state.state, ledger, [plan]) == {"e1": ["history_unknown"]}

    # Different fingerprint on the same external id is a hard conflict.
    changed_plan = dict(plan)
    changed_tx = dict(tx)
    changed_tx["amount"] = "44.00"
    changed_plan["transaction"] = changed_tx
    conflict = _problem(lambda: history.preflight(absent_readback.state, ledger, [changed_plan]))
    assert conflict.code == "history_identity_conflict"
    assert conflict.exit_code == 5

    # Overlapping record_ids or prior anchor reuse is a hard conflict.
    overlap_tx = _tx(anchor="anchor-q", record_ids=["rec-p"])
    overlap_plan = dict(plan)
    overlap_plan.update(
        event_id="e2",
        external_id=overlap_tx["external_id"],
        anchor_record_id="anchor-q",
        record_ids=["rec-p"],
        transaction=overlap_tx,
    )
    overlap_problem = _problem(lambda: history.preflight(issued.state, ledger, [overlap_plan]))
    assert overlap_problem.code == "history_conflict"
    assert overlap_problem.ref == "e2"

    anchor_tx = _tx(anchor="anchor-p", item_id="ix", record_ids=["rec-new"])
    anchor_plan = dict(plan)
    anchor_plan.update(
        event_id="e3",
        item_id="ix",
        external_id=anchor_tx["external_id"],
        anchor_record_id="anchor-p",
        record_ids=["rec-new"],
        transaction=anchor_tx,
    )
    anchor_problem = _problem(lambda: history.preflight(issued.state, ledger, [anchor_plan]))
    assert anchor_problem.code == "history_conflict"


def test_preflight_shared_anchor_and_candidate_pending(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    root = tmp_path / "history"
    state = _init(root)

    tx1 = _tx(anchor="anchor-s", item_id="s1", record_ids=["rec-s1"])
    tx2 = _tx(anchor="anchor-s", item_id="s2", record_ids=["rec-s2"], amount="6.00")
    p1 = {
        "event_id": "e1",
        "item_id": "s1",
        "external_id": tx1["external_id"],
        "anchor_record_id": "anchor-s",
        "record_ids": ["rec-s1"],
        "transaction": tx1,
    }
    p2 = {
        "event_id": "e2",
        "item_id": "s2",
        "external_id": tx2["external_id"],
        "anchor_record_id": "anchor-s",
        "record_ids": ["rec-s2"],
        "transaction": tx2,
    }
    assert history.preflight(state, ledger, [p1, p2]) == {}

    # Same anchor with a plain t2f1 identity is invalid among planned items.
    plain = _tx(anchor="anchor-s", record_ids=["rec-plain"])
    p_plain = {
        "event_id": "e3",
        "item_id": "",
        "external_id": plain["external_id"],
        "anchor_record_id": "anchor-s",
        "record_ids": ["rec-plain"],
        "transaction": plain,
    }
    invalid = _problem(lambda: history.preflight(state, ledger, [p1, p_plain]))
    assert invalid.code == "history_identity_conflict"

    # Cross-original fuzzy candidates are deferred, not auto-deduped or passed.
    tx_a = _tx(anchor="anchor-ca", record_ids=["rec-ca"])
    tx_b = _tx(anchor="anchor-cb", record_ids=["rec-cb"])
    state_a = _export(root, state, [_item(tx_a, anchor="anchor-ca")]).state
    plan_b = {
        "event_id": "ecb",
        "item_id": "ib",
        "external_id": tx_b["external_id"],
        "anchor_record_id": "anchor-cb",
        "record_ids": ["rec-cb"],
        "transaction": tx_b,
    }
    assert history.preflight(state_a, ledger, [plan_b]) == {"ecb": ["history_overlap_candidate"]}

    # Independent candidate inside one export remains two items and is reported.
    root2 = tmp_path / "history2"
    state2 = _init(root2)
    both = _export(
        root2,
        state2,
        [_item(tx_a, anchor="anchor-ca"), _item(tx_b, anchor="anchor-cb")],
    )
    assert len(both.state.items) == 2
    assert len(both.candidates) == 1
    assert both.candidates[0]["requires_reconciliation"] is True
    assert len(history.overlap_candidates(both.state)) == 1


def test_tamper_index_rebuild_and_path_safety(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx = _tx(anchor="anchor-t", record_ids=["rec-t"])
    item = _item(tx, anchor="anchor-t")
    issued = _export(root, state, [item])
    digest_value = issued.history_digest
    ns_dir = root / "namespaces" / digest(["t2f-history-ns/1", NS])
    commit_dir = ns_dir / "commits" / digest_value
    manifest_path = commit_dir / "manifest.json"
    original = manifest_path.read_bytes()

    # Tampering a commit manifest is detected, never silently repaired.
    manifest_path.write_bytes(original.replace(b'"items"', b'"itemz"'))
    tampered = _problem(lambda: history.load_state(root, NS))
    assert tampered.code == "history_tampered"
    assert tampered.exit_code == 4
    manifest_path.write_bytes(original)

    # A corrupt or stale index is ignored; rebuild_index restores it.
    index_path = ns_dir / "index.json"
    index_path.write_text("not json", encoding="utf-8")
    loaded = history.load_state(root, NS)
    assert loaded.history_digest == digest_value
    rebuilt = history.rebuild_index(root, NS)
    assert rebuilt.history_digest == digest_value
    index_obj = json.loads(index_path.read_text(encoding="utf-8"))
    assert index_obj["history_digest"] == digest_value

    # Unexpected entries in the commits directory are rejected.
    extra = ns_dir / "commits" / "unexpected"
    extra.mkdir()
    assert _problem(lambda: history.load_state(root, NS)).code == "history_tampered"
    shutil.rmtree(extra)

    # Deleting a commit changes the head; pinned callers detect it.
    shutil.rmtree(commit_dir)
    assert (
        _problem(lambda: history.load_state(root, NS, expect_digest=digest_value)).code
        == "history_digest_mismatch"
    )
    shutil.rmtree(ns_dir / "commits" / state.history_digest)
    assert _problem(lambda: history.load_state(root, NS)).code == "history_tampered"

    # Namespace path components are hashed; traversal attempts stay inside root.
    traversal_root = tmp_path / "traversal"
    outside = tmp_path / "escaped"
    traversal_ns = "../../escaped"
    traversal_state = _init(traversal_root, ns=traversal_ns)
    assert traversal_state.ledger_namespace == traversal_ns
    assert not outside.exists()
    children = list((traversal_root / "namespaces").iterdir())
    assert len(children) == 1
    assert len(children[0].name) == 64
    assert (
        _problem(
            lambda: history.initialize(tmp_path / "bad", "  spaced", mode="empty", recorded_at=T0)
        ).code
        == "history_invalid"
    )

    # Reject path-like export artifact names and symlinked roots.
    assert (
        _problem(
            lambda: history.record_export(
                tmp_path / "h-export",
                NS,
                expect_history=_init(tmp_path / "h-export").history_digest,
                batch_id="a" * 64,
                revision_id="b" * 64,
                items=[item],
                recorded_at=T1,
                export_files={"../escape": b"x"},
            )
        ).code
        == "history_invalid"
    )

    file_root = tmp_path / "plain-file"
    file_root.write_text("x", encoding="utf-8")
    assert _problem(lambda: history.load_state(file_root, NS)).code == "unsafe_path"
    try:
        os.symlink(tmp_path / "real-dir", tmp_path / "linked-root", target_is_directory=True)
    except OSError, NotImplementedError:
        pass
    else:
        (tmp_path / "real-dir").mkdir(exist_ok=True)
        linked = _problem(lambda: history.load_state(tmp_path / "linked-root", NS))
        assert linked.code == "unsafe_path"


def test_crash_recovery_replays_existing_commit_before_export(tmp_path: Path) -> None:
    root = tmp_path / "history"
    state = _init(root)
    tx = _tx(anchor="anchor-crash", record_ids=["rec-crash"])
    item = _item(tx, anchor="anchor-crash")
    files = {"transactions.csv": b"csv", "import.json": b"json", "reconcile.jsonl": b"r"}

    # Simulate a crash after the history commit became durable but before the
    # caller published its export directory: retry with the old baseline must
    # reuse the same commit instead of appending a second one.
    first = history.record_export(
        root,
        NS,
        expect_history=state.history_digest,
        batch_id="a" * 64,
        revision_id="b" * 64,
        items=[item],
        recorded_at=T1,
        export_files=files,
    )
    crash_retry = history.record_export(
        root,
        NS,
        expect_history=state.history_digest,
        batch_id="a" * 64,
        revision_id="b" * 64,
        items=[item],
        recorded_at=T2,
        export_files=files,
    )
    assert crash_retry.reused is True
    assert crash_retry.history_digest == first.history_digest
    assert history.load_state(root, NS).commit_count == 2

    # Lost response after success: retry pinned to the new head also reuses.
    response_retry = history.record_export(
        root,
        NS,
        expect_history=first.history_digest,
        batch_id="a" * 64,
        revision_id="b" * 64,
        items=[item],
        recorded_at=T3,
        export_files=files,
    )
    assert response_retry.reused is True
    assert response_retry.history_digest == first.history_digest

    # Readback replay is also idempotent and pinned to either parent or commit.
    rb = _readback(
        observed_at=T2,
        items=[{"external_id": item["external_id"], "status": "absent"}],
    )
    read1 = _read(root, first.state, rb, recorded_at=T2)
    read2 = _read(root, read1.state, rb, recorded_at=T3)
    assert read2.reused is True
    assert read2.history_digest == read1.history_digest
    read3 = _read(root, first.state, rb, recorded_at=T3)
    assert read3.reused is True
    assert read3.history_digest == read1.history_digest
    assert history.load_state(root, NS).commit_count == 3

    wrong_pin = _problem(
        lambda: history.record_readback(
            root,
            NS,
            _readback(
                observed_at=T3,
                items=[{"external_id": item["external_id"], "status": "absent"}],
            ),
            expect_history=state.history_digest,
            recorded_at=T3,
        )
    )
    assert wrong_pin.code == "history_baseline_mismatch"


def test_load_state_at_supports_pinned_replay_and_part_identity(tmp_path: Path) -> None:
    root = tmp_path / "history"
    genesis = _init(root)
    tx = _tx(anchor="anchor-at", record_ids=["rec-at"])
    item = _item(tx, anchor="anchor-at")
    issued = _export(root, genesis, [item])
    readback = _readback(
        observed_at=T2,
        items=[{"external_id": item["external_id"], "status": "absent"}],
    )
    observed = _read(root, issued.state, readback, recorded_at=T2)

    at_genesis = history.load_state_at(root, NS, genesis.history_digest)
    assert at_genesis.history_digest == genesis.history_digest
    assert at_genesis.items == {}
    at_issue = history.load_state_at(root, NS, issued.history_digest)
    assert at_issue.history_digest == issued.history_digest
    assert at_issue.items[item["external_id"]]["status"] == "issued"
    at_readback = history.load_state_at(root, NS, observed.history_digest)
    assert at_readback.items[item["external_id"]]["status"] == "absent"
    assert (
        history.load_state(root, NS, expect_digest=observed.history_digest).history_digest
        == observed.history_digest
    )

    unknown = _problem(lambda: history.load_state_at(root, NS, "f" * 64))
    assert unknown.code == "history_digest_mismatch"
    assert unknown.exit_code == 4

    # A pinned replay can recompute the old plan against the old state, then
    # record_export accepts the original parent baseline and reuses the commit.
    replay = history.record_export(
        root,
        NS,
        expect_history=genesis.history_digest,
        batch_id="b" * 64,
        revision_id="d" * 64,
        items=[item],
        recorded_at=T4,
        export_files={
            "transactions.csv": b"csv",
            "import.json": b"json",
            "reconcile.jsonl": b"r",
        },
    )
    assert replay.reused is True
    assert replay.history_digest == issued.history_digest
    assert replay.state.history_digest == observed.history_digest

    # t2f2 identities with a movement part verify when part is supplied.
    part_id = history.identity_external_id(NS, "anchor-part", "i1", "fee")
    part_tx = _tx(
        anchor="anchor-part",
        item_id="i1",
        part="fee",
        external_id=part_id,
        record_ids=["rec-part"],
    )
    part_item = _item(part_tx, anchor="anchor-part", item_id="i1", part="fee")
    assert part_item["external_id"] == part_id
    approximate_id = history.identity_external_id(NS, "anchor-part", "i1", "other")
    bad_part_tx = _tx(
        anchor="anchor-part",
        item_id="i1",
        part="fee",
        external_id=approximate_id,
        record_ids=["rec-part"],
    )
    bad_part_item = _item(bad_part_tx, anchor="anchor-part", item_id="i1", part="fee")
    part_root = tmp_path / "history-part"
    part_state = _init(part_root)
    bad_part = _problem(
        lambda: history.record_export(
            part_root,
            NS,
            expect_history=part_state.history_digest,
            batch_id="a" * 64,
            revision_id="b" * 64,
            items=[bad_part_item],
            recorded_at=T1,
        )
    )
    assert bad_part.code == "history_identity_invalid"
    part_issued = _export(part_root, part_state, [part_item])
    assert part_issued.state.items[part_id]["status"] == "issued"


def test_multi_output_parts_share_evidence_records_within_item_group(
    tmp_path: Path,
) -> None:
    root = tmp_path / "history-multi"
    state = _init(root)
    anchor = "anchor-withdrawal"
    records = ["rec-w1", "rec-w2"]
    main_id = history.identity_external_id(NS, anchor, "item-w", "main")
    fee_id = history.identity_external_id(NS, anchor, "item-w", "fee")
    main_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="main",
        external_id=main_id,
        record_ids=records,
        amount="30.00",
        description="Withdrawal main",
    )
    fee_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="fee",
        external_id=fee_id,
        record_ids=records,
        amount="2.00",
        description="Withdrawal fee",
    )
    main_item = _item(main_tx, anchor=anchor, item_id="item-w", part="main")
    fee_item = _item(fee_tx, anchor=anchor, item_id="item-w", part="fee")

    # Preflight permits the two parts of the same event item sharing evidence.
    planned_new = [
        {
            "event_id": "event-w",
            "item_id": "item-w",
            "part": "main",
            "external_id": main_id,
            "anchor_record_id": anchor,
            "record_ids": records,
            "transaction": main_tx,
        },
        {
            "event_id": "event-w",
            "item_id": "item-w",
            "part": "fee",
            "external_id": fee_id,
            "anchor_record_id": anchor,
            "record_ids": records,
            "transaction": fee_tx,
        },
    ]
    ledger = {"ledger_namespace": NS}
    assert history.preflight(state, ledger, planned_new) == {}

    issued = _export(root, state, [main_item, fee_item])
    assert set(issued.state.items) == {main_id, fee_id}
    assert issued.state.items[main_id]["record_ids"] == sorted(records)
    assert issued.state.items[fee_id]["record_ids"] == sorted(records)

    # A different event item overlapping the evidence or anchor remains a conflict.
    other_tx = _tx(
        decision_id="event-other",
        anchor=anchor,
        item_id="item-other",
        part="main",
        external_id=history.identity_external_id(NS, anchor, "item-other", "main"),
        record_ids=records,
        amount="3.00",
    )
    other_plan = {
        "event_id": "event-other",
        "item_id": "item-other",
        "part": "main",
        "external_id": other_tx["external_id"],
        "anchor_record_id": anchor,
        "record_ids": records,
        "transaction": other_tx,
    }
    assert _problem(lambda: history.preflight(issued.state, ledger, [other_plan])).code == (
        "history_conflict"
    )

    # Partial posting: one part active, the other absent; missing part can retry
    # while the shared-evidence active part stays untouched.
    readback = _readback(
        observed_at=T2,
        items=[
            {
                "external_id": main_id,
                "status": "active",
                "observed": _observed(main_tx),
            },
            {"external_id": fee_id, "status": "absent"},
        ],
    )
    observed = _read(root, issued.state, readback, recorded_at=T2)
    assert observed.state.items[main_id]["status"] == "active"
    assert observed.state.items[fee_id]["status"] == "absent"
    retried = _export(
        root,
        observed.state,
        [fee_item],
        batch="9" * 64,
        revision="8" * 64,
        recorded_at=T3,
    )
    assert retried.state.items[main_id]["status"] == "active"
    assert retried.state.items[fee_id]["status"] == "issued"
    assert retried.state.items[fee_id]["retry_count"] == 1


def test_preflight_plan_excludes_active_output_only_with_retryable_sibling(
    tmp_path: Path,
) -> None:
    root = tmp_path / "history-plan-exclusion"
    state = _init(root)
    anchor = "anchor-plan-w"
    records = ["rec-pw1", "rec-pw2"]
    main_id = history.identity_external_id(NS, anchor, "item-w", "main")
    fee_id = history.identity_external_id(NS, anchor, "item-w", "fee")
    main_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="main",
        external_id=main_id,
        record_ids=records,
        amount="30.00",
        description="Main",
    )
    fee_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="fee",
        external_id=fee_id,
        record_ids=records,
        amount="2.00",
        description="Fee",
    )
    issued = _export(
        root,
        state,
        [
            _item(main_tx, anchor=anchor, item_id="item-w", part="main"),
            _item(fee_tx, anchor=anchor, item_id="item-w", part="fee"),
        ],
    )
    observed = _read(
        root,
        issued.state,
        _readback(
            observed_at=T2,
            items=[
                {
                    "external_id": main_id,
                    "status": "active",
                    "observed": _observed(main_tx),
                },
                {"external_id": fee_id, "status": "absent"},
            ],
        ),
        recorded_at=T2,
    )
    ledger = {"ledger_namespace": NS}
    planned = [
        {
            "event_id": "event-w",
            "item_id": "item-w",
            "part": "main",
            "external_id": main_id,
            "anchor_record_id": anchor,
            "record_ids": records,
            "transaction": main_tx,
        },
        {
            "event_id": "event-w",
            "item_id": "item-w",
            "part": "fee",
            "external_id": fee_id,
            "anchor_record_id": anchor,
            "record_ids": records,
            "transaction": fee_tx,
        },
    ]
    # Old strict preflight still reports active as a hard error.
    strict = _problem(lambda: history.preflight(observed.state, ledger, planned))
    assert strict.code == "history_item_active"

    screened = history.preflight_plan(observed.state, ledger, planned)
    assert screened == {
        "pending": {},
        "exclude_external_ids": [main_id],
        "excluded": {
            main_id: {
                "event_id": "event-w",
                "item_id": "item-w",
                "part": "main",
                "status": "active_read_only",
            }
        },
    }

    # An active output without a retryable/new sibling remains a hard conflict.
    only_active = [planned[0]]
    standalone = _problem(lambda: history.preflight_plan(observed.state, ledger, only_active))
    assert standalone.code == "history_item_active"
    assert standalone.exit_code == 5

    # An active output with a non-retryable frozen sibling stays hard.
    unknown_state = _read(
        root,
        observed.state,
        _readback(
            observed_at=T3,
            items=[{"external_id": fee_id, "status": "unknown"}],
        ),
        recorded_at=T3,
    )
    frozen_screen = _problem(lambda: history.preflight_plan(unknown_state.state, ledger, planned))
    assert frozen_screen.code == "history_item_active"
    assert frozen_screen.exit_code == 5


def _issued_item(
    root: Path, sub: str, *, anchor: str = "anchor-mono", records: list[str] | None = None
) -> tuple[history.CommitResult, dict[str, Any], dict[str, Any]]:
    state = _init(root, ns=NS)
    tx = _tx(anchor=anchor, record_ids=records or [f"rec-{sub}"])
    item = _item(tx, anchor=anchor)
    return _export(root, state, [item]), tx, item


def test_readback_monotonic_reverse_incomplete_and_same_time_conflict(
    tmp_path: Path,
) -> None:
    # T1 issued -> T3 unknown frozen -> older T2 complete trusted absent must
    # not thaw or enable retry.
    root = tmp_path / "reverse"
    issued, _tx_value, item = _issued_item(root, "reverse")
    external_id = item["external_id"]
    unknown_at_t3 = _readback(
        observed_at=T3,
        items=[{"external_id": external_id, "status": "unknown"}],
    )
    unknown = _read(root, issued.state, unknown_at_t3, recorded_at=T3)
    assert unknown.state.items[external_id]["status"] == "frozen"
    assert unknown.state.items[external_id]["freeze_reason"] == "unknown"
    assert unknown.state.items[external_id]["last_observed_at"] == T3

    older_absent_at_t2 = _readback(
        observed_at=T2,
        items=[{"external_id": external_id, "status": "absent"}],
    )
    older = _read(root, unknown.state, older_absent_at_t2, recorded_at=T4)
    assert older.state.items[external_id]["status"] == "frozen"
    assert older.state.items[external_id]["freeze_reason"] == "unknown"
    assert older.state.items[external_id]["last_observed_at"] == T3
    blocked = _problem(
        lambda: _export(
            root,
            older.state,
            [item],
            batch="1" * 64,
            revision="2" * 64,
            recorded_at=T4,
        )
    )
    assert blocked.code == "history_item_frozen"
    assert blocked.field == "unknown"

    # Exact replay of the newer unknown readback remains idempotent even after
    # the ignored older commit advanced the chain head.
    replay = _read(root, older.state, unknown_at_t3, recorded_at=T3)
    assert replay.reused is True
    assert replay.history_digest == unknown.history_digest
    assert replay.state.items[external_id]["freeze_reason"] == "unknown"

    # Incomplete newer readback freezes; an older complete trusted absent
    # readback cannot clear the freeze.
    root_inc = tmp_path / "incomplete-old"
    issued_inc, _tx_inc, item_inc = _issued_item(root_inc, "incomplete")
    ext_inc = item_inc["external_id"]
    incomplete = _read(
        root_inc,
        issued_inc.state,
        _readback(
            observed_at=T3,
            complete=False,
            items=[{"external_id": ext_inc, "status": "absent"}],
        ),
        recorded_at=T3,
    )
    assert incomplete.state.items[ext_inc]["freeze_reason"] == "incomplete_readback"
    assert incomplete.state.items[ext_inc]["last_observed_at"] == T3
    old_complete = _read(
        root_inc,
        incomplete.state,
        _readback(
            observed_at=T2,
            complete=True,
            trusted=True,
            items=[{"external_id": ext_inc, "status": "absent"}],
        ),
        recorded_at=T4,
    )
    assert old_complete.state.items[ext_inc]["status"] == "frozen"
    assert old_complete.state.items[ext_inc]["freeze_reason"] == "incomplete_readback"
    assert old_complete.state.items[ext_inc]["last_observed_at"] == T3

    # Same observed_at with conflicting status freezes as conflict.
    root_same = tmp_path / "same-time"
    issued_same, tx_same, item_same = _issued_item(root_same, "same")
    ext_same = item_same["external_id"]
    absent_t2 = _read(
        root_same,
        issued_same.state,
        _readback(
            observed_at=T2,
            items=[{"external_id": ext_same, "status": "absent"}],
        ),
        recorded_at=T2,
    )
    assert absent_t2.state.items[ext_same]["status"] == "absent"
    conflict_t2 = _read(
        root_same,
        absent_t2.state,
        _readback(
            observed_at=T2,
            items=[
                {
                    "external_id": ext_same,
                    "status": "active",
                    "observed": _observed(tx_same),
                }
            ],
        ),
        recorded_at=T2,
    )
    assert conflict_t2.state.items[ext_same]["status"] == "frozen"
    assert conflict_t2.state.items[ext_same]["freeze_reason"] == "conflict"
    assert conflict_t2.state.items[ext_same]["last_observed_at"] == T2


def test_readback_future_timestamp_rejected_and_per_item_monotonic(
    tmp_path: Path,
) -> None:
    root = tmp_path / "future"
    issued, _tx_value, item = _issued_item(root, "future")
    external_id = item["external_id"]
    future = _readback(
        observed_at=T4,
        items=[{"external_id": external_id, "status": "absent"}],
    )
    problem = _problem(lambda: _read(root, issued.state, future, recorded_at=T3))
    assert problem.code == "history_readback_invalid"
    assert problem.exit_code == 5
    assert problem.field == "observed_at"
    current = history.load_state(root, NS)
    assert current.items[external_id]["status"] == "issued"
    assert current.items[external_id]["last_observed_at"] == ""

    # Per-item monotonic update: a readback can update item B while an older
    # observation for item A is ignored.
    root2 = tmp_path / "per-item"
    state = _init(root2)
    tx_a = _tx(anchor="anchor-a", record_ids=["rec-a"])
    tx_b = _tx(anchor="anchor-b", record_ids=["rec-b"], amount="9.00")
    item_a = _item(tx_a, anchor="anchor-a")
    item_b = _item(tx_b, anchor="anchor-b")
    exported = _export(root2, state, [item_a, item_b])
    at_t3 = _read(
        root2,
        exported.state,
        _readback(
            observed_at=T3,
            items=[
                {"external_id": item_a["external_id"], "status": "unknown"},
                {"external_id": item_b["external_id"], "status": "absent"},
            ],
        ),
        recorded_at=T3,
    )
    at_t2 = _read(
        root2,
        at_t3.state,
        _readback(
            observed_at=T2,
            items=[
                {"external_id": item_a["external_id"], "status": "absent"},
                {
                    "external_id": item_b["external_id"],
                    "status": "active",
                    "observed": _observed(tx_b),
                },
            ],
        ),
        recorded_at=T4,
    )
    assert at_t2.state.items[item_a["external_id"]]["freeze_reason"] == "unknown"
    assert at_t2.state.items[item_b["external_id"]]["status"] == "absent"
    assert at_t2.state.items[item_a["external_id"]]["last_observed_at"] == T3
    assert at_t2.state.items[item_b["external_id"]]["last_observed_at"] == T3


def test_source_evidence_candidate_key_survives_account_mapping_change(
    tmp_path: Path,
) -> None:
    row = {
        "source": "alipay",
        "occurred_at": "2026-10-04T10:00:00",
        "direction": "out",
        "amount": "30.50",
        "currency": "CNY",
        "account_raw": "6222****0001",
        "counterparty_raw": "Example Shop",
        "item_raw": "Example item",
    }
    evidence_key = history.evidence_candidate_fingerprint(row)
    assert evidence_key is not None
    assert history.evidence_candidate_fingerprint(dict(row)) == evidence_key
    assert (
        history.evidence_candidate_fingerprint(
            {**row, "actual_amount": "30.50", "actual_currency": "CNY", "amount": "999.00"}
        )
        == evidence_key
    )
    assert history.evidence_candidate_fingerprint({**row, "amount": "99.00"}) != evidence_key
    assert history.evidence_candidate_fingerprint({**row, "currency": ""}) is None
    assert history.evidence_candidate_fingerprints([row, dict(row)]) == [evidence_key]

    root = tmp_path / "evidence-key"
    state = _init(root)
    tx_old = _tx(
        anchor="anchor-old",
        record_ids=["rec-old"],
        amount="30.50",
        date="2026-10-04 10:00:00",
    )
    item_old = history.make_issue_item(
        tx_old,
        anchor_record_id="anchor-old",
        evidence_fingerprints=[evidence_key],
    )
    assert item_old["evidence_fingerprints"] == [evidence_key]
    old = _export(root, state, [item_old])

    # Different original with changed account mapping but same source evidence.
    tx_new = _tx(
        anchor="anchor-new",
        record_ids=["rec-new"],
        amount="30.50",
        date="2026-10-04 10:00:00",
        source={"id": "102"},
        destination={"id": "202"},
    )
    plan_new = {
        "event_id": "e-new",
        "item_id": "i-new",
        "external_id": tx_new["external_id"],
        "anchor_record_id": "anchor-new",
        "record_ids": ["rec-new"],
        "transaction": tx_new,
        "evidence_fingerprints": [evidence_key],
    }
    ledger = {"ledger_namespace": NS}
    assert history.preflight_plan(old.state, ledger, [plan_new])["pending"] == {
        "e-new": ["history_overlap_candidate"]
    }
    plan_from_rows = dict(plan_new)
    plan_from_rows.pop("evidence_fingerprints")
    plan_from_rows["source_evidence"] = [row]
    assert history.preflight_plan(old.state, ledger, [plan_from_rows])["pending"] == {
        "e-new": ["history_overlap_candidate"]
    }

    # Without source evidence keys, a weak day/amount/type match is suspended
    # conservatively, never auto-merged.
    plan_weak = dict(plan_new)
    plan_weak.pop("evidence_fingerprints")
    assert history.preflight_plan(old.state, ledger, [plan_weak])["pending"] == {
        "e-new": ["history_overlap_candidate"]
    }

    # Both sides carrying different reliable source keys and different mapped
    # transaction keys prove they are distinct candidates.
    tx_distinct = _tx(
        anchor="anchor-distinct",
        record_ids=["rec-distinct"],
        amount="30.50",
        date="2026-10-04 10:00:00",
        source={"id": "103"},
        destination={"id": "203"},
    )
    other_key = history.evidence_candidate_fingerprint({**row, "account_raw": "other-account"})
    assert other_key is not None and other_key != evidence_key
    plan_distinct = {
        "event_id": "e-distinct",
        "item_id": "i-distinct",
        "external_id": tx_distinct["external_id"],
        "anchor_record_id": "anchor-distinct",
        "record_ids": ["rec-distinct"],
        "transaction": tx_distinct,
        "evidence_fingerprints": [other_key],
    }
    assert history.preflight_plan(old.state, ledger, [plan_distinct])["pending"] == {}

    # Two weak-only items remain separate identities and are reported as
    # unproven candidates, never deduplicated.
    root_two = tmp_path / "weak-two"
    state_two = _init(root_two)
    item_a = _item(tx_old, anchor="anchor-old")
    item_b = _item(tx_new, anchor="anchor-new")
    both = _export(root_two, state_two, [item_a, item_b])
    assert len(both.state.items) == 2
    assert any(
        candidate.get("basis") == "weak_unproven" and candidate.get("unproven") is True
        for candidate in both.candidates
    )


def test_evidence_only_and_zero_output_historical_preflight(tmp_path: Path) -> None:
    root = tmp_path / "zero-output"
    state = _init(root)
    tx = _tx(anchor="anchor-z", record_ids=["rec-z"])
    item = _item(tx, anchor="anchor-z")
    issued = _export(root, state, [item])
    unknown_state = _read(
        root,
        issued.state,
        _readback(
            observed_at=T2,
            items=[{"external_id": item["external_id"], "status": "unknown"}],
        ),
        recorded_at=T2,
    )
    active_root = tmp_path / "zero-output-active"
    active_issued, _active_tx, active_item = _issued_item(
        active_root, "z-active", anchor="anchor-z", records=["rec-z"]
    )
    active_state = _read(
        active_root,
        active_issued.state,
        _readback(
            observed_at=T2,
            items=[
                {
                    "external_id": active_item["external_id"],
                    "status": "active",
                    "observed": _observed(_active_tx),
                }
            ],
        ),
        recorded_at=T2,
    )
    ledger = {"ledger_namespace": NS}

    # Active, issued and frozen history owners all block zero-output evidence.
    for current_state in (issued.state, unknown_state.state, active_state.state):
        conflict = _problem(
            lambda current_state=current_state: history.preflight_plan(
                current_state,
                ledger,
                [
                    {
                        "evidence_only": True,
                        "event_id": "d-write",
                        "record_ids": ["rec-z"],
                    }
                ],
            )
        )
        assert conflict.code == "history_conflict"
        assert conflict.exit_code == 5
        assert conflict.ref == "d-write"
        assert conflict.field == "record_ids"

    # Normal existing kind is skipped and never affected.
    existing_only = history.preflight_plan(
        active_state.state,
        ledger,
        [
            {
                "evidence_only": True,
                "event_id": "d-existing",
                "kind": "existing",
                "record_ids": ["rec-z"],
            }
        ],
    )
    assert existing_only == {
        "pending": {},
        "exclude_external_ids": [],
        "excluded": {},
    }
    assert history.preflight_plan(active_state.state, ledger, []) == {
        "pending": {},
        "exclude_external_ids": [],
        "excluded": {},
    }

    # Synthetic zero-output new-like entries: same anchor hits active history,
    # same record under another anchor hits record ownership.
    synthetic_same_anchor = {
        "event_id": "d-synth",
        "item_id": "i-synth",
        "external_id": item["external_id"],
        "anchor_record_id": "anchor-z",
        "record_ids": ["rec-other"],
        "transaction": _tx(anchor="anchor-z", record_ids=["rec-other"]),
    }
    active_problem = _problem(
        lambda: history.preflight_plan(active_state.state, ledger, [synthetic_same_anchor])
    )
    assert active_problem.code == "history_item_active"
    issued_problem_state = history.preflight_plan(issued.state, ledger, [synthetic_same_anchor])
    assert issued_problem_state["pending"] == {"d-synth": ["history_issued"]}
    frozen_problem_state = history.preflight_plan(
        unknown_state.state, ledger, [synthetic_same_anchor]
    )
    assert frozen_problem_state["pending"] == {"d-synth": ["history_unknown"]}

    synthetic_same_record = {
        "event_id": "d-synth2",
        "item_id": "i-synth2",
        "external_id": history.identity_external_id(NS, "anchor-z2"),
        "anchor_record_id": "anchor-z2",
        "record_ids": ["rec-z"],
        "transaction": _tx(anchor="anchor-z2", record_ids=["rec-z"]),
    }
    record_problem = _problem(
        lambda: history.preflight_plan(active_state.state, ledger, [synthetic_same_record])
    )
    assert record_problem.code == "history_conflict"
    assert record_problem.field == "record_ids"

    # check_evidence helper: owned record conflicts, unowned is clean, missing
    # history reports pending.
    evidence_possible = _problem(
        lambda: history.check_evidence(active_state.state, ledger, {"d-write": ["rec-z"]})
    )
    assert evidence_possible.code == "history_conflict"
    assert history.check_evidence(active_state.state, ledger, {"d-ok": ["rec-clean"]}) == {}
    assert history.check_evidence(None, ledger, {"d-write": ["rec-z"]}) == {
        "d-write": ["history_uninitialized"]
    }
    assert history.preflight_plan(
        None,
        ledger,
        [
            {
                "evidence_only": True,
                "event_id": "d-write",
                "record_ids": ["rec-z"],
            }
        ],
    ) == {
        "pending": {"d-write": ["history_uninitialized"]},
        "exclude_external_ids": [],
        "excluded": {},
    }


# ---------------------------------------------------------------------------
# 0.2.1 hardening: batch pair separation, equivalent_set, reconciliation_only
# ---------------------------------------------------------------------------

_ORDER_A = "order_" + "1" * 64
_ORDER_B = "order_" + "2" * 64
_ORDER_C = "order_" + "3" * 64
_FP_A = "a" * 64
_FP_B = "b" * 64


def _planned(
    event_id: str,
    anchor: str,
    tx: dict[str, Any],
    *,
    record_ids: list[str] | None = None,
    item_id: str = "",
    part: str = "",
    evidence_fingerprints: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "item_id": item_id,
        "part": part,
        "external_id": tx["external_id"],
        "anchor_record_id": anchor,
        "record_ids": record_ids or [f"rec-{anchor}"],
        "evidence_fingerprints": evidence_fingerprints or [],
        "transaction": tx,
    }


def _equiv_inputs() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    anchor = "anchor-eq"
    item_id = "item-eq"
    event_id = "event-eq"
    records = ["rec-bank", "rec-order-1", "rec-order-2"]
    tx_a = _tx(
        decision_id=event_id,
        anchor=anchor,
        item_id=item_id,
        part=_ORDER_A,
        record_ids=records,
        amount="10.00",
        description="Equivalent order A",
    )
    tx_b = _tx(
        decision_id=event_id,
        anchor=anchor,
        item_id=item_id,
        part=_ORDER_B,
        record_ids=records,
        amount="20.00",
        description="Equivalent order B",
    )
    item_a = _item(
        tx_a, anchor=anchor, item_id=item_id, part=_ORDER_A, evidence_fingerprints=[_FP_A]
    )
    item_b = _item(
        tx_b, anchor=anchor, item_id=item_id, part=_ORDER_B, evidence_fingerprints=[_FP_A]
    )
    plan_a = _planned(
        event_id,
        anchor,
        tx_a,
        record_ids=records,
        item_id=item_id,
        part=_ORDER_A,
        evidence_fingerprints=[_FP_A],
    )
    plan_b = _planned(
        event_id,
        anchor,
        tx_b,
        record_ids=records,
        item_id=item_id,
        part=_ORDER_B,
        evidence_fingerprints=[_FP_A],
    )
    return item_a, item_b, plan_a, plan_b


def test_021_preflight_batch_pairs_and_legacy_candidates(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    state = _init(tmp_path / "empty")
    tx_a = _tx(anchor="anchor-ca", record_ids=["rec-ca"], decision_id="e-same")
    tx_b = _tx(anchor="anchor-cb", record_ids=["rec-cb"], decision_id="e-same")
    plan_a = _planned("e-same", "anchor-ca", tx_a, record_ids=["rec-ca"])
    plan_b = _planned("e-same", "anchor-cb", tx_b, record_ids=["rec-cb"])
    pair = sorted([tx_a["external_id"], tx_b["external_id"]])

    result = history.preflight_plan(state, ledger, [plan_a, plan_b])
    assert result == {
        "pending": {},
        "exclude_external_ids": [],
        "excluded": {},
        "batch_pairs": [pair],
    }
    # Direct codes-only API keeps blocking, with the planning candidate code.
    assert history.preflight(state, ledger, [plan_a, plan_b]) == {
        "e-same": ["strong_overlap_candidate"]
    }
    # Legacy replay restores old classification and emits no batch_pairs key.
    legacy = history.preflight_plan(state, ledger, [plan_a, plan_b], _legacy_candidates=True)
    assert legacy["pending"] == {"e-same": ["history_overlap_candidate"]}
    assert "batch_pairs" not in legacy

    # One side with real history keeps original historical protection.
    issued = _export(tmp_path / "empty", state, [_item(tx_a, anchor="anchor-ca")])
    result_hist = history.preflight_plan(issued.state, ledger, [plan_b])
    assert result_hist["pending"] == {"e-same": ["history_overlap_candidate"]}
    assert "batch_pairs" not in result_hist

    # Retry plus new candidate: retry makes the pair historical, not pure batch.
    root = tmp_path / "retry"
    state_r = _init(root)
    tx_r = _tx(anchor="anchor-ra", record_ids=["rec-ra"], decision_id="e-retry")
    item_r = _item(tx_r, anchor="anchor-ra")
    issued_r = _export(root, state_r, [item_r])
    absent_r = _read(
        root,
        issued_r.state,
        _readback(
            observed_at=T2, items=[{"external_id": item_r["external_id"], "status": "absent"}]
        ),
        recorded_at=T2,
    )
    tx_new = _tx(anchor="anchor-rb", record_ids=["rec-rb"], decision_id="e-new")
    result_retry = history.preflight_plan(
        absent_r.state,
        ledger,
        [
            _planned("e-retry", "anchor-ra", tx_r, record_ids=["rec-ra"]),
            _planned("e-new", "anchor-rb", tx_new, record_ids=["rec-rb"]),
        ],
    )
    assert result_retry["pending"] == {
        "e-new": ["history_overlap_candidate"],
        "e-retry": ["history_overlap_candidate"],
    }
    assert "batch_pairs" not in result_retry


def test_021_equivalent_set_immutability_and_partial_retry(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    item_a, item_b, plan_a, plan_b = _equiv_inputs()
    tx_a = _tx(
        decision_id="event-eq",
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_A,
        external_id=item_a["external_id"],
        record_ids=["rec-bank", "rec-order-1", "rec-order-2"],
        amount="10.00",
        description="Equivalent order A",
    )
    root = tmp_path / "eq"
    state = _init(root)
    assert history.preflight_plan(state, ledger, [plan_a, plan_b]) == {
        "pending": {},
        "exclude_external_ids": [],
        "excluded": {},
    }
    issued = _export(root, state, [item_a, item_b])
    assert issued.state.items[item_a["external_id"]]["part"] == _ORDER_A
    assert issued.state.items[item_b["external_id"]]["part"] == _ORDER_B

    # Partial posting: A active, B absent. Complete group must be planned
    # (including active); only a trusted absent sibling may retry.
    observed = _read(
        root,
        issued.state,
        _readback(
            observed_at=T2,
            items=[
                {
                    "external_id": item_a["external_id"],
                    "status": "active",
                    "observed": _observed(tx_a),
                },
                {"external_id": item_b["external_id"], "status": "absent"},
            ],
        ),
        recorded_at=T2,
    )
    assert history.preflight_plan(observed.state, ledger, [plan_a, plan_b]) == {
        "pending": {},
        "exclude_external_ids": [item_a["external_id"]],
        "excluded": {
            item_a["external_id"]: {
                "event_id": "event-eq",
                "item_id": "item-eq",
                "part": _ORDER_A,
                "status": "active_read_only",
            }
        },
    }
    # Missing any original member (even active) is hard.
    assert _problem(lambda: history.preflight_plan(observed.state, ledger, [plan_b])).exit_code == 5
    assert _problem(lambda: history.preflight_plan(observed.state, ledger, [plan_a])).exit_code == 5

    # Cannot add an unissued part to an issued equivalent set.
    tx_c = _tx(
        decision_id="event-eq",
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_C,
        record_ids=["rec-bank", "rec-order-1", "rec-order-2"],
        amount="30.00",
        description="Equivalent order C",
    )
    item_c = _item(
        tx_c, anchor="anchor-eq", item_id="item-eq", part=_ORDER_C, evidence_fingerprints=[_FP_A]
    )
    plan_c = _planned(
        "event-eq",
        "anchor-eq",
        tx_c,
        record_ids=["rec-bank", "rec-order-1", "rec-order-2"],
        item_id="item-eq",
        part=_ORDER_C,
        evidence_fingerprints=[_FP_A],
    )
    assert (
        _problem(
            lambda: history.preflight_plan(observed.state, ledger, [plan_a, plan_b, plan_c])
        ).exit_code
        == 5
    )
    assert (
        _problem(
            lambda: _export(
                root, observed.state, [item_c], batch="9" * 64, revision="8" * 64, recorded_at=T3
            )
        ).exit_code
        == 5
    )

    # Retry subset cannot swap records, evidence fingerprints, or part.
    swapped = _tx(
        decision_id="event-eq",
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_B,
        external_id=item_b["external_id"],
        record_ids=["rec-bank", "rec-order-1", "rec-other"],
        amount="20.00",
        description="Equivalent order B",
    )
    swapped_item = _item(
        swapped, anchor="anchor-eq", item_id="item-eq", part=_ORDER_B, evidence_fingerprints=[_FP_A]
    )
    other_fp = _item(
        _tx(
            decision_id="event-eq",
            anchor="anchor-eq",
            item_id="item-eq",
            part=_ORDER_B,
            external_id=item_b["external_id"],
            record_ids=["rec-bank", "rec-order-1", "rec-order-2"],
            amount="20.00",
            description="Equivalent order B",
        ),
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_B,
        evidence_fingerprints=[_FP_B],
    )
    for bad_item in (swapped_item, other_fp):
        assert (
            _problem(
                lambda bad_item=bad_item: _export(
                    root,
                    observed.state,
                    [bad_item],
                    batch="7" * 64,
                    revision="6" * 64,
                    recorded_at=T3,
                )
            ).exit_code
            == 5
        )

    retried = _export(
        root, observed.state, [item_b], batch="5" * 64, revision="4" * 64, recorded_at=T3
    )
    assert retried.state.items[item_a["external_id"]]["status"] == "active"
    assert retried.state.items[item_b["external_id"]]["status"] == "issued"
    assert retried.state.items[item_b["external_id"]]["retry_count"] == 1

    # Active output without a trusted absent retry sibling stays hard.
    unknown = _read(
        root,
        retried.state,
        _readback(
            observed_at=T3, items=[{"external_id": item_b["external_id"], "status": "unknown"}]
        ),
        recorded_at=T3,
    )
    assert (
        _problem(lambda: history.preflight_plan(unknown.state, ledger, [plan_a, plan_b])).exit_code
        == 5
    )


def test_021_equivalent_set_inconsistent_group_mixing_and_parts(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    item_a, _item_b, plan_a, plan_b = _equiv_inputs()
    root = tmp_path / "bad-group"
    state = _init(root)
    records = ["rec-bank", "rec-order-1", "rec-order-2"]
    # Same group differs in evidence fingerprints / record_ids.
    inconsistent = _item(
        _tx(
            decision_id="event-eq",
            anchor="anchor-eq",
            item_id="item-eq",
            part=_ORDER_B,
            external_id=plan_b["external_id"],
            record_ids=records,
            amount="20.00",
            description="Equivalent order B",
        ),
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_B,
        evidence_fingerprints=[_FP_B],
    )
    swapped = _item(
        _tx(
            decision_id="event-eq",
            anchor="anchor-eq",
            item_id="item-eq",
            part=_ORDER_B,
            external_id=plan_b["external_id"],
            record_ids=["rec-bank", "rec-order-1"],
            amount="20.00",
            description="Equivalent order B",
        ),
        anchor="anchor-eq",
        item_id="item-eq",
        part=_ORDER_B,
        evidence_fingerprints=[_FP_A],
    )
    for bad_item in (inconsistent, swapped):
        assert (
            _problem(lambda bad_item=bad_item: _export(root, state, [item_a, bad_item])).exit_code
            == 5
        )
    bad_plan = dict(plan_b, evidence_fingerprints=[_FP_B])
    assert (
        _problem(lambda: history.preflight_plan(state, ledger, [plan_a, bad_plan])).exit_code == 5
    )

    # Malformed order_ token is rejected at new input boundaries.
    bad_part = "order_" + "A" * 64
    bad_tx = _tx(
        decision_id="event-bad",
        anchor="anchor-bad",
        item_id="item-bad",
        part=bad_part,
        record_ids=["rec-bad"],
    )
    bad_item = _item(bad_tx, anchor="anchor-bad", item_id="item-bad", part=bad_part)
    assert (
        _problem(
            lambda: _export(tmp_path / "malformed", _init(tmp_path / "malformed"), [bad_item])
        ).exit_code
        == 5
    )
    assert (
        _problem(
            lambda: history.preflight_plan(
                state,
                ledger,
                [
                    _planned(
                        "event-bad",
                        "anchor-bad",
                        bad_tx,
                        record_ids=["rec-bad"],
                        item_id="item-bad",
                        part=bad_part,
                    )
                ],
            )
        ).exit_code
        == 5
    )

    # Mixing legacy main/fee and order_ parts in one group is blocked, both ways.
    anchor = "anchor-mix"
    recs = ["rec-mix"]
    legacy_main = _item(
        _tx(
            decision_id="event-mix",
            anchor=anchor,
            item_id="item-mix",
            part="main",
            record_ids=recs,
            amount="5.00",
        ),
        anchor=anchor,
        item_id="item-mix",
        part="main",
    )
    mix_root = tmp_path / "mix"
    mix_issued = _export(mix_root, _init(mix_root), [legacy_main])
    order_new = _item(
        _tx(
            decision_id="event-mix",
            anchor=anchor,
            item_id="item-mix",
            part=_ORDER_A,
            record_ids=recs,
            amount="15.00",
        ),
        anchor=anchor,
        item_id="item-mix",
        part=_ORDER_A,
        evidence_fingerprints=[_FP_A],
    )
    assert (
        _problem(
            lambda: _export(
                mix_root,
                mix_issued.state,
                [order_new],
                batch="3" * 64,
                revision="4" * 64,
                recorded_at=T3,
            )
        ).exit_code
        == 5
    )
    # Existing order group cannot be extended with a plain main part.
    eq_root = tmp_path / "eq-mix"
    eq_issued = _export(eq_root, _init(eq_root), [item_a])
    plain_new = _item(
        _tx(
            decision_id="event-eq",
            anchor="anchor-eq",
            item_id="item-eq",
            part="main",
            record_ids=records,
            amount="40.00",
        ),
        anchor="anchor-eq",
        item_id="item-eq",
        part="main",
    )
    assert (
        _problem(
            lambda: _export(
                eq_root,
                eq_issued.state,
                [plain_new],
                batch="3" * 64,
                revision="4" * 64,
                recorded_at=T3,
            )
        ).exit_code
        == 5
    )


def test_021_reconciliation_only_evidence_only_and_issued_revision_at(tmp_path: Path) -> None:
    ledger = {"ledger_namespace": NS}
    root = tmp_path / "rec"
    state = _init(root)
    tx_hist = _tx(
        decision_id="e-hist", anchor="anchor-hist", record_ids=["rec-hist"], amount="30.50"
    )
    issued = _export(
        root, state, [_item(tx_hist, anchor="anchor-hist", evidence_fingerprints=[_FP_A])]
    )

    def only(event_id: str, **extra: object) -> dict[str, Any]:
        return {
            "evidence_only": True,
            "event_id": event_id,
            "kind": "reconciliation_only",
            "record_ids": ["rec-clean"],
            **extra,
        }

    anchor_hit = only("e-anchor", anchor_record_id="anchor-hist", record_ids=["rec-clean-a"])
    assert (
        _problem(lambda: history.preflight_plan(issued.state, ledger, [anchor_hit])).field
        == "anchor_record_id"
    )
    record_hit = only("e-record", anchor_record_id="rec-clean-primary", record_ids=["rec-hist"])
    assert (
        _problem(lambda: history.preflight_plan(issued.state, ledger, [record_hit])).field
        == "record_ids"
    )
    anchor_as_record = only("e-arec", anchor_record_id="rec-hist", record_ids=["rec-clean-b"])
    assert (
        _problem(lambda: history.preflight_plan(issued.state, ledger, [anchor_as_record])).field
        == "anchor_record_id"
    )

    coarse = only(
        "e-coarse",
        anchor_record_id="rec-clean-primary",
        record_ids=["rec-clean-c"],
        evidence_fingerprints=[_FP_A],
    )
    assert history.preflight_plan(issued.state, ledger, [coarse])["pending"] == {
        "e-coarse": ["history_overlap_candidate"]
    }
    distinct = only(
        "e-distinct",
        anchor_record_id="rec-clean-primary",
        record_ids=["rec-clean-d"],
        evidence_fingerprints=[_FP_B],
    )
    assert history.preflight_plan(issued.state, ledger, [distinct]) == {
        "pending": {},
        "exclude_external_ids": [],
        "excluded": {},
    }
    bad_fp = only(
        "e-bad",
        anchor_record_id="rec-clean-primary",
        record_ids=["rec-clean-e"],
        evidence_fingerprints=["bad"],
    )
    assert (
        _problem(lambda: history.preflight_plan(issued.state, ledger, [bad_fp])).code
        == "history_invalid"
    )

    # Read-only lookup of direct child issue revision; no index write/rebuild.
    index_path = root / "namespaces" / digest(["t2f-history-ns/1", NS]) / "index.json"
    index_path.unlink()
    assert history.issued_revision_at(root, NS, state.history_digest, "b" * 64) == "d" * 64
    assert not index_path.exists()
    assert history.issued_revision_at(root, NS, state.history_digest, "f" * 64) is None
    assert history.issued_revision_at(root, NS, issued.history_digest, "b" * 64) is None
    assert history.issued_revision_at(root, NS, "e" * 64, "b" * 64) is None
    assert history.issued_revision_at(root, NS, history.GENESIS_PARENT, "b" * 64) is None
    assert (
        _problem(
            lambda: history.issued_revision_at(tmp_path / "missing", NS, "0" * 64, "b" * 64)
        ).code
        == "history_uninitialized"
    )
    assert (
        _problem(lambda: history.issued_revision_at(root, NS, "not-hex", "b" * 64)).exit_code == 4
    )
    assert (
        _problem(
            lambda: history.issued_revision_at(root, NS, state.history_digest, "bad")
        ).exit_code
        == 2
    )


def test_021_old_custom_order_part_exact_replay_compatible(tmp_path: Path) -> None:
    root = tmp_path / "old-order"
    genesis = _init(root)
    tx = _tx(anchor="anchor-old", item_id="i-old", part="order_old", record_ids=["rec-old"])
    item = _item(tx, anchor="anchor-old", item_id="i-old", part="order_old")
    normalized = history._normalize_issue_items([item], NS)
    sealed = history._seal(
        {
            "schema": history.HISTORY_SCHEMA,
            "kind": "issue",
            "ledger_namespace": NS,
            "sequence": 2,
            "parent_history_digest": genesis.history_digest,
            "recorded_at": T1,
            "batch_id": "b" * 64,
            "revision_id": "d" * 64,
            "items": normalized,
            "export_files": {},
        }
    )
    assert history._publish_commit(root, NS, sealed)
    assert history.load_state(root, NS).items[item["external_id"]]["part"] == "order_old"
    replay = _export(root, genesis, normalized, files={})
    assert replay.reused is True
    assert replay.history_digest == sealed["history_digest"]


def test_021_chain_rebuild_preserves_old_items_and_commit_bytes(tmp_path: Path) -> None:
    root = tmp_path / "compat"
    genesis = _init(root)
    anchor = "anchor-w"
    records = ["rec-w1", "rec-w2"]
    main_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="main",
        record_ids=records,
        amount="30.00",
    )
    fee_tx = _tx(
        decision_id="event-w",
        anchor=anchor,
        item_id="item-w",
        part="fee",
        record_ids=records,
        amount="2.00",
    )
    main_item = _item(main_tx, anchor=anchor, item_id="item-w", part="main")
    fee_item = _item(fee_tx, anchor=anchor, item_id="item-w", part="fee")
    issued = _export(root, genesis, [main_item, fee_item])
    manifest = (
        root
        / "namespaces"
        / digest(["t2f-history-ns/1", NS])
        / "commits"
        / issued.history_digest
        / "manifest.json"
    )
    before = manifest.read_bytes()
    loaded = history.load_state(root, NS)
    rebuilt = history.rebuild_index(root, NS)
    assert loaded.history_digest == rebuilt.history_digest == issued.history_digest
    assert manifest.read_bytes() == before
    assert set(rebuilt.items[main_tx["external_id"]]) == set(loaded.items[main_tx["external_id"]])
    assert "set_id" not in rebuilt.items[main_tx["external_id"]]
    assert "equivalent_set" not in rebuilt.items[main_tx["external_id"]]
