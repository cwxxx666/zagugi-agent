"""Local-only FastAPI surface over TaskService."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from filelock import Timeout
from pydantic import BaseModel, ConfigDict, Field

from zagugi.agent.state import TERMINAL
from zagugi.config import ConfigurationError, Settings
from zagugi.security.approvals import ApprovalError
from zagugi.service import ServiceError, TaskService
from zagugi.storage.sqlite import StoreError, TaskNotFound
from zagugi.workspace.paths import WorkspaceError


class LocalGuard:
    def __init__(self, app, token):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        host = headers.get(b"host", b"").split(b":", 1)[0].lower()
        if host not in {b"localhost", b"127.0.0.1"} or b"origin" in headers:
            return await JSONResponse({"error": "local_clients_only"}, status_code=403)(
                scope, receive, send
            )
        if not secrets.compare_digest(headers.get(b"authorization", b""), b"Bearer " + self.token):
            return await JSONResponse({"error": "authentication_required"}, status_code=401)(
                scope, receive, send
            )
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > 1024 * 1024:
                return await JSONResponse({"error": "body_too_large"}, status_code=413)(
                    scope, receive, send
                )
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceInput(Input):
    path: str = Field(min_length=1, max_length=4096)


class TaskInput(Input):
    workspace_id: UUID
    request: str = Field(min_length=1, max_length=50000)
    allow_writes: bool = Field(default=False, strict=True)
    allow_execution: bool = Field(default=False, strict=True)


class Decision(Input):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved: bool = Field(strict=True)


class ApplyInput(Input):
    approval_id: UUID
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class RollbackInput(Input):
    application_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class AnswerInput(Input):
    answer: str = Field(min_length=1, max_length=4000)


def create_app(settings: Settings | None = None, *, service: TaskService | None = None) -> FastAPI:
    settings = settings or Settings()
    if not settings.api_token or len(settings.api_token.get_secret_value()) < 32:
        raise ConfigurationError("Set ZAGUGI_API_TOKEN to a random token of at least 32 characters")
    service = service or TaskService(settings)

    @asynccontextmanager
    async def lifespan(app):
        await service.start()
        try:
            yield
        finally:
            await service.close()

    app = FastAPI(title="zagugi Agent", version="0.1.0", lifespan=lifespan)
    app.add_middleware(LocalGuard, token=settings.api_token.get_secret_value())

    async def safe_error(request: Request, error: Exception):
        status = 404 if isinstance(error, TaskNotFound) else 409
        return JSONResponse({"error": type(error).__name__}, status_code=status)

    for kind in (
        ServiceError,
        ApprovalError,
        WorkspaceError,
        StoreError,
        Timeout,
        OSError,
        ValueError,
    ):
        app.add_exception_handler(kind, safe_error)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, error):
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    @app.get("/health")
    async def health():
        return {"status": "ok", "worker_running": not service.worker.done()}

    @app.post("/workspaces", status_code=201)
    async def register(body: WorkspaceInput):
        return service.register(Path(body.path))

    @app.post("/tasks", status_code=202)
    async def submit(body: TaskInput):
        return await service.submit(
            body.workspace_id,
            body.request,
            allow_writes=body.allow_writes,
            allow_execution=body.allow_execution,
        )

    @app.get("/tasks")
    async def tasks(limit: int = 100, offset: int = 0):
        return service.store.list_tasks(limit=limit, offset=offset)

    @app.get("/tasks/{task_id}")
    async def status(task_id: UUID):
        return service.store.get(task_id)

    @app.get("/tasks/{task_id}/events")
    async def events(task_id: UUID, after: int = 0, limit: int = 100):
        return service.store.events(task_id, after=after, limit=limit)

    @app.get("/tasks/{task_id}/stream")
    async def stream(task_id: UUID, request: Request, after: int = 0):
        service.store.get(task_id)
        raw_cursor = request.headers.get("last-event-id", str(after))
        cursor = int(raw_cursor)
        if cursor < 0:
            raise ServiceError("invalid_cursor")

        async def generate():
            nonlocal cursor
            while not await request.is_disconnected():
                page = service.store.events(task_id, after=cursor)
                for event in page:
                    cursor = event.sequence
                    yield f"id: {cursor}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"
                state = service.store.get(task_id)
                if (
                    state.status in TERMINAL | {"waiting_approval", "waiting_input", "interrupted"}
                    and cursor >= state.last_event_sequence
                ):
                    return
                if not page:
                    yield ": heartbeat\n\n"
                    await asyncio.sleep(0.5)

        return StreamingResponse(generate(), media_type="text/event-stream")

    @app.post("/tasks/{task_id}/cancel")
    async def cancel(task_id: UUID):
        return await service.cancel(task_id)

    @app.post("/tasks/{task_id}/resume", status_code=202)
    async def resume(task_id: UUID):
        return await service.resume(task_id)

    @app.get("/tasks/{task_id}/diff")
    async def diff(task_id: UUID):
        return service.diff(task_id)

    @app.post("/tasks/{task_id}/input", status_code=202)
    async def answer(task_id: UUID, body: AnswerInput):
        return service.answer(task_id, body.answer)

    @app.get("/tasks/{task_id}/approval")
    async def approval(task_id: UUID):
        return service.approval(task_id)

    @app.post("/tasks/{task_id}/approvals/{approval_id}", status_code=202)
    async def decide(task_id: UUID, approval_id: UUID, body: Decision):
        return service.decide(task_id, approval_id, body.digest, body.approved)

    @app.post("/tasks/{task_id}/apply/preview")
    async def preview(task_id: UUID):
        return service.prepare_apply(task_id)

    @app.post("/tasks/{task_id}/rollback/preview")
    async def rollback(task_id: UUID, body: RollbackInput):
        return service.prepare_apply(task_id, body.application_id)

    @app.post("/tasks/{task_id}/apply")
    async def apply(task_id: UUID, body: ApplyInput):
        return service.apply(task_id, body.approval_id, body.digest)

    @app.get("/tasks/{task_id}/artifacts/{artifact_id}")
    async def artifact(task_id: UUID, artifact_id: UUID):
        workspace = service._workspace(task_id)
        # IDs only, never arbitrary filesystem paths. Logs may contain user code.
        file = workspace.metadata / "runs" / (artifact_id.hex + ".json")
        if file.stat().st_size > settings.max_artifact_bytes:
            raise ServiceError("artifact_too_large")
        import json

        return json.loads(file.read_text(encoding="utf-8"))

    return app
