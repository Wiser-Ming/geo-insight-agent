from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded, BudgetPolicy
from geo_insight.agent.public_sources import PublicRead, PublicSourceService, record_public_snapshot
from geo_insight.agent.run_store import RunService
from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.core.store import Store
from geo_insight.security.egress import PublicReader, PublicSnapshot, ReadDenied


@dataclass(frozen=True)
class SiteScope:
    project_id: str
    brand: str
    hosts: frozenset[str]
    urls: tuple[str, ...]


@dataclass(frozen=True)
class PageCheck:
    state: str
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuditPage:
    url: str
    final_url: str | None
    status: int | None
    content_digest: str | None
    checks: dict[str, PageCheck]


@dataclass(frozen=True)
class SiteAudit:
    brand: str
    pages: tuple[AuditPage, ...]


@dataclass(frozen=True)
class SiteCollection:
    run: Ref | None
    audit: SiteAudit
    evidence: dict[str, Ref]
    captured_at: dict[str, str]
    failures: dict[str, str]


def collect_site(store: Store, actor: Actor, question_set: Ref, scope: SiteScope,
                 reader: PublicReader, budget: BudgetPolicy) -> SiteCollection:
    audit_site(actor, scope, [])
    runs = RunService(store)
    run = runs.create_run(actor, question_set, budget)
    runs.admit_tasks(actor, run, ("site-audit",))
    service = PublicSourceService(store, reader, {scope.project_id: scope.hosts})
    pages = []
    evidence = {}
    captured = {}
    failures = {}
    for index, url in enumerate(scope.urls, start=1):
        try:
            ticket = runs.reserve(actor, run, AttemptRequest(f"site-{index}", "site-audit", "read_public", "web_read"))
            recorded = service.fetch_public(actor, PublicRead(scope.project_id, url, scope.hosts, ticket.timeout), ticket)
        except BudgetExceeded:
            failures[url] = "budget_exhausted"
        except TimeoutError:
            failures[url] = "timeout"
        except (ReadDenied, OSError):
            failures[url] = "unavailable_or_out_of_scope"
        else:
            pages.append(recorded.snapshot)
            evidence[url] = recorded.evidence_ref
            captured[url] = datetime.now(timezone.utc).isoformat()
    return SiteCollection(run, audit_site(actor, scope, pages), evidence, captured, failures)


def import_site_capture(store: Store, actor: Actor, scope: SiteScope, directory: Path) -> SiteCollection:
    audit_site(actor, scope, [])
    root = directory.resolve(strict=True)
    log = (root / "capture.jsonl").resolve(strict=True)
    if log.parent != root or log.stat().st_size > 64 * 1024:
        raise ValueError("Invalid public capture manifest location or size")
    snapshots = []
    captured = {}
    paths = set()
    for line in log.read_text(encoding="utf-8-sig").splitlines():
        entry = json.loads(line)
        if (entry["url"] not in scope.urls or entry["url"] in captured or entry["status"] != 200
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", entry["name"])
            or entry["media_type"] not in {"text/html", "application/xhtml+xml"}):
            raise ValueError("Public capture does not match the approved scope")
        path = (root / (entry["name"] + ".html")).resolve(strict=True)
        if path.parent != root or path in paths or not 0 < path.stat().st_size <= 2 * 1024 * 1024:
            raise ValueError("Invalid public capture file location or size")
        paths.add(path)
        body = path.read_bytes()
        if len(body) != entry["bytes"] or sha256(body).hexdigest() != entry["sha256"]:
            raise ValueError("Public capture digest mismatch")
        if datetime.fromisoformat(entry["captured_at"]).utcoffset() is None:
            raise ValueError("Public capture time requires an offset")
        captured[entry["url"]] = entry["captured_at"]
        snapshots.append(PublicSnapshot(entry["url"], entry["url"], body, entry["media_type"], 200, ()))
    audit = audit_site(actor, scope, snapshots)
    evidence = {page.requested_url: record_public_snapshot(store, actor, page) for page in snapshots}
    return SiteCollection(None, audit, evidence, captured, {url: "not_captured" for url in scope.urls if url not in evidence})


class _PageHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: dict[str, list[str]] = {key: [] for key in (
            "title", "h1", "h2", "body", "index", "structured_data", "meta_description", "canonical",
        )}
        self.links = []
        self.capture = None
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag in {"script","style","template"}:
            self.hidden = tag
            if tag == "script" and (values.get("type") or "").lower() == "application/ld+json":
                self.parts["structured_data"].append("json_ld_present")
        if tag in {"title","h1","h2"}:
            self.capture = tag
        if tag == "a" and values.get("href"):
            self.links.append(values["href"])
        if tag == "meta" and (values.get("name") or "").lower() in {"robots","googlebot","baiduspider"}:
            self.parts["index"].append(values.get("content") or "")
        if tag == "meta" and (values.get("name") or "").lower() == "description":
            self.parts["meta_description"].append(values.get("content") or "")
        if tag == "link" and "canonical" in (values.get("rel") or "").lower().split():
            self.parts["canonical"].append(values.get("href") or "")

    def handle_endtag(self, tag):
        if tag == self.capture:
            self.capture = None
        if tag == self.hidden:
            self.hidden = None

    def handle_data(self, data):
        text = data.strip()
        if text and self.hidden is None:
            self.parts[self.capture or "body"].append(text)


def _checked(values) -> PageCheck:
    unique = tuple(dict.fromkeys(value for value in values if value))
    return PageCheck("found" if unique else "checked_not_found", unique)


def audit_site(actor: Actor, scope: SiteScope, pages: list[PublicSnapshot]) -> SiteAudit:
    require_project(actor, scope.project_id)
    if not scope.brand.strip() or not scope.urls or not scope.hosts:
        raise ValueError("Website audit requires a brand and an explicit page scope")
    if any(urlsplit(url).hostname not in scope.hosts for url in scope.urls):
        raise PermissionError("Audit URL exceeds scope")
    supplied = {page.requested_url: page for page in pages}
    if len(supplied) != len(pages) or any(
        page.requested_url not in scope.urls or urlsplit(page.final_url).hostname not in scope.hosts
        for page in pages
    ):
        raise PermissionError("Unapproved source snapshot")
    output = []
    for url in scope.urls:
        page = supplied.get(url)
        checks = {key: PageCheck("not_checked") for key in (
            "title", "h1", "h2", "body", "internal_links", "index", "sitemap", "structured_data", "consistency",
            "meta_description", "canonical",
        )}
        if page is None:
            output.append(AuditPage(url,None,None,None,checks))
            continue
        digest = sha256(page.body).hexdigest()
        if page.status != 200 or page.media_type not in {"text/html","application/xhtml+xml"}:
            output.append(AuditPage(url,page.final_url,page.status,digest,checks))
            continue
        parser = _PageHTML()
        parser.feed(page.body.decode("utf-8", errors="replace"))
        for key, values in parser.parts.items():
            checks[key] = _checked(values[:80])
        internal = []
        for link in parser.links:
            point = urljoin(page.final_url,link)
            try:
                parsed = urlsplit(point)
            except ValueError:
                continue
            if parsed.scheme in {"https","http"} and parsed.hostname in scope.hosts and parsed.username is None:
                internal.append(point)
        checks["internal_links"] = _checked(internal[:150])
        if scope.brand in " ".join(parser.parts["title"]+parser.parts["h1"]+parser.parts["body"]):
            checks["consistency"] = _checked(("selected brand name observed",))
        else:
            checks["consistency"] = PageCheck("needs_verification")
        output.append(AuditPage(url,page.final_url,page.status,digest,checks))
    return SiteAudit(scope.brand, tuple(output))
