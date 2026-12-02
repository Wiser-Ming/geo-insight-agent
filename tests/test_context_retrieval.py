from datetime import date

import pytest

from geo_insight.core.access import Actor, Role
from geo_insight.evidence.store import RawDocument
from test_bootstrap import implementation
from test_imports import project


def test_gap_routing_and_budget_preserve_project_evidence(project):
    store, actor, _ = project
    retrieval = implementation("knowledge.retrieval")
    context = implementation("agent.context")
    sources = implementation("agent.public_sources")
    egress = implementation("security.egress")
    catalog = retrieval.KnowledgeIndex(store)
    registered = []
    for domain, text in (("legal", "财产分割婚姻家庭权威来源"), ("brand", "品牌服务介绍 " * 20), ("channel", "机构号发布规则")):
        page = egress.PublicSnapshot(f"https://public.example/{domain}", f"https://public.example/{domain}",
                                     text.encode(), "text/plain", 200, ())
        ref = sources.record_public_snapshot(store, actor, page)
        registered.append(catalog.register(actor, ref, domain, text, "CN", valid_from=date(2025, 1, 1)))
    legal = retrieval.EvidenceQuery("legal_authority", "夫妻财产", "CN", date(2026, 11, 29))
    assert [item.domain for item in catalog.retrieve(actor, legal).snippets] == ["legal"]
    result = catalog.retrieve(actor, retrieval.EvidenceQuery("channel_access", "财产", "CN", date(2026, 11, 29)))
    assert result.state == "no_match"
    snippets = tuple(catalog.load_anchor(actor, key) for key in registered)
    request = context.ContextRequest("核验问题", ("legal_authority",), tuple(reversed(snippets)))
    baseline = context.assemble_context(actor, request, context.ContextPolicy(280, "concat"))
    engineered = context.assemble_context(actor, request, context.ContextPolicy(280, "engineered"))
    assert baseline.accessible_ids == engineered.accessible_ids
    assert engineered.estimated_units <= 280 and registered[0] in engineered.selected_ids
    assert registered[1] in engineered.omitted_ids
    with pytest.raises(PermissionError):
        catalog.load_anchor(Actor("different", actor.actor_id, Role.READER), registered[0])
