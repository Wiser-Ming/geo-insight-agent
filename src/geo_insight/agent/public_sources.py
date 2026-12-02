from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from time import monotonic

from geo_insight.agent.budgets import Usage
from geo_insight.agent.run_store import RunService
from geo_insight.agent.tools import AttemptTicket
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.store import EvidenceStore, RawDocument
from geo_insight.security.egress import PublicReader, PublicSnapshot, ReadDenied


@dataclass(frozen=True)
class PublicRead:
    project_id: str
    url: str
    verified_scope: frozenset[str]
    seconds: float


@dataclass(frozen=True)
class RecordedPage:
    snapshot: PublicSnapshot
    evidence_ref: Ref
    excerpt: str


def record_public_snapshot(store: Store, actor: Actor, snapshot: PublicSnapshot, *,
                           captured_at: datetime | None = None) -> Ref:
    require_role(actor, Role.OPERATOR)
    ref = EvidenceStore(store).put_raw(actor, RawDocument(snapshot.body, snapshot.media_type))
    with store.transaction() as con:
        con.execute(
            """INSERT INTO public_source_reads VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            (actor.project_id, ref.object_id, snapshot.requested_url, snapshot.final_url, snapshot.media_type),
        )
        if captured_at is not None:
            con.execute(
                """INSERT OR IGNORE INTO public_source_provenance
                   SELECT project_id,raw_digest,requested_url,? FROM public_source_reads
                   WHERE project_id=? AND raw_digest=? AND requested_url=? AND final_url=?""",
                (captured_at.isoformat(), actor.project_id, ref.object_id, snapshot.requested_url, snapshot.final_url),
            )
    return ref


class _VisibleText(HTMLParser):
    def __init__(self, *, include_link_targets: bool = False) -> None:
        super().__init__()
        self.hidden = []
        self.parts = []
        self.include_link_targets = include_link_targets
        self.link = None

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden.append(tag)
        elif tag == "a" and self.include_link_targets and not self.hidden:
            href = dict(attrs).get("href") or ""
            if href.startswith(("https://", "http://", "mailto:")):
                self.link = (href, len(self.parts))

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        elif tag == "a" and not self.hidden and self.link:
            href, start = self.link
            if len(self.parts) > start:
                self.parts.append(href)
            self.link = None

    def handle_data(self, data: str) -> None:
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


class PublicSourceService:
    def __init__(self, store: Store, reader: PublicReader,
                 approved_hosts: Mapping[str, frozenset[str]] | None = None) -> None:
        self.store = store
        self.reader = reader
        self.runs = RunService(store)
        self.approved_hosts = {project: frozenset(hosts) for project, hosts in (approved_hosts or {}).items()}

    def fetch_public(self, actor: Actor, request: PublicRead,
                     ticket: AttemptTicket | None = None) -> RecordedPage:
        require_project(actor, request.project_id)
        require_role(actor, Role.OPERATOR)
        if not request.verified_scope or not request.verified_scope <= self.approved_hosts.get(request.project_id, frozenset()):
            raise ReadDenied("Public reads require an approved host scope")
        if (ticket is None or ticket.run.project_id != actor.project_id or ticket.operation != "read_public"
            or not self.runs.authorize_attempt(actor, ticket, kind="web_read")):
            raise ReadDenied("Public reads require an unused web budget reservation")
        started = monotonic()
        try:
            snapshot = self.reader.fetch(request.url, set(request.verified_scope), min(request.seconds, ticket.timeout))
        finally:
            self.runs.settle(actor, ticket, Usage(0, 0, 0, monotonic() - started))
        ref = record_public_snapshot(self.store, actor, snapshot, captured_at=datetime.now(timezone.utc))
        parser = _VisibleText()
        parser.feed(snapshot.body.decode("utf-8", errors="replace"))
        return RecordedPage(snapshot, ref, " ".join(parser.parts)[:1600])
