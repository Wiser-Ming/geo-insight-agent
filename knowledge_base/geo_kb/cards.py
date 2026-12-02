"""GEO 知识卡仓库：JSONL 为事实来源，Markdown 供人工审阅，haiku.rag 负责检索。"""
from __future__ import annotations

import json
from pathlib import Path

from geo_kb.engine import open_cards
from geo_kb.models import (
    CATEGORY_LABELS,
    KIND_LABELS,
    GeoCard,
    card_document_uri,
    card_id_for,
    normalize_title,
    render_card_markdown,
)
from geo_kb.settings import CARDS_JSONL, WIKI_DIR
from geo_kb.textutil import slugify


def load_cards() -> list[GeoCard]:
    if not CARDS_JSONL.exists():
        return []
    cards = []
    for line in CARDS_JSONL.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cards.append(GeoCard.model_validate(json.loads(line)))
    return sorted(cards, key=lambda card: (card.kind, card.title))


def save_cards(cards: list[GeoCard]) -> None:
    CARDS_JSONL.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(cards, key=lambda card: (card.kind, card.title))
    lines = [json.dumps(card.model_dump(), ensure_ascii=False) for card in ordered]
    CARDS_JSONL.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def merge_cards(existing: list[GeoCard], incoming: list[GeoCard]) -> list[GeoCard]:
    """按 (kind, 归一化标题) 合并，保留多来源证据。"""
    index: dict[tuple[str, str], GeoCard] = {
        (card.kind, normalize_title(card.title)): card for card in existing
    }
    for card in incoming:
        key = (card.kind, normalize_title(card.title))
        if key in index:
            index[key] = index[key].merge(card)
        else:
            index[key] = card
    return list(index.values())


def rebuild_cards(new_cards: list[GeoCard], *, replace_source: str | None = None) -> list[GeoCard]:
    """把新抽取结果合并进卡片库；replace_source 用于重跑单篇时替换其旧证据。"""
    existing = load_cards()
    if replace_source:
        kept = []
        for card in existing:
            sources = [prov for prov in card.sources if prov.source_id != replace_source]
            if sources:
                kept.append(card.model_copy(update={"sources": sources}))
        existing = kept
    merged = merge_cards(existing, new_cards)
    merged = [card for card in merged if card.sources]
    save_cards(merged)
    return merged


async def sync_card_index(cards: list[GeoCard]) -> dict:
    """把知识卡写入独立的 haiku.rag 库，供语义检索；删除已不存在的旧卡。"""
    stats = {"created": 0, "updated": 0, "deleted": 0}
    wanted = {card_document_uri(card): card for card in cards}
    async with open_cards(create=True) as rag:
        existing = {doc.uri: doc for doc in await rag.list_documents() if (doc.uri or "").startswith("geo-card://")}
        for uri, card in wanted.items():
            content = render_card_markdown(card)
            metadata = {
                "card_id": card.card_id,
                "kind": card.kind,
                "category": card.category,
                "language": card.language,
                "source_ids": sorted({prov.source_id for prov in card.sources}),
            }
            doc = existing.get(uri)
            if doc is None:
                await rag.create_document(
                    content=content,
                    uri=uri,
                    title=card.title,
                    metadata=metadata,
                    format="md",
                )
                stats["created"] += 1
            else:
                await rag.update_document(
                    document_id=doc.id,
                    content=content,
                    title=card.title,
                    metadata=metadata,
                )
                stats["updated"] += 1
        for uri, doc in existing.items():
            if uri not in wanted:
                await rag.delete_document(doc.id)
                stats["deleted"] += 1
    return stats


def render_wiki(cards: list[GeoCard]) -> int:
    """生成可直接浏览（Obsidian 兼容）的知识页与索引。"""
    if WIKI_DIR.exists():
        for old in WIKI_DIR.rglob("*.md"):
            old.unlink()
    WIKI_DIR.mkdir(parents=True, exist_ok=True)

    written = 0
    groups: dict[str, list[GeoCard]] = {}
    for card in cards:
        folder = WIKI_DIR / card.kind
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"{slugify(card.title, 60)}-{card.card_id}.md"
        body = [
            "---",
            f"card_id: {card.card_id}",
            f"kind: {card.kind}",
            f"category: {card.category}",
            f"status: {card.status}",
            f"source_ids: [{', '.join(sorted({prov.source_id for prov in card.sources}))}]",
            "---",
            "",
            render_card_markdown(card),
            "",
            "## 回查命令",
            "",
            "```powershell",
            f"geo-kb card {card.card_id}",
            *[f"geo-kb chunk {prov.chunk_id}" for prov in card.sources[:3]],
            "```",
        ]
        (folder / filename).write_text("\n".join(body), encoding="utf-8")
        groups.setdefault(card.kind, []).append(card)
        written += 1

    index_lines = [
        "# GEO 专业知识库 · 知识卡索引",
        "",
        f"共 {len(cards)} 条，按类型分组。每条均绑定原文来源、章节与页码。",
        "",
    ]
    for kind in ("method", "concept", "metric", "finding"):
        items = sorted(groups.get(kind, []), key=lambda card: card.title)
        if not items:
            continue
        index_lines.extend([f"## {KIND_LABELS[kind]}（{len(items)}）", ""])
        for card in items:
            rel = f"{card.kind}/{slugify(card.title, 60)}-{card.card_id}.md"
            source_ids = ", ".join(sorted({prov.source_id for prov in card.sources}))
            index_lines.append(f"- [{card.title}]({rel}) — {card.summary[:90]}（来源：{source_ids}）")
        index_lines.append("")
    (WIKI_DIR / "INDEX.md").write_text("\n".join(index_lines), encoding="utf-8")
    return written


def card_stats(cards: list[GeoCard]) -> dict:
    by_kind: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for card in cards:
        by_kind[card.kind] = by_kind.get(card.kind, 0) + 1
        by_category[card.category] = by_category.get(card.category, 0) + 1
        for prov in card.sources:
            by_source[prov.source_id] = by_source.get(prov.source_id, 0) + 1
    return {
        "total": len(cards),
        "by_kind": {KIND_LABELS.get(key, key): value for key, value in sorted(by_kind.items())},
        "by_category": {CATEGORY_LABELS.get(key, key): value for key, value in sorted(by_category.items())},
        "by_source": dict(sorted(by_source.items())),
    }
