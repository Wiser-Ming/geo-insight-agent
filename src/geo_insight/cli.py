from argparse import ArgumentParser
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timezone
import json
from os import environ
from pathlib import Path
from urllib.parse import urlsplit

from geo_insight.agent.budgets import BudgetExceeded, BudgetPolicy
from geo_insight.agent.fixture_research import run_fixture_research
from geo_insight.agent.probes import DASHSCOPE_MODEL, run_model_probe, run_search_probe
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.extraction import ExtractionCandidate, ExtractionService, MentionCandidate
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.acceptance import CaseService, SamplingProtocol
from geo_insight.casework.capture import materialize_capture
from geo_insight.casework.diagnosis import DiagnosisInput, DiagnosisService
from geo_insight.casework.questions import Q01_PROMPT, Question, QuestionService, SamplingConditions
from geo_insight.casework.site_audit import SiteScope, collect_site, import_site_capture
from geo_insight.collection.commands import add_collection_cli, collection_command
from geo_insight.collection.doubao_page import BrowserCollectionError
from geo_insight.collection.profile_lock import ProfileLockError
from geo_insight.collection.skill_worker import BrowserLifecycleError
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from geo_insight.delivery.export import ExportOptions, ExportService
from geo_insight.evidence.lineage import LineageService
from geo_insight.observations.imports import ObservationService, read_import_directory
from geo_insight.security.egress import PublicReader
from geo_insight.worker.leases import claim_next, enqueue, release
from geo_insight.worker.recovery import reconcile
from geo_insight.worker.case_research import process_next_case_run


SYNTHETIC_HOSTS = frozenset({"synthetic-law.example", "www.synthetic-law.example"})
SYNTHETIC_PAGES = (
    "https://www.synthetic-law.example/",
    "https://www.synthetic-law.example/cn/Service_Details/1323",
    "https://synthetic-law.example/cn/details/1285/67af13835b0adda8",
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(prog="geo-insight")
    subcommands = parser.add_subparsers(dest="command", required=True)
    add_collection_cli(subcommands)
    init = subcommands.add_parser("init", help="initialize a local project")
    import_command = subcommands.add_parser("import", help="import local read-only observation files")
    extraction = subcommands.add_parser("extract", help="stage anchored annotations for human review")
    extraction.add_argument("--cohort", required=True, choices=("exploratory", "formal"))
    extraction.add_argument("--annotations", required=True, type=Path)
    metrics = subcommands.add_parser("metrics", help="recompute metrics from a frozen project scope")
    metrics.add_argument("--cohort", required=True, choices=("exploratory", "formal"))
    metrics.add_argument("--question-revision", type=int, default=1)
    metrics.add_argument("--mode", default="快速")
    metrics.add_argument("--protocol", type=Path)
    case = subcommands.add_parser("case", help="freeze or validate formal sampling")
    actions = case.add_subparsers(dest="action", required=True)
    freeze = actions.add_parser("freeze-sampling")
    check = actions.add_parser("check-sampling")
    packing = actions.add_parser("prepare-captures")
    audit = actions.add_parser("audit-synthetic_case", help="collect the approved public website pages for the GEO case")
    capture_site = actions.add_parser("capture-site", help="capture an approved brand website for target confirmation")
    confirm_target = actions.add_parser("confirm-target", help="confirm a brand target for one collection run")
    release_check = actions.add_parser("check-release")
    release_check.add_argument("--snapshot", required=True)
    release_check.add_argument("--scope", choices=("core", "full", "all"), default="all")
    audit.add_argument("--question-revision", type=int, required=True)
    audit.add_argument("--budget-config", type=Path)
    audit.add_argument("--capture-directory", type=Path)
    capture_site.add_argument("--name", required=True)
    capture_site.add_argument("--url", action="append", required=True)
    capture_site.add_argument("--budget-config", type=Path)
    confirm_target.add_argument("--run", required=True)
    confirm_target.add_argument("--name", required=True)
    confirm_target.add_argument("--website", required=True)
    confirm_target.add_argument("--entity-kind", choices=("firm", "brand"))
    confirm_target.add_argument("--supporting-url", action="append")
    confirm_target.add_argument("--observation", action="append")
    check.add_argument("--cohort", required=True, choices=("exploratory", "formal"))
    check.add_argument("--question-revision", type=int, required=True)
    packing.add_argument("--inbox", required=True, type=Path)
    packing.add_argument("--output", required=True, type=Path)
    for command in (freeze, check, packing):
        command.add_argument("--protocol", required=True, type=Path)
    model = subcommands.add_parser("model", help="inspect or verify a model provider")
    model_actions = model.add_subparsers(dest="action", required=True)
    probe = model_actions.add_parser("probe")
    probe.add_argument("--provider", choices=("fixture", "dashscope", "deepseek"), default="fixture")
    probe.add_argument("--question-revision", type=int, default=1)
    probe.add_argument("--verified-free-only-tokens", type=int)
    probe.add_argument("--approved-cost-micros", type=int, help="Explicitly approved DeepSeek probe budget in micro-yuan")
    probe.add_argument("--dashscope-model", default=DASHSCOPE_MODEL)
    search = subcommands.add_parser("search", help="probe the authorized public search provider")
    search_probe = search.add_subparsers(dest="action", required=True).add_parser("probe")
    search_probe.add_argument("--question-revision", type=int, default=1)
    search_probe.add_argument("--verified-free-calls", type=int)
    for command in (probe, search_probe):
        command.add_argument("--provider-no-overage", action="store_true")
        command.add_argument("--grant-id", help="One-use local label for the approved probe")
    research = subcommands.add_parser("research", help="run the bounded evidence-gap graph")
    research_actions = research.add_subparsers(dest="action", required=True)
    start = research_actions.add_parser("start")
    start.add_argument("--snapshot", required=True)
    start.add_argument("--fixture", action="store_true")
    for command in (probe, search_probe, start):
        command.add_argument("--budget-config", type=Path)
    diagnosis = subcommands.add_parser("diagnose", help="open a local industry diagnosis draft from a metric snapshot")
    diagnosis.add_argument("--snapshot", required=True)
    export = subcommands.add_parser("export", help="export a case without private originals")
    export.add_argument("--snapshot", required=True)
    export.add_argument("--output", required=True, type=Path)
    trace = subcommands.add_parser("trace", help="trace a versioned object in the local store")
    trace.add_argument("--kind", required=True)
    trace.add_argument("--id", required=True)
    trace.add_argument("--revision", type=int, default=1)
    trace.add_argument("--direction", choices=("sources", "dependents"), default="sources")
    worker = subcommands.add_parser("worker", help="reconcile one queued local run")
    worker.add_argument("--worker-id", default="local-worker")
    recover = subcommands.add_parser("recover", help="inspect a specific run's recovery state")
    recover.add_argument("--run", required=True)
    recover.add_argument("--checkpoint-cursor", type=int)
    serve = subcommands.add_parser("serve", help="start the loopback GEO workbench and local evidence worker")
    serve.add_argument("--port", type=int, default=8765)
    mcp = subcommands.add_parser("mcp", help="serve only scoped public evidence metadata over MCP stdio")
    backup = subcommands.add_parser("backup", help="create or restore an isolated private backup")
    backup_actions = backup.add_subparsers(dest="action", required=True)
    save_bundle = backup_actions.add_parser("create")
    restore = backup_actions.add_parser("restore")
    save_bundle.add_argument("--output", type=Path, required=True)
    restore.add_argument("--bundle", type=Path, required=True)
    restore.add_argument("--output", type=Path, required=True)
    evaluation = subcommands.add_parser("eval", help="run or score frozen evaluation fixtures")
    eval_actions = evaluation.add_subparsers(dest="action", required=True)
    eval_run = eval_actions.add_parser("run")
    eval_run.add_argument("--experiment", required=True, choices=("E1", "E2"))
    eval_score = eval_actions.add_parser("score")
    eval_score.add_argument("--runs", required=True, type=Path)
    for command in (eval_run, eval_score):
        command.add_argument("--manifest", required=True, type=Path)
        command.add_argument("--output", required=True, type=Path)
    for command in (init, import_command, extraction, metrics, freeze, check, packing, audit, capture_site,
                    confirm_target, probe, search_probe, start, diagnosis, export, trace, worker, recover, serve, mcp,
                    save_bundle, release_check):
        command.add_argument("--project", required=True)
        command.add_argument("--data-dir", type=Path, default=Path("data/local"))
    import_command.add_argument("--from-dir", required=True, type=Path)
    import_command.add_argument("--cohort", required=True, choices=("exploratory", "formal"))
    import_command.add_argument("--question-revision", type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "eval":
            from geo_insight.evaluation.experiments import run_pairs, validate_pairs
            from geo_insight.evaluation.metrics import evaluate

            manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
            if args.action == "run":
                payload = run_pairs(manifest, args.experiment)
            else:
                frozen = json.loads(args.runs.read_text(encoding="utf-8-sig"))
                validate_pairs(manifest, frozen)
                payload = {"dataset": frozen["dataset"], "experiment": frozen["experiment"], "arms": [
                    evaluate(frozen["dataset"], [pair["arms"][arm] for pair in frozen["pairs"]], tuple(manifest["tools"]),
                             manifest["budget"]["tool_calls"]) for arm in (0, 1)]}
            with args.output.open("x", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
            print(json.dumps({"status": "recorded", "dataset": manifest["dataset"], "output": str(args.output)}))
            return 0
        if args.command == "backup":
            from geo_insight.core.store import Store
            from geo_insight.worker.backup import create_bundle, restore_bundle

            manifest = (create_bundle(Store(args.data_dir / "business.sqlite3"), args.project, args.output,
                                      datetime.now(timezone.utc)) if args.action == "create"
                        else restore_bundle(args.bundle, args.output))
            print(json.dumps({"project": manifest["project"], "files": len(manifest["files"]),
                              "databases": list(manifest["state"]), "status": args.action + "_verified"}))
            return 0
        if args.command == "mcp":
            from geo_insight.mcp_server import make_server
            make_server(args.data_dir / "business.sqlite3", args.project).run(transport="stdio")
            return 0
        store = open_store(args.data_dir / "business.sqlite3")
        if args.command == "init":
            actor = store.init_project(args.project)
            payload = {"project_id": actor.project_id, "status": "ready"}
        elif args.command == "collect":
            payload = collection_command(store, args)
        elif args.command == "serve":
            import uvicorn
            from geo_insight.web.app import WebSettings, create_app

            if not 1 <= args.port <= 65535:
                raise ValueError("Invalid local workbench port")
            store.local_actor(args.project)
            token = environ.get("GEO_INSIGHT_WORKBENCH_TOKEN") or None
            settings = WebSettings(args.data_dir, f"http://127.0.0.1:{args.port}", args.project, token,
                                   reviewer_id=environ.get("GEO_INSIGHT_REVIEWER_ID") or None,
                                   reviewer_token=environ.get("GEO_INSIGHT_REVIEWER_TOKEN") or None)
            uvicorn.run(create_app(settings, store, run_worker=True), host="127.0.0.1", port=args.port, access_log=False,
                        proxy_headers=False,
                        timeout_graceful_shutdown=15)
            return 0
        elif args.command == "export":
            actor = store.local_actor(args.project)
            scope = Ref(actor.project_id, "metrics", args.snapshot, 1)
            bundle = ExportService(store).export_case(actor, scope, ExportOptions())
            bundle.write(args.output)
            payload = {"directory": str(args.output.resolve()), "status": bundle.payload["release_status"]}
        elif args.command == "trace":
            actor = store.local_actor(args.project)
            ref = Ref(actor.project_id, args.kind, args.id, args.revision)
            payload = asdict(LineageService(store).trace(actor, ref, args.direction))
        elif args.command == "worker":
            actor = store.local_actor(args.project)
            payload = process_next_case_run(store, actor, args.data_dir / "workbench-checkpoints.sqlite3", args.worker_id)
        elif args.command == "recover":
            actor = store.local_actor(args.project)
            enqueue(store, actor, Ref(actor.project_id, "run", args.run, 1))
            timestamp = datetime.now(timezone.utc)
            lease = claim_next(store, "local-recovery", timestamp, project_id=actor.project_id, run_id=args.run)
            payload = {"state": "idle_or_leased"}
            if lease is not None:
                try:
                    decision = reconcile(store, actor, lease.run, lease, timestamp, args.checkpoint_cursor)
                    payload = {"run": asdict(lease.run), **asdict(decision)}
                finally:
                    release(store, lease, datetime.now(timezone.utc))
        elif args.command == "diagnose":
            actor = store.local_actor(args.project)
            service = DiagnosisService(store)
            scope = Ref(actor.project_id, "metrics", args.snapshot, 1)
            draft = service.build_diagnosis(actor, DiagnosisInput(scope, (), "industry"), [])
            payload = {"status": "pending_claim_review", "diagnosis": asdict(draft)}
        elif args.command == "research":
            actor = store.local_actor(args.project)
            if not args.fixture:
                raise PermissionError("Real research needs G2 authorization; fixture runs require --fixture")
            if not args.snapshot.isdecimal():
                raise ValueError("Fixture snapshot is the frozen question-set revision number")
            ref = Ref(actor.project_id,"question_set","sampling",int(args.snapshot))
            budget = BudgetPolicy.read(args.budget_config) if args.budget_config else BudgetPolicy()
            payload = run_fixture_research(store, actor, ref, args.data_dir / "fixture-checkpoints.sqlite3", budget)
        elif args.command in {"model", "search"}:
            actor = store.local_actor(args.project)
            runs = RunService(store)
            scope = Ref(actor.project_id, "question_set", "sampling", args.question_revision)
            budget = BudgetPolicy.read(args.budget_config) if args.budget_config else BudgetPolicy()
            if args.command == "model":
                payload = run_model_probe(runs, actor, scope, budget, args.provider, args.verified_free_only_tokens,
                                          args.dashscope_model, grant_id=args.grant_id, provider_no_overage=args.provider_no_overage,
                                          approved_cost_micros=args.approved_cost_micros)
            else:
                payload = run_search_probe(runs, actor, scope, budget, args.verified_free_calls, grant_id=args.grant_id,
                                           provider_no_overage=args.provider_no_overage)
        elif args.command == "case":
            actor = store.local_actor(args.project)
            cases = CaseService(store)
            if args.action == "check-release":
                from geo_insight.casework.release import check_release

                payload = check_release(store, actor, Ref(actor.project_id, "metrics", args.snapshot, 1))
                if args.scope == "core":
                    payload.pop("full_agent")
                elif args.scope == "full":
                    payload.pop("core_business")
            elif args.action == "audit-synthetic_case":
                if actor.project_id != "geo-case":
                    raise PermissionError("The confirmed website scope belongs to project geo-case")
                scope = SiteScope(actor.project_id, "四川青禾测试律师事务所", SYNTHETIC_HOSTS, SYNTHETIC_PAGES)
                ref = Ref(actor.project_id, "question_set", "sampling", args.question_revision)
                budget = BudgetPolicy.read(args.budget_config) if args.budget_config else BudgetPolicy()
                if args.capture_directory:
                    payload = asdict(import_site_capture(store, actor, scope, args.capture_directory))
                else:
                    payload = asdict(collect_site(store, actor, ref, scope, PublicReader(), budget))
            elif args.action == "capture-site":
                hosts = frozenset(urlsplit(url).hostname or "" for url in args.url) - {""}
                if not hosts or any(not url.startswith("https://") for url in args.url):
                    raise ValueError("Site capture requires explicit https URLs")
                scope = SiteScope(actor.project_id, args.name, hosts, tuple(args.url))
                ref = Ref(actor.project_id, "question_set", "sampling", 1)
                budget = BudgetPolicy.read(args.budget_config) if args.budget_config else BudgetPolicy()
                payload = asdict(collect_site(store, actor, ref, scope, PublicReader(), budget))
            elif args.action == "confirm-target":
                target = cases.confirm_run_target(actor, args.run, args.name, args.website,
                                                  tuple(args.supporting_url or ()),
                                                  tuple(args.observation or ()),
                                                  args.entity_kind)
                payload = {"target": asdict(target)}
            elif args.action == "freeze-sampling":
                protocol = SamplingProtocol.read(args.protocol)
                payload = asdict(cases.freeze(actor, protocol))
            elif args.action == "prepare-captures":
                protocol = SamplingProtocol.read(args.protocol)
                payload = {"observation_ids": materialize_capture(protocol, args.inbox, args.output)}
            else:
                protocol = SamplingProtocol.read(args.protocol)
                ref = Ref(actor.project_id, "question_set", "sampling", args.question_revision)
                payload = asdict(cases.check_sampling(actor, ref, args.cohort, protocol))
        elif args.command == "metrics":
            actor = store.local_actor(args.project)
            scope = MetricQuery(
                Ref(actor.project_id, "question_set", "sampling", args.question_revision), args.cohort, args.mode,
            )
            protocol = SamplingProtocol.read(args.protocol) if args.protocol else None
            payload = asdict(MetricService(store).compute_metrics(actor, scope, protocol=protocol))
        elif args.command == "extract":
            actor = store.local_actor(args.project)
            allowed = {item.ref.object_id: item.ref for item in ObservationService(store).list(actor, args.cohort)}
            if args.annotations.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("Annotations exceed size limit")
            rows = json.loads(args.annotations.read_text(encoding="utf-8-sig"))
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or row.get("observation_id") not in allowed for row in rows
            ):
                raise ValueError("Annotations must reference observations in this cohort")
            service = ExtractionService(store)
            revisions = []
            for row in rows:
                candidate = ExtractionCandidate(tuple(MentionCandidate(**item) for item in row["mentions"]),
                                                row.get("coverage", "complete"))
                revisions.append(asdict(service.stage_extraction(actor, allowed[row["observation_id"]], candidate)))
            payload = {"extractions": revisions, "state": "pending_review"}
        else:
            actor = store.local_actor(args.project)
            questions = QuestionService(store)
            if args.question_revision is not None:
                question_set = Ref(actor.project_id, "question_set", "sampling", args.question_revision)
            elif args.cohort == "exploratory":
                question_set = questions.freeze_questions(
                    actor, [Question("Q01", Q01_PROMPT, "recommendation", "选择律师")],
                    SamplingConditions("豆包", "快速", "Asia/Shanghai", 2),
                )
            else:
                raise ValueError("Formal imports require a frozen --question-revision")
            batch = read_import_directory(args.from_dir, question_set, args.cohort)
            receipt = ObservationService(store).import_batch(actor, batch)
            payload = asdict(receipt)
    except (ValueError, TypeError, PermissionError, LookupError, OSError, BudgetExceeded,
            BrowserLifecycleError, ProfileLockError, BrowserCollectionError) as error:
        parser.error(str(error))
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
