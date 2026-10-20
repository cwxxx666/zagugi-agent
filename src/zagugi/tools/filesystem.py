"""Strict file tool schemas and a runtime with no execution capability."""

import asyncio
import json

from pydantic import Field, ValidationError

from zagugi.agent.controller import ToolObservation, Verification
from zagugi.agent.state import TaskState
from zagugi.llm.base import Contract, ToolCall, ToolDefinition
from zagugi.workspace.manager import Workspace
from zagugi.workspace.paths import WorkspaceError


class ListArgs(Contract):
    path: str = "."
    limit: int = Field(default=100, ge=1)


class ReadArgs(Contract):
    path: str = Field(min_length=1)
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class SearchArgs(Contract):
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=100, ge=1)


class WriteArgs(Contract):
    path: str = Field(min_length=1)
    content: str


class EditArgs(Contract):
    path: str = Field(min_length=1)
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    old_text: str = Field(min_length=1)
    new_text: str


class DeleteArgs(Contract):
    path: str = Field(min_length=1)
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


SCHEMAS = {
    "list_files": ListArgs,
    "read_file": ReadArgs,
    "search_code": SearchArgs,
    "write_file": WriteArgs,
    "edit_file": EditArgs,
    "delete_file": DeleteArgs,
}
READ_ONLY = {"list_files", "read_file", "search_code"}


class FileRuntime:
    def __init__(self, workspace: Workspace, *, allow_writes: bool = False):
        self.workspace = workspace
        # Host authorization; classification by the model cannot enable this flag.
        self.allow_writes = allow_writes

    def definitions(self, task_type: str) -> tuple[ToolDefinition, ...]:
        names = READ_ONLY if task_type == "explanation" or not self.allow_writes else SCHEMAS
        return tuple(
            ToolDefinition(
                name=name,
                description={
                    "list_files": "List indexed workspace files; ignored files are excluded.",
                    "read_file": "Read a bounded UTF-8 line range with the current file hash.",
                    "search_code": "Search literal text in workspace files.",
                    "write_file": "Create a new file; existing files cannot be overwritten.",
                    "edit_file": "Replace a unique exact fragment using expected file hash.",
                    "delete_file": "Request deletion; requires explicit host approval.",
                }[name],
                parameters=SCHEMAS[name].model_json_schema(),
            )
            for name in sorted(names)
        )

    def _execute(self, call: ToolCall, state: TaskState) -> ToolObservation:
        try:
            if call.name not in {d.name for d in self.definitions(state.task_type)}:
                raise WorkspaceError("unauthorized_tool")
            args = SCHEMAS[call.name].model_validate(call.arguments)
            if call.name == "delete_file":
                raise WorkspaceError("approval_required")
            result = getattr(self.workspace, call.name)(**args.model_dump())
            summary = self.workspace.summary()
            return ToolObservation(
                success=True,
                content=json.dumps(result, ensure_ascii=False),
                revision=summary["revision"],
                changed_files=tuple(summary["changed_files"]),
            )
        except (WorkspaceError, ValidationError, OSError) as error:
            code = (
                error.code
                if isinstance(error, WorkspaceError)
                else (
                    "invalid_arguments"
                    if isinstance(error, ValidationError)
                    else "filesystem_error"
                )
            )
            # Do not fall back to stale metadata after an interrupted write.
            summary = self.workspace.summary()
            return ToolObservation(
                success=False,
                content=code,
                revision=summary["revision"],
                changed_files=tuple(summary["changed_files"]),
                blocked=code == "approval_required",
            )

    async def execute(self, call: ToolCall, state: TaskState) -> ToolObservation:
        # A Python worker thread cannot be forcibly cancelled. Wait for its bounded file
        # operation to settle before reporting cancellation, so no hidden writes continue.
        task = asyncio.create_task(asyncio.to_thread(self._execute, call, state))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await task
            finally:
                raise

    async def verify(self, state: TaskState) -> Verification:
        return Verification(
            passed=False,
            summary=(
                "File tools alone cannot verify task acceptance; execution/review adapter required"
            ),
        )
