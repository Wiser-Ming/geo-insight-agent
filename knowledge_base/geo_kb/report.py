"""构建报告：把实际入库数据、知识卡统计与运行环境写成 Markdown。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from geo_kb.cards import card_stats, load_cards
from geo_kb.catalog import load_catalog, resolve_path
from geo_kb.models import CATEGORY_LABELS, DOC_TYPE_LABELS, KIND_LABELS
from geo_kb.settings import REPORTS_DIR, STATE_PATH, USAGE_LOG
from geo_kb.state import load_state


def _package_versions() -> dict[str, str]:
    versions = {}
    for package in ("haiku.rag-slim", "docling", "lancedb", "sentence-transformers", "torch"):
        try:
            versions[package] = version(package)
        except Exception:  # noqa: BLE001
            versions[package] = "未安装"
    return versions


def _usage_totals() -> dict[str, int]:
    totals = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    if not USAGE_LOG.exists():
        return totals
    for line in USAGE_LOG.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        totals["calls"] += 1
        totals["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
        totals["completion_tokens"] += int(row.get("completion_tokens") or 0)
    return totals


def build_report(output: Path | None = None) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    output = output or REPORTS_DIR / "kb_build_report.md"
    catalog = load_catalog()
    state = load_state().get("sources", {})
    cards = load_cards()
    stats = card_stats(cards)
    usage = _usage_totals()
    versions = _package_versions()

    total_chunks = sum(int(item.get("chunks") or 0) for item in state.values())
    total_pages = sum(len(item.get("pages") or []) for item in state.values())
    failed = [entry for entry in catalog if entry.source_id not in state]

    lines = [
        "# GEO 专业知识库构建报告",
        "",
        f"生成时间：{datetime.now().isoformat(timespec='seconds')}",
        "",
        "## 1. 运行环境与版本",
        "",
        "| 组件 | 版本 |",
        "| --- | --- |",
        *[f"| {name} | {ver} |" for name, ver in versions.items()],
        "| 嵌入模型 | sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (384 维) |",
        "",
        "## 2. 入库总览",
        "",
        f"- 资料数：{len(state)} / 目录登记 {len(catalog)}",
        f"- 切片总数：{total_chunks}",
        f"- 覆盖页码：{total_pages}",
        f"- 知识卡：{stats['total']}（{', '.join(f'{k} {v}' for k, v in stats['by_kind'].items()) or '无'}）",
        f"- 提炼调用：{usage['calls']} 次，输入 {usage['prompt_tokens']} tokens，输出 {usage['completion_tokens']} tokens",
        "",
        "## 3. 资料清单",
        "",
        "| ID | 标题 | 类型 | 语言 | 切片 | 页数 | 入库 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for entry in catalog:
        item = state.get(entry.source_id, {})
        lines.append(
            f"| {entry.source_id} | {entry.title[:46]} | {DOC_TYPE_LABELS.get(entry.doc_type, entry.doc_type)} | "
            f"{entry.language} | {item.get('chunks', '-')} | {len(item.get('pages') or []) or '-'} | "
            f"{'是' if item else '否'} |"
        )

    if failed:
        lines.extend(["", "未入库：", *[f"- {entry.source_id} {entry.title}（{entry.notes or '无说明'}）" for entry in failed]])

    lines.extend(["", "## 4. 结构化知识分布", ""])
    if stats["total"]:
        lines.append("| 类型 | 数量 |")
        lines.append("| --- | --- |")
        lines.extend(f"| {kind} | {count} |" for kind, count in stats["by_kind"].items())
        lines.extend(["", "| 分类 | 数量 |", "| --- | --- |"])
        lines.extend(f"| {name} | {count} |" for name, count in stats["by_category"].items())
        lines.extend(["", "| 来源 | 支撑知识卡数 |", "| --- | --- |"])
        lines.extend(f"| {name} | {count} |" for name, count in stats["by_source"].items())
    else:
        lines.append("尚未生成知识卡。")

    lines.extend(
        [
            "",
            "## 5. 构建方式",
            "",
            "```powershell",
            "# 全量构建（解析 + 入库 + 词法索引 + 知识提炼 + 卡片索引）",
            ".\\knowledge_base\\run.ps1 build",
            "",
            "# 增量更新（只处理内容变化的资料）",
            ".\\knowledge_base\\run.ps1 update",
            "",
            "# 只重跑知识提炼",
            ".\\knowledge_base\\run.ps1 extract --force",
            "```",
            "",
            "## 6. 数据位置",
            "",
            "- 文档库：`knowledge_base/data/documents.lancedb`",
            "- 知识卡库：`knowledge_base/data/cards.lancedb`",
            "- 词法索引：`knowledge_base/data/keyword.sqlite3`",
            "- 知识卡：`knowledge_base/cards/cards.jsonl`",
            "- Wiki 视图：`knowledge_base/cards/wiki/INDEX.md`",
            "",
        ]
    )

    output.write_text("\n".join(lines), encoding="utf-8")
    return output
