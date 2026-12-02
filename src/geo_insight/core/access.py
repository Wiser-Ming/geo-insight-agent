from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    OPERATOR = "operator"
    REVIEWER = "reviewer"
    LEGAL_REVIEWER = "legal_reviewer"
    READER = "reader"


@dataclass(frozen=True)
class Actor:
    project_id: str
    actor_id: str
    role: Role


@dataclass(frozen=True)
class Ref:
    project_id: str
    kind: str
    object_id: str
    revision: int


def require_project(actor: Actor, project_id: str) -> None:
    if actor.project_id != project_id:
        raise PermissionError("Project access denied")


def require_role(actor: Actor, *allowed: Role) -> None:
    if actor.role not in allowed:
        raise PermissionError("Action is not allowed for this role")
