import { projectFlow, labels } from "./projectFlow.js";
import { routeView } from "./agentGraph.js";

// A dispatch wave is not proof of concurrency. Count only overlapping worker spans.
export function workerIntervals(trace) {
  const active = new Set(),
    batches = new Map();
  let wave = 0,
    peak = 0;
  for (const e of trace) {
    if (e.node === "dispatch" && e.status === "running") wave++;
    if (e.node !== "module_sandbox_worker" || !e.lane) continue;
    if (e.status === "running") {
      active.add(e.lane);
      peak = Math.max(peak, active.size);
      if (!batches.has(e.lane)) batches.set(e.lane, new Set());
      if (wave) batches.get(e.lane).add(wave);
    } else active.delete(e.lane);
  }
  return { peak, batches, active };
}

export function liveCanvas(f, s, level, lane, graphs, plan, folded = {}) {
  const view = projectFlow(f, s, level, lane);
  const { nodes, edges } = view;
  const trace = (s.trace || []).filter((e) => e.digest === f.digest);
  const intervals = workerIntervals(trace);
  const byId = (id) => nodes.find((n) => n.id === id);

  function measure(scope) {
    const graph = graphs[scope];
    if (!graph?.nodes.length) return null;
    const events = trace.filter((e) => e.scope === scope);
    const g = routeView(graph, events);
    const body = g.nodes.filter((n) => n.data.n || n.id === "block");
    const left = Math.min(0, ...body.map((n) => n.position.x));
    const right = Math.max(0, ...body.map((n) => n.position.x));
    const top = Math.min(...body.map((n) => n.position.y - 58), level==="l2" ? 140 : 0);
    const bottom = Math.max(...body.map((n) => n.position.y));
    return { ...g, body, left, top, w: right - left + 455, h: bottom - top + 152 };
  }

  // Replace the control edge, never leave a direct bypass around a configured graph.
  function embed(scope, g, x, y, from, to, owner = from) {
    if (!g) return;
    const offset = { x: x + 90 - g.left, y: y + 28 - g.top };

    byId(from).data.startScope = scope;
    byId(to).data.endScope = scope;
    const key = (id) => "@agent/" + scope + "/" + id;
    for (const n of g.body) {
      nodes.push({
        ...n,
        id: key(n.id),
        draggable: !!n.data.n,
        data: { ...n.data, scope, owner: level === "l2" ? owner : undefined, offset, local: n.id },
        position: { x: offset.x + n.position.x, y: offset.y + n.position.y },
      });
    }
    for (const edge of g.edges) {
      const entry = edge.source === "$entry",
        exit = edge.target === "end";
      edges.push({
        ...edge,
        id: key(edge.id),
        source: entry ? from : key(edge.source),
        target: exit ? to : key(edge.target),
        sourceHandle: entry ? "bottom" : edge.sourceHandle,
        targetHandle: exit ? "top" : edge.targetHandle,
        data: { ...edge.data, left: edge.data.left + offset.x, scope },
      });
    }
    const i = edges.findIndex((e) => e.source === from && e.target === to);
    if (i >= 0) edges.splice(i, 1);
  }

  if (level === "l2") {
    const cols = new Map(),
      groups = [];
    const taskLane = new Map();
    for (const k of f.order) {
      for (const tid of f.lanes[k]?.tasks || []) taskLane.set(tid, k);
    }
    const taskDepCounts = new Map();
    for (const t of plan?.tasks || []) {
      const dstLane = taskLane.get(t.id);
      if (!dstLane) continue;
      for (const dep of [...(t.depends_on || []), ...(t.dependencies || [])]) {
        const depId = typeof dep === "string" ? dep : dep?.task_id || dep?.id;
        const srcLane = depId ? taskLane.get(depId) : undefined;
        if (srcLane && srcLane !== dstLane) {
          const key = `${srcLane}->${dstLane}`;
          taskDepCounts.set(key, (taskDepCounts.get(key) || 0) + 1);
        }
      }
    }
    for (const [i, k] of f.order.entries()) {
      const col = Math.max(0, ...f.deps[k].map((d) => cols.get(d) + 1));
      cols.set(k, col);
      const n = byId(k),
        spec = f.lanes[k],
        result = s.lanes?.[k];
      const g = !folded[k] && measure("l2:" + k);
      const generate = !folded[k] && measure("l3:" + k);
      const review = !folded[k] && measure("review:" + k);
      const history = trace.filter((e) => e.lane === k);
      const tasks = spec.tasks.map((id) => {
        const task=plan?.tasks?.find(t=>t.id===id) || {};
        const step=s.task_steps?.findLast(e=>e.lane===k && e.task===id);
        const change=task.description?.split("本次变更：").slice(1).at(-1);
        const scope=change?.split(/[。；\n]/).filter(line=>line.trim().startsWith(k+" ") || line.trim().startsWith(k+"，"));
        const points=spec.mode==="patch" && change ? (scope.length?scope:[change]) :
          (task.acceptance?.length ? task.acceptance.slice(0,3) : [task.description || task.title || id]);
        const files=step?.files || [...(task.target_files||[]),...(task.test_files||[])];
        return {points, files, step:step?.step, height:76+points.length*38,
        id,
        kind: plan?.tasks?.find((t) => t.id === id)?.kind,
        title: plan?.tasks?.find((t) => t.id === id)?.title || id,
        status: result?.reused ? "reuse" : result?.tasks?.find((t) => t.id === id)?.status || "pending",
      };});
      const repairs = (s.qa || []).filter(q => q.lane === k);
      const repairing = history.findLast(e => e.node === "qa_patch")?.status === "running";
      n.data.repairs = repairs;
      n.data.repairing = repairing;
      const retryCount = history.filter((e) => e.node === "reflection_node" && e.status === "running").length;
      const retryLimit = result?.tasks?.[0]?.retry?.max ?? s.options?.max_retries;
      const writable = retryCount > 0 || (["work", "patch"].includes(spec.mode) && retryLimit !== 0);
      const latest = history.findLast((e) => e.node === "module_sandbox_worker");
      if (latest?.status === "running" && result?.status === "merged") {
        for (const task of tasks) task.status = "pending";
      }
      const pipeline = !["reuse","contract"].includes(spec.mode);
      const workHeight=tasks.reduce((h,t)=>h+t.height,0);
      const preHeight=g?.h||0, genHeight=generate?.h||0, reviewHeight=review?.h||0;
      const width=Math.max(425,g?.w||0,generate?.w||0,review?.w||0);
      const height=folded[k]?182:172+workHeight+preHeight+genHeight+reviewHeight+
        (pipeline?112+spec.steps.length*27:0)+(writable?74:0)+repairs.length*31;
      const stage = (id,title) => ({id,title,status:history.findLast(e=>e.node===id)?.status || "pending"});
      Object.assign(n.data,{pipeline,genHeight,reviewHeight,workHeight,
        before:[stage("context_node","读取上下文"),stage("generator_node",spec.mode==="verify"?"准备验证":"生成实现")],
        after:[stage("gate_node","工作包门禁"),...spec.steps.map(id=>stage("check."+id,labels[id]||id)),
          stage("commit","提交"),stage("merged","合并")]});
      n.type = "lane";
      n.data.focus = k === lane;
      n.style = { width, height };
      const upstreamDeps = [...(f.deps[k] || [])];
      const downstreamDeps = f.order.filter((o) => (f.deps[o] || []).includes(k));
      Object.assign(n.data, {
        collapsed: !!folded[k],
        index: i,
        mode: spec.mode,
        tasks,
        steps: spec.steps,
        retryCount,
        retryLimit,
        writable,
        waves: [...(intervals.batches.get(k) || [])],
        graphHeight: g?.h || 0,
        active: intervals.active.has(k),
        upstreamDeps,
        downstreamDeps,
      });
      (groups[col] ??= []).push({ k, n, g, generate, review, width, height });
    }
    const totals = groups.map((group) => group.reduce((a, b) => a + b.height + 32, 0));
    const maxHeight = Math.max(...totals);
    const colTops = [];
    let x = 0;
    groups.forEach((group, col) => {
      const width = Math.max(...group.map((r) => r.width));
      let y = (maxHeight - totals[col]) / 2;
      colTops[col] = y;
      for (const item of group) {
        const { k, n, g, height } = item;
        n.position = { x: x + (width - item.width) / 2, y };
        n.data.depth = col;
        n.data.columnRight = x + width;
        n.data.columnLeft = x;
        if (g) {
          const end = "@gate/" + k;
          nodes.push({
            id: end,
            type: "join",
            position: { x: n.position.x + item.width / 2 - 3, y: y + 99 + g.h },
            draggable: false,
            data: { lane: k, owner: k },
          });
          embed("l2:" + k, g, n.position.x, y + 92, k, end);
        }
        const top=y+119+(g?.h||0);
        for (const [kind,graph,start] of [["l3",item.generate,top+30],
          ["review",item.review,top+60+n.data.genHeight+n.data.workHeight]]) {
          if (!graph) continue;
          const scope=kind+":"+k, src="@start/"+scope, dst="@end/"+scope;
          for (const [id,yy] of [[src,start],[dst,start+graph.h]]) {
            nodes.push({id,type:"join",draggable:false,position:{x:n.position.x+item.width/2-3,y:yy},
              data:{lane:k,owner:k,out:id===src}});
          }
          embed(scope,graph,n.position.x,start,src,dst,k);
        }
        y += height + 32;
      }
      x += width + 156;
    });
    const l2Edges = edges.filter((e) => !e.data?.scope);
    l2Edges.forEach((e, edgeIdx) => {
      const src = byId(e.source),
        dst = byId(e.target);
      const custom = !f.original[e.target].includes(e.source);
      const met = ["done", "reuse"].includes(src.data.status);
      const active = Boolean(lane && (e.source === lane || e.target === lane));
      const color = custom ? "#7c3aed" : met ? "#0d9488" : active ? "#2563eb" : "#334155";
      const taskDepsCount = taskDepCounts.get(`${e.source}->${e.target}`) || 0;
      e.label = taskDepsCount ? `依赖 ${taskDepsCount} 项` : custom ? "自定义依赖" : "前置依赖";
      e.labelStyle = {
        fontSize: 11,
        fontWeight: active ? 600 : 500,
        fill: active ? "#0f172a" : "#334155",
      };
      e.labelBgStyle = { fill: "#ffffff", fillOpacity: 0.92 };
      e.labelBgPadding = [4, 2];
      e.labelBgBorderRadius = 4;
      e.data = { dependency: true, custom, met, active, taskDepsCount };
      e.style = {
        stroke: color,
        strokeWidth: active ? 3.4 : custom ? 2.8 : 2.5,
        strokeDasharray: met ? undefined : "8 5",
        opacity: active || !lane ? 0.98 : 0.88,
      };
      e.zIndex = active ? 10 : 2;
      e.markerEnd = { type: "arrowclosed", width: 20, height: 20, color };
      e.animated = met && dst.data.active;
      e.type = "rail";
      e.data.exit = src.data.columnRight + 26 + (src.data.index % 4) * 9;
      e.data.enter = dst.data.columnLeft - 32 - (dst.data.index % 4) * 9;
      if (dst.data.depth - src.data.depth > 1) {
        const spanTops = colTops
          .slice(src.data.depth, dst.data.depth + 1)
          .filter((v) => typeof v === "number");
        const minSpanTop = spanTops.length ? Math.min(...spanTops) : Math.min(src.position.y, dst.position.y);
        e.data.rail = minSpanTop - 28 - (edgeIdx % 6) * 16;
      }
    });
  } else {
    const l1 = level === "l1";
    const pairs = l1
      ? [
          ["l1:plan", "contract", "dispatch"],
          [
            "l1:integration",
            "dispatch",
            f.before_integration.length ? "check." + f.before_integration[0] : "integration",
          ],
        ]
      : [
          ["l3:" + lane, "context_node", "generator_node"],
          ["review:" + lane, "generator_node", "gate_node"],
        ];
    const gap = l1 ? 262 : 148;
    const slots = pairs.map(([scope, src, dst]) => ({ scope, src, dst, g: measure(scope) }));
    const width = Math.max(304, ...slots.map((a) => a.g?.w || 0));
    const main = nodes.filter((n) => n.position.x === 0);
    let y = 0;
    for (const n of main) {
      const w = l1 ? 270 : 210;
      n.position = { x: (width - w) / 2, y };
      if (l1) {
        n.type = "blueprint";
        n.style = { width: w };
      }

      const slot = slots.find((a) => a.src === n.id);
      if (slot?.g) embed(slot.scope, slot.g, (width - slot.g.w) / 2, y + gap - 50, n.id, slot.dst);
      y += gap + (slot?.g?.h || 0);
    }
    for (const n of nodes.filter((n) => n.type === "stage" && !main.includes(n))) {
      if (l1) {
        n.type = "blueprint";
        n.style = { width: 270 };
        const row = byId("dispatch").position.y,
          bottom = byId("integration").position.y;
        const coords = {
          module_sandbox_worker: [width + 90, row],
          merge: [width + 440, row],
          human: [width + 440, bottom],
          qa_rework: [width + 90, bottom],
        };
        const [x, yy] = coords[n.id];
        n.position = { x, y: yy };
        if (n.id === "module_sandbox_worker") n.data.summary = f.order.map((k) => [k, f.lanes[k].mode]);
      } else n.position = { x: width + 110, y: byId("generator_node").position.y };
    }
    if (l1) {
      // The contract and its optional agents form the first column of the blueprint.
      const base = byId("contract");
      if (!slots[0].g) {
        base.position.x -= 345;
        for (const n of nodes) if (n !== base) n.position.y -= gap;
      } else {
        const shift = byId("dispatch").position.y - 160 - slots[0].g.h / 2;
        for (const n of nodes)
          if (n !== base && n.data.scope !== "l1:plan") {
            n.position.x += width;
            n.position.y -= shift;
          }
        for (const e of edges) {
          if (e.data?.scope === "l1:integration") e.data.left += width;
          if (e.data?.scope === "l1:plan" && e.target === "dispatch") {
            e.targetHandle = "left";
            if (e.type === "bypass") e.type = "smoothstep";
          }
        }
      }
    }
    // Integration is re-entered from the start, including its Agent and configured checks.
    const retry = edges.find((e) => e.source === "qa_rework" && e.target === "integration");
    if (retry) {
      const first = edges.find((e) => e.source === "dispatch" && e.target !== "module_sandbox_worker");
      if (first) retry.target = first.target;
    }
    for (const e of edges.filter((e) => !e.data?.scope)) {
      const a = byId(e.source),
        b = byId(e.target);
      if (a.position.x === b.position.x) {
        e.sourceHandle = "bottom";
        e.targetHandle = "top";
      } else if (a.position.x > b.position.x) {
        e.sourceHandle = "leftOut";
        e.targetHandle = "rightIn";
      } else {
        e.sourceHandle = "right";
        e.targetHandle = "left";
      }
      if (e.source === "reflection_node" || e.target === "reflection_node") {
        const attempts = trace.filter(
          (t) => t.lane === lane && t.node === "reflection_node" && t.status === "running",
        );
        if (e.source === "reflection_node" && attempts.length) {
          e.label = "返工 " + attempts.length + " 次";
          e.style.strokeDasharray = undefined;
        }
      }
      if (e.target === "human" && e.source.startsWith("check.")) {
        e.type = "rail";
        e.data = { rail: b.position.y - 24 };
        e.sourceHandle = "right";
        e.targetHandle = "top";
      }
      if ((e.source === "merge" && e.target === "dispatch") || e === retry) {
        e.type = "rail";
        e.data = { rail: b.position.y - 42 };
        e.sourceHandle = "outTop";
        e.targetHandle = b.type === "agent" ? "in" : "top";
      }
      if (
        (e.target === "human" && e.source === "integration") ||
        (e.source === "human" && e.target === "dispatch")
      ) {
        e.type = "rail";
        e.data = {
          rail: e.source === "human" ? byId("dispatch").position.y - 76 : b.position.y + 153,
          side: e.source === "human",
        };
        e.sourceHandle = e.source === "human" ? "right" : "bottom";
        e.targetHandle = e.source === "human" ? "rightIn" : "inBottom";
      }
    }
  }
  return { ...view, intervals };
}
