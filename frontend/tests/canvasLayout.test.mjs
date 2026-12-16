import test from "node:test";
import assert from "node:assert/strict";
import { applyLayout, dragLayout, layoutKey } from "../orchestration-flow/src/canvasLayout.js";
import { liveCanvas } from "../orchestration-flow/src/liveCanvas.js";

const graph = { entry: "a", nodes: [{ id: "a", name: "QA", prompt: "check", when: "always", next: "end" }] };
const f = {
  order: ["W", "B"],
  lanes: { W: { tasks: ["a"], mode: "work", steps: [] }, B: { tasks: ["b"], mode: "work", steps: [] } },
  deps: { W: [], B: ["W"] },
  original: { W: [], B: ["W"] },
  before_integration: [],
  locked: true,
  digest: "locked",
  routes: { "l2:W": graph },
};
const draw = (level, positions = {}) => {
  const view = liveCanvas(f, {}, level, "W", f.routes);
  applyLayout(view.nodes, view.edges, positions);
  return { ...view, get: (id) => view.nodes.find((n) => n.id === id) };
};
const move = (g, positions, id, dx, dy) => {
  const { x, y } = g.get(id).position;
  return dragLayout(g.nodes, positions, [{ id, type: "position", position: { x: x + dx, y: y + dy } }]);
};
test("read-only lane and its endpoints move together, independent Agent offset survives replay", () => {
  const before = structuredClone(f);
  const g = draw("l2");
  const id = "@agent/l2:W/a";
  const local = move(g, {}, id, 13, -5);
  const offsets = move(draw("l2", local), local, "W", 51, 62);
  const after = draw("l2", JSON.parse(JSON.stringify(offsets)));
  for (const k of ["W", "@gate/W", id, "B"]) {
    const { x, y } = g.get(k).position;
    assert.deepEqual(after.get(k).position, {
      x: x + (k === "B" ? 0 : k === id ? 64 : 51),
      y: y + (k === "B" ? 0 : k === id ? 57 : 62),
    });
  }
  assert.deepEqual(
    after.edges.map((e) => [e.source, e.target]),
    g.edges.map((e) => [e.source, e.target]),
  );
  assert.deepEqual(f, before);
  assert.equal(after.get("@gate/W").draggable, false);
});
test("fixed stages move without editing the execution plan; reset restores default", () => {
  for (const [level, id] of [
    ["l1", "contract"],
    ["l3", "reflection_node"],
  ]) {
    const g = draw(level),
      positions = move(g, {}, id, 25, 10);
    assert.equal(draw(level, positions).get(id).position.x, g.get(id).position.x + 25);
    assert.deepEqual(draw(level, {}).get(id).position, g.get(id).position);
  }
  assert.notEqual(layoutKey("a", "l3", "W"), layoutKey("a", "l3", "B"));
  assert.equal(layoutKey("a", "l2", "W"), layoutKey("a", "l2", "B"));
  assert.notEqual(layoutKey("a", "l2", "W"), layoutKey("b", "l2", "W"));
});
