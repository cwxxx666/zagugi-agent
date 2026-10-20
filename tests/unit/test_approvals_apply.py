from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from zagugi.config import Settings
from zagugi.security.approvals import ApprovalError, ApprovalStore
from zagugi.workspace.actions import WorkspaceActions
from zagugi.workspace.apply import ApplyService
from zagugi.workspace.manager import Workspace
from zagugi.workspace.paths import WorkspaceError


@pytest.fixture
def env(tmp_path):
    source = tmp_path / "original"
    source.mkdir()
    (source / "a.py").write_text("a=1\n")
    (source / "b.py").write_text("b=1\n")
    workspace = Workspace.create(source, tmp_path / "task", Settings())
    approvals = ApprovalStore(tmp_path / "approvals.db")
    approvals.initialize()
    service = ApplyService(workspace, approvals, tmp_path / "locks")
    return source, workspace, approvals, service, uuid4()


def approve(approvals, proposal):
    record = proposal["approval"]
    approvals.decide(record["id"], expected_digest=record["digest"], approved=True)
    return record["id"]


def edit(workspace, path="a.py", old="1", new="2"):
    workspace.edit_file(path, workspace.read_file(path)["hash"], old, new)


def test_approval_required_and_one_use(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    proposal = service.prepare(task)
    assert "+a=2" in proposal["diff"]
    with pytest.raises(ApprovalError):
        service.execute(task, proposal["approval"]["id"])
    assert "a=1" in (source / "a.py").read_text()
    key = approve(approvals, proposal)
    journal = service.execute(task, key)
    assert journal["status"] == "applied"
    assert (source / "a.py").read_text() == "a=2\n"
    assert approvals.get(key)["status"] == "consumed"
    with pytest.raises((ApprovalError, WorkspaceError)):
        service.execute(task, key)


def test_apply_and_approved_rollback(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    workspace.write_file("new.py", "new\n")
    applied = service.execute(task, approve(approvals, service.prepare(task)))
    proposal = service.prepare_rollback(task, applied["id"])
    assert "-a=2" in proposal["diff"]
    service.execute(task, approve(approvals, proposal))
    assert (source / "a.py").read_text() == "a=1\n"
    assert not (source / "new.py").exists()
    with pytest.raises(WorkspaceError, match="not_applied"):
        service.prepare_rollback(task, applied["id"])


def test_source_drift_does_not_consume_approval(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    (source / "a.py").write_text("user change")
    with pytest.raises(WorkspaceError, match="source_conflict"):
        service.execute(task, key)
    assert approvals.get(key)["status"] == "approved"
    assert (source / "a.py").read_text() == "user change"


def test_workspace_revision_invalidates_approval(env):
    _, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    edit(workspace, old="2", new="3")
    with pytest.raises(ApprovalError):
        service.execute(task, key)


def test_other_task_cannot_use_approval(env):
    _, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    with pytest.raises(ApprovalError, match="binding"):
        service.execute(uuid4(), key)


def test_rejection_and_expiry(env):
    _, workspace, approvals, service, task = env
    edit(workspace)
    record = service.prepare(task)["approval"]
    approvals.decide(record["id"], expected_digest=record["digest"], approved=False)
    with pytest.raises(ApprovalError):
        service.execute(task, record["id"])
    key = approve(approvals, service.prepare(task))
    approvals.clock = lambda: 10**12
    with pytest.raises(ApprovalError, match="expired"):
        service.execute(task, key)


def test_concurrent_consumption_one_winner(env):
    _, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    binding = approvals.get(key)["binding"]

    def consume():
        try:
            approvals.consume(key, binding)
            return "ok"
        except ApprovalError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(consume) for _ in range(2)]
        assert sorted(f.result() for f in futures) == ["ok", "rejected"]


def test_partial_failure_restores_prior_files(env, monkeypatch):
    source, workspace, approvals, service, task = env
    edit(workspace)
    edit(workspace, "b.py")
    key = approve(approvals, service.prepare(task))
    original = service._write

    def failing(root, change):
        if change["path"] == "b.py":
            raise OSError("injected disk error")
        original(root, change)

    monkeypatch.setattr(service, "_write", failing)
    with pytest.raises(WorkspaceError, match="failed_requires_review"):
        service.execute(task, key)
    assert (source / "a.py").read_text() == "a=1\n"
    assert (workspace.metadata / "apply-pending.json").exists()
    assert approvals.get(key)["status"] == "consumed"
    with pytest.raises(WorkspaceError, match="interrupted"):
        service.prepare(task)


def test_rollback_preserves_user_changes(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    applied = service.execute(task, approve(approvals, service.prepare(task)))
    (source / "a.py").write_text("user new work")
    with pytest.raises(WorkspaceError, match="source_conflict"):
        service.prepare_rollback(task, applied["id"])
    assert (source / "a.py").read_text() == "user new work"


def test_approved_delete_and_large_write(env):
    source, workspace, approvals, service, task = env
    actions = WorkspaceActions(workspace, approvals)
    proposal = actions.prepare(
        task, "delete_file", {"path": "a.py", "expected_hash": workspace.read_file("a.py")["hash"]}
    )
    actions.execute(task, approve(approvals, proposal))
    assert not (workspace.root / "a.py").exists()
    assert (source / "a.py").exists()
    proposal = actions.prepare(task, "write_file", {"path": "big.py", "content": "x\n" * 600})
    actions.execute(task, approve(approvals, proposal))
    assert (workspace.root / "big.py").exists()
    applied = service.execute(task, approve(approvals, service.prepare(task)))
    assert not (source / "a.py").exists()
    service.execute(task, approve(approvals, service.prepare_rollback(task, applied["id"])))
    assert (source / "a.py").read_text() == "a=1\n"


def test_decision_requires_reviewed_digest(env):
    _, workspace, approvals, service, task = env
    edit(workspace)
    record = service.prepare(task)["approval"]
    with pytest.raises(ApprovalError):
        approvals.decide(record["id"], expected_digest="wrong", approved=True)
    assert approvals.get(record["id"])["status"] == "pending"


def test_approved_file_action_invalidated_by_another_edit(env):
    _, workspace, approvals, _, task = env
    actions = WorkspaceActions(workspace, approvals)
    proposal = actions.prepare(
        task, "delete_file", {"path": "a.py", "expected_hash": workspace.read_file("a.py")["hash"]}
    )
    key = approve(approvals, proposal)
    edit(workspace, "b.py")
    with pytest.raises(ApprovalError, match="binding"):
        actions.execute(task, key)
    assert (workspace.root / "a.py").exists()


def test_recovery_never_overwrites_new_user_edit(env, monkeypatch):
    import json

    source, workspace, approvals, service, task = env
    edit(workspace)
    edit(workspace, "b.py")
    key = approve(approvals, service.prepare(task))
    original = service._write

    def failing(root, change):
        if change["path"] == "b.py":
            (source / "a.py").write_text("concurrent user work")
            raise OSError("disk failure")
        original(root, change)

    monkeypatch.setattr(service, "_write", failing)
    with pytest.raises(WorkspaceError):
        service.execute(task, key)
    assert (source / "a.py").read_text() == "concurrent user work"
    pending = json.loads((workspace.metadata / "apply-pending.json").read_text())
    assert "a.py" in pending["restoration_conflicts"]


def test_snapshot_corruption_blocks_application(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    current_hash = workspace.read_file("a.py")["hash"]
    (workspace.metadata / "blobs" / current_hash).write_text("corrupt")
    with pytest.raises(WorkspaceError, match="snapshot_corrupt"):
        service.execute(task, key)
    assert (source / "a.py").read_text() == "a=1\n"


def test_unrelated_original_change_is_preserved(env):
    source, workspace, approvals, service, task = env
    edit(workspace)
    key = approve(approvals, service.prepare(task))
    (source / "b.py").write_text("user work elsewhere")
    service.execute(task, key)
    assert (source / "b.py").read_text() == "user work elsewhere"


def test_approval_database_reopens_and_rejects_unknown_schema(env):
    import sqlite3
    from contextlib import closing

    _, workspace, approvals, service, task = env
    edit(workspace)
    record = service.prepare(task)["approval"]
    reopened = ApprovalStore(approvals.path)
    reopened.initialize()
    assert reopened.get(record["id"]) == record
    with closing(sqlite3.connect(approvals.path)) as conn, conn:
        conn.execute("PRAGMA user_version=99")
    with pytest.raises(ApprovalError, match="unsupported"):
        reopened.initialize()
