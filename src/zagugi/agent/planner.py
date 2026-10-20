"""Structured planning, submitted through a non-executing control tool."""

from typing import Literal

from pydantic import Field

from zagugi.llm.base import Contract, ToolDefinition


class Plan(Contract):
    task_type: Literal["generation", "debug", "explanation", "refactor", "testing"]
    steps: list[str] = Field(min_length=1, max_length=20)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20)


PLAN_TOOL = ToolDefinition(
    name="submit_plan",
    description="Submit a short execution plan before any workspace tools. Does not execute code.",
    parameters=Plan.model_json_schema(),
)


class Question(Contract):
    question: str = Field(min_length=1, max_length=2000)


ASK_TOOL = ToolDefinition(
    name="ask_user",
    description="Pause for a necessary clarification. Cannot grant tool permissions.",
    parameters=Question.model_json_schema(),
)
