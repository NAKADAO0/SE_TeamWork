import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import { DEFAULT_CONFIG_BY_PRIMITIVE, PRIMITIVE_META } from "./constants.js";
import { buildBlueprintGraph, buildSwimlaneGraph } from "./layout.js";
import { BlueprintNode, SubgraphStepNode } from "./nodes/BlueprintNode.jsx";
import { SwimlaneNode } from "./nodes/SwimlaneNode.jsx";
import { RemovableEdge } from "./edges/RemovableEdge.jsx";
import { EngineeringInspector } from "./inspector/EngineeringInspector.jsx";
import { makeWorkstreams, workstreamProgress } from "../../src/features/orchestration/workstreams.js";
import { edgeList } from "../../src/shared/graph.js";

const nodeTypes = {
  blueprintNode: BlueprintNode,
  subgraphStepNode: SubgraphStepNode,
  swimlaneNode: SwimlaneNode,
};

const edgeTypes = {
  removableEdge: RemovableEdge,
};

async function putDsl(runId, patch) {
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/orchestration-dsl`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

async function postHitl(runId, payload) {
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/orchestration-hitl`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

async function postFanout(runId, force = false) {
  // Synchronous fanout only: launching a real sandbox execution is an explicit
  // user action from the L2 toolbar (▶ 启动并行沙箱执行), never a side effect.
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/orchestration-preview`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ force }),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

async function fetchExecutionState(runId) {
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/orchestration-execution`);
  if (res.status === 404) return null;
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data?.state ?? null;
}

async function fetchDsl(runId) {
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/orchestration-dsl`);
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

async function postExecutionAction(runId, action, payload = {}) {
  const res = await fetch(`/studio/runs/${encodeURIComponent(runId)}/${action}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

function FlowCanvasInner(props) {
  const {
    view = "blueprint",
    plan,
    execution,
    validation,
    dsl: propDsl,
    run,
    runId,
    readonly = false,
    expanded = false,
    onDslUpdated,
    onSelectGroupScope,
  } = props;

  const { fitView } = useReactFlow();
  const [localDsl, setLocalDsl] = useState(propDsl);
  const [positions, setPositions] = useState({ blueprint: {}, swimlanes: {} });
  const [collapsedNodes, setCollapsedNodes] = useState({ "BP-FANOUT": true });
  const [customNodes, setCustomNodes] = useState([]);
  const [customEdges, setCustomEdges] = useState([]);

  const [selectedGroupId, setSelectedGroupId] = useState(null);
  const [selectedTaskId, setSelectedTaskId] = useState(null);
  const [selectedBlueprintId, setSelectedBlueprintId] = useState("BP-FANOUT");
  const [creatingCustomNode, setCreatingCustomNode] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [dockPosition, setDockPosition] = useState("right");
  const [feedback, setFeedback] = useState("");
  const [fanoutLoading, setFanoutLoading] = useState(false);
  const [execState, setExecState] = useState(null);
  const [execBusy, setExecBusy] = useState(false);
  const [execError, setExecError] = useState("");

  useEffect(() => {
    setLocalDsl(propDsl);
    if (propDsl?.positions) {
      setPositions({
        blueprint: { ...(propDsl.positions.blueprint ?? {}) },
        swimlanes: { ...(propDsl.positions.swimlanes ?? {}) },
      });
    }
    if (propDsl?.collapsed_nodes) {
      setCollapsedNodes({ "BP-FANOUT": true, ...propDsl.collapsed_nodes });
    }
    if (Array.isArray(propDsl?.custom_nodes)) setCustomNodes(propDsl.custom_nodes);
    if (Array.isArray(propDsl?.custom_edges)) setCustomEdges(propDsl.custom_edges);
  }, [propDsl]);

  const executionWorkstreams = localDsl?.execution_state?.workstreams;
  const workstreams = useMemo(() => {
    if (!plan) return { groups: [], edges: [] };
    const displayedPlan = view === "packages" && executionWorkstreams?.length
      ? { ...plan, workstreams: executionWorkstreams }
      : plan;
    return makeWorkstreams(displayedPlan);
  }, [plan, view, executionWorkstreams]);
  const groups = workstreams.groups ?? [];
  const batchIndexMap = useMemo(() => {
    const map = new Map();
    (execution?.batches ?? []).forEach((ids, idx) => {
      for (const tid of ids ?? []) map.set(tid, idx + 1);
    });
    return map;
  }, [execution?.batches]);

  useEffect(() => {
    if (groups.length && (!selectedGroupId || !groups.some((g) => g.id === selectedGroupId))) {
      setSelectedGroupId(groups[0].id);
    }
  }, [groups, selectedGroupId]);

  const viewKey = view === "blueprint" ? "blueprint" : "swimlanes";

  const persistPatch = useCallback(
    async (patch, successMsg = "") => {
      if (!runId || readonly) return null;
      try {
        const nextDsl = await putDsl(runId, patch);
        setLocalDsl(nextDsl);
        onDslUpdated?.(nextDsl);
        if (successMsg) setFeedback(successMsg);
        return nextDsl;
      } catch (err) {
        setFeedback(`保存失败：${err.message}`);
        return null;
      }
    },
    [runId, readonly, onDslUpdated],
  );

  const handleToggleCollapse = useCallback(
    (nodeId) => {
      const nextVal =
        view === "blueprint" && nodeId === "BP-FANOUT"
          ? !(collapsedNodes[nodeId] !== false)
          : !Boolean(collapsedNodes[nodeId]);
      const nextMap = { ...collapsedNodes, [nodeId]: nextVal };
      setCollapsedNodes(nextMap);
      persistPatch({ collapsed_nodes: { [nodeId]: nextVal } });
      setTimeout(() => fitView({ padding: 0.14, duration: 240 }), 50);
    },
    [view, collapsedNodes, persistPatch, fitView],
  );

  const handleCollapseAll = useCallback(() => {
    if (view === "blueprint") {
      handleToggleCollapse("BP-FANOUT");
      return;
    }
    const allCollapsed = groups.length > 0 && groups.every((g) => Boolean(collapsedNodes[g.id]));
    const patch = {};
    for (const g of groups) patch[g.id] = !allCollapsed;
    setCollapsedNodes((prev) => ({ ...prev, ...patch }));
    persistPatch({ collapsed_nodes: patch });
    setTimeout(() => fitView({ padding: 0.14, duration: 240 }), 50);
  }, [view, groups, collapsedNodes, handleToggleCollapse, persistPatch, fitView]);

  const handleRemoveCustomEdge = useCallback(
    async (edgeId) => {
      const nextEdges = customEdges.filter((e) => e.id !== edgeId);
      setCustomEdges(nextEdges);
      await persistPatch({ custom_edges: nextEdges }, "已移除自定义连线");
    },
    [customEdges, persistPatch],
  );

  const handleTriggerFanout = useCallback(async () => {
    if (!runId || readonly || fanoutLoading) return;
    setFanoutLoading(true);
    setFeedback("LangGraph 正在解析《详细设计说明书》并按业务模块动态扇出泳道…");
    try {
      const nextDsl = await postFanout(runId, true);
      setLocalDsl(nextDsl);
      onDslUpdated?.(nextDsl);
      const fs = nextDsl?.fanout_state ?? {};
      const count = fs.fanout_count ?? groups.length;
      const ckpt = fs.checkpoint_id ? ` · Checkpoint ${String(fs.checkpoint_id).slice(0, 8)}` : "";
      setFeedback(`LangGraph 已完成详细设计文档解析，并动态扇出 ${count} 条业务泳道${ckpt}`);
      props.onChangeView?.("packages");
    } catch (err) {
      setFeedback(`LangGraph 扇出失败：${err.message}`);
    } finally {
      setFanoutLoading(false);
    }
  }, [runId, readonly, fanoutLoading, groups.length, onDslUpdated, props]);

  const refreshExecution = useCallback(async (syncDsl = false) => {
    if (!runId) return null;
    try {
      const state = await fetchExecutionState(runId);
      setExecState(state);
      setExecError("");
      if (syncDsl) {
        const nextDsl = await fetchDsl(runId);
        if (nextDsl) {
          setLocalDsl(nextDsl);
          onDslUpdated?.(nextDsl);
        }
      }
      return state;
    } catch (err) {
      setExecError(err.message);
      return null;
    }
  }, [runId, onDslUpdated]);

  const pollExecution = useCallback(async () => {
    for (let i = 0; i < 300; i += 1) {
      const state = await refreshExecution(false);
      if (!state || ["complete", "failed", "paused", "awaiting_approval"].includes(state.status)) {
        await refreshExecution(true);
        return state;
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    return null;
  }, [refreshExecution]);

  useEffect(() => {
    if (!runId || readonly) return undefined;
    refreshExecution(true).catch(() => {});
    return undefined;
  }, [runId, readonly, refreshExecution]);

  const handleStartExecution = useCallback(async () => {
    if (!runId || readonly || execBusy) return;
    setExecBusy(true);
    setExecError("");
    try {
      const started = await postExecutionAction(runId, "orchestration-execute", {
        max_retries: 2,
        timeout: 180,
      });
      setExecState({ status: started?.status || "running" });
      setFeedback("已启动并行沙箱执行，正在等待各泳道门禁结果…");
      const final = await pollExecution();
      if (final?.status === "complete") setFeedback("并行沙箱执行完成，集成门禁已通过。");
      else if (final?.status === "paused") setFeedback("执行已暂停，可修改后继续。");
      else if (final?.status === "awaiting_approval") setFeedback("执行进入人工审批节点，请在检视器中处理。");
      else if (final?.status === "failed") setFeedback("执行失败，请查看终端日志后重试。");
    } catch (err) {
      setExecError(err.message);
      setFeedback(`启动执行失败：${err.message}`);
    } finally {
      setExecBusy(false);
    }
  }, [runId, readonly, execBusy, pollExecution]);

  const handlePauseExecution = useCallback(async () => {
    if (!runId || readonly || execBusy) return;
    setExecBusy(true);
    setExecError("");
    try {
      await postExecutionAction(runId, "orchestration-pause", { note: "用户在 L2 工具栏请求暂停" });
      setExecState((prev) => ({ ...(prev || {}), status: "pause_requested" }));
      setFeedback("已提交暂停请求，当前门禁结束后暂停。");
      pollExecution().catch(() => {});
    } catch (err) {
      setExecError(err.message);
      setFeedback(`暂停失败：${err.message}`);
    } finally {
      setExecBusy(false);
    }
  }, [runId, readonly, execBusy]);

  const execStatus = execState?.status || "";
  const execStatusLabel = {
    running: "并行执行中",
    pause_requested: "暂停请求已提交",
    paused: "已暂停",
    awaiting_approval: "等待人工审批",
    complete: "执行完成",
    failed: "执行失败",
  }[execStatus] || "尚未执行";
  const canStartExecution = Boolean(localDsl?.fanout_state?.completed || localDsl?.fanout_state?.execution_lane_count) && !readonly && !execBusy &&
    !["running", "pause_requested", "complete"].includes(execStatus);
  const canPauseExecution = !readonly && !execBusy && ["running"].includes(execStatus);

  const graphData = useMemo(() => {
    if (view === "blueprint") {
      return buildBlueprintGraph({
        dsl: localDsl,
        positions: positions.blueprint,
        collapsedNodes,
        selectedBlueprintId,
        swimlanesCount: groups.length,
        fanoutState: localDsl?.fanout_state,
        fanoutLoading,
        onToggleCollapse: handleToggleCollapse,
        onSelectBlueprint: (id) => {
          setSelectedBlueprintId(id);
          setCreatingCustomNode(false);
          setDrawerOpen(true);
          setFeedback("");
        },
        onTriggerFanout: handleTriggerFanout,
        onGoToL2: () => props.onChangeView?.("packages"),
        onRemoveCustomEdge: handleRemoveCustomEdge,
      });
    }
    return buildSwimlaneGraph({
      groups,
      workstreamEdges: workstreams.edges ?? [],
      customEdges,
      dsl: localDsl,
      run,
      batchIndexMap,
      positions: positions.swimlanes,
      collapsedNodes,
      selectedGroupId,
      selectedTaskId,
      onSelectGroup: (gid) => {
        setSelectedGroupId(gid);
        setSelectedTaskId(null);
        setCreatingCustomNode(false);
        setDrawerOpen(true);
        setFeedback("");
        const found = groups.find((g) => g.id === gid);
        onSelectGroupScope?.(found ?? null);
      },
      onSelectTask: (gid, tid) => {
        setSelectedGroupId(gid);
        setSelectedTaskId(tid);
        setCreatingCustomNode(false);
        setDrawerOpen(true);
        setFeedback("");
        const found = groups.find((g) => g.id === gid);
        onSelectGroupScope?.(found ?? null);
      },
      onToggleCollapse: handleToggleCollapse,
      onRemoveCustomEdge: handleRemoveCustomEdge,
    });
  }, [
    view,
    localDsl,
    positions,
    collapsedNodes,
    selectedBlueprintId,
    groups,
    workstreams.edges,
    customEdges,
    run,
    batchIndexMap,
    fanoutLoading,
    selectedGroupId,
    selectedTaskId,
    handleToggleCollapse,
    handleTriggerFanout,
    handleRemoveCustomEdge,
    onSelectGroupScope,
    props,
  ]);

  const [nodes, setNodes, onNodesChange] = useNodesState(graphData.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(graphData.edges);

  useEffect(() => {
    setNodes(graphData.nodes);
    setEdges(graphData.edges);
  }, [graphData, setNodes, setEdges]);

  useEffect(() => {
    const timer = setTimeout(() => fitView({ padding: 0.15, duration: 240 }), 60);
    return () => clearTimeout(timer);
  }, [view, expanded, groups.length, fitView]);

  const handleNodeDragStop = useCallback(
    (_, node) => {
      if (!node || node.parentId) return;
      const nextBucket = {
        ...(positions[viewKey] ?? {}),
        [node.id]: { x: Math.round(node.position.x), y: Math.round(node.position.y) },
      };
      setPositions((prev) => ({ ...prev, [viewKey]: nextBucket }));
      persistPatch({ positions: { [viewKey]: nextBucket } });
    },
    [positions, viewKey, persistPatch],
  );

  const handleConnect = useCallback(
    async (connection) => {
      if (!connection.source || !connection.target || connection.source === connection.target) return;
      if (customEdges.some((e) => e.from === connection.source && e.to === connection.target)) return;
      const nextEdges = [
        ...customEdges,
        {
          id: `CE-${Date.now().toString(36)}`,
          from: connection.source,
          to: connection.target,
          label: "自定义连线",
          custom: true,
        },
      ];
      setCustomEdges(nextEdges);
      await persistPatch({ custom_edges: nextEdges }, "已创建新连线并保存至 DSL");
    },
    [customEdges, persistPatch],
  );

  const handleAutoLayout = useCallback(async () => {
    setPositions((prev) => ({ ...prev, [viewKey]: {} }));
    await persistPatch({ positions: { [viewKey]: {} } }, "已重置为自动拓扑排布");
    setTimeout(() => fitView({ padding: 0.15, duration: 260 }), 60);
  }, [viewKey, persistPatch, fitView]);

  const handleCreateCustom = useCallback(
    async ({ primitive, title, description, fromNode, toNode }) => {
      const newId = `CUSTOM-${(customNodes.length + 1).toString().padStart(2, "0")}-${Date.now().toString(36).slice(-3).toUpperCase()}`;
      const newNode = {
        id: newId,
        primitive,
        kind: "atomic",
        custom: true,
        title,
        subtitle: description || PRIMITIVE_META[primitive].label,
        description: description || PRIMITIVE_META[primitive].label,
        config: { ...(DEFAULT_CONFIG_BY_PRIMITIVE[primitive] ?? {}) },
      };
      const nextNodes = [...customNodes, newNode];
      const nextEdges = [...customEdges];
      if (fromNode) nextEdges.push({ id: `CE-${Date.now().toString(36)}A`, from: fromNode, to: newId, label: "前置输入", custom: true });
      if (toNode && toNode !== fromNode) nextEdges.push({ id: `CE-${Date.now().toString(36)}B`, from: newId, to: toNode, label: "下游传递", custom: true });

      setCustomNodes(nextNodes);
      setCustomEdges(nextEdges);
      setCreatingCustomNode(false);
      setSelectedBlueprintId(newId);
      props.onChangeView?.("blueprint");
      await persistPatch({ custom_nodes: nextNodes, custom_edges: nextEdges }, `已创建自定义节点 ${newId}`);
      setTimeout(() => fitView({ padding: 0.16, duration: 250 }), 80);
    },
    [customNodes, customEdges, persistPatch, props, fitView],
  );

  const handleDeleteCustom = useCallback(
    async (nodeId) => {
      const nextNodes = customNodes.filter((n) => n.id !== nodeId);
      const nextEdges = customEdges.filter((e) => e.from !== nodeId && e.to !== nodeId);
      setCustomNodes(nextNodes);
      setCustomEdges(nextEdges);
      setSelectedBlueprintId("BP-FANOUT");
      await persistPatch({ custom_nodes: nextNodes, custom_edges: nextEdges }, `已删除自定义节点 ${nodeId}`);
    },
    [customNodes, customEdges, persistPatch],
  );

  const handleSubmitHitl = useCallback(
    async (payload) => {
      if (!runId || readonly) return;
      try {
        const nextDsl = await postHitl(runId, payload);
        setLocalDsl(nextDsl);
        onDslUpdated?.(nextDsl);
        setFeedback(
          payload.action === "approve"
            ? `已保存/批准 ${payload.task_id} 代码变更，可继续执行。`
            : `已记录 L${payload.line_number} 批注约束并打回至 Generator 重生成。`,
        );
      } catch (err) {
        setFeedback(`HITL 提交失败：${err.message}`);
      }
    },
    [runId, readonly, onDslUpdated],
  );

  const bb = localDsl?.blackboard;
  const fanoutState = localDsl?.fanout_state;
  const fanoutCompleted = Boolean(fanoutState?.completed || fanoutState?.execution_lane_count);
  const totalTasks = groups.reduce((s, g) => s + (g.tasks?.length ?? 0), 0);
  const doneTasks = groups.reduce((s, g) => s + workstreamProgress(g, run).complete, 0);
  const allCollapsed = groups.length > 0 && groups.every((g) => Boolean(collapsedNodes[g.id]));
  const fanCollapsed = collapsedNodes["BP-FANOUT"] !== false;

  return (
    <div className={`rf-shell dock-${dockPosition}${drawerOpen ? " drawer-open" : " drawer-closed"}${expanded ? " is-expanded" : ""}`}>
      <div className="rf-canvas-box">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onNodeDragStop={handleNodeDragStop}
          onConnect={handleConnect}
          onNodeClick={(_, node) => {
            if (node.parentId) {
              setSelectedBlueprintId("BP-FANOUT");
              setDrawerOpen(true);
            }
          }}
          fitView
          minZoom={0.35}
          maxZoom={1.8}
          deleteKeyCode={null}
        >
          <Background variant={BackgroundVariant.Dots} gap={18} size={1.25} color="#cbd5e1" />
          <Controls showInteractive />
          <MiniMap nodeStrokeWidth={3} zoomable pannable />

          <Panel position="top-left" className="rf-panel-tl">
            <div className="rf-legend-strip">
              <span><i className="rf-dot" data-status="waiting" />待处理</span>
              <span><i className="rf-dot" data-status="running" />运行中</span>
              <span><i className="rf-dot" data-status="done" />门禁通过</span>
              <span><i className="rf-dot" data-status="retrying" />自愈重试</span>
              <span><i className="rf-dot" data-status="awaiting_approval" />待审批</span>
              <span><i className="rf-dot" data-status="failed" />失败</span>
            </div>
            {bb ? (
              <details className="rf-blackboard-pill">
                <summary>
                  <span className="rf-engine-tag">{localDsl?.engine === "langgraph" ? "LangGraph" : "Engine"}</span>
                  <strong>Blackboard</strong>
                  <span>{bb.global_entities?.length || 0} 实体 · {bb.global_interfaces?.length || 0} 接口</span>
                  <span>{bb.git_state?.worktrees?.length || 0} Worktrees</span>
                  <span className={bb.hitl_constraint_count ? "has-hitl" : ""}>
                    约束 {bb.active_constraints?.length || 0}
                    {bb.hitl_constraint_count ? ` (HITL +${bb.hitl_constraint_count})` : ""}
                  </span>
                </summary>
                <div className="rf-blackboard-drop">
                  <div className="rf-lg-meta">
                    <span>Engine: <code>LangGraph StateGraph</code></span>
                    {fanoutState?.thread_id ? <span>Thread: <code>{fanoutState.thread_id}</code></span> : null}
                    {fanoutState?.checkpoint_id ? <span>Checkpoint: <code>{String(fanoutState.checkpoint_id).slice(0, 12)}</code></span> : null}
                  </div>
                  <p>{bb.design_summary}</p>
                  {bb.active_constraints?.length ? (
                    <ul>{bb.active_constraints.map((constraint, index) => <li key={index}>{typeof constraint === "string" ? constraint : [constraint?.task_id, constraint?.comment].filter(Boolean).join(" · ")}</li>)}</ul>
                  ) : null}
                  {fanoutState?.trace?.length ? (
                    <div className="rf-trace-list">
                      <strong>LangGraph 节点执行轨迹 ({fanoutState.trace.length})</strong>
                      <ul>
                        {fanoutState.trace.slice(-8).map((item, idx) => (
                          <li key={idx}>
                            <code>{item.node}</code> · {item.summary}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              </details>
            ) : null}
          </Panel>

          <Panel position="top-right" className="rf-panel-tr">
            {view === "packages" && fanoutCompleted && !readonly ? (
              <div className="rf-exec-controls">
                <span className="rf-exec-status" data-status={execStatus}>{execStatusLabel}</span>
                <button
                  type="button"
                  className="rf-exec-start"
                  disabled={!canStartExecution}
                  onClick={handleStartExecution}
                >
                  {execStatus === "paused" || execStatus === "awaiting_approval"
                    ? "▶ 继续执行"
                    : execStatus === "failed"
                      ? "▶ 重试执行"
                      : "▶ 启动并行沙箱执行"}
                </button>
                <button
                  type="button"
                  className="rf-exec-pause"
                  disabled={!canPauseExecution}
                  onClick={handlePauseExecution}
                >
                  ⏸ 暂停执行
                </button>
                {execError ? <span className="rf-exec-error" role="alert">{execError}</span> : null}
              </div>
            ) : null}
            {view === "blueprint" ? (
              fanoutCompleted ? (
                <>
                  <button
                    type="button"
                    className="rf-btn-secondary-fanout"
                    disabled={readonly || fanoutLoading}
                    onClick={handleTriggerFanout}
                  >
                    {fanoutLoading ? "重新扇出中…" : "↻ 重新解析并扇出"}
                  </button>
                  <button
                    type="button"
                    className="rf-btn-primary-fanout"
                    onClick={() => props.onChangeView?.("packages")}
                  >
                    进入 L2 实例追踪 →
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="rf-btn-primary-fanout"
                  disabled={readonly || fanoutLoading}
                  onClick={handleTriggerFanout}
                >
                  {fanoutLoading ? "LangGraph 扇出中…" : "⚡ 解析详细设计文档并动态扇出 → L2"}
                </button>
              )
            ) : null}
            <button
              type="button"
              onClick={() => {
                props.onChangeView?.("blueprint");
                setCreatingCustomNode(true);
                setDrawerOpen(true);
              }}
            >
              ＋ 自定义节点
            </button>
            <button type="button" onClick={handleCollapseAll}>
              {view === "blueprint" ? (fanCollapsed ? "展开循环子图" : "折叠循环子图") : (allCollapsed ? "全部展开" : "全部折叠")}
            </button>
            <button type="button" onClick={handleAutoLayout}>自动排布</button>
            <button type="button" onClick={() => setDrawerOpen((v) => !v)}>
              {drawerOpen ? "收起检视器" : "打开检视器"}
            </button>
          </Panel>

          <Panel position="bottom-left" className="rf-panel-bl">
            <div className="rf-kpi-pill">
              <span>任务 {doneTasks}/{totalTasks}</span>
              <span>·</span>
              <span>泳道 {groups.length}</span>
              <span>·</span>
              <span>依赖 {edgeList(plan?.tasks ?? []).length}</span>
              <span>·</span>
              <span>批次 {execution?.batches?.length ?? 0}</span>
              <span>·</span>
              <span>错误 {validation?.errors?.length ?? 0}</span>
            </div>
          </Panel>
        </ReactFlow>
      </div>

      {drawerOpen ? (
        <EngineeringInspector
          view={view}
          dsl={localDsl}
          groups={groups}
          run={run}
          runId={runId}
          batchIndexMap={batchIndexMap}
          selectedGroupId={selectedGroupId}
          selectedTaskId={selectedTaskId}
          selectedBlueprintId={selectedBlueprintId}
          creatingCustomNode={creatingCustomNode}
          readonly={readonly}
          feedback={feedback}
          dockPosition={dockPosition}
          onToggleDock={() => setDockPosition((p) => (p === "right" ? "bottom" : "right"))}
          onClose={() => setDrawerOpen(false)}
          onSelectGroup={(gid) => {
            setSelectedGroupId(gid);
            setSelectedTaskId(null);
            const found = groups.find((g) => g.id === gid);
            onSelectGroupScope?.(found ?? null);
          }}
          onSelectTask={(gid, tid) => {
            setSelectedGroupId(gid);
            setSelectedTaskId(tid);
          }}
          onSaveConfig={(nodeId, cfg) => persistPatch({ node_id: nodeId, config: cfg }, `已保存 ${nodeId} 配置到 DSL`)}
          onDeleteCustom={handleDeleteCustom}
          onCreateCustom={handleCreateCustom}
          onCancelCustom={() => setCreatingCustomNode(false)}
          onSubmitHitl={handleSubmitHitl}
        />
      ) : null}
    </div>
  );
}

export function OrchestrationApp(props) {
  return (
    <ReactFlowProvider>
      <FlowCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
