"""Words the whole backend shares."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}


class Person(BaseModel):
    """The signed-in member a request acts for."""

    tenant_id: UUID
    member_id: UUID
    role: str

    def at_least(self, role: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


class Risk(StrEnum):
    READ = "read"  # only looks
    WRITE = "write"  # changes the agent's own things: memory, tasks
    EXTERNAL = "external"  # acts on the outside world
    CONFIG = "config"  # changes how agents work
    DESTRUCTIVE = "destructive"  # deletes or overwrites outside data
    SPEND = "spend"  # moves money


class Effect(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


STRICTNESS = {Effect.ALLOW: 0, Effect.ASK: 1, Effect.DENY: 2}


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]
    risk: Risk
    # who runs it: this process, the engine itself (sub-agents), or the guard (anything with credentials)
    runs_in: Literal["worker", "engine", "guard"] = "worker"
    repeatable: bool = False  # safe to run again after a crash
    always_asks: bool = (
        False  # a person answers each time: no rule, earlier yes or second opinion does it for them
    )
    source: str = "builtin"

    def model_view(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


class ToolCall(BaseModel):
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    content: str
    is_error: bool = False
    outcome: Literal["ok", "error", "unknown"] | None = None


class Msg(BaseModel):
    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    is_error: bool = False
    # The provider's own version of an assistant turn. Newer models require parts of it (their
    # reasoning blocks) back unchanged; see models/anthropic.py.
    raw: dict[str, Any] | None = None
