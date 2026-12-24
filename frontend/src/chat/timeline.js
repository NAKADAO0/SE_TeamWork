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

export function steps(data) {
  const n = phaseOf(stageOf(data.run, data.execution));
  return phases
    .map(
      (
        p,
        i,
      ) => `<button data-phase="${i}" class="${i === n ? "current" : i < n ? "done" : ""}" ${i > n ? "disabled" : ""}>
    <span>${i < n ? icon("check") : i + 1}</span>${p.name}</button>`,
    )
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
    if (!["collaborate", "review", "generate"].includes(e.node_id) || !e.output) continue;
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
  if (info.draft?.clarification) requests.push(info.draft.clarification);
  const blocks = requests.map(
    (q) => `<div><b>${h(q.question)}</b><p>${h([q.new_conflict, q.recommendation, q.impact].filter(Boolean).join("\n"))}</p>
      ${(q.options || []).map((o) => `<button data-answer="${h(q.question + " " + o.label)}" title="${h(o.description)}">${h(o.label)}</button>`).join("")}</div>`,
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
  return blocks.length ? `<div class="issues">${blocks.join("")}</div>` : "";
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
          ${checks.length ? `<details data-key="checks"><summary>设计 QA · 已采纳的验收标准</summary>${checks.map((c) => `<h4>${h(c.title)}</h4><p>${h(c.content)}</p>`).join("")}</details>` : ""}`,
          ),
        );
      }
      if (id === "detailed_design" && run.detailed_design)
        parts.push(agent("architect", "架构 Agent", `<p>${h(run.detailed_design.summary)}</p>`));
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
        parts.push(`<div class="record">${lanes.map((l) => `<p>${h(l.title || l.id)}　<b>${l.reused ? "复用基线" : h({ merged: "已合并", passed: "已通过", awaiting_approval: "待处理", failed: "失败", running: "执行中" }[l.status] || l.status)}</b></p>`).join("")}
          ${execution.status === "running" ? '<div class="live"><i></i>正在生成代码并验证工作包</div>' : ""}${h(execution.last_error)}</div>`);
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
        parts.push(
          agent(
            "delivery",
            "交付 Agent",
            `<p>集成验证已通过。${release?.approval ? "正式版本已发布" : h(same ? status[current?.status] || "请检查审查记录" : "等待当前提交的代码审查")}。</p>${gitSummary}
          <div class="actions">${release?.candidate ? link(data.path + "/release/candidate", "候选包") : ""}${release?.approval ? link(data.path + "/release/published", "正式包") : ""}
          ${!execution.report.exe ? link(data.path + "/workspace-archive", "源码包") : ""}
          ${execution.design?.target_stack?.backend?.toLowerCase() === "fastapi" ? button("preview", "启动 Web 预览", true) : ""}
          ${button("gitRemote", gitStatus?.configured ? "Git 远端设置" : "绑定 Git 仓库")}
          ${gitStatus?.ready_to_publish ? button("gitPublish", "推送到 Git", true) : ""}</div>`,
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
  if (status === "running") return row(stages[stage] + "进行中", button("pause", icon("pause") + "暂停"));
  if (status === "ready")
    return row("下一步 · " + stages[stage], button("start", "开始" + stages[stage], true));
  if (status === "failed" || status === "paused")
    return row(
      status === "failed" ? "运行中断，已保留进度" : "已暂停",
      button("resume", status === "failed" ? "重试失败节点" : "继续运行", true),
    );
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
              ? "确认并生成任务计划"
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
    return row("架构与编排待审查", button("inspect", "测试报告"), button("checkpoint", "签署检查点", true));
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
  return row("已通过构建与测试", button("review", "提交真实代码审查", true));
}
