from dataclasses import replace
import json

import pytest

from test_artifacts_reviews import fixture_case
from test_bootstrap import implementation
from test_imports import project


def sample_export(project):
    module = implementation("delivery.export")
    _, _, artifacts, _, actor, request, body, _ = fixture_case(project)
    draft = artifacts.stage_artifact(actor, request, body)
    diagnosis = implementation("casework.diagnosis").DiagnosisService(artifacts.store).read(actor, request.diagnosis)
    ref_type = implementation("core.access").Ref
    return module, module.ExportService(artifacts.store), actor, ref_type(**diagnosis["metric_scope"]), draft


def test_report_roundtrips_metrics_and_bidirectional_refs(project, tmp_path):
    m, service, actor, snapshot, draft = sample_export(project)
    report = service.export_case(actor, snapshot, m.ExportOptions())
    assert report.payload["snapshot"] == {"project_id": actor.project_id, "kind": "metrics",
                                         "object_id": snapshot.object_id, "revision": 1}
    assert report.payload["flows"]["dependents"]
    assert any(row["ref"]["object_id"] == draft.ref.object_id for row in report.payload["artifacts"])
    destination = tmp_path / "export"
    report.write(destination)
    assert json.loads((destination / "report.json").read_text(encoding="utf-8")) == report.payload
    assert (destination / "observation-counts.csv").is_file()
    report.write(destination)


def test_default_export_excludes_private_and_requires_disclosure_scope(project):
    m, service, actor, snapshot, _ = sample_export(project)
    report = service.export_case(actor, snapshot, m.ExportOptions())
    text = json.dumps(report.payload)
    assert "Official source fact" not in text and "Complete content" not in text
    assert "https://public.example/family" not in text and '"kind": "raw_evidence"' not in text
    with pytest.raises(PermissionError):
        service.export_case(actor, snapshot, m.ExportOptions(include_private=True))
    with pytest.raises(PermissionError):
        service.export_case(replace(actor, project_id="another"), snapshot, m.ExportOptions())


def test_export_keeps_partial_and_pending_cases_honest(project):
    m, service, actor, snapshot, _ = sample_export(project)
    report = service.export_case(actor, snapshot, m.ExportOptions())
    assert report.payload["cohort"] == "exploratory"
    assert report.payload["release_status"] == "pending_professional_review"
    assert report.payload["metrics"]["recommendation"]["n"] == 0
