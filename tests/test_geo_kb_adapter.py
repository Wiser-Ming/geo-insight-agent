import json
import subprocess

import pytest

from geo_insight.knowledge import geo_kb_adapter


def _client_with(monkeypatch, tmp_path, returncode=0, stdout="", stderr=""):
    fake_python = tmp_path / "python.exe"
    fake_python.write_text("", encoding="utf-8")
    monkeypatch.setattr(geo_kb_adapter, "KB_PYTHON", fake_python)
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(geo_kb_adapter.subprocess, "run", fake_run)
    return geo_kb_adapter.GeoKnowledgeClient(), captured


def test_search_documents_builds_read_only_json_command(monkeypatch, tmp_path):
    payload = {"count": 1, "results": [{"chunk_id": "c1", "source_id": "P01"}]}
    client, captured = _client_with(monkeypatch, tmp_path, stdout=json.dumps(payload))

    result = client.search_documents("GEO 引用可见性", limit=3, source_ids=["P01"], language="zh")

    assert result["results"][0]["chunk_id"] == "c1"
    command = captured["command"]
    assert command[1:3] == ["-m", "geo_kb.cli"]
    assert command[3] == "search"
    assert "--json" in command
    assert command[command.index("--source") + 1] == "P01"
    assert command[command.index("--language") + 1] == "zh"
    assert captured["kwargs"]["cwd"].endswith("knowledge_base")


def test_method_search_uses_methods_subcommand(monkeypatch, tmp_path):
    client, captured = _client_with(monkeypatch, tmp_path, stdout=json.dumps({"results": []}))
    client.search_geo_methods("如何提升引用", limit=2)
    assert captured["command"][3] == "methods"
    assert captured["command"][captured["command"].index("--limit") + 1] == "2"


def test_failure_raises_domain_error(monkeypatch, tmp_path):
    client, _ = _client_with(monkeypatch, tmp_path, returncode=2, stderr="知识库未构建\n")

    with pytest.raises(geo_kb_adapter.GeoKnowledgeUnavailable, match="知识库未构建"):
        client.stats()


def test_non_json_output_is_rejected(monkeypatch, tmp_path):
    client, _ = _client_with(monkeypatch, tmp_path, stdout="not-json")

    with pytest.raises(geo_kb_adapter.GeoKnowledgeUnavailable):
        client.stats()


def test_knowledge_service_normalizes_methods_and_keeps_exact_source(monkeypatch, tmp_path):
    state = tmp_path / "data" / "state.json"
    state.parent.mkdir()
    state.write_text('{"version": 1}', encoding="utf-8")
    monkeypatch.setattr(geo_kb_adapter, "KB_HOME", tmp_path)
    payload = {"results": [
        {"card_id": "m1", "kind": "method", "category": "website_diagnosis", "title": "网站方法",
         "summary": "技术可访问性检查", "preconditions": ["域名归属已证实"], "steps": ["读取公开页面"],
         "required_evidence": ["页面快照"], "platforms": ["Google"], "limitations": ["适用范围有限"],
         "score": 0.4, "evidence": [{"source_id": "G04", "chunk_id": "c1", "quote": "exact quote",
                                     "page_numbers": [], "headings": ["Access"]}]},
        {"card_id": "m2", "kind": "method", "category": "website_diagnosis", "title": "缺原文"},
    ]}
    client, captured = _client_with(monkeypatch, tmp_path, stdout=json.dumps(payload))

    result = geo_kb_adapter.GeoKnowledgeService(client).search_methods("检查官网", domains=["官网诊断"], top_k=2)

    assert len(result) == 1
    assert result[0]["knowledge_id"] == "m1"
    assert result[0]["applicable_conditions"] == ["域名归属已证实"]
    assert result[0]["platform_scope"] == ["Google"]
    assert result[0]["source_refs"][0]["chunk_id"] == "c1"
    assert result[0]["source_refs"][0]["quote"] == "exact quote"
    assert result[0]["knowledge_base_version"].startswith("geo-kb-")
    assert "website_diagnosis" in captured["command"]


def test_doc_uses_unexpanded_quote_and_version_tracks_content_changes(monkeypatch, tmp_path):
    cards = tmp_path / "cards" / "cards.jsonl"
    cards.parent.mkdir()
    cards.write_text('{"card_id": "m1"}', encoding="utf-8")
    monkeypatch.setattr(geo_kb_adapter, "KB_HOME", tmp_path)
    client, _ = _client_with(monkeypatch, tmp_path, stdout=json.dumps({"results": [
        {"chunk_id": "c1", "source_id": "P01", "document_title": "GEO", "page_numbers": [3],
         "content": "expanded context", "anchor_content": "exact evidence"},
    ]}))
    service = geo_kb_adapter.GeoKnowledgeService(client)

    first = service.search_documents("GEO")[0]
    cards.write_text('{"card_id": "m2"}', encoding="utf-8")
    second = service.search_documents("GEO")[0]

    assert first["description"] == "expanded context"
    assert first["source_refs"][0]["quote"] == "exact evidence"
    assert first["source_refs"][0]["page_numbers"] == [3]
    assert first["knowledge_base_version"] != second["knowledge_base_version"]
