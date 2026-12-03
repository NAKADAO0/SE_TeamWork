import { MarkerType } from "@xyflow/react";

export function buildBlueprintGraph({
  dsl,
  positions = {},
  collapsedNodes = {},
  selectedBlueprintId,
  swimlanesCount = 0,
  fanoutState,
  fanoutLoading = false,
  onToggleCollapse,
  onSelectBlueprint,
  onTriggerFanout,
  onGoToL2,
  onRemoveCustomEdge,
}) {
  const bp = dsl?.blueprint;
  if (!bp) return { nodes: [], edges: [] };

  const fanOpen = collapsedNodes["BP-FANOUT"] === false;
  const xShift = fanOpen ? 370 : 0;
  const defaultCoords = {
    "BP-PARSE": { x: 40, y: 150 },
    "BP-CONTRACT": { x: 350, y: 150 },
    "BP-FANOUT": { x: 660, y: fanOpen ? 65 : 120 },
    "BP-INTEGRATE": { x: 1020 + xShift, y: 150 },
    "BP-HITL": { x: 1330 + xShift, y: 150 },
  };

  const nodes = [];
  let customIdx = 0;

  for (const node of bp.nodes ?? []) {
    const saved = positions[node.id];
    let pos = saved && typeof saved.x === "number" && typeof saved.y === "number"
      ? { x: saved.x, y: saved.y }
      : defaultCoords[node.id];

    if (!pos) {
      const col = customIdx % 3;
      const row = Math.floor(customIdx / 3);
      pos = { x: 350 + col * 330, y: 400 + row * 180 };
      customIdx++;
    }

    const isCompound = node.kind === "compound";
    const isCollapsed = isCompound ? collapsedNodes[node.id] !== false : false;

    nodes.push({
      id: node.id,
      type: "blueprintNode",
      position: pos,
      selected: node.id === selectedBlueprintId,
      style: isCompound && !isCollapsed ? { width: 650, height: 340 } : { width: 270 },
      data: {
        node,
        isCompound,
        isCollapsed,
        swimlanesCount,
        fanoutState,
        fanoutLoading,
        onToggleCollapse: () => onToggleCollapse?.(node.id),
        onSelect: () => onSelectBlueprint?.(node.id),
        onTriggerFanout,
        onGoToL2,
      },
    });

    if (isCompound && !isCollapsed) {
      const subNodes = node.subgraph_nodes ?? [
        { id: "SUB-CTX", primitive: "context", title: "上下文切片检索", summary: "读取契约与代码规范" },
        { id: "SUB-GEN", primitive: "generator", title: "模块代码与单测生成", summary: "生成业务接口与单元测试" },
        { id: "SUB-GATE", primitive: "verifier", title: "编译与单测门禁校验", summary: "构建、Lint 与覆盖率" },
        { id: "SUB-REFLECT", primitive: "reflection", title: "报错归因自愈循环", summary: "局部修复特定文件" },
      ];
      subNodes.forEach((sn, sIdx) => {
        const col = sIdx % 2;
        const row = Math.floor(sIdx / 2);
        nodes.push({
          id: sn.id,
          type: "subgraphStepNode",
          parentId: node.id,
          extent: "parent",
          draggable: true,
          position: { x: 24 + col * 310, y: 154 + row * 86 },
          style: { width: 280 },
          data: {
            step: sn,
            maxRetries: node.config?.max_retries ?? 3,
          },
        });
      });
    }
  }

  const edges = (bp.edges ?? []).map((edge, idx) => {
    const isReturn = edge.kind === "hitl_return";
    const isFan = edge.kind === "fanout" || edge.kind === "merge";
    const isCustom = Boolean(edge.custom);
    return {
      id: edge.id || `BP-E-${idx}-${edge.from}-${edge.to}`,
      source: edge.from,
      target: edge.to,
      type: "removableEdge",
      animated: isFan,
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color: isReturn ? "#d97706" : isCustom ? "#4f46e5" : isFan ? "#0f766e" : "#64748b",
      },
      style: {
        stroke: isReturn ? "#d97706" : isCustom ? "#4f46e5" : isFan ? "#0f766e" : "#94a3b8",
        strokeWidth: isFan || isReturn || isCustom ? 2 : 1.7,
        strokeDasharray: isReturn ? "6 4" : undefined,
      },
      data: {
        label: edge.label || "",
        custom: isCustom,
        edgeId: edge.id,
        tone: isReturn ? "return" : isCustom ? "custom" : isFan ? "fanout" : "main",
        onRemove: isCustom ? () => onRemoveCustomEdge?.(edge.id) : undefined,
      },
    };
  });

  if (fanOpen) {
    edges.push(
      {
        id: "SUB-E-1",
        source: "SUB-CTX",
        target: "SUB-GEN",
        animated: true,
        markerEnd: { type: MarkerType.ArrowClosed, color: "#0f766e" },
        style: { stroke: "#0f766e", strokeWidth: 1.6 },
        zIndex: 10,
      },
      {
        id: "SUB-E-2",
        source: "SUB-GEN",
        target: "SUB-GATE",
        animated: true,
        markerEnd: { type: MarkerType.ArrowClosed, color: "#4338ca" },
        style: { stroke: "#4338ca", strokeWidth: 1.6 },
        zIndex: 10,
      },
      {
        id: "SUB-E-3",
        source: "SUB-GATE",
        target: "SUB-REFLECT",
        markerEnd: { type: MarkerType.ArrowClosed, color: "#d97706" },
        style: { stroke: "#d97706", strokeWidth: 1.6, strokeDasharray: "4 3" },
        zIndex: 10,
      },
      {
        id: "SUB-E-4",
        source: "SUB-REFLECT",
        target: "SUB-GEN",
        label: "自愈重生成",
        markerEnd: { type: MarkerType.ArrowClosed, color: "#d97706" },
        style: { stroke: "#d97706", strokeWidth: 1.6, strokeDasharray: "4 3" },
        zIndex: 10,
      },
    );
  }

  return { nodes, edges };
}

export function buildSwimlaneGraph({
  groups = [],
  workstreamEdges = [],
  customEdges = [],
  dsl,
  run,
  batchIndexMap,
  positions = {},
  collapsedNodes = {},
  selectedGroupId,
  selectedTaskId,
  onSelectGroup,
  onSelectTask,
  onToggleCollapse,
  onRemoveCustomEdge,
}) {
  const laneMap = new Map((dsl?.swimlanes ?? []).map((l) => [l.id, l]));

  // 按依赖拓扑分层：layer 0 (基座) -> layer 1 (中间并行泳道) -> layer 2 (集成验收)
  const layers = new Map([[0, []], [1, []], [2, []]]);
  groups.forEach((grp, idx) => {
    const lane = laneMap.get(grp.id);
    let layer = typeof lane?.layer === "number" ? lane.layer : 1;
    if (!lane && groups.length >= 3) {
      if (idx === 0) layer = 0;
      else if (idx === groups.length - 1) layer = 2;
      else layer = 1;
    }
    const bucket = layers.get(layer) ?? layers.get(1);
    bucket.push(grp);
  });

  // 在没有人工保存坐标时，按拓扑分层自动排版（第 1 列若多于 3 个泳道则分为两列子网格，保证绝对不重叠）
  const defaultPos = {};
  const estHeight = (grp) => {
    if (collapsedNodes[grp.id]) return 155;
    const n = (grp.tasks ?? []).length;
    return 165 + Math.min(n, 6) * 34 + (n > 6 ? 26 : 0);
  };

  const layerX = { 0: 40, 1: 420, 2: 830 };
  const midBucket = layers.get(1) ?? [];
  if (midBucket.length > 3) {
    layerX[2] = 1200;
  }

  for (const [layerIdx, bucket] of layers.entries()) {
    if (!bucket.length) continue;
    if (layerIdx === 1 && bucket.length > 3) {
      // 两列分排中间并行泳道
      const colY = [40, 40];
      bucket.forEach((grp, i) => {
        const subCol = i % 2;
        defaultPos[grp.id] = { x: layerX[1] + subCol * 370, y: colY[subCol] };
        colY[subCol] += estHeight(grp) + 34;
      });
    } else {
      let curY = layerIdx === 1 ? 40 : 180;
      for (const grp of bucket) {
        defaultPos[grp.id] = { x: layerX[layerIdx] ?? 420, y: curY };
        curY += estHeight(grp) + 36;
      }
    }
  }

  const nodes = groups.map((group, idx) => {
    const lane = laneMap.get(group.id);
    const saved = positions[group.id];
    const pos = saved && typeof saved.x === "number" && typeof saved.y === "number"
      ? { x: saved.x, y: saved.y }
      : defaultPos[group.id] ?? { x: 40 + (idx % 3) * 360, y: 40 + Math.floor(idx / 3) * 280 };

    return {
      id: group.id,
      type: "swimlaneNode",
      position: pos,
      selected: group.id === selectedGroupId,
      style: { width: collapsedNodes[group.id] ? 290 : 330 },
      data: {
        index: idx,
        group,
        lane,
        run,
        batchIndexMap,
        isCollapsed: Boolean(collapsedNodes[group.id]),
        isSelected: group.id === selectedGroupId,
        selectedTaskId,
        onSelectGroup: () => onSelectGroup?.(group.id),
        onSelectTask: (taskId) => onSelectTask?.(group.id, taskId),
        onToggleCollapse: () => onToggleCollapse?.(group.id),
      },
    };
  });

  const groupIds = new Set(groups.map((g) => g.id));
  const edges = [];

  for (const edge of workstreamEdges) {
    if (!groupIds.has(edge.from) || !groupIds.has(edge.to)) continue;
    const active = selectedGroupId && (edge.from === selectedGroupId || edge.to === selectedGroupId);
    edges.push({
      id: `WS-E-${edge.from}-${edge.to}`,
      source: edge.from,
      target: edge.to,
      type: "removableEdge",
      animated: Boolean(active),
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color: active ? "#155e75" : "#0f766e",
      },
      style: {
        stroke: active ? "#155e75" : "#0f766e",
        strokeWidth: active ? 2.4 : 1.75,
        opacity: active ? 1 : 0.78,
      },
      data: {
        label: `依赖 ${edge.dependencies?.length || 1} 项`,
        custom: false,
        tone: active ? "active" : "fanout",
      },
    });
  }

  for (const edge of customEdges) {
    if (!groupIds.has(edge.from) || !groupIds.has(edge.to)) continue;
    edges.push({
      id: edge.id || `CE-${edge.from}-${edge.to}`,
      source: edge.from,
      target: edge.to,
      type: "removableEdge",
      markerEnd: { type: MarkerType.ArrowClosed, color: "#4f46e5" },
      style: { stroke: "#4f46e5", strokeWidth: 2 },
      data: {
        label: edge.label || "自定义连线",
        custom: true,
        edgeId: edge.id,
        tone: "custom",
        onRemove: () => onRemoveCustomEdge?.(edge.id),
      },
    });
  }

  return { nodes, edges };
}
