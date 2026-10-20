"""Persistent state contracts and centralized lifecycle rules."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Status = Literal[
    "queued",
    "planning",
    "running",
    "verifying",
    "waiting_input",
    "waiting_approval",
    "cancelling",
    "cancelled",
    "interrupted",
    "blocked",
    "exhausted",
    "failed",
    "succeeded",
]
TERMINAL = frozenset({"cancelled", "blocked", "exhausted", "failed", "succeeded"})
TRANSITIONS = {
    "queued": {"planning"},
    "planning": {"running", "waiting_input"},
    "running": {"verifying", "waiting_input", "waiting_approval"},
    "verifying": {"running", "succeeded"},
    "waiting_input": {"planning"},
    "waiting_approval": {"running"},
    "interrupted": {"planning"},
    "cancelling": {"cancelled", "interrupted", "failed"},
}
for _status in ("queued", "planning", "running", "verifying", "waiting_input", "waiting_approval"):
    TRANSITIONS[_status] |= {"cancelling", "interrupted", "failed", "blocked", "exhausted"}
TRANSITIONS["interrupted"] |= {"cancelling", "failed"}


class InvalidTransition(ValueError):
    """A lifecycle transition is not allowed."""


def check_transition(old: Status, new: Status) -> None:
    if new not in TRANSITIONS.get(old, set()):
        raise InvalidTransition(f"Transition {old} -> {new} is not allowed")


def utc_now() -> datetime:
    return datetime.now(UTC)


class StateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class PlanStep(StateModel):
    description: str = Field(min_length=1, max_length=2000)
    status: Literal["pending", "running", "done", "failed"] = "pending"


class Usage(StateModel):
    model_rounds: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    repair_stalls: int = Field(default=0, ge=0)
    active_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    reported_tokens: int | None = Field(default=None, ge=0)
    estimated_tokens: int = Field(default=0, ge=0)


class TaskState(StateModel):
    id: UUID = Field(default_factory=uuid4)
    schema_version: Literal[1] = 1
    version: int = Field(default=0, ge=0)
    created_at: AwareDatetime = Field(default_factory=utc_now)
    updated_at: AwareDatetime = Field(default_factory=utc_now)
    user_request: str = Field(min_length=1, max_length=50000, repr=False)
    workspace_id: UUID
    task_type: Literal["unknown", "generation", "debug", "explanation", "refactor", "testing"] = (
        "unknown"
    )
    constraints: tuple[str, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    status: Status = "queued"
    plan: tuple[PlanStep, ...] = ()
    current_step: int | None = Field(default=None, ge=0)
    baseline_manifest_ref: str | None = None
    revision: int = Field(default=0, ge=0)
    changed_files: tuple[str, ...] = ()
    tool_call_refs: tuple[str, ...] = ()
    observation_refs: tuple[str, ...] = ()
    error_refs: tuple[str, ...] = ()
    verification_refs: tuple[str, ...] = ()
    last_verified_revision: int | None = Field(default=None, ge=0)
    last_event_sequence: int = Field(default=0, ge=0)
    pending_approval_id: UUID | None = None
    pending_question: str | None = None
    usage: Usage = Field(default_factory=Usage)
    final_result: str | None = Field(default=None, max_length=50000, repr=False)
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def consistent(self) -> "TaskState":
        if self.updated_at < self.created_at:
            raise ValueError("updated_at precedes created_at")
        if self.current_step is not None and self.current_step >= len(self.plan):
            raise ValueError("current_step is outside the plan")
        if self.last_verified_revision is not None and self.last_verified_revision > self.revision:
            raise ValueError("verification references a future revision")
        if (self.status == "waiting_approval") != (self.pending_approval_id is not None):
            raise ValueError("approval wait requires exactly one pending approval")
        if (self.status == "waiting_input") != bool(self.pending_question):
            raise ValueError("input wait requires a pending question")
        if self.status in TERMINAL and not self.final_result:
            raise ValueError("terminal state requires a final result")
        if self.status == "succeeded" and self.changed_files:
            if self.last_verified_revision != self.revision or not self.verification_refs:
                raise ValueError("changed code requires current verification evidence")
        return self


class TaskEvent(StateModel):
    task_id: UUID
    sequence: int = Field(ge=1)
    timestamp: AwareDatetime
    type: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,63}$")
    summary: str = Field(min_length=1, max_length=2000)
    payload_ref: str | None = Field(default=None, max_length=512)
