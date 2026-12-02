import pytest

from geo_insight.evaluation.experiments import run_pairs, validate_pairs


def test_paired_controls_equal_and_real_remains_blocked():
    manifest = {"version": 1, "dataset": "fixture", "model": {"id": "fixture"},
                "budget": {"tool_calls": 3, "tokens": 200, "cost_micros": 0, "seconds": 20},
                "tools": ["read_source", "find_alternative"], "context_bytes": 240,
                "items": [{"id": "t", "prompt": "Which source supports the claim?",
                           "evidence": [{"id": "a", "text": "Unrelated context"},
                                        {"id": "b", "text": "CASE_RULE_VERIFIED Primary authority", "domain": "legal"}],
                           "fault": "missing_primary", "expected": "supported"}]}
    for experiment in ("E1", "E2"):
        output = run_pairs(manifest, experiment)
        left, right = output["pairs"][0]["arms"]
        assert left["controls_sha256"] == right["controls_sha256"]
        assert left["run_id"] != right["run_id"]
        assert left["dataset"] == right["dataset"] == "fixture"
        assert right["status"] == "completed"
        assert right["trace"][-1]["reason"] == "satisfied"
        assert any(event["kind"] == "replan" for event in right["trace"])
        validate_pairs(manifest, output)
        output["pairs"][0]["arms"][1] = dict(right, run_id=left["run_id"])
        with pytest.raises(ValueError, match="Duplicate run"):
            validate_pairs(manifest, output)
    with pytest.raises(PermissionError, match="G4"):
        run_pairs(dict(manifest, dataset="real"), "E1")
