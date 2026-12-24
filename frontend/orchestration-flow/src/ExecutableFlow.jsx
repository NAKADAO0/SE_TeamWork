import { Collaboration } from "./Collaboration.jsx";
import { AgentNode, edgeTypes, useAgentEditor } from "./AgentGraph.jsx";
import { ports } from "./agentGraph.js";
import React, { useState, useEffect } from "react";
import { layoutKey, loadLayout, applyLayout, dragLayout } from "./canvasLayout.js";
import { ReactFlow, Background, Controls, MiniMap } from "@xyflow/react";
import { liveCanvas } from "./liveCanvas.js";
import { Blueprint, Lane, Join, Rail, Ports, statusName } from "./LiveCards.jsx";
import { labels, modes } from "./projectFlow";
import "./executable.css";
function Stage({ data: d, selected }) {
  return (
    <div className={"ex-node " + d.status + (selected ? " chosen" : "")}>
      <Ports d={d} />
      <div>
        <span>{d.caption}</span>
        <b>{statusName[d.status] || d.status}</b>
      </div>
      <strong>{d.title}</strong>
      {d.note && <small>{d.note}</small>}
    </div>
  );
}
const types = { stage: Stage, agent: AgentNode, blueprint: Blueprint, lane: Lane, join: Join };
const links = { ...edgeTypes, rail: Rail };
const send = (kind, extra = {}) => parent.postMessage({ kind, ...extra }, location.origin);
export function ExecutableFlow({ compiled: f, state: s = {}, level, plan, focusLane, runId }) {
  const [instance, setInstance] = useState(null);
  const [coop,setCoop]=useState(false);
  const [show, showPanel] = useState(false);
  const inspector = React.useRef(null);
  const defaultFolded = (flowObj) => {
    const ord = flowObj?.order || [];
    const tot = ord.reduce((acc, k) => acc + (flowObj?.lanes?.[k]?.tasks?.length || 0), 0);
    return ord.length >= 4 || tot >= 12 ? Object.fromEntries(ord.map((id) => [id, true])) : {};
  };
  const [layouts, setLayouts] = useState({});
  const [folded, setFolded] = useState(() => defaultFolded(f));
  const [reset, refit] = useState(0);
  const ids = f.order;
  const [pick, setPick] = useState(null),
    [sel, select] = useState(""),
    [message, msg] = useState("");
  const agent = useAgentEditor(f, save, s.trace || [], message);
  const lane = ids.includes(pick)
    ? pick
    : ids.includes(focusLane)
      ? focusLane
      : ids.find((k) => f.lanes[k].mode === "patch") || ids[0];
  const spec = f.lanes[lane];
  const key = layoutKey(runId, level, lane);
  const defaults = React.useMemo(() => loadLayout(key), [key]);
  const positions = layouts[key] || defaults;
  const [sizes, setSizes] = useState({});
  const { nodes, edges, intervals } = liveCanvas(f, s, level, lane, agent.graphs, plan, folded);
  for (const n of nodes) {
    // The controlled React Flow minimap reads measured sizes from user nodes.
    if (sizes[key]?.[n.id]) n.measured = sizes[key][n.id];
    n.data.toggle = () => setFolded((prev) => ({ ...prev, [n.id]: !prev[n.id] }));
    n.data.goToL2 = () => go("l2", lane);
    n.data.taskClick = (task) => {
      choose(n);
      requestAnimationFrame(() => {
        const row = Array.from(inspector.current?.querySelectorAll("details") || []).find((el) =>
          el
            .querySelector("summary")
            ?.textContent.trim()
            .startsWith(task + " ·"),
        );
        if (row) {
          row.open = true;
          row.scrollIntoView({ block: "nearest" });
        }
      });
    };
  }
  applyLayout(nodes, edges, positions);
  function remember(next, persist) {
    setLayouts((old) => ({ ...old, [key]: next }));
    if (persist) {
      try {
        localStorage.setItem(key, JSON.stringify(next));
      } catch {
        msg("本次布局仅在当前页面保留");
      }
    }
  }
  const get = (id) => nodes.find((n) => n.id === id);

  const locked = agent.dirty;
  const isLane = level === "l2",
    detail = level === "l3",
    editable = !f.locked;
  const steps = detail || isLane ? spec.steps : f.before_integration;
  const selected = nodes.find((n) => n.id === sel)?.data;
  const result = s.lanes?.[lane];
  const log = (s.trace || []).filter(
    (e) => e.digest === f.digest && (detail ? e.lane === lane : isLane ? e.lane === lane : !e.lane),
  );
  function save(config) {
    msg("校验中…");
    send("save-flow", { config, sequence: f.sequence });
  }
  function setSteps(list) {
    if (locked) return msg("请先保存 Agent 编排");
    save(
      detail || isLane
        ? { ...f.config, steps: { ...f.config.steps, [lane]: list } }
        : { ...f.config, before_integration: list },
    );
  }
  useEffect(() => {
    const on = (e) => {
      if (e.source === parent && e.origin === location.origin && e.data?.kind === "flow-note")
        msg(e.data.note);
    };
    window.addEventListener("message", on);
    return () => window.removeEventListener("message", on);
  }, []);
  useEffect(() => {
    showPanel(false);
    setCoop(false);
    agent.open("");
    setPick(focusLane);
    select("");
    msg("");
  }, [level, focusLane, runId]);
  useEffect(() => {
    setFolded(defaultFolded(f));
  }, [runId, f.digest]);
  const anchors = level === "l1" || !["contract", "reuse"].includes(spec.mode) ? [...ports(level, lane), ...(isLane ? ports("l3", lane) : [])] : [];
  useEffect(() => {
    if (isLane || detail) send("flow-selection", { lane });
  }, [isLane, detail, lane, runId]);
  const total = nodes.length;
  useEffect(() => {
    if (!instance) return;
    let timer = requestAnimationFrame(() => {
      timer = requestAnimationFrame(() => {
        const visible = agent.scope
          ? nodes.filter((n) => n.data.scope === agent.scope && n.data.n)
          : show && isLane
            ? nodes.filter((n) => n.id === lane)
            : [];
        instance.fitView({
          nodes: visible.length ? visible : undefined,
          padding: visible.length ? (isLane && !agent.scope ? 0.08 : 0.44) : 0.17,
          maxZoom: visible.length ? 1 : 1.12,
          duration: 180,
        });
      });
    });
    return () => cancelAnimationFrame(timer);
  }, [instance, show, total, agent.scope, level, lane, reset, folded]);
  function inspect(scope, id) {
    setCoop(false);
    const key = scope.slice(scope.indexOf(":") + 1);
    if (level === "l2") {setPick(key);if(folded[key]) setFolded(old=>({...old,[key]:false}));}
    showPanel(true);
    select("");
    agent.open(scope, id);
    msg("");
    if (inspector.current) inspector.current.scrollTop = 0;
  }
  function connect({ source, target, sourceHandle, targetHandle }) {
    if (!editable) return;
    const a = get(source),
      b = get(target);
    if (!a || !b) return;
    if (
      isLane &&
      sourceHandle === "right" &&
      targetHandle === "left" &&
      a.type === "lane" &&
      b.type === "lane"
    ) {
      if (locked) return msg("请先保存 Agent 编排");
      showPanel(true);
      setPick(target);
      agent.open("");
      return save({ ...f.config, edges: [...(f.config.edges || []), [source, target]] });
    }
    const scope = a.data.scope || (sourceHandle === "bottom" && a.data.startScope);
    const dest = b.data.scope || (["top", "left"].includes(targetHandle) && b.data.endScope);
    if (!scope || scope !== dest || (!a.data.scope && !b.data.n)) {
      showPanel(true);
      return msg("请连接同一执行阶段的 Agent 或该阶段出口");
    }
    inspect(scope, a.data.local);
    agent.update(scope, a.data.local || "$entry", {
      [sourceHandle === "yes" ? "yes" : "next"]: b.data.local || "end",
    });
  }
  const go = (level, id) => (locked ? msg("请先保存或放弃修改") : send("flow-level", { level, lane: id }));
  function choose(n, dbl = false) {
    setCoop(false);
    const { id, data } = n;
    if (n.type==="lane" && folded[id]) setFolded(old=>({...old,[id]:false}));
    if (data.n) return inspect(data.scope, data.local);
    if (n.type === "join" || n.type === "agent") return;
    if (locked) return msg("请先保存或放弃修改");
    showPanel(true);
    select(id);
    agent.open("");
    if (isLane) {
      setPick(id);
      if (dbl) go("l3", id);
    } else if (dbl && !detail && id === "module_sandbox_worker") go("l2", lane);
  }
  return (
    <main className="ex-shell route-editor live-flow">
      <header>
        <strong>{detail ? "工作包流程" : isLane ? "多泳道编排" : "执行蓝图"}</strong>
        {isLane && <select aria-label="定位工作包" value={show && !coop ? lane : ""} disabled={locked}
          onChange={e=>{if(e.target.value) choose(get(e.target.value)); else {setCoop(false);showPanel(false);agent.open("");}}}>
          <option value="">全部泳道</option>
          {ids.map(k=><option key={k} value={k}>{k} · {f.lanes[k].title}</option>)}
        </select>}
        {detail && (
          <select
            disabled={locked}
            aria-label="选择工作包"
            value={lane}
            onChange={(e) => {
              showPanel(false);
              agent.open("");
              setPick(e.target.value);
              select("");
            }}
          >
            {ids.map((k) => (
              <option key={k} value={k}>
                {k} · {f.lanes[k].title}
              </option>
            ))}
          </select>
        )}
        {!detail && (
          <small>
            并行上限 {f.parallelism}　实际峰值 {intervals.peak}　运行中 {intervals.active.size}
          </small>
        )}
        <span>
          {locked ? "未保存" : f.locked ? "编排只读 · 可拖动" : "可编辑"} · {f.digest.slice(0, 10)}
        </span>
        {isLane && (
          <button
            onClick={() => {
              const collapse = ids.some((id) => !folded[id]);
              setFolded(Object.fromEntries(ids.map((id) => [id, collapse])));
            }}
          >
            {ids.some((id) => !folded[id]) ? "全部折叠" : "全部展开"}
          </button>
        )}
        <button
          title="恢复本层默认布局，不改变执行路径"
          onClick={() => {
            remember({}, true);
            refit((i) => i + 1);
          }}
        >
          自动排布
        </button>
        <button aria-pressed={show && coop} onClick={()=>{
          setCoop(!show || !coop);
          showPanel(!show || !coop);
          if(inspector.current) inspector.current.scrollTop=0;
        }}>协作记录</button>
        <button
          disabled={locked && !coop}
          onClick={() => {
            if (!coop) agent.open("");
            setCoop(false);
            showPanel(coop || !show);
          }}
        >
          {show && !coop ? "全图" : "节点配置"}
        </button>
      </header>
      <div className={"ex-layout" + (show ? "" : " expanded")}>
        <section>
          <ReactFlow
            key={runId + level + (detail ? lane : "") + f.digest}
            nodes={nodes}
            edges={edges}
            nodeTypes={types}
            edgeTypes={links}
            onInit={setInstance}
            onNodesChange={(changes) => {
              const dimensions = changes.filter(c => c.type === "dimensions" && c.dimensions);
              if (dimensions.length) setSizes(prev => {
                const current = prev[key] || {};
                const diff = dimensions.filter(({id, dimensions: size}) =>
                  current[id]?.width !== size.width || current[id]?.height !== size.height);
                if (!diff.length) return prev;
                return {...prev, [key]: {...current, ...Object.fromEntries(diff.map(c => [c.id,c.dimensions]))}};
              });
              const moves = changes.filter((c) => c.type === "position" && c.position);
              if (moves.length)
                remember(
                  dragLayout(nodes, positions, moves),
                  moves.some((c) => !c.dragging),
                );
            }}
            onNodeDragStop={(_, node) => {
              const item = get(node.id);
              if (!item || item.draggable === false) return;
              remember(
                dragLayout(nodes, positions, [{ type: "position", id: node.id, position: node.position }]),
                true,
              );
            }}
            nodeDragThreshold={3}
            autoPanOnNodeDrag={false}
            fitView
            fitViewOptions={{ padding: 0.13, maxZoom: 1.18 }}
            minZoom={0.05}
            nodesDraggable
            nodesFocusable={true}
            nodesConnectable={editable}
            deleteKeyCode={null}
            onConnect={connect}
            onNodeClick={(_, n) => choose(n)}
            onNodeDoubleClick={(_, n) => choose(n, true)}
            zoomOnDoubleClick={false}
          >
            <Background color="#c6d5dc" gap={18} />
            <Controls showInteractive={false} />
            <MiniMap
              nodeColor={(n) =>
                ({ done: "#249485", running: "#3879c5", failed: "#cd663b", reuse: "#98a7b9" })[
                  n.data.status
                ] || "#aebcd0"
              }
              maskColor="rgba(224,232,241,.6)"
              nodeStrokeWidth={2}
              zoomable
              pannable
              style={{ width: 112, height: 74 }}
            />
          </ReactFlow>
        </section>
        <aside ref={inspector}>
          {coop ? <Collaboration data={s.collaboration} graphs={agent.graphs}/> : <>
          {anchors.length > 0 && (
            <div className="route-links">
              <div className="ex-label">AGENT · {level.toUpperCase()} 编排</div>
              {anchors.map(([scope, title]) => {
                const graph = agent.graphs[scope],
                  entries = (s.trace || []).filter(
                    (t) => t.digest === f.digest && t.scope === scope && t.status !== "running",
                  );
                return (
                  <button
                    key={scope}
                    onClick={() => {
                      inspect(scope);
                    }}
                  >
                    <strong>
                      {agent.scope === scope ? "● " : ""}
                      {title}
                    </strong>
                    <small>
                      {graph?.nodes.length
                        ? graph.nodes.length + " 个节点 · " + entries.length + " 次调用"
                        : f.locked
                          ? "无自定义节点"
                          : "＋ 添加 Agent / 条件分支"}
                    </small>
                    {graph && <span>{graph.nodes.map((n) => n.name).join(" · ")}</span>}
                  </button>
                );
              })}
            </div>
          )}
          {agent.panel}
          {!agent.scope && message && <p role="status">{message}</p>}
          {isLane && <p>同层表示无相互依赖。批次取自调度记录，峰值按工作包实际运行区间计算。</p>}
          <div className="ex-label">
            {isLane ? "L2 / 工作包" : detail ? "L3 / 执行明细" : "L1 / 运行策略"}
          </div>
          {isLane || detail ? (
            <>
              <h3>
                {lane} · {spec.title}
              </h3>
              <p>
                {modes[spec.mode]} · {spec.tasks.length} 项任务
              </p>
              {isLane && (
                <button className="jump" onClick={() => go("l3", lane)}>
                  单独查看工作包 →
                </button>
              )}
              {spec.tasks.map((id) => {
                const t = result?.tasks?.find((x) => x.id === id);
                return (
                  <details key={id}>
                    <summary>
                      {id} · {result?.reused ? "已复用" : statusName[t?.status] || "未执行"}
                    </summary>
                    <p>{plan.tasks.find((x) => x.id === id)?.title}</p>
                    <p>{plan.tasks.find(x=>x.id===id)?.description}</p>
                    <h4>验收要求</h4>
                    {plan.tasks.find(x=>x.id===id)?.acceptance?.map((a,i)=><p key={i}>{i+1}. {a}</p>)}
                    <p>
                      {(s.task_steps || [])
                        .filter((ev) => ev.lane === lane && ev.task === id)
                        .map(
                          (e) =>
                            ({ patch: "增量修改", generate: "生成", verify: "验证", contract: "基座" })[
                              e.step
                            ] || e.step,
                        )
                        .join(" → ")}
                    </p>
                    {t?.test_summary?.passed > 0 && (
                      <p>
                        通过 {t.test_summary.passed} 项测试 · 冒烟{" "}
                        {t.test_summary.smoke_scenarios?.length || 0} 项
                      </p>
                    )}
                    {!!t?.logs?.length && (
                      <pre>
                        {t.logs
                          .map((x) => x.text)
                          .join("\n")
                          .slice(-2000)}
                      </pre>
                    )}
                  </details>
                );
              })}
              {isLane && (
                <>
                  <h4>上游依赖</h4>
                  <p>{f.deps[lane].join(" · ") || "无上游工作包"}</p>
                  {editable && <p>拖动节点左右端点连线。紫色为新增依赖，计划依赖不可删除。</p>}
                  {(f.config.edges || []).map(([a, b], i) => (
                    <button
                      key={i}
                      disabled={!editable || locked}
                      onClick={() => save({ ...f.config, edges: f.config.edges.filter((_, j) => i !== j) })}
                    >
                      {a} → {b} {editable ? "×" : ""}
                    </button>
                  ))}
                </>
              )}
            </>
          ) : (
            <>
              <h3>
                并行上限 {f.parallelism} · 返工 {f.qa_budget} 次
              </h3>
              <button className="jump" onClick={() => go("l2", lane)}>
                查看 {ids.length} 个工作包 →
              </button>
            </>
          )}
          {(!(isLane || detail) || !["reuse", "contract"].includes(spec.mode)) && (
            <>
              <h4>{detail || isLane ? "提交前检查" : "集成前检查"}</h4>
              {steps.map((id, i) => (
                <div className="ex-check" key={id}>
                  {i + 1}. {labels[id]}{" "}
                  {editable && <button onClick={() => setSteps(steps.filter((v) => v !== id))}>移除</button>}
                </div>
              ))}
              {!steps.length && <p>使用默认门禁</p>}
              {editable &&
                f.choices
                  .filter((c) => !steps.includes(c))
                  .map((id) => (
                    <button key={id} onClick={() => setSteps([...steps, id])}>
                      ＋ {labels[id]}
                    </button>
                  ))}
            </>
          )}

          {selected && (
            <>
              <h4>
                {selected.title} · {statusName[selected.status]}
              </h4>
              <pre>{selected.note || selected.caption}</pre>
            </>
          )}
          <h4>执行记录 · {log.length}</h4>
          {!log.length && (
            <p>{spec.mode === "reuse" && detail ? "从基线读取，无执行调用" : "暂无执行记录"}</p>
          )}
          {(s.failures || [])
            .filter((q) => level === "l1" || q.lane === lane)
            .map((q) => (
              <details key={q.id}>
                <summary>
                  {q.id} · {q.lane} · {q.resolved ? "已核销" : "待处理"}
                </summary>
                <p>{q.key}</p>
                <p>
                  {q.automatic ? "自动重试" : "人工处理"} {q.verified_seq ? "· 复测 #" + q.verified_seq : ""}
                </p>
                <pre>{q.evidence}</pre>
              </details>
            ))}
          {log
            .slice()
            .reverse()
            .map((e) => (
              <details key={e.seq + e.node}>
                <summary>
                  #{e.seq} {e.name || labels[e.node.replace("check.", "")] || e.node} · {statusName[e.status]}
                </summary>
                <pre>{e.note || e.node}</pre>
              </details>
            ))}
          {(s.qa || []).map((q) => (
            <details key={q.id}>
              <summary>
                {q.id} · {q.status === "verified" ? "已核销" : "待核销"}
              </summary>
              <p>{q.key}</p>
              <pre>{q.evidence}</pre>
              <p>{q.verified_at || q.summary}</p>
            </details>
          ))}
          </>}
        </aside>
      </div>
    </main>
  );
}
