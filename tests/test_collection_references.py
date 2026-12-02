import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from time import monotonic, sleep

import pytest

from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionService
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.collection.browser import BrowserManager
from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.doubao_page import BrowserCollectionError, BrowserResponse
from geo_insight.collection.planning import CollectionSlot
from geo_insight.collection.planning import SamplingProfile, expand_questions, freeze_plan
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from test_collection import exercise
from test_skill_adapter import FakeWorker, OTHER, PROMPT, SESSION, _collect, _collector


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "changed_turn"])
def test_verified_answer_survives_reference_timeout_and_navigation(reconcile, failure):
    class CitationFailure(FakeWorker):
        def wait_result(self, timeout, prompt=None, deadline=None):
            return {**super().wait_result(timeout, prompt=prompt, deadline=deadline), "turn_key": "answer-1"}

        def read_active_references(self, *, session, prompt, answer, turn_key, deadline):
            self.read_started = datetime.now(timezone.utc)
            assert (session, prompt, answer, turn_key) == (SESSION, PROMPT, "回答正文", "answer-1")
            if failure == "timeout":
                raise TimeoutError("references")
            self.session = OTHER
            return {"bound": False, "panel": [{"url": "https://example.org/foreign"}],
                    "inline": [], "panel_state": "observed", "inline_state": "not_displayed"}

    worker = CitationFailure()
    if reconcile:
        slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
        response = asyncio.run(_collector(worker).reconcile(slot, SESSION, 5))
    else:
        response, _ = _collect(worker)
    assert response.status == "complete"
    assert response.session_url == SESSION
    assert response.answer == "回答正文"
    assert response.panel == response.inline == ()
    assert response.panel_state == response.inline_state == "unknown"
    assert response.captured_at <= worker.read_started


def test_adapter_keeps_visible_ordinals_after_filtering():
    class PartialPanel(FakeWorker):
        def wait_result(self, timeout, prompt=None, deadline=None):
            return {**super().wait_result(timeout, prompt=prompt, deadline=deadline), "turn_key": "bound"}

        def read_active_references(self, **expected):
            return {"bound": True, "panel_state": "observed", "inline_state": "observed",
                    "panel": [{"ordinal": 1, "title": "Local", "url": "https://127.0.0.1/private"},
                              {"ordinal": 2, "title": "Public", "url": "https://example.com/reference"}],
                    "inline": [{"text": "[1]", "start": 2, "end": 5, "url": None, "panel_ordinal": 1},
                               {"text": "[2]", "start": 5, "end": 8, "url": None, "panel_ordinal": 2}]}

    response, _ = _collect(PartialPanel(answer="来源[1][2]"))
    assert [entry["ordinal"] for entry in response.panel] == [2]
    assert response.panel_state == "unknown"
    assert response.inline_state == "observed"
    assert [entry["panel_ordinal"] for entry in response.inline] == [None, 2]


def test_adapter_preserves_direct_anchor_when_panel_target_disagrees():
    worker = FakeWorker(citations={
        "panel_state": "observed", "inline_state": "observed",
        "panel": [{"ordinal": 1, "title": "Panel page", "url": "https://example.org/panel"}],
        "inline": [{"text": "回答", "start": 0, "end": 2, "url": "https://example.net/direct", "panel_ordinal": 1}],
    })
    response, _ = _collect(worker)
    assert response.inline[0]["url"] == "https://example.net/direct"
    assert response.inline[0]["panel_ordinal"] is None


@pytest.fixture
def completed_references(tmp_path):
    store, actor, run, captures = exercise(tmp_path, interrupted=False)
    source = CollectionService(store)
    plan = source.status(actor, run)["plan"]
    query = MetricQuery(Ref(**plan["question_set"]), "exploratory", "unknown",
                        collection_run_id=run.object_id, source_type="fixture")
    initial = MetricService(store).compute_metrics(actor, query)
    cls = run_path(str(Path(__file__).resolve().parents[1] / "examples/reconcile_collection_references.py"))["ReferenceReconciliation"]
    observation = captures[0]
    context = cls(store, actor, run.object_id, observation.ref.object_id, initial.ref.object_id)
    response = BrowserResponse("complete", "http://127.0.0.1:18004/chat/1", observation.answer,
                               ({"ordinal": 1, "title": "First", "url": "https://example.org/source"},),
                               (), "panel_observed", "unknown", "unknown", "unknown",
                               datetime.now(timezone.utc), panel_state="observed", inline_state="unknown")
    return context, source, actor, run, observation, initial, response


def test_reference_reconciliation_rejects_answer_change_before_opening_references():
    class UnexpectedRead(FakeWorker):
        def read_active_references(self, **identity):
            raise AssertionError("must not open references for a different answer")

    worker = UnexpectedRead()
    slot = CollectionSlot("slot-1", "Q01", PROMPT, 1, 1)
    match = sha256("the saved answer".encode()).hexdigest()
    with pytest.raises(BrowserCollectionError, match="reconciliation_answer_mismatch"):
        asyncio.run(_collector(worker).reconcile(slot, SESSION, 3, expected_answer_sha256=match))


def test_reference_reconciliation_uses_only_exact_original_sample(completed_references):
    context, source, actor, run, observation, initial, response = completed_references
    with pytest.raises(ValueError, match="session fingerprint"):
        context.stage(replace(response, session_url=response.session_url + "-different"))
    with pytest.raises(ValueError, match="answer hash"):
        context.stage(replace(response, answer="Different answer"))
    stage = context.stage(response)
    with pytest.raises(ValueError, match="capture binding"):
        context.apply({**stage, "run_id": "unrelated-run"})
    other = completed_references[0].__class__
    with pytest.raises(LookupError, match="collected observation"):
        other(source.store, actor, run.object_id, "elsewhere", initial.ref.object_id)
    assert source.observations.effective_reference_view(actor, observation.ref).revision == 1


def test_reference_supplement_retries_preserve_original_and_snapshot(completed_references):
    context, source, actor, run, observation, initial, response = completed_references
    before = source.verify_collection(actor, run)
    staged = context.stage(response)
    first = context.apply(staged)
    assert first == context.apply(staged)
    with pytest.raises(ValueError, match="Reference evidence revision conflict"):
        conflict = {**staged, "panel_references": [{"ordinal": 1, "title": "Other", "url": "https://example.net/other"}]}
        context.apply(conflict)
    after = source.verify_collection(actor, run)
    assert after["capture_complete"] == before["capture_complete"]
    assert after["sampling"] == before["sampling"] and after["observations"] == before["observations"]
    assert set(before["metric_snapshots"]) < set(after["metric_snapshots"])
    assert after["current_snapshot"]["object_id"] in after["metric_snapshots"]
    assert after["metrics_verified"] is True
    assert source.observations.read(actor, observation.ref).original == observation.original
    assert MetricService(source.store).read_snapshot(actor, initial.ref)["panel_checked_members"]


def test_reference_supplement_replay_pins_original_extraction_versions(completed_references):
    context, source, actor, _, observation, _, response = completed_references
    staged = context.stage(response)
    expected = context.apply(staged)
    ExtractionService(source.store).stage_extraction(actor, observation.ref, ExtractionCandidate(()))
    assert context.apply(staged) == expected


def test_reference_reconciliation_receipt_pins_new_bundle_and_snapshot(completed_references):
    context, source, actor, run, observation, initial, response = completed_references
    receipt = context.apply(context.stage(response))
    assert receipt["observation_id"] == observation.ref.object_id
    assert receipt["reference_revision"] == 2
    revision = source.observations.effective_reference_view(actor, observation.ref, 2)
    assert receipt["reference_sha256"] == revision.original.object_id
    assert receipt["snapshot_id"] != initial.ref.object_id
    assert receipt["domains"]["example.org"]["panel"]["numerator_members"] == [observation.ref.object_id]
    assert receipt["domains"]["example.org"]["inline"]["unknown_members"] == [observation.ref.object_id]
    assert receipt["panel_state"] == "observed"
    assert "session_url" not in str(receipt) and "127.0.0.1" not in str(receipt)


def test_explicit_supplement_rejects_conflicting_inline_targets(completed_references):
    context, source, actor, _, observation, _, response = completed_references
    staged = context.stage(replace(
        response, inline_state="observed", citation_state="panel_and_inline_observed",
        inline=({"text": "identical", "start": 0, "end": 9,
                 "url": "https://example.net/direct", "panel_ordinal": 1},),
    ))
    with pytest.raises(ValueError, match="Conflicting inline reference targets"):
        context.apply(staged)
    assert source.observations.effective_reference_view(actor, observation.ref).revision == 1


def test_reference_capture_rejects_a_different_approved_account_before_opening(completed_references, tmp_path, monkeypatch):
    context, _, actor, _, _, _, _ = completed_references
    capture = run_path(str(Path(__file__).resolve().parents[1] / "examples/reconcile_collection_references.py"))["_capture"]
    context.mode = "browser_live"
    context.raw["account_fingerprint"] = "1" * 16
    context.binding["session_fingerprint"] = sha256(SESSION.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    permission = BrowserPermission(actor.project_id, "different-account", "fixture-approval",
                                   now - timedelta(hours=1), now + timedelta(hours=1), 1, 1)
    BrowserManager(context.store.path.parent, actor.project_id).account_profile(permission.account_alias).mkdir(parents=True)
    session_file = tmp_path / "session.txt"
    session_file.write_text(SESSION, encoding="utf-8")
    monkeypatch.setitem(capture.__globals__, "read_browser_settings",
                        lambda _: (permission, SimpleNamespace(account_identity=None)))

    def forbidden_browser(*args, **kwargs):
        pytest.fail("A mismatched account must not open the browser")

    monkeypatch.setitem(capture.__globals__, "SkillBrowserSession", forbidden_browser)
    with pytest.raises(PermissionError, match="original collection account"):
        asyncio.run(capture(context, tmp_path / "approved.json", session_file))


def test_reference_reconciliation_rejects_malformed_staged_evidence(completed_references):
    context, _, _, _, _, _, response = completed_references
    with pytest.raises(ValueError, match="evidence object"):
        context.apply([])
    staged = context.stage(response)
    del staged["inline_state"]
    with pytest.raises(ValueError, match="missing required fields"):
        context.apply(staged)


def test_reference_timeout_does_not_freeze_next_sampling_slot(tmp_path):
    class SlowPanel(FakeWorker):
        def read_active_references(self, *, deadline, **_):
            sleep(max(0, deadline - monotonic()))
            raise TimeoutError("optional panel")

    store = open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    now = datetime.now(timezone.utc)
    permission = BrowserPermission("case", "test-account", "fixture-approval", now - timedelta(minutes=1),
                                   now + timedelta(minutes=5), 2, 0.005)
    plan = freeze_plan(store, actor, PROMPT, expand_questions(PROMPT, 1),
                       SamplingProfile(question_count=1, repetitions=2), now, now + timedelta(minutes=2))
    source = CollectionService(store, permission)
    run = source.create(actor, plan, "browser_live", BudgetPolicy(
        tasks=5, tools=5, run_seconds=300, task_seconds=1.15, external_seconds=3, cost_limit_micros=0,
    ))
    assert asyncio.run(source.advance(actor, run, _collector(SlowPanel()))) == "imported"
    assert asyncio.run(source.advance(actor, run, _collector(FakeWorker(session=OTHER)))) == "imported"
    with store.connection() as con:
        assert con.execute("SELECT overrun FROM runs WHERE run_id=?", (run.object_id,)).fetchone()[0] == 0
