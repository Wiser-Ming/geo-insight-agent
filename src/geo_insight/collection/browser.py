from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
import re

from playwright.async_api import async_playwright

from geo_insight.collection.doubao_page import DoubaoPageAdapter, SELECTORS_FIXTURE


FIXTURE_ENTRY = "http://127.0.0.1:18004/"


class BrowserManager:
    """Fixture-only controlled-page browser and shared profile path helper.

    Live Doubao collection is delegated to the vendored doubao-playwright-skill
    module through :mod:`geo_insight.collection.skill_adapter`. This class keeps
    the account profile location (shared by the manual login flow and the live
    adapter) and the controlled-page collector used by tests and offline checks.
    """

    def __init__(self, data_dir: Path, project_id: str, *, fixture: Path | None = None) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id):
            raise ValueError("Invalid project ID for browser storage")
        self.root = data_dir.resolve() / "browser" / project_id
        self.project_id = project_id
        self.fixture = fixture

    def account_profile(self, alias: str, identity_sha256: str | None = None) -> Path:
        if not alias.strip() or len(alias) > 160:
            raise ValueError("A bounded account alias is required")
        profile = self.root / ("consumer-account-" + sha256(alias.encode()).hexdigest())
        if identity_sha256:
            legacy_key = sha256(f"{alias}:{identity_sha256}".encode()).hexdigest()
            legacy = self.root / f"consumer-{legacy_key}"
            if legacy.exists() and not profile.exists():
                return legacy
        return profile

    @asynccontextmanager
    async def open(self, mode: str, *, permission=None, planned_slots: int = 1):
        if mode != "fixture":
            raise ValueError("Live collection is handled by the vendored skill adapter")
        if self.fixture is None:
            raise ValueError("Configure the controlled page before opening")
        profile = self.root / "fixture"
        if not profile.resolve().is_relative_to(self.root.parent.parent.resolve()):
            raise PermissionError("Browser profile must remain in the selected private data directory")
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                profile, headless=True, accept_downloads=False, service_workers="block",
            )
            try:
                async def fixture_route(route):
                    if route.request.url.startswith(FIXTURE_ENTRY):
                        await route.fulfill(path=self.fixture, content_type="text/html")
                    else:
                        await route.abort()

                await context.route("**/*", fixture_route)
                page = context.pages[0] if context.pages else await context.new_page()
                page.set_default_timeout(4000)
                await page.goto(FIXTURE_ENTRY, wait_until="domcontentloaded", timeout=12000)
                yield page, DoubaoPageAdapter(page, FIXTURE_ENTRY, SELECTORS_FIXTURE)
            finally:
                await context.close()
