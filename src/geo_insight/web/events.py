import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
import re

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from geo_insight.agent.events import RunEvent
from geo_insight.agent.live import public_model_text
from geo_insight.security.redaction import public_reference_url
from geo_insight.agent.run_store import RunService
from geo_insight.collection.scheduler import sampling_summary
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store


PUBLIC_FIELDS = {
    "run_started": ("policy_version", "mode"), "plan_created": ("version",), "plan_revised": ("version", "trigger"),
    "task_admitted": ("task_id",), "attempt_reserved": ("action_id", "kind"), "attempt_started": ("action_id",),
    "attempt_settled": ("action_id", "state"), "attempt_denied": ("action_id", "reason"),
    "evidence_checked": ("task_id", "supported", "action_id", "plan_version", "relation"),
    "research_gaps": ("count",), "research_stopped": ("reason", "plan_version"),
    "research_intent_confirmed": ("kind", "intent_id"), "model_unavailable": ("task_id", "plan_version"),
    "worker_queued": (), "worker_lease": ("fence",), "worker_effect_recorded": ("action_id", "effect_seq"),
    "worker_reconciled": ("cursor",),
    "artifact_reviewed": ("revision", "state"),
    "skill_completed": ("name", "version"),
    "collection_planned": ("count", "mode"),
    "collection_slot": ("position", "state", "reason"),
    "collection_metrics": ("state", "count"),
    "collection_control": ("state",),
    "collection_worker": ("state", "reason"),
    "collection_research": ("state", "reason"),
    "collection_delivery": ("state", "count"),
    "model_call": ("model", "state", "action_id", "input_tokens", "output_tokens", "http_status", "error_type"),
    "model_intake": ("model", "state", "count"),
    "collection_captcha": ("position", "state"),
    "research_tool_result": ("tool", "state", "evidence_count"),
    'geo_strategy_skill': ('skill_id', 'version', 'stage'),
    'geo_target_selection': ('state', 'candidate_count'),
    'company_website_search': ('status',),
    'geo_business_diagnosis': ('accepted', 'rejected'),
    'geo_strategy_retrieval': ('round', 'status'),
    'geo_strategy_review': ('revision',),
    'geo_strategy_completed': ('status', 'approved', 'knowledge_count'),
    'geo_channel_research': ('count', 'read_pages'),
}

KNOWN_TASKS = {"read_metrics", "read_public_capture", "check_documented_gaps", "read_supplement", "retrieve_knowledge"}
SAFE_CODES = {"source_unavailable", "evidence_supplemented", "satisfied", "invalid_plan", "no_progress", "model_unavailable",
              "no_available_research_tasks", "plan_checkpoint_mismatch", "unauthorized_task_selection", "invalid_tool_selection",
              "tools exhausted", "replans exhausted", "tokens exhausted", "cost exhausted", "time exhausted",
              "captcha_required", "login_required", "platform_restricted", "generation_timeout", "unexpected_page",
              "page_interaction_failed", "sampling_condition_mismatch", "permission_or_control",
              "browser_busy", "collection_requires_attention", "account_unverified", "profile_busy", "budget_exhausted"}


def public_event(event: RunEvent) -> RunEvent:
    fields = {}
    if event.kind in {'geo_strategy_retrieval', 'company_website_search', 'geo_target_selection'}:
        for key in ('query', 'target'):
            if isinstance(event.data.get(key), str):
                fields[key] = public_model_text(event.data[key])[:400]
        if event.kind == 'geo_strategy_retrieval':
            fields['knowledge_ids'] = [item for item in event.data.get('knowledge_ids', [])[:8]
                                      if isinstance(item, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', item)]
        if event.kind == 'company_website_search':
            fields['urls'] = [safe for url in event.data.get('urls', [])[:5] if (safe := public_reference_url(url))]
    if event.kind == 'geo_strategy_review':
        fields['reviews'] = [{'passed': bool(row.get('passed')),
                              'issues': [public_model_text(s)[:160] for s in row.get('issues', [])[:4]]}
                             for row in event.data.get('reviews', [])[:3]]
    for key in PUBLIC_FIELDS.get(event.kind, ()):
        value = event.data.get(key)
        if type(value) in {int, bool}:
            fields[key] = value
        elif isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.: -]{1,80}", value):
            if key in {"task_id", "action_id"} and value not in KNOWN_TASKS:
                fields[key] = sha256(value.encode()).hexdigest()[:12]
            elif key in {"reason", "trigger"}:
                fields[key] = value if value in SAFE_CODES else "recorded_status"
            else:
                fields[key] = value
    return RunEvent(event.sequence, event.kind if event.kind in PUBLIC_FIELDS else "internal_event", event.at, fields)


def event_routes(store: Store, actor_for) -> APIRouter:
    router = APIRouter(prefix="/api/projects/{project_id}/runs/{run_id}")
    runs = RunService(store)

    def snapshot(actor: Actor, run: Ref) -> dict:
        with store.connection() as con:
            row = runs._run(con, actor, run)
            limits = con.execute("SELECT COALESCE(MIN(seq),0), COALESCE(MAX(seq),0) FROM run_events WHERE project_id=? AND run_id=?",
                                 (actor.project_id, run.object_id)).fetchone()
            queued = con.execute("SELECT work_state FROM worker_queue WHERE project_id=? AND run_id=?",
                                 (actor.project_id, run.object_id)).fetchone()
            collection = con.execute("SELECT state, plan, last_outcome FROM collection_runs WHERE project_id=? AND run_id=?",
                                     (actor.project_id, run.object_id)).fetchone()
            state = queued["work_state"] if queued else "recorded"
            sampling = None
            if collection:
                slots = [dict(row) for row in con.execute(
                    "SELECT slot_id, position, state, observation_id FROM collection_slots "
                    "WHERE project_id=? AND run_id=? ORDER BY position",
                    (actor.project_id, run.object_id)).fetchall()]
                sampling = sampling_summary(json.loads(collection["plan"]), slots, collection["state"])
                verdict = con.execute("""SELECT kind, data FROM run_events WHERE project_id=? AND run_id=?
                    AND kind IN ('collection_slot','collection_delivery','collection_worker','collection_control','collection_metrics')
                    ORDER BY seq DESC LIMIT 1""", (actor.project_id, run.object_id)).fetchone()
                current = json.loads(verdict["data"]).get("state") if verdict else None
                if verdict and verdict["kind"] == "collection_delivery" and sampling["state"] == "complete":
                    state = "done"
                elif (collection["state"] == "complete" and not collection["last_outcome"] and verdict
                      and verdict["kind"] in {"collection_metrics", "collection_control"}):
                    state = "running"
                elif collection["state"] in {"cancelled", "paused"} or current in {
                                            "partial_metrics", "collection_blocked", "blocked"}:
                    state = "blocked"
                elif verdict and verdict["kind"] == "collection_delivery":
                    # A phase report never turns partial or failed sampling into a completed business state.
                    state = "blocked"
                else:
                    state = "running"
        return {"run_id": run.object_id, "snapshot": json.loads(row["snapshot"]), "policy_version": runs._policy(row).version,
                "overrun": bool(row["overrun"]), "state": state, "sampling_state": sampling["state"] if sampling else None,
                "first_sequence": limits[0], "latest_sequence": limits[1]}

    def validate_cursor(known: dict, after: int) -> None:
        if after > known["latest_sequence"] or (after and after < known["first_sequence"] - 1):
            raise HTTPException(409, "事件游标已失效，请重新读取运行快照")

    @router.get("")
    def run_snapshot(run_id: str, actor: Actor = Depends(actor_for)):
        return snapshot(actor, Ref(actor.project_id, "run", run_id, 1))

    @router.get("/event-page")
    def event_page(run_id: str, after: int = Query(default=0, ge=0), actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        known = snapshot(actor, run)
        validate_cursor(known, after)
        events = [asdict(public_event(event)) for event in runs.event_page(actor, run, after, 100)]
        return {"events": events, "latest_sequence": known["latest_sequence"], "state": known["state"]}

    @router.get("/events")
    async def stream(run_id: str, request: Request, after: int = Query(default=0, ge=0), follow: bool = True,
                     last_event_id: int | None = Header(default=None, ge=0, alias="Last-Event-ID"), actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        cursor = after if last_event_id is None else last_event_id
        known = await asyncio.to_thread(snapshot, actor, run)
        validate_cursor(known, cursor)

        async def generate():
            nonlocal cursor
            idle = 0
            while not await request.is_disconnected():
                events = await asyncio.to_thread(runs.event_page, actor, run, cursor, 100)
                for event in events:
                    cursor = event.sequence
                    payload = json.dumps(asdict(public_event(event)), ensure_ascii=False, separators=(",", ":"))
                    yield f"id: {cursor}\ndata: {payload}\n\n"
                if len(events) == 100:
                    continue
                if not follow:
                    return
                latest = await asyncio.to_thread(snapshot, actor, run)
                if latest["state"] in {"done", "blocked"} and cursor >= latest["latest_sequence"]:
                    return
                if events:
                    idle = 0
                else:
                    idle += 1
                    if idle % 15 == 0:
                        yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    return router
