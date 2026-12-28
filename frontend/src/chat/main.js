import { governance } from "./governance.js";
import { recoveryPanel, policyPanel } from "./recovery.js";
import { escapeHtml as h, download } from "../shared/dom.js";
import { icon } from "./icons.js";
import {
  phasesFor,
  stageOf,
  liveFlow,
  projectName,
  outputs,
  pendingNotes,
  intent,
  approvable,
} from "./workflow.js";
import { thread, steps, gate, rewindTargetForPhase, scopedQuestions } from "./timeline.js";
import { library, reportText, renderFile, panelBar, graph } from "./artifacts.js";
import { readDecisionAnswer } from "../studio/content.js";
import { routeBar, deltaView, configuration, configurationPatch, capabilityMessage } from "./versions.js";

const $ = (id) => document.getElementById(id);
const app = $("app"),
  input = $("prompt"),
  scroll = $("scroll"),
  content = $("content");
const mobile = () => matchMedia("(max-width: 800px)").matches;
const examples = [
  [
    "calendar",
    "会议室预约",
    "做一个校园会议室预约工具，让社团按日期查看空闲时段、预约或取消会议室，遇到时间冲突时给出提示。",
  ],
  [
    "store",
    "跨境电商 ERP",
    "做一个跨境电商 ERP 桌面应用，支持商品建档、库存出入库和低库存预警，数据保存在本地，交付 Windows EXE。",
  ],
  ["pen", "灵感笔记", "做一个轻量的个人笔记应用，支持随手记录、标签归档和关键词搜索，重启后保留笔记。"],
];
for (const el of document.querySelectorAll("[data-icon]")) el.innerHTML = icon(el.dataset.icon);
$("ideas").innerHTML = examples
  .map(([svg, name], i) => `<button data-example="${i}">${icon(svg)}${name}</button>`)
  .join("");

let directory = "",
  gitDeliveryEnabled = location.port === "8015",
  projectTemplates = [],
  runFilter = "all",
  selectedAnswers = new Map(),
  liveSource = null,
  liveStream = null,
  streamRefreshTimer = null,
  data = { run: null, docs: [] },
  runs = [],
  attachments = [],
  active = null,
  documentText = null;
let serial = 0,
  panelSerial = 0,
  timer,
  busy = false,
  signature = "",
  runningUntil = 0,
  reviseQuestionStage = null;
const pathOf = (id) => "/studio/runs/" + encodeURIComponent(id);
const refOf = (ref) => "/plans/" + encodeURIComponent(ref.plan_id);
const samePlan = (a,b) => a?.plan_ref?.plan_id === b?.plan_ref?.plan_id && a?.plan_ref?.revision === b?.plan_ref?.revision;
function showToast(message, tone = "info") {
  const host = $("toast-host");
  if (!host || !message) return;
  const el = document.createElement("div");
  el.className = `toast toast-${tone}`;
  el.textContent = String(message);
  host.append(el);
  setTimeout(() => el.remove(), 3500);
}
function closeStream() {
  if (liveSource) {
    liveSource.close();
    liveSource = null;
  }
  clearTimeout(streamRefreshTimer);
  streamRefreshTimer = null;
}
function renderLiveStream() {
  if (!liveStream) return;
  const labelEl = $("live-stream-label");
  const tokEl = $("live-stream-tokens");
  const stateEl = $("live-stream-state");
  const listEl = $("live-stream-events");
  if (labelEl && liveStream.activeLabel) labelEl.textContent = liveStream.activeLabel;
  if (tokEl) tokEl.textContent = `Token ${liveStream.totalTokens}`;
  if (stateEl) stateEl.textContent = liveStream.stateText;
  if (listEl) {
    listEl.innerHTML = liveStream.events
      .map((ev) => `<li><time>${h(ev.time)}</time><span>${h(ev.text)}</span></li>`)
      .join("");
  }
}
function pushLiveEvent(text) {
  if (!liveStream) return;
  const time = new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  liveStream.events.unshift({ time, text });
  if (liveStream.events.length > 15) liveStream.events.length = 15;
  renderLiveStream();
}
function scheduleStreamRefresh(id) {
  if (streamRefreshTimer) return;
  streamRefreshTimer = setTimeout(() => {
    streamRefreshTimer = null;
    if (!busy && data.run?.id === id) refresh(id);
  }, 600);
}
function syncStream(run, execution) {
  if (!run?.id || execution?.status !== "running") {
    closeStream();
    return;
  }
  if (liveSource && liveStream?.runId === run.id) {
    renderLiveStream();
    return;
  }
  closeStream();
  liveStream = {
    runId: run.id,
    activeLabel: "",
    totalTokens: execution.model_usage?.reported_total_tokens || 0,
    stateText: "SSE 实时连接",
    events: [],
  };
  const es = new EventSource(pathOf(run.id) + "/orchestration-stream");
  liveSource = es;
  const parse = (ev) => {
    try {
      return JSON.parse(ev.data || "{}");
    } catch {
      return {};
    }
  };
  es.onopen = () => {
    if (liveStream && liveSource === es) {
      liveStream.stateText = "SSE 已连接";
      renderLiveStream();
    }
  };
  es.onerror = () => {
    if (liveStream && liveSource === es) {
      liveStream.stateText = "重连中…";
      renderLiveStream();
    }
  };
  for (const kind of ["stop.requested", "pause.requested", "budget.stop", "tool.denied"]) {
    es.addEventListener(kind, (ev) => {
      if (liveSource !== es) return;
      const d = parse(ev);
      pushLiveEvent([kind, d.reason, d.metric, d.action].filter(Boolean).join(" · "));
    });
  }
  es.addEventListener("l2.task", (ev) => {
    const d = parse(ev);
    const label = `${d.lane || ""} · ${d.task || ""} · ${d.step === "generate" ? "生成" : d.step === "verify" ? "验证" : d.step || ""} ${(d.files || []).join("、")}`.trim();
    if (liveStream) liveStream.activeLabel = label;
    pushLiveEvent(label);
  });
  es.addEventListener("model.usage", (ev) => {
    const d = parse(ev);
    if (liveStream && typeof d.usage?.total_tokens === "number") {
      liveStream.totalTokens += d.usage.total_tokens;
      renderLiveStream();
    }
  });
  es.addEventListener("runtime.preparing", (ev) => pushLiveEvent(`准备资源：${parse(ev).target || ""}`));
  es.addEventListener("runtime.starting", (ev) => pushLiveEvent(`启动服务：${parse(ev).target || ""}`));
  es.addEventListener("runtime.checking", (ev) => pushLiveEvent(`执行检查：${parse(ev).target || ""}`));
  es.addEventListener("retry.triggered", (ev) => {
    const d = parse(ev);
    pushLiveEvent(`自动返工 #${d.retry_count || 1}：${d.workstream_id || ""}`);
  });
  for (const kind of ["codex_worker.started", "codex_worker.imported", "codex_worker.blocked"]) {
    es.addEventListener(kind, ev => {
      const d=parse(ev);
      const label = kind.endsWith("started") ? "候选传输已启动" : kind.endsWith("imported") ? "已导入，等待独立验收" : "工作区阻塞";
      pushLiveEvent(`${d.lane || ""} · ${label}${d.cli_invoked === true ? " · CLI 已调用" : ""}${d.error_category ? " · " + d.error_category : ""}`);
      scheduleStreamRefresh(run.id);
    });
  }
  for (const kind of ["node.status", "milestone.checked", "hitl.paused", "integration.done"]) {
    es.addEventListener(kind, (ev) => {
      const d = parse(ev);
      if (kind === "milestone.checked") pushLiveEvent(`里程碑 ${d.id || ""}：${d.passed ? "通过" : "未通过"}`);
      else if (kind === "hitl.paused") pushLiveEvent(`触发暂停：${d.reason || ""}`);
      else if (kind === "integration.done") pushLiveEvent(`集成验收：${d.passed ? "通过" : "未通过"}`);
      else if (d.node) pushLiveEvent(`${d.node}${d.workstream_id ? " (" + d.workstream_id + ")" : ""} → ${d.status || ""}`);
      scheduleStreamRefresh(run.id);
    });
  }
}
function runCategory(r) {
  if (r.status === "running" || (data.run?.id === r.id && data.execution?.status === "running")) return "running";
  if (["failed", "paused", "needs_resolution"].includes(r.status) || (data.run?.id === r.id && ["failed", "paused", "awaiting_approval"].includes(data.execution?.status))) return "blocked";
  if (r.status === "complete") return "done";
  return "active";
}
function error(e) {
  $("error").hidden = !e;
  $("error").textContent = e?.message || e || "";
}
function connection(online) {
  $("connection").textContent = online ? "已连接 · " + location.port : "连接中断，正在重试";
  $("connection").classList.toggle("offline", !online);
}
async function api(path, body, optional = false, plain = false, method = "POST", extraHeaders = {}) {
  const res = await fetch(
    path,
    body === undefined
      ? { cache: "no-store", headers: extraHeaders }
      : {
          method,
          headers: { "Content-Type": "application/json", ...extraHeaders },
          body: JSON.stringify(body),
        },
  );
  if (!res.ok) {
    if (optional && res.status === 404) return null;
    const detail = (await res.json().catch(() => ({}))).detail;
    if (detail?.reason_code === "contract_conflict") {
      throw Error("执行前发现契约冲突，请修订并重新冻结。 " + detail.conflicts.map(
        c => c.lane + " · " + c.contract_location + " 要求 " + c.contract_expected +
          "，" + c.test_location + " 要求 " + c.test_expected).join("；"));
    }
    throw Error(
      Array.isArray(detail)
        ? detail.map((i) => i.msg).join(" · ")
        : typeof detail === "object" && detail !== null ? [detail.message, detail.reason_code, detail.reason, Object.entries(detail.unsupported_lanes || {}).map(([id,why])=>id + ": " + why).join("；")].filter(Boolean).join(" · ") || JSON.stringify(detail) : detail || "请求失败 (" + res.status + ")",
    );
  }
  return plain ? res.text() : res.json();
}
function title(run) {
  const t = projectName(run.spec?.product || run.stages?.requirements?.draft?.spec?.product || run.product);
  return t && t !== "未命名项目" ? t : (run.source || "项目 " + run.id.slice(-6)).slice(0, 26);
}
function projects() {
  const query = $("search").value.toLowerCase();
  const list = runs
    .map((r) => (data.run?.id === r.id ? data.run : r))
    .filter((r) => {
      if (!title(r).toLowerCase().includes(query)) return false;
      const cat = runCategory(r);
      if (runFilter === "all") return true;
      if (runFilter === "active") return cat === "active" || cat === "running";
      return cat === runFilter;
    });
  $("projects").innerHTML =
    list
      .map((r) => {
        const cat = runCategory(r);
        const dotLabel = { running: "运行中", blocked: "阻断/暂停", done: "已交付", active: "进行中" }[cat];
        return `<button data-run="${h(r.id)}" title="${h(title(r) + " · " + dotLabel)}" class="${r.id === data.run?.id ? "selected" : ""}">
    <i class="run-dot dot-${cat}" aria-label="${dotLabel}"></i><span>${h(title(r))}</span><small>V1.${r.version || 0}</small></button>`;
      })
      .join("") || `<small>${query || runFilter !== "all" ? "没有匹配的项目" : "新对话会显示在这里"}</small>`;
}
async function refreshList() {
  runs = await api("/studio/runs");
  $("route").innerHTML = routeBar(data, runs, projectTemplates);
  connection(true);
  projects();
}
function formatBytes(n) {
  return n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`;
}
function files() {
  $("uploads").innerHTML = attachments
    .map(
      (a, i) =>
        `<button type="button" data-remove="${i}" title="点击移除 · 约 ${formatBytes(a.text.length)}">${icon("file")}${h(a.name)}<small>${formatBytes(a.text.length)}</small>${icon("close")}</button>`,
    )
    .join("");
}
function renderTemplatePreview() {
  const preview = $("template-preview");
  const picker = $("template-picker");
  if (!preview || !picker) return;
  const tpl = projectTemplates.find((t) => t.id === picker.value);
  if (!tpl) {
    preview.hidden = true;
    preview.replaceChildren();
    return;
  }
  preview.hidden = false;
  preview.innerHTML = `<b>${h(tpl.name)}</b><span class="rule-chip">${h(tpl.runtime_backend || "default")}</span><span>${h(tpl.summary || "")}</span>`;
}
function sync() {
  const { run, execution } = data;
  const mode = reviseQuestionStage === run?.stage && run?.status === "needs_input" ? "replan" : intent(run, execution);
  const labels = {
    create: "描述你的项目需求，或添加一份需求文档…",
    message: "向圆桌补充信息或提出意见…",
    answer: "回答上方的问题，发送后重新审查…",
    replan: "输入修改意见，发送后退回修订…",
    extend_clarification: "补充说明并追加一轮澄清…",
    hitl: "说明选中任务需要如何修改…",
    revise_design: "如需调整详细设计，请在这里发送修订意见…",
  };
  $("composer").hidden = !mode || !!(run && mode === "answer" && scopedQuestions(run,run.stages[run.stage] || {}));
  $("ideas").hidden = !!run;
  $("hint").textContent =
    run && mode
      ? "Shift + Enter 换行 · " +
        ({
          replan: "发送后重新生成当前阶段方案",
          hitl: "提交后重新执行所选任务",
          message: "你的意见会加入本轮讨论",
        }[mode] || "Enter 发送")
      : "";
  input.placeholder = labels[mode] || "";
  input.maxLength = mode === "create" ? 60000 : mode === "hitl" ? 4000 : 12000;
  input.readOnly = busy;
  $("send").disabled = busy || !input.value.trim();
  $("tools-upload").hidden = !!run;
  $("design-flow").closest("label").hidden = !!run;
  $("studio-worker-default").closest("label").hidden = !!run;
  $("start-dir").hidden = !!run;
  $("start-dir").innerHTML =
    icon("folder") + (directory ? h(directory.split(/[\\/]/).pop() || directory) : "工作目录");
  $("start-dir").title = directory || "选择工作目录";
  input.style.height = "auto";
  input.style.height = Math.min(156, Math.max(run ? 44 : 66, input.scrollHeight)) + "px";
  app.classList.toggle("busy", busy);
}
document.querySelector('[data-do="upload"]').id = "tools-upload";
const runSettings = governance({
  api, showToast, transact, refresh,
  execute: () => actions.execute(),
  getData: () => data,
  follow: () => { runningUntil = Date.now() + 15000; },
});
function paint(force = false) {
  runSettings.paint(data);
  document.getElementById("recovery-button")?.remove();
  if(data.execution?.options?.recovery){
    const btn=document.createElement("button");
    btn.id="recovery-button";
    btn.className="results";
    btn.textContent=data.execution.status==="awaiting_approval"?"处理阻断":"证据与接管";
    if (data.execution.supervision?.events?.length) btn.textContent += " · 监督记录";
    btn.onclick=()=>recoveryPanel(data,api,()=>refresh(data.run.id,true));
    $("steps").after(btn);
  }
  const { run, execution, review, release } = data;
  const wasNearBottom = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 110;
  const before = scroll.scrollTop;
  const saved = new Set([...scroll.querySelectorAll("details[open]")].map((el) => el.dataset.key));
  const key = JSON.stringify([
    run?.id,
    run?.sequence,
    execution?.status,
    execution?.lanes && Object.values(execution.lanes).map((l) => [l.id, l.status, l.worker_result]),
    execution?.report?.commit_sha,
    execution?.qa,
    execution?.lane_failures,
    execution?.collaboration?.messages?.[0]?.id,
    execution?.task_steps?.length,
    execution?.trace?.length,
    review?.current?.status,
    review?.stale,
    release?.approval,
    !!release?.candidate,
    data.docs.length,
  ]);
  if (!force && key === signature) return;
  signature = key;
  app.classList.toggle("home", !run);
  $("welcome").hidden = !!run;
  $("steps").innerHTML = steps(data);
  $("route").innerHTML = routeBar(data, runs, projectTemplates);
  $("count").textContent = data.docs.length || "";
  document.title = (run ? title(run) : "项目对话") + " · SE Studio";
  $("thread").innerHTML = run ? thread(data) : "";
  for (const el of scroll.querySelectorAll("details")) if (saved.has(el.dataset.key)) el.open = true;
  $("gate").innerHTML = gate(data);
  projects();
  sync();
  if (!active && !$("inspector").hidden) content.innerHTML = library(data.docs, run);
  if (active?.canvas) {
    if (execution) $("bar").querySelector('[data-do="execute"]')?.remove();
    refreshCanvas();
  } else if (active?.level) {
    if (execution && !content.querySelector("fieldset:disabled")) openConfig(active.level);
  } else if (active && !findDocument(active.id)) panel();
  else if (active && ["tests", "diff", "lanes"].includes(active.id)) panel(active.id);
  if (run) scroll.scrollTop = force || wasNearBottom ? scroll.scrollHeight : before;
}
function schedule(id, delay = 3000) {
  clearTimeout(timer);
  timer = setTimeout(() => refresh(id), delay);
}
async function refresh(id, force = false) {
  const stamp = ++serial;
  clearTimeout(timer);
  let poll = false;
  let pollDelay = 3000;
  try {
    const path = pathOf(id);
    const run = await api(path);
    if (stamp !== serial) return;
    const ref = run.plan_ref;
    let plan = null,
      execution = null,
      review = null,
      release = null,
      gitStatus = null;
    if (ref) {
      const same =
        data.run?.id === id &&
        data.run.plan_ref?.plan_id === ref.plan_id &&
        data.run.plan_ref?.revision === ref.revision;
      plan = (same && data.plan) || (await api(refOf(ref) + "?revision=" + ref.revision)).plan;
      if (run.status === "complete") {
        execution = (await api(path + "/orchestration-execution", undefined, true))?.state;
        if (execution?.status === "complete" && execution.report?.passed) {
          review = await api(refOf(ref) + "/review?revision=" + ref.revision);
          gitStatus = await api(path + "/git-status", undefined, true).catch(() => null);
          if (execution.report.exe || execution.design?.engineering_v2) {
            try {
              release = await api(path + "/release");
            } catch (e) {
              if (stamp === serial) error(e);
            }
          }
        }
      }
    }
    if (stamp !== serial) return;
    const showBlueprint =
      run.status === "complete" &&
      plan &&
      data.run?.status !== "complete" &&
      (data.run?.stage === "confirmation" ||
        stageOf(run, execution) === "execution" ||
        ["l1", "l2", "l3"].includes(new URLSearchParams(location.search).get("view")));
    data = { run, plan, execution, review, release, gitStatus, path, codexCapability: data.run?.id === id && samePlan(data.run, run) ? data.codexCapability : null, docs: outputs(run, plan, execution, review) };
    connection(true);
    paint(force);
    syncStream(run, execution);
    if (showBlueprint) {
      const q = new URLSearchParams(location.search);
      openCanvas(["l2", "l3"].includes(q.get("view")) ? q.get("view") : "l1", q.get("lane"));
    }
    const waiting = run.status === "failed" && Date.parse(run.provider_wait?.expires_at) > Date.now();
    if (waiting && Date.parse(run.provider_wait.retry_at) - Date.now() > 30000) pollDelay = 30000;
    poll =
      ["running", "pausing", "confirming"].includes(run.status) ||
      waiting ||
      execution?.status === "running" ||
      review?.current?.status === "checking" ||
      runningUntil > Date.now();
  } catch (e) {
    if (stamp !== serial) return;
    connection(false);
    error(e);
    poll = true;
  } finally {
    if (stamp === serial && poll) schedule(id, pollDelay);
  }
}
function dismiss() {
  if (active?.dirty) for (const b of document.querySelectorAll('[data-do="execute"]')) b.disabled = false;
  content.replaceChildren();
  app.classList.remove("flow-open");
  panelSerial++;
  active = null;
  $("inspector").hidden = true;
  app.classList.remove("inspecting", "wide", "show-menu");
}
async function navigate(id, push = true) {
  runSettings.reset();
  ++serial;
  clearTimeout(timer);
  closeStream();
  liveStream = null;
  selectedAnswers.clear();
  reviseQuestionStage = null;
  runningUntil = 0;
  error(null);
  dismiss();
  input.value = "";
  directory = "";
  $("route").replaceChildren();
  attachments = [];
  files();
  if (push) history.pushState({}, "", location.pathname + (id ? "?run=" + encodeURIComponent(id) : ""));
  data = { run: null, docs: [] };
  if (id) {
    $("welcome").hidden = true;
    $("thread").textContent = "正在打开项目…";
    $("gate").replaceChildren();
    $("composer").hidden = true;
    $("ideas").hidden = true;
    $("hint").textContent = "";
    app.classList.remove("home");
    await refresh(id, true);
  } else {
    $("design-flow").value = "v3";
    $("studio-worker-default").value = "legacy";
    paint(true);
    input.focus();
  }
  refreshList().catch((e) => {
    connection(false);
    error(e);
  });
}
function findDocument(id) {
  const secondary = {
    architecture: data.run?.stages?.architecture?.draft && ["architecture", "系统架构方案"],
    delta: data.run?.iteration && ["planning", "增量 DAG"],
    dag: data.plan && ["planning", "任务依赖图"],
  }[id];
  return data.docs.find((d) => d.id === id) || (secondary && { id, stage: secondary[0], name: secondary[1] });
}
async function panel(id = null) {
  if (id === "l1" || id === "l2") return openCanvas(id);
  app.classList.remove("flow-open");
  const stamp = ++panelSerial;
  const doc = findDocument(id);
  active = doc || null;
  documentText = null;
  app.classList.remove("show-menu");
  app.classList.add("inspecting");
  $("inspector").hidden = false;
  $("bar").innerHTML = panelBar(doc);
  content.scrollTop = 0;
  if (!doc) {
    content.innerHTML = library(data.docs, data.run);
    return;
  }
  if (doc.id === "delta") {
    documentText = JSON.stringify(data.run.iteration, null, 2);
    content.innerHTML = deltaView(data);
    return;
  }
  content.innerHTML = '<p class="empty">正在读取…</p>';
  try {
    const text =
      doc.id === "dag"
        ? JSON.stringify(data.plan, null, 2)
        : (reportText(doc, data) ??
          (await api(
            data.path + "/documents/" + id + "?sequence=" + data.run.sequence,
            undefined,
            false,
            true,
          )));
    if (stamp !== panelSerial) return;
    documentText = text;
    content.innerHTML = renderFile(doc, data, text);
  } catch (e) {
    if (stamp === panelSerial) content.textContent = e.message;
  }
}
function command(action, extra = {}) {
  return api(data.path + "/commands", { action, expected_sequence: data.run.sequence, ...extra });
}
async function submit() {
  const mode = reviseQuestionStage === data.run?.stage && data.run?.status === "needs_input" ? "replan" : intent(data.run, data.execution);
  const note = input.value.trim();
  if (!note || !mode) return;
  if (mode === "create") {
    const chosenTemplate = $("template-picker")?.value || "";
    const payload = {
      source: note, roundtable: true, coordinated: true, attachments,
      turbo: document.getElementById("studio-turbo")?.checked ?? true,
      ...runSettings.payload(),
      design_flow: $("design-flow")?.value || "v3",
      coding_worker_default: $("studio-worker-default")?.value || "legacy",
    };
    if (payload.repository && payload.design_flow === "v3") throw Error("导入已有仓库请先选择原设计流程；V3 当前用于新建项目。");
    if ($("studio-visual")?.checked) payload.visual_review = true;
    if ($("studio-search")?.checked) {
      payload.web_search = { enabled: true, mode: "auto", max_keyword: 2, limit: 2 };
    }
    if (chosenTemplate) payload.template_id = chosenTemplate;
    const r = await api("/studio/runs", payload);
    const path = directory;
    await navigate(r.id);
    if (path) {
      await api(pathOf(r.id) + "/workspace", { path }, false, false, "PUT");
      await refresh(r.id);
    }
    return;
  }
  if (mode === "message")
    await api(data.path + "/messages", { id: crypto.randomUUID(), stage: data.run.stage, text: note });
  else if (mode === "hitl") {
    const task_id = $("task").value;
    if (!task_id) throw Error("请先选择返工任务");
    await api(data.path + "/orchestration-hitl", { task_id, comment: note, action: "request_changes" });
    runningUntil = Date.now() + 15000;
  } else await command(mode, { note });
  input.value = "";
  reviseQuestionStage = null;
  selectedAnswers.clear();
  sync();
  dismiss();
}
async function transact(fn) {
  if (busy) return;
  const id = data.run?.id;
  busy = true;
  ++serial;
  clearTimeout(timer);
  sync();
  error(null);
  try {
    await fn();
  } catch (e) {
    error(e);
    showToast(e?.message || "操作失败", "error");
  } finally {
    if (id && data.run?.id === id) await refresh(id);
    busy = false;
    sync();
  }
}
async function refreshCanvas() {
  const target = active;
  if (!target?.canvas) return;
  try {
    const f = await api(data.path + "/workflow");
    if (active !== target) return;
    if (!f.legacy) {
      target.digest = f.digest;
      target.policies = f.config?.policies;
      const { execution, plan, run } = data;
      $("canvas-frame")?.contentWindow.postMessage(
        {
          kind: "studio-flow",
          props: {
            compiled: f,
            runId: run.id,
            plan,
            level: target.canvas,
            focusLane: target.lane,
            state: execution
              ? {
                  status: execution.status,
                  options: { max_retries: execution.options?.max_retries },
                  lanes: Object.fromEntries(
                    Object.entries(execution.lanes || {}).map(([id, l]) => [
                      id,
                      {
                        status: l.status,
                        reused: l.reused,
                        tasks: l.tasks?.map((t) => ({
                          id: t.id,
                          status: t.status,
                          retry: t.retry,
                          logs: t.logs,
                          test_summary: t.test_summary,
                        })),
                      },
                    ]),
                  ),
                  blackboard: { base_commit: execution.blackboard?.base_commit },
                  collaboration: execution.collaboration,
                  trace: execution.trace,
                  task_steps: execution.task_steps,
                  qa: execution.qa,
                  failures: execution.lane_failures,
                  waiting: execution.waiting,
                  supervision: execution.supervision,
                }
              : {},
          },
        },
        location.origin,
      );
      return;
    }
    $("bar").querySelector('[data-level="l3"]')?.remove();
    const dsl = await api(data.path + "/orchestration-dsl");
    if (active !== target) return;
    const { run, plan } = data;
    $("canvas-frame")?.contentWindow.postMessage(
      {
        kind: "studio-flow",
        props: {
          dsl,
          plan,
          run: liveFlow(data.execution),
          runId: run.id,
          execution: run.execution,
          validation: run.validation,
          view: target.canvas === "l2" ? "packages" : "blueprint",
          readonly: true,
        },
      },
      location.origin,
    );
  } catch (e) {
    error(e);
  }
}
function openCanvas(level, lane) {
  if (!data.plan) return openConfig(level);
  panelSerial++;
  documentText = null;
  const mounted = !!active?.canvas;
  active = { canvas: level, lane };
  app.classList.add("inspecting", "flow-open");
  $("inspector").hidden = false;
  $("bar").innerHTML =
    `<div class="levels"><button data-level="l1" class="${level === "l1" ? "selected" : ""}">L1 蓝图</button><button data-level="l2" class="${level === "l2" ? "selected" : ""}">L2 泳道</button><button data-level="l3" class="${level === "l3" ? "selected" : ""}">单泳道详情</button></div><button data-settings="${level}">执行参数</button><button class="icon" data-do="wide" title="展开或收起画布">${icon("expand")}</button><button class="icon" data-do="dismiss" title="关闭">${icon("close")}</button>`;
  if (data.run.status === "complete" && !data.execution) {
    $("bar").insertAdjacentHTML("beforeend", '<button class="primary" data-do="execute">开始执行</button>');
  }
  if (gitDeliveryEnabled || data.plan) {
    const btn = document.createElement("button");
    btn.dataset.settings = "policy";
    btn.textContent = "项目规则与验收";
    btn.onclick = (e) => {
      e.stopPropagation();
      policyPanel(data.path, api, () => refresh(data.run.id, true)).catch(error);
    };
    $("bar").append(btn);
  }
  if (mounted) refreshCanvas();
  else
    content.innerHTML = '<iframe id="canvas-frame" title="编排流程图" src="./src/chat/canvas.html"></iframe>';
}
window.addEventListener("message", (e) => {
  if (!active?.canvas || e.origin !== location.origin || e.source !== $("canvas-frame")?.contentWindow)
    return;
  if (e.data?.kind === "agent-dirty") {
    active.dirty = e.data.dirty;
    for (const b of document.querySelectorAll('[data-do="execute"],#bar [data-level],#bar [data-settings]'))
      b.disabled = !!active.dirty;
    return;
  }
  if (e.data?.kind === "flow-selection") {
    // Keep the last inspected lane for toolbar navigation without resetting a live editor on poll.
    active.selectedLane = e.data.lane;
    return;
  }
  if (e.data?.kind === "flow-level") return openCanvas(e.data.level, e.data.lane);
  if (e.data?.kind === "save-flow") {
    const sendNote = (note) => e.source.postMessage({ kind: "flow-note", note }, location.origin);
    return transact(async () => {
      try {
        await api(
          data.path + "/workflow",
          { sequence: e.data.sequence, config: active.policies ? {...e.data.config,policies:active.policies} : e.data.config },
          false,
          false,
          "PUT",
        );
        sendNote("已保存，执行时生效");
      } catch (err) {
        sendNote(err.message);
      }
    });
  }
  if (e.data?.kind === "canvas-ready") refreshCanvas();
  if (e.data?.kind === "open-recovery") $("recovery-button")?.click();
  if (e.data?.kind === "change-view") openCanvas(e.data.view === "packages" ? "l2" : "l1");
  if (e.data?.kind === "dsl-updated") refresh(data.run.id);
});
async function checkCodexCapability() {
  const target = active;
  const id = data.run?.id;
  const host = $("codex-capability");
  if (!host || !id || data.execution) return;
  host.textContent = "正在检查 CLI 的可用性与工作包范围…";
  try {
    const result = await api(pathOf(id)+"/codex-workspace-capability", undefined, true);
    if (active !== target || data.run?.id !== id) return;
    data.codexCapability = result || {available:false,reason:"服务端尚未提供能力探针"};
    host.innerHTML = capabilityMessage(data.codexCapability);
    // Capability may arrive after the form renders. Keep operator's edits
    // while disabling unsupported opt-ins; explicit legacy is still selectable.
    for (const select of content.querySelectorAll('select[name="coding_worker"]')) {
      const unsupported = data.codexCapability.unsupported_lanes?.[select.dataset.node];
      const option = select.querySelector('option[value="codex_workspace"]');
      if (option && unsupported && select.value !== "codex_workspace") option.disabled = true;
      else if (option) option.disabled = false;
    }
  } catch(e) {
    if (active === target) host.innerHTML = capabilityMessage({available:false,reason:e.message});
  }
}

function openConfig(level) {
  app.classList.remove("flow-open");
  panelSerial++;
  active = { level };
  documentText = null;
  app.classList.remove("show-menu");
  app.classList.add("inspecting");
  $("inspector").hidden = false;
  $("bar").innerHTML = panelBar(null).replace("项目产物", "编排配置");
  content.innerHTML = configuration(data, level);
  content.scrollTop = 0;
  $("cfg-form").onsubmit = (e) => {
    e.preventDefault();
    const fields = [...e.target.querySelectorAll("[data-node][name]")];
    const nodes = configurationPatch(fields);
    const savedWorkers = fields.filter(f => ["coding_worker", "coding_worker_default"].includes(f.name)).map(f => [f, f.value]);
    transact(async () => {
      await api(data.path + "/orchestration-dsl", { nodes }, false, false, "PUT");
      for (const [field, value] of savedWorkers) field.dataset.saved = value;
      if ($("config-status")) $("config-status").textContent = "已保存，本版启动时生效。";
    });
  };
  if (!data.execution && data.plan) checkCodexCapability();
}
function projectAction(action) {
  const { run, execution, gitStatus, path } = data,
    existing = run?.workspace || execution?.blackboard?.workspace_root,
    gitCfg = gitStatus?.config || {},
    verifiedSha = execution?.report?.commit_sha || "",
    defaultPublishBranch = `${gitCfg.branch_prefix || "studio/release"}/${(run?.id || "run").toLowerCase()}-v${run?.version || 1}`;
  const dialog = document.createElement("dialog");
  const fields = {
    approveRequirements: [
      "人工审核需求分析文档",
      "请核对场景、范围与验收标准。" +
        (run?.stages?.requirements?.provisional ? "签署将接受暂定方案及风险。" : ""),
      '<label>审核人<input name="reviewer" required maxlength="80"></label><label>审核意见<textarea name="note" required maxlength="1200"></textarea></label>',
      "签署并进入产品设计",
    ],
    directory: [
      "本地工作目录",
      existing || "选择已有文件夹。Studio 会在其中新建以运行编号命名的独立子目录，绑定后锁定。",
      existing || execution
        ? ""
        : `<label>父目录<input name="path" value="${h(directory)}" placeholder="例如 E:\\Projects" required></label><button class="secondary" type="button" id="browse-dir">浏览本地文件夹</button>`,
      "使用此目录",
    ],
    iterate: [
      "新建版本迭代",
      "从当前已签署的 Git 提交创建独立版本。描述需要修改的行为和验收方式，Agent 将分析影响范围，生成增量 DAG。",
      `<label>变更需求<textarea name="change" required minlength="2" maxlength="2400" placeholder="例如，为预约成功提示补充会议室、日期和时段，保留现有冲突校验。"></textarea></label>`,
      "分析并生成计划",
    ],
    checkpoint: [
      "架构与编排检查点（仅迭代基线）",
      "核对 DAG、Git 差异与测试结果。签署绑定当前提交 " +
        (execution?.report?.commit_sha || "").slice(0, 10) +
        "，用于发起多期增量迭代。",
      `<label>审查人<input name="reviewer" required maxlength="80"></label><label>审查意见<textarea name="note" required maxlength="1200"></textarea></label>`,
      "确认签署",
    ],
    quickApprove: [
      "一键审批放行",
      "将签署检查点与最终正式放行合二为一（绑定当前提交 " +
        (execution?.report?.commit_sha || "").slice(0, 10) +
        " 与交付清单摘要）。如有多组件候选包，将复用或执行干净目录复建复验。",
      `<label>审批人<input name="reviewer" required maxlength="80"></label><label>审批说明<textarea name="note" required maxlength="1200" placeholder="例如：已核对测试与构建报告，准予放行"></textarea></label>`,
      "确认放行",
    ],
    gitRemote: [
      "绑定 Git 远端仓库",
      "为当前项目工作区配置无内嵌凭据的 HTTPS、SSH 或本地 bare 仓库地址，供验收后推送分支或创建 PR。",
      `<label>远端仓库地址<input name="remote" required maxlength="400" value="${h(gitCfg.remote || "")}" placeholder="https://github.com/org/repo.git 或 git@github.com:org/repo.git"></label>
      <label>目标基线分支<input name="base_branch" required maxlength="120" value="${h(gitCfg.base_branch || "main")}"></label>
      <label>发布分支前缀<input name="branch_prefix" required maxlength="120" value="${h(gitCfg.branch_prefix || "studio/release")}"></label>`,
      "保存绑定配置",
    ],
    gitPublish: [
      "推送已验证代码到 Git 远端",
      "目标远端：" + (gitCfg.remote || "未绑定") + " · 已验证提交：" + verifiedSha.slice(0, 10),
      `<label>推送分支名<input name="branch" maxlength="120" value="${h(defaultPublishBranch)}"></label>
      <label>可选版本标签（Tag）<input name="tag" maxlength="80" placeholder="例如 v${run?.version || 1}.0.0"></label>
      <label style="display:flex;align-items:center;gap:8px;flex-direction:row"><input type="checkbox" name="create_pr" style="width:auto"> 推送后在 GitHub 创建 Pull Request（目标 ${h(gitCfg.base_branch || "main")}）</label>
      <label>PR 标题（可选）<input name="pr_title" maxlength="120" placeholder="留空将使用项目名称与版本"></label>
      <label>发布说明（可选）<textarea name="note" maxlength="1200"></textarea></label>`,
      "推送并记录审计证据",
    ],
  };
  const [title, hint, inputs, confirm] = fields[action];
  dialog.innerHTML = `<form><h2>${title}</h2><p>${h(hint)}</p>${inputs}<p role="alert"></p><div class="actions"><button type="button" class="secondary" id="cancel-action">${inputs ? "取消" : "关闭"}</button>${inputs ? `<button class="primary">${confirm}</button>` : ""}</div></form>`;
  document.body.append(dialog);
  dialog.showModal();
  dialog.onclose = () => dialog.remove();
  $("cancel-action").onclick = () => dialog.close();
  if ($("browse-dir"))
    $("browse-dir").onclick = async (e) => {
      const button = e.currentTarget;
      button.disabled = true;
      try {
        const picked = await api("/studio/directory-picker", {});
        if (picked.path) dialog.querySelector("input").value = picked.path;
      } catch (e) {
        dialog.querySelector('[role="alert"]').textContent = e.message;
      } finally {
        button.disabled = false;
      }
    };
  dialog.querySelector("form").onsubmit = (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target));
    e.submitter.disabled = true;
    dialog.querySelector('[role="alert"]').textContent =
      action === "iterate" ? "正在分析变更范围…" : "正在保存…";
    transact(async () => {
      try {
        if (action === "approveRequirements") {
          if (!body.reviewer.trim() || !body.note.trim()) throw Error("请填写审核人及意见");
          await api(path + "/commands", {
            action: "confirm",
            note: body.reviewer + " · " + body.note,
            expected_sequence: run.sequence,
            acknowledge_provisional: !!run.stages.requirements.provisional,
          });
          dismiss();
        } else if (action === "iterate") {
          const next = await api(path + "/iterations", body);
          await navigate(next.id);
          await panel("delta");
        } else if (action === "checkpoint") {
          await api(path + "/checkpoint", { ...body, commit_sha: execution.report.commit_sha });
          showToast("检查点已签署", "success");
        } else if (action === "quickApprove") {
          await api(path + "/release/approve", { ...body, commit_sha: execution.report.commit_sha });
          showToast("已一键审批放行，可下载正式包", "success");
        } else if (action === "gitRemote") {
          await api(path + "/git-remote", body, false, false, "PUT", {
            "x-studio-intent": "bind-workspace-git",
          });
          showToast("项目 Git 远端已保存", "success");
        } else if (action === "gitPublish") {
          await api(
            path + "/git-publish",
            {
              commit_sha: verifiedSha,
              branch: body.branch?.trim() || null,
              tag: body.tag?.trim() || null,
              create_pr: e.target.elements.create_pr?.checked === true,
              pr_title: body.pr_title?.trim() || null,
              note: body.note || "",
            },
            false,
            false,
            "POST",
            { "x-studio-intent": "publish-workspace-git" },
          );
          showToast("已推送当前项目到 Git", "success");
        } else if (!run) directory = body.path.trim();
        else await api(path + "/workspace", body, false, false, "PUT");
        dialog.close();
      } catch (err) {
        e.submitter.disabled = false;
        dialog.querySelector('[role="alert"]').textContent = err.message;
      }
    });
  };
}
$("route").addEventListener("change", async (e) => {
  if (e.target.id === "switch-version" && !busy) {
    navigate(e.target.value);
    return;
  }
  if (e.target.id === "switch-template" && !busy && data.run) {
    const nextId = e.target.value;
    if (!nextId || nextId === data.run.project_template?.template_id) return;
    busy = true;
    error("");
    try {
      await api(
        pathOf(data.run.id) + "/template",
        { template_id: nextId, expected_sequence: data.run.sequence },
        false,
        false,
        "PUT",
      );
      await load(data.run.id);
    } catch (err) {
      error(err);
      $("route").innerHTML = routeBar(data, runs, projectTemplates);
    } finally {
      busy = false;
    }
  }
});
function decide() {
  const { run, review, execution } = data;
  if (review?.stale || !approvable(review?.current, execution.report)) return;
  const sha = execution.report.commit_sha;
  const dialog = document.createElement("dialog");
  dialog.innerHTML = `<form><h2>人工审查</h2><p>本次决定仅对提交 ${h(sha.slice(0, 10))} 生效。</p>
    <label>审查人<input name="reviewer" required maxlength="100"></label>
    <label>审查意见<textarea name="reason" required maxlength="2000"></textarea></label>
    <div class="actions"><button type="button" class="secondary">取消</button>
    <button class="secondary" value="request_changes">退回修改</button>
    <button class="primary" value="approve">批准放行</button></div></form>`;
  document.body.append(dialog);
  dialog.showModal();
  dialog.onclose = () => dialog.remove();
  dialog.querySelector('button[type="button"]').onclick = () => dialog.close();
  dialog.querySelector("form").onsubmit = (e) => {
    e.preventDefault();
    const payload = {
      ...Object.fromEntries(new FormData(e.target)),
      revision: run.plan_ref.revision,
      commit_sha: sha,
      decision: e.submitter.value,
    };
    dialog.close();
    transact(() => api(refOf(run.plan_ref) + "/review/decision", payload));
  };
}
function saveRules(run, path, rule_source, structured) {
  return api(path + "/project-rules", {
    expected_sequence: run.sequence, rule_source, structured,
    note: rule_source === "auto" ? "根据详细设计自动生成" : "人工上传项目规则",
  }, false, false, "PUT");
}

function pickRules() {
  const { run, path } = data;
  const picker = document.createElement("input");
  picker.type = "file";
  picker.accept = ".json,application/json";
  picker.onchange = () => {
    const file = picker.files[0];
    if (!file || data.run?.id !== run.id) return;
    transact(async () => {
      let document;
      try {
        document = JSON.parse(await file.text());
      } catch {
        throw Error("请上传有效的 UTF-8 JSON 文件");
      }
      await saveRules(run, path, "upload", document);
    });
  };
  picker.click();
}

const commands = {
  generateRules: () => saveRules(data.run, data.path, "auto"),
  downloadRules: () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(data.run.project_rules.structured, null, 2)],
      { type: "application/json" }));
    link.download = "project-rules.structured.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  },
  preview: async () => {
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    try {
      const { url } = await api(data.path + "/preview/start", {});
      if (new URL(url).hostname !== "127.0.0.1") throw Error("预览地址异常");
      if (tab) tab.location.replace(url);
      else location.assign(url);
    } catch (e) {
      tab?.close();
      throw e;
    }
  },
  pause: () => command("pause"),
  resume: () => command("resume"),
  start: () => {
    if (input.value.trim() && intent(data.run) === "revise_design")
      throw Error("有尚未发送的详细设计意见，请先发送或清空。");
    return command("start");
  },
  delegate: () => command("answer", { delegate_input: true }),
  include: () => command("replan", { note: pendingNotes(data.run) }),
  confirm: async () => {
    if (input.value.trim()) throw Error("有尚未发送的修改意见，请先发送或清空。");
    const next = await command("confirm", {
      acknowledge_provisional: !!data.run.stages[data.run.stage]?.provisional,
    });
    if (next.stage === "planning" && next.status === "ready")
      return api(data.path + "/commands", { action: "start", expected_sequence: next.sequence });
  },
  execute: () => {
    if (active?.dirty) throw Error("请先保存或放弃 Agent 编排草稿");
    const stop = data.execution?.budget_stop;
    const caps = data.execution?.execution_limits?.caps;
    let execution_limits;
    if (stop && caps && Object.hasOwn(caps, stop.reason) && stop.limit === caps[stop.reason]) {
      const labels = { calls:"运行总调用", task_calls:"单任务调用", generations:"每批生成", debug:"调试修复" };
      const value = prompt((labels[stop.reason] || stop.reason) + "已达上限 " + stop.limit +
        "。输入新的上限后继续，已用次数会保留。", String(Math.ceil(stop.limit * 1.5)));
      if (!value || !Number.isInteger(Number(value)) || Number(value) <= stop.limit)
        throw Error("未提高上限，执行仍暂停");
      execution_limits = { ...caps, [stop.reason]: Number(value) };
    }
    return api(data.path + "/orchestration-execute", { submit_review: false, flow_digest: active?.digest, execution_limits });
  },
  halt: () => api(data.path + "/orchestration-pause", {}),
  review: () => api(data.path + "/execution-review", {}),
  reopen: () => api(data.path + "/execution-review/reopen", {}),
  rebuildVerify: async () => {
    await api(data.path + "/release/rebuild-verify", {});
    showToast("干净目录复建复验通过", "success");
  },
};
app.addEventListener("click", (e) => {
  const el = e.target.closest("button,[data-do]");
  if (!el || el.disabled) return;
  const d = el.dataset,
    action = d.do;
  if (d.filter) {
    runFilter = d.filter;
    for (const b of document.querySelectorAll("#run-filters button")) {
      const activeBtn = b.dataset.filter === runFilter;
      b.classList.toggle("active", activeBtn);
      b.setAttribute("aria-selected", String(activeBtn));
    }
    projects();
    return;
  }
  if (d.reportTab) {
    const reportRoot = el.closest(".tests-report");
    if (reportRoot) {
      for (const b of reportRoot.querySelectorAll("[data-report-tab]")) {
        const isCurrent = b.dataset.reportTab === d.reportTab;
        b.classList.toggle("active", isCurrent);
        b.setAttribute("aria-selected", String(isCurrent));
      }
      for (const pane of reportRoot.querySelectorAll("[data-report-panel]")) {
        pane.hidden = pane.dataset.reportPanel !== d.reportTab;
      }
    }
    return;
  }
  if (action === "checkCodexCapability") return checkCodexCapability();
  if (action === "reviseQuestions" && !busy) {
    reviseQuestionStage = data.run.stage;
    sync();
    input.focus();
    return;
  }
  if (el.hasAttribute("data-answer-option")) {
    if (busy) return;
    const q = el.closest("[data-question]");
    const selecting = el.getAttribute("aria-pressed") !== "true";
    for (const b of q.querySelectorAll("[data-answer-option]")) b.setAttribute("aria-pressed",String(selecting && b === el));
    return;
  }
  if (el.hasAttribute("data-submit-answers")) {
    if (busy || data.run?.status !== "needs_input") return;
    const root = el.closest(".decision-questions");
    const answers = [...root.querySelectorAll("[data-question]")].map(readDecisionAnswer)
      .map(a=>({...a,free_text:a.free_text.trim()})).filter(a=>a.selected || a.free_text);
    if (!answers.length || answers.length>5) { error("请填写 1–5 个明确问题的回答。"); return; }
    const note = answers.map(a=>a.question_id+"："+[a.selected,a.free_text].filter(Boolean).join("；")).join("\n");
    return transact(async () => {
      await command("answer",{note,answers});
      reviseQuestionStage=null;
      input.value="";
    });
  }
  if (action === "openPolicy") {
    if (data.path) policyPanel(data.path, api, () => refresh(data.run.id, true)).catch(error);
    return;
  }
  if (action === "openRecovery") {
    recoveryPanel(data, api, () => refresh(data.run.id, true));
    return;
  }
  if (action === "focusHitlInput") {
    input.focus();
    input.scrollIntoView({ behavior: "smooth", block: "center" });
    return;
  }
  if (action === "acceptRecommendations") {
    const cards = [...document.querySelectorAll("[data-q-card]")];
    for (const card of cards) {
      const firstOpt = card.querySelector("button[data-q-index]");
      if (firstOpt) firstOpt.click();
    }
    showToast("已勾选全部推荐选项，可核对后发送", "info");
    return;
  }
  if (d.settings) return openConfig(d.settings);
  if (!busy && action === "changes") {
    input.placeholder = "输入退回原因，发送后重新讨论需求…";
    input.focus();
    return;
  }
  if (!busy && action === "approveRequirements")
    return input.value.trim() ? error("请先发送修改意见或清空输入。") : projectAction(action);
  if (d.level) return openCanvas(d.level, active?.selectedLane ?? active?.lane);
  if (d.step) {
    if (d.step === "execution") return openCanvas("l1");
    const file = {
      architecture: "architecture",
      detailed_design: data.run.design_preview ? "engineering_preview" : "detailed_design",
      planning: "tasks",
      confirmation: "tasks",
      checkpoint: "tests",
    }[d.step];
    if (findDocument(file)) return panel(file);
    return $("stage-" + d.step)?.scrollIntoView({ block: "start" });
  }
  if (!busy && ["directory", "iterate", "checkpoint", "quickApprove", "gitRemote", "gitPublish"].includes(action))
    return projectAction(action);
  if (action === "menu") {
    if (mobile()) {
      dismiss();
      app.classList.add("show-menu");
    } else if (app.classList.contains("inspecting") && matchMedia("(max-width:1250px)").matches) {
      dismiss();
      app.classList.remove("collapsed");
    } else app.classList.toggle("collapsed");
    return;
  }
  if (action === "dismiss") return dismiss();
  if (action === "wide") return app.classList.toggle("wide");
  if (action === "outputs") return !active && !$("inspector").hidden ? dismiss() : panel();
  if (action === "search") {
    $("search").hidden = !$("search").hidden;
    $("search").value = "";
    projects();
    $("search").focus();
    return;
  }
  if (action === "download" && active && documentText != null) {
    const diff = active.id === "diff" ? "\n\n" + data.execution.report.diff : "";
    return download(
      data.run.id + "-" + active.id + (["dag", "delta", "logical_design", "engineering_preview"].includes(active.id) || (active.id === "architecture" && data.run.design_flow === "v3") ? ".json" : ".md"),
      documentText + diff,
      "text/plain",
    );
  }
  if (action === "inspect") {
    const id = stageOf(data.run, data.execution);
    if (id === "confirmation") return panel("tasks");
    if (id === "architecture") return panel("architecture");
    if (id === "detailed_design" && data.run.design_preview) return panel("engineering_preview");
    if (id === "checkpoint") return panel("tests");
    return panel(id === "delivery" ? "diff" : data.docs.find((o) => o.stage === id)?.id);
  }
  if (d.file) return panel(d.file);
  if (d.task || action === "layout") {
    const diagram = content.querySelector(".diagram");
    const { scrollLeft, scrollTop } = diagram;
    const compact = diagram.classList.contains("compact");
    content.innerHTML = (active?.id === "delta" ? deltaView : graph)(
      active?.id === "delta" ? data : data.plan,
      d.task || diagram.querySelector(".selected").dataset.task,
      d.task ? compact : !compact,
    );
    if (d.task) content.querySelector(".diagram").scrollTo(scrollLeft, scrollTop);
    else content.querySelector(".selected").scrollIntoView({ block: "nearest", inline: "center" });
    return;
  }
  if (d.phase !== undefined) {
    const idx = Number(d.phase);
    const target = Object.keys(phasesFor(data.run)[idx].stages)
      .map((k) => $("stage-" + k))
      .find(Boolean);
    if (mobile()) dismiss();
    target?.scrollIntoView({ behavior: "smooth", block: "start" });
    const rw = rewindTargetForPhase(idx, data);
    if (rw && !busy && data.path) {
      const dlg = document.createElement("dialog");
      dlg.className = "rewind-dialog";
      dlg.innerHTML = `<h3>${h(rw.title)}</h3>
        <p>${h(rw.desc)}</p>
        <p class="rewind-note">当前版本 <b>V1.${data.run.version || 0}</b> 的记录和目录将完整保留，不会删除。</p>
        <div class="rewind-actions">
          <button type="button" class="secondary" data-rw="view">仅查看当前阶段</button>
          <button type="button" class="primary" data-rw="clone">克隆新版本并回退</button>
        </div>`;
      document.body.append(dlg);
      dlg.onclose = () => dlg.remove();
      dlg.querySelector('[data-rw="view"]').onclick = () => dlg.close();
      dlg.querySelector('[data-rw="clone"]').onclick = () => {
        if (busy) return;
        busy = true;
        sync();
        dlg.querySelector('[data-rw="clone"]').disabled = true;
        dlg.querySelector('[data-rw="view"]').disabled = true;
        showToast("正在克隆新版本并回退…", "info");
        api(data.path + "/rewind", { target: rw.target }, false, false, "POST")
          .then(async (created) => {
            if (!created?.id) throw new Error("未返回新版本 ID");
            dlg.close();
            busy = false;
            history.replaceState(null, "", `?run=${encodeURIComponent(created.id)}`);
            await refreshList();
            await refresh(created.id, true);
            showToast(`已克隆为 V1.${created.version || 1}，${rw.toast}`, "success");
          })
          .catch((err) => {
            dlg.close();
            error(err);
          })
          .finally(() => {
            busy = false;
            sync();
          });
      };
      dlg.showModal();
    }
    return;
  }
  if (busy) return;
  if (action === "new" || d.run) {
    if (d.run && d.run === data.run?.id) return dismiss();
    return navigate(d.run);
  }
  if (action === "upload") return $("upload").click();
  if (action === "decide") return decide();
  if (d.remove !== undefined) {
    attachments.splice(Number(d.remove), 1);
    files();
    return;
  }
  if (d.qIndex !== undefined) {
    const qi = d.qIndex;
    selectedAnswers.set(qi, d.answer);
    const card = el.closest("[data-q-card]");
    if (card) {
      for (const b of card.querySelectorAll("button[data-q-index]")) b.classList.toggle("opt-selected", b === el);
    }
    input.value = [...selectedAnswers.entries()]
      .sort((a, b) => Number(a[0]) - Number(b[0]))
      .map(([, val]) => val)
      .join("\n");
    input.focus();
    sync();
    return;
  }
  if (d.example !== undefined || d.answer) {
    input.value = d.answer
      ? [input.value, d.answer].filter(Boolean).join("\n")
      : examples[Number(d.example)][2];
    input.focus();
    sync();
    return;
  }
  if (action === "uploadRules") return pickRules();
  if (Object.hasOwn(commands, action)) {
    el.classList.add("is-loading");
    transact(async () => {
      try {
        await commands[action]();
        if (["execute", "reopen", "halt"].includes(action)) runningUntil = Date.now() + 15000;
        if (["confirm", "start", "include", "delegate"].includes(action)) dismiss();
      } finally {
        el.classList.remove("is-loading");
      }
    });
  }
});
$("upload").onchange = async (e) => {
  const selected = [...e.target.files];
  e.target.value = "";
  const id = serial;
  try {
    const next = attachments.slice();
    for (const f of selected) {
      const limit = location.port === "8015" ? 600000 : 60000;
      if (next.length >= 5 || f.size > limit*4) throw Error("附件数量或大小超限");
      const text = await f.text();
      if (!text.trim() || text.length > limit || text.includes("\0"))
        throw Error("请添加非空文本文件，最多 "+limit+" 字。");
      next.push({ name: f.name, text });
    }
    if (id === serial) {
      attachments = next;
      error(null);
      files();
    }
  } catch (e) {
    error(e);
  }
};
$("search").oninput = projects;
input.oninput = sync;
input.onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
$("composer").onsubmit = (e) => {
  e.preventDefault();
  transact(submit);
};
window.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const s = $("search");
    if (s) {
      s.hidden = false;
      s.focus();
      s.select();
    }
    return;
  }
  if (e.key === "Escape" && !document.querySelector("dialog")) dismiss();
});
function openUrl() {
  navigate(new URLSearchParams(location.search).get("run"), false);
}
window.onpopstate = openUrl;
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !busy && data.run) refresh(data.run.id);
});
openUrl();

api("/studio/definition", undefined, true).then((def) => {
  const hasCaps = def && typeof def.capabilities === "object" && def.capabilities !== null;
  gitDeliveryEnabled = hasCaps ? !!def.capabilities.git_delivery : location.port === "8015";
  const envLabel = $("env-label");
  if (envLabel && def && typeof def.sandbox_mode === "boolean") {
    envLabel.textContent = def.sandbox_mode ? "本地沙盒" : "正式工作区";
  }
  if (Array.isArray(def?.project_templates)) {
    projectTemplates = def.project_templates;
    const picker = $("template-picker");
    if (picker) {
      picker.innerHTML =
        `<option value="">自动路由 (Router)</option>` +
        projectTemplates
          .map((t) => `<option value="${h(t.id)}">${h(t.name)} · ${h(t.runtime_backend)}</option>`)
          .join("");
      picker.onchange = renderTemplatePreview;
      renderTemplatePreview();
    }
    if (data.run) $("route").innerHTML = routeBar(data, runs, projectTemplates);
  }
}).catch(() => {
  mountGitDeliveryLink(location.port === "8015");
});
