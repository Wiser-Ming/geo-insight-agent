"""Check channel claims against archived evidence and operator-independent source rules."""

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from geo_insight.agent.public_sources import _VisibleText
from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.core.store import Store
from geo_insight.delivery.channels import CHANNEL_CHECKS, ChannelAssessmentInput, ChannelCheck
from geo_insight.evidence.store import EvidenceStore
from geo_insight.security.redaction import public_reference_url


EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_URL = re.compile(r'''https?://[^\s<>"'，。；、）】]+''')
_PATH_WORDS = re.compile(r"投稿|发布|编辑|后台|submit|publish|editor", re.IGNORECASE)
_OWNER_FIELDS = {"account_access", "owner_authorization"}
_ANCHOR_EDGE = r"[A-Za-z0-9._/@%+?=&:#-]"


def _valid_fee(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict) or set(value) - {"kind", "currency", "minimum_minor", "maximum_minor",
                                                     "unit", "scope"}:
        return False
    if value.get("kind") not in {"free", "range"} or value.get("scope") not in {"all", "review", "publication"}:
        return False
    if value["kind"] == "free":
        return value.get("minimum_minor") == 0 and value.get("maximum_minor") == 0
    return (isinstance(value.get("minimum_minor"), int) and isinstance(value.get("maximum_minor"), int)
            and 0 <= value["minimum_minor"] <= value["maximum_minor"]
            and isinstance(value.get("currency"), str) and isinstance(value.get("unit"), str))


def _origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def _quote(value: str) -> str:
    return " ".join(value.split())


@dataclass(frozen=True)
class AuthorityDecision:
    state: str
    excerpt: str
    fee: dict | None = None


@dataclass(frozen=True)
class AuthoritySource:
    channel_id: str
    issuer: str
    url: str
    fields: tuple[str, ...]
    sha256: str | None = None
    title: str | None = None
    final_url: str | None = None
    target_id: str | None = None
    private: bool = False
    purpose: str | None = None
    decisions: dict[str, AuthorityDecision] = field(default_factory=dict)


class ChannelAuthority:
    def __init__(self, project_id: str | None = None, sources: tuple[AuthoritySource, ...] = ()):
        self.project_id = project_id
        self.sources = sources

    @classmethod
    def read(cls, path: Path) -> "ChannelAuthority":
        if path.stat().st_size > 64 * 1024:
            raise ValueError("Channel authority policy is too large")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        sources = []
        for item in data["sources"]:
            decisions = {name: AuthorityDecision(**value) for name, value in item.get("decisions", {}).items()}
            sources.append(AuthoritySource(**{**item, "decisions": decisions}))
        for source in sources:
            if (not source.channel_id or not source.issuer or not public_reference_url(source.url)
                    or source.final_url is not None and not public_reference_url(source.final_url)
                    or source.title is not None and (not isinstance(source.title, str) or len(source.title) > 200)
                    or set(source.fields) - {*CHANNEL_CHECKS, "fees", "association"}
                    or source.sha256 is not None and not re.fullmatch(r"[a-f0-9]{64}", source.sha256)
                    or source.private and (not source.sha256 or not source.target_id)
                    or set(source.decisions) - set(source.fields)
                    or any(value.state not in {"confirmed", "denied"} or not _quote(value.excerpt)
                           or len(value.excerpt) > 2000 or not _valid_fee(value.fee)
                           for value in source.decisions.values())
                    or (set(source.decisions) & _OWNER_FIELDS
                        and (not source.sha256 or not source.target_id or source.purpose != "project_publication"))):
                raise ValueError("Invalid channel authority source")
        return cls(data["project_id"], tuple(sources))

    def attest(self, store: Store, actor: Actor, request: ChannelAssessmentInput, target: Ref,
               target_data: dict, proof: dict, at: datetime) -> tuple[ChannelAssessmentInput, dict, tuple[Ref, ...]]:
        quotes = proof.get("checks", {})
        association = proof.get("association")
        if (set(proof) - {"checks", "association"} or not isinstance(quotes, dict)
                or any(key not in {*CHANNEL_CHECKS, "fees"} or not isinstance(value, str)
                       or not value.strip() or len(value) > 2000 for key, value in quotes.items())):
            raise ValueError("Invalid channel evidence anchors")
        sources = {}
        parents = []
        website = target_data["website"]

        def verify(field: str, ref: Ref, excerpt: str, state: str):
            require_project(actor, ref.project_id)
            if self.project_id != actor.project_id or ref.kind != "raw_evidence" or ref.revision != 1:
                return None
            anchor = _quote(excerpt)
            configured = [item for item in self.sources if item.channel_id == request.channel_id
                          and item.target_id in {None, target.object_id}
                          and item.sha256 in {None, ref.object_id}
                          and field in item.decisions
                          and item.decisions[field].state == state
                          and _quote(item.decisions[field].excerpt) == anchor]
            if not configured:
                return None
            try:
                body = EvidenceStore(store).read_raw(actor, ref)
            except FileNotFoundError as error:
                raise LookupError("Archived channel evidence is unavailable") from error
            parser = _VisibleText(include_link_targets=True)
            parser.feed(body.decode("utf-8-sig", errors="replace"))
            if not re.search(rf"(?<!{_ANCHOR_EDGE}){re.escape(anchor)}(?!{_ANCHOR_EDGE})", _quote(" ".join(parser.parts))):
                return None
            with store.connection() as con:
                records = con.execute(
                    """SELECT r.requested_url,r.final_url,p.captured_at FROM public_source_reads r
                       LEFT JOIN public_source_provenance p USING(project_id,raw_digest,requested_url)
                       WHERE r.project_id=? AND r.raw_digest=?""", (actor.project_id, ref.object_id),
                ).fetchall()
            for item in configured:
                if item.private:
                    return {"issuer": item.issuer, "url": None}
                if any(row["requested_url"] == item.url and row["final_url"] == (item.final_url or item.url)
                       and (item.sha256 is not None or row["captured_at"] is not None) for row in records):
                    return {"issuer": item.issuer, "url": item.url, "title": item.title or item.issuer,
                            "decision": {"state": item.decisions[field].state,
                                         "excerpt": item.decisions[field].excerpt,
                                         "fee": item.decisions[field].fee}}
            return None

        cross_domain = (request.channel_id == "official-website" and request.publisher_entry
                        and _origin(request.publisher_entry) != _origin(website))
        associated = False
        if association is not None:
            if not isinstance(association, dict) or set(association) != {
                "owner_evidence", "owner_excerpt", "provider_evidence", "provider_excerpt",
            }:
                raise ValueError("Invalid cross-domain association proof")
            try:
                owner, provider = (Ref(**association[key]) for key in ("owner_evidence", "provider_evidence"))
                owner_quote, provider_quote = (association[key] for key in ("owner_excerpt", "provider_excerpt"))
                if any(not isinstance(value, str) or not value.strip() or len(value) > 2000
                       for value in (owner_quote, provider_quote)):
                    raise ValueError("Invalid cross-domain evidence anchor")
            except TypeError as error:
                raise ValueError("Invalid cross-domain evidence reference") from error
            owner_source = verify("association", owner, owner_quote, "confirmed")
            provider_source = verify("association", provider, provider_quote, "confirmed")
            parents.extend((owner, provider))
            associated = bool(
                cross_domain and owner_source and provider_source and request.publisher_entry in _URL.findall(owner_quote)
                and request.publisher_entry in _URL.findall(provider_quote) and target_data["name"] in owner_quote
                and (target_data["name"] in provider_quote or website in _URL.findall(provider_quote))
                and provider_source["issuer"] in owner_quote
                and (owner_source["url"] is None or _origin(owner_source["url"]) == _origin(website))
                and (provider_source["url"] is None or _origin(provider_source["url"]) == _origin(request.publisher_entry))
            )

        fee_scope = None

        def checked(field: str, check: ChannelCheck) -> ChannelCheck:
            nonlocal fee_scope
            if check.checked_at is not None and check.checked_at.utcoffset() is None:
                raise ValueError("Channel check time must include an offset")
            if (check.expires_at is not None
                    and (check.expires_at.utcoffset() is None or check.checked_at is None or check.expires_at <= check.checked_at)):
                raise ValueError("Invalid channel evidence expiry")
            if check.state == "unknown":
                return check
            excerpt = quotes.get(field)
            source = verify(field, check.evidence, excerpt, check.state) if (
                check.evidence and excerpt and check.checked_at and check.checked_at <= at
            ) else None
            if source and check.state == "confirmed" and field == "publish_path":
                entry = request.publisher_entry
                method = request.submission_method
                content_pages = {public_reference_url(request.public_entry or "")}
                if request.channel_id == "official-website":
                    content_pages.update(public_reference_url(url) for url in (website, *target_data["supporting_urls"]))
                valid = bool(_PATH_WORDS.search(excerpt)) and (
                    (entry and not method and public_reference_url(entry) not in content_pages
                     and entry in _URL.findall(excerpt) and (not cross_domain or associated))
                    or (not entry and method and EMAIL.fullmatch(method) and method in EMAIL.findall(excerpt))
                )
                if not valid:
                    source = None
            if source and check.state == "confirmed" and field == "fees":
                fee = request.fees
                decision = source.get("decision")
                assertion = decision.get("fee") if decision else None
                if fee.kind == "free":
                    if assertion is not None:
                        valid = assertion["kind"] == "free" and assertion["scope"] == "all"
                    else:
                        valid = bool(re.search(
                            r"全部免费|所有费用.{0,8}(免|不收)|任何费用.{0,8}(免|不收)|"
                            r"审稿.{0,6}免费.{0,8}版面.{0,6}免费|版面.{0,6}免费.{0,8}审稿.{0,6}免费",
                            excerpt, re.I)) and not re.search(
                            r"版面费.{0,8}\d|审稿费.{0,8}\d|每篇.{0,8}\d", excerpt)
                elif fee.kind == "range" and fee.currency == "CNY":
                    if assertion is not None:
                        valid = (assertion["kind"] == "range" and assertion.get("currency") == fee.currency
                                 and assertion.get("unit") == fee.unit
                                 and assertion.get("minimum_minor") == fee.minimum_minor
                                 and assertion.get("maximum_minor") == fee.maximum_minor)
                    else:
                        valid = False
                else:
                    valid = False
                if valid:
                    fee_scope = assertion["scope"] if assertion else ("all" if fee.kind == "free" else None)
                if not valid:
                    source = None
            if source:
                sources[field] = source
                return check
            return replace(check, state="unknown")

        checks = {name: checked(name, check) for name, check in request.checks.items()}
        fee = (replace(request.fees, verification=checked("fees", request.fees.verification), scope=fee_scope)
               if request.fees else None)
        return replace(request, checks=checks, fees=fee), sources, tuple(parents)
