import React from "react";
import { Handle, Position } from "@xyflow/react";
import { PRIMITIVE_META } from "../constants.js";

const NODE_STATUS_LABELS = {
  ready: "待解析",
  waiting: "等待扇出",
  done: "已完成",
  retrying: "自愈重生成",
  awaiting_approval: "待人工审批",
};

export function BlueprintNode({ data, selected }) {
  const {
    node,
    isCompound,
    isCollapsed,
    swimlanesCount,
    fanoutState,
    fanoutLoading,
    onToggleCollapse,
    onSelect,
    onTriggerFanout,
    onGoToL2,
  } = data;
  const prim = PRIMITIVE_META[node.primitive] ?? PRIMITIVE_META.generator;
  const nodeStatus = node.status || "waiting";
  const statusDotKey = nodeStatus === "ready" ? "running" : nodeStatus;
  const fanoutCompleted = Boolean(fanoutState?.completed || fanoutState?.execution_lane_count);
  const fanoutCount = (fanoutState?.execution_lane_count || fanoutState?.fanout_count) || swimlanesCount;
  const plannedCount = fanoutState?.planned_fanout_count || swimlanesCount;

  return (
    <div
      className={`rf-card rf-bp-card${isCompound ? " is-compound" : ""}${isCompound && !isCollapsed ? " is-group-open" : ""}${node.custom ? " is-custom" : ""}${selected ? " is-selected" : ""}`}
      data-status={statusDotKey}
      onClick={(e) => {
        if (e.target.closest("button")) return;
        onSelect?.();
      }}
    >
      {data.ports ?? <Handle type="target" position={Position.Left} className="rf-handle-dot" />}

      <div className="rf-card-head">
        <span
          className="rf-prim-badge"
          style={{ background: prim.bg, color: prim.color, borderColor: prim.border }}
        >
          {prim.code} · {prim.short}
        </span>
        <div className="rf-card-head-right">
          {node.status ? (
            <span className="rf-bp-status-chip" data-status={statusDotKey}>
              <i className="rf-status-dot" data-status={statusDotKey} />
              {data.statusLabel ?? (NODE_STATUS_LABELS[nodeStatus] || nodeStatus)}
            </span>
          ) : null}
          {node.custom ? <span className="rf-custom-tag">自定义</span> : null}
          {node.loop_badge ? <span className="rf-loop-badge">{node.loop_badge}</span> : null}
          {isCompound ? (
            <button
              type="button"
              className="rf-mini-btn nodrag"
              onClick={(e) => {
                e.stopPropagation();
                onToggleCollapse?.();
              }}
            >
              {isCollapsed ? "展开子图" : "折叠子图"}
            </button>
          ) : null}
        </div>
      </div>

      <h4 className="rf-card-title">{node.title}</h4>
      <p className="rf-card-sub">{node.subtitle || node.description}</p>

      {isCompound && isCollapsed ? (
        <div className="rf-bp-collapsed-loop">
          <span>Dynamic Fan-out × {swimlanesCount} 泳道</span>
          <div className="rf-bp-mini-steps">
            <span>CTX</span>
            <i>→</i>
            <span>GEN</span>
            <i>→</i>
            <span>GATE</span>
            <i>↺</i>
            <span>REFLECT</span>
          </div>
        </div>
      ) : null}

      {isCompound && !isCollapsed ? (
        <div className="rf-bp-group-hint">
          内部已展开为 4 个独立子节点（可拖拽调整内部拓扑）
        </div>
      ) : null}

      {data.footer}
      {isCompound ? (
        <div className={`rf-bp-fanout-cta${fanoutCompleted ? " is-done" : ""}`}>
          {fanoutCompleted ? (
            <>
              <span>✓ LangGraph 已动态扇出 {fanoutCount} 条并行泳道</span>
              <button
                type="button"
                className="rf-bp-fanout-btn is-done nodrag"
                onClick={(e) => {
                  e.stopPropagation();
                  onGoToL2?.();
                }}
              >
                进入 L2 实例追踪 →
              </button>
            </>
          ) : (
            <>
              <span>待解析文档触发 LangGraph Send 动态扇出（预计 {plannedCount} 条泳道）</span>
              <button
                type="button"
                className="rf-bp-fanout-btn nodrag"
                disabled={Boolean(fanoutLoading)}
                onClick={(e) => {
                  e.stopPropagation();
                  onTriggerFanout?.();
                }}
              >
                {fanoutLoading ? "扇出执行中…" : "⚡ 解析文档并扇出 → L2"}
              </button>
            </>
          )}
        </div>
      ) : null}

      {!data.ports && <Handle type="source" position={Position.Right} className="rf-handle-dot" />}
    </div>
  );
}

export function SubgraphStepNode({ data }) {
  const { step, maxRetries } = data;
  const prim = PRIMITIVE_META[step.primitive] ?? PRIMITIVE_META.generator;

  return (
    <div className="rf-sub-step-card">
      <Handle type="target" position={Position.Left} className="rf-handle-dot is-small" />
      <div className="rf-sub-step-head">
        <span
          className="rf-prim-badge"
          style={{ background: prim.bg, color: prim.color, borderColor: prim.border }}
        >
          {prim.code}
        </span>
        <code>{step.id}</code>
        {step.primitive === "reflection" ? (
          <span className="rf-loop-badge">Max {maxRetries}</span>
        ) : null}
      </div>
      <strong>{step.title}</strong>
      <small>{step.summary}</small>
      <Handle type="source" position={Position.Right} className="rf-handle-dot is-small" />
    </div>
  );
}
