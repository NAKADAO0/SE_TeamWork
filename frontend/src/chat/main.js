import { recoveryPanel, policyPanel } from "./recovery.js";
import { escapeHtml as h, download } from "../shared/dom.js";
import { icon } from "./icons.js";
import {
  phases,
  stages,
  stageOf,
  liveFlow,
  projectName,
  outputs,
  pendingNotes,
  intent,
  approvable,
} from "./workflow.js";
import { thread, steps, gate } from "./timeline.js";
import { library, reportText, renderFile, panelBar, graph } from "./artifacts.js";
import { routeBar, deltaView, configuration } from "./versions.js";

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
  runningUntil = 0;
const pathOf = (id) => "/studio/runs/" + encodeURIComponent(id);
const refOf = (ref) => "/plans/" + encodeURIComponent(ref.plan_id);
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
    throw Error(
      Array.isArray(detail)
        ? detail.map((i) => i.msg).join(" · ")
        : detail || "请求失败 (" + res.status + ")",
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
    .filter((r) => title(r).toLowerCase().includes(query));
  $("projects").innerHTML =
    list
      .map(
        (
          r,
        ) => `<button data-run="${h(r.id)}" title="${h(title(r))}" class="${r.id === data.run?.id ? "selected" : ""}">
    ${icon("chat")}<span>${h(title(r))}</span><small>V1.${r.version || 0}</small>${r.status === "running" ? "<i></i>" : ""}</button>`,
      )
      .join("") || `<small>${query ? "没有匹配的项目" : "新对话会显示在这里"}</small>`;
}
async function refreshList() {
  runs = await api("/studio/runs");
  $("route").innerHTML = routeBar(data, runs);
  connection(true);
  projects();
}
function files() {
  $("uploads").innerHTML = attachments
    .map(
      (a, i) =>
        `<button type="button" data-remove="${i}">${icon("file")}${h(a.name)}${icon("close")}</button>`,
    )
    .join("");
}
function sync() {
  const { run, execution } = data;
  const mode = intent(run, execution);
  const labels = {
    create: "描述你的项目需求，或添加一份需求文档…",
    message: "向圆桌补充信息或提出意见…",
    answer: "回答上方的问题，发送后重新审查…",
    replan: "输入修改意见，发送后退回修订…",
    extend_clarification: "补充说明并追加一轮澄清…",
    hitl: "说明选中任务需要如何修改…",
    revise_design: "如需调整详细设计，请在这里发送修订意见…",
  };
  $("composer").hidden = !mode;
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
  $("start-dir").hidden = !!run;
  $("start-dir").innerHTML =
    icon("folder") + (directory ? h(directory.split(/[\\/]/).pop() || directory) : "工作目录");
  $("start-dir").title = directory || "选择工作目录";
  input.style.height = "auto";
  input.style.height = Math.min(156, Math.max(run ? 44 : 66, input.scrollHeight)) + "px";
  app.classList.toggle("busy", busy);
}
document.querySelector('[data-do="upload"]').id = "tools-upload";
function paint(force = false) {
  document.getElementById("recovery-button")?.remove();
  if(data.execution?.options?.recovery){
    const btn=document.createElement("button");
    btn.id="recovery-button";
    btn.className="results";
    btn.textContent=data.execution.status==="awaiting_approval"?"处理阻断":"证据与接管";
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
    execution?.lanes && Object.values(execution.lanes).map((l) => [l.id, l.status]),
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
  $("route").innerHTML = routeBar(data, runs);
  $("count").textContent = data.docs.length || "";
  $("classic").href =
    "./studio.html" + (run ? "?run=" + encodeURIComponent(run.id) + "&stage=" + stageOf(run, execution) : "");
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
          if (execution.report.exe) {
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
    data = { run, plan, execution, review, release, gitStatus, path, docs: outputs(run, plan, execution, review) };
    connection(true);
    paint(force);
    if (showBlueprint) {
      const q = new URLSearchParams(location.search);
      openCanvas(["l2", "l3"].includes(q.get("view")) ? q.get("view") : "l1", q.get("lane"));
    }
    poll =
      ["running", "pausing", "confirming"].includes(run.status) ||
      execution?.status === "running" ||
      review?.current?.status === "checking" ||
      runningUntil > Date.now();
  } catch (e) {
    if (stamp !== serial) return;
    connection(false);
    error(e);
    poll = true;
  } finally {
    if (stamp === serial && poll) schedule(id);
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
  ++serial;
  clearTimeout(timer);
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
  const mode = intent(data.run, data.execution);
  const note = input.value.trim();
  if (!note || !mode) return;
  if (mode === "create") {
    const r = await api("/studio/runs", { source: note, roundtable: true, coordinated: true, attachments });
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
  if (location.port === "8015") {
    const btn=document.createElement("button");
    btn.dataset.settings="policy";
    btn.textContent="验收策略";
    btn.onclick=(e)=>{
      e.stopPropagation();
      policyPanel(data.path,api,()=>refresh(data.run.id,true)).catch(error);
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
    const nodes = {};
    for (const f of e.target.querySelectorAll("input[data-node]")) {
      (nodes[f.dataset.node] ??= {})[f.name] = f.valueAsNumber;
    }
    transact(async () => {
      await api(data.path + "/orchestration-dsl", { nodes }, false, false, "PUT");
      if ($("config-status")) $("config-status").textContent = "已保存，本版启动时生效。";
    });
  };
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
      "架构与编排检查点",
      "核对 DAG、Git 差异与测试结果。签署绑定当前提交 " +
        (execution?.report?.commit_sha || "").slice(0, 10) +
        "，正式放行仍需独立审查。",
      `<label>审查人<input name="reviewer" required maxlength="80"></label><label>审查意见<textarea name="note" required maxlength="1200"></textarea></label>`,
      "确认签署",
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
        } else if (action === "gitRemote") {
          await api(path + "/git-remote", body, false, false, "PUT", {
            "x-studio-intent": "bind-workspace-git",
          });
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
$("route").addEventListener("change", (e) => {
  if (e.target.id === "switch-version" && !busy) navigate(e.target.value);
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
const commands = {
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
  repair: async () => {
    if (input.value.trim()) throw Error("有尚未发送的修改意见，请先发送或清空。");
    const info = data.run.stages[data.run.stage];
    const defects = info.review.issues.filter(i => i.severity === "blocking").map(i => i.message);
    const note = ["保持已确认的业务需求和约束，逐项修复以下审查问题并重新审查。仅在确需业务决策时提问。",
      ...(defects.length ? defects : [info.review.summary])].filter(Boolean).join("\n");
    await command("replan", { note });
    dismiss();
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
    return api(data.path + "/orchestration-execute", { submit_review: false, flow_digest: active?.digest });
  },
  halt: () => api(data.path + "/orchestration-pause", {}),
  review: () => api(data.path + "/execution-review", {}),
  reopen: () => api(data.path + "/execution-review/reopen", {}),
};
app.addEventListener("click", (e) => {
  const el = e.target.closest("button,[data-do]");
  if (!el || el.disabled) return;
  const d = el.dataset,
    action = d.do;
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
      planning: "tasks",
      confirmation: "tasks",
      checkpoint: "tests",
    }[d.step];
    if (findDocument(file)) return panel(file);
    return $("stage-" + d.step)?.scrollIntoView({ block: "start" });
  }
  if (!busy && ["directory", "iterate", "checkpoint", "gitRemote", "gitPublish"].includes(action))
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
      data.run.id + "-" + active.id + (["dag", "delta"].includes(active.id) ? ".json" : ".md"),
      documentText + diff,
      "text/plain",
    );
  }
  if (action === "inspect") {
    const id = stageOf(data.run, data.execution);
    if (id === "confirmation") return panel("tasks");
    if (id === "architecture") return panel("architecture");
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
    const target = Object.keys(phases[Number(d.phase)].stages)
      .map((k) => $("stage-" + k))
      .find(Boolean);
    if (mobile()) dismiss();
    target?.scrollIntoView({ behavior: "smooth", block: "start" });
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
  if (d.example !== undefined || d.answer) {
    input.value = d.answer
      ? [input.value, d.answer].filter(Boolean).join("\n")
      : examples[Number(d.example)][2];
    input.focus();
    sync();
    return;
  }
  if (Object.hasOwn(commands, action))
    transact(async () => {
      await commands[action]();
      if (["execute", "reopen", "halt"].includes(action)) runningUntil = Date.now() + 15000;
      if (["confirm", "start", "include", "delegate"].includes(action)) dismiss();
    });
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

function mountGitDeliveryLink(enabled) {
  if (!enabled || $("git-delivery-link") || !$("classic")) return;
  const delivery = document.createElement("a");
  delivery.id = "git-delivery-link";
  delivery.href = "./git-delivery.html";
  delivery.textContent = "Git 持续交付 ↗";
  $("classic").before(delivery);
}
api("/studio/definition", undefined, true).then((def) => {
  const hasCaps = def && typeof def.capabilities === "object" && def.capabilities !== null;
  mountGitDeliveryLink(hasCaps ? !!def.capabilities.git_delivery : location.port === "8015");
}).catch(() => {
  mountGitDeliveryLink(location.port === "8015");
});
