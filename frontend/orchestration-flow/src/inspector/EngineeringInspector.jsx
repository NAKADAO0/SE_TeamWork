import React, { useEffect, useState } from "react";
import { CONFIG_FIELD_META, PRIMITIVE_META, STATUS_META } from "../constants.js";
import { dependencyIds } from "../../../src/shared/graph.js";
import { workstreamProgress } from "../../../src/features/orchestration/workstreams.js";
import { AnsiTerminal } from "./AnsiTerminal.jsx";
import { MonacoDiffView } from "./MonacoDiffView.jsx";
import { FILE_STATUS_LABEL, filterComments, normalizeFilesDiff } from "./diffUtils.js";

function BlueprintConfigDrawer({
  node,
  readonly,
  feedback,
  onSaveConfig,
  onDeleteCustom,
  onClose,
}) {
  const [formState, setFormState] = useState(() => ({ ...(node?.config ?? {}) }));
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setFormState({ ...(node?.config ?? {}) });
  }, [node?.id, JSON.stringify(node?.config ?? {})]);

  if (!node) {
    return <div className="rf-inspector-empty">点击画布上任意 L1 节点配置执行参数与门禁规则。</div>;
  }

  const prim = PRIMITIVE_META[node.primitive] ?? PRIMITIVE_META.generator;

  return (
    <div className="rf-inspector-body">
      <div className="rf-inspector-head">
        <div>
          <span className="rf-inspector-kicker">L1 蓝图节点配置器 · Workflow as Code</span>
          <h3>{node.id} · {node.title}</h3>
        </div>
        <div className="rf-inspector-head-actions">
          <span className="rf-prim-badge" style={{ background: prim.bg, color: prim.color, borderColor: prim.border }}>
            {prim.code}
          </span>
          <button type="button" className="rf-mini-btn" onClick={onClose} title="收起抽屉">✕</button>
        </div>
      </div>

      <p className="rf-inspector-desc">{node.description}</p>

      <form
        className="rf-config-form"
        onSubmit={async (e) => {
          e.preventDefault();
          setSaving(true);
          try {
            await onSaveConfig?.(node.id, formState);
          } finally {
            setSaving(false);
          }
        }}
      >
        {Object.entries(formState).map(([key, val]) => {
          const meta = CONFIG_FIELD_META[key] ?? {
            label: key,
            type: typeof val === "boolean" ? "checkbox" : typeof val === "number" ? "number" : "text",
          };
          if (meta.type === "checkbox") {
            return (
              <label key={key} className="rf-cfg-check">
                <input
                  type="checkbox"
                  checked={Boolean(val)}
                  onChange={(e) => setFormState((s) => ({ ...s, [key]: e.target.checked }))}
                />
                <span>{meta.label}</span>
              </label>
            );
          }
          return (
            <label key={key} className="rf-cfg-field">
              <span>{meta.label}</span>
              <input
                type={meta.type}
                value={val ?? ""}
                onChange={(e) =>
                  setFormState((s) => ({
                    ...s,
                    [key]: meta.type === "number" ? Number(e.target.value) : e.target.value,
                  }))
                }
              />
            </label>
          );
        })}

        {feedback ? <p className="rf-inspector-feedback">{feedback}</p> : null}

        <div className="rf-cfg-actions">
          <button type="submit" className="primary" disabled={readonly || saving}>
            {saving ? "保存中…" : "保存节点配置到 DSL"}
          </button>
          {node.custom && !readonly ? (
            <button type="button" className="danger" onClick={() => onDeleteCustom?.(node.id)}>
              删除此自定义节点
            </button>
          ) : null}
        </div>
      </form>

      <details className="rf-dsl-details">
        <summary>查看节点 JSON DSL</summary>
        <pre>{JSON.stringify(node, null, 2)}</pre>
      </details>
    </div>
  );
}

function CustomNodeCreator({ bpNodes = [], readonly, onCreate, onCancel }) {
  const [primitive, setPrimitive] = useState("generator");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [fromNode, setFromNode] = useState("");
  const [toNode, setToNode] = useState("");

  return (
    <div className="rf-inspector-body">
      <div className="rf-inspector-head">
        <div>
          <span className="rf-inspector-kicker">Workflow as Code · 节点工厂</span>
          <h3>新增自定义编排节点</h3>
        </div>
        <button type="button" className="rf-mini-btn" onClick={onCancel}>✕</button>
      </div>
      <form
        className="rf-config-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!title.trim()) return;
          onCreate?.({ primitive, title: title.trim(), description: description.trim(), fromNode, toNode });
        }}
      >
        <label className="rf-cfg-field">
          <span>节点原语类型</span>
          <select value={primitive} onChange={(e) => setPrimitive(e.target.value)}>
            <option value="context">Context Node（上下文检索）</option>
            <option value="generator">Generator Node（代码/测试生成）</option>
            <option value="verifier">Gate / Verifier（门禁校验）</option>
            <option value="reflection">Reflection Loop（自愈循环）</option>
            <option value="hitl">Human-in-the-Loop（人工审批）</option>
          </select>
        </label>
        <label className="rf-cfg-field">
          <span>节点名称</span>
          <input
            type="text"
            required
            maxLength={60}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="例如：安全扫描 / 接口压测门禁"
          />
        </label>
        <label className="rf-cfg-field">
          <span>职责说明</span>
          <textarea
            rows={2}
            maxLength={300}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="说明该节点在工作流中的职责与校验规则…"
          />
        </label>
        <label className="rf-cfg-field">
          <span>从上游节点连入（可选）</span>
          <select value={fromNode} onChange={(e) => setFromNode(e.target.value)}>
            <option value="">（无）</option>
            {bpNodes.map((n) => (
              <option key={n.id} value={n.id}>{n.id} · {n.title}</option>
            ))}
          </select>
        </label>
        <label className="rf-cfg-field">
          <span>连向目标节点（可选）</span>
          <select value={toNode} onChange={(e) => setToNode(e.target.value)}>
            <option value="">（无）</option>
            {bpNodes.map((n) => (
              <option key={n.id} value={n.id}>{n.id} · {n.title}</option>
            ))}
          </select>
        </label>
        <div className="rf-cfg-actions">
          <button type="submit" className="primary" disabled={readonly || !title.trim()}>创建并加入画布</button>
          <button type="button" onClick={onCancel}>取消</button>
        </div>
      </form>
    </div>
  );
}

export function EngineeringInspector({
  view,
  dsl,
  groups = [],
  run,
  runId,
  batchIndexMap,
  selectedGroupId,
  selectedTaskId,
  selectedBlueprintId,
  creatingCustomNode,
  readonly,
  feedback,
  dockPosition,
  onToggleDock,
  onClose,
  onSelectGroup,
  onSelectTask,
  onSaveConfig,
  onDeleteCustom,
  onCreateCustom,
  onCancelCustom,
  onSubmitHitl,
}) {
  const [tab, setTab] = useState("diff");
  // 多文件 Diff：当前选中的文件下标。切换任务/泳道时重置，避免越界显示空面板。
  const [fileIndex, setFileIndex] = useState(0);

  useEffect(() => {
    setFileIndex(0);
  }, [selectedTaskId, selectedGroupId]);

  if (creatingCustomNode) {
    return (
      <aside className={`rf-inspector-drawer is-${dockPosition}`}>
        <CustomNodeCreator
          bpNodes={dsl?.blueprint?.nodes ?? []}
          readonly={readonly}
          onCreate={onCreateCustom}
          onCancel={onCancelCustom}
        />
      </aside>
    );
  }

  if (view === "blueprint") {
    const bpNode = (dsl?.blueprint?.nodes ?? []).find((n) => n.id === selectedBlueprintId) ?? dsl?.blueprint?.nodes?.[0];
    return (
      <aside className={`rf-inspector-drawer is-${dockPosition}`}>
        <BlueprintConfigDrawer
          node={bpNode}
          readonly={readonly}
          feedback={feedback}
          onSaveConfig={onSaveConfig}
          onDeleteCustom={onDeleteCustom}
          onClose={onClose}
        />
      </aside>
    );
  }

  const activeGroup = groups.find((g) => g.id === selectedGroupId) ?? groups[0];
  if (!activeGroup) {
    return (
      <aside className={`rf-inspector-drawer is-${dockPosition}`}>
        <div className="rf-inspector-empty">暂无编排泳道。</div>
      </aside>
    );
  }

  const progress = workstreamProgress(activeGroup, run);
  const pct = progress.total ? Math.round((progress.complete / progress.total) * 100) : 0;
  const lane = (dsl?.swimlanes ?? []).find((l) => l.id === activeGroup.id);
  const laneTasks = new Map((lane?.tasks ?? []).map((t) => [t.id, t]));
  const activeTask = progress.tasks.find((t) => t.id === selectedTaskId) ?? progress.tasks[0];
  const activeMeta = activeTask ? laneTasks.get(activeTask.id) : null;

  // 优先使用后端下发的多文件差异；旧数据只有单个 diff 时自动降级为单元素列表。
  const filesDiff = normalizeFilesDiff(activeMeta, activeTask?.id);
  const safeFileIndex = filesDiff.length ? Math.min(fileIndex, filesDiff.length - 1) : 0;
  const activeFile = filesDiff[safeFileIndex] || null;
  const blackboard = dsl?.blackboard || {};
  const activeConstraints = Array.isArray(blackboard.active_constraints) ? blackboard.active_constraints : [];
  const hitlCount = Number(blackboard.hitl_constraint_count || 0);
  const hitlConstraints = hitlCount ? activeConstraints.slice(-hitlCount) : [];
  const baseConstraints = hitlCount ? activeConstraints.slice(0, Math.max(0, activeConstraints.length - hitlCount)) : activeConstraints;

  return (
    <aside className={`rf-inspector-drawer is-${dockPosition}`} aria-label="Engineering Inspector">
      <div className="rf-inspector-head">
        <div>
          <span className="rf-inspector-kicker">
            Engineering Inspector · {lane?.sandbox?.worktree ?? activeGroup.id}
          </span>
          <h3>{activeGroup.id} · {activeGroup.title}</h3>
        </div>
        <div className="rf-inspector-head-actions">
          <button
            type="button"
            className="rf-mini-btn"
            onClick={onToggleDock}
            title="切换右侧抽屉 / 底部抽屉布局"
          >
            {dockPosition === "right" ? "底部展开" : "右侧停靠"}
          </button>
          <button type="button" className="rf-mini-btn" onClick={onClose} title="收起抽屉">✕</button>
        </div>
      </div>

      <div className="rf-group-pills">
        {groups.map((g) => {
          const gp = workstreamProgress(g, run);
          return (
            <button
              key={g.id}
              type="button"
              className={`rf-group-pill${g.id === activeGroup.id ? " is-active" : ""}`}
              onClick={() => onSelectGroup?.(g.id)}
            >
              <strong>{g.id}</strong>
              <span>{gp.complete}/{gp.total}</span>
            </button>
          );
        })}
      </div>

      <div className="rf-progress-box">
        <div className="rf-progress-meta">
          <span>泳道任务进度</span>
          <strong>{progress.complete} / {progress.total} ({pct}%)</strong>
        </div>
        <div className="rf-progress-track">
          <div className="rf-progress-fill" style={{ width: `${pct}%` }} />
        </div>
      </div>

      <div className="rf-inspector-tasks">
        {progress.tasks.map((task, idx) => {
          const meta = laneTasks.get(task.id);
          const eff = meta?.hitl_status === "changes_requested" ? "retrying" : task.status;
          const stMeta = STATUS_META[eff] ?? STATUS_META.waiting;
          const deps = dependencyIds(task);
          const batchNo = batchIndexMap?.get(task.id);
          const focused = task.id === activeTask?.id;
          return (
            <button
              key={task.id}
              type="button"
              className={`rf-inspector-task-row${focused ? " is-focused" : ""}`}
              onClick={() => onSelectTask?.(activeGroup.id, task.id)}
            >
              <span className="rf-task-idx">{idx + 1}</span>
              <div className="rf-task-copy">
                <strong>{task.id} · {task.title}</strong>
                <small>{batchNo ? `Batch ${batchNo} · ` : ""}{task.role || "developer"}{deps.length ? ` · 前置: ${deps.join(", ")}` : ""}</small>
              </div>
              <span className="rf-status-pill" data-status={eff}>{stMeta.label}</span>
            </button>
          );
        })}
      </div>

      {activeTask ? (
        <section className="rf-inspector-tabs-panel">
          <div className="rf-insp-task-banner">
            <div>
              <strong>{activeTask.id} · {activeTask.title}</strong>
              <small>
                {PRIMITIVE_META[activeMeta?.primitive || "generator"].label}
                {batchIndexMap?.get(activeTask.id) ? ` · Batch ${batchIndexMap.get(activeTask.id)}` : ""}
                {` · 自愈重试 ${activeMeta?.retry?.count ?? 0}/${activeMeta?.retry?.max ?? 3}`}
              </small>
            </div>
          </div>

          <div className="rf-inspector-tabs" role="tablist">
            <button type="button" aria-selected={tab === "diff"} onClick={() => setTab("diff")}>
              Artifact / Diff
            </button>
            <button type="button" aria-selected={tab === "logs"} onClick={() => setTab("logs")}>
              Terminal / Logs
            </button>
            <button type="button" aria-selected={tab === "context"} onClick={() => setTab("context")}>
              Context / Prompt
            </button>
          </div>

          {feedback ? <p className="rf-inspector-feedback">{feedback}</p> : null}

          {tab === "diff" ? (
            <div className="rf-diff-pane">
              {filesDiff.length > 1 ? (
                <div className="rf-diff-files" role="tablist" aria-label="任务文件列表">
                  {filesDiff.map((file, idx) => (
                    <button
                      key={`${file.file_path}#${idx}`}
                      type="button"
                      role="tab"
                      aria-selected={idx === safeFileIndex}
                      className={`rf-diff-file${idx === safeFileIndex ? " is-active" : ""}`}
                      onClick={() => setFileIndex(idx)}
                      title={file.file_path}
                    >
                      <span className="rf-diff-file-status" data-status={file.status}>
                        {FILE_STATUS_LABEL[file.status] || "修改"}
                      </span>
                      <code>{file.file_path}</code>
                    </button>
                  ))}
                </div>
              ) : null}

              {activeFile ? (
                <>
                  <div className="rf-diff-file-meta">
                    <code>{activeFile.file_path}</code>
                    <span>
                      <span className="rf-diff-file-status" data-status={activeFile.status}>
                        {FILE_STATUS_LABEL[activeFile.status] || "修改"}
                      </span>
                      {filesDiff.length > 1
                        ? ` · 第 ${safeFileIndex + 1} / ${filesDiff.length} 个文件`
                        : null}
                    </span>
                  </div>

                  {activeFile.status === "deleted" ? (
                    <p className="rf-diff-deleted">该文件在本次变更中被删除，右侧内容为空。</p>
                  ) : null}

                  <MonacoDiffView
                    key={`${activeTask.id}::${activeFile.file_path}`}
                    taskId={activeTask.id}
                    filePath={activeFile.file_path}
                    beforeLines={activeFile.before_lines}
                    afterLines={activeFile.after_lines}
                    comments={filterComments(activeMeta?.comments, activeFile.file_path)}
                    readonly={readonly}
                    onSubmitHitl={onSubmitHitl}
                  />
                </>
              ) : (
                <p className="rf-inspector-empty">该任务暂无文件差异。</p>
              )}
            </div>
          ) : null}

          {tab === "logs" ? (
            <AnsiTerminal
              logs={activeMeta?.logs || []}
              taskResult={run?.results?.[activeTask.id]}
              streamUrl={
                runId
                  ? `/studio/runs/${encodeURIComponent(runId)}/orchestration-stream`
                  : ""
              }
              pollLogs={async () => {
                if (!runId) return [];
                const res = await fetch(
                  `/studio/runs/${encodeURIComponent(runId)}/orchestration-dsl`
                );
                if (!res.ok) return [];
                const data = await res.json();
                for (const lane of data?.swimlanes ?? []) {
                  for (const t of lane.tasks ?? []) {
                    if (t.id === activeTask.id) return t.logs ?? [];
                  }
                }
                return [];
              }}
            />
          ) : null}

          {tab === "context" ? (
            <div className="rf-context-pane">
              <div className="rf-ctx-meta">
                <span>Token 估算：<strong>{activeMeta?.token_estimate ?? activeMeta?.token_usage ?? "未上报"}</strong></span>
                <span>Provider 上报：<strong>{activeMeta?.token_usage ?? "未上报"}</strong>{activeMeta?.token_usage_kind ? `（${activeMeta.token_usage_kind}）` : ""}</span>
                <span>隔离沙箱：<code>{lane?.sandbox?.worktree ?? "wt/default"}</code></span>
              </div>
              <h5>注入上下文切片与契约 ({(activeMeta?.context_files || []).length})</h5>
              <ul>
                {(activeMeta?.context_files || []).map((f) => (
                  <li key={f}><code>{f}</code></li>
                ))}
                {!(activeMeta?.context_files || []).length ? <li className="rf-ctx-empty">尚无上下文切片记录（未执行或 Provider 未上报）。</li> : null}
              </ul>
              <h5>Prompt 与约束透视</h5>
              <pre>{activeMeta?.prompt_preview || activeTask.description || ""}</pre>
              <div className="rf-ctx-group">
                <h5>Blackboard 原始约束 ({baseConstraints.length})</h5>
                {baseConstraints.length ? (
                  <ul>{baseConstraints.map((item, i) => <li key={`base-${i}`}>{item}</li>)}</ul>
                ) : <p className="rf-ctx-empty">暂无基线约束。</p>}
              </div>
              <div className="rf-ctx-group">
                <h5>HITL 新增约束 ({hitlConstraints.length})</h5>
                {hitlConstraints.length ? (
                  <ul>{hitlConstraints.map((item, i) => <li key={`hitl-${i}`}>{item}</li>)}</ul>
                ) : <p className="rf-ctx-empty">暂无人工新增约束。</p>}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}
    </aside>
  );
}
