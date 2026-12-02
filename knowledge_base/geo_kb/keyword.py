"""中文可用的关键词索引。

haiku.rag 的全文索引基于 Tantivy，语言选项不含中文：中文连续文本会被当成
整段 token，长句查询几乎无法召回。这里补一层 jieba 分词 + SQLite FTS5 的
词项索引，只做「关键词/混合检索」的词法通道，不重复实现解析、切片与向量。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from geo_kb.settings import KEYWORD_DB

_CJK_RUN = re.compile(r"[\u3400-\u9fff]+")
_LATIN = re.compile(r"[a-z0-9][a-z0-9_\-\.]{1,}")
_jieba = None


def _tokenizer():
    global _jieba
    if _jieba is None:
        import jieba

        jieba.setLogLevel(60)
        _jieba = jieba
    return _jieba


def tokenize(text: str) -> list[str]:
    """中英文混合分词：中文用 jieba 搜索模式，英文/数字保留词形。"""
    jieba = _tokenizer()
    tokens: list[str] = []
    for run in _CJK_RUN.findall(text):
        for token in jieba.cut_for_search(run):
            token = token.strip()
            if len(token) >= 2 and not token.isdigit():
                tokens.append(token)
    lowered = text.lower()
    tokens.extend(_LATIN.findall(lowered))
    seen: set[str] = set()
    unique: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique


def _connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or KEYWORD_DB
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(target)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
            chunk_id UNINDEXED,
            source_id UNINDEXED,
            document_id UNINDEXED,
            title UNINDEXED,
            document_uri UNINDEXED,
            page_numbers UNINDEXED,
            headings UNINDEXED,
            content UNINDEXED,
            tokens,
            tokenize='unicode61 remove_diacritics 2'
        )
        """
    )
    return connection


def rebuild(rows: list[dict], path: Path | None = None) -> int:
    """用全部切片重建词法索引（幂等：先清空再写入）。"""
    connection = _connect(path)
    try:
        with connection:
            connection.execute("DELETE FROM chunk_fts")
            connection.executemany(
                """
                INSERT INTO chunk_fts
                    (chunk_id, source_id, document_id, title, document_uri,
                     page_numbers, headings, content, tokens)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        row["chunk_id"],
                        row.get("source_id", "") or "",
                        row.get("document_id", "") or "",
                        row.get("title", "") or "",
                        row.get("document_uri", "") or "",
                        ",".join(str(page) for page in row.get("page_numbers", []) or []),
                        " / ".join(row.get("headings", []) or []),
                        row.get("content", ""),
                        " ".join(tokenize(f"{row.get('title', '')}\n{row.get('headings', '')}\n{row.get('content', '')}")),
                    )
                    for row in rows
                ],
            )
    finally:
        connection.close()
    return len(rows)


def search(query: str, limit: int = 10, source_ids: list[str] | None = None, path: Path | None = None) -> list[dict]:
    """BM25 关键词检索；返回按相关度升序（bm25 越小越相关）的结果。"""
    terms = tokenize(query)
    if not terms:
        return []
    expression = " OR ".join(f'"{term}"' for term in terms)
    sql = (
        "SELECT chunk_id, source_id, document_id, title, document_uri, page_numbers, headings, content, "
        "bm25(chunk_fts) AS rank FROM chunk_fts WHERE chunk_fts MATCH ?"
    )
    params: list = [expression]
    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        # The existing index may predate source attribution through the canonical URI.
        sql += f" AND (source_id IN ({placeholders}) OR document_uri IN ({placeholders}))"
        params.extend(source_ids)
        params.extend(f"geo-kb://{source_id}" for source_id in source_ids)
    sql += " ORDER BY rank LIMIT ?"
    params.append(max(limit, 1))

    connection = _connect_read_only(path)
    if connection is None:
        return []
    try:
        rows = connection.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        connection.close()

    results = []
    for row in rows:
        results.append(
            {
                "chunk_id": row["chunk_id"],
                "source_id": row["source_id"],
                "document_id": row["document_id"],
                "title": row["title"],
                "document_uri": row["document_uri"],
                "page_numbers": [int(page) for page in row["page_numbers"].split(",") if page],
                "headings": [part for part in row["headings"].split(" / ") if part],
                "content": row["content"],
                "score": float(-row["rank"]),
            }
        )
    return results


def count(path: Path | None = None) -> int:
    connection = _connect_read_only(path)
    if connection is None:
        return 0
    try:
        return int(connection.execute("SELECT count(*) FROM chunk_fts").fetchone()[0])
    finally:
        connection.close()


def _connect_read_only(path: Path | None) -> sqlite3.Connection | None:
    target = (path or KEYWORD_DB).resolve()
    if not target.is_file():
        return None
    connection = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection
