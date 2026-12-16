import React from "react";
import { Handle, Position } from "@xyflow/react";
import { PRIMITIVE_META, STATUS_META } from "../constants.js";
import { workstreamProgress } from "../../../src/features/orchestration/workstreams.js";

function effectiveTaskStatus(task, meta) {
  if (meta?.hitl_status === "changes_requested") return "retrying";
  if (task.status === "paused") return "awaiting_approval";
  return task.status || "waiting";
}

function effectiveLaneStatus(progress, lane) {
  const laneTasks = lane?.tasks ?? [];
  if (laneTasks.some((t) => t.hitl_status === "changes_requested")) return "retrying";
  if (progress.tasks.some((t) => t.status === "failed" || t.status === "rejected")) return "failed";
  if (progress.tasks.some((t) => t.status === "awaiting_approval" || t.status === "paused")) return "awaiting_approval";
  if (progress.status === "done") return "done";
  if (progress.status === "active") return "running";
  return "waiting";
}

export function SwimlaneNode({ data, selected }) {
  const { index, group, lane, run, batchIndexMap, isCollapsed, isSelected, selectedTaskId, onSelectGroup, onSelectTask, onToggleCollapse } = data;
  const progress = data.progress ?? workstreamProgress(group, run);
  const laneTasksById = new Map((lane?.tasks ?? []).map((t) => [t.id, t]));
  const laneStatus = data.status ?? effectiveLaneStatus(progress, lane);
  const stMeta = STATUS_META[laneStatus] ?? STATUS_META.waiting;
  const pct = progress.total ? Math.round((progress.complete / progress.total) * 100) : 0;
  const sandbox = data.badge ?? lane?.sandbox?.worktree ?? `wt/${group.id.toLowerCase()}`;

  const retryCountTotal = (lane?.tasks ?? []).reduce((acc, t) => acc + (t.retry?.count ?? 0), 0);

  return (
    <div
      className={`rf-card rf-lane-card${isCollapsed ? " is-collapsed" : ""}${selected || isSelected ? " is-selected" : ""}`}
      data-status={laneStatus}
      onClick={(e) => {
        if (e.target.closest("button")) return;
        onSelectGroup?.();
      }}
    >
      {data.ports ?? <Handle type="target" position={Position.Left} className="rf-handle-dot" />}

      <div className="rf-card-head">
        <div className="rf-lane-ident">
          <span className="rf-lane-num">{String(index + 1).padStart(2, "0")}</span>
          <code className="rf-lane-id">{group.id}</code>
          <span className="rf-sandbox-badge" title={data.badge ?? "独立 Git Worktree 沙箱"}>{sandbox}</span>
        </div>
        <div className="rf-card-head-right">
          <span className="rf-status-pill" data-status={laneStatus}>
            <i className="rf-status-dot" data-status={laneStatus} />
            {data.statusLabel ?? stMeta.label}
          </span>
          <button
            type="button"
            className="rf-mini-btn nodrag"
            onClick={(e) => {
              e.stopPropagation();
              onToggleCollapse?.();
            }}
          >
            {isCollapsed ? "展开" : "折叠"}
          </button>
        </div>
      </div>

      <h4 className="rf-card-title">{group.title}</h4>
      {!isCollapsed && group.summary ? <p className="rf-card-sub">{group.summary}</p> : null}

      <div className="rf-lane-progress">
        <div className="rf-lane-progress-meta">
          <span>{progress.total} 子任务{data.schedule}{retryCountTotal ? ` · 自愈重试 ${retryCountTotal}` : ""}</span>
          <strong>{progress.complete} / {progress.total} · {pct}%</strong>
        </div>
        <div className="rf-segments">
          {progress.tasks.map((t) => {
            const eff = effectiveTaskStatus(t, laneTasksById.get(t.id));
            return <span key={t.id} className="rf-seg" data-status={eff} title={`${t.id} · ${t.title}`} />;
          })}
        </div>
      </div>

      {data.beforeTasks}
      {isCollapsed ? (
        <div className="rf-lane-collapsed-bar">
          <span>已折叠 {progress.total} 个小任务</span>
          <button
            type="button"
            className="rf-mini-btn nodrag"
            onClick={(e) => {
              e.stopPropagation();
              onToggleCollapse?.();
            }}
          >
            展开明细 ▾
          </button>
        </div>
      ) : (
        data.taskContent ?? <div className="rf-subtask-list">
          {progress.tasks.map((t) => {
            const meta = laneTasksById.get(t.id);
            const eff = effectiveTaskStatus(t, meta);
            const prim = PRIMITIVE_META[meta?.primitive ?? (t.kind === "verification" ? "verifier" : "generator")];
            const retryCount = meta?.retry?.count ?? 0;
            const retryMax = meta?.retry?.max ?? 3;
            const focused = t.id === selectedTaskId;
            return (
              <button
                key={t.id}
                type="button"
                className={`rf-subtask-chip${data.ports ? "" : " nodrag"}${focused ? " is-focused" : ""}`}
                data-status={eff}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectTask?.(t.id);
                }}
              >
                <i className="rf-status-dot" data-status={eff} />
                <span className="rf-chip-prim" style={{ background: prim.bg, color: prim.color }}>{prim.code}</span>
                {batchIndexMap?.get(t.id) ? (
                  <span className="rf-batch-tag" title={`执行批次 Batch ${batchIndexMap.get(t.id)}`}>B{batchIndexMap.get(t.id)}</span>
                ) : null}
                <span className="rf-chip-id">{t.id}</span>
                <span className="rf-chip-name">{t.title}</span>
                {retryCount > 0 ? (
                  <span className="rf-retry-badge" title="自愈 / HITL 打回重试计数">↻ {retryCount}/{retryMax}</span>
                ) : null}
              </button>
            );
          })}
        </div>
      )}

      {data.footer}
      {!data.ports && <Handle type="source" position={Position.Right} className="rf-handle-dot" />}
    </div>
  );
}
