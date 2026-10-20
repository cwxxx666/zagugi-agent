"""Atomic task snapshots and ordered events, with optimistic concurrency."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from zagugi.agent.state import TERMINAL, Status, TaskEvent, TaskState, check_transition, utc_now


class StoreError(RuntimeError):
    """Safe storage failure without database contents."""


class TaskNotFound(StoreError):
    pass


class VersionConflict(StoreError):
    pass


class UnsupportedSchema(StoreError):
    pass


class SQLiteStore:
    SCHEMA_VERSION = 1
    MAX_STATE_BYTES = 1024 * 1024

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        # mode=rw ensures using an uninitialized store cannot silently create a DB.
        try:
            connection = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5
            )
        except sqlite3.Error:
            raise StoreError("Cannot open task database; initialize it first") from None
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            if connection.execute("PRAGMA user_version").fetchone()[0] != self.SCHEMA_VERSION:
                raise UnsupportedSchema("Database schema is unsupported; refusing access")
            yield connection
        except sqlite3.Error:
            raise StoreError("SQLite operation failed") from None
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == self.SCHEMA_VERSION:
                connection.commit()
                return
            if version != 0:
                raise UnsupportedSchema("Database schema is unsupported; refusing migration")
            if connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                raise UnsupportedSchema("Unversioned nonempty database; refusing initialization")
            # Version 0 is an empty database. Future nonempty migrations must back up first.
            connection.execute(
                "CREATE TABLE tasks (id TEXT PRIMARY KEY, version INTEGER NOT NULL, "
                "status TEXT NOT NULL, state_json TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE events (task_id TEXT NOT NULL REFERENCES tasks(id), "
                "sequence INTEGER NOT NULL, event_json TEXT NOT NULL, "
                "PRIMARY KEY(task_id, sequence))"
            )
            connection.execute("CREATE INDEX tasks_status ON tasks(status)")
            connection.execute("PRAGMA user_version=1")
            connection.commit()
            connection.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            connection.rollback()
            raise StoreError("SQLite initialization failed") from None
        finally:
            connection.close()

    @staticmethod
    def _read(connection: sqlite3.Connection, task_id: UUID) -> TaskState:
        row = connection.execute(
            "SELECT state_json FROM tasks WHERE id=?", (str(task_id),)
        ).fetchone()
        if row is None:
            raise TaskNotFound("Task does not exist")
        return TaskState.model_validate_json(row[0])

    def _encode(self, state: TaskState) -> str:
        encoded = state.model_dump_json()
        if len(encoded.encode("utf-8")) > self.MAX_STATE_BYTES:
            raise StoreError("Task snapshot exceeds size limit; use artifact references")
        return encoded

    def create(self, user_request: str, workspace_id: UUID) -> TaskState:
        now = utc_now()
        state = TaskState(
            user_request=user_request,
            workspace_id=workspace_id,
            created_at=now,
            updated_at=now,
            last_event_sequence=1,
        )
        event = TaskEvent(
            task_id=state.id, sequence=1, timestamp=now, type="task.created", summary="Task queued"
        )
        with self._connection() as connection, connection:
            connection.execute(
                "INSERT INTO tasks VALUES (?,?,?,?)",
                (str(state.id), state.version, state.status, self._encode(state)),
            )
            connection.execute(
                "INSERT INTO events VALUES (?,?,?)", (str(state.id), 1, event.model_dump_json())
            )
        return state

    def get(self, task_id: UUID) -> TaskState:
        with self._connection() as connection:
            return self._read(connection, task_id)

    def update(
        self,
        task_id: UUID,
        *,
        expected_version: int,
        changes: dict,
        event_type: str,
        summary: str,
        payload_ref: str | None = None,
    ) -> TaskState:
        protected = {
            "id",
            "schema_version",
            "version",
            "created_at",
            "updated_at",
            "user_request",
            "workspace_id",
            "last_event_sequence",
        }
        if protected.intersection(changes):
            raise ValueError("Cannot modify task identity or store-managed fields")
        with self._connection() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            old = self._read(connection, task_id)
            if old.version != expected_version:
                raise VersionConflict("Task was updated; reload before retrying")
            if old.status in TERMINAL:
                raise ValueError("Terminal tasks are immutable")
            new_status = changes.get("status", old.status)
            if new_status != old.status:
                check_transition(old.status, new_status)
            data = old.model_dump()
            data.update(changes)
            data.update(
                version=old.version + 1,
                updated_at=utc_now(),
                last_event_sequence=old.last_event_sequence + 1,
            )
            state = TaskState.model_validate(data)
            if state.revision < old.revision:
                raise ValueError("Workspace revision cannot decrease")
            for field in ("model_rounds", "tool_calls", "active_seconds", "estimated_tokens"):
                if getattr(state.usage, field) < getattr(old.usage, field):
                    raise ValueError("Cumulative usage cannot decrease")
            if old.usage.reported_tokens is not None and (
                state.usage.reported_tokens is None
                or state.usage.reported_tokens < old.usage.reported_tokens
            ):
                raise ValueError("Reported token count cannot decrease or be discarded")
            event = TaskEvent(
                task_id=task_id,
                sequence=state.last_event_sequence,
                timestamp=state.updated_at,
                type=event_type,
                summary=summary,
                payload_ref=payload_ref,
            )
            connection.execute(
                "UPDATE tasks SET version=?,status=?,state_json=? WHERE id=?",
                (state.version, state.status, self._encode(state), str(task_id)),
            )
            connection.execute(
                "INSERT INTO events VALUES (?,?,?)",
                (str(task_id), event.sequence, event.model_dump_json()),
            )
        return state

    def events(self, task_id: UUID, *, after: int = 0, limit: int = 100) -> list[TaskEvent]:
        if after < 0 or not 1 <= limit <= 1000:
            raise ValueError("Invalid event page bounds")
        with self._connection() as connection:
            self._read(connection, task_id)
            rows = connection.execute(
                "SELECT event_json FROM events WHERE task_id=? AND sequence>? "
                "ORDER BY sequence LIMIT ?",
                (str(task_id), after, limit),
            ).fetchall()
        return [TaskEvent.model_validate_json(row[0]) for row in rows]

    def list_tasks(
        self, *, status: Status | None = None, limit: int = 100, offset: int = 0
    ) -> list[TaskState]:
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError("Invalid task page bounds")
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT state_json FROM tasks WHERE (? IS NULL OR status=?) "
                "ORDER BY rowid LIMIT ? OFFSET ?",
                (status, status, limit, offset),
            ).fetchall()
        return [TaskState.model_validate_json(row[0]) for row in rows]

    def recover_interrupted(self, *, preserve_waiting: bool = False) -> int:
        """Call only after acquiring the exclusive service lock, before workers start.

        Never replays actions. The later execution manager must clean up containers.
        """
        count = 0
        offset = 0
        while batch := self.list_tasks(limit=100, offset=offset):
            for state in batch:
                if state.status in TERMINAL or state.status == "interrupted":
                    continue
                if preserve_waiting and state.status in {"waiting_approval", "waiting_input"}:
                    continue
                self.update(
                    state.id,
                    expected_version=state.version,
                    changes={
                        "status": "interrupted",
                        "pending_approval_id": None,
                        "pending_question": None,
                    },
                    event_type="task.interrupted",
                    summary="Service interrupted; explicit resume required",
                )
                count += 1
            offset += len(batch)
        return count
