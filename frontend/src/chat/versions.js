import { escapeHtml as h } from "../shared/dom.js";
import { icon } from "./icons.js";
import { stageOf, phaseOf, dependencies } from "./workflow.js";
import { graph } from "./artifacts.js";

export function routeBar({ run, execution, plan }, runs = [], templates = []) {
  if (!run) return "";
  const current = stageOf(run, execution);
  const history = runs
    .filter((r) => (r.project_id || r.id) === (run.project_id || run.id))
    .sort((a, b) => b.version - a.version);
  const path = run.workspace || execution?.blackboard?.workspace_root;
  const show = phaseOf(current, run) >= 1;
  const v3 = run.design_flow === "v3";
  const nav = v3 ? ["architecture", "detailed_design", "planning", "execution"] : ["architecture", "planning", "execution"];
  const index =
    current === "delivery"
      ? nav.length
      : current === "confirmation"
        ? nav.indexOf("planning")
        : current === "checkpoint"
          ? nav.indexOf("execution")
          : nav.indexOf(current);
  const blocked =
    ["failed", "awaiting_approval", "paused"].includes(execution?.status) ||
    ["failed", "needs_resolution", "needs_input", "paused"].includes(run.status);
  const names = v3 ? ["逻辑架构", "工程详细设计", "任务计划", "L1 / L2 编排执行"] : ["系统架构", "任务计划", "L1 / L2 编排执行"];
  const steps = nav
    .map((id, i) => {
      const status =
        i < index
          ? "已完成"
          : i > index
            ? "待开始"
            : blocked
              ? "待处理"
              : current === "checkpoint"
                ? "待审查"
                : current === "confirmation" || run.status === "awaiting_confirmation"
                  ? "待确认"
                  : (id === "execution" && !execution) || run.status === "ready"
                    ? "待启动"
                    : "进行中";
      return `<button data-step="${id}" class="${i < index ? "finished" : i === index ? "here" : ""}" ${i > index ? "disabled" : ""}>
      <i>${i < index ? icon("check") : i + 1}</i><span>${names[i]}<small>${status}</small></span></button>`;
    })
    .join("");
  const tpl = run.project_template;
  const tplLocked = !!execution || tpl?.status === "frozen";
  const tplHtml = tpl?.template_id
    ? (() => {
        const pct = typeof tpl.confidence === "number" ? `${Math.round(tpl.confidence * 100)}%` : "";
        const srcLabel =
          tpl.selection_source === "human_override"
            ? "手动"
            : tpl.selection_source === "router_llm"
              ? `语义路由 ${pct}`
              : `自动路由 ${pct}`;
        const badgeCls = tpl.low_confidence && !tplLocked ? "tpl-badge tpl-low" : "tpl-badge";
        const tip = `${tpl.reason || ""}${tplLocked ? "（执行已启动，模板已冻结）" : "（可点击下拉框随时切换模板）"}`;
        const opts = (templates.length
          ? templates
          : [{ id: tpl.template_id, name: tpl.template_name || tpl.template_id, runtime_backend: tpl.runtime_backend }]
        )
          .map(
            (t) =>
              `<option value="${h(t.id)}" ${t.id === tpl.template_id ? "selected" : ""}>${h(t.name)}</option>`,
          )
          .join("");
        return `<span class="${badgeCls}" title="${h(tip)}"><select id="switch-template" aria-label="切换项目编排模板" ${tplLocked ? "disabled" : ""}>${opts}</select><small>${tplLocked ? "已冻结" : h(srcLabel.trim())}</small></span>`;
      })()
    : "";
  return `<div class="tools-line"><select id="switch-version" aria-label="切换项目版本">${(history.length && history.some((r) => r.id === run.id) ? history : [run]).map((r) => `<option value="${h(r.id)}" ${r.id === run.id ? "selected" : ""}>V1.${r.version || 0}</option>`).join("")}</select>
    ${tplHtml}
    ${v3 ? `<span class="rule-chip">V3 设计流程</span>` : ""}
    ${run.iteration ? `<button data-file="delta">${icon("graph")}增量 DAG</button>` : ""}
    <button class="dir" data-do="directory" title="${h(path || "选择工作目录")}">${icon("folder")}<span>${h(path || "选择工作目录")}</span></button>
    ${show && (!v3 || plan) ? `<div class="levels"><button data-level="l1">L1 蓝图</button><button data-level="l2">L2 泳道</button></div><button data-do="openPolicy" title="查看与编辑项目规则与验收标准">${icon("qa")}项目规则</button>` : ""}
    ${current === "delivery" && (execution.report.exe || run.detailed_design?.target_stack?.backend === "fastapi" || run.detailed_design?.engineering_v2) ? `<button class="iterate" data-do="iterate">${icon("plus")}新迭代</button>` : ""}</div>
    ${show ? `<nav class="milestones">${steps}</nav>` : ""}`;
}

export function deltaPlan({ run, plan }) {
  const { tasks, regression } = run.iteration.delta;
  const ids = new Set([...tasks, ...regression]);
  return {
    ...plan,
    tasks: plan.tasks
      .filter((t) => ids.has(t.id))
      .map((t) => ({
        ...t,
        title: (tasks.includes(t.id) ? "修改 · " : "回归 · ") + t.title,
        depends_on: dependencies(t)
          .filter((id) => ids.has(id))
          .map((task_id) => ({ task_id })),
      })),
  };
}
export function deltaView(data, selected, compact = false) {
  const { change, baseline, parent, delta } = data.run.iteration;
  return `<div class="delta"><button data-run="${h(parent)}">${icon("back")} 基线 ${h(baseline.slice(0, 9))}</button>
    <h3>${h(change)}</h3><p>${h(delta.summary)}</p><p>${delta.tasks.length} 项修改 · ${delta.regression.length} 项下游回归 · ${delta.reused.length} 个工作包复用</p>
    <details><summary>修改文件与复用范围</summary>${delta.files.map((f) => `<p>${h(f)}</p>`).join("")}<p>复用 ${h(delta.reused.join("、") || "无")}</p>
    <p>下游只读回归复用基线代码，最终执行集成构建与冒烟测试。</p></details></div>${graph(deltaPlan(data), selected, compact)}`;
}

// The DSL endpoint merges node patches. An absent key keeps the saved value;
// explicit null clears a previously selected worker. Never send null on every
// untouched lane or serialize this select as a numeric token / budget field.
export function configurationPatch(fields) {
  const nodes = Object.create(null);
  for (const field of fields) {
    if (field.disabled || field.matches?.(":disabled")) continue;
    const id = field.dataset.node;
    let value;
    if (["coding_worker", "coding_worker_default"].includes(field.name)) {
      if (field.value === (field.dataset.saved || "")) continue;
      value = field.value || null;
    } else {
      value = field.type === "checkbox" ? field.checked : field.valueAsNumber;
    }
    (nodes[id] ??= Object.create(null))[field.name] = value;
  }
  return nodes;
}

function executorField(id, tasks, saved, capability, globalDefault) {
  const implemented = tasks.some(t => !["verification", "integration"].includes(t.kind)
    && (t.target_files || []).some(p => !(t.test_files || []).includes(p)));
  if ((!implemented || capability?.host_lanes?.includes(id)) && !saved) return '<p>此工作包没有可写的实现任务，不设置代码执行器。</p>';
  const unsupported = capability?.unsupported_lanes?.[id];
  const options = [["", "继承全局执行器"], ["legacy", "单独使用原执行器（覆盖全局）"]];
  const inherited = globalDefault === "codex_workspace" ? "Codex 工作区" : "原执行器";
  // Old WP2 pilot is a different backend. Do not rewrite it just because the
  // user opened/saved this form; do not offer it for unrelated work packages.
  if (id === "WP2" && saved === "cli") options.push(["cli", "原 WP2 CLI 试点"]);
  if ((implemented && !unsupported) || saved === "codex_workspace") options.push(["codex_workspace", "Codex CLI（隔离工作区）"]);
  if (saved && !options.some(([key]) => key === saved)) options.push([saved, "已保存的执行器：" + saved]);
  return `<label>代码执行器<select name="coding_worker" data-node="${h(id)}" data-saved="${h(saved || "")}">
    ${options.map(([key, label]) => `<option value="${h(key)}" ${key === (saved || "") ? "selected" : ""}>${h(label)}</option>`).join("")}
    </select></label><p>全局设置：${h(inherited)}${unsupported ? " · 此泳道不支持 Codex 工作区：" + h(unsupported) : ""}</p>`;
}

export function capabilityMessage(result) {
  if (!result) return "<p>CLI 环境尚未检查。保存设置不代表已具备执行条件。</p>";
  const reasons = {disabled:"服务端功能未启用", isolation_unavailable:"原生工作区隔离不可用", cli_unavailable:"Codex CLI 不可用", auth_required:"CLI 尚未认证", baseline:"验收基线不满足"};
  return `<p class="${result.available === true ? "design-muted" : "problem"}">${result.available === true ? "CLI 环境探针通过（不调用模型）" : "CLI 环境不可用：" + h(reasons[result.reason] || result.reason || "原因未提供")}</p>
    <p>支持的实现包：${h((result.eligible_lanes || []).join("、") || "无")}；宿主专属验收包：${h((result.host_lanes || []).join("、") || "无")}。</p>
    ${Object.keys(result.unsupported_lanes || {}).length ? "<p>不能迁移到工作区的实现包需要重新规划，或在 L2 显式使用原执行器：</p>" + Object.entries(result.unsupported_lanes).map(([id,reason])=>`<p><b>${h(id)}</b> · ${h(reason)}</p>`).join("") : ""}`;
}

export function configuration({ run, plan, execution, codexCapability }, level) {
  const cfg = run.orchestration_config || {},
    locked = !!execution;
  const opts = execution?.options || {};
  const defaults = {
    token_budget: 16000,
    max_retries: 2,
    timeout: 60,
    parallelism: 4,
    model_parallelism: 4,
    repair_parallelism: 2,
    early_development: false,
    qa_budget: 3,
    ...cfg["BP-PARSE"],
    ...cfg["BP-FANOUT"],
    ...opts,
  };
  const field = (id, key, label, min, max) =>
    `<label>${label}<input type="number" name="${key}" data-node="${h(id)}" min="${min}" max="${max}" required value="${h(opts.lane_config?.[id]?.[key] ?? cfg[id]?.[key] ?? defaults[key])}"></label>`;
  const global = level === "l1";
  const globalDefault = (locked ? opts.coding_worker_default : cfg["BP-FANOUT"]?.coding_worker_default) || "legacy";
  const globalSetting = `<h3>实现代码的全局执行器</h3><label>执行器默认值<select name="coding_worker_default" data-node="BP-FANOUT" data-saved="${h(globalDefault)}">
    <option value="legacy" ${globalDefault === "legacy" ? "selected" : ""}>保留原执行器</option>
    <option value="codex_workspace" ${globalDefault === "codex_workspace" ? "selected" : ""}>Codex CLI（隔离工作区）</option>
    </select></label>
    <p>作用于支持的实现工作包。L2 的单独设置优先；纯验收工作包由 Studio 宿主验证，不交给 CLI。无法执行的实现工作包会报阻塞，不会自动回退。</p>`;
  const capability = locked ? "" : `<div id="codex-capability" role="status">${capabilityMessage(codexCapability)}</div>
    ${!locked ? '<button type="button" data-do="checkCodexCapability">重新检查 CLI 环境</button>' : ""}`;
  const lanes = (plan?.workstreams || [])
    .map((w, i) => {
      const reused = run.iteration?.delta.reused.includes(w.id);
      const tasks = plan.tasks.filter((t) =>
        (execution?.options?.flow?.lanes?.[w.id]?.tasks || w.task_ids).includes(t.id),
      );
      const lane = execution?.lanes?.[w.id];
      const executor = (locked ? opts.lane_config?.[w.id] : cfg[w.id])?.coding_worker;
      return `<details ${!i ? "open" : ""}><summary>${h(w.id)}　${h(w.title || "工作包")} <small>${reused ? "基线复用" : lane?.status === "merged" ? "已合并" : tasks.length + " 项"}</small></summary>
      ${tasks.map((t) => `<p>${h(t.id)} · ${h(t.title)}</p>`).join("")}
      ${reused ? "" : executorField(w.id, tasks, executor, codexCapability, globalDefault) + field(w.id, "max_retries", "生成重试次数", 0, 5) + field(w.id, "token_budget", "上下文预算", 256, 16000)}
    </details>`;
    })
    .join("");
  return `<div class="cfg">
    <div class="levels"><button data-level="l1" class="${global ? "selected" : ""}">L1 全局蓝图</button><button data-level="l2" class="${!global ? "selected" : ""}">L2 工作包泳道</button></div>
    <p>${locked ? "本版已启动，以下是执行时的配置。新版本确认执行前可调整。" : "设置随当前版本保存，在启动编排时生效。"}</p>
    <form id="cfg-form"><fieldset ${locked ? "disabled" : ""}>${
      global
        ? `${globalSetting}${capability}<h3>上下文与调度</h3>${field("BP-PARSE", "token_budget", "默认上下文预算", 256, 16000)}${field("BP-FANOUT", "parallelism", "同时运行的工作包", 1, 4)}${field("BP-FANOUT", "max_retries", "默认生成重试次数", 0, 5)}
       ${field("BP-FANOUT", "model_parallelism", "同时调用模型的上限", 1, 16)}
       ${field("BP-FANOUT", "repair_parallelism", "同时修复的独立验收项", 1, 4)}
       <label><input type="checkbox" name="early_development" data-node="BP-FANOUT" ${defaults.early_development ? "checked" : ""}>快检后提前开发</label>
       <p>有空闲名额时提前生成低风险下游草稿。上游验收通过后才写入，过期草稿会丢弃，可能增加模型用量。</p>
       <h3>集成验证</h3>${field("BP-FANOUT", "timeout", "验证超时（秒）", 1, 300)}${field("BP-FANOUT", "qa_budget", "QA 自动返工上限", 0, 3)}
       <p>从 0 到 3 次。编译或冒烟失败后保留证据，仅修复允许范围内的实现。无法安全修改时转人工。</p>`
        : lanes ? `${capability}<p>工作包执行器与模型选择是两项设置。选择 Codex 工作区只表示指定执行方式，不代表已运行或通过验收；请以独立测试报告为准。</p>${lanes}` : "<p>任务图谱生成后，这里将显示可配置的工作包。</p>"
    }
    </fieldset>
    ${!locked && (global || lanes) ? '<button class="primary">保存编排配置</button>' : ""}<p role="status" id="config-status"></p></form>
    <div class="actions">${plan ? '<button class="secondary" data-file="dag">查看完整 DAG</button>' : ""}
    </div>
  </div>`;
}
