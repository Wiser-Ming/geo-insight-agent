from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import ipaddress
import json
from math import isfinite
import re
from urllib.parse import urlsplit

from geo_insight.agent.budgets import AttemptRequest, BudgetExceeded
from geo_insight.agent.public_sources import PublicRead, PublicSourceService, _VisibleText
from geo_insight.agent.run_store import RunService
from geo_insight.analytics.comparison import redact_observation_text
from geo_insight.analytics.entities import normalized_name
from geo_insight.analytics.metrics import MetricService
from geo_insight.casework.acceptance import BrandCandidate, CaseService
from geo_insight.casework.site_audit import AuditPage, SiteScope, audit_site
from geo_insight.core.access import Actor, Ref, Role, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.store import EvidenceStore
from geo_insight.security.egress import PublicReader, PublicSnapshot, ReadDenied
from geo_insight.security.redaction import public_reference_url, redact_reference_urls


WEIGHTS = {"visibility_gap": 0.30, "business_fit": 0.25, "website_gap": 0.20,
           "source_gap": 0.15, "feasibility": 0.10}
TASK = "target-opportunity-research"


@dataclass(frozen=True)
class OpportunityPolicy:
    weights: dict[str, float] = field(default_factory=lambda: WEIGHTS.copy())
    shortlist: int = 4
    max_page_reads: int = 16
    pages_per_candidate: int = 4
    max_searches: int = 4

    def __post_init__(self):
        if (self.weights.keys() != WEIGHTS.keys() or any(not isfinite(w) or w < 0 for w in self.weights.values())
                or sum(self.weights.values()) <= 0 or not 1 <= self.shortlist <= 4
                or not 0 <= self.max_page_reads <= 16 or not 1 <= self.pages_per_candidate <= 5
                or not 0 <= self.max_searches <= 4):
            raise ValueError("Invalid opportunity selection limits or weights")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.").lower()


def _public_url(url: str) -> str:
    clean = public_reference_url(url)
    if not clean or len(clean) > 2000 or any(ord(char) < 33 or char == "\\" for char in clean):
        return ""
    parts = urlsplit(clean)
    host = _host(clean)
    if parts.port not in (None, 443 if parts.scheme == "https" else 80) or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", host):
        return ""
    if host.endswith((".internal", ".local", ".localhost", ".onion")):
        return ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return clean
    return ""


def _rank_candidates(analysis: dict, members: set[str], specified: str | None) -> tuple[list[dict], list[dict]]:
    rows = [row for row in analysis["observations"]
            if row["group"] == "recommendation" and row["observation_id"] in members]
    complete = {row["observation_id"] for row in rows if row["extraction_state"] == "approved"
                and row.get("extraction_coverage") == "complete"}
    names = {}
    aliases = {}
    for key, brand in analysis.get("brand_analysis", {}).items():
        if brand.get("identity_basis") == "declared_alias_scope":
            for name in (brand["name"], *brand.get("aliases", ())):
                aliases[normalized_name(name)] = (key, brand["name"])
    # Only collapse the exact legal suffix abbreviation when both forms occur in this run.
    observed_names = {normalized_name(entity['name']): entity['name'] for row in rows for entity in row['entities']
                      if entity.get('kind') != 'lawyer' and entity.get('anchor_matches_original')}
    for short in observed_names:
        full = short + '律师事务所'
        if full in observed_names:
            aliases.setdefault(short, aliases.get(full, (full, observed_names[full])))
    for row in rows:
        if row["extraction_state"] not in {"approved", "pending_review"}:
            continue
        for entity in row["entities"]:
            name = entity["name"].strip()
            literal_name = name
            if entity.get("kind") == "lawyer" or not entity["anchor_matches_original"] or not 2 <= len(name) <= 180:
                continue
            key, name = aliases.get(normalized_name(name), (normalized_name(name), name))
            candidate = names.setdefault(key, {"name": name, "identity_key": key, "mentions": {}, "urls": {}, 'literal_aliases': []})
            if literal_name not in candidate['literal_aliases']:
                candidate['literal_aliases'].append(literal_name)
            obs = row["observation_id"]
            position = {"observation_id": obs, "intent": row["intent"], "stance": entity["stance"],
                        "review": row["extraction_state"], "start": entity.get("start"), "end": entity.get("end")}
            previous = candidate["mentions"].get(obs)
            if previous is None or entity["stance"] == "recommended":
                candidate["mentions"][obs] = position
            related = entity.get("reason") or {}
            for page in related.get("reference_pages", ()) if related.get("anchor_matches_original") else ():
                if url := _public_url(page.get("url") or ""):
                    candidate["urls"][url] = 0
    if specified:
        key, name = aliases.get(normalized_name(specified), (normalized_name(specified), specified))
        names.setdefault(key, {"name": name, "identity_key": key, "mentions": {}, "urls": {}})
    for item in names.values():
        mentions = item.pop("mentions")
        item["visibility"] = {"sample_n": len(members), "reviewed_n": len(complete),
                              "mention_n": sum(m["review"] == "approved" for m in mentions.values()),
                              "recommendation_n": sum(m["review"] == "approved" and m["stance"] == "recommended"
                                                      for m in mentions.values()),
                              "candidate_mention_n": sum(m["review"] == "pending_review" for m in mentions.values()),
                              "candidate_recommendation_n": sum(m["review"] == "pending_review" and m["stance"] == "recommended"
                                                                for m in mentions.values())}
        confirmed = {key for key, value in mentions.items() if value['review'] == 'approved'
                     and value['stance'] != 'negated'}
        partial_proven = bool(confirmed and complete - mentions.keys())
        item["mentions"] = list(mentions.values())
        item["visibility"]["partial_presence_confirmed"] = partial_proven
        item["observed_n"] = len(mentions)
    order = sorted(names.values(), key=lambda item: (
        not item["visibility"]["partial_presence_confirmed"],
        -item["visibility"]["recommendation_n"], -item["visibility"]["candidate_recommendation_n"], item["identity_key"],
    ))
    return order, rows


class _PreliminaryReads:
    def __init__(self, store: Store, actor: Actor, run: Ref, reader: PublicReader | None, limit: int, research_round: int = 0,
                 archive_evidence_ids: frozenset[str] | None = None):
        self.store, self.actor, self.run, self.reader = store, actor, run, reader
        self.remaining = limit
        self.research_round = research_round
        self.runs = RunService(store)
        self.events = []
        self.pages = {}
        with store.connection() as con:
            rows = con.execute("SELECT * FROM public_source_reads WHERE project_id=? ORDER BY rowid DESC",
                               (actor.project_id,)).fetchall()
        for row in rows:
            if archive_evidence_ids is not None and row['raw_digest'] not in archive_evidence_ids:
                continue
            clean = _public_url(row["requested_url"])
            if clean and clean not in self.pages:
                self.pages[clean] = dict(row)
        # Live research obtains a current capture. Archive reuse is explicitly the regression path.
        if reader is not None:
            self.pages = {}

    def get(self, url: str) -> tuple[PublicSnapshot, Ref] | None:
        if url in self.pages:
            row = self.pages[url]
            if row is None:
                return None
            ref = Ref(self.actor.project_id, "raw_evidence", row["raw_digest"], 1)
            try:
                body = EvidenceStore(self.store).read_raw(self.actor, ref)
            except (ValueError, OSError):
                self.events.append({"action": "read_public", "url": url, "state": "archived_evidence_unavailable"})
                return None
            if _public_url(row["final_url"]) and _host(row["final_url"]) == _host(url):
                self.events.append({"action": "read_public", "url": url, "state": "archive", "ref": asdict(ref)})
                return PublicSnapshot(row["requested_url"], row["final_url"], body, row["media_type"], 200, ()), ref
            self.events.append({"action": "read_public", "url": url, "state": "redirect_outside_scope"})
            return None
        if self.reader is None or self.remaining <= 0:
            return None
        self.remaining -= 1
        host = _host(url)
        allowed = frozenset((host, f"www.{host}"))
        service = PublicSourceService(self.store, self.reader, {self.actor.project_id: allowed})
        action_id = f"target-page-{self.research_round}-" + sha256(url.encode()).hexdigest()[:32]
        try:
            self.runs.admit_tasks(self.actor, self.run, (TASK,))
            ticket = self.runs.reserve(self.actor, self.run, AttemptRequest(action_id, TASK, "read_public", "web_read"))
            recorded = service.fetch_public(self.actor, PublicRead(self.actor.project_id, url, allowed, ticket.timeout), ticket)
        except BudgetExceeded:
            state = "budget_exhausted"
        except TimeoutError:
            state = "timeout"
        except (ReadDenied, OSError):
            state = "unavailable_or_out_of_scope"
        else:
            snapshot, ref = recorded.snapshot, recorded.evidence_ref
            self.pages[url] = {"requested_url": snapshot.requested_url, "final_url": snapshot.final_url,
                               "raw_digest": ref.object_id, "media_type": snapshot.media_type}
            self.events.append({"action": "read_public", "url": url, "state": "captured", "ref": asdict(ref)})
            return snapshot, ref
        self.pages[url] = None
        self.events.append({"action": "read_public", "url": url, "state": state})
        return None


def _belongs(value: str, name: str) -> bool:
    cleaned = normalized_name(value)
    key = normalized_name(name)
    return cleaned == key or any(cleaned.startswith(key + marker) or cleaned.endswith(marker + key)
                                 for marker in ("-", "–", "|", "·", "_", ":", "：", "官网", "官方网站"))


def _contains(values, value: str) -> str | None:
    term = normalized_name(value)
    return next((row for row in values if term and term in normalized_name(row)), None)


@dataclass(frozen=True)
class _CheckedPage:
    snapshot: PublicSnapshot
    ref: Ref
    audit: AuditPage
    relation: str
    identity: str | None
    service: str | None
    region: str | None
    corroborated_hosts: frozenset[str]


def _inspect(actor: Actor, records: tuple[PublicSnapshot, Ref], name: str, region: str,
             terms: tuple[str, ...], known_hosts: set[str]) -> _CheckedPage:
    snapshot, ref = records
    host = _host(snapshot.final_url)
    hosts = frozenset((urlsplit(snapshot.requested_url).hostname, urlsplit(snapshot.final_url).hostname))
    audit = audit_site(actor, SiteScope(actor.project_id, name, hosts, (snapshot.requested_url,)), [snapshot]).pages[0]
    checks = audit.checks
    headings = checks["title"].values + checks["h1"].values
    # Audit fields are bounded display samples. Identity checks must also inspect the real footer,
    # which can follow hundreds of navigation nodes and is therefore outside that sample.
    visible = _VisibleText()
    visible.feed(snapshot.body.decode('utf-8', errors='replace'))
    body = tuple(visible.parts)
    content = headings + checks["h2"].values + body
    identity = _contains(content, name)
    brand_header = _contains(headings, name)
    ownership_names = [name]
    provinces = ('北京', '上海', '天津', '重庆', '四川', '广东', '浙江', '江苏', '山东', '湖北', '湖南', '福建',
                 '河南', '河北', '山西', '陕西', '安徽', '江西', '云南', '贵州', '海南', '辽宁', '吉林', '黑龙江',
                 '甘肃', '青海', '广西', '宁夏', '新疆', '内蒙古', '西藏')
    for province in provinces:
        if name.startswith(province) and name.endswith('律师事务所') and len(name.removeprefix(province)) >= 6:
            ownership_names.append(name.removeprefix(province))
    ownership = next((value for value in body if re.search(r"版权所有|copyright|主办单位|运营主体", value, re.I)
                      and any(_contains((value,), alias) for alias in ownership_names)), None)
    authority = host.endswith((".gov.cn", ".gov"))
    own = host in known_hosts or bool(brand_header and ownership)
    relation = "public_authority" if authority and identity else "official_site" if own else "source_lead"
    identity = (brand_header or ownership or identity) if relation != "source_lead" else None
    if relation == "public_authority":
        identity_rows = [value for value in content if _contains((value,), name)]
        service_rows = tuple(identity_rows)
    else:
        service_rows = content if relation == "official_site" else ()
    expanded_terms = tuple(dict.fromkeys((*terms, *(term.removesuffix('律师') for term in terms
                                                  if term.endswith('律师') and len(term) >= 4))))
    service = next((match for term in expanded_terms if (match := _contains(service_rows, term))), None)
    location = _contains(content, region) if relation == "official_site" else _contains(service_rows, region)
    # A regulator can corroborate an explicit website URL for the named entity, within the same text field.
    official = frozenset(_host(url) for text in service_rows if relation == "public_authority"
                         for match in re.findall(r"https?://[^\s<>，。；]+", text)
                         if (url := _public_url(match.rstrip(".,;)"))))
    return _CheckedPage(snapshot, ref, audit, relation, identity, service, location, official)


def _selection_evidence(page: _CheckedPage) -> dict:
    def clean(anchor: str | None) -> str | None:
        return redact_reference_urls(redact_observation_text(anchor, 240)) if anchor else None

    return {"url": _public_url(page.snapshot.requested_url), "ref": asdict(page.ref), "role": page.relation,
            "identity_excerpt": clean(page.identity), "service_excerpt": clean(page.service),
            "region_excerpt": clean(page.region)}


def _opportunity(candidate: dict, pages: list[_CheckedPage], policy: OpportunityPolicy, region: str, explicit: bool) -> dict:
    authority = [page for page in pages if page.relation == "public_authority" and page.identity]
    official = [page for page in pages if page.relation == "official_site"]
    grouped = {}
    for page in official:
        host = _host(page.snapshot.final_url)
        # Only merge the familiar mobile/web variants when each page already
        # passed the same exact entity ownership check. Other subdomains and
        # unrelated domains remain distinct and can still cause a conflict.
        group = host.removeprefix('m.').removeprefix('w.')
        grouped.setdefault(group, []).append(page)
    allowed_groups = [group for group in grouped.values() if any(page.identity for page in group)
                      and (not region or any(page.region for page in group))]
    all_authority_regions = [page for page in authority if not region or page.region]
    authoritative_match = [page for page in all_authority_regions if page.service]
    verified_service_groups = [group for group in allowed_groups if any(page.service for page in group)]
    related_groups = verified_service_groups or (allowed_groups if authoritative_match else [])
    selected_pages = related_groups[0] if len(related_groups) == 1 else []
    business = bool(authoritative_match or len(related_groups) == 1 and verified_service_groups)
    ambiguous = len(related_groups) > 1
    evidence = [_selection_evidence(page) for page in (*selected_pages, *authoritative_match)]
    service_pages = [page for page in selected_pages if page.service]
    editable = [page for page in service_pages if page.audit.checks["body"].state == "found"]
    description_gap = any(page.audit.checks["meta_description"].state == "checked_not_found" for page in editable)
    h1_gap = any(page.audit.checks['h1'].state == 'checked_not_found' for page in editable)
    visibility = candidate["visibility"]
    partial = visibility["partial_presence_confirmed"]
    confirmed_zero = not candidate["observed_n"] and visibility["sample_n"] and visibility["reviewed_n"] == visibility["sample_n"]
    dimensions = {"visibility_gap": 1.0 if partial else 0.5 if explicit and confirmed_zero else (
                      0.0 if candidate["observed_n"] == visibility["sample_n"] and visibility["sample_n"]
                      and visibility['reviewed_n'] == visibility['sample_n'] else None),
                  "business_fit": 1.0 if business else None,
                  "website_gap": float(description_gap or h1_gap) if editable else None,
                  "source_gap": None,
                  "feasibility": 1.0 if selected_pages else 0.5 if authoritative_match else None}
    known = {key: value for key, value in dimensions.items() if value is not None}
    known_weight = sum(policy.weights[key] for key in known)
    conditional_score = round(sum(policy.weights[key] * value for key, value in known.items()) / known_weight, 4) if known_weight else None
    eligibility = {"observed_in_recommendation_sample": bool(candidate["observed_n"]), "identity_supported": bool(evidence),
                   "target_service_supported": business, "site_identity_conflict": ambiguous}
    eligible = business and not ambiguous and (explicit or any(item["stance"] != "negated" for item in candidate["mentions"]))
    return {**candidate, "eligible": eligible, "eligibility": eligibility, "dimensions": dimensions, "public_evidence": evidence,
            "conditional_score": conditional_score, "score_coverage": round(known_weight / sum(policy.weights.values()), 4),
            "website": _public_url((service_pages or selected_pages)[0].snapshot.requested_url) if selected_pages else None,
            "potential_opportunities": (["已复核的推荐样本中存在出现与未出现的实例。"] if partial else [])
            + (['本轮部分原文检出该品牌，推荐语境仍待复核；相关业务已核验，可调查真实咨询问题的内容触达机会。']
               if business and not partial and 0 < candidate['observed_n'] < visibility['sample_n'] else [])
            + (["已读取的相关服务页缺少 Meta Description。"] if description_gap else [])
            + (['已读取的相关服务页缺少 H1 主标题。'] if h1_gap else []),
            'technical_opportunities': ['已读取的相关服务页缺少 H1 主标题。'] if h1_gap else [],
            "remaining_gaps": [key for key in dimensions if key not in known]}, selected_pages


def select_opportunity(store: Store, actor: Actor, run: Ref, snapshot: Ref, analysis: dict, *, topic: str,
                       region: str = "", service_terms: tuple[str, ...] = (), specified_brand: str | None = None,
                       search: Callable[[str], tuple[str, ...]] | None = None, reader: PublicReader | None = None,
                       policy: OpportunityPolicy | None = None, research_round: int = 0,
                       archive_evidence_ids: frozenset[str] | None = None) -> dict:
    """Select from a single consumer snapshot and retain the evidence behind each eligibility decision."""
    require_role(actor, Role.OPERATOR)
    if RunService(store).research_snapshot(actor, run) != snapshot or analysis["snapshot"] != asdict(snapshot):
        raise ValueError("Opportunity research requires this run's frozen metrics")
    metric = MetricService(store).read_snapshot(actor, snapshot)
    if metric["scope"]["cohort"] != "formal" or metric["scope"]["source_type"] != "consumer_web":
        raise ValueError("Target selection requires eligible consumer observations")
    policy = policy or OpportunityPolicy()
    topic, region = topic.strip()[:420], region.strip()[:80]
    service_terms = tuple(dict.fromkeys(value.strip()[:100] for value in service_terms[:10] if value.strip()))
    specified = specified_brand.strip()[:180] if specified_brand else None
    candidates, rows = _rank_candidates(analysis, set(metric["denominator_members"]), specified)
    specified_key = next((item["identity_key"] for item in candidates if normalized_name(specified or "") ==
                          normalized_name(item["name"])), None)
    if specified and specified_key is None:
        for key, entry in analysis.get("brand_analysis", {}).items():
            if any(normalized_name(specified) == normalized_name(alias) for alias in entry.get("aliases", ())):
                specified_key = key
                break
    if research_round not in (0, 1, 2):
        raise ValueError('Preliminary research permits at most two targeted retries')
    reads = _PreliminaryReads(store, actor, run, reader, policy.max_page_reads, research_round, archive_evidence_ids)
    with store.connection() as con:
        archived = [json.loads(row[0]) for row in con.execute(
            "SELECT payload FROM brand_candidates WHERE project_id=? AND json_extract(payload, '$.website_scope_state')='verified'",
            (actor.project_id,))]
    checked_candidates = []
    searches = 0
    partial_candidates = [item for item in candidates if 0 < item['observed_n'] < item['visibility']['sample_n']]
    partial_candidates.sort(key=lambda item: (-item['observed_n'], -item['visibility']['candidate_recommendation_n'], item['identity_key']))
    ordered = [*partial_candidates[:2], *candidates]
    unique = {}
    for item in ordered:
        unique.setdefault(item['identity_key'], item)
    ordered = list(unique.values())
    ordered = sorted(ordered, key=lambda item: item['identity_key'] != specified_key)
    shortlist = ordered[:policy.shortlist]
    for item in shortlist:
        name = item["name"]
        urls = item.pop("urls")
        previous = [row for row in archived if normalized_name(name) == normalized_name(row["name"])]
        known_hosts = {_host(row["website"]) for row in previous if row["website"]}
        for row in rows:
            for entry in (*row.get("panel", ()), *row.get("inline", ())):
                url = _public_url(entry.get("url") or "")
                if not url:
                    continue
                if _contains((entry.get("title") or "",), name) or _host(url) in known_hosts:
                    urls.setdefault(url, 1)
                elif row["observation_id"] in {m["observation_id"] for m in item["mentions"]}:
                    urls.setdefault(url, 3)
        for row in previous:
            for url in (row["website"], *row.get("supporting_urls", ())):
                if safe := _public_url(url):
                    urls.setdefault(safe, 2)
        pages = []
        seen = set()

        def inspect_url(url: str) -> None:
            if url in seen or len(seen) >= policy.pages_per_candidate:
                return
            seen.add(url)
            if records := reads.get(url):
                page = _inspect(actor, records, name, region, service_terms, known_hosts)
                pages.append(page)
                known_hosts.update(page.corroborated_hosts)
                if page.relation == 'official_site' and page.identity:
                    known_hosts.add(_host(page.snapshot.final_url))

        # Leave room for at least two official-search leads rather than filling the
        # candidate allowance with unrelated panels from a multi-brand answer.
        preliminary_limit = max(0, policy.pages_per_candidate - 2) if search else policy.pages_per_candidate
        preliminary = [url for url in urls if not search or urls[url] < 3]
        for url in sorted(preliminary, key=lambda value: (urls[value], value not in reads.pages))[:preliminary_limit]:
            inspect_url(url)
        if not any(page.relation == "official_site" for page in pages) and search and searches < policy.max_searches:
            query = " ".join(value for value in (name, region, service_terms[0] if service_terms else "", "官网") if value)
            searches += 1
            try:
                found = search(query)
            except (PermissionError, BudgetExceeded, ValueError, OSError):
                reads.events.append({"action": "search_company_website", "brand": name, "state": "unavailable"})
            else:
                reads.events.append({"action": "search_company_website", "brand": name, "state": "completed"})
                for url in found[:3]:
                    if safe := _public_url(url):
                        inspect_url(safe)
        # A branded article can link its actual home page even when its own
        # template omits ownership. Reading that linked page adds evidence; it
        # does not waive the title/footer or service checks.
        for page in list(pages):
            if page.relation == 'source_lead' and _contains(page.audit.checks['title'].values, name):
                for link in page.audit.checks['internal_links'].values:
                    if urlsplit(link).path in ('', '/') and (safe := _public_url(link)):
                        inspect_url(safe)
                        break
        for page in list(pages):
            if page.relation != "official_site":
                continue
            linked = page.audit.checks["internal_links"].values
            for link in linked:
                if not re.search(r"servic|practice|business|婚姻|家事|业务|服务|discipline", link, re.I):
                    continue
                if safe := _public_url(link):
                    inspect_url(safe)
        if known_hosts:
            pages = [_inspect(actor, (page.snapshot, page.ref), name, region, service_terms, known_hosts) for page in pages]
        for url in sorted(urls, key=lambda value: (urls[value], value not in reads.pages)):
            inspect_url(url)
        checked_candidates.append(_opportunity(item, pages, policy, region, item["identity_key"] == specified_key))
    for item in candidates:
        if "urls" in item:
            item.pop("urls")
            checked_candidates.append(_opportunity(item, [], policy, region, False))
    eligible = [(item, pages) for item, pages in checked_candidates if item["eligible"]]
    ranked = sorted(eligible, key=lambda row: (-(row[0]["conditional_score"] or 0), -row[0]["score_coverage"],
                                              row[0]["identity_key"]))
    desired = next(((item, pages) for item, pages in ranked if item["identity_key"] == specified_key), None) if specified else next(
        ((item, pages) for item, pages in ranked if item["potential_opportunities"]), None)
    competitors = [item for item, _ in eligible if not desired or item["identity_key"] != desired[0]["identity_key"]]
    competitors.sort(key=lambda item: (-item["visibility"]["recommendation_n"],
                                       -item["visibility"]["candidate_recommendation_n"], -item["observed_n"], item["identity_key"]))
    target = None
    if desired:
        selected, pages = desired
        observations = tuple(sorted(item["observation_id"] for item in selected["mentions"]))
        if pages and observations:
            pages = [page for page in pages if _host(page.snapshot.final_url) == _host(selected['website'])]
            original_website = next((page.snapshot.requested_url for page in pages
                                     if _public_url(page.snapshot.requested_url) == selected["website"]), None)
            brand = BrandCandidate(selected["name"], observations, original_website, "verified",
                                   tuple(page.snapshot.requested_url for page in pages), tuple(page.ref for page in pages), snapshot)
            ref = CaseService(store).record_candidate(actor, brand)
            target = {**json.loads(json.dumps(asdict(brand), ensure_ascii=False)), "ref": asdict(ref)}
    state = ("selected" if target else "verified_business_website_unconfirmed" if desired and not desired[0]["website"]
             else "specified_brand_no_observations" if desired else "no_evidenced_opportunity")
    from geo_insight.casework.competitor_comparison import compare_observed_brands
    comparisons = compare_observed_brands(store,actor,[item for item,_ in checked_candidates],
        metric['denominator_members'],target_name=(target or {}).get('name'),
        intents={row['observation_id']:row['intent'] for row in rows})
    return {"topic": topic, "mode": "specified_brand" if specified else "automatic", "target": target,
            'observation_comparisons': comparisons,
            'research_round': research_round,
            "selected_candidate": desired[0] if desired else None, "weights": policy.weights.copy(),
            "candidates": [item for item, _ in checked_candidates], "competitors": [
                {**item, "selection_reason": "业务服务已核验，按本次正向推荐及候选出现次数排序。"} for item in competitors[:3]],
            "research": {"events": reads.events, "search_status": "configured" if search else "provider_not_configured",
                         "web_reads_enabled": reader is not None}, "stop_reason": state}
