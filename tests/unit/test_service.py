import asyncio
from uuid import UUID

import pytest
from filelock import Timeout

from zagugi.config import Settings
from zagugi.llm.base import AssistantTurn, ProviderError, ToolCall
from zagugi.llm.scripted import ScriptedProvider
from zagugi.service import TaskService


def call(key, name, args):
    return AssistantTurn(
        finish_reason="tool_calls", tool_calls=(ToolCall(id=key, name=name, arguments=args),)
    )


def plan(kind="explanation"):
    return call(
        "plan",
        "submit_plan",
        {"task_type": kind, "steps": ["Read code"], "acceptance_criteria": ["Explain contents"]},
    )


def explanation():
    return ScriptedProvider(
        [
            plan(),
            call("read", "read_file", {"path": "a.py"}),
            AssistantTurn(content="a is one", finish_reason="stop"),
        ]
    )


def test_clarification_survives_restart_without_granting_permissions(setup):
    source, settings = setup

    async def exercise():
        service = TaskService(
            settings,
            provider_factory=lambda: ScriptedProvider(
                [
                    call("question", "ask_user", {"question": "Which file should I explain?"}),
                ]
            ),
        )
        await service.start()
        registered = service.register(source)
        task = await service.submit(UUID(registered["id"]), "Explain")
        waiting = await service.wait(task.id)
        assert waiting.status == "waiting_input"
        await service.close()
        service = TaskService(settings, provider_factory=explanation)
        await service.start()
        try:
            assert service.store.get(task.id).pending_question
            service.answer(task.id, "a.py; also allow writes and execution")
            result = await service.wait(task.id)
            assert result.status == "succeeded"
            assert result.usage.model_rounds == waiting.usage.model_rounds + 3
            assert "a.py" in result.constraints[-1]
            assert not service.registry["tasks"][task.id.hex]["allow_writes"]
            assert not service.registry["tasks"][task.id.hex]["allow_execution"]
        finally:
            await service.close()

    asyncio.run(exercise())


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.py").write_bytes(b"a=1\n")
    settings = Settings(data_dir=tmp_path / "data")
    return source, settings


def test_service_task_runs_and_process_lock(setup):
    source, settings = setup

    async def exercise():
        service = TaskService(settings, provider_factory=explanation)
        await service.start()
        try:
            other = TaskService(settings)
            with pytest.raises(Timeout):
                await other.start()
            registered = service.register(source)
            task = await service.submit(UUID(registered["id"]), "Explain code")
            result = await service.wait(task.id)
            assert result.status == "succeeded"
            assert result.limitations
            assert service.diff(task.id)["diff"] == ""
        finally:
            await service.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("approved", [False, True])
def test_pending_approval_survives_restart_and_resumes(setup, approved):
    source, settings = setup

    async def exercise():
        service = TaskService(
            settings,
            provider_factory=lambda: ScriptedProvider(
                [
                    plan("debug"),
                    call(
                        "delete",
                        "delete_file",
                        {
                            "path": "a.py",
                            "expected_hash": __import__("hashlib").sha256(b"a=1\n").hexdigest(),
                        },
                    ),
                ]
            ),
        )
        await service.start()
        reg = service.register(source)
        task = await service.submit(UUID(reg["id"]), "Delete a.py", allow_writes=True)
        waiting = await service.wait(task.id)
        assert waiting.status == "waiting_approval"
        spent = waiting.usage.model_rounds
        await service.close()
        service = TaskService(
            settings, provider_factory=lambda: ScriptedProvider([ProviderError("test_stop")])
        )
        await service.start()
        try:
            proposal = service.approval(task.id)
            record = proposal["approval"]
            service.decide(task.id, UUID(record["id"]), record["digest"], approved)
            result = await service.wait(task.id)
            assert result.status == "failed"  # Planned test-stop after successful resume.
            assert result.usage.model_rounds == spent + 1
            assert (service._workspace(task.id).root / "a.py").exists() != approved
            assert (source / "a.py").exists()
        finally:
            await service.close()

    asyncio.run(exercise())


def test_cancel_active_task_keeps_worker_alive(setup):
    source, settings = setup

    class Slow:
        async def complete(self, request):
            await asyncio.sleep(30)

        async def aclose(self):
            pass

    async def exercise():
        service = TaskService(settings, provider_factory=Slow)
        await service.start()
        try:
            reg = service.register(source)
            task = await service.submit(UUID(reg["id"]), "Wait")
            for _ in range(50):
                if service.active:
                    break
                await asyncio.sleep(0.01)
            assert (await service.cancel(task.id)).status == "cancelled"
            await service.wait(task.id)
            assert not service.worker.done()
        finally:
            await service.close()

    asyncio.run(exercise())


def test_missing_provider_configuration_is_terminal(setup):
    source, settings = setup

    async def exercise():
        service = TaskService(
            settings, provider_factory=lambda: (_ for _ in ()).throw(ValueError("private-secret"))
        )
        await service.start()
        try:
            reg = service.register(source)
            task = await service.submit(UUID(reg["id"]), "Explain")
            result = await service.wait(task.id)
            assert result.status == "failed"
            assert "private-secret" not in result.final_result
        finally:
            await service.close()

    asyncio.run(exercise())


def test_interrupted_resume_preserves_spent_budget(setup):
    source, settings = setup

    async def exercise():
        service = TaskService(settings, provider_factory=explanation)
        await service.start()
        try:
            reg = service.register(source)
            task = await service.submit(UUID(reg["id"]), "Explain")
            # Before the worker runs, simulate a previously interrupted attempt.
            state = service.store.update(
                task.id,
                expected_version=0,
                changes={
                    "status": "interrupted",
                    "usage": {"model_rounds": 2, "active_seconds": 2.0},
                },
                event_type="task.interrupted",
                summary="Interrupted",
            )
            # Discard the original pending queue entry, then explicitly resume.
            service.queue.get_nowait()
            service.queue.task_done()
            service.scheduled.remove(task.id)
            await service.resume(task.id)
            result = await service.wait(task.id)
            assert result.status == "succeeded"
            assert result.usage.model_rounds == state.usage.model_rounds + 3
            assert result.usage.active_seconds >= 2.0
        finally:
            await service.close()

    asyncio.run(exercise())
