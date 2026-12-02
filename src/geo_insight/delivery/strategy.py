from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService


SCORE_DIMENSIONS = ("business_gap", "intent_priority", "evidence_support", "feasibility", "cost_efficiency")
GATES = ("claim_evidence", "semantic_support", "eligibility", "fees", "authorization", "content_review", "compliance")
GROUPS = ("execution_ready", "conditional", "pending_evaluation", "blocked")
SCORE_TYPES = ("full", "preliminary", "unscored")


@dataclass(frozen=True)
class ScoringPolicy:
    version: str = "strategy-v1"
    weights: dict[str, int] = field(default_factory=lambda: dict(zip(SCORE_DIMENSIONS, (30, 20, 25, 15, 10))))
    cost_cap_minor: int | None = None
    hours_cap: float | None = None

    def __post_init__(self) -> None:
        if (not self.version or set(self.weights) != set(SCORE_DIMENSIONS)
            or any(type(weight) is not int or weight <= 0 for weight in self.weights.values())
            or sum(self.weights.values()) != 100):
            raise ValueError("Strategy policy needs versioned weights totaling 100")
        if self.cost_cap_minor is not None and (type(self.cost_cap_minor) is not int or self.cost_cap_minor < 0):
            raise ValueError("Invalid project cost limit")
        if self.hours_cap is not None and (type(self.hours_cap) not in {int, float}
                                           or not isfinite(self.hours_cap) or self.hours_cap < 0):
            raise ValueError("Invalid project labor limit")

    @classmethod
    def read(cls, path: Path) -> "ScoringPolicy":
        if path.stat().st_size > 64 * 1024:
            raise ValueError("Strategy configuration exceeds size limit")
        return cls(**json.loads(path.read_text(encoding="utf-8-sig")))


@dataclass(frozen=True)
class ScoreInput:
    level: int
    evidence: tuple[Ref, ...]
    rationale: str


@dataclass(frozen=True)
class CostEstimate:
    cost_upper_minor: int | None
    hours_upper: float | None
    evidence: tuple[Ref, ...]
    rationale: str


@dataclass(frozen=True)
class StrategyCandidate:
    strategy_id: str
    scores: dict[str, ScoreInput]
    gates: dict[str, str]
    cost: CostEstimate | None = None
    steps: tuple[str, ...] = ()
    owner_role: str | None = None
    acceptance: tuple[str, ...] = ()
    gate_evidence: dict[str, tuple[Ref, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class StrategyDecision:
    strategy_id: str
    gate: str
    reasons: tuple[str, ...]
    score_kind: str
    full_score: float | None
    preliminary_score: float | None
    coverage_weight: int
    missing_scores: tuple[str, ...]
    inputs: dict[str, ScoreInput]
    policy: ScoringPolicy
    candidate: StrategyCandidate


@dataclass(frozen=True)
class RankOverride:
    position: int
    reason: str


def _cost_level(estimate: CostEstimate | None, policy: ScoringPolicy) -> int | None:
    if estimate is None or not estimate.evidence or not estimate.rationale.strip():
        return None
    ratios = []
    for upper, cap in ((estimate.cost_upper_minor, policy.cost_cap_minor), (estimate.hours_upper, policy.hours_cap)):
        if upper is None or cap is None:
            return None
        if type(upper) not in {float, int} or not isfinite(upper) or upper < 0:
            raise ValueError("Invalid cost or labor upper bound")
        ratios.append(upper / cap if cap else (float("inf") if upper else 0))
    return sum(max(ratios) <= band for band in (0.25, 0.50, 0.75, 1.0))


def rank_strategies(results: list[StrategyDecision]) -> dict[str, dict[str, tuple[StrategyDecision, ...]]]:
    return {
        gate: {
            kind: tuple(sorted((row for row in results if row.gate == gate and row.score_kind == kind), key=_order))
            for kind in SCORE_TYPES
        }
        for gate in GROUPS
    }


def _order(row: StrategyDecision) -> tuple:
    evidence = row.inputs.get("evidence_support")
    return (-(row.coverage_weight if row.score_kind == "preliminary" else 0),
            -(row.full_score or row.preliminary_score or 0), -(evidence.level if evidence else 0), row.strategy_id)


class StrategyService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.lineage = LineageService(store)

    def decide_strategy(self, actor: Actor, candidate: StrategyCandidate, policy: ScoringPolicy) -> StrategyDecision:
        if (not candidate.strategy_id.strip() or set(candidate.scores) - set(SCORE_DIMENSIONS[:-1])
            or (set(candidate.gates) | set(candidate.gate_evidence)) - set(GATES)
            or any(value not in {"confirmed", "denied", "unknown"}
                                                       for value in candidate.gates.values())):
            raise ValueError("Invalid strategy inputs")
        inputs = dict(candidate.scores)
        cost = _cost_level(candidate.cost, policy)
        if cost is not None:
            inputs["cost_efficiency"] = ScoreInput(cost, candidate.cost.evidence, candidate.cost.rationale)
        for score in inputs.values():
            if type(score.level) is not int or not 0 <= score.level <= 4 or not score.evidence or not score.rationale.strip():
                raise ValueError("Each score requires evidence, a rationale and a valid level")
            for ref in score.evidence:
                self.lineage.trace(actor, ref, "sources")
        gates = {}
        for key in GATES:
            evidence = candidate.gate_evidence.get(key, ())
            for ref in evidence:
                self.lineage.trace(actor, ref, "sources")
            gates[key] = candidate.gates.get(key, "unknown") if evidence else "unknown"
        if cost == 0:
            gates["cost_budget"] = "denied"
        elif cost is None:
            gates["cost_budget"] = "unknown"
        reasons = tuple(f"{key}:{state}" for key, state in gates.items() if state != "confirmed")
        if "denied" in gates.values():
            gate = "blocked"
        elif not reasons:
            gate = "execution_ready"
        elif set(key for key, value in gates.items() if value == "unknown") <= {"authorization", "content_review"}:
            gate = "conditional"
        else:
            gate = "pending_evaluation"
        missing = tuple(key for key in SCORE_DIMENSIONS if key not in inputs)
        coverage = sum(policy.weights[key] for key in inputs)
        weighted = sum(inputs[key].level * policy.weights[key] for key in inputs) / 4
        score_kind = "unscored" if not coverage else "preliminary" if missing else "full"
        return StrategyDecision(candidate.strategy_id, gate, reasons, score_kind,
                                weighted if score_kind == "full" else None,
                                round(100 * weighted / coverage, 2) if score_kind == "preliminary" else None,
                                coverage, missing, inputs, policy, candidate)

    def record_decision(self, actor: Actor, decision: StrategyDecision) -> Ref:
        require_role(actor, Role.OPERATOR)
        canonical = self.decide_strategy(actor, decision.candidate, decision.policy)
        if canonical != decision:
            raise ValueError("Strategy decision must match the evidence-bound calculation")
        payload = json.dumps(asdict(decision), ensure_ascii=False, sort_keys=True)
        ref = Ref(actor.project_id, "strategy", sha256(payload.encode()).hexdigest(), 1)
        with self.store.transaction() as con:
            added = con.execute("INSERT INTO strategy_decisions VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                (actor.project_id, ref.object_id, payload))
            if added.rowcount:
                sources = {ref for score in decision.inputs.values() for ref in score.evidence}
                sources.update(ref for references in decision.candidate.gate_evidence.values() for ref in references)
                for source in sources:
                    self.lineage.add_edge(con, actor, ref, source, "derived_from")
        return ref

    def record_rank_override(self, actor: Actor, revision: Ref, override: RankOverride) -> Ref:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        require_project(actor, revision.project_id)
        if type(override.position) is not int or override.position < 1 or not override.reason.strip():
            raise ValueError("An override requires a valid position and a reason")
        with self.store.transaction() as con:
            row = con.execute("SELECT payload FROM strategy_decisions WHERE project_id=? AND strategy_id=?",
                              (actor.project_id, revision.object_id)).fetchone()
            if revision.kind != "strategy" or revision.revision != 1 or row is None:
                raise LookupError("Strategy revision is missing")
            gate = json.loads(row["payload"])["gate"]
            payload = json.dumps({**asdict(override), "actor": actor.actor_id, "gate": gate, "strategy": asdict(revision)},
                                 ensure_ascii=False, sort_keys=True)
            ref = Ref(actor.project_id, "strategy_override", sha256(payload.encode()).hexdigest(), 1)
            con.execute("INSERT INTO strategy_overrides VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, ref.object_id, payload))
            self.lineage.add_edge(con, actor, ref, revision, "derived_from")
        return ref

    def read_override(self, actor: Actor, ref: Ref) -> dict:
        require_project(actor, ref.project_id)
        with self.store.connection() as con:
            row = con.execute("SELECT payload FROM strategy_overrides WHERE project_id=? AND override_id=?",
                              (actor.project_id, ref.object_id)).fetchone()
        if ref.kind != "strategy_override" or ref.revision != 1 or row is None:
            raise LookupError("Strategy override is missing")
        return json.loads(row["payload"])
