"""GEO 知识库的只读访问适配器。

设计取舍：
- 不把 haiku.rag / docling / torch 装进主 Agent 环境，避免重型依赖污染；
- 通过知识库自带虚拟环境的 CLI 子进程 + JSON 交互，进程隔离、失败可降级；
- 只暴露只读检索能力，不提供写入、删除或任意代码执行。

用法::

    from geo_insight.knowledge.geo_kb_adapter import GeoKnowledgeClient

    client = GeoKnowledgeClient()
    if client.available:
        hits = client.search_documents("生成式引擎优化 引用", limit=5)
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re
import subprocess
from queue import Queue, Empty
from threading import Thread, Lock
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
KB_HOME = Path(os.environ.get("GEO_KNOWLEDGE_HOME") or PROJECT_ROOT / "knowledge_base")
KB_PYTHON = Path(os.environ.get("GEO_KNOWLEDGE_PYTHON") or KB_HOME.parent / ".venv-kb" / "Scripts" / "python.exe")


class GeoKnowledgeUnavailable(RuntimeError):
    """知识库未构建或运行环境缺失。"""


class GeoKnowledgeClient:
    def __init__(self, *, timeout: float = 55.0, persistent: bool = False) -> None:
        self.timeout = timeout
        self.persistent = persistent
        self._process = None
        self._responses = Queue()
        self._lock = Lock()
        self._cache = {}

    @property
    def available(self) -> bool:
        return KB_PYTHON.exists() and (KB_HOME / "data" / "documents.lancedb").exists()

    def _environment(self) -> dict[str, str]:
        env = dict(os.environ)
        for name in ("DEEPSEEK_API_KEY", "DOUBAO_SEARCH_API_KEY", "GEO_INSIGHT_WORKBENCH_TOKEN"):
            env.pop(name, None)
        env["PYTHONIOENCODING"] = "utf-8"
        env["HF_HOME"] = str(KB_HOME / "data" / "hf_cache")
        env["HAIKU_RAG_CONFIG_PATH"] = str(KB_HOME / "configs" / "kb.yaml")
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        env["LOGFIRE_IGNORE_NO_CONFIG"] = "1"
        env['GEO_KNOWLEDGE_HOME'] = str(KB_HOME)
        return env

    def _run(self, *args: str) -> Any:
        if not KB_PYTHON.exists():
            raise GeoKnowledgeUnavailable(f"未找到知识库虚拟环境：{KB_PYTHON}")
        if self.persistent:
            return self._persistent_run(args)
        try:
            completed = subprocess.run(
                [str(KB_PYTHON), "-m", "geo_kb.cli", *args],
                cwd=str(KB_HOME),
                env=self._environment(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GeoKnowledgeUnavailable("知识库进程不可用或已超时") from error
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()
            raise GeoKnowledgeUnavailable(detail[-1] if detail else "知识库命令执行失败")
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise GeoKnowledgeUnavailable("知识库返回的不是 JSON，请确认版本一致") from error

    def _persistent_run(self, args):
        with self._lock:
            if args in self._cache:
                return json.loads(self._cache[args])
            if self._process is None:
                self._responses = Queue()
                self._process = subprocess.Popen([str(KB_PYTHON), '-u', str(Path(__file__).with_name('worker.py'))],
                    cwd=str(KB_HOME), env=self._environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
                process = self._process
                responses = self._responses
                def receive():
                    for line in process.stdout:
                        responses.put(line)
                    responses.put(None)
                Thread(target=receive, daemon=True).start()
            try:
                self._process.stdin.write(json.dumps({'operation': args[0], 'args': args[1:]}, ensure_ascii=False) + '\n')
                self._process.stdin.flush()
                line = self._responses.get(timeout=self.timeout)
                response = json.loads(line) if line else {}
                if 'result' not in response:
                    raise GeoKnowledgeUnavailable('知识库只读请求未完成：' + response.get('error', 'process_closed'))
                self._cache[args] = json.dumps(response['result'], ensure_ascii=False)
                return response['result']
            except (OSError, Empty, ValueError) as error:
                self.close()
                raise GeoKnowledgeUnavailable('知识库只读进程中断或超时') from error

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            process.stdin.close()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=2)

    # ---------------------------------------------------------------- 检索

    def search_documents(
        self,
        query: str,
        *,
        limit: int = 8,
        mode: str = "hybrid",
        source_ids: list[str] | None = None,
        doc_type: str | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        args = ["search", "--json", "--limit", str(limit), "--mode", mode]
        for source_id in source_ids or []:
            args.extend(["--source", source_id])
        if doc_type:
            args.extend(["--doc-type", doc_type])
        if language:
            args.extend(["--language", language])
        return self._run(*args, "--", query)

    def _search_cards(self, kind: str, query: str, limit: int, categories: tuple[str, ...] = (),
                      *, lexical: bool = False) -> dict[str, Any]:
        args = [kind, "--json", "--limit", str(limit)]
        if lexical:
            args.append("--lexical")
        for category in categories:
            args.extend(("--category", category))
        return self._run(*args, "--", query)

    def search_geo_methods(self, query: str, *, limit: int = 5,
                           categories: tuple[str, ...] = (), lexical: bool = False) -> dict[str, Any]:
        return self._search_cards("methods", query, limit, categories, lexical=lexical)

    def search_geo_concepts(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        return self._search_cards("concepts", query, limit)

    def search_geo_findings(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        return self._search_cards("findings", query, limit)

    def search_geo_metrics(self, query: str, *, limit: int = 5,
                           categories: tuple[str, ...] = (), lexical: bool = False) -> dict[str, Any]:
        return self._search_cards("metrics", query, limit, categories, lexical=lexical)

    def get_source_document(self, identifier: str) -> dict[str, Any]:
        return self._run("doc", "--json", "--", identifier)

    def get_source_chunk(self, chunk_id: str) -> dict[str, Any]:
        return self._run("chunk", "--", chunk_id)

    def get_related_knowledge(self, card_id: str, *, limit: int = 5) -> dict[str, Any]:
        return self._run("related", "--json", "--limit", str(limit), "--", card_id)

    def get_card(self, card_id: str) -> dict[str, Any]:
        return self._run("card", "--", card_id)

    def stats(self) -> dict[str, Any]:
        return self._run("stats")


_DOMAINS = {
    "content_marketing": ("内容营销", "内容优化", "内容建设", "搜索意图"),
    "website_diagnosis": ("官网诊断", "官网优化", "网站诊断", "技术seo"),
    "source_channel": ("信源与渠道", "信源", "渠道", "引用", "发布"),
    "measurement": ("测量与评估", "测量", "评估", "复测", "评价"),
    "general": ("通用", "综合"),
}
_DOMAIN_NAMES = {label: name for name, labels in _DOMAINS.items() for label in (name, *labels)}
_DOC_KINDS = {"paper", "official_guide", "industry_report", "whitepaper", "article", "training"}
_PUBLIC_OR_LOCAL = {"public", "local_public_report"}


def expand_knowledge_query(query):
    mappings = [
        (('引用', '支持', '核验'), 'citation precision recall verifiability authoritative sources'),
        (('重复', '复测', '采样', '评价'), 'repeated sampling visibility measurement evaluation'),
        (('服务', '意图', '内容', '主题'), 'content optimization relevance search intent'),
        (('官网', '技术', '抓取', '可访问'), 'website crawl index accessibility technical SEO'),
        (('一致', '实体', '企业信息'), 'entity information consistency'),
        (('发布', '渠道', '信源'), 'source distribution owned third party publication channels'),
    ]
    terms = [english for needles, english in mappings if any(word in query for word in needles)]
    return (query + ' ' + ' '.join(terms))[:500]


def primary_knowledge_query(query, domain):
    text = query.casefold()
    if domain == 'content_marketing':
        return 'people-first helpful reliable content', ['G03']
    if domain == 'website_diagnosis' and any(word in text for word in ('撰写','服务内容','原创','内容营销','用户需求')):
        return 'people-first helpful reliable content', ['G03']
    if domain == 'website_diagnosis' and any(word in text for word in ('h1', 'h2', '标题', '层级')):
        return 'headings subheadings', ['G02']
    if any(word in text for word in ('语义支持', '引用准确', '是否支持', '可核对')):
        return 'citation precision recall verifiability', ['P02']
    if domain == 'measurement' and any(word in text for word in ('重复', '复测', '波动', '多次')):
        return 'repeated sampling measurement visibility', ['P04', 'P08']
    return expand_knowledge_query(query), ['paper', 'official_guide']


class GeoKnowledgeService:
    """Agent-facing structured knowledge and original-source access."""

    def __init__(self, client: GeoKnowledgeClient | None = None):
        self.client = client if client is not None else GeoKnowledgeClient()

    @property
    def available(self) -> bool:
        return self.client.available

    @property
    def version(self) -> str:
        digest = sha256()
        for name in ("data/state.json", "cards/cards.jsonl", "catalog/sources.json",
                     "configs/kb.yaml", "configs/geo_kb.yaml"):
            digest.update(name.encode("utf-8"))
            try:
                digest.update((KB_HOME / name).read_bytes())
            except FileNotFoundError:
                continue
        return "geo-kb-" + digest.hexdigest()[:20]

    @staticmethod
    def _query(query: str, top_k: int) -> str:
        query = query.strip()
        if not query or len(query) > 500 or type(top_k) is not int or not 1 <= top_k <= 30:
            raise ValueError("知识检索需要 1–500 字符的查询，结果限制为 1–30 条")
        return query

    @staticmethod
    def _categories(domains) -> tuple[str, ...]:
        return tuple(dict.fromkeys(_DOMAIN_NAMES[name.strip().casefold()] for name in domains or ()
                                   if name.strip().casefold() in _DOMAIN_NAMES))

    @staticmethod
    def _catalog() -> dict[str, Any]:
        path = KB_HOME / "catalog" / "sources.json"
        if not path.is_file():
            return {}
        return {item["source_id"]: item for item in json.loads(path.read_bytes())}

    @staticmethod
    def _source(item: dict, catalog: dict) -> dict | None:
        source_id, chunk_id, quote = (item.get(key) for key in ("source_id", "chunk_id", "quote"))
        source = catalog.get(source_id, {})
        if (not source_id or not chunk_id or not quote or
                (catalog and source.get("visibility") not in _PUBLIC_OR_LOCAL)):
            return None
        return {
            "source_id": source_id, "chunk_id": chunk_id,
            "document_title": item.get("document_title") or source.get("title", ""),
            "document_uri": item.get("document_uri") or f"geo-kb://{source_id}",
            "page_numbers": item.get("page_numbers") or [], "headings": item.get("headings") or [],
            "quote": quote[:800], "source_type": source.get("doc_type"),
            "source_url": source.get("url"), "visibility": source.get("visibility"),
        }

    @staticmethod
    def _card(item: dict, version: str, catalog: dict) -> dict | None:
        entries = item.get("evidence") or item.get("sources") or ()
        refs = [GeoKnowledgeService._source(entry, catalog) for entry in entries]
        if not refs or any(ref is None for ref in refs):
            return None
        return {
            "knowledge_id": item["card_id"], "knowledge_type": item["kind"], "domain": item.get("category"),
            "title": item["title"], "description": item.get("summary", ""), "principle": item.get("principle", ""),
            "applicable_conditions": item.get("preconditions") or [], "implementation_steps": item.get("steps") or [],
            "required_evidence": item.get("required_evidence") or [], "limitations": item.get("limitations") or [],
            "platform_scope": item.get("platforms") or [], "risks": item.get("risks") or [],
            "metrics": item.get("metrics") or [], "status": item.get("status"),
            "source_refs": refs[:5], "retrieval_score": item.get("score"), "knowledge_base_version": version,
        }

    def _records(self, entries: list[dict], version: str, top_k: int) -> list[dict]:
        catalog = self._catalog()
        records = {}
        for entry in entries:
            if (record := self._card(entry, version, catalog)) is not None:
                records.setdefault(record["knowledge_id"], record)
        return list(records.values())[:top_k]

    def search_methods(self, query: str, *, domains: list[str] | None = None, top_k: int = 5,
                       semantic: bool = False) -> list[dict]:
        query = self._query(query, top_k)
        categories = self._categories(domains)
        if domains and not categories:
            return []
        version = self.version
        return self._records(self.client.search_geo_methods(query, limit=top_k, categories=categories,
                                                            lexical=not semantic)["results"], version, top_k)

    def search_evaluation_methods(self, query: str, *, domains: list[str] | None = None,
                                  top_k: int = 5) -> list[dict]:
        query = self._query(query, top_k)
        categories = self._categories(domains)
        if domains and not categories:
            return []
        version = self.version
        return self._records(self.client.search_geo_metrics(query, limit=top_k, categories=categories,
                                                            lexical=True)["results"], version, top_k)

    def search_documents(self, query: str, *, domains: list[str] | None = None, top_k: int = 5,
                         mode: str = "hybrid", language: str | None = None) -> list[dict]:
        query = self._query(query, top_k)
        catalog = self._catalog()
        kinds = {name for name in domains or () if name in _DOC_KINDS}
        source_ids = {name for name in domains or () if re.fullmatch(r"[CGP]\d{2,4}", name)}
        if kinds:
            source_ids.update(sid for sid, source in catalog.items() if source.get("doc_type") in kinds)
        version = self.version
        result = self.client.search_documents(query, limit=top_k, mode=mode,
                                              source_ids=sorted(source_ids) or None, language=language)
        records = []
        for hit in result["results"]:
            content = hit.get("content") or ""
            ref = self._source({**hit, "quote": hit.get("anchor_content") or content}, catalog)
            if ref:
                records.append({
                    "knowledge_id": hit["chunk_id"], "knowledge_type": "document", "title": ref["document_title"],
                    "description": content[:1200], "applicable_conditions": [], "implementation_steps": [],
                    "required_evidence": [], "limitations": [], "platform_scope": [], "source_refs": [ref],
                    "language": hit.get("language"), "context_expanded": bool(hit.get("expanded")),
                    "retrieval_score": hit.get("score"), "knowledge_base_version": version,
                })
        return records

    def get_method_details(self, method_id: str) -> dict:
        card = self._card(self.client.get_card(method_id), self.version, self._catalog())
        if not card or card["knowledge_type"] != "method":
            raise LookupError("未找到带原文定位的 GEO 方法")
        return card

    def get_source_evidence(self, evidence_id: str) -> dict:
        chunk = self.client.get_source_chunk(evidence_id)
        ref = self._source({**chunk, "quote": chunk.get("content")}, self._catalog())
        if ref is None:
            raise LookupError("未找到当前范围内可读取的原文片段")
        return {**ref, "content": chunk["content"][:6000], "knowledge_base_version": self.version}

    def get_related_knowledge(self, knowledge_id: str) -> list[dict]:
        return self._records(self.client.get_related_knowledge(knowledge_id)["related"], self.version, 5)
