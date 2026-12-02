"""资料入库：解析、切片、向量化与索引全部交给 haiku.rag；本模块只做编排。

遵循的约束：
- doc 原始文件只读，清洗后的 HTML 写到 data/normalized/，不改动源文件；
- 同一 source_id 重复构建按 URI 覆盖，不产生重复文档；
- 每份资料记录 SHA-256，未变化的资料默认跳过。
"""
from __future__ import annotations

import time
from pathlib import Path

from geo_kb.catalog import load_catalog, resolve_path, sha256_file
from geo_kb.engine import document_chunks, open_documents
from geo_kb.models import SourceEntry, source_id_from_uri
from geo_kb.settings import configure_environment, relative
from geo_kb.state import load_state, save_state
from geo_kb.textutil import clean_html, normalized_html_path

HTML_SUFFIXES = {".html", ".htm"}


def document_metadata(entry: SourceEntry, sha256: str, original_path: Path) -> dict:
    return {
        "source_id": entry.source_id,
        "doc_type": entry.doc_type,
        "language": entry.language,
        "year": entry.year,
        "publisher": entry.publisher,
        "source_url": entry.url,
        "visibility": entry.visibility,
        "license": entry.license,
        "sha256": sha256,
        "original_path": relative(original_path),
    }


def prepare_source(entry: SourceEntry, path: Path) -> tuple[Path, str | None]:
    """返回实际入库路径与（可选）清洗后文件路径。"""
    if path.suffix.lower() in HTML_SUFFIXES:
        cleaned = clean_html(path.read_bytes(), entry.url or "")
        target = normalized_html_path(entry.source_id)
        target.write_text(cleaned, encoding="utf-8")
        return target, relative(target)
    return path, None


async def ingest(only: list[str] | None = None, force: bool = False, verbose: bool = True) -> dict:
    configure_environment()
    entries = load_catalog()
    if not entries:
        raise SystemExit("catalog/sources.json 为空，请先运行 `geo-kb catalog`。")

    state = load_state()
    report = {"ingested": [], "skipped": [], "failed": [], "unsupported": []}
    seen_sha: dict[str, str] = {
        item["sha256"]: sid
        for sid, item in state["sources"].items()
        if item.get("sha256") and sid not in (only or [])
    }

    async with open_documents(create=True) as rag:
        for entry in entries:
            if only and entry.source_id not in only:
                continue
            path = resolve_path(entry)
            if path is None or not path.exists():
                report["failed"].append({"source_id": entry.source_id, "error": "文件不存在"})
                if verbose:
                    print(f"[missing] {entry.source_id} {entry.path}")
                continue
            if path.suffix.lower() == ".doc":
                report["unsupported"].append(
                    {"source_id": entry.source_id, "error": "旧版 .doc 无法由 docling 解析，请另存为 .docx"}
                )
                if verbose:
                    print(f"[skip] {entry.source_id} 旧版 .doc 暂不支持")
                continue

            sha256 = sha256_file(path)
            entry = entry.model_copy(update={"sha256": sha256})
            previous = state["sources"].get(entry.source_id)

            if not force and previous and previous.get("sha256") == sha256:
                existing = await rag.get_document_by_id(previous["doc_id"])
                if existing is not None:
                    report["skipped"].append({"source_id": entry.source_id, "reason": "内容未变化"})
                    if verbose:
                        print(f"[skip] {entry.source_id} 未变化（{previous['chunks']} 切片）")
                    continue

            duplicate_of = seen_sha.get(sha256)
            if duplicate_of and duplicate_of != entry.source_id:
                report["skipped"].append(
                    {"source_id": entry.source_id, "reason": f"与 {duplicate_of} 内容相同（SHA-256 一致）"}
                )
                if verbose:
                    print(f"[skip] {entry.source_id} 与 {duplicate_of} 重复")
                continue

            started = time.time()
            if verbose:
                print(f"[work] {entry.source_id} {entry.title[:40]} …", flush=True)
            try:
                if force and previous and previous.get("doc_id"):
                    # haiku.rag 对相同 MD5 的源会跳过重新解析；强制重建时先删除旧文档，
                    # 才能真正按新配置（例如开启 OCR）重新转换。
                    try:
                        await rag.delete_document(previous["doc_id"])
                    except Exception:  # noqa: BLE001 - 文档可能已不存在
                        pass
                source_path, normalized = prepare_source(entry, path)
                document = await rag.create_document_from_source(
                    source_path,
                    title=entry.title,
                    uri=f"geo-kb://{entry.source_id}",
                    metadata=document_metadata(entry, sha256, path),
                )
                chunks = await document_chunks(rag, document.id)
                pages = sorted({page for chunk in chunks for page in (chunk.metadata.get("page_numbers") or [])})
                elapsed = time.time() - started
                state["sources"][entry.source_id] = {
                    "sha256": sha256,
                    "doc_id": document.id,
                    "chunks": len(chunks),
                    "pages": pages,
                    "normalized_path": normalized,
                    "path": relative(path),
                    "title": entry.title,
                    "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "elapsed_seconds": round(elapsed, 1),
                }
                seen_sha[sha256] = entry.source_id
                save_state(state)
                report["ingested"].append(
                    {"source_id": entry.source_id, "doc_id": document.id, "chunks": len(chunks),
                     "pages": len(pages), "seconds": round(elapsed, 1)}
                )
                if verbose:
                    page_note = f"{len(pages)} 页" if pages else "无页码（HTML）"
                    print(f"[ok] {entry.source_id} {entry.title[:40]} -> {len(chunks)} 切片 / {page_note} / {elapsed:.0f}s")
            except Exception as error:  # 记录后继续，避免单篇失败中断整体构建
                report["failed"].append({"source_id": entry.source_id, "error": f"{type(error).__name__}: {error}"})
                if verbose:
                    print(f"[fail] {entry.source_id} {type(error).__name__}: {error}")

    return report


async def rebuild_keyword() -> int:
    """从 haiku.rag 已入库切片重建中文词法索引。"""
    from geo_kb import keyword

    async with open_documents(read_only=True) as rag:
        chunks = await rag.chunk_repository.list_all()
        docs = await rag.list_documents()
        by_id = {doc.id: doc for doc in docs}
        rows: list[dict] = []
        for chunk in chunks:
            meta = chunk.metadata or {}
            doc = by_id.get(chunk.document_id or "")
            uri = (doc.uri if doc is not None else "") or chunk.document_uri or ""
            rows.append(
                {
                    "chunk_id": chunk.id,
                    "source_id": source_id_from_uri(uri),
                    "document_id": chunk.document_id,
                    "title": (doc.title if doc is not None else "") or chunk.document_title or "",
                    "document_uri": uri,
                    "page_numbers": meta.get("page_numbers") or [],
                    "headings": meta.get("headings") or [],
                    "content": chunk.content,
                    "tokens": [],
                }
            )
    return keyword.rebuild(rows)
