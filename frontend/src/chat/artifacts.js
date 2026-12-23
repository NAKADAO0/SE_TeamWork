import { escapeHtml as h } from "../shared/dom.js";
import { renderMarkdown } from "../studio/markdown.js";
import { dependencies, layers, stages, phases } from "./workflow.js";
import { icon } from "./icons.js";

export function fileCard(doc) {
  return `<button class="file" data-file="${h(doc.id)}"><span class="glyph ${doc.icon === "file" ? "" : doc.icon}">${icon(doc.icon)}</span>
    <span><b>${h(doc.name)}</b><small>${h(doc.hint)}</small></span>${icon("right")}</button>`;
}

export function library(docs, run) {
  if (!run) return `<div class="empty">${icon("folder")}发送需求后，项目文档和编排图会保存在这里。</div>`;
  return phases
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
  if (doc.id === "architecture") return architecture(run.stages.architecture);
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
    return [
      "# 构建与测试报告",
      r.passed ? "集成测试通过" : "集成测试未通过",
      "**提交**　" + r.commit_sha,
      "## 冒烟测试",
      bullet(r.smoke_scenarios.map((s) => (s.passed ? "通过 · " : "失败 · ") + s.name)),
      "## 构建日志",
      json(r.test_summary),
      "## QA 自动返工",
      ...(execution.task_steps?.length?["## L2 任务执行顺序", ...execution.task_steps.map(t=>"- "+t.lane+" · "+t.task+" · "+(t.step==="generate"?"生成 "+t.files.join("、"):"验证"))]:[]),
      execution.lane_failures?.length ? json(execution.lane_failures) : "工作包无失败记录",
      execution.qa?.length ? json(execution.qa) : "集成阶段无自动返工记录",
      ...(r.exe ? ["## EXE · SHA-256", r.exe.sha256] : []),
      ...(release?.candidate ? ["## ZIP · SHA-256", release.candidate.sha256] : []),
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
export function renderFile(doc, data, md) {
  if (doc.id === "dag") return graph(data.plan);
  let body;
  const boundary = doc.id === "global_contract" ? md.lastIndexOf("\n## 技术详情\n") : -1;
  if (boundary >= 0) {
    const details = md.slice(boundary + "\n## 技术详情\n".length);
    const hashes = details.lastIndexOf("\n## 技术校验信息\n");
    body = renderMarkdown(md.slice(0, boundary)) +
      `<details><summary>技术详情 · 代码示例、错误原因与修复建议</summary>${renderMarkdown(hashes < 0 ? details : details.slice(0, hashes))}</details>`;
    if (hashes >= 0)
      body += `<details><summary>技术校验信息 · SHA-256</summary>${renderMarkdown(details.slice(hashes + "\n## 技术校验信息\n".length))}</details>`;
  } else {
    body = renderMarkdown(md);
  }
  const diff = doc.id === "diff" ? `<pre class="diff">${h(data.execution.report.diff)}</pre>` : "";
  return `<article class="document"><small>${stages[doc.stage]}　/　${h(data.run.id)}</small>${body}${diff}</article>`;
}
