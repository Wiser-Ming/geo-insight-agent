from dataclasses import dataclass


@dataclass(frozen=True)
class EvidenceRequirement:
    requirement_id: str
    allowed_tools: tuple[str, ...]
    necessary: bool
    expected_relation: str = "observed"


@dataclass(frozen=True)
class EvidenceVerdict:
    requirement_id: str
    supported: bool
    reason: str
    evidence_ids: tuple[str, ...] = ()
    relation: str | None = None


@dataclass(frozen=True)
class EvidenceGap:
    requirement_id: str
    allowed_tools: tuple[str, ...]
    reason: str
    necessary: bool


def evaluate_gaps(requirements: list[EvidenceRequirement], evidence: list[EvidenceVerdict],
                  accepted_ids: set[str] | frozenset[str] = frozenset()) -> list[EvidenceGap]:
    latest = {value.requirement_id: value for value in evidence}
    result = []
    for requirement in requirements:
        verdict = latest.get(requirement.requirement_id)
        if (verdict is not None and verdict.supported and verdict.evidence_ids
            and set(verdict.evidence_ids) <= accepted_ids and verdict.relation == requirement.expected_relation):
            continue
        reason = "missing_evidence"
        if verdict is not None:
            reason = "insufficient_evidence_binding" if verdict.supported else verdict.reason
        result.append(EvidenceGap(
            requirement.requirement_id, tuple(requirement.allowed_tools),
            reason, requirement.necessary,
        ))
    return result
