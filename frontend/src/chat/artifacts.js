import { escapeHtml as h } from "../shared/dom.js";
import { renderMarkdown } from "../studio/markdown.js";
import { dependencies, layers, stagesFor, phasesFor } from "./workflow.js";
import { icon } from "./icons.js";
import { renderLogicalDesign, renderEngineeringPreview } from "./design.js";

export function fileCard(doc) {
  return `<button class="file" data-file="${h(doc.id)}"><span class="glyph ${doc.icon === "file" ? "" : doc.icon}">${icon(doc.icon)}</span>
    <span><b>${h(doc.name)}</b><small>${h(doc.hint)}</small></span>${icon("right")}</button>`;
}

export function library(docs, run) {
  if (!run) return `<div class="empty">${icon("folder")}发送需求后，项目文档和编排图会保存在这里。</div>`;
  return phasesFor(run)
    .map((p) => {
      const items = docs.filter((d) => Object.hasOwn(p.stages, d.stage));
      return `<section class="group"><h3>${p.name}<span>${items.length}</span></h3>
      ${items.map(fileCard).join("") || "<small>暂无产物</small>"}</section>`;
    })
    .join("");
}

const bullet = (items) => (items || []).map((x) => "- " + x).join("\n");
const json = (data) => "```json\n" + JSON.stringify(data, null, 2) + "\n```";
const decisions = { accepted: "采纳", rejected: "不采纳", needs_evidence: "待补充依据" };
const names = { quality: "代码质量", logic: "业务逻辑", dependencies: "依赖检查" };

function architecture(info) {
  const draft = info.draft;
  const topics = info.architecture_topics || [];
  const results = draft.decisions || [];
  const posts = info.discussion || [];
  const parts = ["# 系统架构方案", draft.summary];
  for (const topic of topics) {
    parts.push("## " + topic.question);
    for (const post of posts.filter((p) => p.role.topic_id === topic.id)) {
      const decision = results.find((d) => d.proposal_id === post.id);
      parts.push(
        "### " + post.role.name + " · " + (decisions[decision?.disposition] || "讨论中"),
        post.summary,
        decision?.reason || "",
      );
    }
  }
  for (const m of draft.spec.modules || [])
    parts.push("## " + m.id + " " + (m.name || "模块职责"), m.responsibility);
  for (const item of draft.spec.design_items || []) parts.push("### " + item.id, item.description);
  return parts
    .concat(["## 约束", bullet((draft.spec.constraints || []).map((c) => c.detail || c))])
    .join("\n\n");
}
function taskText(task) {
  return [
    "## " + task.title,
    task.description,
    "**任务编号**　" + task.id + "　·　" + task.role,
    "**前置依赖**　" + (dependencies(task).join("、") || "无"),
    ...(task.target_files?.length ? ["**交付文件**", bullet(task.target_files)] : []),
    ...(task.acceptance?.length ? ["**验收条件**", bullet(task.acceptance)] : []),
  ].join("\n\n");
}
export function reportText(doc, { run, plan, execution, review, release }) {
  if (doc.id === "input") {
    const b = run.input_brief;
    return [
      "# 项目简报",
      b.summary,
      "## 原始需求",
      run.source,
      "## 事实依据",
      bullet(b.confirmed_facts?.map((f) => f.quote)),
      "## 假设",
      bullet(b.assumptions),
      "## 待讨论",
      bullet(b.open_questions),
    ].join("\n\n");
  }
  if (doc.id === "architecture") return run.design_flow === "v3" && run.stages.architecture?.draft?.architecture ? JSON.stringify(run.stages.architecture.draft.architecture, null, 2) : architecture(run.stages.architecture);
  if (doc.id === "logical_design") return JSON.stringify(run.logical_design, null, 2);
  if (doc.id === "engineering_preview") return JSON.stringify(run.design_preview, null, 2);
  if (doc.id === "tasks") return ["# 任务计划", ...plan.tasks.map(taskText)].join("\n\n");
  if (doc.id === "lanes")
    return [
      "# 工作包执行记录",
      ...Object.values(execution.lanes).flatMap((lane) => [
        "## " + lane.title + " · " + lane.status,
        ...lane.tasks.flatMap((t) => ["### " + t.title + " · " + t.status, json(t.test_summary)]),
      ]),
    ].join("\n\n");
  if (doc.id === "tests") {
    const r = execution.report;
    const obs = execution.observability;
    const st = obs?.stages;
    const mt = obs?.metrics;
    const trace = obs?.traceability || [];
    const manifest = release?.manifest;
    const liveLabel =
      st?.live_integration_passed === true
        ? "真实联调通过"
        : st?.live_integration_passed === false
          ? "真实联调未通过"
          : "真实联调未配置";
    const approvalLabel = release?.approval || st?.published
      ? "已人工审批放行"
      : st?.awaiting_human_approval
        ? "等待人工审批"
        : "未进入放行";
    return [
      "# 构建与测试报告",
      r.passed ? "集成测试通过" : "集成测试未通过",
      "**提交**　" + r.commit_sha,
      ...(st
        ? [
            "## 四态验收总览",
            bullet([
              `构建：${st.build_passed ? "通过" : "未通过"}`,
              `模拟/本地联调：${st.mock_integration_passed ? "通过" : "未通过"}`,
              `真实联调：${liveLabel}`,
              `审批状态：${approvalLabel}`,
              ...(st.modes_covered?.length ? [`覆盖模式：${st.modes_covered.join("、")}`] : []),
            ]),
          ]
        : []),
      ...(mt
        ? [
            "## 可观测性指标",
            bullet([
              `平台失败：${mt.platform_failures} · 模型失败：${mt.model_failures}`,
              `人工接管：${mt.human_interventions}（人工修改 ${mt.human_edits}） · 自动重试：${mt.retries}`,
              `检查耗时：${mt.check_duration_seconds ?? 0}s${mt.total_duration_seconds != null ? ` · 总耗时：${mt.total_duration_seconds}s` : ""}`,
              `模型调用：${mt.model_calls} · Token：${mt.total_tokens ?? mt.reported_total_tokens ?? "未知"}${mt.estimated_cost_usd != null ? ` · 估算成本：$${mt.estimated_cost_usd}` : ""}`,
            ]),
          ]
        : []),
      ...(manifest
        ? [
            "## 交付清单（release-manifest）",
            bullet([
              `交付模式：${manifest.delivery_mode || "source_only"}`,
              `清单摘要：${manifest.manifest_digest || release?.manifest_digest || "—"}`,
              `环境模式：${manifest.environment_mode || manifest.profile || "local"}`,
              ...(manifest.migrations?.length
                ? [`迁移版本：${manifest.migrations.map((m) => `${m.resource}:${m.version || m.order}`).join("、")}`]
                : []),
              ...(manifest.platform_packaging_required?.length
                ? [
                    `仍需平台侧打包：${manifest.platform_packaging_required.map((p) => `${p.component_id}（${p.adapter}）`).join("、")}`,
                  ]
                : ["平台侧打包：全部端均可在当前环境构建"]),
            ]),
          ]
        : []),
      ...(execution.regressions?.length ? ["## 里程碑累计回归", bullet(execution.regressions.map(m =>
        [m.id, m.required.length + " 项", m.commit_sha].join(" · ")))] : []),
      ...(r.route ? ["## 失败分派", [r.route.owner, ...(r.route.owners || []), r.route.check_id].filter(Boolean).join(" · ")] : []),
      "## 冒烟测试",
      bullet(r.smoke_scenarios.map((s) => (s.passed ? "通过 · " : "失败 · ") + s.name)),
      ...(r.checks?.length ? ["## 验收证据",bullet(r.checks.map(c =>
        [c.check_id, c.status, c.mode, c.driver, c.duration != null ? c.duration + "s" : ""].filter(Boolean).join(" · ")))] : []),
      ...(trace.length
        ? [
            "## 需求下钻追溯",
            ...trace.flatMap((req) => [
              `### ${req.id}${req.required ? "（必选）" : ""}`,
              ...(req.workstreams?.length
                ? [
                    "**工作包**",
                    bullet(req.workstreams.map((w) => `${w.id} ${w.title} · ${w.status}（重试 ${w.retries} / 接管 ${w.interventions}）`)),
                  ]
                : []),
              ...(req.scenarios?.length
                ? [
                    "**场景与证据**",
                    bullet(req.scenarios.map((sc) => `${sc.check_id} · ${sc.status} · ${sc.mode || "local"}${sc.driver ? " · " + sc.driver : ""}`)),
                  ]
                : []),
              ...(req.repairs?.length
                ? [
                    "**修复与规则记录**",
                    bullet(
                      req.repairs.map(
                        (rp) =>
                          `${rp.source} · ${rp.lane || ""}${rp.rule_ids?.length ? " [" + rp.rule_ids.join(",") + "]" : ""} · ${rp.summary || ""}`,
                      ),
                    ),
                  ]
                : []),
            ]),
          ]
        : []),
      "## 构建日志",
      json(r.test_summary),
      "## QA 自动返工",
      ...(execution.task_steps?.length?["## L2 任务执行顺序", ...execution.task_steps.map(t=>"- "+t.lane+" · "+t.task+" · "+(t.step==="generate"?"生成 "+t.files.join("、"):"验证"))]:[]),
      execution.lane_failures?.length ? json(execution.lane_failures) : "工作包无失败记录",
      execution.qa?.length ? json(execution.qa) : "集成阶段无自动返工记录",
      ...(r.exe ? ["## EXE · SHA-256", r.exe.sha256] : []),
      ...(release?.candidate ? ["## ZIP · SHA-256", release.candidate.sha256] : []),
      ...(release?.last_rebuild ? ["## 干净目录复建复验", json(release.last_rebuild)] : []),
      ...(release?.approval ? ["## 正式放行", json(release.approval)] : []),
    ].join("\n\n");
  }
  if (doc.id === "diff") {
    const current = review?.current;
    const same = current?.commit_sha === execution.report.commit_sha && !review?.stale;
    return [
      "# Git 变更审查",
      execution.report.commit_sha,
      same ? current.status : "等待当前提交的审查",
      ...Object.entries(same ? current.checks || {} : {}).flatMap(([key, attempts]) => {
        const a = attempts.at(-1);
        return [
          "## " + (names[key] || key),
          a?.note,
          bullet(a?.findings?.map((f) => f.severity + " · " + f.message + " " + (f.evidence || ""))),
        ];
      }),
      same && current.decision ? json(current.decision) : "",
    ].join("\n\n");
  }
  return null;
}

export function graph(plan, selected, compact = true) {
  const rows = layers(plan.tasks);
  const active = plan.tasks.find((t) => t.id === selected) || rows[0][0];
  const count = Math.max(...rows.map((r) => r.length));
  const horizontal = compact && count > rows.length;
  const across = compact ? 46 : 180,
    depth = compact ? 76 : 110,
    size = compact ? 32 : 64;
  const width = horizontal ? rows.length * depth : count * across,
    height = horizontal ? count * across : rows.length * depth;
  const positions = new Map();
  rows.forEach((row, i) =>
    row.forEach((task, j) => {
      positions.set(task.id, {
        x: ((count - row.length) / 2 + j + 0.5) * across,
        y: (depth - size) / 2 + i * depth,
      });
    }),
  );
  const nodes = [],
    edges = [];
  for (const [index, t] of plan.tasks.entries()) {
    const { x, y } = positions.get(t.id);
    for (const id of dependencies(t)) {
      const src = positions.get(id);
      const color = t === active || id === active.id ? "#5362ed" : "#b3bcd5";
      // Route long edges around intervening cards.
      const path =
        y - src.y > depth
          ? `M${src.x} ${src.y + size}v12H${src.x + across / 2}V${y - 20}H${x}V${y - 5}`
          : `M${src.x} ${src.y + size}C${src.x} ${y - 21} ${x} ${y - 25} ${x} ${y - 5}`;
      edges.push(
        `<path d="${path}" stroke="${color}" fill="none" stroke-width="1.5"/><path d="M${x - 4} ${y - 7}h8l-4 6z" fill="${color}"/>`,
      );
    }
    const label = compact
      ? String(index + 1).padStart(2, "0")
      : `<small>${h(t.id)}</small><b>${h(t.title)}</b>`;
    nodes.push(
      `<button data-task="${h(t.id)}" class="node ${t === active ? "selected" : ""}" title="${h(t.id + " · " + t.title)}" aria-pressed="${t === active}" style="left:${horizontal ? y : x - (compact ? 16 : 80)}px;top:${horizontal ? x - 16 : y}px">${label}</button>`,
    );
  }
  const wp = plan.workstreams?.find((w) => w.task_ids?.includes(active.id));
  return `<div class="graphbar"><span>${plan.tasks.length} 项任务 · ${rows.length} 层依赖</span><button data-do="layout">${compact ? "显示名称" : "紧凑视图"}</button></div>
    <div class="diagram ${compact ? "compact" : ""}"><div style="width:${width}px;height:${height}px;margin:auto;position:relative">
    <svg width="${width}" height="${height}" aria-hidden="true"><g transform="${horizontal ? "matrix(0 1 1 0 0 0)" : ""}">${edges.join("")}</g></svg>${nodes.join("")}</div></div>
    <small class="selection">任务 ${plan.tasks.indexOf(active) + 1} ${wp ? " · " + h(wp.title || wp.id) : ""}</small>
    <article class="document">${renderMarkdown(taskText(active))}</article>`;
}
export function panelBar(doc) {
  return `${doc ? '<button class="icon" data-do="outputs" title="产物列表">' + icon("back") + "</button>" : icon("folder")}
    <b>${h(doc?.name || "项目产物")}</b>
    ${doc ? '<button class="icon" data-do="download" title="下载">' + icon("download") + "</button>" : ""}
    <button class="icon enlarge" data-do="wide" title="切换宽度">${icon("expand")}</button>
    <button class="icon" data-do="dismiss" title="关闭">${icon("close")}</button>`;
}
function renderTestsReport(doc, { run, execution, release }) {
  const r = execution.report;
  const obs = execution.observability;
  const st = obs?.stages;
  const mt = obs?.metrics;
  const trace = obs?.traceability || [];
  const manifest = release?.manifest;
  const packReq = release?.platform_packaging_required || manifest?.platform_packaging_required || [];
  const liveLabel =
    st?.live_integration_passed === true
      ? "真实联调通过"
      : st?.live_integration_passed === false
        ? "真实联调未通过"
        : "真实联调未配置";
  const approved = Boolean(release?.approval || st?.published);
  const overviewHtml = `
    <div class="report-panel" data-report-panel="overview">
      ${r.visual_review ? `<h3>视觉验收 · ${r.visual_review.passed ? '通过' : '未通过'}</h3>
        <p>${h((r.visual_review.issues || []).join("；"))}</p>
        <div style="display:flex;gap:12px;flex-wrap:wrap">
        ${(r.visual_review.views || []).map(view => {
          const url = "/studio/runs/" + encodeURIComponent(run.id) + "/visual/" + encodeURIComponent(view.screenshot);
          return `<figure style="margin:0;max-width:280px">
            ${view.screenshot ? `<a href="${url}" target="_blank" rel="noopener"><img style="max-width:100%;max-height:185px" src="${url}" alt="首页截图"></a>` : ""}
            <figcaption>${h(view.size.join(" × "))} · ${h(view.issues.join("；") || "通过")}
            ${view.metrics ? `<br>小尺寸控件 ${Number(view.metrics.tiny)} · 缺少标签 ${Number(view.metrics.unlabeled)}` : ""}</figcaption>
          </figure>`;
        }).join("")}</div>` : ""}
      <div class="obs-badges">
        <span class="${r.passed ? "badge-ok" : "badge-bad"}">${r.passed ? "集成验收通过" : "集成验收未通过"}</span>
        ${st ? `<span class="${st.build_passed ? "badge-ok" : "badge-bad"}">构建${st.build_passed ? "通过" : "未通过"}</span>` : ""}
        ${st ? `<span class="${st.mock_integration_passed ? "badge-ok" : "badge-bad"}">模拟/本地${st.mock_integration_passed ? "通过" : "未通过"}</span>` : ""}
        ${st ? `<span class="${st.live_integration_passed === true ? "badge-ok" : st.live_integration_passed === false ? "badge-bad" : "badge-muted"}">${liveLabel}</span>` : ""}
        <span class="${approved ? "badge-ok" : "badge-warn"}">${approved ? "已正式放行" : "等待人工审批"}</span>
      </div>
      <p><small>提交 ${h((r.commit_sha || "").slice(0, 12))}${st?.modes_covered?.length ? " · 覆盖模式：" + h(st.modes_covered.join("、")) : ""}</small></p>
      ${mt ? `<div class="kpi-grid">
        <div class="kpi-card"><small>平台失败</small><strong>${mt.platform_failures}</strong></div>
        <div class="kpi-card"><small>模型失败</small><strong>${mt.model_failures}</strong></div>
        <div class="kpi-card"><small>人工接管 / 修改</small><strong>${mt.human_interventions} / ${mt.human_edits}</strong></div>
        <div class="kpi-card"><small>自动重试</small><strong>${mt.retries}</strong></div>
        <div class="kpi-card"><small>检查耗时</small><strong>${mt.check_duration_seconds ?? 0}s</strong></div>
        <div class="kpi-card"><small>模型调用 / Token</small><strong>${mt.model_calls} / ${mt.total_tokens ?? mt.reported_total_tokens ?? "—"}</strong></div>
      </div>` : ""}
      ${r.route ? `<div class="problem">失败分派：${h([r.route.owner, ...(r.route.owners || []), r.route.check_id].filter(Boolean).join(" · "))}</div>` : ""}
      <h3>验收证据与冒烟场景</h3>
      <div class="report-list">
        ${(r.checks?.length
          ? r.checks.map((c) => `<div class="report-row"><span><b>${h(c.check_id)}</b><small>${h([c.driver, c.mode || "local", c.duration != null ? c.duration + "s" : ""].filter(Boolean).join(" · "))}</small></span><span class="obs-badges"><span class="${c.status === "passed" ? "badge-ok" : c.status === "failed" ? "badge-bad" : "badge-warn"}">${h(c.status)}</span></span></div>`)
          : (r.smoke_scenarios || []).map((s) => `<div class="report-row"><b>${h(s.name)}</b><span class="obs-badges"><span class="${s.passed ? "badge-ok" : "badge-bad"}">${s.passed ? "通过" : "失败"}</span></span></div>`)
        ).join("") || "<small>暂无检查条目</small>"}
      </div>
    </div>`;
  const traceHtml = `
    <div class="report-panel" data-report-panel="trace" hidden>
      ${trace.length
        ? trace.map((req) => `<details class="trace-card" open>
            <summary>${h(req.id)}${req.required ? ' <span class="rule-chip">必选</span>' : ""} <small>${req.workstreams?.length || 0} 工作包 · ${req.scenarios?.length || 0} 场景 · ${req.repairs?.length || 0} 修复</small></summary>
            ${req.workstreams?.length ? `<div class="trace-section"><b>工作包</b>${req.workstreams.map((w) => `<div class="report-row"><span>${h(w.id)} · ${h(w.title)}</span><small>${h(w.status)}（重试 ${w.retries} / 接管 ${w.interventions}）</small></div>`).join("")}</div>` : ""}
            ${req.scenarios?.length ? `<div class="trace-section"><b>场景与证据</b>${req.scenarios.map((sc) => `<div class="report-row"><span>${h(sc.check_id)} <small>${h([sc.mode || "local", sc.driver, sc.duration != null ? sc.duration + "s" : ""].filter(Boolean).join(" · "))}</small></span><span class="obs-badges"><span class="${sc.status === "passed" ? "badge-ok" : sc.status === "failed" ? "badge-bad" : "badge-warn"}">${h(sc.status)}</span></span></div>`).join("")}</div>` : ""}
            ${req.repairs?.length ? `<div class="trace-section"><b>修复与命中规则</b>${req.repairs.map((rp) => `<div class="rc-event-summary"><span>${h(rp.source)} · ${h(rp.lane || "")}</span>${(rp.rule_ids || []).map((rid) => `<span class="rule-chip">${h(rid)}</span>`).join("")}<span>${h(rp.summary || "")}</span></div>`).join("")}</div>` : ""}
          </details>`).join("")
        : "<p><small>当前运行未包含需求级下钻追溯数据。</small></p>"}
    </div>`;
  const manifestHtml = `
    <div class="report-panel" data-report-panel="manifest" hidden>
      ${packReq.length ? `<div class="problem">纯源码交付提示：以下端仍需平台侧完成打包 —— ${packReq.map((p) => `${h(p.component_id)}（${h(p.adapter)}）`).join("、")}</div>` : ""}
      ${manifest
        ? `<table class="manifest-table">
            <tbody>
              <tr><th>交付模式</th><td>${h(manifest.delivery_mode || "source_only")}</td></tr>
              <tr><th>清单摘要</th><td><code>${h(manifest.manifest_digest || release?.manifest_digest || "—")}</code></td></tr>
              <tr><th>环境模式</th><td>${h(manifest.environment_mode || manifest.profile || "local")}</td></tr>
              <tr><th>构建顺序</th><td>${h((manifest.build_order || []).join(" → ") || "—")}</td></tr>
              <tr><th>迁移版本</th><td>${h((manifest.migrations || []).map((m) => `${m.resource}:${m.version || m.order}`).join("、") || "无")}</td></tr>
              <tr><th>启动说明</th><td>${h(manifest.startup || "—")}</td></tr>
              <tr><th>回滚说明</th><td>${h(manifest.rollback || "—")}</td></tr>
            </tbody>
          </table>
          ${(manifest.artifacts || manifest.components || []).length ? `<h3>组件制品摘要</h3><table class="manifest-table"><thead><tr><th>组件</th><th>适配器</th><th>交付方式</th><th>摘要</th></tr></thead><tbody>
            ${(manifest.artifacts || manifest.components).map((a) => `<tr><td>${h(a.component_id || a.id)}</td><td>${h(a.adapter)}</td><td>${a.platform_packaging_required ? "需平台侧打包" : h(a.delivery_mode || a.delivery || "source_only")}</td><td><code>${h((a.artifact_sha256 || a.source_sha256 || a.sha256 || "").slice(0, 12) || "—")}</code></td></tr>`).join("")}
          </tbody></table>` : ""}`
        : "<p><small>当前版本尚未生成交付清单。</small></p>"}
      ${release?.candidate ? `<p><small>候选包 SHA-256：<code>${h(release.candidate.sha256)}</code></small></p>` : ""}
      ${release?.last_rebuild ? `<details open><summary>干净目录复建复验记录</summary><pre>${h(JSON.stringify(release.last_rebuild, null, 2))}</pre></details>` : ""}
    </div>`;
  const logsHtml = `
    <div class="report-panel" data-report-panel="logs" hidden>
      ${execution.regressions?.length ? `<h3>里程碑累计回归</h3><div class="report-list">${execution.regressions.map((m) => `<div class="report-row"><span><b>${h(m.id)}</b> · ${m.required.length} 项</span><small>${h((m.commit_sha || "").slice(0, 10))}</small></div>`).join("")}</div>` : ""}
      ${execution.lane_failures?.length ? `<details open><summary>工作包失败记录（${execution.lane_failures.length}）</summary><pre>${h(JSON.stringify(execution.lane_failures, null, 2))}</pre></details>` : "<p><small>工作包无失败记录</small></p>"}
      ${execution.qa?.length ? `<details><summary>集成 QA 返工记录（${execution.qa.length}）</summary><pre>${h(JSON.stringify(execution.qa, null, 2))}</pre></details>` : ""}
      <details><summary>原始构建日志 JSON</summary><pre>${h(JSON.stringify(r.test_summary, null, 2))}</pre></details>
      ${release?.approval ? `<details><summary>正式放行审批记录</summary><pre>${h(JSON.stringify(release.approval, null, 2))}</pre></details>` : ""}
    </div>`;
  return `<article class="document tests-report">
    <small>${stagesFor(run)[doc.stage]}　/　${h(run?.id || "")}</small>
    <h1>构建与测试报告</h1>
    <div class="report-tabs" role="tablist" aria-label="测试报告标签页">
      <button type="button" role="tab" aria-selected="true" class="active" data-report-tab="overview">总览与四态</button>
      <button type="button" role="tab" aria-selected="false" data-report-tab="trace">需求下钻 (${trace.length})</button>
      <button type="button" role="tab" aria-selected="false" data-report-tab="manifest">交付清单</button>
      <button type="button" role="tab" aria-selected="false" data-report-tab="logs">缺陷与日志</button>
    </div>
    ${overviewHtml}${traceHtml}${manifestHtml}${logsHtml}
  </article>`;
}
export function renderFile(doc, data, md) {
  if (doc.id === "dag") return graph(data.plan);
  if (doc.id === "architecture" && data.run.design_flow === "v3" && data.run.stages?.architecture?.draft?.architecture) return `<article class="document">${renderLogicalDesign(data.run,true)}</article>`;
  if (doc.id === "logical_design") return `<article class="document">${renderLogicalDesign(data.run)}</article>`;
  if (doc.id === "engineering_preview") return `<article class="document">${renderEngineeringPreview(data.run)}</article>`;
  if (doc.id === "tests" && data?.execution?.report) return renderTestsReport(doc, data);
  const diff = doc.id === "diff" ? `<pre class="diff">${h(data.execution.report.diff)}</pre>` : "";
  return `<article class="document"><small>${stagesFor(data.run)[doc.stage]}　/　${h(data.run.id)}</small>${renderMarkdown(md)}${diff}</article>`;
}
