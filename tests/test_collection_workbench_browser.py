import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import socket

from playwright.async_api import async_playwright
import uvicorn

from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref
from geo_insight.core.store import open_store
from geo_insight.web.app import WebSettings, create_app
from geo_insight.worker.backup import create_bundle, restore_bundle


def test_workbench_runs_ten_chromium_samples_and_recovers_evidence(tmp_path, monkeypatch):
    store = open_store(tmp_path / "data" / "business.sqlite3")
    actor = store.init_project("case")
    fixture = Path(__file__).parent / "fixtures" / "browser-collection.html"
    monkeypatch.setenv("GEO_COLLECTION_FIXTURE_PAGE", str(fixture))
    token = "playwright-local-test-only"

    async def run_workbench():
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            application = create_app(WebSettings(store.path.parent, origin, "case", token), store)
            server = uvicorn.Server(uvicorn.Config(application, log_level="warning", access_log=False, ws="none",
                                                  timeout_keep_alive=1, timeout_graceful_shutdown=5))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(.02)
                async with async_playwright() as playwright:
                    browser = await playwright.chromium.launch(headless=True)
                    page = await browser.new_page()
                    await page.goto(origin)
                    await page.locator("#token").fill(token)
                    await page.locator("#login-form button").click()
                    await page.locator("#collection-capability").get_by_text("真实网页采集等待平台许可", exact=False).wait_for()
                    await page.locator("#collection-seed").fill("成都离婚律师推荐")
                    await page.locator("#collection-mode").select_option("fixture")
                    async with page.expect_response(lambda response: response.url.endswith("/geo-runs")) as queued:
                        await page.locator("#collection-form button").click()
                    response = await queued.value
                    run_id = (await response.json())["run_id"]
                    assert response.status == 202
                    await page.locator("#collection-progress").get_by_text("已入库 10/10 条", exact=False).wait_for(timeout=50000)
                    await page.get_by_role("link", name="营销策略", exact=True).click()
                    await page.get_by_role("button", name="查看证据链").first.wait_for(timeout=15000)
                    report_link = page.get_by_role("link", name="下载业务报告")
                    assert (await report_link.get_attribute("href")).endswith(f"/geo-runs/{run_id}/delivery")
                    assert await report_link.is_visible()
                    assert await page.locator("#observation-table tbody tr").count() == 10
                    await page.get_by_role("button", name="查看证据链").first.click()
                    await page.get_by_role("button", name="查看观测").first.click()
                    await page.locator("#raw-metadata").get_by_text("原件 SHA-256", exact=False).wait_for()
                    assert await page.locator("#raw-answer").is_visible()
                    await page.reload()
                    await page.locator("#collection-existing").select_option(run_id)
                    await page.locator("#collection-progress").get_by_text("已入库 10/10 条", exact=False).wait_for()
                    await browser.close()
                    return run_id
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, timeout=10)

    run_id = asyncio.run(run_workbench())
    run = Ref(actor.project_id, "run", run_id, 1)
    before = CollectionService(store).status(actor, run)
    with store.connection() as con:
        keys = con.execute("SELECT session_key FROM collection_slots WHERE run_id=?", (run_id,)).fetchall()
        assert len({item["session_key"] for item in keys}) == 10
        assert con.execute("SELECT COUNT(*) FROM run_attempts WHERE run_id=? AND kind='web_read'", (run_id,)).fetchone()[0] == 10
    bundle = tmp_path / "backup"
    manifest = create_bundle(store, actor.project_id, bundle, datetime.now(timezone.utc))
    restored = tmp_path / "restored"
    assert restore_bundle(bundle, restored) == manifest
    assert {"collection-checkpoints.sqlite3", "collection-research-checkpoints.sqlite3"} <= set(manifest["files"])
    for file, expected in manifest["files"].items():
        assert hashlib.sha256((restored / file).read_bytes()).hexdigest() == expected
    restored_store = open_store(restored / "business.sqlite3")
    assert CollectionService(restored_store).status(actor, run) == before
    print(json.dumps({"run_id": run_id, "samples": len(before["slots"]), "mode": before["mode"],
                      "snapshot": before["snapshot_ids"][0], "backup_files": len(manifest["files"])}))
