from dataclasses import replace
from hashlib import sha256
import json

import pytest

from geo_insight.casework.questions import Question, QuestionService, SamplingConditions, Q01_PROMPT
from geo_insight.core.store import open_store
from test_bootstrap import implementation


@pytest.fixture
def project(tmp_path):
    store = open_store(tmp_path / "data" / "business.sqlite3")
    actor = store.init_project("case")
    questions = QuestionService(store).freeze_questions(
        actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律师")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 2),
    )
    return store, actor, questions


def make_obs(identity="fixture-001", answer="示例回答", status="complete", *, session=None):
    return {
        "observation_id": identity,
        "source": "豆包消费者端",
        "source_type": "fixture",
        "private_conversation_url": session or f"https://example.invalid/{identity}",
        "submitted_at": "2026-11-28T23:29:25+08:00",
        "captured_at": "2026-11-28T23:30:23+08:00",
        "timezone": "Asia/Shanghai",
        "exact_prompt": Q01_PROMPT,
        "displayed_mode": "快速",
        "session_context": "独立会话",
        "web_search_status": "not_indicated",
        "observation_status": status,
        "visible_citation_state": "not_displayed",
        "visible_citations": [],
        "answer_markdown": answer,
        "answer_sha256_utf8": sha256(answer.encode()).hexdigest(),
    }


def raw(data):
    return json.dumps(data, ensure_ascii=False).encode()


def test_legacy_sidecar_revision_and_cold_import(tmp_path, project):
    imports = implementation("observations.imports")
    store, actor, questions = project
    source = tmp_path / "read_only_source"
    source.mkdir()
    observation = make_obs()
    observation["source_type"] = "consumer_web"
    base = source / "fixture-001.json"
    base.write_bytes(raw(observation))
    revision = source / "fixture-001.references.json"
    supplement = {
        "observation_id": "fixture-001", "evidence_revision": 2,
        "visible_citation_state": "panel_and_inline_observed",
        "web_search_status": "observed",
        "panel_references": [{"ordinal": n, "title_as_visible": f"fixture {n}",
                              "url": f"https://example.invalid/{n}"} for n in range(1, 24)],
        "inline_markers": [{"panel_ordinal": n, "answer_section": str(n)} for n in range(1, 6)],
    }
    revision.write_bytes(raw(supplement))
    service = imports.ObservationService(store)
    batch = imports.read_import_directory(source, questions, "exploratory")
    receipt = service.import_batch(actor, batch)
    ref = receipt.observations[0]
    effective = service.effective_reference_view(actor, ref)
    assert (len(effective.panel), len(effective.inline), effective.revision) == (23, 5, 2)
    assert effective.state == "panel_and_inline_observed"
    from geo_insight.analytics.comparison import comparison_report
    from geo_insight.analytics.metrics import MetricQuery, MetricService
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "exploratory", "快速")).ref
    assert comparison_report(store, actor, snapshot)["observations"][0]["reference_revision"] == 2
    assert service.read(actor, ref).reference_original_state == "not_displayed"
    assert base.read_bytes() == raw(observation)
    assert revision.read_bytes() == raw(supplement)


def test_retry_conflict_and_independent_equal_answers(project):
    imports = implementation("observations.imports")
    store, actor, questions = project
    service = imports.ObservationService(store)
    records = tuple(imports.ImportRecord(raw(make_obs(f"record-{n}"))) for n in (1, 2))
    batch = imports.ImportBatch("retry", questions, "exploratory", records)
    receipt = service.import_batch(actor, batch)
    assert service.import_batch(actor, batch) == receipt
    assert len(set(receipt.observations)) == 2
    with pytest.raises(ValueError, match="conflict"):
        service.import_batch(actor, replace(batch, records=records[:1]))
    second_key = replace(batch, request_key="other")
    assert service.import_batch(actor, second_key).observations == receipt.observations


def test_invalid_blob_and_failed_observation_remain_ineligible(tmp_path, project):
    imports = implementation("observations.imports")
    store, actor, questions = project
    service = imports.ObservationService(store)
    bad = make_obs()
    bad["answer_sha256_utf8"] = "0" * 64
    request = imports.ImportBatch("bad", questions, "exploratory", (imports.ImportRecord(raw(bad)),))
    with pytest.raises(ValueError, match="hash"):
        service.import_batch(actor, request)
    assert service.list(actor, "exploratory") == []
    failed = make_obs(answer="", status="failed")
    receipt = service.import_batch(actor, replace(request, request_key="failed",
        records=(imports.ImportRecord(raw(failed)),)))
    result = service.read(actor, receipt.observations[0])
    assert result.status == "failed"
    assert not result.eligible_capture
    source = tmp_path / "input"
    source.mkdir()
    failed["attachments"] = [{"file": "../outside.txt"}]
    (source / "fixture-001.json").write_bytes(raw(failed))
    with pytest.raises(ValueError, match="attachment"):
        imports.read_import_directory(source, questions, "exploratory")


def test_attachment_manifest_must_match_service_payload(project):
    imports = implementation("observations.imports")
    store, actor, questions = project
    sample = make_obs()
    sample["attachments"] = [{"file": "capture.pdf", "sha256": sha256(b"%PDF-real").hexdigest()}]
    service = imports.ObservationService(store)
    missing = imports.ImportBatch("missing", questions, "exploratory", (imports.ImportRecord(raw(sample)),))
    with pytest.raises(ValueError, match="attachment"):
        service.import_batch(actor, missing)
    evidence = implementation("evidence.store")
    supplied = evidence.RawDocument(b"%PDF-other", "application/pdf", "capture.pdf")
    with pytest.raises(ValueError, match="attachment"):
        service.import_batch(actor, replace(missing, request_key="wrong",
            records=(imports.ImportRecord(raw(sample), attachments=(supplied,)),)))

    correct = evidence.RawDocument(b"%PDF-real", "application/pdf", "capture.pdf")
    receipt = service.import_batch(actor, replace(missing, request_key="correct",
        records=(imports.ImportRecord(raw(sample), attachments=(correct,)),)))
    links = implementation("evidence.lineage").LineageService(store)
    assert any(ref.kind == "raw_evidence" and ref.object_id == sha256(correct.content).hexdigest()
               for ref in links.trace(actor, receipt.observations[0], "sources").refs)
