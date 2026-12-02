import test from "node:test";
import assert from "node:assert/strict";
import { resultMarkup } from "../frontend/src/studio/roundtable.js";
import { questionMarkup } from "../frontend/src/studio/content.js";

test("requirements confirmation preview uses versioned review findings with empty proposal questions", () => {
  const requirements = [
    { id: "LOCKER-7", goal: "归还钥匙后处理柜位", acceptance: "归还后更新记录" },
    { id: "LOCKER-9", goal: "查询空柜", acceptance: "显示当前空柜数量" },
  ];
  const issue = {
    id: "review:RETURN", owner: "decision", requirement_ids: ["LOCKER-7", "LOCKER-9"],
    question: "何时释放柜位？", impact: "影响空柜数量的更新时间",
    options: [{ label: "立即释放", description: "立即更新库存" }],
    evidence: [{ version: 1, id: "RETURN", text: "独立评审发现释放时点未定义" }],
  };
  const artifact = {
    version: 1, spec: { product: "实验室储物柜", scope: { included: ["储物柜归还"] }, requirements },
    requirements_handoff: { requirements, open_issues: [issue], implemented: [] },
  };
  const info = { draft: { spec: artifact.spec, questions: [] }, questions: [] };
  const page = resultMarkup({ id: "locker-test" }, "requirements", info, artifact);
  for (const expected of ["需要负责人决定", issue.question, issue.impact,
    "立即更新库存", requirements[1].acceptance, "version=1"]) {
    assert.ok(page.includes(expected), expected);
  }
  assert.doesNotMatch(page, /<summary>查看本期范围/);
  assert.ok(page.indexOf("本期要做") < page.indexOf("逐项查看功能与验收条件"));
  assert.ok(page.indexOf("逐项查看功能与验收条件") < page.indexOf("需要负责人决定"));
  const answerForm = questionMarkup(info, artifact.requirements_handoff);
  assert.match(answerForm, /data-question="review:RETURN"/);
  for (const markup of [page, answerForm]) {
    assert.doesNotMatch(markup, /LOCKER-7、LOCKER-9|查看原始依据|独立评审发现释放时点未定义/);
  }

  const updated = {
    ...artifact, version: 2, requirements_handoff: {
      requirements, open_issues: [],
      implemented: [{ issue, review: "复查证实已采用", changes: [
        { requirement_id: "LOCKER-7", before: "归还后更新记录", after: "归还后空柜数量加一" },
      ] }],
    },
  };
  const revisedPage = resultMarkup({ id: "locker-test", artifacts: [{...artifact, stage_id: "requirements", superseded: true}] }, "requirements", info, updated);
  assert.match(revisedPage, /查看历史提案（1）/);
  assert.match(revisedPage, /requirements\?version=1"/);
  assert.match(revisedPage, /已落实/);
  assert.match(revisedPage, /归还后更新记录 → 归还后空柜数量加一/);
  assert.doesNotMatch(revisedPage, /需要负责人决定/);
});
