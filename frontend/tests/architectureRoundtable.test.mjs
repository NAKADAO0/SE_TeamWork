import assert from "node:assert/strict";
import test from "node:test";
import { architectureMarkup, architectureTaskBoard } from "../src/studio/architecture.js";

const turn = (id, topic_id, name, summary, replies = []) => ({
  id, role: { id: name, name, topic_id }, summary, replies,
});
const run = {
  stage: "architecture",
  stages: { architecture: {
    architecture_topics: [
      { id: "A", question: "审核边界", roles: ["主审", "复审"], depends_on: [] },
      { id: "B", question: "库存同步", roles: ["库存"], depends_on: [] },
    ],
    discussion: [
      turn("a:d0:1", "A", "主审", "按仓库隔离"),
      turn("a:d1:2", "A", "复审", "补审批规则", [{ proposal_id: "a:d0:1", reason: "需要例外准入" }]),
      turn("b:d0:1", "B", "库存", "异步扣减"),
      turn("old", undefined, "旧记录", "之前的整体评议"),
    ],
    questions: ["是否预留分级"],
    draft: { decision_requests: [{ id: "Q1", question: "是否预留分级", options: [{ label: "预留", description: "先建配置" }] }] },
  } },
};

test("the selected room replays its own speakers and turns", () => {
  const first = architectureMarkup(run, { topicId: "A", step: 1 });
  assert.match(first, /class="rt-orbit"/);
  assert.match(first, /按仓库隔离/);
  assert.doesNotMatch(first, /补审批规则|异步扣减|之前的整体评议/);
  const full = architectureMarkup(run, { topicId: "A" });
  assert.match(full, /补审批规则/);
  assert.match(full, /data-architecture-turn=/);
  assert.doesNotMatch(full, /异步扣减/);
});

test("a saved standalone question remains actionable without invented turns", () => {
  const active = architectureMarkup(run, { topicId: "Q1", writable: true });
  assert.match(active, /先建配置/);
  assert.match(active, /data-question="Q1"/);
  assert.match(active, /data-submit-answers/);
  assert.doesNotMatch(active, /按仓库隔离|之前的整体评议/);
  assert.doesNotMatch(architectureMarkup(run, { topicId: "Q1" }), /data-submit-answers/);
});

test("historical job titles display as Agent names in the board, seats and records", () => {
  const fixture = structuredClone(run);
  const stage = fixture.stages.architecture;
  stage.roles = [
    { id: "data-architect", name: "数据架构师" },
    { id: "regulatory-compliance", name: "监管合规专员" },
  ];
  stage.architecture_topics[0].roles = stage.roles.map(role => role.id);
  stage.discussion[0].role = { ...stage.roles[0], topic_id: "A" };
  stage.discussion[1].role = { ...stage.roles[1], topic_id: "A" };
  for (const markup of [architectureTaskBoard(fixture), architectureMarkup(fixture, { topicId: "A" })]) {
    assert.match(markup, /数据 Agent/);
    assert.match(markup, /监管合规 Agent/);
    assert.doesNotMatch(markup, /数据架构师|监管合规专员/);
  }
});
