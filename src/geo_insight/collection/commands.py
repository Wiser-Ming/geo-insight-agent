import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from os import environ
from pathlib import Path
import time

from playwright.async_api import Error as PlaywrightError

from geo_insight.agent.budgets import BudgetPolicy
from geo_insight.agent.supervisor import continue_browser_research, run_browser_research
from geo_insight.collection.browser import BrowserManager
from geo_insight.collection.capability import BrowserPermission
from geo_insight.collection.doubao_page import PageSelectors
from geo_insight.collection.planning import SamplingProfile
from geo_insight.collection.scheduler import CollectionService
from geo_insight.collection.profile_lock import ProfileLock, ProfileLockError
from geo_insight.collection.skill_worker import BrowserLifecycleError, DoubaoSkillWorker
from geo_insight.core.access import Ref
from geo_insight.delivery.report_revisions import DeliveryRevisionService, freeze_run_bundle, write_run_bundle


def add_collection_cli(subcommands) -> None:
    parser = subcommands.add_parser("collect", help="run browser sampling from a seed")
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start")
    start.add_argument("--seed", required=True)
    start.add_argument("--questions", type=int, default=5)
    start.add_argument("--rounds", type=int, default=2)
    start.add_argument("--window-minutes", type=int, default=30)
    start.add_argument("--mode", default="unknown")
    start.add_argument("--budget-config", type=Path)
    for name in ("prepare", "login", "preflight", "status", "verify", "deliver", "export", "renew-approval",
                 "resume", "reconcile", "retry-failed", "pause", "cancel"):
        command = actions.add_parser(name)
        if name == "renew-approval":
            command.add_argument("--expected-digest", help="expected current approval digest for CAS renewal")
        if name == "prepare":
            command.add_argument("--account-alias", required=True)
            command.add_argument("--account-selector", help="optional locator for the account label visible after login")
            command.add_argument("--wait-seconds", type=int, default=0,
                                 help="wait for manual login instead of reading Enter, then dump page state")
            command.add_argument("--dump-html", action="store_true",
                                 help="write the opened page HTML to the private data directory for selector review")
        elif name == "export":
            command.add_argument("--run", required=True)
            command.add_argument("--output", required=True, type=Path)
            command.add_argument("--revision", type=int)
        elif name not in {"login", "preflight"}:
            command.add_argument("--run", required=True)
    for command in actions.choices.values():
        command.add_argument("--project", required=True)
        command.add_argument("--data-dir", type=Path, default=Path("data/local"))
        config = command.add_mutually_exclusive_group()
        config.add_argument("--browser-config", type=Path)
        config.add_argument("--fixture-page", type=Path)


def read_browser_settings(path: Path | None):
    if path is None:
        return None, None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    approval = dict(data["permission"])
    for key in ("valid_from", "valid_until"):
        approval[key] = datetime.fromisoformat(approval[key])
    return BrowserPermission(**approval), PageSelectors(**data["selectors"])


def collection_command(store, args) -> dict:
    actor = store.local_actor(args.project)
    config = environ.get("GEO_COLLECTION_BROWSER_CONFIG")
    config = args.browser_config or (Path(config) if config and not args.fixture_page else None)
    if args.action == "prepare":
        if args.fixture_page or args.browser_config:
            raise ValueError("Prepare opens the dedicated consumer browser for manual setup")
        try:
            return asyncio.run(prepare_account(store.path.parent, actor.project_id, args.account_alias,
                                               args.account_selector, args.wait_seconds, args.dump_html))
        except PlaywrightError:
            return {"browser_state": "setup_browser_unavailable"}
    permission, selectors = read_browser_settings(config)
    service = CollectionService(store, permission)
    mode = "fixture" if args.fixture_page else "browser_live"
    if args.action in {"login", "preflight"}:
        if mode != "browser_live":
            raise ValueError("Use the fixture start command for the local test page")

        def session_state():
            worker = DoubaoSkillWorker()
            manager = BrowserManager(store.path.parent, actor.project_id)
            profile = manager.account_profile(permission.account_alias) if permission else None
            lock = ProfileLock(profile or (store.path.parent / "doubao-skill"))
            try:
                lock.acquire()
            except ProfileLockError:
                return {"browser_state": "profile_busy"}
            try:
                worker.launch(data_dir=(store.path.parent / "doubao-skill").resolve(),
                              profile_dir=profile, headless=False)
                if args.action == "login":
                    input("Log in normally in the dedicated browser, then press Enter. ")
                state = {"browser_state": "ready" if worker.is_logged_in() else "login_required"}
                if worker.detect_captcha():
                    state["browser_state"] = "captcha_required"
                if args.action == "preflight":
                    state["selectors"] = _skill_probe(worker)
                return state
            finally:
                try:
                    worker.close()
                except BrowserLifecycleError:
                    raise
                lock.release()

        try:
            return asyncio.run(asyncio.to_thread(session_state))
        except PlaywrightError:
            return {"browser_state": "browser_unavailable"}
    if args.action == "start":
        if not 1 <= args.window_minutes <= 240:
            raise ValueError("Sampling window must be between one and 240 minutes")
        profile = SamplingProfile(mode=args.mode, question_count=args.questions, repetitions=args.rounds)
        budget = BudgetPolicy.read(args.budget_config) if args.budget_config else BudgetPolicy(
            tasks=30, tools=40, web_seconds=100, task_seconds=105, external_seconds=100,
            run_seconds=1200, cost_limit_micros=0)
        now = datetime.now(timezone.utc)
        return asyncio.run(run_browser_research(store, actor, seed=args.seed, profile=profile, start=now,
                                                end=now + timedelta(minutes=args.window_minutes), budget=budget,
                                                mode=mode, permission=permission,
                                                fixture=args.fixture_page, selectors=selectors))
    run = Ref(actor.project_id, "run", args.run, 1)
    if args.action == "verify":
        return service.verify_collection(actor, run)
    if args.action == "renew-approval":
        if permission is None:
            raise ValueError("Renewal requires a browser approval configuration")
        service.renew_approval(actor, run, permission, expected_digest=args.expected_digest)
        return service.status(actor, run)
    if args.action == "deliver":
        return DeliveryRevisionService(store).refresh(actor, run)
    if args.action == "export":
        row, files = DeliveryRevisionService(store).export_files(actor, run, args.revision)
        return {"run_id": run.object_id, "revision": row.revision, "state": row.payload["state"],
                "files": write_run_bundle(files, args.output)}
    if args.action in {"status", "pause", "cancel"}:
        if args.action != "status":
            service.control(actor, run, args.action)
        return service.status(actor, run)
    if args.action == "resume":
        service.control(actor, run, "resume")
    if args.action == "retry-failed":
        outcome = service.retry_failed(actor, run)
        if outcome["state"] == "blocked":
            raise ValueError(f"failed-slot recovery blocked: {outcome['reason']}")
    return asyncio.run(continue_browser_research(store, actor, run, permission=permission,
                                                 fixture=args.fixture_page, reconcile=args.action == "reconcile",
                                                 selectors=selectors))


def export_run_bundle(store, actor, detail: dict, output: Path, run_id: str) -> dict:
    """Write a bundle for callers holding a standalone delivery result."""
    delivery = detail.get("delivery")
    if not delivery or not delivery.get("report"):
        raise ValueError("Run has no delivery report to export")
    manifest = write_run_bundle(freeze_run_bundle(store, actor, delivery), output)
    return {"run_id": run_id, "state": delivery.get("state"), "files": manifest}


async def prepare_account(data_dir: Path, project_id: str, alias: str, locator: str | None,
                          wait_seconds: int = 0, dump_html: bool = False) -> dict:
    manager = BrowserManager(data_dir, project_id)
    profile = manager.account_profile(alias)

    def run() -> dict:
        worker = DoubaoSkillWorker()
        lock = ProfileLock(profile)
        try:
            lock.acquire()
        except ProfileLockError:
            return {"browser_state": "profile_busy"}
        try:
            worker.launch(data_dir=(data_dir / "doubao-skill").resolve(), profile_dir=profile, headless=False)
            if wait_seconds > 0:
                time.sleep(min(wait_seconds, 900))
            else:
                input("Log in normally in the dedicated browser, then press Enter. ")
            state = {"browser_state": "ready" if worker.is_logged_in() else "login_required"}
            if worker.detect_captcha():
                state["browser_state"] = "captcha_required"
            state.update(_skill_probe(worker))
            if dump_html:
                target = data_dir.resolve() / "doubao-live-snapshot.html"
                target.write_text(worker.page_content(), encoding="utf-8")
            if locator:
                label = worker.visible_text(locator)
                if not label:
                    state["browser_state"] = "account_label_unverified"
                else:
                    state["account_identity_sha256"] = sha256(label.encode()).hexdigest()
                    state["browser_state"] = "account_label_bound"
            return state
        finally:
            try:
                worker.close()
            except BrowserLifecycleError:
                raise
            lock.release()

    return await asyncio.to_thread(run)


_SKILL_PROBE_JS = """() => {
  const selectors = {
    editor: '[data-testid="chat_input_input"] [contenteditable="true"]',
    send: '[data-testid="chat_input_send_button"]',
    new_conversation: '[data-testid="create_conversation_button"]',
    messages: '[data-testid="message-list"]',
    answer: '[data-testid="message_text_content"]',
    references: '[data-testid*="reference"]',
    captcha: '[data-testid*="captcha"]'
  };
  const visible = (node) => !!(node.offsetWidth || node.offsetHeight || node.getClientRects().length);
  const output = {};
  for (const [name, selector] of Object.entries(selectors)) {
    const nodes = Array.from(document.querySelectorAll(selector));
    output[name] = nodes.some(visible) ? 'visible' : nodes.length ? 'hidden' : 'missing';
  }
  return output;
}"""


def _skill_probe(worker) -> dict:
    """Report current Doubao control states without clicking or submitting."""
    return worker.evaluate(_SKILL_PROBE_JS)
