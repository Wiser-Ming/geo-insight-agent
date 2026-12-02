"""数据模型：资料目录条目、来源证据、GEO 知识卡。"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

CardKind = Literal["concept", "method", "metric", "finding"]

KIND_LABELS = {
    "concept": "专业概念",
    "method": "GEO 方法",
    "metric": "评价指标",
    "finding": "研究发现",
}

CATEGORY_LABELS = {
    "content_marketing": "内容营销",
    "website_diagnosis": "官网诊断",
    "source_channel": "信源与渠道",
    "measurement": "测量与评估",
    "general": "通用",
}

DOC_TYPE_LABELS = {
    "paper": "学术论文",
    "official_guide": "官方指南",
    "industry_report": "行业报告",
    "whitepaper": "白皮书",
    "article": "公开文章",
    "training": "培训资料",
}


def source_id_from_uri(uri: str | None) -> str:
    match = re.fullmatch(r"geo-kb://([A-Za-z0-9_-]+)", uri or "")
    return match[1] if match else ""


class SourceEntry(BaseModel):
    """catalog/sources.json 中的一条资料。"""

    source_id: str
    title: str
    path: str | None = None
    url: str | None = None
    doc_type: str = "article"
    language: str = "en"
    year: int | None = None
    publisher: str = ""
    visibility: str = "public"
    llm_extraction: bool = True
    license: str = ""
    notes: str = ""
    sha256: str | None = None


class Provenance(BaseModel):
    """知识卡引用的原始证据定位。"""

    source_id: str
    document_title: str = ""
    document_uri: str = ""
    chunk_id: str
    page_numbers: list[int] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)
    quote: str


class GeoCard(BaseModel):
    """结构化 GEO 知识条目，每条必须绑定可回查的原文片段。"""

    card_id: str
    kind: CardKind
    category: str = "general"
    title: str
    summary: str
    principle: str = ""
    steps: list[str] = Field(default_factory=list)
    scenarios: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    sources: list[Provenance] = Field(default_factory=list)
    status: str = "extracted_unreviewed"
    model: str = ""
    prompt_version: str = ""
    language: str = "zh"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def merge(self, other: "GeoCard") -> "GeoCard":
        """合并同一 (kind, title) 的知识卡，保留并集与更完整的描述。"""
        seen_chunks = {(p.chunk_id, p.quote) for p in self.sources}
        sources = list(self.sources)
        for prov in other.sources:
            if (prov.chunk_id, prov.quote) not in seen_chunks:
                sources.append(prov)
                seen_chunks.add((prov.chunk_id, prov.quote))

        def union(left: list[str], right: list[str]) -> list[str]:
            out: list[str] = []
            for item in [*left, *right]:
                text = item.strip()
                if text and text not in out:
                    out.append(text)
            return out

        def longer(left: str, right: str) -> str:
            return left if len(left) >= len(right) else right

        return self.model_copy(
            update={
                "summary": longer(self.summary, other.summary),
                "principle": longer(self.principle, other.principle),
                "steps": union(self.steps, other.steps),
                "scenarios": union(self.scenarios, other.scenarios),
                "preconditions": union(self.preconditions, other.preconditions),
                "required_evidence": union(self.required_evidence, other.required_evidence),
                "metrics": union(self.metrics, other.metrics),
                "platforms": union(self.platforms, other.platforms),
                "risks": union(self.risks, other.risks),
                "limitations": union(self.limitations, other.limitations),
                "tags": union(self.tags, other.tags),
                "sources": sources,
            }
        )


def normalize_title(title: str) -> str:
    return re.sub(r"[\s\W_]+", "", title.lower(), flags=re.UNICODE)


def card_id_for(kind: str, title: str) -> str:
    digest = hashlib.sha256(f"{kind}|{normalize_title(title)}".encode("utf-8")).hexdigest()
    return digest[:16]


def card_document_uri(card: GeoCard) -> str:
    return f"geo-card://{card.kind}/{card.card_id}"


def render_card_markdown(card: GeoCard) -> str:
    """把知识卡渲染为可检索、可人工阅读的 Markdown。"""
    lines = [
        f"# {card.title}",
        "",
        f"- 类型：{KIND_LABELS.get(card.kind, card.kind)}",
        f"- 分类：{CATEGORY_LABELS.get(card.category, card.category)}",
        f"- 状态：{card.status}",
        "",
        f"**摘要**：{card.summary}",
    ]

    def block(label: str, values: list[str], *, numbered: bool = False) -> None:
        if not values:
            return
        lines.extend(["", f"**{label}**："])
        for index, value in enumerate(values, start=1):
            lines.append(f"{index}. {value}" if numbered else f"- {value}")

    if card.principle:
        lines.extend(["", f"**方法原理**：{card.principle}"])
    block("实施步骤", card.steps, numbered=True)
    block("适用场景", card.scenarios)
    block("前置条件", card.preconditions)
    block("企业证据要求", card.required_evidence)
    block("评价指标", card.metrics)
    block("适用平台", card.platforms)
    block("风险", card.risks)
    block("研究局限", card.limitations)
    if card.tags:
        lines.extend(["", "**标签**：" + "、".join(card.tags)])
    if card.sources:
        lines.extend(["", "**证据**："])
        for prov in card.sources:
            pages = f" p.{prov.page_numbers}" if prov.page_numbers else ""
            headings = " / ".join(prov.headings) if prov.headings else ""
            lines.append(f"- {prov.source_id}{pages} {headings}：{prov.quote}")
    return "\n".join(lines).strip() + "\n"
