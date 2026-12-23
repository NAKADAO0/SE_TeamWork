import test from "node:test";
import assert from "node:assert/strict";
import { gate, thread } from "../frontend/src/chat/timeline.js";
import { intent } from "../frontend/src/chat/workflow.js";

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
