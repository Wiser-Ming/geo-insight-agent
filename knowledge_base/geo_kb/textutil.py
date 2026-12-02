"""文本工具：HTML 正文清理、语言识别、引文归一化与切片摘要选择。"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin

from lxml import html as lxml_html

_CJK = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")
_DROP_TAGS = (
    "script",
    "style",
    "noscript",
    "nav",
    "header",
    "footer",
    "aside",
    "form",
    "svg",
    "iframe",
    "template",
    "button",
)


def detect_language(text: str) -> str:
    cjk = len(_CJK.findall(text))
    latin = len(_LATIN.findall(text))
    if cjk == 0 and latin == 0:
        return "unknown"
    return "zh" if cjk >= latin * 0.2 else "en"


def normalize_for_match(text: str) -> str:
    """去掉所有空白与零宽字符，用于引文逐字校验。"""
    text = text.replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"\s+", "", text)


def clean_html(raw: bytes, base_url: str = "") -> str:
    """抽取网页正文，去掉导航、页脚、脚本等样板内容。

    docling 的 HTML 后端会保留整页结构，直接把 Google/Bing 文档页送入会
    把全站导航作为正文入库，因此这里先做一次只读清洗，原始文件不动。
    """
    parser = lxml_html.HTMLParser(encoding="utf-8", recover=True)
    doc = lxml_html.fromstring(raw, parser=parser)
    for tag in _DROP_TAGS:
        for node in doc.xpath(f"//{tag}"):
            node.drop_tree()

    candidates = doc.xpath("//main") or doc.xpath("//article") or doc.xpath("//*[@role='main']")
    root = candidates[0] if candidates else doc.body
    if root is None:
        root = doc

    if base_url:
        for node in root.xpath("//a[@href]"):
            href = (node.get("href") or "").strip()
            if href and not href.startswith(("#", "mailto:", "javascript:")):
                node.set("href", urljoin(base_url, href))
        for node in root.xpath("//img[@src]"):
            src = (node.get("src") or "").strip()
            if src:
                node.set("src", urljoin(base_url, src))

    body = lxml_html.tostring(root, encoding="unicode", method="html")
    title_node = doc.find(".//title")
    title = (title_node.text or "").strip() if title_node is not None else ""
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{title}</title></head><body>{body}</body></html>"
    )


def normalized_html_path(stem: str) -> Path:
    from geo_kb.settings import NORMALIZED_DIR

    NORMALIZED_DIR.mkdir(parents=True, exist_ok=True)
    return NORMALIZED_DIR / f"{stem}.html"


def select_chunks_for_digest(chunks: list, max_chars: int) -> tuple[list, bool]:
    """在字符预算内选择切片，保持原文顺序并尽量均匀覆盖全文。"""
    total = sum(len(c.content) for c in chunks)
    if total <= max_chars:
        return chunks, False
    budget_per_chunk = max(400, max_chars // max(1, len(chunks)))
    if len(chunks) * budget_per_chunk <= max_chars:
        return chunks, False

    max_count = max(1, max_chars // 900)
    if len(chunks) <= max_count:
        return chunks, False
    step = len(chunks) / max_count
    picked_indexes = sorted({int(i * step) for i in range(max_count)})
    return [chunks[i] for i in picked_indexes], True


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def slugify(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", text).strip("-")
    return slug[:limit] or "card"
