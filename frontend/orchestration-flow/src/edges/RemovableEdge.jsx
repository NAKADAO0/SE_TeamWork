import React from "react";
import { BaseEdge, EdgeLabelRenderer, getBezierPath } from "@xyflow/react";

export function RemovableEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  style,
  markerEnd,
  data,
}) {
  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const label = data?.label;
  const isCustom = Boolean(data?.custom);
  const tone = data?.tone || "main";

  return (
    <>
      <BaseEdge id={id} path={edgePath} markerEnd={markerEnd} style={style} />
      {label ? (
        <EdgeLabelRenderer>
          <div
            className={`rf-edge-label is-${tone}${isCustom ? " is-custom" : ""}`}
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: isCustom ? "all" : "none",
            }}
          >
            <span>{label}</span>
            {isCustom && data?.onRemove ? (
              <button
                type="button"
                className="rf-edge-del nodrag nopan"
                title="删除此自定义连线"
                onClick={(e) => {
                  e.stopPropagation();
                  data.onRemove();
                }}
              >
                ×
              </button>
            ) : null}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
}
