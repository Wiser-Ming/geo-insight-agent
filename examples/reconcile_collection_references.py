"""Check and append a single collected answer's reference evidence."""

from argparse import ArgumentParser
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
from os import environ
from pathlib import Path

from geo_insight.analytics.comparison import comparison_report
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.collection.browser import BrowserManager
from geo_insight.collection.capability import check_account_binding, check_browser_permission
from geo_insight.collection.commands import read_browser_settings
from geo_insight.collection.doubao_page import BrowserCollectionError, BrowserResponse
from geo_insight.collection.planning import CollectionSlot, SamplingProfile
from geo_insight.collection.scheduler import CollectionService
from geo_insight.collection.skill_adapter import SkillBrowserSession, _normalize_session
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store, open_store
from geo_insight.evidence.store import RawDocument
from geo_insight.observations.imports import MAX_RECORD_BYTES, ImportBatch, ImportRecord, ObservationService


def _encode(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")


class ReferenceReconciliation:
    def __init__(self, store: Store, actor: Actor, run_id: str, observation_id: str, base_snapshot_id: str):
        self.store = store
        self.actor = actor
        run = Ref(actor.project_id, "run", run_id, 1)
        detail = CollectionService(store).status(actor, run)
        collected = next((slot for slot in detail["slots"]
                          if slot["observation_id"] == observation_id and slot["state"] == "imported"), None)
        if collected is None:
            raise LookupError("No matching collected observation in this run")
        self.metrics = MetricService(store)
        self.observations = ObservationService(store)
        self.snapshot = Ref(actor.project_id, "metrics", base_snapshot_id, 1)
        baseline = self.metrics.read_snapshot(actor, self.snapshot)
        self.members = set(baseline["denominator_members"] + baseline["knowledge_members"])
        self.mode = detail["mode"]
        source, cohort = ("consumer_web", "formal") if self.mode == "browser_live" else ("fixture", "exploratory")
        scope = baseline["scope"]
        if (scope.get("collection_run_id") != run_id or scope.get("source_type") != source
                or scope.get("cohort") != cohort or scope["question_set"] != detail["plan"]["question_set"]
                or observation_id not in self.members):
            raise ValueError("Base snapshot does not cover this collected observation")
        self.query = MetricQuery(**{**scope, "question_set": Ref(**scope["question_set"])})
        self.slot = CollectionSlot(**detail["plan"]["slots"][collected["position"] - 1])
        self.profile = SamplingProfile(**detail["plan"]["profile"])
        self.observation = self.observations.read(actor, Ref(actor.project_id, "observation", observation_id, 1))
        self.original = self.observations.evidence.read_raw(actor, self.observation.original)
        self.raw = json.loads(self.original)
        self.answer_sha256 = sha256(self.observation.answer.encode("utf-8")).hexdigest()
        provenance = self.raw.get("collection", {})
        if (self.raw.get("answer_sha256_utf8") != self.answer_sha256 or self.raw["exact_prompt"] != self.slot.prompt
                or not self.raw.get("session_fingerprint") or self.observation.status != "complete"
                or provenance.get("run_id") != run_id or provenance.get("slot_id") != self.slot.slot_id
                or self.observation.source_type != source or self.observation.mode != scope["mode"]):
            raise ValueError("Original answer does not match the collected slot")
        self.binding = {"observation_id": observation_id, "run_id": run_id, "base_snapshot_id": base_snapshot_id,
                        "original_sha256": self.observation.original.object_id, "answer_sha256": self.answer_sha256,
                        "session_fingerprint": self.raw["session_fingerprint"]}
        self.pins = dict.fromkeys(self.members, 0)
        self.extraction_pins = dict.fromkeys(self.members, 0)
        revisions = {"reference_bundle": self.pins, "extraction": self.extraction_pins}
        with store.connection() as con:
            for linked_kind, linked_id, revision in con.execute(
                """SELECT parent_kind, parent_id, parent_revision FROM lineage_edges
                   WHERE project_id=? AND child_kind='metrics' AND child_id=? AND child_revision=1
                   AND parent_kind IN ('reference_bundle', 'extraction')""", (actor.project_id, base_snapshot_id),
            ):
                revisions[linked_kind][linked_id] = revision

    def check_session(self, session: str) -> None:
        if sha256(session.encode("utf-8")).hexdigest() != self.binding["session_fingerprint"]:
            raise ValueError("Candidate session fingerprint differs from the original")

    def stage(self, response: BrowserResponse) -> dict:
        self.check_session(response.session_url)
        if response.status != "complete" or sha256(response.answer.encode("utf-8")).hexdigest() != self.answer_sha256:
            raise ValueError("Candidate answer hash differs from the original")
        if (response.panel_state == response.inline_state == "unknown" and not response.panel and not response.inline):
            raise ValueError("No reference members or completed checks were available on the matched page")
        revision = self.observations.effective_reference_view(self.actor, self.observation.ref).revision + 1
        return {**self.binding, "evidence_revision": revision, "panel_state": response.panel_state,
                "inline_state": response.inline_state, "visible_citation_state": response.citation_state,
                "panel_references": list(response.panel), "inline_markers": list(response.inline),
                "observed_at": response.captured_at.isoformat()}

    def apply(self, staged: dict) -> dict:
        if not isinstance(staged, dict):
            raise ValueError("Expected a reference evidence object")
        if any(staged.get(key) != value for key, value in self.binding.items()):
            raise ValueError("Supplement does not match the capture binding")
        keys = ("evidence_revision", "visible_citation_state", "panel_state", "inline_state",
                "panel_references", "inline_markers", "observed_at")
        if not set(keys) <= staged.keys():
            raise ValueError("Reference evidence is missing required fields")
        supplement = _encode({**self.binding, **{key: staged[key] for key in keys}})
        digest = sha256(supplement).hexdigest()
        revision = staged["evidence_revision"]
        current = self.observations.effective_reference_view(self.actor, self.observation.ref).revision
        if type(revision) is not int or not 1 <= revision <= current + 1:
            raise ValueError("Invalid supplement revision")
        if revision <= current:
            previous = self.observations.effective_reference_view(self.actor, self.observation.ref, revision)
            if previous.original is None or previous.original.object_id != digest:
                raise ValueError("Reference evidence revision conflict")
        else:
            attachments = tuple(
                RawDocument(self.observations.evidence.read_raw(
                    self.actor, Ref(self.actor.project_id, "raw_evidence", item["sha256"], 1)),
                    item["media_type"], item["file"])
                for item in self.raw.get("attachments", ())
            )
            self.observations.import_batch(self.actor, ImportBatch(
                "reference-" + digest, self.observation.question_set, self.observation.cohort,
                (ImportRecord(self.original, supplement, attachments),),
            ))
        pins = {**self.pins, self.observation.ref.object_id: revision}
        snapshot = self.metrics.compute_metrics(self.actor, self.query, reference_revisions=pins,
                                                extraction_revisions=self.extraction_pins)
        if set(snapshot.denominator_members + snapshot.knowledge_members) != self.members:
            raise ValueError("Recomputed snapshot did not retain the base observation members")
        report = comparison_report(self.store, self.actor, snapshot.ref)
        item = next(row for row in report["observations"] if row["observation_id"] == self.observation.ref.object_id)
        if item["reference_evidence"]["object_id"] != digest:
            raise ValueError("Snapshot does not point to the appended evidence")
        return {"run_id": self.binding["run_id"], "observation_id": item["observation_id"],
                "original_sha256": self.binding["original_sha256"], "answer_sha256": self.answer_sha256,
                "reference_revision": revision, "reference_sha256": digest, "snapshot_id": snapshot.ref.object_id,
                "base_snapshot_id": self.snapshot.object_id, "panel_state": item["panel_state"],
                "inline_state": item["inline_state"], "panel": item["panel"], "inline": item["inline"],
                "pages": report["pages"], "domains": report["domains"]}


async def _capture(context: ReferenceReconciliation, config: Path, session_file: Path) -> dict:
    permission, selectors = read_browser_settings(config)
    project = context.actor.project_id
    check_browser_permission(context.mode, project, permission, datetime.now(timezone.utc), planned_slots=1)
    if context.mode != "browser_live":
        raise ValueError("A consumer browser read requires a consumer web observation")
    account_fingerprint = sha256(_encode([project, permission.account_alias])).hexdigest()[:16]
    if context.raw.get("account_fingerprint") != account_fingerprint:
        raise PermissionError("The approved browser profile does not match the original collection account")
    expected_identity = None
    if permission.account_identity_sha256 or selectors.account_identity:
        expected_identity = check_account_binding(permission, selectors.account_identity)
    if session_file.stat().st_size > 4096:
        raise ValueError("Invalid candidate session file")
    session = _normalize_session(session_file.read_text(encoding="utf-8-sig").strip())
    if not session:
        raise ValueError("Invalid candidate session file")
    context.check_session(session)
    profile_dir = BrowserManager(context.store.path.parent, project).account_profile(permission.account_alias)
    if not profile_dir.is_dir():
        raise ValueError("The dedicated collection browser profile is unavailable")
    async with SkillBrowserSession(context.store, context.profile, profile_dir=profile_dir,
                                   channel=environ.get("GEO_COLLECTION_BROWSER_CHANNEL")) as collector:
        if expected_identity:
            visible = await asyncio.to_thread(collector.worker.visible_text, selectors.account_identity)
            if sha256(visible.encode("utf-8")).hexdigest() != expected_identity:
                raise PermissionError("The dedicated browser account does not match the configured binding")
        now = datetime.now(timezone.utc)
        check_browser_permission(context.mode, project, permission, now, planned_slots=1)
        timeout = min(75, (permission.valid_until - now).total_seconds())
        response = await collector.reconcile(context.slot, session, timeout,
                                             expected_answer_sha256=context.answer_sha256)
    return context.stage(response)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/local"))
    for option in ("project", "run", "observation", "base-snapshot"):
        parser.add_argument("--" + option, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write-evidence", type=Path)
    action.add_argument("--evidence-file", type=Path)
    parser.add_argument("--browser-config", type=Path)
    parser.add_argument("--session-file", type=Path)
    args = parser.parse_args()
    try:
        store = open_store(args.data_dir / "business.sqlite3")
        context = ReferenceReconciliation(store, store.local_actor(args.project),
                                          args.run, args.observation, args.base_snapshot)
        if args.write_evidence is not None:
            if not args.browser_config or not args.session_file:
                parser.error("Capture requires --browser-config and --session-file")
            if args.write_evidence.exists():
                parser.error("The evidence output file already exists")
            staged = asyncio.run(_capture(context, args.browser_config, args.session_file))
            with args.write_evidence.open("xb") as output:
                output.write(_encode(staged))
            result = {key: staged[key] for key in ("observation_id", "evidence_revision", "panel_state", "inline_state")}
        else:
            if args.evidence_file.stat().st_size > MAX_RECORD_BYTES:
                raise ValueError("Reference evidence file exceeds the import limit")
            result = context.apply(json.loads(args.evidence_file.read_bytes()))
    except (ValueError, LookupError, PermissionError, BrowserCollectionError) as error:
        parser.error(str(error))
    except FileNotFoundError:
        parser.error("A required local input file does not exist")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
