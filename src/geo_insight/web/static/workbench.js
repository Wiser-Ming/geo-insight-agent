import {appendJourneyEvent, renderComposerUsage, renderConnection, renderJourney, resetJourneyEvents} from "./workbench-home.js";
import {clearHomeAnswer, jumpToAnswer, renderHomeAnswer} from "./workbench-answer.js";
import {setupWorkspace, closeArtifact} from './agent-workspace.js';
setupWorkspace();

const byId = (id) => document.getElementById(id);
const narrowHome = matchMedia("(max-width: 875px)");
let browserCapability;
let homeRunDetail;
let homeRequestKey = 0;
let homeAnswerKey;
let session;
let intent;
let stream;
let streamKey = 0;
let currentReview;
let activeEventRun;
let wakeEventPoll;
let collectionPoll;
let captchaOpenUntil = 0;

const eventLabels = {
  run_started: "运行开始", plan_created: "生成计划", plan_revised: "重新规划", task_admitted: "登记任务",
  attempt_reserved: "预留调用预算", attempt_started: "开始调用", attempt_settled: "结算调用",
  attempt_denied: "调用受限", research_gaps: "证据缺口", evidence_checked: "证据检查",
  research_stopped: "研究停止", research_intent_confirmed: "确认任务", worker_lease: "工作者领取任务",
  worker_effect_recorded: "保存结果", worker_reconciled: "恢复对账", worker_queued: "等待工作者",
  collection_planned: "冻结采样计划", collection_slot: "采样状态", collection_metrics: "复算指标",
  collection_control: "采样操作", collection_worker: "采样工作进度", collection_research: "证据研究结果",
  collection_delivery: "整理待审核任务",
  model_call: "DeepSeek 调用回执", model_intake: "研究目标与问题规划",
  research_tool_result: "研究工具回执",
  collection_captcha: "人工验证已核对",
  artifact_reviewed: "保存审核决定",
};

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": session?.csrf ?? "" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) {
    const error = new Error(typeof value.detail === "string" ? value.detail : "请求未通过验证");
    error.status = response.status;
    throw error;
  }
  if (body !== undefined && collectionId && activeEventRun === collectionId
      && path.startsWith(endpoint(`geo-runs/${encodeURIComponent(collectionId)}/`))) wakeEventPoll?.();
  return value;
}

function endpoint(path) {
  return `/api/projects/${encodeURIComponent(session.project)}/${path}`;
}

function setText(id, text) {
  byId(id).textContent = text;
}

function showError(error) {
  setText("status", error.message);
}

async function loadRuns() {
  const rows = await api(endpoint("runs"));
  const selected = byId("run").value;
  byId("run").replaceChildren(new Option("选择运行", ""), ...rows.map((row) =>
    new Option(`${({local_case_evidence: "案例", fixture: "本地模拟", browser_live: "网页采样"})[row.mode] ?? "历史"} · ${row.run_id}`, row.run_id)));
  byId("run").value = selected;
  const samples = rows.filter((row) => ["fixture", "browser_live"].includes(row.mode));
  const homeTitle = (row) => row.goal || (row.mode === "fixture" ? "本地测试" : "网页采样");
  const homeNote = (row) => {
    const source = row.mode === "fixture" ? "本地测试" : "豆包";
    const state = {running: "进行中", paused: "采样暂停", complete: "已采集", cancelled: "已取消"};
    const phase = row.collection_outcome === "awaiting_reconciliation" ? "提交待核对"
      : row.collection_outcome === "collection_requires_attention" ? "需要核对" : state[row.collection_state];
    return [source, phase, row.started_at ? capturedTime(row.started_at) : ""].filter(Boolean).join(" · ");
  };
  byId("collection-existing").replaceChildren(new Option("选择采样运行", ""),
    ...samples.map((row) => new Option(`${homeTitle(row)} · ${homeNote(row)}`, row.run_id)));
  byId("collection-existing").value = collectionId;
  const example = samples.find((row) => row.mode === "browser_live" && row.goal === "成都离婚律师推荐"
    && row.collection_state === "complete");
  byId("home-example").hidden = !example;
  byId("home-example").dataset.run = example?.run_id || "";
  byId("history-empty").hidden = samples.length > 0;
  byId("recent-runs").replaceChildren(...samples.slice(0, 30).map((row) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.disabled = row.run_id === collectionId;
    button.append(makeText("span", homeTitle(row)), makeText("small", homeNote(row)));
    button.addEventListener("click", () => selectHomeRun(row.run_id));
    return button;
  }));
}

function makeText(tag, text, className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function setPage() {
  const current = location.hash.slice(1);
  const active = [...document.querySelectorAll("[data-nav]")].find((item) => item.dataset.nav === current);
  const page = active?.dataset.nav || "workbench";
  document.body.dataset.currentPage = page;
  byId("home-history-toggle").hidden = page !== "workbench";
  if (page === "workbench" && collectionId && activeEventRun !== collectionId) observeRun(collectionId);
  document.querySelectorAll("[data-page]").forEach((item) => { item.hidden = item.dataset.page !== page; });
  document.querySelectorAll("[data-nav]").forEach((item) => {
    if (item.dataset.nav === page) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  setText("page-label", (active || document.querySelector('[data-nav="workbench"]')).textContent.trim().slice(1).trim());
}

function setHistoryOpen(open, focus = false) {
  document.body.dataset.historyOpen = open ? "yes" : "no";
  const toggle = byId("home-history-toggle");
  toggle.setAttribute("aria-expanded", String(open));
  if (focus) (open ? byId("collection-existing") : toggle).focus();
}

function selectHomeRun(id) {
  byId("collection-existing").value = id;
  byId("collection-existing").dispatchEvent(new Event("change"));
}

function updateHomeRunUrl(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set("run", id);
  else url.searchParams.delete("run");
  url.searchParams.delete("proof");
  url.searchParams.delete("answer");
  history.replaceState(null, "", url);
}

function targetDraftKey(id) {
  return `geo-workbench-target:${session.project}:${id}`;
}

function openPage(name) {
  if (location.hash !== "#" + name) location.hash = name;
  setPage();
}

function capturedTime(value) {
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? "时间未记录"
    : new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium"}).format(parsed);
}

async function loadSnapshot(stillCurrent = () => true) {
  const snapshot = byId("snapshot").value;
  const link = byId("download");
  if (!snapshot) {
    link.hidden = true;
    byId("analysis").hidden = true;
    for (const id of ["counts", "brand-chart", "brand-table", "source-table"]) byId(id).replaceChildren();
    return;
  }
  const key = encodeURIComponent(snapshot);
  const [row, report] = await Promise.all([api(endpoint(`metrics/${key}`)), api(endpoint(`analysis/${key}`))]);
  if (!stillCurrent() || byId("snapshot").value !== snapshot) return;
  const items = [["有效观测", row.denominator_members.length + row.knowledge_members.length],
    ["推荐型样本", row.denominator_members.length], ["知识型样本", row.knowledge_members.length],
    ["待复核品牌标注", row.unknown_members.length], ["已查面板样本", row.panel_checked_members.length]];
  const labels = items.flatMap(([label, count]) => {
    const term = document.createElement("dt"); term.textContent = label;
    const value = document.createElement("dd"); value.textContent = String(count);
    return [term, value];
  });
  byId("counts").replaceChildren(...labels);
  link.href = endpoint(`exports/${encodeURIComponent(snapshot)}`);
  link.hidden = false;
  renderAnalysis(report, key);
}

function makeButton(text, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.onclick = () => action().catch(showError);
  return button;
}

function table(container, columns, rows) {
  const result = document.createElement("table");
  const heading = result.createTHead().insertRow();
  for (const column of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = column;
    heading.append(cell);
  }
  const body = result.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = String(value ?? "未知");
    }
  }
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = columns.length;
    cell.textContent = "当前快照无可显示的数据。";
  }
  byId(container).replaceChildren(result);
}

function rate(value) {
  const counts = `${value.numerator_members.length}/${value.denominator_members.length}`;
  if (value.state === "pending_review") return `${counts} 已确认 · ${value.unknown_members.length} 条待复核`;
  if (value.state === "no_data") return "无有效样本";
  const percent = Math.round(value.numerator_members.length * 100 / value.denominator_members.length);
  return Number.isFinite(percent) ? `${percent}%（${counts}）` : counts;
}

function rateLink(label, value) {
  const members = [...new Set([...value.numerator_members, ...(value.unknown_members || [])])];
  return members.length ? makeButton(rate(value), async () => showMembers(label, members)) : rate(value);
}

function showMembers(label, members) {
  setText("observation-heading", label);
  byId("current-observations").replaceChildren(...members.map((id) => {
    const row = document.createElement("li");
    row.append(makeButton(`观测 ${id.slice(0, 16)}`, () => viewObservation(id)));
    return row;
  }));
  byId("lineage").hidden = true;
  openPage("evidence");
}

function renderAnalysis(report, key) {
  byId("analysis").hidden = false;
  byId("analysis-download").href = endpoint(`analysis/${key}`);
  const provenance = report.scope.source_type === "fixture" ? "本地测试"
    : report.scope.collection_run_id ? "豆包消费者端本次采样" : "豆包消费者端历史观测";
  setText("analysis-scope", `${provenance} · ${report.record_count} 条组成观测`);
  table("observation-table", ["问题", "意图", "证据时间", "审核状态", "原文"], report.observations.map((row) => [row.prompt, row.intent,
    capturedTime(row.captured_at), {approved: "已审核", pending_review: "待复核", unreviewed: "未审核"}[row.extraction_state] ?? row.extraction_state,
    makeButton(row.question_id, () => viewObservation(row.observation_id))]));
  const brands = Object.entries(report.entities);
  table("brand-table", ["品牌或机构", "提及", "推荐", "前三"], brands.map(([id, row]) => [
    row.name ?? id, rateLink(row.name ?? id, row.mention), rateLink(row.name ?? id, row.recommendation), rate(row.top3)]));
  byId("brand-chart").replaceChildren(...brands.slice(0, 6).map(([id, row]) => {
    const entry = document.createElement("div");
    const meter = document.createElement("meter");
    meter.max = Math.max(1, row.mention.denominator_members.length);
    meter.value = row.mention.numerator_members.length;
    meter.setAttribute("aria-label", `${row.name ?? id} 已确认提及`);
    entry.append(makeText("span", row.name ?? id), meter, makeText("small", rate(row.mention)));
    return entry;
  }));
  table("source-table", ["页面", "参考面板", "答内引用"], Object.entries(report.pages).map(([id, row]) => [
    `${row.url} · ${id.slice(0, 8)}`, rateLink(row.url, row.panel), rateLink(row.url, row.inline)]));
  table("similarity-table", ["采样问题", "推荐集合", "参考面板", "答内引用"], report.similarity.map((row) => [
    row.question_id, row.recommendation.value, row.panel.value, row.inline.value]));
}

async function viewObservation(id) {
  const item = await api(endpoint(`observations/${encodeURIComponent(id)}/answer`));
  openPage("evidence");
  byId("lineage").hidden = false;
  byId("raw-answer").hidden = false;
  setText("raw-metadata", `原件 SHA-256 ${item.original.object_id} · ${capturedTime(item.captured_at)}`);
  setText("raw-answer", item.answer);
  const panels = [makeButton("查看关联策略与稿件", () =>
    viewStrategy({object_id: id, kind: "observation", revision: 1}, "dependents"))];
  const citationLabels = {captured: "已采集", not_checked: "未检查", not_displayed: "未显示",
    unknown: "未核实", confirmed: "已确认", not_present: "页面未发现"};
  for (const [key, label, state] of [["panel", "参考面板", "panel_state"], ["inline", "答内引用", "inline_state"]]) {
    const entries = item.references?.[key];
    if (!entries) continue;
    const list = document.createElement("details");
    const marker = item.references[state] || item.references.state || "unknown";
    list.append(makeText("summary", `${label} · ${entries.length} 条 · ${citationLabels[marker] || marker}`));
    for (const entry of entries) {
      const row = makeText("p", entry.anchor || "");
      if (entry.url) {
        const link = makeText("a", entry.title || entry.url);
        link.href = entry.url;
        link.target = "_blank";
        link.rel = "noopener";
        row.prepend(link, " ");
      } else if (entry.title) row.prepend(entry.title, " ");
      list.append(row);
    }
    panels.push(list);
  }
  byId("lineage-refs").replaceChildren(...panels);
  byId("lineage").scrollIntoView({block: "start"});
}

async function viewStrategy(ref, direction = "sources") {
  const trace = await api(endpoint(`evidence/${encodeURIComponent(ref.object_id)}?kind=${encodeURIComponent(ref.kind)}&revision=${ref.revision}&direction=${direction}`));
  openPage("evidence");
  const labels = {strategy: "策略", diagnosis: "诊断", metrics: "统计快照", observation: "组成观测", raw_evidence: "原始证据",
    extraction: "实体标注", question_set: "采样问题", reference_bundle: "引用包"};
  const items = trace.edges.map((edge) => {
    const item = document.createElement("div");
    item.className = "evidence-row";
    item.textContent = `${labels[edge.child.kind] ?? edge.child.kind} ${edge.child.object_id.slice(0, 12)} → ${labels[edge.parent.kind] ?? edge.parent.kind} ${edge.parent.object_id.slice(0, 12)} `;
    if (edge.parent.kind === "observation") item.append(makeButton("查看观测", () => viewObservation(edge.parent.object_id)));
    return item;
  });
  byId("lineage").hidden = false;
  byId("lineage-refs").replaceChildren(...(items.length ? items : [makeText("p", "此证据暂无已登记的关联。", "empty")]));
  byId("raw-answer").hidden = true;
  setText("raw-metadata", "");
  byId("lineage").scrollIntoView({block: "start"});
}

async function initialize(snapshotId, stillCurrent = () => true) {
  const login = byId("login");
  if (login) login.hidden = true;
  byId("workspace").hidden = false;
  const [snapshots, artifacts] = await Promise.all([api(endpoint("metrics")), api(endpoint("artifacts"))]);
  if (!stillCurrent()) return;
  const selected = snapshotId ?? (collectionId ? byId("snapshot").value : snapshots[0]?.snapshot || "");
  byId("snapshot").replaceChildren(new Option("选择要分析的数据", ""), ...snapshots.map((row) => new Option(
    `${row.source_type === "fixture" ? "本地模拟" : row.cohort === "formal" ? "正式" : "探索"} · ${row.mode === "unknown" ? "模式未识别" : row.mode} · ${row.recommendation_n + row.knowledge_n} 条 · ${row.snapshot.slice(0, 8)}`, row.snapshot)));
  byId("snapshot").value = selected;
  byId("artifact-list").replaceChildren(...artifacts.map(({ref, title, state}) => {
    const option = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `${title} · v${ref.revision} · ${state === "pending_review" ? "待审核" : state}`;
    button.onclick = async () => {
      const frame = byId("artifact-preview");
      frame.src = endpoint(`artifacts/${encodeURIComponent(ref.object_id)}/preview?revision=${ref.revision}`);
      frame.hidden = false;
      byId("review-form").hidden = true;
      if (session.role === "legal_reviewer" && state === "pending_review") {
        try { await loadReview(ref); } catch (error) { showError(error); }
      }
    };
    option.append(button);
    return option;
  }));
  await Promise.all([loadSnapshot(stillCurrent), loadRuns()]);
}

async function loadReview(ref) {
  const artifact = await api(endpoint(`artifacts/${encodeURIComponent(ref.object_id)}?revision=${ref.revision}`));
  currentReview = {ref, artifact, idempotency: crypto.randomUUID()};
  byId("review-facts").replaceChildren(...artifact.request.facts.map((fact) => {
    const label = document.createElement("label");
    const agreed = document.createElement("input");
    agreed.type = "checkbox";
    label.append(agreed, `${fact.statement} · ${fact.anchor}`);
    return label;
  }));
  byId("review-form").reset();
  byId("review-form").hidden = false;
}

byId("review-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const {ref, artifact, idempotency} = currentReview;
  const reason = byId("review-reason").value;
  const checks = [...byId("review-facts").querySelectorAll("input")];
  const findings = artifact.request.facts.map((fact, i) => ({fact_id: fact.fact_id, evidence: fact.evidence,
    state: checks[i].checked ? "supported" : "unknown", reason}));
  try {
    const result = await api(endpoint("reviews"), {artifact: ref, review_id: artifact.review_id,
      idempotency_key: idempotency, decision: event.submitter.value, findings, reason,
      reviewed_body_sha256: artifact.review_sha256, all_material_claims_reviewed: byId("review-attestation").checked});
    byId("review-form").hidden = true;
    await initialize();
    setText("status", result.state === "approved" ? "已批准该草稿版本" : "已退回修改");
  } catch (error) { showError(error); }
});

function observeRun(runId) {
  stream?.close();
  wakeEventPoll = null;
  activeEventRun = runId;
  const key = ++streamKey;
  const homeView = () => key === streamKey && runId === collectionId;
  let cursor = 0;
  let tokenCount = 0;
  let firstAt;
  let pollTimer;
  let polling = false;
  byId("timeline").replaceChildren();
  if (homeView()) {
    resetJourneyEvents();
    renderConnection("connecting");
  }
  if (!runId) {
    setText("run-status", "选择一条运行查看计划、工具与证据缺口。");
    return;
  }
  setText("run-status", `运行 ${runId}`);
  const root = `runs/${encodeURIComponent(runId)}`;
  function show(event) {
    if (key !== streamKey || event.sequence <= cursor) return;
    cursor = event.sequence;
    if (homeView()) appendJourneyEvent(event);
    if (!firstAt) firstAt = Date.parse(event.at);
    const duration = Math.max(0, Math.round((Date.parse(event.at) - firstAt) / 1000));
    if (Number.isFinite(duration)) setText("inspector-duration", duration >= 60 ?
      `${Math.floor(duration / 60)} 分 ${duration % 60} 秒` : `${duration} 秒`);
    if (event.kind === "internal_event") return;
    const row = document.createElement("li");
    const labels = event.data;
    const details = event.kind === "model_call"
      ? [labels.model, labels.http_status && `HTTP ${labels.http_status}`,
         labels.input_tokens !== undefined && `输入 ${labels.input_tokens} · 输出 ${labels.output_tokens}`].filter(Boolean).join(" · ")
      : Object.values(labels).join(" · ");
    if (event.kind === "model_call") {
      tokenCount += (labels.input_tokens || 0) + (labels.output_tokens || 0);
      setText("inspector-tokens", tokenCount ? tokenCount.toLocaleString("zh-CN") : "—");
    }
    row.append(makeText("strong", eventLabels[event.kind] ?? event.kind),
               makeText("time", new Date(event.at).toLocaleTimeString("zh-CN", {hour12: false})),
               makeText("p", details, "muted"));
    byId("timeline").append(row);
  }
  function queuePoll(delay) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, delay);
  }
  async function poll() {
    if (key !== streamKey || polling) return;
    polling = true;
    try {
      const page = await api(endpoint(`${root}/event-page?after=${cursor}`));
      if (key !== streamKey) return;
      page.events.forEach(show);
      if (!["done", "blocked"].includes(page.state) || cursor < page.latest_sequence) {
        if (homeView()) renderConnection("live");
        queuePoll(1500);
      } else {
        if (homeView()) renderConnection("recorded");
        setText("run-status", page.state === "done" ? "本地研究已留存运行事件" : "运行等待人工核对");
      }
    } catch (error) {
      if (key !== streamKey) return;
      if (error.status === 409) {
        try {
          await api(endpoint(root));
          if (key !== streamKey) return;
          cursor = 0;
          firstAt = undefined;
          tokenCount = 0;
          byId("timeline").replaceChildren();
          if (homeView()) resetJourneyEvents();
          queuePoll(0);
          return;
        } catch (refreshError) {
          error = refreshError;
        }
      }
      if (key !== streamKey) return;
      if (homeView()) renderConnection("unavailable");
      if (!error.status || error.status >= 500) queuePoll(2500);
      else showError(error);
    } finally {
      polling = false;
    }
  }
  stream = new EventSource(endpoint(`${root}/events`));
  stream.onopen = () => { if (homeView()) renderConnection("live"); };
  stream.onmessage = (message) => show(JSON.parse(message.data));
  stream.onerror = () => {
    if (key !== streamKey) return;
    stream.close();
    if (homeView()) renderConnection("recovering");
    queuePoll(0);
  };
  wakeEventPoll = () => {
    if (key === streamKey && stream.readyState === EventSource.CLOSED) queuePoll(400);
  };
}

byId("login-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    session = await api("/session", {token: byId("token").value});
    byId("token").value = "";
    await initialize();
    await collectionCapability();
    setText("status", "");
  } catch (error) { showError(error); }
});
byId("snapshot").addEventListener("change", () => loadSnapshot().catch(showError));
byId("run").addEventListener("change", (event) => observeRun(event.target.value));
byId("research-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const text = byId("research-text").value;
    const needsRun = /继续|恢复|补证|补充/.test(text);
    const rawRef = byId("supplement").value.trim();
    const [kind, objectId, revision] = rawRef.split(":");
    const evidence = rawRef ? [{kind, object_id: objectId, revision: Number(revision)}] : [];
    intent = await api(endpoint("research-intents"), {text, snapshot: byId("snapshot").value,
      run_id: needsRun ? (byId("run").value || null) : null, evidence});
    setText("intent-text", intent.kind === "clarify" ? intent.options.join(" · ") : `${intent.question} · 范围为本地冻结证据`);
    byId("confirm").hidden = !intent.intent_id;
    byId("intent").hidden = false;
  } catch (error) { showError(error); }
});
byId("confirm").addEventListener("click", async () => {
  byId("confirm").disabled = true;
  try {
    const result = await api(endpoint(`research-intents/${encodeURIComponent(intent.intent_id)}/confirm`),
      {idempotency_key: intent.intent_id});
    setText("output", JSON.stringify(result, null, 2));
    byId("output").hidden = false;
    await loadRuns();
    if (result.run_id) {
      byId("run").value = result.run_id;
      observeRun(result.run_id);
    }
  } catch (error) { showError(error); }
  finally { byId("confirm").disabled = false; }
});
let collectionId = "";
let collectionSnapshot = "";
let collectionKey = "";
let collectionTargetPending = false;
let collectionTarget = null;

async function collectionCapability() {
  const capability = await api(endpoint("collection/browser/status"));
  browserCapability = capability;
  renderComposerUsage(capability, homeRunDetail, Boolean(collectionId && !homeRunDetail));
  byId("collection-mode").querySelector('[value="fixture"]').hidden = !capability.fixture_available;
  const labels = {permission_required: "真实网页采集等待平台许可与专用浏览器配置。",
    browser_config_required: "平台许可已录入，等待绑定专用浏览器账号。",
    platform_permission_recorded: "专用浏览器已配置。采样前会再次核对登录状态与账号。"};
  const model = capability.model;
  let submissionNote = "";
  if (capability.live === "platform_permission_recorded") {
    submissionNote = capability.submissions_left === null
      ? "已记录的授权无提交总次数上限。"
      : `本授权剩余 ${capability.submissions_left} 次提交。`;
  }
  const status = [labels[capability.live], submissionNote, model ? "" : "DeepSeek 正式运行额度或凭证尚未配置。"].filter(Boolean).join(" ");
  setText("collection-capability", status);
  setText("settings-capability", status);
  byId("model-badge").hidden = !model;
  setText("model-badge", model || "");
}

const slotLabels = {
  pending: "待提交", preparing: "准备新会话", sending: "正在提交", sent: "已提交，等待回答", captured: "原件已登记", imported: "已入库",
  awaiting_reconciliation: "提交待核对", awaiting_operator: "等待人工处理", retryable: "可重试",
  failed: "采集失败", cancelled: "已取消",
};

const deliveryLabels = {
  target_confirmation: "目标品牌待确认", channel_permissions: "渠道权限待核对",
  reviewed_article_facts: "稿件事实待核验", website_capture: "缺少官网快照",
  professional_review: "待专业审核", verified_internal_links: "站内链接待核对",
  service_page_evidence_missing: "官网资讯页需补服务页原件", readable_site_text_missing: "官网正文不可引用",
};

const channelRoles = {own_channel: "自有渠道", third_party_submission: "第三方投稿", observed_source: "观测信源"};
const channelStates = {eligible: "可执行", pending: "待核对", blocked: "被拒绝", reference_only: "仅参考"};
const samplingReasons = {
  not_started: "未开始", awaiting_reconciliation: "待对账", import_pending: "待导入",
  awaiting_operator: "待人工", retryable: "可重试", queue_exhausted: "队列已耗尽",
  paused: "已暂停", cancelled: "已取消", failed: "失败", plan_empty: "计划为空",
};
const factStates = {
  supported: "已支持", partial: "部分支持", conflicting: "存在冲突",
  unknown: "未知", out_of_scope: "样本外", verified: "已核验",
};
const reportStates = {
  partial: "部分完成", complete: "完成", pending_review: "待审核", not_evaluated: "待评估",
  not_publishable: "待核验", conditional: "有条件", ready_for_review: "待审核", unknown: "待核",
};

function bindDeliveryDownloads(delivery, runId) {
  const base = endpoint(`geo-runs/${encodeURIComponent(runId)}/delivery`);
  const reportLink = byId("collection-report");
  const exportLink = byId("collection-report-export");
  const select = byId("collection-report-version");
  const label = byId("collection-report-version-label");
  const reset = new Option("当前版本", "");
  select.replaceChildren(reset);
  label.hidden = true;
  select.dataset.run = runId;
  const setLinks = () => {
    const suffix = select.value ? `?revision=${encodeURIComponent(select.value)}` : "";
    reportLink.href = base + suffix;
    reportLink.download = select.value ? `geo-delivery-v${select.value}.json` : "geo-delivery.json";
    exportLink.href = base + "/export" + suffix;
    reportLink.hidden = exportLink.hidden = !delivery.report;
  };
  setLinks();
  select.onchange = setLinks;
  if (delivery.report) {
    api(base + "/revisions").then(({revisions, current_revision: currentRevision}) => {
      if (select.dataset.run !== runId || select.firstChild !== reset) return;
      if (currentRevision) {
        reset.textContent = `当前版本 v${currentRevision}`;
        setLinks();
      }
      (revisions || []).forEach((item) => {
        const suffix = item.revision === currentRevision ? "（当前）" : item.legacy ? "（历史归档）" : "";
        select.add(new Option(`版本 ${item.revision}${suffix}`, item.revision));
      });
      label.hidden = !revisions?.length;
    }).catch(() => {});
  }
}

function renderDelivery(delivery, runId, analysis) {
  byId("collection-delivery").hidden = false;
  bindDeliveryDownloads(delivery, runId);
  const artifacts = delivery.artifacts || [];
  const channels = delivery.publishing_channels || [];
  byId("strategy-empty").hidden = true;
  byId("channel-empty").hidden = channels.length > 0;
  byId("content-empty").hidden = artifacts.length > 0;
  byId("inspector-empty").hidden = false;
  setText("inspector-empty", `${artifacts.length} 份稿件 · ${delivery.strategies.length} 项策略`);
  renderDocuments(artifacts);
  const summaries = delivery.report?.research?.summary?.conclusions || [];
  byId("inspector-research").hidden = summaries.length === 0;
  byId("research-summary").replaceChildren(...summaries.map((item) => makeText("li", item)));
  const quicklinks = byId("inspector-delivery");
  quicklinks.hidden = false;
  quicklinks.replaceChildren(...[["strategy", "报告与策略"], ["content", "文章与官网方案"], ["sources", "发布渠道"]].map(([page, title]) => {
    const link = makeText("a", title);
    link.href = "#" + page;
    return link;
  }));
  const blockers = (delivery.blocked || []).map((key) => deliveryLabels[key] || key);
  const stale = analysis?.state === "stale";
  const state = stale ? "待重算（当前显示历史版本）"
    : delivery.state === "ready_for_review" ? "待审稿件已生成" : "部分交付";
  const layers = delivery.status || delivery.report?.status || {};
  const samplingDetail = layers.sampling_detail || {};
  const samplingText = samplingDetail.planned
    ? `采样 ${reportStates[layers.sampling] || layers.sampling} ${samplingDetail.imported}/${samplingDetail.planned}` +
      (samplingDetail.reason ? `（${samplingReasons[samplingDetail.reason] || samplingDetail.reason}）` : "")
    : `采样 ${layers.sampling}`;
  const factCounts = layers.verification?.fact_counts || {};
  const countText = Object.entries(factCounts).map(([key, value]) =>
    `${factStates[key] || key} ${value}`).join("/");
  const verification = layers.verification?.literal_anchor;
  const status = byId("collection-delivery-status");
  status.replaceChildren(makeText("strong", [state, `${artifacts.length} 份稿件`, `${channels.length} 个渠道`].join(" · ")));
  if (layers.sampling) {
    const details = [samplingText, countText && `登记主张 ${countText}`,
      verification && `原文锚点 ${factStates[verification] || "待核"}`,
      artifacts.some(({proposed}) => proposed.structured_data?.editorial_review?.state === "needs_revision") && "全文待修改"];
    status.append(makeText("span", details.filter(Boolean).join(" · "), "muted"));
  }
  if (blockers.length) status.append(makeText("span", blockers.join(" · "), "muted"));
  const refresh = byId("collection-delivery-refresh");
  refresh.hidden = false;
  refresh.onclick = async () => {
    refresh.disabled = true;
    setText("collection-delivery-status", "正在按已登记渠道证据刷新交付…");
    try {
      const refreshed = await api(endpoint(`geo-runs/${encodeURIComponent(runId)}/delivery/refresh`), {});
      renderDelivery(refreshed, runId, {state: "current"});
    } catch (error) {
      setText("collection-delivery-status", error.message);
    } finally {
      refresh.disabled = false;
    }
  };
  byId("collection-artifacts").replaceChildren(...artifacts.map((artifact) => {
    const row = document.createElement("li");
    const ref = artifact.ref;
    const link = document.createElement("a");
    link.href = endpoint(`artifacts/${encodeURIComponent(ref.object_id)}/preview?revision=${ref.revision}`);
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = artifact.proposed?.title || (artifact.kind === "website" ? "官网前后对比" : "文章预览");
    row.append(link);
    return row;
  }));
  byId("collection-channels").replaceChildren(...channels.map((channel) => {
    const item = document.createElement("li");
    const description = document.createElement("p");
    const coverage = channel.coverage
      ? `；面板 ${channel.coverage.panel_numerator}/${channel.coverage.panel_denominator}` +
        `，答内 ${channel.coverage.inline_numerator}/${channel.coverage.inline_denominator}`
      : "";
    const fee = channel.fee;
    let feeText = channel.fee_state === "denied" ? "费用条件未通过" : "费用待核";
    const feeScope = {review: "审稿", publication: "出版", all: "全部"}[fee?.scope] || "";
    if (fee?.state === "confirmed" && fee.kind === "free") feeText = `${feeScope}免收费用`;
    if (fee?.state === "confirmed" && fee.kind === "range" && fee.currency) {
      feeText = `${feeScope}费用 ${fee.minimum_minor / 100}–${fee.maximum_minor / 100} ${fee.currency}` +
        (fee.unit ? `/${fee.unit}` : "");
    }
    description.textContent = `${channel.platform || channel.channel_id} · ` +
      `${channelRoles[channel.channel_role] || channel.channel_role} · ` +
      `${channelStates[channel.state] || channel.state}${fee ? ` · ${feeText}` : ""}${coverage}`;
    item.append(description);
    if (channel.public_entry) {
      const link = document.createElement("a");
      link.href = channel.public_entry;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = "公开页面";
      item.append(link);
    }
    for (const [url, title] of [[channel.official_rules_page, "官方规则"], [channel.publisher_entry, "操作入口"]]) {
      if (!url || (url === channel.public_entry && title === "官方规则")) continue;
      const link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = title;
      item.append(" ", link);
    }
    if (channel.submission_method) {
      const method = document.createElement("p");
      method.textContent = `官方投稿方式 ${channel.submission_method}`;
      item.append(method);
    }
    if (channel.official_rules_title && !channel.official_rules_page) {
      const rules = document.createElement("p");
      rules.textContent = `官方规则 ${channel.official_rules_title}`;
      item.append(rules);
    }
    if (channel.channel_ref) {
      item.append(makeButton(`查看渠道证据 v${channel.channel_ref.revision}`, () => viewStrategy(channel.channel_ref)));
    }
    if (channel.checks) {
      const permission = document.createElement("p");
      const states = {confirmed: "已核", denied: "未通过", unknown: "待核"};
      permission.textContent = `账号或投稿权限 ${states[channel.checks.account_access?.state] || "待核"}` +
        ` · 项目发布授权 ${states[channel.checks.owner_authorization?.state] || "待核"}`;
      item.append(permission);
    }
    if (channel.channel_role !== "observed_source" && channel.steps?.length) {
      const steps = document.createElement("ol");
      for (const step of channel.steps) {
        const row = document.createElement("li");
        row.textContent = step;
        steps.append(row);
      }
      item.append(steps);
    }
    return item;
  }));
  byId("collection-strategies").replaceChildren(...delivery.strategies.map((strategy) => {
    const item = document.createElement("li");
    item.append(makeText("h3", strategy.object), makeText("p",
      [strategy.priority, strategy.owner_role, deliveryLabels[strategy.state] || "等待核对"].filter(Boolean).join(" · "), "muted"));
    if (strategy.diagnosis_basis) item.append(makeText("p", strategy.diagnosis_basis));
    const steps = document.createElement("ol");
    steps.append(...strategy.steps.map((step) => makeText("li", step)));
    item.append(steps);
    for (const [label, values] of [["前置条件", strategy.prerequisites], ["交付物", strategy.outputs], ["验收方式", strategy.acceptance]]) {
      if (values?.length) item.append(makeText("p", `${label}　${values.join(" · ")}`, "muted"));
    }
    if (strategy.channel_url) {
      const source = makeText("a", "渠道参考");
      source.href = strategy.channel_url;
      source.target = "_blank";
      source.rel = "noopener";
      item.append(source);
    }
    item.append(makeButton("查看证据链", () => viewStrategy(strategy.ref)));
    return item;
  }));
}

function renderDocuments(artifacts) {
  byId("document-list").replaceChildren(...artifacts.map((artifact) => {
    const doc = document.createElement("details");
    doc.className = "draft";
    const proposed = artifact.proposed;
    const isWebsite = artifact.kind === "website";
    doc.open = true;
    doc.append(makeText("summary", `${isWebsite ? "官网方案" : "营销文章"} · ${proposed.title}`),
               makeText("p", artifact.state === "approved" ? "已通过专业审核" : "待专业审核 · 尚未发布", "muted"));
    const review = proposed.structured_data?.editorial_review;
    if (review?.state === "needs_revision") doc.append(makeText("p", "模型复核标记需要修改", "muted"),
      ...review.issues.map((issue) => makeText("p", issue)));
    const body = document.createElement("div");
    body.className = "draft-body";
    for (const line of proposed.body.split(/\r?\n/)) {
      if (!line.trim()) continue;
      const heading = line.match(/^#{1,4} (.+)$/);
      body.append(makeText(heading ? "h3" : "p", heading ? heading[1] : line));
    }
    if (isWebsite) {
      const layout = document.createElement("div");
      layout.className = "compare-grid";
      const before = document.createElement("div");
      const after = document.createElement("div");
      before.append(makeText("h3", "已采集页面"), ...[["Title", "title"], ["Meta", "meta_description"], ["H1", "h1"],
        ["H2", "h2"], ["正文", "body"], ["内链", "internal_links"]].map(([name, key]) =>
        makeText("p", `${name}　${(artifact.before?.[key] || []).slice(0, 5).join(" · ") || "未记录"}`)));
      after.append(makeText("h3", "建议修改"), makeText("p", `Title　${proposed.title}`),
                   makeText("p", `Meta　${proposed.summary}`), makeText("p", `H1　${proposed.h1 || "—"}`), body);
      for (const [question, answer] of proposed.faq || []) after.append(makeText("h4", question), makeText("p", answer));
      for (const link of proposed.internal_links || []) after.append(makeText("p", link, "muted"));
      layout.append(before, after);
      doc.append(layout);
    } else {
      doc.append(body);
    }
    const controls = document.createElement("div");
    controls.className = "actions";
    controls.append(makeButton("复制完整稿件", async () => {
      await navigator.clipboard.writeText(`# ${proposed.title}\n\n${proposed.body}`);
      setText("status", "稿件已复制。");
    }), makeButton("查看主张与证据", () => viewStrategy(artifact.ref)));
    const preview = makeText("a", isWebsite ? "查看页面示意" : "打开审稿预览");
    preview.href = endpoint(`artifacts/${encodeURIComponent(artifact.ref.object_id)}/preview?revision=${artifact.ref.revision}`);
    preview.target = "_blank";
    preview.rel = "noopener";
    controls.append(preview);
    doc.append(controls);
    return doc;
  }));
}

async function loadTargetPanel(id, stillCurrent = () => true) {
  if (id !== collectionId || !stillCurrent()) return;
  let data;
  try {
    data = await api(endpoint(`geo-runs/${encodeURIComponent(id)}/target`));
  } catch (error) {
    if (error.status === 400) return;
    throw error;
  }
  if (id !== collectionId || !stillCurrent()) return;
  const panel = byId("collection-target");
  panel.hidden = false;
  const existing = data.target;
  if (existing) sessionStorage.removeItem(targetDraftKey(id));
  else if (panel.dataset.prefillRun !== id) {
    const draft = JSON.parse(sessionStorage.getItem(targetDraftKey(id)) || "null");
    byId("target-name").value = draft?.name || "";
    byId("target-website").value = draft?.website || "";
    byId("target-supporting").value = "";
    panel.dataset.prefillRun = id;
  }
  const candidates = data.candidates || [];
  const ready = data.delivery_state === "ready_for_review";
  const missing = data.pending_urls || [];
  const failures = data.capture_failures || {};
  const reasons = [...new Set(Object.values(failures))].join("/");
  let status;
  if (existing && missing.length) {
    status = `目标已确认，${missing.length} 页缺页待补${reasons ? `（${reasons}）` : ""}`;
  } else if (existing && ready) {
    status = "目标已确认，待审稿件已生成";
  } else if (existing) {
    status = "目标已确认，正在生成待审稿件…";
  } else {
    status = candidates.length > 1 ? "检测到多个候选，请确认目标品牌与官网" : "请确认目标品牌与官网";
  }
  setText("collection-target-status", [status, data.capture_required ? "需要读取官网证据" : "官网证据已复用"].join(" · "));
  collectionTarget = existing;
  byId("collection-target-candidates").replaceChildren(...candidates.map((candidate) => {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    const stateLabel = {pending_review: "待审", approved: "已确认", unknown: "未知"}[candidate.state] || candidate.state;
    button.textContent = `${candidate.name}（${candidate.mentions} 条提及 · ${stateLabel}）`;
    button.addEventListener("click", () => {
      byId("target-name").value = candidate.name;
      byId("target-website").focus();
    });
    row.append(button);
    for (const observation of (candidate.observation_ids || []).slice(0, 3)) {
      const link = document.createElement("a");
      link.href = endpoint(`observations/${encodeURIComponent(observation)}/answer`);
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = "证据";
      row.append(link);
    }
    return row;
  }));
  if (existing) {
    byId("target-name").value = existing.name;
    byId("target-website").value = existing.website;
  }
  byId("collection-target-retry").hidden = !(existing && missing.length);
  byId("collection-target-form").hidden = Boolean(existing);
  collectionTargetPending = Boolean(existing) && !ready;
}

async function watchCollection(id) {
  if (id !== collectionId) return;
  const key = ++homeRequestKey;
  const isCurrent = () => key === homeRequestKey && id === collectionId;
  clearTimeout(collectionPoll);
  const detail = await api(endpoint(`geo-runs/${encodeURIComponent(id)}`));
  if (!isCurrent()) return;
  const initial = !homeRunDetail;
  homeRunDetail = detail;
  renderComposerUsage(browserCapability, detail);
  renderJourney(detail);
  if (initial) byId("home-sampling-details").open = detail.state === "running" && !detail.outcome;
  const rows = detail.slots;
  const finished = rows.filter((item) => item.state === "imported").length;
  const source = detail.mode === "fixture" ? "本地模拟" : "真实网页";
  const outcomes = {outside_sampling_window: "采样窗口结束", budget_exhausted: "预算耗尽", busy: "浏览器忙",
    split_metrics: "条件不同或缺少有效观测，生成了分组结果", collection_requires_attention: "需要核对浏览器或许可配置"};
  const title = detail.agent?.goal || detail.plan.slots[0]?.prompt || "采样运行";
  const holding = rows.find((item) => ["awaiting_reconciliation", "awaiting_operator"].includes(item.state));
  const captcha = holding?.failure === "captcha_required" && detail.state === "running";
  const unresolved = {
    submission_unconfirmed: "已尝试提交，但缺少可核对的豆包会话回执。",
    reconciliation_turn_changed: "未能确认豆包原会话里的消息对应本题。",
    reconciliation_unconfirmed: "未能核对豆包原会话里的完整回答。",
  };
  const holdReason = detail.state === "running" && holding?.state === "awaiting_reconciliation"
    ? unresolved[holding.failure] : null;
  const windowRemaining = Date.parse(detail.plan.window_end) - Date.now();
  const windowClosed = detail.outcome === "outside_sampling_window" || windowRemaining <= 0;
  renderCaptcha(detail, captcha, windowClosed || detail.outcome === "budget_exhausted");
  byId("collection-hold").hidden = !holdReason;
  if (holdReason) {
    const task = detail.plan.slots[holding.position - 1];
    const next = windowClosed ? "本次采样窗口已结束。" : "可保留本题的未决记录，从下一题继续。";
    setText("collection-hold-message", `R${task.round_no} · ${task.question_id} ${holdReason}${next}`);
    document.querySelector('[data-collection-action="close-unbound"]').hidden = windowClosed;
  }
  const running = detail.state === "running";
  const paused = detail.state === "paused";
  const canAct = detail.mode === "fixture" || !windowClosed;
  const actions = {
    pause: running && canAct,
    resume: canAct && !captcha && (paused || running && holding?.state === "awaiting_operator"),
    reconcile: (running || paused) && !captcha && !holdReason && holding?.state === "awaiting_reconciliation",
    "retry-failed": canAct && detail.mode === "browser_live" && detail.state === "complete"
      && rows.some((item) => ["failed", "retryable"].includes(item.state)),
    "finish-partial": running && Boolean(finished) && (Boolean(holding) || windowClosed),
    cancel: running || paused,
  };
  for (const [action, visible] of Object.entries(actions)) {
    byId("collection-controls").querySelector(`[data-collection-action="${action}"]`).hidden = !visible;
  }
  byId("collection-controls").hidden = !Object.values(actions).some(Boolean);
  const phase = detail.delivery ? (detail.delivery.state === "ready_for_review" ? "待专业审核" : "已保存部分成果")
    : outcomes[detail.outcome] || (captcha ? "采样暂停 · 等待人工验证" : detail.state !== "complete" && holding ? slotLabels[holding.state]
      : detail.state === "complete" ? "分析与研究" : detail.state === "paused" ? "采样暂停"
      : detail.state === "cancelled" ? "运行已取消" : "采样中");
  setText("home-title", title);
  setText("home-source", detail.mode === "fixture" ? "本地测试" : "豆包消费者端");
  byId("home-source").hidden = false;
  byId("home-run-details").hidden = false;
  setText("collection-progress", `${source} · 已入库 ${finished}/${rows.length} 条`);
  setText("inspector-state", phase);
  setText("inspector-model", detail.agent?.model || "—");
  setText("inspector-count", `${finished} / ${rows.length}`);
  const intentDetails = detail.agent?.intent;
  const intentPanel = byId("inspector-intent");
  intentPanel.hidden = !intentDetails;
  intentPanel.replaceChildren(...[["地区", intentDetails?.region], ["行业", intentDetails?.industry],
    ["服务", intentDetails?.service], ["目标品牌", intentDetails?.target_brand]].filter(([, value]) => value).map(([label, value]) => {
    const item = document.createElement("div");
    item.append(makeText("dt", label), makeText("dd", value));
    return item;
  }));
  byId("run-empty").hidden = true;
  const meter = byId("sample-meter");
  meter.hidden = false;
  meter.max = rows.length;
  meter.value = finished;
  byId("collection-slots").replaceChildren(...rows.map((item) => {
    const row = document.createElement("li");
    const task = detail.plan.slots[item.position - 1];
    row.append(makeText("span", `R${task.round_no} · ${task.question_id}`, "slot-id"),
               makeText("span", task.prompt, "slot-prompt"),
               makeText("span", slotLabels[item.state] || item.state, "slot-state"));
    row.dataset.state = item.state;
    if (item.failure) row.querySelector(".slot-state").title = ({
      submission_unconfirmed: "已尝试提交，未能核实独立会话回执",
      sampling_stopped_partial: "待采样槽位随部分交付结束",
      generation_timeout: "等待完整回答超时",
      captcha_required: "请切换到专用豆包窗口完成验证",
      reconciliation_turn_changed: "原消息身份无法核实，已保留提交记录",
      reconciliation_unconfirmed: "原会话的完整回答仍待核对",
      platform_restricted: "平台限制了后续操作",
    })[item.failure] || "采样状态需要核对";
    if (item.observation_id) row.append(makeButton("原文", () => viewObservation(item.observation_id)));
    return row;
  }));
  setText("observation-heading", "本次观测");
  const imported = rows.filter((item) => item.observation_id);
  byId("current-observations").replaceChildren(...(imported.length ? imported.map((item) => {
    const row = document.createElement("li");
    row.append(makeText("span", detail.plan.slots[item.position - 1].prompt),
               makeButton("查看回答", () => viewObservation(item.observation_id)));
    return row;
  }) : [makeText("li", "当前运行还没有已入库的回答。", "empty")]));
  const analysisId = detail.analysis?.snapshot?.object_id || detail.snapshot_ids[0];
  const historical = new URL(location.href).searchParams.get("answer");
  const revision = historical && /^[1-9]\d{0,7}$/.test(historical) ? historical : null;
  if (detail.analysis?.state === "current" || revision) {
    const answerKey = JSON.stringify([id, analysisId, detail.delivery?.revision, detail.delivery?.state, detail.state, revision]);
    if (homeAnswerKey !== answerKey) {
      try {
        const businessPath = `geo-runs/${encodeURIComponent(id)}`;
        const answer = await api(endpoint(`${businessPath}/business${revision ? `?revision=${revision}` : ""}`));
        if (!isCurrent()) return;
        if (answer.delivery) {
          const share = new URL(location.href);
          share.hash = "workbench";
          share.search = new URLSearchParams({run: id}).toString();
          if (answer.revision) share.searchParams.set("answer", answer.revision);
          const operator = session.role === "operator";
          renderHomeAnswer({
            detail, businessDelivery: answer.delivery, shareUrl: share.href, historical: answer.state === "historical",
            onFollowup: !revision ? async (topic) => {
              const reply = await api(endpoint(`${businessPath}/followup?topic=${encodeURIComponent(topic)}`));
              return id === collectionId ? reply : null;
            } : null,
            onReviseDraft: operator && !revision && detail.state === 'complete' ? async (kind,instruction) => {
              await api(endpoint(`${businessPath}/draft-revision`), {kind,instruction,
                expected_revision:detail.delivery.revision,request_key:crypto.randomUUID()});
              if (id !== collectionId) return;
              homeAnswerKey=null;
              await watchCollection(id);
            } : null,
            preview: (ref, title) => {
              const link = makeText("a", title, "answer-preview");
              link.href = endpoint(`artifacts/${encodeURIComponent(ref.object_id)}/preview?revision=${ref.revision}`);
              link.target = "_blank";
              link.rel = "noopener";
              return link;
            },
            readAnswer: (observation, currentRevision) => api(endpoint(`observations/${encodeURIComponent(observation)}/answer${currentRevision == null ? "" : `?reference_revision=${currentRevision}`}`)),
            onGenerate: operator && !revision && detail.state === "complete" && detail.research ? async () => {
              await api(endpoint(`${businessPath}/delivery/refresh`), {});
              if (id !== collectionId) return;
              homeAnswerKey = null;
              await watchCollection(id);
            } : null,
            onTarget: operator && !revision && detail.mode === "browser_live" && detail.state === "complete" ? () => {
              const panel = byId("collection-target");
              byId("home-target-area").append(panel);
              jumpToAnswer("collection-target");
            } : null,
          });
          homeAnswerKey = answerKey;
        } else if (revision) {
          setText("home-answer-status", "这个历史版本没有可在首页打开的业务答复。");
        }
      } catch {
        if (isCurrent() && !homeAnswerKey) setText("home-answer-status", "业务答复暂时无法读取，采样结果仍可查看。");
      }
      if (!isCurrent()) return;
    }
    const visible = !byId("home-answer").hidden;
    byId("home-analysis-link").hidden = !visible;
    byId("home-strategy-link").hidden = !visible || !byId("answer-actions");
    byId("home-answer-link").hidden = !visible;
  } else {
    if (homeAnswerKey) clearHomeAnswer();
    homeAnswerKey = null;
    for (const link of ["home-analysis-link", "home-strategy-link", "home-answer-link"]) byId(link).hidden = true;
  }
  if (analysisId && collectionSnapshot !== analysisId) {
    collectionSnapshot = analysisId;
    await initialize(analysisId, isCurrent);
    if (!isCurrent()) return;
  }
  if (detail.delivery) {
    renderDelivery(detail.delivery, id, detail.analysis);
  }
  if (detail.state === "complete" && detail.mode === "browser_live" && detail.analysis?.state === "current") {
    await loadTargetPanel(id, isCurrent);
    if (!isCurrent()) return;
  }
  const waiting = Boolean(holding);
  const targetWaiting = collectionTargetPending && detail.delivery?.state !== "ready_for_review";
  if ((captcha && !windowClosed && (detail.captcha_browser_open || Date.now() < captchaOpenUntil))
      || !outcomes[detail.outcome] && ((detail.state === "running" && !waiting)
      || (detail.state === "complete" && (!detail.delivery || targetWaiting)))) {
    clearTimeout(collectionPoll);
    collectionPoll = setTimeout(() => watchCollection(id).catch(showError), 1300);
  } else if ((holdReason || captcha) && !windowClosed) {
    collectionPoll = setTimeout(() => watchCollection(id).catch(showError), windowRemaining);
  }
}

function renderCaptcha(detail, needed, windowClosed) {
  const panel = byId("captcha-handoff");
  panel.hidden = !needed;
  if (!needed) return;
  const state = detail.captcha_verification;
  if (detail.captcha_browser_open) captchaOpenUntil = 0;
  const opening = Date.now() < captchaOpenUntil;
  const messages = {
    awaiting_input: "已暂停自动采样。请在独立的豆包浏览器窗口用鼠标拖动滑块，再回来确认。也可从 Windows 任务栏切换。",
    checking: "正在核对同一豆包窗口的验证结果…",
    captcha_required: "豆包仍显示验证码。请在豆包窗口完成验证后再次确认。",
    account_unverified: "请在豆包窗口切换回已绑定的账号，然后再次确认。",
    login_required: "请在豆包窗口用已绑定的账号登录，然后再次确认。",
    unexpected_page: "请切回专用窗口里的豆包页面，然后再次确认。",
  };
  setText("captcha-instructions", windowClosed ? "本轮采样窗口或预算已结束，已保存的采样可以继续查看。"
    : messages[state] || (detail.captcha_browser_open || opening ? "正在准备豆包验证窗口…"
      : "此运行仍待人工验证。请先打开专用豆包窗口。"));
  byId("captcha-confirm-form").hidden = windowClosed || !state;
  byId("captcha-confirm-button").disabled = state === "checking";
  const open = byId("captcha-open-button");
  open.hidden = windowClosed || opening || state === "checking" || (detail.captcha_browser_open && !state);
  open.dataset.focus = detail.captcha_browser_open ? "yes" : "no";
  open.textContent = detail.captcha_browser_open ? "切换到豆包验证窗口" : "打开验证窗口";
}

function resetRunPanels() {
  clearTimeout(collectionPoll);
  homeRequestKey++;
  byId("snapshot").value = "";
  void loadSnapshot();
  captchaOpenUntil = 0;
  byId("captcha-confirm-form").reset();
  for (const id of ["collection-delivery", "collection-target", "lineage", "inspector-delivery", "inspector-research", "inspector-intent", "sample-meter", "captcha-handoff", "collection-hold"]) {
    byId(id).hidden = true;
  }
  for (const id of ["collection-slots", "collection-channels", "document-list", "current-observations"]) {
    byId(id).replaceChildren();
  }
  for (const id of ["strategy-empty", "channel-empty", "content-empty", "run-empty"]) byId(id).hidden = false;
  setText("inspector-empty", "研究完成后可查看报告和待审稿件。");
  homeRunDetail = null;
  homeAnswerKey = null;
  clearHomeAnswer();
  byId("target-panel-location").after(byId("collection-target"));
  renderComposerUsage(browserCapability, null, Boolean(collectionId));
  renderJourney(null);
  resetJourneyEvents();
  byId("home-activity-details").open = false;
  setText("home-title", "让每一次推荐，都有据可循。");
  byId("home-source").hidden = true;
  byId("home-run-details").hidden = true;
  byId("home-run-details").open = false;
  byId("collection-target").dataset.prefillRun = "";
  byId("home-scroll").scrollTop = 0;
  for (const part of ["model", "count", "tokens", "duration"]) setText("inspector-" + part, "—");
  setText("inspector-state", "待启动");
  setText("collection-progress", "");
  collectionTargetPending = false;
}

byId("collection-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  event.submitter.disabled = true;
  setText("status", "");
  setText("collection-progress", "正在解析研究目标并生成采样问题…");
  collectionKey ||= crypto.randomUUID();
  const selectedBeforeSubmit = collectionId;
  const draft = {name: byId("home-target-name").value.trim(), website: byId("home-target-website").value.trim()};
  try {
    const detail = await api(endpoint("geo-runs"), {
      seed: byId("collection-seed").value, mode: byId("collection-mode").value,
      workflow: byId("collection-mode").value === "browser_live" ? "agent" : "collection",
      question_count: Number(byId("collection-questions").value), rounds: Number(byId("collection-rounds").value),
      idempotency_key: collectionKey,
    });
    collectionKey = "";
    if (draft.name || draft.website) sessionStorage.setItem(targetDraftKey(detail.run_id), JSON.stringify(draft));
    if (collectionId !== selectedBeforeSubmit) {
      await loadRuns();
      setText("status", "研究已启动，可在研究历史中打开。");
      return;
    }
    collectionId = detail.run_id;
    updateHomeRunUrl(collectionId);
    collectionSnapshot = "";
    resetRunPanels();
    byId("collection-controls").hidden = false;
    observeRun(collectionId);
    await loadRuns();
    await watchCollection(collectionId);
  } catch (error) {
    setText("collection-progress", "任务未启动");
    showError(error);
    if (error.status === 403) await collectionCapability().catch(showError);
  }
  finally { event.submitter.disabled = false; }
});
byId("collection-existing").addEventListener("change", async (event) => {
  collectionId = event.target.value;
  collectionSnapshot = "";
  resetRunPanels();
  byId("collection-controls").hidden = !collectionId;
  if (!event.keepCurrentPage) {
    updateHomeRunUrl(collectionId);
    openPage("workbench");
    if (narrowHome.matches) {
      setHistoryOpen(false);
      byId("home-scroll").focus();
    }
  }
  if (!collectionId) {
    observeRun("");
    return;
  }
  if (activeEventRun !== collectionId) observeRun(collectionId);
  try { await loadRuns(); await watchCollection(collectionId); } catch (error) { showError(error); }
});
async function handleCollectionAction(event) {
  const action = event.target.dataset.collectionAction;
  if (!action || !collectionId) return;
  if (action === "close-unbound" &&
      !window.confirm("保留该槽位的未决提交记录，继续下一道独立采样？")) return;
  if (action === "finish-partial" &&
      !window.confirm("停止待采样槽位，用当前已入库样本生成部分研究成果？")) return;
  try {
    const id = collectionId;
    await api(endpoint(`geo-runs/${encodeURIComponent(id)}/actions`), {action});
    if (action === "cancel") sessionStorage.removeItem(targetDraftKey(id));
    if (id !== collectionId) return;
    await watchCollection(collectionId);
  } catch (error) { showError(error); }
}
byId("collection-controls").addEventListener("click", handleCollectionAction);
byId("collection-hold").addEventListener("click", handleCollectionAction);
byId("captcha-confirm-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!collectionId) return;
  const input = byId("captcha-confirm-text");
  const text = input.value.trim();
  if (text !== "已验证") {
    setText("captcha-instructions", "请完成豆包验证后输入「已验证」。");
    input.focus();
    return;
  }
  const id = collectionId;
  event.submitter.disabled = true;
  try {
    await api(endpoint(`geo-runs/${encodeURIComponent(id)}/captcha/confirm`), {text});
    input.value = "";
    await watchCollection(id);
  } catch (error) {
    event.submitter.disabled = false;
    showError(error);
  }
});
byId("captcha-open-button").addEventListener("click", async (event) => {
  if (!collectionId) return;
  const id = collectionId;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const run = `geo-runs/${encodeURIComponent(id)}`;
    if (button.dataset.focus === "yes") {
      await api(endpoint(run + "/captcha/focus"), {});
    } else {
      captchaOpenUntil = Date.now() + 15000;
      await api(endpoint(run + "/actions"), {action: "resume"});
    }
    await watchCollection(id);
  } catch (error) {
    captchaOpenUntil = 0;
    showError(error);
  }
  finally { button.disabled = false; }
});
byId("collection-target-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!collectionId) return;
  const button = event.submitter;
  button.disabled = true;
  const supporting = byId("target-supporting").value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  setText("collection-target-status", "正在读取官网证据并确认目标…");
  try {
    await api(endpoint(`geo-runs/${encodeURIComponent(collectionId)}/target`), {
      name: byId("target-name").value.trim(), website: byId("target-website").value.trim(),
      supporting_urls: supporting, observation_ids: [],
    });
    collectionTargetPending = true;
    setText("collection-target-status", "目标已确认，正在补齐官网证据并生成待审稿件…");
    await watchCollection(collectionId);
  } catch (error) { showError(error); }
  finally { button.disabled = false; }
});
byId("collection-target-retry").addEventListener("click", async (event) => {
  if (!collectionId || !collectionTarget) return;
  const button = event.currentTarget;
  button.disabled = true;
  setText("collection-target-status", "正在重试缺页补证…");
  try {
    const supporting = (collectionTarget.supporting_urls || [])
      .filter((url) => url !== collectionTarget.website);
    await api(endpoint(`geo-runs/${encodeURIComponent(collectionId)}/target`), {
      name: collectionTarget.name, website: collectionTarget.website, supporting_urls: supporting,
      observation_ids: collectionTarget.observation_ids || [],
    });
    collectionTargetPending = true;
    await watchCollection(collectionId);
  } catch (error) { showError(error); }
  finally { button.disabled = false; }
});
byId("collection-form").addEventListener("input", () => { collectionKey = ""; });
byId("home-sampling").addEventListener("input", () => {
  setText("home-sampling-summary", `${byId("collection-questions").value} 题 × ${byId("collection-rounds").value} 轮`);
});
byId("collection-form").addEventListener("invalid", (event) => {
  if (byId("home-sampling").contains(event.target)) byId("home-sampling-settings").open = true;
}, true);
byId("home-history-toggle").addEventListener("click", () =>
  setHistoryOpen(document.body.dataset.historyOpen === "no", true));
byId("workspace-sidebar").addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.body.dataset.currentPage === "workbench") setHistoryOpen(false, true);
});
function closeMobileHistoryOnBlur(event) {
  if (narrowHome.matches && document.body.dataset.currentPage === "workbench"
      && event.relatedTarget && event.relatedTarget !== byId("home-history-toggle")
      && !byId("workspace-sidebar").contains(event.relatedTarget)) setHistoryOpen(false);
}
byId("workspace-sidebar").addEventListener("focusout", closeMobileHistoryOnBlur);
byId("home-history-toggle").addEventListener("focusout", closeMobileHistoryOnBlur);
narrowHome.addEventListener("change", (event) => setHistoryOpen(!event.matches));
byId("home-new").addEventListener("click", () => {
  selectHomeRun("");
  byId("collection-seed").focus();
});
byId("home-example").addEventListener("click", (event) => selectHomeRun(event.currentTarget.dataset.run));
byId("home-stages").addEventListener("click", (event) => {
  const button = event.target.closest("[data-home-stage]");
  if (!button) return;
  const chapter = { "home-analysis-section": "answer-findings", "home-strategy-section": "answer-actions",
    "home-answer-section": "home-answer" }[button.dataset.homeStage];
  if (chapter && byId(chapter) && !byId(chapter).closest("[hidden]")) {
    jumpToAnswer(chapter);
    return;
  }
  const section = byId(button.dataset.homeStage);
  section.focus({preventScroll: true});
  section.scrollIntoView({block: "start"});
});
byId("home-journey").addEventListener("click", (event) => {
  const destination = event.target.closest("[data-answer-section]")?.dataset.answerSection;
  if (destination) jumpToAnswer(destination);
});
byId("home-latest-button").addEventListener("click", () => {
  byId("home-activity-details").open = true;
  byId("home-activity-list").lastElementChild?.scrollIntoView({block: "nearest"});
  byId("home-latest-button").hidden = true;
  byId("home-activity-details").querySelector("summary").focus({preventScroll: true});
});
byId("capability-refresh").addEventListener("click", () => collectionCapability().catch(showError));
window.addEventListener("hashchange", setPage);
window.addEventListener("pagehide", () => {
  stream?.close();
  streamKey++;
});
async function bootstrap() {
  try {
    session = await api("/session");
  } catch (error) {
    if (error.status !== 401 || document.body.dataset.localAccess !== "yes") return;
    session = await api("/session/local", {});
  }
  await initialize();
  await collectionCapability();
  if (new URL(location.href).searchParams.get('demo') === '1') {
    const {showSyntheticDemo} = await import('./synthetic-demo.js');
    showSyntheticDemo();
    return;
  }
  const linkedRun = new URL(location.href).searchParams.get("run");
  if (linkedRun && [...byId("collection-existing").options].some((item) => item.value === linkedRun)) {
    byId("collection-existing").value = linkedRun;
    chooseLinkedRun();
  } else if (document.body.dataset.currentPage === "workbench" && !narrowHome.matches) byId("collection-seed").focus();
}

function chooseLinkedRun() {
  const event = new Event("change");
  event.keepCurrentPage = true;
  byId("collection-existing").dispatchEvent(event);
}

setHistoryOpen(!narrowHome.matches);
setPage();
bootstrap().catch(showError);
