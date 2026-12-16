import test from "node:test";
import assert from "node:assert/strict";
import * as chat from "../src/chat/workflow.js";
import { graph, renderFile } from "../src/chat/artifacts.js";
import { thread, gate } from "../src/chat/timeline.js";
import { routeBar, deltaPlan, configuration } from "../src/chat/versions.js";

test("L2 shows actual worktree results and the current task per lane", () => {
  const flow = chat.liveFlow({
    status: "running",
    task_steps: [
      { lane: "A", task: "T1" },
      { lane: "B", task: "T2" },
      { lane: "B", task: "T3" },
    ],
    lanes: { A: { id: "A", status: "merged", tasks: [{ id: "T1" }] } },
  });
  assert.deepEqual(flow.execution.batches, [["T3"]]);
  assert.deepEqual(Object.keys(flow.results), ["T1"]);
  const run = {
    status: "awaiting_confirmation",
    stage: "requirements",
    stages: { requirements: { draft: {} } },
  };
  assert.match(gate({ run }), /人工审核通过/);
});

test("Architecture has three navigable steps and a commit-bound checkpoint", () => {
  const run = {
    status: "complete",
    stage: "confirmation",
    stages: {},
    iteration: { delta: { tasks: ["b"], regression: ["c"], reused: ["W0"] } },
  };
  const execution = { status: "complete", report: { passed: true, commit_sha: "new" } };
  const plan = {
    tasks: [
      { id: "a" },
      { id: "b", depends_on: [{ task_id: "a" }] },
      { id: "c", depends_on: [{ task_id: "b" }] },
    ],
    workstreams: [
      { id: "W0", task_ids: ["a"] },
      { id: "W1", task_ids: ["b", "c"] },
    ],
  };
  const data = { run, plan, execution };
  assert.equal(chat.stageOf(run, execution), "checkpoint");
  assert.match(gate(data), /签署检查点/);
  run.architecture_checkpoint = { commit_sha: "old" };
  assert.equal(chat.stageOf(run, execution), "checkpoint");
  run.architecture_checkpoint.commit_sha = "new";
  assert.equal(chat.stageOf(run, execution), "delivery");
  assert.equal(routeBar(data).match(/data-step=/g).length, 3);
  assert.deepEqual(
    chat.layers(deltaPlan(data).tasks).map((layer) => layer[0].id),
    ["b", "c"],
  );
  assert.match(configuration(data, "l2"), /W1/);
  assert.match(configuration(data, "l1"), /parallelism/);
});

test("A confirmed plan is not a completed execution or a release", () => {
  const run = { status: "complete", stage: "confirmation", stages: {} };
  assert.equal(chat.stageOf(run), "execution");
  assert.equal(chat.stageOf(run, { status: "awaiting_approval" }), "execution");
  assert.equal(chat.stageOf(run, { status: "complete", report: { passed: true } }), "delivery");
  assert.equal(
    chat.approvable(
      { status: "awaiting_human", mode: "live", commit_sha: "a" },
      { commit_sha: "b", passed: true },
    ),
    false,
  );
  assert.equal(
    chat.approvable(
      { status: "awaiting_human", mode: "live", commit_sha: "a" },
      { commit_sha: "a", passed: true },
    ),
    true,
  );
});

test("Only current stage results appear, no superseded artifacts or premature completion", () => {
  const run = {
    input_brief: { summary: "收集" },
    stages: { requirements: { draft: { summary: "新稿" } } },
    artifacts: [{ stage_id: "product", superseded: true }],
    plan_ref: { plan_id: "P" },
  };
  const ids = chat.outputs(run, { tasks: [{ id: "T" }] }).map((x) => x.id);
  assert.deepEqual(ids, ["input", "requirements_spec", "tasks"]);
  run.status = "complete";
  run.stages.architecture = { draft: {} };
  run.iteration = {};
  const docs = chat.outputs(run, { tasks: [{ id: "T" }] }, { lanes: { WP1: {} }, report: {} });
  assert.deepEqual(
    docs.filter((d) => chat.phaseOf(d.stage) === 1).map((d) => d.id),
    ["tasks", "l1", "l2"],
  );
  assert.equal(docs.find((d) => d.id === "tests").stage, "delivery");
});

test("Dependency graph respects parallelism, fan-in and missing references", () => {
  const tasks = [{ id: "C", depends_on: [{ task_id: "A" }, { task_id: "B" }] }, { id: "B" }, { id: "A" }];
  assert.deepEqual(
    chat.layers(tasks).map((row) => row.map((t) => t.id)),
    [["B", "A"], ["C"]],
  );
  assert.throws(() => chat.layers([{ id: "A", depends_on: ["B"] }]), /缺少/);
  assert.throws(() => chat.layers([{ id: "A", depends_on: ["A"] }]), /循环/);
});

test("Supplement during draft blocks confirmation and is routed for revision", () => {
  const run = {
    stage: "product",
    status: "awaiting_confirmation",
    stages: { product: { draft: { roundtable_message_ids: ["1"] } } },
    roundtable_messages: [
      { stage: "product", id: "1" },
      { stage: "product", id: "2", text: "调整留白" },
    ],
  };
  assert.equal(chat.pendingNotes(run), "调整留白");
  assert.equal(chat.intent(run), "replan");
  assert.equal(chat.intent({ ...run, status: "running" }), "message");
  assert.equal(chat.intent({ ...run, status: "needs_input" }), "answer");
});

test("Detailed design can be corrected before the architecture roundtable starts", () => {
  const run = {
    status: "ready",
    stage: "architecture",
    coordinated: true,
    detailed_design: { title: "设计" },
    stages: {},
  };
  assert.equal(chat.intent(run), "revise_design");
  assert.equal(chat.intent({ ...run, status: "running" }), null);
  assert.equal(chat.intent({ ...run, imported_design: { name: "file" } }), null);
});

test("Wide fan-out starts in compact mode and selection reveals the exact task", () => {
  const plan = {
    tasks: [
      { id: "A", title: "基座" },
      ...Array.from({ length: 10 }, (_, i) => ({
        id: "T" + i,
        title: "窗口 " + i,
        depends_on: ["A"],
        description: "对话框 <img src=x> " + i,
      })),
    ],
  };
  const html = graph(plan, "T7");
  assert.match(html, /aria-pressed="true"/);
  assert.match(html, /对话框 &lt;img src=x&gt; 7/);
  assert.match(html, /显示名称/);
  assert.doesNotMatch(html, /交付文件/);
});

test("Visible release follows the current server approval, stale review cannot open a decision", () => {
  const run = { stage: "confirmation", status: "complete", stages: {}, executions: [], source: "<script>" };
  run.architecture_checkpoint = { commit_sha: "sha" };
  const execution = { status: "complete", report: { passed: true, commit_sha: "sha", exe: {} } };
  const review = { current: { mode: "live", status: "awaiting_human", commit_sha: "sha" }, stale: true };
  const state = { run, execution, review, release: { candidate: {} }, docs: [], path: "/studio/runs/A" };
  assert.doesNotMatch(gate(state), /data-do="decide"/);
  assert.doesNotMatch(thread(state), /published|<script>/);
  state.release.approval = { reviewer: "user" };
  assert.match(thread(state), /release\/published/);
  assert.doesNotMatch(renderFile({ id: "input", stage: "input" }, state, run.source), /<script>/);
});

test("QA sections may contain several checks, so never label a section count as the check count", () => {
  const run = {
    stage: "product",
    status: "awaiting_confirmation",
    executions: [],
    source: "预约",
    stages: { product: { draft: { ui_acceptance: [{ title: "首屏", content: "1. 可滚动\n2. 可提交" }] } } },
  };
  const html = thread({ run, docs: [] });
  assert.match(html, /可滚动/);
  assert.doesNotMatch(html, /1 条验收标准/);
});
