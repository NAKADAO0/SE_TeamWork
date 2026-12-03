import React, { useEffect, useState } from "react";
import { CONFIG_FIELD_META, PRIMITIVE_META, STATUS_META } from "../constants.js";
import { dependencyIds } from "../../../src/shared/graph.js";
import { workstreamProgress } from "../../../src/features/orchestration/workstreams.js";
import { AnsiTerminal } from "./AnsiTerminal.jsx";
import { MonacoDiffView } from "./MonacoDiffView.jsx";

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
            <MonacoDiffView
              taskId={activeTask.id}
              filePath={activeMeta?.diff?.file_path || `src/${activeTask.id.toLowerCase()}.py`}
              beforeLines={activeMeta?.diff?.before_lines || []}
              afterLines={activeMeta?.diff?.after_lines || []}
              comments={activeMeta?.comments || []}
              readonly={readonly}
              onSubmitHitl={onSubmitHitl}
            />
          ) : null}

          {tab === "logs" ? (
            <AnsiTerminal
              logs={activeMeta?.logs || []}
              taskResult={run?.results?.[activeTask.id]}
            />
          ) : null}

          {tab === "context" ? (
            <div className="rf-context-pane">
              <div className="rf-ctx-meta">
                <span>Token 估算：<strong>{activeMeta?.token_usage ?? 1800}</strong></span>
                <span>隔离沙箱：<code>{lane?.sandbox?.worktree ?? "wt/default"}</code></span>
              </div>
              <h5>注入上下文切片与契约 ({(activeMeta?.context_files || []).length})</h5>
              <ul>
                {(activeMeta?.context_files || []).map((f) => (
                  <li key={f}><code>{f}</code></li>
                ))}
              </ul>
              <h5>Prompt 与约束透视</h5>
              <pre>{activeMeta?.prompt_preview || activeTask.description || ""}</pre>
            </div>
          ) : null}
        </section>
      ) : null}
    </aside>
  );
}
