import test from "node:test";
import assert from "node:assert/strict";
import { projectFlow } from "../orchestration-flow/src/projectFlow.js";
const flow = {
  lanes: {
    A: { mode: "reuse", tasks: ["a"], steps: [] },
    B: { mode: "patch", tasks: ["b"], steps: ["tests"] },
  },
  deps: { A: [], B: ["A"] },
  original: { A: [], B: [] },
  order: ["A", "B"],
  before_integration: ["diff"],
  digest: "foo",
};
test("executable graph distinguishes reused work, custom dependencies and checks", () => {
  const state = {
    lanes: { A: { reused: true, status: "merged" } },
    trace: [{ digest: "foo", node: "check.tests", lane: "B", status: "failed" }],
  };
  const view = (level) => projectFlow(flow, state, level, "B");
  assert.equal(view("l2").nodes.find((n) => n.id === "A").data.status, "reuse");
  assert.ok(view("l2").edges.some((e) => e.source === "A" && e.target === "B"));
  assert.equal(view("l3").nodes.find((n) => n.id === "check.tests").data.status, "failed");
  assert.equal(view("l3").nodes.find((n) => n.id === "commit").data.status, "pending");
  assert.equal(view("l1").nodes.find((n) => n.id === "check.diff").data.status, "pending");
});

test("a worker retry invalidates stale check results until replay", () => {
  const trace = [
    { node: "check.tests", status: "done" },
    { node: "commit", status: "done" },
    { node: "module_sandbox_worker", status: "running" },
  ].map((e) => ({ ...e, lane: "B", digest: "foo" }));
  const g = projectFlow(flow, { trace }, "l3", "B");
  assert.equal(g.nodes.find((n) => n.id === "commit").data.status, "pending");
  assert.equal(g.nodes.find((n) => n.id === "check.tests").data.status, "pending");
});

test("failures in inserted checks follow the correct rework path", () => {
  const state = {
    trace: [
      { digest: "foo", node: "check.diff", status: "done", lane: null },
      { digest: "foo", node: "integration", status: "running", lane: null },
    ],
  };
  const top = projectFlow(flow, state, "l1", "B");
  assert.equal(top.nodes.find((n) => n.id === "check.diff").data.status, "pending");
  assert.ok(top.edges.some((e) => e.source === "check.diff" && e.target === "human"));
  const worker = projectFlow(flow, {}, "l3", "B");
  assert.ok(worker.edges.some((e) => e.source === "check.tests" && e.target === "reflection_node"));
});
