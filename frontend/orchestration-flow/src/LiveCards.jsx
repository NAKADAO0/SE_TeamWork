import React from "react";
import { Handle, Position, BaseEdge } from "@xyflow/react";
import { BlueprintNode } from "./nodes/BlueprintNode.jsx";
import { SwimlaneNode } from "./nodes/SwimlaneNode.jsx";
import { modes } from "./projectFlow.js";

export const statusName = {
  reuse: "已复用",
  pending: "未执行",
  waiting: "等待中",
  running: "运行中",
  done: "已完成",
  failed: "需处理",
  passed: "检查通过",
  awaiting_approval: "待处理",
  paused: "已暂停",
  blocked: "已阻断",
  merged: "已合并",
};
export function Ports({ d }) {
  return (
    <>
      <Handle type="target" id="left" position={Position.Left} isConnectable={d.endScope === "l1:plan"} />
      <Handle type="source" id="right" position={Position.Right} isConnectable={false} />
      <Handle type="target" id="top" position={Position.Top} isConnectable={!!d.endScope} />
      <Handle type="source" id="bottom" position={Position.Bottom} isConnectable={!!d.startScope} />
      {["leftOut", "rightIn", "outTop", "inBottom"].map((id, i) => (
        <Handle
          key={id}
          id={id}
          type={i % 2 ? "target" : "source"}
          position={[Position.Left, Position.Right, Position.Top, Position.Bottom][i]}
          isConnectable={false}
          style={{ opacity: 0, pointerEvents: "none" }}
        />
      ))}
    </>
  );
}
export function Blueprint({ data: d, selected }) {
  const kind =
    {
      contract: "context",
      dispatch: "context",
      merge: "verifier",
      integration: "verifier",
      human: "hitl",
      qa_rework: "reflection",
      module_sandbox_worker: "generator",
    }[d.id] || "verifier";
  const subtitle =
    {
      contract: "准备项目契约、基线和工程环境",
      merge: "合并已通过门禁的工作包",
      integration: "构建、集成测试与冒烟验证",
    }[d.id] || d.caption;
  return (
    <BlueprintNode
      selected={selected}
      data={{
        ports: <Ports d={d} />,
        statusLabel: statusName[d.status],
        node: { id: d.id, title: d.title, subtitle, primitive: kind, status: d.status },
        footer: d.summary && (
          <>
            <div className="rf-bp-collapsed-loop">
              <span>Dynamic Fan-out × {d.summary.length} 泳道</span>
              <div className="rf-bp-mini-steps">
                <span>CTX</span> → <span>GEN</span> → <span>GATE</span> ↺ <span>REFLECT</span>
              </div>
            </div>
            <button
              className="rf-bp-fanout-btn is-done nodrag"
              onClick={(e) => {
                e.stopPropagation();
                d.goToL2();
              }}
            >
              进入 L2 实例追踪 →
            </button>
          </>
        ),
      }}
    />
  );
}
function LaneSteps({ d }) {
  const step = s => <div key={s.id} className="lane-phase" data-phase={s.status}>
    <span>{s.title}</span><b>{statusName[s.status] || s.status}</b>
  </div>;
  return <div className="lane-work">
    {d.pipeline && <>{step(d.before[0])}<div style={{height:d.genHeight}}/>{step(d.before[1])}</>}
    {d.tasks.map(t=><button key={t.id} className="lane-feature nodrag" style={{height:t.height-6}}
      onClick={e=>{e.stopPropagation();d.taskClick(t.id)}} title={t.title}>
      <span><b>{{patch:"增量实现",generate:"功能实现",verify:"检查",contract:"基座"}[t.step] || modes[d.mode]}</b>
        <code>{t.id}</code><i>{statusName[t.status]||t.status}</i></span>
      <strong>{t.title}</strong>
      {t.points.map((p,i)=><small key={i} title={p}>{p}</small>)}
      <code>{t.files.join(" · ") || "查看任务与验收明细 →"}</code>
    </button>)}
    {d.pipeline && <><div style={{height:d.reviewHeight}}/>{d.after.map(step)}</>}
  </div>;
}
export function Lane({ data: d, selected }) {
  const complete = d.tasks.filter((t) => ["done", "reuse", "passed"].includes(t.status)).length;
  const ports = (
    <>
      <Handle
        id="left"
        type="target"
        position={Position.Left}
        isConnectable={!["reuse", "contract"].includes(d.mode)}
      />
      <Handle id="right" type="source" position={Position.Right} />
      {d.graphHeight > 0 && (
        <Handle id="bottom" type="source" position={Position.Bottom} style={{ top: 92, bottom: "auto" }} />
      )}
    </>
  );
  const footer = !d.collapsed && d.writable && (
    <div className="live-retry" data-used={d.retryCount > 0}>
      <div>门禁失败 → 根因分析 → 重新生成</div>
      <div>
        <svg aria-hidden="true" viewBox="0 0 206 29" width="206" height="29">
          <path
            d="M195 0V12Q195 21 186 21H20Q11 21 11 12V2M6 8L11 2L16 8"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeDasharray={d.retryCount ? undefined : "4 3"}
          />
        </svg>
        <span>
          合并前重试 · {d.retryCount} 次{d.retryLimit != null ? " / 上限 " + d.retryLimit : ""}
        </span>
      </div>
    </div>
  );
  return (
    <SwimlaneNode
      selected={selected}
      data={{
        index: d.index,
        group: { id: d.id, title: d.title },
        isSelected: d.focus,
        isCollapsed: d.collapsed,
        progress: { total: d.tasks.length, complete, tasks: d.tasks },
        taskContent: <LaneSteps d={d} />,
        status: d.status,
        statusLabel: statusName[d.status],
        badge: modes[d.mode],
        schedule: " · 依赖层 " + (d.depth + 1) + (d.waves.length ? " · 批次 " + d.waves.join("/") : ""),
        onToggleCollapse: d.toggle,
        onSelectTask: d.taskClick,
        ports,
        footer: <>
          <div className="lane-deps-bar">
            <span className="lane-dep-item">
              <b>前置</b> {d.upstreamDeps?.length ? d.upstreamDeps.join("、") : "基座入口"}
            </span>
            <span className="lane-dep-item">
              <b>下游</b> {d.downstreamDeps?.length ? d.downstreamDeps.join("、") : "集成汇总"}
            </span>
          </div>
          {footer}
          {!d.collapsed && d.repairs?.map(q => (
            <div key={q.id} style={{padding:"5px 12px",fontSize:12,color:q.status==="verified"?"#15735b":"#94530b"}}>
              集成返工 {q.attempts.length} 次 · {q.id} · {q.key.split(":").slice(1).join(":")} → {q.status==="verified"?"已核销":d.repairing?"返工中":q.status==="retesting"?"复测中":"待处理"}
            </div>
          ))}
        </>,
        beforeTasks: !d.collapsed && d.graphHeight > 0 ? <div style={{ height: d.graphHeight }} /> : null,
      }}
    />
  );
}
export function Join({data}) {
  if (data.out) return <Handle id="bottom" type="source" position={Position.Bottom} />;
  return <Handle id="top" type="target" position={Position.Top} />;
}
export function Rail({
  sourceX: x,
  sourceY: y,
  targetX: u,
  targetY: v,
  data,
  style,
  markerEnd,
  label,
  labelStyle,
  labelBgStyle,
  labelBgPadding,
  labelBgBorderRadius,
}) {
  const h = data.rail;
  const path = data.dependency
    ? h == null
      ? `M${x},${y} H${data.exit} V${v} H${u}`
      : `M${x},${y} H${data.exit} V${h} H${data.enter} V${v} H${u}`
    : data.side
      ? `M${x},${y} H${x + 40} V${h} H${u + 38} V${v} H${u}`
      : `M${x},${y} V${h} H${u} V${v}`;
  const labelX = data.dependency
    ? h != null
      ? (data.exit + data.enter) / 2
      : (data.exit ?? (u + x) / 2)
    : (u + x) / 2;
  const labelY = h ?? (y + v) / 2;
  return (
    <BaseEdge
      path={path}
      style={{ vectorEffect: "non-scaling-stroke", ...style }}
      markerEnd={markerEnd}
      label={label}
      labelStyle={labelStyle}
      labelBgStyle={labelBgStyle}
      labelBgPadding={labelBgPadding}
      labelBgBorderRadius={labelBgBorderRadius}
      labelX={labelX}
      labelY={labelY}
    />
  );
}
