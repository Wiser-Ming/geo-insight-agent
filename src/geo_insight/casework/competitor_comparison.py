"""Compare brand behavior in original answers independently of company fact verification."""
import json
from geo_insight.analytics.entities import normalized_name
from geo_insight.core.access import Ref
from geo_insight.evidence.store import EvidenceStore
from geo_insight.observations.imports import ObservationService


def compare_observed_brands(store,actor,candidates,members,*,target_name=None,intents=None):
    observations=ObservationService(store);evidence=EvidenceStore(store);originals={}
    members=list(members)
    for identity in members:
        item=observations.read(actor,Ref(actor.project_id,'observation',identity,1))
        raw=json.loads(evidence.read_raw(actor,item.original))
        originals[identity]=raw.get('answer_markdown') or ''
    result=[]
    for candidate in candidates:
        if normalized_name(candidate['name'])==normalized_name(target_name or ''):continue
        aliases=[candidate['name'],*candidate.get('literal_aliases',[])]
        aliases=[normalized_name(name) for name in aliases if name]
        present=[identity for identity,answer in originals.items()
                 if any(alias in normalized_name(answer) for alias in aliases)]
        if not present:continue
        groups={}
        for identity in members:
            label=(intents or {}).get(identity,'本次推荐型问题')
            group=groups.setdefault(label,{'sample_n':0,'raw_mention_members':[]})
            group['sample_n']+=1
            if identity in present:group['raw_mention_members'].append(identity)
        visibility=candidate.get('visibility') or {}
        checked=visibility.get('reviewed_n',0)==len(members) and bool(members)
        fact_supported=all(candidate.get('eligibility',{}).get(key) for key in ('identity_supported','target_service_supported'))
        result.append({'name':candidate['name'],'sample_n':len(members),'raw_mention_n':len(present),
            'raw_mention_members':present,'raw_checked_members':list(originals),'intent_groups':groups,
            'recommendation_rate':visibility.get('recommendation_n',0)/len(members) if checked else None,
            'recommendation_annotations':candidate.get('mentions',[]),
            'verified_company_facts':candidate.get('public_evidence',[]) if fact_supported else [],
            'basis':'literal_presence_in_original_recommendation_answers',
            'limitation':'原文检出不等于明确推荐，也不证明回答中的企业能力属实；推荐率仅在完整语境复核后计算。'})
    return sorted(result,key=lambda item:(-item['raw_mention_n'],normalized_name(item['name'])))[:3]
