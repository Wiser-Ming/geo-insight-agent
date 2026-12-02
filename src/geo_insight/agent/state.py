from typing import TypedDict


class ResearchState(TypedDict, total=False):
    state_schema_rev: int
    actor: dict
    run: dict
    input_snapshot: dict
    plan_version: int
    plan: dict | None
    prior_plan: dict | None
    requirements: list[dict]
    gaps: list[dict]
    verdicts: list[dict]
    completed_tasks: list[str]
    accepted_evidence_ids: list[str]
    task_id: str | None
    last_error: str | None
    attempt_no: int
    stop_reason: str | None
