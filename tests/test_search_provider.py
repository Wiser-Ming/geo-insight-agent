import json

import pytest

from test_bootstrap import implementation


def test_doubao_search_uses_public_query_and_returns_only_http_sources(monkeypatch):
    module = implementation("agent.search")
    received = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return json.dumps({"Result": {"LogId": "probe", "TimeCost": 36, "WebResults": [
                {"Title": "Public example", "Url": "https://public.example/", "SiteName": "Example"},
                {"Title": "Invalid destination", "Url": "ftp://public.example/"},
            ]}}).encode()

    class Opener:
        def open(self, request, timeout):
            received.append((request.full_url, json.loads(request.data), timeout))
            return Reply()

    monkeypatch.setattr(module, "build_opener", lambda *args: Opener())
    provider = module.DoubaoSearchProvider("fixture-key")
    with pytest.raises(PermissionError, match="probe scope"):
        provider.probe("unapproved input", timeout=3)
    assert received == []
    result = provider.probe(module.SYNTHETIC_PUBLIC_QUERY, timeout=3)
    assert received == [("https://open.feedcoopapi.com/search_api/web_search", {
        "Query": module.SYNTHETIC_PUBLIC_QUERY, "SearchType": "web", "Count": 3, "EnableWaiting": False,
        "Filter": {"NeedUrl": True},
    }, 3)]
    assert [source.url for source in result.sources] == ["https://public.example/"]
    assert result.source_type == "auxiliary_search" and result.provider_elapsed_ms == 36
