"""资料目录：登记公开下载文献与本地 GEO 资料，生成可复现的入库清单。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from geo_kb.models import SourceEntry
from geo_kb.settings import CATALOG_PATH, NORMALIZED_DIR, PROJECT_ROOT

GEO_KB_DIR = PROJECT_ROOT / "docs" / "GEO_KB"
LOCAL_DIRS = [PROJECT_ROOT / "docs" / "GEO 资料（早期）"]
SUPPORTED_SUFFIXES = {".pdf", ".html", ".htm", ".docx", ".pptx", ".md", ".txt"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_catalog() -> list[SourceEntry]:
    if not CATALOG_PATH.exists():
        return []
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return [SourceEntry.model_validate(item) for item in raw]


def save_catalog(entries: list[SourceEntry]) -> None:
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = [entry.model_dump() for entry in sorted(entries, key=lambda item: item.source_id)]
    CATALOG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_path(entry: SourceEntry) -> Path | None:
    if not entry.path:
        return None
    path = Path(entry.path)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _public_sources() -> list[SourceEntry]:
    """docs/GEO_KB 下已下载的公开文献。"""
    index_path = GEO_KB_DIR / "sources.json"
    if not index_path.exists():
        return []
    rows = json.loads(index_path.read_text(encoding="utf-8"))
    entries: list[SourceEntry] = []
    for row in rows:
        source_id = row["id"]
        candidates = [
            *(GEO_KB_DIR / "papers").glob(f"{source_id}_*"),
            *(GEO_KB_DIR / "official_guides").glob(f"{source_id}_*"),
        ]
        candidates = [path for path in candidates if path.suffix.lower() in SUPPORTED_SUFFIXES]
        if not candidates:
            continue
        path = candidates[0]
        doc_type = "official_guide" if source_id.startswith("G") else "paper"
        entries.append(
            SourceEntry(
                source_id=source_id,
                title=row["title"],
                path=path.relative_to(PROJECT_ROOT).as_posix(),
                url=row.get("source_url"),
                doc_type=doc_type,
                language="en",
                year=_guess_year(row.get("publication", "")),
                publisher=row.get("publication", ""),
                visibility="public",
                llm_extraction=True,
                license="公开可访问文献，版权归原作者/机构；仅作研究检索使用",
                notes=row.get("use", ""),
            )
        )
    return entries


def _guess_year(text: str) -> int | None:
    match = re.search(r"(19|20)\d{2}", text or "")
    return int(match.group(0)) if match else None


def _local_sources() -> list[SourceEntry]:
    entries: list[SourceEntry] = []
    counter = 1
    for folder in LOCAL_DIRS:
        if not folder.exists():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            if path.suffix.lower() not in SUPPORTED_SUFFIXES | {".doc"}:
                continue
            note = "本地扫描入库"
            if path.suffix.lower() == ".doc":
                converted = NORMALIZED_DIR / f"{path.stem}.docx"
                if converted.exists():
                    note = "旧版 .doc 已由 Word 转换为 .docx 后入库"
                    path = converted
                else:
                    continue
            year = _guess_year(path.stem)
            entries.append(
                SourceEntry(
                    source_id=f"C{counter:02d}",
                    title=path.stem,
                    path=path.relative_to(PROJECT_ROOT).as_posix(),
                    doc_type="industry_report" if "报告" in path.stem else "training",
                    language="zh",
                    year=year,
                    publisher="本地资料（docs/GEO 资料（早期））",
                    visibility="local_public_report",
                    llm_extraction=path.suffix.lower() != ".doc",
                    license="本地公开行业报告/培训资料；不外发原文，仅供知识提炼引用",
                    notes=note,
                )
            )
            counter += 1
    return entries


def scan_catalog() -> list[SourceEntry]:
    """合并现有目录与磁盘实际文件，保留人工维护字段。"""
    existing = {entry.source_id: entry for entry in load_catalog()}
    merged: dict[str, SourceEntry] = {}

    for entry in [*_public_sources(), *_local_sources()]:
        previous = existing.get(entry.source_id)
        if previous is not None and previous.path == entry.path:
            entry = previous.model_copy(
                update={
                    "sha256": previous.sha256,
                    "llm_extraction": previous.llm_extraction,
                    "visibility": previous.visibility,
                    "notes": previous.notes or entry.notes,
                }
            )
        merged[entry.source_id] = entry

    for source_id, entry in existing.items():
        if source_id not in merged:
            path = resolve_path(entry)
            if path is not None and path.exists() and path.suffix.lower() != ".doc":
                merged[source_id] = entry

    # 路径 → 旧 ID 映射：新增文件不会让既有资料的 ID 漂移
    old_by_path = {entry.path: source_id for source_id, entry in existing.items() if entry.path}
    stable: dict[str, SourceEntry] = {}
    for entry in merged.values():
        source_id = old_by_path.get(entry.path, entry.source_id)
        if source_id in stable and stable[source_id].path != entry.path:
            source_id = entry.source_id
        stable[source_id] = entry.model_copy(update={"source_id": source_id})

    return sorted(stable.values(), key=lambda item: item.source_id)
