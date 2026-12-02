import http.client
import pytest
from geo_insight.agent.providers import DeepSeekProvider
from geo_insight.agent.models import ModelRequest


def test_truncated_http_body_is_a_handled_transport_failure_without_partial_reply(monkeypatch):
    class Response:
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def read(self,size):raise http.client.IncompleteRead(b'partial')
    class Opener:
        def open(self,*a,**k):return Response()
    monkeypatch.setattr('geo_insight.agent.providers.build_opener',lambda *a:Opener())
    with pytest.raises(OSError,match='transport'):
        DeepSeekProvider('not-a-real-key').invoke(ModelRequest('a','t','deepseek-flash','test',100,100),timeout=2)
