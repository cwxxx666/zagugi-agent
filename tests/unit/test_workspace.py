import asyncio
from uuid import uuid4

import pytest

from zagugi.agent.state import TaskState
from zagugi.config import Settings
from zagugi.llm.base import ToolCall
from zagugi.tools.filesystem import FileRuntime
from zagugi.workspace.manager import Workspace
from zagugi.workspace.paths import WorkspaceError, safe_path


@pytest.fixture
def workspace(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_bytes(b"def add(a, b):\r\n    return a - b\r\n")
    (source / ".env").write_text("PRIVATE=secret")
    (source / ".env.example").write_text("PRIVATE=")
    (source / "node_modules").mkdir()
    (source / "node_modules" / "large.txt").write_text("excluded")
    return Workspace.create(source, tmp_path / "task", Settings())


def test_copy_excludes_secrets_and_preserves_bytes(workspace):
    assert not (workspace.root / ".env").exists()
    assert (workspace.root / ".env.example").exists()
    assert not (workspace.root / "node_modules").exists()
    assert len(workspace.summary()["excluded"]) == 2
    assert workspace.read_file("main.py")["content"].endswith("\r\n")
    assert workspace.summary()["changed_files"] == []


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "/etc/passwd",
        "C:\\Windows\\file",
        "\\\\server\\share",
        "a/../b",
        "a//b",
        "a:stream",
        "CON",
        "nul.txt",
        "a.",
        "a ",
        ".git/config",
        ".env",
        "nested/.env.local",
        "key.pem",
        ".ssh/id_rsa",
        "a\x00b",
        "../task/metadata/state.json",
    ],
)
def test_unsafe_paths_rejected(workspace, path):
    with pytest.raises(WorkspaceError):
        workspace.write_file(path, "unsafe")


def test_exact_edit_diff_rollback_and_original_untouched(workspace):
    before = workspace.read_file("main.py")
    change = workspace.edit_file("main.py", before["hash"], "a - b", "a + b")
    assert change["revision"] == 1
    assert "-    return a - b" in change["diff"]
    assert "+    return a + b" in workspace.diff()["diff"]
    assert "a - b" in (workspace.task_dir.parent / "source" / "main.py").read_text()
    reopened = Workspace(workspace.task_dir, workspace.settings)
    assert reopened.summary()["revision"] == 1
    reopened.rollback_latest(1)
    assert reopened.read_file("main.py")["hash"] == before["hash"]
    assert reopened.summary()["revision"] == 2
    assert reopened.diff()["diff"] == ""


def test_creation_and_rollback(workspace):
    workspace.write_file("src/new.py", "print(1)\n")
    with pytest.raises(WorkspaceError, match="file_exists"):
        workspace.write_file("src/new.py", "overwrite")
    workspace.rollback_latest(1)
    assert not (workspace.root / "src/new.py").exists()


def test_stale_hash_and_ambiguous_edit(workspace):
    with pytest.raises(WorkspaceError, match="version_conflict"):
        workspace.edit_file("main.py", "0" * 64, "a - b", "a + b")
    before = workspace.read_file("main.py")
    with pytest.raises(WorkspaceError, match="match_not_unique"):
        workspace.edit_file("main.py", before["hash"], "a", "z")
    assert workspace.summary()["revision"] == 0


def test_external_change_blocks_read_and_rollback(workspace):
    workspace.write_file("new.py", "original")
    (workspace.root / "new.py").write_text("user edit")
    with pytest.raises(WorkspaceError, match="external_change"):
        workspace.read_file("new.py")
    with pytest.raises(WorkspaceError, match="external_change"):
        workspace.rollback_latest(1)
    assert (workspace.root / "new.py").read_text() == "user edit"


def test_search_is_literal_and_bounded(workspace):
    assert workspace.search_code("a - b")["matches"][0]["line"] == 2
    assert workspace.search_code(".*")["matches"] == []
    assert workspace.list_files(limit=1)["truncated"]
    with pytest.raises(WorkspaceError):
        workspace.read_file("main.py", 0)


def test_large_edit_requires_approval(workspace):
    with pytest.raises(WorkspaceError, match="approval_required"):
        workspace.write_file("large.py", "line\n" * 501)
    assert not (workspace.root / "large.py").exists()
    assert workspace.summary()["revision"] == 0


def test_pending_journal_blocks_after_crash(workspace):
    (workspace.metadata / "pending.json").write_text("{}")
    with pytest.raises(WorkspaceError, match="interrupted_write"):
        workspace.write_file("new.py", "unsafe")


def test_partial_commit_preserves_review_marker(workspace, monkeypatch):
    def fail(_):
        raise OSError("disk failure")

    monkeypatch.setattr(workspace, "_save", fail)
    with pytest.raises(OSError):
        workspace.write_file("new.py", "content")
    assert (workspace.metadata / "pending.json").exists()
    with pytest.raises(WorkspaceError, match="interrupted_write"):
        workspace.read_file("new.py")


def test_hardlinks_rejected(workspace, tmp_path):
    import os

    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.link(outside, workspace.root / "linked.txt")
    with pytest.raises(WorkspaceError, match="hardlinked"):
        workspace.read_file("linked.txt")


def test_symlink_rejected(workspace, tmp_path):
    link = workspace.root / "link"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink privilege unavailable; junction tested separately on Windows")
    with pytest.raises(WorkspaceError, match="linked_path"):
        safe_path(workspace.root, "link/secret")


def test_runtime_enforces_host_write_permission(workspace):
    state = TaskState(user_request="write", workspace_id=uuid4(), task_type="generation")
    runtime = FileRuntime(workspace)
    call = ToolCall(id="one", name="write_file", arguments={"path": "new.py", "content": "x"})
    result = asyncio.run(runtime.execute(call, state))
    assert not result.success
    assert not (workspace.root / "new.py").exists()
    runtime = FileRuntime(workspace, allow_writes=True)
    result = asyncio.run(runtime.execute(call, state))
    assert result.success and result.revision == 1
    assert not asyncio.run(runtime.verify(state)).passed


def test_runtime_strict_args_and_delete_block(workspace):
    state = TaskState(user_request="write", workspace_id=uuid4(), task_type="generation")
    runtime = FileRuntime(workspace, allow_writes=True)
    bad = ToolCall(id="one", name="read_file", arguments={"path": "main.py", "extra": True})
    assert not asyncio.run(runtime.execute(bad, state)).success
    delete = ToolCall(
        id="two", name="delete_file", arguments={"path": "main.py", "expected_hash": "0" * 64}
    )
    assert asyncio.run(runtime.execute(delete, state)).blocked
    assert (workspace.root / "main.py").exists()


def test_overlapping_workspace_rejected(tmp_path):
    with pytest.raises(WorkspaceError, match="overlapping"):
        Workspace.create(tmp_path, tmp_path / "nested", Settings())


def test_no_final_newline_diff_is_well_formed(workspace):
    workspace.write_file("no-newline.py", "old")
    current = workspace.read_file("no-newline.py")
    change = workspace.edit_file("no-newline.py", current["hash"], "old", "new")
    assert "-old\n\\ No newline at end of file\n+new\n" in change["diff"]


def test_diff_header_like_content_cannot_bypass_limit(workspace):
    with pytest.raises(WorkspaceError, match="approval_required"):
        workspace.write_file("large.py", "+++content\n" * 501)


def test_concurrent_edits_have_one_winner(workspace):
    from concurrent.futures import ThreadPoolExecutor

    before = workspace.read_file("main.py")

    def edit(replacement):
        other = Workspace(workspace.task_dir, workspace.settings)
        try:
            other.edit_file("main.py", before["hash"], "a - b", replacement)
            return "ok"
        except WorkspaceError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["a + b", "a * b"]))
    assert sorted(results) == ["ok", "version_conflict"]


def test_windows_junction_rejected(workspace, tmp_path):
    import os
    import subprocess

    if os.name != "nt":
        pytest.skip("Windows-only reparse point test")
    link = workspace.root / "junction"
    # Only creates a junction; no shell deletion or computed destructive command.
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(tmp_path)], capture_output=True, timeout=10
    )
    if result.returncode:
        pytest.skip("Junction creation unavailable")
    try:
        with pytest.raises(WorkspaceError, match="linked_path"):
            safe_path(workspace.root, "junction/secret")
    finally:
        os.rmdir(link)  # Remove the junction itself, never its target.
