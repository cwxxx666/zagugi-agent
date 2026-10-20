"""Bounded Docker lifecycle using argv only, with mandatory cleanup."""

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from zagugi.config import Settings
from zagugi.llm.base import Contract
from zagugi.workspace.paths import safe_path


class ExecutionError(RuntimeError):
    pass


class ExecutionResult(Contract):
    run_id: str
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    output_truncated: bool = False
    oom_killed: bool = False
    image_id: str


class ExecutionRequest(Contract):
    argv: tuple[str, ...] = Field(min_length=1, max_length=128)
    cwd: str = "."
    timeout_seconds: int = Field(default=60, ge=1, le=600)


class DockerExecutor:
    def __init__(self, settings: Settings, *, task_id: str | None = None):
        self.settings = settings
        self.task_id = task_id
        self.owner = hashlib.sha256(str(settings.data_dir.resolve()).encode()).hexdigest()

    async def cleanup_stale(self) -> None:
        if not self.task_id:
            raise ExecutionError("cleanup_requires_task_identity")
        output = await self._control(
            [
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=zagugi.owner=" + self.owner,
                "--filter",
                "label=zagugi.task=" + self.task_id,
            ]
        )
        for key in output.decode().splitlines():
            if not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ExecutionError("invalid_container_identity")
            await self._control(["rm", "--force", key])

    async def _process(
        self, args: list[str], *, timeout: float, limit: int
    ) -> tuple[int, bytes, bytes, bool]:
        try:
            process = await asyncio.create_subprocess_exec(
                self.settings.docker_executable,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError:
            raise ExecutionError("docker_unavailable") from None
        buffers = [bytearray(), bytearray()]
        total = 0
        truncated = False

        async def drain(stream, index):
            nonlocal total, truncated
            while chunk := await stream.read(65536):
                remaining = max(0, limit - total)
                buffers[index].extend(chunk[:remaining])
                total += min(remaining, len(chunk))
                truncated |= len(chunk) > remaining

        readers = [
            asyncio.create_task(drain(process.stdout, 0)),
            asyncio.create_task(drain(process.stderr, 1)),
        ]
        try:
            async with asyncio.timeout(timeout):
                await process.wait()
                await asyncio.gather(*readers)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            await asyncio.gather(*readers, return_exceptions=True)
            raise
        return process.returncode, bytes(buffers[0]), bytes(buffers[1]), truncated

    async def _control(self, args: list[str]) -> bytes:
        code, out, _, truncated = await self._process(args, timeout=20, limit=65536)
        if code or truncated:
            raise ExecutionError("docker_control_failed")
        return out

    async def run(self, root: Path, request: ExecutionRequest) -> ExecutionResult:
        if not self.settings.execution_image:
            raise ExecutionError("execution_image_not_configured")
        root = root.absolute()
        cwd = safe_path(root, request.cwd, allow_root=True)
        if not root.is_dir() or not cwd.is_dir() or "," in str(root):
            raise ExecutionError("invalid_mount_or_cwd")
        if any(not arg or "\x00" in arg or len(arg) > 50000 for arg in request.argv):
            raise ExecutionError("invalid_argv")
        # Resolve approved host configuration to an immutable local image ID. Never pull implicitly.
        image = (
            (
                await self._control(
                    ["image", "inspect", "--format", "{{.Id}}", self.settings.execution_image]
                )
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ExecutionError("invalid_image_identity")
        run_id = "zagugi-" + uuid4().hex
        workdir = "/workspace" + ("/" + cwd.relative_to(root).as_posix() if cwd != root else "")
        args = [
            "create",
            "--name",
            run_id,
            "--label",
            "zagugi.managed=true",
            "--label",
            "zagugi.owner=" + self.owner,
            "--label",
            "zagugi.task=" + (self.task_id or "standalone"),
            "--network",
            "none",
            "--read-only",
            "--user",
            "65534:65534",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            str(self.settings.container_cpus),
            "--memory",
            f"{self.settings.container_memory_mib}m",
            "--memory-swap",
            f"{self.settings.container_memory_mib}m",
            "--pids-limit",
            str(self.settings.container_pids),
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={self.settings.container_tmp_mib}m",
            "--log-driver",
            "none",
            "--mount",
            f"type=bind,src={root},dst=/workspace,readonly",
            "--workdir",
            workdir,
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTHONUNBUFFERED=1",
            "--env",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            "--env",
            "PYTHONPATH=/workspace",
            "--entrypoint",
            request.argv[0],
            image,
            *request.argv[1:],
        ]
        started = time.monotonic()
        created = False
        try:
            # Mark cleanup necessary before create: cancellation may arrive after Docker created it.
            created = True
            await self._control(args)
            try:
                _, stdout, stderr, truncated = await self._process(
                    ["start", "--attach", run_id],
                    timeout=min(request.timeout_seconds, self.settings.command_timeout_seconds),
                    limit=self.settings.max_command_output_bytes,
                )
            except TimeoutError:
                return ExecutionResult(
                    run_id=run_id,
                    exit_code=124,
                    stdout="",
                    stderr="",
                    duration_seconds=time.monotonic() - started,
                    timed_out=True,
                    image_id=image,
                )
            state = json.loads(
                await self._control(["inspect", "--format", "{{json .State}}", run_id])
            )
            if state.get("Running") or not isinstance(state.get("ExitCode"), int):
                raise ExecutionError("container_state_invalid")
            return ExecutionResult(
                run_id=run_id,
                exit_code=state["ExitCode"],
                stdout=stdout.decode("utf-8", errors="replace"),
                stderr=stderr.decode("utf-8", errors="replace"),
                duration_seconds=time.monotonic() - started,
                output_truncated=truncated,
                oom_killed=bool(state.get("OOMKilled")),
                image_id=image,
            )
        finally:
            if created:

                async def cleanup():
                    # Removal can fail after an unsuccessful create: verify absence explicitly.
                    code, _, _, _ = await self._process(
                        ["rm", "--force", run_id], timeout=20, limit=4096
                    )
                    if code:
                        out = await self._control(
                            ["ps", "-aq", "--filter", "name=^/" + run_id + "$"]
                        )
                        if out.strip():
                            raise ExecutionError("container_cleanup_failed")

                task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise
