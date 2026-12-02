from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.context import ContextPolicy, ContextRequest, assemble_context
from geo_insight.agent.gaps import EvidenceRequirement, EvidenceVerdict
from geo_insight.agent.graph import AgentServices, build_graph, start_state
from geo_insight.agent.plan import PlanProposal, PlanService, ResearchTask
from geo_insight.agent.run_store import RunService
from geo_insight.agent.tools import ToolCall, ToolGateway, ToolResult, ToolSpec
from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService, SamplingConditions
from geo_insight.core.store import open_store
from geo_insight.evidence.store import EvidenceStore
from geo_insight.knowledge.retrieval import EvidenceSnippet
from geo_insight.security.egress import PublicSnapshot


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


MATRIX = {"E1": (("fixed", "engineered"), ("dynamic", "engineered")),
          "E2": (("dynamic", "concat"), ("dynamic", "engineered"))}


def validate_pairs(manifest: dict, frozen: dict) -> None:
    if (frozen["manifest_sha256"] != digest(manifest) or frozen["dataset"] != manifest["dataset"]
        or frozen["experiment"] not in MATRIX):
        raise ValueError("The recorded runs do not match the frozen evaluation inputs")
    if [item["id"] for item in manifest["items"]] != [pair["item_id"] for pair in frozen["pairs"]]:
        raise ValueError("Evaluation run roster differs from the frozen input")
    controls = {key: value for key, value in manifest.items() if key != "items"}
    run_ids = set()
    for item, pair in zip(manifest["items"], frozen["pairs"]):
        arms = pair["arms"]
        if tuple((arm["workflow"], arm["context"]) for arm in arms) != MATRIX[frozen["experiment"]]:
            raise ValueError("Recorded arms do not match the experiment matrix")
        if any(arm["controls_sha256"] != digest({"controls": controls, "item": item}) for arm in arms):
            raise ValueError("Recorded arm used different experimental controls")
        for arm in arms:
            if arm["run_id"] in run_ids:
                raise ValueError("Duplicate run across experiment arms")
            run_ids.add(arm["run_id"])


def _exercise(item: dict, controls: dict, workflow: str, context: str) -> dict:
    started = perf_counter()
    with TemporaryDirectory() as directory:
        store = open_store(Path(directory) / "business.sqlite3")
        actor = store.init_project("evaluation")
        questions = [Question("Q01", Q01_PROMPT, "recommendation", "项目入口"),
                     Question("Q04", item["prompt"], "knowledge", "评测")]
        scope = QuestionService(store).freeze_questions(actor, questions, SamplingConditions("fixture", "offline", "Asia/Shanghai", 2))
        runs = RunService(store)
        plans = PlanService(runs)
        budget = controls["budget"]
        run = runs.create_run(actor, scope, BudgetPolicy(tools=budget["tool_calls"], tokens=budget["tokens"],
                                                       run_seconds=budget["seconds"], cost_limit_micros=budget["cost_micros"]))
        refs = []
        for index, doc in enumerate(item["evidence"]):
            url = f"https://evaluation.invalid/source/{index}"
            refs.append(record_public_snapshot(store, actor, PublicSnapshot(url, url, doc["text"].encode(), "text/plain", 200, ())))
        snippets = tuple(EvidenceSnippet(ref, ref, doc.get("domain", "geo"), doc["text"], 0, len(doc["text"]),
                                        "project_method", "CN", "2021-01-01", None) for ref, doc in zip(refs, item["evidence"]))
        context_packet = assemble_context(actor, ContextRequest(item["prompt"], ("legal_authority",), snippets),
                                         ContextPolicy(controls["context_bytes"], context))
        shown = {ref.object_id for ref in context_packet.selected_ids}
        evidence = EvidenceStore(store)
        available = tuple(ref for ref in refs if ref.object_id in shown)
        events = []

        def record(kind, **fields):
            events.append({"seq": len(events) + 1, "kind": kind, **fields})

        def read(name):
            def handler(*_):
                failure = name == "read_source" and item.get("fault") == "missing_primary"
                record("tool", tool=name, result="source_unavailable" if failure else "ok")
                if failure:
                    return ToolResult("failed", {}, (), "source_unavailable")
                return ToolResult("ok", {}, available, None)
            return handler

        tools = tuple(controls["tools"])
        gateway = ToolGateway([ToolSpec(name, {}, read(name)) for name in tools], plans.allowed, runs.authorize_attempt)
        requirement = EvidenceRequirement("source", tools, True)

        def propose(_state, gaps, reason):
            if not gaps:
                return PlanProposal(())
            if reason and workflow == "fixed":
                return PlanProposal(())
            if reason:
                record("replan", trigger=reason)
            order = tuple(name for name in ("read_source", "find_alternative") if name in tools)
            if reason and workflow == "dynamic":
                order = tuple(name for name in order if name == "find_alternative")
            if not order:
                return PlanProposal(())
            name = order[0]
            return PlanProposal((ResearchTask(name, "source", (), (name,), name),))

        def choose(_state, task, count):
            record("task", id=task.task_id, depends_on=list(task.depends_on))
            return ToolCall(f"eval-{count}", task.task_id, task.tools[0], {})

        def verify(_state, task, reply):
            anchors = tuple(ref.object_id for ref in reply.evidence_refs
                            if "CASE_RULE_VERIFIED" in evidence.read_raw(actor, ref).decode())
            supported = reply.status == "ok" and bool(anchors)
            record("verified", id=task.task_id, supported=supported)
            return EvidenceVerdict("source", supported, "fixture_support" if supported else "evidence_gap",
                                   anchors if supported else (), "observed")

        service = AgentServices(runs, plans, gateway, propose, choose, verify)
        final = build_graph(service, None).invoke(start_state(actor, run, scope, [requirement]))
        supported = final["stop_reason"] == "satisfied"
        record("stop", reason=final["stop_reason"])
    state = "supported" if supported else "unknown"
    return {"run_id": run.object_id, "trace": events, "claims": {"source": state}, "plan_version": final["plan_version"],
            "status": "completed" if state == item["expected"] else "partial",
            "recovery_expected": item.get("fault") == "missing_primary", "recovered": supported,
            "selected_evidence": sorted(shown), "context_bytes": context_packet.estimated_units,
            "tokens": None, "cost_micros": 0, "latency_ms": round((perf_counter() - started) * 1000)}


def run_pairs(manifest: dict, experiment: str) -> dict:
    if manifest.get("dataset") != "fixture":
        raise PermissionError("Real paired runs are blocked pending G4 and an authorized provider runtime")
    if experiment not in MATRIX or manifest.get("version") != 1 or manifest["model"].get("id") != "fixture":
        raise ValueError("Unknown experiment or fixture configuration")
    if not manifest["items"] or len({item["id"] for item in manifest["items"]}) != len(manifest["items"]):
        raise ValueError("Fixture tasks need unique identities")
    if not set(manifest["tools"]) <= {"read_source", "find_alternative"} or not manifest["tools"]:
        raise ValueError("Unexpected experiment tool")
    controls = {key: value for key, value in manifest.items() if key != "items"}
    pairs = []
    for item in manifest["items"]:
        frozen = digest({"controls": controls, "item": item})
        arms = []
        for workflow, context in MATRIX[experiment]:
            try:
                report = _exercise(item, controls, workflow, context)
            except (RuntimeError, OSError, ValueError) as exc:
                report = {"run_id": digest([frozen, workflow, context]), "status": "failed",
                          "trace": [{"seq": 1, "kind": "stop", "reason": "fixture_error"}],
                          "failure_type": type(exc).__name__}
            arms.append(dict(report, dataset="fixture", workflow=workflow, context=context, controls_sha256=frozen))
        pairs.append({"item_id": item["id"], "arms": arms})
    return {"version": 1, "dataset": "fixture", "experiment": experiment, "manifest_sha256": digest(manifest), "pairs": pairs}
