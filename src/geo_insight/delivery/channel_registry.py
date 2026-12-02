"""Versioned, project-scoped channel evidence registration."""

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from urllib.parse import urlsplit

from geo_insight.casework.acceptance import CaseService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.delivery.channel_authority import ChannelAuthority
from geo_insight.delivery.channels import (
    CHANNEL_CHECKS, ChannelAssessmentInput, ChannelCheck, ChannelFee, ChannelService,
)
from geo_insight.evidence.lineage import LineageService


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class ChannelRegistrationConflict(ValueError):
    """An existing registration key or target no longer matches the request."""


def _target_scope(target: Ref) -> str:
    if target.kind != "brand_candidate" or target.revision != 1 or not target.object_id:
        raise ValueError("Channel registration requires a confirmed target reference")
    return f"brand_candidate:{target.object_id}:{target.revision}"


def _encode(request: ChannelAssessmentInput, target_scope: str | None, source: str) -> dict:
    checks = {}
    for name in CHANNEL_CHECKS:
        check = request.checks.get(name)
        checks[name] = {
            "state": check.state if check else "unknown",
            "evidence": asdict(check.evidence) if check and check.evidence else None,
            "checked_at": _iso(check.checked_at) if check else None,
            "expires_at": _iso(check.expires_at) if check else None,
            "conditions": list(check.conditions) if check else [],
        }
    fees = None
    if request.fees:
        fees = {
            "kind": request.fees.kind, "currency": request.fees.currency,
            "minimum_minor": request.fees.minimum_minor, "maximum_minor": request.fees.maximum_minor,
            "unit": request.fees.unit, "scope": request.fees.scope,
            "verification": {
                "state": request.fees.verification.state,
                "evidence": asdict(request.fees.verification.evidence) if request.fees.verification.evidence else None,
                "checked_at": _iso(request.fees.verification.checked_at),
                "expires_at": _iso(request.fees.verification.expires_at),
                "conditions": list(request.fees.verification.conditions),
            },
        }
    return {
        "channel_id": request.channel_id, "public_entry": request.public_entry,
        "publisher_entry": request.publisher_entry, "platform": request.platform,
        "submission_method": request.submission_method,
        "reference_only": request.reference_only, "process_steps": list(request.process_steps),
        "restrictions": list(request.restrictions), "checks": checks, "fees": fees,
        "target_scope": target_scope, "source": source,
    }


def _decode(payload: dict) -> ChannelAssessmentInput:
    checks = {}
    for name, item in (payload.get("checks") or {}).items():
        checks[name] = ChannelCheck(
            item["state"], Ref(**item["evidence"]) if item.get("evidence") else None,
            datetime.fromisoformat(item["checked_at"]) if item.get("checked_at") else None,
            datetime.fromisoformat(item["expires_at"]) if item.get("expires_at") else None,
            tuple(item.get("conditions", ())),
        )
    fee = None
    item = payload.get("fees")
    if item:
        verification = item["verification"]
        fee = ChannelFee(
            item["kind"], item.get("currency"), item.get("minimum_minor"), item.get("maximum_minor"),
            item.get("unit"),
            ChannelCheck(verification["state"],
                         Ref(**verification["evidence"]) if verification.get("evidence") else None,
                         datetime.fromisoformat(verification["checked_at"]) if verification.get("checked_at") else None,
                         datetime.fromisoformat(verification["expires_at"]) if verification.get("expires_at") else None,
                         tuple(verification.get("conditions", ()))),
            item.get("scope"),
        )
    return ChannelAssessmentInput(
        payload["channel_id"], payload.get("public_entry"), bool(payload.get("reference_only")),
        checks, fee, tuple(payload.get("process_steps", ())), tuple(payload.get("restrictions", ())),
        payload.get("publisher_entry"), payload.get("platform"), payload.get("submission_method"),
    )


class ChannelRegistry:
    def __init__(self, store: Store, authority: ChannelAuthority | None = None) -> None:
        self.store = store
        self.channels = ChannelService(store)
        self.lineage = LineageService(store)
        self.authority = authority or ChannelAuthority()

    def record(self, actor: Actor, request: ChannelAssessmentInput, *, target_scope: str,
               source: str = "manual", now: datetime | None = None) -> Ref:
        require_role(actor, Role.OPERATOR)
        require_project(actor, actor.project_id)
        at = now or datetime.now(timezone.utc)
        if not target_scope or len(target_scope) > 200:
            raise ValueError("Channel evidence requires a target scope")
        public_host = (urlsplit(request.public_entry).hostname or "").lower().removeprefix("www.")
        publisher = request.publisher_entry
        if publisher:
            publisher_host = (urlsplit(publisher).hostname or "").lower().removeprefix("www.")
            if publisher_host and publisher_host != public_host:
                conditions = tuple(condition for check in request.checks.values() for condition in check.conditions)
                if not any(condition.startswith("association=") for condition in conditions):
                    raise ValueError("Cross-domain publisher evidence requires an explicit association")
        self.channels.assess_channel(actor, request, at)
        payload = _encode(request, target_scope, source)
        content = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        digest = sha256(content.encode()).hexdigest()
        with self.store.transaction() as con:
            row = con.execute("SELECT revision, payload FROM channel_evidence WHERE project_id=? AND channel_id=? "
                              "ORDER BY revision DESC LIMIT 1", (actor.project_id, request.channel_id)).fetchone()
            if row and row["payload"] == content:
                return Ref(actor.project_id, "channel", request.channel_id, row["revision"])
            revision = (row["revision"] + 1) if row else 1
            con.execute("INSERT INTO channel_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (actor.project_id, request.channel_id, revision, content, target_scope,
                         at.isoformat(), actor.actor_id, source))
            ref = Ref(actor.project_id, "channel", request.channel_id, revision)
            for check in request.checks.values():
                if check.evidence:
                    self.lineage.add_edge(con, actor, ref, check.evidence, "supported_by")
            if request.fees and request.fees.verification.evidence:
                self.lineage.add_edge(con, actor, ref, request.fees.verification.evidence, "supported_by")
        return ref

    def read(self, actor: Actor, ref: Ref) -> tuple[ChannelAssessmentInput, dict]:
        require_project(actor, ref.project_id)
        if ref.kind != "channel" or ref.revision < 1:
            raise LookupError("Expected channel evidence reference")
        with self.store.connection() as con:
            row = con.execute("SELECT payload FROM channel_evidence WHERE project_id=? AND channel_id=? AND revision=?",
                              (actor.project_id, ref.object_id, ref.revision)).fetchone()
        if row is None:
            raise LookupError("Channel evidence version is unavailable")
        payload = json.loads(row["payload"])
        return _decode(payload), payload

    def record_for_target(self, actor: Actor, request: ChannelAssessmentInput, *, target: Ref, snapshot: Ref,
                          channel_kind: str, issuer_proof: dict | None = None,
                          request_key: str | None = None, now: datetime | None = None) -> Ref:
        require_role(actor, Role.OPERATOR)
        require_project(actor, target.project_id)
        require_project(actor, snapshot.project_id)
        scope = _target_scope(target)
        at = now or datetime.now(timezone.utc)
        if (at.utcoffset() is None or request.reference_only
                or channel_kind not in {"own_channel", "third_party"}
                or (channel_kind == "own_channel") != (request.channel_id == "official-website")
                or (request_key is not None and (not request_key.strip() or len(request_key) > 128))):
            raise ValueError("Invalid channel registration")
        evidence = [check.evidence for check in request.checks.values() if check.evidence]
        if request.fees and request.fees.verification.evidence:
            evidence.append(request.fees.verification.evidence)
        for ref in evidence:
            require_project(actor, ref.project_id)
        if set(request.checks) - set(CHANNEL_CHECKS):
            raise ValueError("Invalid channel check")
        cases = CaseService(self.store)
        selected = cases.current_delivery_target(actor, snapshot)
        if not selected or selected[0] != target.object_id:
            raise ChannelRegistrationConflict("Channel target must match the current research snapshot")
        proof = issuer_proof or {}
        request_data = _encode(request, scope, "operator")
        request_data.update(target_ref=asdict(target), snapshot=asdict(snapshot), channel_kind=channel_kind, issuer_proof=proof)
        digest = sha256(json.dumps(request_data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        checked, sources, parents = self.authority.attest(self.store, actor, request, target, selected[1], proof, at)
        self.channels.assess_channel(actor, checked, at, verified_path="publish_path" in sources)
        payload = {**request_data, **_encode(checked, scope, "operator"), "verified_sources": sources}
        content = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        key = actor.project_id, request.channel_id, scope
        with self.store.transaction() as con:
            selected = cases.current_delivery_target(actor, snapshot, con=con)
            binding = con.execute(
                """SELECT cr.result FROM collection_research cr JOIN metric_snapshots m
                   ON m.project_id=cr.project_id AND m.metric_id=cr.metric_id
                   WHERE cr.project_id=? AND cr.metric_id=?
                   AND cr.run_id=json_extract(m.payload, '$.scope.collection_run_id')""",
                (actor.project_id, snapshot.object_id),
            ).fetchone()
            if (not selected or selected[0] != target.object_id or not binding or not binding["result"]
                    or json.loads(binding["result"]).get("snapshot") != asdict(snapshot)):
                raise ChannelRegistrationConflict("Channel target must match the current research snapshot")
            if request_key:
                prior = con.execute(
                    """SELECT digest, revision FROM channel_registration_requests WHERE project_id=?
                       AND channel_id=? AND target_scope=? AND request_key=?""", (*key, request_key),
                ).fetchone()
                if prior:
                    if prior["digest"] != digest:
                        raise ChannelRegistrationConflict("Registration key conflicts with the original request")
                    return Ref(actor.project_id, "channel", request.channel_id, prior["revision"])
            row = con.execute(
                """SELECT revision,payload FROM channel_evidence WHERE project_id=? AND channel_id=?
                   AND target_scope=? AND json_type(payload,'$.target_ref')='object' ORDER BY revision DESC LIMIT 1""",
                key,
            ).fetchone()
            if row and row["payload"] == content:
                revision = row["revision"]
            else:
                revision = con.execute(
                    "SELECT COALESCE(MAX(revision),0)+1 FROM channel_evidence WHERE project_id=? AND channel_id=?",
                    key[:2],
                ).fetchone()[0]
                con.execute("INSERT INTO channel_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (*key[:2], revision, content, scope, at.isoformat(), actor.actor_id, "operator"))
                ref = Ref(actor.project_id, "channel", request.channel_id, revision)
                self.lineage.add_edge(con, actor, ref, target, "derived_from")
                self.lineage.add_edge(con, actor, ref, snapshot, "derived_from")
                for parent in set((*evidence, *parents)):
                    self.lineage.add_edge(con, actor, ref, parent, "supported_by")
            if request_key:
                con.execute("INSERT INTO channel_registration_requests VALUES (?, ?, ?, ?, ?, ?)",
                            (*key, request_key, digest, revision))
        return Ref(actor.project_id, "channel", request.channel_id, revision)

    def latest_for_target(self, actor: Actor, channel_id: str, target: Ref) -> tuple[Ref, ChannelAssessmentInput, dict] | None:
        require_project(actor, target.project_id)
        with self.store.connection() as con:
            row = con.execute(
                """SELECT revision,payload FROM channel_evidence WHERE project_id=? AND channel_id=?
                   AND target_scope=? AND json_type(payload,'$.target_ref')='object' ORDER BY revision DESC LIMIT 1""",
                (actor.project_id, channel_id, _target_scope(target)),
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        return Ref(actor.project_id, "channel", channel_id, row["revision"]), _decode(payload), payload

    def for_target(self, actor: Actor, target: Ref, *, con=None) -> list[tuple[Ref, ChannelAssessmentInput, dict]]:
        require_project(actor, target.project_id)
        if con is None:
            with self.store.connection() as connection:
                return self.for_target(actor, target, con=connection)
        rows = con.execute(
            """SELECT channel_id,revision,payload FROM (
                 SELECT channel_id,revision,payload,
                 ROW_NUMBER() OVER (PARTITION BY channel_id ORDER BY revision DESC) AS position
                 FROM channel_evidence WHERE project_id=? AND target_scope=?
                 AND json_type(payload,'$.target_ref')='object')
               WHERE position=1 ORDER BY channel_id""",
            (actor.project_id, _target_scope(target)),
        )
        result = []
        for row in rows:
            payload = json.loads(row["payload"])
            result.append((Ref(actor.project_id, "channel", row["channel_id"], row["revision"]), _decode(payload), payload))
        return result

    def latest(self, actor: Actor, channel_id: str) -> tuple[Ref, ChannelAssessmentInput, dict] | None:
        with self.store.connection() as con:
            row = con.execute("SELECT revision, payload FROM channel_evidence WHERE project_id=? AND channel_id=? "
                              "ORDER BY revision DESC LIMIT 1", (actor.project_id, channel_id)).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload"])
        return Ref(actor.project_id, "channel", channel_id, row["revision"]), _decode(payload), payload

    def history(self, actor: Actor, channel_id: str) -> list[Ref]:
        with self.store.connection() as con:
            rows = con.execute("SELECT revision FROM channel_evidence WHERE project_id=? AND channel_id=? "
                               "ORDER BY revision", (actor.project_id, channel_id)).fetchall()
        return [Ref(actor.project_id, "channel", channel_id, row["revision"]) for row in rows]
