import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import ValidationError

from zagugi.agent.state import InvalidTransition, TaskState, check_transition
from zagugi.storage.sqlite import (
    SQLiteStore,
    StoreError,
    TaskNotFound,
    UnsupportedSchema,
    VersionConflict,
)


@pytest.fixture
def store(tmp_path):
    result = SQLiteStore(tmp_path / "data" / "tasks.db")
    result.initialize()
    return result


def advance(store, state, status, **changes):
    return store.update(
        state.id,
        expected_version=state.version,
        changes={"status": status, **changes},
        event_type="task.status",
        summary="Status changed",
    )


def test_create_reopen_and_event_paging(store):
    task = store.create("Fix bug", uuid4())
    assert SQLiteStore(store.path).get(task.id) == task
    task = advance(store, task, "planning")
    assert task.version == 1
    assert [e.sequence for e in store.events(task.id)] == [1, 2]
    assert [e.sequence for e in store.events(task.id, after=1, limit=1)] == [2]
    assert store.events(task.id, after=2) == []
    assert store.list_tasks(status="planning") == [task]
    assert store.list_tasks(status="queued") == []
    store.initialize()
    assert store.get(task.id) == task


@pytest.mark.parametrize(
    "old,new",
    [
        ("queued", "succeeded"),
        ("running", "succeeded"),
        ("failed", "running"),
        ("succeeded", "planning"),
        ("cancelled", "running"),
        ("waiting_input", "running"),
    ],
)
def test_illegal_transition(old, new):
    with pytest.raises(InvalidTransition):
        check_transition(old, new)


def test_success_requires_current_verification(store):
    state = store.create("Implement", uuid4())
    state = advance(store, state, "planning")
    state = advance(store, state, "running", revision=1, changed_files=("main.py",))
    state = advance(store, state, "verifying")
    with pytest.raises(ValidationError):
        advance(store, state, "succeeded", final_result="done")
    assert store.get(state.id) == state
    state = advance(
        store,
        state,
        "succeeded",
        final_result="Test passed",
        last_verified_revision=1,
        verification_refs=("test-report-1",),
    )
    with pytest.raises(ValueError, match="immutable"):
        store.update(
            state.id,
            expected_version=state.version,
            changes={},
            event_type="task.changed",
            summary="forbidden",
        )


def test_failed_update_rolls_back_event_and_state(store):
    state = store.create("Explain", uuid4())
    # Force failure after the UPDATE statement to exercise actual transaction rollback.
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER fail_event BEFORE INSERT ON events "
            "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    with pytest.raises(StoreError):
        advance(store, state, "planning")
    assert store.get(state.id) == state
    assert len(store.events(state.id)) == 1


def test_optimistic_concurrency_has_one_winner(store):
    state = store.create("Concurrent task", uuid4())
    barrier = Barrier(2)

    def write():
        barrier.wait(timeout=5)
        try:
            advance(store, state, "planning")
            return "ok"
        except VersionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in futures) == ["conflict", "ok"]
    assert store.get(state.id).version == 1
    assert len(store.events(state.id)) == 2


def test_wait_fields_and_recovery(store):
    state = store.create("Need input", uuid4())
    state = advance(store, state, "planning")
    with pytest.raises(ValidationError):
        advance(store, state, "waiting_input")
    state = advance(store, state, "waiting_input", pending_question="Which behavior?")
    assert store.recover_interrupted() == 1
    recovered = store.get(state.id)
    assert recovered.status == "interrupted"
    assert recovered.pending_question is None
    assert store.recover_interrupted() == 0
    assert advance(store, recovered, "planning").status == "planning"


def test_approval_is_invalidated_on_recovery(store):
    state = store.create("Need approval", uuid4())
    state = advance(store, state, "planning")
    state = advance(store, state, "running")
    state = advance(store, state, "waiting_approval", pending_approval_id=uuid4())
    store.recover_interrupted()
    assert store.get(state.id).pending_approval_id is None


def test_cancellation_and_terminal_recovery(store):
    state = store.create("Cancel", uuid4())
    state = advance(store, state, "cancelling")
    with pytest.raises(ValidationError):
        advance(store, state, "cancelled")
    state = advance(store, state, "cancelled", final_result="Cancelled and cleaned up")
    assert store.recover_interrupted() == 0
    assert store.get(state.id) == state


@pytest.mark.parametrize("version", [0, 2])
def test_unknown_nonempty_database_untouched(tmp_path, version):
    path = tmp_path / "existing.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE existing(value TEXT)")
        connection.execute("INSERT INTO existing VALUES ('keep')")
        connection.execute(f"PRAGMA user_version={version}")
    with pytest.raises(UnsupportedSchema):
        SQLiteStore(path).initialize()
    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("SELECT value FROM existing").fetchone()[0] == "keep"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == version


def test_managed_fields_and_regressions_rejected(store):
    state = store.create("Immutable identity", uuid4())
    for field in ("version", "workspace_id", "user_request", "last_event_sequence"):
        with pytest.raises(ValueError):
            store.update(
                state.id,
                expected_version=0,
                changes={field: "bad"},
                event_type="task.update",
                summary="invalid",
            )
    state = advance(store, state, "planning", revision=1, usage={"tool_calls": 1})
    for changes in ({"revision": 0}, {"usage": {"tool_calls": 0}}):
        with pytest.raises(ValueError):
            store.update(
                state.id,
                expected_version=state.version,
                changes=changes,
                event_type="task.update",
                summary="invalid",
            )


def test_not_found_pagination_and_size_limits(store, monkeypatch):
    with pytest.raises(TaskNotFound):
        store.get(uuid4())
    with pytest.raises(ValueError):
        store.list_tasks(limit=1001)
    state = store.create("Small", uuid4())
    with pytest.raises(ValueError):
        store.events(state.id, after=-1)
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 10)
    with pytest.raises(StoreError):
        advance(store, state, "planning")
    assert store.get(state.id) == state


def test_state_roundtrip_and_invalid_plan():
    state = TaskState(user_request="Explain", workspace_id=uuid4())
    assert TaskState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        TaskState(user_request="Explain", workspace_id=uuid4(), current_step=0)
    with pytest.raises(ValidationError):
        TaskState(user_request="Explain", workspace_id=uuid4(), last_verified_revision=1)


def test_uninitialized_store_does_not_create_database(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(StoreError):
        SQLiteStore(path).get(uuid4())
    assert not path.exists()


def test_reported_tokens_cannot_be_lost(store):
    state = store.create("Track tokens", uuid4())
    state = advance(store, state, "planning", usage={"reported_tokens": 10})
    for value in (None, 9):
        with pytest.raises(ValueError):
            advance(store, state, "running", usage={"reported_tokens": value})
    assert store.get(state.id) == state
