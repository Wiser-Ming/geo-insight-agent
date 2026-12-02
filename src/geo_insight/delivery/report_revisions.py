"""Immutable delivery revisions and their public export files."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from geo_insight.agent.events import append_event
from geo_insight.analytics.metrics import MetricService
from geo_insight.casework.acceptance import CaseService
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.graph import run_collection_delivery
from geo_insight.delivery.business_delivery import BusinessGenerationIncomplete
from geo_insight.evidence.lineage import LineageService
from geo_insight.security.redaction import PRIVATE_CHAT


class DeliveryRevisionConflict(ValueError):
    """The inputs changed before the generated report could be saved."""


@dataclass(frozen=True)
class DeliveryRevision:
    ref: Ref
    created_at: str | None
    payload: dict
    bundle: dict[str, str] | None

    @property
    def revision(self) -> int:
        return self.ref.revision

    def metadata(self) -> dict:
        return {"ref": asdict(self.ref), "revision": self.revision, "created_at": self.created_at,
                "state": self.payload.get("state"), "legacy": self.bundle is None}

    def report_file(self) -> str:
        return self.bundle["delivery-report.json"] if self.bundle is not None else _report_file(self.payload["report"])


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _pretty(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _report_file(report: dict) -> str:
    content = _pretty(report)
    if PRIVATE_CHAT.search(content):
        raise ValueError("Delivery report still contains a private conversation URL")
    return content


def freeze_run_bundle(store: Store, actor: Actor, delivery: dict, *, con=None, legacy: bool = False) -> dict[str, str]:
    report = delivery["report"]
    files = {"delivery-report.json": _report_file(report)}
    if "analysis" in report:
        files["analysis.json"] = _pretty(report["analysis"])
    if "publishing_channels" in report:
        channels = report["publishing_channels"]
        files["channels.json"] = _pretty(channels)
        evidence = {f"{channel.get('channel_id')}:{name}": check["evidence"]
                    for channel in channels for name, check in channel.get("checks", {}).items()
                    if isinstance(check, dict) and check.get("evidence")}
        files["status.json"] = _pretty({"status": report.get("status") or {}, "channel_evidence": evidence})
    if not legacy:
        lineage = LineageService(store)
        subjects = [_ for _ in (
            delivery.get("diagnosis"),
            *(item.get("ref") for item in delivery.get("strategies", ())),
            *(item.get("ref") for item in delivery.get("artifacts", ())),
            *(item.get("channel_ref") for item in report.get("publishing_channels", ())),
        ) if _]
        traces = []
        for subject in subjects:
            ref = Ref(**subject)
            require_project(actor, ref.project_id)
            if con is None:
                trace = lineage.trace(actor, ref, "sources")
            else:
                lineage._require_ref(con, ref)
                trace = lineage._trace(con, ref, "sources")
            traces.append({"subject": subject, **asdict(trace)})
        files["lineage.json"] = _pretty({"traces": traces})
    for artifact in delivery.get("artifacts", ()):
        draft = artifact.get("proposed") or {}
        if artifact.get("kind") == "content" and draft:
            review = "专业审核已通过" if not legacy and artifact.get("state") == "approved" else "待专业审核"
            files["article.md"] = f"# {draft['title']}\n\n研究草稿 · {review} · 未发布\n\n{draft['body']}\n"
        elif artifact.get("kind") == "website" and artifact.get("prototype"):
            files["website-preview.html"] = artifact["prototype"]["html"]
    if any(PRIVATE_CHAT.search(content) for content in files.values()):
        raise ValueError("Delivery export file still contains a private conversation URL")
    return files


def _manifest(files: dict[str, str]) -> dict[str, str]:
    return {name: sha256(content.encode("utf-8")).hexdigest() for name, content in files.items()}


def write_run_bundle(files: dict[str, str], output: Path) -> dict[str, str]:
    if output.exists():
        raise ValueError("Export output must be a new directory")
    manifest = _manifest(files)
    output.mkdir(parents=True)
    for name, content in {**files, "sha256-manifest.json": _pretty(manifest)}.items():
        with (output / name).open("xb") as stream:
            stream.write(content.encode("utf-8"))
    return manifest


def zip_run_bundle(files: dict[str, str]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, text in {**files, "sha256-manifest.json": _pretty(_manifest(files))}.items():
            archive.writestr(ZipInfo(name), text.encode("utf-8"), compress_type=ZIP_DEFLATED)
    return output.getvalue()


class DeliveryRevisionService:
    def __init__(self, store: Store):
        self.store = store
        self.lineage = LineageService(store)

    @staticmethod
    def _run_key(actor: Actor, run: Ref) -> tuple[str, str]:
        require_project(actor, run.project_id)
        if run.kind != "run" or run.revision != 1:
            raise LookupError("Expected a collection run reference")
        return actor.project_id, run.object_id

    def _legacy(self, con, key, payload: str | None) -> None:
        if payload and json.loads(payload).get("report"):
            con.execute(
                """INSERT INTO collection_delivery_revisions (project_id,run_id,revision,payload)
                   SELECT ?,?,1,? WHERE NOT EXISTS (
                       SELECT 1 FROM collection_delivery_revisions WHERE project_id=? AND run_id=?)""",
                (*key, payload, *key),
            )

    def _read_row(self, actor: Actor, run: Ref, row) -> DeliveryRevision:
        bundle = json.loads(row["bundle"]) if row["bundle"] else None
        payload = json.loads(row["payload"])
        payload["revision"] = row["revision"]
        return DeliveryRevision(Ref(actor.project_id, "collection_delivery", run.object_id, row["revision"]),
                                row["created_at"], payload, bundle)

    def list(self, actor: Actor, run: Ref) -> list[DeliveryRevision]:
        key = self._run_key(actor, run)
        with self.store.connection() as con:
            rows = con.execute(
                """SELECT revision,payload,bundle,created_at FROM collection_delivery_revisions
                   WHERE project_id=? AND run_id=? ORDER BY revision DESC""", key,
            ).fetchall()
            if not rows:
                current = con.execute("SELECT delivery FROM collection_research WHERE project_id=? AND run_id=?", key).fetchone()
                payload = current["delivery"] if current else None
                if payload and json.loads(payload).get("report"):
                    rows = [{"revision": 1, "payload": payload, "bundle": None, "created_at": None}]
        return [self._read_row(actor, run, row) for row in rows]

    def read(self, actor: Actor, run: Ref, revision: int | None = None) -> DeliveryRevision:
        rows = self.list(actor, run)
        result = next((row for row in rows if revision is None or row.revision == revision), None)
        if result is None:
            raise LookupError("未找到本次运行的交付报告版本")
        return result

    def export_files(self, actor: Actor, run: Ref, revision: int | None = None) -> tuple[DeliveryRevision, dict[str, str]]:
        row = self.read(actor, run, revision)
        if row.bundle is not None:
            return row, row.bundle
        return row, freeze_run_bundle(self.store, actor, row.payload, legacy=True)

    def freeze_current(self, actor: Actor, run: Ref, *, con=None) -> int | None:
        """Persist an unversioned current report before its inputs are replaced.

        A report that was only stored on the live pointer must stay readable by version even after
        a newer analysis invalidates the current view.
        """
        key = self._run_key(actor, run)
        if con is not None:
            return self._freeze_current(con, key)
        with self.store.transaction() as con:
            return self._freeze_current(con, key)

    def _freeze_current(self, con, key) -> int | None:
        current = con.execute("SELECT delivery FROM collection_research WHERE project_id=? AND run_id=?", key).fetchone()
        payload = current["delivery"] if current else None
        if not payload or not json.loads(payload).get("report"):
            return None
        latest = con.execute(
            """SELECT revision,payload FROM collection_delivery_revisions
               WHERE project_id=? AND run_id=? ORDER BY revision DESC LIMIT 1""", key,
        ).fetchone()
        if latest and latest["payload"] == payload:
            return latest["revision"]
        revision = (latest["revision"] if latest else 0) + 1
        con.execute("INSERT INTO collection_delivery_revisions (project_id,run_id,revision,payload) VALUES (?,?,?,?)",
                    (*key, revision, payload))
        return revision

    def refresh(self, actor: Actor, run: Ref, *, allow_partial: bool = False, allow_model: bool = True) -> dict:
        require_role(actor, Role.OPERATOR)
        key = self._run_key(actor, run)
        service = CollectionService(self.store)
        for _ in range(2):
            detail = service.status(actor, run)
            sampling = detail["sampling"]["state"]
            if not detail["research"] or not (allow_partial or sampling == "complete"):
                raise ValueError("Delivery refresh requires a completed collection with saved research")
            research_snapshot = Ref(**detail["research"]["snapshot"])
            if not MetricService(self.store).inputs_are_current(actor, research_snapshot):
                raise DeliveryRevisionConflict("研究快照与最新证据版本不一致，请先经正常入口重新生成指标与研究")
            latest = self.list(actor, run)
            base_revision = latest[0].revision if latest else 0
            at = datetime.now(timezone.utc)
            previous = detail.get("delivery") or {}
            prior = (previous.get("report") or {}).get("business_delivery") or {}
            retain = allow_model and previous.get("snapshot") == asdict(research_snapshot) and (
                previous.get("state") == "ready_for_review" or prior.get("generation", {}).get("state") in {'model_supported', 'knowledge_grounded'}
            )
            try:
                result = run_collection_delivery(self.store, actor, run, detail["research"], detail["mode"],
                                                 sampling_state=sampling, assessed_at=at, allow_model=allow_model,
                                                 retain_existing_on_failure=retain)
            except BusinessGenerationIncomplete as error:
                raise DeliveryRevisionConflict(str(error)) from error
            saved = self._publish(actor, run, key, base_revision, detail["research"], result, at)
            if saved is not None:
                return saved
        raise DeliveryRevisionConflict("研究、渠道或审核证据已更新，请重试刷新")

    def _publish(self, actor, run, key, base_revision, research, result, at):
        snapshot = Ref(**result["snapshot"])
        target_data = result["report"].get("target")
        target = Ref(**target_data["ref"]) if target_data and target_data.get("ref") else None
        channels = tuple(Ref(**item) for item in result.pop("_channel_bindings", ()))
        with self.store.transaction() as con:
            current = con.execute(
                "SELECT result,delivery,metric_id FROM collection_research WHERE project_id=? AND run_id=?", key,
            ).fetchone()
            if not current or current["metric_id"] != snapshot.object_id or json.loads(current["result"]) != research:
                return None
            if not MetricService(self.store).inputs_are_current(actor, snapshot):
                return None
            if not self._report_covers_current_members(actor, run, snapshot):
                return None
            selected = (CaseService(self.store).current_delivery_target(actor, snapshot, con=con)
                        if result["report"]["provenance"] == "browser_live" else None)
            if (selected[0] if selected else None) != (target.object_id if target else None):
                return None
            current_channels = tuple(ref for ref, _, _ in ChannelRegistry(self.store).for_target(actor, target, con=con)) if target else ()
            if channels != current_channels:
                return None
            artifacts = self._artifacts(actor, con, result)
            if artifacts is None:
                return None
            files = freeze_run_bundle(self.store, actor, result, con=con)
            digest = sha256(_canonical([result, _manifest(files)]).encode("utf-8")).hexdigest()
            latest = con.execute(
                """SELECT revision,payload,bundle,content_digest,created_at FROM collection_delivery_revisions
                   WHERE project_id=? AND run_id=? ORDER BY revision DESC LIMIT 1""", key,
            ).fetchone()
            if latest and latest["content_digest"] == digest:
                if current["delivery"] != latest["payload"]:
                    self._update_current(con, key, latest["payload"])
                return self._read_row(actor, run, latest).payload
            self._legacy(con, key, current["delivery"])
            revision = latest["revision"] if latest else int(bool(current["delivery"] and json.loads(current["delivery"]).get("report")))
            if revision != base_revision:
                return None
            revision += 1
            result["revision"] = revision
            report_ref = Ref(actor.project_id, "collection_delivery", run.object_id, revision)
            content = _canonical(result)
            con.execute("INSERT INTO collection_delivery_revisions VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (*key, revision, content, _canonical(files), digest, at.isoformat()))
            for parent in dict.fromkeys((snapshot, *([target] if target else []), *channels, *artifacts)):
                self.lineage.add_edge(con, actor, report_ref, parent, "derived_from")
            self._update_current(con, key, content)
            append_event(con, run, "collection_delivery",
                         {"state": result["state"], "count": len(result["strategies"]), "revision": revision})
            return result

    def _report_covers_current_members(self, actor: Actor, run: Ref, snapshot: Ref) -> bool:
        """Refuse to publish a report whose analysis members differ from the current imported samples."""
        detail = CollectionService(self.store).status(actor, run)
        imported = {slot["observation_id"] for slot in detail["slots"]
                    if slot["state"] == "imported" and slot["observation_id"]}
        metric = MetricService(self.store).read_snapshot(actor, snapshot)
        members = set(metric["denominator_members"]) | set(metric["knowledge_members"])
        return bool(imported) and members == imported and not detail["sampling"]["integrity_issues"]

    @staticmethod
    def _update_current(con, key, content):
        con.execute("UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?", (content, *key))

    @staticmethod
    def _artifacts(actor, con, result):
        dependencies = []
        reviews = {}
        for item in result.get("artifacts", ()):
            artifact = Ref(**item["ref"])
            require_project(actor, artifact.project_id)
            current = con.execute(
                """SELECT a.state,a.revision,o.decision AS owner_decision FROM artifact_revisions a
                   LEFT JOIN owner_reviews o ON o.project_id=a.project_id AND o.artifact_id=a.artifact_id
                       AND o.artifact_revision=a.revision
                   WHERE a.project_id=? AND a.artifact_id=? ORDER BY a.revision DESC LIMIT 1""",
                (actor.project_id, artifact.object_id),
            ).fetchone()
            if not current or current["revision"] != artifact.revision or current["state"] != item["state"]:
                return None
            owner_state = current["owner_decision"] or "pending"
            professional_state = "approved" if current["state"] == "approved" else "pending"
            if any((claim["owner_state"], claim["professional_state"]) != (owner_state, professional_state)
                   for claim in item.get("claims", ())):
                return None
            dependencies.append(artifact)
            review = con.execute(
                """SELECT review_id FROM artifact_reviews WHERE project_id=?
                   AND json_extract(payload,'$.result.artifact.object_id')=?
                   AND json_extract(payload,'$.result.artifact.revision')=?
                   AND json_extract(payload,'$.result.state')=? ORDER BY rowid DESC LIMIT 1""",
                (actor.project_id, artifact.object_id, artifact.revision, item["state"]),
            ).fetchone()
            if review:
                ref = Ref(actor.project_id, "artifact_review", review["review_id"], 1)
                dependencies.append(ref)
                reviews[artifact] = asdict(ref)
                item["review_ref"] = asdict(ref)
        for item in result["report"].get("artifacts", ()):
            ref = reviews.get(Ref(**item["ref"]))
            if ref:
                item["review_ref"] = ref
        return dependencies
