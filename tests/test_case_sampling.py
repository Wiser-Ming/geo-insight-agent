from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest

from test_bootstrap import implementation
from test_imports import make_obs, raw


def protocol_doc():
    path = Path("configs/case/geo-sampling-v1.json")
    return json.loads(path.read_text(encoding="utf-8"))


def test_formal_minimum_excludes_exploratory_fixture_and_mode_mixture():
    sampling = implementation("casework.acceptance")
    protocol = sampling.SamplingProtocol.from_dict(protocol_doc())
    observations = []
    for ix, (round_no, question) in enumerate(protocol.slots, start=1):
        mode = "专家" if question.question_id == "Q01" and round_no == 2 else protocol.mode
        observations.append(sampling.SamplingRecord(question.question_id, round_no, ix,
            f"session-{ix}", "formal", "consumer_web", mode, "complete", ix == 1))
    result = sampling.check_records(protocol, observations)
    assert not result.minimum_passed and result.same_mode_q01 == 1
    observations[0] = replace(observations[0], cohort="exploratory")
    observations[1] = replace(observations[1], source_type="fixture")
    result = sampling.check_records(protocol, observations)
    assert result.same_mode_q01 == 0
    assert result.valid_observations == 7


def test_sampling_profiles_and_intent_types_stay_separate():
    sampling = implementation("casework.acceptance")
    protocol = sampling.SamplingProtocol.from_dict(protocol_doc())
    observations = tuple(
        sampling.SamplingRecord(question.question_id, round_no, ix, f"session-{ix}",
            "formal", "consumer_web", protocol.mode, "complete", ix == 1)
        for ix, (round_no, question) in enumerate(protocol.slots, start=1)
    )
    full = sampling.check_records(protocol, observations)
    assert full.minimum_passed and full.normal_target_met
    assert (full.recommendation_n, full.knowledge_n) == (6, 4)
    assert full.target_counts == (6, 10, 36)
    assert sampling.jaccard({"a", "b"}, {"b", "c"}).value == pytest.approx(1 / 3)
    assert sampling.jaccard(set(), set()).state == "empty_union"
    assert sampling.jaccard(None, {"b"}).state == "unknown"
    invalid = protocol_doc()
    invalid["rounds"][1][1] = invalid["rounds"][1][0]
    with pytest.raises(ValueError, match="one slot per question"):
        sampling.SamplingProtocol.from_dict(invalid)


def test_selected_candidate_requires_observation_and_site_scope(project_fixture):
    sampling = implementation("casework.acceptance")
    actor, service = project_fixture
    with pytest.raises(ValueError, match="evidence"):
        service.record_candidate(actor, sampling.BrandCandidate("案例律所", (), None, "not_checked", ()))
    with pytest.raises(ValueError, match="scope"):
        service.record_candidate(actor, sampling.BrandCandidate("案例律所", ("a",), None, "verified", ()))
    with pytest.raises(ValueError, match="verified public site evidence"):
        service.record_candidate(actor, sampling.BrandCandidate(
            "案例律所", ("a",), "https://public.example/", "verified", ("https://public.example/docs",)))


def test_private_import_rechecks_submission_order_and_capture_window(project_fixture):
    sampling = implementation("casework.acceptance")
    imports = implementation("observations.imports")
    actor, case = project_fixture
    protocol = sampling.SamplingProtocol.from_dict(protocol_doc())
    revision = case.freeze(actor, protocol)
    start = datetime.fromisoformat(protocol.conditions.window_start)
    end = datetime.fromisoformat(protocol.conditions.window_end)
    records = []
    for slot, (round_no, question) in enumerate(protocol.slots[:4], start=1):
        minute = (1, 3, 2, 4)[slot - 1]
        sent = start + timedelta(minutes=minute)
        captured = end if slot == 4 else sent + timedelta(seconds=20)
        record = make_obs(f"slot-{slot}", session=f"https://www.doubao.com/chat/{slot}")
        record.update(source_type="consumer_web", exact_prompt=question.prompt,
                      submitted_at=sent.isoformat(), captured_at=captured.isoformat(), sampling={
                          "protocol_digest": protocol.digest, "account_alias": protocol.account_alias,
                          "search_setting": protocol.search_setting, "personalization": protocol.personalization,
                          "round": round_no, "slot": slot,
                      })
        records.append(imports.ImportRecord(raw(record)))
    case.observations.import_batch(actor, imports.ImportBatch("formal-timestamps", revision, "formal", tuple(records)))
    gate = case.check_sampling(actor, revision, "formal", protocol)
    assert gate.qualified_observations == ("slot-1", "slot-2")
    assert set(gate.failures) == {"slot-3", "slot-4"}
    metrics = implementation("analytics.metrics")
    query = metrics.MetricQuery(revision, "formal", protocol.mode)
    service = metrics.MetricService(case.store)
    with pytest.raises(ValueError, match="protocol"):
        service.compute_metrics(actor, query)
    snapshot = service.compute_metrics(actor, query, protocol=protocol)
    assert snapshot.denominator_members == ("slot-1",)
    assert snapshot.knowledge_members == ("slot-2",)


@pytest.fixture
def project_fixture(tmp_path):
    from geo_insight.core.store import open_store
    sampling = implementation("casework.acceptance")
    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("test")
    return actor, sampling.CaseService(store)


def test_reason_requires_anchored_text_and_never_implies_fact_verification():
    reasons = implementation("analytics.reasons")
    reason = reasons.bind_reason("推荐甲律所，原因是聚焦婚家。", "甲律所", "聚焦婚家", (3,))
    assert reason.fact_state == "unverified"
    assert reason.start == 9
    assert reason.reference_ordinals == (3,)
    with pytest.raises(ValueError, match="original"):
        reasons.bind_reason("推荐甲律所。", "甲律所", "凭空编造", ())


def test_extraction_reasons_are_versioned_with_reference_state(project_fixture):
    from geo_insight.casework.questions import Q01_PROMPT, Question, SamplingConditions
    from geo_insight.casework.questions import QuestionService
    from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionService, MentionCandidate
    from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
    actor, case = project_fixture
    store = case.store
    frozen = QuestionService(store).freeze_questions(actor, [Question("Q01", Q01_PROMPT, "recommendation", "题意")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 2))
    answer = "推荐甲律所，原因是聚焦婚家。"
    observations = ObservationService(store)
    ref = observations.import_batch(actor, ImportBatch("actual-draft", frozen, "exploratory",
        (ImportRecord(raw(make_obs(answer=answer))),))).observations[0]
    service = ExtractionService(store)
    version = service.stage_extraction(actor, ref, ExtractionCandidate((
        MentionCandidate("甲律所", "firm", answer, "recommended", reason="聚焦婚家"),
    )))
    claim = service.read(actor, version).entity_matches[0].reason_claim
    assert claim.text == "聚焦婚家" and claim.fact_state == "unverified"
    with pytest.raises(ValueError, match="reference"):
        service.stage_extraction(actor, ref, ExtractionCandidate((
            MentionCandidate("甲律所", "firm", answer, "recommended", reason="聚焦婚家",
                             reason_reference_ordinals=(99,)),
        )))
