from dataclasses import asdict
from urllib.error import HTTPError

from geo_insight.agent.budgets import BudgetExceeded
from geo_insight.delivery.editorial import compose_business_copy
from geo_insight.delivery.geo_methods import geo_method_catalog
from geo_insight.delivery.live_content import generate_business_actions


class BusinessGenerationIncomplete(ValueError):
    """The new model result could not replace a usable answer."""


def _topic(groups, terms):
    return next((group for group in groups
                 if any(term in (group["label"] + (group["prompt"] or "")) for term in terms)), None)


def _retest(groups):
    return {
        "question_ids": [group["question_id"] for group in groups],
        "baseline_definition": "分别记录各题已核对的轮次、目标域及原始引用。",
        "outcome_metrics": ["参考面板目标域出现", "答内目标页引用", "已复核的明确推荐"],
        "comparison_conditions": "发布前后使用相同平台、问题和轮次；分开报告未能检查的结果。",
    }


def _editorial_actions(groups, legal, target):
    if not groups:
        return []
    recommendation = next((item for item in groups if item["kind"] == "recommendation"), groups[0])
    fee = _topic(groups, ("收费", "费用", "报价"))
    check = fee or _topic(groups, ("咨询", "选择", "注意")) or groups[-1]
    social = any(item["domain"] in {"www.iesdouyin.com", "www.douyin.com"}
                 for item in recommendation["panel"]["domains"])
    scoped_groups = [item for item in groups if item["kind"] == recommendation["kind"]]
    return [
        {"title": "制作首次咨询准备短视频和清单" if legal else "为主要问题制作可核对的选择清单",
         "finding_keys": [f"{item['key']}-panel" for item in scoped_groups],
         "method_keys": ["query-intent", "source-and-channel", "same-query-retest"], "channel_key": None,
         "state": "hypothesis", "owner_role": "内容编辑",
         "priority_reason": ("本次推荐问题的参考面板出现抖音分享页，可用自有账号小范围复测。"
                             if social else "本次问题提供了选题，渠道覆盖仍待验证。"),
         "steps": ["从题目整理咨询前要确认的三至五项内容。", "写完整清单和短视频脚本，并以原文核对事实。",
                   "确认自有账号和审核后再安排发布，记录发布页。"],
         "deliverable": "原创文字清单、短视频脚本和复测记录",
         "prerequisites": ["自有渠道及账号权限确认", "事实和业务文案通过审核"],
         "acceptance": "稿件可直接阅读；可查事实有原页；发布记录可与同题复测对照。",
         "retest": _retest(scoped_groups)},
        {"title": "为官网家事服务页拟写费用问答" if legal and fee else "为服务页拟写咨询前准备说明",
         "finding_keys": [f"{check['key']}-panel"], "method_keys": ["query-intent", "readable-website", "same-query-retest"],
         "channel_key": None, "state": "hypothesis", "owner_role": "网站编辑",
         "priority_reason": "用具体问题补足服务页中的决策信息。当前页面差异以目标网页原件为准。",
         "steps": ["确认目标站点，归档服务页的标题、现有段落和预约路径。",
                   "在咨询流程与预约入口之间补充答疑，并核对公开依据。",
                   "核对预发页的正文、作者或审核、更新时间、预约链接和复测题目。"],
         "deliverable": "逐页改动清单与可复制的待审文案",
         "prerequisites": [] if target else ["确认目标机构及官网"],
         "acceptance": "页面位置、原文、改稿与事实来源可以逐项查看。",
         "retest": _retest([check])},
    ]


def build_business_plan(findings, target, channels, snapshot, research, model=None, model_state="rules_only"):
    groups = [item for item in findings["groups"] if item["question_id"]]
    goal = groups[0]["prompt"] if groups else ""
    legal = any(word in " ".join(item["prompt"] for item in groups) for word in ("律师", "律所", "离婚", "家事"))
    rules = geo_method_catalog()
    editorial = _editorial_actions(groups, legal, target)
    generation = {"state": model_state, "rejected": 0, "model": None}
    accepted = []
    if model and groups:
        packet = {"scope_key": snapshot["object_id"], "goal": goal, "target": target and target["name"],
                  "groups": [{key: item[key] for key in ("question_id", "prompt", "label", "kind", "members")} for item in groups],
                  "findings": findings["findings"],
                  "sources": [{"public_url": item["public_url"], "anchor": item["anchor"], "role": item["role"]}
                              for item in findings["sources"] if item.get("anchor")],
                  "channels": [{"key": row["channel_id"], "state": row["state"], "platform": row.get("platform")}
                               for row in channels if row.get("state") == "eligible"]}
        try:
            generated = generate_business_actions(model, packet)
            accepted = generated.pop("actions")
            generation = {"state": "model_supported" if accepted else "needs_review", **generated}
        except BudgetExceeded:
            generation = {"state": "budget_limited", "model": model.model_id}
        except (HTTPError, OSError, ValueError, RuntimeError):
            generation = {"state": "model_unavailable", "model": model.model_id}
    stop = (research or {}).get("stop_reason")
    candidates = []
    domains = {item["domain"] for group in groups for item in group["panel"]["domains"]}
    if legal and domains.intersection({"www.iesdouyin.com", "www.douyin.com"}):
        candidates.append({
            "platform": "律所自有抖音账号", "state": "pending", "channel_role": "candidate",
            "public_entry": "https://creator.douyin.com/",
            "steps": ["由律所确认自有账号及本栏目适用规则。", "审核短视频稿和配套图文后，由账号负责人安排发布。"],
        })
    if legal:
        candidates.append({
            "platform": "《中国律师》律师实务栏目", "state": "pending", "channel_role": "candidate",
            "official_rules_page": "https://www.acla.org.cn/info/13b7edf701dd40a89ecab2e0eeaf3251",
            "official_rules_title": "全国律协刊载的征稿启事",
            "steps": ["确认栏目适配，由律师独立撰写面向同行的原创实务稿。",
                      "按征稿启事准备 Word 全文和作者资料，复核规则后交负责人投稿。"],
        })
    messages = {"invalid_plan": "研究计划校验未通过，以下答复使用已核对的样本和规则。",
                "no_progress": "部分问题缺少可核对来源，建议按复测计划补证。"}
    generation_notes = {"budget_limited": "可用模型预算不足，已保留有依据的分析和原创待审稿。",
                        "model_unavailable": "模型生成未完成，已保留有依据的分析和原创待审稿。",
                        "needs_review": "模型建议未通过规则核对，目前展示可验证的替代行动。"}
    return {**findings, "version": 1, "actions": [*accepted, *editorial], "channel_candidates": candidates,
            "generation": generation, "rule_catalog": [asdict(rule) for rule in rules],
            "retest": _retest(groups), "editorial_drafts": compose_business_copy(groups[0]["label"], legal) if groups else [],
            "open_items": [note for note in (messages.get(stop), generation_notes.get(generation["state"]),
                           None if target else "确认目标机构与官网后，可生成对应网页的改前改后方案。") if note]}


def apply_grounded_plan(plan, grounded):
    actions = []
    for strategy in grounded['strategies']:
        actions.append({'key': strategy['strategy_id'], 'title': strategy['title'], 'state': 'proposed',
            'finding_keys': [], 'method_keys': strategy['geo_method_ids'], 'owner_role': strategy['responsible_role'],
            'priority_reason': strategy['applicability_explanation'], 'steps': strategy['execution_steps'],
            'deliverable': '；'.join(strategy['deliverables']), 'prerequisites': strategy['prerequisites'],
            'acceptance': '；'.join(strategy['acceptance_criteria']), 'diagnosis_id': strategy['diagnosis_id'],
            'business_evidence_ids': strategy['business_evidence_ids'], 'retest': plan.get('retest')})
    return {**plan, 'actions': actions, 'editorial_drafts': [],
            'channel_candidates': (grounded.get('channel_research') or {}).get('plans', []),
            'knowledge_workflow': grounded,
            'generation': {'state': 'knowledge_grounded', 'model': 'deepseek',
                           'knowledge_base_version': grounded['knowledge_base_version']},
            'open_items': [*plan['open_items'], *([] if actions else ['已保留本次研究与知识依据，企业专属策略尚未满足证据条件。'])]}


def persist_grounded_strategies(store, actor, analysis, grounded):
    from geo_insight.core.access import Ref
    from geo_insight.delivery.strategy import StrategyService, StrategyCandidate, ScoringPolicy
    service = StrategyService(store)
    diagnosis = Ref(**analysis['diagnosis'])
    bundle = Ref(**grounded['evidence_bundle'])
    from geo_insight.evidence.store import EvidenceStore
    EvidenceStore(store).read_raw(actor, bundle)
    from geo_insight.analytics.metrics import MetricService
    run_id = MetricService(store).read_snapshot(actor, Ref(**analysis['snapshot']))['scope'].get('collection_run_id') or 'historical'
    with store.transaction() as con:
        con.execute('INSERT OR IGNORE INTO knowledge_run_bundles VALUES (?, ?, ?, ?)',
                    (actor.project_id, bundle.object_id, run_id, grounded['knowledge_base_version']))
    tasks = []
    for item in grounded['strategies']:
        business = tuple(Ref(actor.project_id, 'metrics' if key == analysis['snapshot']['object_id'] else 'raw_evidence', key, 1)
                         for key in item['business_evidence_ids'])
        candidate = StrategyCandidate(analysis['snapshot']['object_id'][:16] + '-' + item['strategy_id'], {},
            {'claim_evidence': 'confirmed'}, steps=tuple(item['execution_steps']), owner_role=item['responsible_role'],
            acceptance=tuple(item['acceptance_criteria']), gate_evidence={'claim_evidence': (diagnosis, bundle, *business)})
        decision = service.decide_strategy(actor, candidate, ScoringPolicy())
        ref = service.record_decision(actor, decision)
        item['ref'] = asdict(ref)
        tasks.append({'task_id': item['strategy_id'], 'ref': asdict(ref), 'diagnosis': asdict(diagnosis),
                      'knowledge_diagnosis_id': item['diagnosis_id'], 'object': item['execution_target'],
                      'owner_role': item['responsible_role'], 'state': 'awaiting_review', 'priority': item['priority'],
                      'steps': item['execution_steps'], 'prerequisites': item['prerequisites'], 'outputs': item['deliverables'],
                      'acceptance': item['acceptance_criteria'], 'gate': decision.gate, 'score_kind': decision.score_kind,
                      'score_coverage': decision.coverage_weight, 'gate_reasons': decision.reasons,
                      'evidence': [asdict(bundle), *[asdict(ref) for ref in business]]})
    return tasks


def finish_business_answer(plan, drafts, publishing, sampling, status):
    content = [item for item in drafts if item["kind"] == "content"]
    website = [item for item in drafts if item["kind"] == "website"]
    fallback = [item for item in plan["editorial_drafts"]
                if (item["kind"] != "article" or not content) and (item["kind"] != "website_outline" or not website)]
    authored = [{"kind": "article", "title": item["proposed"]["title"], "body": item["proposed"]["body"],
                 "state": 'needs_revision' if item['proposed'].get('structured_data',{}).get('editorial_review',{}).get('state') == 'needs_revision' else item["state"],
                 'quality_issues': item['proposed'].get('structured_data',{}).get('editorial_review',{}).get('issues',[]),
                 "origin": "reviewable_artifact", "ref": item["ref"], "evidence": item["evidence"]}
                for item in content]
    public_groups = [{key: value for key, value in group.items() if key != "prompt"} for group in plan["groups"]]
    return {**{key: value for key, value in plan.items() if key not in {"editorial_drafts", "groups"}},
            "groups": public_groups,
            "status": "ready_for_review" if status == "ready_for_review" else "partial",
            "scope": {"included": plan["included"], "planned": sampling.get("planned") or plan["included"]},
            "drafts": [*authored, *fallback], "website_changes": website, "channels": publishing}
