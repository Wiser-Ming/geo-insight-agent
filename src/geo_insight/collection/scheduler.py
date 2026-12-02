from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from time import monotonic
from uuid import uuid4

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, BudgetPolicy, Usage
from geo_insight.agent.events import append_event
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.metrics import MetricService
from geo_insight.collection.capability import BrowserPermission, check_browser_permission
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.planning import CollectionPlan, CollectionSlot
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.store import RawDocument
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService


def _now():
    return datetime.now(timezone.utc)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _approval_digest(permission):
    if permission is None:
        return None
    fields = asdict(permission)
    fields["valid_from"] = permission.valid_from.isoformat()
    fields["valid_until"] = permission.valid_until.isoformat()
    return sha256(_json(fields).encode()).hexdigest()


TERMINAL_SLOT_STATES = frozenset({"imported", "failed", "cancelled"})
WAITING_SLOT_STATES = frozenset({
    "pending", "preparing", "sending", "sent", "awaiting_reconciliation", "captured", "awaiting_operator", "retryable",
})
RECONCILIATION_SLOT_STATES = frozenset({"preparing", "sending", "sent", "awaiting_reconciliation"})


def sampling_summary(plan: dict, slots: list[dict], queue_state: str | None = None) -> dict:
    """Derive one business sampling summary from the frozen plan and its consistency-read slot rows.

    Only the unique slots of the frozen plan form the denominator, an ``imported`` slot counts as a
    sample only with its persisted observation binding, and the queue state is reported separately
    from sample completeness.  Reasons are stable codes and never carry links, session data or raw
    exception text.
    """
    planned_ids: list[str] = []
    for item in plan.get("slots") or ():
        slot_id = item.get("slot_id") if isinstance(item, dict) else None
        if isinstance(slot_id, str) and slot_id and slot_id not in planned_ids:
            planned_ids.append(slot_id)
    rows: dict[str, dict] = {}
    unknown_slots: list[str] = []
    unknown_states: list[str] = []
    for item in slots:
        slot_id = item.get("slot_id")
        if slot_id not in planned_ids:
            if slot_id not in unknown_slots:
                unknown_slots.append(slot_id)
            continue
        rows[slot_id] = item
        state = item.get("state")
        if state not in TERMINAL_SLOT_STATES and state not in WAITING_SLOT_STATES and state not in unknown_states:
            unknown_states.append(state)
    bindings: dict[str, list[str]] = {}
    for slot_id in planned_ids:
        row = rows.get(slot_id) or {}
        observation_id = row.get("observation_id")
        if row.get("state") == "imported" and observation_id:
            bindings.setdefault(observation_id, []).append(slot_id)
    imported: list[str] = []
    duplicate_bindings: list[str] = []
    unbound: list[str] = []
    failed: list[str] = []
    cancelled: list[str] = []
    for slot_id in planned_ids:
        row = rows.get(slot_id) or {}
        state = row.get("state")
        if state == "failed":
            failed.append(slot_id)
            continue
        if state == "cancelled":
            cancelled.append(slot_id)
            continue
        if state != "imported":
            continue
        observation_id = row.get("observation_id")
        if not observation_id:
            unbound.append(slot_id)
            continue
        if len(bindings.get(observation_id, ())) > 1:
            if observation_id not in duplicate_bindings:
                duplicate_bindings.append(observation_id)
            continue
        imported.append(slot_id)
    missing = [slot_id for slot_id in planned_ids if slot_id not in imported]
    states = {slot_id: (rows.get(slot_id) or {}).get("state") for slot_id in planned_ids}
    waiting = [slot_id for slot_id in planned_ids if states[slot_id] in WAITING_SLOT_STATES]
    reconciliation = [slot_id for slot_id in planned_ids if states[slot_id] in RECONCILIATION_SLOT_STATES]
    import_pending = [slot_id for slot_id in planned_ids if states[slot_id] == "captured"]
    operator = [slot_id for slot_id in planned_ids if states[slot_id] == "awaiting_operator"]
    retryable = [slot_id for slot_id in planned_ids if states[slot_id] == "retryable"]
    not_started = [slot_id for slot_id in planned_ids if states[slot_id] == "pending"]
    queue = queue_state or "unknown"
    integrity_issues = []
    if unknown_slots:
        integrity_issues.append("unknown_slot_rows")
    if unknown_states:
        integrity_issues.append("unknown_slot_state")
    if unbound:
        integrity_issues.append("imported_without_binding")
    if duplicate_bindings:
        integrity_issues.append("duplicate_observation_binding")
    planned = len(planned_ids)
    if planned == 0:
        state, reason = "unknown", "plan_empty"
    elif len(imported) == planned:
        state, reason = "complete", None
    elif imported:
        state, reason = "partial", _waiting_reason(
            reconciliation, import_pending, operator, retryable, not_started, failed, cancelled, queue)
    elif queue == "paused":
        state, reason = "waiting", "paused"
    elif queue == "cancelled":
        state, reason = "empty", "cancelled"
    elif waiting:
        state, reason = "waiting", _waiting_reason(
            reconciliation, import_pending, operator, retryable, not_started, failed, cancelled, queue)
    elif failed or cancelled or queue == "complete":
        state, reason = "empty", "failed" if failed else "cancelled" if cancelled else "queue_exhausted"
    else:
        state, reason = "waiting", "not_started"
    return {"planned": planned, "imported": len(imported), "failed": len(failed),
            "pending": len(missing), "valid_denominator": len(imported),
            "members": slots, "missing_slots": missing, "failed_slots": failed,
            "waiting_slots": waiting, "reconciliation_slots": reconciliation,
            "import_pending_slots": import_pending, "operator_slots": operator,
            "retryable_slots": retryable, "not_started_slots": not_started,
            "cancelled_slots": cancelled, "unbound_slots": unbound,
            "duplicate_observation_bindings": duplicate_bindings, "unknown_slots": unknown_slots,
            "unknown_states": unknown_states, "integrity_issues": integrity_issues,
            "queue_state": queue, "state": state, "reason": reason}


def _waiting_reason(reconciliation, import_pending, operator, retryable, not_started, failed, cancelled, queue):
    if reconciliation:
        return "awaiting_reconciliation"
    if import_pending:
        return "import_pending"
    if operator:
        return "awaiting_operator"
    if retryable:
        return "retryable"
    if not_started:
        return "not_started"
    if queue == "paused":
        return "paused"
    if failed or cancelled or queue in {"complete", "cancelled"}:
        return "queue_exhausted"
    return "partial"


class CollectionService:
    def __init__(self, store: Store, permission: BrowserPermission | None = None) -> None:
        self.store = store
        self.permission = permission
        self.runs = RunService(store)
        self.observations = ObservationService(store)

    def remaining_submissions(self, actor: Actor, *, con=None) -> int | None:
        """Return a remaining count only when the recorded approval specifies a cap."""
        permission = self.permission
        if permission is None or permission.project_id != actor.project_id:
            return 0
        if permission.max_slots is None:
            return None
        if type(permission.max_slots) is not int or permission.max_slots < 1:
            return 0
        if con is None:
            with self.store.connection() as reader:
                return self.remaining_submissions(actor, con=reader)
        digest = _approval_digest(permission)
        used = con.execute(
            """SELECT COUNT(*) FROM collection_slots s JOIN collection_runs r USING(project_id,run_id)
               WHERE r.project_id=? AND r.mode='browser_live' AND s.intent_at IS NOT NULL
                 AND (s.intent_approval_digest=? OR (s.intent_approval_digest IS NULL AND r.account_alias=?
                    AND (r.approval_digest=? OR julianday(s.intent_at) >= julianday(?) OR ? IS NULL)))""",
            (actor.project_id, digest, permission.account_alias, digest, permission.valid_from.isoformat(),
             permission.account_identity_sha256),
        ).fetchone()[0]
        return max(0, permission.max_slots - used)

    def create(self, actor: Actor, plan: CollectionPlan, mode: str, budget: BudgetPolicy, *,
               request_key: str | None = None, request_digest: str | None = None) -> Ref:
        require_role(actor, Role.OPERATOR)
        require_project(actor, plan.question_set.project_id)
        check_browser_permission(mode, actor.project_id, self.permission, _now(), planned_slots=len(plan.slots))
        if len(plan.slots) > min(budget.tasks, budget.tools):
            raise ValueError("The frozen budget must fit all planned sampling slots")
        key = self._request_id(actor, request_key) if request_key else uuid4().hex
        run = Ref(actor.project_id, "run", key, 1)
        approval = self.permission if mode == "browser_live" else None
        with self.store.transaction() as con:
            existing = con.execute("SELECT request_digest FROM collection_runs WHERE project_id=? AND run_id=?",
                                   (actor.project_id, key)).fetchone()
            if existing:
                if not request_key or not request_digest or existing["request_digest"] != request_digest:
                    raise ValueError("Collection idempotency key conflicts with the original request")
                return run
            intake = con.execute(
                "SELECT request_digest, intent FROM live_agent_runs WHERE project_id=? AND run_id=?",
                (run.project_id, run.object_id)).fetchone()
            if intake is None:
                self.runs._insert_run(con, run, plan.question_set, budget)
            else:
                if mode != "browser_live" or not intake["intent"] or intake["request_digest"] != request_digest:
                    raise ValueError("Collection plan does not match the persisted model intake")
                con.execute("UPDATE runs SET snapshot=? WHERE project_id=? AND run_id=?",
                            (_json(asdict(plan.question_set)), run.project_id, run.object_id))
            self.runs._admit_tasks(con, actor, run, tuple(slot.slot_id for slot in plan.slots))
            con.execute("""INSERT INTO collection_runs (project_id, run_id, plan, mode, approval_digest, account_alias,
                                                       request_digest, account_identity_sha256)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (actor.project_id, run.object_id, _json(asdict(plan)), mode, _approval_digest(approval),
                         approval.account_alias if approval else None, request_digest,
                         approval.account_identity_sha256 if approval else None))
            con.executemany("INSERT INTO collection_slots (project_id, run_id, slot_id, position) VALUES (?, ?, ?, ?)",
                            [(actor.project_id, run.object_id, slot.slot_id, slot.position) for slot in plan.slots])
            append_event(con, run, "collection_planned", {"count": len(plan.slots), "mode": mode})
        return run

    def find_request(self, actor: Actor, request_key: str, request_digest: str) -> Ref | None:
        require_role(actor, Role.OPERATOR)
        key = self._request_id(actor, request_key)
        with self.store.connection() as con:
            existing = con.execute("SELECT request_digest FROM collection_runs WHERE project_id=? AND run_id=?",
                                   (actor.project_id, key)).fetchone()
        if not existing:
            return None
        if existing["request_digest"] != request_digest:
            raise ValueError("Collection idempotency key conflicts with the original request")
        return Ref(actor.project_id, "run", key, 1)

    @staticmethod
    def _request_id(actor: Actor, request_key: str) -> str:
        return sha256(_json([actor.project_id, actor.actor_id, request_key]).encode()).hexdigest()[:32]

    def status(self, actor: Actor, run: Ref) -> dict:
        with self.store.connection() as con:
            record = self._run(con, actor, run)
            slots = con.execute("""SELECT slot_id, position, state, failure, observation_id FROM collection_slots
                                   WHERE project_id=? AND run_id=? ORDER BY position""",
                                (actor.project_id, run.object_id)).fetchall()
            snapshots = con.execute("""SELECT metric_id FROM metric_snapshots
                                      WHERE project_id=? AND json_extract(payload,'$.scope.collection_run_id')=?
                                      ORDER BY rowid DESC""", (actor.project_id, run.object_id)).fetchall()
            research = con.execute(
                "SELECT metric_id,result,delivery FROM collection_research WHERE project_id=? AND run_id=?",
                (actor.project_id, run.object_id)).fetchone()
        plan = json.loads(record["plan"])
        detail = {"run_id": run.object_id, "mode": record["mode"], "state": record["state"],
                  "outcome": record["last_outcome"],
                  "plan": plan, "slots": [dict(row) for row in slots],
                  "snapshot_ids": [row["metric_id"] for row in snapshots],
                  "research_metric_id": research["metric_id"] if research else None,
                  "research": json.loads(research["result"]) if research and research["result"] else None,
                  "delivery": json.loads(research["delivery"]) if research and research["delivery"] else None,
                  "sampling": self._sampling_from(plan, [dict(row) for row in slots], record["state"])}
        detail["analysis"] = self.analysis_state(actor, run, detail)
        return detail

    def analysis_state(self, actor: Actor, run: Ref, detail: dict | None = None) -> dict:
        """Describe the one current analysis identity, or why it must be recomputed."""
        detail = detail or self.status(actor, run)
        imported = {slot["observation_id"] for slot in detail["slots"]
                    if slot["state"] == "imported" and slot["observation_id"]}
        if not imported:
            return {"state": "missing", "snapshot": None, "reason": "no_imported_samples"}
        metrics = MetricService(self.store)
        metric_id = detail.get("research_metric_id")
        if metric_id:
            ref = Ref(actor.project_id, "metrics", metric_id, 1)
            try:
                payload = metrics.read_snapshot(actor, ref)
            except (LookupError, ValueError):
                return {"state": "missing", "snapshot": asdict(ref), "reason": "snapshot_missing"}
            members = set(payload["denominator_members"]) | set(payload["knowledge_members"])
            if members != imported:
                return {"state": "stale", "snapshot": asdict(ref), "reason": "sampling_changed"}
            if not metrics.inputs_are_current(actor, ref):
                return {"state": "stale", "snapshot": asdict(ref), "reason": "evidence_changed"}
            return {"state": "current", "snapshot": asdict(ref), "reason": None}
        # Before research exists the current identity may still be proven by an exact member and
        # evidence match; a guessed array order is never used.
        candidates = []
        for object_id in detail.get("snapshot_ids") or ():
            ref = Ref(actor.project_id, "metrics", object_id, 1)
            try:
                payload = metrics.read_snapshot(actor, ref)
            except (LookupError, ValueError):
                continue
            members = set(payload["denominator_members"]) | set(payload["knowledge_members"])
            if members == imported and members and metrics.inputs_are_current(actor, ref):
                candidates.append(asdict(ref))
        if len(candidates) == 1:
            return {"state": "current", "snapshot": candidates[0], "reason": None}
        if candidates:
            return {"state": "stale", "snapshot": None, "reason": "ambiguous_snapshots"}
        collected = detail["sampling"]["state"] in {"complete", "partial"}
        return {"state": "collecting" if collected else "missing", "snapshot": None,
                "reason": detail["sampling"]["reason"]}

    @staticmethod
    def _sampling_from(plan: dict, slots: list[dict], queue_state: str | None = None) -> dict:
        return sampling_summary(plan, slots, queue_state)

    def sampling_status(self, actor: Actor, run: Ref) -> dict:
        return self.status(actor, run)["sampling"]

    def verify_collection(self, actor: Actor, run: Ref) -> dict:
        detail = self.status(actor, run)
        plan = detail["plan"]
        sampling = detail["sampling"]
        live = detail["mode"] == "browser_live"
        expected_source = "consumer_web" if live else "fixture"
        sessions = set()
        verified = []
        issues = [{"slot_id": slot_id, "reason": "missing_slot"} for slot_id in sampling["missing_slots"]
                  if slot_id not in {slot["slot_id"] for slot in detail["slots"]}]
        rows = {slot["slot_id"]: slot for slot in detail["slots"]}
        for planned in plan["slots"]:
            slot = rows.get(planned["slot_id"])
            if slot is None:
                continue
            if slot["state"] != "imported":
                issues.append({"slot_id": slot["slot_id"], "reason": slot["state"]})
                continue
            if not slot["observation_id"]:
                issues.append({"slot_id": slot["slot_id"], "reason": "unbound_observation"})
                continue
            ref = Ref(actor.project_id, "observation", slot["observation_id"], 1)
            try:
                observation = self.observations.read(actor, ref)
                raw = json.loads(self.observations.evidence.read_raw(actor, observation.original))
                references = self.observations.effective_reference_view(actor, ref, revision=1)
                provenance = raw["collection"]
                answer_sha = sha256(observation.answer.encode("utf-8")).hexdigest()
                attachments = [item["sha256"] for item in raw.get("attachments", ())]
                for digest in attachments:
                    self.observations.evidence.read_raw(actor, Ref(actor.project_id, "raw_evidence", digest, 1))
                if (observation.source_type != expected_source or observation.status != "complete"
                    or observation.question_id != planned["question_id"] or raw["exact_prompt"] != planned["prompt"]
                    or provenance["run_id"] != run.object_id or provenance["slot_id"] != slot["slot_id"]
                    or provenance["plan_digest"] != plan["digest"] or provenance["round"] != planned["round_no"]
                    or not observation.session_fingerprint or observation.session_fingerprint in sessions
                    or raw["answer_sha256_utf8"] != answer_sha):
                    raise ValueError("Capture does not match its frozen slot")
            except (LookupError, ValueError, OSError, TypeError):
                issues.append({"slot_id": slot["slot_id"], "reason": "evidence_integrity_failure"})
                continue
            sessions.add(observation.session_fingerprint)
            verified.append({"slot_id": slot["slot_id"], "question_id": observation.question_id,
                             "observation_id": ref.object_id, "original_sha256": observation.original.object_id,
                             "answer_sha256": answer_sha, "reference_sha256": references.original.object_id,
                             "attachment_sha256": attachments,
                             "citation_state": references.state, "panel_count": len(references.panel),
                             "inline_count": len(references.inline)})
        sample_ids = {row["observation_id"] for row in verified}
        valid_snapshots = []
        metrics = MetricService(self.store)
        for object_id in detail["snapshot_ids"]:
            try:
                snapshot = metrics.read_snapshot(actor, Ref(actor.project_id, "metrics", object_id, 1))
            except (LookupError, ValueError):
                continue
            scope = snapshot["scope"]
            members = set(snapshot["denominator_members"]) | set(snapshot["knowledge_members"])
            if (scope.get("collection_run_id") == run.object_id and scope["source_type"] == expected_source
                    and scope["question_set"] == plan["question_set"] and members <= sample_ids):
                valid_snapshots.append(object_id)
        analysis = detail["analysis"]
        current_ref = analysis["snapshot"] if analysis["state"] == "current" else None
        current_snapshot = current_ref["object_id"] if current_ref else None
        metrics_verified = current_snapshot is not None and not sampling["integrity_issues"]
        research = detail["research"] or {}
        delivery = detail["delivery"] or {}
        research_ref = research.get("snapshot") or {}
        research_verified = bool(metrics_verified and research.get("run_id") == run.object_id
                                 and research_ref == current_ref)
        report = delivery.get("report") or {}
        delivery_verified = bool(research_verified and delivery.get("snapshot") == research_ref
                                 and report.get("snapshot") == research_ref and report.get("provenance") == detail["mode"]
                                 and report.get("delivery_key") == run.object_id)
        delivery_state = detail["delivery"]["state"] if detail["delivery"] else None
        capture_complete = (sampling["state"] == "complete" and len(verified) == sampling["planned"]
                            and not sampling["integrity_issues"] and not issues)
        return {"run_id": run.object_id, "kind": "live_consumer_web" if live else "controlled_page",
                "source_type": expected_source, "state": detail["state"], "plan_digest": plan["digest"],
                "planned_samples": sampling["planned"], "verified_samples": len(verified),
                "capture_complete": capture_complete, "observations": verified, "issues": issues,
                "integrity_issues": list(sampling["integrity_issues"]),
                "sampling": sampling,
                "metric_snapshots": sorted(valid_snapshots), "current_snapshot": current_ref,
                "metrics_verified": metrics_verified,
                "research_saved": bool(research), "research_scope_verified": research_verified,
                "delivery_state": delivery_state, "delivery_scope_verified": delivery_verified,
                "blocked": delivery.get("blocked", []),
                "pipeline_complete": bool(capture_complete and metrics_verified and delivery_verified
                                          and delivery_state in {"complete", "ready_for_review"}
                                          and not delivery.get("blocked"))}

    def record_outcome(self, actor: Actor, run: Ref, outcome: str) -> None:
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            self._run(con, actor, run)
            con.execute("UPDATE collection_runs SET last_outcome=? WHERE project_id=? AND run_id=?",
                        (outcome, actor.project_id, run.object_id))

    def renew_approval(self, actor: Actor, run: Ref, permission: BrowserPermission, *,
                       expected_digest: str | None = None) -> str:
        """Replace the frozen approval for a pending run after an explicit scope renewal.

        Existing submission intents keep the approval digest and account they were recorded under,
        so a renewal never rewrites historical usage and never releases quota.  Only slots that never
        recorded a submission intent are released for retry.
        """
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            record = self._run(con, actor, run)
            retryable = con.execute(
                """SELECT COUNT(*) FROM collection_slots WHERE project_id=? AND run_id=?
                   AND state='failed' AND intent_at IS NULL""",
                (actor.project_id, run.object_id)).fetchone()[0]
            if record["state"] == "cancelled":
                raise ValueError("Only a pending or recoverable collection run can renew its approval")
            if record["state"] == "complete" and not retryable:
                raise ValueError("A completed collection run without retryable slots cannot renew its approval")
            if expected_digest is not None and record["approval_digest"] != expected_digest:
                digest = _approval_digest(permission)
                if record["approval_digest"] == digest:
                    return digest
                raise ValueError("Browser approval changed since it was read")
            plan = json.loads(record["plan"])
            check_browser_permission(record["mode"], actor.project_id, permission, _now(),
                                     planned_slots=len(plan["slots"]))
            if record["mode"] != "browser_live":
                raise ValueError("Only a live consumer-web run needs a browser approval renewal")
            intents = con.execute("""SELECT COUNT(*) FROM collection_slots
                                     WHERE project_id=? AND run_id=? AND intent_at IS NOT NULL""",
                                  (actor.project_id, run.object_id)).fetchone()[0]
            if intents and record["account_alias"] is not None and permission.account_alias != record["account_alias"]:
                raise ValueError("A different browser account requires a new collection run")
            known_identities = {row[0] for row in con.execute(
                """SELECT DISTINCT intent_account_identity_sha256 FROM collection_slots
                   WHERE project_id=? AND run_id=? AND intent_at IS NOT NULL
                   AND intent_account_identity_sha256 IS NOT NULL""",
                (actor.project_id, run.object_id))}
            unverified_identity = con.execute(
                """SELECT 1 FROM collection_slots WHERE project_id=? AND run_id=? AND intent_at IS NOT NULL
                   AND intent_account_identity_sha256 IS NULL LIMIT 1""",
                (actor.project_id, run.object_id)).fetchone() is not None
            if intents:
                new_identity = permission.account_identity_sha256
                if known_identities and new_identity not in known_identities:
                    raise ValueError("A different visible identity requires a new collection run")
                if unverified_identity and new_identity is not None:
                    raise ValueError("Legacy submission intents need a verified identity before renewal")
            digest = _approval_digest(permission)
            if expected_digest is None:
                con.execute(
                    """UPDATE collection_runs SET approval_digest=?, account_alias=?, account_identity_sha256=?
                       WHERE project_id=? AND run_id=?""",
                    (digest, permission.account_alias, permission.account_identity_sha256,
                     actor.project_id, run.object_id))
            else:
                cursor = con.execute(
                    """UPDATE collection_runs SET approval_digest=?, account_alias=?, account_identity_sha256=?
                       WHERE project_id=? AND run_id=? AND approval_digest=?""",
                    (digest, permission.account_alias, permission.account_identity_sha256,
                     actor.project_id, run.object_id, expected_digest))
                if not cursor.rowcount:
                    current = self._run(con, actor, run)["approval_digest"]
                    if current == digest:
                        return digest
                    raise ValueError("Browser approval changed since it was read")
            con.execute(
                """UPDATE collection_slots SET state='retryable', failure=NULL
                   WHERE project_id=? AND run_id=? AND intent_at IS NULL
                   AND (state='failed' OR (state='awaiting_operator' AND failure='permission_or_control'))""",
                (actor.project_id, run.object_id))
            append_event(con, run, "collection_approval_renewed", {"approval_digest": digest})
        return digest

    def control(self, actor: Actor, run: Ref, action: str) -> str:
        require_role(actor, Role.OPERATOR)
        states = {"pause": "paused", "resume": "running", "cancel": "cancelled"}
        if action not in states:
            raise ValueError("Unknown collection action")
        with self.store.transaction() as con:
            current = self._run(con, actor, run)
            if current["state"] in {"cancelled", "complete"}:
                return current["state"]
            state = states[action]
            con.execute("UPDATE collection_runs SET state=?,last_outcome=NULL WHERE project_id=? AND run_id=?",
                        (state, actor.project_id, run.object_id))
            if action == "resume":
                con.execute("""UPDATE collection_slots SET state='retryable' WHERE project_id=? AND run_id=?
                               AND state='awaiting_operator' AND COALESCE(failure,'')!='captcha_required'""",
                            (actor.project_id, run.object_id))
            if action == "cancel":
                con.execute("""UPDATE collection_slots SET state='cancelled' WHERE project_id=? AND run_id=?
                               AND state IN ('pending', 'preparing', 'retryable', 'awaiting_operator')""", (actor.project_id, run.object_id))
            append_event(con, run, "collection_control", {"state": state})
        return state

    def confirm_captcha(self, actor: Actor, run: Ref) -> str:
        """Resume a verified browser without consuming or resending an uncertain submission."""
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            record = self._run(con, actor, run)
            plan = json.loads(record["plan"])
            now = _now()
            self._validate_source(actor, record, plan, now)
            if record["state"] != "running" or not datetime.fromisoformat(plan["window_start"]) <= now < datetime.fromisoformat(plan["window_end"]):
                raise PermissionError("Captcha confirmation is outside the running sampling window")
            row = con.execute("""SELECT * FROM collection_slots WHERE project_id=? AND run_id=?
                AND state NOT IN ('imported','failed','cancelled') ORDER BY position LIMIT 1""",
                              (actor.project_id, run.object_id)).fetchone()
            if row is None or row["failure"] != "captcha_required":
                raise ValueError("Collection is not waiting for captcha verification")
            state = "awaiting_reconciliation" if row["intent_at"] else "retryable"
            if state == "retryable":
                con.execute("""UPDATE collection_slots SET state=?,failure=NULL
                               WHERE project_id=? AND run_id=? AND slot_id=?""",
                            (state, actor.project_id, run.object_id, row["slot_id"]))
            elif not row["private_session"]:
                con.execute("""UPDATE collection_slots SET failure='submission_unconfirmed'
                               WHERE project_id=? AND run_id=? AND slot_id=?""",
                            (actor.project_id, run.object_id, row["slot_id"]))
            append_event(con, run, "collection_captcha", {"position": row["position"], "state": "verified"})
            return state

    def close_unbound_slot(self, actor: Actor, run: Ref) -> int:
        """Close one unresolved submission without releasing its quota or retrying it."""
        require_role(actor, Role.OPERATOR)
        with self._claim(actor, run) as lease:
            if lease is None:
                raise ValueError("Collection is currently in use")
            with self.store.transaction() as con:
                current = self._run(con, actor, run)
                if current["mode"] != "browser_live" or current["state"] != "running":
                    raise ValueError("A running live collection is required")
                row = con.execute(
                    """SELECT * FROM collection_slots WHERE project_id=? AND run_id=?
                       AND state NOT IN ('imported','failed','cancelled') ORDER BY position LIMIT 1""",
                    (actor.project_id, run.object_id)).fetchone()
                verified_handoff_failed = row is not None and row["failure"] in {
                    "reconciliation_turn_changed", "reconciliation_unconfirmed",
                }
                if (row is None or row["state"] != "awaiting_reconciliation" or not row["intent_at"]
                    or ((row["private_session"] or row["session_key"]) and not verified_handoff_failed)
                    or row["failure"] == "captcha_required"):
                    raise ValueError("The current submission can still be reconciled or was never attempted")
                reason = row["failure"] if verified_handoff_failed else "submission_unconfirmed"
                self._update_slot(con, actor, run, lease, row, state="failed", failure=reason)
                con.execute("UPDATE collection_runs SET last_outcome=NULL WHERE project_id=? AND run_id=?",
                            (actor.project_id, run.object_id))
                return row["position"]

    def finish_partial(self, actor: Actor, run: Ref) -> None:
        require_role(actor, Role.OPERATOR)
        with self._claim(actor, run) as lease:
            if lease is None:
                raise ValueError("Collection is currently in use")
            with self.store.transaction() as con:
                current = self._run(con, actor, run)
                if current["state"] == "complete":
                    return
                plan = json.loads(current["plan"])
                rows = con.execute("SELECT state FROM collection_slots WHERE project_id=? AND run_id=?",
                                   (actor.project_id, run.object_id)).fetchall()
                states = {row["state"] for row in rows}
                has_blocker = bool(states & {"awaiting_reconciliation", "awaiting_operator", "failed"})
                window_closed = _now() >= datetime.fromisoformat(plan["window_end"])
                if (current["state"] != "running" or current["mode"] != "browser_live" or "imported" not in states
                    or states & {"sending", "sent", "captured"} or not (has_blocker or window_closed)):
                    raise ValueError("Partial delivery requires imported evidence and a blocked or expired live collection")
                con.execute("""UPDATE collection_slots SET state='cancelled',failure='sampling_stopped_partial'
                    WHERE project_id=? AND run_id=? AND intent_at IS NULL
                    AND state IN ('pending','retryable','preparing','awaiting_operator')""",
                    (actor.project_id, run.object_id))
                con.execute("UPDATE collection_runs SET state='complete',last_outcome=NULL WHERE project_id=? AND run_id=?",
                            (actor.project_id, run.object_id))
                append_event(con, run, "collection_control", {"state": "partial", "reason": "sampling_stopped_partial"})

    def retry_failed(self, actor: Actor, run: Ref) -> dict:
        """Explicitly reopen failed slots that never recorded a submission intent.

        Recovery stays inside the frozen plan window and requires the current approval and budget,
        so a genuinely complete queue is never reopened, a cancelled run never revives implicitly and
        pending/sent sessions are only ever reconciled.
        """
        require_role(actor, Role.OPERATOR)
        with self.store.transaction() as con:
            current = self._run(con, actor, run)
            if current["mode"] != "browser_live":
                raise ValueError("Slot recovery applies to live consumer-web runs only")
            if current["state"] == "cancelled":
                raise ValueError("Cancelled runs cannot be reopened")
            if current["state"] == "paused":
                return {"state": "blocked", "reason": "paused"}
            if current["state"] == "running":
                return {"state": "blocked", "reason": "run_in_progress"}
            if current["state"] != "complete":
                return {"state": "blocked", "reason": "run_not_recoverable"}
            plan = json.loads(current["plan"])
            now = _now()
            if not (datetime.fromisoformat(plan["window_start"]) <= now < datetime.fromisoformat(plan["window_end"])):
                return {"state": "blocked", "reason": "outside_sampling_window"}
            if self.permission is None or _approval_digest(self.permission) != current["approval_digest"]:
                return {"state": "blocked", "reason": "approval_required"}
            try:
                check_browser_permission(current["mode"], actor.project_id, self.permission, now,
                                         planned_slots=len(plan["slots"]))
            except PermissionError:
                return {"state": "blocked", "reason": "approval_expired"}
            failed = [row["slot_id"] for row in con.execute(
                """SELECT slot_id FROM collection_slots WHERE project_id=? AND run_id=?
                   AND state IN ('failed','retryable') AND intent_at IS NULL ORDER BY position""",
                (actor.project_id, run.object_id))]
            if not failed:
                return {"state": "blocked", "reason": "no_retryable_slots"}
            policy = self.runs.policy(actor, run)
            used = con.execute("""SELECT COALESCE(SUM(seconds),0), COUNT(*) FROM run_attempts
                                  WHERE project_id=? AND run_id=?""",
                               (actor.project_id, run.object_id)).fetchone()
            if used[0] >= policy.run_seconds:
                return {"state": "blocked", "reason": "budget_exhausted"}
            used_tools = con.execute("""SELECT COUNT(*) FROM run_attempts WHERE project_id=? AND run_id=?
                                        AND kind IN ('tool','web_read')""",
                                     (actor.project_id, run.object_id)).fetchone()[0]
            if used_tools + len(failed) > policy.tools:
                return {"state": "blocked", "reason": "budget_exhausted"}
            con.execute("""UPDATE collection_slots SET state='retryable', failure=NULL
                           WHERE project_id=? AND run_id=? AND state IN ('failed','retryable')
                           AND intent_at IS NULL""",
                        (actor.project_id, run.object_id))
            con.execute("UPDATE collection_runs SET state='running', last_outcome=NULL WHERE project_id=? AND run_id=?",
                        (actor.project_id, run.object_id))
            append_event(con, run, "collection_control", {"state": "running", "reason": "retry_failed"})
        return {"state": "running", "released_slots": failed}

    @contextmanager
    def _claim(self, actor: Actor, run: Ref):
        require_role(actor, Role.OPERATOR)
        identity = (actor.project_id, run.object_id)
        lease_id = uuid4().hex
        now = _now()
        duration = min(3600, max(60, self.runs.policy(actor, run).external_seconds + 20))
        with self.store.transaction() as con:
            row = self._run(con, actor, run)
            active = con.execute("""SELECT 1 FROM collection_runs WHERE project_id=? AND mode=?
                                   AND lease_until>? LIMIT 1""", (actor.project_id, row["mode"], now.isoformat())).fetchone()
            locked = active is not None
            if not locked:
                con.execute("UPDATE collection_runs SET lease_id=?, lease_until=? WHERE project_id=? AND run_id=?",
                            (lease_id, (now + timedelta(seconds=duration)).isoformat(), *identity))
        try:
            yield None if locked else lease_id
        finally:
            if not locked:
                with self.store.transaction() as con:
                    con.execute("""UPDATE collection_runs SET lease_id=NULL, lease_until=NULL
                                   WHERE project_id=? AND run_id=? AND lease_id=?""", (*identity, lease_id))

    def _run(self, con, actor, run):
        require_project(actor, run.project_id)
        if run.kind != "run" or run.revision != 1:
            raise ValueError("Invalid collection run reference")
        row = con.execute("SELECT * FROM collection_runs WHERE project_id=? AND run_id=?",
                          (actor.project_id, run.object_id)).fetchone()
        if row is None:
            raise LookupError("Collection run not found")
        return row

    def preflight(self, actor: Actor, run: Ref, *, reconcile: bool = False) -> str:
        with self.store.connection() as con:
            record = self._run(con, actor, run)
        plan = json.loads(record["plan"])
        now = _now()
        source = self._validate_source(actor, record, plan, now)
        if source == "consumer_web" and not reconcile and not (
            datetime.fromisoformat(plan["window_start"]) <= now < datetime.fromisoformat(plan["window_end"])
        ):
            raise PermissionError("Outside the frozen consumer-browser sampling window")
        return source

    def _validate_source(self, actor, record, plan, now):
        source = check_browser_permission(record["mode"], actor.project_id, self.permission, now,
                                          planned_slots=len(plan["slots"]))
        if source == "consumer_web" and _approval_digest(self.permission) != record["approval_digest"]:
            raise PermissionError("Browser platform approval differs from the frozen run")
        return source

    def _next(self, actor, run, collector):
        with self.store.connection() as con:
            record = self._run(con, actor, run)
            row = con.execute("""SELECT * FROM collection_slots WHERE project_id=? AND run_id=?
                                 AND state NOT IN ('imported', 'cancelled', 'failed') ORDER BY position LIMIT 1""",
                              (actor.project_id, run.object_id)).fetchone()
        plan = json.loads(record["plan"])
        if collector.source_type != self._validate_source(actor, record, plan, _now()):
            raise PermissionError("Browser source differs from the frozen run")
        return record, plan, row

    def _set_slot(self, actor, run, lease, slot, **fields):
        expected_approval = fields.pop("expected_approval_digest", None)
        expected_account = fields.pop("expected_account_alias", None)
        with self.store.transaction() as con:
            return self._update_slot(con, actor, run, lease, slot,
                                     expected_approval_digest=expected_approval,
                                     expected_account_alias=expected_account, **fields)

    def _update_slot(self, con, actor, run, lease, slot, *, expected_approval_digest=None,
                     expected_account_alias=None, sampling_window_end=None, planned_slots=None, **fields):
        current = self._run(con, actor, run)
        now = _now()
        if current["lease_id"] != lease or datetime.fromisoformat(current["lease_until"]) <= now:
            raise PermissionError("Collection lease expired")
        if fields.get("state") in {"preparing", "sending"} and current["state"] != "running":
            raise PermissionError("Collection is no longer running")
        if fields.get("state") == "sending":
            if current["mode"] == "browser_live":
                if self.permission is None:
                    raise PermissionError("Browser approval is required before a submission")
                digest = _approval_digest(self.permission)
                if (expected_approval_digest is not None
                        and current["approval_digest"] != expected_approval_digest) or current["approval_digest"] != digest:
                    raise PermissionError("Browser approval changed before submission")
                if current["account_alias"] != self.permission.account_alias:
                    raise PermissionError("Browser account changed before submission")
                if expected_account_alias is not None and current["account_alias"] != expected_account_alias:
                    raise PermissionError("Browser account changed before submission")
                if sampling_window_end is not None and now >= datetime.fromisoformat(sampling_window_end):
                    raise PermissionError("Sampling window ended before submission")
                try:
                    check_browser_permission(current["mode"], actor.project_id, self.permission, now,
                                             planned_slots=planned_slots or 1)
                except PermissionError:
                    raise PermissionError("Browser approval expired before submission") from None
                last = con.execute(
                    """SELECT MAX(s.intent_at) FROM collection_slots s JOIN collection_runs r
                       ON s.project_id=r.project_id AND s.run_id=r.run_id
                       WHERE r.project_id=? AND r.account_alias=?""",
                    (actor.project_id, current["account_alias"])).fetchone()[0]
                if last is not None and (
                        now - datetime.fromisoformat(last)).total_seconds() < self.permission.min_interval_seconds:
                    raise PermissionError("Browser account interval has not elapsed")
                if self.remaining_submissions(actor, con=con) == 0:
                    raise PermissionError("Browser approval does not allow additional submissions")
                known = con.execute(
                    """SELECT DISTINCT intent_account_identity_sha256 FROM collection_slots
                       WHERE project_id=? AND intent_at IS NOT NULL
                       AND intent_account_identity_sha256 IS NOT NULL""",
                    (actor.project_id,)).fetchall()
                current_identity = self.permission.account_identity_sha256
                if known and current_identity is None:
                    raise PermissionError("Browser account identity is unverified")
                if current_identity is not None and any(row[0] != current_identity for row in known):
                    raise PermissionError("Browser account identity changed before submission")
                fields["intent_approval_digest"] = digest
                fields["intent_account_alias"] = current["account_alias"]
                fields["intent_account_identity_sha256"] = current_identity
            else:
                fields.pop("intent_approval_digest", None)
                fields.pop("intent_account_alias", None)
                fields.pop("intent_account_identity_sha256", None)
            # The submission timestamp is written in the same transaction for both modes.
            fields["intent_at"] = now.isoformat()
        if fields.get("session_key") and current["mode"] == "browser_live":
            duplicate = con.execute("""SELECT 1 FROM collection_slots s JOIN collection_runs r USING(project_id,run_id)
                                        WHERE r.project_id=? AND r.mode='browser_live' AND s.session_key=?
                                        AND (s.run_id != ? OR s.slot_id != ?)""",
                                    (actor.project_id, fields["session_key"], run.object_id, slot["slot_id"])).fetchone()
            if duplicate:
                raise BrowserCollectionError("conversation_not_independent")
        changes = ", ".join(name + "=?" for name in fields)
        con.execute(f"UPDATE collection_slots SET {changes} WHERE project_id=? AND run_id=? AND slot_id=?",
                    (*fields.values(), actor.project_id, run.object_id, slot["slot_id"]))
        if "state" in fields:
            append_event(con, run, "collection_slot", {"position": slot["position"], "state": fields["state"],
                                                       "reason": fields.get("failure")})
        return now if fields.get("state") == "sending" else None

    async def advance(self, actor: Actor, run: Ref, collector) -> str:
        with self._claim(actor, run) as lease:
            if lease is None:
                return "busy"
            record, plan, row = self._next(actor, run, collector)
            if record["state"] != "running":
                return record["state"]
            if row is None:
                with self.store.transaction() as con:
                    con.execute("UPDATE collection_runs SET state='complete' WHERE project_id=? AND run_id=? AND state='running'",
                                (actor.project_id, run.object_id))
                    return self._run(con, actor, run)["state"]
            if row["state"] == "captured":
                return self._import(actor, run, lease, record, row, plan)
            if row["state"] in {"sending", "sent", "awaiting_reconciliation"}:
                return "awaiting_reconciliation"
            if row["state"] in {"failed", "awaiting_operator"}:
                return row["state"]
            if not datetime.fromisoformat(plan["window_start"]) <= _now() < datetime.fromisoformat(plan["window_end"]):
                return "outside_sampling_window"
            if record["mode"] == "browser_live" and self._interval_remaining(record) > 0:
                return "rate_limited"
            slot = CollectionSlot(**plan["slots"][row["position"] - 1])
            index = row["attempt"] + 1
            app = AttemptRequest(f"browser-{slot.slot_id}-{index}", slot.slot_id, "collect_browser", "web_read")
            try:
                ticket = self.runs.reserve(actor, run, app)
            except BudgetExceeded:
                return "budget_exhausted"
            if not self.runs.authorize_attempt(actor, ticket, on_start=lambda con: self._update_slot(
                con, actor, run, lease, row, state="preparing", attempt=index, failure=None
            )):
                return "awaiting_reconciliation"
            started = monotonic()
            sent_intent = False
            submitted = None

            def before_submit(prepared_session=None):
                nonlocal sent_intent, submitted
                if record["mode"] == "browser_live":
                    check_browser_permission(record["mode"], actor.project_id, self.permission, _now(),
                                             planned_slots=len(plan["slots"]))
                if _now() >= datetime.fromisoformat(plan["window_end"]):
                    raise PermissionError("Sampling window ended")
                fingerprint = sha256(prepared_session.encode()).hexdigest() if prepared_session else None
                submitted = self._set_slot(actor, run, lease, row, state="sending", attempt=index,
                                           failure=None, session_key=fingerprint, private_session=prepared_session,
                                           expected_approval_digest=record["approval_digest"],
                                           expected_account_alias=record["account_alias"],
                                           sampling_window_end=plan["window_end"],
                                           planned_slots=len(plan["slots"]))
                sent_intent = True

            def after_submit(session):
                fingerprint = sha256(session.encode()).hexdigest()
                self._set_slot(actor, run, lease, row, state="sent", session_key=fingerprint, private_session=session)

            try:
                result = await collector.collect(slot, replace(ticket, deadline=started + ticket.timeout),
                                                 before_submit, after_submit)
                browser_elapsed = monotonic() - started
                if not sent_intent:
                    raise BrowserCollectionError("missing_submission_receipt")
                self._capture(actor, run, lease, record, row, plan, result, submitted)
            except (BrowserCollectionError, PermissionError) as error:
                reason = str(error) if isinstance(error, BrowserCollectionError) else "permission_or_control"
                manual = reason in {"login_required", "account_unverified", "platform_restricted", "unexpected_page",
                                    "conversation_not_empty", "conversation_not_independent", "sampling_condition_mismatch",
                                    "permission_or_control", "captcha_required"}
                state = ("awaiting_reconciliation" if sent_intent else "awaiting_operator" if manual
                         else "retryable" if index < 2 else "failed")
                if not sent_intent and self.status(actor, run)["state"] == "cancelled":
                    state = "cancelled"
                self._set_slot(actor, run, lease, row, state=state, attempt=index, failure=reason)
                usage = None if sent_intent else Usage(0, 0, 0, min(monotonic() - started, ticket.timeout))
                self.runs.settle(actor, ticket, usage)
                return state
            self.runs.settle(actor, ticket, Usage(0, 0, 0, browser_elapsed))
            return self._import(actor, run, lease, record, self._slot(actor, run, row["slot_id"]), plan)

    def _interval_remaining(self, record):
        with self.store.connection() as con:
            last = con.execute("""SELECT MAX(s.intent_at) FROM collection_slots s JOIN collection_runs r
                                  ON s.project_id=r.project_id AND s.run_id=r.run_id
                                  WHERE r.project_id=? AND r.account_alias=?""",
                               (record["project_id"], record["account_alias"])).fetchone()[0]
        return 0.0 if last is None else max(
            0.0, self.permission.min_interval_seconds - (_now() - datetime.fromisoformat(last)).total_seconds(),
        )

    def wait_seconds(self, actor: Actor, run: Ref) -> float:
        with self.store.connection() as con:
            record = self._run(con, actor, run)
        if record["mode"] != "browser_live":
            return 0.0
        end = datetime.fromisoformat(json.loads(record["plan"])["window_end"])
        return max(0.0, min(self._interval_remaining(record), (end - _now()).total_seconds()))

    def _slot(self, actor, run, slot_id):
        with self.store.connection() as con:
            return con.execute("SELECT * FROM collection_slots WHERE project_id=? AND run_id=? AND slot_id=?",
                               (actor.project_id, run.object_id, slot_id)).fetchone()

    async def reconcile(self, actor: Actor, run: Ref, collector, *, captcha_verified: bool = False) -> str:
        with self._claim(actor, run) as lease:
            if lease is None:
                return "busy"
            record, plan, row = self._next(actor, run, collector)
            if row is None:
                return record["state"]
            if row["state"] == "captured":
                return self._import(actor, run, lease, record, row, plan)
            session = row["private_session"]
            same_turn = row["failure"] in {"captcha_required", "reconciliation_turn_changed", "reconciliation_unconfirmed"}
            if row["state"] not in {"sending", "sent", "awaiting_reconciliation"} or not row["intent_at"] or not session:
                return "awaiting_reconciliation"
            if same_turn and (not captcha_verified or row["failure"] != "captcha_required"
                              or record["state"] != "running"
                              or _now() >= datetime.fromisoformat(plan["window_end"])):
                return "awaiting_reconciliation"
            if record["mode"] == "browser_live":
                # Reconciliation navigates to a private conversation, so the approval, account and
                # visible identity that wrote the intent must still be the current ones.
                digest = _approval_digest(self.permission) if self.permission is not None else None
                if not row["intent_approval_digest"] or row["intent_approval_digest"] != digest:
                    return "awaiting_reconciliation"
                if self.permission is not None and row["intent_account_identity_sha256"] is None \
                        and self.permission.account_identity_sha256 is not None:
                    return "awaiting_reconciliation"
                if row["intent_account_identity_sha256"] and self.permission is not None \
                        and row["intent_account_identity_sha256"] != self.permission.account_identity_sha256:
                    return "awaiting_reconciliation"
            slot = CollectionSlot(**plan["slots"][row["position"] - 1])
            request = AttemptRequest(f"browser-reconcile-{uuid4().hex}", slot.slot_id, "reconcile_browser", "web_read")
            try:
                ticket = self.runs.reserve(actor, run, request)
            except BudgetExceeded:
                return "budget_exhausted"
            def require_open_window(con):
                if same_turn and (self._run(con, actor, run)["state"] != "running"
                                  or _now() >= min(datetime.fromisoformat(plan["window_end"]), self.permission.valid_until)):
                    raise PermissionError("Captcha reconciliation is outside the running sampling window")

            if not self.runs.authorize_attempt(actor, ticket, on_start=require_open_window):
                return "budget_exhausted"
            started = monotonic()
            try:
                result = await collector.reconcile(slot, session, ticket.timeout, **({"same_turn": True} if same_turn else {}))
                self._capture(actor, run, lease, record, row, plan, result, datetime.fromisoformat(row["intent_at"]))
            except BrowserCollectionError as error:
                if str(error) == "captcha_required" or same_turn:
                    reason = (str(error) if str(error) in {"captcha_required", "reconciliation_turn_changed"}
                              else "reconciliation_unconfirmed")
                    self._set_slot(actor, run, lease, row, state="awaiting_reconciliation", failure=reason)
                return "awaiting_reconciliation"
            finally:
                self.runs.settle(actor, ticket, Usage(0, 0, 0, min(monotonic() - started, ticket.timeout)))
            return self._import(actor, run, lease, record, self._slot(actor, run, row["slot_id"]), plan)

    def _capture(self, actor, run, lease, record, row, plan, result, submitted):
        slot = plan["slots"][row["position"] - 1]
        observation_id = f"COL-{run.object_id}-{row['position']}"
        observed = self._slot(actor, run, row["slot_id"])
        session_key = sha256(result.session_url.encode()).hexdigest()
        if (result.status != "complete" or not result.answer.strip() or session_key != observed["session_key"]
            or result.captured_at.utcoffset() is None or result.captured_at < submitted
            or (result.screenshot is not None and not (record["mode"] == "browser_live" and self.permission
                                                       and self.permission.allow_screenshots))):
            raise BrowserCollectionError("unverified_capture")
        response = {"observation_id": observation_id, "source_type": "consumer_web" if record["mode"] == "browser_live" else "fixture",
                    "collection_method": record["mode"], "observation_status": result.status,
                    "session_fingerprint": session_key, "submitted_at": submitted.isoformat(),
                    "captured_at": result.captured_at.isoformat(), "timezone": plan["profile"]["timezone"],
                    "exact_prompt": slot["prompt"], "displayed_mode": result.mode, "visible_model": result.model,
                    "search_setting": result.search_setting, "search_activity": result.search_activity,
                    "visible_citation_state": result.citation_state,
                    "answer_markdown": result.answer, "answer_sha256_utf8": sha256(result.answer.encode()).hexdigest(),
                    "collection": {"run_id": run.object_id, "plan_digest": plan["digest"], "slot_id": row["slot_id"],
                                   "round": slot["round_no"], "position": row["position"]}}
        if record["account_alias"]:
            response["account_fingerprint"] = sha256(_json([actor.project_id, record["account_alias"]]).encode()).hexdigest()[:16]
        if result.screenshot is not None:
            response["attachments"] = [{"file": "answer.png", "media_type": "image/png",
                                        "sha256": sha256(result.screenshot).hexdigest()}]
        supplement = {"observation_id": observation_id, "evidence_revision": 1,
                      "visible_citation_state": result.citation_state, "panel_references": result.panel,
                      "inline_markers": result.inline, "observed_at": result.captured_at.isoformat()}
        if result.panel_state is not None or result.inline_state is not None:
            supplement.update(panel_state=result.panel_state, inline_state=result.inline_state)
        self._set_slot(actor, run, lease, row, state="captured", observation_id=observation_id,
                       response=_json(response).encode(), reference_bundle=_json(supplement).encode(),
                       screenshot=result.screenshot)

    def _import(self, actor, run, lease, record, row, plan) -> str:
        attachments = () if row["screenshot"] is None else (RawDocument(row["screenshot"], "image/png", "answer.png"),)
        observation = ImportRecord(row["response"], row["reference_bundle"], attachments)
        cohort = "formal" if record["mode"] == "browser_live" else "exploratory"
        self.observations.import_batch(actor, ImportBatch(row["observation_id"], Ref(**plan["question_set"]),
                                                         cohort, (observation,)))
        self._set_slot(actor, run, lease, row, state="imported", private_session=None, failure=None,
                       response=None, reference_bundle=None, screenshot=None)
        return "imported"
