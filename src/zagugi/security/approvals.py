"""Durable one-use approvals bound to exact actions and workspace revisions."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4


class ApprovalError(ValueError):
    pass


def fingerprint(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


class ApprovalStore:
    """Separate schema-v1 database; API authentication is the service layer's responsibility."""

    def __init__(self, path: Path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                return
            if (
                version != 0
                or conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone()
            ):
                raise ApprovalError("unsupported_approval_schema")
            conn.execute(
                "CREATE TABLE approvals (id TEXT PRIMARY KEY, binding TEXT NOT NULL, "
                "digest TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL)"
            )
            conn.execute("PRAGMA user_version=1")

    def _connect(self):
        conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
            conn.close()
            raise ApprovalError("unsupported_approval_schema")
        return conn

    def request(
        self,
        *,
        task_id: UUID,
        workspace: str,
        revision: int,
        action: str,
        payload: dict,
        ttl_seconds: int = 86400,
    ) -> dict:
        if action not in {"apply", "rollback", "delete_file", "write_file", "edit_file"}:
            raise ApprovalError("unsupported_action")
        if revision < 0 or not 1 <= ttl_seconds <= 604800:
            raise ApprovalError("invalid_approval_limits")
        binding = {
            "task_id": str(task_id),
            "workspace": workspace,
            "revision": revision,
            "action": action,
            "payload": payload,
        }
        encoded = json.dumps(binding, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode()) > 2 * 1024 * 1024:
            raise ApprovalError("approval_payload_too_large")
        key = uuid4().hex
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO approvals VALUES (?,?,?,?,?)",
                (key, encoded, fingerprint(binding), self.clock() + ttl_seconds, "pending"),
            )
        return self.get(key)

    @staticmethod
    def _read(conn, key):
        row = conn.execute(
            "SELECT binding,digest,expires,status FROM approvals WHERE id=?", (key,)
        ).fetchone()
        if row is None:
            raise ApprovalError("approval_not_found")
        return {
            "id": key,
            "binding": json.loads(row[0]),
            "digest": row[1],
            "expires_at": row[2],
            "status": row[3],
        }

    def get(self, key: str) -> dict:
        with closing(self._connect()) as conn:
            return self._read(conn, key)

    def decide(self, key: str, *, expected_digest: str, approved: bool) -> dict:
        if type(approved) is not bool:
            raise ApprovalError("decision_must_be_boolean")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            record = self._read(conn, key)
            if record["digest"] != expected_digest or record["expires_at"] <= self.clock():
                raise ApprovalError("approval_changed_or_expired")
            if record["status"] != "pending":
                raise ApprovalError("approval_already_decided")
            conn.execute(
                "UPDATE approvals SET status=? WHERE id=?",
                ("approved" if approved else "rejected", key),
            )
        return self.get(key)

    def consume(self, key: str, binding: dict) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            record = self._read(conn, key)
            if record["status"] != "approved":
                raise ApprovalError("approval_not_available")
            if record["expires_at"] <= self.clock():
                raise ApprovalError("approval_expired")
            if fingerprint(binding) != record["digest"]:
                raise ApprovalError("approval_binding_mismatch")
            conn.execute("UPDATE approvals SET status='consumed' WHERE id=?", (key,))
