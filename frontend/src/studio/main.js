import { repairPending } from "../shared/review.js";
import { architectureMarkup, architectureTaskBoard, architectureFinalMarkup } from "./architecture.js";
import { bindDecisionAnswers, readDecisionAnswer } from "./content.js";
import { escapeHtml as h, download } from "../shared/dom.js";
import {
  proposalsMarkup,
  discussionMarkup,
  specMarkup,
  editorMarkup,
  collectSpec,
  questionMarkup,
  planningSpecMarkup,
} from "./content.js";

import { executionGraph, graphFeedback } from "./executionGraph.js";
import { mountExecutionWorkspace } from "./executionWorkspace.js";
import { roleName, taskDetail } from "./taskViews.js";
import { mountRoundtable, renderIntakeSeats, roomStages, pendingStageMessages } from "./roundtable.js";
import { documentCardMarkup, documentTabsMarkup } from "./markdown.js";
const $ = (id) => document.getElementById(id);
const roundtable = mountRoundtable($("roundtable"), {
  post: async (id, payload) => {
    if (replaying || id !== rid) throw new Error("请返回当前运行后发言。");
    await api("/studio/runs/" + encodeURIComponent(id) + "/messages", payload);
    if (id === rid) await loadRun(id);
  },
  decide: command,
  onError: notice,
  openDecision: () => { nodeDetailsOpen = true; selectedNode = "confirm"; render(); },
});
let nodeDetailsOpen = false;
let roomKey = null;
const executionWorkspace = mountExecutionWorkspace($("execution-workspace"));
const stageHeading = document.querySelector(".stage-content-panel > .panel-heading");
const stageHeadingActions = stageHeading.querySelector(".actions");
function compactExecutionHeading(compact) {
  stageHeading.hidden = compact;
  const follow = $("follow").closest("label");
  if (compact) {
    const toolbar = document.querySelector(".execution-toolbar");
    toolbar.insertBefore(follow, toolbar.querySelector(".execution-launch"));
  } else {
    stageHeadingActions.prepend(follow);
  }
}
let resourceDraft = null;
const resourceKey = () => viewed?.plan_ref ? `${viewed.id}:${viewed.plan_ref.plan_id}:${viewed.plan_ref.revision}:${viewed.execution?.execution_plan_id}` : null;
const resourceDirty = () => resourceDraft?.key === resourceKey() && resourceDraft.dirty;
const labels = {
  ready: "待启动",
  running: "运行中",
  pausing: "等待当前调用结束后暂停",
  paused: "已暂停",
  failed: "执行失败",
  awaiting_confirmation: "等待人工确认",
  needs_input: "需要你的决定",
  needs_resolution: "待处理明确冲突",
  complete: "执行计划已确认",
  confirming: "正在确认计划",
};
const nodeLabels = {
  collaborate: "角色方案",
  generate: "汇总方案",
  artifact: "产物版本",
  review: "独立审查",
  confirm: "人工确认与决策",
  spec_adapter: "整理设计规格",
  plan: "生成任务计划",
  validate: "契约与依赖校验",
  compile: "资源编排",
};
const eventLabels = {
  "run.created": "创建运行",
  "node.started": "节点开始",
  "node.completed": "节点完成",
  "node.failed": "节点失败",
  "collaboration.started": "协作开始",
  "artifact.created": "产物更新",
  "review.completed": "审查完成",
  "interaction.requested": "请求人工介入",
  "workflow.feedback": "反馈修订",
  "plan.created": "任务计划已生成",
  "run.failed": "运行失败",
  "run.paused": "已暂停",
  "run.interrupted": "服务重启",
  "command.start": "启动",
  "command.resume": "继续",
  "command.pause": "请求暂停",
  "command.confirm": "人工确认",
  "roundtable.human_message": "人工圆桌发言",
  "command.reassess": "重新检查推进条件",
  "command.step": "单步执行",
  "command.accept_risk": "人工接受风险",
  "plan.confirmed": "执行计划已确认",
  "compile.started": "重新计算执行批次",
  "compile.failed": "执行批次计算失败",
  "plan.recompiled": "资源配置与批次已更新",
};
let definition,
  liveRun,
  viewed,
  events = [],
  selectedStage,
  selectedNode = "collaborate",
  selectedTask,
  busy = false,
  replaying = false,
  timer,
  plan;
const provisionalAcknowledged = new Set();
const architectureRoom = { runId: null, epoch: null, topicId: undefined, step: undefined, drafts: new Map() };
let editing = false,
  editBase;
let rid = new URL(location.href).searchParams.get("run");
let feedbackVisible = false,
  follow = true;
const plans = new Map();
const planForView = () =>
  viewed?.plan_ref
    ? plans.get(viewed.plan_ref.plan_id + ":" + viewed.plan_ref.revision)
    : null;
let runDocuments = [],
  orchestrationDsl = null,
  realExecutionStatus = "",
  extrasKey = "",
  extrasRequest = 0;
const activeDocTabs = {
  design_spec: "requirements_spec",
  delivery: "completion_report",
};

async function syncRunExtras() {
  if (!viewed?.id) return;
  const key = `${viewed.id}:${viewed.sequence ?? 0}:${replaying}`;
  if (extrasKey === key) return;
  extrasKey = key;
  const reqId = ++extrasRequest;
  const qs = replaying && viewed.sequence ? `?sequence=${encodeURIComponent(viewed.sequence)}` : "";
  try {
    const [docsRes, dslRes] = await Promise.all([
      api(`/studio/runs/${encodeURIComponent(viewed.id)}/documents${qs}`).catch(() => null),
      api(`/studio/runs/${encodeURIComponent(viewed.id)}/orchestration-dsl${qs}`).catch(() => null),
    ]);
    if (reqId !== extrasRequest) return;
    if (docsRes?.documents) runDocuments = docsRes.documents;
    if (dslRes?.schema_version) orchestrationDsl = dslRes;
    if (viewed) render();
  } catch {
    // Keep existing view responsive if optional summary endpoints fail.
  }
}

async function syncRealExecutionStatus(id) {
  try {
    const res = await api(`/studio/runs/${encodeURIComponent(id)}/orchestration-execution`);
    if (rid !== id) return;
    const st = res?.state;
    const nextStatus = st?.status === "complete" && st?.report?.passed ? "complete" : (st?.status || "");
    if (nextStatus !== realExecutionStatus) {
      realExecutionStatus = nextStatus;
      if (viewed) render();
    }
  } catch {
    if (rid === id && realExecutionStatus !== "") {
      realExecutionStatus = "";
      if (viewed) render();
    }
  }
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const value = await response.json();
  if (!response.ok) {
    const error = new Error(
      typeof value.detail === "string"
        ? value.detail
        : JSON.stringify(value.detail ?? value),
    );
    error.status = response.status;
    throw error;
  }
  return value;
}
function notice(text = "") {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}
const pretty = (value) => JSON.stringify(value, null, 2);
const code = (value) =>
  `<pre>${h(typeof value === "string" ? value : pretty(value))}</pre>`;
const list = (items) =>
  items?.length
    ? `<ul>${items.map((x) => `<li>${h(x)}</li>`).join("")}</ul>`
    : "";

function readLab1Packet(source) {
  try {
    const packet = JSON.parse(source);
    if (packet?.handoff?.schema === "lab1-design-handoff@1" && typeof packet.draft?.product === "string") return packet;
  } catch {}
  return null;
}

function proposalMarkup(packet) {
  const doc = packet?.proposal_document;
  if (doc?.schema !== "lab1-proposal@1" || typeof doc.title !== "string" || !Array.isArray(doc.sections)) return "";
  return `<h3>${h(doc.title)}</h3>` + doc.sections
    .filter(section => typeof section?.title === "string" && Array.isArray(section.entries))
    .map(section => `<h4>${h(section.title)}</h4>${list(section.entries.filter(entry => typeof entry === "string"))}`).join("");
}

function showIntakeProposal({ selectSpec = false } = {}) {
  const packet = readLab1Packet($("source").value);
  const markup = proposalMarkup(packet);
  const preview = $("lab1-proposal");
  preview.hidden = !markup;
  preview.innerHTML = markup ? `<summary>查看交接 Proposal</summary>${markup}` : "";
  if (packet && selectSpec) $("input-mode").value = "spec";
}
const FLOW_GROUPS = [
  {
    id: "design_spec",
    label: "Design Spec",
    subtitle: "输入 · 需求 · 产品 · 架构 · 详设",
    stages: ["input", "requirements", "product", "architecture", "detailed_design"],
    checkpoint: { id: "cp_design_spec", label: "Design Spec 检查点" },
  },
  {
    id: "arch_orch",
    label: "任务编排与执行",
    subtitle: "规划 · 确认 · 调度",
    stages: ["planning", "confirmation", "execution"],
    checkpoint: { id: "cp_arch_orch", label: "架构与编排检查点" },
  },
  {
    id: "delivery_flow",
    label: "验证交付",
    subtitle: "代码审查与人工放行",
    stages: ["delivery"],
    checkpoint: { id: "cp_delivery", label: "验证交付检查点" },
  },
];
const expandedFlows = new Set(FLOW_GROUPS.map((g) => g.id));
const isCheckpointStage = (id) => typeof id === "string" && id.startsWith("cp_");
const groupForStage = (id) =>
  FLOW_GROUPS.find((g) => g.stages.includes(id) || g.checkpoint.id === id) ?? FLOW_GROUPS[0];
const visibleGroupStages = (group) =>
  group.stages.filter(
    (s) => s !== "detailed_design" || !viewed || viewed.coordinated || Boolean(viewed.detailed_design),
  );
function checkpointStorageKey(runId) {
  return `se-studio-checkpoints:${runId}`;
}
function loadCheckpoints(runId) {
  if (!runId) return {};
  try {
    return JSON.parse(localStorage.getItem(checkpointStorageKey(runId)) || "{}");
  } catch {
    return {};
  }
}
function saveCheckpoint(runId, cpId, record) {
  if (!runId) return {};
  const next = { ...loadCheckpoints(runId), [cpId]: record };
  try {
    localStorage.setItem(checkpointStorageKey(runId), JSON.stringify(next));
  } catch {}
  return next;
}

const stageLabel = (id) => {
  const cp = FLOW_GROUPS.find((g) => g.checkpoint.id === id)?.checkpoint;
  if (cp) return cp.label;
  if (id === "planning") return "任务图谱规划(DAG)";
  return definition?.stages.find((s) => s.id === id)?.label ?? id;
};
const stageInfo = () => viewed.stages[selectedStage] ?? {};
function nodeExecutions(node) {
  return viewed.executions.filter(
    (e) => e.stage_id === selectedStage && e.node_id === node,
  );
}
function nodeStatus(node) {
  if (node === "confirm")
    return stageInfo().confirmed ||
      (selectedStage === "confirmation" && viewed.status === "complete")
      ? "succeeded"
      : viewed.stage === selectedStage &&
          viewed.status === "awaiting_confirmation"
        ? "running"
        : "waiting";
  return nodeExecutions(node).at(-1)?.status ?? "waiting";
}
function stageStatus(stage) {
  if (stage === "input" && (!viewed.roundtable || viewed.input_brief)) return "done";
  if (viewed.stages[stage]?.confirmed) return "done";
  if (stage === "detailed_design" && viewed.detailed_design) return "done";
  if (stage === "planning" && viewed.plan_ref) return "done";
  if (stage === "confirmation" && viewed.status === "complete") return "done";
  if (stage === "execution" && viewed.status === "complete") {
    return realExecutionStatus === "complete" ? "done" : "active";
  }
  if (stage === "delivery" && viewed.status === "complete") {
    return realExecutionStatus === "complete" ? "done" : "waiting";
  }
  if (stage === viewed.stage)
    return [
      "needs_input",
      "needs_resolution",
      "failed",
      "awaiting_confirmation",
      "paused",
    ].includes(viewed.status)
      ? "blocked"
      : "active";
  return "waiting";
}
function checkpointStatus(cpId) {
  if (!viewed) return "waiting";
  const saved = loadCheckpoints(viewed.id)[cpId];
  if (saved?.status === "approved") return "done";
  if (saved?.status === "rejected") return "blocked";
  const group = groupForStage(cpId);
  const items = visibleGroupStages(group);
  const ready = items.every((s) => {
    const st = stageStatus(s);
    return st === "done" || (s === "execution" && st === "active");
  });
  return ready ? "active" : "waiting";
}
function groupStatus(group) {
  if (!viewed) return "waiting";
  const cpSt = checkpointStatus(group.checkpoint.id);
  const items = visibleGroupStages(group).map(stageStatus);
  if (items.includes("blocked") || cpSt === "blocked") return "blocked";
  if (cpSt === "done" && items.every((st) => st === "done" || st === "active")) return "done";
  if (items.some((st) => st === "active" || st === "done") || cpSt === "active") return "active";
  return "waiting";
}
function renderSidebarFlows(idle = false) {
  const activeGroup = !idle && selectedStage ? groupForStage(selectedStage) : null;
  const statusText = { done: "已完成", active: "进行中", blocked: "需介入", waiting: "待处理" };
  const checkIcon = '<svg viewBox="0 0 16 16" width="11" height="11" fill="none"><path d="m3 8 3 3 7-7" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>';

  $("stages").innerHTML = FLOW_GROUPS.map((group, gIdx) => {
    const gStatus = idle ? "waiting" : groupStatus(group);
    const steps = visibleGroupStages(group);
    const doneSteps = idle ? 0 : steps.filter((s) => stageStatus(s) === "done").length;
    const isCurrent = activeGroup?.id === group.id;
    return `
      <section class="flow-group" data-flow-group="${group.id}" data-status="${gStatus}" data-current="${isCurrent}">
        <button type="button" class="flow-group-header flow-card" data-flow-select="${group.id}" data-status="${gStatus}" ${isCurrent ? 'aria-current="step"' : ""} ${idle ? "disabled" : ""}>
          <span class="flow-group-index">${gStatus === "done" ? checkIcon : gIdx + 1}</span>
          <span class="flow-group-copy">
            <strong>${h(group.label)}</strong>
            <small>${h(group.subtitle)}</small>
          </span>
          <span class="flow-group-meta">
            <span class="flow-group-pill" data-status="${gStatus}">${statusText[gStatus]}</span>
            ${!idle ? `<small class="flow-group-count">${doneSteps}/${steps.length}</small>` : ""}
          </span>
        </button>
      </section>`;
  }).join("");
}
function renderFlowSubtabs() {
  const nav = $("flow-subtabs");
  if (!viewed || !selectedStage) {
    nav.hidden = true;
    return;
  }
  const isCp = isCheckpointStage(selectedStage);
  const group = groupForStage(selectedStage);
  const steps = visibleGroupStages(group);
  const cp = group.checkpoint;
  const statusText = { done: "已完成", active: "进行中", blocked: "需介入", waiting: "待处理" };
  const cpText = { done: "已通过", active: "待审查", blocked: "需修订", waiting: "待就绪" };
  const sep = '<span class="flow-subtab-arrow" aria-hidden="true">→</span>';
  const stepItems = steps.map((sId, idx) => {
    const st = stageStatus(sId);
    return `<button type="button" class="flow-subtab" data-stage="${sId}" data-status="${st}" aria-current="${sId === selectedStage ? "step" : "false"}"><span class="flow-subtab-dot" aria-hidden="true"></span>${idx + 1}. ${h(stageLabel(sId))}<small>${statusText[st]}</small></button>`;
  });
  const cpSt = checkpointStatus(cp.id);
  const cpItem = `<button type="button" class="flow-subtab is-checkpoint" data-stage="${cp.id}" data-status="${cpSt}" aria-current="${cp.id === selectedStage ? "step" : "false"}"><span class="flow-subtab-dot" aria-hidden="true"></span>⚑ ${h(cp.label)}<small>${cpText[cpSt]}</small></button>`;
  const hasRoom = !isCp && Boolean(viewed.roundtable) && roomStages.includes(selectedStage);
  const showRoom = hasRoom && !nodeDetailsOpen;
  const executionStage = ["execution", "delivery"].includes(selectedStage);
  const showInlineFlow = !executionStage && !showRoom && !isCp;
  const flowOpen = !$("flow-structure").hidden;
  const roomLabel = showRoom ? "查看节点详情" : selectedStage === "input" ? "返回输入简报" : "返回协作圆桌";
  const utils = [
    hasRoom ? `<button type="button" class="flow-subtab-util" data-inline-toggle-room>${h(roomLabel)}</button>` : "",
    showInlineFlow ? `<button type="button" class="flow-subtab-util" data-inline-toggle-flow aria-pressed="${flowOpen}">${flowOpen ? "收起执行结构" : "执行结构"}</button>` : "",
  ].filter(Boolean).join("");
  nav.hidden = false;
  nav.innerHTML =
    `<div class="flow-subtabs-steps">${[...stepItems, cpItem].join(sep)}</div>` +
    (utils ? `<div class="flow-subtabs-utils">${utils}</div>` : "");
}
function render() {
  if (!viewed) return;
  syncRunExtras();
  const isCp = isCheckpointStage(selectedStage);
  const isArchGroup = groupForStage(selectedStage).id === "arch_orch";
  const hasRoom = !isCp && Boolean(viewed.roundtable) && roomStages.includes(selectedStage);
  const key = viewed.id + ":" + selectedStage;
  if (roomKey !== key) nodeDetailsOpen = false;
  roomKey = key;
  const showRoom = hasRoom && !nodeDetailsOpen;
  stageHeading.parentElement.classList.toggle("show-roundtable", showRoom);
  stageHeading.parentElement.classList.add("is-arch-streamlined");
  $("toggle-room").hidden = !hasRoom;
  $("toggle-room").textContent = showRoom ? "查看节点详情" : selectedStage === "input" ? "返回输入简报" : "返回协作圆桌";
  document.body.dataset.runStatus = viewed.status;
  document.body.dataset.stage = selectedStage;
  $("workspace").hidden = false;
  $("toggle-events").disabled = false;
  $("intake").hidden = true;
  $("project-name").textContent =
    viewed.spec.product ||
    viewed.stages[viewed.stage]?.draft?.spec?.product ||
    "新项目工作流";
  $("run-caption").textContent =
    `${viewed.id} · ${viewed.input_mode === "spec" ? "已有规格" : "原始需求"} · ${replaying ? "历史状态" : "实时观察"}`;
  renderSidebarFlows(false);
  renderFlowSubtabs();
  $("run-status").textContent = labels[viewed.status] ?? viewed.status;
  $("run-failure").hidden = viewed.status !== "failed";
  $("run-failure").innerHTML =
    viewed.status === "failed"
      ? `<strong>执行故障：${h(nodeLabels[viewed.executions.filter((item) => item.status === "failed").at(-1)?.node_id] ?? "当前节点")}</strong><p>${h(viewed.error ?? "请查看运行事件中的失败原因")}</p><small>可重试失败节点；已完成结果会复用。这不是要求你补充需求。</small>`
      : "";
  const active = viewed.executions.filter((e) => e.status === "running").length;
  $("monitor").textContent =
    `${["requirements", "product", "architecture"].filter(s => viewed.stages[s]?.confirmed).length} / 3 阶段已确认 · ${active} 个活跃调用 · ${viewed.feedback.length} 次反馈`;
  const commands = [];
  if (!replaying) {
    if (["ready", "paused", "failed"].includes(viewed.status)) {
      commands.push('<button data-command="step">单步执行</button>');
    }
    if (["ready", "paused", "failed"].includes(viewed.status))
      commands.push(
        `<button class="primary" data-command="${viewed.status === "ready" ? "start" : "resume"}">${viewed.status === "ready" ? "启动" + stageLabel(viewed.stage) : viewed.status === "failed" ? "重试失败节点" : "继续运行"}</button>`,
      );
    if (viewed.status === "running")
      commands.push('<button data-command="pause">暂停运行</button>');
    if (viewed.status === "awaiting_confirmation")
      commands.push(
        viewed.roundtable && ["requirements", "product"].includes(viewed.stage)
          ? '<button class="primary" data-open-proposal>审阅阶段 Proposal</button>'
          : viewed.stage === "confirmation" && (selectedStage !== "confirmation" || selectedNode !== "confirm")
          ? '<button class="primary" data-open-final>核对并确认计划</button>'
          : `<button class="primary" data-command="confirm">确认${viewed.stage === "confirmation" ? "执行计划" : "本阶段产物"}</button>`,
      );
  }
  $("controls").innerHTML = commands.join("");
  $("controls")
    .querySelectorAll("button")
    .forEach(
      (b) =>
        (b.disabled =
          busy ||
          (b.dataset.command === "confirm" && viewed.stage === "confirmation" && (resourceDirty() || viewed.execution?.compiled === false)) ||
          (b.dataset.command === "confirm" &&
            viewed.stages[viewed.stage]?.provisional &&
            !provisionalAcknowledged.has(ackKey()))),
    );
  $("stage-title").textContent = stageLabel(selectedStage);
  document.querySelector(".runbar-context").textContent = groupForStage(selectedStage).label;
  $("stage-caption").textContent =
    ({
      input: "整理原始材料、已知约束和需求分析议题。",
      planning: "查看任务职责与开发范围。",
      confirmation: "设置执行资源，计算批次后确认计划。",
      execution: "查看工作包与任务关系，点选工作包可查看 Subtasks 与实时进度。",
      delivery: "检查开发产物，完成代码审查与人工审核。",
      cp_design_spec: "人工审查 Design Spec 流程（用户输入、需求分析、产品设计、详细设计）全部产出。",
      cp_arch_orch: "人工审查架构与编排执行流程（系统架构、任务规划、计划确认、编排执行）全部产出。",
      cp_delivery: "人工审查验证交付流程（AI_Review 与人工 Review 放行状态）并最终签字。",
    })[selectedStage]
      ?? `按职责出案与讨论${stageInfo().round ? " · 第 " + stageInfo().round + " 轮审查" : ""}`;
  const limit = viewed.stage_budgets?.[selectedStage] ?? stageInfo().budget;
  if (limit)
    $("stage-caption").textContent +=
      ` · 人工答疑 ${limit.used}/${limit.limit} 轮`;
  const cross = viewed.feedback.filter((f) => f.scope === "cross_stage").at(-1);
  $("feedback").hidden =
    !cross ||
    (!feedbackVisible && viewed.stages[cross.target_stage]?.confirmed);
  if (cross)
    $("feedback").textContent =
      `跨阶段修订：${stageLabel(cross.source_stage)} 返回 ${stageLabel(cross.target_stage)}。${cross.reason}`;
  renderGlobalFeedback();
  const needsDecision =
    selectedStage !== "input" && selectedStage === viewed.stage &&
    (["needs_input", "needs_resolution"].includes(viewed.status) ||
      stageInfo().provisional);
  $("stage-alert").hidden = !needsDecision || selectedNode === "confirm";
  $("stage-alert").innerHTML = needsDecision
    ? stageInfo().provisional
      ? "<span>AI 已形成暂定方案，请核对选择与影响后最终确认。</span><button data-open-confirm>核对 AI 暂定事项</button>"
      : "<span>本阶段需要你的决定。可选择 AI 建议，也可自由补充。</span><button data-open-confirm>处理待确认问题</button>"
    : "";
  roundtable.update(showRoom ? { run: viewed, stage: selectedStage, definition, replaying, busy, statusLabel: labels[viewed.status] ?? viewed.status, documents: runDocuments } : null);
  if (!showRoom) {
    renderSteps();
    renderGraph();
    renderDetail();
    renderStageActions();
  }
  renderDag();
  const executionStage = ["execution", "delivery"].includes(selectedStage);
  const currentPlan = planForView();
  const confirmed = viewed.status === "complete";
  executionWorkspace.update(executionStage && currentPlan && viewed.execution ? {
    plan: {...currentPlan.plan, ...viewed.plan_ref},
    execution: viewed.execution,
    validation: viewed.validation,
    stage: selectedStage,
    readonly: replaying,
    confirmed,
    runId: viewed.id,
    documents: runDocuments,
    dsl: orchestrationDsl,
    activeDocTab: activeDocTabs.delivery,
    onDslUpdated: (nextDsl) => {
      orchestrationDsl = nextDsl;
      render();
    },
  } : null);
  compactExecutionHeading(selectedStage === "execution" && Boolean(currentPlan && viewed.execution));
  $("details").hidden = executionStage && Boolean(currentPlan && viewed.execution);
  document.querySelector(".document-heading").hidden = (executionStage && Boolean(currentPlan && viewed.execution)) || isCp;
  $("toggle-flow").hidden = executionStage || showRoom || isCp;
  if (executionStage || isCp) $("flow-structure").hidden = true;
  if (isCp) $("stage-steps").innerHTML = "";
  renderFlowSubtabs();
  renderEvents();
}
function renderGlobalFeedback() {
  const cross = viewed.feedback.filter((f) => f.scope === "cross_stage");
  const active = cross.filter(
    (f) =>
      !viewed.stages[f.target_stage]?.confirmed && viewed.status !== "complete",
  );
  const shown = feedbackVisible ? cross : active.slice(-1);
  $("global-feedback").hidden = !shown.length;
  if (!shown.length) return;
  const nodeLabel = (stage, node) =>
    definition.subworkflows[stage]?.nodes.find((item) => item.id === node)
      ?.label;
  $("global-feedback").innerHTML = shown
    .map((item) => {
      const sourceNode = nodeLabel(item.source_stage, item.source_node);
      const targetNode = nodeLabel(item.target_stage, item.target_node);
      return `<span>${h(stageLabel(item.source_stage))}${sourceNode ? " / " + h(sourceNode) : ""} 返回 ${h(stageLabel(item.target_stage))}${targetNode ? " / " + h(targetNode) : ""}<small>${h(item.reason ?? "")}</small></span>`;
    })
    .join("");
}
function preferredNode(stage) {
  if (stage === "confirmation")
    return viewed?.execution ? "compile" : "validate";
  if (stage === "detailed_design") return "write_design";
  if (stage === "architecture") {
    const info = viewed?.stages?.architecture ?? {};
    const hasPending = viewed?.stage === "architecture" && (["needs_input", "needs_resolution"].includes(viewed?.status) || info.provisional);
    if (hasPending) return "discussion";
    return info.draft ? "generate" : "discussion";
  }
  if (stage === "planning") return viewed?.plan_ref ? "plan" : "spec_adapter";
  return viewed?.stages[stage]?.draft ? "generate" : "collaborate";
}
const architectureSteps = {
  architecture: {
    generate: "架构定稿",
    discussion: "圆桌讨论过程",
    confirm: "待决事项",
  },
  planning: { spec_adapter: "整理设计规格", plan: "生成任务计划" },
  confirmation: { validate: "校验计划", compile: "资源配置与排程", confirm: "确认执行计划" },
};
const stepStates = {
  waiting: { label: "待处理", icon: "·" },
  running: { label: "进行中", icon: "…" },
  succeeded: { label: "已完成", icon: "✓" },
  failed: { label: "失败", icon: "!" },
  blocked: { label: "需处理", icon: "!" },
  approval: { label: "待确认", icon: "○" },
};

function architectureStepStatus(node, status) {
  const info = stageInfo();
  if (node === "confirm" && viewed.stage === selectedStage && status !== "succeeded") {
    if (viewed.status === "awaiting_confirmation") return "approval";
    if (["needs_input", "needs_resolution"].includes(viewed.status)) return "blocked";
  }
  if (node === "review" && info.review?.passed === false) return "blocked";
  if (node === "compile" && viewed.execution?.compiled === false) return "blocked";
  if (node === "validate" && viewed.validation?.errors?.length) return "blocked";
  if (node === "discussion" && status === "waiting" && viewed.stage === selectedStage &&
      viewed.status === "running" && nodeExecutions("collaborate").some(
        call => call.status === "succeeded" && call.output?.replies?.length,
      )) return "running";
  return status;
}

function renderSteps() {
  const flow = definition.subworkflows[selectedStage];
  const labels = {
    collaborate: "角色方案",
    generate: "汇总方案",
    review: "审查结果",
    confirm: "人工确认与决策",
  };
  let nodes = (flow?.nodes ?? []).filter(node => selectedStage !== "architecture" || node.id !== "review");
  if (selectedStage === "architecture") {
    const info = stageInfo();
    const hasPending = viewed.stage === "architecture" &&
      (["needs_input", "needs_resolution"].includes(viewed.status) || info.provisional || Boolean(info.questions?.length));
    nodes = [{ id: "generate", label: "架构定稿" }, { id: "discussion", label: "圆桌讨论过程" }];
    if (hasPending) nodes.push({ id: "confirm", label: "待决事项" });
    if (!nodes.some(n => n.id === selectedNode)) selectedNode = preferredNode("architecture");
  } else if (["requirements", "product"].includes(selectedStage)) {
    nodes.splice(1, 0, { id: "discussion", label: "讨论与决策" });
  }
  const steps = $("stage-steps");
  const cards = architectureSteps[selectedStage];
  steps.classList.toggle("architecture-steps", Boolean(cards || nodes.length > 1));
  steps.innerHTML = nodes.map(node => {
    const status = node.id === "discussion"
      ? (stageInfo().draft?.decisions?.length ? "succeeded" : "waiting")
      : nodeStatus(node.id);
    const selected = selectedNode === node.id;
    const label = cards?.[node.id] ?? labels[node.id] ?? nodeLabels[node.id] ?? node.label;
    if (!cards) {
      return `<button type="button" class="step-tab" data-node="${node.id}" data-status="${status}" aria-pressed="${selected}" aria-current="${selected ? "step" : "false"}"><span class="step-status" aria-hidden="true"></span>${h(label)}</button>`;
    }
    const cardStatus = architectureStepStatus(node.id, status);
    const state = stepStates[cardStatus] ?? stepStates.waiting;
    return `<button type="button" class="step-tab" data-node="${node.id}" data-status="${cardStatus}" aria-pressed="${selected}" aria-current="${selected ? "step" : "false"}">
      <span class="step-icon" aria-hidden="true">${state.icon}</span>
      <span class="step-copy"><strong>${h(label)}</strong><small>${state.label}</small></span>
    </button>`;
  }).join("");
}
function renderGraph() {
  if ($("flow-structure").hidden) {
    $("canvas").innerHTML = "";
    return;
  }
  const flow = definition.subworkflows[selectedStage];
  if (!flow) {
    $("canvas").innerHTML =
      `<div class="empty"><strong>${selectedStage === "input" ? "输入已保存" : "后续执行入口保留"}</strong><p>${selectedStage === "input" ? "查看本页保存的原始输入。" : "本轮不自动执行代码开发与交付。"}</p></div>`;
    return;
  }
  const width = Math.max(240, $("canvas").clientWidth - 24);
  const feedback = graphFeedback(viewed, selectedStage, feedbackVisible);
  $("canvas").innerHTML = executionGraph(
    flow,
    feedback,
    width,
    nodeStatus,
    selectedTask ? null : selectedNode,
  );
}
function renderCheckpoint(cpId) {
  const group = groupForStage(cpId);
  const steps = visibleGroupStages(group);
  const statusText = { done: "已完成", active: "进行中", blocked: "需介入", waiting: "待处理" };
  const cpStatus = checkpointStatus(cpId);
  const cpLabel = { done: "已批准通过", active: "待人工审查", blocked: "已退回修订", waiting: "前置步骤未完成" }[cpStatus];
  const saved = loadCheckpoints(viewed.id)[cpId];
  const currentPlan = planForView();
  const reqArt = viewed.artifacts.findLast((a) => a.stage_id === "requirements" && !a.superseded);
  const prodArt = viewed.artifacts.findLast((a) => a.stage_id === "product" && !a.superseded);
  const archArt = viewed.artifacts.findLast((a) => a.stage_id === "architecture" && !a.superseded);

  let summaryCards = "";
  const designDocs = runDocuments.filter((d) => d.group === "design_spec");
  const deliveryDocs = runDocuments.filter((d) => d.group === "delivery");
  if (cpId === "cp_design_spec") {
    const reqCount = (viewed.spec?.requirements ?? reqArt?.spec?.requirements ?? []).length;
    const reqKwList = reqArt?.requirement_keywords ?? viewed.stages?.requirements?.draft?.requirement_keywords ?? [];
    const kwList = prodArt?.product_keywords ?? viewed.stages?.product?.draft?.product_keywords ?? [];
    const entitiesCount = viewed.detailed_design?.entities?.length ?? 0;
    const ifaceCount = viewed.detailed_design?.interfaces?.length ?? 0;
    summaryCards = `
      <div class="checkpoint-grid">
        <div class="checkpoint-stat-card"><span>输入简报</span><strong>${viewed.input_brief ? "已收敛" : "待生成"}</strong><p>${h(viewed.input_brief?.summary || viewed.source.slice(0, 120))}</p></div>
        <div class="checkpoint-stat-card"><span>《需求规格说明书》</span><strong>${reqCount} 项需求 · ${reqKwList.length} 关键词</strong><p>${h(reqArt?.summary || "等待需求分析收敛")}</p></div>
        <div class="checkpoint-stat-card"><span>《概要设计说明书》</span><strong>${kwList.length} 个产品方案关键词</strong><p>${h(prodArt?.summary || "等待产品方案收敛")}</p></div>
        <div class="checkpoint-stat-card"><span>《详细设计说明书》</span><strong>${viewed.detailed_design ? `${entitiesCount} 表 · ${ifaceCount} 接口` : "未生成"}</strong><p>${h(viewed.detailed_design?.summary || "总体架构确认后生成")}</p></div>
      </div>
      ${reqKwList.length ? `<div class="checkpoint-section"><h4>需求分析关键词</h4><div class="rt-keyword-list">${reqKwList.map((k) => `<span class="rt-keyword-chip">${h(k)}</span>`).join("")}</div></div>` : ""}
      ${kwList.length ? `<div class="checkpoint-section"><h4>概要设计方案关键词</h4><div class="rt-keyword-list">${kwList.map((k) => `<span class="rt-keyword-chip">${h(k)}</span>`).join("")}</div></div>` : ""}
      ${designDocs.length ? documentTabsMarkup(designDocs, { runId: viewed.id, activeDocId: activeDocTabs.design_spec, groupKey: "design_spec", heading: "设计文档集中审阅（Markdown）", subtitle: "需求、产品、总体架构与详细设计文档，支持在线预览与下载 .md" }) : ""}`;
  } else if (cpId === "cp_arch_orch") {
    const tasksCount = currentPlan?.plan?.tasks?.length ?? viewed.execution?.nodes?.length ?? 0;
    const batchesCount = viewed.execution?.batches?.length ?? 0;
    const edgesCount = viewed.execution?.edges?.length ?? 0;
    const lanesCount = orchestrationDsl?.swimlanes?.length ?? currentPlan?.plan?.workstreams?.length ?? 0;
    const bpCount = orchestrationDsl?.blueprint?.nodes?.length ?? 5;
    const hitlCount = orchestrationDsl?.blackboard?.hitl_constraint_count ?? 0;
    summaryCards = `
      <div class="checkpoint-grid">
        <div class="checkpoint-stat-card"><span>系统架构与 L1 蓝图</span><strong>${bpCount} 类拓扑原语</strong><p>${h(archArt?.summary || "静态拓扑 + 动态扇出混合状态机")}</p></div>
        <div class="checkpoint-stat-card"><span>L2 动态扇出泳道</span><strong>${lanesCount} 个沙箱泳道 · ${tasksCount} 子任务</strong><p>${viewed.plan_ref ? `计划编号 ${h(viewed.plan_ref.plan_id)} · r${h(viewed.plan_ref.revision)}` : "尚未生成任务计划"}</p></div>
        <div class="checkpoint-stat-card"><span>资源编排与黑板约束</span><strong>${batchesCount} 批 · ${edgesCount} 依赖 · ${hitlCount} HITL 约束</strong><p>${viewed.status === "complete" ? "执行计划与 Worktree 沙箱已就绪" : "等待计划确认"}</p></div>
      </div>`;
  } else {
    summaryCards = `
      <div class="checkpoint-grid">
        <div class="checkpoint-stat-card"><span>验证交付门禁</span><strong>${viewed.status === "complete" ? "可开展代码审查与人工放行" : "等待上游计划确认"}</strong><p>请在下方集中审阅《项目完成情况说明书》《需求评审文档》《基础实验评审表》及审查中心结论。</p></div>
      </div>
      ${deliveryDocs.length ? documentTabsMarkup(deliveryDocs, { runId: viewed.id, activeDocId: activeDocTabs.delivery, groupKey: "delivery", heading: "验证交付说明书集中审阅（Markdown）", subtitle: "涵盖《项目完成情况说明书》《需求评审文档》《基础实验评审表》，支持预览、源码切换与下载 .md" }) : ""}`;
  }

  const stepLinksHtml = steps.map((sId, idx) => {
    const st = stageStatus(sId);
    return `<button type="button" class="checkpoint-step-link" data-jump-stage="${sId}" data-status="${st}">
      <span>${idx + 1}. ${h(stageLabel(sId))}</span>
      <small>${statusText[st]} · 查看详情 →</small>
    </button>`;
  }).join("");

  const backendConfirmHint = !replaying && viewed.status === "awaiting_confirmation" && steps.includes(viewed.stage)
    ? `<p class="checkpoint-sync-hint">当前工作流正好停在「${h(stageLabel(viewed.stage))}」等待确认；批准本检查点时可前往对应阶段或直接提交确认。</p>`
    : "";

  const approveDisabled = cpStatus === "waiting" ? "disabled" : "";
  const waitingTip = cpStatus === "waiting" ? '<p class="checkpoint-wait-hint">前置步骤尚未全部就绪，暂不可批准通过检查点。</p>' : "";

  $("detail-title").textContent = group.checkpoint.label;
  $("details").innerHTML = `
    <div class="checkpoint-view">
      <div class="checkpoint-banner" data-status="${cpStatus}">
        <div>
          <span class="checkpoint-kicker">人工检查点 · ${h(group.label)}</span>
          <h3>${h(group.checkpoint.label)}</h3>
          <p>核查本流程全部产出是否完整、边界是否清晰，并作出放行或退回结论。</p>
        </div>
        <span class="subtask-badge" data-status="${cpStatus}">${h(cpLabel)}</span>
      </div>
      <div class="checkpoint-section">
        <h4>本流程产出总览</h4>
        ${summaryCards}
      </div>
      ${saved ? `<div class="checkpoint-saved" data-status="${saved.status === "approved" ? "done" : "blocked"}">
        <strong>最近一次人工检查点结论：${saved.status === "approved" ? "批准通过" : "退回修订"}</strong>
        <p>审查人：${h(saved.reviewer)} · 时间：${h(saved.at?.slice(0, 19).replace("T", " ") || "")}</p>
        <p>意见：${h(saved.note)}</p>
      </div>` : ""}
      ${!replaying ? `<form id="checkpoint-form" class="checkpoint-form" data-checkpoint-id="${cpId}">
        <h4>提交人工检查点审查</h4>
        ${backendConfirmHint}${waitingTip}
        <div class="checkpoint-form-row">
          <label>审查人<input name="reviewer" maxlength="80" value="${h(saved?.reviewer || "项目负责人")}" required /></label>
          <label>审查意见<textarea name="note" rows="2" maxlength="2000" required placeholder="记录对本流程产出的核查结论、发现的风险或修改要求…">${h(saved?.note || "")}</textarea></label>
        </div>
        <div class="checkpoint-form-actions">
          <button type="submit" class="primary" value="approved" ${approveDisabled}>批准通过检查点</button>
          <button type="submit" value="rejected">退回修订</button>
        </div>
      </form>` : ""}
    </div>`;
}
function renderDetail() {
  if (architectureRoom.runId !== viewed.id) {
    Object.assign(architectureRoom, { runId: viewed.id, topicId: undefined, step: undefined });
    architectureRoom.drafts.clear();
  }
  document.querySelector(".stage-document").classList.toggle("is-spec-reading", selectedStage === "planning" && selectedNode === "spec_adapter");
  if (isCheckpointStage(selectedStage)) {
    $("detail-state").textContent = replaying ? "历史只读" : "人类检查点";
    renderCheckpoint(selectedStage);
    return;
  }
  $("detail-title").textContent = selectedTask && selectedStage !== "planning"
    ? "任务详情"
    : (nodeLabels[selectedNode] ?? "节点详情");
  $("detail-state").textContent = replaying ? "历史只读" : "";
  if (selectedTask && selectedStage !== "planning") {
    const task = planForView()?.plan?.tasks.find((t) => t.id === selectedTask);
    $("details").innerHTML = task
      ? `<h3>${h(task.title)}</h3><p>${h(task.id)} · ${h(task.role)}</p><p>${h(task.description)}</p><h3>验收条件</h3>${list(Array.isArray(task.acceptance) ? task.acceptance : [task.acceptance])}<h3>依赖与交接</h3>${code(task.depends_on)}<h3>输入与产物</h3>${code({ inputs: task.inputs, outputs: task.outputs })}`
      : code(selectedTask);
    return;
  }
  if (selectedStage === "architecture" && selectedNode === "discussion") {
    $("detail-title").textContent = "圆桌讨论过程";
    const epoch = viewed.stages.architecture?.epoch;
    if (!replaying && architectureRoom.epoch !== epoch) {
      architectureRoom.epoch = epoch;
      architectureRoom.step = undefined;
      architectureRoom.drafts.clear();
    }
    const architecture = viewed.stages.architecture;
    const budget = viewed.stage_budgets?.architecture;
    const writable = !replaying && viewed.stage === "architecture" && viewed.status === "needs_input" &&
      !architecture?.confirmed && (!budget || budget.used < budget.limit);
    const details = $("details");
    const markup = architectureMarkup(viewed, { ...architectureRoom, writable, busy,
      drafts: replaying ? new Map() : architectureRoom.drafts });
    if (!details.querySelector(".arch-roundtable") || details.architectureMarkup !== markup) {
      details.innerHTML = markup;
      details.architectureMarkup = markup;
    }
    return;
  }
  if (selectedStage === "detailed_design") {
    const doc = viewed.detailed_design;
    const url = "/studio/runs/" + encodeURIComponent(viewed.id) + "/detailed-design";
    const mdDoc = runDocuments.find((d) => d.id === "detailed_design");
    $("detail-title").textContent = doc?.title || "详细设计说明书";
    if (!doc) {
      $("details").innerHTML = "<p>总体架构确认后自动生成详细设计，独立评审通过后可进行任务规划。</p>";
      return;
    }
    if (doc.design_version === 3) {
      const pages = runDocuments.filter(d => d.stage_id === "detailed_design" && d.group === "design_spec");
      $("details").innerHTML = documentTabsMarkup(pages, {
        runId: viewed.id, activeDocId: activeDocTabs.detailed_design, groupKey: "detailed_design",
      });
      return;
    }
    const actionLinks = !replaying ? `<p class="design-doc-links"><a href="${url}" target="_blank" rel="noopener">打开 HTML 全文</a> · <a href="${url}?download=true" download>下载 HTML</a></p>` : "";
    if (mdDoc) {
      $("details").innerHTML = `${actionLinks}${documentCardMarkup(mdDoc, { runId: viewed.id })}`;
      return;
    }
    if (doc.introduction) {
      const intro = doc.introduction;
      const overview = doc.overview || {};
      const termsHtml = (intro.terms || []).length
        ? `<li><strong>术语定义</strong>：<ul>${intro.terms.map(t => `<li><code>${h(t.term)}</code>：${h(t.definition)}</li>`).join("")}</ul></li>`
        : "";
      const depsHtml = (overview.dependencies || []).length
        ? `<li><strong>上下游依赖</strong>：<ul>${overview.dependencies.map(d => `<li>${h(d)}</li>`).join("")}</ul></li>`
        : "";
      const entitiesHtml = (doc.entities || []).map((entity, idx) => `
        <div class="design-doc-block">
          <h4>3.${idx + 1} ${h(entity.name)}</h4>
          ${entity.description ? `<p>${h(entity.description)}</p>` : ""}
          <table class="design-doc-table">
            <thead><tr><th>字段名</th><th>类型</th><th>必填</th><th>说明</th></tr></thead>
            <tbody>
              ${(entity.fields || []).map(f => `
                <tr>
                  <td><code>${h(f.name)}</code></td>
                  <td><code>${h(f.type)}</code></td>
                  <td>${f.required !== false ? "是" : "否"}</td>
                  <td>${h(f.description)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`).join("");
      const interfacesHtml = (doc.interfaces || []).map(iface => `
        <div class="design-doc-block">
          <h4>${h(iface.name)}</h4>
          <ul>
            <li><strong>接口名称 / 路径</strong>：<code>${h(iface.path)}</code></li>
            ${(iface.input_params || []).length ? `<li><strong>输入参数</strong>：<ul>${iface.input_params.map(p => `<li>${h(p)}</li>`).join("")}</ul></li>` : ""}
            <li><strong>输出结果</strong>：${h(iface.output_result)}</li>
            ${(iface.error_codes || []).length ? `<li><strong>异常错误码</strong>：<ul>${iface.error_codes.map(e => `<li>${h(e)}</li>`).join("")}</ul></li>` : ""}
          </ul>
        </div>`).join("");
      const flowsHtml = (doc.flows || []).map(flow => `
        <div class="design-doc-block">
          <h4>${h(flow.name)}</h4>
          <ol>${(flow.steps || []).map(s => `<li>${h(s)}</li>`).join("")}</ol>
          ${(flow.exception_branches || []).length ? `<p><strong>异常分支</strong>：</p><ul>${flow.exception_branches.map(b => `<li>${h(b)}</li>`).join("")}</ul>` : ""}
        </div>`).join("");
      $("details").innerHTML = `
        <p>${h(doc.summary)}</p>
        ${actionLinks}
        <section class="design-doc-block">
          <h3>1. 引言</h3>
          <ul>
            <li><strong>编写目的</strong>：${h(intro.purpose)}</li>
            ${termsHtml}
          </ul>
        </section>
        <section class="design-doc-block">
          <h3>2. 模块概述</h3>
          <ul>
            <li><strong>职责范围</strong>：${h(overview.scope || "")}</li>
            ${depsHtml}
          </ul>
        </section>
        <section class="design-doc-block">
          <h3>3. 数据结构设计</h3>
          ${entitiesHtml}
        </section>
        <section class="design-doc-block">
          <h3>4. 接口设计</h3>
          ${interfacesHtml}
        </section>
        <section class="design-doc-block">
          <h3>5. 处理流程与核心逻辑</h3>
          ${flowsHtml}
        </section>`;
      return;
    }
    $("details").innerHTML = `<p>${h(doc.summary)}</p>${actionLinks}
      ${[["modules","模块职责"],["interfaces","接口设计"],["data","数据设计"],["flows","关键流程与异常处理"],["verification","验收与验证"]].map(([key,label]) =>
        `<h3>${label}</h3>${doc[key].map(ch => `<h4>${h(ch.title)}</h4>${ch.paragraphs.map(p => `<p>${h(p)}</p>`).join("")}`).join("")}`).join("")}`;
    return;
  }
  if (selectedStage === "input") {
    const proposal = proposalMarkup(readLab1Packet(viewed.source));
    $("details").innerHTML = proposal
      ? `${proposal}<details><summary>原始交接包</summary>${code(viewed.source)}</details>`
      : `<h3>原始输入</h3>${code(viewed.source)}`;
    return;
  }
  if (["execution", "delivery"].includes(selectedStage)) {
    $("detail-title").textContent = selectedStage === "execution" ? "编排执行" : "验证交付";
    $("details").innerHTML = `<div class="empty-guide-card"><strong>${selectedStage === "execution" ? "等待进入编排执行" : "等待进入验证交付"}</strong><p>请先完成上游系统架构、任务图谱规划与计划确认，随后在此处展开 React Flow L1 蓝图与 L2 并行泳道。</p></div>`;
    return;
  }
  if (selectedStage === "confirmation") {
    renderResources();
    return;
  }
  const info = stageInfo();
  const executions = nodeExecutions(selectedNode);
  const latest = executions.at(-1);
  let content = "";
  if (editing && editBase) {
    $("details").innerHTML = editorMarkup(editBase, selectedStage);
    return;
  }
  if (selectedStage === "architecture" && selectedNode === "collaborate") {
    $("detail-title").textContent = "架构任务板";
    content = architectureTaskBoard(viewed);
  } else if (selectedStage === "architecture" && selectedNode === "generate") {
    $("detail-title").textContent = "架构定稿";
    content = architectureFinalMarkup(viewed);
  } else if (selectedNode === "collaborate") {
    content = proposalsMarkup(executions);
  } else if (selectedNode === "discussion") {
    content = discussionMarkup(
      nodeExecutions("collaborate"),
      info.draft?.decisions ?? [],
    );
  } else if (selectedStage === "architecture" && ["review", "confirm"].includes(selectedNode)) {
    $("detail-title").textContent = "审查与确认";
    const pending = (info.review?.issues ?? []).filter(issue => issue.requires_user || issue.severity === "blocking");
    const status = info.confirmed ? "架构已确认。" : pending.length || info.questions?.length
      ? "回答待决问题后，系统会重新审查。" : info.review?.passed ? "未发现待处理问题，可以确认本阶段产物。" : "等待架构审查结果。";
    content = `<p>${h(status)}</p>`;
    if (pending.length && (!info.questions?.length || replaying)) content += issues(pending);
  } else if (selectedNode === "review") {
    content = executions
      .filter((x) => x.output)
      .map(
        (x) =>
          `<article class="record"><strong>${x.output.passed ? "模型审查通过" : "模型审查未通过"}</strong><p>${h(x.output.summary)}</p>${issues(x.output.issues)}<small>${h(x.id)}</small></article>`,
      )
      .join("");
    if (info.review)
      content +=
        "<h3>最终门禁（包含程序校验）</h3>" +
        (!replaying && selectedStage === viewed.stage && ["needs_input", "needs_resolution"].includes(viewed.status)
          ? '<p><button type="button" class="primary" data-open-confirm>处理阻断问题</button></p>' : "") +
        issues(info.review.issues) +
        `<p>${info.risk_accepted ? "用户已明确接受风险，等待确认" : info.review.passed ? "可提交人工确认" : "尚未满足确认条件"}</p>` +
        (info.risk_accepted ? "<p>" + h(info.risk_accepted.note) + "</p>" : "");
  } else if (["generate", "confirm"].includes(selectedNode)) {
    const artifacts = viewed.artifacts.filter(
      (a) => a.stage_id === selectedStage,
    );
    const artifact = artifacts.at(-1);
    if (artifact)
      content = `<h3>${h(artifact.summary)}</h3><p>版本 ${artifact.version}${artifact.superseded ? " · 已失效" : ""}</p>${artifact.assumptions.length ? "<h3>设计假设</h3>" + list(artifact.assumptions) : ""}${specPreview(artifact.spec)}<details><summary>规格 JSON</summary>${code(artifact.spec)}</details><details><summary>与上一版的差异</summary>${code(artifact.diff.join("\n") || "无差异")}</details><h3>版本记录</h3>${artifacts.map((a) => `<details><summary>v${a.version} · ${h(a.created_at.slice(11, 19))}${a.superseded ? " · 已失效" : ""}</summary>${code(a.spec)}</details>`).join("")}`;
    if (selectedStage === "confirmation" && viewed.execution)
      content = `<p>校验与资源编排已完成。确认后可导出执行计划。</p>${code({ tasks: viewed.execution.nodes.length, batches: viewed.execution.batches.length, config: viewed.execution.config })}`;
  } else if (selectedNode === "validate" && latest?.output) {
    const result = latest.output;
    content = `<h3>${result.errors?.length ? "校验未通过" : "契约与依赖校验通过"}</h3>${list(result.errors)}<p>覆盖率、需求引用和依赖结构由原校验器检查。</p><h3>需求覆盖</h3>${code(result.coverage)}<details><summary>完整校验报告</summary>${code(result)}</details>`;
  } else if (selectedNode === "compile" && latest?.output) {
    const result = latest.output;
    content = `<h3>${result.compiled ? "编排成功" : "编排受阻"}</h3><p>${result.nodes?.length ?? 0} 个任务 · ${result.batches?.length ?? 0} 个资源批次</p><h3>并发与角色容量</h3>${code(result.config)}<h3>阻塞原因</h3>${result.blocked?.length ? code(result.blocked) : "<p>无阻塞项</p>"}<details><summary>完整编排结果</summary>${code(result)}</details>`;
  } else if (selectedNode === "plan" && planForView()) {
    const handoff = planForView().plan.proposal_handoff;
    content =
      (handoff ? `<h3>PM Agent · 详细实施方案</h3><details><summary>查看规划依据</summary><h4>输入简报</h4><p>${h(handoff.input_brief.summary || handoff.project_input)}</p>${handoff.proposals.map(p => `<h4>${h(stageLabel(p.stage_id))} Proposal v${h(p.version)}</h4><p>${h(p.summary)}</p>`).join("")}</details>` : "") +
      "<h3>任务清单</h3>" +
      planForView()
        .plan.tasks.map(
          (task) =>
            `<button type="button" class="planning-task" data-task="${h(task.id)}" aria-pressed="${selectedTask === task.id}"><small>${h(task.id)} · ${h(roleName(task.role))}</small><strong>${h(task.title)}</strong><span>${h(task.description)}</span></button>`,
        )
        .join("");
    const tasks = planForView().plan.tasks;
    const task = tasks.find(t => t.id === selectedTask);
    content = `<div class="planning-layout ${task ? "has-detail" : ""}"><div>${content}</div>${task ? `<aside class="execution-detail"><header><strong>任务详情</strong><button type="button" data-close-task>关闭</button></header>${taskDetail(task, tasks, null)}</aside>` : ""}</div>`;
  } else if (selectedNode === "spec_adapter") {
    content = planningSpecMarkup(viewed.spec, matchMedia("(max-width: 850px)").matches);
  } else if (latest?.output) {
    content = code(latest.output);
  }
  if (latest?.error) content += `<div class="issue">${h(latest.error)}</div>`;
  if (!content)
    content =
      '<div class="empty"><strong>尚无执行记录</strong><p>阶段启动后，这里展示真实调用结果与产物。</p></div>';
  if (
    ["generate", "confirm"].includes(selectedNode) &&
    info.draft &&
    !replaying &&
    !["running", "pausing", "confirming"].includes(liveRun.status)
  )
    content =
      '<div class="editor-toolbar"><button data-edit-spec>编辑方案内容</button></div>' +
      content;
  $("details").innerHTML = content;
}
function specPreview(spec) {
  return specMarkup(spec, selectedStage);
}

function issues(items = []) {
  return items
    .map(
      (i) =>
        `<div class="issue ${i.severity === "warning" ? "warning" : ""}"><strong>${h(i.id)} · ${i.severity === "blocking" ? "阻断" : "提醒"}</strong><p>${h(i.message)}</p>${i.requires_user ? "<small>需要用户决定</small>" : ""}</div>`,
    )
    .join("");
}
function renderStageActions() {
  let html = "";
  const current = selectedStage === viewed.stage;
  const front = ["requirements", "product", "architecture"].includes(
    selectedStage,
  );
  const skipArchDiscussionFooter = selectedStage === "architecture" && selectedNode === "discussion";
  const handoff = viewed.artifacts.findLast(item => item.stage_id === viewed.stage && !item.superseded)?.requirements_handoff;
  if (!replaying && current && selectedNode === "confirm" &&
      (["needs_input", "needs_resolution"].includes(viewed.status) ||
        (handoff && viewed.status === "awaiting_confirmation")))
    html = `${questionMarkup(stageInfo(), handoff)}${selectedStage === "architecture" ? "" :
      `${list(stageInfo().draft?.disagreements)}<details><summary>审查问题与背景</summary>${issues(stageInfo().review?.issues)}</details>`}`;

  let revisionToolsHtml = "";
  if (
    !skipArchDiscussionFooter &&
    !replaying &&
    front &&
    !["running", "pausing", "confirming"].includes(liveRun.status)
  ) {
    const repairing = current && repairPending(viewed);
    const answering = current && viewed.status === "needs_input" && !repairing;
    const canAcceptRisk = repairing && !stageInfo().hard_conflicts?.length &&
      stageInfo().review.issues.some(i => i.severity === "blocking");
    revisionToolsHtml += `<details class="stage-revise-details" ${answering && selectedStage !== "architecture" ? "open" : ""}><summary>${answering ? "回答问题并重新审查" : "请求修订本阶段"}</summary><p class="muted">本阶段及下游结果将失效，历史记录保留。不会自动改变需求范围。</p><label for="answer">回答或修改原因</label><textarea id="answer" rows="3" maxlength="12000"></textarea><details><summary>直接编辑规格 JSON（可选）</summary><p class="muted">提交内容视为你明确提出的基线变更，仍需重新审查与确认。</p><textarea id="edited-spec" rows="8" aria-label="修改后的规格 JSON"></textarea></details><div class="actions"><button data-replan>提交并重新审查</button>${canAcceptRisk ? "<button data-accept-risk>明确接受当前风险</button>" : ""}</div></details>`;
  }
  if (
    !skipArchDiscussionFooter &&
    current &&
    front &&
    !replaying &&
    ["needs_resolution", "needs_input", "awaiting_confirmation"].includes(
      viewed.status,
    )
  )
    revisionToolsHtml += '<button type="button" class="stage-extend-btn" data-extend>主动追加一轮澄清</button>';

  if (revisionToolsHtml) {
    html += `<div class="stage-revision-bar">${revisionToolsHtml}</div>`;
  }
  if (
    viewed.status === "complete" &&
    viewed.plan_ref &&
    selectedStage === "confirmation"
  ) {
    const ref = viewed.plan_ref;
    html += `<div class="export-links"><a href="/plans/${encodeURIComponent(ref.plan_id)}/export?revision=${ref.revision}&format=json" download>导出计划 JSON</a><a href="/plans/${encodeURIComponent(ref.plan_id)}/export?revision=${ref.revision}&format=markdown" download>导出计划 Markdown</a></div>`;
  }

  const info = stageInfo();
  if (
    current &&
    !replaying &&
    front &&
    viewed.status === "needs_input" &&
    !info.questions?.length &&
    !info.review?.issues?.some(
      (item) => item.severity === "blocking" || item.requires_user,
    )
  )
    html =
      '<div class="issue warning"><p>没有列出待回答问题。可使用已保存的审查结果重新检查推进条件；不会调用模型、消耗答疑额度或代你确认。</p><button data-reassess>重新检查推进条件</button></div>' +
      html;
  if (!skipArchDiscussionFooter && info.discussion_notes?.length)
    html =
      `<details class="ai-decisions-collapse"><summary><span>讨论保留事项与后续验证</span><small>${info.discussion_notes.length} 项</small></summary><p class="muted">本轮审查未将这些事项判为阻断；保留记录，不代表已经完成技术验证。</p>${list(info.discussion_notes)}</details>` +
      html;
  if (!skipArchDiscussionFooter && info.ai_decisions?.length)
    html =
      `<details class="ai-decisions-collapse"><summary><span>${info.provisional ? "AI 暂定方案与影响" : "AI 自主处理记录"}</span><small>${info.ai_decisions.length} 项</small></summary><div class="ai-decisions-grid">${info.ai_decisions.map((item) => `<article class="discussion-decision"><strong>${h(item.question)}</strong><p>采用：${h(item.choice)}</p><p>依据：${h(item.reason)}</p><p class="muted">影响：${h(item.impact)}</p></article>`).join("")}</div></details>` +
      html;
  if (current && info.provisional) {
    html =
      '<div class="issue"><strong>存在 AI 暂定事项，尚不等于审查通过</strong><p>请核对暂定选择与影响。确认后才进入下一阶段；也可编辑方案或主动追加澄清。</p></div>' +
      html;
    if (!replaying)
      html += `<label class="provisional-ack"><input id="ack-provisional" type="checkbox" ${provisionalAcknowledged.has(ackKey()) ? "checked" : ""}>我已核对并接受 AI 暂定事项及其影响</label>`;
  }
  if (current && viewed.status === "needs_resolution")
    html =
      '<div class="issue"><strong>明确约束或程序校验仍冲突</strong><p>请编辑方案以保留明确要求，或主动追加一轮澄清。系统不会自行推翻约束。</p></div>' +
      issues(info.hard_conflicts) +
      html;
  const actions = $("stage-actions");
  if (actions.renderedMarkup !== html) {
    actions.innerHTML = html;
    actions.renderedMarkup = html;
  }
  const documentPanel = document.querySelector(".stage-document");
  if (
    current &&
    selectedNode === "confirm" &&
    (["needs_input", "needs_resolution"].includes(viewed.status) ||
      info.provisional)
  )
    documentPanel.insertBefore($("stage-actions"), $("details"));
  else documentPanel.append($("stage-actions"));
}
function renderDag() {
  $("dag").hidden = true;
}
function renderResources() {
  if (selectedNode === "validate") {
    $("detail-title").textContent = "计划校验";
    if (!viewed.plan_ref || !viewed.validation) {
      $("details").innerHTML = `<div class="empty-guide-card"><strong>前置步骤尚未完成</strong><p>确认「1. 系统架构」并在「2. 任务图谱规划(DAG)」生成任务计划后，这里将展示契约与依赖校验报告。</p></div>`;
      return;
    }
    $("details").innerHTML = `<h3>${viewed.validation?.errors?.length ? "计划校验未通过" : "计划校验通过"}</h3><p>检查任务字段、需求覆盖与依赖结构。</p>${list(viewed.validation?.errors)}<details><summary>查看完整校验报告</summary>${code(viewed.validation)}</details>`;
    return;
  }
  const execution = viewed.execution;
  if (!execution) {
    $("detail-title").textContent = selectedNode === "confirm" ? "确认执行计划" : "资源配置与排程";
    $("details").innerHTML = `<div class="empty-guide-card"><strong>等待任务图谱生成</strong><p>${selectedNode === "confirm" ? "完成计划生成与资源排程后，可在此最终核对范围并确认进入编排执行。" : "任务图谱规划完成后，可在此设置最大并发数与角色容量并计算执行批次。"}</p></div>`;
    return;
  }
  if (selectedNode === "confirm") {
    const config = execution.config ?? {};
    const blocked = execution.compiled === false || resourceDirty() || viewed.validation?.errors?.length;
    $("detail-title").textContent = "核对并确认执行计划";
    const roles = Object.entries(config.role_capacity ?? {});
    $("details").innerHTML = `<section class="final-plan"><div class="confirmation-intro"><h3>${viewed.status === "complete" ? "计划已确认" : "开发前的最后一次核对"}</h3><p>确认任务范围、执行资源和批次安排。确认后先展示工作包与任务图谱，由你点击「开始执行」才启动开发。</p></div><div class="final-plan-grid"><section><h3>计划范围</h3><dl><dt>开发任务</dt><dd>${execution.nodes.length} 项</dd><dt>任务依赖</dt><dd>${execution.edges.length} 条</dd><dt>执行批次</dt><dd>${execution.batches.length} 批</dd><dt>计划修订</dt><dd>r${h(viewed.plan_ref?.revision)}</dd></dl></section><section><h3>已保存的资源配置</h3><dl><dt>总并发上限</dt><dd>${h(config.max_concurrency)}</dd>${roles.map(([role,capacity]) => `<dt>${h(roleName(role))}容量</dt><dd>${h(capacity)}</dd>`).join("")}</dl><button type="button" data-open-resources>返回资源配置</button></section></div><div class="confirmation-checks"><p>${viewed.validation?.errors?.length ? "计划校验仍有问题" : "任务与依赖校验通过"}</p><p>${execution.compiled === false ? "资源编排受阻，请调整容量" : "执行批次已计算"}</p>${resourceDirty() ? '<p class="issue">资源配置尚未保存，请先返回资源配置重新计算。</p>' : ""}</div>${viewed.status === "complete" ? '<button type="button" data-open-execution class="primary">查看工作包与任务图谱 →</button>' : `<button type="button" data-confirm-plan class="primary" ${blocked || busy || replaying || viewed.status !== "awaiting_confirmation" ? "disabled" : ""}>确认计划，进入编排执行</button>`}</section>`;
    return;
  }
  const locked = replaying || viewed.status !== "awaiting_confirmation" || busy;
  const key = resourceKey();
  if (!resourceDraft || resourceDraft.key !== key || !resourceDraft.dirty) {
    resourceDraft = { key, config: structuredClone(execution.config ?? {max_concurrency: 2, role_capacity: {}}), dirty: false };
  }
  const config = resourceDraft.config;
  const roles = [...new Set((planForView()?.plan?.tasks ?? []).map(t => t.role))];
  const disable = locked ? "disabled" : "";
  $("detail-title").textContent = "资源配置与排程";
  $("details").innerHTML = `<div class="confirmation-intro"><h3>安排执行资源</h3><p>设置同时执行的任务数与各角色容量，重新计算批次后确认。确认后进入编排执行，由你手动开始开发。</p></div><form id="resource-form"><fieldset ${disable}><legend>并发配置</legend><div class="resource-fields"><label>总并发上限<input name="max_concurrency" type="number" min="1" max="100" step="1" required value="${h(config.max_concurrency ?? 2)}"><small>所有角色同时执行的任务总数</small></label>${roles.map(role => `<label>${h(roleName(role))}容量<input data-role-capacity="${h(role)}" type="number" min="0" max="100" step="1" required value="${h(config.role_capacity?.[role] ?? config.max_concurrency ?? 2)}"><small>该角色可同时执行的任务数</small></label>`).join("")}</div><div class="resource-footer"><span id="resource-state" role="status">${resourceDraft.dirty ? "配置已修改，请重新计算批次。" : "当前配置已计算执行批次。"}</span><button type="submit">重新计算批次</button></div></fieldset></form><section class="compile-overview"><h3>${execution.compiled === false ? "资源编排受阻" : "执行安排"}</h3><p>${execution.nodes.length} 个任务 · ${execution.edges.length} 条依赖 · ${execution.batches.length} 个批次</p>${execution.blocked?.length ? code(execution.blocked) : ""}<details><summary>查看批次任务清单</summary>${execution.batches.map((ids,i) => `<p>批次 ${i+1}：${ids.map(id => h(planForView()?.plan?.tasks.find(t => t.id === id)?.title ?? id)).join("、")}</p>`).join("")}</details><details><summary>校验与资源等待记录</summary>${code({validation: viewed.validation, batch_details: execution.batch_details})}</details></section>${viewed.status === "complete" ? '<button type="button" data-open-execution class="primary">查看工作包与任务图谱 →</button>' : ''}`;
}
function renderEvents() {
  const all = events.filter((e) => e.sequence <= viewed.sequence);
  const query = $("event-search").value.trim().toLowerCase();
  const visible = all.filter(
    (event) =>
      !query ||
      [
        eventLabels[event.type] ?? event.type,
        stageLabel(event.stage_id),
        nodeLabels[event.node_id] ?? event.node_id,
        event.reason,
        event.note,
        event.sequence,
      ]
        .filter((value) => value !== undefined)
        .join(" ")
        .toLowerCase()
        .includes(query),
  );
  $("event-count").textContent = String(all.length);
  $("event-shown").textContent =
    `显示 ${Math.min(visible.length, 200)} / ${all.length} 条`;
  $("events").innerHTML = visible
    .slice(-200)
    .reverse()
    .map(
      (e) =>
        `<li><time>${h(new Date(e.timestamp).toLocaleTimeString("zh-CN", { hour12: false }))}</time><span>${h(eventLabels[e.type] ?? e.type)}</span><span>${h(e.reason ?? e.note ?? (e.node_id ? nodeLabels[e.node_id] : e.passed === undefined ? stageLabel(e.stage_id) : e.passed ? "审查通过" : "审查未通过"))}</span></li>`,
    )
    .join("");
  $("replay").max = String(liveRun.sequence);
  $("replay").value = String(viewed.sequence);
  $("replay-caption").textContent = replaying
    ? `历史只读 · 事件 ${viewed.sequence} / ${liveRun.sequence} · 操作不会改变后台运行`
    : "实时观察 · " + liveRun.sequence + " 条事件";
}
let loading = Promise.resolve();
function loadRun(id, options) {
  const requested = loading.catch(() => {}).then(() => rid === id && readRun(id, options));
  loading = requested;
  return requested;
}
async function readRun(id, { initial = false, initialStage } = {}) {
  let state;
  try {
    state = await api("/studio/runs/" + encodeURIComponent(id));
  } catch (error) {
    if (rid !== id) return;
    if (error.status !== 404) throw error;
    $("new-run").click();
    for (const option of $("runs").options)
      if (option.value === id) option.remove();
    $("runs").value = "";
    notice("该运行记录已不存在，可能已清空数据库。已返回新建项目。其他记录可从左侧选择。");
    return;
  }
  if (rid !== id) return;
  const changed = liveRun?.sequence !== state.sequence;
  liveRun = state;
  if (initial || changed) {
    let batch;
    do {
      batch = await api(
        "/studio/runs/" +
          encodeURIComponent(id) +
          "/events?after=" +
          (events.at(-1)?.sequence ?? 0),
      );
      if (rid !== id) return;
      events.push(...batch);
    } while (batch.length === 1000);
    if (state.plan_ref) {
      plan = await api(
        "/plans/" +
          encodeURIComponent(state.plan_ref.plan_id) +
          "?revision=" +
          state.plan_ref.revision,
      );
      plans.set(state.plan_ref.plan_id + ":" + state.plan_ref.revision, plan);
    } else plan = null;
    if (rid !== id) return;
    if (!replaying) {
      viewed = state;
      const destination = state.status === "complete" ? "execution" : state.stage;
      if (initial || (follow && selectedStage !== destination)) {
        selectedStage = initialStage ?? destination;
        selectedTask = null;
        selectedNode = preferredNode(selectedStage);
      }
      render();
    }
  }
  if (state.status === "complete" && (initial || changed || realExecutionStatus !== "complete")) {
    syncRealExecutionStatus(id);
  }
}
async function openRun(id, { initialStage } = {}) {
  if (initialStage) {
    follow = false;
    $("follow").checked = false;
  }
  editing = false;
  editBase = null;
  clearTimeout(timer);
  replayRequest++;
  rid = id;
  replaying = false;
  liveRun = null;
  realExecutionStatus = "";
  events = [];
  selectedTask = null;
  const url = new URL(location.href);
  url.searchParams.set("run", id);
  if (initialStage) url.searchParams.set("stage", initialStage);
  else url.searchParams.delete("stage");
  if (new URLSearchParams(url.hash.slice(1)).has("handoff")) url.hash = "";
  history.replaceState(null, "", url);
  await loadRun(id, { initial: true, initialStage });
  if (rid === id) poll();
}
function poll() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      if (rid) await loadRun(rid);
    } catch (e) {
      notice(e.message);
    }
    if (rid) poll();
  }, 1200);
}
async function command(action, extra = {}) {
  if (busy || replaying) return;
  if (action === "confirm" && pendingStageMessages(liveRun, liveRun.stage)) { notice("当前版本尚未纳入新的人工发言，请退回修改后再确认。"); return false; }
  if (action === "confirm" && liveRun.stage === "confirmation" && resourceDirty()) { notice("请先重新计算批次，再确认执行计划。"); return; }
  busy = true;
  render();
  notice();
  try {
    await api("/studio/runs/" + encodeURIComponent(rid) + "/commands", {
      action,
      expected_sequence: liveRun.sequence,
      ...extra,
    });
    if (action === "compile") resourceDraft = null;
    await loadRun(rid);
    if (action === "confirm" && liveRun.status === "complete") {
      selectedStage = "execution";
      selectedTask = null;
      selectedNode = preferredNode(selectedStage);
    }
    await refreshRuns();
    return true;
  } catch (e) {
    notice(action === "answer" ? "回答提交失败：" + e.message : e.message);
    await loadRun(rid).catch(() => {});
    return false;
  } finally {
    busy = false;
    render();
  }
}
function compactRunTitle(text) {
  const raw = String(text || "未命名项目").trim();
  const shortHead = raw.split(/[：:—\-]/)[0].trim() || raw;
  return shortHead.length > 20 ? shortHead.slice(0, 20) + "…" : shortHead;
}

async function refreshRuns() {
  const runs = await api("/studio/runs");
  $("runs").innerHTML =
    '<option value="">选择运行</option>' +
    runs
      .map(
        (r) =>
          `<option value="${h(r.id)}" title="${h(r.product || "")}" ${r.id === rid ? "selected" : ""}>${h(compactRunTitle(r.product))} · ${h(labels[r.status] || r.status)}</option>`,
      )
      .join("");
}
let intakeAttachments = [];
let attachmentSelection = 0;
$("attachments").onchange = async () => {
  const picker = $("attachments");
  const selection = ++attachmentSelection;
  const files = [...picker.files];
  picker.setCustomValidity("正在读取补充材料");
  try {
    if (files.length > 5 || files.some(file => file.size > 240000)) throw new Error("最多添加五份补充材料，每份不超过 60,000 字符。");
    const items = await Promise.all(files.map(async file => ({ name: file.name, text: await file.text() })));
    if (selection !== attachmentSelection) return;
    if (items.some(item => !item.text.trim() || item.text.length > 60000)) throw new Error("补充材料须包含文本，每份不超过 60,000 字符。");
    intakeAttachments = items;
    picker.setCustomValidity("");
  } catch (error) {
    if (selection !== attachmentSelection) return;
    intakeAttachments = [];
    picker.value = "";
    picker.setCustomValidity("");
    notice(error.message);
  }
};
$("intake").onsubmit = async (event) => {
  event.preventDefault();
  if (busy) return;
  busy = true;
  const button = event.submitter;
  button.disabled = true;
  notice();
  try {
    const run = await api("/studio/runs", {
      source: $("source").value,
      input_mode: $("input-mode").value,
      roundtable: true,
      attachments: intakeAttachments,
    });
    await openRun(run.id, { initialStage: "input" });
    await refreshRuns();
  } catch (e) {
    notice(e.message);
  } finally {
    busy = false;
    button.disabled = false;
    if (viewed) render();
  }
};
$("file").onchange = async () => {
  const file = $("file").files[0];
  if (!file) return;
  if (file.size > 240000) {
    notice("文件过大，请使用 60,000 字符以内的文本。");
    return;
  }
  $("source").value = await file.text();
  showIntakeProposal({ selectSpec: true });
};
$("source").addEventListener("input", () => showIntakeProposal());
$("runs").onchange = () => {
  if ($("runs").value) openRun($("runs").value).catch((e) => notice(e.message));
};
function bindSampleLoader(buttonId, endpoint, initialStage) {
  $(buttonId).onclick = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const sample = await api(endpoint, {});
      await openRun(sample.id, { initialStage });
      await refreshRuns();
    } catch (error) {
      notice(error.message);
    } finally {
      button.disabled = false;
    }
  };
}
bindSampleLoader("load-erp-desktop", "/studio/samples/erp-desktop/load");
bindSampleLoader("load-wechat", "/studio/samples/wechat/load");
bindSampleLoader("load-xiaohongshu", "/studio/samples/xiaohongshu/load");
bindSampleLoader("load-architecture-demo", "/studio/samples/xiaohongshu/load", "architecture");
$("new-run").onclick = () => {
  attachmentSelection++;
  intakeAttachments = [];
  $("attachments").value = "";
  $("attachments").setCustomValidity("");
  roundtable.update(null);
  executionWorkspace.update(null);
  realExecutionStatus = "";
  compactExecutionHeading(false);
  $("run-failure").hidden = true;
  setEventsOpen(false);
  $("toggle-events").disabled = true;
  $("event-count").textContent = "0";
  editing = false;
  editBase = null;
  clearTimeout(timer);
  replayRequest++;
  rid = null;
  liveRun = null;
  viewed = null;
  runDocuments = [];
  orchestrationDsl = null;
  extrasKey = "";
  replaying = false;
  history.replaceState(null, "", location.pathname);
  $("workspace").hidden = true;
  $("intake").hidden = false;
  $("project-name").textContent = "创建项目工作流";
  $("run-caption").textContent = "从一个需求开始，让每一步设计都有依据。";
  document.querySelector(".runbar-context").textContent = "规划与设计";
  document.querySelector(".project-details").open = false;
  renderIdleStages();
  document.querySelector(".sidebar").classList.remove("open");
  $("toggle-stages").setAttribute("aria-expanded", "false");
  notice();
};
$("stages").onclick = (e) => {
  const card = e.target.closest("[data-flow-select]");
  if (!card || !viewed) return;
  const groupId = card.dataset.flowSelect;
  const group = FLOW_GROUPS.find((g) => g.id === groupId);
  if (!group) return;
  follow = false;
  $("follow").checked = false;
  document.querySelector(".sidebar").classList.remove("open");
  $("toggle-stages").setAttribute("aria-expanded", "false");
  editing = false;
  editBase = null;
  if (groupForStage(selectedStage).id !== groupId) {
    const steps = visibleGroupStages(group);
    selectedStage = steps.includes(viewed.stage) ? viewed.stage : steps[0];
    selectedNode = preferredNode(selectedStage);
    selectedTask = null;
  }
  render();
  document.querySelector(".stage-document").scrollTop = 0;
};
$("flow-subtabs").onclick = (e) => {
  if (e.target.closest("[data-inline-toggle-room]")) {
    $("toggle-room").click();
    return;
  }
  if (e.target.closest("[data-inline-toggle-flow]")) {
    $("toggle-flow").click();
    renderFlowSubtabs();
    return;
  }
  const button = e.target.closest("[data-stage]");
  if (!button || !viewed) return;
  follow = false;
  $("follow").checked = false;
  editing = false;
  editBase = null;
  selectedStage = button.dataset.stage;
  selectedNode = preferredNode(selectedStage);
  selectedTask = null;
  render();
  document.querySelector(".stage-document").scrollTop = 0;
};
function selectContent(e) {
  const button = e.target.closest("[data-node]");
  if (button) {
    editing = false;
    editBase = null;
    selectedNode = button.dataset.node;
    selectedTask = null;
    render();
    document.querySelector(".stage-document").scrollTop = 0;
  }
}
$("canvas").onclick = selectContent;
$("stage-steps").onclick = selectContent;
$("dag").onclick = (e) => {
  const button = e.target.closest("[data-task]");
  if (button) {
    selectedTask = button.dataset.task;
    renderDetail();
  }
};
$("controls").onclick = (e) => {
  if (e.target.closest("[data-open-proposal]")) {
    selectedStage = viewed.stage;
    selectedTask = null;
    nodeDetailsOpen = false;
    render();
    document.querySelector(".rt-result")?.scrollIntoView({ block: "nearest" });
    return;
  }
  if (e.target.closest("[data-open-final]")) { selectedStage = "confirmation"; selectedNode = "confirm"; selectedTask = null; render(); return; }
  const button = e.target.closest("[data-command]");
  if (button)
    command(
      button.dataset.command,
      button.dataset.command === "confirm"
        ? { acknowledge_provisional: provisionalAcknowledged.has(ackKey()) }
        : {},
    );
};
$("toggle-room").onclick = () => { nodeDetailsOpen = !nodeDetailsOpen; render(); };
function ackKey() {
  const info = viewed.stages[viewed.stage] ?? {};
  return `${viewed.id}:${viewed.stage}:${info.epoch ?? 1}`;
}
$("stage-actions").addEventListener("change", (event) => {
  if (event.target.id === "ack-provisional") {
    if (event.target.checked) provisionalAcknowledged.add(ackKey());
    else provisionalAcknowledged.delete(ackKey());
    render();
  }
});
$("stage-actions").addEventListener("click", (event) => {
  if (event.target.closest("[data-reassess]")) command("reassess");
  if (event.target.closest("[data-extend]"))
    command("extend_clarification", {
      note: "用户主动追加一轮澄清",
      target_stage: selectedStage,
    });
});
$("stage-actions").onclick = (e) => {
  const accept = e.target.closest("[data-accept-risk]");
  if (!accept && !e.target.closest("[data-replan]")) return;
  const note = $("answer").value;
  if (accept) {
    const risks = (stageInfo().review?.issues || [])
      .map((issue) => issue.message)
      .filter(Boolean);
    command("accept_risk", {
      note:
        note.trim() ||
        `用户点击“明确接受当前风险”，接受本次审查列出的风险：${risks.join("；") || "当前审查风险"}`,
    });
    return;
  }
  if (!note.trim()) {
    notice("请填写回答或修改原因。");
    return;
  }
  let spec;
  try {
    if ($("edited-spec").value.trim())
      spec = JSON.parse($("edited-spec").value);
  } catch {
    notice("修改后的规格不是有效 JSON。");
    return;
  }
  command(liveRun.status === "needs_input" && !repairPending(liveRun) ? "answer" : "replan", {
    note,
    target_stage: selectedStage,
    ...(spec ? { spec } : {}),
  });
};
function openStageDecision(questionId) {
  selectedNode = "confirm";
  editing = false;
  render();
  const actions = $("stage-actions");
  const card = questionId && actions.querySelector('[data-question="' + CSS.escape(questionId) + '"]');
  const field = (card || actions).querySelector("[data-answer-free], #answer");
  field?.focus({ preventScroll: true });
  (card || actions).scrollIntoView({ block: "start" });
}
$("stage-alert").onclick = (event) => {
  if (event.target.closest("[data-open-confirm]")) openStageDecision();
};
$("toggle-flow").onclick = () => {
  const expanded = $("flow-structure").hidden;
  $("flow-structure").hidden = !expanded;
  $("toggle-flow").setAttribute("aria-expanded", String(expanded));
  $("toggle-flow").textContent = expanded ? "收起执行结构" : "查看执行结构";
  renderGraph();
};
$("details").onclick = async (event) => {
  const topicLink = event.target.closest("[data-open-arch-topic]");
  if (topicLink && selectedStage === "architecture") {
    selectedNode = "discussion";
    architectureRoom.topicId = topicLink.dataset.openArchTopic;
    architectureRoom.step = undefined;
    render();
    $("arch-room-title")?.focus({ preventScroll: true });
    $("arch-room-title")?.scrollIntoView({ block: "nearest" });
    return;
  }
  const replayControl = event.target.closest("[data-arch-step]");
  if (replayControl) {
    const step = replayControl.dataset.archStep;
    const buttonLabel = replayControl.textContent;
    architectureRoom.step = step === "all" ? undefined : Number(step);
    renderDetail();
    const buttons = [...$("details").querySelectorAll("[data-arch-step]:enabled")];
    (buttons.find(button => button.textContent === buttonLabel) ?? buttons[0])?.focus({ preventScroll: true });
    const log = $("details").querySelector(".arch-turn-log");
    if (log) log.scrollTop = log.scrollHeight;
    return;
  }
  const architectureTurn = event.target.closest("[data-architecture-turn]");
  if (architectureTurn) {
    event.preventDefault();
    if (!$(architectureTurn.dataset.architectureTurn)) {
      architectureRoom.topicId = architectureTurn.dataset.architectureRoom;
      architectureRoom.step = undefined;
      renderDetail();
    }
    const card = $(architectureTurn.dataset.architectureTurn);
    for (let parent = card?.parentElement; parent && parent !== $("details"); parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true;
    }
    card?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
    return;
  }
  const confirmLink = event.target.closest("[data-open-confirm]");
  if (confirmLink) {
    openStageDecision(confirmLink.dataset.openConfirm);
    return;
  }
  const jumpBtn = event.target.closest("[data-jump-stage]");
  if (jumpBtn && viewed) {
    selectedStage = jumpBtn.dataset.jumpStage;
    selectedNode = preferredNode(selectedStage);
    selectedTask = null;
    follow = false;
    $("follow").checked = false;
    render();
    document.querySelector(".stage-document").scrollTop = 0;
    return;
  }
  const sectionLink = event.target.closest("[data-spec-section]");
  if (sectionLink) {
    event.preventDefault();
    const target = document.getElementById(sectionLink.dataset.specSection);
    $("details").querySelectorAll("[data-spec-section]").forEach(link => {
      if (link === sectionLink) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    });
    if (target) {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "start", behavior: "instant" });
    }
    return;
  }
  if (event.target.closest("[data-confirm-plan]")) { command("confirm"); return; }
  if (event.target.closest("[data-open-resources]")) { selectedNode = "compile"; render(); return; }
  const taskButton = event.target.closest("[data-task]");
  if (taskButton && selectedStage === "planning") {
    selectedTask = taskButton.dataset.task;
    renderDetail();
  }
  if (event.target.closest("[data-close-task]")) { selectedTask = null; renderDetail(); }
  if (event.target.closest("[data-open-execution]")) {
    selectedStage = "execution";
    selectedTask = null;
    render();
  }
  if (event.target.closest("[data-edit-spec]")) {
    editBase = structuredClone(stageInfo().draft.spec);
    editing = true;
    renderDetail();
    renderDag();
  }
  if (event.target.closest("[data-cancel-edit]")) {
    editing = false;
    editBase = null;
    renderDetail();
    renderDag();
  }
  if (event.target.closest("[data-submit-edit]")) {
    const spec = collectSpec($("details"), editBase),
      note =
        $("edit-note").value.trim() ||
        "用户直接编辑了本阶段方案，请整合修改并重新审查。";
    editing = false;
    editBase = null;
    await command("replan", { note, target_stage: selectedStage, spec });
  }
};
$("details").addEventListener("input", event => {
  if (!event.target.closest("#resource-form") || replaying || !resourceDraft) return;
  const form = $("resource-form");
  resourceDraft.config.max_concurrency = Number(form.elements.max_concurrency.value);
  resourceDraft.config.role_capacity = Object.fromEntries([...form.querySelectorAll("[data-role-capacity]")].map(input => [input.dataset.roleCapacity, Number(input.value)]));
  resourceDraft.dirty = true;
  $("resource-state").textContent = "配置已修改，请重新计算批次。";
  $("controls").querySelectorAll('[data-command="confirm"]').forEach(b => { b.disabled = true; });
});
$("details").addEventListener("submit", event => {
  if (event.target.id === "checkpoint-form" && viewed && !replaying) {
    event.preventDefault();
    const form = event.target;
    const cpId = form.dataset.checkpointId;
    const action = event.submitter?.value === "rejected" ? "rejected" : "approved";
    const reviewer = form.elements.reviewer.value.trim();
    const note = form.elements.note.value.trim();
    if (!reviewer || !note) {
      notice("请填写审查人和审查意见。");
      return;
    }
    saveCheckpoint(viewed.id, cpId, {
      status: action,
      reviewer,
      note,
      at: new Date().toISOString(),
    });
    notice(action === "approved" ? `${stageLabel(cpId)} 已批准通过。` : `${stageLabel(cpId)} 已标记退回修订。`);
    render();
    return;
  }
  if (event.target.id !== "resource-form") return;
  event.preventDefault();
  if (event.target.reportValidity() && !replaying && !busy)
    command("compile", { config: resourceDraft.config });
});
bindDecisionAnswers($("stage-actions"), payload => command("answer", { ...payload, target_stage: selectedStage }), notice);
bindDecisionAnswers($("details"), payload => command("answer", { ...payload, target_stage: "architecture" }), notice,
  () => [...architectureRoom.drafts.values()]);

function saveArchitectureAnswer(event) {
  const card = event.target.closest(".arch-conference [data-question]");
  if (!card || !event.target.matches("[data-answer-option], [data-answer-free]")) return;
  const answer = readDecisionAnswer(card);
  if (answer.selected || answer.free_text.trim()) architectureRoom.drafts.set(answer.question_id, answer);
  else architectureRoom.drafts.delete(answer.question_id);
  const count = architectureRoom.drafts.size;
  $("details").querySelector("[data-arch-answer-count]").textContent =
    count ? "已填写 " + count + " 项" : "可切换议题填写，统一提交";
}
$("details").addEventListener("click", saveArchitectureAnswer);
$("details").addEventListener("input", saveArchitectureAnswer);
$("follow").onchange = () => {
  follow = $("follow").checked;
  if (follow) {
    selectedStage = viewed.stage;
    selectedNode = preferredNode(selectedStage);
    selectedTask = null;
    render();
  }
};
$("show-feedback").onchange = () => {
  feedbackVisible = $("show-feedback").checked;
  renderGraph();
  renderGlobalFeedback();
};
let replayRequest = 0;
$("replay").oninput = async () => {
  editing = false;
  editBase = null;
  const request = ++replayRequest;
  replaying = true;
  try {
    const snapshot = await api(
      "/studio/runs/" +
        encodeURIComponent(rid) +
        "?sequence=" +
        $("replay").value,
    );
    if (request !== replayRequest) return;
    if (snapshot.plan_ref) {
      const ref = snapshot.plan_ref;
      plans.set(
        ref.plan_id + ":" + ref.revision,
        await api(
          "/plans/" +
            encodeURIComponent(ref.plan_id) +
            "?revision=" +
            ref.revision,
        ),
      );
    }
    if (request !== replayRequest) return;
    viewed = snapshot;
    selectedTask = null;
    render();
  } catch (e) {
    notice(e.message);
  }
};
$("live").onclick = () => {
  replayRequest++;
  replaying = false;
  viewed = liveRun;
  render();
};
$("export-trace").onclick = () =>
  download(
    (rid ?? "workflow") + "-trace.json",
    pretty({ run: liveRun, events }),
  );
function renderIdleStages() {
  renderSidebarFlows(true);
  $("flow-subtabs").hidden = true;
  $("global-feedback").hidden = true;
}
const SIDEBAR_STORAGE_KEY = "se-studio-sidebar-collapsed";
function setSidebarCollapsed(collapsed) {
  document.body.classList.toggle("sidebar-collapsed", collapsed);
  $("collapse-sidebar")?.setAttribute("aria-expanded", String(!collapsed));
  $("expand-sidebar")?.setAttribute("aria-expanded", String(!collapsed));
  try {
    localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "1" : "0");
  } catch {
    // Ignore storage failures in restricted browsing contexts.
  }
}
try {
  if (localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1") {
    setSidebarCollapsed(true);
  }
} catch {
  // Ignore storage failures in restricted browsing contexts.
}
$("collapse-sidebar").onclick = () => setSidebarCollapsed(true);
$("expand-sidebar").onclick = () => setSidebarCollapsed(false);
$("toggle-stages").onclick = () => {
  const open = document.querySelector(".sidebar").classList.toggle("open");
  $("toggle-stages").setAttribute("aria-expanded", String(open));
};
document.addEventListener("click", async (event) => {
  const modeBtn = event.target.closest("[data-md-mode]");
  if (modeBtn) {
    const card = modeBtn.closest("[data-doc-card]");
    const mode = modeBtn.dataset.mdMode;
    if (card && mode) {
      card.dataset.mdView = mode;
      card.querySelectorAll("[data-md-mode]").forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.mdMode === mode)),
      );
      const rendered = card.querySelector(".md-rendered");
      const source = card.querySelector(".md-source");
      if (rendered) rendered.hidden = mode !== "preview";
      if (source) source.hidden = mode !== "source";
    }
    return;
  }
  const copyBtn = event.target.closest("[data-md-copy]");
  if (copyBtn) {
    const card = copyBtn.closest("[data-doc-card]");
    const text = card?.querySelector(".md-source")?.textContent || "";
    if (text && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        const orig = copyBtn.textContent;
        copyBtn.textContent = "已复制 ✓";
        setTimeout(() => { copyBtn.textContent = orig; }, 1400);
      } catch {
        notice("当前浏览器环境不支持自动复制，请切换 .md 源码或下载文件。");
      }
    }
    return;
  }
  const tabBtn = event.target.closest("[data-doc-tab]");
  if (tabBtn && viewed) {
    const groupKey = tabBtn.dataset.docGroup || "docs";
    activeDocTabs[groupKey] = tabBtn.dataset.docTab;
    render();
    return;
  }
  if (!event.target.closest(".project-details"))
    document.querySelector(".project-details").open = false;
  if (
    !event.target.closest(".sidebar") &&
    !event.target.closest("#toggle-stages")
  ) {
    document.querySelector(".sidebar").classList.remove("open");
    $("toggle-stages").setAttribute("aria-expanded", "false");
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    const details = document.querySelector(".project-details");
    if (details.open) {
      details.open = false;
      details.querySelector("summary").focus();
    }
    document.querySelector(".sidebar").classList.remove("open");
    $("toggle-stages").setAttribute("aria-expanded", "false");
  }
});
function setEventsOpen(open) {
  $("runtime-events").hidden = !open;
  document.querySelector(".app-shell").classList.toggle("events-open", open);
  $("toggle-events").setAttribute("aria-expanded", String(open));
  if (
    !open &&
    document.activeElement &&
    $("runtime-events").contains(document.activeElement)
  )
    $("toggle-events").focus();
}
$("toggle-events").onclick = () => setEventsOpen($("runtime-events").hidden);
$("toggle-log").onclick = () => setEventsOpen(false);
$("event-search").oninput = () => {
  if (viewed) renderEvents();
};
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("runtime-events").hidden)
    setEventsOpen(false);
});

const handoffSource = new URLSearchParams(location.hash.slice(1)).get("handoff");
if (!rid && handoffSource) {
  if (handoffSource.length <= $("source").maxLength && readLab1Packet(handoffSource)) {
    $("source").value = handoffSource;
    showIntakeProposal({ selectSpec: true });
    notice("已载入交接包。核对 Proposal 和既有规格后，点击「创建运行」。");
  } else {
    notice("无法载入交接包，请核对格式后通过「导入文件」重试。");
  }
}

try {
  [definition] = await Promise.all([api("/studio/definition"), refreshRuns()]);
  renderIntakeSeats(document.querySelector(".rt-intake-room"), definition);
  for (const flow of Object.values(definition.subworkflows)) {
    for (const node of flow.nodes) if (nodeLabels[node.id]) node.label = nodeLabels[node.id];
  }
  renderIdleStages();
  const health = await api("/health");
  $("connection").textContent = health.live_llm_configured
    ? "模型服务已配置 · 启动后调用真实 API"
    : "模型尚未配置 · 可先创建运行";
  if (rid) {
    const stage = new URL(location.href).searchParams.get("stage");
    await openRun(rid, { initialStage: ["architecture", "execution"].includes(stage) ? stage : undefined });
  }
} catch (e) {
  notice("无法连接工作流服务：" + e.message);
  $("connection").textContent = "请通过 Python 后端打开本页";
}

let graphWidth = 0;
matchMedia("(max-width: 850px)").addEventListener("change", event => {
  const outline = $("details").querySelector(".planning-spec-outline");
  if (outline) outline.open = !event.matches;
});
new ResizeObserver((entries) => {
  const width = Math.round(entries[0].contentRect.width);
  if (width !== graphWidth) {
    graphWidth = width;
    if (viewed && !$("flow-structure").hidden) renderGraph();
  }
}).observe($("canvas"));
