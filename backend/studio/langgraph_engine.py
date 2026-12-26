"""LangGraph-based orchestration state machine and batch execution engine."""
from __future__ import annotations

import copy
import atexit
import operator
import os
import threading
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from typing_extensions import TypedDict

from .documents import _load_plan_bundle, _product_name
from .orchestration_dsl import (
    _build_task_inspector,
    _derive_workstreams,
    _slug,
    _task_primitive,
)
from ..local_state import state_dir


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merge_lanes(
    existing: list[dict[str, Any]] | None,
    incoming: Any,
) -> list[dict[str, Any]]:
    if isinstance(incoming, dict) and incoming.get("__reset__"):
        return []
    base = list(existing or [])
    if not incoming:
        return base
    items = incoming if isinstance(incoming, list) else [incoming]
    by_id = {lane.get("id"): idx for idx, lane in enumerate(base) if isinstance(lane, dict) and lane.get("id")}
    for item in items:
        if not isinstance(item, dict):
            continue
        lid = item.get("id")
        if lid and lid in by_id:
            base[by_id[lid]] = copy.deepcopy(item)
        else:
            if lid:
                by_id[lid] = len(base)
            base.append(copy.deepcopy(item))
    return base


def _merge_trace(
    existing: list[dict[str, Any]] | None,
    incoming: Any,
) -> list[dict[str, Any]]:
    if isinstance(incoming, dict) and incoming.get("__reset__"):
        return []
    base = list(existing or [])
    if not incoming:
        return base
    items = incoming if isinstance(incoming, list) else [incoming]
    base.extend(copy.deepcopy(item) for item in items if isinstance(item, dict))
    return base[-80:]


class OrchestrationGraphState(TypedDict, total=False):
    run_id: str
    product: str
    source: str
    spec: dict[str, Any]
    detailed_design: dict[str, Any]
    plan: dict[str, Any]
    review_gates: dict[str, Any]
    blueprint_config: dict[str, dict[str, Any]]
    hitl_comments: list[dict[str, Any]]
    hitl_edits: dict[str, str]
    hitl_entry: dict[str, Any] | None
    target_workstream_id: str | None
    blackboard: dict[str, Any]
    workstreams: list[dict[str, Any]]
    fanout_lanes: Annotated[list[dict[str, Any]], _merge_lanes]
    trace: Annotated[list[dict[str, Any]], _merge_trace]
    integration_report: dict[str, Any]


class ModuleWorkerInput(TypedDict, total=False):
    workstream: dict[str, Any]
    tasks_by_id: dict[str, dict[str, Any]]
    detailed_design: dict[str, Any]
    blueprint_config: dict[str, dict[str, Any]]
    hitl_comments: list[dict[str, Any]]
    hitl_edits: dict[str, str]
    hitl_entry: dict[str, Any] | None
    review_gates: dict[str, Any]


class BatchGraphState(TypedDict, total=False):
    run_id: str
    batch_index: int
    callback_id: str
    mode: str
    batch: list[str]
    nodes: dict[str, dict[str, Any]]
    human_notes: list[str]
    task_results: Annotated[list[dict[str, Any]], operator.add]
    trace: Annotated[list[dict[str, Any]], operator.add]
    ordered_ids: list[str]


class BatchTaskInput(TypedDict, total=False):
    tid: str
    mode: str
    node: dict[str, Any]
    human_notes: list[str]
    callback_id: str
    batch_index: int


def _parse_design_doc(state: OrchestrationGraphState) -> dict[str, Any]:
    spec = state.get("spec") or {}
    detailed_design = state.get("detailed_design") or {}
    plan = state.get("plan") or {}
    product = state.get("product") or _product_name(
        {"spec": spec, "source": state.get("source", "")}
    )
    hitl_comments = list(state.get("hitl_comments") or [])

    workstreams = _derive_workstreams(plan, spec) if plan.get("tasks") else []
    entities = [
        e.get("name") for e in (detailed_design.get("entities") or []) if isinstance(e, dict) and e.get("name")
    ]
    interfaces = [
        f"{i.get('name', '')} ({i.get('path', '')})"
        for i in (detailed_design.get("interfaces") or [])
        if isinstance(i, dict)
    ]
    base_constraints = [
        con.get("detail") if isinstance(con, dict) else str(con)
        for con in (spec.get("constraints") or [])
        if (con.get("detail") if isinstance(con, dict) else con)
    ]
    hitl_constraints = [
        f"[{c.get('task_id')} · {c.get('file_path')}:L{c.get('line_number')}] {c.get('comment')}"
        for c in hitl_comments
        if c.get("action") == "request_changes" and c.get("comment")
    ]

    blackboard = {
        "engine": "langgraph",
        "product": product,
        "design_summary": detailed_design.get("summary")
        or (spec.get("scope") or {}).get("goal")
        or state.get("source", ""),
        "global_entities": entities,
        "global_interfaces": interfaces,
        "active_constraints": base_constraints + hitl_constraints,
        "hitl_constraint_count": len(hitl_constraints),
    }

    target_ws = state.get("target_workstream_id")
    trace_entry = {
        "node": "parse_design_doc",
        "blueprint_id": "BP-PARSE",
        "primitive": "context",
        "status": "done",
        "summary": (
            f"解析《{product} 详细设计说明书》：{len(entities)} 实体、{len(interfaces)} 接口，识别 {len(workstreams)} 个业务模块工作包。"
            if not target_ws
            else f"定位模块 {target_ws} 上下文与最新 Blackboard 约束（共 {len(hitl_constraints)} 条 HITL 约束）。"
        ),
        "at": _now_iso(),
    }

    updates: dict[str, Any] = {
        "product": product,
        "blackboard": blackboard,
        "workstreams": workstreams,
        "trace": [trace_entry],
    }
    if not target_ws:
        updates["fanout_lanes"] = {"__reset__": True}
    return updates


def _generate_contracts(state: OrchestrationGraphState) -> dict[str, Any]:
    blackboard = copy.deepcopy(state.get("blackboard") or {})
    entities = list(blackboard.get("global_entities") or [])
    interfaces = list(blackboard.get("global_interfaces") or [])
    contracts = [
        *[f"schema://{_slug(name)}" for name in entities],
        *[f"api://{_slug(iface)}" for iface in interfaces],
    ]
    if not contracts:
        contracts = ["schema://core-baseline", "api://health-check"]
    blackboard["contracts"] = contracts

    trace_entry = {
        "node": "generate_contracts",
        "blueprint_id": "BP-CONTRACT",
        "primitive": "generator",
        "status": "done",
        "summary": f"已生成 {len(contracts)} 项全局 DTO/API/Migration 契约基座并写入 Blackboard。",
        "at": _now_iso(),
    }
    return {"blackboard": blackboard, "trace": [trace_entry]}


def _route_dynamic_fanout(state: OrchestrationGraphState) -> list[Send] | str:
    workstreams = list(state.get("workstreams") or [])
    if not workstreams:
        return "integrate_gate"

    target_ws = state.get("target_workstream_id")
    selected = (
        [ws for ws in workstreams if ws.get("id") == target_ws]
        if target_ws
        else workstreams
    )
    if not selected:
        selected = workstreams

    plan = state.get("plan") or {}
    tasks_by_id = {
        t["id"]: t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")
    }
    return [
        Send(
            "module_sandbox_worker",
            {
                "workstream": ws,
                "tasks_by_id": tasks_by_id,
                "detailed_design": state.get("detailed_design") or {},
                "blueprint_config": state.get("blueprint_config") or {},
                "hitl_comments": list(state.get("hitl_comments") or []),
                "hitl_edits": dict(state.get("hitl_edits") or {}),
                "hitl_entry": state.get("hitl_entry"),
                "review_gates": state.get("review_gates") or {},
            },
        )
        for ws in selected
    ]


def _module_sandbox_worker(payload: ModuleWorkerInput) -> dict[str, Any]:
    ws = payload.get("workstream") or {}
    gid = str(ws.get("id") or "WP")
    gslug = _slug(gid)
    tasks_by_id = payload.get("tasks_by_id") or {}
    detailed_design = payload.get("detailed_design") or {}
    bp_cfg = (payload.get("blueprint_config") or {}).get("BP-FANOUT") or {}
    max_retries = int(bp_cfg.get("max_retries", 3) or 3)
    coverage_threshold = int(bp_cfg.get("coverage_threshold", 80) or 80)
    verify_cmd = str(bp_cfg.get("verify_command") or "python -m pytest -q && npm test")

    hitl_comments = list(payload.get("hitl_comments") or [])
    hitl_edits = dict(payload.get("hitl_edits") or {})
    hitl_entry = payload.get("hitl_entry")
    review_gates = payload.get("review_gates") or {}

    lane_tasks: list[dict[str, Any]] = []
    for tid in ws.get("task_ids") or []:
        task = tasks_by_id.get(tid)
        if not task:
            continue
        insp = _build_task_inspector(
            task,
            gid,
            detailed_design,
            hitl_comments,
            hitl_edits,
            max_retries,
        )
        extra_logs: list[dict[str, str]] = [
            {
                "level": "info",
                "text": (
                    f"\u001b[36m[LangGraph Send]\u001b[0m 泳道 {gid} 已在隔离沙箱 wt/{gslug} "
                    f"仅预览门禁配置 `{verify_cmd}`（阈值 ≥ {coverage_threshold}%）；未执行命令"
                ),
            }
        ]
        if hitl_entry and hitl_entry.get("task_id") == tid:
            if hitl_entry.get("action") == "request_changes":
                extra_logs.append(
                    {
                        "level": "warn",
                        "text": (
                            f"\u001b[33m[LangGraph Reflection]\u001b[0m 捕获 L{hitl_entry.get('line_number', 1)} "
                            f"批注约束，条件边回流重新生成 {tid} 产物"
                        ),
                    }
                )
            else:
                extra_logs.append(
                    {
                        "level": "pass",
                        "text": f"\u001b[32m[LangGraph HITL]\u001b[0m 已确认放行 {tid} 变更并写入检查点。",
                    }
                )
        insp["logs"] = [*insp.get("logs", []), *extra_logs]
        lane_tasks.append(insp)

    has_rework = any(t.get("hitl_status") == "changes_requested" for t in lane_tasks)
    merge_status = (
        "blocked_hitl"
        if has_rework
        else ("merged" if review_gates.get("downstream_ready") else "isolated_ready")
    )
    sandbox = {
        "worktree": f"wt/{gslug}",
        "branch": f"feat/{gslug}",
        "isolation": "git-worktree",
        "merge_status": merge_status,
    }
    primitives = [t.get("primitive") or _task_primitive(tasks_by_id.get(t["id"], {})) for t in lane_tasks]
    if primitives and all(p == "context" for p in primitives):
        layer = 0
    elif primitives and all(p == "verifier" for p in primitives):
        layer = 2
    else:
        layer = 1

    lane_obj = {
        "id": gid,
        "title": ws.get("title", gid),
        "summary": ws.get("summary", ""),
        "layer": layer,
        "sandbox": sandbox,
        "tasks": lane_tasks,
    }
    trace_entry = {
        "node": "module_sandbox_worker",
        "blueprint_id": "BP-FANOUT",
        "primitive": "generator",
        "workstream_id": gid,
        "status": "retrying" if has_rework else "done",
        "summary": (
            f"泳道 {gid}（{ws.get('title', gid)}）沙箱执行完成：{len(lane_tasks)} 个任务 · 门禁状态 {merge_status}。"
        ),
        "at": _now_iso(),
    }
    return {"fanout_lanes": [lane_obj], "trace": [trace_entry]}


def _integrate_gate(state: OrchestrationGraphState) -> dict[str, Any]:
    lanes = list(state.get("fanout_lanes") or [])
    total_tasks = sum(len(l.get("tasks") or []) for l in lanes)
    blocked_lanes = [l["id"] for l in lanes if (l.get("sandbox") or {}).get("merge_status") == "blocked_hitl"]
    bp_cfg = (state.get("blueprint_config") or {}).get("BP-INTEGRATE") or {}
    coverage_threshold = int(bp_cfg.get("coverage_threshold", 80) or 80)

    report = {
        "lane_count": len(lanes),
        "task_count": total_tasks,
        "conflicts": 0,
        "blocked_lanes": blocked_lanes,
        "coverage_threshold": coverage_threshold,
        "coverage_estimated": None,
        "execution_kind": "planning_preview",
        "passed": len(blocked_lanes) == 0,
    }
    trace_entry = {
        "node": "integrate_gate",
        "blueprint_id": "BP-INTEGRATE",
        "primitive": "verifier",
        "status": "done" if report["passed"] else "retrying",
        "summary": (
            f"编排预览汇合 {len(lanes)} 条泳道 / {total_tasks} 任务；尚未执行真实测试，请调用 orchestration-execute。"
        ),
        "at": _now_iso(),
    }
    return {"integration_report": report, "trace": [trace_entry]}


def _hitl_review_gate(state: OrchestrationGraphState) -> dict[str, Any]:
    comments = list(state.get("hitl_comments") or [])
    rework_cnt = sum(1 for c in comments if c.get("action") == "request_changes")
    approve_cnt = sum(1 for c in comments if c.get("action") == "approve")
    status = "retrying" if rework_cnt and not approve_cnt else ("done" if approve_cnt else "awaiting_approval")
    trace_entry = {
        "node": "hitl_review_gate",
        "blueprint_id": "BP-HITL",
        "primitive": "hitl",
        "status": status,
        "summary": f"HITL 检查点就绪：待重生成批注 {rework_cnt} 条，已放行 {approve_cnt} 条。",
        "at": _now_iso(),
    }
    return {"trace": [trace_entry]}


def _dispatch_batch(state: BatchGraphState) -> dict[str, Any]:
    batch = list(state.get("batch") or [])
    return {
        "ordered_ids": batch,
        "trace": [{"node": "dispatch_batch", "batch_index": state.get("batch_index", 0), "count": len(batch)}],
    }


def _route_batch_tasks(state: BatchGraphState) -> list[Send] | str:
    batch = list(state.get("batch") or [])
    if not batch:
        return "collect_batch"
    nodes = state.get("nodes") or {}
    return [
        Send(
            "execute_task_node",
            {
                "tid": tid,
                "mode": state.get("mode") or "demo",
                "node": nodes.get(tid) or {},
                "human_notes": list(state.get("human_notes") or []),
                "callback_id": state.get("callback_id") or "",
                "batch_index": state.get("batch_index", 0),
            },
        )
        for tid in batch
    ]


class LangGraphOrchestrator:
    """LangGraph StateGraph engine powering SE Studio orchestration and batch execution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._batch_lock = threading.Lock()
        folder = state_dir()
        if os.getenv("STUDIO_CHAT_SANDBOX") == "1":
            folder = folder / 'chat-sandbox' / 'state'
        path = folder / 'langgraph_projection_checkpoints.sqlite3'
        path.parent.mkdir(parents=True, exist_ok=True)
        self._checkpoint_connection = sqlite3.connect(path, check_same_thread=False)
        atexit.register(self._checkpoint_connection.close)
        self._checkpointer = SqliteSaver(self._checkpoint_connection)
        self._batch_checkpointer = self._checkpointer
        self._task_runners: dict[str, Any] = {}
        self._orchestration_graph = self._build_orchestration_graph()
        self._batch_graph = self._build_batch_graph()

    def _build_orchestration_graph(self):
        builder = StateGraph(OrchestrationGraphState)
        builder.add_node("parse_design_doc", _parse_design_doc)
        builder.add_node("generate_contracts", _generate_contracts)
        builder.add_node("module_sandbox_worker", _module_sandbox_worker)
        builder.add_node("integrate_gate", _integrate_gate)
        builder.add_node("hitl_review_gate", _hitl_review_gate)

        builder.add_edge(START, "parse_design_doc")
        builder.add_edge("parse_design_doc", "generate_contracts")
        builder.add_conditional_edges(
            "generate_contracts",
            _route_dynamic_fanout,
            ["module_sandbox_worker", "integrate_gate"],
        )
        builder.add_edge("module_sandbox_worker", "integrate_gate")
        builder.add_edge("integrate_gate", "hitl_review_gate")
        builder.add_edge("hitl_review_gate", END)
        return builder.compile(checkpointer=self._checkpointer)

    def _build_batch_graph(self):
        orchestrator = self

        def execute_task_node(payload: BatchTaskInput) -> dict[str, Any]:
            cb_id = payload.get("callback_id") or ""
            runner = orchestrator._task_runners.get(cb_id)
            if runner is None:
                raise RuntimeError("LangGraph batch task runner is not registered")
            tid = payload["tid"]
            result_entry, contents = runner(
                payload.get("mode") or "demo",
                tid,
                payload.get("node") or {},
                list(payload.get("human_notes") or []),
            )
            return {
                "task_results": [{"tid": tid, "result": result_entry, "contents": contents}],
                "trace": [{"node": "execute_task_node", "tid": tid, "batch_index": payload.get("batch_index", 0)}],
            }

        def collect_batch(state: BatchGraphState) -> dict[str, Any]:
            return {
                "trace": [
                    {
                        "node": "collect_batch",
                        "batch_index": state.get("batch_index", 0),
                        "collected": len(state.get("task_results") or []),
                    }
                ]
            }

        builder = StateGraph(BatchGraphState)
        builder.add_node("dispatch_batch", _dispatch_batch)
        builder.add_node("execute_task_node", execute_task_node)
        builder.add_node("collect_batch", collect_batch)

        builder.add_edge(START, "dispatch_batch")
        builder.add_conditional_edges(
            "dispatch_batch",
            _route_batch_tasks,
            ["execute_task_node", "collect_batch"],
        )
        builder.add_edge("execute_task_node", "collect_batch")
        builder.add_edge("collect_batch", END)
        return builder.compile(checkpointer=self._batch_checkpointer)

    def _base_graph_input(self, state: dict[str, Any], store: Any = None) -> dict[str, Any]:
        bundle = _load_plan_bundle(state, store)
        return {
            "run_id": str(state.get("id") or "run"),
            "product": _product_name(state),
            "source": str(state.get("source") or ""),
            "spec": copy.deepcopy(state.get("spec") or {}),
            "detailed_design": copy.deepcopy(state.get("detailed_design") or {}),
            "plan": copy.deepcopy(bundle.get("plan") or {}),
            "review_gates": copy.deepcopy(bundle.get("review_gates") or {}),
            "blueprint_config": copy.deepcopy(state.get("orchestration_config") or {}),
            "hitl_comments": copy.deepcopy(list(state.get("hitl_comments") or [])),
            "hitl_edits": copy.deepcopy(dict(state.get("hitl_edits") or {})),
        }

    def run_fanout(self, state: dict[str, Any], store: Any = None) -> dict[str, Any]:
        """Execute full L1 document parsing -> contract generation -> dynamic Send fan-out."""
        run_id = str(state.get("id") or "run")
        thread_id = f"lg-{run_id}"
        config = {"configurable": {"thread_id": thread_id}}
        graph_input = {
            **self._base_graph_input(state, store),
            "hitl_entry": None,
            "target_workstream_id": None,
            "trace": {"__reset__": True},
        }
        with self._lock:
            result = self._orchestration_graph.invoke(graph_input, config=config)
            snap = self._orchestration_graph.get_state(config)

        checkpoint_id = (snap.config.get("configurable") or {}).get("checkpoint_id") or uuid4().hex[:12]
        lanes = list(result.get("fanout_lanes") or [])
        trace = list(result.get("trace") or [])
        nodes_executed: list[str] = []
        for item in trace:
            n = item.get("node")
            if n and n not in nodes_executed:
                nodes_executed.append(n)

        return {
            "engine": "langgraph",
            "completed": True,
            "triggered_at": _now_iso(),
            "thread_id": thread_id,
            "checkpoint_id": str(checkpoint_id),
            "fanout_count": len(lanes),
            "nodes_executed": nodes_executed,
            "trace": trace,
            "integration_report": result.get("integration_report") or {},
            "blackboard_contracts": list((result.get("blackboard") or {}).get("contracts") or []),
            "lane_snapshots": {lane["id"]: lane for lane in lanes if lane.get("id")},
        }

    def run_hitl_regenerate(
        self,
        state: dict[str, Any],
        store: Any,
        hitl_entry: dict[str, Any],
        edited_code: str | None = None,
    ) -> dict[str, Any]:
        """Trigger targeted LangGraph regeneration for the workstream owning the HITL task."""
        base_input = self._base_graph_input(state, store)
        task_id = str(hitl_entry.get("task_id") or "")
        workstreams = _derive_workstreams(base_input["plan"], base_input["spec"]) if base_input["plan"].get("tasks") else []
        target_ws = next(
            (ws["id"] for ws in workstreams if task_id in (ws.get("task_ids") or [])),
            None,
        )
        run_id = str(state.get("id") or "run")
        thread_id = f"lg-{run_id}"
        config = {"configurable": {"thread_id": thread_id}}
        prev_lg = copy.deepcopy(state.get("langgraph_fanout") or {})

        if edited_code is not None and edited_code.strip():
            base_input["hitl_edits"][task_id] = edited_code

        graph_input = {
            **base_input,
            "hitl_entry": copy.deepcopy(hitl_entry),
            "target_workstream_id": target_ws,
        }
        with self._lock:
            result = self._orchestration_graph.invoke(graph_input, config=config)
            snap = self._orchestration_graph.get_state(config)

        checkpoint_id = (snap.config.get("configurable") or {}).get("checkpoint_id") or uuid4().hex[:12]
        lanes = list(result.get("fanout_lanes") or [])
        trace = list(result.get("trace") or [])
        nodes_executed: list[str] = []
        for item in trace:
            n = item.get("node")
            if n and n not in nodes_executed:
                nodes_executed.append(n)

        merged_snapshots = dict(prev_lg.get("lane_snapshots") or {})
        for lane in lanes:
            if lane.get("id"):
                merged_snapshots[lane["id"]] = lane

        return {
            "engine": "langgraph",
            "completed": bool(prev_lg.get("completed", True)),
            "triggered_at": prev_lg.get("triggered_at") or _now_iso(),
            "last_hitl_at": _now_iso(),
            "thread_id": thread_id,
            "checkpoint_id": str(checkpoint_id),
            "fanout_count": max(int(prev_lg.get("fanout_count") or 0), len(merged_snapshots)),
            "nodes_executed": nodes_executed,
            "trace": trace[-30:],
            "integration_report": result.get("integration_report") or prev_lg.get("integration_report") or {},
            "blackboard_contracts": list((result.get("blackboard") or {}).get("contracts") or prev_lg.get("blackboard_contracts") or []),
            "lane_snapshots": merged_snapshots,
        }

    def execute_batch(
        self,
        run_id: str,
        batch_index: int,
        batch: list[str],
        nodes: dict[str, dict[str, Any]],
        mode: str,
        human_notes: list[str],
        task_runner: Any,
    ) -> dict[str, Any]:
        """Run one execution batch through a LangGraph Send fan-out graph."""
        callback_id = f"cb-{run_id}-{batch_index}-{uuid4().hex[:8]}"
        thread_id = f"exec-{run_id}-b{batch_index}"
        config = {"configurable": {"thread_id": thread_id}}
        with self._batch_lock:
            self._task_runners[callback_id] = task_runner
            try:
                result = self._batch_graph.invoke(
                    {
                        "run_id": run_id,
                        "batch_index": batch_index,
                        "callback_id": callback_id,
                        "mode": mode,
                        "batch": list(batch),
                        "nodes": copy.deepcopy(nodes),
                        "human_notes": list(human_notes),
                        "task_results": [],
                        "trace": [],
                    },
                    config=config,
                )
                snap = self._batch_graph.get_state(config)
            finally:
                self._task_runners.pop(callback_id, None)

        by_tid = {
            item["tid"]: (item["result"], item["contents"])
            for item in (result.get("task_results") or [])
            if isinstance(item, dict) and item.get("tid")
        }
        ordered_outputs = [(tid, by_tid[tid]) for tid in batch if tid in by_tid]
        checkpoint_id = (snap.config.get("configurable") or {}).get("checkpoint_id") or uuid4().hex[:12]
        return {
            "outputs": ordered_outputs,
            "thread_id": thread_id,
            "checkpoint_id": str(checkpoint_id),
            "trace": list(result.get("trace") or []),
        }


LANGGRAPH_ENGINE = LangGraphOrchestrator()
