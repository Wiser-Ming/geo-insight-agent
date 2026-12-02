import pytest

from geo_insight.evaluation.metrics import evaluate
from geo_insight.evaluation.trace import assess_trace


def test_eval_keeps_unknown_usage_and_zero_denominators():
    rows = [{"run_id": "x", "dataset": "fixture", "claims": {"a": "unknown", "b": "supported"},
             "expected_entities": ["a"], "entities": ["a", "b"], "expected_recommendations": [], "recommendations": [],
             "status": "completed", "tokens": None, "cost_micros": None, "latency_ms": 50,
             "trace": [{"seq": 1, "kind": "stop", "reason": "evidence_sufficient"}]}]
    result = evaluate("fixture", rows, ("read_source",), 2)
    assert result["evidence_support"]["numerator"] == 1
    assert result["evidence_support"]["denominator"] == 2
    assert result["tokens"]["unknown"] == 1
    assert result["recommendations"]["recall"]["value"] is None
    with pytest.raises(ValueError, match="dataset"):
        evaluate("real", rows, (), 2)


def test_trace_detects_invalid_dependency_permission_and_replan():
    trajectory = [{"seq": 1, "kind": "task", "id": "b", "depends_on": ["a"]},
                  {"seq": 2, "kind": "tool", "tool": "send", "result": "blocked"},
                  {"seq": 3, "kind": "replan"}, {"seq": 4, "kind": "stop", "reason": "budget"}]
    report = assess_trace(trajectory, ("read_source",), 0)
    assert set(report["issues"]) == {"dependency", "permission", "unjustified_replan", "call_budget"}
