from dataclasses import asdict
from html import unescape
import json
import re
from urllib.parse import urlsplit

from geo_insight.agent.live import LiveSession

from geo_insight.analytics.comparison import BrandScope, comparison_report, redact_observation_text
from geo_insight.analytics.entities import normalized_name
from geo_insight.analytics.metrics import MetricService, _url_key
from geo_insight.delivery.business_findings import build_business_findings
from geo_insight.casework.acceptance import BrandCandidate, CaseService, DeliveryTargetConflict
from geo_insight.casework.diagnosis import Claim, DiagnosisInput, DiagnosisService
from geo_insight.casework.site_audit import SiteScope, audit_site
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.delivery.strategy import ScoringPolicy, StrategyCandidate, StrategyService
from geo_insight.delivery.live_content import generate_actions
from geo_insight.evidence.store import EvidenceStore
from geo_insight.security.egress import PublicSnapshot
from geo_insight.security.redaction import PRIVATE_CHAT, public_reference_url


def delivery_analysis(store: Store, actor: Actor, snapshot: Ref, key: str, research: dict, provenance: str,
                      brand_scopes: tuple[BrandScope, ...] = (), live_model: LiveSession | None = None) -> dict:
    metric = MetricService(store).read_snapshot(actor, snapshot)
    population = metric["denominator_members"] + metric["knowledge_members"]
    if not population:
        raise ValueError("Delivery requires observed samples")
    analysis = comparison_report(store, actor, snapshot, brand_scopes=brand_scopes)
    is_case = provenance != "fixture"
    target = (research['target_selection'].get('target') if 'target_selection' in research else
              _find_target(store, actor, snapshot, analysis, metric)) if is_case else None
    if target and not any(normalized_name(item.name) == normalized_name(target["name"]) for item in brand_scopes):
        scope = BrandScope(target["name"], website=target["website"], reference_pages=tuple(target["supporting_urls"]),
                           site_evidence=tuple(Ref(**item) for item in target["site_evidence"]))
        analysis = comparison_report(store, actor, snapshot, brand_scopes=(*brand_scopes, scope))
    topics = _topic_terms(" ".join(row["prompt"] for row in analysis["observations"]))
    captures = _read_captures(store, actor, metric, target, topics) if is_case else []
    site_pages = [page for page in captures if page["role"] == "verified_brand_website"]
    unknown = metric["unknown_members"]
    missing_page_evidence = not captures or any(
        item["requirement_id"] == "source_page_evidence" for item in research["gaps"]
    )
    groups = {}
    for group, column in (("recommendation", "denominator_members"), ("knowledge", "knowledge_members")):
        members = metric[column]
        groups[group] = {
            "sample_count": len(members), "members": members,
            "panel_checked_members": sorted(set(members) & set(metric["panel_checked_members"])),
            "inline_checked_members": sorted(set(members) & set(metric["inline_checked_members"])),
        }
    claims = [Claim("sample-groups", f"本次快照包含 {len(metric['denominator_members'])} 条推荐型和 "
                    f"{len(metric['knowledge_members'])} 条知识型观测。", "observation", (snapshot,))]
    if unknown:
        claims.append(Claim("unreviewed-recommendations", f"有 {len(unknown)} 条推荐型观测包含待复核标注。",
                            "gap", (snapshot,)))
    if missing_page_evidence:
        claims.append(Claim("uncaptured-source-pages", "研究仍缺少可关联到本次引用的独立网页证据。", "gap", (snapshot,)))
    claims.append(Claim("citation-coverage", f"已记录参考面板状态 {len(metric['panel_checked_members'])} 条，"
                        f"答内引用状态 {len(metric['inline_checked_members'])} 条。", "observation", (snapshot,)))
    if site_pages:
        url = public_reference_url(site_pages[0]["url"])
        claims.append(Claim("official-site-fields", f"目标官网 {url} 有已登记页面可供核对与改稿。",
                            "observation", (snapshot, Ref(**site_pages[0]["evidence"]))))
        claims.append(Claim("official-site-coverage", _website_coverage_statement(target, metric, groups),
                            "observation", (snapshot,)))
    mode = "brand" if target else "industry"
    diagnosis = DiagnosisService(store).build_diagnosis(
        actor, DiagnosisInput(snapshot, tuple(claims), mode, Ref(**target["ref"]) if target else None), [],
    )
    strategies = StrategyService(store)
    tasks = []
    by_claim = {item.claim_id: item for item in claims}

    def add_task(task_id, claim_id, object_label, owner, status, steps, prerequisites, outputs, acceptance, dependencies=(),
                 *, priority="P0", channel_url=None):
        claim = by_claim[claim_id]
        evidence = claim.evidence_refs
        decision = strategies.decide_strategy(actor, StrategyCandidate(
            f"{key}-{task_id.lower()}", {}, {"claim_evidence": "confirmed"}, steps=steps, owner_role=owner,
            acceptance=acceptance, gate_evidence={"claim_evidence": (diagnosis, *evidence)}), ScoringPolicy())
        ref = strategies.record_decision(actor, decision)
        tasks.append({"task_id": task_id, "claim_id": claim_id, "ref": asdict(ref), "diagnosis": asdict(diagnosis),
                      "diagnosis_basis": claim.statement, "evidence": [asdict(item) for item in evidence],
                      "object": object_label, "owner_role": owner, "state": status, "priority": priority, "fee_state": "unknown",
                      "steps": steps, "prerequisites": prerequisites, "dependencies": dependencies, "outputs": outputs,
                      "acceptance": acceptance, "gate": decision.gate, "score_kind": decision.score_kind,
                      "score_coverage": decision.coverage_weight, "preliminary_score": decision.preliminary_score,
                      "full_score": decision.full_score, "gate_reasons": decision.reasons,
                      **({"channel_url": channel_url} if channel_url else {})})

    if unknown:
        add_task("R01", "unreviewed-recommendations", "本次待复核的推荐型观测", "数据复核员", "awaiting_review",
                 ("从快照打开组成观测", "逐条核对实体、推荐理由、明确排名及原文位置", "提交复核并复算指标"), (),
                 ("带原文定位的审核记录", "复算快照"), ("原文可核查，每项比例保留分子分母与成员",))
    if missing_page_evidence:
        add_task("R02", "uncaptured-source-pages", "本次参考面板和答内来源页面", "信源研究员", "awaiting_evidence",
                 ("选取与推荐理由相关的引用", "在授权范围内独立读取原页", "核对页面是否支持对应主张"),
                 ("公开网页只读权限",), ("网页快照及主张关联",), ("引用线索、独立快照和事实核验记录均独立编号",))
    if target is None or not site_pages:
        add_task("R03", "sample-groups", "目标品牌与官网范围", "项目负责人", "awaiting_target",
                 ("复核推荐型表现与可核验的官网范围", "记录候选及确认依据", "确认目标后评估发布渠道和内容方向"),
                 ("已复核的品牌指标和目标官网证据",), ("目标范围及审批记录",),
                 ("目标与本次观测、可核验官网及项目权限关联",), tuple(task["task_id"] for task in tasks))
    else:
        url = public_reference_url(site_pages[0]["url"])
        add_task("M01", "official-site-coverage", url, "内容编辑", "awaiting_review",
                 ("从观察问题中选取主题，整理面向读者的检查清单", "以官网页面核对可公开的业务表述",
                  "提交正文和主张证据供专业复核"),
                 ("编辑权限", "栏目负责人确认主题", "专业审核"), ("待审文章", "主张证据清单"),
                 ("每条事实指向原文，发布入口和权限有记录",), priority="P1")
        add_task("M02", "official-site-fields", url, "网站编辑", "awaiting_review",
                 ("核对当前 Title、Meta、H1、正文及内链", "评审拟改内容及导航路径", "在预发环境核对修改前后差异"),
                 ("网站所有者授权", "策划和专业审核"), ("页面改稿", "前后对比原型"),
                 ("保留原页 SHA-256 及新旧字段，验证目标站内链接",), ("M01",), priority="P1")

    if live_model:
        urls = tuple(dict.fromkeys(url for page in [*(item["url"] for item in site_pages), *metric["pages"]]
                                   if (url := public_reference_url(page))))[:8]
        actions = generate_actions(live_model, snapshot.object_id, {item.claim_id: item.statement for item in claims},
                                   urls, research, target["name"] if target else None)
        for position, action in enumerate(actions, start=1):
            add_task(f"G{position:02d}", action.claim_id, action.title, action.owner, "awaiting_review",
                     tuple(action.steps), tuple(action.prerequisites), (action.output,), (action.acceptance,),
                     priority=action.priority, channel_url=action.channel_url)

    return {"snapshot": asdict(snapshot), "diagnosis": asdict(diagnosis),
            "business_findings": build_business_findings(store, actor, snapshot, analysis, captures),
            "diagnosis_detail": DiagnosisService(store).read(actor, diagnosis),
            "strategies": tasks, "target": target, "capture_pages": captures,
            "target_selection": research.get('target_selection'),
            "analysis": {"sample_groups": groups, "intent_groups": analysis["intent_groups"], "brands": analysis["entities"],
                         "brand_analysis": analysis["brand_analysis"], "domains": analysis["domains"],
                         "pages": analysis["pages"], "stability": analysis.get("stability_summary", analysis["similarity"]),
                         "source_groups": analysis.get("source_groups", {}),
                         "competitors": analysis.get("competitors"),
                         "observations": [{field: row[field] for field in (
                             "observation_id", "question_id", "group", "intent", "evidence", "reference_evidence",
                             "extraction_state",
                         )} for row in analysis["observations"]]},
            "research": {field: research.get(field) for field in ("stop_reason", "plan_version", "gaps", "selected_tools")}
            | ({field: research.get(field) for field in ("model", "summary")} if live_model else {}),
            "source_type": metric["scope"].get("source_type", "consumer_web")}


def read_business_findings(store: Store, actor: Actor, snapshot: Ref) -> dict:
    comparison = comparison_report(store, actor, snapshot)
    metric = MetricService(store).read_snapshot(actor, snapshot)
    topics = _topic_terms(" ".join(item["prompt"] for item in comparison["observations"]))
    captures = _read_captures(store, actor, metric, None, topics) if metric["scope"]["source_type"] != "fixture" else []
    return build_business_findings(store, actor, snapshot, comparison, captures)


def _hostname(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _website_coverage_statement(target: dict, metric: dict, groups: dict) -> str:
    host = _hostname(target["website"])
    hosts = {name: rates for name, rates in metric["domains"].items() if _hostname(f"https://{name}") == host}
    counts = {
        kind: len(set(groups["recommendation"][f"{kind}_checked_members"])
                  & set().union(*(data[kind]["numerator_members"] for data in hosts.values())))
        for kind in ("panel", "inline")
    }
    return (f"目标官网在推荐型已检查样本中，面板可定位 {counts['panel']}/{len(groups['recommendation']['panel_checked_members'])}，"
            f"答内可定位 {counts['inline']}/{len(groups['recommendation']['inline_checked_members'])}。")


def _find_target(store: Store, actor: Actor, snapshot: Ref, analysis: dict, metric: dict) -> dict | None:
    cases = CaseService(store)
    direct = cases.delivery_targets(actor, snapshot)
    if len(direct) == 1:
        key, candidate = direct[0]
        return {**candidate, "ref": asdict(Ref(actor.project_id, "brand_candidate", key, 1))}
    if direct:
        return None
    with store.connection() as con:
        rows = con.execute("""SELECT candidate_id, payload FROM brand_candidates WHERE project_id=?
                           AND json_extract(payload, '$.website_scope_state')='verified' ORDER BY rowid""",
                           (actor.project_id,)).fetchall()
    transferable = {}
    mentions = {}
    for row in analysis["observations"]:
        if row["group"] != "recommendation":
            continue
        for entity in row["entities"]:
            if entity["anchor_matches_original"]:
                mentions.setdefault(normalized_name(entity["name"]), set()).add(row["observation_id"])
    observed_urls = {_url_key(url) for url in metric["pages"]}
    for row in rows:
        candidate = json.loads(row["payload"])
        scope_key = (normalized_name(candidate["name"]), _url_key(candidate["website"]))
        if (metric["scope"].get("collection_run_id") and normalized_name(candidate["name"]) in mentions
              and any(_url_key(url) in observed_urls for url in [candidate["website"], *candidate["supporting_urls"]])):
            transferable[scope_key] = candidate
    if len(transferable) != 1:
        return None

    # Rebind a previously confirmed site only when this run actually names the brand and cites a confirmed page.
    candidate = next(iter(transferable.values()))
    try:
        cases.record_candidate(actor, BrandCandidate(
            candidate["name"], tuple(sorted(mentions[normalized_name(candidate["name"])])), candidate["website"], "verified",
            tuple(candidate["supporting_urls"]), tuple(Ref(**item) for item in candidate["site_evidence"]), snapshot,
        ), selection="reuse")
    except DeliveryTargetConflict:
        return None
    selected = cases.current_delivery_target(actor, snapshot)
    if selected is None:
        return None
    key, resolved = selected
    return {**resolved, "ref": asdict(Ref(actor.project_id, "brand_candidate", key, 1))}


def _topic_terms(text: str) -> set[str]:
    terms = set()
    for segment in re.findall(r"[\u3400-\u9fff]+|[a-zA-Z]{3,}", text.casefold()):
        if segment.isascii():
            terms.add(segment)
        else:
            terms.update(segment[index:index + 2] for index in range(len(segment) - 1))
    return terms


def _read_captures(store: Store, actor: Actor, metric: dict, target: dict | None, topics: set[str]) -> list[dict]:
    observed = {_url_key(url) for url in metric["pages"]}
    originals = {item["object_id"] for item in target["site_evidence"]} if target else set()
    trusted_site_urls = {target["website"], *target["supporting_urls"]} if target else set()
    trusted_host = _hostname(target["website"]) if target else None
    with store.connection() as con:
        rows = con.execute("""SELECT raw_digest, requested_url, final_url, media_type
                              FROM public_source_reads WHERE project_id=? ORDER BY requested_url, raw_digest""",
                           (actor.project_id,)).fetchall()
    result = []
    for row in rows:
        requested, final = row["requested_url"], row["final_url"]
        if PRIVATE_CHAT.search(requested) or PRIVATE_CHAT.search(final) or not _url_key(requested) or not _url_key(final):
            continue
        official = (row["raw_digest"] in originals and requested in trusted_site_urls and
                    _hostname(final) == trusted_host and _hostname(requested) == trusted_host)
        if not official and not ({_url_key(requested), _url_key(final)} & observed):
            continue
        ref = Ref(actor.project_id, "raw_evidence", row["raw_digest"], 1)
        try:
            raw = EvidenceStore(store).read_raw(actor, ref)
        except (ValueError, OSError):
            continue
        if not raw.strip():
            continue
        entry = {"url": requested, "final_url": final, "evidence": asdict(ref),
                 "role": "verified_brand_website" if official else "independent_citation_capture"}
        if official:
            hosts = frozenset(urlsplit(url).hostname for url in (requested, final))
            audit = audit_site(actor, SiteScope(actor.project_id, target["name"], hosts, (requested,)),
                               [PublicSnapshot(requested, final, raw, row["media_type"], 200, ())]).pages[0]
            fields = {}
            for field in ("title", "h1", "h2", "body", "meta_description", "internal_links"):
                fields[field] = [redact_observation_text(value, 600) for value in audit.checks[field].values]
            plain = unescape(raw.decode("utf-8", errors="replace"))
            anchors = [(field, value) for field in ("h1", "title", "h2", "body") for value in fields[field]
                       if 3 <= len(value) <= 160 and value in plain and "<" not in value and "://" not in value]
            anchors.sort(key=lambda item: -len(_topic_terms(item[1]) & topics))
            entry["anchors"] = list(dict.fromkeys(value for _, value in anchors))[:3]
            entry["anchor"] = entry["anchors"][0] if entry["anchors"] else None
            entry["focus_score"] = len(_topic_terms(entry["anchor"] or "") & topics)
            entry["fields"] = fields
            entry["field_states"] = {field: audit.checks[field].state for field in fields}
        result.append(entry)
    if target:
        result.sort(key=lambda item: (
            item["role"] != "verified_brand_website",
            not bool(item.get("anchor")),
            -item.get("focus_score", 0),
            item["url"] != target["website"],
            item["url"], item["evidence"]["object_id"],
        ))
    return result
