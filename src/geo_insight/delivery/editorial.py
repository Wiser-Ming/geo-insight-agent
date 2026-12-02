"""Deterministic, evidence-bound editorial composition for delivery drafts.

Every factual sentence in a draft is registered as a :class:`FactBinding` whose
anchor is taken verbatim from a registered original document.  Prose that is
advice rather than a factual assertion carries no binding, so claim
verification can tell the two apart.  Nothing here calls a model: the module is
the offline baseline that a model-backed writer must at least match.
"""

from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit

from geo_insight.delivery.artifacts import DraftText, FactBinding
from geo_insight.core.access import Ref
from geo_insight.security.redaction import public_reference_url


def compose_business_copy(goal: str, legal_service: bool) -> list[dict]:
    """Write preparatory content that does not assert facts about an unconfirmed provider."""
    if legal_service:
        title = "第一次咨询离婚律师前，可以先准备这五件事"
        body = [
            ("列出这次最想解决的问题", "把财产、子女安排和沟通进展分开列。先写最着急的一件事，让第一次咨询有明确重点。"),
            ("整理已有材料", "按时间整理现有材料，并记下还缺什么。先确认提交范围和安全交付方式，再提供与咨询相关的资料。"),
            ("核对对接人及服务范围", "确认对接律师的姓名、所属机构和执业信息。询问哪些工作包含在当前服务中，哪些需要另行确认。"),
            ("把费用问题问清楚", "请对方说明费用按哪些工作计取、是否另有可能产生的支出、如何取得书面说明。根据本次咨询范围核对答复。"),
            ("约定咨询后的下一步", "记录后续需要准备的材料、应联系的人和反馈时间。双方确认后，再决定是否进入委托流程。"),
        ]
        video = ("【开场】第一次咨询离婚律师，先把要问的问题写下来。\n"
                 "【镜头一】把主要问题和材料分成两张清单。画面只放空白模板。\n"
                 "【镜头二】核对执业信息，问清服务边界和费用说明，记下需要补的材料。\n"
                 "【结尾】约定下一次沟通时间。字幕提示按个人实际情况准备，发布前交专业审核。")
        website = ("【拟放位置】家事服务页的咨询流程之后、预约入口之前。\n"
                   "【建议标题】第一次家事咨询，怎么准备？\n"
                   "【建议正文】请先写下希望解决的问题、现有材料和想确认的服务范围。"
                   "预约前可询问材料的提交方式及费用如何说明。\n"
                   "【上线前核对】填入已确认的承办团队、执业公示、审核人、更新日期和真实预约链接。")
    else:
        title = f"「{goal[:36]}」决策前可以怎样准备"
        body = [
            ("先写下目标和约束", "用几句话说明最重要的需求、时间和可接受范围，把必需条件与可协商条件分开。"),
            ("向提供方核对实际交付", "请提供方说明能完成哪些工作、对应责任人与交付方式。记录书面说明及需要进一步确认的部分。"),
            ("比较依据并约定下一步", "逐项核对公开来源、更新时间及适用范围。把费用、审核和后续沟通方式单独确认，再做选择。"),
        ]
        video = ("【开场】选择前先记下你最想解决的一件事。\n【演示】把需求、证据和待确认事项列为三栏，"
                 "逐项询问服务范围、交付方式及需要另行说明的费用。\n【结尾】留下还需核验的来源及下一次沟通安排。")
        website = ("【拟放位置】目标服务页的介绍与联系入口之间。\n【建议标题】开始前请确认这些信息。\n"
                   "【建议正文】先说明希望解决的问题、已有资料和时间要求。提供方确认后再安排下一步。\n"
                   "【上线前核对】补齐当前页面地址、负责人、依据与有效联系入口。")
    return [
        {"kind": "article", "title": title, "body": "\n\n".join(f"## {heading}\n{text}" for heading, text in body),
         "state": "pending_review", "origin": "editorial_rules"},
        {"kind": "video", "title": "短视频脚本", "body": video, "state": "pending_review", "origin": "editorial_rules"},
        {"kind": "website_outline", "title": "官网候选文案", "body": website,
         "state": "pending_review", "origin": "editorial_rules"},
    ]


@dataclass(frozen=True)
class ObservedQuestion:
    question_id: str
    observation_id: str
    group: str
    intent: str
    evidence: dict

    @property
    def label(self) -> str:
        return f"{self.question_id}（{self.group}／{self.intent}）"


@dataclass
class _Ledger:
    """Collects fact bindings and hands back inline source markers."""

    items: list[FactBinding]
    _seen: dict

    def __init__(self) -> None:
        self.items = []
        self._seen = {}

    def add(self, statement: str, evidence: dict, anchor: str) -> str:
        ref = Ref(**evidence)
        key = (ref.project_id, ref.object_id, anchor)
        marker = self._seen.get(key)
        if marker is None:
            marker = len(self.items) + 1
            self._seen[key] = marker
            self.items.append(FactBinding(f"source-{marker}", statement, ref, anchor))
        return f"（来源 {marker}）"


def _clean(text: str) -> str:
    return " ".join(str(text).split())


_BOILERPLATE = ("浏览器版本", "请使用这些浏览器", "版权所有", "ICP备", "网站地图", "javascript",
                "Chrome", "Firefox", "Safari", "IE9", "IE11", "扫一扫", "二维码", "微信公众号", "订阅我们")


def _usable(value: str) -> bool:
    """Drop page chrome that has no editorial value in a published article."""
    text = _clean(value)
    return bool(text) and len(text) >= 5 and not any(token in text for token in _BOILERPLATE)


def _quotable(value: str) -> bool:
    text = _clean(value)
    return _usable(text) and not any(token in text for token in ("|", "·"))


def quotable_anchors(anchors) -> list[str]:
    """Return the captured page text that can be quoted in a published draft."""
    return [anchor for anchor in anchors if _quotable(anchor)]


def _heading_ok(value: str) -> bool:
    text = _clean(value)
    return (4 <= len(text) <= 48 and not any(token in text for token in ("|", "·"))
            and not any(token in text for token in _BOILERPLATE))


def _excerpt(values, limit: int = 3) -> list[str]:
    return [value for value in dict.fromkeys(_clean(item) for item in values) if _usable(value)][:limit]


def _topic_list(intents: list[str]) -> list[str]:
    return [item for item in dict.fromkeys(_clean(value) for value in intents) if item][:5]


_GENERIC_TOPICS = {"综合选择", "口碑与选择"}


def _topic_label(topics: list[str]) -> str:
    if topics and topics[0] not in _GENERIC_TOPICS:
        return topics[0]
    return "服务信息"


def _site_sections(brand: str, fields: dict, topics: list[str]) -> list[tuple[str, str]]:
    """Turn the audited page fields into page-level section suggestions."""
    sections = []
    h1 = [value for value in _excerpt(fields.get("h1", ())) if _heading_ok(value)][:1]
    body = _excerpt(fields.get("body", ()), 2)
    if h1 or body:
        text = "。".join([*h1, *body])
        sections.append(("服务与适用范围", text.rstrip("。") + "。"))
    for topic in topics:
        covered = any(topic in value for value in [*fields.get("h1", ()), *fields.get("h2", ()), *fields.get("body", ())])
        sections.append((topic, "本节说明" + ("沿用官网已有表述，补充日期、适用条件和核对入口。"
                                             if covered else "本次归档页面尚未见到对应表述，需在取得业务确认后补充。")))
    return sections


def compose_content_article(*, brand: str, url: str, questions: list[ObservedQuestion],
                            mentions: list[dict], site_fields: dict, site_anchors: list[str],
                            site_evidence: dict, intents: list[str],
                            known_limits: list[str]) -> tuple[DraftText, tuple[FactBinding, ...]]:
    """Compose the full research article draft and its fact bindings."""
    ledger = _Ledger()
    topics = _topic_list(intents)
    topic_label = _topic_label(topics)
    title = (f"{brand}：{topic_label}核对与咨询准备" if topic_label == "服务信息"
             else f"{brand}：{topic_label}的公开信息核对与咨询准备")
    summary = (f"依据本次冻结的 {len(questions)} 个研究问题与已归档的官网页面，整理可核对的信息、"
               f"待确认事项和咨询准备步骤。")

    opening = [
        f"在准备咨询之前，先弄清要问什么、哪些信息已经公开、哪些仍需确认，通常比直接索要结论更有用。",
        f"本文把{brand}本次研究中出现的问题、回答里可见的品牌片段，以及官网已归档页面的文字放在一起，",
        "并标明哪些内容已经核对、哪些仍待补充。文章为研究草稿，发布前须经业务与专业审核。",
    ]
    parts = ["\n\n".join(opening)]

    parts.append("## 本次研究的用户问题")
    parts.append("下列问题编号来自本次冻结的问题集；问题原文随观测原件归档，可在证据链中核对，"
                 "报告不复制可能含私人信息的原文。")
    lines = []
    for question in questions[:8]:
        statement = f"本次观测 {question.observation_id} 对应冻结问题 {question.question_id}。"
        marker = ledger.add(statement, question.evidence, question.observation_id)
        lines.append(f"- {statement}{marker}（{question.group}／{question.intent}）")
    parts.append("\n".join(lines))

    parts.append("## 回答中可见的品牌片段")
    if mentions:
        parts.append("下列片段来自本次观测回答原文，仅说明文字中出现过该名称，不代表平台推荐结论。")
        rows = []
        for mention in mentions[:6]:
            name = _clean(mention["name"])
            observation = _clean(mention.get("observation_id") or "")
            statement = (f"本次观测 {observation} 的回答原文中包含「{name}」。" if observation
                         else f"本次一条观测的回答原文中包含「{name}」。")
            rows.append(f"- {statement}{ledger.add(statement, mention['evidence'], name)}")
        parts.append("\n".join(rows))
    else:
        parts.append("本次已复核观测中未记录到该品牌的实体片段；相关标注仍待审核，不能据此推断平台一定不会展示该品牌。")

    parts.append("## 官网已归档信息")
    anchors = quotable_anchors(site_anchors)
    if anchors:
        rows = [f"- 已归档的官网页面包含文字「{_clean(anchor)}」。"
                f"{ledger.add(f'已归档的官网页面包含文字「{_clean(anchor)}」。', site_evidence, _clean(anchor))}"
                for anchor in anchors[:4]]
        parts.append("\n".join(rows))
    else:
        parts.append("已归档页面未取得可引用的正文片段，需补充页面原件后再组织内容。")
    state_lines = []
    for field, label in (("title", "Title"), ("meta_description", "Meta Description"), ("h1", "H1"),
                         ("h2", "H2"), ("body", "正文"), ("internal_links", "内链")):
        values = [value for value in site_fields.get(field, ()) if _clean(value)]
        state_lines.append(f"- {label}：{'已取得 ' + str(len(values)) + ' 项' if values else '未取得'}")
    parts.append("字段检查结果：\n" + "\n".join(state_lines))

    parts.append("## 建议的页面主题与信息结构")
    structure = _site_sections(brand, site_fields, topics)
    parts.append("\n".join(f"- {heading}：{text}" for heading, text in structure))

    parts.append("## 常见问题")
    faq = _faq(brand, topics or ["综合选择"], site_fields)
    parts.append("\n\n".join(f"**{question}**\n{answer}" for question, answer in faq))

    parts.append("## 发布前必须核对")
    limits = list(known_limits)
    limits.extend([
        "本文事实仅覆盖已归档页面与本次观测，未取得的官网页面、收费与资质信息仍属未知。",
        "品牌与竞品标注的审核状态独立于本文，未完成审核的标注不得直接用于对外表述。",
        "所有法律或其他专业表述须由相应专业人士复核，AI 辅助检查不等于专业审核。",
    ])
    parts.append("\n".join(f"- {item}" for item in dict.fromkeys(limits)))

    parts.append("## 参考来源")
    parts.append(_sources(ledger.items, url))

    text = DraftText(title, summary, "\n\n".join(parts))
    return text, tuple(ledger.items)


def compose_website_draft(*, brand: str, page_url: str, questions: list[ObservedQuestion],
                          site_fields: dict, site_anchors: list[str], site_evidence: dict,
                          intents: list[str], internal_links: list[str]) -> tuple[DraftText, tuple[FactBinding, ...]]:
    """Compose the page-level rewrite draft for the captured brand website."""
    ledger = _Ledger()
    topics = _topic_list(intents)
    topic_label = _topic_label(topics)
    title = f"{brand}{topic_label}说明与咨询准备"
    summary = "页面级改稿：说明服务范围、适用问题、咨询准备与常见问题，并给出站内导航入口。"
    h1 = f"{brand}{topic_label}与咨询准备"
    anchors = quotable_anchors(site_anchors)
    if anchors:
        lead = "。".join(_clean(anchor).rstrip("。") for anchor in anchors[:2]) + "。"
    else:
        lead = "本页说明服务范围与咨询准备事项，具体内容以取得业务确认后的表述为准。"
    rows = [f"- 已归档的官网页面包含文字「{_clean(anchor)}」。"
            f"{ledger.add(f'已归档的官网页面包含文字「{_clean(anchor)}」。', site_evidence, _clean(anchor))}"
            for anchor in anchors[:3]]
    parts = [lead, "## 服务范围", "\n".join(rows) if rows else "页面原文暂缺，需补充后再发布。"]
    parts.append("## 适用问题")
    parts.append("本页面向本次研究中出现的以下搜索意图：\n" + "\n".join(
        f"- {item}" for item in (topics or ["综合服务信息"])))
    parts.append("## 咨询前准备")
    parts.append("建议按事项、时间线和资料来源列出一页清单，并写明希望确认的问题。"
                 "材料提交方式与办理条件以机构正式答复为准。")
    faq = _faq(brand, topics or ["综合选择"], site_fields)
    parts.append("## 常见问题")
    parts.append("\n\n".join(f"**{question}**\n{answer}" for question, answer in faq))
    parts.append("## 站内相关入口")
    parts.append("\n".join(f"- [站内页面]({link})" for link in internal_links[:5]))
    parts.append("## 来源")
    parts.append(_sources(ledger.items, page_url))
    text = DraftText(title, summary, "\n\n".join(parts), h1=h1, faq=faq, internal_links=tuple(internal_links[:5]),
                     structured_data={"@type": "WebPage", "name": title, "description": summary})
    return text, tuple(ledger.items)


def _faq(brand: str, topics: list[str], fields: dict) -> tuple[tuple[str, str], ...]:
    faq = []
    for topic in topics[:3]:
        covered = any(topic in value for value in [*fields.get("h1", ()), *fields.get("h2", ()),
                                                   *fields.get("body", ())])
        faq.append((f"关于{topic}，应该先核对什么？",
                    ("官网已有对应说明，可先核对页面上的业务范围、适用条件和日期，再确认未写明的部分。"
                     if covered else
                     "本次归档页面未见到对应表述，建议先向机构确认适用条件、办理流程和所需材料，再形成自己的判断。")))
    faq.append(("在哪里核对品牌公开信息？",
                f"可从{brand}官网的服务说明与站内导航开始，核对页面标题、业务范围与更新日期；"
                "本文涉及的官网页面均已归档并记录哈希。"))
    return tuple(faq)


def _sources(facts: tuple[FactBinding, ...], page_url: str) -> str:
    lines = [f"[{index}] 观测或页面原件 {fact.evidence.kind}:{fact.evidence.object_id[:12]}…"
             for index, fact in enumerate(facts, start=1)]
    if page_url:
        lines.append(f"页面：{public_reference_url(page_url)}")
    return "\n".join(lines)


def observed_channels(*, target: dict | None, analysis: dict) -> list[dict]:
    """Describe observed third-party sources without asserting publishability."""
    entries = []
    brand_host = _hostname(target["website"]) if target else None
    pages_by_host: dict[str, str] = {}
    for page in analysis.get("pages", {}).values():
        host = _hostname(page.get("url", ""))
        if host and host not in pages_by_host:
            pages_by_host[host] = page["url"]
    evidence_by_host: dict[str, list[dict]] = {}
    for row in analysis.get("observations", ()):
        for field in ("panel", "inline"):
            for item in row.get(field, ()):
                host = _hostname(item.get("url") or "")
                if host:
                    ref = row.get("reference_evidence") or row.get("evidence")
                    if ref:
                        evidence_by_host.setdefault(host, []).append(ref)
    for domain, rates in sorted(analysis.get("domains", {}).items()):
        if not domain or domain == brand_host:
            continue
        panel = rates.get("panel") or {}
        inline = rates.get("inline") or {}
        panel_count = len(panel.get("numerator_members") or ())
        inline_count = len(inline.get("numerator_members") or ())
        if not panel_count and not inline_count:
            continue
        seen: set[tuple] = set()
        evidence = []
        for ref in evidence_by_host.get(domain, ()):
            key = (ref.get("kind"), ref.get("object_id"))
            if key not in seen:
                seen.add(key)
                evidence.append(ref)
        entries.append({
            "channel_id": "observed-" + sha256(domain.encode()).hexdigest()[:16],
            "platform": domain,
            "channel_role": "observed_source",
            "public_entry": public_reference_url(pages_by_host.get(domain) or "") or None,
            "publisher_entry": None,
            "publisher_entry_state": "not_available",
            "submission_method": None,
            "state": "reference_only",
            "platform_state": "unknown",
            "project_state": "not_applicable",
            "publish_candidate": False,
            "missing_checks": [],
            "denied_checks": [],
            "checks": {},
            "conditions": [],
            "fee_state": "unknown",
            "fee": {"state": "unknown", "kind": "unknown", "currency": None, "minimum_minor": None,
                    "maximum_minor": None, "unit": None, "evidence": None, "checked_at": None,
                    "expires_at": None, "conditions": []},
            "account_requirement": "账号类型与访问权限未核验",
            "owner_role": "平台内容运营/账号所有者",
            "prerequisites": ("平台公开规则与账号类型", "书面发布授权", "专业审核"),
            "blockers": ["publisher_entry_unknown", "account_access_unknown", "owner_authorization_unknown"],
            "content_types": (),
            "steps": ("核对平台公开的内容规则与账号类型", "如平台允许且获得书面授权，再评估在该平台发布的可信度"),
            "evidence": evidence[:5],
            "coverage": {"panel_numerator": panel_count, "panel_denominator": len(panel.get("denominator_members") or ()),
                         "inline_numerator": inline_count, "inline_denominator": len(inline.get("denominator_members") or ())},
            "recommendation_basis": (f"在本次推荐型观测的参考面板中出现 {panel_count} 条、答内引用 {inline_count} 条；"
                                     "该域名只作为实际被展示的来源记录，未验证可发布性与账号资格。"),
        })
    return entries


def _hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""
