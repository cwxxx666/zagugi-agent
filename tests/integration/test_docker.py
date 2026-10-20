"""Opt-in real container tests. No mock Docker and no remote model calls."""

import asyncio
import os
from uuid import uuid4

import pytest

from zagugi.agent.controller import Controller
from zagugi.agent.state import TaskState
from zagugi.config import Settings
from zagugi.execution.docker import DockerExecutor, ExecutionRequest
from zagugi.llm.base import AssistantTurn, ToolCall
from zagugi.llm.scripted import ScriptedProvider
from zagugi.storage.sqlite import SQLiteStore
from zagugi.tools.execution import CodingRuntime
from zagugi.workspace.manager import Workspace

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("ZAGUGI_DOCKER_TESTS") != "1",
        reason="Set ZAGUGI_DOCKER_TESTS=1 for real Docker tests",
    ),
]


@pytest.fixture
def environment(tmp_path):
    settings = Settings(
        execution_image=os.environ.get("ZAGUGI_EXECUTION_IMAGE", "zagugi-python:0.1"),
        docker_executable=os.environ.get("ZAGUGI_DOCKER_EXECUTABLE", "docker"),
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (source / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    workspace = Workspace.create(source, tmp_path / "task", settings)
    return workspace, DockerExecutor(settings), settings


def test_real_fail_edit_pass(environment):
    workspace, executor, _ = environment
    runtime = CodingRuntime(workspace, executor, allow_writes=True, allow_execution=True)
    state = TaskState(user_request="Fix add", workspace_id=uuid4(), task_type="debug")
    call = ToolCall(id="test1", name="run_tests", arguments={})
    failed = asyncio.run(runtime.execute(call, state))
    assert not failed.success and "failed" in failed.content
    file = workspace.read_file("calc.py")
    workspace.edit_file("calc.py", file["hash"], "a - b", "a + b")
    state = state.model_copy(update={"revision": 1, "changed_files": ("calc.py",)})
    passed = asyncio.run(runtime.execute(call, state))
    assert passed.verification_passed, passed.content
    state = state.model_copy(
        update={"last_verified_revision": 1, "verification_refs": (passed.artifact_ref,)}
    )
    assert asyncio.run(runtime.verify(state)).passed
    assert "a - b" in (workspace.task_dir.parent / "source" / "calc.py").read_text()


def test_real_isolation(environment):
    workspace, executor, _ = environment
    code = """import os, socket
assert os.getuid() == 65534
assert 'ZAGUGI_LLM_API_KEY' not in os.environ
for path in ['/workspace/injected.py', '/etc/injected']:
    try: open(path, 'w').write('bad')
    except OSError: pass
    else: raise AssertionError('filesystem writable')
try: socket.create_connection(('1.1.1.1', 443), timeout=1)
except OSError: pass
else: raise AssertionError('network enabled')
print('isolated')
"""
    result = asyncio.run(
        executor.run(workspace.root, ExecutionRequest(argv=("python", "-c", code)))
    )
    assert result.exit_code == 0, result.stderr
    assert "isolated" in result.stdout


def test_real_timeout_and_output_bound(environment):
    workspace, executor, settings = environment
    timed = asyncio.run(
        executor.run(
            workspace.root,
            ExecutionRequest(
                argv=("python", "-c", "import time; time.sleep(30)"), timeout_seconds=1
            ),
        )
    )
    assert timed.timed_out
    output = asyncio.run(
        executor.run(
            workspace.root, ExecutionRequest(argv=("python", "-c", "print('x' * 2000000)"))
        )
    )
    assert output.output_truncated
    assert (
        len(output.stdout.encode()) + len(output.stderr.encode())
        <= settings.max_command_output_bytes
    )


def test_real_no_tests_is_not_pass(environment):
    workspace, executor, _ = environment
    runtime = CodingRuntime(workspace, executor, allow_execution=True)
    state = TaskState(user_request="Test", workspace_id=uuid4(), task_type="testing")
    result = asyncio.run(
        runtime.execute(
            ToolCall(id="one", name="run_tests", arguments={"targets": ["calc.py"]}), state
        )
    )
    assert not result.verification_passed
    assert '"exit_code": 5' in result.content


def test_real_controller_debug_loop(environment, tmp_path):
    workspace, executor, settings = environment

    def turn(id, name, arguments):
        return AssistantTurn(
            finish_reason="tool_calls",
            tool_calls=(ToolCall(id=id, name=name, arguments=arguments),),
        )

    file = workspace.read_file("calc.py")
    provider = ScriptedProvider(
        [
            turn(
                "plan",
                "submit_plan",
                {
                    "task_type": "debug",
                    "steps": ["Reproduce", "Fix", "Test"],
                    "acceptance_criteria": ["Addition test passes"],
                },
            ),
            turn("test-before", "run_tests", {}),
            turn(
                "edit",
                "edit_file",
                {
                    "path": "calc.py",
                    "expected_hash": file["hash"],
                    "old_text": "a - b",
                    "new_text": "a + b",
                },
            ),
            turn("test-after", "run_tests", {}),
            AssistantTurn(content="Fixed addition and passed the test.", finish_reason="stop"),
        ]
    )
    store = SQLiteStore(tmp_path / "tasks.db")
    store.initialize()
    task = store.create("Fix addition", uuid4())
    runtime = CodingRuntime(workspace, executor, allow_writes=True, allow_execution=True)
    result = asyncio.run(Controller(settings, store, provider, runtime).run(task.id))
    assert result.status == "succeeded", result.final_result
    assert result.last_verified_revision == result.revision == 1
    assert result.limitations  # Scripted model, real tools and real containers.


def test_real_cancellation_removes_container(environment):
    workspace, executor, _ = environment
    names = []
    original = executor._control

    async def tracked(args):
        result = await original(args)
        if args[0] == "create":
            names.append(args[args.index("--name") + 1])
        return result

    executor._control = tracked

    async def exercise():
        task = asyncio.create_task(
            executor.run(
                workspace.root,
                ExecutionRequest(argv=("python", "-c", "import time; time.sleep(30)")),
            )
        )
        for _ in range(100):
            if names:
                break
            await asyncio.sleep(0.1)
        assert names, "Container was not created in time"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        output = await executor._control(["ps", "-aq", "--filter", "name=^/" + names[0] + "$"])
        assert output.strip() == b""

    asyncio.run(exercise())


def test_service_entrypoint_real_debug_loop(environment, tmp_path):
    from zagugi.service import TaskService

    workspace, _, base_settings = environment
    source = workspace.task_dir.parent / "source"
    settings = base_settings.model_copy(update={"data_dir": tmp_path / "service"})

    def turn(key, name, args):
        return AssistantTurn(
            finish_reason="tool_calls", tool_calls=(ToolCall(id=key, name=name, arguments=args),)
        )

    import hashlib

    expected = hashlib.sha256((source / "calc.py").read_bytes()).hexdigest()

    def factory():
        return ScriptedProvider(
            [
                turn(
                    "plan",
                    "submit_plan",
                    {
                        "task_type": "debug",
                        "steps": ["Reproduce", "Repair", "Test"],
                        "acceptance_criteria": ["Addition passes"],
                    },
                ),
                turn("before", "run_tests", {}),
                turn(
                    "edit",
                    "edit_file",
                    {
                        "path": "calc.py",
                        "expected_hash": expected,
                        "old_text": "a - b",
                        "new_text": "a + b",
                    },
                ),
                turn("after", "run_tests", {}),
                AssistantTurn(content="Repaired and tested.", finish_reason="stop"),
            ]
        )

    async def exercise():
        service = TaskService(settings, provider_factory=factory)
        await service.start()
        try:
            registered = service.register(source)
            from uuid import UUID

            task = await service.submit(
                UUID(registered["id"]), "Fix addition", allow_writes=True, allow_execution=True
            )
            result = await service.wait(task.id)
            assert result.status == "succeeded", result.final_result
            assert "+    return a + b" in service.diff(task.id)["diff"]
            assert "a - b" in (source / "calc.py").read_text()
        finally:
            await service.close()

    asyncio.run(exercise())
