/**
 * 设计文档 → 任务分解 过程可视化
 *
 * 页面驱动后端已有的完整链路（与工作台共用接口）：
 *   POST /specs → POST /specs/{id}/confirm → POST /planning-jobs（轮询）
 *   → GET /plans/{id} → POST /plans/{id}/validate → POST /plans/{id}/compile
 *   →（可选）POST /plans/{id}/confirm → GET /plans/{id}/export
 *
 * 每个阶段在「分解过程」中显示状态与耗时，结果区展示规格、缺口、任务、
 * 依赖图、覆盖率与执行批次。默认使用离线规则（offline_rule），无需模型。
 */
import { ApiError, createApi } from "../shared/api.js";
import { download, escapeHtml, modeLabel } from "../shared/dom.js";
import { dependencyIds, edgeList, topologicalLevels } from "../shared/graph.js";

const api = createApi({ mode: "http", base: "" });
const $ = (id) => document.getElementById(id);

const STEPS = [
  { id: "parse", title: "解析设计文档与缺口检查", method: "POST /specs" },
  { id: "confirm", title: "确认规格快照", method: "POST /specs/{id}/confirm" },
  { id: "plan", title: "PM 任务分解", method: "POST /planning-jobs + 轮询" },
  { id: "read", title: "读取任务计划", method: "GET /plans/{id}" },
  { id: "validate", title: "契约与覆盖校验", method: "POST /plans/{id}/validate" },
  { id: "compile", title: "资源编排与依赖图", method: "POST /plans/{id}/compile" },
];

const STATUS_TEXT = {
  pending: "待执行",
  running: "进行中",
  done: "完成",
  error: "失败",
  blocked: "已阻断",
};
const PROCESS_STATUS = {
  idle: "待开始",
  running: "进行中",
  done: "已完成",
  error: "失败",
  blocked: "已阻断",
};
const JOB_STATUS_TEXT = {
  pending: "排队中",
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  invalid_output: "输出不合法",
  needs_clarification: "需要补充设计",
};
const ROLE_TEXT = { backend: "后端", frontend: "前端", qa: "QA" };
const KIND_TEXT = {
  implementation: "实现",
  verification: "验证",
  integration: "集成",
  support: "支撑",
};
const SAMPLE_NAMES = { chat: "聊天 MVP", community: "内容社区 MVP", unseen: "校园失物招领 MVP", custom: "规格模板" };

const state = {
  health: null,
  templates: [],
  running: false,
  done: false,
  startedAt: 0,
  elapsed: 0,
  steps: {},
  created: null,
  spec: null,
  issues: null,
  specRef: null,
  job: null,
  planRef: null,
  plan: null,
  taskList: [],
  validation: null,
  execution: null,
  generationMode: "",
  trace: {},
  confirmed: false,
  selectedTaskId: null,
  fileName: "",
};
state.steps = Object.fromEntries(
  STEPS.map((step) => [step.id, { status: "pending", startedAt: 0, elapsed: 0, detail: "" }])
);

const el = {};

function cacheElements() {
  el.source = $("source");
  el.file = $("file");
  el.mode = $("mode");
  el.template = $("template");
  el.concurrency = $("concurrency");
  el.start = $("start");
  el.reset = $("reset");
  el.healthHint = $("health-hint");
  el.inputStatus = $("input-status");
  el.docMeta = $("doc-meta");
  el.processStatus = $("process-status");
  el.progress = $("progress");
  el.progressBar = $("progress-bar");
  el.steps = $("steps");
  el.log = $("log");
  el.clearLog = $("clear-log");
  el.resultsStatus = $("results-status");
  el.refs = $("refs");
  el.summary = $("summary");
  el.emptyState = $("empty-state");
  el.resultGrid = $("result-grid");
  el.specView = $("spec-view");
  el.gapsView = $("gaps-view");
  el.tasksView = $("tasks-view");
  el.graphView = $("graph-view");
  el.coverageView = $("coverage-view");
  el.batchesView = $("batches-view");
  el.exportView = $("export-view");
  el.heroTasks = $("hero-tasks");
  el.heroEdges = $("hero-edges");
  el.heroBatches = $("hero-batches");
  el.heroCoverage = $("hero-coverage");
}

/* ------------------------------------------------------------------ */
/* 工具函数                                                            */
/* ------------------------------------------------------------------ */

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function formatMs(ms) {
  if (!Number.isFinite(ms) || ms <= 0) return "";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

function pct(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `${Math.round(value * 100)}%`;
}

function timeNow() {
  return new Date().toLocaleTimeString("zh-CN", { hour12: false });
}

function joinTags(values, render) {
  if (!Array.isArray(values) || !values.length) return '<span class="dc-muted">—</span>';
  return values.map((value) => render(value)).join("");
}

function taskDepends(task) {
  return dependencyIds(task);
}

function countEdges(tasks) {
  const ids = new Set((tasks ?? []).map((task) => task.id));
  return (tasks ?? []).reduce(
    (total, task) => total + taskDepends(task).filter((dep) => ids.has(dep)).length,
    0
  );
}

function specCounts(spec) {
  const value = spec ?? {};
  return {
    requirements: (value.requirements ?? []).length,
    modules: (value.modules ?? []).length,
    designItems: (value.design_items ?? []).length,
    constraints: (value.constraints ?? []).length,
  };
}

function setStepDetail(id, detail) {
  const step = state.steps[id];
  if (!step) return;
  step.detail = detail;
  renderSteps();
}

function stepTitle(id) {
  return STEPS.find((step) => step.id === id)?.title ?? id;
}

/* ------------------------------------------------------------------ */
/* 日志与过程渲染                                                      */
/* ------------------------------------------------------------------ */

function log(level, text) {
  if (!el.log) return;
  const placeholder = el.log.querySelector(".dc-log-empty");
  if (placeholder) placeholder.remove();
  const line = document.createElement("div");
  line.className = "dc-log-line";
  line.dataset.level = level;
  const time = document.createElement("span");
  time.className = "dc-log-time";
  time.textContent = timeNow();
  const content = document.createElement("span");
  content.className = "dc-log-text";
  content.textContent = text;
  line.append(time, content);
  el.log.append(line);
  el.log.scrollTop = el.log.scrollHeight;
}

function clearLog() {
  el.log.innerHTML = '<div class="dc-log-empty">等待开始…</div>';
}

function renderSteps() {
  el.steps.innerHTML = STEPS.map((step, index) => {
    const status = state.steps[step.id];
    const detail = status.detail ? `<p class="dc-step-detail">${escapeHtml(status.detail)}</p>` : "";
    const elapsed = status.elapsed ? `<span class="dc-step-time">${formatMs(status.elapsed)}</span>` : "";
    return `<li class="dc-step" data-step="${step.id}" data-status="${status.status}">
      <span class="dc-step-index">${index + 1}</span>
      <div class="dc-step-body">
        <p class="dc-step-title">${escapeHtml(step.title)}</p>
        <p class="dc-step-method">${escapeHtml(step.method)}</p>
        ${detail}
      </div>
      <div class="dc-step-side">
        <span class="dc-step-status">${STATUS_TEXT[status.status] ?? status.status}</span>
        ${elapsed}
      </div>
    </li>`;
  }).join("");
}

function renderProgress() {
  const total = STEPS.length;
  const completed = STEPS.filter((step) => state.steps[step.id].status === "done").length;
  const percent = Math.round((completed / total) * 100);
  el.progressBar.style.width = `${percent}%`;
  el.progress.setAttribute("aria-valuenow", String(percent));
}

function setProcessStatus(status) {
  el.processStatus.dataset.state = status;
  el.processStatus.textContent = PROCESS_STATUS[status] ?? status;
}

function setResultsStatus(status) {
  const text = { idle: "待生成", running: "生成中", done: "已生成", blocked: "已阻断", error: "失败" };
  el.resultsStatus.dataset.state = status;
  el.resultsStatus.textContent = text[status] ?? status;
}

function renderControls() {
  const sourceReady = (el.source.value ?? "").trim().length > 0;
  el.start.disabled = state.running || !sourceReady || !state.health;
  el.reset.disabled = false;
  for (const button of document.querySelectorAll("[data-sample]")) button.disabled = state.running;
  el.mode.disabled = state.running;
  el.template.disabled = state.running;
  el.concurrency.disabled = state.running;
  el.file.disabled = state.running;
  renderInputStatus();
}

function renderInputStatus() {
  const text = (el.source.value ?? "").trim();
  if (!text) {
    el.inputStatus.dataset.state = "";
    el.inputStatus.textContent = "待输入";
    return;
  }
  el.inputStatus.dataset.state = "done";
  el.inputStatus.textContent = `已输入 ${text.length} 字符`;
}

function updateDocMeta() {
  const text = el.source.value ?? "";
  const chars = text.length;
  const lines = text ? text.split(/\r?\n/).length : 0;
  const name = state.fileName || (chars ? "已粘贴内容" : "");
  el.docMeta.textContent = name
    ? `${name} · ${chars} 字符 / ${lines} 行`
    : "未载入文档 · 支持任意产品设计规格（Markdown / TXT / JSON）";
  renderInputStatus();
}

/* ------------------------------------------------------------------ */
/* 输入与初始化                                                        */
/* ------------------------------------------------------------------ */

async function loadHealth() {
  try {
    state.health = await api.loadHealth();
    const live = Boolean(state.health.live_llm_configured);
    const modes = (state.health.modes ?? []).map((mode) => modeLabel(mode)).join(" / ");
    el.healthHint.innerHTML = live
      ? `<span class="dc-hint-ok">● 后端已连接</span> · 可用模式：${escapeHtml(modes)}`
      : `<span class="dc-hint-ok">● 后端已连接</span> · 当前<span class="dc-hint-warn">未配置实时模型</span>，可使用离线规则完整演示`;
    const liveOption = Array.from(el.mode.options).find((option) => option.value === "live_llm");
    if (liveOption && !live) {
      liveOption.disabled = true;
      liveOption.textContent = "实时 PM Agent（未配置模型）";
      if (el.mode.value === "live_llm") el.mode.value = "offline_rule";
    }
  } catch (error) {
    state.health = null;
    el.healthHint.innerHTML = `<span class="dc-hint-error">● 无法连接后端服务：${escapeHtml(error.message)}</span>`;
  } finally {
    renderControls();
  }
}

async function loadTemplates() {
  try {
    const templates = await api.loadTemplates();
    state.templates = Array.isArray(templates) ? templates : [];
    el.template.innerHTML = state.templates
      .map((template) => {
        const id = template.template_id ?? template.id ?? "default";
        const name = template.name ?? id;
        return `<option value="${escapeHtml(id)}">${escapeHtml(name)}${template.version ? ` · v${template.version}` : ""}</option>`;
      })
      .join("");
    if (!el.template.value && state.templates.length) {
      const preferred = state.templates.find((template) => template.template_id === "default") ?? state.templates[0];
      el.template.value = preferred.template_id ?? preferred.id ?? "default";
    }
    applyTemplate(null);
  } catch {
    state.templates = [];
    el.template.innerHTML = '<option value="default">标准交付模板</option>';
  }
}

function currentTemplate() {
  const id = el.template.value;
  return state.templates.find(
    (template) => (template.template_id ?? template.id) === id
  ) ?? null;
}

function applyTemplate(previousId) {
  const template = currentTemplate();
  if (!template) return;
  const config = template.config ?? {};
  if (config.max_concurrency && (!previousId || previousId !== template.template_id)) {
    el.concurrency.value = String(config.max_concurrency);
  }
}

function buildConfig() {
  const template = currentTemplate();
  const templateConfig = template?.config ?? template ?? {};
  const roleCapacity =
    templateConfig.role_capacity ??
    template?.role_capacity ?? { backend: 1, frontend: 1, qa: 1 };
  const concurrency = Math.min(16, Math.max(1, Number(el.concurrency.value) || 2));
  return {
    max_concurrency: concurrency,
    role_capacity: { ...roleCapacity },
    ordering: ["priority", "task_id"],
  };
}

function buildSpecPayload(source, fileName) {
  const trimmed = String(source ?? "").trim();
  const looksJson =
    trimmed.startsWith("{") || trimmed.startsWith("[") || /\.json$/i.test(fileName ?? "");
  if (looksJson) {
    try {
      const parsed = JSON.parse(trimmed);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return { draft: parsed };
      }
    } catch {
      /* 不是合法 JSON：按设计文档文本提交 */
    }
  }
  return { text: source };
}

async function loadSample(name) {
  if (!name) return;
  for (const button of document.querySelectorAll("[data-sample]")) button.disabled = true;
  log("info", `载入内置样例「${SAMPLE_NAMES[name] ?? name}」…`);
  try {
    const sample = await api.loadSpecSample(name);
    state.fileName = `${name}.md`;
    el.source.value = sample.text ?? "";
    updateDocMeta();
    log("ok", `已载入 ${SAMPLE_NAMES[name] ?? name}（${(sample.text ?? "").length} 字符）`);
  } catch (error) {
    log("error", `载入样例失败：${error.message}`);
  } finally {
    renderControls();
  }
}

async function importFile(file) {
  if (!file) return;
  try {
    const text = await file.text();
    state.fileName = file.name;
    el.source.value = text;
    updateDocMeta();
    log("ok", `已导入文档 ${file.name}（${text.length} 字符）`);
    if (/\.json$/i.test(file.name)) {
      try {
        JSON.parse(text);
      } catch {
        log("warn", "文件扩展名为 .json 但内容不是合法 JSON，将按设计文档文本提交");
      }
    }
  } catch (error) {
    log("error", `读取文件失败：${error.message}`);
  } finally {
    el.file.value = "";
    renderControls();
  }
}

/* ------------------------------------------------------------------ */
/* 主流程                                                              */
/* ------------------------------------------------------------------ */

async function runStep(id, handler) {
  const step = state.steps[id];
  step.status = "running";
  step.startedAt = performance.now();
  step.detail = "";
  renderSteps();
  renderProgress();
  log("info", `▶ ${stepTitle(id)}`);
  try {
    const result = await handler();
    step.status = "done";
    step.elapsed = performance.now() - step.startedAt;
    renderSteps();
    renderProgress();
    log("ok", `✓ ${stepTitle(id)}（${formatMs(step.elapsed)}）`);
    return result;
  } catch (error) {
    step.status = error?.blocked ? "blocked" : "error";
    step.elapsed = performance.now() - step.startedAt;
    step.detail = error?.message ?? "执行失败";
    renderSteps();
    renderProgress();
    log(error?.blocked ? "warn" : "error", `${error?.blocked ? "⊘" : "✗"} ${stepTitle(id)}：${step.detail}`);
    throw error;
  }
}

async function startDecomposition() {
  if (state.running) return;
  const source = (el.source.value ?? "").trim();
  if (!source) {
    log("warn", "请先载入、导入或粘贴设计文档");
    return;
  }
  if (!state.health) {
    log("error", "后端服务未连接，无法执行分解");
    return;
  }
  resetPipeline(true);
  state.running = true;
  state.startedAt = performance.now();
  renderControls();
  renderProgress();
  setProcessStatus("running");
  setResultsStatus("running");
  log(
    "info",
    `开始分解：${source.length} 字符 · 模式 ${modeLabel(el.mode.value)} · 模板 ${el.template.value || "default"} · 全局并发 ${el.concurrency.value}`
  );
  try {
    await runStep("parse", parseStep);
    await runStep("confirm", confirmStep);
    await runStep("plan", planStep);
    await runStep("read", readStep);
    await runStep("validate", validateStep);
    await runStep("compile", compileStep);
    state.done = true;
    state.elapsed = performance.now() - state.startedAt;
    setProcessStatus("done");
    setResultsStatus("done");
    log(
      "ok",
      `分解完成：${state.taskList.length} 个任务 / ${dependencyCount()} 条依赖 / ${batchCount()} 个批次，总用时 ${formatMs(state.elapsed)}`
    );
  } catch (error) {
    setProcessStatus(error?.blocked ? "blocked" : "error");
    setResultsStatus(error?.blocked ? "blocked" : "error");
  } finally {
    state.running = false;
    if (!state.elapsed) state.elapsed = performance.now() - state.startedAt;
    renderControls();
    renderProgress();
    renderSummary();
    renderExport();
    updateHero();
  }
}

function dependencyCount() {
  return countEdges(state.taskList);
}

function batchCount() {
  return normalizeBatches().length;
}

function normalizeBatches() {
  const execution = state.execution ?? {};
  let batches = execution.raw_batches ?? execution.batches ?? [];
  if (!Array.isArray(batches)) return [];
  if (batches.length && !Array.isArray(batches[0])) {
    batches = batches.map((batch) => (Array.isArray(batch?.tasks) ? batch.tasks : []));
  }
  return batches;
}

async function parseStep() {
  const created = await api.submitSpec(buildSpecPayload(el.source.value, state.fileName));
  state.created = created;
  state.spec = created.normalized ?? created.draft ?? created.spec ?? {};
  state.issues = created.issues ?? { errors: [], warnings: [] };
  renderSpec();
  renderGaps();
  const counts = specCounts(state.spec);
  const errors = (state.issues.errors ?? []).length;
  const warnings = (state.issues.warnings ?? []).length;
  setStepDetail(
    "parse",
    `解析出 ${counts.requirements} 条需求 / ${counts.modules} 个模块 / ${counts.designItems} 个设计条目；缺口错误 ${errors} 条、警告 ${warnings} 条`
  );
  updateHero();
  if (errors) {
    const first = (state.issues.errors ?? [])[0] ?? {};
    const error = new Error(
      `设计文档存在 ${errors} 个缺口，已被阻止进入任务分解（首个：${first.code ?? "GAP"} @ ${first.field_path ?? "?"}）。请补全后重试。`
    );
    error.blocked = true;
    throw error;
  }
  revealResults();
}

async function confirmStep() {
  const confirmed = await api.confirmSpec({
    specId: state.created?.spec_id,
    version: state.created?.version ?? 1,
  });
  state.specRef = confirmed.spec_ref ?? {
    spec_id: state.created?.spec_id,
    version: confirmed.version ?? 1,
  };
  renderRefs();
  setStepDetail(
    "confirm",
    `规格 ${state.specRef.spec_id} v${state.specRef.version} 已确认并冻结为输入快照`
  );
}

async function planStep() {
  const job = await api.createPlanningJob({
    spec_ref: state.specRef,
    template_id: el.template.value || "default",
    config: buildConfig(),
    mode: el.mode.value,
  });
  state.job = job;
  setStepDetail("plan", `规划作业 ${job.job_id ?? job.id} 已创建，等待任务生成…`);
  log("info", `规划作业：${job.job_id ?? job.id}（${job.status ?? "pending"}）`);
  const result = await pollJob(job.job_id ?? job.id);
  const status = result.status;
  if (status !== "succeeded") {
    const reason =
      result.error?.message ??
      result.result?.error ??
      result.message ??
      `任务分解作业状态：${JOB_STATUS_TEXT[status] ?? status}`;
    throw new Error(reason);
  }
  state.job = { ...job, ...result };
  state.planRef = result.plan_ref ?? result.result?.plan_ref ?? null;
  if (!state.planRef) throw new Error("任务分解成功但未返回 plan_ref");
  state.generationMode = result.generation_mode ?? el.mode.value;
  state.trace = result.trace ?? result.result?.trace ?? {};
  const attempts = state.trace?.attempts ? `，尝试 ${state.trace.attempts} 次` : "";
  setStepDetail(
    "plan",
    `作业完成：${state.planRef.plan_id} r${state.planRef.revision} · 模式 ${modeLabel(state.generationMode)}${attempts}`
  );
  renderRefs();
}

async function pollJob(jobId) {
  const started = performance.now();
  let lastStatus = "";
  while (performance.now() - started < 180000) {
    const job = await api.getPlanningJob(jobId);
    if (job.status !== lastStatus) {
      lastStatus = job.status;
      const text = JOB_STATUS_TEXT[job.status] ?? job.status;
      log(job.status === "failed" ? "error" : "info", `作业 ${jobId} 状态：${text}`);
      setStepDetail(
        "plan",
        `规划作业 ${jobId} · ${text} · 已等待 ${formatMs(performance.now() - started)}`
      );
    }
    if (["succeeded", "failed", "invalid_output", "needs_clarification"].includes(job.status)) {
      return job;
    }
    await sleep(700);
  }
  throw new Error("等待任务分解作业超时（180 秒），请查看服务日志或重试");
}

async function readStep() {
  const plan = await api.getPlan({
    planId: state.planRef.plan_id,
    revision: state.planRef.revision,
  });
  state.plan = plan;
  state.taskList = Array.isArray(plan.tasks) ? plan.tasks : [];
  renderTasks();
  renderRefs();
  updateHero();
  setStepDetail(
    "read",
    `读取 ${state.planRef.plan_id} r${state.planRef.revision}：${state.taskList.length} 个任务、${dependencyCount()} 条依赖边`
  );
}

async function validateStep() {
  const validation = await api.validate({
    planId: state.planRef.plan_id,
    revision: state.planRef.revision,
  });
  state.validation = validation;
  renderCoverage();
  const blocking = validation.blocking?.length ?? 0;
  const warnings = validation.warnings?.length ?? 0;
  const coverage = validation.coverage ?? {};
  setStepDetail(
    "validate",
    `阻断错误 ${blocking} 个 / 警告 ${warnings} 个；覆盖率 实现 ${pct(coverage.implementation_ratio)}、验证 ${pct(coverage.verification_ratio)}`
  );
  if (blocking) throw new Error(`校验存在 ${blocking} 个阻断错误，请查看「校验与覆盖」面板`);
}

async function compileStep() {
  const execution = await api.compile({
    planId: state.planRef.plan_id,
    revision: state.planRef.revision,
    config: buildConfig(),
  });
  state.execution = execution;
  renderBatches();
  renderGraph();
  renderExport();
  renderRefs();
  const batches = normalizeBatches().length;
  const levels = Array.isArray(execution.topological_levels) ? execution.topological_levels.length : 0;
  const execId = execution.execution_plan_id ?? execution.plan_ref?.execution_plan_id ?? "-";
  setStepDetail("compile", `${batches} 个执行批次 / ${levels} 个拓扑层；执行计划 ${execId}`);
  updateHero();
}

/* ------------------------------------------------------------------ */
/* 结果渲染                                                            */
/* ------------------------------------------------------------------ */

function show(element) {
  element.hidden = false;
}

function hide(element) {
  element.hidden = true;
}

function revealResults() {
  hide(el.emptyState);
}

function resetPipeline(clearLogs) {
  state.done = false;
  state.elapsed = 0;
  state.created = null;
  state.spec = null;
  state.issues = null;
  state.specRef = null;
  state.job = null;
  state.planRef = null;
  state.plan = null;
  state.taskList = [];
  state.validation = null;
  state.execution = null;
  state.generationMode = "";
  state.trace = {};
  state.confirmed = false;
  state.selectedTaskId = null;
  for (const step of STEPS) {
    state.steps[step.id] = { status: "pending", startedAt: 0, elapsed: 0, detail: "" };
  }
  for (const view of [
    el.specView,
    el.gapsView,
    el.tasksView,
    el.graphView,
    el.coverageView,
    el.batchesView,
    el.exportView,
  ]) {
    view.hidden = true;
    view.innerHTML = "";
  }
  hide(el.summary);
  el.summary.innerHTML = "";
  show(el.emptyState);
  el.refs.textContent = "";
  setProcessStatus("idle");
  setResultsStatus("idle");
  for (const [key, value] of Object.entries({
    "hero-tasks": "—",
    "hero-edges": "—",
    "hero-batches": "—",
    "hero-coverage": "—",
  })) {
    $(key).textContent = value;
  }
  if (clearLogs) clearLog();
  renderSteps();
  renderProgress();
}

function resetAll() {
  resetPipeline(true);
  el.source.value = "";
  state.fileName = "";
  updateDocMeta();
  state.running = false;
  renderControls();
  updateHero();
}

function renderSpec() {
  const spec = state.spec ?? {};
  const scope = spec.scope ?? {};
  const requirements = spec.requirements ?? [];
  const modules = spec.modules ?? [];
  const designItems = spec.design_items ?? [];
  const constraints = spec.constraints ?? [];
  const counts = specCounts(spec);
  const sourceFormat = state.created?.source_format ?? "unknown";
  const requirementRows = requirements.length
    ? requirements
        .map(
          (item) => `<tr>
            <td><code>${escapeHtml(item.id)}</code></td>
            <td>${escapeHtml(item.goal)}</td>
            <td>${escapeHtml(item.acceptance)}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="3" class="dc-muted">未解析到需求条目</td></tr>';
  const moduleRows = modules.length
    ? modules
        .map(
          (item) => `<tr>
            <td><code>${escapeHtml(item.id)}</code></td>
            <td>${escapeHtml(item.responsibility ?? "")}</td>
            <td>${joinTags(item.requirement_ids, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="3" class="dc-muted">未解析到模块</td></tr>';
  const designRows = designItems.length
    ? designItems
        .map(
          (item) => `<tr>
            <td><code>${escapeHtml(item.id)}</code></td>
            <td><span class="dc-tag">${escapeHtml(item.kind ?? "other")}</span></td>
            <td>${escapeHtml(item.description ?? "")}</td>
            <td>${joinTags(item.requirement_ids, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="4" class="dc-muted">未解析到设计条目</td></tr>';
  const constraintRows = constraints.length
    ? constraints
        .map(
          (item) => `<tr>
            <td><code>${escapeHtml(item.id)}</code></td>
            <td>${escapeHtml(item.category ?? "other")}</td>
            <td>${escapeHtml(item.detail ?? "")}</td>
            <td>${escapeHtml(item.status ?? "")}</td>
          </tr>`
        )
        .join("")
    : '<tr><td colspan="4" class="dc-muted">未解析到约束条件</td></tr>';
  const included = (scope.included ?? []).map((item) => `<span class="dc-tag">${escapeHtml(item)}</span>`).join("");
  const excluded = (scope.excluded ?? []).map((item) => `<span class="dc-tag">${escapeHtml(item)}</span>`).join("");
  el.specView.innerHTML = `<header class="dc-result-head">
      <h3>规格解析</h3>
      <span class="dc-result-sub">来源格式 ${escapeHtml(sourceFormat)} · 产品 ${escapeHtml(spec.product ?? "未命名")}</span>
    </header>
    <div class="dc-counts">
      <div class="dc-count"><strong>${counts.requirements}</strong><span>需求</span></div>
      <div class="dc-count"><strong>${counts.modules}</strong><span>模块</span></div>
      <div class="dc-count"><strong>${counts.designItems}</strong><span>设计条目</span></div>
      <div class="dc-count"><strong>${counts.constraints}</strong><span>约束</span></div>
    </div>
    <details class="dc-details" open>
      <summary>产品范围</summary>
      <p>${escapeHtml(scope.goal ?? "（未解析到范围描述）")}</p>
      <p><strong>首期包含：</strong>${included || '<span class="dc-muted">—</span>'}</p>
      <p><strong>明确排除：</strong>${excluded || '<span class="dc-muted">—</span>'}</p>
    </details>
    <details class="dc-details" open>
      <summary>需求条目（${requirements.length}）</summary>
      <div class="dc-table-wrap"><table class="dc-table"><thead><tr><th>编号</th><th>行为描述</th><th>验收条件</th></tr></thead><tbody>${requirementRows}</tbody></table></div>
    </details>
    <details class="dc-details">
      <summary>模块（${modules.length}）</summary>
      <div class="dc-table-wrap"><table class="dc-table"><thead><tr><th>编号</th><th>职责</th><th>关联需求</th></tr></thead><tbody>${moduleRows}</tbody></table></div>
    </details>
    <details class="dc-details">
      <summary>设计条目（${designItems.length}）</summary>
      <div class="dc-table-wrap"><table class="dc-table"><thead><tr><th>编号</th><th>类型</th><th>描述</th><th>关联需求</th></tr></thead><tbody>${designRows}</tbody></table></div>
    </details>
    <details class="dc-details">
      <summary>约束（${constraints.length}）</summary>
      <div class="dc-table-wrap"><table class="dc-table"><thead><tr><th>编号</th><th>类别</th><th>内容</th><th>状态</th></tr></thead><tbody>${constraintRows}</tbody></table></div>
    </details>`;
  show(el.specView);
  revealResults();
}

function renderGaps() {
  const issues = state.issues ?? { errors: [], warnings: [] };
  const errors = issues.errors ?? [];
  const warnings = issues.warnings ?? [];
  const renderList = (items) =>
    items
      .map(
        (item) => `<li class="dc-gap" data-severity="${escapeHtml(item.severity ?? "error")}">
          <span class="dc-gap-code">${escapeHtml(item.code ?? "GAP")}</span>
          <span>
            <span class="dc-gap-path">${escapeHtml(item.field_path ?? "—")}</span>
            <span class="dc-gap-message">${escapeHtml(item.message ?? "")}</span>
          </span>
        </li>`
      )
      .join("");
  const parts = [];
  if (!errors.length && !warnings.length) {
    parts.push('<div class="dc-ok">缺口检查通过：规格结构完整，可以进入任务分解</div>');
  } else {
    if (errors.length) {
      parts.push(`<h4>阻断错误（${errors.length}）</h4><ul class="dc-gap-list">${renderList(errors)}</ul>`);
    }
    if (warnings.length) {
      parts.push(`<h4>警告（${warnings.length}）</h4><ul class="dc-gap-list">${renderList(warnings)}</ul>`);
    }
    if (!errors.length) parts.unshift('<div class="dc-ok">无阻断错误，可以继续分解（警告会随计划保留）</div>');
  }
  el.gapsView.innerHTML = `<header class="dc-result-head"><h3>缺口检查</h3><span class="dc-result-sub">${errors.length ? "存在缺口，流程已阻断" : "结构检查通过"}</span></header>${parts.join("")}`;
  show(el.gapsView);
  revealResults();
}

function renderRefs() {
  const parts = [];
  if (state.specRef) parts.push(`规格 ${state.specRef.spec_id} v${state.specRef.version}`);
  if (state.planRef) parts.push(`计划 ${state.planRef.plan_id} r${state.planRef.revision}`);
  const execId = state.execution?.execution_plan_id ?? state.execution?.plan_ref?.execution_plan_id;
  if (execId) parts.push(`执行 ${execId}`);
  el.refs.textContent = parts.join(" → ");
}

function renderTasks() {
  const tasks = state.taskList ?? [];
  if (!tasks.length) {
    hide(el.tasksView);
    return;
  }
  const rows = tasks
    .map((task) => {
      const deps = taskDepends(task);
      const reqs = task.requirement_ids ?? (task.source ? [task.source] : []);
      const selected = state.selectedTaskId === task.id ? "true" : "false";
      return `<tr data-task-id="${escapeHtml(task.id)}" data-selected="${selected}" tabindex="0" role="button" aria-label="查看任务 ${escapeHtml(task.id)} 详情">
        <td><code>${escapeHtml(task.id)}</code></td>
        <td><span class="dc-tag kind-${escapeHtml(task.kind ?? "other")}">${escapeHtml(KIND_TEXT[task.kind] ?? task.kind ?? "任务")}</span></td>
        <td>${escapeHtml(ROLE_TEXT[task.role] ?? task.role ?? "—")}</td>
        <td>${escapeHtml(task.title ?? "")}</td>
        <td>${joinTags(reqs, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</td>
        <td>${joinTags(task.design_refs, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</td>
        <td>${joinTags(deps, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</td>
        <td class="dc-acceptance-count">${Array.isArray(task.acceptance) ? task.acceptance.length : task.acceptance ? 1 : 0} 条</td>
      </tr>`;
    })
    .join("");
  el.tasksView.innerHTML = `<header class="dc-result-head">
      <h3>任务计划</h3>
      <span class="dc-result-sub">${tasks.length} 个任务 · ${countEdges(tasks)} 条依赖 · 点击任务行查看验收条件</span>
    </header>
    <div class="dc-table-wrap"><table class="dc-table">
      <thead><tr><th>任务</th><th>类型</th><th>角色</th><th>标题</th><th>需求</th><th>设计引用</th><th>依赖</th><th>验收</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    <div id="task-detail-slot"></div>`;
  show(el.tasksView);
  renderSelectedTaskDetail();
  revealResults();
}

function renderSelectedTaskDetail() {
  const slot = $("task-detail-slot");
  if (!slot) return;
  const task = state.taskList.find((item) => item.id === state.selectedTaskId);
  if (!task) {
    slot.innerHTML = "";
    return;
  }
  const deps = taskDepends(task);
  const acceptance = Array.isArray(task.acceptance)
    ? task.acceptance
    : task.acceptance
    ? [task.acceptance]
    : [];
  slot.innerHTML = `<div class="dc-task-detail">
    <h3><code>${escapeHtml(task.id)}</code> ${escapeHtml(task.title ?? "")}</h3>
    <p>
      <span class="dc-tag kind-${escapeHtml(task.kind ?? "other")}">${escapeHtml(KIND_TEXT[task.kind] ?? task.kind ?? "任务")}</span>
      <span class="dc-tag">${escapeHtml(ROLE_TEXT[task.role] ?? task.role ?? "未知角色")}</span>
      ${task.stage ? `<span class="dc-tag">${escapeHtml(task.stage)}</span>` : ""}
      ${task.priority !== undefined ? `<span class="dc-tag">优先级 ${escapeHtml(task.priority)}</span>` : ""}
    </p>
    ${task.description ? `<p>${escapeHtml(task.description)}</p>` : ""}
    <dl>
      <dt>需求</dt><dd>${joinTags(task.requirement_ids ?? [], (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</dd>
      <dt>模块</dt><dd>${joinTags(task.module_ids ?? [], (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</dd>
      <dt>设计引用</dt><dd>${joinTags(task.design_refs ?? [], (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</dd>
      <dt>前置任务</dt><dd>${joinTags(deps, (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)}</dd>
      <dt>产物</dt><dd>${joinTags(
        (task.outputs ?? []).map((output) => output?.id ?? ""),
        (id) => `<span class="dc-tag">${escapeHtml(id)}</span>`
      )}</dd>
    </dl>
    <h4>验收条件</h4>
    ${acceptance.length ? `<ul>${acceptance.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : '<p class="dc-muted">未提供验收条件</p>'}
  </div>`;
}

function renderGraph() {
  const tasks = state.taskList ?? [];
  if (!tasks.length) {
    hide(el.graphView);
    return;
  }
  const executionLevels = state.execution?.topological_levels;
  let levels =
    Array.isArray(executionLevels) && executionLevels.length
      ? executionLevels.map((level) =>
          level.map((item) => (typeof item === "string" ? item : item?.task_id)).filter(Boolean)
        )
      : topologicalLevels(tasks);
  const known = new Set(tasks.map((task) => task.id));
  levels = levels.map((level) => level.filter((id) => known.has(id)));
  const placed = new Set(levels.flat());
  const missing = tasks.filter((task) => !placed.has(task.id)).map((task) => task.id);
  if (missing.length) levels.push(missing);
  if (!levels.length) {
    hide(el.graphView);
    return;
  }
  const nodeWidth = 168;
  const nodeHeight = 46;
  const columnGap = 62;
  const rowGap = 30;
  const padX = 26;
  const padY = 34;
  const maxRows = Math.max(...levels.map((level) => level.length), 1);
  const width = padX * 2 + levels.length * nodeWidth + (levels.length - 1) * columnGap;
  const height = padY * 2 + maxRows * nodeHeight + (maxRows - 1) * rowGap + 8;
  const positions = new Map();
  levels.forEach((level, column) =>
    level.forEach((id, row) => {
      positions.set(id, {
        x: padX + column * (nodeWidth + columnGap),
        y: padY + row * (nodeHeight + rowGap),
      });
    })
  );
  const edgePaths = edgeList(tasks)
    .filter((edge) => positions.has(edge.from) && positions.has(edge.to))
    .map((edge) => {
      const from = positions.get(edge.from);
      const to = positions.get(edge.to);
      const x1 = from.x + nodeWidth;
      const y1 = from.y + nodeHeight / 2;
      const x2 = to.x;
      const y2 = to.y + nodeHeight / 2;
      const curve = Math.max(28, Math.abs(x2 - x1) / 2);
      return `<path class="dc-graph-edge" d="M ${x1} ${y1} C ${x1 + curve} ${y1}, ${x2 - curve} ${y2}, ${x2} ${y2}" marker-end="url(#dc-arrow)"></path>`;
    })
    .join("");
  const nodeMarkup = tasks
    .map((task) => {
      const position = positions.get(task.id);
      if (!position) return "";
      const role = ["backend", "frontend", "qa"].includes(task.role) ? task.role : "other";
      const title = task.title ?? "";
      const shortTitle = title.length > 16 ? `${title.slice(0, 16)}…` : title;
      const selected = state.selectedTaskId === task.id ? "true" : "false";
      return `<g class="dc-graph-node" data-role="${role}" data-task-id="${escapeHtml(task.id)}" data-selected="${selected}" transform="translate(${position.x}, ${position.y})" role="button" tabindex="0" aria-label="${escapeHtml(`${task.id} ${title}`)}">
        <title>${escapeHtml(`${task.id} · ${title}（${KIND_TEXT[task.kind] ?? task.kind ?? ""} / ${ROLE_TEXT[task.role] ?? task.role ?? ""}）`)}</title>
        <rect width="${nodeWidth}" height="${nodeHeight}" rx="9"></rect>
        <text class="dc-node-id" x="10" y="17">${escapeHtml(task.id)}</text>
        <text class="dc-node-title" x="10" y="33">${escapeHtml(shortTitle)}</text>
      </g>`;
    })
    .join("");
  const levelLabels = levels
    .map((_, column) => {
      const x = padX + column * (nodeWidth + columnGap);
      return `<text x="${x}" y="18" font-size="10" fill="#7d8ca6" font-family="Cascadia Code, Consolas, monospace">第 ${column + 1} 层</text>`;
    })
    .join("");
  el.graphView.innerHTML = `<header class="dc-result-head">
      <h3>任务依赖图</h3>
      <span class="dc-result-sub">${tasks.length} 个节点 · ${edgeList(tasks).filter((edge) => positions.has(edge.from) && positions.has(edge.to)).length} 条边 · 边方向：前置 → 当前任务</span>
    </header>
    <div class="dc-graph-scroll">
      <svg viewBox="0 0 ${width} ${height}" width="${Math.max(width, 640)}" height="${height}" role="img" aria-label="任务依赖关系图">
        <defs>
          <marker id="dc-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="#8ca0c1"></path>
          </marker>
        </defs>
        ${levelLabels}
        ${edgePaths}
        ${nodeMarkup}
      </svg>
    </div>
    <div class="dc-graph-legend" aria-label="角色图例">
      <span><i data-role="backend"></i>后端</span>
      <span><i data-role="frontend"></i>前端</span>
      <span><i data-role="qa"></i>QA</span>
      <span>点击节点可查看任务验收条件</span>
    </div>`;
  show(el.graphView);
  revealResults();
}

function renderCoverage() {
  const validation = state.validation ?? {};
  const coverage = validation.coverage ?? {};
  const requirements = coverage.requirements ?? [];
  const blocking = validation.blocking ?? [];
  const warnings = validation.warnings ?? [];
  const ratio = (label, value) => {
    const numeric = typeof value === "number" ? value : 0;
    const width = Math.max(0, Math.min(100, Math.round(numeric * 100)));
    const warn = numeric < 1 ? " dc-ratio-warn" : "";
    return `<div class="dc-ratio">
      <div class="dc-ratio-label"><span>${label}</span><span>${pct(numeric)}</span></div>
      <div class="dc-ratio-bar${warn}"><span style="width:${width}%"></span></div>
    </div>`;
  };
  const rows = requirements.length
    ? requirements
        .map((entry) => {
          const status = entry.status === "covered" ? "覆盖完整" : "覆盖缺失";
          const statusClass = entry.status === "covered" ? "dc-status-ok" : "dc-status-missing";
          const impl = (entry.implementation_task_ids ?? []).map((id) => `<span class="dc-tag">${escapeHtml(id)}</span>`).join("") || "—";
          const verify = (entry.verification_task_ids ?? []).map((id) => `<span class="dc-tag">${escapeHtml(id)}</span>`).join("") || "—";
          return `<tr>
            <td><code>${escapeHtml(entry.requirement_id)}</code></td>
            <td>${impl}</td>
            <td>${verify}</td>
            <td><span class="${statusClass}">${status}</span></td>
          </tr>`;
        })
        .join("")
    : '<tr><td colspan="4" class="dc-muted">没有覆盖数据</td></tr>';
  const issueItems = [
    ...blocking.map((issue) => ({ ...issue, severity: issue.severity ?? "error" })),
    ...warnings.map((issue) => ({ ...issue, severity: issue.severity ?? "warning" })),
  ];
  const issueMarkup = issueItems.length
    ? `<div class="dc-validation-issues">${issueItems
        .map(
          (issue) => `<div class="dc-validation-issue" data-severity="${escapeHtml(issue.severity)}">
            <strong>${escapeHtml(issue.code ?? "ISSUE")}</strong>
            <span class="dc-gap-path">${escapeHtml(issue.field_path ?? "")}</span>
            <div>${escapeHtml(issue.message ?? "")}</div>
          </div>`
        )
        .join("")}</div>`
    : '<div class="dc-ok">校验通过：0 个阻断错误</div>';
  el.coverageView.innerHTML = `<header class="dc-result-head">
      <h3>校验与覆盖</h3>
      <span class="dc-result-sub">${blocking.length} 个阻断错误 · ${warnings.length} 个警告</span>
    </header>
    ${ratio("需求实现覆盖率", coverage.implementation_ratio)}
    ${ratio("需求验证覆盖率", coverage.verification_ratio)}
    <div class="dc-table-wrap" style="max-height:260px;margin-top:8px"><table class="dc-table">
      <thead><tr><th>需求</th><th>实现任务</th><th>验证任务</th><th>状态</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
    ${issueMarkup}`;
  show(el.coverageView);
  revealResults();
}

function renderBatches() {
  const execution = state.execution ?? {};
  const batches = normalizeBatches();
  if (!batches.length) {
    hide(el.batchesView);
    return;
  }
  const items = batches
    .map(
      (batch, index) => `<li class="dc-batch">
        <span class="dc-batch-index">B${index + 1}</span>
        <div class="dc-batch-tasks">${batch
          .map((id) => `<span class="dc-tag">${escapeHtml(id)}</span>`)
          .join("")}</div>
      </li>`
    )
    .join("");
  const levels = Array.isArray(execution.topological_levels)
    ? execution.topological_levels
        .map((level, index) => `L${index + 1}: ${level.join(" / ")}`)
        .join("\n")
    : "—";
  const config = execution.config ? JSON.stringify(execution.config) : "—";
  el.batchesView.innerHTML = `<header class="dc-result-head">
      <h3>资源编排批次</h3>
      <span class="dc-result-sub">${batches.length} 个批次 · ${levels.split("\n").length} 个拓扑层</span>
    </header>
    <ol class="dc-batches">${items}</ol>
    <div class="dc-batch-meta">
      <p>执行计划：<code>${escapeHtml(execution.execution_plan_id ?? execution.plan_ref?.execution_plan_id ?? "—")}</code></p>
      <p>资源约束：<code>${escapeHtml(config)}</code></p>
      <p style="white-space:pre-wrap">拓扑层：<code>${escapeHtml(levels)}</code></p>
    </div>`;
  show(el.batchesView);
  revealResults();
}

function renderSummary() {
  if (!state.taskList.length) {
    hide(el.summary);
    el.summary.innerHTML = "";
    return;
  }
  const counts = specCounts(state.spec);
  const coverage = state.validation?.coverage ?? {};
  const kinds = state.taskList.reduce((accumulator, task) => {
    const key = KIND_TEXT[task.kind] ?? task.kind ?? "其他";
    accumulator[key] = (accumulator[key] ?? 0) + 1;
    return accumulator;
  }, {});
  const kindText = Object.entries(kinds)
    .map(([key, value]) => `${key} ${value}`)
    .join(" · ");
  const tiles = [
    { value: counts.requirements, label: "设计文档需求", em: "" },
    { value: state.taskList.length, label: "分解任务", em: kindText },
    { value: dependencyCount(), label: "依赖边", em: "边方向：前置 → 当前" },
    { value: batchCount(), label: "执行批次", em: "受角色容量与并发约束" },
    {
      value: pct(coverage.implementation_ratio),
      label: "实现覆盖",
      em: `验证覆盖 ${pct(coverage.verification_ratio)}`,
    },
    {
      value: formatMs(state.elapsed) || "—",
      label: "分解总用时",
      em: `${modeLabel(state.generationMode || el.mode.value)}`,
    },
  ];
  el.summary.innerHTML = tiles
    .map(
      (tile) => `<div class="dc-stat"><strong>${escapeHtml(String(tile.value))}</strong><span>${escapeHtml(tile.label)}</span>${tile.em ? `<em>${escapeHtml(tile.em)}</em>` : ""}</div>`
    )
    .join("");
  show(el.summary);
}

function renderExport() {
  const execution = state.execution;
  if (!execution) {
    hide(el.exportView);
    return;
  }
  const planId = state.planRef?.plan_id ?? "";
  const revision = state.planRef?.revision ?? 1;
  const enabled = state.confirmed ? "" : " disabled";
  el.exportView.innerHTML = `<header class="dc-result-head">
      <h3>确认与导出</h3>
      <span class="dc-result-sub">固定修订后可导出 JSON / Markdown 计划包</span>
    </header>
    <div class="dc-export-actions">
      <button type="button" class="dc-primary" data-action="confirm-plan"${state.confirmed ? " disabled" : ""}>${state.confirmed ? "已确认计划" : "确认计划"}</button>
      <button type="button" data-action="export-md"${enabled}>导出 Markdown</button>
      <button type="button" data-action="export-json"${enabled}>导出 JSON</button>
      <a class="dc-link" href="../graph.html?api=http&amp;plan_id=${encodeURIComponent(planId)}&amp;revision=${encodeURIComponent(revision)}" target="_blank" rel="noreferrer">在完整图谱中打开 ↗</a>
    </div>
    <p class="dc-export-note">${state.confirmed ? "计划已确认，可导出固定修订的计划包。" : "确认后即可导出固定修订；导出不会修改计划内容。"}</p>`;
  show(el.exportView);
  revealResults();
}

function updateHero() {
  const counts = specCounts(state.spec);
  el.heroTasks.textContent = String(state.taskList.length || "—");
  el.heroEdges.textContent = String(state.taskList.length ? dependencyCount() : "—");
  el.heroBatches.textContent = String(state.taskList.length ? batchCount() : "—");
  const coverage = state.validation?.coverage ?? {};
  el.heroCoverage.textContent =
    typeof coverage.implementation_ratio === "number" ? pct(coverage.implementation_ratio) : counts.requirements ? "待校验" : "—";
}

/* ------------------------------------------------------------------ */
/* 交互                                                                */
/* ------------------------------------------------------------------ */

function selectTask(taskId) {
  if (!taskId) return;
  state.selectedTaskId = taskId;
  renderSelectedTaskDetail();
  for (const row of el.tasksView.querySelectorAll("[data-task-id]")) {
    row.dataset.selected = row.dataset.taskId === taskId ? "true" : "false";
  }
  for (const node of el.graphView.querySelectorAll("[data-task-id]")) {
    node.dataset.selected = node.dataset.taskId === taskId ? "true" : "false";
  }
}

async function confirmPlan() {
  const execution = state.execution;
  if (!execution?.execution_plan_id) return;
  if (state.confirmed) return;
  try {
    log("info", `确认计划 ${state.planRef.plan_id} r${state.planRef.revision} …`);
    const confirmed = await api.confirm({
      planId: state.planRef.plan_id,
      revision: state.planRef.revision,
      execution_plan_id: execution.execution_plan_id,
    });
    state.confirmed = true;
    log("ok", `计划已确认（${confirmed.status ?? "confirmed"}），可以导出固定版本`);
    renderExport();
  } catch (error) {
    log("error", `确认失败：${error.message}`);
  }
}

async function exportPlan(format) {
  if (!state.confirmed) {
    log("warn", "请先确认计划再导出");
    return;
  }
  try {
    const exported = await api.exportPlan({
      planId: state.planRef.plan_id,
      revision: state.planRef.revision,
    });
    if (format === "markdown") {
      download(exported.mdFilename ?? "plan.md", exported.markdown ?? "", "text/markdown");
      log("ok", `已下载 ${exported.mdFilename ?? "plan.md"}`);
    } else {
      download(exported.filename ?? "plan.json", exported.json ?? "", "application/json");
      log("ok", `已下载 ${exported.filename ?? "plan.json"}`);
    }
  } catch (error) {
    log("error", `导出失败：${error.message}`);
  }
}

function bindEvents() {
  for (const button of document.querySelectorAll("[data-sample]")) {
    button.addEventListener("click", () => loadSample(button.dataset.sample));
  }
  el.file.addEventListener("change", () => importFile(el.file.files?.[0]));
  el.source.addEventListener("input", () => {
    updateDocMeta();
    renderControls();
  });
  el.mode.addEventListener("change", () => {
    if (el.mode.value === "live_llm" && !state.health?.live_llm_configured) {
      el.healthHint.innerHTML = `<span class="dc-hint-warn">● 实时 PM 需要先在服务端配置 PM_BASE_URL / PM_API_KEY / PM_MODEL</span>`;
    }
  });
  el.template.addEventListener("change", () => applyTemplate(el.template.dataset.previous ?? null));
  el.start.addEventListener("click", startDecomposition);
  el.reset.addEventListener("click", resetAll);
  el.clearLog.addEventListener("click", clearLog);
  el.resultGrid.addEventListener("click", (event) => {
    const action = event.target.closest?.("[data-action]")?.dataset.action;
    if (action === "confirm-plan") {
      confirmPlan();
      return;
    }
    if (action === "export-md") {
      exportPlan("markdown");
      return;
    }
    if (action === "export-json") {
      exportPlan("json");
      return;
    }
    const target = event.target.closest?.("[data-task-id]");
    if (target?.dataset.taskId) selectTask(target.dataset.taskId);
  });
  el.resultGrid.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const target = event.target.closest?.("[data-task-id]");
    if (target?.dataset.taskId) {
      event.preventDefault();
      selectTask(target.dataset.taskId);
    }
  });
}

/* ------------------------------------------------------------------ */
/* 启动                                                                */
/* ------------------------------------------------------------------ */

async function boot() {
  cacheElements();
  renderSteps();
  renderProgress();
  setProcessStatus("idle");
  setResultsStatus("idle");
  clearLog();
  bindEvents();
  updateDocMeta();
  renderControls();
  await Promise.all([loadHealth(), loadTemplates()]);
  renderControls();

  const params = new URLSearchParams(location.search);
  const sample = params.get("sample");
  if (sample) await loadSample(sample);
  const requestedMode = params.get("mode");
  if (requestedMode === "live_llm" && state.health?.live_llm_configured) {
    el.mode.value = "live_llm";
  }
  if (params.get("autostart") === "1" || params.get("autorun") === "1") {
    if (!el.source.value.trim()) await loadSample(sample || "chat");
    await startDecomposition();
  }
}

boot();
