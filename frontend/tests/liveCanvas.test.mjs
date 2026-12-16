import test from "node:test";
import assert from "node:assert/strict";
import { liveCanvas } from "../orchestration-flow/src/liveCanvas.js";
const f = {
  order: ["A", "B", "C"],
  deps: { A: [], B: [], C: ["A", "B"] },
  original: { A: [], B: [], C: ["A"] },
  lanes: Object.fromEntries(
    ["A", "B", "C"].map((k) => [k, { mode: "work", title: k, tasks: [k], steps: [] }]),
  ),
  digest: "live",
  parallelism: 2,
  qa_budget: 1,
  before_integration: ["tests"],
};
const route = {
  entry: "one",
  nodes: [
    { id: "one", name: "Context", when: "always", next: "two" },
    { id: "two", name: "QA", when: "repeat", limit: 1, yes: "one", next: "end" },
  ],
};
const event = (lane, status, node = "module_sandbox_worker") => ({ digest: "live", node, lane, status });
const draw = (level, state = {}, graphs = {}) => liveCanvas(f, state, level, "A", graphs);
test("parallel peak counts overlapping calls only, preserving custom dependencies and real waves", () => {
  const trace = [
    event(null, "running", "dispatch"),
    event("A", "running"),
    event("B", "running"),
    event("A", "done"),
    event("B", "done"),
    event(null, "running", "dispatch"),
    event("C", "running"),
    { ...event("C", "done"), digest: "stale" },
  ];
  const g = draw("l2", { trace });
  assert.equal(g.intervals.peak, 2);
  assert.deepEqual([...g.intervals.active], ["C"]);
  assert.deepEqual(g.nodes.find((n) => n.id === "C").data.waves, [2]);
  assert.equal(g.edges.find((e) => e.source === "B" && e.target === "C").data.custom, true);
  assert.equal(draw("l2", { trace: [trace[1], trace[3], trace[2], trace[4]] }).intervals.peak, 1);
});
test("inline routes replace direct edges and isolate identical agent ids across lanes", () => {
  for (const [level, scope, from, to] of [
    ["l1", "l1:plan", "contract", "dispatch"],
    ["l1", "l1:integration", "dispatch", "check.tests"],
    ["l3", "l3:A", "context_node", "generator_node"],
    ["l3", "review:A", "generator_node", "gate_node"],
  ]) {
    const g = draw(level, {}, { [scope]: route });
    assert.ok(!g.edges.some((e) => e.source === from && e.target === to));
    assert.ok(g.edges.some((e) => e.source === from && e.target === "@agent/" + scope + "/one"));
    assert.ok(g.edges.some((e) => e.source === "@agent/" + scope + "/two" && e.target === to));
    assert.ok(g.edges.every((e) => [e.source, e.target].every((id) => g.nodes.some((n) => n.id === id))));
    if (scope === "l1:integration")
      assert.equal(
        g.edges.find((e) => e.source === "qa_rework" && e.label === "复测").target,
        "@agent/l1:integration/one",
      );
  }
  const g = draw(
    "l2",
    {
      trace: [{ ...event("B", "done", "agent.two"), scope: "l2:B", id: "two", branch: true, target: "one" }],
    },
    { "l2:A": route, "l2:B": route },
  );
  assert.equal(new Set(g.nodes.map((n) => n.id)).size, g.nodes.length);
  assert.deepEqual(
    g.edges.filter((e) => e.type === "loop").map((e) => e.data.count),
    [0, 1],
  );
  assert.equal(g.edges.filter((e) => e.data.dependency).length, 2);
});
test("only actual reflection starts count, zero budget removes planned retry", () => {
  const trace = [event("A", "running", "reflection_node"), event("A", "done", "reflection_node")];
  const g = draw("l2", { trace, options: { max_retries: 0 } });
  assert.equal(g.nodes[0].data.retryCount, 1);
  assert.equal(g.nodes[1].data.writable, false);
  assert.equal(
    draw("l3", { options: { max_retries: 0 } }).nodes.some((n) => n.id === "reflection_node"),
    false,
  );
});
test("L2 places generation and review Agents in their owner with real task evidence", () => {
  const view = liveCanvas(f,{task_steps:[{lane:"A",task:"A",step:"generate",files:["ui.html"]}]},
    "l2","A",{"l3:A":route,"review:A":route},{tasks:[{id:"A",title:"分页",acceptance:["切换到下一页"]}]});
  const lane=view.nodes.find(n=>n.id==="A");
  assert.deepEqual(lane.data.tasks[0].points,["切换到下一页"]);
  assert.deepEqual(lane.data.tasks[0].files,["ui.html"]);
  for(const scope of ["l3:A","review:A"]) {
    const agent=view.nodes.find(n=>n.id==="@agent/"+scope+"/one");
    assert.equal(agent.data.owner,"A");
    assert.ok(agent.position.y>lane.position.y && agent.position.y<lane.position.y+lane.style.height);
    assert.ok(view.edges.some(e=>e.source==="@start/"+scope && e.target===agent.id));
  }
});
