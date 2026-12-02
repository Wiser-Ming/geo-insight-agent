"""Bounded public search leads. A search result never establishes a company fact."""
import base64
from dataclasses import asdict
from hashlib import sha256
import json
from os import environ
from time import monotonic
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from geo_insight.agent.budgets import AttemptRequest, Usage
from geo_insight.agent.events import append_event
from geo_insight.agent.live import public_model_text
from geo_insight.agent.public_sources import PublicRead, PublicSourceService
from geo_insight.agent.run_store import RunService
from geo_insight.agent.search import DeepSeekSearchProvider
from geo_insight.agent.tools import ToolResult
from geo_insight.evidence.store import EvidenceStore, RawDocument
from geo_insight.security.egress import PublicReader
from geo_insight.security.redaction import public_reference_url


class _Results(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.heading = False
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'li' and 'b_algo' in attrs.get('class', '').split():
            self.depth = 1
        elif tag == 'li' and self.depth:
            self.depth += 1
        elif tag == 'h2' and self.depth:
            self.heading = True
        elif tag == 'a' and self.heading:
            url = attrs.get('href', '')
            if urlsplit(url).hostname in {'www.bing.com', 'cn.bing.com'}:
                encoded = parse_qs(urlsplit(url).query).get('u', [''])[0]
                if encoded.startswith('a1'):
                    try:
                        url = base64.urlsafe_b64decode(encoded[2:] + '=' * (-len(encoded[2:]) % 4)).decode()
                    except (ValueError, UnicodeError):
                        return
            if safe := public_reference_url(url):
                if urlsplit(safe).hostname not in {'www.bing.com', 'cn.bing.com'}:
                    self.links.append(safe)

    def handle_endtag(self, tag):
        if tag == 'li' and self.depth:
            self.depth -= 1
        if tag == 'h2':
            self.heading = False


def parse_search_results(html):
    parser = _Results()
    parser.feed(html)
    return tuple(dict.fromkeys(parser.links))[:5]


class BusinessSearch:
    def __init__(self, store, actor, run, reader=None, *, provider=None):
        self.store, self.actor, self.run = store, actor, run
        self.reader = reader or PublicReader()
        self.calls = 0
        key = environ.get('DEEPSEEK_API_KEY', '')
        self.provider = provider or (DeepSeekSearchProvider(key) if key else None)

    def __call__(self, query):
        if not 2 <= len(query.strip()) <= 400 or public_model_text(query) != query:
            raise ValueError('Search requires a bounded public query')
        if self.calls >= 4:
            raise ValueError('Preliminary search budget exhausted')
        self.calls += 1
        runs = RunService(self.store)
        task = 'company-website-search'
        if self.provider is not None:
            return self._api_search(query[:128], runs, task)
        runs.admit_tasks(self.actor, self.run, (task,))
        ticket = runs.reserve(self.actor, self.run, AttemptRequest(f'{task}-{self.calls}', task, 'read_public', 'web_read'))
        host = 'www.bing.com'
        url = f'https://{host}/search?' + urlencode({'q': query, 'count': 5, 'setlang': 'zh-hans'})
        result = PublicSourceService(self.store, self.reader, {self.actor.project_id: frozenset({host, 'cn.bing.com'})}).fetch_public(
            self.actor, PublicRead(self.actor.project_id, url, frozenset({host, 'cn.bing.com'}), ticket.timeout), ticket)
        urls = parse_search_results(result.snapshot.body.decode('utf-8', errors='replace'))
        with self.store.transaction() as con:
            append_event(con, self.run, 'company_website_search', {'query': query, 'urls': list(urls),
                'evidence_id': result.evidence_ref.object_id, 'status': 'leads_found' if urls else 'no_readable_results'})
        return urls

    def _api_search(self, query, runs, task):
        action = task + '-' + sha256(query.encode()).hexdigest()[:24]
        existing = runs.tool_result(self.actor, self.run, action)
        if existing is not None:
            return tuple(existing.data.get('urls', []))
        runs.admit_tasks(self.actor, self.run, (task,))
        ticket = runs.reserve(self.actor, self.run, AttemptRequest(action, task, 'deepseek_search', 'tool',
                                                                   cost_micros=5000, paid=True))
        if not runs.authorize_attempt(self.actor, ticket):
            raise RuntimeError('Search request already consumed')
        before, measured, durable = monotonic(), None, None
        try:
            result = self.provider.probe(query, timeout=ticket.timeout)
            measured = Usage(0, 0, result.cost_micros, monotonic() - before)
            evidence = EvidenceStore(self.store).put_raw(self.actor, RawDocument(result.raw, 'application/json'))
            urls = tuple(safe for source in result.sources if (safe := public_reference_url(source.url)))
            durable = ToolResult('ok', {'urls': urls, 'query': query, 'provider': result.provider,
                                       'queried_at': result.queried_at}, (evidence,), None)
            with self.store.transaction() as con:
                con.execute('INSERT OR IGNORE INTO business_search_receipts VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (self.actor.project_id, self.run.object_id, action, evidence.object_id,
                     result.provider, result.queried_at, query))
                append_event(con, self.run, 'company_website_search', {'query': query, 'urls': list(urls),
                    'evidence_id': evidence.object_id, 'status': 'leads_found' if urls else 'no_readable_results'})
            return urls
        finally:
            runs.settle(self.actor, ticket, measured, tool_result=durable)
