"""Working copies with a durable change journal and conflict-aware rollback.

Not a hostile-filesystem sandbox: callers must keep untrusted processes stopped
while host file tools operate. Race-free filesystem isolation is a later concern.
"""

import difflib
import hashlib
import json
import os
import tempfile
from pathlib import Path

from filelock import FileLock

from zagugi.config import Settings

from .paths import WorkspaceError, safe_path


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unified_diff(before: bytes, after: bytes, name: str) -> str:
    lines = difflib.unified_diff(
        before.decode("utf-8").splitlines(keepends=True),
        after.decode("utf-8").splitlines(keepends=True),
        fromfile="a/" + name,
        tofile="b/" + name,
    )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines
    )


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".zagugi-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class Workspace:
    def __init__(self, task_dir: Path, settings: Settings):
        self.task_dir = Path(task_dir).absolute()
        self.root = self.task_dir / "code"
        self.metadata = self.task_dir / "metadata"
        self.settings = settings
        self.lock = FileLock(str(self.task_dir / "workspace.lock"), timeout=5)

    @classmethod
    def create(cls, source: Path, task_dir: Path, settings: Settings) -> "Workspace":
        source = Path(source).absolute()
        task_dir = Path(task_dir).absolute()
        safe_path(source, ".", allow_root=True)
        if not source.is_dir():
            raise WorkspaceError("source_not_directory")
        if task_dir.resolve().is_relative_to(source.resolve()) or source.resolve().is_relative_to(
            task_dir.resolve()
        ):
            raise WorkspaceError("overlapping_directories")
        safe_path(task_dir.parent, ".", allow_root=True)
        task_dir.mkdir(parents=True, exist_ok=False)
        workspace = cls(task_dir, settings)
        workspace.root.mkdir()
        workspace.metadata.mkdir()
        (workspace.metadata / "blobs").mkdir()
        baseline = {}
        excluded = []
        total = 0
        visited = 0
        # Iterative traversal, no symlinks; cap all encountered entries, including ignored entries.
        pending = [source]
        while pending:
            directory = pending.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    visited += 1
                    if visited > settings.max_workspace_files * 4:
                        raise WorkspaceError("scan_limit")
                    rel = Path(entry.path).relative_to(source).as_posix()
                    try:
                        path = safe_path(source, rel)
                    except WorkspaceError as error:
                        excluded.append({"path": rel, "reason": error.code})
                        continue
                    if path.is_dir():
                        pending.append(path)
                        continue
                    if path.stat().st_size > settings.max_file_bytes:
                        excluded.append({"path": rel, "reason": "file_too_large"})
                        continue
                    data = workspace._read_bytes(path)
                    total += len(data)
                    if (
                        total > settings.max_workspace_bytes
                        or len(baseline) >= settings.max_workspace_files
                    ):
                        raise WorkspaceError("workspace_limit")
                    atomic_write(safe_path(workspace.root, rel), data)
                    baseline[rel] = workspace._blob(data)
        workspace._save(
            {
                "schema_version": 1,
                "source": str(source),
                "revision": 0,
                "baseline": baseline,
                "current": baseline.copy(),
                "changes": [],
                "excluded": excluded,
                "rewritten_lines": 0,
            }
        )
        return workspace

    def _read_bytes(self, path: Path) -> bytes:
        with path.open("rb") as handle:
            data = handle.read(self.settings.max_file_bytes + 1)
        if len(data) > self.settings.max_file_bytes:
            raise WorkspaceError("file_too_large")
        return data

    def execution_manifest(self) -> dict[str, str]:
        """Caller must hold the workspace lock; refuse unindexed or unsafe files."""
        state = self._load()
        manifest = {}
        count = 0
        total = 0
        pending = [self.root]
        safe_path(self.root, ".", allow_root=True)
        while pending:
            directory = pending.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    count += 1
                    if count > self.settings.max_workspace_files * 4:
                        raise WorkspaceError("scan_limit")
                    rel = Path(entry.path).relative_to(self.root).as_posix()
                    path = safe_path(self.root, rel)
                    if path.is_dir():
                        pending.append(path)
                    else:
                        data = self._read_bytes(path)
                        total += len(data)
                        if total > self.settings.max_workspace_bytes:
                            raise WorkspaceError("workspace_limit")
                        manifest[rel] = digest(data)
        if manifest != state["current"]:
            raise WorkspaceError("external_change")
        return manifest

    def _blob(self, data: bytes) -> str:
        key = digest(data)
        path = self.metadata / "blobs" / key
        if not path.exists():
            used = sum(p.stat().st_size for p in path.parent.iterdir() if p.is_file())
            if used + len(data) > self.settings.max_artifact_bytes:
                raise WorkspaceError("snapshot_quota")
            atomic_write(path, data)
        return key

    def _load(self) -> dict:
        if (self.metadata / "pending.json").exists():
            raise WorkspaceError("interrupted_write_requires_review")
        state = json.loads((self.metadata / "state.json").read_text(encoding="utf-8"))
        if state.get("schema_version") != 1:
            raise WorkspaceError("unsupported_workspace_version")
        return state

    def _save(self, state: dict) -> None:
        atomic_write(self.metadata / "state.json", json.dumps(state, ensure_ascii=False).encode())

    def summary(self) -> dict:
        with self.lock:
            state = self._load()
            return {
                "revision": state["revision"],
                "changed_files": self._changed(state),
                "excluded": state["excluded"],
            }

    @staticmethod
    def _changed(state: dict) -> list[str]:
        return sorted(
            p
            for p in state["baseline"].keys() | state["current"].keys()
            if state["baseline"].get(p) != state["current"].get(p)
        )

    def _checked(self, state: dict, relative: str) -> tuple[Path, bytes | None]:
        path = safe_path(self.root, relative)
        relative = path.relative_to(self.root).as_posix()
        if path.exists() and not path.is_file():
            raise WorkspaceError("not_a_file")
        data = self._read_bytes(path) if path.exists() else None
        if (digest(data) if data is not None else None) != state["current"].get(relative):
            raise WorkspaceError("external_change")
        return path, data

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> dict:
        end_line = (
            end_line if end_line is not None else start_line + self.settings.max_read_lines - 1
        )
        if (
            start_line < 1
            or end_line < start_line
            or end_line - start_line + 1 > self.settings.max_read_lines
        ):
            raise WorkspaceError("invalid_line_range")
        with self.lock:
            _, data = self._checked(self._load(), path)
            if data is None:
                raise WorkspaceError("file_not_found")
            try:
                lines = data.decode("utf-8").splitlines(keepends=True)
            except UnicodeDecodeError:
                raise WorkspaceError("non_utf8_file") from None
            selected = "".join(lines[start_line - 1 : end_line])
            text = selected.encode()[: self.settings.max_observation_bytes].decode(
                "utf-8", errors="ignore"
            )
            return {
                "path": path,
                "hash": digest(data),
                "content": text,
                "start_line": start_line,
                "total_lines": len(lines),
                "truncated": text != selected or end_line < len(lines),
            }

    def list_files(self, path: str = ".", limit: int = 100) -> dict:
        if not 1 <= limit <= self.settings.max_workspace_files:
            raise WorkspaceError("invalid_limit")
        with self.lock:
            state = self._load()
            base = safe_path(self.root, path, allow_root=True)
            prefix = base.relative_to(self.root).as_posix()
            selected = [
                p
                for p in sorted(state["current"])
                if prefix == "." or p == prefix or p.startswith(prefix + "/")
            ]
            return {"files": selected[:limit], "truncated": len(selected) > limit}

    def search_code(self, query: str, limit: int = 100) -> dict:
        if not query or len(query) > 1000 or not 1 <= limit <= self.settings.max_search_results:
            raise WorkspaceError("invalid_search")
        results = []
        size = 0
        with self.lock:
            state = self._load()
            for name in sorted(state["current"]):
                _, data = self._checked(state, name)
                try:
                    lines = data.decode("utf-8").splitlines()
                except UnicodeDecodeError:
                    continue
                for number, line in enumerate(lines, 1):
                    if query in line:
                        item = {"path": name, "line": number, "text": line[:1000]}
                        size += len(json.dumps(item, ensure_ascii=False).encode())
                        if len(results) >= limit or size > self.settings.max_observation_bytes:
                            return {"matches": results, "truncated": True}
                        results.append(item)
        return {"matches": results, "truncated": False}

    def write_file(self, path: str, content: str) -> dict:
        with self.lock:
            state = self._load()
            target, old = self._checked(state, path)
            if old is not None:
                raise WorkspaceError("file_exists_use_edit")
            return self._commit(state, target, None, content.encode("utf-8"), "create")

    def edit_file(self, path: str, expected_hash: str, old_text: str, new_text: str) -> dict:
        with self.lock:
            state = self._load()
            target, old = self._checked(state, path)
            if old is None:
                raise WorkspaceError("file_not_found")
            if digest(old) != expected_hash:
                raise WorkspaceError("version_conflict")
            try:
                text = old.decode("utf-8")
            except UnicodeDecodeError:
                raise WorkspaceError("non_utf8_file") from None
            if not old_text or text.count(old_text) != 1:
                raise WorkspaceError("match_not_unique")
            return self._commit(
                state, target, old, text.replace(old_text, new_text, 1).encode(), "edit"
            )

    def _commit(
        self,
        state: dict,
        target: Path,
        before: bytes | None,
        after: bytes | None,
        operation: str,
        *,
        approved: bool = False,
    ) -> dict:
        if after == before:
            raise WorkspaceError("no_change")
        if after is not None and len(after) > self.settings.max_file_bytes:
            raise WorkspaceError("file_too_large")
        name = target.relative_to(self.root).as_posix()
        patch = unified_diff(before or b"", after or b"", name)
        line_count = sum(1 for line in patch.splitlines()[2:] if line.startswith(("+", "-")))
        old_key = self._blob(before) if before is not None else None
        new_key = self._blob(after) if after is not None else None
        if new_key is None:
            state["current"].pop(name, None)
        else:
            state["current"][name] = new_key
        if not approved and (
            len(self._changed(state)) > self.settings.approval_file_threshold
            or state["rewritten_lines"] + line_count > self.settings.approval_line_threshold
        ):
            raise WorkspaceError("approval_required")
        total = sum(
            (self.metadata / "blobs" / key).stat().st_size for key in state["current"].values()
        )
        if (
            total > self.settings.max_workspace_bytes
            or len(state["current"]) > self.settings.max_workspace_files
        ):
            raise WorkspaceError("workspace_limit")
        state["revision"] += 1
        change = {
            "revision": state["revision"],
            "path": name,
            "before": old_key,
            "after": new_key,
            "operation": operation,
            "diff": patch,
        }
        state["changes"].append(change)
        state["rewritten_lines"] += line_count
        if len(json.dumps(state).encode()) > self.settings.max_artifact_bytes:
            raise WorkspaceError("journal_quota")
        atomic_write(self.metadata / "pending.json", json.dumps(change).encode())
        # Recheck immediately before mutation; no untrusted process may run concurrently.
        safe_path(self.root, name)
        actual = self._read_bytes(target) if target.exists() else None
        if actual != before:
            raise WorkspaceError("version_conflict_requires_review")
        if after is None:
            target.unlink()
        else:
            atomic_write(target, after)
        self._save(state)
        (self.metadata / "pending.json").unlink()
        return change

    def diff(self) -> dict:
        with self.lock:
            state = self._load()
            patches = []
            for name in self._changed(state):
                self._checked(state, name)
                before = state["baseline"].get(name)
                after = state["current"].get(name)
                old = (self.metadata / "blobs" / before).read_bytes() if before else b""
                new = (self.metadata / "blobs" / after).read_bytes() if after else b""
                patches.append(unified_diff(old, new, name))
            return {"revision": state["revision"], "diff": "".join(patches)}

    def rollback_latest(self, expected_revision: int) -> dict:
        """Host-only review operation, never exposed as a model tool."""
        with self.lock:
            state = self._load()
            if state["revision"] != expected_revision or not state["changes"]:
                raise WorkspaceError("version_conflict")
            change = state["changes"][-1]
            target, current = self._checked(state, change["path"])
            before = (
                (self.metadata / "blobs" / change["before"]).read_bytes()
                if change["before"]
                else None
            )
            return self._commit(state, target, current, before, "rollback")
