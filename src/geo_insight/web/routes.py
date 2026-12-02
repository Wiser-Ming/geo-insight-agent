from dataclasses import asdict
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from geo_insight.analytics.metrics import MetricService
from geo_insight.analytics.comparison import comparison_report, redact_observation_text
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.artifacts import artifact_row, draft_checksum, review_id
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.export import ExportOptions, ExportService
from geo_insight.delivery.reviews import ReviewCommand, ReviewService
from geo_insight.delivery.report_revisions import DeliveryRevisionService, zip_run_bundle
from geo_insight.evidence.lineage import LineageService
from geo_insight.knowledge.claims import ClaimService
from geo_insight.observations.imports import ObservationService, read_import_directory
from geo_insight.security.redaction import public_reference_url
from geo_insight.web.rendering import PREVIEW_CSP, isolated_preview
from geo_insight.web.research_intake import ConfirmInput, IntakeInput, ResearchIntake


class LocalImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    directory: str = Field(min_length=1, max_length=128)
    cohort: Literal["formal", "exploratory"]
    question_revision: int = Field(ge=1)


class OwnerReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accepted_for_research_demo", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


def project_routes(store: Store, directory: Path, actor_for, write_actor_for) -> APIRouter:
    router = APIRouter(prefix="/api/projects/{project_id}")
    observations = ObservationService(store)
    metrics = MetricService(store)
    lineage = LineageService(store)
    exports = ExportService(store)
    review = ReviewService(store)
    claims = ClaimService(store)
    intake = ResearchIntake(store)

    @router.get("/observations")
    def list_observations(cohort: Literal["formal", "exploratory"] = "formal", actor: Actor = Depends(actor_for)):
        return [{"ref": asdict(item.ref), "question": item.question_id, "mode": item.mode, "cohort": item.cohort,
                 "status": item.status, "captured_at": item.captured_at, "source_type": item.source_type}
                for item in observations.list(actor, cohort)]

    @router.get("/observations/{object_id}/answer")
    def observation_answer(object_id: str, reference_revision: int | None = Query(default=None, ge=0),
                           actor: Actor = Depends(actor_for)):
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        item = observations.read(actor, Ref(actor.project_id, "observation", object_id, 1))
        observations.evidence.read_raw(actor, item.original)
        references = observations.effective_reference_view(actor, item.ref, reference_revision)
        def sources(entries):
            return [{"url": public_reference_url(entry.get("url") or ""),
                     "title": redact_observation_text(str(entry.get("title") or "")),
                     "anchor": redact_observation_text(str(entry.get("answer_section") or ""))[:300]}
                    for entry in entries]
        return {"observation": asdict(item.ref), "original": asdict(item.original), "source_type": item.source_type,
                "captured_at": item.captured_at, "answer": redact_observation_text(item.answer),
                "references": {"panel": sources(references.panel), "inline": sources(references.inline),
                               "state": references.state, "panel_state": references.panel_state,
                               "inline_state": references.inline_state}}

    @router.post("/observations/import")
    def import_observations(body: LocalImport, actor: Actor = Depends(write_actor_for)):
        root = directory.resolve()
        source = (root / body.directory).resolve(strict=True)
        if source == root or not source.is_relative_to(root):
            raise PermissionError("Observation import folder must be within the project data directory")
        ref = Ref(actor.project_id, "question_set", "sampling", body.question_revision)
        result = observations.import_batch(actor, read_import_directory(source, ref, body.cohort))
        return asdict(result)

    @router.get("/metrics")
    def list_metrics(actor: Actor = Depends(actor_for)):
        with store.connection() as con:
            rows = con.execute("SELECT metric_id, payload FROM metric_snapshots WHERE project_id=? ORDER BY rowid DESC LIMIT 100",
                               (actor.project_id,)).fetchall()
        output = []
        for row in rows:
            item = json.loads(row["payload"])
            output.append({"snapshot": row["metric_id"], "cohort": item["scope"]["cohort"], "mode": item["scope"]["mode"],
                           "source_type": item["scope"].get("source_type", "consumer_web"),
                           "method_version": item["method_version"],
                           "recommendation_n": len(item["denominator_members"]), "knowledge_n": len(item["knowledge_members"])})
        return output

    @router.get("/metrics/{object_id}")
    def metric(object_id: str, actor: Actor = Depends(actor_for)):
        return metrics.read_snapshot(actor, Ref(actor.project_id, "metrics", object_id, 1))

    @router.get("/analysis/{object_id}")
    def analysis(object_id: str, actor: Actor = Depends(actor_for)):
        return comparison_report(store, actor, Ref(actor.project_id, "metrics", object_id, 1))

    def current_delivery(actor: Actor, run: Ref) -> None:
        analysis = CollectionService(store).status(actor, run)["analysis"]
        if analysis["state"] != "current":
            raise HTTPException(409, "当前分析身份待重算，旧版本请用 revision 参数显式读取")

    @router.get("/geo-runs/{run_id}/delivery")
    def download_delivery(run_id: str, revision: int | None = Query(default=None, ge=1),
                          actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        if revision is None:
            current_delivery(actor, run)
        row = DeliveryRevisionService(store).read(actor, run, revision)
        filename = f"geo-delivery-v{row.revision}.json" if revision is not None else "geo-delivery.json"
        return Response(row.report_file(), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                 "X-Delivery-Revision": str(row.revision)})

    @router.get("/channels/{channel_id}")
    def read_channel_evidence(channel_id: str, revision: int = Query(ge=1), actor: Actor = Depends(actor_for)):
        require_role(actor, Role.OPERATOR)
        _, payload = ChannelRegistry(store).read(actor, Ref(actor.project_id, "channel", channel_id, revision))
        return payload

    @router.get("/geo-runs/{run_id}/delivery/revisions")
    def list_delivery_revisions(run_id: str, actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        rows = DeliveryRevisionService(store).list(actor, run)
        analysis = CollectionService(store).status(actor, run)["analysis"]
        current = rows[0].revision if rows and analysis["state"] == "current" else None
        return {"revisions": [{**row.metadata(), "current": row.revision == current} for row in rows],
                "current_revision": current, "analysis": analysis}

    @router.get("/geo-runs/{run_id}/delivery/export")
    def download_delivery_bundle(run_id: str, revision: int | None = Query(default=None, ge=1),
                                actor: Actor = Depends(actor_for)):
        run = Ref(actor.project_id, "run", run_id, 1)
        if revision is None:
            current_delivery(actor, run)
        row, files = DeliveryRevisionService(store).export_files(actor, run, revision)
        return Response(zip_run_bundle(files), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="geo-delivery-v{row.revision}.zip"',
                                 "X-Delivery-Revision": str(row.revision)})

    @router.get("/evidence/{object_id}")
    def evidence(object_id: str, kind: str, revision: int = Query(default=1, ge=1),
                 direction: Literal["sources", "dependents"] = "sources", actor: Actor = Depends(actor_for)):
        return asdict(lineage.trace(actor, Ref(actor.project_id, kind, object_id, revision), direction))

    @router.get("/runs")
    def list_runs(actor: Actor = Depends(actor_for)):
        with store.connection() as con:
            rows = con.execute("""SELECT r.run_id, r.snapshot, r.policy, r.overrun, a.model, e.at AS started_at,
                                   COALESCE(a.seed, json_extract(c.plan, '$.slots[0].prompt')) AS seed,
                                   COALESCE(c.mode, json_extract(e.data, '$.mode')) AS mode,
                                   c.state AS collection_state, c.last_outcome AS collection_outcome
                               FROM runs r LEFT JOIN run_events e ON e.project_id=r.project_id AND e.run_id=r.run_id AND e.seq=1
                               LEFT JOIN collection_runs c ON c.project_id=r.project_id AND c.run_id=r.run_id
                               LEFT JOIN live_agent_runs a ON a.project_id=r.project_id AND a.run_id=r.run_id
                               WHERE r.project_id=? ORDER BY r.rowid DESC LIMIT 100""", (actor.project_id,)).fetchall()
        return [{"run_id": row["run_id"], "snapshot": json.loads(row["snapshot"]),
                 "policy_version": json.loads(row["policy"])["version"], "overrun": bool(row["overrun"]),
                 "mode": row["mode"] or "historical", "goal": row["seed"], "model": row["model"],
                 "started_at": row["started_at"], "collection_state": row["collection_state"],
                 "collection_outcome": row["collection_outcome"]} for row in rows]

    @router.get("/artifacts")
    def list_artifacts(actor: Actor = Depends(actor_for)):
        with store.connection() as con:
            rows = con.execute("""SELECT artifact_id, revision, state, payload FROM artifact_revisions
                               WHERE project_id=? ORDER BY artifact_id, revision DESC LIMIT 100""", (actor.project_id,)).fetchall()
        return [{"ref": asdict(Ref(actor.project_id, "artifact", row["artifact_id"], row["revision"])),
                 "title": json.loads(row["payload"])["text"]["title"], "state": row["state"]} for row in rows]

    @router.get("/artifacts/{artifact_id}")
    def read_artifact(artifact_id: str, revision: int = Query(ge=1), actor: Actor = Depends(actor_for)):
        ref = Ref(actor.project_id, "artifact", artifact_id, revision)
        with store.connection() as con:
            row = artifact_row(con, ref)
        content = json.loads(row["payload"])
        return {"state": row["state"], "review_id": review_id(ref), "review_sha256": draft_checksum(content), **content}

    @router.get("/artifacts/{artifact_id}/preview", response_class=HTMLResponse)
    def preview_artifact(artifact_id: str, revision: int = Query(ge=1), actor: Actor = Depends(actor_for)):
        result = read_artifact(artifact_id, revision, actor)
        return HTMLResponse(isolated_preview(result), headers={"Content-Security-Policy": PREVIEW_CSP})

    @router.post("/reviews")
    def submit_review(command: ReviewCommand, actor: Actor = Depends(write_actor_for)):
        return asdict(review.submit_review(actor, command))

    @router.get("/artifacts/{artifact_id}/claims")
    def list_claims(artifact_id: str, revision: int = Query(ge=1), actor: Actor = Depends(actor_for)):
        return [asdict(item) for item in claims.claims_for(actor, Ref(actor.project_id, "artifact", artifact_id, revision))]

    @router.post("/artifacts/{artifact_id}/owner-review")
    def submit_owner_review(artifact_id: str, body: OwnerReviewInput, revision: int = Query(ge=1),
                            actor: Actor = Depends(write_actor_for)):
        ref = Ref(actor.project_id, "artifact", artifact_id, revision)
        claims.record_owner_review(actor, ref, body.decision, body.note)
        return {"owner_state": body.decision, "professional_state": read_artifact(artifact_id, revision, actor)["state"]}

    @router.get("/exports/{snapshot}")
    def export(snapshot: str, actor: Actor = Depends(actor_for)):
        return exports.export_case(actor, Ref(actor.project_id, "metrics", snapshot, 1), ExportOptions()).payload

    @router.post("/research-intents")
    def preview_intent(body: IntakeInput, actor: Actor = Depends(write_actor_for)):
        return intake.parse_research_intent(actor, body)

    @router.post("/research-intents/{intent_id}/confirm")
    def confirm_intent(intent_id: str, body: ConfirmInput, actor: Actor = Depends(write_actor_for)):
        return intake.confirm(actor, intent_id, body.idempotency_key)

    return router
