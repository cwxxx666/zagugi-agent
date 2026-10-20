"""Local CLI; the server and standalone CLI share TaskService and its process lock."""

import asyncio
import json
from pathlib import Path
from uuid import UUID

import typer
from rich.console import Console

from zagugi.config import Settings
from zagugi.service import TaskService

app = typer.Typer(no_args_is_help=True, help="zagugi local coding agent")
console = Console()


def output(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    console.print_json(json.dumps(value, ensure_ascii=False, default=str))


def local(operation):
    async def execute():
        service = TaskService(Settings())
        await service.start()
        try:
            return await operation(service)
        finally:
            await service.close()

    try:
        return asyncio.run(execute())
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except Exception as error:
        console.print(
            f"Operation failed: {type(error).__name__}. Check configuration and service lock.",
            style="red",
        )
        raise typer.Exit(1) from None


@app.command("workspace-add")
def workspace_add(path: Path):
    async def operation(service):
        output(service.register(path))

    local(operation)


async def follow(service, task_id):
    cursor = 0
    while task_id in service.scheduled:
        for event in service.store.events(task_id, after=cursor):
            console.print(f"[{event.sequence}] {event.summary}", markup=False)
            cursor = event.sequence
        await asyncio.sleep(0.1)
    result = service.store.get(task_id)
    output(result)
    return result


@app.command()
def run(workspace_id: UUID, request: str, write: bool = False, execute: bool = False):
    """Run a task; --write and --execute explicitly authorize workcopy capabilities."""

    async def operation(service):
        task = await service.submit(
            workspace_id, request, allow_writes=write, allow_execution=execute
        )
        return await follow(service, task.id)

    result = local(operation)
    if result.status != "succeeded":
        raise typer.Exit(2)


@app.command()
def status(task_id: UUID):
    async def operation(service):
        output(service.store.get(task_id))

    local(operation)


@app.command()
def events(task_id: UUID, after: int = 0):
    async def operation(service):
        output([e.model_dump(mode="json") for e in service.store.events(task_id, after=after)])

    local(operation)


@app.command()
def diff(task_id: UUID):
    async def operation(service):
        output(service.diff(task_id))

    local(operation)


@app.command()
def approval(task_id: UUID):
    async def operation(service):
        output(service.approval(task_id))

    local(operation)


@app.command()
def decide(task_id: UUID, approval_id: UUID, digest: str, approve: bool = False):
    """Decide a reviewed change; default rejects, --approve explicitly permits it."""

    async def operation(service):
        service.decide(task_id, approval_id, digest, approve)
        return await follow(service, task_id)

    result = local(operation)
    if result.status != "succeeded":
        raise typer.Exit(2)


@app.command()
def resume(task_id: UUID):
    async def operation(service):
        await service.resume(task_id)
        return await follow(service, task_id)

    result = local(operation)
    if result.status != "succeeded":
        raise typer.Exit(2)


@app.command()
def cancel(task_id: UUID):
    async def operation(service):
        output(await service.cancel(task_id))

    local(operation)


@app.command("input")
def answer(task_id: UUID, text: str):
    """Answer a pending clarification and continue with unchanged permissions."""

    async def operation(service):
        service.answer(task_id, text)
        return await follow(service, task_id)

    result = local(operation)
    if result.status != "succeeded":
        raise typer.Exit(2)


@app.command("apply-preview")
def apply_preview(task_id: UUID, rollback_application: str | None = None):
    """Review original-project changes or a rollback before approval."""

    async def operation(service):
        output(service.prepare_apply(task_id, rollback_application))

    local(operation)


@app.command("apply")
def apply_change(task_id: UUID, approval_id: UUID, digest: str):
    """Approve and apply exactly the reviewed digest to the original project."""

    async def operation(service):
        output(service.apply(task_id, approval_id, digest))

    local(operation)


@app.command()
def serve(port: int = typer.Option(8765, min=1024, max=65535)):
    """Start one loopback API worker. ZAGUGI_API_TOKEN must be configured."""
    import uvicorn

    from zagugi.api.app import create_app

    uvicorn.run(
        create_app(Settings()),
        host="127.0.0.1",
        port=port,
        workers=1,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    app()
