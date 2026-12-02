"""用 DeepSeek API 从已入库原文中提炼结构化 GEO 知识。

约束：
- 只处理 catalog 中标记为公开、且允许外发的资料（llm_extraction=true）；
- 每条知识必须有逐字引文，引文不匹配则丢弃，避免模型编造出处；
- 记录 token 用量并受预算上限约束。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone

import httpx

from geo_kb.models import GeoCard, Provenance, SourceEntry, card_id_for
from geo_kb.settings import FAILURES_DIR, USAGE_LOG, app_config, deepseek_api_key
from geo_kb.textutil import normalize_for_match, select_chunks_for_digest, truncate

VALID_KINDS = {"concept", "method", "metric", "finding"}
VALID_CATEGORIES = {"content_marketing", "website_diagnosis", "source_channel", "measurement", "general"}

SYSTEM_PROMPT = """你是 GEO（生成式引擎优化）领域的中文知识工程师。
你的任务：只依据用户给出的原文片段，抽取可复用的专业知识条目。

铁律：
1. 不得使用片段之外的知识、数据、结论或文献；片段没说的一律不写。
2. 每条知识必须附带至少一条逐字原文引文（quote）；引文必须是从给定片段中直接复制的一段连续文字，不得改写、不得拼接、不得加省略号。
3. 数字、比例、实验条件必须与原文完全一致；不确定就省略。
4. 平台归属必须谨慎：只有片段明确说明某平台（如 Google、Bing、豆包、Perplexity）的规则时，才把该平台写入 platforms；研究论文的通用结论不要声称是某个平台的官方规则，尤其不得把 Google/Bing 规则写成豆包规则。
5. 方法是研究结论时，必须在 limitations 或 risks 中写明适用条件与局限。
6. 宁缺勿滥：没有实质信息就返回空数组。

只输出 JSON，不要输出解释文字。"""

SCHEMA_HINT = """返回 JSON 结构：
{
  "cards": [
    {
      "kind": "method|concept|metric|finding",
      "category": "content_marketing|website_diagnosis|source_channel|measurement|general",
      "title": "简短、可检索的中文标题（不超过 30 字）",
      "summary": "2-3 句中文摘要，说明这是什么、解决什么问题（不超过 120 字）",
      "principle": "方法原理或概念定义；无则空字符串",
      "steps": ["可执行的实施步骤，按顺序，最多 5 条"],
      "scenarios": ["适用场景，最多 3 条"],
      "preconditions": ["前置条件，最多 3 条"],
      "required_evidence": ["企业需要准备或核验的证据，最多 3 条"],
      "metrics": ["该方法的评价指标，最多 3 条"],
      "platforms": ["明确适用的平台；无明确说明则留空"],
      "risks": ["风险或误用后果，最多 3 条"],
      "limitations": ["研究局限、适用边界、样本条件，最多 3 条"],
      "tags": ["3-6 个中文或英文关键词"],
      "quotes": [{"chunk_id": "片段编号", "quote": "逐字原文"}]
    }
  ]
}

kind 说明：
- method：可操作的方法（内容营销、官网诊断、信源与渠道建设、测量方法等）
- concept：专业概念或术语定义
- metric：评价指标及其口径
- finding：研究发现、实证结论、影响因素"""


class BudgetExceeded(RuntimeError):
    pass


class DeepSeekExtractor:
    def __init__(self) -> None:
        config = app_config()["extraction"]
        self.config = config
        self.model = str(config["model"])
        self.base_url = str(config["base_url"]).rstrip("/")
        self.api_key = deepseek_api_key()
        self.max_input_tokens = int(config["max_total_input_tokens"])
        self.max_calls = int(config["max_calls_per_run"])
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        if not self.api_key:
            raise RuntimeError(
                "未找到 DeepSeek API Key。请设置用户环境变量 DEEPSEEK_API_KEY 后重试；"
                "也可在 configs/geo_kb.yaml 中改用其它兼容 OpenAI 协议的模型端点。"
            )

    def _check_budget(self, estimated_input_tokens: int) -> None:
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"本次运行调用次数已达上限 {self.max_calls}")
        if self.input_tokens + estimated_input_tokens > self.max_input_tokens:
            raise BudgetExceeded(
                f"输入 token 预算不足：已用 {self.input_tokens}，本次预计 {estimated_input_tokens}，"
                f"上限 {self.max_input_tokens}"
            )

    async def _chat(self, messages: list[dict], client: httpx.AsyncClient) -> dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": float(self.config["temperature"]),
            "max_tokens": int(self.config["max_output_tokens"]),
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=float(self.config["request_timeout"]),
                )
                if response.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError("retryable", request=response.request, response=response)
                response.raise_for_status()
                data = response.json()
                message = (data.get("choices") or [{}])[0].get("message") or {}
                if not str(message.get("content") or "").strip():
                    raise RuntimeError(
                        f"模型返回空内容（finish_reason={data.get('choices', [{}])[0].get('finish_reason')}）"
                    )
                usage = data.get("usage") or {}
                self.input_tokens += int(usage.get("prompt_tokens") or 0)
                self.output_tokens += int(usage.get("completion_tokens") or 0)
                self.calls += 1
                self._log_usage(usage)
                return data
            except Exception as error:  # noqa: BLE001 - 重试后统一抛出
                last_error = error
                await asyncio.sleep(2**attempt)
        raise RuntimeError(f"DeepSeek 调用失败：{last_error}")

    def _log_usage(self, usage: dict) -> None:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model": self.model,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
        }
        with USAGE_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def build_digest(entry: SourceEntry, chunks: list, max_chars: int) -> tuple[str, dict[str, object], bool]:
    selected, sampled = select_chunks_for_digest(chunks, max_chars)
    lookup: dict[str, object] = {}
    blocks = []
    for index, chunk in enumerate(selected, start=1):
        meta = chunk.metadata or {}
        pages = meta.get("page_numbers") or []
        headings = meta.get("headings") or []
        lookup[chunk.id] = chunk
        blocks.append(
            "\n".join(
                [
                    f"### 片段 {index}（chunk_id: {chunk.id}）",
                    f"页码: {pages or '无'}｜章节: {' / '.join(headings) or '无'}",
                    "正文:",
                    truncate(chunk.content, 2600),
                ]
            )
        )
    header = (
        f"文档：{entry.title}\n"
        f"类型：{entry.doc_type}｜语言：{entry.language}｜年份：{entry.year or '未知'}｜"
        f"出版方：{entry.publisher or '未知'}\n"
        f"来源：{entry.url or entry.path or ''}\n"
        f"共提供 {len(selected)} 个片段（原文共 {len(chunks)} 个切片{'，已按预算抽样' if sampled else ''}）。"
    )
    return header + "\n\n" + "\n\n".join(blocks), lookup, sampled


def _parse_json(text: str) -> dict:
    """尽量宽容地解析模型输出：去代码围栏、修尾逗号、补全被截断的括号。"""
    cleaned = text.strip().lstrip("\ufeff").replace("\u200b", "")
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    attempts = [cleaned, re.sub(r",(\s*[}\]])", r"\1", cleaned)]
    for candidate in attempts:
        try:
            return json.loads(candidate, strict=False)
        except json.JSONDecodeError:
            continue
    repaired = _close_truncated_json(cleaned)
    if repaired:
        try:
            return json.loads(repaired, strict=False)
        except json.JSONDecodeError:
            pass
    raise json.JSONDecodeError("无法解析模型输出", cleaned, 0)


def _close_truncated_json(text: str) -> str | None:
    """按括号栈补全被截断的 JSON（字符串内的括号不计）。"""
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]" and stack:
            stack.pop()
    if not stack:
        return None
    suffix = '"' if in_string else ""
    suffix += "".join("}" if opener == "{" else "]" for opener in reversed(stack))
    return text + suffix


def _clean_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _match_quote(quote: str, chunk) -> str | None:
    """在切片正文中定位逐字引文；容忍空格/换行差异与模型截断，不做语义改写。"""
    if not isinstance(quote, str):
        return None
    candidate = quote.strip().strip("“”\"'").strip()
    if len(candidate) < 8:
        return None
    haystack = chunk.content
    if candidate in haystack:
        return candidate
    if normalize_for_match(candidate) in normalize_for_match(haystack):
        return candidate
    # PDF 解析常在中文之间插入空格或换行：按字符序列做空白容忍匹配，
    # 命中后返回原文切片中的真实字符串，保证引文仍是原文。
    normalized = normalize_for_match(candidate)
    for keep in range(min(len(normalized), 160), 23, -4):
        prefix = normalized[:keep]
        if len(prefix) < 24 or len(prefix) < 0.6 * len(normalized):
            break
        pattern = r"\s*".join(re.escape(char) for char in prefix)
        match = re.search(pattern, haystack, flags=re.DOTALL)
        if match:
            return haystack[match.start() : match.end()].strip()
    return None


def build_cards(
    entry: SourceEntry,
    payload: dict,
    lookup: dict[str, object],
    *,
    model: str,
    prompt_version: str,
) -> tuple[list[GeoCard], list[dict]]:
    cards: list[GeoCard] = []
    rejected: list[dict] = []
    seen: set[str] = set()

    for raw in payload.get("cards") or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind", "")).strip()
        title = str(raw.get("title", "")).strip()
        summary = str(raw.get("summary", "")).strip()
        if kind not in VALID_KINDS or not title or not summary:
            rejected.append({"title": title or "<无标题>", "reason": "kind/title/summary 不合法"})
            continue
        category = str(raw.get("category", "general")).strip()
        if category not in VALID_CATEGORIES:
            category = "general"

        sources: list[Provenance] = []
        for item in raw.get("quotes") or []:
            if not isinstance(item, dict):
                continue
            chunk = lookup.get(str(item.get("chunk_id", "")).strip())
            if chunk is None:
                continue
            quote = _match_quote(item.get("quote", ""), chunk)
            if quote is None:
                continue
            meta = chunk.metadata or {}
            sources.append(
                Provenance(
                    source_id=entry.source_id,
                    document_title=entry.title,
                    document_uri=f"geo-kb://{entry.source_id}",
                    chunk_id=chunk.id,
                    page_numbers=list(meta.get("page_numbers") or []),
                    headings=list(meta.get("headings") or []),
                    quote=quote,
                )
            )
        if not sources:
            rejected.append(
                {
                    "source_id": entry.source_id,
                    "title": title,
                    "reason": "没有可逐字核验的引文",
                    "quotes": [
                        {"chunk_id": item.get("chunk_id"), "quote": str(item.get("quote"))[:200]}
                        for item in (raw.get("quotes") or [])
                        if isinstance(item, dict)
                    ],
                }
            )
            continue

        card_id = card_id_for(kind, title)
        if card_id in seen:
            continue
        seen.add(card_id)
        cards.append(
            GeoCard(
                card_id=card_id,
                kind=kind,  # type: ignore[arg-type]
                category=category,
                title=title,
                summary=summary,
                principle=str(raw.get("principle") or "").strip(),
                steps=_clean_list(raw.get("steps")),
                scenarios=_clean_list(raw.get("scenarios")),
                preconditions=_clean_list(raw.get("preconditions")),
                required_evidence=_clean_list(raw.get("required_evidence")),
                metrics=_clean_list(raw.get("metrics")),
                platforms=_clean_list(raw.get("platforms")),
                risks=_clean_list(raw.get("risks")),
                limitations=_clean_list(raw.get("limitations")),
                tags=_clean_list(raw.get("tags")),
                sources=sources,
                model=model,
                prompt_version=prompt_version,
            )
        )
    return cards, rejected


async def extract_source(
    extractor: DeepSeekExtractor, entry: SourceEntry, chunks: list
) -> tuple[list[GeoCard], list[dict]]:
    config = app_config()["extraction"]
    digest, lookup, sampled = build_digest(entry, chunks, int(config["max_chars_per_doc"]))
    estimated_tokens = max(1, len(digest) // 2)
    extractor._check_budget(estimated_tokens)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"{digest}\n\n任务：从以上片段中提炼 GEO 专业知识条目。\n"
                f"要求 3-5 条，最多 6 条；每条都必须引用片段原文。\n"
                "字段保持精炼：summary 不超过 120 字，steps 最多 5 步，其余列表每项不超过 3 条。\n"
                "输出必须是完整、合法的 JSON（不要截断）。\n\n"
                f"{SCHEMA_HINT}"
            ),
        },
    ]
    async with httpx.AsyncClient() as client:
        data = await extractor._chat(messages, client)
        content = data["choices"][0]["message"]["content"]
        try:
            payload = _parse_json(content)
        except json.JSONDecodeError as error:
            FAILURES_DIR.mkdir(parents=True, exist_ok=True)
            dump = FAILURES_DIR / f"{entry.source_id}-{int(time.time())}.txt"
            dump.write_text(content, encoding="utf-8")
            raise RuntimeError(f"模型输出无法解析为 JSON，原文已保存到 {dump}：{error}") from error
        cards, rejected = build_cards(
            entry,
            payload,
            lookup,
            model=extractor.model,
            prompt_version=str(config["prompt_version"]),
        )
        for card in cards:
            card.created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if sampled:
            for card in cards:
                card.tags = list(dict.fromkeys([*card.tags, "抽样片段"]))
        return cards, rejected
