from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from typing import TypedDict
from urllib.error import HTTPError

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, BudgetPolicy
from geo_insight.agent.events import append_event
from geo_insight.agent.live import LiveModel, extract_live_mentions, live_run_record
from geo_insight.agent.plan import PlanService
from geo_insight.analytics.automatic import extract_visible_candidates
from geo_insight.analytics.extraction import ExtractionService
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.collection.browser import BrowserManager
from geo_insight.collection.capability import BrowserPermission, check_browser_permission
from geo_insight.collection.collectors import AuthorizedBrowserCollector, ObservationCollector
from geo_insight.collection.graph import CollectionState, build_collection_graph
from geo_insight.collection.planning import SamplingProfile, expand_questions, freeze_plan
from geo_insight.collection.scheduler import CollectionService
from geo_insight.collection.verification import CaptchaHandoff
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.delivery.report_revisions import DeliveryRevisionService
from geo_insight.worker.case_research import run_local_research


class SupervisorState(CollectionState, total=False):
    stage: str
    snapshots: list[dict]


def build_supervisor(store: Store, service: CollectionService, actor: Actor,
                     collector: ObservationCollector | None, checkpointer, *, retry_research: bool = False):
    graph = StateGraph(SupervisorState)

    def model_for(run):
        if not live_run_record(store, actor, run):
            return None
        try:
            configured = LiveModel.configured()
            return configured.session(store, actor, run) if configured else None
        except (ValueError, PermissionError):
            return None

    async def completed_collection(state: SupervisorState) -> dict:
        run = Ref(actor.project_id, "run", state["run_id"], 1)
        if service.status(actor, run)["state"] != "complete":
            raise ValueError("Downstream-only execution requires a completed collection")
        return {"collection_status": "complete"}

    collection = build_collection_graph(service, actor, collector) if collector else completed_collection
    graph.add_node("collection", collection)

    def statistics(state: SupervisorState) -> dict:
        run = Ref(actor.project_id, "run", state["run_id"], 1)
        detail = service.status(actor, run)
        live = detail["mode"] == "browser_live"
        cohort = "formal" if live else "exploratory"
        extraction = ExtractionService(store)
        model = model_for(run)
        observed_modes = set()
        new_observations = []
        for row in detail["slots"]:
            if row["state"] == "imported":
                ref = Ref(actor.project_id, "observation", row["observation_id"], 1)
                observation = service.observations.read(actor, ref)
                observed_modes.add(observation.mode)
                if extraction.current(actor, ref) is None:
                    new_observations.append((ref, observation.answer))
        if model:
            if detail["state"] == "complete":
                for offset in range(0, len(new_observations), 10):
                    batch = new_observations[offset:offset + 10]
                    try:
                        candidates = extract_live_mentions(model, batch)
                    except (BudgetExceeded, HTTPError, OSError, RuntimeError, ValueError):
                        candidates = {ref: extract_visible_candidates(answer) for ref, answer in batch}
                    for ref, candidate in candidates.items():
                        extraction.stage_extraction(actor, ref, candidate)
        else:
            for ref, answer in new_observations:
                extraction.stage_extraction(actor, ref, extract_visible_candidates(answer))
        metrics = MetricService(store)
        snapshots = []
        for mode in sorted(observed_modes):
            scope = MetricQuery(Ref(**detail["plan"]["question_set"]), cohort, mode,
                                collection_run_id=run.object_id, source_type="consumer_web" if live else "fixture")
            snapshots.append(asdict(metrics.compute_metrics(actor, scope).ref))
        sampling = detail["sampling"]
        stage = ("metrics_ready" if sampling["state"] == "complete" and len(snapshots) == 1
                 else "partial_metrics" if snapshots else "collection_blocked")
        with store.transaction() as con:
            append_event(con, run, "collection_metrics", {"state": stage, "count": len(snapshots)})
        return {"stage": stage, "snapshots": snapshots}

    def research(state: SupervisorState) -> dict:
        if len(state.get("snapshots") or ()) != 1:
            return {}
        run = Ref(actor.project_id, "run", state["run_id"], 1)
        metric = Ref(**state["snapshots"][0])
        with service._claim(actor, run) as lease:
            if lease is None:
                return {}
            revisions = DeliveryRevisionService(store)
            frozen = None
            # The pointer, the frozen history and the cleared result move together inside the
            # lease-fenced write transaction, so an interrupted recompute can never keep a stale
            # metric_id that a later resume would silently reuse.
            with store.transaction() as con:
                row = con.execute(
                    "SELECT metric_id, result FROM collection_research WHERE project_id=? AND run_id=?",
                    (actor.project_id, run.object_id)).fetchone()
                if row is None:
                    con.execute("INSERT INTO collection_research (project_id, run_id, metric_id) VALUES (?, ?, ?)",
                                (actor.project_id, run.object_id, metric.object_id))
                elif row["metric_id"] != metric.object_id:
                    frozen = revisions._freeze_current(con, (actor.project_id, run.object_id))
                    con.execute("""UPDATE collection_research SET metric_id=?, result=NULL, delivery=NULL
                                   WHERE project_id=? AND run_id=?""",
                                (metric.object_id, actor.project_id, run.object_id))
                    append_event(con, run, "collection_research", {"state": "recomputed"})
                elif row["result"] is not None and not retry_research:
                    return {}
            if service.runs.research_snapshot(actor, run) != metric:
                return {}
            detail = service.status(actor, run)
            model = model_for(run)
            if model and detail["state"] != "complete":
                return {}
            seed = next(slot["prompt"] for slot in detail["plan"]["slots"] if slot["question_id"] == "Q01")
            plan = PlanService(service.runs).current(actor, run)
            try:
                if model and model.intent.get('knowledge_workflow'):
                    from geo_insight.agent.business_search import BusinessSearch
                    from geo_insight.analytics.comparison import comparison_report
                    from geo_insight.casework.opportunity import select_opportunity
                    from geo_insight.security.egress import PublicReader
                    from geo_insight.agent.skills import SkillRegistry
                    receipt, _ = SkillRegistry(store).load_strategy('target_selection')
                    reader = PublicReader()
                    service_terms = tuple(dict.fromkeys([model.intent.get('service', ''), *model.intent.get('service_terms', [])]))
                    selection = select_opportunity(store, actor, run, metric, comparison_report(store, actor, metric),
                        topic=seed, region=model.intent.get('region', ''), service_terms=service_terms,
                        specified_brand=model.intent.get('target_brand'), reader=reader,
                        search=BusinessSearch(store, actor, run, reader),
                        research_round=min(2, 1 + ((detail.get('research') or {}).get('target_selection') or {}).get('research_round', 0)) if retry_research else 0)
                    with store.transaction() as con:
                        append_event(con, run, 'geo_strategy_skill', receipt)
                        append_event(con, run, 'geo_target_selection', {'state': selection['stop_reason'],
                            'target': (selection.get('selected_candidate') or {}).get('name'),
                            'candidate_count': len(selection['candidates'])})
                    result = {'run_id': run.object_id, 'mode': 'deepseek_live', 'target_selection': selection,
                              'stop_reason': selection['stop_reason'], 'gaps': [], 'plan_version': 1,
                              'selected_tools': ['company_website_search', 'read_public']}
                else:
                    result = run_local_research(store, actor, run, metric, seed,
                                            store.path.parent / "collection-research-checkpoints.sqlite3",
                                            checkpoint_scope=metric.object_id, prior_plan=plan, live_model=model,
                                            retry_model=retry_research)
            except (BudgetExceeded, HTTPError, OSError, RuntimeError, ValueError) as error:
                if model is None:
                    raise
                result = {"run_id": run.object_id, "mode": "deepseek_live",
                          "stop_reason": "budget_exhausted" if isinstance(error, BudgetExceeded) else "model_unavailable",
                          "gaps": [], "selected_tools": []}
            result["snapshot"] = asdict(metric)
            if frozen is not None:
                result["superseded_revision"] = frozen
            with store.transaction() as con:
                cursor = con.execute(
                    """UPDATE collection_research SET result=? WHERE project_id=? AND run_id=?
                       AND (result IS NULL OR ?) AND metric_id=?""",
                    (json.dumps(result, ensure_ascii=False), actor.project_id, run.object_id,
                     retry_research, metric.object_id))
                if cursor.rowcount:
                    append_event(con, run, "collection_research",
                                 {"state": "complete" if not result["gaps"] and result.get("stop_reason") == "satisfied" else "partial",
                                  "reason": result.get("stop_reason")})
        return {}

    def delivery(state: SupervisorState) -> dict:
        run = Ref(actor.project_id, "run", state["run_id"], 1)
        with service._claim(actor, run) as lease:
            if lease is None:
                return {}
            detail = service.status(actor, run)
            if not detail["research"]:
                return {}
            existing = detail["delivery"]
            if existing and existing.get("state") == "ready_for_review" and not retry_research:
                return {}
            DeliveryRevisionService(store).refresh(actor, run, allow_partial=True)
        return {}

    graph.add_node("statistics", statistics)
    graph.add_node("research", research)
    graph.add_node("delivery", delivery)
    graph.add_edge(START, "collection")
    graph.add_edge("collection", "statistics")
    graph.add_edge("statistics", "research")
    graph.add_edge("research", "delivery")
    graph.add_edge("delivery", END)
    return graph.compile(checkpointer=checkpointer)


async def run_browser_research(store: Store, actor: Actor, *, seed: str, profile: SamplingProfile,
                               start: datetime, end: datetime, budget: BudgetPolicy, mode: str,
                               permission: BrowserPermission | None = None,
                               fixture: Path | None = None, selectors=None) -> dict:
    check_browser_permission(mode, actor.project_id, permission, datetime.now(timezone.utc),
                             planned_slots=profile.question_count * profile.repetitions)
    questions = expand_questions(seed, profile.question_count)
    plan = freeze_plan(store, actor, seed, questions, profile, start, end)
    service = CollectionService(store, permission)
    run = service.create(actor, plan, mode, budget)
    return await continue_browser_research(store, actor, run, permission=permission, fixture=fixture,
                                           selectors=selectors)


async def continue_browser_research(store: Store, actor: Actor, run: Ref, *,
                                    permission: BrowserPermission | None = None,
                                    fixture: Path | None = None, reconcile: bool = False,
                                    selectors=None, retry_research: bool = False,
                                    captcha: CaptchaHandoff | None = None, shutdown_requested=None) -> dict:
    service = CollectionService(store, permission)
    detail = service.status(actor, run)
    count = len(detail["slots"])
    captcha_deadline = None
    if captcha and permission and detail["state"] != "complete":
        captcha_deadline = min(datetime.fromisoformat(detail["plan"]["window_end"]), permission.valid_until)

    def waiting_for_captcha() -> bool:
        current = service.status(actor, run)
        slot = next((row for row in current["slots"] if row["state"] not in {"imported", "failed", "cancelled"}), None)
        return current["state"] == "running" and slot is not None and slot["failure"] == "captcha_required"

    def can_wait() -> bool:
        if (captcha_deadline is None or datetime.now(timezone.utc) >= captcha_deadline
            or (shutdown_requested and shutdown_requested())):
            return False
        with store.connection() as con:
            return service._run(con, actor, run)["state"] == "running"

    def analysis_input_signature(detail: dict) -> str:
        """Bind downstream re-runs to the exact member and evidence revisions they analysed."""
        parts = []
        for slot in detail["slots"]:
            if slot["state"] != "imported" or not slot["observation_id"]:
                continue
            observation = Ref(actor.project_id, "observation", slot["observation_id"], 1)
            view = service.observations.effective_reference_view(actor, observation)
            extraction = ExtractionService(store).current(actor, observation)
            parts.append([slot["observation_id"], view.revision, extraction.ref.revision if extraction else 0])
        return sha256(json.dumps(sorted(parts)).encode()).hexdigest()[:16]

    async def progress(collector: ObservationCollector | None, *, downstream: bool = False) -> SupervisorState:
        thread = run.object_id if not downstream else f"{run.object_id}:downstream:{analysis_input_signature(service.status(actor, run))}"
        config = {"configurable": {"thread_id": thread}, "recursion_limit": 2 * count + 20}
        async with AsyncSqliteSaver.from_conn_string(str(store.path.parent / "collection-checkpoints.sqlite3")) as saver:
            graph = build_supervisor(store, service, actor, collector, saver, retry_research=retry_research)
            existing = await graph.aget_state(config)
            return await graph.ainvoke(None if existing.next and not retry_research else {"run_id": run.object_id}, config)

    if detail["state"] == "complete":
        result = await progress(None, downstream=True)
    else:
        profile = SamplingProfile(**detail["plan"]["profile"])
        source = service.preflight(actor, run, reconcile=reconcile)
        if detail["mode"] == "browser_live":
            from geo_insight.collection.skill_adapter import SkillBrowserSession

            profile_root = Path(environ.get("GEO_COLLECTION_PROFILE_ROOT") or store.path.parent)
            shared = BrowserManager(profile_root, actor.project_id)
            account_profile = shared.account_profile(permission.account_alias) if permission else None
            async with SkillBrowserSession(
                store, profile, profile_dir=account_profile,
                channel=environ.get("GEO_COLLECTION_BROWSER_CHANNEL"),
                screenshot=bool(permission and permission.allow_screenshots),
                account_selector=selectors.account_identity if selectors is not None else None,
                expected_identity_sha256=permission.account_identity_sha256 if permission else None,
                require_identity=True,
            ) as collector:
                if reconcile and not (captcha and waiting_for_captcha()):
                    await service.reconcile(actor, run, collector)
                result = await progress(collector)
                while captcha and waiting_for_captcha():
                    verified = await captcha.wait(collector.focus_browser, collector.check_browser_ready, can_wait,
                                                  is_open=collector.browser_is_open)
                    if not verified:
                        if captcha_deadline and datetime.now(timezone.utc) >= captcha_deadline:
                            result["collection_status"] = "outside_sampling_window"
                        break
                    if service.confirm_captcha(actor, run) == "awaiting_reconciliation":
                        if await service.reconcile(actor, run, collector, captcha_verified=True) == "budget_exhausted":
                            result["collection_status"] = "budget_exhausted"
                            break
                    result = await progress(collector)
        else:
            manager = BrowserManager(store.path.parent, actor.project_id, fixture=fixture)
            async with manager.open(detail["mode"], permission=permission, planned_slots=count) as (_, adapter):
                collector = AuthorizedBrowserCollector(adapter, profile, source, screenshot=bool(
                    source == "consumer_web" and permission and permission.allow_screenshots))
                if reconcile:
                    await service.reconcile(actor, run, collector)
                result = await progress(collector)
    detail = service.status(actor, run)
    snapshots = [MetricService(store).read_snapshot(actor, Ref(**ref)) for ref in result["snapshots"]]
    failed = sum(slot["state"] == "failed" for slot in detail["slots"])
    outcome = ("split_metrics" if result["collection_status"] == "complete" and len(snapshots) != 1
               else "partial" if failed and result["collection_status"] == "complete"
               else result["collection_status"])
    service.record_outcome(actor, run, outcome)
    detail["outcome"] = outcome
    return {**detail, "stage": result["stage"], "collection_status": result["collection_status"],
            "completed": sum(slot["state"] == "imported" for slot in detail["slots"]), "planned": count,
            "metric_snapshot": snapshots[0] if len(snapshots) == 1 else None, "metric_snapshots": snapshots}
