"""Budgeted revision of one saved draft, without collection or strategy regeneration."""
from copy import deepcopy
from dataclasses import asdict,replace
from datetime import datetime, timezone
import json

from geo_insight.agent.live import LiveModel
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref,Role,require_role
from geo_insight.delivery.artifacts import ArtifactRequest,ArtifactService,FactBinding,artifact_row
from geo_insight.delivery.channel_registry import ChannelRegistry
from geo_insight.delivery.live_content import generate_draft,bind_reader_claims,model_claim_review
from geo_insight.delivery.report_revisions import DeliveryRevisionService,DeliveryRevisionConflict


def apply_local_draft(delivery, revised):
    result=deepcopy(delivery); kind=revised['kind']
    old=next((a for a in result['artifacts'] if a['kind']==kind),None)
    if old is None: raise ValueError('没有可修订的对应稿件')
    for owner in (result,result['report']):
        owner['artifacts']=[revised if a['ref']==old['ref'] else a for a in owner['artifacts']]
    from geo_insight.delivery.graph import _claim_status,_delivery_status
    report=result['report']
    report['claim_status']=[c for c in report.get('claim_status',[]) if c.get('artifact')!=old['ref']]
    report['claim_status']+=_claim_status({'artifacts':[revised]})
    previous=report.get('status') or result.get('status') or {}
    context={'provenance':report.get('provenance','browser_live'),
             'sampling_detail':previous.get('sampling_detail',{}),
             'sampling_state':previous.get('sampling','unknown')}
    status=_delivery_status(context,{'artifacts':result['artifacts']},
        report.get('publishing_channels',result.get('publishing_channels',[])),report['claim_status'])
    result['status']=status;report['status']=deepcopy(status)
    report['release_state']=status['release_state']
    business=report['business_delivery']; text=revised['proposed']
    if kind=='content':
        quality=text.get('structured_data',{}).get('editorial_review',{})
        updated={'kind':'article','title':text['title'],'body':text['body'],
                 'state':'needs_revision' if quality.get('state')=='needs_revision' else revised['state'],
                 'quality_issues':quality.get('issues',[]),'origin':'reviewable_artifact',
                 'ref':revised['ref'],'evidence':revised.get('evidence',[])}
        business['drafts']=[updated if a.get('ref')==old['ref'] else a for a in business['drafts']]
    else:
        business['website_changes']=[revised if a.get('ref')==old['ref'] else a for a in business['website_changes']]
    return result


class LocalDraftRevisionService:
    def __init__(self,store): self.store=store

    def revise(self,actor,run,*,kind,expected_revision,instruction,request_key):
        require_role(actor,Role.OPERATOR)
        detail=CollectionService(self.store).status(actor,run)
        delivery=detail.get('delivery') or {}
        if detail['state']!='complete' or delivery.get('revision')!=expected_revision:
            raise DeliveryRevisionConflict('报告已变化或运行尚未结束，请重新打开最新结果。')
        target=Ref(**delivery['report']['target']['ref'])
        with self.store.connection() as con:
            channel_rows=con.execute("""SELECT parent_id,parent_revision FROM lineage_edges
                WHERE project_id=? AND child_kind='collection_delivery' AND child_id=?
                AND child_revision=? AND parent_kind='channel' ORDER BY parent_id,parent_revision""",
                (actor.project_id,run.object_id,expected_revision)).fetchall()
        frozen_channels=tuple(Ref(actor.project_id,'channel',row['parent_id'],row['parent_revision']) for row in channel_rows)
        if frozen_channels!=tuple(ref for ref,_,_ in ChannelRegistry(self.store).for_target(actor,target)):
            raise DeliveryRevisionConflict('渠道依据已更新，请刷新研究报告后再修改稿件。')
        old=next((a for a in delivery.get('artifacts',[]) if a['kind']==kind),None)
        if not old: raise ValueError('本次没有对应的已存稿件。')
        workflow=delivery['report']['business_delivery'].get('knowledge_workflow') or {}
        approved={r['strategy_id'] for r in workflow.get('review',[]) if r.get('passed')}
        strategies=[s for s in workflow.get('strategies',[]) if s['strategy_id'] in approved and
                    (s['execution_target']=='new_content' if kind=='content' else s['execution_target']==old.get('page_url'))]
        if not strategies: raise ValueError('局部改稿需要仍然通过审核的对应策略。')
        configured=LiveModel.configured()
        model=configured.session(self.store,actor,run) if configured else None
        if model is None: raise ValueError('本次模型及项目预算未配置。')
        ref=Ref(**old['ref'])
        with self.store.connection() as con:
            document=json.loads(artifact_row(con,ref)['payload'])
        value=document['request']
        facts=tuple(FactBinding(f['fact_id'],f['statement'],Ref(**f['evidence']),f['anchor']) for f in value['facts'])
        request=ArtifactRequest(value['key'],kind,Ref(**value['diagnosis']),facts,value.get('page_url'),
            Ref(**value['page_before']) if value.get('page_before') else None,
            Ref(**value['strategy']) if value.get('strategy') else None)
        draft=generate_draft(model,kind,ref.object_id,facts,target=delivery['report']['target']['name'],
            before=document.get('before'),links=tuple(document['text'].get('internal_links',[])),strategies=strategies,
            _revision={'request_key':request_key,'requested_changes':instruction,
                       'previous_draft':document['text'],
                       'scope':'仅调整本稿，不能改变已审核策略、企业事实、证据或声称已经发布。'})
        request=replace(request,facts=bind_reader_claims(draft,facts))
        staged=ArtifactService(self.store).stage_artifact(actor,request,draft,previous_revision=ref.revision)
        from geo_insight.delivery.graph import _serialize_drafts
        revised=_serialize_drafts(self.store,actor,ArtifactService(self.store),[staged],[],
            lambda claim:model_claim_review(model,claim,scope=request_key))['artifacts'][0]
        if kind=='website': revised['page_url']=old['page_url']
        result=apply_local_draft(delivery,revised)
        result['_channel_bindings']=[asdict(ref) for ref in frozen_channels]
        saved=DeliveryRevisionService(self.store)._publish(actor,run,(actor.project_id,run.object_id),
            expected_revision,detail['research'],result,datetime.now(timezone.utc))
        if saved is None: raise DeliveryRevisionConflict('改稿已存为待审版本，但报告输入变化，请刷新后核对。')
        return saved
