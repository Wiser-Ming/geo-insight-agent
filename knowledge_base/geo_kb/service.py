"""统一 GEO 知识检索服务。

两种检索模式：
- 原始文献检索：haiku.rag 混合检索（向量 + 全文 + 章节扩展）+ 中文词法通道；
- 结构化知识检索：知识卡库的语义检索，返回卡片及其原文证据定位。

所有返回结果都带来源文档、切片 ID、章节与页码，便于回查原文。
"""
from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from geo_kb import keyword
from geo_kb.cards import load_cards
from geo_kb.engine import open_cards, open_documents
from geo_kb.models import CATEGORY_LABELS, KIND_LABELS, GeoCard, card_document_uri, source_id_from_uri
from geo_kb.settings import CARD_DB, DOC_DB, app_config

MODES = {"hybrid", "keyword", "vector", "fts"}
_CARD_STOP_WORDS = frozenset({"geo", "seo", "如何", "哪些", "是否", "什么", "优化", "生成式", "搜索", "方法"})


def _rrf(rankings: list[list[dict]], weights: list[float], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for items, weight in zip(rankings, weights):
        for rank, item in enumerate(items, start=1):
            chunk_id = item["chunk_id"]
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight / (k + rank)
    return scores


def search_card_catalog(query: str, kind: str, limit: int, categories: tuple[str, ...] = ()) -> dict:
    """Rank existing structured cards using the knowledge base's bilingual tokenizer."""
    terms = set(keyword.tokenize(query)) - _CARD_STOP_WORDS
    ranked = []
    for card in load_cards():
        if card.kind != kind or categories and card.category not in categories or not card.sources:
            continue
        title = set(keyword.tokenize(" ".join((card.title, *card.tags))))
        body = set(keyword.tokenize(" ".join((card.summary, card.principle, *card.steps,
                                              *card.preconditions, *card.metrics, *card.limitations))))
        score = (3 * len(terms & title) + len(terms & body)) / max(1, 4 * len(terms))
        if score > 0:
            ranked.append((score, card.title, card))
    results = [KnowledgeService._card_payload(card, score) for score, _title, card in
               sorted(ranked, key=lambda item: (-item[0], item[1], item[2].card_id))[:limit]]
    return {"query": query, "kind": kind, "mode": "keyword", "count": len(results), "results": results}


class KnowledgeService:
    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self.documents = None
        self.cards_db = None
        self._doc_index: dict[str, dict] | None = None

    async def __aenter__(self) -> "KnowledgeService":
        if not DOC_DB.exists():
            raise FileNotFoundError(f"文档库不存在：{DOC_DB}；请先运行 `geo-kb build`")
        self.documents = await self._stack.enter_async_context(open_documents(read_only=True))
        if CARD_DB.exists():
            self.cards_db = await self._stack.enter_async_context(open_cards(read_only=True))
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._stack.aclose()

    # ------------------------------------------------------------------ 基础

    async def _documents_index(self) -> dict[str, dict]:
        if self._doc_index is None:
            docs = await self.documents.list_documents()
            self._doc_index = {doc.id: doc.model_dump() for doc in docs}
        return self._doc_index

    @staticmethod
    def _as_hit(result) -> dict:
        meta = result.document_meta or {}
        return {
            "chunk_id": result.chunk_id,
            "document_id": result.document_id,
            "document_title": result.document_title or "",
            "document_uri": result.document_uri or "",
            "source_id": source_id_from_uri(result.document_uri),
            "doc_type": meta.get("doc_type", ""),
            "language": meta.get("language", ""),
            "year": meta.get("year"),
            "page_numbers": list(result.page_numbers or []),
            "headings": list(result.headings or []),
            "content": result.content,
            "score": float(result.score),
        }

    @staticmethod
    def _keyword_hit(row: dict) -> dict:
        return {
            "chunk_id": row["chunk_id"],
            "document_id": row["document_id"],
            "document_title": row["title"],
            "document_uri": row["document_uri"],
            "source_id": row["source_id"],
            "doc_type": "",
            "language": "",
            "year": None,
            "page_numbers": row["page_numbers"],
            "headings": row["headings"],
            "content": row["content"],
            "score": row["score"],
        }

    # -------------------------------------------------------------- 文献检索

    async def search_documents(
        self,
        query: str,
        *,
        limit: int = 8,
        mode: str = "hybrid",
        source_ids: list[str] | None = None,
        doc_type: str | None = None,
        language: str | None = None,
        expand: bool | None = None,
    ) -> dict[str, Any]:
        query = (query or "").strip()
        if not query:
            raise ValueError("query 不能为空")
        if mode not in MODES:
            raise ValueError(f"mode 必须是 {sorted(MODES)} 之一")
        config = app_config()["search"]
        limit = max(1, min(int(limit), 30))
        expand = bool(config["expand_context"]) if expand is None else expand
        pool = max(limit * int(config["candidate_factor"]), 20)

        doc_index = await self._documents_index()
        selected = [
            doc["uri"] for doc in doc_index.values()
            if (not source_ids or source_id_from_uri(doc["uri"]) in source_ids)
            and (not doc_type or (doc["metadata"] or {}).get("doc_type") == doc_type)
            and (not language or (doc["metadata"] or {}).get("language") == language)
            and source_id_from_uri(doc["uri"])
        ]
        if (source_ids or doc_type or language) and not selected:
            return {"query": query, "mode": mode, "count": 0, "results": []}
        scope = (
            "uri IN (" + ", ".join(f"'{uri}'" for uri in selected) + ")"
            if source_ids or doc_type or language else None
        )

        haiku_hits: list[dict] = []
        haiku_objects = []
        if mode in {"hybrid", "vector", "fts"}:
            search_type = "hybrid" if mode == "hybrid" else mode
            results = await self.documents.search(query, limit=pool, search_type=search_type, filter=scope,
                                                  include_images=False)
            haiku_objects = results
            haiku_hits = [self._as_hit(result) for result in results]

        keyword_hits: list[dict] = []
        if mode in {"hybrid", "keyword"}:
            keyword_ids = [source_id_from_uri(uri) for uri in selected] if scope else None
            keyword_hits = [self._keyword_hit(row) for row in keyword.search(query, limit=pool, source_ids=keyword_ids)]

        for hit in [*haiku_hits, *keyword_hits]:
            meta = (doc_index.get(hit["document_id"]) or {}).get("metadata") or {}
            hit["doc_type"] = hit["doc_type"] or meta.get("doc_type", "")
            hit["language"] = hit["language"] or meta.get("language", "")
            hit["year"] = hit["year"] if hit["year"] is not None else meta.get("year")
            hit["source_id"] = source_id_from_uri(hit["document_uri"])
            hit["anchor_content"] = hit["content"]

        if mode == "hybrid":
            scores = _rrf(
                [haiku_hits, keyword_hits],
                [1.0, float(config["keyword_weight"])],
                int(config["rrf_k"]),
            )
        elif mode == "keyword":
            scores = {hit["chunk_id"]: hit["score"] for hit in keyword_hits}
        else:
            scores = {hit["chunk_id"]: hit["score"] for hit in haiku_hits}

        by_id: dict[str, dict] = {}
        for hit in [*haiku_hits, *keyword_hits]:
            if hit["chunk_id"] not in by_id:
                by_id[hit["chunk_id"]] = hit

        def allowed(hit: dict) -> bool:
            if source_ids and hit["source_id"] not in source_ids:
                return False
            if doc_type and hit["doc_type"] != doc_type:
                return False
            if language and hit["language"] != language:
                return False
            return True

        ranked = sorted(
            (hit for chunk_id, hit in by_id.items() if allowed(hit) and chunk_id in scores),
            key=lambda hit: scores[hit["chunk_id"]],
            reverse=True,
        )[:limit]

        if mode != "keyword" and haiku_objects:
            ranked = await self._expand(ranked, haiku_objects, enabled=expand)

        for hit in ranked:
            hit["score"] = round(scores.get(hit["chunk_id"], hit["score"]), 5)
            hit["evidence"] = {
                "source_id": hit["source_id"],
                "document_title": hit["document_title"],
                "document_uri": hit["document_uri"],
                "chunk_id": hit["chunk_id"],
                "page_numbers": hit["page_numbers"],
                "headings": hit["headings"],
            }
        return {"query": query, "mode": mode, "count": len(ranked), "results": ranked}

    async def _expand(self, hits: list[dict], results: list, *, enabled: bool) -> list[dict]:
        if not enabled or not hits:
            return hits
        mapping = {result.chunk_id: result for result in results}
        selected = [mapping[hit["chunk_id"]] for hit in hits if hit["chunk_id"] in mapping]
        if not selected:
            return hits
        try:
            expanded = await self.documents.expand_context(selected)
        except Exception:  # 扩展失败时退回原始切片，不影响检索
            return hits
        expanded_by_id: dict[str, str] = {}
        for result in expanded:
            for chunk_id in result.chunk_ids or [result.chunk_id]:
                if chunk_id:
                    expanded_by_id[chunk_id] = result.content
            if result.chunk_id:
                expanded_by_id[result.chunk_id] = result.content
        for hit in hits:
            if hit["chunk_id"] in expanded_by_id:
                hit["content"] = expanded_by_id[hit["chunk_id"]]
                hit["expanded"] = True
        return hits

    # -------------------------------------------------------------- 知识卡检索

    async def _search_cards(self, query: str, kind: str, limit: int,
                            categories: tuple[str, ...] = ()) -> dict[str, Any]:
        if self.cards_db is None:
            return {"query": query, "count": 0, "results": [], "note": "知识卡库尚未构建，请运行 `geo-kb extract`"}
        query = (query or "").strip()
        if not query:
            raise ValueError("query 不能为空")
        limit = max(1, min(int(limit), 30))
        by_id = {card.card_id: card for card in load_cards()
                 if card.kind == kind and (not categories or card.category in categories)}
        if not by_id:
            return {"query": query, "kind": kind, "count": 0, "results": []}
        if categories:
            uris = [card_document_uri(card) for card in by_id.values()]
            if any(not all(part.isalnum() for part in uri.removeprefix("geo-card://").split("/")) for uri in uris):
                raise ValueError("知识卡标识无效")
            scope = "uri IN (" + ", ".join(f"'{uri}'" for uri in uris) + ")"
        else:
            scope = f"uri LIKE 'geo-card://{kind}/%'"
        results = await self.cards_db.search(query, limit=limit * 8, filter=scope, include_images=False)
        hits = []
        seen = set()
        for result in results:
            uri = result.document_uri or ""
            card_id = uri.rsplit("/", 1)[-1]
            card = by_id.get(card_id)
            if card is None or card_id in seen:
                continue
            seen.add(card_id)
            hits.append(self._card_payload(card, float(result.score)))
            if len(hits) >= limit:
                break
        return {"query": query, "kind": kind, "count": len(hits), "results": hits}

    @staticmethod
    def _card_payload(card: GeoCard, score: float | None = None) -> dict:
        payload = card.model_dump()
        payload["kind_label"] = KIND_LABELS.get(card.kind, card.kind)
        payload["category_label"] = CATEGORY_LABELS.get(card.category, card.category)
        payload["evidence"] = [prov.model_dump() for prov in card.sources]
        if score is not None:
            payload["score"] = round(score, 5)
        return payload

    async def search_geo_methods(self, query: str, *, limit: int = 5, category: str | None = None,
                                 categories: tuple[str, ...] = ()) -> dict[str, Any]:
        return await self._search_cards(query, "method", limit, categories or ((category,) if category else ()))

    async def search_geo_concepts(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        return await self._search_cards(query, "concept", limit)

    async def search_geo_findings(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        return await self._search_cards(query, "finding", limit)

    async def search_geo_metrics(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        return await self._search_cards(query, "metric", limit)

    async def get_card(self, card_id: str) -> dict[str, Any]:
        card = next((record for record in load_cards() if record.card_id == card_id), None)
        if card is None:
            raise LookupError(f"未找到知识卡：{card_id}")
        return self._card_payload(card)

    async def list_cards(self, kind: str | None = None, category: str | None = None) -> dict[str, Any]:
        cards = load_cards()
        if kind:
            cards = [card for card in cards if card.kind == kind]
        if category:
            cards = [card for card in cards if card.category == category]
        return {"count": len(cards), "cards": [self._card_payload(card) for card in cards]}

    # -------------------------------------------------------------- 原文回查

    async def get_source_document(self, identifier: str, *, include_content: bool = False) -> dict[str, Any]:
        identifier = (identifier or "").strip()
        if not identifier:
            raise ValueError("identifier 不能为空")
        document = None
        if identifier.startswith("geo-kb://"):
            document = await self.documents.get_document_by_uri(identifier)
        else:
            document = await self.documents.get_document_by_uri(f"geo-kb://{identifier}")
            if document is None:
                document = await self.documents.get_document_by_id(identifier)
        if document is None:
            raise LookupError(f"未找到文档：{identifier}")

        chunks = await self.documents.chunk_repository.get_by_document_id(document.id)
        pages = sorted({page for chunk in chunks for page in (chunk.metadata.get("page_numbers") or [])})
        payload = {
            "document_id": document.id,
            "uri": document.uri,
            "title": document.title,
            "metadata": {**document.metadata, "source_id": source_id_from_uri(document.uri)},
            "chunk_count": len(chunks),
            "page_numbers": pages,
            "content_preview": (document.content or "")[:1500],
        }
        if include_content:
            payload["content"] = document.content
        return payload

    async def get_source_chunk(self, chunk_id: str) -> dict[str, Any]:
        chunk = await self.documents.get_chunk_by_id(chunk_id)
        if chunk is None:
            raise LookupError(f"未找到切片：{chunk_id}")
        meta = chunk.metadata or {}
        document = await self.documents.get_document_by_id(chunk.document_id)
        return {
            "chunk_id": chunk.id,
            "document_id": chunk.document_id,
            "document_title": document.title if document else "",
            "document_uri": document.uri if document else "",
            "source_id": source_id_from_uri(document.uri) if document else "",
            "page_numbers": list(meta.get("page_numbers") or []),
            "headings": list(meta.get("headings") or []),
            "content": chunk.content,
        }

    async def get_related_knowledge(self, card_id: str, *, limit: int = 5) -> dict[str, Any]:
        cards = load_cards()
        target = next((card for card in cards if card.card_id == card_id), None)
        if target is None:
            raise LookupError(f"未找到知识卡：{card_id}")
        target_tags = set(target.tags)
        target_sources = {prov.source_id for prov in target.sources}

        scored = []
        for card in cards:
            if card.card_id == card_id:
                continue
            tag_overlap = target_tags & set(card.tags)
            source_overlap = target_sources & {prov.source_id for prov in card.sources}
            category_match = card.category == target.category and card.kind == target.kind
            if not (tag_overlap or source_overlap or category_match):
                continue
            weight = len(tag_overlap) * 2 + len(source_overlap) + (1 if category_match else 0)
            scored.append((weight, card, sorted(tag_overlap), sorted(source_overlap)))
        scored.sort(key=lambda item: (-item[0], item[1].title))

        return {
            "card_id": card_id,
            "title": target.title,
            "related": [
                {
                    **self._card_payload(card),
                    "relation": {
                        "shared_tags": tags,
                        "shared_sources": sources,
                        "same_category": card.category == target.category,
                    },
                }
                for _, card, tags, sources in scored[: max(1, limit)]
            ],
        }

    async def stats(self) -> dict[str, Any]:
        documents = await self.documents.list_documents()
        chunks = await self.documents.chunk_repository.list_all()
        cards = load_cards() if CARD_DB.exists() else []
        return {
            "documents": len(documents),
            "chunks": len(chunks),
            "keyword_chunks": keyword.count(),
            "cards": len(cards),
            "sources": sorted(
                {
                    source_id_from_uri(doc.uri)
                    for doc in documents
                    if source_id_from_uri(doc.uri)
                }
            ),
            "documents_by_type": _count_by(documents, "doc_type"),
        }


def _count_by(documents: list, key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for doc in documents:
        value = str((doc.metadata or {}).get(key) or "unknown")
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))
