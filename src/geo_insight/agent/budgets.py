from dataclasses import dataclass, fields
import json
from math import isfinite
from pathlib import Path
from typing import Literal


AttemptKind = Literal["model", "web_read", "tool", "replan", "content_revision"]
KINDS = {"model", "web_read", "tool", "replan", "content_revision"}


class BudgetExceeded(RuntimeError):
    """An attempted operation did not fit the frozen budget."""


@dataclass(frozen=True)
class BudgetPolicy:
    version: str = "budget-v1"
    tasks: int = 10
    tools: int = 30
    tools_per_task: int = 6
    replans: int = 4
    tokens: int = 40000
    run_seconds: float = 720
    task_seconds: float = 90
    external_seconds: float = 15
    model_seconds: float = 15
    web_seconds: float = 15
    tool_seconds: float = 5
    content_revisions: int = 2
    cost_limit_micros: int | None = None

    @classmethod
    def read(cls, path: Path) -> "BudgetPolicy":
        if path.stat().st_size > 64 * 1024:
            raise ValueError("Budget configuration exceeds size limit")
        configured = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(configured, dict) or "version" not in configured:
            raise ValueError("Budget configuration requires a versioned object")
        return cls(**configured)

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("A budget version is required")
        quotas = {"tasks", "tools", "tools_per_task", "replans", "tokens", "content_revisions", "cost_limit_micros"}
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name == "version" or (item.name == "cost_limit_micros" and value is None):
                continue
            if item.name in quotas:
                if type(value) is not int or value < 0:
                    raise ValueError(f"Invalid quota: {item.name}")
            elif type(value) not in {int, float} or not isfinite(value) or value <= 0:
                raise ValueError(f"Invalid duration: {item.name}")


def effective_timeout(policy: BudgetPolicy, kind: AttemptKind, run_left: float, task_left: float) -> float:
    if kind not in KINDS:
        raise ValueError("Unknown attempt class")
    if kind in {"model", "replan", "content_revision"}:
        limit = min(policy.model_seconds, policy.external_seconds)
    elif kind == "web_read":
        limit = min(policy.web_seconds, policy.external_seconds)
    else:
        limit = policy.tool_seconds
    return max(0.0, min(limit, run_left, task_left))


@dataclass(frozen=True)
class AttemptRequest:
    action_id: str
    task_id: str
    operation: str
    kind: AttemptKind
    max_tokens: int = 0
    cost_micros: int | None = 0
    paid: bool = False

    def __post_init__(self) -> None:
        if self.kind not in KINDS or any(
            not isinstance(value, str) or not value or len(value) > 128
            for value in (self.action_id, self.task_id, self.operation)
        ):
            raise ValueError("Invalid attempt identity")
        if type(self.max_tokens) is not int or self.max_tokens < 0:
            raise ValueError("Invalid token reservation")
        if self.cost_micros is not None and (type(self.cost_micros) is not int or self.cost_micros < 0):
            raise ValueError("Invalid cost reservation")
        if self.paid and not self.cost_micros:
            raise ValueError("Paid attempts need a positive cost estimate")


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cost_micros: int | None
    seconds: float

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (self.input_tokens, self.output_tokens)):
            raise ValueError("Invalid usage tokens")
        if self.cost_micros is not None and (type(self.cost_micros) is not int or self.cost_micros < 0):
            raise ValueError("Invalid usage cost")
        if type(self.seconds) not in {int, float} or not isfinite(self.seconds) or self.seconds < 0:
            raise ValueError("Invalid usage duration")
