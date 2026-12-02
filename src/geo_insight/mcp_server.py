from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
from typing import Annotated
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from geo_insight.analytics.metrics import MetricService
from geo_insight.core.access import Actor, Ref, Role
from geo_insight.core.store import Store
from geo_insight.knowledge.geo_kb_adapter import GeoKnowledgeService, GeoKnowledgeUnavailable


PUBLIC_HOSTS = {"synthetic-law.example", "www.synthetic-law.example", "tjca.miit.gov.cn", "www.court.gov.cn", "cdjustice.chengdu.gov.cn"}
Revision = Annotated[int, Field(strict=True, ge=1, le=1)]
KnowledgeQuery = Annotated[str, Field(min_length=1, max_length=500)]
KnowledgeDomains = Annotated[list[Annotated[str, Field(min_length=1, max_length=64)]], Field(max_length=8)]
KnowledgeLimit = Annotated[int, Field(strict=True, ge=1, le=10)]
KnowledgeChunkId = Annotated[str, Field(pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]


class ReadOnlyStore(Store):
    @contextmanager
    def connection(self):
        con = sqlite3.connect(self.path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=ON")
            yield con
        finally:
            con.close()


def _identifier(value: str, revision: int) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", value) or type(revision) is not int or revision != 1:
        raise ValueError("Expected a version-one evidence digest in the current project")


def make_server(path: Path, project_id: str) -> FastMCP:
    store = ReadOnlyStore(path)
    store.local_actor(project_id)
    actor = Actor(project_id, "local-mcp-readonly", Role.READER)
    server = FastMCP("GEO Insight read-only evidence")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    knowledge = GeoKnowledgeService()

    def search_knowledge(search, query: str, domains: list[str] | None, top_k: int) -> dict[str, object]:
        if not knowledge.available:
            raise LookupError("GEO knowledge base is unavailable")
        try:
            records = search(query, domains=domains, top_k=top_k)
        except GeoKnowledgeUnavailable:
            raise LookupError("GEO knowledge search is unavailable") from None
        return {"records": records, "count": len(records)}

    @server.tool(annotations=read_only)
    def get_metrics(snapshot_id: str, revision: Revision) -> dict[str, object]:
        """Read versioned observation totals and annotation status from the current case."""
        _identifier(snapshot_id, revision)
        value = MetricService(store).read_snapshot(actor, Ref(project_id, "metrics", snapshot_id, revision))
        return {"snapshot_id": snapshot_id, "revision": revision, "cohort": value["scope"]["cohort"],
                "method_version": value["method_version"], "recommendation_n": len(value["denominator_members"]),
                "knowledge_n": len(value["knowledge_members"]), "pending_annotations": len(value["unknown_members"])}

    @server.tool(annotations=read_only)
    def read_evidence(evidence_id: str, revision: Revision) -> dict[str, object]:
        """Read approved public-source provenance for an exact archived digest."""
        _identifier(evidence_id, revision)
        with store.connection() as con:
            rows = con.execute("""SELECT final_url, media_type FROM public_source_reads
                                WHERE project_id=? AND raw_digest=? ORDER BY final_url LIMIT 8""",
                               (actor.project_id, evidence_id)).fetchall()
        sources = []
        for row in rows:
            url = row["final_url"]
            media_type = row["media_type"]
            try:
                parts = urlsplit(url)
                allowed = (parts.scheme == "https" and parts.hostname in PUBLIC_HOSTS and parts.username is None
                           and parts.port in (None, 443) and not parts.query and not parts.fragment)
            except ValueError:
                continue
            if allowed and len(url) <= 2048 and media_type in {"text/html", "text/plain", "application/xhtml+xml", "application/pdf"}:
                sources.append({"url": url, "media_type": media_type})
        if not sources:
            raise LookupError("No approved public-source provenance for this reference")
        return {"evidence_id": evidence_id, "revision": revision, "source_type": "archived_public_page", "sources": sources}

    @server.tool(annotations=read_only)
    def search_geo_knowledge(query: KnowledgeQuery, domains: KnowledgeDomains | None = None,
                             top_k: KnowledgeLimit = 5) -> dict[str, object]:
        """Find original passages. Domains may include source IDs such as P01 or types such as official_guide."""
        return search_knowledge(knowledge.search_documents, query, domains, top_k)

    @server.tool(annotations=read_only)
    def search_geo_methods(query: KnowledgeQuery, domains: KnowledgeDomains | None = None,
                           top_k: KnowledgeLimit = 5) -> dict[str, object]:
        """Find structured methods and their source references for the requested GEO knowledge domains."""
        return search_knowledge(knowledge.search_methods, query, domains, top_k)

    @server.tool(annotations=read_only)
    def search_geo_evaluation(query: KnowledgeQuery, domains: KnowledgeDomains | None = None,
                              top_k: KnowledgeLimit = 5) -> dict[str, object]:
        """Find GEO measurement and evaluation records with their platform scope and provenance."""
        return search_knowledge(knowledge.search_evaluation_methods, query, domains, top_k)

    @server.tool(annotations=read_only)
    def get_knowledge_evidence(evidence_id: KnowledgeChunkId) -> dict[str, object]:
        """Read the bounded source passage for an exact GEO knowledge chunk ID."""
        if not knowledge.available:
            raise LookupError("GEO knowledge base is unavailable")
        try:
            return knowledge.get_source_evidence(evidence_id)
        except GeoKnowledgeUnavailable:
            raise LookupError("Requested GEO source passage is unavailable") from None

    return server
