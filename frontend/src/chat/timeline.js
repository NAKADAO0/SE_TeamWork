import { repairPending } from "../shared/review.js";
import { escapeHtml as h } from "../shared/dom.js";
import { icon } from "./icons.js";
import { fileCard } from "./artifacts.js";
import { phases, phaseOf, stages, stageOf, pendingNotes, approvable } from "./workflow.js";

const roleIcons = {
  coordinator: "graph",
  product: "box",
  requirements: "list",
  interaction: "pen",
  design_qa: "qa",
  reviewer: "qa",
  architect: "layers",
  security: "qa",
  developer: "code",
  delivery: "check",
  data: "grid",
};
const roleNames = {
  product: "产品",
  requirements: "需求",
  design_qa: "设计 QA",
  interaction: "交互设计",
  architect: "架构",
  reviewer: "评审",
  coordinator: "协调",
  security: "安全",
  data: "数据",
  delivery: "交付",
};
const positions = { object: "提出异议", agree: "同意", supplement: "补充" };
const time = (value) =>
  value ? new Date(value).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : "";
const own = (text) => `<div class="own"><div>${h(text)}</div></div>`;
const button = (action, label, primary = false, disabled = false) =>
  `<button data-do="${action}" class="${primary ? "primary" : "secondary"}" ${disabled ? "disabled" : ""}>${label}</button>`;
const link = (url, label) => `<a class="secondary" href="${h(url)}" download>${icon("download")}${label}</a>`;

export function rewindTargetForPhase(phaseIndex, data) {
  const run = data?.run;
  const execution = data?.execution;
  if (!run || execution?.status === "running" || run.status === "running") return null;
  if (
    phaseIndex === 0 &&
    run.detailed_design &&
    (run.stages?.architecture?.draft ||
      run.plan_ref ||
      execution ||
      run.stage !== "architecture" ||
      run.status !== "ready")
  ) {
    return {
      target: "design_end",
      title: "回退到「需求与设计」结束节点",
      desc: "保留当前版本的全部历史记录，克隆出新版本回到详细设计完成节点（可直接修改详细设计、调整项目规则与模板，再重新进入任务编排）。",
      toast: "已回退到需求与设计结束节点",
    };
  }
  if (phaseIndex === 1 && execution && run.detailed_design && run.plan_ref) {
    return {
      target: "execution_start",
      title: "回退到「架构与编排」待执行节点",
      desc: "保留当前版本记录，复用需求、详细设计、架构方案与任务计划，克隆新版本从干净基座重新开始执行。",
      toast: "已回退到架构与编排待执行节点",
    };
  }
  return null;
}

export function steps(data) {
  const n = phaseOf(stageOf(data.run, data.execution));
  return phases
    .map((p, i) => {
      const rw = rewindTargetForPhase(i, data);
      const attrs = rw
        ? ` data-rewind="${rw.target}" title="点击查看或克隆新版本回退到此阶段结束节点"`
        : "";
      return `<button data-phase="${i}" class="${i === n ? "current" : i < n ? "done" : ""}" ${i > n ? "disabled" : ""}${attrs}>
    <span>${i < n ? icon("check") : i + 1}</span>${p.name}</button>`;
    })
    .join("<i></i>");
}

function agent(role, title, body, date = "") {
  return `<section class="post"><div class="avatar ${h(role)}">${icon(roleIcons[role])}</div>
    <div><div class="author">${h(title)}<time>${time(date)}</time></div>${body}</div></section>`;
}
function statement(e, speakers) {
  const o = e.output;
  const role = e.role?.id || "architect";
  const round = e.key.match(/:d(\d+):/);
  const prefix = e.key.includes(":answer:")
    ? "直接回应"
    : e.key.includes(":vote:")
      ? "方案投票"
      : e.role?.topic_id
        ? e.role.topic_id
        : round
          ? ["初稿", "评议", "补充依据"][Number(round[1])]
          : "";
  const replies = (o.replies || [])
    .map(
      (r) =>
        `<blockquote>${h(positions[r.position])} · ${h(speakers.get(r.proposal_id))}<br>${h(r.reason)} ${h(r.change)}</blockquote>`,
    )
    .join("");
  const sections = (o.sections || []).map((s) => `<h4>${h(s.title)}</h4><p>${h(s.content)}</p>`).join("");
  const topics = (o.topics || []).map((t) => `<p>${h(t.id)}　${h(t.question)}</p>`).join("");
  const votes = (o.votes || []).map((v) => `<p>${h(v.reason)}</p>`).join("");
  const more = replies + sections + votes;
  return agent(
    role,
    (e.role?.name || "架构 Agent") + (prefix ? " · " + prefix : ""),
    `<p>${h(o.summary)}</p>${topics}${more ? `<details data-key="${h(e.id)}"><summary>查看发言详情</summary>${more}</details>` : ""}`,
    e.ended_at,
  );
}

function history(run, stage, info, active) {
  const calls = run.executions.filter((e) => e.stage_id === stage && e.status === "succeeded");
  const speakers = new Map(calls.map((e) => [e.key, e.role?.name]));
  const events = [];
  for (const e of calls) {
    if (stage === "detailed_design") {
      const title = { domain: "逻辑数据模型与状态机", interactions: "HTTP API 与核心业务流程",
        design_repair: "定向返修", data_model: "逻辑数据模型", states: "状态机",
        contracts: "公共接口契约", flows: "核心业务流程", design_check: "独立一致性评审" }[e.node_id];
      if (title) {
        const notes = e.node_id === "design_check" ? [
          ...(e.output?.blockers || []).map(issue => "阻塞 · " + issue.message),
          ...(e.output?.warnings || []).map(message => "建议 · " + message),
        ] : [];
        const more = notes.length ? `<details data-key="${h(e.id)}"><summary>查看评审记录</summary>${notes.map(t => `<p>${h(t)}</p>`).join("")}</details>` : "";
        const status = e.output?.summary || (e.output?.split ? "超出输出上限，拆分生成" : "已生成");
        events.push({ date: e.ended_at, html: agent(e.role?.id, e.role?.name, `<p>${title} · ${h(status)}</p>${more}`) });
      }
    }
    if (!["collaborate", "review", "generate", "architecture_initial"].includes(e.node_id) || !e.output) continue;
    if (e.node_id === "generate" && stage !== "input") continue;
    events.push({ date: e.ended_at, html: statement(e, speakers) });
  }
  const human = [
    ...(run.roundtable_messages || []).filter((m) => m.stage === stage),
    ...(run.answers || []).filter((a) => a.stage_id === stage),
    ...(info.resolutions || []),
  ];
  for (const m of human)
    events.push({ date: m.created_at || m.timestamp, html: own(m.text || "由团队先提方案") });
  const sorted = events.sort((a, b) => String(a.date).localeCompare(String(b.date)));
  if (!sorted.length) return "";
  if (["input", "detailed_design"].includes(stage)) return sorted.map((e) => e.html).join("");
  const open = active && run.status === "running" ? 2 : 0;
  const cut = Math.max(0, sorted.length - open);
  const group = cut
    ? `<details class="history" data-key="${stage}"><summary>${icon("users")}圆桌讨论<span>${cut} 条记录</span>${icon("right")}</summary>${sorted
        .slice(0, cut)
        .map((e) => e.html)
        .join("")}</details>`
    : "";
  return (
    group +
    sorted
      .slice(cut)
      .map((e) => e.html)
      .join("")
  );
}
function issues(info) {
  const requests = info.coordinator_questions ?? (info.draft?.decision_requests || []).filter(q => info.questions?.includes(q.question));
  const reviewIssues = info.review?.issues || [];
  if (!info.coordinator_questions) for (const issue of reviewIssues.filter(i => i.requires_user && i.question)) {
    if (!requests.some(q => q.question === issue.question)) requests.push(issue);
  }
  const list = [
    ...new Set([
      ...(info.questions || []),
      ...(info.review?.issues || [])
        .filter((i) => i.requires_user)
        .map((i) => i.question || `请确认应采用什么规则？审查意见：${i.message}`),
    ]),
  ];
  if (!info.coordinator_questions && info.draft?.clarification) requests.push(info.draft.clarification);
  const blocks = requests.map(
    (q, qi) => `<div data-q-card="${qi}"><b>${h(q.question)}</b><p>${h([q.new_conflict, q.recommendation, q.impact].filter(Boolean).join("\n"))}</p>
      ${(q.options || []).map((o) => `<button type="button" data-q-index="${qi}" data-q-title="${h(q.question)}" data-opt-label="${h(o.label)}" data-answer="${h(q.question + " " + o.label)}" title="${h(o.description)}">${h(o.label)}</button>`).join("")}</div>`,
  );
  if (!info.coordinator_questions) for (const q of list) if (!requests.some((r) => r.question === q)) blocks.push(`<div>${h(q)}</div>`);
  if (info.coordinator_questions?.length)
    blocks.unshift("<b>协调 Agent · 需要你决定</b><p>只需回答你关心的问题，提交后其余由团队决定并说明理由。</p>");
  if (info.team_decisions?.length)
    blocks.push(`<details><summary>团队决定与理由</summary>${info.team_decisions.map(d => `<p>${h(d.question)} ${h(d.choice)} · ${h(d.reason)}</p>`).join("")}</details>`);
  const repairs = reviewIssues.filter(i => !i.requires_user && i.severity === "blocking");
  if (repairs.length)
    blocks.push(`<details data-key="repairs" ${blocks.length ? "" : "open"}><summary>团队待修复（${repairs.length} 项，无需回答）</summary>${repairs.map(i => `<p>${h(i.message)}</p>`).join("")}</details>`);
  const notes = (info.review?.issues || []).filter((i) => i.severity === "warning" && !i.requires_user);
  if (notes.length)
    blocks.push(
      `<details data-key="warnings"><summary>${notes.length} 条审查提示</summary>${notes.map((i) => `<p>${h(i.message)}</p>`).join("")}</details>`,
    );
  const hasRec = requests.some((q) => q.recommendation || (q.options || []).length);
  const head = hasRec && requests.length > 1
    ? `<div class="issues-head"><small>${requests.length} 项待确认决策</small><button type="button" class="secondary" data-do="acceptRecommendations">采纳推荐方案</button></div>`
    : "";
  return blocks.length ? `<div class="issues">${head}${blocks.join("")}</div>` : "";
}
function progress(run) {
  const info = run.stages[run.stage] || {};
  const names = [...new Set((info.thinking || []).map((id) => roleNames[id] || id))];
  const current = run.executions.findLast((e) => e.status === "running");
  const doing = {
    generate: "正在汇总方案",
    review: "正在独立审查",
    plan: "正在规划任务",
    write_design: "正在撰写详细设计",
    compile: "正在编排工作包",
    validate: "正在校验依赖",
    collaborate: "正在讨论",
  };
  const text =
    run.status === "pausing"
      ? "正在等待当前发言结束"
      : names.length
        ? names.join("、") + " Agent 正在" + (names.length > 1 ? "并行" : "") + "思考"
        : (current?.role?.name || "") + " " + (doing[current?.node_id] || "正在处理");
  return `<div class="live"><i></i>${h(text)}</div>`;
}
function parseDesignQaItems(checks) {
  const rows = [];
  let counter = 0;
  for (const item of checks || []) {
    if (!item || typeof item !== "object") continue;
    const defaultTitle = String(item.title || "").trim();
    const defaultReqs = Array.isArray(item.requirement_ids) ? item.requirement_ids : [];
    const lines = String(item.content || "")
      .split(/\r?\n+/)
      .map((s) => s.trim())
      .filter(Boolean);
    let matched = false;
    for (const line of lines) {
      const m = line.match(/^\d+[.、]\s*【([^】]+)】\s*(.*)$/);
      if (!m) continue;
      matched = true;
      counter += 1;
      let rest = m[2].trim();
      let reqs = defaultReqs;
      const reqMatch = rest.match(/[（(]\s*(REQ-[A-Z0-9_-]+(?:\s*[、,，]\s*REQ-[A-Z0-9_-]+)*)\s*[）)]\s*$/);
      if (reqMatch) {
        reqs = reqMatch[1].split(/[、,，]/).map((s) => s.trim()).filter(Boolean);
        rest = rest.slice(0, reqMatch.index).trim();
      }
      const opIdx = rest.search(/操作[：:]\s*/);
      const resIdx = rest.search(/结果[：:]\s*/);
      let requirement = rest;
      let operation = "-";
      let expected = "-";
      if (opIdx >= 0 && resIdx > opIdx) {
        requirement = rest.slice(0, opIdx).trim();
        const opLen = (rest.slice(opIdx).match(/^操作[：:]\s*/) || [""])[0].length;
        operation = rest.slice(opIdx + opLen, resIdx).trim();
        expected = rest.slice(resIdx).replace(/^结果[：:]\s*/, "").trim();
      }
      rows.push({
        id: `UI-QA-${String(counter).padStart(2, "0")}`,
        dimension: m[1].trim(),
        requirement: requirement || "-",
        operation: operation || "-",
        expected: expected || "-",
        reqs,
      });
    }
    if (!matched && lines.length) {
      counter += 1;
      rows.push({
        id: `UI-QA-${String(counter).padStart(2, "0")}`,
        dimension: defaultTitle || `验收项 ${counter}`,
        requirement: String(item.content || "-").trim(),
        operation: "-",
        expected: "-",
        reqs: defaultReqs,
      });
    }
  }
  return rows;
}

function renderDesignQa(checks) {
  const rows = parseDesignQaItems(checks);
  if (!rows.length) return "";
  return `<div class="design-qa-table-wrap"><table class="design-qa-table"><thead><tr><th>编号</th><th>检查维度</th><th>验收要求</th><th>操作方法</th><th>预期结果</th><th>关联需求</th></tr></thead><tbody>${rows
    .map(
      (r) =>
        `<tr><td><code>${h(r.id)}</code></td><td>${h(r.dimension)}</td><td>${h(r.requirement)}</td><td>${h(r.operation)}</td><td>${h(r.expected)}</td><td>${r.reqs.length ? r.reqs.map((x) => `<code>${h(x)}</code>`).join("、") : "-"}</td></tr>`,
    )
    .join("")}</tbody></table></div>`;
}

export function thread(data) {
  const { run, execution, docs, review, release, gitStatus } = data;
  const now = stageOf(run, execution);
  const parts = [
    own([run.source, ...(run.input_attachments || []).map((a) => "附件 · " + a.name)].join("\n")),
  ];
  for (const [id, label] of Object.entries(stages)) {
    const info = run.stages[id] || {},
      active = id === now;
    const items = docs.filter((d) => d.stage === id);
    const record = history(run, id, info, active);
    if (active || record || items.length) {
      parts.push(`<div class="divider" id="stage-${id}"><span>${label}</span></div>`, record);
      if (info.draft && id !== "input") {
        const author = id === "architecture" ? "architect" : id;
        const checks = info.draft.ui_acceptance || [];
        parts.push(
          agent(
            author,
            roleNames[author] + " Agent",
            `<p>${h(info.draft.summary)}</p>
          ${checks.length ? `<details data-key="checks"><summary>设计 QA · 已采纳的验收标准</summary>${renderDesignQa(checks)}</details>` : ""}`,
          ),
        );
      }
      if (id === "detailed_design" && run.detailed_design)
        parts.push(agent("architect", "架构 Agent", `<p>${h(run.detailed_design.summary)}</p>${(run.detailed_design.engineering_v2?.components || []).map(c => `<p>${h(c.id)} · ${h(c.root)} · ${h(c.adapter)}</p>`).join("")}`));
      if (id === "confirmation" && run.execution)
        parts.push(
          `<p>计划已编排，包含 ${data.plan?.tasks?.length || 0} 项任务。${run.status === "complete" ? "已通过人工确认。" : "请检查依赖关系后确认。"}</p>`,
        );
      if (id === "planning" && run.iteration) {
        const { delta, change, baseline } = run.iteration;
        parts.push(
          own(change),
          agent(
            "architect",
            "变更分析 Agent",
            `<p>基于 ${h(baseline.slice(0, 8))} · 修改 ${delta.tasks.length} 项，回归检查 ${delta.regression.length} 项，复用 ${delta.reused.length} 个工作包。</p><p>${h(delta.summary)}</p>`,
          ),
        );
      }
      if (id === "checkpoint" && execution?.report) {
        const signed = run.architecture_checkpoint;
        parts.push(
          `<div class="record"><p>${h(execution.report.commit_sha?.slice(0, 10))} · 构建与冒烟测试通过</p><p>${active ? "核对任务范围、代码差异和测试结果后签署。" : h(signed?.reviewer)} ${active ? "" : h(signed?.note)}</p></div>`,
        );
      }
      if (id === "execution" && execution) {
        const lanes = Object.values(execution.lanes || {});
        parts.push(`<div class="record">${lanes.map((l) => `<p>${h(l.title || l.id)}　<b>${l.reused ? "复用基线" : h({ merged: "已合并", passed: "已通过", awaiting_approval: "待处理", failed: "失败", running: "执行中" }[l.status] || l.status)}</b></p>`).join("")}${execution.last_error ? `<p class="problem">${h(execution.last_error)}</p>` : ""}</div>`);
        if (execution.status === "running") {
          const lastStep = (execution.task_steps || []).at(-1);
          const doneMs = (execution.regressions || []).length;
          const totalMs = (execution.options?.milestones || []).length;
          const label = lastStep
            ? `${lastStep.lane} · ${lastStep.task} · ${lastStep.step === "generate" ? "生成" : "验证"} ${(lastStep.files || []).join("、")}`
            : "正在生成代码并验证工作包";
          const tokens = execution.model_usage?.reported_total_tokens;
          parts.push(`<section id="live-stream-card" class="live-stream-card">
            <div class="live-stream-head"><div class="live"><i></i><span id="live-stream-label">${h(label)}</span></div>
            <div class="live-stream-meta">${totalMs ? `<span id="live-stream-ms">里程碑 ${doneMs}/${totalMs}</span>` : ""}<span id="live-stream-tokens">Token ${tokens ?? 0}</span><span id="live-stream-state">SSE 连接中…</span></div></div>
            <details open data-key="live-events"><summary>实时执行事件流</summary><ul id="live-stream-events" class="live-stream-events"></ul></details>
          </section>`);
        }
        if (execution.status === "awaiting_approval") {
          const blockedLanes = lanes.filter((l) => l.status === "awaiting_approval");
          const recLog = execution.recovery_log || [];
          const laneIds = new Set(blockedLanes.map((l) => l.id));
          const latestReview = [...recLog].reverse().find((e) => (laneIds.size ? laneIds.has(e.lane) : true) && (e.kind === "review" || e.kind === "route"));
          const ruleIds = [...new Set([...(latestReview?.rule_ids || []), ...(latestReview?.diagnostics || []).map((d) => d.policy_rule_id || d.rule).filter(Boolean)])].slice(0, 6);
          const rawReason = latestReview?.reason || blockedLanes[0]?.tasks?.[0]?.test_summary?.stderr || execution.report?.test_summary?.stderr || "查看完整证据与接管面板获取详情。";
          const summaryReason = String(rawReason).slice(0, 400);
          parts.push(`<section class="hitl-inline-card" aria-label="阻断处理">
            <header><h4>阻断待处理${blockedLanes.length ? ` · ${h(blockedLanes.map((l) => l.id).join("、"))}` : ""}</h4>
            <div class="obs-badges">${ruleIds.map((rid) => `<span class="rule-chip">${h(rid)}</span>`).join("")}</div></header>
            <pre>${h(summaryReason)}</pre>
            <div class="actions">
              ${execution.options?.recovery ? button("openRecovery", "打开完整证据与改码面板", true) : ""}
              ${button("focusHitlInput", "去下方输入框发批注")}
            </div>
          </section>`);
        }
        for (const q of execution.lane_failures || []) {
          const lane = lanes.find((l) => l.id === q.lane);
          const retries = q.automatic ?? lane?.tasks?.[0]?.retry?.count;
          parts.push(
            `<details class="qa-record" data-key="${h(q.id)}"><summary>${h(q.lane)} · ${h(q.id)} · 工作包检查 · ${q.resolved ? (retries ? "自动返工后通过" : "修订后通过") : execution.status === "running" ? "正在重试" : "待处理"}</summary><p>${h(lane?.title)} ${retries ? "· 自动重试 " + retries + " 次" : ""}</p><pre>${h(q.evidence)}</pre></details>`,
          );
        }
        const issues = execution.qa || [];
        if (issues.length) {
          const closed = issues.filter(q => q.status === "verified").length;
          parts.push(`<section class="record qa-board"><h3>缺陷跟踪　${closed} / ${issues.length} 已核销</h3>
            <progress max="${issues.length}" value="${closed}"></progress>
            ${issues.map(q => {
              const label = ({verified:"已核销",retesting:"待复测",manual:"需人工处理",missing:"缺少复测证据",unresolved:"达到返工上限",open:"待修复"})[q.status] || q.status;
              return `<details class="qa-record" data-key="${h(q.id)}"><summary>${h(q.id)} · ${h(q.lane || "集成")} · ${h(q.key?.split(":").slice(1).join(":") || q.stage)}　<b>${h(label)}</b></summary>
                <p>${h(q.source || q.files?.join(" · "))}</p><pre>${h(q.evidence)}</pre>
                ${(q.attempts || []).map((a,i)=>`<p>返工 ${i+1} · ${h(a.commit?.slice(0,8) || "未提交")}　${h(a.summary)}</p>`).join("")}
                ${(q.checks || []).map(c=>`<p>${h(c.commit.slice(0,8))} · ${c.passed?"通过":"失败"}　${h(c.evidence)}</p>`).join("")}
                </details>`;
            }).join("")}</section>`);
        }
      }
      if (id === "delivery") {
        const current = review?.current;
        const same = !!current && current.commit_sha === execution.report.commit_sha && !review?.stale;
        const status = {
          approved: "人工审查已通过",
          awaiting_human: "AI 审查通过，等待人工决定",
          changes_requested: "审查已退回，请处理问题",
          retryable: "审查需要重试",
          checking: "审查中",
          needs_attention: "审查遇到阻断，请检查报告",
          rejected: "审查已拒绝",
        };
        const lastGit = gitStatus?.releases?.at(-1);
        const gitSummary = lastGit
          ? `<p class="verified">已推送至 Git 分支 <b>${h(lastGit.branch)}</b>${lastGit.tag ? ` · 标签 <b>${h(lastGit.tag)}</b>` : ""}（提交 ${h((lastGit.commit_sha || "").slice(0, 8))}）${lastGit.pr && /^https:\/\//.test(lastGit.pr) ? ` · <a href="${h(lastGit.pr)}" target="_blank" rel="noopener">查看 PR ↗</a>` : ""}</p>`
          : "";
        const obsStages = execution.observability?.stages;
        const obsMetrics = execution.observability?.metrics;
        const packRequired = release?.platform_packaging_required || release?.manifest?.platform_packaging_required || [];
        const liveText =
          obsStages?.live_integration_passed === true
            ? "真实联调通过"
            : obsStages?.live_integration_passed === false
              ? "真实联调未通过"
              : "真实联调未配置";
        const stateBadges = obsStages
          ? `<p class="obs-badges"><span class="${obsStages.build_passed ? "badge-ok" : "badge-bad"}">构建${obsStages.build_passed ? "通过" : "未通过"}</span><span class="${obsStages.mock_integration_passed ? "badge-ok" : "badge-bad"}">模拟/本地${obsStages.mock_integration_passed ? "通过" : "未通过"}</span><span class="${obsStages.live_integration_passed === true ? "badge-ok" : obsStages.live_integration_passed === false ? "badge-bad" : "badge-muted"}">${liveText}</span><span class="${release?.approval || obsStages.published ? "badge-ok" : "badge-warn"}">${release?.approval || obsStages.published ? "已正式放行" : "等待人工审批"}</span></p>`
          : "";
        const metricsLine = obsMetrics
          ? `<p class="obs-metrics">平台失败 ${obsMetrics.platform_failures} · 模型失败 ${obsMetrics.model_failures} · 人工修改 ${obsMetrics.human_edits} · 重试 ${obsMetrics.retries}${obsMetrics.check_duration_seconds != null ? ` · 检查耗时 ${obsMetrics.check_duration_seconds}s` : ""}${obsMetrics.total_tokens != null ? ` · Token ${obsMetrics.total_tokens}` : ""}</p>`
          : "";
        const packNotice = packRequired.length
          ? `<p class="problem">纯源码交付提示：以下端仍需平台侧打包 —— ${packRequired.map((p) => `${h(p.component_id)}（${h(p.adapter)}）`).join("、")}</p>`
          : "";
        const rebuildLine = release?.last_rebuild
          ? `<p class="verified">已通过干净目录复建复验（候选 ${h((release.last_rebuild.candidate || "").slice(0, 10))}）</p>`
          : "";
        parts.push(
          agent(
            "delivery",
            "交付 Agent",
            `<p>集成验证已通过。${release?.approval ? "正式版本已发布" : h(same ? status[current?.status] || "请检查审查记录" : "等待当前提交的代码审查")}。</p>${stateBadges}${metricsLine}${packNotice}${rebuildLine}${gitSummary}
          <div class="actions">${release?.candidate ? link(data.path + "/release/candidate", "候选包") : ""}${release?.approval ? link(data.path + "/release/published", "正式包") : ""}
          ${release?.manifest ? link(data.path + "/release/manifest", "交付清单") : ""}
          ${execution.design?.engineering_v2 ? button("rebuildVerify", "干净目录复建复验") : ""}
          ${!execution.report.exe ? link(data.path + "/workspace-archive", "源码包") : ""}
          ${execution.design?.target_stack?.backend?.toLowerCase() === "fastapi" ? button("preview", "启动 Web 预览", true) : ""}
          ${button("gitRemote", gitStatus?.configured ? "项目 Git 远端" : "绑定项目 Git 仓库")}
          ${gitStatus?.ready_to_publish ? button("gitPublish", "推送当前项目到 Git", true) : ""}</div>`,
          ),
        );
      }
      if (items.length) parts.push(`<div class="files">${items.map(fileCard).join("")}</div>`);
      if (info.confirmed)
        parts.push(`<div class="verified">${icon("check")}已确认 ${h(info.confirmation_note)}</div>`);
      if (active && ["needs_input", "needs_resolution", "awaiting_confirmation"].includes(run.status))
        parts.push(issues(info));
    }
    if (active) break;
  }
  if (["running", "pausing", "confirming"].includes(run.status)) parts.push(progress(run));
  if (run.error) {
    const failure = run.executions?.at(-1)?.route;
    const help = failure?.category === "billing"
      ? "模型账户余额或额度不足。请检查服务商账户，恢复额度后继续当前节点。已完成的步骤会保留。"
      : failure ? "建议处理方 · " + failure.owner : "";
    parts.push(`<div class="problem">${h(run.error)}${help ? "<br>" + h(help) : ""}</div>`);
  }
  return parts.join("");
}

export function gate(data) {
  const { run, execution, review, release } = data;
  if (!run) return "";
  const { stage, status } = run,
    info = run.stages[stage] || {};
  const row = (text, ...actions) => `<span>${text}</span><div class="actions">${actions.join("")}</div>`;
  const pending = Object.values(run.output_stops || {});
  const stop = pending[0] || execution?.budget_stop;
  if (stop?.reason === "output_truncated" && (pending.length || execution.status === "paused")) {
    const next = stop.next_limit;
    const queued = pending.length > 1 ? `还有 ${pending.length - 1} 个节点待确认，全部确认后重试。` : "";
    return row(
      `<strong>${h(stop.label)} · 输出截断</strong>　已暂停，当前上限 ${Number(stop.current)} Token。` +
      (next ? "扩容仅对当前节点生效，可能增加费用。" : "已达扩容上限，可补充精简要求。") +
      queued + "不操作将保持暂停。",
      next ? button("expandOutput", `扩容至 ${Number(next)} 并重试`, true) : "",
      button("retryOutput", "原额度精简重试", !next),
      button("guideOutput", "人工指导重试"),
    );
  }
  if (status === "running") return row(stages[stage] + "进行中", button("pause", icon("pause") + "暂停"));
  if (status === "ready" && ["architecture", "planning"].includes(stage) &&
      run.detailed_design && !run.plan_ref && run.project_rules?.status !== "frozen") {
    const book = run.project_rules;
    if (!book?.structured)
      return row("需求与设计已完成 · 请选择项目规则来源",
        button("uploadRules", "人工上传 JSON"), button("generateRules", "自动生成", true));
    const source = book.rule_source === "auto" ? "自动生成" : "人工上传";
    return row("项目规则 · " + source + " · " + book.structured.rules.length + " 条",
      button("downloadRules", "下载 JSON"), button("uploadRules", "重新上传"),
      button("generateRules", "重新生成"), button("start", "开始" + stages[stage], true));
  }
  if (status === "ready")
    return row("下一步 · " + stages[stage], button("start", "开始" + stages[stage], true));
  if (stage === "detailed_design" && run.design_blockers?.length && status === "paused") {
    const cards = run.design_blockers.filter(b => b.options?.length).map((b, bi) =>
      `<div data-q-card="${bi}"><b>${h(b.message)}</b>${b.options.map(opt =>
        `<button type="button" data-q-index="${bi}" data-opt-label="${h(opt)}" data-answer="${h(b.message + "：" + opt)}">${h(opt)}</button>`
      ).join("")}</div>`
    ).join("");
    return cards + row("详细设计受阻。可直接选择方案或发送详设修订意见，或选择需重新确认的上游阶段。",
      button("reviseArchitecture", "修订总体架构"), button("reviseProduct", "修订产品设计"),
      button("reviseRequirements", "修订需求"));
  }
  if (status === "failed" || status === "paused")
    return row(
      status === "failed" ? "运行中断，已保留进度" : "已暂停",
      button("resume", status === "failed" ? "重试失败节点" : "继续运行", true),
    );
  if (stage === "architecture" && status === "needs_resolution" && run.project_rules?.rule_source === "auto") {
    const review = run.stages.architecture.review;
    const blockers = review?.issues?.filter(i => i.severity === "blocking") || [];
    if (review?.reported_passed && blockers.length && blockers.every(i =>
        i.id?.startsWith("AC-") && i.message?.includes("无法定位审计引用"))) {
      return row("验收引文未定位，可重新核对详细设计中的流程来源",
        button("reassess", "仅复核规则来源", true) + button("repair", "修订架构"));
    }
  }
  if (repairPending(run))
    return row("审查未通过，可继续修订或补充意见", button("repair", "让团队修复并重审", true));
  if (status === "needs_input" || status === "needs_resolution")
    return row(
      status === "needs_input" ? "请在下方回答问题" : "请说明如何修订方案",
      stage === "input" ? button("delegate", "由团队先提方案") : "",
    );
  if (status === "awaiting_confirmation") {
    if (["product", "requirements"].includes(stage) && pendingNotes(run))
      return row("有新意见待纳入", button("include", "纳入意见并重审", true));
    if (stage === "requirements")
      return row(
        "需求分析文档 · 等待人工审核",
        button("inspect", "阅读需求文档"),
        button("changes", "退回修改"),
        button("approveRequirements", "人工审核通过", true),
      );
    return row(
      info.provisional ? "存在暂定方案，请先核对风险" : "等待人工确认",
      button("inspect", "查看产物"),
      button(
        "confirm",
        info.provisional
          ? "确认暂定方案及风险"
          : stage === "confirmation"
            ? "确认计划并打开 L1"
            : stage === "architecture"
              ? (run.coordinated && !run.imported_design ? "确认架构并生成详细设计" : "确认并生成任务计划")
              : "确认并继续",
        true,
      ),
    );
  }
  if (status !== "complete") return "";
  if (!execution || ["failed", "paused"].includes(execution.status))
    return row(
      execution ? "执行未完成" : "执行计划已确认",
      button("execute", execution ? "继续执行" : "开始生成与测试", true),
    );
  if (execution.status === "running") return row("正在执行工作包", button("halt", "暂停执行"));
  if (execution.status === "awaiting_approval") {
    const lanes = Object.values(execution.lanes || {}).filter((l) => l.sandbox?.isolation !== "base");
    const tasks = lanes
      .sort((a, b) => Number(a.status === "merged") - Number(b.status === "merged"))
      .flatMap((l) => l.tasks);
    return row(
      "门禁未通过，请给出修订意见",
      `<select id="task" aria-label="返工任务">${tasks.map((t) => `<option value="${h(t.id)}">${h(t.title)}</option>`).join("")}</select>`,
    );
  }
  if (execution.status !== "complete") return "";
  if (stageOf(run, execution) === "checkpoint")
    return row(
      "集成与复验已完成，可一次签字放行",
      button("inspect", "测试报告"),
      button("checkpoint", "签署检查点"),
      button("quickApprove", "一键审批放行", true),
    );
  const r = review?.current;
  if (release?.approval) return row("正式版本可下载", link(data.path + "/release/published", "下载正式包"));
  if (!review?.stale && approvable(r, execution.report))
    return row("请核对当前 Git 变更", button("inspect", "查看审查"), button("decide", "人工审查", true));
  if (r?.commit_sha === execution.report?.commit_sha && !review?.stale) {
    if (r.status === "approved") return row("人工审查已通过");
    if (r.status === "changes_requested")
      return row("需要修改代码", button("reopen", "重新打开工作包", true));
    if (!["checking", "retryable"].includes(r.status)) return row("审查受阻", button("inspect", "查看审查"));
  }
  return row("已通过构建与测试", button("review", "AI 加强审查（可选）"), button("quickApprove", "一键审批放行", true));
}
