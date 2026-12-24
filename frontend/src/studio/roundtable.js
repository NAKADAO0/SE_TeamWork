import { escapeHtml as h } from "../shared/dom.js";
import { bindDecisionAnswers, questionMarkup, specMarkup } from "./content.js";
import { documentCardMarkup } from "./markdown.js";

export const roomStages = ["input", "requirements", "product"];
const host = { id: "@host", name: "圆桌主持", focus: "整合讨论，整理阶段结论与提案" };
const reviewer = { id: "@reviewer", name: "独立审查", focus: "检查方案、审查风险与待确认事项" };
let teamNames = {};
const human = { id: "@human", name: "你", focus: "补充项目事实，回应讨论并审阅提案" };
const positions = { agree: "同意", object: "反对", supplement: "补充" };
const dispositions = { accepted: "采纳", rejected: "未采纳", needs_evidence: "待补证据" };
const stageNames = { input: "用户输入", requirements: "需求分析", product: "产品设计" };
const formatter = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
const time = value => value && Number.isFinite(Date.parse(value)) ? formatter.format(new Date(value)) : "";
const paragraphs = items => (items ?? []).map(item => `<p>${h(item)}</p>`).join("");
const section = (title, items) => items?.length ? `<h4>${h(title)}</h4>${paragraphs(items)}` : "";

function speaker(execution) {
  if (execution.role?.id) return execution.role;
  if (execution.node_id === "generate") return host;
  if (execution.node_id === "review") return reviewer;
  return null;
}

export function pendingStageMessages(run, stage) {
  if (!run.roundtable || !["requirements", "product"].includes(stage)) return false;
  const seen = new Set(run.stages[stage]?.draft?.roundtable_message_ids ?? []);
  return (run.roundtable_messages ?? []).some(message => message.stage === stage && !seen.has(message.id));
}

export function roomHistory(run) {
  const entries = [];
  if (run.source) entries.push({
    id: "@source", stage: "input", role: human, kind: "项目输入", text: run.source, at: run.created_at,
  });
  for (const call of run.executions ?? []) {
    const role = speaker(call);
    if (!roomStages.includes(call.stage_id) || call.status !== "succeeded" || !role || !call.output) continue;
    entries.push({
      id: call.key, alias: call.id, stage: call.stage_id, role, body: call.output,
      kind: call.output.results ? "计票结果" : call.output.votes ? "成员投票" : call.output.batches ? "协调派工" : call.node_id === "generate" ? "主持汇总" : call.node_id === "review" ? "审查意见" : call.output.replies?.length ? "相互评议" : "角色发言",
      round: call.key.match(/:d(\d+):/)?.[1], text: call.output.summary, at: call.ended_at, replyable: true,
    });
  }
  for (const message of run.roundtable_messages ?? []) {
    entries.push({ id: message.id, stage: message.stage, role: human, kind: "人工发言", text: message.text, at: message.created_at, reply: message.reply_to, replyable: true });
  }
  for (const [index, review] of (run.review_history ?? []).entries()) {
    entries.push({
      id: "@decision-" + index, stage: review.stage, role: human,
      kind: review.action === "confirmed" ? "已通过提案" : "已退回提案",
      text: `Proposal v${review.version}${review.note ? "\n" + review.note : ""}`, at: review.timestamp,
    });
  }
  entries.sort((a, b) => (Date.parse(a.at) || 0) - (Date.parse(b.at) || 0));
  const lookup = new Map();
  for (const entry of entries) {
    lookup.set(entry.id, entry);
    if (entry.alias) lookup.set(entry.alias, entry);
  }
  return { entries, lookup };
}

function quote(id, lookup, label) {
  const entry = lookup.get(id);
  const excerpt = entry?.text ? " · " + entry.text.slice(0, 58) : "";
  return `<blockquote>${h(label)} ${h(entry?.role.name ?? id)}${h(excerpt)}</blockquote>`;
}

function turnBody(entry, lookup) {
  const out = entry.body ?? {};
  const replies = (out.replies ?? []).map(item =>
    `${quote(item.proposal_id, lookup, positions[item.position] ?? "回应")}<p>${h(item.reason)}</p>${item.change ? "<p>调整依据 · " + h(item.change) + "</p>" : ""}`
  ).join("");
  const details = (out.sections ?? []).map(item => `<h4>${h(item.title)}</h4><p>${h(item.content)}</p>`).join("") +
    section("已确认事实", out.confirmed_facts?.map(item => typeof item === "string" ? item : item.quote)) + section("假设", out.assumptions) +
    section("依据", out.evidence) + section("风险", out.risks) + section("待确认", out.open_questions ?? out.questions?.filter(q => typeof q === "string")) +
    (out.issues ?? []).map(item => `<p>${h(item.message)}</p>`).join("") +
    (out.decisions ?? []).map(item => quote(item.proposal_id, lookup, dispositions[item.disposition] ?? "处理") + paragraphs([item.reason])).join("");
  const text = entry.text ?? "";
  const long = text.length > 700;
  return (entry.reply ? quote(entry.reply, lookup, "回复") : "") +
    (out.alternatives ? section(out.alternatives.issue, out.alternatives.options.map((option, i) => (i + 1) + ". " + option)) : "") +
    (out.votes ?? []).map(v => quote(v.motion, lookup, "表决") + `<p>${v.choice ? "选项 " + h(v.choice) : "全部否决"} · ${h(v.reason)}</p>`).join("") +
    (out.results ?? []).map(r => section(r.issue, ["全部否决", ...r.options].map((option, i) => option + " · " + r.counts[i] + " 票").concat(r.winner ? "胜出：" + r.options[r.winner - 1] : r.outcome))).join("") +
    (out.batches ?? []).map((batch, index) => `<h4>第 ${index + 1} 批 · ${batch.length > 1 ? "并行" : "单项任务"}</h4>` +
      batch.map(task => `<p><strong>${h(teamNames[task.role] ?? task.role)}</strong> · ${h(task.task)}</p>`).join("")).join("") +
    `<p>${h(long ? text.slice(0, 700) + "…" : text)}</p>` + replies +
    (long || details ? `<details><summary>查看全文与依据</summary>${long ? paragraphs([text]) : ""}${details}</details>` : "");
}

function roster(run, stage, definition) {
  const calls = run.executions.filter(call => call.stage_id === stage);
  const roles = new Map();
  if (run.coordinated) roles.set("coordinator", definition.team.find(role => role.id === "coordinator"));
  for (const role of run.coordinated ? [] : definition.roundtable_roles?.[stage] ?? []) roles.set(role.id, role);
  for (const role of run.stages[stage]?.roles ?? []) roles.set(role.id, role);
  for (const call of calls) if (call.role?.id) roles.set(call.role.id, call.role);
  if (!run.coordinated) roles.set(host.id, host);
  if (!run.coordinated && (stage !== "input" || calls.some(call => call.node_id === "review"))) roles.set(reviewer.id, reviewer);
  roles.set(human.id, human);
  return [...roles.values()];
}

export function resultMarkup(run, stage, info, artifact, answerForm = "", documents = []) {
  if (stage === "input") {
    const brief = run.input_brief ?? info.draft;
    const materials = brief?.materials ?? [
      { id: "source", label: run.input_mode === "spec" ? "已有规格" : "用户正文", text: run.source },
      ...(run.input_attachments ?? []).map(item => ({ label: item.name, text: item.text })),
    ];
    const cite = item => typeof item === "string" ? item :
      `${materials.find(material => material.id === item.material_id)?.label ?? item.material_id} · 「${item.quote}」`;
    const question = run.stage === "input" && run.status === "needs_input" ? brief?.clarification : null;
    return `<h4>原始材料</h4>${materials.map(item =>
      (item.id === "source" && run.input_mode !== "spec") || item.id?.startsWith("answer:")
        ? `<section><h5>${h(item.label)}</h5><pre class="rt-material">${h(item.text)}</pre></section>`
        : `<details><summary>${h(item.label)}</summary><pre class="rt-material">${h(item.text)}</pre></details>`).join("")}
      ${brief ? `<h4>简报摘要</h4><p>${h(brief.summary)}</p>
        ${section("已知事实与约束", brief.confirmed_facts?.map(cite))}
        ${section("团队理解与候选", brief.assumptions)}
        ${section("需求分析议题", brief.open_questions)}
        ${section("用户回答与委托", (info.resolutions ?? brief.resolutions)?.map(item =>
          `${item.question.question}\n${item.question.evidence.map(cite).join("\n")}\n${item.delegated ? "让团队先提方案" : item.text}`))}
        ${question ? `<h4>需要你的选择</h4><p><strong>${h(question.question)}</strong></p>
          <p>${h(question.impact)}</p>${paragraphs(question.evidence.map(cite))}
          ${section("回答示例", question.examples)}` : ""}`
        : '<p class="rt-muted">协调 Agent 整理后，输入简报会显示在这里。</p>'}`;
  }
  const proposalUrl = version => "/studio/runs/" + encodeURIComponent(run.id) + "/proposals/" + stage + "?version=" + encodeURIComponent(version);
  const prior = stage === "requirements" ? (run.artifacts ?? []).filter(item =>
    item.stage_id === stage && item.version !== artifact?.version).slice().reverse() : [];
  const history = prior.length ? `<details class="rt-version-history"><summary>查看历史提案（${prior.length}）</summary><ul>${prior.map(item =>
    `<li><a href="${proposalUrl(item.version)}" target="_blank" rel="noopener">查看 v${h(item.version)} · ${h(item.spec?.product || stageNames[stage])} ↗</a></li>`).join("")}</ul></details>` : "";
  const proposal = info.draft ?? artifact;
  const stageDocId = stage === "requirements" ? "requirements_spec" : stage === "product" ? "overview_design" : "";
  const stageDoc = stageDocId ? (documents ?? []).find(d => d.id === stageDocId) : null;
  const stageDocHtml = stageDoc ? `<div class="rt-md-doc-wrap">${documentCardMarkup(stageDoc, { runId: run.id, compact: true })}</div>` : "";
  if (!proposal) return '<p class="rt-muted">主持整合各角色的意见后，阶段提案会显示在这里。</p>' + history;
  const url = artifact && proposalUrl(artifact.version);
  if (stage === "requirements" && proposal.spec) {
    const spec = artifact?.spec ?? proposal.spec;
    const scope = spec.scope ?? {};
    const bullets = (title, items) => items?.length
      ? `<section><h4>${h(title)}</h4><ul>${items.map(item => `<li>${h(item)}</li>`).join("")}</ul></section>` : "";
    const handoff = artifact?.requirements_handoff;
    const openIssues = handoff?.open_issues ?? [];
    const issueMarkup = issue => {
      const refs = issue.requirement_ids.join("、") || (issue.project_level ? "项目级" : "待关联");
      return `<li>${issue.owner === "decision" ? `<strong>${h(issue.question)}</strong>` : h(refs + " · " + issue.question)}${issue.impact ? paragraphs(["影响 · " + issue.impact]) : ""}
        ${issue.options.length ? `<ul class="rt-issue-options">${issue.options.map(option => `<li><strong>${h(option.label)}</strong>${option.description ? ` · ${h(option.description)}` : ""}</li>`).join("")}</ul>` : ""}
        ${issue.owner === "decision" ? "" : `<details><summary>查看原始依据</summary>${paragraphs(issue.evidence.map(entry => `v${entry.version} · ${entry.id} · ${entry.text}`))}</details>`}</li>`;
    };
    const issueSections = Object.entries({decision: "需要负责人决定", team: "团队可补写", review: "待复查"}).map(([owner, label]) => {
      if (owner === "decision" && (info.coordinator_questions || answerForm)) return answerForm;
      const items = openIssues.filter(issue => issue.owner === owner);
      return items.length ? `<section class="rt-issue-group" data-owner="${owner}"><h4>${label} <span>${items.length} 项</span></h4><ul>${items.map(issueMarkup).join("")}</ul></section>` : "";
    }).join("");
    const reqKeywords = proposal.requirement_keywords ?? artifact?.requirement_keywords ?? spec.requirement_keywords ?? [];
    const reqKeywordsHtml = reqKeywords.length
      ? `<section class="rt-keywords"><h4>需求分析关键词</h4><div class="rt-keyword-list">${reqKeywords.map(k => `<span class="rt-keyword-chip">${h(k)}</span>`).join("")}</div></section>`
      : "";
    const acceptance = (handoff?.requirements ?? spec.requirements ?? []).map(req =>
      `<li><strong>${h(req.id)} · ${h(req.goal)}</strong><p>${h([req.acceptance].flat().join("；"))}</p></li>`).join("");
    return `<article class="rt-project-proposal"><h4>${h(spec.product || "项目目标")}</h4>
      <p>${h(scope.goal || run.source)}</p>
      ${reqKeywordsHtml}
      ${bullets("本期要做", scope.included)}${bullets("本期暂不做", scope.excluded)}
      ${acceptance ? `<details><summary>逐项查看功能与验收条件</summary><ul>${acceptance}</ul></details>` : ""}
      ${bullets("已落实", handoff?.implemented.flatMap(item => [item.issue.question, item.review,
        ...item.changes.map(change => `${change.requirement_id} · ${change.before} → ${change.after}`)]))}
      ${url ? `<div class="rt-links"><a href="${url}" target="_blank" rel="noopener">打开完整提案 v${h(artifact.version)} ↗</a><a href="${url}&amp;download=true" download>下载 HTML</a></div>` : ""}${history}
      ${handoff ? issueSections : answerForm || bullets("需要你决定", proposal.questions ?? info.questions)}
      ${stageDocHtml}
    </article>`;
  }
  if (stage === "product") {
    const keywords = proposal.product_keywords ?? artifact?.product_keywords ?? proposal.spec?.product_keywords ?? [];
    const keywordsHtml = keywords.length
      ? `<section class="rt-keywords"><h4>产品方案关键词（概要设计要点）</h4><div class="rt-keyword-list">${keywords.map(k => `<span class="rt-keyword-chip">${h(k)}</span>`).join("")}</div></section>`
      : "";
    return `<p>${h(proposal.summary)}</p>${keywordsHtml}${url ? `<div class="rt-links"><a href="${url}" target="_blank" rel="noopener">打开 Proposal v${h(artifact.version)} ↗</a><a href="${url}&amp;download=true" download>下载 HTML</a></div>` : ""}${proposal.spec ? `<details><summary>查看提案内容</summary>${specMarkup(proposal.spec, stage)}${section("设计假设", proposal.assumptions)}</details>` : ""}${stageDocHtml}${answerForm}`;
  }
  return `<p>${h(proposal.summary)}</p>${url ? `<div class="rt-links"><a href="${url}" target="_blank" rel="noopener">打开 Proposal v${h(artifact.version)} ↗</a><a href="${url}&amp;download=true" download>下载 HTML</a></div>` : ""}${proposal.spec ? `<details><summary>查看提案内容</summary>${specMarkup(proposal.spec, stage)}${section("设计假设", proposal.assumptions)}</details>` : ""}`;
}

function updateMarkup(element, markup) {
  if (element._previousMarkup === markup) return;
  element._previousMarkup = markup;
  element.innerHTML = markup;
}

export function renderIntakeSeats(root, definition) {
  teamNames = Object.fromEntries((definition.team ?? []).map(role => [role.id, role.name]));
  const roles = [human, definition.team?.find(role => role.id === "coordinator") ?? host];
  root.hidden = false;
  root.innerHTML = '<div class="rt-orbit"><div class="rt-disc"><strong>输入简报</strong></div>' +
    roles.map((role, i) => {
      const angle = Math.PI / 2 + 2 * Math.PI * i / roles.length;
      return `<div class="rt-seat" style="--x:${50+38*Math.cos(angle)}%;--y:${50+39*Math.sin(angle)}%"><span class="rt-avatar">${h(role.name.slice(0,1))}</span><strong>${h(role.name)}</strong></div>`;
    }).join("") + '</div>';
}

export function mountRoundtable(root, { post, decide, openDecision, onError }) {
  root.innerHTML = `<div class="rt-room">
    <div class="rt-main">
      <section class="rt-conference"><header class="rt-heading"><h3>协作圆桌</h3><span class="rt-state"></span></header>
        <div class="rt-orbit"><div class="rt-disc"><span class="rt-disc-mark" aria-hidden="true">◉</span><strong></strong><small></small></div><div class="rt-seats" aria-label="圆桌成员"></div></div>
        <section class="rt-memory" hidden><header class="rt-heading"><h4>角色记忆</h4><button type="button" data-close-memory>收起</button></header><div class="rt-memory-body"></div></section>
      </section>
      <section class="rt-result"><header class="rt-heading"><h3></h3><span class="rt-approval"></span></header><div class="rt-preview"></div>
        <form class="rt-intake-answer" hidden>
          <label>你的回答<textarea rows="2" maxlength="12000" required></textarea></label>
          <div class="rt-verdict"><button type="button" data-delegate-input>让团队先提方案</button><button type="submit" class="primary">提交回答</button></div>
        </form>
        <div class="rt-review" hidden><div class="rt-review-notes"></div>
          <label class="rt-ack" hidden><input type="checkbox"> 我已核对并接受 AI 暂定事项及其影响</label>
          <label>审批意见或修改建议<textarea class="rt-rationale" rows="2" maxlength="12000" placeholder="退回时，请说明需要修改的内容"></textarea></label>
          <button class="rt-decision-link" type="button" hidden>回答待确认事项</button>
          <div class="rt-verdict"><button type="button" data-reject>退回修改</button><button type="button" class="primary" data-approve>确认通过 Proposal</button></div>
        </div>
      </section>
    </div>
    <aside class="rt-chat" aria-label="圆桌聊天"><header class="rt-heading"><h3>讨论记录</h3><select class="rt-filter" aria-label="讨论记录范围"><option value="stage">本阶段</option><option value="all">全部阶段</option></select></header>
      <ol class="rt-log" aria-label="按时间排列的发言" tabindex="0"></ol>
      <form class="rt-composer"><div class="rt-reply" hidden><span></span><button type="button" data-cancel-reply>取消引用</button></div>
        <label>你的发言<textarea rows="2" maxlength="12000" required placeholder="补充需求，或回应桌上的讨论…"></textarea></label>
        <div class="rt-send-row"><small class="rt-chat-state"></small><button class="primary" type="submit">发送</button></div>
      </form>
    </aside></div>`;
  const el = selector => root.querySelector(selector);
  const chat = el(".rt-composer textarea");
  const rationale = el(".rt-rationale");
  const log = el(".rt-log");
  const drafts = new Map();
  let context, selectedRole, currentKey, history, draft, writable, currentArtifact;
  let submitting = false;
  let visibleCount = 0, logView = "", revealTimer;

  const keyOf = ctx => JSON.stringify([ctx.run.id, ctx.stage]);

  function renderHistory(forceBottom = false) {
    const { stage } = context;
    const all = el(".rt-filter").value === "all";
    const matching = history.entries.filter(item => all || item.stage === stage);
    const view = JSON.stringify([currentKey, all, context.replaying]);
    if (view !== logView || context.replaying) {
      clearTimeout(revealTimer);
      revealTimer = null;
      logView = view;
      visibleCount = matching.length;
    } else if (!revealTimer && visibleCount < matching.length) {
      visibleCount++;
    }
    const entries = matching.slice(0, visibleCount);
    if (!revealTimer && visibleCount < matching.length) {
      revealTimer = setTimeout(() => { revealTimer = null; if (context) renderHistory(); }, 650);
    }
    const stick = forceBottom || log.scrollHeight - log.scrollTop - log.clientHeight < 45;
    // Keep expanded turns, focused links and scroll position when new turns arrive.
    const old = new Map([...log.children].map(item => [item.dataset.turn, item]));
    const retained = new Set();
    entries.forEach((entry, index) => {
      let item = old.get(entry.id);
      if (!item) item = document.createElement("li");
      item.dataset.turn = entry.id;
      item.dataset.human = String(entry.role.id === human.id);
      const reply = writable && entry.replyable && stage === entry.stage;
      const markup = `<header><strong>${h(entry.role.name)}</strong><time datetime="${h(entry.at)}" title="${h(entry.at)}">${h(time(entry.at))}</time></header><small>${all ? h(stageNames[entry.stage]) + " · " : ""}${entry.round == null ? "" : "第 " + (Number(entry.round) + 1) + " 轮 · "}${h(entry.kind)}</small>${turnBody(entry, history.lookup)}${reply ? `<button type="button" data-reply="${h(entry.id)}">回复</button>` : ""}`;
      updateMarkup(item, markup);
      if (log.children[index] !== item) log.insertBefore(item, log.children[index] ?? null);
      retained.add(item);
    });
    for (const item of old.values()) if (!retained.has(item)) item.remove();
    if (!entries.length) updateMarkup(log, '<li class="rt-log-empty">本阶段尚无发言。</li>');
    if (entries.length) log._previousMarkup = null;
    if (stick) log.scrollTop = log.scrollHeight;
  }

  function renderMemory() {
    const role = roster(context.run, context.stage, context.definition).find(role => role.id === selectedRole);
    el(".rt-memory").hidden = !role;
    if (!role) return;
    const saved = context.run.role_memories?.[role.id] ?? [];
    const turns = role.id === human.id ? history.entries.filter(item => item.role.id === human.id) :
      saved.map(entry => history.lookup.get(entry.proposal_id)).filter(Boolean);
    updateMarkup(el(".rt-memory-body"), `<strong>${h(role.name)}</strong><p>${h(role.focus)}</p><div class="rt-memory-turns">${turns.length ? turns.map(turn => `<details><summary>${h(stageNames[turn.stage])} · ${h(turn.kind)} · ${h(time(turn.at))}</summary>${turnBody(turn, history.lookup)}</details>`).join("") : '<p class="rt-muted">此角色尚无已保存的发言。</p>'}</div>`);
  }

  function update(ctx) {
    root.hidden = !ctx;
    if (!ctx) { context = null; return; }
    context = ctx;
    const { run, stage, definition, replaying, busy } = ctx;
    const info = run.stages[stage] ?? {};
    const key = keyOf(ctx);
    const switched = currentKey !== key;
    if (switched) {
      currentKey = key;
      selectedRole = null;
      if (!drafts.has(key)) drafts.set(key, { text: "", note: "", reply: null, ackEpoch: null });
      draft = drafts.get(key);
      chat.value = draft.text;
      rationale.value = draft.note;
      el(".rt-intake-answer textarea").value = "";
      el(".rt-main").scrollTop = 0;
    }
    history = roomHistory(run);
    writable = !replaying && run.stage === stage;
    const intake = stage === "input";
    el(".rt-composer").hidden = intake;
    const answerForm = el(".rt-intake-answer");
    answerForm.hidden = !(intake && writable && run.status === "needs_input" && info.draft?.clarification);
    for (const field of answerForm.elements) field.disabled = busy || answerForm.hidden;
    const roles = roster(run, stage, definition);
    const calls = run.executions.filter(call => call.stage_id === stage);
    const activeRoles = calls.filter(call => call.status === "running").map(speaker).filter(Boolean);
    const activeRole = activeRoles.at(-1);
    const stageDone = stage === "input" ? Boolean(run.input_brief) : Boolean(info.confirmed);
    const verdictNeeded = writable && run.status === "awaiting_confirmation";
    const inHumanTurn = writable && ["needs_input","needs_resolution","awaiting_confirmation"].includes(run.status);
    const latest = calls.findLast(call => call.status === "succeeded" && speaker(call));
    const thinking = run.status === "running" ? (info.thinking ?? []) : [];
    const status = replaying ? "历史回放" : thinking.length ? roles.filter(r => thinking.includes(r.id)).map(r => r.name).join("、") + " 思考中" : activeRole ? activeRoles.map(role => role.name).join("、") + "发言中" : inHumanTurn ? "等待你的决定" : stageDone ? intake ? "简报已交给需求分析" : "本阶段已完成" : run.stage !== stage ? "待启动" : ctx.statusLabel;
    el(".rt-state").textContent = status;
    el(".rt-disc strong").textContent = stageNames[stage];
    el(".rt-disc small").textContent = roles.length + " 位参与者";
    const members = roles.map((role, index) => {
      const angle = Math.PI / 2 + (2 * Math.PI * (index + 1)) / roles.length;
      const active = activeRoles.some(active => active.id === role.id) || (role.id === human.id && inHumanTurn);
      const hasSpoken = history.entries.some(turn => turn.stage === stage && turn.role.id === role.id);
      const seatState = thinking.includes(role.id) ? "思考中" : active ? role.id === human.id ? "请你审阅" : "发言中" : role.id === human.id ? "人工参与" : stageDone && hasSpoken ? "已完成" : latest && speaker(latest)?.id === role.id ? "刚刚发言" : hasSpoken ? "已发言" : "待发言";
      return `<button type="button" class="rt-seat" data-role="${h(role.id)}" data-active="${active}" aria-pressed="${selectedRole === role.id}" aria-label="${h(role.name)}，${seatState}，查看角色记忆" title="${h(role.focus)}" style="--x:${50 + 38*Math.cos(angle)}%;--y:${50 + 39*Math.sin(angle)}%"><span class="rt-avatar" aria-hidden="true">${h(role.name.slice(0, 1))}</span><strong>${h(role.name)}</strong><small>${seatState}</small></button>`;
    }).join("");
    updateMarkup(el(".rt-seats"), members);
    renderMemory();
    currentArtifact = run.artifacts.filter(item => item.stage_id === stage && !item.superseded).at(-1);
    const hasResult = stage === "input" ? run.input_brief : info.draft ?? currentArtifact;
    el(".rt-result h3").textContent =
      stage === "input" ? "我们怎样理解你的任务"
      : stage === "requirements" ? `需求规格说明书${currentArtifact ? ` v${currentArtifact.version}` : ""}`
      : stage === "product" ? `概要设计说明书${currentArtifact ? ` v${currentArtifact.version}` : ""}`
      : stageNames[stage] + " Proposal";
    const pending = pendingStageMessages(run, stage);
    el(".rt-approval").textContent = stageDone ? stage === "input" ? "已整理" : "人工已通过" : pending && hasResult ? "有新意见" : verdictNeeded ? "待人工审批" : writable && ["needs_input", "needs_resolution"].includes(run.status) ? "待你补充或决定" : hasResult ? "审查中" : "等待生成";
    const budget = run.stage_budgets?.[stage] ?? info.budget;
    const canAnswer = (stage === "requirements" || info.coordinator_questions?.length) && inHumanTurn && currentArtifact && info.draft &&
      (!budget || budget.used < budget.limit);
    const answersMarkup = canAnswer ? questionMarkup(info, currentArtifact.requirements_handoff) : "";
    const preview = el(".rt-preview");
    if (switched || preview.dataset.version !== String(currentArtifact?.version)) {
      preview._previousMarkup = null;
      preview.dataset.version = String(currentArtifact?.version);
    }
    updateMarkup(preview, resultMarkup(run, stage, info, currentArtifact, answersMarkup, ctx.documents ?? []));
    for (const field of preview.querySelectorAll(".decision-questions button, .decision-questions textarea")) field.disabled = busy;
    const reviewable = writable && stage !== "input" && Boolean(currentArtifact && info.draft) && ["awaiting_confirmation", "needs_input", "needs_resolution", "paused", "failed"].includes(run.status);
    el(".rt-review").hidden = !reviewable;
    const epoch = info.epoch ?? 1;
    el(".rt-ack").hidden = !info.provisional;
    el(".rt-ack input").checked = draft.ackEpoch === epoch;
    const notes = [];
    const humanDecision = ["needs_input", "needs_resolution"].includes(run.status);
    if (humanDecision && reviewable) notes.push("仍有待讨论事项。点击确认会采用当前版本并进入下一阶段，也可以填写建议退回修改。");
    if (pending && hasResult) notes.push("当前版本尚未纳入新的人工发言，请退回修改后再确认。");
    for (const d of info.team_decisions ?? []) notes.push(`团队决定 · ${d.question} ${d.choice}（${d.reason}）`);
    if (info.provisional) for (const entry of info.ai_decisions ?? []) notes.push(`${entry.question}：${entry.choice}\n${entry.reason} · ${entry.impact}`);
    updateMarkup(el(".rt-review-notes"), paragraphs(notes));
    el("[data-reject]").disabled = busy || !reviewable;
    el("[data-approve]").disabled = busy || !(verdictNeeded || humanDecision) || Boolean(info.hard_conflicts?.length) || !reviewable || pending || Boolean(info.provisional && draft.ackEpoch !== epoch);
    el(".rt-decision-link").hidden = Boolean(answersMarkup) || intake || !inHumanTurn || !(["needs_input", "needs_resolution"].includes(run.status) || currentArtifact?.requirements_handoff?.open_issues.some(issue => issue.owner === "decision"));
    chat.disabled = !writable;
    chat.placeholder = replaying ? "历史回放只读" : writable ? "补充需求，或回应桌上的讨论…" : "在当前运行阶段发言";
    el(".rt-send-row button").disabled = !writable || submitting;
    el(".rt-chat-state").textContent = replaying ? "历史只读" : writable ? "发送到本阶段圆桌" : "阶段记录只读";
    el(".rt-reply").hidden = !draft.reply || !writable;
    if (draft.reply) el(".rt-reply span").textContent = "回复 " + (history.lookup.get(draft.reply)?.role.name ?? "发言");
    renderHistory(switched);
  }

  bindDecisionAnswers(el(".rt-preview"), payload => {
    if (context && writable && !context.busy) return decide("answer", { ...payload, target_stage: context.stage });
  }, onError);
  el(".rt-intake-answer").addEventListener("submit", async event => {
    event.preventDefault();
    const field = event.currentTarget.querySelector("textarea");
    if (field.value.trim() && await decide("answer", { note: field.value })) field.value = "";
  });
  el("[data-delegate-input]").addEventListener("click", async () => {
    if (await decide("answer", { delegate_input: true })) el(".rt-intake-answer textarea").value = "";
  });

  chat.addEventListener("input", () => { draft.text = chat.value; draft.pending = null; chat.setCustomValidity(""); });
  rationale.addEventListener("input", () => { draft.note = rationale.value; rationale.setCustomValidity(""); });
  el(".rt-filter").onchange = () => renderHistory(true);
  el(".rt-ack input").onchange = event => {
    draft.ackEpoch = event.target.checked ? context.run.stages[context.stage]?.epoch ?? 1 : null;
    update(context);
  };
  root.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || !context) return;
    if (button.dataset.role || button.hasAttribute("data-close-memory")) {
      selectedRole = button.dataset.role === selectedRole ? null : button.dataset.role;
      update(context);
      if (selectedRole) el(".rt-memory").scrollIntoView({block:"nearest"});
    } else if (button.hasAttribute("data-reply") || button.hasAttribute("data-cancel-reply")) {
      if (!writable) return;
      draft.reply = button.dataset.reply ?? null;
      draft.pending = null;
      update(context);
      chat.focus();
    } else if (button.matches(".rt-decision-link")) {
      openDecision();
    } else if (button.hasAttribute("data-reject") || button.hasAttribute("data-approve")) {
      if (!writable || button.disabled) return;
      const reject = button.hasAttribute("data-reject");
      const note = rationale.value.trim();
      if (reject && !note) {
        rationale.setCustomValidity("请填写修改建议，说明需要调整的内容。");
        rationale.reportValidity();
        return;
      }
      const submitted = draft;
      if (await decide(reject ? "replan" : "confirm", { note, target_stage: context.stage, acknowledge_provisional: el(".rt-ack input").checked })) {
        submitted.note = "";
        if (draft === submitted) rationale.value = "";
      }
    }
  });
  el(".rt-composer").onsubmit = async event => {
    event.preventDefault();
    if (!context || !writable || submitting) return;
    const text = chat.value.trim();
    if (!text) { chat.setCustomValidity("请输入发言内容。"); chat.reportValidity(); return; }
    const submitted = draft;
    const payload = submitted.pending ??= { id: crypto.randomUUID?.() ?? "m-" + Date.now() + "-" + Math.random().toString(36).slice(2), stage: context.stage, text, ...(submitted.reply ? {reply_to:submitted.reply} : {}) };
    submitting = true;
    update(context);
    try {
      await post(context.run.id, payload);
      if (submitted.pending === payload) {
        Object.assign(submitted, {text:"", reply:null, pending:null});
        if (submitted === draft) chat.value = "";
      }
    } catch (err) { onError(err.message); }
    finally { submitting = false; if (context) update(context); }
  };
  return {update};
}

