"""haiku.rag 引擎适配：统一打开文档库与知识卡库。

只调用 haiku.rag 的公开 Python API（HaikuRAG 客户端），不修改其源码。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from geo_kb.settings import CARD_DB, DOC_DB, configure_environment

configure_environment()


@asynccontextmanager
async def open_documents(create: bool = False, read_only: bool = False):
    from haiku.rag.client import HaikuRAG

    async with HaikuRAG(DOC_DB, create=create, read_only=read_only) as client:
        yield client


@asynccontextmanager
async def open_cards(create: bool = False, read_only: bool = False):
    from haiku.rag.client import HaikuRAG

    async with HaikuRAG(CARD_DB, create=create, read_only=read_only) as client:
        yield client


async def document_chunks(client, document_id: str) -> list:
    return await client.chunk_repository.get_by_document_id(document_id)


def chunk_pages(chunk) -> list[int]:
    return list(chunk.metadata.get("page_numbers") or [])


def chunk_headings(chunk) -> list[str]:
    return list(chunk.metadata.get("headings") or [])
