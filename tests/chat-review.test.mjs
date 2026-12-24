import test from "node:test";
import assert from "node:assert/strict";
import { gate, thread } from "../frontend/src/chat/timeline.js";
import { intent, answerPayload } from "../frontend/src/chat/workflow.js";

function review(status, extra = []) {
  const issues = [{ severity: "blocking", requires_user: false, message: "缺少提交接口契约" }, ...extra];
  const architecture = { questions: [], review: { issues } };
  return { docs: [], run: { status, stage: "architecture", stages: { architecture }, executions: [], source: "绘图" } };
}

for (const status of ["needs_input", "needs_resolution"]) {
  test(status + " 技术缺陷可以直接重审", () => {
    const data = review(status);
    assert.equal(intent(data.run), "replan");
    assert.match(gate(data), /data-do="repair"/);
    assert.doesNotMatch(gate(data), /回答问题/);
    assert.match(thread(data), /团队待修复.*缺少提交接口契约/);
  });
}

test("业务决策和技术修订分开展示", () => {
  const data = review("needs_input", [{ requires_user: true, question: "支持离线吗？", options: [{ label: "支持", description: "本地保存" }] }]);
  assert.equal(intent(data.run), "answer");
  assert.match(gate(data), /回答问题/);
  assert.match(thread(data), /data-answer="支持离线吗？ 支持".*团队待修复/s);
  assert.doesNotMatch(gate(data), /data-do="repair"/);
});

test("协调后的问题只出现一次，原始意见保留在审查记录", () => {
  const data = review("needs_input", [{ requires_user: true, question: "旧问法", message: "内部字段" }]);
  Object.assign(data.run.stages.architecture, {
    questions: ["平台选哪个？"],
    coordinator_questions: [{ question: "平台选哪个？", options: [{ label: "Web" }] }],
  });
  const html = thread(data);
  assert.equal(html.match(/<b>平台选哪个？<\/b>/g).length, 1);
  assert.doesNotMatch(html, /旧问法|内部字段/);
  assert.match(html, /其余由团队决定/);
});

test("协调问题支持逐题点选、采纳推荐和自由补充", () => {
  const data = review("needs_input");
  data.run.stages.architecture.coordinator_questions = ["平台", "支付"].map((question, i) =>
    ({ id: "Q" + (i + 1), question, options: [{ label: "模拟" }, { label: "其他" }] }));
  const html = thread(data);
  assert.match(html, /data-do="acceptRecommendations"/);
  assert.match(html, /data-q-index="1"/);
  const picks = new Map([["1", "支付 模拟"]]);
  assert.deepEqual(answerPayload(data.run, "支付 模拟", picks).answers, [{ question_id: "Q2", selected: "模拟" }]);
  assert.deepEqual(answerPayload(data.run, "支付 模拟，其他交给团队", picks), { note: "支付 模拟，其他交给团队" });
});
