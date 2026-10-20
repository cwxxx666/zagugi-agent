"""File + container runtime; only test runs can supply verification evidence."""

import json
from uuid import uuid4

from filelock import FileLock, Timeout
from pydantic import Field, ValidationError

from zagugi.agent.controller import ToolObservation, Verification
from zagugi.agent.state import TaskState
from zagugi.execution.docker import DockerExecutor, ExecutionError, ExecutionRequest
from zagugi.llm.base import Contract, ToolCall, ToolDefinition
from zagugi.tools.filesystem import FileRuntime
from zagugi.workspace.manager import atomic_write
from zagugi.workspace.paths import WorkspaceError, safe_path


class TestArgs(Contract):
    targets: tuple[str, ...] = ()
    timeout_seconds: int = Field(default=60, ge=1, le=600)


class CodingRuntime(FileRuntime):
    def __init__(
        self, workspace, executor: DockerExecutor, *, allow_writes=False, allow_execution=False
    ):
        super().__init__(workspace, allow_writes=allow_writes)
        self.executor = executor
        self.allow_execution = allow_execution

    def definitions(self, task_type: str) -> tuple[ToolDefinition, ...]:
        tools = super().definitions(task_type)
        if not self.allow_execution or task_type == "explanation":
            return tools
        return tools + (
            ToolDefinition(
                name="run_command",
                description="Run argv offline; workspace is read-only, /tmp is writable.",
                parameters=ExecutionRequest.model_json_schema(),
            ),
            ToolDefinition(
                name="run_tests",
                description="Run pytest via a fixed runner; return structured test results.",
                parameters=TestArgs.model_json_schema(),
            ),
        )

    async def execute(self, call: ToolCall, state: TaskState) -> ToolObservation:
        if call.name not in ("run_command", "run_tests"):
            return await super().execute(call, state)
        if call.name not in {tool.name for tool in self.definitions(state.task_type)}:
            return ToolObservation(
                success=False,
                content="unauthorized_tool",
                revision=state.revision,
                changed_files=state.changed_files,
            )
        lock = FileLock(str(self.workspace.task_dir / "workspace.lock"), timeout=0)
        try:
            with lock:
                before = self.workspace.execution_manifest()
                data = self.workspace._load()
                if data["revision"] != state.revision:
                    raise WorkspaceError("state_workspace_revision_conflict")
                if call.name == "run_tests":
                    # JSON mode accepts arrays for tuple fields without broad Python coercion.
                    args = TestArgs.model_validate_json(json.dumps(call.arguments))
                    targets = []
                    for target in args.targets or (".",):
                        path = safe_path(self.workspace.root, target, allow_root=True)
                        if not path.exists():
                            raise WorkspaceError("test_target_not_found")
                        targets.append(
                            "/workspace/" + path.relative_to(self.workspace.root).as_posix()
                        )
                    request = ExecutionRequest(
                        argv=("python", "/opt/zagugi/runner.py", *targets),
                        timeout_seconds=args.timeout_seconds,
                    )
                else:
                    request = ExecutionRequest.model_validate_json(json.dumps(call.arguments))
                result = await self.executor.run(self.workspace.root, request)
                after = self.workspace.execution_manifest()
                if before != after:
                    raise WorkspaceError("workspace_changed_during_execution")
                report = None
                if call.name == "run_tests" and not result.output_truncated:
                    lines = [
                        line.removeprefix("ZAGUGI_TEST_REPORT=")
                        for line in result.stdout.splitlines()
                        if line.startswith("ZAGUGI_TEST_REPORT=")
                    ]
                    if len(lines) == 1:
                        try:
                            candidate = json.loads(lines[0])
                            fields = ("passed", "failed", "skipped", "errors", "exit_code")
                            if all(
                                type(candidate.get(k)) is int and candidate[k] >= 0 for k in fields
                            ):
                                report = candidate
                        except (ValueError, AttributeError):
                            pass
                passed = bool(
                    report
                    and result.exit_code == 0
                    and report["exit_code"] == 0
                    and report["passed"] > 0
                    and report["failed"] == 0
                    and report["errors"] == 0
                    and not result.timed_out
                    and not result.oom_killed
                )
                artifact_id = uuid4().hex
                artifacts = self.workspace.metadata / "runs"
                artifacts.mkdir(exist_ok=True)
                record = {
                    "result": result.model_dump(),
                    "report": report,
                    "revision": state.revision,
                    "manifest": before,
                    "tool": call.name,
                    "argv": request.argv,
                    "passed": passed,
                    "scope": "selected pytest targets; not full requirements",
                }
                encoded = json.dumps(record, ensure_ascii=False).encode()
                used = sum(p.stat().st_size for p in artifacts.iterdir() if p.is_file())
                if used + len(encoded) > self.workspace.settings.max_artifact_bytes:
                    raise WorkspaceError("execution_artifact_quota")
                atomic_write(artifacts / (artifact_id + ".json"), encoded)
                return ToolObservation(
                    success=passed if call.name == "run_tests" else result.exit_code == 0,
                    content=json.dumps(
                        {
                            "exit_code": result.exit_code,
                            "tests": report,
                            "stdout": result.stdout,
                            "stderr": result.stderr,
                            "timed_out": result.timed_out,
                            "output_truncated": result.output_truncated,
                        }
                    ),
                    revision=state.revision,
                    changed_files=tuple(self.workspace._changed(data)),
                    artifact_ref=artifact_id,
                    verification_passed=passed,
                    verified_revision=state.revision if passed else None,
                )
        except (WorkspaceError, ExecutionError, Timeout, ValidationError) as error:
            code = (
                error.code
                if isinstance(error, WorkspaceError)
                else "invalid_arguments"
                if isinstance(error, ValidationError)
                else "workspace_busy"
                if isinstance(error, Timeout)
                else str(error)
            )
            return ToolObservation(
                success=False,
                content=code,
                revision=state.revision,
                changed_files=state.changed_files,
                blocked=not isinstance(error, ValidationError),
            )

    async def verify(self, state: TaskState) -> Verification:
        if not state.verification_refs or state.last_verified_revision != state.revision:
            return Verification(passed=False, summary="No passing tests for the current revision")
        reference = state.verification_refs[-1]
        if len(reference) != 32 or any(c not in "0123456789abcdef" for c in reference):
            return Verification(passed=False, summary="Invalid verification reference")
        try:
            with FileLock(str(self.workspace.task_dir / "workspace.lock"), timeout=0):
                manifest = self.workspace.execution_manifest()
                record = json.loads(
                    (self.workspace.metadata / "runs" / (reference + ".json")).read_text(
                        encoding="utf-8"
                    )
                )
                valid = (
                    record["passed"]
                    and record["revision"] == state.revision
                    and record["manifest"] == manifest
                    and record["tool"] == "run_tests"
                )
                return Verification(
                    passed=bool(valid),
                    summary="Selected tests passed; requirement coverage still needs review",
                )
        except (OSError, ValueError, KeyError, Timeout):
            return Verification(
                passed=False, summary="Verification artifact or workspace is unavailable"
            )
