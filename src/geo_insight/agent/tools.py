from collections.abc import Callable, Mapping
from dataclasses import dataclass

from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.security.egress import ReadDenied


@dataclass(frozen=True)
class ToolCall:
    action_id: str
    task_id: str
    tool_name: str
    params: dict[str, object]


@dataclass(frozen=True)
class AttemptTicket:
    run: Ref
    action_id: str
    task_id: str
    operation: str
    timeout: float
    deadline: float | None = None


@dataclass(frozen=True)
class ToolResult:
    status: str
    data: dict[str, object]
    evidence_refs: tuple[Ref, ...]
    error_code: str | None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fields: Mapping[str, type]
    handler: Callable[[Actor, dict[str, object], float], ToolResult]


def rejected(code: str) -> ToolResult:
    return ToolResult("blocked", {}, (), code)


class ToolGateway:
    def __init__(
        self, specifications: list[ToolSpec],
        scope: Callable[[Actor, Ref, str], set[str]],
        authorize_attempt: Callable[[Actor, AttemptTicket], bool],
    ) -> None:
        self.specifications = {tool.name: tool for tool in specifications}
        if len(self.specifications) != len(specifications):
            raise ValueError("Tool names must be unique")
        self.scope = scope
        self.authorize_attempt = authorize_attempt

    def dispatch(self, actor: Actor, run: Ref, call: ToolCall, ticket: AttemptTicket | None) -> ToolResult:
        try:
            require_project(actor, run.project_id)
        except PermissionError:
            return rejected("permission_denied")
        if ticket is None:
            return rejected("missing_attempt_ticket")
        if (run.kind != "run" or ticket.run != run or ticket.action_id != call.action_id
            or ticket.task_id != call.task_id or ticket.operation != call.tool_name or ticket.timeout <= 0):
            return rejected("attempt_not_authorized")
        specification = self.specifications.get(call.tool_name)
        if specification is None or call.tool_name not in self.scope(actor, run, call.task_id):
            return rejected("tool_not_allowed")
        if set(call.params) != set(specification.fields) or any(
            type(call.params[name]) is not expected for name, expected in specification.fields.items()
        ) or any(isinstance(value, str) and len(value) > 4096 for value in call.params.values()):
            return rejected("invalid_tool_arguments")
        if not self.authorize_attempt(actor, ticket):
            return rejected("attempt_not_authorized")
        try:
            reply = specification.handler(actor, call.params, ticket.timeout)
            for reference in reply.evidence_refs:
                require_project(actor, reference.project_id)
        except (PermissionError, ReadDenied):
            return rejected("permission_denied")
        except TimeoutError:
            return ToolResult("failed", {}, (), "timeout")
        except (OSError, LookupError):
            return ToolResult("failed", {}, (), "source_unavailable")
        return reply
