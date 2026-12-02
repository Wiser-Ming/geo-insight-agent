import json
import pytest

from geo_insight.security.egress import public_dns_resolve, _validate_destination, ReadDenied


def test_public_dns_api_is_explicit_and_private_answers_remain_blocked(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, maximum):
            return json.dumps({'Status': 0, 'Answer': [{'type': 1, 'data': '10.0.0.1'}]}).encode()
    monkeypatch.setattr('geo_insight.security.egress.urlopen', lambda *args, **kwargs: Response())
    with pytest.raises(ReadDenied, match='public addresses'):
        _validate_destination('https://public.example/', {'public.example'}, public_dns_resolve)


def test_invalid_dns_response_does_not_fall_back_to_unchecked_address(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, maximum): return b'{"Status": 2, "Answer": []}'
    monkeypatch.setattr('geo_insight.security.egress.urlopen', lambda *args, **kwargs: Response())
    with pytest.raises(ReadDenied):
        public_dns_resolve('public.example')
