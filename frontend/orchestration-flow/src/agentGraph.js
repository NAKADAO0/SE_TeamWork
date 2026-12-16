export const conditions = {
  always: "无条件",
  pass: "结论通过",
  revise: "要求修改",
  iteration: "当前为增量版本",
  retry: "工作包重试中",
  first: "首次到达",
  repeat: "按次数重复",
};
export const ports = (level, lane) =>
  level === "l1"
    ? [
        ["l1:plan", "基座 → 调度"],
        ["l1:integration", "工作包合并后 → 集成检查"],
      ]
    : level === "l2"
      ? [["l2:" + lane, lane + " · 进入工作包前"]]
      : [
          ["l3:" + lane, "上下文 → 生成"],
          ["review:" + lane, "生成 → 门禁"],
        ];
export function insertAgent(graph, after, id) {
  const source = graph.nodes.find((n) => n.id === after);
  const node = {
    id,
    name: "自定义 Agent " + (graph.nodes.length + 1),
    prompt: "",
    next: source?.next || graph.entry,
    when: "always",
    limit: 1,
  };
  return {
    entry: source ? graph.entry : id,
    nodes: [...graph.nodes.map((n) => (n === source ? { ...n, next: id } : n)), node],
  };
}
export function removeAgent(graph, id) {
  const node = graph.nodes.find((n) => n.id === id);
  const redirect = (target) => (target === id ? (node.next === id ? "end" : node.next) : target);
  const nodes = graph.nodes
    .filter((n) => n.id !== id)
    .map((n) => ({ ...n, next: redirect(n.next), yes: redirect(n.yes) }));
  const start = redirect(graph.entry);
  return { entry: nodes.some((n) => n.id === start) ? start : nodes[0]?.id || "end", nodes };
}
export function routeView(g, events) {
  const nodes = [],
    edges = [];
  const seen = new Set(),
    queue = [g.entry];
  while (queue.length) {
    const k = queue.shift(),
      node = g.nodes.find((n) => n.id === k);
    if (node && !seen.has(k)) {
      seen.add(k);
      queue.push(node.next, node.yes);
    }
  }
  const ids = ["$entry", ...seen, ...g.nodes.map((n) => n.id).filter((k) => !seen.has(k)), "end"];
  if (g.nodes.some((n) => n.next === "block" || n.yes === "block")) ids.push("block");
  function connect(from, target, branch, label) {
    const count = events.filter((e) => e.id === from && e.target === target && !!e.branch === branch).length;
    const active = from === "$entry" ? events.length > 0 : count > 0;
    const color = active ? "#15766f" : branch ? "#9264c0" : "#8293a4";
    const back = ids.indexOf(from) >= ids.indexOf(target);
    // Route bypasses outside intermediate cards so their labels remain readable.
    const bypass = !branch && ids.indexOf(target) > ids.indexOf(from) + 1 && target !== "block";
    edges.push({
      id: from + (branch ? ":yes" : ":next"),
      source: from,
      target,
      sourceHandle: branch ? "yes" : "next",
      targetHandle: back || bypass ? "back" : "in",
      type: back ? "loop" : bypass ? "bypass" : "smoothstep",
      label: label + (count ? " · " + count + " 次" : ""),
      style: {
        stroke: color,
        strokeWidth: active ? 2.6 : 1.6,
        strokeDasharray: branch && !active ? "5 3" : undefined,
      },
      labelStyle: { fontSize: 11, fill: color },
      markerEnd: { type: "arrowclosed", color },
      data: { count, branch, left: Math.min(0, ...g.nodes.map(n => n.position?.x ?? 0)) - 30 },
    });
  }
  ids.forEach((id, i) => {
    const n = g.nodes.find((n) => n.id === id);
    const calls = events.filter((e) => e.node === "agent." + id);
    const finish = events.some((e) => e.target === id);
    nodes.push({
      id,
      type: "agent",
      draggable: n ? undefined : false,
      position: n?.position || { x: id === "block" ? 295 : 0, y: (id === "block" ? i - 1 : i) * 143 },
      data: {
        id,
        n,
        title: n?.name || { $entry: "入口", end: "继续主流程", block: "阻断流程" }[id],
        status: n
          ? calls.at(-1)?.status || "pending"
          : finish
            ? id === "block"
              ? "failed"
              : "done"
            : id === "$entry" && events.length
              ? "done"
              : "pending",
        count: calls.filter((e) => e.status !== "running").length,
      },
    });
    if (n) {
      connect(id, n.next, false, n.when === "always" ? "" : "否则 / 达上限");
      if (n.yes && n.when !== "always") connect(id, n.yes, true, conditions[n.when] + " ≤ " + n.limit);
    }
  });
  connect("$entry", g.entry, false, "");
  return { nodes, edges };
}
