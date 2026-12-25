import { escapeHtml as h } from "../shared/dom.js";
import { specMarkup } from "./content.js";

const verdict = { accepted: "已采纳", rejected: "未采纳", needs_evidence: "待补证据" };
const position = { agree: "认同", object: "反对", supplement: "补充" };
const tone = { accepted: "accepted", rejected: "rejected", needs_evidence: "pending" };
const architectureAgentNames = new Map([
  ["architect", "架构"],
  ["data", "数据"],
  ["data-architect", "数据"],
  ["security", "安全"],
  ["delivery", "交付"],
  ["product", "产品"],
  ["feasibility", "技术可行性"],
  ["regulatory-compliance", "监管合规"],
  ["coordinator", "协调"],
  ["reviewer", "审查"],
]);

function agentName(id, name = id) {
  if (!name) return "待分派";
  const label = architectureAgentNames.get(id) ?? name.trim()
    .replace(/\s*Agent$/i, "")
    .replace(/(?:专员|工程师|架构师|设计师|分析师|顾问|专家|审核员|负责人)$/, "");
  return label ? label + " Agent" : "Agent";
}

function architectureState(run) {
  const stage = run.stages?.architecture ?? {};
  const artifacts = (run.artifacts ?? []).filter(item => item.stage_id === "architecture");
  const artifact = artifacts.findLast(item => !item.superseded);
  const requests = stage.draft?.decision_requests?.length ? stage.draft.decision_requests :
    (stage.questions ?? []).map((question, index) => ({ id: "Q" + (index + 1), question }));
  const blockers = requests.filter(request => !stage.confirmed && (stage.questions ?? []).includes(request.question));
  const topics = (stage.architecture_topics ?? []).map(topic => ({
    ...topic,
    human: blockers.filter(request => {
      const key = (request.topic_key ?? "").toUpperCase();
      return key === topic.id || key.startsWith(topic.id + ":");
    }),
  }));
  const unassigned = blockers.filter(request => !topics.some(topic => topic.human.includes(request)));
  return { stage, artifacts, artifact, blockers, topics, unassigned };
}

const topicButton = (id, label = "打开议题") =>
  `<button type="button" data-open-arch-topic="${h(id)}">${h(label)}</button>`;

function topicProgress(run, topic, stage) {
  if (topic.human.length) return "待你决定";
  if (stage.confirmed) return "已确认";
  const successful = (run.executions ?? []).filter(call =>
    call.stage_id === "architecture" && call.status === "succeeded" && call.role?.topic_id === topic.id);
  const keys = new Set(successful.map(call => call.key));
  for (const turn of stage.discussion ?? []) if (turn.role?.topic_id === topic.id) keys.add(turn.id);
  const decisions = (stage.draft?.decisions ?? []).filter(item => keys.has(item.proposal_id));
  if (decisions.some(item => item.disposition === "needs_evidence")) return "待补证据";
  if (decisions.length) return "已有结论";
  if (keys.size) return "分析与评议中";
  const waiting = topic.depends_on.some(id => !(run.executions ?? []).some(call =>
    call.stage_id === "architecture" && call.status === "succeeded" && call.role?.topic_id === id));
  return waiting ? "等上游" : "可分派";
}

export function architectureTaskBoard(run) {
  const { stage, topics, unassigned } = architectureState(run);
  const roles = new Map((stage.roles ?? []).map(role => [role.id, role.name]));
  const titles = new Map(topics.map(topic => [topic.id, topic.question]));
  return `<div class="arch-workbench"><div class="arch-board">
    ${topics.map(topic => `<article class="arch-task-card"><span class="arch-state">${h(topicProgress(run, topic, stage))}</span>
      <h3>${h(topic.question)}</h3>
      <dl><dt>负责</dt><dd>${h(agentName(topic.roles[0], roles.get(topic.roles[0])))}</dd>
      <dt>复核</dt><dd>${h(agentName(topic.roles[1], roles.get(topic.roles[1])))}</dd>
      <dt>前置议题</dt><dd>${h(topic.depends_on.map(id => titles.get(id) ?? id).join("、") || "可独立分析")}</dd>
      <dt>预期证据</dt><dd>${h(topic.evidence ?? "需求与产品设计中的相关条款、备选方案取舍与待验证项")}</dd></dl>
      ${topicButton(topic.id)}</article>`).join("")}
    ${unassigned.map(request => `<article class="arch-task-card"><span class="arch-state">待你决定</span>
      <h3>${h(request.question)}</h3><p>${h(request.impact)}</p>
      ${topicButton(request.id, "查看备选方案")}</article>`).join("")}
  </div>${!topics.length && !unassigned.length ? '<p class="muted">协调 Agent 分派议题后将显示在此处。已保存的历史提案可在议题决策室查看。</p>' : ""}</div>`;
}

export function architectureFinalMarkup(run) {
  const { stage, artifact, artifacts, topics, blockers } = architectureState(run);
  const draft = artifact ?? stage.draft;
  if (!draft?.spec) return '<p class="muted">架构分析收束后将生成定稿。</p>';
  const turns = new Map((stage.discussion ?? []).map(item => [item.id, item]));
  const decisions = draft.decisions ?? stage.draft?.decisions ?? [];
  return `<div class="arch-workbench arch-final">
    <div class="arch-final-head"><strong>${stage.confirmed ? "已确认 · 供详细设计使用" : "待确认 · 架构草案"}${artifact ? " · v" + h(artifact.version) : ""}</strong>
    <p>${h(draft.summary)}</p></div>
    ${blockers.length ? '<div class="arch-human-question"><strong>还有 ' + blockers.length +
      ' 项待决事项</strong> <button type="button" data-open-confirm>处理待确认问题</button></div>' : ''}
    <section><h3>架构规格</h3>${draft.architecture
      ? `<p>${h(draft.architecture.layers)} · ${h(draft.architecture.communication)}</p>
          <p>${h(draft.architecture.infrastructure)}</p><p>${h(draft.architecture.consistency)}</p>
          <ul>${draft.architecture.boundaries.map(b => `<li>${h(b.module_id)} · ${h(b.directory)} · ${h(b.responsibility)} · ${h((b.requirement_ids ?? []).join("、"))}</li>`).join("")}</ul>
          <details><summary>技术栈、数据归属、共享文件与决策</summary><pre>${h(JSON.stringify(draft.architecture, null, 2))}</pre></details>`
      : specMarkup(draft.spec, "architecture")}</section>
    ${decisions.length ? `<details class="arch-decisions-collapse"${decisions.length <= 4 ? " open" : ""}><summary>决策与依据（${decisions.length} 条）</summary><ul class="arch-decision-list">` + decisions.map(item => {
      const role = turns.get(item.proposal_id)?.role;
      const topic = topics.find(candidate => candidate.id === role?.topic_id);
      return '<li><strong>' + h(topic?.question ?? (role ? agentName(role.id, role.name) : "历史评议")) +
        '</strong><p>' + h(item.reason) + '</p>' +
        (topic ? topicButton(topic.id, "追溯议题") : '') + '</li>';
    }).join("") + '</ul></details>' : ''}
    ${artifact?.diff?.length ? '<details><summary>与上一个版本的差异</summary><pre>' + h(artifact.diff.join("\n")) + '</pre></details>' : ''}
    ${artifacts.length > 1 ? '<details><summary>版本沿革</summary><ul>' + artifacts.map(item =>
      '<li>v' + h(item.version) + ' · ' + h(item.summary) + '</li>').join("") + '</ul></details>' : ''}
  </div>`;
}

export function architectureMarkup(run, { topicId, step, writable = false, busy = false, drafts = new Map() } = {}) {
  const { stage, artifact, topics, unassigned } = architectureState(run);
  const design = run.detailed_design;
  const draft = artifact ?? stage.draft;
  const collected = stage.discussion ?? [];
  const turns = new Map((run.executions ?? [])
    .filter(call => call.stage_id === "architecture" && call.node_id === "collaborate" &&
      call.status === "succeeded" && call.role && call.output && !call.output.topics)
    .map(call => [call.key, { ...call.output, id: call.key, role: call.role, at: call.ended_at }]));
  for (const turn of collected) if (!turns.has(turn.id)) turns.set(turn.id, turn);
  const ids = new Map([...turns.keys()].map((key, index) => [key, "arch-turn-" + index]));
  const topicIds = new Set(topics.map(topic => topic.id));
  const roles = new Map((stage.roles ?? []).map(role => [role.id, role.name]));
  const decisions = draft?.decisions ?? stage.draft?.decisions ?? [];
  const speakerName = id => {
    const role = turns.get(id)?.role;
    return role ? agentName(role.id, role.name) : "关联提案";
  };
  const pointer = (id, label) => ids.has(id)
    ? '<a href="#' + ids.get(id) + '" data-architecture-turn="' + ids.get(id) +
      '" data-architecture-room="' + h(topicIds.has(turns.get(id).role.topic_id) ? turns.get(id).role.topic_id : "@history") +
      '">' + h(label) + '</a>'
    : '<span>' + h(label) + '</span>';
  function renderRounds(items) {
    return items.map(turn => {
      const round = turn.id.match(/:d(\d+):/)?.[1];
      const label = round === undefined ? "历史提案" : Number(round) === 0 ? "独立出案" : "第 " + round + " 轮评议";
      const replies = turn.replies ?? [];
      const sections = turn.sections ?? [];
      const evidence = turn.evidence ?? [];
      return '<article id="' + ids.get(turn.id) + '" class="arch-turn" tabindex="-1">' +
        '<header><strong>' + h(agentName(turn.role.id, turn.role.name)) + '</strong>' +
        '<small>' + h(label) + '</small></header>' +
        '<p>' + h(turn.summary ?? "") + '</p>' +
        (turn.alternatives ? '<details><summary>' + h(turn.alternatives.issue) + '</summary><ul>' +
          turn.alternatives.options.map(option => '<li>' + h(option) + '</li>').join("") + '</ul></details>' : '') +
        replies.map(reply => '<blockquote><strong>' +
          pointer(reply.proposal_id, (position[reply.position] ?? "回应") + " · " +
            speakerName(reply.proposal_id)) + '</strong><p>' + h(reply.reason) + '</p>' +
          (reply.change ? '<p>' + h(reply.change) + '</p>' : '') + '</blockquote>').join("") +
        (sections.length || evidence.length || turn.risks?.length ? '<details><summary>方案详情、证据与风险</summary>' +
          sections.map(section => '<h5>' + h(section.title) + '</h5><p>' + h(section.content) + '</p>').join("") +
          evidence.map(item => '<p>' + h(item) + '</p>').join("") +
          (turn.risks ?? []).map(risk => '<p>' + h(risk) + '</p>').join("") + '</details>' : '') + '</article>';
    }).join("");
  }
  const ordered = [...turns.values()].sort((a, b) => (Date.parse(a.at) || 0) - (Date.parse(b.at) || 0));
  const history = ordered.filter(turn => !topicIds.has(turn.role.topic_id));
  const rooms = [
    ...topics.map(topic => ({ ...topic, title: topic.question, status: topicProgress(run, topic, stage) })),
    ...unassigned.map(request => ({ id: request.id, title: request.question, status: "待你决定", human: [request] })),
    ...(history.length ? [{ id: "@history", title: "历史架构讨论", status: "回放", human: [] }] : []),
  ];
  const room = rooms.find(item => item.id === topicId) ?? rooms.find(item => item.human.length) ?? rooms[0];
  const roomTurns = room?.id === "@history" ? history : ordered.filter(turn => turn.role.topic_id === room?.id);
  const visible = Math.min(Math.max(step ?? roomTurns.length, 0), roomTurns.length);
  const shown = roomTurns.slice(0, visible);
  const active = (run.executions ?? []).filter(call => call.stage_id === "architecture" &&
    call.role?.topic_id === room?.id && call.status === "running");
  const seats = new Map((room?.roles ?? []).map(id => [id, agentName(id, roles.get(id))]));
  for (const { role } of roomTurns) seats.set(role.id, agentName(role.id, role.name));
  if (room?.roles?.length) seats.set("@coordinator", "协调 Agent");
  if (room?.roles?.length || room?.human.length) seats.set("@human", "你");
  const seatMarkup = [...seats].map(([id, name]) => {
    const thinking = step === undefined && active.some(call => call.role.id === id);
    const speaking = shown.at(-1)?.role.id === id;
    const state = id === "@human" ? (room.human.length ? "待你决定" : "人工参与") :
      id === "@coordinator" ? "主持" : thinking ? "思考中" : speaking ? "当前发言" :
      shown.some(turn => turn.role.id === id) ? "已发言" : "参会";
    return `<div class="rt-seat" data-active="${thinking || speaking}">
      <span class="rt-avatar" aria-hidden="true">${h(name.slice(0,1))}</span><strong>${h(name)}</strong><small>${state}</small></div>`;
  }).join("");
  const roomTurnIds = new Set(roomTurns.map(turn => turn.id));
  const linkedDecisions = decisions.filter(decision => roomTurnIds.has(decision.proposal_id));
  const shownDecisions = shown.length
    ? linkedDecisions.filter(decision => shown.some(turn => turn.id === decision.proposal_id))
    : [];
  const pendingCount = [...drafts.values()].filter(value => value.selected || value.free_text.trim()).length;
  const decisionForm = (room?.human ?? []).map(request => {
    const saved = drafts.get(request.id);
    return `<article class="decision-question arch-human-question" data-question="${h(request.id)}">
      <strong>${h(request.question)}</strong>
      ${request.recommendation ? '<p>' + h(request.recommendation) + '</p>' : ''}
      ${request.impact ? '<p class="muted">' + h(request.impact) + '</p>' : ''}
      <div class="${writable ? "decision-options" : "arch-options"}">${(request.options ?? []).map(option =>
        writable ? `<div class="arch-choice"><button type="button" data-answer-option="toggle" data-answer-label="${h(option.label)}" aria-pressed="${saved?.selected === option.label}" ${busy ? "disabled" : ""}>${h(option.label)}</button><span>${h(option.description)}</span></div>` :
          `<article><strong>${h(option.label)}</strong><p>${h(option.description)}</p></article>`).join("")}</div>
      ${writable ? `<textarea data-answer-free rows="2" maxlength="2000" aria-label="${h(request.question)}" placeholder="补充选择、约束或理由" ${busy ? "disabled" : ""}>${h(saved?.free_text ?? "")}</textarea>` : ''}
    </article>`;
  }).join("");
  const review = stage.review;
  const stateLabel = stage.confirmed ? "已人工确认" : stage.provisional ? "暂定 · 待确认" :
    review?.passed ? "待人工确认" : review ? "需复核" : turns.size ? "评议中" : "待开始";
  return `<div class="arch-workbench">
    <div class="arch-topbar-strip">
      <div class="arch-topbar-meta">
        <span>产品基线：<strong>${h(run.spec?.product ?? "待确认")}</strong></span>
        <span class="arch-meta-pill">${h(stateLabel)}${artifact ? " · Proposal v" + h(artifact.version) : ""}</span>
      </div>
      <div class="arch-topbar-links">
        ${design ? '<button type="button" data-jump-stage="detailed_design">查看详细设计 ↗</button>' : ''}
        ${stage.confirmed || run.plan_ref ? '<button type="button" data-jump-stage="planning">查看任务规划 ↗</button>' : ''}
      </div>
    </div>
    ${room ? `<div class="arch-roundtable">
      <nav class="arch-room-list" aria-label="架构议题"><h3>议题列表（${rooms.length}）</h3>
        ${rooms.map(item => `<button type="button" aria-pressed="${item === room}" title="${h(item.title)}" data-open-arch-topic="${h(item.id)}">
          <strong>${h(item.title)}</strong><small>${h(item.status)}</small></button>`).join("")}
      </nav>
      <div class="arch-main-pane">
        <section class="rt-conference arch-conference" aria-labelledby="arch-room-title">
          <header class="rt-heading"><h3 id="arch-room-title" tabindex="-1">${h(room.title)}</h3><span class="rt-state">${h(room.status)}</span></header>
          <div class="arch-participants-bar">
            <div class="rt-orbit"><div class="rt-disc"><strong>参与角色</strong><small>${roomTurns.length ? roomTurns.length + " 条发言" : "待记录"}</small></div>${seatMarkup}</div>
            ${roomTurns.length ? `<div class="arch-playback" role="group" aria-label="发言回放">
              <button type="button" data-arch-step="${Math.max(0, visible - 1)}" ${visible === 0 ? "disabled" : ""}>上一条</button>
              <span aria-live="polite">${visible} / ${roomTurns.length}</span>
              <button type="button" data-arch-step="${visible + 1}" ${visible === roomTurns.length ? "disabled" : ""}>下一条</button>
              <button type="button" data-arch-step="all" ${step === undefined ? "disabled" : ""}>全部</button>
            </div>` : ''}
          </div>
          ${decisionForm || (roomTurns.length ? "" : '<p class="muted">此议题暂无已保存的 Agent 发言。</p>')}
          ${writable && (decisionForm || pendingCount) ? `<div class="arch-answer-bar">
            <small data-arch-answer-count aria-live="polite">${pendingCount ? "已填写 " + pendingCount + " 项" : "可切换议题填写，统一提交"}</small>
            <button type="button" class="primary" data-submit-answers ${busy ? "disabled" : ""}>提交回答并重新审查</button></div>` : ''}
        </section>
        ${shownDecisions.length ? `<section class="arch-conclusion-box" aria-label="议题结论">
          <h4>议题结论</h4>
          <ul class="arch-decision-list">${shownDecisions.map(decision => '<li><span data-tone="' +
            (tone[decision.disposition] ?? "pending") + '">' + h(verdict[decision.disposition] ?? "已记录") + '</span> ' +
            pointer(decision.proposal_id, speakerName(decision.proposal_id)) +
            '<p>' + h(decision.reason) + '</p></li>').join("")}</ul>
        </section>` : ''}
        <aside class="rt-chat arch-replay" aria-label="本议题讨论记录">
          <h3>讨论记录</h3>
          <div class="arch-turn-log" tabindex="0">${renderRounds(shown) || '<p class="muted">' + (roomTurns.length ? '点「下一条」开始回放。' : '此议题没有可回放的发言。') + '</p>'}</div>
        </aside>
      </div>
    </div>` : '<p class="muted">协调 Agent 分派议题后，此处会显示圆桌及讨论记录。</p>'}
  </div>`;
}
