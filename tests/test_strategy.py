from dataclasses import replace

import pytest

from test_bootstrap import implementation
from test_imports import project


def setup(project):
    module = implementation("delivery.strategy")
    store, actor, evidence = project
    strengths = {key: module.ScoreInput(4, (evidence,), "confirmed fixture") for key in module.SCORE_DIMENSIONS[:-1]}
    cost = module.CostEstimate(25, 1, (evidence,), "bounded fixture")
    gates = dict.fromkeys(module.GATES, "confirmed")
    return module, module.StrategyService(store), actor, module.StrategyCandidate(
        "base", strengths, gates, cost, gate_evidence=dict.fromkeys(module.GATES, (evidence,)),
    )


def test_complete_score_never_overrides_gate(project):
    m, service, actor, candidate = setup(project)
    gates = {**candidate.gates, "authorization": "unknown", "semantic_support": "denied", "compliance": "denied"}
    result = service.decide_strategy(actor, replace(candidate, gates=gates), m.ScoringPolicy(cost_cap_minor=100, hours_cap=4))
    assert result.full_score == 100 and result.gate == "blocked"
    assert set(result.reasons) == {"authorization:unknown", "semantic_support:denied", "compliance:denied"}
    unproved = service.decide_strategy(actor, replace(candidate, gate_evidence={}),
                                       m.ScoringPolicy(cost_cap_minor=100, hours_cap=4))
    assert unproved.gate == "pending_evaluation" and "authorization:unknown" in unproved.reasons


def test_weights_budget_bands_and_tie_break_recompute(project):
    m, service, actor, candidate = setup(project)
    policy = m.ScoringPolicy(cost_cap_minor=100, hours_cap=4)
    assert tuple(policy.weights.values()) == (30, 20, 25, 15, 10)
    for charge, expected in ((25, 100), (26, 97.5), (51, 95), (76, 92.5), (101, 90)):
        cost = replace(candidate.cost, cost_upper_minor=charge)
        assert service.decide_strategy(actor, replace(candidate, cost=cost), policy).full_score == expected
    assert service.decide_strategy(actor, candidate, replace(policy, cost_cap_minor=0)).gate != "execution_ready"
    a = service.decide_strategy(actor, replace(candidate, strategy_id="a"), policy)
    z = service.decide_strategy(actor, replace(candidate, strategy_id="z"), policy)
    assert [it.strategy_id for it in m.rank_strategies([z, a])["execution_ready"]["full"]] == ["a", "z"]


def test_preliminary_score_preserves_unknowns_and_ranks_in_separate_bucket(project):
    m, service, actor, candidate = setup(project)
    policy = m.ScoringPolicy(cost_cap_minor=100, hours_cap=4)
    preliminary = service.decide_strategy(actor, replace(candidate, cost=None), policy)
    lower = {key: replace(value, level=1) for key, value in candidate.scores.items()}
    complete = service.decide_strategy(actor, replace(candidate, strategy_id="ready", scores=lower,
        gates={**candidate.gates, "fees": "unknown"}), policy)
    empty = service.decide_strategy(actor, replace(candidate, strategy_id="empty", scores={}, cost=None), policy)
    ranking = m.rank_strategies([preliminary, complete, empty])["pending_evaluation"]
    assert preliminary.preliminary_score == 100 and preliminary.coverage_weight == 90
    assert preliminary.full_score is None and preliminary.missing_scores == ("cost_efficiency",)
    assert ranking["preliminary"] == (preliminary,) and ranking["full"] == (complete,)
    assert ranking["unscored"] == (empty,)


def test_operator_order_override_keeps_gate_and_inputs(project):
    m, service, actor, candidate = setup(project)
    decision = service.decide_strategy(actor, replace(candidate, gates={}), m.ScoringPolicy())
    revision = service.record_decision(actor, decision)
    change = m.RankOverride(1, "Review this pending proposal early")
    result = service.record_rank_override(actor, revision, change)
    assert service.record_rank_override(actor, revision, change) == result
    assert service.read_override(actor, result)["gate"] == decision.gate
    with pytest.raises(ValueError, match="reason"):
        service.record_rank_override(actor, revision, replace(change, reason=""))
