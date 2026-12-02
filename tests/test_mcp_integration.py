import asyncio
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.agent.public_sources import record_public_snapshot
from geo_insight.security.egress import PublicSnapshot
from test_imports import project


def test_mcp_client_discovers_and_reads_without_cross_project_access(project):
    store, actor, frozen = project
    metric = MetricService(store).compute_metrics(actor, MetricQuery(frozen, "exploratory", "快速"))
    url = "https://www.synthetic-law.example/cn/Service_Details/1323"
    allowed = record_public_snapshot(store, actor, PublicSnapshot(url, url, b"public case archive", "text/html", 200, ()))
    other = store.init_project("other-project")
    denied = record_public_snapshot(store, other, PublicSnapshot(url, url, b"another project", "text/html", 200, ()))

    async def check():
        params = StdioServerParameters(command=sys.executable, args=["-m", "geo_insight.cli", "mcp", "--project",
            actor.project_id, "--data-dir", str(store.path.parent)])
        async with stdio_client(params) as (incoming, outgoing):
            async with ClientSession(incoming, outgoing) as session:
                await session.initialize()
                names = {item.name for item in (await session.list_tools()).tools}
                assert names == {"get_metrics", "read_evidence", "search_geo_knowledge", "search_geo_methods",
                                 "search_geo_evaluation", "get_knowledge_evidence"}
                returned = await session.call_tool("get_metrics", {"snapshot_id": metric.ref.object_id, "revision": 1})
                assert not returned.isError and returned.structuredContent["recommendation_n"] == 0
                error = await session.call_tool("get_metrics", {"snapshot_id": "other/project", "revision": 1})
                assert error.isError
                error = await session.call_tool("get_metrics", {"snapshot_id": metric.ref.object_id, "revision": True})
                assert error.isError
                source = await session.call_tool("read_evidence", {"evidence_id": allowed.object_id, "revision": 1})
                assert not source.isError and source.structuredContent["sources"][0]["url"] == url
                error = await session.call_tool("read_evidence", {"evidence_id": denied.object_id, "revision": 1})
                assert error.isError

    asyncio.run(asyncio.wait_for(check(), timeout=20))
