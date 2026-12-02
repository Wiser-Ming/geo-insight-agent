import importlib

from geo_insight.knowledge import geo_kb_adapter


def test_external_knowledge_home_keeps_existing_independent_environment(monkeypatch, tmp_path):
    home = tmp_path / 'existing' / 'knowledge_base'
    monkeypatch.setenv('GEO_KNOWLEDGE_HOME', str(home))
    monkeypatch.setenv('GEO_KNOWLEDGE_PYTHON', str(tmp_path / 'kb-python.exe'))
    try:
        importlib.reload(geo_kb_adapter)
        assert geo_kb_adapter.KB_HOME == home
        assert geo_kb_adapter.KB_PYTHON == tmp_path / 'kb-python.exe'
    finally:
        monkeypatch.delenv('GEO_KNOWLEDGE_HOME')
        monkeypatch.delenv('GEO_KNOWLEDGE_PYTHON')
        importlib.reload(geo_kb_adapter)
