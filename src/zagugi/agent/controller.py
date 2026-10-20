"""Bounded orchestration. Real tool execution is provided by a trusted adapter."""

import asyncio
import hashlib
import json
import time
from typing import Protocol
from uuid import UUID

from pydantic import Field, ValidationError

from zagugi.agent.context import ContextLimit, build_context, estimate
from zagugi.agent.planner import ASK_TOOL, PLAN_TOOL, Plan, Question
from zagugi.agent.state import PlanStep, TaskState
from zagugi.config import Settings
from zagugi.llm.base import (
    Contract,
    LLMProvider,
    Message,
    ProviderError,
    ProviderRequest,
    ToolCall,
    ToolDefinition,
)
from zagugi.storage.sqlite import SQLiteStore


class ToolObservation(Contract):
    success: bool
    content: str
    revision: int = Field(ge=0)
    changed_files: tuple[str, ...] = ()
    artifact_ref: str | None = None
    verification_passed: bool = False
    verified_revision: int | None = Field(default=None, ge=0)
    blocked: bool = False
    pending_approval_id: UUID | None = None


class Verification(Contract):
    passed: bool
    summary: str = Field(min_length=1, max_length=2000)


class ToolRuntime(Protocol):
    """Host-owned interface, never implemented or authorized by model text.

    definitions must enforce read-only classification and permissions. execute must
    validate arguments, produce the complete changed-file set, and propagate cancellation.
    verify must inspect real acceptance evidence, not the model's completion claim.
    """

    def definitions(self, task_type: str) -> tuple[ToolDefinition, ...]: ...

    async def execute(self, call: ToolCall, state: TaskState) -> ToolObservation: ...

    async def verify(self, state: TaskState) -> Verification: ...


class BudgetExceeded(Exception):
    pass


class Controller:
    def __init__(
        self, settings: Settings, store: SQLiteStore, provider: LLMProvider, runtime: ToolRuntime
    ):
        self.settings = settings
        self.store = store
        self.provider = provider
        self.runtime = runtime

    async def run(self, task_id: UUID, *, resume: bool = False) -> TaskState:
        # Atomic queued -> planning acts as task claim; stale concurrent runners conflict.
        state = self.store.get(task_id)
        if state.status != "queued" and not (
            resume and state.status in {"interrupted", "running", "planning"}
        ):
            raise ValueError("Task must be queued or explicitly resumed from an eligible state")
        start = time.monotonic()
        previous_elapsed = state.usage.active_seconds
        exchanges: list[tuple[Message, ...]] = []
        seen_ids: set[str] = set()
        failures: dict[str, int] = {}

        def save(changes: dict, kind: str, summary: str) -> None:
            nonlocal state
            usage = changes.pop("usage", state.usage.model_dump())
            usage["active_seconds"] = previous_elapsed + time.monotonic() - start
            state = self.store.update(
                state.id,
                expected_version=state.version,
                changes={**changes, "usage": usage},
                event_type=kind,
                summary=summary,
            )

        def finish(status: str, summary: str) -> TaskState:
            save({"status": status, "final_result": summary}, "task.finished", summary[:2000])
            return state

        def charge(**increments: int) -> None:
            usage = state.usage.model_dump()
            for key, value in increments.items():
                usage[key] = (usage[key] or 0) + value
            save({"usage": usage}, "usage.updated", "Execution budget updated")

        if state.status not in {"running", "planning"}:
            save({"status": "planning"}, "task.planning", "Planning task")
        try:
            async with asyncio.timeout(
                max(0, self.settings.task_timeout_seconds - previous_elapsed)
            ):
                while True:
                    if state.usage.model_rounds >= self.settings.max_model_rounds:
                        raise BudgetExceeded("Model round limit reached")
                    tools = (
                        (PLAN_TOOL, ASK_TOOL)
                        if state.status == "planning"
                        else (*self.runtime.definitions(state.task_type), ASK_TOOL)
                    )
                    messages = build_context(
                        state,
                        exchanges,
                        tools,
                        self.settings.context_token_budget - self.settings.output_token_budget,
                    )
                    cost = estimate(messages, tools)
                    if (
                        max(state.usage.estimated_tokens, state.usage.reported_tokens or 0)
                        + cost
                        + self.settings.output_token_budget
                        > self.settings.task_token_budget
                    ):
                        raise BudgetExceeded(
                            "Token budget reached (includes conservative estimates)"
                        )
                    charge(model_rounds=1, estimated_tokens=cost)
                    remaining = (
                        self.settings.task_timeout_seconds
                        - previous_elapsed
                        - (time.monotonic() - start)
                    )
                    turn = await self.provider.complete(
                        ProviderRequest(
                            messages=messages, tools=tools, timeout_seconds=max(0.001, remaining)
                        )
                    )
                    output_cost = len(turn.model_dump_json().encode("utf-8"))
                    charge(
                        estimated_tokens=output_cost,
                        **(
                            {"reported_tokens": turn.usage.total_tokens}
                            if turn.usage.total_tokens is not None
                            else {}
                        ),
                    )
                    if (
                        turn.simulated
                        and "Simulated provider; not a real model evaluation"
                        not in state.limitations
                    ):
                        save(
                            {
                                "limitations": (
                                    *state.limitations,
                                    "Simulated provider; not a real model evaluation",
                                )
                            },
                            "task.simulated",
                            "Using simulated provider",
                        )
                    if (
                        max(state.usage.estimated_tokens, state.usage.reported_tokens or 0)
                        >= self.settings.task_token_budget
                    ):
                        raise BudgetExceeded("Token budget reached")
                    if not turn.tool_calls:
                        if state.status == "planning":
                            exchanges.append(
                                (
                                    Message(role="assistant", content=turn.content),
                                    Message(role="user", content="Submit the plan tool first."),
                                )
                            )
                            continue
                        save(
                            {"status": "verifying"},
                            "task.verifying",
                            "Checking acceptance evidence",
                        )
                        try:
                            verified = await self.runtime.verify(state)
                        except Exception:
                            return finish(
                                "failed", "Verification runtime failed; inspect runtime diagnostics"
                            )
                        evidence_current = state.last_verified_revision == state.revision and bool(
                            state.verification_refs
                        )
                        if verified.passed and (
                            state.task_type == "explanation" or evidence_current
                        ):
                            return finish("succeeded", turn.content[:50000])
                        save({"status": "running"}, "verification.failed", verified.summary)
                        exchanges.append(
                            (
                                Message(role="assistant", content=turn.content),
                                Message(
                                    role="user",
                                    content="Host verification failed: " + verified.summary,
                                ),
                            )
                        )
                        continue
                    group = [
                        Message(role="assistant", content=turn.content, tool_calls=turn.tool_calls)
                    ]
                    available = {tool.name for tool in tools}
                    for call in turn.tool_calls:
                        if call.id in seen_ids:
                            return finish("failed", "Provider reused a previous tool call ID")
                        seen_ids.add(call.id)
                        if state.usage.tool_calls >= self.settings.max_tool_calls:
                            raise BudgetExceeded("Tool call limit reached")
                        charge(tool_calls=1)
                        if call.name not in available:
                            observation = ToolObservation(
                                success=False,
                                content="Unknown or unauthorized tool",
                                revision=state.revision,
                            )
                        elif call.name == "ask_user":
                            try:
                                question = Question.model_validate(call.arguments).question
                                if not question.strip():
                                    raise ValueError("Empty question")
                                save(
                                    {"status": "waiting_input", "pending_question": question},
                                    "input.required",
                                    "User clarification required",
                                )
                                return state
                            except (ValidationError, ValueError):
                                observation = ToolObservation(
                                    success=False,
                                    content="Invalid question arguments",
                                    revision=state.revision,
                                    changed_files=state.changed_files,
                                )
                        elif call.name == "submit_plan":
                            try:
                                if state.status != "planning":
                                    raise ValueError("Plan already submitted")
                                plan = Plan.model_validate(call.arguments)
                                if any(
                                    not step.strip() or len(step) > 2000
                                    for step in plan.steps + plan.acceptance_criteria
                                ):
                                    raise ValueError("Invalid plan text")
                                save(
                                    {
                                        "status": "running",
                                        "task_type": plan.task_type,
                                        "plan": tuple(PlanStep(description=s) for s in plan.steps),
                                        "acceptance_criteria": tuple(plan.acceptance_criteria),
                                    },
                                    "plan.created",
                                    "Execution plan accepted",
                                )
                                observation = ToolObservation(
                                    success=True, content="Plan accepted", revision=state.revision
                                )
                            except (ValidationError, ValueError):
                                observation = ToolObservation(
                                    success=False,
                                    content="Invalid plan arguments",
                                    revision=state.revision,
                                )
                        else:
                            save(
                                {"tool_call_refs": (*state.tool_call_refs, call.id)},
                                "tool.started",
                                "Executing " + call.name,
                            )
                            try:
                                async with asyncio.timeout(self.settings.command_timeout_seconds):
                                    observation = await self.runtime.execute(call, state)
                            except TimeoutError:
                                return finish(
                                    "blocked", "Tool timed out; runtime cleanup requires inspection"
                                )
                            except Exception:
                                return finish(
                                    "failed", "Tool runtime failed; inspect runtime diagnostics"
                                )
                        if observation.revision < state.revision:
                            return finish(
                                "failed", "Tool runtime returned a stale workspace revision"
                            )
                        previous_revision = state.revision
                        changes = {"revision": observation.revision}
                        if observation.artifact_ref:
                            changes["observation_refs"] = (
                                *state.observation_refs,
                                observation.artifact_ref,
                            )
                        if call.name != "submit_plan" and call.name in available:
                            changes["changed_files"] = observation.changed_files
                        if observation.verification_passed:
                            if (
                                not observation.success
                                or not observation.artifact_ref
                                or observation.verified_revision != observation.revision
                            ):
                                return finish(
                                    "failed", "Tool runtime returned invalid verification evidence"
                                )
                            changes.update(
                                last_verified_revision=observation.verified_revision,
                                verification_refs=(
                                    *state.verification_refs,
                                    observation.artifact_ref,
                                ),
                            )
                        elif call.name != "submit_plan":
                            # Failure invalidates earlier success even at the same revision.
                            if not observation.success:
                                changes["last_verified_revision"] = None
                        save(
                            changes,
                            "tool.completed",
                            "Tool succeeded" if observation.success else "Tool failed",
                        )
                        if observation.pending_approval_id:
                            save(
                                {
                                    "status": "waiting_approval",
                                    "pending_approval_id": observation.pending_approval_id,
                                },
                                "approval.required",
                                "Review the pending change before continuing",
                            )
                            return state
                        if observation.blocked:
                            return finish(
                                "blocked", "Tool runtime is blocked; inspect execution events"
                            )
                        fingerprint = hashlib.sha256(
                            json.dumps(
                                [
                                    call.name,
                                    call.arguments,
                                    observation.revision,
                                    observation.content,
                                ],
                                sort_keys=True,
                            ).encode()
                        ).hexdigest()
                        if not observation.success:
                            failures[fingerprint] = failures.get(fingerprint, 0) + 1
                            if failures[fingerprint] >= self.settings.max_repair_stalls:
                                raise BudgetExceeded("Repeated tool failure without progress")
                        elif observation.revision > previous_revision:
                            failures.clear()
                        text = observation.content.encode("utf-8")[
                            : self.settings.max_observation_bytes
                        ].decode("utf-8", errors="ignore")
                        group.append(
                            Message(
                                role="tool",
                                tool_call_id=call.id,
                                content=json.dumps(
                                    {
                                        "untrusted": True,
                                        "success": observation.success,
                                        "content": text,
                                        "truncated": text != observation.content,
                                        "artifact_ref": observation.artifact_ref,
                                    }
                                ),
                            )
                        )
                    exchanges.append(tuple(group))
        except (BudgetExceeded, ContextLimit) as error:
            return finish("exhausted", str(error))
        except TimeoutError:
            return finish(
                "exhausted", "Task deadline exceeded; runtime cleanup must complete before resume"
            )
        except ProviderError as error:
            return finish("failed", "Provider failure: " + error.code)
        except asyncio.CancelledError:
            save(
                {"status": "interrupted"},
                "task.interrupted",
                "Cancelled; runtime cleanup requires inspection",
            )
            raise
