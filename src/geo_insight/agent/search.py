from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Protocol
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from geo_insight.agent.providers import _NoRedirect


SYNTHETIC_PUBLIC_QUERY = "四川青禾测试律师事务所 婚姻家事 官网"


@dataclass(frozen=True)
class SearchSource:
    title: str
    url: str
    site: str | None
    summary: str | None = None


@dataclass(frozen=True)
class SearchProbe:
    sources: tuple[SearchSource, ...]
    provider_elapsed_ms: int | None
    request_id: str | None
    source_type: str = "auxiliary_search"
    provider: str = "doubao_custom"
    queried_at: str | None = None
    cost_micros: int | None = None
    raw: bytes = field(default=b"", repr=False)


class SearchProvider(Protocol):
    def probe(self, query: str, *, timeout: float) -> SearchProbe: ...


class DoubaoSearchProvider:
    endpoint = "https://open.feedcoopapi.com/search_api/web_search"

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("Doubao Search credentials are not configured")
        self._api_key = api_key

    def probe(self, query: str, *, timeout: float) -> SearchProbe:
        if query != SYNTHETIC_PUBLIC_QUERY:
            raise PermissionError("Query is outside the approved public probe scope")
        payload = {"Query": query, "SearchType": "web", "Count": 3, "EnableWaiting": False,
                   "Filter": {"NeedUrl": True}}
        request = Request(self.endpoint, data=json.dumps(payload, ensure_ascii=False).encode(),
                          headers={"Authorization": "Bearer " + self._api_key, "Content-Type": "application/json"},
                          method="POST")
        with build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Search response exceeds size limit")
        envelope = json.loads(raw)
        result = envelope.get("Result")
        if not isinstance(result, dict):
            raise ValueError("Search response does not contain a result")
        entries = result.get("WebResults") or []
        if not isinstance(entries, list):
            raise ValueError("Search response results are malformed")
        sources = []
        for entry in entries[:3]:
            if not isinstance(entry, dict) or not isinstance(entry.get("Url"), str):
                continue
            url = entry["Url"]
            try:
                parts = urlsplit(url)
            except ValueError:
                continue
            title = entry.get("Title")
            if parts.scheme in {"https", "http"} and parts.hostname and parts.username is None and isinstance(title, str):
                site = entry.get("SiteName")
                summary = entry.get("Summary") or entry.get("Snippet")
                sources.append(SearchSource(title[:512], url, site[:256] if isinstance(site, str) else None,
                                            summary[:1024] if isinstance(summary, str) else None))
        elapsed = result.get("TimeCost")
        trace = result.get("LogId")
        return SearchProbe(tuple(sources), elapsed if type(elapsed) is int else None,
                           trace[:128] if isinstance(trace, str) else None,
                           queried_at=datetime.now(timezone.utc).isoformat(), raw=raw)


class DeepSeekSearchProvider:
    """Public-business Search API; list prices verified against official docs on 2026-12-02."""
    endpoint = 'https://api.deepseek.com/v1/tools/search'

    def __init__(self, api_key):
        if not api_key:
            raise ValueError('DeepSeek Search credential is unavailable')
        self._api_key = api_key

    def probe(self, query, *, timeout):
        if not 1 <= len(query.strip()) <= 128:
            raise ValueError('Search query must contain 1–128 public characters')
        payload = {'query': query, 'count': 5, 'need_content': False}
        request = Request(self.endpoint, data=json.dumps(payload, ensure_ascii=False).encode(),
                          headers={'Authorization': 'Bearer ' + self._api_key, 'Content-Type': 'application/json'}, method='POST')
        with build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError('Search result exceeds the context limit')
        result = json.loads(raw)
        if not isinstance(result.get('results'), list):
            raise ValueError('Search provider returned malformed results')
        sources = []
        for entry in result['results'][:5]:
            if not isinstance(entry, dict) or not isinstance(entry.get('url'), str):
                continue
            parts = urlsplit(entry['url'])
            if parts.scheme in {'http', 'https'} and parts.hostname and not parts.username:
                sources.append(SearchSource(str(entry.get('title') or '')[:500], entry['url'],
                    str(entry.get('site_name') or '')[:200], str(entry.get('summary') or '')[:1500]))
        return SearchProbe(tuple(sources), None, None, provider='deepseek_search',
                           queried_at=datetime.now(timezone.utc).isoformat(),
                           cost_micros=5000 if result['results'] else 0, raw=raw)
