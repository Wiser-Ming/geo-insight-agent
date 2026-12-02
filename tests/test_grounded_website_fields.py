from dataclasses import replace

from geo_insight.delivery.artifacts import ArtifactRequest, ArtifactService, DraftText, FactBinding
from geo_insight.core.access import Ref
from test_delivery_revisions import _confirmed
from test_imports import project


def test_targeted_heading_change_does_not_force_new_faq(project):
    store, actor, run, snapshot, target = _confirmed(project)
    from geo_insight.delivery.collection_report import delivery_analysis
    analysis = delivery_analysis(store, actor, snapshot, run.object_id, {'gaps': []}, 'browser_live')
    source = analysis['capture_pages'][0]
    draft = DraftText('原服务页面标题', '保留原有介绍，仅补充主标题', '原有服务正文保持可核对。',
                      h1='婚姻家事服务', faq=(), internal_links=('https://brand.example/contact',),
                      structured_data={'grounded_change': {'strategy_ids': ['s1'], 'modified_fields': ['h1']}})
    fact = FactBinding('f1', '提供婚姻家事法律咨询与资料准备说明。', Ref(**source['evidence']), '提供婚姻家事法律咨询与资料准备说明。')
    request = ArtifactRequest(run.object_id, 'website', Ref(**analysis['diagnosis']), (fact,),
                              source['url'], Ref(**source['evidence']))
    result = ArtifactService(store).stage_artifact(actor, request, draft)
    assert result.text.faq == ()
