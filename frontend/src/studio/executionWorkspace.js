import { download } from "../shared/dom.js";
import { createApi } from "../shared/api.js";
import { mountAgentExecution } from "../features/orchestration/agentExecution.js";
import { mountReview } from "../features/review/reviewPanel.js";
import { makeWorkstreams } from "../features/orchestration/workstreams.js";
import { mountLegacyGraph } from "./legacyGraph.js";
import { documentTabsMarkup } from "./markdown.js";
import { mountOrchestrationFlow } from "../../built/orchestration-flow.js?v=20261208-v14";

export function mountExecutionWorkspace(root) {
  root.innerHTML = `<div class="execution-toolbar"><div class="execution-switch" role="group" aria-label="编排双层视图"><button type="button" data-view="blueprint">L1 蓝图配置</button><button type="button" data-view="packages">L2 实例追踪</button></div><span class="execution-summary" role="status"></span><div class="execution-launch"><button type="button" data-launch="demo">运行规则演示</button><button type="button" class="primary" data-launch="live">开始执行</button></div><button type="button" data-export-dsl title="导出 Workflow as Code JSON DSL">导出 DSL</button><button type="button" data-fullscreen-canvas aria-pressed="false" hidden>全屏沉浸</button><button type="button" data-expand-execution aria-expanded="false">展开无边幕布</button></div><p class="execution-feedback" role="alert" hidden></p><div class="rf-mount-host"></div><div class="legacy-graph-host" hidden></div><section class="execution-agent" aria-label="Agent 执行控制"></section><section class="execution-deliverables" aria-label="交付操作"></section><section class="execution-review" aria-label="验证与交付"></section><section class="execution-delivery-docs" aria-label="验证交付说明书"></section>`;
  const el = (s) => root.querySelector(s);
  const api = createApi({ mode: "http", base: "" });
  let context,
    run,
    view = "blueprint",
    flowHandle = null,
    agentState = { loading: false, error: "" };

  // 交付操作状态：源码导出 / 预览进程 / 真实 Git Diff 审查
  const deliverState = {
    release: null,
    releaseError: "",
    releaseRequest: 0,
    preview: null,
    previewLoading: false,
    previewError: "",
    review: null,
    reviewLoading: false,
    reviewError: "",
  };

  const agents = mountAgentExecution(el(".execution-agent"), (next, state) => {
    run = next;
    agentState = state;
    if (context) draw();
  });
  const review = mountReview(el(".execution-review"), refreshRelease);
  const scopeForTask = (task) =>
    makeWorkstreams(context.plan).groups.find((g) => g.task_ids.includes(task.id));

  const graph = mountLegacyGraph(el(".legacy-graph-host"), (task) => {
    if (!context) return;
    const found = scopeForTask(task);
    agents.setScope(found ?? null);
  });

  function updateToolbarControls() {
    const expanded = root.classList.contains("execution-expanded");
    const delivery = context?.stage === "delivery";
    const fsBtn = el("[data-fullscreen-canvas]");
    if (fsBtn) {
      const isFs = Boolean(document.fullscreenElement);
      fsBtn.hidden = delivery || !expanded;
      fsBtn.setAttribute("aria-pressed", String(isFs));
      fsBtn.textContent = isFs ? "退出全屏" : "全屏沉浸";
    }
    const dslBtn = el("[data-export-dsl]");
    if (dslBtn) dslBtn.hidden = delivery || !context?.dsl;
  }

  function renderDeliveryDocs() {
    const box = el(".execution-delivery-docs");
    if (!box) return;
    if (!context || context.stage !== "delivery") {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    const deliveryDocs = (context.documents ?? []).filter((d) => d.group === "delivery");
    if (!deliveryDocs.length) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.innerHTML = documentTabsMarkup(deliveryDocs, {
      runId: context.runId || "",
      activeDocId: context.activeDocTab || "completion_report",
      groupKey: "delivery",
      heading: "验证交付说明书与评审表（Markdown）",
      subtitle: "包含《项目完成情况说明书》《需求评审文档》《基础实验评审表》，支持预览、源码切换与下载 .md",
    });
  }

  // ---- 交付操作：源码导出 / 预览启停 / 真实 Git Diff 审查 ----
  const escapeHtml = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]
    );

  const deliverUrl = (path) =>
    `/studio/runs/${encodeURIComponent(context?.runId ?? "")}/${path}`;

  async function refreshRelease() {
    if (context?.stage !== "delivery" || context.readonly || !context.confirmed) return;
    const request = ++deliverState.releaseRequest;
    try {
      const result = await deliverRequest("release", "GET");
      if (request !== deliverState.releaseRequest) return;
      deliverState.release = result;
      deliverState.releaseError = "";
    } catch (error) {
      if (request !== deliverState.releaseRequest) return;
      deliverState.release = null;
      deliverState.releaseError = error.message;
    }
    renderDeliverables();
  }

  async function deliverRequest(path, method = "POST") {
    const res = await fetch(deliverUrl(path), { method });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  function downloadArchive() {
    if (!context?.runId) return;
    const link = document.createElement("a");
    link.href = deliverUrl("workspace-archive");
    link.download = `${context.runId}.zip`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  async function startPreview() {
    if (!context?.runId || deliverState.previewLoading) return;
    deliverState.previewLoading = true;
    deliverState.previewError = "";
    renderDeliverables();
    try {
      deliverState.preview = await deliverRequest("preview/start");
    } catch (err) {
      deliverState.previewError = err.message;
    } finally {
      deliverState.previewLoading = false;
      renderDeliverables();
    }
  }

  async function stopPreview() {
    if (!context?.runId) return;
    try {
      await deliverRequest("preview/stop");
      deliverState.preview = null;
    } catch (err) {
      deliverState.previewError = err.message;
    } finally {
      renderDeliverables();
    }
  }

  async function submitExecutionReview() {
    if (!context?.runId || deliverState.reviewLoading) return;
    deliverState.reviewLoading = true;
    deliverState.reviewError = "";
    renderDeliverables();
    try {
      deliverState.review = await deliverRequest("execution-review");
    } catch (err) {
      deliverState.reviewError = err.message;
    } finally {
      deliverState.reviewLoading = false;
      renderDeliverables();
    }
  }

  function renderDeliverables() {
    const box = el(".execution-deliverables");
    if (!box) return;
    const active = Boolean(context && context.stage === "delivery" && context.confirmed && !context.readonly);
    if (!active) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    const data = deliverState.release;
    const tests = data?.test;
    const outcome = value => value == null ? "待执行" : value ? "通过" : "失败";
    const releaseMarkup = data ? `<section aria-label="交付流水线">
      <h3>交付流水线</h3>
      <ol><li>构建 · ${outcome(tests?.build_passed ?? (data.exe ? true : null))}</li>
      <li>自动化测试 · ${outcome(tests?.smoke_passed ?? (tests ? tests.exit_code === 0 && tests.passed > 0 : null))}</li>
      <li>预发布 · ${data.candidate ? "候选包已就绪" : "暂无候选包"}</li>
      <li>正式发布 · ${data.approval ? "已放行" : "待放行"}</li></ol>
      ${data.commit_sha ? `<p>提交 <code>${escapeHtml(data.commit_sha)}</code></p>` : ""}
      ${data.exe ? `<p>EXE SHA-256 <code>${escapeHtml(data.exe.sha256)}</code></p>` : ""}
      ${data.candidate ? `<p>ZIP SHA-256 <code>${escapeHtml(data.candidate.sha256)}</code></p>
      <a href="${deliverUrl("release/candidate")}">下载候选版 ZIP</a>` : ""}
      ${data.approval ? `<p>批准人 ${escapeHtml(data.approval.reviewer)}</p>
      <a class="primary" href="${deliverUrl("release/published")}">下载正式版 ZIP</a>` : ""}
      ${tests ? `<details><summary>查看构建与测试日志</summary><pre>${escapeHtml([tests.stdout, tests.stderr].filter(Boolean).join("\n") || "无额外输出")}</pre></details>` : ""}
      </section>` : "";
    const pv = deliverState.preview;
    const previewBtn =
      pv && pv.url
        ? `<a class="deliver-preview-link" href="${escapeHtml(pv.url)}" target="_blank" rel="noopener noreferrer">▶ 打开预览 ${escapeHtml(pv.url)}</a>
           <button type="button" data-preview-stop>⏹ 停止预览</button>`
        : `<button type="button" data-preview-start ${deliverState.previewLoading ? "disabled" : ""}>${
            deliverState.previewLoading ? "启动中…" : "🚀 启动并预览"
          }</button>`;

    const health = pv && pv.health_ok === false ? `<span class="deliver-warn">健康检查未通过</span>` : "";

    box.innerHTML = `${releaseMarkup}
    ${deliverState.releaseError ? `<p class="deliver-error">${escapeHtml(deliverState.releaseError)}</p>` : ""}
    <div class="deliver-bar">
      ${data?.exe ? "" : '<button type="button" data-deliver-zip>下载完整源码 (.zip)</button>'}
      <button type="button" data-refresh-release>刷新交付状态</button>
      ${previewBtn}
      <button type="button" data-review-submit ${deliverState.reviewLoading ? "disabled" : ""}>${
        deliverState.reviewLoading ? "提交中…" : "一键提交真实 Git Diff 审查"
      }</button>
      ${health}
    </div>
    ${deliverState.previewError ? `<p class="deliver-error">预览：${escapeHtml(deliverState.previewError)}</p>` : ""}
    ${deliverState.reviewError ? `<p class="deliver-error">审查：${escapeHtml(deliverState.reviewError)}</p>` : ""}
    ${
      deliverState.review
        ? `<details class="deliver-review" open><summary>真实 Git Diff 审查结果</summary><pre>${escapeHtml(
            JSON.stringify(deliverState.review, null, 2)
          )}</pre></details>`
        : ""
    }`;
  }

  function renderReactFlow() {
    const host = el(".rf-mount-host");
    if (!host || !context || context.stage === "delivery" || view === "graph") return;
    const props = {
      view,
      plan: context.plan,
      execution: context.execution,
      validation: context.validation,
      dsl: context.dsl,
      run,
      runId: context.runId,
      readonly: context.readonly,
      expanded: root.classList.contains("execution-expanded"),
      onDslUpdated: (nextDsl) => {
        if (context) {
          context.dsl = nextDsl;
          context.onDslUpdated?.(nextDsl);
          draw();
        }
      },
      onSelectGroupScope: (group) => agents.setScope(group),
      onChangeView: (nextView) => {
        view = nextView;
        draw();
      },
    };
    if (!flowHandle) {
      flowHandle = mountOrchestrationFlow(host, props);
    } else {
      flowHandle.update(props);
    }
  }

  function setExpanded(expanded) {
    root.classList.toggle("execution-expanded", expanded);
    document.body.classList.toggle("execution-canvas-open", expanded);
    if (!expanded && document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    }
    el("[data-expand-execution]").setAttribute("aria-expanded", String(expanded));
    el("[data-expand-execution]").textContent = expanded ? "收起幕布" : "展开无边幕布";
    updateToolbarControls();
    renderReactFlow();
  }
  function collapse() {
    setExpanded(false);
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !document.fullscreenElement) collapse();
  });
  document.addEventListener("fullscreenchange", () => {
    updateToolbarControls();
    renderReactFlow();
  });

  function draw() {
    const { plan, execution, stage, readonly, confirmed } = context;
    const delivery = stage === "delivery";
    const fanoutState = context.dsl?.fanout_state;
    const executionLaneCount = fanoutState?.execution_lane_count ?? 0;
    const fanoutCompleted = Boolean(fanoutState?.completed || executionLaneCount);
    const fanoutCount = executionLaneCount || (fanoutState?.fanout_count ?? 0);
    if (view === "graph") view = fanoutCompleted ? "packages" : "blueprint";
    if (!fanoutCompleted && view === "packages") view = "blueprint";
    el(".execution-toolbar").hidden = delivery;
    el(".execution-switch").hidden = delivery;
    el("[data-expand-execution]").hidden = delivery;
    el(".rf-mount-host").hidden = delivery;
    el(".legacy-graph-host").hidden = true;
    el(".execution-agent").hidden = delivery || readonly || !confirmed;
    el(".execution-review").hidden = !delivery || readonly || !confirmed;
    el(".execution-launch").hidden = delivery || readonly || !confirmed || Boolean(run && run.status !== "done");
    updateToolbarControls();
    root.querySelectorAll("[data-launch]").forEach((b) => {
      b.disabled = el(`[data-run="${b.dataset.launch}"]`).disabled;
    });
    root.querySelectorAll("[data-view]").forEach((b) => {
      if (b.dataset.view === "packages") {
        b.disabled = !fanoutCompleted;
        b.textContent = fanoutCompleted ? `L2 实例追踪（${fanoutCount} 泳道）` : "L2 实例追踪（待扇出）";
        b.title = fanoutCompleted
          ? "切换至 L2 实例追踪泳道视图"
          : "请先在 L1 蓝图解析详细设计文档并触发动态扇出";
      } else if (b.dataset.view === "graph") {
        b.disabled = execution.compiled === false;
      }
      b.setAttribute("aria-pressed", String(b.dataset.view === view));
    });
    const error = agentState.error || run?.error || "";
    el(".execution-feedback").hidden = delivery || readonly || !error;
    el(".execution-feedback").textContent = error;
    el(".execution-summary").textContent =
      agentState.loading && !readonly
        ? "正在连接执行服务…"
        : readonly
          ? "历史只读 · 不加载当前执行状态，不提供执行操作。"
          : !confirmed
            ? "请先确认计划，再启动执行。"
            : delivery
              ? "提交开发产物与代码差异，完成自动审查、评审表交付与人工放行。"
              : run
                ? `LangGraph · ${{ running: "并行泳道执行中", paused: "已暂停", failed: "执行失败", done: "批次已完成" }[run.status] ?? run.status}`
                : fanoutCompleted
                  ? `LangGraph 已扇出 ${fanoutCount} 条泳道 · 支持 L1 蓝图 ↔ L2 实例追踪自由切换`
                  : "LangGraph 状态机就绪 · 请先在 L1 蓝图解析详细设计文档并动态扇出业务泳道";
    renderDeliveryDocs();
    renderDeliverables();
    if (!delivery) {
      if (view === "graph") graph.update(plan, execution, run);
      else renderReactFlow();
    }
  }

  root.addEventListener("click", (e) => {
    if (e.target.closest("[data-fullscreen-canvas]") && context) {
      if (document.fullscreenElement) {
        document.exitFullscreen().catch(() => {});
      } else {
        root.requestFullscreen?.().catch(() => {});
      }
      return;
    }

    if (e.target.closest("[data-export-dsl]") && context?.dsl) {
      download(`${context.runId || "workflow"}-orchestration-dsl.json`, JSON.stringify(context.dsl, null, 2));
      return;
    }

    if (e.target.closest("[data-refresh-release]")) {
      refreshRelease();
      return;
    }
    if (e.target.closest("[data-deliver-zip]")) {
      downloadArchive();
      return;
    }
    if (e.target.closest("[data-preview-start]")) {
      startPreview();
      return;
    }
    if (e.target.closest("[data-preview-stop]")) {
      stopPreview();
      return;
    }
    if (e.target.closest("[data-review-submit]")) {
      submitExecutionReview();
      return;
    }

    const b = e.target.closest(".execution-toolbar button");
    if (!b || !context) return;
    if (b.dataset.view) {
      if (b.dataset.view === "packages" && !context.dsl?.fanout_state?.completed &&
          !context.dsl?.fanout_state?.execution_lane_count) return;
      view = b.dataset.view;
      draw();
    }
    if (b.dataset.launch) {
      el(`[data-run="${b.dataset.launch}"]`).click();
      root.querySelectorAll("[data-launch]").forEach((btn) => (btn.disabled = true));
    }
    if (b.hasAttribute("data-expand-execution")) setExpanded(!root.classList.contains("execution-expanded"));
  });

  return {
    update(next) {
      const key = next ? `${next.runId}:${next.plan.plan_id}:${next.plan.revision}:${next.readonly}` : null;
      const enteredDelivery = next?.stage === "delivery" && (context?.stage !== "delivery" || context.key !== key);
      if (enteredDelivery || next?.stage !== "delivery") {
        deliverState.releaseRequest++;
        deliverState.release = null;
        deliverState.releaseError = "";
      }
      if (key !== context?.key) {
        run = null;
        const params = new URLSearchParams(location.search);
        view = next?.runId === params.get("run") && params.get("level") === "l2" ? "packages" : "blueprint";
        graph.reset();
        deliverState.preview = null;
        deliverState.previewError = "";
        deliverState.review = null;
        deliverState.reviewError = "";
      }
      context = next ? { ...next, key } : null;
      root.hidden = !context;
      if (!context || context.stage !== "execution") collapse();
      agents.update(api, context?.confirmed && !context.readonly ? context.plan : null);
      review.update(api, context?.confirmed && !context.readonly && context.stage === "delivery" ? context.plan : null);
      if (context) draw();
      if (enteredDelivery) refreshRelease();
    },
  };
}
