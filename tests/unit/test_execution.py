import asyncio
import json

import pytest

from zagugi.config import Settings
from zagugi.execution.docker import DockerExecutor, ExecutionError, ExecutionRequest

IMAGE = "sha256:" + "a" * 64


def test_stale_cleanup_requires_task_and_filters_owner(tmp_path):
    class CleanupDocker(DockerExecutor):
        async def _control(self, args):
            calls.append(args)
            return ("a" * 64 + "\n").encode() if args[0] == "ps" else b""

    calls = []
    settings = Settings(data_dir=tmp_path)
    with pytest.raises(ExecutionError, match="cleanup_requires_task_identity"):
        asyncio.run(CleanupDocker(settings).cleanup_stale())
    assert calls == []
    executor = CleanupDocker(settings, task_id="task-one")
    asyncio.run(executor.cleanup_stale())
    assert "label=zagugi.owner=" + executor.owner in calls[0]
    assert "label=zagugi.task=task-one" in calls[0]
    assert calls[1] == ["rm", "--force", "a" * 64]


class FakeDocker(DockerExecutor):
    def __init__(self, **kwargs):
        super().__init__(Settings(execution_image="approved:1", **kwargs))
        self.calls = []
        self.timeout = False
        self.cancel = False

    async def _process(self, args, **kwargs):
        self.calls.append(args)
        if args[0] == "image":
            return 0, IMAGE.encode(), b"", False
        if args[0] == "inspect":
            return 0, json.dumps({"Running": False, "ExitCode": 7}).encode(), b"", False
        if args[0] == "start":
            if self.timeout:
                raise TimeoutError
            if self.cancel:
                raise asyncio.CancelledError
            return 0, b"output", b"error", False
        return 0, b"", b"", False


def test_executor_uses_fixed_isolation_and_argv(tmp_path):
    executor = FakeDocker()
    result = asyncio.run(
        executor.run(tmp_path, ExecutionRequest(argv=("python", "-c", "print(';')")))
    )
    create = next(c for c in executor.calls if c[0] == "create")
    assert create[create.index("--network") + 1] == "none"
    assert create[create.index("--user") + 1] == "65534:65534"
    assert "--read-only" in create
    assert "readonly" in create[create.index("--mount") + 1]
    assert create[-2:] == ["-c", "print(';')"]
    assert IMAGE in create
    assert executor.calls[-1][0] == "rm"
    assert result.exit_code == 7


def test_timeout_removes_container(tmp_path):
    executor = FakeDocker()
    executor.timeout = True
    result = asyncio.run(executor.run(tmp_path, ExecutionRequest(argv=("python",))))
    assert result.timed_out
    assert executor.calls[-1][0] == "rm"


def test_cancellation_removes_container(tmp_path):
    executor = FakeDocker()
    executor.cancel = True
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(executor.run(tmp_path, ExecutionRequest(argv=("python",))))
    assert executor.calls[-1][0] == "rm"


def test_image_required_and_no_host_fallback(tmp_path):
    with pytest.raises(ExecutionError, match="not_configured"):
        asyncio.run(DockerExecutor(Settings()).run(tmp_path, ExecutionRequest(argv=("python",))))


def test_create_failure_still_cleans_up(tmp_path):
    class Failed(FakeDocker):
        async def _control(self, args):
            if args[0] == "create":
                raise ExecutionError("failed")
            return await super()._control(args)

    executor = Failed()
    with pytest.raises(ExecutionError):
        asyncio.run(executor.run(tmp_path, ExecutionRequest(argv=("python",))))
    assert executor.calls[-1][0] == "rm"


def test_invalid_mount_path_rejected_before_docker(tmp_path):
    executor = FakeDocker()
    directory = tmp_path / "comma,path"
    directory.mkdir()
    with pytest.raises(ExecutionError, match="invalid_mount"):
        asyncio.run(executor.run(directory, ExecutionRequest(argv=("python",))))
    assert executor.calls == []


def test_manifest_detects_new_files_before_execution(tmp_path):
    from zagugi.workspace.manager import Workspace
    from zagugi.workspace.paths import WorkspaceError

    source = tmp_path / "source"
    source.mkdir()
    workspace = Workspace.create(source, tmp_path / "task", Settings())
    (workspace.root / "injected.py").write_text("x=1")
    with workspace.lock, pytest.raises(WorkspaceError, match="external_change"):
        workspace.execution_manifest()


def test_manifest_rejects_secret_created_after_copy(tmp_path):
    from zagugi.workspace.manager import Workspace
    from zagugi.workspace.paths import WorkspaceError

    source = tmp_path / "source"
    source.mkdir()
    workspace = Workspace.create(source, tmp_path / "task", Settings())
    (workspace.root / ".env").write_text("PRIVATE=secret")
    with workspace.lock, pytest.raises(WorkspaceError, match="protected_path"):
        workspace.execution_manifest()
