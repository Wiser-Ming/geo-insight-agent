import {mountArtifacts, openArtifact, closeArtifact} from './agent-workspace.js';
const byId = (id) => document.getElementById(id);
const states = {observed: "本次观察", archived_quote: "原文摘录", needs_review: "待核对", hypothesis: "待验证",
  proposed: "待执行", pending_review: "待专业审核", approved: "已审核", pending: "待核验",
  eligible: "渠道条件已核验", blocked: "条件未满足", reference_only: "仅作参考",
  archived: "已归档原文", conflicting_versions: "原页版本待核对", reference_seen: "面板或正文可见", needs_revision: '需修改后复审'};

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, callback, className) {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", () => void callback(element));
  return element;
}

function sourceLink(value, label) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password ||
        /(^|\.)doubao\.com$/i.test(url.hostname) && /^\/chat\//.test(url.pathname)) return null;
    const link = node("a", label || url.hostname);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return null;
  }
}

function addLink(parent, value, label) {
  const link = sourceLink(value, label);
  if (link) parent.append(link);
}

function list(values, ordered = false) {
  const result = node(ordered ? "ol" : "ul");
  result.append(...(values || []).map((value) => node("li", value)));
  return result;
}

function labeled(label, value) {
  const item = node("p");
  item.append(node("strong", label + "　"), document.createTextNode(value || "待核对"));
  return item;
}

function prose(text) {
  const body = node("div", null, "answer-prose");
  for (const value of String(text || "").split(/\r?\n/)) {
    const line = value.trim();
    if (!line) continue;
    const heading = /^#{1,6}\s+(.+)$/.exec(line);
    body.append(node(heading ? "h4" : "p", heading ? heading[1] : line));
  }
  return body;
}

function dataSection(id, name) {
  const section = node("section", null, "answer-chapter");
  section.id = id;
  section.tabIndex = -1;
  section.append(node("h3", name));
  return section;
}

export function jumpToAnswer(id) {
  if (openArtifact(id)) return;
  const target = byId(id);
  if (!target || target.closest("[hidden]")) return;
  target.scrollIntoView({block: "start"});
  target.focus({preventScroll: true});
}

let proofRequest = 0;
let proofTrigger;
let proofAddedRevision = false;
const dialog = byId("home-proof");
dialog.addEventListener("close", () => {
  proofRequest++;
  if (proofTrigger?.isConnected) proofTrigger.focus({preventScroll: true});
  proofTrigger = null;
  const current = new URL(location.href);
  if (current.searchParams.has("proof")) {
    current.searchParams.delete("proof");
    if (proofAddedRevision) current.searchParams.delete("answer");
    history.replaceState(null, "", current);
  }
  proofAddedRevision = false;
});

export function clearHomeAnswer() {
  closeArtifact();
  proofRequest++;
  proofTrigger = null;
  if (dialog.open) dialog.close();
  const answer = byId("home-answer");
  answer.hidden = true;
  answer.replaceChildren();
}

function showProof(trigger, proofs, options, proofKey) {
  proofRequest++;
  proofTrigger = trigger;
  const body = byId("home-proof-body");
  body.replaceChildren(...proofs.map((finding) => node("p", finding.statement)));
  const ids = new Set(proofs.flatMap((item) => item.evidence || []));
  const pages = new Set(proofs.flatMap((item) => [item.source_page_key, ...(item.metric?.sources || []).map((source) => source.page_key)]).filter(Boolean));
  const counts = new Map(proofs.flatMap((item) => (item.metric?.sources || []).map((source) =>
    [source.page_key, `${source.numerator_members.length}/${item.metric.denominator_members.length}`])));
  if (proofKey) {
    proofAddedRevision = !new URL(location.href).searchParams.has("answer");
    const current = new URL(options.shareUrl);
    current.searchParams.set("proof", proofKey);
    history.replaceState(null, "", current);
  }
  if (!dialog.open) dialog.showModal();
  for (const item of options.businessDelivery.sources || []) {
    if (pages.has(item.page_key)) {
      const row = node("p", null, "answer-proof-source");
      addLink(row, item.public_url, item.title || item.public_url);
      row.append(" · " + (states[item.verification_state] || "待核对"));
      if (counts.has(item.page_key)) row.append(` · ${counts.get(item.page_key)} 条`);
      if (item.anchor) row.append(node("blockquote", item.anchor));
      body.append(row);
    }
  }
  const observations = options.detail.slots.filter((slot) => ids.has(slot.observation_id));
  const entries = node("ul", null, "proof-observations");
  for (const slot of observations) {
    const task = options.detail.plan.slots[slot.position - 1];
    const row = node("li", task.prompt);
    row.append(button("查看原回答", async () => {
      const key = ++proofRequest;
      response.replaceChildren(node("p", "正在读取原回答…"));
      try {
        const revision = options.businessDelivery.reference_revisions?.[slot.observation_id];
        const data = await options.readAnswer(slot.observation_id, revision);
        if (key !== proofRequest || !dialog.open) return;
        response.replaceChildren(node("h3", task.prompt), prose(data.answer));
        for (const side of ["panel", "inline"]) {
          const references = data.references?.[side] || [];
          if (!references.length) continue;
          const section = node("div");
          section.append(node("h4", side === "panel" ? "参考面板" : "答内引用"));
          for (const reference of references) {
            const paragraph = node("p");
            addLink(paragraph, reference.url, reference.title || reference.url);
            if (reference.anchor) paragraph.append(" " + reference.anchor);
            section.append(paragraph);
          }
          response.append(section);
        }
      } catch {
        if (key === proofRequest) response.replaceChildren(node("p", "原回答暂时无法读取。"));
      }
    }));
    entries.append(row);
  }
  const response = node("div", null, "proof-response");
  response.setAttribute("aria-live", "polite");
  if (observations.length) body.append(node("h3", "相关问答"), entries, response);
}

function findingsSection(options) {
  const data = options.businessDelivery;
  const findings = data.findings || [];
  const section = dataSection("answer-findings", "关键结论");
  section.append(node("p", `结论基于 ${data.scope.included} 条已入库回答，共计划 ${data.scope.planned} 条。`));
  const entries = node("ul", null, "answer-findings");
  const selected = [
    findings.find((item) => item.key === "recommendation-panel"),
    findings.find((item) => item.metric?.kind === "panel" && /收费|费用|报价/.test(item.statement)),
    findings.find((item) => item.key === "knowledge-panel"),
  ].filter(Boolean);
  const headline = new Set((selected.length ? selected : findings).slice(0, 3));
  const detail = node("details", null, "answer-more");
  detail.append(node("summary", `查看全部 ${findings.length} 项发现`));
  const extras = node("ul", null, "answer-findings");
  for (const [index, finding] of findings.entries()) {
    const row = node("li");
    const label = node("span", states[finding.state] || "待核对", "answer-label");
    const trigger = button("查看依据", (element) => showProof(element, [finding], options, `finding-${index + 1}`), "answer-cite");
    trigger.dataset.answerProof = `finding-${index + 1}`;
    row.append(label, node("span", finding.statement), trigger);
    for (const note of finding.limitations || []) row.append(node("p", note, "muted"));
    (headline.has(finding) ? entries : extras).append(row);
  }
  section.append(entries);
  if (extras.childNodes.length) { detail.append(extras); section.append(detail); }
  return section;
}

function actionsSection(options) {
  const {actions, findings, rule_catalog: rules} = options.businessDelivery;
  const section = dataSection("answer-actions", "接下来怎么做");
  const catalogue = new Map((rules || []).map((item) => [item.key, item]));
  const all = node("ol", null, "answer-actions");
  for (const [index, action] of actions.entries()) {
    const row = node("li");
    row.append(node("h4", action.title), node("p", [action.owner_role, states[action.state]].filter(Boolean).join(" · "), "muted"),
      node("p", action.priority_reason), list(action.steps, true), labeled("交付物", action.deliverable),
      labeled("完成标准", action.acceptance));
    if (action.prerequisites?.length) row.append(labeled("开工条件", action.prerequisites.join("；")));
    if (action.retest?.outcome_metrics?.length) row.append(labeled("复测", action.retest.outcome_metrics.join("、")));
    const proofs = findings.filter((item) => action.finding_keys?.includes(item.key));
    if (proofs.length) {
      const trigger = button("查看依据", (element) => showProof(element, proofs, options, `action-${index + 1}`), "answer-cite");
      trigger.dataset.answerProof = `action-${index + 1}`;
      row.append(trigger);
    }
    const methods = node("div", null, "answer-links");
    const methodLabels = {"query-intent": "意图匹配", "primary-facts": "事实核验", "source-and-channel": "来源与渠道",
      "readable-website": "网站可读性", "same-query-retest": "同题复测", "legal-promotion": "律师推广要求"};
    const channel = options.businessDelivery.channels?.find((item) => item.channel_id === action.channel_key);
    if (channel) row.append(labeled("执行渠道", channel.platform));
    for (const id of action.method_keys || []) {
      addLink(methods, catalogue.get(id)?.source_url, methodLabels[id]);
      const knowledge = options.businessDelivery.knowledge_workflow?.knowledge_records?.find((item) => item.knowledge_id === id);
      if (knowledge) methods.append(button(`方法依据：${knowledge.title}`, () => jumpToAnswer('answer-knowledge')));
    }
    const diagnosis = options.businessDelivery.knowledge_workflow?.diagnoses?.find((item) => item.diagnosis_id === action.diagnosis_id);
    if (diagnosis) {
      const proofs = node('details', null, 'answer-more');
      proofs.append(node('summary', '企业事实依据'), node('p', diagnosis.problem_description));
      for (const binding of diagnosis.evidence_bindings || []) proofs.append(node('blockquote', binding.quote));
      row.append(proofs);
    }
    if (methods.childNodes.length) row.append(methods);
    all.append(row);
  }
  section.append(all);
  return section;
}

function targetSection(workflow, options) {
  const section = dataSection('answer-target', '本次研究的企业');
  const selection = workflow.target_selection || {};
  const target = selection.selected_candidate;
  if (!target) {
    section.append(node('p', '本轮暂未找到同时具备业务证据和明确优化机会的目标。采样中的品牌记录完整保留。'));
    return section;
  }
  section.append(node('h4', target.name), list(target.potential_opportunities || []));
  const counts = target.visibility || {};
  section.append(node('p', `推荐型样本 ${counts.sample_n || 0} 条，已审核提及 ${counts.mention_n || 0} 条。`));
  if (counts.candidate_mention_n) section.append(node('p', `另有 ${counts.candidate_mention_n} 条原文中的品牌出现待复核。`, 'muted'));
  for (const evidence of target.public_evidence || []) {
    const item = node('div', null, 'answer-company-source');
    if (evidence.identity_excerpt) item.append(node('blockquote', evidence.identity_excerpt));
    if (evidence.service_excerpt) item.append(node('p', evidence.service_excerpt));
    addLink(item, evidence.url, '企业资料来源');
    section.append(item);
  }
  if (selection.competitors?.length) {
    section.append(node('h4', '相关竞品'));
    for (const competitor of selection.competitors) {
      section.append(node('p', `${competitor.name} · 已审核推荐 ${competitor.visibility?.recommendation_n || 0} 次`),
        node('p', competitor.selection_reason, 'muted'));
    }
  }
  if (selection.observation_comparisons?.length) {
    const comparison = node('section'); comparison.id = 'answer-observation-competitors';
    comparison.append(node('h4','同题品牌原文对照'),node('p','以下出现次数直接回查本轮推荐型原回答；不等于已审核推荐，也不证明回答中的企业能力。','muted'));
    for (const item of selection.observation_comparisons) {
      const entry = node('details',null,'answer-more');
      entry.append(node('summary',`${item.name} · 原文检出 ${item.raw_mention_n}/${item.sample_n} 条`));
      for (const [intent, group] of Object.entries(item.intent_groups || {}))
        entry.append(node('p',`${intent}：${group.raw_mention_members.length}/${group.sample_n} 条`));
      if (item.raw_mention_members?.length && options?.readAnswer) entry.append(button('查看出现该品牌的回答',
        (trigger)=>showProof(trigger,[{statement:`${item.name}在本轮原文中的出现记录`,evidence:item.raw_mention_members}],options)));
      for (const fact of item.verified_company_facts || []) {
        if (fact.service_excerpt) entry.append(node('blockquote',fact.service_excerpt));
        addLink(entry,fact.url,'已核验的企业资料');
      }
      comparison.append(entry);
    }
    section.append(comparison);
  }
  const researched = (selection.candidates || []).filter((item) => item.public_evidence?.length).length;
  if (selection.candidates?.length) section.append(node('p',
    `共发现 ${selection.candidates.length} 家候选，${researched} 家取得可回查的主体或业务资料。`, 'muted'));
  return section;
}

function diagnosisSection(workflow) {
  const section = dataSection('answer-diagnosis', '企业诊断与优化机会');
  for (const item of workflow.diagnoses || []) {
    section.append(node('h4', item.problem_description), list(item.confirmed_findings));
    if (item.optimization_hypotheses?.length) section.append(labeled('优化假设', item.optimization_hypotheses.join('；')));
    const evidence = node('details', null, 'answer-more');
    evidence.append(node('summary', '查看诊断依据与限制'));
    for (const binding of item.evidence_bindings || []) evidence.append(node('blockquote', binding.quote));
    evidence.append(list(item.limitations || []));
    section.append(evidence);
  }
  if (!workflow.diagnoses?.length) section.append(node('p', '已保留采样结果；企业诊断还需要足够的事实依据。'));
  return section;
}

function knowledgeSection(workflow) {
  const section = dataSection('answer-knowledge', '使用了哪些专业方法');
  section.append(node('p', `${workflow.knowledge_records?.length || 0} 项可回查知识依据。方法适用性仍须结合企业条件，不能视为豆包内部规则。`, 'muted'));
  const used = new Set((workflow.strategies || []).flatMap((item) => item.geo_method_ids || []));
  for (const item of workflow.knowledge_records || []) {
    const entry = node('details', null, 'answer-more');
    entry.append(node('summary', `${item.title} · ${used.has(item.knowledge_id) ? '用于策略' : '研究参考'}`));
    if (item.description) entry.append(node('p', item.description));
    if (item.applicable_conditions?.length) entry.append(labeled('适用条件', item.applicable_conditions.join('；')));
    if (item.implementation_steps?.length) entry.append(list(item.implementation_steps, true));
    if (item.platform_scope?.length) entry.append(labeled('适用平台', item.platform_scope.join('、')));
    entry.append(list(item.limitations));
    for (const source of item.source_refs || []) {
      const title = [source.document_title || source.source_id,
        source.page_numbers?.length ? `第 ${source.page_numbers.join('、')} 页` : (source.headings || []).join(' / ')].filter(Boolean).join(' · ');
      entry.append(node('p', title), node('blockquote', source.quote));
      addLink(entry, source.source_url, '原始专业文献');
    }
    section.append(entry);
  }
  const detail = node('details', null, 'answer-more');
  detail.append(node('summary', '查看检索与策略审查记录'));
  for (const query of workflow.knowledge_queries || []) detail.append(node('p', `检索：${query.query} · ${query.knowledge_ids?.length || 0} 项依据`));
  for (const review of workflow.review || []) detail.append(node('p', `${review.strategy_id} · ${review.passed ? '已通过核心审查' : '未进入正式策略'}`),
    list([...(review.issues || []), ...(review.revision_actions || [])]));
  detail.append(list(workflow.excluded_methods || []), node('p', workflow.knowledge_base_version || '', 'muted'));
  section.append(detail);
  return section;
}

async function copy(value, status) {
  try {
    await navigator.clipboard.writeText(value);
    status.textContent = "已复制。";
  } catch {
    status.textContent = "复制暂不可用，可选中正文或下载后复制。";
  }
}

function downloadText(value, name) {
  const url = URL.createObjectURL(new Blob([value], {type: "text/markdown;charset=utf-8"}));
  const link = node("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function appendDraftEvidence(container, draft, options) {
  if (!draft.evidence?.length) return;
  const list = node("details", null, "answer-more");
  list.append(node("summary", "稿件依据"));
  const original = options.businessDelivery.original_observations || {};
  for (const fact of draft.evidence) {
    const member = original[fact.evidence?.object_id];
    const source = options.businessDelivery.sources?.find((item) => item.evidence_ref?.object_id === fact.evidence?.object_id);
    const line = node("p", fact.statement);
    if (member || source) {
      line.append(button("查看依据", (element) => showProof(element, [{
        statement: fact.statement, evidence: member ? [member] : [], source_page_key: source?.page_key,
      }], options), "answer-cite"));
    }
    if (fact.anchor && fact.anchor !== fact.statement) line.append(node("blockquote", fact.anchor));
    list.append(line);
  }
  container.append(list);
}

function draftSection(data, status, options) {
  const section = dataSection("answer-drafts", "渠道与稿件");
  const candidates = [...(data.channels || []).filter((item) => item.channel_role !== "observed_source"),
    ...(data.channel_candidates || data.knowledge_workflow?.channel_research?.plans || [])];
  if (!data.channel_candidates?.length && data.knowledge_workflow?.channel_research?.plans?.length) {
    candidates.push(...data.knowledge_workflow.channel_research.plans);
  }
  const displayed = new Set();
  for (const channel of candidates) {
    const key = channel.platform + (channel.public_entry || '');
    if (displayed.has(key)) continue;
    displayed.add(key);
    const item = node("div", null, "answer-channel");
    item.append(node("h4", channel.platform), node("p", states[channel.state] || "待核验", "muted"));
    if (channel.submission_method) item.append(labeled("投稿方式", channel.submission_method));
    const links = node("div", null, "answer-links");
    addLink(links, channel.official_rules_page, channel.official_rules_title || "官方规则");
    if (channel.channel_role === "candidate") addLink(links, channel.public_entry, "进入平台核对账号");
    if (channel.publisher_entry_state === "verified") addLink(links, channel.publisher_entry, "官方发布入口");
    if (links.childNodes.length) item.append(links);
    if (channel.steps?.length) item.append(list(channel.steps, true));
    if (channel.topic) item.append(labeled('发布主题', channel.topic));
    if (channel.prerequisites?.length) item.append(labeled('发布前提', channel.prerequisites.join('；')));
    if (channel.policy_quotes?.length) {
      const policy = node('details', null, 'answer-more');
      policy.append(node('summary', '查看实际发布规则'));
      for (const quote of channel.policy_quotes) policy.append(node('blockquote', quote));
      item.append(policy);
    }
    section.append(item);
  }
  if (!candidates.length) section.append(node("p", "发布渠道待核验。参考面板里出现的页面会随原问答展示。", "muted"));
  for (const draft of (data.drafts || []).filter((item) => item.kind !== "website_outline")) {
    const details = node("details", null, "answer-draft");
    const value = `# ${draft.title}\n\n${draft.body}`;
    details.append(node("summary", draft.title), node("p", states[draft.state] || "待专业审核", "muted"),
      prose(draft.body), button("复制稿件", () => copy(value, status)),
      button("下载稿件", () => downloadText(value, "GEO-待审稿.md")));
    if (draft.quality_issues?.length) details.append(labeled(
      draft.state === 'needs_revision' ? '需修改的问题' : '审核提示',draft.quality_issues.join('；')));
    if (draft.ref) details.append(options.preview(draft.ref, "审稿预览"));
    appendDraftEvidence(details, draft, options);
    section.append(details);
  }
  return section;
}

const websiteFields = [["页面标题", "title", "title"], ["页面描述", "meta_description", "meta"],
  ["一级标题", "h1", "h1"], ["二级标题", "h2", "h2"], ["正文", "body", "body"], ["站内链接", "internal_links", "internal_links"]];

function headingOnly(proposed) {
  const change = proposed?.structured_data?.grounded_change;
  return change?.modified_fields?.length === 1 && change.modified_fields[0] === 'h1'
    && change.body_scope === 'archived_excerpt_unchanged';
}

function websiteText(proposed) {
  if (headingOnly(proposed)) return [
    `# ${proposed.title || proposed.h1 || '页面主标题调整'}`,
    '本次仅修改主标题，其他字段按原页保留。', `新主标题：${proposed.h1}`,
    '## 保留的原文片段（不代表整页正文）', proposed.body || '未采集到正文片段',
  ].join('\n\n');
  return [`# ${proposed.title}`, proposed.meta, proposed.h1, proposed.body,
    ...(proposed.faq || []).map(([question, answer]) => `## ${question}\n${answer}`),
    ...(proposed.internal_links || [])].filter(Boolean).join("\n\n");
}

function websiteSection(data, status, options) {
  const section = dataSection("answer-website", "官网怎么改");
  for (const draft of data.website_changes || []) {
    section.append(node("h4", draft.proposed?.title || draft.proposed?.h1 || '页面改动'));
    const onlyHeading = headingOnly(draft.proposed);
    if (onlyHeading) section.append(node('p', '本次仅修改主标题，其他字段保持不变；正文片段仅供核对。', 'muted'));
    const review = draft.proposed?.structured_data?.editorial_review;
    if (review?.state === 'needs_revision') section.append(labeled('需修改后复审',(review.issues || []).join('；')));
    else if (review?.issues?.length) section.append(labeled('审核提示',review.issues.join('；')));
    addLink(section, draft.page_url, "打开对应页面");
    const comparison = node("dl", null, "answer-website-fields");
    for (const [label, before, after] of websiteFields) {
      const value = draft.proposed?.[after];
      const replacement = value || (after === "h2" ? String(draft.proposed?.body || "").split("\n")
        .filter((line) => /^##\s/.test(line)).map((line) => line.slice(3)) : "");
      const original = (draft.before?.[before] || []).join('\n');
      const unchanged = onlyHeading && after !== 'h1';
      const updated = unchanged ? original : Array.isArray(replacement) ? replacement.join('\n') : replacement;
      const originalCell = node('dd');
      const updatedCell = node('dd');
      if (before === 'body' || before === 'internal_links') {
        const names = before === 'body'
          ? ['查看原页已采集正文', unchanged ? '正文保持不变（查看原文片段）' : '展开建议完整正文']
          : ['展开原页面站内链接', unchanged ? '站内链接保持不变' : '展开建议站内链接'];
        for (const [cell, title, text] of [[originalCell, names[0], original], [updatedCell, names[1], updated]]) {
          const more = node('details', null, 'answer-more');
          more.append(node('summary', title));
          const full = prose(text || '原页未记录');
          full.classList.add(before === 'body' ? 'answer-full-text' : 'answer-link-list');
          more.append(full);
          cell.append(more);
        }
        if (onlyHeading && before === 'internal_links')
          updatedCell.replaceChildren(node('p', '未提出链接改动，请保留原页站内链接。'));
      } else {
        originalCell.textContent = original || (before === 'h1' ? '原页未设置 H1' : '原页未记录');
        updatedCell.textContent = unchanged ? `${updated || '原页未记录'}（保持不变）` : updated || '待编辑确认';
      }
      comparison.append(node('dt', label), originalCell, updatedCell);
    }
    const proposed = draft.proposed || {};
    const value = websiteText(proposed);
    section.append(comparison);
    for (const [question, answer] of proposed.faq || []) section.append(node("h4", question), node("p", answer));
    section.append(button("复制建议文案", () => copy(value, status)),
      button("下载官网改稿", () => downloadText(value, "GEO-官网改稿.md")));
    if (draft.ref) section.append(options.preview(draft.ref, "页面预览"));
    appendDraftEvidence(section, draft, options);
  }
  for (const draft of (data.drafts || []).filter((item) => item.kind === "website_outline")) {
    section.append(node("p", "这是供审核的候选文案，需先确认目标页面。", "muted"), prose(draft.body),
      button("复制官网文案", () => copy(draft.body, status)));
  }
  if (options.onTarget) section.append(button("确认目标与官网", options.onTarget));
  return section;
}

function retestSection(data, detail) {
  const section = dataSection("answer-retest", "复测计划");
  const retest = data.retest;
  const groups = new Set(retest.question_ids || []);
  const questions = [...new Set(detail.plan.slots.filter((item) => groups.has(item.question_id)).map((item) => item.prompt))];
  section.append(labeled("基线", retest.baseline_definition), labeled("对照条件", retest.comparison_conditions),
    node("h4", "复测问题"), list(questions), node("h4", "记录指标"), list(retest.outcome_metrics));
  return section;
}

function answerMarkdown(data, detail, shareUrl) {
  const title = detail.agent?.goal || detail.plan.slots[0]?.prompt || "研究答复";
  const result = [`# ${title}`, `基于 ${data.scope.included}/${data.scope.planned} 条回答。`, "## 关键结论"];
  if (data.knowledge_workflow) {
    const workflow = data.knowledge_workflow;
    const selected = workflow.target_selection?.selected_candidate;
    if (selected) result.push('## 目标企业', selected.name, ...(selected.potential_opportunities || []));
    for (const diagnosis of workflow.diagnoses || []) result.push('## ' + diagnosis.problem_description,
      ...(diagnosis.confirmed_findings || []), '优化假设：' + (diagnosis.optimization_hypotheses || []).join('；'));
    for (const method of workflow.knowledge_records || []) {
      result.push('### 方法依据：' + method.title, method.description, ...(method.applicable_conditions || []), ...(method.limitations || []));
      for (const source of method.source_refs || []) result.push(source.document_title || source.source_id,
        source.page_numbers?.length ? '页码：' + source.page_numbers.join('、') : (source.headings || []).join(' / '),
        '> ' + source.quote, source.source_url ? `[原始文献](${source.source_url})` : '');
    }
  }
  for (const [index, finding] of (data.findings || []).entries()) {
    const link = new URL(shareUrl);
    link.searchParams.set("proof", `finding-${index + 1}`);
    result.push(`- ${finding.statement} ${(finding.limitations || []).join(" ")} [查看依据](${link.href})`);
  }
  if (data.actions?.length) result.push("## 接下来怎么做");
  for (const action of data.actions || []) {
    result.push(`### ${action.title}`, `${action.owner_role} · ${states[action.state] || "待核对"}`,
      action.priority_reason, action.steps.map((step, index) => `${index + 1}. ${step}`).join("\n"),
      `交付物　${action.deliverable}\n完成标准　${action.acceptance}`);
  }
  const channels = [...(data.channels || []).filter((item) => item.channel_role !== "observed_source"),
    ...(data.channel_candidates || [])];
  if (channels.length) result.push("## 发布渠道");
  for (const channel of channels) {
    result.push(`### ${channel.platform}`, states[channel.state] || "待核验",
      ...(channel.steps || []).map((step, index) => `${index + 1}. ${step}`));
    if (channel.official_rules_page) result.push(`[官方规则](${channel.official_rules_page})`);
  }
  for (const draft of data.drafts || []) result.push(`## ${draft.title}`, states[draft.state] || "待专业审核", draft.body);
  for (const change of data.website_changes || []) result.push("## 官网改动", websiteText(change.proposed));
  if (data.retest?.question_ids?.length) {
    result.push("## 复测计划", data.retest.baseline_definition, data.retest.comparison_conditions,
      ...(data.retest.outcome_metrics || []).map((item) => `- ${item}`));
  }
  return [...result, ...(data.open_items || []), `[查看本次研究](${shareUrl})`].filter(Boolean).join("\n\n");
}

export function renderHomeAnswer(options) {
  const {businessDelivery: data, detail} = options;
  const root = byId("home-answer");
  root.hidden = false;
  const heading = node("header", null, "answer-heading");
  heading.append(node("h2", "研究答复"), node("p", options.historical ? "查看已保存的历史答复" :
    data.status === "analysis_ready" ? "已有分析，业务答复待生成"
      : data.status === "ready_for_review" ? "已整理，待专业审核" : "已有部分成果，稿件待审", "muted"));
  const generation = {rules_only: "按已有资料和 GEO 规则整理", model_supported: "按已有资料和 GEO 规则进行模型辅助分析"};
  generation.knowledge_grounded = '基于实际企业资料与知识库方法，由 DeepSeek 生成并审查';
  if (generation[data.generation?.state]) heading.append(node("p", generation[data.generation.state], "muted"));
  const status = node("p", null, "answer-message");
  status.setAttribute("role", "status");
  const sections = [findingsSection(options)];
  if (data.knowledge_workflow) sections.push(targetSection(data.knowledge_workflow,options), diagnosisSection(data.knowledge_workflow));
  if (data.actions?.length) sections.push(actionsSection(options));
  if (data.knowledge_workflow) sections.push(knowledgeSection(data.knowledge_workflow));
  if (data.drafts?.length || data.channels?.length || data.knowledge_workflow?.channel_research?.plans?.length) sections.push(draftSection(data, status, options));
  if (data.website_changes?.length || data.drafts?.some((item) => item.kind === "website_outline")) {
    sections.push(websiteSection(data, status, options));
  }
  if (data.retest?.question_ids?.length) sections.push(retestSection(data, detail));
  const nav = node("nav", null, "answer-chapters");
  nav.setAttribute("aria-label", "答复目录");
  nav.append(...sections.map((item) => button(item.firstElementChild.textContent, () => jumpToAnswer(item.id))));
  const notes = node("ul", null, "answer-notes");
  notes.append(...(data.open_items || []).map((item) => node("li", item)));
  const allText = () => answerMarkdown(data, detail, options.shareUrl);
  const actions = node("div", null, "answer-toolbar");
  if (options.onGenerate) actions.append(button(data.status === "analysis_ready" ? "生成业务答复" : "更新业务答复",
    async (element) => {
      if (element.disabled) return;
      element.disabled = true;
      status.textContent = "正在整理业务答复…";
      try {
        await options.onGenerate();
        status.textContent = "答复已更新。";
      } catch (error) {
        status.textContent = error.message || "暂时无法整理答复。";
      } finally {
        element.disabled = false;
      }
    }, "primary"));
  actions.append(button("复制答复", () => copy(allText(), status)), button("下载答复", () => downloadText(allText(), "GEO-研究答复.md")));
  root.replaceChildren(heading, actions, status, nav, ...sections, notes);
  mountArtifacts(root, sections);
  if (options.onFollowup) {
    const followups = node('section', null, 'saved-followups');
    followups.append(node('h3', '继续查看本次结果'));
    const choices = node('div', null, 'actions');
    const reply = node('p', null, 'followup-reply'); reply.setAttribute('role', 'status');
    for (const [topic, label] of [['methods','策略依据是什么？'],['article','查看完整文章'],['website','官网具体改哪里？'],['retest','怎样复测？']]) {
      choices.append(button(label, async (trigger) => {
        trigger.disabled = true;
        try {
          const result = await options.onFollowup(topic);
          if (!result || !root.contains(followups)) return;
          reply.replaceChildren(document.createTextNode(result.answer));
          if (byId(result.section_id)) reply.append(button('打开对应成果', () => jumpToAnswer(result.section_id)));
        } catch (error) { reply.textContent = error.message; }
        finally { trigger.disabled = false; }
      }));
    }
    followups.append(choices, reply, node('small', '上述追问读取已保存报告，不额外调用模型。', 'muted'));
    if (options.onReviseDraft) {
      const form = document.createElement('form'); form.className='local-draft-revision';
      const label=node('label','调整哪份稿件？');
      const kind=document.createElement('select'); kind.setAttribute('aria-label','选择改稿对象');
      for (const [value,text] of [['content','主题文章'],['website','官网改稿']]) {
        const option=node('option',text);option.value=value;kind.append(option);
      }
      const request=document.createElement('textarea');request.required=true;request.minLength=4;request.maxLength=600;
      request.rows=2;request.placeholder='例如：删除资历宣传，改成咨询前需要核实的问题。';
      request.setAttribute('aria-label','本次改稿要求');
      const submit=node('button','按要求修改此稿');submit.type='submit';
      form.append(label,kind,request,submit,node('small','只调整此稿，沿用本轮证据和已审核策略，模型费用计入当前运行上限。','muted'));
      form.addEventListener('submit',async event=>{
        event.preventDefault();if (!request.value.trim() || submit.disabled) return;
        submit.disabled=true;reply.textContent='正在修改指定稿件并复核，采集与策略保持本轮已有结果。';
        try { await options.onReviseDraft(kind.value,request.value.trim()); }
        catch(error) {reply.textContent=error.message;}
        finally {submit.disabled=false;}
      });
      followups.append(form);
    }
    root.append(followups);
  }
  const proof = new URL(location.href).searchParams.get("proof");
  if (proof && /^((finding)|(action))-\d+$/.test(proof) && !dialog.open) {
    const trigger = root.querySelector(`[data-answer-proof="${proof}"]`);
    if (trigger) {
      const chapter = trigger.closest('.workspace-document');
      if (chapter?.hidden) openArtifact(chapter.id);
      const details = trigger.closest("details");
      if (details) details.open = true;
      trigger.click();
    }
  }
}
