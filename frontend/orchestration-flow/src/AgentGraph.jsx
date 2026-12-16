import { ContractEditor } from "./Collaboration.jsx";
import React, { useEffect, useState } from "react";
import { Handle, Position, BaseEdge, useUpdateNodeInternals } from "@xyflow/react";
import { conditions, insertAgent, removeAgent } from "./agentGraph.js";
export function AgentNode({ id, data: d, selected }) {
  const refreshHandles = useUpdateNodeInternals();
  useEffect(() => refreshHandles(id), [refreshHandles, id, d.n?.when]);
  const n = d.n;
  return (
    <div className={"ex-node route-node " + d.status + (selected ? " chosen" : "")}>
      {d.id !== "$entry" && (
        <>
          <Handle type="target" position={Position.Top} id="in" />
          <Handle type="target" position={Position.Left} id="back" />
        </>
      )}
      <div>
        <span>{n ? n.contract?.peer ? "AGENT · 协商" : n.contract ? "AGENT · 契约" : "AGENT" : "流程端点"}</span>
        <b>
          {d.status === "running"
            ? "执行中"
            : d.status === "failed"
              ? "已阻断"
              : d.status === "done"
                ? n
                  ? "已调用 " + d.count + " 次"
                  : "已到达"
                : "未执行"}
        </b>
      </div>
      <strong>{d.title}</strong>
      {n && (
        <small>
          {conditions[n.when]}
          {n.when !== "always" ? " · 上限 " + n.limit + " 次" : ""}
        </small>
      )}
      {(n || d.id === "$entry") && <Handle type="source" id="next" position={Position.Bottom} />}
      {n && n.when !== "always" && (
        <Handle type="source" id="yes" position={Position.Right} style={{ background: "#8856be" }} />
      )}
    </div>
  );
}
function Loop({ sourceX: x, sourceY: y, targetX: u, targetY: v, markerEnd, style, label }) {
  const line = Math.max(x, u + 225) + 48;
  const path = "M" + x + "," + y + " H" + line + " V" + (v - 68) + " H" + (u - 52) + " V" + v + " H" + u;
  return (
    <BaseEdge
      path={path}
      markerEnd={markerEnd}
      style={style}
      label={label}
      labelStyle={{ fontSize: 11, fill: style.stroke }}
      labelX={line - 10}
      labelY={v - 68}
    />
  );
}
function Bypass({ sourceX: x, sourceY: y, targetX: u, targetY: v, data, ...props }) {
  const left = data.left;
  return (
    <BaseEdge
      path={`M${x},${y} V${y + 22} H${left} V${v} H${u}`}
      markerEnd={props.markerEnd}
      style={props.style}
      label={props.label}
      labelStyle={props.labelStyle}
      labelX={left + 45}
      labelY={(y + 22 + v) / 2}
    />
  );
}
export const edgeTypes = { loop: Loop, bypass: Bypass };
function tell(dirty) {
  parent.postMessage({ kind: "agent-dirty", dirty }, location.origin);
}
export function useAgentEditor(flow, save, trace, message) {
  const [scope, setScope] = useState("");
  const [draft, setRoutes] = useState(null);
  const [pick, select] = useState("");
  const [hint, explain] = useState("");
  const graphs = draft || flow.routes || {};
  const initial = flow.routes?.[scope] || { entry: "end", nodes: [] };
  const graph = graphs[scope] || { entry: "end", nodes: [] };
  const setDraft = (value) => setRoutes(value ? { ...graphs, [scope]: value } : null);
  function open(key, id) {
    setScope(key);
    select(id || graphs[key]?.entry || "");
    explain("");
  }
  const selected = graph.nodes.find((n) => n.id === pick),
    editable = !flow.locked;
  const events = trace.filter((e) => e.scope === scope && e.digest === flow.digest);
  useEffect(() => {
    tell(!!draft);
    return () => tell(false);
  }, [!!draft]);
  useEffect(() => {
    setDraft(null);
    explain("");
  }, [flow.sequence, flow.locked]);
  const edit = (patch, id = pick) =>
    setDraft({ ...graph, nodes: graph.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) });
  function add() {
    const id = "a" + crypto.randomUUID().slice(0, 8);
    const next = insertAgent(graph, pick, id);
    // New agents get a free slot even when nearby nodes already have saved coordinates.
    const occupied = graph.nodes.map((n, i) => n.position?.y ?? (i + 1) * 143);
    next.nodes.at(-1).position = { x: 0, y: Math.max(0, ...occupied) + 143 };
    setDraft(next);
    select(id);
  }
  function update(key, id, patch) {
    if (!editable || !graphs[key]) return;
    open(key, id);
    const g = graphs[key];
    setRoutes({
      ...graphs,
      [key]:
        id === "$entry"
          ? { ...g, entry: patch.next }
          : { ...g, nodes: g.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) },
    });
  }
  function commit() {
    const routes = {};
    for (const [key, g] of Object.entries(graphs)) {
      const invalid = g.nodes.find((n) => !n.name.trim() || !n.prompt.trim());
      if (invalid) {
        open(key, invalid.id);
        return explain("请填写每个 Agent 的名称和职责");
      }
      if (g.nodes.length) routes[key] = g;
    }
    explain("");
    save({ ...flow.config, routes });
  }
  function destinations(value, onChange, entry = false) {
    return (
      <select value={value} onChange={(e) => onChange(e.target.value)} disabled={!editable}>
        {graph.nodes.map((n) => (
          <option key={n.id} value={n.id}>
            {n.name}
          </option>
        ))}
        {!entry && (
          <>
            <option value="end">继续主流程</option>
            <option value="block">阻断流程</option>
          </>
        )}
      </select>
    );
  }
  const panel = scope && (
    <>
      {editable && (
        <>
          <button className="jump" onClick={add} disabled={graph.nodes.length >= 16}>
            ＋ 插入 Agent
          </button>
          <p>
            拖动 Agent
            调整位置，点击节点后插入。拖动下方端点重连默认路径，紫色端点连接条件路径。循环必须有出口。
          </p>
          {draft && (
            <div className="agent-save">
              <button onClick={commit} className="jump">
                保存编排
              </button>
              <button
                onClick={() => {
                  setDraft(null);
                  select(initial.entry);
                  explain("");
                }}
              >
                放弃修改
              </button>
            </div>
          )}
          <p role="status">{hint || message}</p>
        </>
      )}
      {graph.nodes.length > 0 && (
        <label>入口 Agent{destinations(graph.entry, (id) => setDraft({ ...graph, entry: id }), true)}</label>
      )}
      {selected && (
        <>
          <h4>节点设置</h4>
          <label>
            名称
            <input
              maxLength={60}
              readOnly={!editable}
              value={selected.name}
              onChange={(e) => edit({ name: e.target.value })}
            />
          </label>
          <label>
            职责与指令
            <textarea
              rows={4}
              maxLength={1600}
              readOnly={!editable}
              value={selected.prompt}
              onChange={(e) => edit({ prompt: e.target.value })}
            />
          </label>
          <ContractEditor key={scope+pick} node={selected} scope={scope} graphs={graphs} editable={editable} edit={edit} />
          <label>
            路由条件
            <select
              value={selected.when}
              disabled={!editable}
              onChange={(e) =>
                edit({
                  when: e.target.value,
                  yes: e.target.value === "always" ? null : selected.yes || selected.id,
                })
              }
            >
              {Object.entries(conditions).map(([key, title]) => (
                <option value={key} key={key}>
                  {title}
                </option>
              ))}
            </select>
          </label>
          {selected.when !== "always" && (
            <>
              <label>满足条件时{destinations(selected.yes, (id) => edit({ yes: id }))}</label>
              <label>
                条件边最多执行次数
                <select
                  disabled={!editable}
                  value={selected.limit}
                  onChange={(e) => edit({ limit: Number(e.target.value) })}
                >
                  {[1, 2, 3, 4, 5].map((i) => (
                    <option key={i}>{i}</option>
                  ))}
                </select>
              </label>
            </>
          )}
          <label>
            {selected.when === "always" ? "下一步" : "条件不满足或达到上限"}
            {destinations(selected.next, (id) => edit({ next: id }))}
          </label>
          {editable && (
            <button
              className="remove-agent"
              onClick={() => {
                const next = removeAgent(graph, pick);
                setDraft(next);
                select(next.entry);
              }}
            >
              删除此 Agent
            </button>
          )}
        </>
      )}
      <h4>实际路径</h4>
      {events
        .filter((e) => e.status !== "running")
        .map((e) => (
          <details key={e.seq}>
            <summary>
              #{e.seq} {e.name} ·{" "}
              {e.decision === "pass" ? "通过" : e.decision === "revise" ? "建议修改" : "异常"}
            </summary>
            <p>{e.note}</p>
            <b>
              {e.reason === "limit" ? "达到上限" : e.branch ? "条件命中" : "默认路径"} →{" "}
              {graph.nodes.find((n) => n.id === e.target)?.name ||
                { end: "继续主流程", block: "阻断流程" }[e.target]}
            </b>
          </details>
        ))}
      {!events.length && <p>等待执行，未经过的分支保持灰色。</p>}
    </>
  );
  return { scope, open, graphs, update, panel, dirty: !!draft, pick };
}
