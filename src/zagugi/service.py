"""Single-user task service shared by API and CLI; one bounded worker."""

import asyncio
import json
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from uuid import UUID, uuid4

from filelock import FileLock

from zagugi.agent.controller import Controller, Verification
from zagugi.agent.state import TERMINAL
from zagugi.config import Settings
from zagugi.execution.docker import DockerExecutor
from zagugi.llm.compatible import CompatibleProvider
from zagugi.security.approvals import ApprovalError, ApprovalStore
from zagugi.storage.sqlite import SQLiteStore
from zagugi.tools.execution import CodingRuntime
from zagugi.workspace.actions import WorkspaceActions
from zagugi.workspace.apply import ApplyService
from zagugi.workspace.manager import Workspace, atomic_write
from zagugi.workspace.paths import safe_path


class ServiceError(ValueError):
    pass


class ManagedRuntime(CodingRuntime):
    def __init__(self, workspace, executor, approvals, **kwargs):
        super().__init__(workspace, executor, **kwargs)
        self.approvals = approvals
        self.read_succeeded = False

    async def execute(self, call, state):
        result = await super().execute(call, state)
        if call.name in {"read_file", "search_code", "list_files"} and result.success:
            self.read_succeeded = True
        if result.blocked and result.content == "approval_required":
            actions = WorkspaceActions(self.workspace, self.approvals)
            proposal = actions.prepare(state.id, call.name, call.arguments)
            record = proposal["approval"]
            atomic_write(
                self.workspace.metadata / ("approval-" + record["id"] + ".json"),
                json.dumps(proposal, ensure_ascii=False).encode(),
            )
            return result.model_copy(update={"pending_approval_id": UUID(record["id"])})
        return result

    async def verify(self, state):
        if state.task_type == "explanation" and not state.changed_files:
            return Verification(
                passed=self.read_succeeded,
                summary="Read-only explanation; factual correctness not independently scored",
            )
        return await super().verify(state)


class TaskService:
    def __init__(self, settings: Settings, *, provider_factory: Callable | None = None):
        self.settings = settings
        self.root = settings.data_dir
        self.store = SQLiteStore(self.root / "tasks.db")
        self.approvals = ApprovalStore(self.root / "approvals.db")
        self.provider_factory = provider_factory or (lambda: CompatibleProvider(settings))
        self.lock = FileLock(str(self.root / "service.lock"), timeout=0, thread_local=False)
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=32)
        self.registry = {"workspaces": {}, "tasks": {}}
        self.active = None
        self.active_id = None
        self.worker = None
        self.scheduled: set[UUID] = set()

    async def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock.acquire()
        try:
            self.store.initialize()
            self.approvals.initialize()
            registry = self.root / "registry.json"
            if registry.exists():
                self.registry = json.loads(registry.read_text(encoding="utf-8"))
            self.store.recover_interrupted(preserve_waiting=True)
            self.worker = asyncio.create_task(self._worker())
        except BaseException:
            self.lock.release()
            raise

    async def close(self):
        if self.active:
            self.active.cancel()
            with suppress(asyncio.CancelledError):
                await self.active
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker
        self.worker = None
        self.lock.release()

    def _persist(self):
        atomic_write(self.root / "registry.json", json.dumps(self.registry).encode())

    def register(self, path: Path) -> dict:
        path = path.absolute()
        safe_path(path, ".", allow_root=True)
        if not path.is_dir():
            raise ServiceError("workspace_not_directory")
        if self.root.resolve().is_relative_to(path.resolve()) or path.resolve().is_relative_to(
            self.root.resolve()
        ):
            raise ServiceError("workspace_overlaps_service_data")
        canonical = str(path.resolve())
        for key, value in self.registry["workspaces"].items():
            if value == canonical:
                return {"id": key, "path": value}
        key = uuid4().hex
        self.registry["workspaces"][key] = canonical
        self._persist()
        return {"id": key, "path": canonical}

    def _workspace(self, task_id: UUID) -> Workspace:
        config = self.registry["tasks"].get(task_id.hex)
        if config is None:
            raise ServiceError("task_workspace_not_registered")
        return Workspace(self.root / "workcopies" / config["copy_id"], self.settings)

    def _ensure_idle(self, task_id):
        if task_id in self.scheduled:
            raise ServiceError("task_is_running_or_queued")

    async def submit(
        self, workspace_id: UUID, request: str, *, allow_writes=False, allow_execution=False
    ):
        if self.queue.full():
            raise ServiceError("task_queue_full")
        path = self.registry["workspaces"].get(workspace_id.hex)
        if path is None:
            raise ServiceError("workspace_not_registered")
        if not request.strip() or len(request) > 50000:
            raise ServiceError("invalid_request")
        copy_id = uuid4().hex
        # Serialized on the event loop in this single-user MVP. No cancellable background copy.
        Workspace.create(Path(path), self.root / "workcopies" / copy_id, self.settings)
        task = self.store.create(request, workspace_id)
        self.registry["tasks"][task.id.hex] = {
            "copy_id": copy_id,
            "allow_writes": allow_writes,
            "allow_execution": allow_execution,
        }
        self._persist()
        self._schedule(task.id, False)
        return task

    def _schedule(self, task_id, resume):
        self._ensure_idle(task_id)
        self.queue.put_nowait((task_id, resume))
        self.scheduled.add(task_id)

    async def _worker(self):
        while True:
            task_id, resume = await self.queue.get()
            try:
                current = self.store.get(task_id)
                if current.status in TERMINAL:
                    continue
                self.active_id = task_id
                self.active = asyncio.create_task(self._run(task_id, resume))
                try:
                    await self.active
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
            finally:
                self.active = None
                self.active_id = None
                self.scheduled.discard(task_id)
                self.queue.task_done()

    async def _run(self, task_id, resume):
        provider = None
        try:
            provider = self.provider_factory()
            config = self.registry["tasks"][task_id.hex]
            runtime = ManagedRuntime(
                self._workspace(task_id),
                DockerExecutor(self.settings, task_id=task_id.hex),
                self.approvals,
                allow_writes=config["allow_writes"],
                allow_execution=config["allow_execution"],
            )
            await Controller(self.settings, self.store, provider, runtime).run(
                task_id, resume=resume
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            state = self.store.get(task_id)
            if state.status not in TERMINAL:
                self.store.update(
                    task_id,
                    expected_version=state.version,
                    changes={
                        "status": "failed",
                        "pending_approval_id": None,
                        "pending_question": None,
                        "final_result": (
                            "Service failed; check provider and workspace configuration"
                        ),
                    },
                    event_type="task.failed",
                    summary="Service execution failed",
                )
        finally:
            if provider:
                with suppress(Exception):
                    await provider.aclose()

    async def wait(self, task_id: UUID):
        while task_id in self.scheduled:
            await asyncio.sleep(0.05)
        return self.store.get(task_id)

    async def cancel(self, task_id: UUID):
        state = self.store.get(task_id)
        if state.status in TERMINAL:
            return state
        if self.active_id == task_id and self.active:
            self.active.cancel()
            with suppress(asyncio.CancelledError):
                await self.active
            state = self.store.get(task_id)
        state = self.store.update(
            task_id,
            expected_version=state.version,
            changes={"status": "cancelling", "pending_approval_id": None, "pending_question": None},
            event_type="task.cancelling",
            summary="Cancellation requested",
        )
        return self.store.update(
            task_id,
            expected_version=state.version,
            changes={
                "status": "cancelled",
                "final_result": "Cancelled; review runtime cleanup if interrupted",
            },
            event_type="task.cancelled",
            summary="Task cancelled",
        )

    async def resume(self, task_id: UUID):
        self._ensure_idle(task_id)
        state = self.store.get(task_id)
        if state.status != "interrupted":
            raise ServiceError("only_interrupted_tasks_can_resume")
        if self.registry["tasks"][task_id.hex]["allow_execution"]:
            await DockerExecutor(self.settings, task_id=task_id.hex).cleanup_stale()
        workspace = self._workspace(task_id)
        with workspace.lock:
            workspace.execution_manifest()
            summary = workspace.summary()
        if summary["revision"] != state.revision:
            raise ServiceError("workspace_state_conflict_requires_review")
        self._schedule(task_id, True)
        return state

    def diff(self, task_id: UUID):
        self._ensure_idle(task_id)
        return self._workspace(task_id).diff()

    def answer(self, task_id: UUID, answer: str):
        self._ensure_idle(task_id)
        state = self.store.get(task_id)
        if state.status != "waiting_input":
            raise ServiceError("task_not_waiting_input")
        if not answer.strip() or len(answer) > 4000:
            raise ServiceError("invalid_answer")
        if self.queue.full():
            raise ServiceError("task_queue_full")
        state = self.store.update(
            task_id,
            expected_version=state.version,
            changes={
                "status": "planning",
                "pending_question": None,
                "constraints": (
                    *state.constraints,
                    f"Clarification: {state.pending_question}\nAnswer: {answer}",
                ),
            },
            event_type="input.received",
            summary="User clarification received; replanning",
        )
        self._schedule(task_id, True)
        return state

    def approval(self, task_id: UUID):
        state = self.store.get(task_id)
        if state.status != "waiting_approval":
            raise ServiceError("task_not_waiting_approval")
        key = state.pending_approval_id.hex
        workspace = self._workspace(task_id)
        return json.loads(
            (workspace.metadata / ("approval-" + key + ".json")).read_text(encoding="utf-8")
        )

    def decide(self, task_id: UUID, approval_id: UUID, digest: str, approved: bool):
        self._ensure_idle(task_id)
        state = self.store.get(task_id)
        if state.status != "waiting_approval" or state.pending_approval_id != approval_id:
            raise ServiceError("approval_not_pending_for_task")
        if self.queue.full():
            raise ServiceError("task_queue_full")
        self.approvals.decide(approval_id.hex, expected_digest=digest, approved=approved)
        workspace = self._workspace(task_id)
        note = "User rejected the proposed operation; do not repeat it without new information."
        if approved:
            try:
                WorkspaceActions(workspace, self.approvals).execute(task_id, approval_id.hex)
                note = "User approved the concrete file change; it was applied to the workcopy."
            except Exception:
                self.store.update(
                    task_id,
                    expected_version=state.version,
                    changes={"status": "interrupted", "pending_approval_id": None},
                    event_type="approval.interrupted",
                    summary="Approved operation requires review",
                )
                raise
        summary = workspace.summary()
        state = self.store.update(
            task_id,
            expected_version=state.version,
            changes={
                "status": "running",
                "pending_approval_id": None,
                "revision": summary["revision"],
                "changed_files": tuple(summary["changed_files"]),
                "last_verified_revision": None,
                "limitations": (*state.limitations, note),
            },
            event_type="approval.decided",
            summary=note,
        )
        self._schedule(task_id, True)
        return state

    def prepare_apply(self, task_id: UUID, application_id: str | None = None):
        self._ensure_idle(task_id)
        self.store.get(task_id)
        service = ApplyService(self._workspace(task_id), self.approvals, self.root / "locks")
        return (
            service.prepare_rollback(task_id, application_id)
            if application_id
            else service.prepare(task_id)
        )

    def apply(self, task_id: UUID, approval_id: UUID, digest: str):
        self._ensure_idle(task_id)
        record = self.approvals.get(approval_id.hex)
        if record["binding"]["task_id"] != str(task_id) or record["binding"]["action"] not in {
            "apply",
            "rollback",
        }:
            raise ApprovalError("wrong_application_approval")
        self.approvals.decide(approval_id.hex, expected_digest=digest, approved=True)
        return ApplyService(self._workspace(task_id), self.approvals, self.root / "locks").execute(
            task_id, approval_id.hex
        )
