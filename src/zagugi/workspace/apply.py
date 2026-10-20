"""Review, apply and reverse a fixed change set against the original project."""

import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from filelock import FileLock

from zagugi.security.approvals import ApprovalError, ApprovalStore
from zagugi.workspace.manager import Workspace, atomic_write, digest, unified_diff
from zagugi.workspace.paths import WorkspaceError, safe_path


class ApplyService:
    def __init__(self, workspace: Workspace, approvals: ApprovalStore, lock_dir: Path):
        self.workspace = workspace
        self.approvals = approvals
        self.lock_dir = Path(lock_dir)
        self.lock_dir.mkdir(parents=True, exist_ok=True)

    def _source(self, state: dict) -> Path:
        source = Path(state["source"])
        safe_path(source, ".", allow_root=True)
        if not source.is_dir():
            raise WorkspaceError("source_missing")
        return source

    def _lock(self, source: Path) -> FileLock:
        # All tasks in one service must share lock_dir, including different working copies.
        identity = os.path.normcase(str(source.resolve()))
        return FileLock(str(self.lock_dir / (digest(identity.encode()) + ".lock")), timeout=5)

    def _blob(self, key: str | None) -> bytes | None:
        if key is None:
            return None
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise WorkspaceError("invalid_snapshot")
        data = (self.workspace.metadata / "blobs" / key).read_bytes()
        if digest(data) != key:
            raise WorkspaceError("snapshot_corrupt")
        return data

    def _hash(self, source: Path, name: str) -> str | None:
        path = safe_path(source, name)
        if not path.exists():
            return None
        if not path.is_file():
            raise WorkspaceError("source_not_file")
        return digest(self.workspace._read_bytes(path))

    def _validate(self, source: Path, changes: list[dict]) -> None:
        for change in changes:
            if self._hash(source, change["path"]) != change["before"]:
                raise WorkspaceError("source_conflict")
            self._blob(change["before"])
            self._blob(change["after"])

    def _pending_guard(self):
        if (self.workspace.metadata / "apply-pending.json").exists():
            raise WorkspaceError("application_interrupted_requires_review")

    def _proposal(self, task_id, state, source, changes, action, application_id=None):
        if not changes:
            raise WorkspaceError("no_changes")
        self._validate(source, changes)
        patch = "".join(
            unified_diff(self._blob(c["before"]) or b"", self._blob(c["after"]) or b"", c["path"])
            for c in changes
        )
        payload = {
            "source": str(source.resolve()),
            "changes": changes,
            "application_id": application_id,
            "diff_hash": digest(patch.encode()),
        }
        record = self.approvals.request(
            task_id=task_id,
            workspace=str(self.workspace.root.resolve()),
            revision=state["revision"],
            action=action,
            payload=payload,
            ttl_seconds=self.workspace.settings.approval_ttl_seconds,
        )
        return {"approval": record, "diff": patch}

    def prepare(self, task_id: UUID) -> dict:
        with self.workspace.lock:
            self._pending_guard()
            self.workspace.execution_manifest()
            state = self.workspace._load()
            source = self._source(state)
            with self._lock(source):
                changes = [
                    {
                        "path": p,
                        "before": state["baseline"].get(p),
                        "after": state["current"].get(p),
                    }
                    for p in self.workspace._changed(state)
                ]
                return self._proposal(task_id, state, source, changes, "apply")

    def _journal(self, application_id: str) -> Path:
        if len(application_id) != 32 or any(c not in "0123456789abcdef" for c in application_id):
            raise WorkspaceError("invalid_application_id")
        return self.workspace.metadata / "applications" / (application_id + ".json")

    def prepare_rollback(self, task_id: UUID, application_id: str) -> dict:
        with self.workspace.lock:
            self._pending_guard()
            state = self.workspace._load()
            journal = json.loads(self._journal(application_id).read_text(encoding="utf-8"))
            if journal["status"] != "applied":
                raise WorkspaceError("application_not_applied")
            source = self._source(state)
            with self._lock(source):
                changes = [
                    {"path": c["path"], "before": c["after"], "after": c["before"]}
                    for c in journal["changes"]
                ]
                return self._proposal(task_id, state, source, changes, "rollback", application_id)

    def execute(self, task_id: UUID, approval_id: str) -> dict:
        with self.workspace.lock:
            self._pending_guard()
            self.workspace.execution_manifest()
            state = self.workspace._load()
            source = self._source(state)
            with self._lock(source):
                record = self.approvals.get(approval_id)
                binding = record["binding"]
                expected = {
                    **binding,
                    "task_id": str(task_id),
                    "workspace": str(self.workspace.root.resolve()),
                    "revision": state["revision"],
                }
                payload = binding["payload"]
                if binding["action"] not in {"apply", "rollback"} or payload["source"] != str(
                    source.resolve()
                ):
                    raise ApprovalError("approval_binding_mismatch")
                if binding["action"] == "apply":
                    current = [
                        {
                            "path": p,
                            "before": state["baseline"].get(p),
                            "after": state["current"].get(p),
                        }
                        for p in self.workspace._changed(state)
                    ]
                    if current != payload["changes"]:
                        raise ApprovalError("changeset_changed")
                else:
                    original = json.loads(
                        self._journal(payload["application_id"]).read_text(encoding="utf-8")
                    )
                    if original["status"] != "applied":
                        raise WorkspaceError("application_not_applied")
                self._validate(source, payload["changes"])
                self.approvals.consume(approval_id, expected)
                application_id = uuid4().hex
                journal = {
                    "id": application_id,
                    "approval_id": approval_id,
                    "changes": payload["changes"],
                    "source": str(source),
                    "status": "applying",
                    "completed": [],
                    "restoration_conflicts": [],
                }
                pending = self.workspace.metadata / "apply-pending.json"
                atomic_write(pending, json.dumps(journal).encode())
                try:
                    for change in journal["changes"]:
                        # Log intent first so recovery can inspect uncertain writes.
                        journal["current"] = change["path"]
                        atomic_write(pending, json.dumps(journal).encode())
                        self._write(source, change)
                        journal["completed"].append(change["path"])
                        atomic_write(pending, json.dumps(journal).encode())
                    journal["status"] = "applied"
                    atomic_write(self._journal(application_id), json.dumps(journal).encode())
                    if binding["action"] == "rollback":
                        original["status"] = "rolled_back"
                        atomic_write(
                            self._journal(payload["application_id"]), json.dumps(original).encode()
                        )
                    pending.unlink()
                    return journal
                except Exception:
                    # Restore only our own output, never new user edits.
                    attempted = set(journal["completed"]) | {journal.get("current")}
                    for change in reversed(journal["changes"]):
                        if change["path"] not in attempted:
                            continue
                        try:
                            actual = self._hash(source, change["path"])
                            if actual == change["after"]:
                                self._write(
                                    source,
                                    {
                                        "path": change["path"],
                                        "before": change["after"],
                                        "after": change["before"],
                                    },
                                )
                            elif actual != change["before"]:
                                journal["restoration_conflicts"].append(change["path"])
                        except Exception:
                            journal["restoration_conflicts"].append(change["path"])
                    journal["status"] = "failed_requires_review"
                    atomic_write(pending, json.dumps(journal).encode())
                    atomic_write(self._journal(application_id), json.dumps(journal).encode())
                    raise WorkspaceError("application_failed_requires_review") from None

    def _write(self, source: Path, change: dict) -> None:
        if self._hash(source, change["path"]) != change["before"]:
            raise WorkspaceError("source_conflict")
        target = safe_path(source, change["path"])
        data = self._blob(change["after"])
        mode = target.stat().st_mode if target.exists() else None
        if data is None:
            target.unlink()
        else:
            atomic_write(target, data)
            if mode is not None:
                os.chmod(target, mode)
