import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
from os import environ
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urldefrag, urlsplit
from urllib.error import HTTPError
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, ConfigDict, Field

from geo_insight.agent.budgets import BudgetExceeded, BudgetPolicy
from geo_insight.agent.events import append_event
from geo_insight.agent.live import LiveModel, live_run_record, plan_live_run
from geo_insight.agent.public_sources import PublicRead, PublicReader, PublicSourceService
from geo_insight.agent.run_store import AttemptRequest, RunService
from geo_insight.agent.supervisor import continue_browser_research
from geo_insight.analytics.entities import normalized_name
from geo_insight.analytics.metrics import MetricService
from geo_insight.casework.acceptance import CaseService
from geo_insight.collection.capability import check_account_binding, check_browser_permission
from geo_insight.collection.commands import read_browser_settings
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.planning import SamplingProfile, expand_questions, freeze_plan
from geo_insight.collection.scheduler import CollectionService
from geo_insight.collection.verification import CaptchaHandoff
from geo_insight.collection.skill_worker import BrowserLifecycleError
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.channel_authority import ChannelAuthority
from geo_insight.delivery.channel_registry import ChannelRegistrationConflict, ChannelRegistry
from geo_insight.delivery.channels import ChannelAssessmentInput, ChannelCheck, ChannelFee
from geo_insight.delivery.collection_report import read_business_findings
from geo_insight.delivery.report_revisions import DeliveryRevisionConflict, DeliveryRevisionService
from geo_insight.security.egress import ReadDenied


class CollectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed: str = Field(min_length=1, max_length=420)
    mode: Literal["browser_live", "fixture"] = "browser_live"
    workflow: Literal["collection", "agent"] = "collection"
    question_count: int = Field(default=5, ge=1, le=10)
    rounds: int = Field(default=2, ge=1, le=6)
    idempotency_key: str = Field(min_length=8, max_length=128)


class CollectionAction(BaseModel):
    action: Literal["pause", "resume", "reconcile", "retry-failed", "close-unbound", "finish-partial",
                    "retry-research", "cancel"]


class CaptchaConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Literal["已验证"]


class LocalDraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['content','website']
    expected_revision: int = Field(ge=1)
    instruction: str = Field(min_length=4,max_length=600)
    request_key: str = Field(min_length=8,max_length=80,pattern=r'^[a-zA-Z0-9_-]+$')


class TargetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    website: str = Field(min_length=1, max_length=2048)
    supporting_urls: list[str] = Field(default_factory=list, max_length=20)
    observation_ids: list[str] = Field(default_factory=list, max_length=200)
    entity_kind: Literal["firm", "brand"] | None = None


class ChannelRegistrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    channel_kind: Literal["own_channel", "third_party"]
    target: Ref | None = None
    public_entry: str | None = Field(default=None, max_length=2048)
    publisher_entry: str | None = Field(default=None, max_length=2048)
    submission_method: str | None = Field(default=None, max_length=300)
    platform: str | None = Field(default=None, max_length=200)
    checks: dict[str, ChannelCheck] = Field(default_factory=dict, max_length=6)
    fees: ChannelFee | None = None
    process_steps: tuple[str, ...] = Field(default=(), max_length=20)
    restrictions: tuple[str, ...] = Field(default=(), max_length=20)
    issuer_proof: dict = Field(default_factory=dict, max_length=12)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


def collection_routes(store: Store, actor_for, write_actor_for, *, shutdown_requested=None) -> APIRouter:
    router = APIRouter(prefix="/api/projects/{project_id}")
    active = Lock()
    submission = Lock()
    target_lock = Lock()
    handoff_guard = Lock()
    handoffs: dict[Ref, CaptchaHandoff] = {}
    config = environ.get("GEO_COLLECTION_BROWSER_CONFIG")
    authority_config = environ.get("GEO_CHANNEL_AUTHORITY_FILE")
    authority = ChannelAuthority.read(Path(authority_config)) if authority_config else ChannelAuthority()
    fixture_env = environ.get("GEO_COLLECTION_FIXTURE_PAGE")
    fixture = Path(fixture_env) if fixture_env else None

    def configured_service():
        permission, selectors = read_browser_settings(Path(config) if config else None)
        return CollectionService(store, permission), selectors

    def live_model():
        try:
            return LiveModel.configured()
        except ValueError as error:
            raise HTTPException(503, str(error)) from error

    def run_detail(actor, run, service):
        detail = service.status(actor, run)
        with handoff_guard:
            handoff = handoffs.get(run)
        return {**detail, "agent": live_run_record(store, actor, run),
                "usage": service.runs.usage_summary(actor, run),
                "captcha_verification": handoff.state if handoff else None,
                "captcha_browser_open": handoff is not None}

    def event(actor, run, reason):
        CollectionService(store).record_outcome(actor, run, reason)
        with store.transaction() as con:
            append_event(con, run, "collection_worker", {"state": "blocked", "reason": reason})

    def work(actor, run, service, reconcile=False, force=False, retry_research=False):
        with active:
            status = service.status(actor, run)
            if status["state"] in {"cancelled", "paused"} and not reconcile:
                return
            delivery = status.get("delivery") or {}
            analysis = status.get("analysis") or {}
            if (delivery.get("state") == "ready_for_review" and analysis.get("state") == "current"
                    and not reconcile and not force and not retry_research):
                return
            _, selectors = configured_service()
            handoff = CaptchaHandoff() if status["mode"] == "browser_live" and status["state"] != "complete" else None
            if handoff:
                with handoff_guard:
                    handoffs[run] = handoff
            try:
                asyncio.run(continue_browser_research(store, actor, run, permission=service.permission,
                                                      fixture=fixture, reconcile=reconcile, selectors=selectors,
                                                      **({"retry_research": True} if retry_research else {}),
                                                      **({"captcha": handoff, "shutdown_requested": shutdown_requested}
                                                         if handoff else {})))
            except BrowserCollectionError as error:
                event(actor, run, "profile_busy" if str(error) == "profile_busy"
                      else "collection_requires_attention")
            except BudgetExceeded:
                event(actor, run, "budget_exhausted")
            except (PlaywrightError, PermissionError, ValueError, OSError, BrowserLifecycleError) as error:
                logging.getLogger(__name__).warning("Collection workflow halted: %s", type(error).__name__)
                event(actor, run, "collection_requires_attention")
            except RuntimeError as error:
                logging.getLogger(__name__).warning("Collection workflow stopped: %s", type(error).__name__)
                event(actor, run, "collection_requires_attention")
            finally:
                if handoff:
                    with handoff_guard:
                        handoffs.pop(run, None)

    def snapshot_ref(actor: Actor, detail: dict) -> Ref:
        analysis = detail.get("analysis") or {}
        if analysis.get("state") == "current" and analysis.get("snapshot"):
            return Ref(**analysis["snapshot"])
        raise HTTPException(409, "当前分析身份待重算，请先恢复运行后再确认目标或登记渠道")

    def captured_urls(actor: Actor) -> set[str]:
        with store.connection() as con:
            rows = con.execute("SELECT requested_url, final_url FROM public_source_reads WHERE project_id=?",
                               (actor.project_id,)).fetchall()
        return {row["requested_url"] for row in rows}

    def capture_index(actor: Actor) -> dict[str, set[str]]:
        with store.connection() as con:
            rows = con.execute("SELECT requested_url, raw_digest FROM public_source_reads WHERE project_id=?",
                               (actor.project_id,)).fetchall()
        index = {}
        for row in rows:
            index.setdefault(row["requested_url"], set()).add(row["raw_digest"])
        return index

    def target_urls(payload: dict) -> tuple[str, ...]:
        return tuple(dict.fromkeys([payload["website"], *payload.get("supporting_urls", [])]))

    def target_gaps(actor: Actor, payload: dict, requested: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
        urls = tuple(dict.fromkeys([*target_urls(payload), *requested]))
        captured = capture_index(actor)
        evidence = {item["object_id"] for item in payload.get("site_evidence", [])}
        pending = [url for url in urls if url not in captured]
        unbound = [url for url in urls if url in captured and not (captured[url] & evidence)]
        return pending, unbound

    def target_scope(actor: Actor, run: Ref, payload: dict) -> tuple[str, ...]:
        event = latest_capture_event(actor, run)
        urls = [*target_urls(payload), *event.get("requested", []), *event.get("pending", [])]
        if not event.get("requested"):
            # Legacy events only kept remaining URLs; recover already-captured official pages
            # on the confirmed host so an earlier successful page can still be bound.
            host = (urlsplit(payload["website"]).hostname or "").lower().removeprefix("www.")
            urls.extend(url for url in capture_index(actor)
                        if (urlsplit(url).hostname or "").lower().removeprefix("www.") == host)
        return tuple(dict.fromkeys(urls))

    def latest_capture_event(actor: Actor, run: Ref) -> dict:
        with store.connection() as con:
            row = con.execute("""SELECT data FROM run_events WHERE project_id=? AND run_id=?
                                 AND kind='collection_target_capture' ORDER BY seq DESC LIMIT 1""",
                              (actor.project_id, run.object_id)).fetchone()
        return json.loads(row["data"]) if row else {}

    def record_capture_event(actor: Actor, run: Ref, target: Ref, requested: tuple[str, ...],
                             failures: dict, pending: list[str]) -> None:
        with store.transaction() as con:
            append_event(con, run, "collection_target_capture",
                         {"target": asdict(target), "requested": list(requested),
                          "failures": failures, "pending": pending})

    def canonical_website(url: str) -> tuple:
        parts = urlsplit(urldefrag(url).url)
        return (parts.scheme.lower(), (parts.hostname or "").lower().removeprefix("www."),
                parts.path.rstrip("/") or "/", parts.query)

    def confirmed_target(actor: Actor, snapshot: Ref):
        return CaseService(store).current_delivery_target(actor, snapshot)

    def ensure_site_evidence(actor: Actor, run: Ref, detail: dict, body: TargetInput) -> dict:
        parsed = urlsplit(body.website)
        owner_host = (parsed.hostname or "").removeprefix("www.")
        if parsed.scheme != "https" or not owner_host or parsed.username is not None:
            raise ValueError("A confirmed website must be a public https URL")
        urls = tuple(dict.fromkeys([body.website, *body.supporting_urls]))
        for url in urls:
            item = urlsplit(url)
            if item.scheme != "https" or (item.hostname or "").removeprefix("www.") != owner_host:
                raise ValueError("Official website evidence must stay on the confirmed host")
        hosts = set()
        for url in urls:
            exact = (urlsplit(url).hostname or "").lower()
            bare = exact.removeprefix("www.")
            hosts.update({exact, bare, "www." + bare})
        captured = captured_urls(actor)
        missing = [url for url in urls if url not in captured]
        if not missing:
            return {"failures": {}, "captured": []}
        runs = RunService(store)
        try:
            runs.admit_tasks(actor, run, ("site-audit",))
        except BudgetExceeded as error:
            raise ValueError(f"website_capture_failed: {error}") from error
        service = PublicSourceService(store, PublicReader(), {actor.project_id: frozenset(hosts)})
        failures = {}
        for url in missing:
            action_id = f"target-site-{uuid4().hex}"
            try:
                ticket = runs.reserve(actor, run, AttemptRequest(action_id, "site-audit", "read_public", "web_read"))
                service.fetch_public(actor, PublicRead(actor.project_id, url, frozenset(hosts), ticket.timeout), ticket)
            except BudgetExceeded:
                failures[url] = "budget_exhausted"
            except TimeoutError:
                failures[url] = "timeout"
            except (ReadDenied, OSError):
                failures[url] = "unavailable_or_out_of_scope"
            except ValueError as error:
                failures[url] = str(error) or "denied"
        available = captured | {url for url in missing if url not in failures}
        if not any((urlsplit(url).hostname or "").removeprefix("www.") == owner_host for url in available):
            reasons = ", ".join(sorted(set(failures.values()))) or "no_evidence"
            raise ValueError(f"website_capture_failed: {reasons}")
        return {"failures": failures, "captured": sorted(url for url in missing if url not in failures)}

    def recoverable(actor: Actor, run: Ref, detail: dict) -> bool:
        state = detail["state"]
        if state in {"cancelled", "paused"} or detail["outcome"] in {"collection_requires_attention", "budget_exhausted"}:
            return False
        if state == "running":
            head = next((slot for slot in detail["slots"] if slot["state"] not in {"imported", "failed", "cancelled"}), None)
            return bool(head and head["state"] in {"pending", "retryable", "preparing", "captured"})
        if state != "complete":
            return False
        analysis = detail.get("analysis") or {}
        if analysis.get("state") == "stale":
            return True
        delivery = detail["delivery"] or {}
        if delivery.get("state") == "ready_for_review":
            return False
        if not delivery:
            return True
        if analysis.get("state") != "current":
            return False
        try:
            snapshot = snapshot_ref(actor, detail)
        except HTTPException:
            return False
        target = confirmed_target(actor, snapshot)
        if not target:
            return False
        report = delivery.get('report') or {}
        business = report.get('business_delivery') or {}
        if business.get('knowledge_workflow') is not None and (report.get('target') or {}).get('ref', {}).get('object_id') == target[0]:
            # A bounded partial result is a finished attempt. New explicit evidence or a user
            # refresh can continue it; the recovery poll must not repeat paid generation.
            return False
        scope = target_scope(actor, run, target[1])
        pending, unbound = target_gaps(actor, target[1], scope)
        return not pending and not unbound

    def recovery_rows(actor: Actor, after: int) -> list:
        with store.connection() as con:
            return con.execute("""SELECT c.rowid, c.run_id FROM collection_runs c
                LEFT JOIN collection_research r USING(project_id,run_id)
                WHERE c.project_id=? AND c.state IN ('running', 'complete')
                    AND (c.lease_until IS NULL OR c.lease_until <= ?)
                    AND (r.delivery IS NULL OR json_extract(r.delivery, '$.state') IN ('partial','ready_for_review'))
                    AND c.rowid > ?
                ORDER BY c.rowid LIMIT 50""",
                (actor.project_id, datetime.now(timezone.utc).isoformat(), after)).fetchall()

    def move_cursor(actor: Actor, rowid: int) -> None:
        with store.transaction() as con:
            con.execute("""INSERT INTO recovery_cursors (project_id, last_rowid) VALUES (?, ?)
                           ON CONFLICT(project_id) DO UPDATE SET last_rowid=excluded.last_rowid""",
                        (actor.project_id, rowid))

    def recover_pending(actor: Actor) -> None:
        if active.locked():
            return
        with store.connection() as con:
            row = con.execute("SELECT last_rowid FROM recovery_cursors WHERE project_id=?",
                              (actor.project_id,)).fetchone()
        cursor = int(row["last_rowid"]) if row else 0
        rows = recovery_rows(actor, cursor)
        if not rows and cursor:
            cursor = 0
            rows = recovery_rows(actor, 0)
        if not rows:
            return
        service, _ = configured_service()
        for item in rows:
            run = Ref(actor.project_id, "run", item["run_id"], 1)
            if recoverable(actor, run, service.status(actor, run)):
                work(actor, run, service)
                move_cursor(actor, int(item["rowid"]))
                return
        move_cursor(actor, int(rows[-1]["rowid"]))

    @router.get("/collection/browser/status")
    def browser_status(actor: Actor = Depends(actor_for)):
        service, selectors = configured_service()
        try:
            check_browser_permission("browser_live", actor.project_id, service.permission,
                                     datetime.now(timezone.utc), planned_slots=1)
            live = "platform_permission_recorded"
        except PermissionError:
            live = "permission_required"
        else:
            try:
                check_account_binding(service.permission, selectors.account_identity if selectors else None)
            except PermissionError:
                live = "browser_config_required"
        try:
            model = LiveModel.configured()
        except ValueError:
            model = None
        model = model if model and model.project == actor.project_id else None
        return {"live": live, "model": model.model if model else None,
                "model_budget_limit_micros": model.max_cost if model else None,
                "submissions_left": service.remaining_submissions(actor),
                "fixture_available": bool(fixture and fixture.is_file()),
                "browser_busy": active.locked()}

    @router.post("/geo-runs", status_code=202)
    def start(body: CollectionRequest, background: BackgroundTasks, actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        service, selectors = configured_service()
        now = datetime.now(timezone.utc)
        slots = body.question_count * body.rounds
        if body.workflow == "agent" and body.mode != "browser_live":
            raise ValueError("正式 Agent 研究需要豆包网页采集")
        check_browser_permission(body.mode, actor.project_id, service.permission, now, planned_slots=slots)
        if body.mode == "browser_live":
            check_account_binding(service.permission, selectors.account_identity if selectors else None)
        if body.mode == "fixture" and (fixture is None or not fixture.is_file()):
            raise PermissionError("The workbench does not have a local fixture page configured")
        request_digest = sha256(body.model_dump_json().encode()).hexdigest()
        with submission:
            run = service.find_request(actor, body.idempotency_key, request_digest)
            if run is None:
                profile = SamplingProfile(question_count=body.question_count, repetitions=body.rounds)
                budget = BudgetPolicy(tasks=slots + 12, tools=slots * 2 + 12, run_seconds=1200, task_seconds=120,
                                      external_seconds=100, web_seconds=100, cost_limit_micros=0)
                if body.workflow == "agent":
                    model = live_model()
                    if model is None or model.project != actor.project_id:
                        raise HTTPException(503, "此项目尚未配置 DeepSeek 凭证及单次运行额度")
                    remaining = service.remaining_submissions(actor)
                    if remaining is not None and remaining < slots:
                        raise HTTPException(409, "当前平台授权的剩余提交数少于计划槽位")
                    budget = BudgetPolicy(tasks=slots + 40, tools=slots * 2 + 180, tools_per_task=100, tokens=420_000,
                                          run_seconds=3600, task_seconds=900, external_seconds=100,
                                          web_seconds=100, model_seconds=65, tool_seconds=55, cost_limit_micros=model.max_cost)
                    try:
                        run = plan_live_run(service, actor, model, now, seed=body.seed, profile=profile, budget=budget,
                                            request_key=body.idempotency_key, request_digest=request_digest)
                    except HTTPError as error:
                        raise HTTPException(502, f"DeepSeek 采样规划请求未完成（HTTP {error.code}）") from error
                    except BudgetExceeded as error:
                        raise HTTPException(409, "DeepSeek 采样规划超出本次已批准预算") from error
                    except (OSError, RuntimeError) as error:
                        raise HTTPException(502, "DeepSeek 采样规划中断，请核对模型服务与记录后再试") from error
                else:
                    plan = freeze_plan(store, actor, body.seed, expand_questions(body.seed, body.question_count), profile,
                                       now, now + timedelta(minutes=30))
                    run = service.create(actor, plan, body.mode, budget, request_key=body.idempotency_key,
                                         request_digest=request_digest)
        status = run_detail(actor, run, service)
        if status["state"] == "running":
            background.add_task(work, actor, run, service)
        return status

    @router.get("/geo-runs/{run_id}/target")
    def read_target(run_id: str, actor: Actor = Depends(actor_for)):
        service, _ = configured_service()
        run = Ref(actor.project_id, "run", run_id, 1)
        detail = service.status(actor, run)
        if detail["mode"] != "browser_live":
            raise ValueError("Target confirmation applies to live consumer-web runs only")
        snapshot = snapshot_ref(actor, detail)
        metric = MetricService(store).read_snapshot(actor, snapshot)
        candidates = []
        for key, value in (metric.get("entities") or {}).items():
            mention = value.get("mention") or {}
            pending = tuple(value.get("candidate_mention_members") or ())
            approved = tuple(mention.get("numerator_members") or ())
            members = tuple(sorted(set(pending) | set(approved)))
            recommended = tuple((value.get("recommendation") or {}).get("numerator_members") or ())
            candidates.append({"name": value.get("name") or key, "kind": value.get("kind") or "firm",
                               "mentions": len(members), "observation_ids": list(members),
                               "recommended_members": list(recommended),
                               "state": "pending_review" if pending else "approved" if approved else "unknown"})
        candidates.sort(key=lambda item: (-item["mentions"], item["name"]))
        existing = confirmed_target(actor, snapshot)
        target = None
        pending_urls, incomplete_urls, failures = [], [], {}
        if existing:
            candidate_id, payload = existing
            target = {**payload, "ref": asdict(Ref(actor.project_id, "brand_candidate", candidate_id, 1))}
            scope = target_scope(actor, run, payload)
            pending_urls, incomplete_urls = target_gaps(actor, payload, scope)
            if pending_urls or incomplete_urls:
                failures = latest_capture_event(actor, run).get("failures") or {}
        delivery = detail["delivery"] or {}
        missing_pages = list(dict.fromkeys([*pending_urls, *incomplete_urls]))
        return {"run_id": run_id, "state": detail["state"], "snapshot": asdict(snapshot),
                "target": target, "candidates": candidates[:12],
                "delivery_state": delivery.get("state"),
                "blockers": delivery.get("blocked") or [],
                "pending_urls": missing_pages,
                "capture_failures": failures,
                "capture_required": not target or bool(missing_pages)}

    @router.post("/geo-runs/{run_id}/target")
    def confirm_target(run_id: str, body: TargetInput, background: BackgroundTasks,
                       actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        service, _ = configured_service()
        run = Ref(actor.project_id, "run", run_id, 1)
        detail = service.status(actor, run)
        if detail["mode"] != "browser_live":
            raise ValueError("Target confirmation applies to live consumer-web runs only")
        if detail["state"] != "complete":
            raise ValueError("A target can be confirmed after the collection run is complete")
        with target_lock:
            snapshot = snapshot_ref(actor, detail)
            existing = confirmed_target(actor, snapshot)
            if existing:
                candidate_id, payload = existing
                same = (normalized_name(payload["name"]) == normalized_name(body.name)
                        and canonical_website(payload["website"]) == canonical_website(body.website))
                if not same:
                    raise HTTPException(409, "A different target is already confirmed for this run")
                target_ref = Ref(actor.project_id, "brand_candidate", candidate_id, 1)
                scope = target_scope(actor, run, payload)
                pending, unbound = target_gaps(actor, payload, scope)
                if not pending and not unbound:
                    if (detail["delivery"] or {}).get("state") != "ready_for_review":
                        background.add_task(work, actor, run, service, False, True)
                    return {"target": asdict(target_ref), "delivery": service.status(actor, run)["delivery"],
                            "reused": True, "pending_urls": [], "capture_failures": {}}
                retry = TargetInput(name=payload["name"], website=payload["website"],
                                    supporting_urls=[url for url in scope if url != payload["website"]],
                                    observation_ids=list(payload.get("observation_ids", [])),
                                    entity_kind=payload.get("entity_kind"))
                capture = ensure_site_evidence(actor, run, detail, retry)
                available = captured_urls(actor)
                still_pending = [url for url in scope if url not in available]
                if capture["captured"] or unbound:
                    supporting = tuple(url for url in scope
                                       if url != payload["website"] and url in available)
                    target_ref = CaseService(store).confirm_run_target(
                        actor, run_id, payload["name"], payload["website"], supporting,
                        tuple(payload.get("observation_ids", [])), payload.get("entity_kind"),
                    )
                record_capture_event(actor, run, target_ref, scope, capture["failures"], still_pending)
                if still_pending:
                    return {"target": asdict(target_ref), "delivery": service.status(actor, run)["delivery"],
                            "reused": True, "pending_urls": still_pending,
                            "capture_failures": capture["failures"], "state": "capture_pending"}
                background.add_task(work, actor, run, service, False, True)
                return {"target": asdict(target_ref), "delivery": service.status(actor, run)["delivery"],
                        "reused": False, "pending_urls": [], "capture_failures": capture["failures"]}
            capture = ensure_site_evidence(actor, run, detail, body)
            available = captured_urls(actor)
            supporting = tuple(url for url in body.supporting_urls if url in available)
            target = CaseService(store).confirm_run_target(
                actor, run_id, body.name, body.website, supporting, tuple(body.observation_ids),
                body.entity_kind,
            )
            requested = tuple(dict.fromkeys([body.website, *body.supporting_urls]))
            pending = [url for url in requested if url not in available]
            record_capture_event(actor, run, target, requested, capture["failures"], pending)
            background.add_task(work, actor, run, service, False, True)
            return {"target": asdict(target), "delivery": service.status(actor, run)["delivery"],
                    "capture_failures": capture["failures"], "pending_urls": pending}

    @router.post("/geo-runs/{run_id}/channels")
    def register_channel(run_id: str, body: ChannelRegistrationInput, actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        if body.target:
            require_project(actor, body.target.project_id)
        run = Ref(actor.project_id, "run", run_id, 1)
        detail = CollectionService(store).status(actor, run)
        if detail["mode"] != "browser_live" or detail["state"] != "complete" or not detail["research"]:
            raise HTTPException(409, "Channel registration requires completed live collection research")
        snapshot = RunService(store).research_snapshot(actor, run)
        current = confirmed_target(actor, snapshot)
        if current is None:
            raise HTTPException(409, "Channel registration requires a unique confirmed target")
        target = Ref(actor.project_id, "brand_candidate", current[0], 1)
        if body.target is not None and body.target != target:
            raise HTTPException(409, "Channel registration target differs from the current target")
        request = ChannelAssessmentInput(
            body.channel_id, body.public_entry, False, body.checks, body.fees, body.process_steps,
            body.restrictions, body.publisher_entry, body.platform, body.submission_method,
        )
        try:
            ref = ChannelRegistry(store, authority).record_for_target(
                actor, request, target=target, snapshot=snapshot, channel_kind=body.channel_kind,
                issuer_proof=body.issuer_proof, request_key=body.idempotency_key,
            )
        except ChannelRegistrationConflict as error:
            raise HTTPException(409, str(error)) from error
        return {"channel": asdict(ref), "target": asdict(target)}

    @router.post("/geo-runs/{run_id}/delivery/refresh")
    def refresh_delivery(run_id: str, actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        run = Ref(actor.project_id, "run", run_id, 1)
        service, _ = configured_service()
        detail = service.status(actor, run)
        partial_live = detail["state"] == "complete" and bool(live_run_record(store, actor, run))
        try:
            return DeliveryRevisionService(store).refresh(actor, run, allow_partial=partial_live)
        except BudgetExceeded as error:
            raise HTTPException(409, "本次运行的模型调用预算已用尽") from error
        except DeliveryRevisionConflict as error:
            raise HTTPException(409, str(error)) from error

    @router.get("/geo-runs/{run_id}")
    def read(run_id: str, actor: Actor = Depends(actor_for)):
        service, _ = configured_service()
        return run_detail(actor, Ref(actor.project_id, "run", run_id, 1), service)

    @router.get('/geo-runs/{run_id}/followup')
    def followup(run_id: str, topic: Literal['methods','article','website','retest'], actor: Actor = Depends(actor_for)):
        from geo_insight.delivery.followup import saved_followup
        run = Ref(actor.project_id, 'run', run_id, 1)
        detail = CollectionService(store).status(actor, run)
        business = ((detail.get('delivery') or {}).get('report') or {}).get('business_delivery')
        if not business:
            raise HTTPException(409, '本次业务报告尚未保存，已有采样仍可查看。')
        return {**saved_followup(business, topic), 'run_id': run_id,
                'revision': detail['delivery'].get('revision')}

    @router.post('/geo-runs/{run_id}/draft-revision')
    def revise_one_draft(run_id: str, body: LocalDraftInput, actor: Actor = Depends(write_actor_for)):
        from geo_insight.delivery.local_revision import LocalDraftRevisionService
        try:
            return LocalDraftRevisionService(store).revise(actor,Ref(actor.project_id,'run',run_id,1),
                **body.model_dump())
        except BudgetExceeded as error:
            raise HTTPException(409,'本次改稿已达到运行预算，原报告仍可查看。') from error
        except (DeliveryRevisionConflict,ValueError,RuntimeError,OSError) as error:
            raise HTTPException(409,str(error)) from error

    @router.get("/geo-runs/{run_id}/business")
    def read_business(run_id: str, revision: int | None = Query(default=None, ge=1), actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        detail = CollectionService(store).status(actor, run)
        delivery = detail.get("delivery") or {}
        if revision is not None:
            saved = DeliveryRevisionService(store).read(actor, run, revision).payload
            if business := saved["report"].get("business_delivery"):
                return {"state": "historical" if delivery.get("revision") != revision else business["status"],
                        "revision": revision, "delivery": business}
            return {"state": "legacy", "revision": revision, "delivery": None}
        analysis = detail["analysis"]
        if analysis["state"] != "current":
            return {"state": analysis["state"], "delivery": None}
        if business := (delivery.get("report") or {}).get("business_delivery"):
            return {"state": business["status"], "revision": delivery.get("revision"), "delivery": business}
        findings = read_business_findings(store, actor, Ref(**analysis["snapshot"]))
        return {"state": "analysis_ready", "delivery": {
            **findings, "version": 1, "status": "analysis_ready",
            "scope": {"included": findings["included"], "planned": detail["sampling"]["planned"]},
        }}

    @router.post("/geo-runs/{run_id}/captcha/confirm", status_code=202)
    def confirm_captcha(run_id: str, body: CaptchaConfirmation, actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        run = Ref(actor.project_id, "run", run_id, 1)
        with handoff_guard:
            handoff = handoffs.get(run)
        if handoff is None or not handoff.confirm():
            raise HTTPException(409, "当前运行没有等待确认的验证码窗口")
        return {"state": "checking"}

    @router.post("/geo-runs/{run_id}/captcha/focus", status_code=202)
    def focus_captcha(run_id: str, actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        run = Ref(actor.project_id, "run", run_id, 1)
        with handoff_guard:
            handoff = handoffs.get(run)
        if handoff is None or not handoff.request_focus():
            raise HTTPException(409, "当前没有可切换的豆包验证窗口")
        return {"state": "focus_requested"}

    @router.post("/geo-runs/{run_id}/actions")
    def control(run_id: str, body: CollectionAction, background: BackgroundTasks,
                actor: Actor = Depends(write_actor_for)):
        require_role(actor, Role.OPERATOR)
        service, _ = configured_service()
        run = Ref(actor.project_id, "run", run_id, 1)
        if body.action == "close-unbound":
            service.close_unbound_slot(actor, run)
            background.add_task(work, actor, run, service, False, True)
            return run_detail(actor, run, service)
        if body.action == "finish-partial":
            service.finish_partial(actor, run)
            background.add_task(work, actor, run, service, False, True)
            return run_detail(actor, run, service)
        if body.action == "retry-research":
            detail = run_detail(actor, run, service)
            research = detail["research"] or {}
            if (research.get('target_selection') or {}).get('research_round', 0) >= 2:
                raise HTTPException(409, '本轮企业补充研究已达到两次上限，已保留已有成果。')
            if (active.locked() or detail["state"] != "complete" or not detail["agent"]
                or research.get("stop_reason") not in {"model_unavailable", "no_progress", "invalid_tool_selection", 'no_evidenced_opportunity'}):
                raise HTTPException(409, "当前运行没有可重试的模型研究阶段")
            background.add_task(work, actor, run, service, False, True, True)
            return detail
        if body.action == "retry-failed":
            outcome = service.retry_failed(actor, run)
            if outcome["state"] == "blocked":
                raise HTTPException(409, f"无法恢复失败槽位：{outcome['reason']}")
            background.add_task(work, actor, run, service, False, True)
            return service.status(actor, run)
        if body.action != "reconcile":
            service.control(actor, run, body.action)
        if body.action in {"resume", "reconcile"}:
            with handoff_guard:
                handoff = handoffs.get(run)
            if not handoff or not handoff.state:
                background.add_task(work, actor, run, service, body.action == "reconcile")
        return service.status(actor, run)

    return router, recover_pending
