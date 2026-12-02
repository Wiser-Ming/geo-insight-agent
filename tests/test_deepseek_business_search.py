import json

from geo_insight.agent.search import DeepSeekSearchProvider


def test_deepseek_search_uses_documented_endpoint_and_only_returns_actual_links(monkeypatch):
    captured = {}
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, maximum):
            return json.dumps({'results': [{'title': '机构官网', 'url': 'https://firm.example/',
                                          'summary': '机构公开介绍'}]}).encode()
    class Opener:
        def open(self, request, timeout):
            captured['url'] = request.full_url
            captured['payload'] = json.loads(request.data)
            return Response()
    monkeypatch.setattr('geo_insight.agent.search.build_opener', lambda *args: Opener())
    result = DeepSeekSearchProvider('not-a-real-key').probe('真实机构 官网', timeout=2)
    assert captured['url'] == 'https://api.deepseek.com/v1/tools/search'
    assert captured['payload'] == {'query': '真实机构 官网', 'count': 5, 'need_content': False}
    assert result.sources[0].url == 'https://firm.example/'
    assert result.cost_micros == 5000
