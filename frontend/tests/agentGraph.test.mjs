import test from "node:test";
import assert from "node:assert/strict";
import { routeView, removeAgent, insertAgent } from "../orchestration-flow/src/agentGraph.js";
test("deleting an agent repairs incoming branches and entry without changing original", () => {
  const source = {
    entry: "one",
    nodes: [
      { id: "one", next: "two", when: "first", yes: "one" },
      { id: "two", next: "end" },
    ],
  };
  const next = removeAgent(source, "one");
  assert.equal(next.entry, "two");
  assert.equal(source.nodes.length, 2);
  assert.equal(insertAgent(next, "two", "three").nodes[0].next, "three");
  assert.equal(removeAgent(next, "two").entry, "end");
});
test("only actual transitions and calls highlight branches", () => {
  const source = {
    entry: "one",
    nodes: [
      { id: "one", name: "Agent", next: "two", when: "first", yes: "one", limit: 1 },
      { id: "two", next: "end" },
    ],
  };
  const view = routeView(source, [
    { id: "one", node: "agent.one", branch: true, target: "one", status: "done" },
  ]);
  assert.equal(view.nodes.find((n) => n.id === "two").data.status, "pending");
  assert.equal(view.edges.find((e) => e.source === "one" && e.target === "one").data.count, 1);
  assert.equal(view.edges.find((e) => e.source === "one" && e.target === "two").data.count, 0);
});

test("dragged positions persist and the fallback skips the QA card", () => {
  const position = { x: -120, y: 142 };
  const graph = { entry: "a", nodes: [
    { id: "a", position, next: "end", when: "first", yes: "qa", limit: 1 },
    { id: "qa", next: "end", when: "always" },
  ] };
  const { nodes, edges } = routeView(graph, []);
  assert.deepEqual(nodes.find(n => n.id === "a").position, position);
  assert.equal(edges.find(e => e.id === "a:next").type, "bypass");
  assert.equal(edges.find(e => e.id === "a:yes").target, "qa");
});
