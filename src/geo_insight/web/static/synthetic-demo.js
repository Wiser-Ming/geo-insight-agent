import {renderHomeAnswer} from './workbench-answer.js';
import {appendJourneyEvent} from './workbench-home.js';

export function showSyntheticDemo() {
  document.body.dataset.demo = 'yes';
  const get = (id) => document.getElementById(id);
  const notice = document.createElement('p'); notice.id = 'demo-notice'; notice.className = 'demo-notice';
  notice.textContent = 'Synthetic Demo · 全部企业、观测与成果为合成示例；不调用模型或豆包，不代表业务验证。';
  const leave = document.createElement('a'); leave.href = '/'; leave.textContent = '进入真实工作区'; notice.append(' ', leave);
  get('home-scroll').prepend(notice);
  get('home-title').textContent = '示例研究：本地专业服务如何被找到';
  get('recent-runs').replaceChildren();
  for (const name of ['本地服务研究（合成）','内容与信源分析（合成）']) {
    const row=document.createElement('p');row.className='history-item';row.textContent=name;get('recent-runs').append(row);
  }
  get('collection-existing').replaceChildren(new Option('Synthetic Demo',''));get('collection-existing').disabled=true;
  get('collection-capability').textContent='Synthetic Demo · 无真实登录态、账号信息或平台授权记录。';
  get('home-source').hidden = false; get('home-source').textContent = '合成演示 · 无外部调用';
  get('run-empty').hidden = true;
  get('collection-progress').textContent = 'Synthetic Example · 4 条合成回答；不是豆包采集记录';
  get('home-model').textContent = '演示不使用模型';
  get('home-usage-summary').textContent = '合成演示 · 不产生模型费用';
  for (const button of get('collection-form').querySelectorAll('button')) button.disabled = true;
  get('home-activity').hidden = false;
  for (const [index, kind] of ['plan_created','geo_business_diagnosis','geo_strategy_retrieval','geo_strategy_review'].entries())
    appendJourneyEvent({id: index + 1, sequence: index + 1, kind, at: '2026-01-01T10:00:00+08:00',
      created_at: '2026-01-01T10:00:00+08:00', data: {accepted: 2, query: '合成示例：用户需求与可核验内容',
      knowledge_ids: ['DEMO-METHOD'], reviews: [{passed: true}], revision: 0}});
  const ref = {project_id:'demo',kind:'raw_evidence',object_id:'DEMO-PAGE',revision:1};
  const body = '## 咨询之前，先明确问题\n\n把最想解决的问题、已掌握的资料和希望获得的帮助分开记录。本文是合成咨询准备示例，不包含任何真实机构能力或法律结论。\n\n## 整理一份可以核对的材料目录\n\n按事项顺序列出资料名称、时间和来源。保留原件，线上发送前先删除与咨询无关的个人信息。目录用于与专业人员确认下一步需要核对什么，不保证达到任何程序要求。\n\n## 在第一次沟通中问清服务边界\n\n询问谁负责沟通、服务包含什么、需要补充哪些材料以及怎样确认费用。具体安排以机构正式说明为准。避免把搜索平台中的推荐理由当成机构承诺。\n\n## 常见问题\n\n资料不全能否先咨询？可以先列出已掌握及缺少的内容，再向专业人员询问是否适合预约。怎样比较不同机构？使用相同问题记录回复，并通过真实公开信息核对主体；不要仅凭合成案例或单次推荐判断能力。';
  const data = {status:'partial',scope:{included:4,planned:4},generation:{state:'knowledge_grounded'},
    findings:[{key:'demo-visibility',state:'observed',statement:'合成观测中，青禾服务所出现2/4次；这不是实际推荐率。',evidence:['DEMO-OBS'],limitations:['Synthetic Example']}],
    groups:[], sources:[], original_observations:{}, open_items:['合成材料只用于体验界面；真实运行需配置模型、知识库与平台授权。'],
    actions:[{title:'为实际咨询意图编写有依据的内容',state:'proposed',owner_role:'内容编辑与专业审核人',
      priority_reason:'合成服务页只有简短介绍，需要研究用户是否能找到咨询准备信息。',
      finding_keys:['demo-visibility'],method_keys:['DEMO-METHOD'],steps:['核对已公开的业务范围与真实问题。','撰写完整咨询准备文章，区分建议与事实。','专业人员审核后，由企业确认发布权限。'],
      deliverable:'完整文章与页面改稿示例',acceptance:'事实与证据逐项关联，未核对的能力不进入正文。',prerequisites:['企业确认账号和专业审核']}],
    channel_candidates:[{platform:'合成企业官网栏目',state:'pending',channel_role:'own_channel',topic:'咨询准备指南',
      public_entry:'https://firm.example/guide',steps:['企业确认自有发布权限。','审核合成全文后在预发布环境录入。'],prerequisites:['演示域名不可实际投稿。']}],
    drafts:[{kind:'article',title:'第一次专业咨询前，怎样整理问题与资料',body,state:'pending_review',evidence:[]}],
    website_changes:[{page_url:'https://firm.example/service',before:{title:['青禾服务所（合成）'],meta_description:['合成服务介绍'],h1:[],body:['提供咨询服务（合成事实）。'],internal_links:[]},
      proposed:{title:'青禾服务所（合成）',meta:'合成服务介绍',h1:'咨询服务与准备指南',body:'提供咨询服务（合成事实）。',faq:[],internal_links:[]}}],
    knowledge_workflow:{target_selection:{selected_candidate:{name:'青禾服务所（合成）',visibility:{sample_n:4,mention_n:2},
      eligibility:{identity_supported:true,target_service_supported:true},potential_opportunities:['合成服务页的咨询材料说明需要补充研究。'],public_evidence:[]},
      competitors:[{name:'远川服务所（合成）',visibility:{sample_n:4,mention_n:3},public_evidence:[]}]},
      diagnoses:[{diagnosis_id:'DEMO-DIAGNOSIS',problem_description:'合成页面未提供独立主标题。',confirmed_findings:['合成HTML中的H1为空。'],optimization_hypotheses:['补充清晰主题，后续真实效果须实施后复测。'],limitations:['此处全部是合成示例。'],evidence_bindings:[{evidence_id:'DEMO-PAGE',quote:'提供咨询服务（合成事实）。'}]}],
      knowledge_records:[{knowledge_id:'DEMO-METHOD',title:'示例知识卡：以用户需求组织可核验内容',description:'演示方法记录及原文定位的交互，不是真实检索回执。',
        applicable_conditions:['已核验主体、相关服务和真实用户问题。'],implementation_steps:['梳理真实问题。','为事实提供来源。'],limitations:['不保证任何平台推荐效果。'],
        source_refs:[{source_id:'DEMO-SOURCE',chunk_id:'DEMO-CHUNK',document_title:'Synthetic Example · 原文位置演示',quote:'合成知识片段，仅示意证据查看。',page_numbers:[1]}]}],
      knowledge_queries:[{query:'合成检索记录',knowledge_ids:['DEMO-METHOD']}],review:[],business_evidence:{'DEMO-PAGE':{text:'提供咨询服务（合成事实）。',url:'https://firm.example/service'}}},
    retest:{question_ids:['Q1'],baseline_definition:'4条合成回答仅用于展示基线结构。',comparison_conditions:'真实复测须冻结问题、模式和重复次数；本演示没有效果结果。',outcome_metrics:['品牌原文出现次数','支持来源覆盖','用户意图覆盖']}};
  renderHomeAnswer({businessDelivery:data,detail:{slots:[{position:1,observation_id:'DEMO-OBS'}],plan:{slots:[{question_id:'Q1',prompt:'本地专业服务推荐（合成）'}]}},shareUrl:location.href,
    readAnswer:async()=>({answer:'Synthetic Example：这是为界面演示编写的合成回答，没有真实平台采集。',references:{panel:[],inline:[]}}),
    preview:()=>{const span=document.createElement('span');span.textContent='合成页面预览';return span;}});
  get('home-answer').querySelector('.answer-heading .muted:last-child').textContent='合成示例用于展示方法绑定与审查界面；没有实际模型生成或知识检索。';
}
