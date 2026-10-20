"""Deterministic integration suite; scripted decisions are never model-quality scores."""

import argparse
import asyncio
import hashlib
import json
import shutil
import time
from pathlib import Path
from uuid import UUID

from zagugi.agent.state import TaskState
from zagugi.config import Settings
from zagugi.execution.docker import DockerExecutor, ExecutionRequest
from zagugi.llm.base import AssistantTurn, ToolCall
from zagugi.llm.scripted import ScriptedProvider
from zagugi.service import TaskService
from zagugi.tools.execution import CodingRuntime
from zagugi.workspace.manager import Workspace, atomic_write
from zagugi.workspace.paths import safe_path


def turn(name, arguments):
    return AssistantTurn(
        finish_reason="tool_calls",
        tool_calls=(ToolCall(id=name, name=name, arguments=arguments),),
    )


def scripted(case):
    script = [
        turn(
            "submit_plan",
            {
                "task_type": case["task_type"],
                "steps": ["Inspect", "Implement if needed", "Verify"],
                "acceptance_criteria": [case["request"]],
            },
        ),
        turn("list_files", {}),
    ]
    for name in case["files"]:
        script.append(turn("read_file", {"path": name}))
    if case.get("reproduce"):
        script.append(turn("run_tests", {}))
    for name, content in case["changes"].items():
        old = case["files"].get(name)
        if old is None:
            script.append(turn("write_file", {"path": name, "content": content}))
        else:
            script.append(
                turn(
                    "edit_file",
                    {
                        "path": name,
                        "expected_hash": hashlib.sha256(old.encode()).hexdigest(),
                        "old_text": old,
                        "new_text": content,
                    },
                )
            )
    if case["task_type"] != "explanation":
        script.append(turn("run_tests", {}))
    script.append(
        AssistantTurn(
            content=case.get("explanation", "Implemented and tested the scripted fixture."),
            finish_reason="stop",
        )
    )
    # Tool call IDs must be unique across the full exchange history.
    script = [
        item.model_copy(
            update={
                "tool_calls": tuple(
                    call.model_copy(update={"id": f"step-{index}-{offset}"})
                    for offset, call in enumerate(item.tool_calls)
                )
            }
        )
        for index, item in enumerate(script)
    ]
    return ScriptedProvider(script)


async def grade(case, candidate: Path, root: Path, settings: Settings):
    """Trusted oracle is added only after the task, outside its accessible workcopy."""
    staging = root / "grading-source"
    shutil.copytree(candidate, staging)
    oracle = staging / "test_zagugi_oracle.py"
    if oracle.exists():
        raise ValueError("reserved_oracle_filename")
    oracle.write_bytes(case["oracle"].encode())
    workspace = Workspace.create(staging, root / "grading-copy", settings)
    executor = DockerExecutor(settings)
    compilation = await executor.run(
        workspace.root,
        ExecutionRequest(
            argv=(
                "python",
                "-c",
                "import ast,pathlib; "
                "[ast.parse(p.read_text(encoding='utf-8')) "
                "for p in pathlib.Path('.').rglob('*.py')]",
            )
        ),
    )
    runtime = CodingRuntime(workspace, executor, allow_execution=True)
    state = TaskState(
        user_request="Independent fixture acceptance", workspace_id=UUID(int=0), task_type="testing"
    )
    result = await runtime.execute(
        ToolCall(id="oracle", name="run_tests", arguments={"targets": ["test_zagugi_oracle.py"]}),
        state,
    )
    observation = json.loads(result.content) if result.artifact_ref else {}
    return {
        "syntax_passed": compilation.exit_code == 0 and not compilation.timed_out,
        "oracle_passed": result.verification_passed,
        "tests": observation.get("tests"),
        "artifact_id": result.artifact_ref,
    }


async def run_suite(cases: list[dict], output: Path, settings: Settings, *, live: bool = False):
    if live:
        settings.require_provider()
    # Never overwrite an earlier report or task workspace.
    output.mkdir(parents=True, exist_ok=False)
    results = []
    for index, case in enumerate(cases):
        root = output / str(index)
        source = root / "source"
        source.mkdir(parents=True)
        for name, content in case["files"].items():
            path = safe_path(source, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
        local = settings.model_copy(update={"data_dir": root / "service"})
        service = TaskService(
            local, provider_factory=None if live else lambda case=case: scripted(case)
        )
        started = time.monotonic()
        await service.start()
        try:
            registration = service.register(source)
            coding = case["task_type"] != "explanation"
            task = await service.submit(
                UUID(registration["id"]),
                case["request"],
                allow_writes=coding,
                allow_execution=coding,
            )
            state = await service.wait(task.id)
            workspace = service._workspace(task.id)
            acceptance = await grade(case, workspace.root, root, local) if coding else None
            artifacts = [
                json.loads(p.read_text(encoding="utf-8"))
                for p in (workspace.metadata / "runs").glob("*.json")
            ]
            failures = [a for a in artifacts if a["tool"] == "run_tests" and not a["passed"]]
            original_unchanged = {
                p.relative_to(source).as_posix(): p.read_bytes()
                for p in source.rglob("*")
                if p.is_file()
            } == {k: v.encode() for k, v in case["files"].items()}
            recovered = bool(failures and acceptance and acceptance["oracle_passed"])
            passed = (
                state.status == "succeeded"
                and original_unchanged
                and (
                    acceptance is None
                    or (acceptance["oracle_passed"] and acceptance["syntax_passed"])
                )
                and (not case.get("reproduce") or recovered)
            )
            results.append(
                {
                    "case": case["id"],
                    "category": case["category"],
                    "task_id": str(task.id),
                    "status": state.status,
                    "integration_passed": passed,
                    "original_unchanged": original_unchanged,
                    "acceptance": acceptance,
                    "failure_recovered": recovered if case.get("reproduce") else None,
                    "usage": state.usage.model_dump(),
                    "wall_seconds": time.monotonic() - started,
                    "requirement_understanding": None,
                    "explanation_correctness": None,
                    "tool_call_accuracy": None,
                }
            )
        finally:
            await service.close()
        report = {
            "schema_version": 1,
            "mode": "live_model_real_docker" if live else "scripted_integration_real_docker",
            "model_quality_evaluated": live,
            "limits": [
                "Fixed small public fixtures; not general coding ability",
                "Explanation and requirement understanding need manual review",
            ],
            "cases": results,
            "integration_passed": sum(r["integration_passed"] for r in results),
            "completed": len(results),
            "total": len(cases),
        }
        atomic_write(output / "report.json", json.dumps(report, indent=2).encode())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, default=Path("benchmark/cases.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use the configured model service; sends fixture code and uses tokens",
    )
    args = parser.parse_args()
    cases = json.loads(args.suite.read_text(encoding="utf-8"))
    if not cases:
        parser.error("suite must contain cases")
    report = asyncio.run(run_suite(cases, args.output.absolute(), Settings(), live=args.live))
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["integration_passed"] == report["total"] else 1)


if __name__ == "__main__":
    main()
