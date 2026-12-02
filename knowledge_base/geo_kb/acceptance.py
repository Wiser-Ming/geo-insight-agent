"""独立验收：用真实查询检验召回、中英文覆盖、证据回查与幂等性。"""
from __future__ import annotations

import json
import sys
from datetime import datetime

from geo_kb.service import KnowledgeService
from geo_kb.settings import REPORTS_DIR


async def run_acceptance() -> dict:
    checks: list[dict] = []

    def record(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    async with KnowledgeService() as service:
        methods = await service.search_geo_methods("如何提升生成式引擎中的内容引用可见性", limit=5)
        method_hits = methods["results"]
        grounded = all(
            item["evidence"] and item["evidence"][0]["chunk_id"] and item["evidence"][0]["source_id"]
            for item in method_hits
        )
        record(
            "GEO 方法召回",
            bool(method_hits) and grounded,
            f"命中 {len(method_hits)} 条方法卡；证据完整={grounded}；"
            + (f"示例：{method_hits[0]['title']} ← {method_hits[0]['evidence'][0]['source_id']}" if method_hits else "无命中"),
        )

        concepts = await service.search_geo_concepts("GEO 生成式引擎优化的定义", limit=5)
        record(
            "专业概念召回",
            bool(concepts["results"]),
            f"命中 {len(concepts['results'])} 条概念卡"
            + (f"；示例：{concepts['results'][0]['title']}" if concepts["results"] else ""),
        )

        findings = await service.search_geo_findings("引用可见性的影响因素与实验结论", limit=5)
        items = findings["results"]
        with_limits = [item for item in items if item["limitations"] or item["risks"]]
        ratio = len(with_limits) / len(items) if items else 0
        record(
            "研究发现保留局限",
            bool(items) and ratio >= 0.5,
            f"命中 {len(items)} 条研究发现，其中 {len(with_limits)} 条保留局限/风险（{ratio:.0%}）",
        )

        zh = await service.search_documents("生成式引擎优化 可见性 指标", limit=6)
        zh_hits = [hit for hit in zh["results"] if hit["language"] == "zh"]
        record(
            "中文资料检索",
            bool(zh_hits),
            f"命中 {len(zh_hits)}/{len(zh['results'])} 条中文切片"
            + (f"；示例：{zh_hits[0]['source_id']} p.{zh_hits[0]['page_numbers']}" if zh_hits else ""),
        )

        en = await service.search_documents("generative engine optimization citation visibility measurement", limit=6)
        en_hits = [hit for hit in en["results"] if hit["language"] == "en"]
        record(
            "英文资料检索",
            bool(en_hits),
            f"命中 {len(en_hits)}/{len(en['results'])} 条英文切片"
            + (f"；示例：{en_hits[0]['source_id']} p.{en_hits[0]['page_numbers']}" if en_hits else ""),
        )

        kw = await service.search_documents("生成式引擎优化", mode="keyword", limit=5)
        record("关键词检索通道", bool(kw["results"]), f"中文词法索引命中 {len(kw['results'])} 条")

        local = await service.search_documents("GEO 行业 市场规模 品牌", limit=5, source_ids=["C01", "C02", "C03"])
        record(
            "本地 doc 资料入库",
            bool(local["results"]),
            f"本地资料命中 {len(local['results'])} 条"
            + (f"；示例：{local['results'][0]['source_id']} {local['results'][0]['document_title'][:30]}" if local["results"] else ""),
        )

        page_sources = [hit for hit in zh["results"] if hit["page_numbers"]]
        if page_sources:
            hit = page_sources[0]
            chunk = await service.get_source_chunk(hit["chunk_id"])
            match = chunk["page_numbers"] == hit["page_numbers"] and bool(chunk["content"])
            record(
                "页码与原文回查",
                match,
                f"{hit['source_id']} 切片 {hit['chunk_id'][:8]} 页码 {hit['page_numbers']}，回查页码 {chunk['page_numbers']}",
            )
        else:
            record("页码与原文回查", False, "未找到带页码的中文检索结果")

        documents = await service.documents.list_documents()
        uris = [doc.uri for doc in documents]
        duplicates = len(uris) - len(set(uris))
        record("无重复文档", duplicates == 0, f"文档 {len(uris)} 个，重复 URI {duplicates} 个")

        stats = await service.stats()
        record(
            "知识库规模",
            stats["documents"] >= 10 and stats["chunks"] > 100,
            f"{stats['documents']} 篇文档 / {stats['chunks']} 切片 / {stats['cards']} 张知识卡",
        )

    record(
        "独立于主 Agent",
        "geo_insight" not in sys.modules,
        "运行进程未加载 geo_insight 包；知识库位于独立虚拟环境 .venv-kb",
    )

    passed = sum(1 for check in checks if check["passed"])
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "passed": passed,
        "total": len(checks),
        "checks": checks,
    }


def write_acceptance(result: dict) -> tuple[str, str]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = REPORTS_DIR / "acceptance.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# GEO 专业知识库 · 独立验收结果",
        "",
        f"生成时间：{result['generated_at']}",
        f"结果：{result['passed']} / {result['total']} 项通过",
        "",
        "| 检查项 | 结果 | 说明 |",
        "| --- | --- | --- |",
    ]
    for check in result["checks"]:
        lines.append(f"| {check['name']} | {'通过' if check['passed'] else '未通过'} | {check['detail']} |")
    md_path = REPORTS_DIR / "acceptance.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(md_path), str(json_path)
