export const labels = {
  contract: "工程基座",
  dispatch: "依赖调度",
  module_sandbox_worker: "工作包执行",
  merge: "合并工作包",
  integration: "集成测试与冒烟",
  qa_rework: "逐项 QA 返工",
  human: "人工介入",
  context_node: "读取任务上下文",
  generator_node: "生成代码",
  gate_node: "执行门禁",
  reflection_node: "诊断并重试",
  commit: "提交工作包",
  merged: "合入主线",
  diff: "差异格式检查",
  tests: "项目测试",
  smoke: "HTTP 冒烟",
};
export const modes = {
  reuse: "基线复用",
  patch: "增量修改",
  verify: "只读回归",
  work: "开发与验证",
  contract: "工程基座",
};
export function projectFlow(flow, state = {}, level = "l1", lane) {
  const nodes = [],
    edges = [],
    trace = (state?.trace || []).filter((e) => e.digest === flow.digest);
  const history = (node, key) => trace.filter((e) => e.node === node && (e.lane || undefined) === key);
  const last = (node, key) => {
    const current = history(node, key).at(-1);
    if (!current) return;
    const reset = trace.findLast(
      (e) =>
        (e.lane || undefined) === key &&
        e.status === "running" &&
        (key ? e.node === "module_sandbox_worker" || e.node === "context_node" : e.node === "integration"),
    );
    if (
      reset &&
      (node.startsWith("check.") || ["commit", "merged", "gate_node"].includes(node)) &&
      trace.indexOf(current) < trace.indexOf(reset)
    )
      return;
    return current;
  };
  const add = (id, x, y, title, caption, status, note) => {
    nodes.push({
      id,
      type: "stage",
      position: { x: x * 262, y: y * 117 },
      data: { title, caption, status: status || "pending", note, id },
    });
  };
  const connect = (source, target, label = "", style = "normal") => {
    const color = style === "extra" ? "#8866bf" : style === "loop" ? "#be8344" : "#7d9b9b";
    const vertical =
      level !== "l2" &&
      nodes.find((n) => n.id === source).position.x === nodes.find((n) => n.id === target).position.x;
    edges.push({
      sourceHandle: vertical ? "bottom" : "right",
      targetHandle: vertical ? "top" : "left",
      id: source + ">" + target,
      source,
      target,
      label,
      type: "smoothstep",
      style: { stroke: color, strokeWidth: 1.7, strokeDasharray: style === "loop" ? "5 4" : undefined },
      markerEnd: { type: "arrowclosed", color },
      labelStyle: { fontSize: 11, fill: "#385060" },
      animated: nodes.find((n) => n.id === target)?.data.status === "running",
    });
  };
  if (level === "l2") {
    const cols = {},
      rows = {};
    for (const id of flow.order) {
      const spec = flow.lanes[id],
        result = state?.lanes?.[id],
        deps = flow.deps[id];
      const x = (cols[id] = Math.max(0, ...deps.map((d) => cols[d] + 1))),
        y = rows[x] || 0;
      rows[x] = y + 1;
      let status = result?.status;
      const recent = last("module_sandbox_worker", id);
      if (recent?.status === "running" || recent?.status === "failed") status = recent.status;
      else if (status === "merged") status = result.reused ? "reuse" : "done";
      else if (status === "awaiting_approval") status = "failed";
      const count = (result?.tasks || []).filter((t) => t.status === "done" && !t.reused).length;
      add(
        id,
        x,
        y,
        spec.title || id,
        id +
          " · " +
          modes[spec.mode] +
          (spec.mode === "reuse" ? "" : " · " + count + "/" + spec.tasks.length),
        status,
      );
      for (const d of deps) connect(d, id, "", flow.original[id].includes(d) ? "normal" : "extra");
    }
    for (const n of nodes) n.position.y += (Math.max(...Object.values(rows)) - rows[cols[n.id]]) * 58;
  } else {
    const key = level === "l3" ? lane : undefined;
    const spec = flow.lanes[lane];
    const draw = (id, x, y, title, caption, status) => {
      const event = last(id, key);
      add(
        id,
        x,
        y,
        title || labels[id] || labels[id.split(".")[1]],
        caption || id,
        status || event?.status,
        event?.note,
      );
    };
    if (level === "l1") {
      draw("contract", 0, 0);
      draw("dispatch", 0, 1, "依赖调度", "并行上限 " + flow.parallelism);
      const workers = trace.filter((e) => e.node === "module_sandbox_worker");
      draw(
        "module_sandbox_worker",
        1,
        1,
        "工作包执行",
        "打开 L2 · " + flow.order.length + " 个包",
        flow.order.some((k) => last("module_sandbox_worker", k)?.status === "running")
          ? "running"
          : workers.at(-1)?.status,
      );
      draw("merge", 1, 2);
      connect("contract", "dispatch");
      connect("dispatch", "module_sandbox_worker", "就绪");
      connect("module_sandbox_worker", "merge");
      connect("merge", "dispatch", "下一批", "loop");
      let prev = "dispatch",
        y = 2;
      for (const c of flow.before_integration) {
        draw("check." + c, 0, y++);
        connect(prev, "check." + c);
        prev = "check." + c;
      }
      draw("integration", 0, y);
      connect(prev, "integration", "已合并");
      draw(
        "human",
        2,
        2,
        "人工介入",
        "阻断时暂停",
        state?.status === "awaiting_approval" ? "failed" : undefined,
      );
      connect("merge", "human", "失败", "loop");
      connect("human", "dispatch", "恢复", "loop");
      if (flow.qa_budget) {
        draw("qa_rework", 1, y + 1, "逐项 QA 返工", "最多 " + flow.qa_budget + " 次");
        connect("integration", "qa_rework", "可修复", "loop");
        connect("qa_rework", "integration", "复测", "loop");
        connect("qa_rework", "human", "阻断", "loop");
      }
      connect("integration", "human", "需处理", "loop");
      for (const step of flow.before_integration) connect("check." + step, "human", "失败", "loop");
    } else if (["reuse", "contract"].includes(spec.mode)) {
      add(
        "contract",
        0,
        0,
        modes[spec.mode],
        lane,
        state?.lanes?.[lane]?.reused ? "reuse" : last("contract")?.status,
        state?.blackboard?.base_commit,
      );
    } else {
      draw("context_node", 0, 0);
      draw(
        "generator_node",
        0,
        1,
        spec.mode === "verify" ? "加载回归范围" : spec.mode === "patch" ? "应用局部补丁" : "生成或装载任务",
      );
      draw("gate_node", 0, 2, "工作包门禁", "任务检查 · 文件 / 测试");
      const worker = last("module_sandbox_worker", lane);
      if (worker?.status === "running") {
        const active = trace.slice(trace.indexOf(worker));
        for (const n of nodes)
          if (!active.some((e) => e.node === n.id && e.lane === lane)) n.data.status = "pending";
      }
      connect("context_node", "generator_node");
      connect("generator_node", "gate_node");
      let prev = "gate_node",
        y = 3;
      for (const name of spec.steps) {
        const id = "check." + name;
        draw(id, 0, y++);
        connect(prev, id);
        prev = id;
      }
      draw("commit", 0, y++);
      connect(prev, "commit", "通过");
      draw("merged", 0, y);
      connect("commit", "merged");
      const issues = (state.qa || []).filter(q => q.lane === lane);
      if (issues.length) {
        const patch = last("qa_patch", lane);
        const count = history("qa_patch", lane).filter(e => e.status === "running").length;
        draw("qa_patch", 0, ++y, "集成后返工", count + " 轮 · " + issues.map(q => q.id).join(" / "), patch?.status);
        connect("merged", "qa_patch", "验收失败", "loop");
        for (const q of issues) {
          draw(q.id, 0, ++y, q.key.split(":").slice(1).join(":"), q.id + " · " + (q.checks?.length || 0) + " 次检查",
               q.status === "verified" ? "done" : q.status === "retesting" ? "running" : "failed");
          connect(q===issues[0]?"qa_patch":issues[issues.indexOf(q)-1].id,q.id,"独立复测");
        }
      }
      if ((spec.mode !== "verify" && state?.options?.max_retries !== 0) || last("reflection_node", lane)) {
        draw("reflection_node", 1, 1);
        connect("gate_node", "reflection_node", "可重试", "loop");
        for (const step of spec.steps) connect("check." + step, "reflection_node", "失败", "loop");
        connect("reflection_node", "context_node", "重试", "loop");
      }
    }
  }
  return { nodes, edges };
}
