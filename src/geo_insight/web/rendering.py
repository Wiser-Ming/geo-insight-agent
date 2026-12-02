from html import escape
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from geo_insight.casework.disclosure import CASE_DISCLAIMER
from geo_insight.security.redaction import redact_reference_urls

PREVIEW_CSP = "sandbox; default-src 'none'; script-src 'none'; form-action 'none'; base-uri 'none'; navigate-to 'none'"


def render_markdown(text: str, *, isolated: bool = False) -> str:
    renderer = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").disable("image")
    tokens = renderer.parse(text)
    for block in tokens:
        for token in block.children or ():
            if token.type != "link_open":
                continue
            href = token.attrGet("href") or ""
            try:
                parts = urlsplit(href)
            except ValueError:
                parts = None
            if isolated or parts is None or parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
                token.attrs = {}
            else:
                token.attrSet("rel", "noreferrer noopener")
    return renderer.renderer.render(tokens, renderer.options, {})


def isolated_preview(data: dict, *, case_disclaimer: str = CASE_DISCLAIMER) -> str:
    text = data["text"]
    before = data.get("before")
    view_before = ""
    if before:
        present = ("<dt>" + escape(label) + "</dt><dd>" + escape(redact_reference_urls(", ".join(before.get(key, ())))) + "</dd>"
                   for key, label in (("title", "Title"), ("h1", "H1"), ("meta_description", "Meta")))
        body = "<p>" + escape(redact_reference_urls(" ".join(before.get("body", ())))[:1200]) + "</p>"
        links = "<ul>" + "".join("<li>" + escape(redact_reference_urls(url)) + "</li>"
                                  for url in before.get("internal_links", ())[:5]) + "</ul>"
        view_before = ('<section><h2>当前页面</h2><dl>' + "".join(present) + "</dl>"
                       + "<h3>归档正文摘录</h3>" + body + "<h3>站内链接摘录</h3>" + links + "</section>")
    details = ""
    if text.get("h1"):
        details = "<p>拟用 H1 · " + escape(text["h1"]) + "</p>"
    if text.get("faq"):
        details += "<h4>问答</h4><dl>" + "".join("<dt>" + escape(q) + "</dt><dd>" + escape(a) + "</dd>"
                                                     for q, a in text["faq"]) + "</dl>"
    if text.get("internal_links"):
        details += "<h4>拟用内链</h4><ul>" + "".join("<li>" + escape(redact_reference_urls(url)) + "</li>"
                                                       for url in text["internal_links"]) + "</ul>"
    limit = escape("default-src 'none'; script-src 'none'; form-action 'none'; base-uri 'none'", quote=True)
    disclaimer = "<p>" + escape(case_disclaimer) + "</p>" if case_disclaimer else ""
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>草稿</title>'
            + '<meta http-equiv="Content-Security-Policy" content="' + limit + '">'
            + '<p>研究草稿 · 待专业审核 · 未发布</p>' + disclaimer
            + view_before + '<section><h2>审核稿</h2><h3>' + escape(text["title"]) + '</h3><p>'
            + escape(text["summary"]) + '</p>' + render_markdown(text["body"], isolated=True) + details + '</section></html>')
