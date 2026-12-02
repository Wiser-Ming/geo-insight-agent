const number = new Intl.NumberFormat("zh-CN");
const yuan = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 6});

function money(micros) {
  return `¥${yuan.format(micros / 1_000_000)}`;
}

export function renderComposerUsage(capability, selectedRun, loading = false) {
  const model = selectedRun ? selectedRun.agent?.model : capability?.model;
  const usage = selectedRun?.usage;
  const limit = selectedRun ? usage?.budget_limit_micros : capability?.model_budget_limit_micros;
  document.getElementById("home-model").textContent = loading ? "分析模型核对中"
    : model ? `分析模型 · ${model.replace(/^deepseek/i, "DeepSeek")}`
    : selectedRun ? "本次无模型名称记录" : "分析模型未配置";
  const cap = limit == null ? "额度无记录" : `上限 ${money(limit)}`;
  const amount = usage?.estimated_spent_micros;
  const spend = amount == null ? usage?.state === "partial" ? "费用待核算" : "用量无记录"
    : `估算 ${money(amount)}${usage.state === "partial" ? " · 部分待核算" : ""}`;
  document.getElementById("home-usage-summary").textContent = loading ? "本次用量核对中"
    : selectedRun ? `${spend} / ${cap}` : `新研究 · ${cap}`;
  const token = usage?.input_tokens == null || usage?.output_tokens == null ? "" :
    `输入 ${number.format(usage.input_tokens)} · 输出 ${number.format(usage.output_tokens)} Token`;
  document.getElementById("home-usage-breakdown").textContent = [
    token, usage?.reserved_micros ? `本次预留 ${money(usage.reserved_micros)}` : "",
    usage?.uncertain_micros ? `待核算占用 ${money(usage.uncertain_micros)}` : "",
  ].filter(Boolean).join(" · ") || (selectedRun ? "当前没有更多用量明细。" : "开始研究后显示本次用量。");
}

const byId = (id) => document.getElementById(id);
const collectionReasons = {
  awaiting_reconciliation: "提交待核对", captcha_required: "等待人工验证", login_required: "等待登录豆包",
  account_unverified: "需要核对豆包账号", platform_restricted: "平台限制了采样",
  outside_sampling_window: "采样窗口结束", budget_exhausted: "额度已用完",
  collection_requires_attention: "采样或研究需要核对", permission_or_control: "需要核对采样许可",
  browser_busy: "专用浏览器正在使用", profile_busy: "专用浏览器正在使用",
};
const researchReasons = {
  invalid_plan: "研究计划校验未通过", model_unavailable: "分析模型暂不可用", no_progress: "缺少可继续研究的证据",
  no_available_research_tasks: "暂无可继续的研究动作", invalid_tool_selection: "研究步骤需要核对",
  plan_checkpoint_mismatch: "研究计划需要重新核对", satisfied: "研究已完成",
};

export function renderJourney(detail) {
  const stages = ["sampling", "analysis", "strategy", "answer"];
  for (const id of ["home-stages", "home-analysis-section", "home-strategy-section", "home-answer-section",
    "home-activity", "home-sampling-details"]) byId(id).hidden = !detail;
  byId("home-active-question").textContent = "";
  if (!detail) return;

  const imported = detail.sampling.imported;
  const planned = detail.sampling.planned;
  const pending = detail.slots.find((item) => !["imported", "failed", "cancelled"].includes(item.state));
  const task = pending && detail.plan.slots[pending.position - 1];
  const blocked = collectionReasons[pending?.failure] || collectionReasons[detail.outcome]
    || collectionReasons[detail.sampling.reason];
  const expired = detail.mode === "browser_live" && detail.state === "running"
    && Date.parse(detail.plan.window_end) <= Date.now();
  const sampled = detail.sampling.state === "complete";
  const sampleStatus = detail.state === "cancelled" ? "已取消" : detail.state === "paused" ? "采样暂停"
    : sampled ? "已采集" : expired ? "采样窗口结束" : blocked || (detail.state === "complete" ? "已结束" : "采集中");
  const hasAnalysis = detail.analysis?.state === "current";
  const stale = detail.analysis?.state === "stale";
  const stop = detail.research?.stop_reason;
  const researchProblem = stop && stop !== "satisfied" ? researchReasons[stop]
    || (stop.startsWith("budget:") ? "研究额度已用完" : "研究需要进一步核对") : "";
  const analysisStatus = hasAnalysis ? "已有结果" : stale ? "依据需更新" : "待分析";
  const delivery = detail.delivery;
  const strategyStatus = delivery?.strategies?.length ? `${delivery.strategies.length} 项任务`
    : researchProblem ? "待处理" : "待整理";
  const answerStatus = delivery?.state === "ready_for_review" ? "待专业审核"
    : delivery ? "已有部分成果" : "尚未生成";
  const statuses = [`${sampleStatus} ${imported}/${planned}`, analysisStatus, strategyStatus, answerStatus];
  const active = delivery ? "answer" : hasAnalysis && researchProblem ? "strategy"
    : sampled || detail.state === "complete" ? "analysis" : "sampling";
  stages.forEach((stage, index) => {
    const item = byId(`home-stage-${stage}`);
    item.querySelector("span").textContent = statuses[index];
    if (stage === active) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  });

  if (task && detail.state === "running") {
    byId("home-active-question").textContent = `${blocked ? "需要处理的问题" : "当前问题"} · ${task.prompt}`;
  }
  const outcomes = [];
  if (hasAnalysis) outcomes.push(`已有分析结果，采样共入库 ${imported} 条回答。`);
  else if (stale) outcomes.push("纳入的回答发生变化，需要更新对应分析。");
  else outcomes.push(imported ? "已保存回答，分析结果尚未生成。" : "采到有效回答后开始分析。");
  if (researchProblem) outcomes.push(`${researchProblem}。`);
  byId("home-analysis-summary").textContent = outcomes.join("");
  byId("home-analysis-link").hidden = !hasAnalysis;
  byId("home-strategy-summary").textContent = delivery?.strategies?.length
    ? `已整理 ${delivery.strategies.length} 项执行任务，可查看步骤与前置条件。`
    : researchProblem ? `${researchProblem}，暂未形成新策略。` : "分析出结果后整理执行任务。";
  byId("home-strategy-link").hidden = !delivery?.strategies?.length;
  byId("home-answer-status").textContent = delivery
    ? `${answerStatus}。已有 ${delivery.artifacts?.length || 0} 份稿件或官网方案。`
    : `当前尚未生成交付答复。${researchProblem ? `已保存的采样和分析可继续查看。` : ""}`;
  byId("home-answer-link").hidden = !delivery?.artifacts?.length;
}

const eventDescriptions = {
  plan_created: () => "已整理研究步骤",
  collection_planned: (data) => data.count ? `采样计划已确定，共 ${data.count} 次问答` : "已确定采样计划",
  collection_slot: (data) => {
    const labels = {preparing: "准备在豆包新会话提问", sending: "尝试提交问题", sent: "等待豆包回答",
      imported: "回答已保存", awaiting_reconciliation: "提交待核对", awaiting_operator: "等待人工处理",
      retryable: "采样可重试", failed: "本题采样未完成"};
    return labels[data.state] ? `${data.position ? `第 ${data.position} 次采样 · ` : ""}${labels[data.state]}` : "";
  },
  model_intake: () => "模型处理研究目标与采样问题",
  model_call: (data) => data.state === "completed"
    ? `模型调用已返回${data.input_tokens != null && data.output_tokens != null
      ? ` · 输入 ${number.format(data.input_tokens)}、输出 ${number.format(data.output_tokens)} Token` : ""}`
    : "模型调用未完成",
  collection_metrics: (data) => data.state === "collection_blocked" ? "采样暂停，等待处理当前情况"
    : data.state === "partial_metrics" ? "已分析当前可用的部分回答" : "已记录分析进展",
  collection_captcha: () => "人工验证已核对",
  collection_control: (data) => ({running: "采样恢复", paused: "采样暂停", cancelled: "采样已取消",
    partial: "使用已入库回答继续研究"})[data.state] || "",
  collection_worker: (data) => collectionReasons[data.reason] || "采样需要核对",
  collection_research: (data) => data.state === "partial"
    ? `已保存部分研究结果${researchReasons[data.reason] ? " · " + researchReasons[data.reason] : ""}`
    : "已保存证据研究结果",
  collection_delivery: () => "已记录策略及交付进展",
  geo_strategy_skill: (data) => `正在执行 GEO 专业规范 · ${data.stage}`,
  geo_target_selection: (data) => data.target ? `已调查候选企业 · ${data.target}` : "已完成候选企业资格检查",
  company_website_search: (data) => `官网搜索 · ${data.query} · 找到 ${data.urls?.length || 0} 个候选链接`,
  geo_business_diagnosis: (data) => `已形成 ${data.accepted} 项可追溯业务诊断`,
  geo_strategy_retrieval: (data) => `知识检索 · ${data.query} · ${data.knowledge_ids?.length || 0} 项可回查依据`,
  geo_strategy_review: (data) => `策略审查 · ${data.reviews?.filter((item) => item.passed).length || 0} 项通过 · 第 ${data.revision + 1} 轮`,
  geo_strategy_completed: (data) => `已保存专业策略研究 · ${data.approved} 项通过 · ${data.knowledge_count} 项知识依据`,
  geo_channel_research: (data) => `已读取 ${data.read_pages} 个渠道规则页面 · ${data.count} 项条件式发布方案`,
  research_tool_result: (data) => {
    const tool = {read_metrics: "读取统计结果", read_public_capture: "核对公开来源",
      check_documented_gaps: "检查研究缺口", read_supplement: "核对补充材料", retrieve_knowledge: "查询可用资料"};
    const result = {ok: "检查完成", blocked: "检查受阻", error: "检查未完成"}[data.state] || "已有工具回执";
    return [tool[data.tool] || "检查资料", result,
      Number.isInteger(data.evidence_count) ? `${data.evidence_count} 项关联依据` : ""].filter(Boolean).join(" · ");
  },
  evidence_checked: (data) => data.supported === true ? "检查完成，找到支持证据" : "检查完成，相关证据待核对",
  research_gaps: (data) => `已整理${Number.isInteger(data.count) ? ` ${data.count} 项` : ""}研究缺口`,
  plan_revised: () => "根据已获证据调整研究计划",
  research_stopped: (data) => researchReasons[data.reason] || "研究已停止，现有记录可查看",
};

const activityClock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", timeStyle: "medium", hour12: false,
});

export function resetJourneyEvents() {
  byId("home-activity-list").replaceChildren();
  byId("home-latest-event").textContent = "";
  byId("home-latest-button").hidden = true;
}

export function renderConnection(state) {
  byId("home-event-status").textContent = {connecting: "正在读取研究过程", live: "正在接收实际运行进展",
    recovering: "连接中断，正在补读进展", recorded: "过程已记录", unavailable: "暂时无法更新过程，已加载结果仍可查看"}[state] || "";
}

export function appendJourneyEvent(event) {
  const message = eventDescriptions[event.kind]?.(event.data);
  if (!message) return;
  const scroll = byId("home-scroll");
  const details = byId("home-activity-details");
  const follow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 60
    && scroll.scrollTop > 0 && details.open;
  const row = document.createElement("li");
  row.textContent = message;
  const at = new Date(event.at);
  if (Number.isFinite(at.valueOf())) {
    const time = document.createElement("time");
    time.dateTime = event.at;
    time.textContent = activityClock.format(at);
    row.append(time);
  }
  byId("home-activity-list").append(row);
  byId("home-latest-event").textContent = message;
  if (follow) scroll.scrollTop = scroll.scrollHeight;
  else if (scroll.scrollTop > 0) byId("home-latest-button").hidden = false;
}
