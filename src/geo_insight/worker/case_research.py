from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from os import environ
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from geo_insight.agent.context import ContextPolicy, ContextRequest, assemble_context
from geo_insight.agent.decision import ModelDecisionEngine
from geo_insight.agent.gaps import EvidenceRequirement, EvidenceVerdict
from geo_insight.agent.graph import AgentServices, build_graph, start_state
from geo_insight.agent.live import LiveSession, ResearchSummary
from geo_insight.agent.models import ToolExchange, ToolOption
from geo_insight.agent.plan import PlanProposal, PlanRevision, PlanService, ResearchTask
from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.agent.run_store import RunService
from geo_insight.agent.skills import SkillRegistry
from geo_insight.agent.tools import ToolCall, ToolGateway, ToolResult, ToolSpec
from geo_insight.analytics.metrics import MetricService, _url_key
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.delivery.channels import ChannelAssessmentInput
from geo_insight.evidence.lineage import LineageService
from geo_insight.evidence.store import EvidenceStore
from geo_insight.knowledge.retrieval import EvidenceQuery, KnowledgeIndex
from geo_insight.security.egress import PublicReader, ReadDenied
from geo_insight.security.redaction import is_public_reference_target, public_reference_url
from geo_insight.worker.checkpoints import open_checkpointer
from geo_insight.worker.leases import claim_next, leased_store, release
from geo_insight.worker.recovery import acknowledge_effects, reconcile, record_effect


def run_local_research(store: Store, actor: Actor, run: Ref, snapshot: Ref, topic: str, checkpoint_path: Path,
                       supplements: tuple[Ref, ...] = (), *, checkpoint_guard=None, checkpoint_scope: str | None = None,
                       prior_plan: PlanRevision | None = None, live_model: LiveSession | None = None,
                       retry_model: bool = False) -> dict:
    metrics = MetricService(store).read_snapshot(actor, snapshot)
    collection_scope = bool(metrics["scope"].get("collection_run_id"))
    if RunService(store).research_snapshot(actor, run) != snapshot:
        raise ValueError("Research scope is not frozen to this run")
    lineage = LineageService(store)
    runs = RunService(store)
    plans = PlanService(runs)
    related = lineage.trace(actor, snapshot, "dependents").refs
    diagnoses = tuple(ref for ref in related if ref.kind == "diagnosis")
    approved = {"supplement-" + sha256(json.dumps(asdict(ref), sort_keys=True).encode()).hexdigest()[:20]: ref
                for ref in supplements}
    knowledge_gap = ("legal_authority" if any(word in topic for word in ("法律", "法条", "司法解释", "合规"))
                     else "channel_access" if any(word in topic for word in ("信源", "渠道", "发布")) else None)

    host_scope = frozenset(item.strip().lower() for item in environ.get("GEO_PUBLIC_READ_HOSTS", "").split(",") if item.strip())
    eligible = [url for raw in metrics.get("pages", {})
                if is_public_reference_target(raw) and (url := public_reference_url(raw))
                and urlsplit(url).hostname in host_scope][:15]
    source_urls = {f"source-{index}": url for index, url in enumerate(eligible, start=1)}

    def fetch_observations(*_):
        members = metrics["denominator_members"] + metrics["knowledge_members"]
        return (ToolResult("ok", {"members": len(members), "recommendation": len(metrics["denominator_members"]),
                                  "knowledge": len(metrics["knowledge_members"])}, (snapshot,), None) if members
                else ToolResult("failed", {}, (), "no_qualified_observations"))

    def fetch_capture(*_):
        possible = {ref for item in diagnoses for ref in lineage.trace(actor, item, "sources").refs
                    if ref.kind == "raw_evidence"}
        with store.connection() as con:
            registered = con.execute("SELECT raw_digest, requested_url, final_url FROM public_source_reads WHERE project_id=?",
                                     (actor.project_id,)).fetchall()
        if collection_scope and metrics["scope"]["source_type"] == "consumer_web":
            cited = {key for page in metrics["pages"] if (key := _url_key(page))}
            possible.update(Ref(actor.project_id, "raw_evidence", row["raw_digest"], 1) for row in registered
                            if cited.intersection(_url_key(row[key]) for key in ("requested_url", "final_url")))
        raw_digests = {row["raw_digest"] for row in registered}
        matched = []
        evidence = EvidenceStore(store)
        for item in sorted(possible, key=lambda item: item.object_id):
            if item.object_id in raw_digests:
                try:
                    if evidence.read_raw(actor, item).strip():
                        matched.append(item)
                except (ValueError, OSError):
                    continue
        hits = tuple(matched)
        return (ToolResult("ok", {"captures": len(hits)}, hits, None) if hits
                else ToolResult("failed", {}, (), "no_linked_official_capture"))

    def fetch_gaps(*_):
        return ToolResult("failed", {"related_diagnoses": len(diagnoses)}, (), "requires_new_evidence")

    def fetch_approved_page(_actor, params, timeout):
        url = source_urls.get(params["source"])
        if url is None:
            return ToolResult("blocked", {}, (), "source_not_approved")
        try:
            page = PublicReader().fetch(url, set(host_scope), timeout)
        except (ReadDenied, OSError):
            return ToolResult("failed", {}, (), "source_unavailable")
        ref = record_public_snapshot(store, actor, page, captured_at=datetime.now(timezone.utc))
        return ToolResult("ok", {"source": params["source"]}, (ref,), None)

    def fetch_supplement(actor, params, _timeout):
        ref = approved.get(params["requirement"])
        if ref is None:
            return ToolResult("blocked", {}, (), "unapproved_supplement")
        lineage.trace(actor, ref, "sources")
        return ToolResult("ok", {"version": ref.revision}, (ref,), None)

    def fetch_knowledge(actor, _params, _timeout):
        current_date = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        found = KnowledgeIndex(store).retrieve(actor, EvidenceQuery(knowledge_gap, topic, "CN", current_date))
        packet = assemble_context(actor, ContextRequest(topic, (knowledge_gap,), found.snippets),
                                  ContextPolicy(3200, "engineered"))
        return ToolResult("ok" if packet.selected_ids else "failed",
                          {"kind": "retrieval_candidates", "version": packet.version, "estimated_units": packet.estimated_units,
                           "selected": len(packet.selected_ids), "omitted": len(packet.omitted_ids)},
                          packet.selected_ids, None if packet.selected_ids else "knowledge_gap_remaining")

    def check_channels(actor, _params, _timeout):
        registry = SkillRegistry(store)
        allowed = ("assess_channel",)
        skill = registry.select_skill("channel_access", allowed)
        outcome = registry.run_skill(actor, skill, ChannelAssessmentInput(
            "synthetic_case-articles", "https://www.synthetic-law.example/cn/News/1289", False, {}, None), allowed_tools=allowed, run=run)
        return ToolResult("ok", {"kind": "channel_admission", "state": outcome.result.state,
                                 "missing": outcome.result.missing_checks}, (), None)

    handles = [ToolSpec("read_metrics", {}, fetch_observations), ToolSpec("read_public_capture", {}, fetch_capture),
               ToolSpec("check_documented_gaps", {}, fetch_gaps),
               ToolSpec("read_supplement", {"requirement": str}, fetch_supplement), ToolSpec("retrieve_knowledge", {}, fetch_knowledge),
               ToolSpec("assess_channel", {}, check_channels)]
    channel_tool = not collection_scope and actor.project_id == "geo-case" and knowledge_gap == "channel_access"
    primary = ("assess_channel" if channel_tool else "retrieve_knowledge" if knowledge_gap else "read_public_capture"
               if any(word in topic for word in ("官网", "网页", "站点")) else "read_metrics")
    requirement = EvidenceRequirement("current_case_sources", (primary, "check_documented_gaps"), True)
    if collection_scope:
        requirement = EvidenceRequirement("current_case_sources", ("read_metrics", "check_documented_gaps"), True)
    extras = [EvidenceRequirement(key, ("read_supplement",), True) for key in approved]
    if collection_scope:
        extras.append(EvidenceRequirement("source_page_evidence", ("read_public_capture", "check_documented_gaps"), True))
    if live_model and source_urls:
        handles.append(ToolSpec("read_approved_page", {"source": str}, fetch_approved_page))
        extras = [item for item in extras if item.requirement_id != "source_page_evidence"]
        extras.append(EvidenceRequirement("source_page_evidence",
                                          ("read_public_capture", "read_approved_page", "check_documented_gaps"), True))

    def propose(state, gaps, error):
        if not gaps:
            return PlanProposal(())
        tasks = []
        for gap in gaps:
            if gap in approved:
                tasks.append(ResearchTask(gap, gap, (), ("read_supplement",), gap))
            else:
                if collection_scope:
                    first_tool = "read_public_capture" if gap == "source_page_evidence" else "read_metrics"
                    failed = any(item["requirement_id"] == gap and not item["supported"] for item in state["verdicts"])
                else:
                    first_tool = primary
                    failed = error and error != "evidence_supplemented"
                tool = "check_documented_gaps" if failed else first_tool
                key = f"{gap}:{tool}" if collection_scope else tool
                signature = snapshot.object_id + ":" + tool
                tasks.append(ResearchTask(key, gap, (), (tool,), signature))
        return PlanProposal(tuple(tasks))

    def choose(state, task, index):
        params = {"requirement": task.requirement_id} if task.requirement_id in approved else {}
        action = f"local-evidence-{index}" if checkpoint_scope is None else f"local-evidence-{checkpoint_scope[:12]}-{index}"
        return ToolCall(action, task.task_id, task.tools[0], params)

    def verify(state, task, response):
        unresolved = {"retrieve_knowledge": "semantic_support_unverified", "assess_channel": "channel_access_unverified"}
        tool = task.tools[0]
        verdict = response.status == "ok" and tool not in unresolved
        reason = response.error_code or unresolved.get(tool, "local_source_observed")
        return EvidenceVerdict(task.requirement_id, verdict, reason,
                               tuple(item.object_id for item in response.evidence_refs), "observed")

    history = []
    native_calls = []
    scope = f"{snapshot.object_id[:12]}-"
    call_model = None
    if live_model:
        options = (
            ToolOption("read_metrics", {}, "Read the measured counts from this run."),
            ToolOption("read_public_capture", {}, "Look up archived public pages linked by this run."),
            ToolOption("check_documented_gaps", {}, "Record gaps that remaining evidence cannot resolve."),
            ToolOption("read_approved_page", {"source": str}, "Read one permitted observed page. Choices: "
                       + json.dumps(source_urls, ensure_ascii=False)),
        )
        engine = ModelDecisionEngine(live_model.model, live_model.model_id, options)
        call_model = engine.propose

        def choose_with_model(state, task, index):
            return engine.choose(state, task, index, history=tuple(history[-2:]),
                                 selected=native_calls.append, scope=scope)

        def verify_with_model_history(state, task, response):
            if native_calls and native_calls[-1].call_id:
                history.append(ToolExchange(native_calls[-1], json.dumps(
                    {"status": response.status, "error": response.error_code, "summary": response.data,
                     "evidence_ids": [ref.object_id for ref in response.evidence_refs]}, ensure_ascii=False)))
            return verify(state, task, response)

    services = AgentServices(runs, plans, ToolGateway(handles, plans.allowed, runs.authorize_attempt),
                             call_model or propose, choose_with_model if live_model else choose,
                             verify_with_model_history if live_model else verify,
                             lambda name: "web_read" if name == "read_approved_page" else "tool")
    thread_id = run.object_id if checkpoint_scope is None else f"{run.object_id}:{checkpoint_scope}"
    config = {"configurable": {"thread_id": thread_id}}
    same_scope = prior_plan is not None and prior_plan.scope == snapshot.object_id
    with open_checkpointer(checkpoint_path, mutation_guard=checkpoint_guard) as saver:
        graph = build_graph(services, saver)
        existing = graph.get_state(config)
        recorded = (existing.values or {}).get("input_snapshot") or {}
        if recorded and recorded.get("object_id") != snapshot.object_id:
            raise ValueError("Research checkpoint belongs to another input snapshot")
        previous_ids = {item["requirement_id"] for item in existing.values.get("requirements", [])}
        new_requirements = [item for item in extras if item.requirement_id not in previous_ids]
        if existing.values and new_requirements:
            updates = {"requirements": existing.values["requirements"] + [asdict(item) for item in new_requirements],
                       "stop_reason": None, "last_error": "evidence_supplemented"}
            if existing.values.get("plan") and not existing.values.get("task_id"):
                updates["task_id"] = existing.values["plan"]["tasks"][0]["task_id"]
            graph.update_state(config, updates, as_node="execute")
            final = graph.invoke(None, config)
        elif (retry_model and live_model and existing.values.get("plan")
              and existing.values.get("stop_reason") in {"model_unavailable", "no_progress", "invalid_tool_selection"}):
            with store.connection() as con:
                prior_attempts = con.execute("""SELECT action_id FROM run_attempts WHERE project_id=? AND run_id=?
                    AND action_id LIKE ?""", (actor.project_id, run.object_id, f"selector-{scope}%")).fetchall()
            attempt_no = max((int(row["action_id"].rsplit("-", 1)[-1]) for row in prior_attempts), default=0)
            graph.update_state(config, {"stop_reason": None, "last_error": None,
                                        "attempt_no": max(attempt_no, existing.values.get("attempt_no", 0))},
                               as_node="execute")
            final = graph.invoke(None, config)
        elif existing.values.get("stop_reason"):
            final = existing.values
        else:
            initial = (None if existing.values else
                       start_state(actor, run, snapshot, [requirement, *new_requirements],
                                   plan=prior_plan if same_scope else None,
                                   prior_plan=None if same_scope else prior_plan))
            final = graph.invoke(initial, config)
    with store.connection() as con:
        if live_model:
            rows = con.execute(
                """SELECT payload FROM run_attempts WHERE project_id=? AND run_id=? AND kind IN ('tool','web_read')
                   AND action_id LIKE ? AND state IN ('settled', 'overrun') ORDER BY rowid""",
                (actor.project_id, run.object_id, f"research-{scope}%")).fetchall()
        elif checkpoint_scope is None:
            rows = con.execute(
                "SELECT payload FROM run_attempts WHERE project_id=? AND run_id=? AND kind='tool' ORDER BY rowid",
                (actor.project_id, run.object_id)).fetchall()
        else:
            rows = con.execute(
                """SELECT payload FROM run_attempts WHERE project_id=? AND run_id=? AND kind='tool'
                   AND action_id LIKE ? ORDER BY rowid""",
                (actor.project_id, run.object_id, f"local-evidence-{checkpoint_scope[:12]}-%")).fetchall()
        selected = [json.loads(row["payload"])["operation"] for row in rows]
    result = {"run_id": run.object_id, "mode": "deepseek_live" if live_model else "local_case_evidence",
            "stop_reason": final["stop_reason"],
            "plan_version": final["plan_version"], "gaps": final.get("gaps", []), "selected_tools": selected,
            "snapshot": asdict(snapshot), "checkpoint_scope": checkpoint_scope}
    if live_model:
        evidence_ids = frozenset([snapshot.object_id, *final.get("accepted_evidence_ids", ())])
        packet = {"goal": live_model.seed, "recommendation_n": len(metrics["denominator_members"]),
                  "knowledge_n": len(metrics["knowledge_members"]), "evidence_ids": sorted(evidence_ids),
                  "research_stop": result["stop_reason"], "gaps": result["gaps"], "tools": selected}
        packet_json = json.dumps(packet, ensure_ascii=False, sort_keys=True)
        summary_key = sha256(packet_json.encode()).hexdigest()[:12]
        report = live_model.structured(
            f"research-summary-{scope}{summary_key}", "根据实际样本和工具回执完成本轮研究结论。"
            "区分观察事实、推断与证据缺口，仅可使用输入证据 ID，不宣称未核验结论。\n"
            + packet_json, ResearchSummary, output_tokens=600, evidence_ids=evidence_ids)
        result.update(model=live_model.model_id, summary=report.model_dump())
    return result


def process_next_case_run(store: Store, actor: Actor, checkpoint_path: Path, worker_id: str = "local-worker") -> dict:
    now = datetime.now(timezone.utc)
    lease = claim_next(store, worker_id, now, project_id=actor.project_id)
    if lease is None:
        return {"status": "idle_or_leased"}
    outcome = "queued"
    try:
        decision = reconcile(store, actor, lease.run, lease, now)
        if decision.state != "resume":
            outcome = "blocked"
            return {"run_id": lease.run.object_id, **asdict(decision)}
        runs = RunService(store)
        snapshot = runs.input_snapshot(actor, lease.run)
        if snapshot.kind != "metrics":
            outcome = "blocked"
            return {"run_id": lease.run.object_id, "status": "requires_recovery", "reason": "legacy_question_set_scope"}
        with store.connection() as con:
            matching = con.execute("""SELECT intent_id, payload FROM research_intents
                WHERE project_id=? AND result IS NOT NULL AND json_extract(result, '$.run_id')=?
                ORDER BY created_at""", (actor.project_id, lease.run.object_id)).fetchall()
        if not matching:
            outcome = "blocked"
            return {"run_id": lease.run.object_id, "status": "requires_recovery", "reason": "confirmed_intent_missing"}
        topic = json.loads(matching[0]["payload"])["question"]
        supplements = tuple(dict.fromkeys(Ref(**item) for row in matching for item in json.loads(row["payload"])["evidence"]))
        fenced = leased_store(store, lease)
        result = run_local_research(fenced, actor, lease.run, snapshot, topic, checkpoint_path, supplements,
                                    checkpoint_guard=fenced.transaction)
        now = datetime.now(timezone.utc)
        cursor = record_effect(store, actor, lease, "research-" + matching[-1]["intent_id"], result, now)
        acknowledge_effects(store, actor, lease, cursor, now)
        outcome = "done"
        return result
    finally:
        release(store, lease, datetime.now(timezone.utc), state=outcome)
