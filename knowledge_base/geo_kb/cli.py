"""geo-kb 命令行入口。

常用：
    geo-kb catalog                 扫描并生成资料目录
    geo-kb build                   全量构建（解析/入库/词法索引/知识提炼）
    geo-kb update                  增量更新
    geo-kb search "查询"            原始文献混合检索
    geo-kb methods "查询"           结构化 GEO 方法检索
    geo-kb doc P01                 查看来源文档
    geo-kb chunk <chunk_id>        回查原文切片
    geo-kb verify                  独立验收
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from geo_kb import cards as cards_store
from geo_kb.acceptance import run_acceptance, write_acceptance
from geo_kb.catalog import load_catalog, save_catalog, scan_catalog
from geo_kb.ingest import ingest, rebuild_keyword
from geo_kb.models import KIND_LABELS
from geo_kb.report import build_report
from geo_kb.service import KnowledgeService, search_card_catalog
from geo_kb.settings import CATALOG_PATH, DATA_DIR, ensure_dirs


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def _print_json(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _truncate(text: str, limit: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------- 命令


def cmd_catalog(args: argparse.Namespace) -> None:
    entries = scan_catalog()
    if args.write:
        save_catalog(entries)
    print(f"资料目录：{len(entries)} 条（写入 {CATALOG_PATH if args.write else '未写入，加 --write 保存'}）")
    for entry in entries:
        flag = "✓" if entry.path and Path(entry.path).exists() else "?"
        print(f"  {flag} {entry.source_id:<4} {entry.doc_type:<14} {entry.language:<3} {entry.title[:60]}")


async def cmd_build(args: argparse.Namespace) -> None:
    ensure_dirs()
    if not CATALOG_PATH.exists() or args.rescan:
        save_catalog(scan_catalog())
        print(f"[catalog] 已生成 {CATALOG_PATH}")

    print("[1/4] 解析并入库资料（haiku.rag + docling）…")
    report = await ingest(only=args.only, force=args.force)
    print(
        f"      入库 {len(report['ingested'])}，跳过 {len(report['skipped'])}，"
        f"失败 {len(report['failed'])}，不支持 {len(report['unsupported'])}"
    )

    print("[2/4] 重建中文词法索引…")
    count = await rebuild_keyword()
    print(f"      索引切片 {count} 条")

    if args.no_llm:
        print("[3/4] 跳过知识提炼（--no-llm）")
    else:
        print("[3/4] DeepSeek 提炼结构化 GEO 知识…")
        await run_extraction(only=args.only, force=args.force)

    print("[4/4] 同步知识卡索引与 Wiki 视图…")
    await sync_cards()
    path = build_report()
    print(f"      构建报告：{path}")


async def run_extraction(only: list[str] | None = None, force: bool = False) -> dict:
    from geo_kb.extract import BudgetExceeded, DeepSeekExtractor, extract_source
    from geo_kb.engine import document_chunks, open_documents
    from geo_kb.state import load_state, save_state

    entries = [entry for entry in load_catalog() if entry.llm_extraction]
    if only:
        entries = [entry for entry in entries if entry.source_id in only]
    if not entries:
        print("      没有允许外发提炼的资料（检查 catalog 的 llm_extraction 标记）")
        return {"extracted": 0}

    extractor = DeepSeekExtractor()
    state = load_state()
    summary = {"extracted": 0, "cards": 0, "skipped": 0, "rejected": 0, "failed": 0}
    async with open_documents(read_only=True) as rag:
        for entry in entries:
            item = state["sources"].get(entry.source_id)
            if not item:
                print(f"      [skip] {entry.source_id} 尚未入库")
                summary["skipped"] += 1
                continue
            if not force and item.get("extracted_sha256") == item.get("sha256"):
                print(f"      [skip] {entry.source_id} 已提炼过")
                summary["skipped"] += 1
                continue
            document = await rag.get_document_by_uri(f"geo-kb://{entry.source_id}")
            if document is None:
                summary["failed"] += 1
                continue
            chunks = await document_chunks(rag, document.id)
            try:
                extracted, rejected = await extract_source(extractor, entry, chunks)
            except BudgetExceeded as error:
                print(f"      [budget] {error}")
                break
            except Exception as error:  # noqa: BLE001
                print(f"      [fail] {entry.source_id} {type(error).__name__}: {error}")
                summary["failed"] += 1
                continue
            cards_store.rebuild_cards(extracted, replace_source=entry.source_id)
            if rejected:
                rejected_log = DATA_DIR / "extraction_rejected.jsonl"
                rejected_log.parent.mkdir(parents=True, exist_ok=True)
                with rejected_log.open("a", encoding="utf-8") as handle:
                    for rejected_item in rejected:
                        handle.write(json.dumps(rejected_item, ensure_ascii=False) + "\n")
            item["extracted_sha256"] = item.get("sha256")
            item["extracted_cards"] = len(extracted)
            state["sources"][entry.source_id] = item
            save_state(state)
            summary["extracted"] += 1
            summary["cards"] += len(extracted)
            summary["rejected"] += len(rejected)
            print(
                f"      [ok] {entry.source_id} 新增 {len(extracted)} 卡"
                + (f"，丢弃 {len(rejected)} 条不可核验条目" if rejected else "")
            )
    print(
        f"      提炼完成：{summary['extracted']} 篇，新增卡片 {summary['cards']}，"
        f"丢弃 {summary['rejected']}，失败 {summary['failed']}，"
        f"tokens in/out = {extractor.input_tokens}/{extractor.output_tokens}"
    )
    return summary


async def sync_cards() -> None:
    current = cards_store.load_cards()
    stats = await cards_store.sync_card_index(current)
    written = cards_store.render_wiki(current)
    print(f"      知识卡 {len(current)} 张：索引 {stats}，Wiki 页面 {written} 个")


def cmd_update(args: argparse.Namespace) -> None:
    args.no_llm = False
    asyncio.run(cmd_build(args))


async def cmd_search(args: argparse.Namespace) -> None:
    async with KnowledgeService() as service:
        result = await service.search_documents(
            args.query,
            limit=args.limit,
            mode=args.mode,
            source_ids=args.source or None,
            doc_type=args.doc_type,
            language=args.language,
        )
    if args.json:
        _print_json(result)
        return
    print(f"查询：{result['query']}（模式 {result['mode']}，命中 {result['count']}）")
    for index, hit in enumerate(result["results"], start=1):
        pages = f" p.{hit['page_numbers']}" if hit["page_numbers"] else ""
        headings = f" [{(' / '.join(hit['headings']))}]" if hit["headings"] else ""
        print(f"\n{index}. [{hit['source_id']}]{pages}{headings} 得分 {hit['score']}")
        print(f"   {_truncate(hit['content'])}")
        print(f"   chunk_id: {hit['chunk_id']}")


async def cmd_cards(args: argparse.Namespace) -> None:
    categories = tuple(args.category or ())
    if args.lexical:
        result = search_card_catalog(args.query, args.kind, args.limit, categories)
    else:
        async with KnowledgeService() as service:
            method = {
                "method": service.search_geo_methods,
                "concept": service.search_geo_concepts,
                "finding": service.search_geo_findings,
                "metric": service.search_geo_metrics,
            }[args.kind]
            kwargs = {"categories": categories} if categories and args.kind == "method" else {}
            result = await method(args.query, limit=args.limit, **kwargs)
    if args.json:
        _print_json(result)
        return
    print(f"查询：{result['query']}（{KIND_LABELS[args.kind]}，命中 {result['count']}）")
    for index, item in enumerate(result["results"], start=1):
        print(f"\n{index}. {item['title']}（{item['category_label']}｜{item['card_id']}）")
        print(f"   {_truncate(item['summary'], 260)}")
        if item.get("steps"):
            print(f"   步骤：{item['steps'][0]}")
        for evidence in item["evidence"][:2]:
            pages = f" p.{evidence['page_numbers']}" if evidence["page_numbers"] else ""
            print(f"   证据：{evidence['source_id']}{pages}「{_truncate(evidence['quote'], 120)}」")


async def cmd_doc(args: argparse.Namespace) -> None:
    async with KnowledgeService() as service:
        payload = await service.get_source_document(args.identifier, include_content=args.content)
    if args.json:
        _print_json(payload)
        return
    print(f"{payload['title']}（{payload['document_id']}）")
    print(f"URI: {payload['uri']}")
    print(f"切片 {payload['chunk_count']}，页码 {payload['page_numbers']}")
    print(f"元数据: {json.dumps(payload['metadata'], ensure_ascii=False)}")
    if args.content:
        print("\n" + (payload.get("content") or "")[:8000])


async def cmd_chunk(args: argparse.Namespace) -> None:
    async with KnowledgeService() as service:
        payload = await service.get_source_chunk(args.chunk_id)
    _print_json(payload)


async def cmd_card(args: argparse.Namespace) -> None:
    payload = await KnowledgeService().get_card(args.card_id)
    _print_json(payload)


async def cmd_related(args: argparse.Namespace) -> None:
    async with KnowledgeService() as service:
        payload = await service.get_related_knowledge(args.card_id, limit=args.limit)
    if args.json:
        _print_json(payload)
        return
    print(f"{payload['title']} 的相关知识：")
    for item in payload["related"]:
        relation = item["relation"]
        print(
            f"  - {item['title']}（{item['kind_label']}）"
            f" 共享标签={relation['shared_tags']} 共享来源={relation['shared_sources']}"
        )


async def cmd_stats(args: argparse.Namespace) -> None:
    async with KnowledgeService() as service:
        payload = await service.stats()
    payload["cards"] = cards_store.card_stats(cards_store.load_cards())
    _print_json(payload)


async def cmd_verify(args: argparse.Namespace) -> None:
    result = await run_acceptance()
    md_path, json_path = write_acceptance(result)
    if args.json:
        _print_json(result)
    else:
        for check in result["checks"]:
            print(f"[{'PASS' if check['passed'] else 'FAIL'}] {check['name']}: {check['detail']}")
        print(f"\n{result['passed']}/{result['total']} 通过；报告：{md_path}")
    if result["passed"] < result["total"] and args.strict:
        raise SystemExit(1)


# --------------------------------------------------------------------- 解析


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="geo-kb", description="GEO 专业知识库（haiku.rag 适配层）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("catalog", help="扫描资料目录")
    p.add_argument("--write", action="store_true", help="写入 catalog/sources.json")
    p.set_defaults(func=cmd_catalog)

    p = sub.add_parser("build", help="全量构建")
    p.add_argument("--only", nargs="+", help="只处理指定 source_id")
    p.add_argument("--force", action="store_true", help="强制重新解析/提炼")
    p.add_argument("--rescan", action="store_true", help="重新扫描资料目录")
    p.add_argument("--no-llm", action="store_true", help="跳过 DeepSeek 知识提炼")
    p.set_defaults(func=lambda args: asyncio.run(cmd_build(args)))

    p = sub.add_parser("update", help="增量更新（同 build）")
    p.add_argument("--only", nargs="+")
    p.add_argument("--force", action="store_true")
    p.add_argument("--rescan", action="store_true")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args: asyncio.run(cmd_build(args)))

    p = sub.add_parser("extract", help="只重跑知识提炼")
    p.add_argument("--only", nargs="+")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=lambda args: _extract_entry(args))

    p = sub.add_parser("search", help="原始文献检索")
    p.add_argument("query")
    p.add_argument("--mode", default="hybrid", choices=["hybrid", "keyword", "vector", "fts"])
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--source", action="append", help="限定 source_id，可重复")
    p.add_argument("--doc-type", dest="doc_type", help="paper/official_guide/industry_report 等")
    p.add_argument("--language", choices=["zh", "en"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args: asyncio.run(cmd_search(args)))

    for kind, help_text in (
        ("methods", "结构化 GEO 方法检索"),
        ("concepts", "专业概念检索"),
        ("findings", "研究发现检索"),
        ("metrics", "评价指标检索"),
    ):
        p = sub.add_parser(kind, help=help_text)
        p.add_argument("query")
        p.add_argument("--limit", type=int, default=5)
        p.add_argument("--category", action="append",
                       help="方法分类，可重复：content_marketing/website_diagnosis/source_channel/measurement/general")
        p.add_argument("--lexical", action="store_true", help="用结构化卡片词法快速检索")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=lambda args: asyncio.run(cmd_cards(args)), kind=kind[:-1])

    p = sub.add_parser("doc", help="查看来源文档")
    p.add_argument("identifier", help="source_id 或 document_id")
    p.add_argument("--content", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args: asyncio.run(cmd_doc(args)))

    p = sub.add_parser("chunk", help="按 chunk_id 回查原文切片")
    p.add_argument("chunk_id")
    p.set_defaults(func=lambda args: asyncio.run(cmd_chunk(args)))

    p = sub.add_parser("card", help="按 card_id 读取结构化知识")
    p.add_argument("card_id")
    p.set_defaults(func=lambda args: asyncio.run(cmd_card(args)))

    p = sub.add_parser("related", help="相关知识")
    p.add_argument("card_id")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args: asyncio.run(cmd_related(args)))

    p = sub.add_parser("stats", help="知识库统计")
    p.set_defaults(func=lambda args: asyncio.run(cmd_stats(args)))

    p = sub.add_parser("verify", help="独立验收")
    p.add_argument("--json", action="store_true")
    p.add_argument("--strict", action="store_true", help="存在未通过项时返回非零退出码")
    p.set_defaults(func=lambda args: asyncio.run(cmd_verify(args)))

    p = sub.add_parser("report", help="重新生成构建报告")
    p.set_defaults(func=lambda args: print(build_report()))

    return parser


def _extract_entry(args: argparse.Namespace) -> None:
    ensure_dirs()
    asyncio.run(run_extraction(only=args.only, force=args.force))
    asyncio.run(sync_cards())
    build_report()


def main(argv: list[str] | None = None) -> None:
    _setup_console()
    if os.environ.get("GEO_KB_TRACE_STALLS") == "1":
        import faulthandler

        faulthandler.dump_traceback_later(120, repeat=True)
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
