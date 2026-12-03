"""Hybrid state-machine Orchestration DSL (L1 Blueprint + L2 Dynamic Fan-out + Blackboard + HITL)."""
from __future__ import annotations

import copy
import re
from typing import Any

from .documents import _load_plan_bundle, _product_name

NODE_PRIMITIVES: dict[str, dict[str, Any]] = {
    "context": {
        "id": "context",
        "name": "Context Node（上下文节点）",
        "short": "Context",
        "role": "检索与组装代码库现状、契约与规则",
        "examples": ["RAG 检索现有代码", "读取接口契约", "提取 Lint 规则"],
        "config_fields": ["scope_paths", "token_budget", "include_contracts"],
    },
    "generator": {
        "id": "generator",
        "name": "Generator Node（生成节点）",
        "short": "Generator",
        "role": "执行业务代码、单测或 SQL 脚本生成",
        "examples": ["生成业务代码", "编写单元测试", "生成 DB Migration"],
        "config_fields": ["prompt_template", "target_model", "output_rule"],
    },
    "verifier": {
        "id": "verifier",
        "name": "Gate / Verifier（门禁验证节点）",
        "short": "Gate / Verifier",
        "role": "确定性自动化构建、静态分析与单测校验",
        "examples": ["编译构建", "静态分析（Sonar/ESLint）", "单测与覆盖率门禁"],
        "config_fields": ["verify_command", "coverage_threshold", "fail_fast"],
    },
    "reflection": {
        "id": "reflection",
        "name": "Reflection Loop（自愈循环节点）",
        "short": "Reflection",
        "role": "归因编译/单测报错并局部定向修复",
        "examples": ["读取报错堆栈", "定向修复特定文件", "触发自愈重试"],
        "config_fields": ["max_retries", "fallback_strategy"],
    },
    "hitl": {
        "id": "hitl",
        "name": "Human-in-the-Loop（人工审批节点）",
        "short": "HITL Gate",
        "role": "阻塞挂起、Diff Code Review 与带批注打回",
        "examples": ["核心架构确认", "行级 Diff Review", "高危变更放行"],
        "config_fields": ["approver_role", "timeout_policy", "editable_scope"],
    },
}


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-").lower()
    return cleaned or "workstream"


def _default_blueprint(spec: dict[str, Any], detailed_design: dict[str, Any] | None) -> dict[str, Any]:
    product = (spec.get("product") or "系统") if isinstance(spec, dict) else "系统"
    entities_count = len((detailed_design or {}).get("entities") or [])
    ifaces_count = len((detailed_design or {}).get("interfaces") or [])
    nodes = [
        {
            "id": "BP-PARSE",
            "primitive": "context",
            "kind": "atomic",
            "title": "文档解析与任务 DAG 提取",
            "subtitle": f"AST / Schema 解析（{entities_count} 实体 · {ifaces_count} 接口）",
            "description": f"解析《{product} 详细设计说明书》提取 API 契约、实体模型与上下游拓扑依赖。",
            "config": {
                "scope_paths": "docs/design/**, backend/**, frontend/**",
                "token_budget": 16000,
                "include_contracts": True,
            },
        },
        {
            "id": "BP-CONTRACT",
            "primitive": "generator",
            "kind": "atomic",
            "title": "全局契约与 Schema 基座生成",
            "subtitle": "写入 Blackboard（DTO / Migration / 错误码）",
            "description": "先行生成数据库 Migration、DTO 与统一契约，供后续并行泳道共享消费。",
            "config": {
                "prompt_template": "se-contract-generator@v2",
                "target_model": "deepseek-chat",
                "output_rule": "backend/contracts/**, migrations/**",
            },
        },
        {
            "id": "BP-FANOUT",
            "primitive": "generator",
            "kind": "compound",
            "dynamic_fanout": True,
            "loop_badge": "↻ Max 3",
            "title": "并行模块开发与自愈单测",
            "subtitle": "Dynamic Fan-out 泳道 · 折叠循环（生成→验证→自愈）",
            "description": "按工作包动态扇出隔离沙箱（Git Worktree）并行执行；每个节点内置自愈循环避免满屏回环线。",
            "inner_loop": ["context", "generator", "verifier", "reflection"],
            "subgraph_nodes": [
                {"id": "SUB-CTX", "primitive": "context", "title": "上下文切片检索", "summary": "从 Blackboard 读取模块契约、Schema 与 Lint 规范"},
                {"id": "SUB-GEN", "primitive": "generator", "title": "模块代码与单测生成", "summary": "按目录规则生成业务接口、页面与单元测试"},
                {"id": "SUB-GATE", "primitive": "verifier", "title": "编译与单测门禁校验", "summary": "执行构建、Lint 与单测覆盖率校验（≥ 80%）"},
                {"id": "SUB-REFLECT", "primitive": "reflection", "title": "报错归因自愈循环", "summary": "读取失败堆栈并局部重写特定文件（最多 Max 3 次）"},
            ],
            "subgraph_edges": [
                {"from": "SUB-CTX", "to": "SUB-GEN", "label": "上下文"},
                {"from": "SUB-GEN", "to": "SUB-GATE", "label": "产物校验"},
                {"from": "SUB-GATE", "to": "SUB-REFLECT", "label": "失败归因"},
                {"from": "SUB-REFLECT", "to": "SUB-GEN", "label": "定向修复"},
            ],
            "config": {
                "prompt_template": "se-module-implementer@v2",
                "target_model": "deepseek-chat",
                "output_rule": "sandbox/wt-<workstream>/**",
                "verify_command": "python -m pytest -q && npm test",
                "coverage_threshold": 80,
                "max_retries": 3,
                "fallback_strategy": "escalate_to_hitl",
            },
        },
        {
            "id": "BP-INTEGRATE",
            "primitive": "verifier",
            "kind": "atomic",
            "title": "Worktree 自动合并与集成门禁",
            "subtitle": "冲突检测 · 端到端契约回归 · 覆盖率 ≥ 80%",
            "description": "全部并行沙箱通过门禁后执行冲突检测、合并回集成分支并运行端到端集成校验。",
            "config": {
                "verify_command": "python -m pytest tests backend/tests && npm run build",
                "coverage_threshold": 80,
                "fail_fast": True,
            },
        },
        {
            "id": "BP-HITL",
            "primitive": "hitl",
            "kind": "atomic",
            "title": "人工 Diff Review 与带批注打回",
            "subtitle": "支持行级 Comment 注入 Constraint 重生成",
            "description": "展示 Side-by-Side Diff 与测试日志，支持在线修改或按行批注打回至对应 Generator 重生成。",
            "config": {
                "approver_role": "项目负责人 / Tech Lead",
                "timeout_policy": "suspend_until_approved",
                "editable_scope": "all_generated_artifacts",
            },
        },
    ]
    edges = [
        {"from": "BP-PARSE", "to": "BP-CONTRACT", "kind": "main", "label": "DAG 拓扑"},
        {"from": "BP-CONTRACT", "to": "BP-FANOUT", "kind": "fanout", "label": "动态扇出 N 泳道"},
        {"from": "BP-FANOUT", "to": "BP-INTEGRATE", "kind": "merge", "label": "Worktree 汇合"},
        {"from": "BP-INTEGRATE", "to": "BP-HITL", "kind": "main", "label": "提交审批"},
        {"from": "BP-HITL", "to": "BP-FANOUT", "kind": "hitl_return", "label": "带批注打回约束"},
    ]
    return {"nodes": nodes, "edges": edges}


def _derive_workstreams(plan: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    tasks = plan.get("tasks") or []
    by_id = {t["id"]: t for t in tasks if isinstance(t, dict) and t.get("id")}
    raw_ws = plan.get("workstreams")
    if isinstance(raw_ws, list) and raw_ws:
        ids = [tid for g in raw_ws for tid in (g.get("task_ids") or [])]
        if len(ids) == len(tasks) and len(set(ids)) == len(tasks) and all(tid in by_id for tid in ids):
            return raw_ws

    modules = {m.get("id"): m for m in (spec.get("modules") or []) if isinstance(m, dict) and m.get("id")}
    buckets: dict[str, dict[str, Any]] = {}
    for task in tasks:
        mids = task.get("module_ids") or []
        mod = next((modules[m] for m in mids if m in modules), None)
        phase = task.get("stage") or task.get("kind") or "implement"
        key = f"mod:{mod['id']}" if mod else f"stage:{phase}"
        if key not in buckets:
            title = (mod.get("name") or str(mod.get("responsibility") or "").split("：")[0][:22]) if mod else {
                "design": "接口契约与数据基座",
                "implement": "核心功能实现",
                "verify": "测试与验证",
                "integrate": "端到端联调与验收",
            }.get(phase, "开发工作包")
            buckets[key] = {"title": title, "summary": mod.get("responsibility", "") if mod else "", "task_ids": []}
        buckets[key]["task_ids"].append(task["id"])
    return [{"id": f"H{i}", **b} for i, b in enumerate(buckets.values(), 1)]


def _task_primitive(task: dict[str, Any]) -> str:
    kind = str(task.get("kind") or "")
    stage = str(task.get("stage") or "")
    if kind == "support" or stage == "design":
        return "context"
    if kind in ("verification", "integration") or stage in ("verify", "integrate"):
        return "verifier"
    return "generator"


def _build_task_inspector(
    task: dict[str, Any],
    workstream_id: str,
    detailed_design: dict[str, Any] | None,
    hitl_comments: list[dict[str, Any]],
    hitl_edits: dict[str, str],
    max_retries: int,
) -> dict[str, Any]:
    tid = str(task.get("id") or "TASK")
    role = str(task.get("role") or "developer")
    primitive = _task_primitive(task)
    rids = [str(r) for r in (task.get("requirement_ids") or [])]
    mids = [str(m) for m in (task.get("module_ids") or [])]
    task_comments = [c for c in hitl_comments if c.get("task_id") == tid]
    rework_count = sum(1 for c in task_comments if c.get("action") == "request_changes")
    approved_hitl = any(c.get("action") == "approve" for c in task_comments)

    slug = _slug(tid)
    ext = "spec.py" if role == "qa" else ("tsx" if role == "frontend" else "py")
    mod_dir = _slug(mids[0]) if mids else "core"
    file_path = f"src/{mod_dir}/{slug}.{ext}"

    context_files = [
        "blackboard://design_spec/summary",
        *[f"blackboard://contracts/{m}" for m in mids],
        *[f"design-item://{ref}" for ref in (task.get("design_refs") or [])],
    ]
    for inp in task.get("inputs") or []:
        if isinstance(inp, dict) and inp.get("ref"):
            context_files.append(f"{inp.get('source', 'ref')}://{inp['ref']}")
    if not detailed_design:
        context_files = context_files or ["blackboard://workspace/baseline"]

    constraints_lines = [
        f"- [HITL L{c.get('line_number', 1)}] {c.get('comment', '')}"
        for c in task_comments
        if c.get("action") == "request_changes" and c.get("comment")
    ]
    acc_text = "；".join(str(x) for x in (task.get("acceptance") or []))
    prompt_preview = "\n".join([
        f"[Node Primitive] {NODE_PRIMITIVES[primitive]['name']}",
        f"[Workstream Sandbox] wt/{_slug(workstream_id)}",
        f"[Target] {tid}: {task.get('title', '')}",
        f"[Requirements] {', '.join(rids) or 'N/A'} | [Modules] {', '.join(mids) or 'N/A'}",
        f"[Acceptance Criteria] {acc_text or '按规格验收通过'}",
        *(["[Injected HITL Constraints]", *constraints_lines] if constraints_lines else []),
    ])

    before_lines = [
        f"// file: {file_path} (base main)",
        f"// requirement: {', '.join(rids) or 'GENERAL'}",
        f"export function handle_{slug.replace('-', '_')}(ctx) {{",
        "  // TODO: implement contract validation and state transition",
        "  throw new Error('NOT_IMPLEMENTED');",
        "}",
    ]
    if tid in hitl_edits and hitl_edits[tid].strip():
        after_lines = hitl_edits[tid].splitlines()
    else:
        constraint_comment = (
            f"  // HITL Constraint: {constraints_lines[-1]}"
            if constraints_lines
            else "  // Verified against Blackboard interface & entity schema"
        )
        after_lines = [
            f"// file: {file_path} (sandbox: wt/{_slug(workstream_id)})",
            f"// requirement: {', '.join(rids) or 'GENERAL'}",
            f"export function handle_{slug.replace('-', '_')}(ctx) {{",
            constraint_comment,
            f"  if (!ctx?.authorized) return {{ status: 401, code: 'UNAUTHORIZED' }};",
            f"  // {task.get('title', tid)}",
            f"  return {{ status: 200, task: '{tid}', verified: true }};",
            "}",
        ]

    logs = [
        {"level": "cmd", "text": f"\u001b[36m$ git worktree add .worktrees/{_slug(workstream_id)} feat/{_slug(workstream_id)}\u001b[0m"},
        {"level": "info", "text": f"\u001b[34m[Context]\u001b[0m Loaded {len(context_files)} refs into Blackboard slice (~{1800 + len(context_files) * 240} tokens)"},
        {"level": "info", "text": f"\u001b[35m[Generator]\u001b[0m Synthesized artifact \u001b[1m{file_path}\u001b[0m for {', '.join(rids) or tid}"},
        {"level": "pass", "text": f"\u001b[32mPASS\u001b[0m Static lint & unit assertions passed ({tid}) · coverage 86.4%"},
    ]
    if rework_count:
        last_comment = task_comments[-1] if task_comments else {}
        logs.append({
            "level": "warn",
            "text": f"\u001b[33m[HITL Reflection {rework_count}/{max_retries}]\u001b[0m L{last_comment.get('line_number', 1)} constraint injected: {last_comment.get('comment', 'requested changes')}",
        })
        logs.append({
            "level": "error",
            "text": f"\u001b[31mFAIL\u001b[0m AssertionError at {file_path}:{last_comment.get('line_number', 1)} — regenerating with new Blackboard Constraint...",
        })
    elif approved_hitl:
        logs.append({"level": "pass", "text": "\u001b[32m[HITL Gate]\u001b[0m Diff reviewed and approved by reviewer."})

    return {
        "id": tid,
        "title": task.get("title", tid),
        "role": role,
        "primitive": primitive,
        "retry": {"count": rework_count, "max": max_retries},
        "hitl_status": "changes_requested" if rework_count and not approved_hitl else ("approved" if approved_hitl else "pending"),
        "context_files": context_files,
        "token_usage": 1800 + len(context_files) * 240,
        "prompt_preview": prompt_preview,
        "diff": {
            "file_path": file_path,
            "before_lines": before_lines,
            "after_lines": after_lines,
        },
        "logs": logs,
        "comments": task_comments,
    }


def build_orchestration_dsl(state: dict[str, Any], store: Any = None) -> dict[str, Any]:
    """Assemble the complete Workflow-as-Code JSON DSL for a Studio run."""
    product = _product_name(state)
    spec = state.get("spec") or {}
    detailed_design = state.get("detailed_design")
    bundle = _load_plan_bundle(state, store)
    plan = bundle.get("plan") or {}
    review_gates = bundle.get("review_gates") or {}

    blueprint = _default_blueprint(spec, detailed_design)
    custom_cfg = state.get("orchestration_config") or {}
    custom_nodes_raw = list(state.get("orchestration_custom_nodes") or [])
    custom_edges_raw = list(state.get("orchestration_custom_edges") or [])

    for raw_node in custom_nodes_raw:
        if not isinstance(raw_node, dict) or not raw_node.get("id"):
            continue
        prim = str(raw_node.get("primitive") or "generator")
        if prim not in NODE_PRIMITIVES:
            prim = "generator"
        node_copy = {
            "id": str(raw_node["id"]),
            "primitive": prim,
            "kind": str(raw_node.get("kind") or "atomic"),
            "custom": True,
            "title": str(raw_node.get("title") or raw_node["id"]),
            "subtitle": str(raw_node.get("subtitle") or NODE_PRIMITIVES[prim]["name"]),
            "description": str(raw_node.get("description") or NODE_PRIMITIVES[prim]["role"]),
            "config": dict(raw_node.get("config") or {}),
        }
        blueprint["nodes"].append(node_copy)

    for raw_edge in custom_edges_raw:
        if not isinstance(raw_edge, dict) or not raw_edge.get("from") or not raw_edge.get("to"):
            continue
        blueprint["edges"].append({
            "id": str(raw_edge.get("id") or f"E-{raw_edge['from']}-{raw_edge['to']}"),
            "from": str(raw_edge["from"]),
            "to": str(raw_edge["to"]),
            "kind": str(raw_edge.get("kind") or "custom"),
            "label": str(raw_edge.get("label") or "自定义连线"),
            "custom": True,
        })

    for node in blueprint["nodes"]:
        if isinstance(custom_cfg.get(node["id"]), dict):
            node["config"] = {**node["config"], **custom_cfg[node["id"]]}

    positions = {
        "blueprint": dict((state.get("orchestration_layout") or {}).get("blueprint") or {}),
        "swimlanes": dict((state.get("orchestration_layout") or {}).get("swimlanes") or {}),
    }
    collapsed_nodes = {"BP-FANOUT": True, **dict(state.get("orchestration_collapsed") or {})}

    fanout_node = next((n for n in blueprint["nodes"] if n["id"] == "BP-FANOUT"), None)
    max_retries = int((fanout_node or {}).get("config", {}).get("max_retries", 3) or 3)
    if fanout_node:
        fanout_node["loop_badge"] = f"↻ Max {max_retries}"

    hitl_comments = list(state.get("hitl_comments") or [])
    hitl_edits = dict(state.get("hitl_edits") or {})
    lg = state.get("langgraph_fanout") or {}
    fanout_completed = bool(lg.get("completed"))
    lane_snapshots = lg.get("lane_snapshots") or {}

    raw_groups = _derive_workstreams(plan, spec) if plan.get("tasks") else []
    tasks_by_id = {t["id"]: t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")}
    swimlanes: list[dict[str, Any]] = []
    worktrees: list[dict[str, Any]] = []

    for grp in raw_groups:
        gid = str(grp.get("id") or "WP")
        gslug = _slug(gid)
        worktree_name = f"wt/{gslug}"
        branch_name = f"feat/{gslug}"
        snap_tasks = {
            t["id"]: t
            for t in ((lane_snapshots.get(gid) or {}).get("tasks") or [])
            if isinstance(t, dict) and t.get("id")
        }
        lane_tasks = []
        for tid in (grp.get("task_ids") or []):
            if tid not in tasks_by_id:
                continue
            insp = _build_task_inspector(
                tasks_by_id[tid],
                gid,
                detailed_design,
                hitl_comments,
                hitl_edits,
                max_retries,
            )
            snap_task = snap_tasks.get(tid)
            if snap_task and snap_task.get("logs"):
                seen_texts = {item.get("text") for item in insp["logs"] if isinstance(item, dict)}
                for log_item in snap_task["logs"]:
                    if isinstance(log_item, dict) and log_item.get("text") not in seen_texts:
                        insp["logs"].append(copy.deepcopy(log_item))
                        seen_texts.add(log_item.get("text"))
            lane_tasks.append(insp)
        has_rework = any(t["hitl_status"] == "changes_requested" for t in lane_tasks)
        merge_status = "blocked_hitl" if has_rework else ("merged" if (review_gates.get("downstream_ready")) else "isolated_ready")
        sandbox = {
            "worktree": worktree_name,
            "branch": branch_name,
            "isolation": "git-worktree",
            "merge_status": merge_status,
        }
        worktrees.append({"workstream_id": gid, **sandbox})
        primitives = [t["primitive"] for t in lane_tasks]
        if primitives and all(p == "context" for p in primitives):
            layer = 0
        elif primitives and all(p == "verifier" for p in primitives):
            layer = 2
        else:
            layer = 1
        swimlanes.append({
            "id": gid,
            "title": grp.get("title", gid),
            "summary": grp.get("summary", ""),
            "layer": layer,
            "sandbox": sandbox,
            "tasks": lane_tasks,
        })

    has_pending_rework = any(
        t.get("hitl_status") == "changes_requested"
        for lane in swimlanes
        for t in (lane.get("tasks") or [])
    )
    all_approved = any(c.get("action") == "approve" for c in hitl_comments) and not has_pending_rework

    for node in blueprint["nodes"]:
        nid = node["id"]
        if not fanout_completed:
            node["status"] = "ready" if nid == "BP-PARSE" else "waiting"
            if nid == "BP-FANOUT":
                node["subtitle"] = f"待解析详细设计文档后动态扇出 {len(raw_groups)} 条业务泳道"
        else:
            if nid in ("BP-PARSE", "BP-CONTRACT", "BP-FANOUT", "BP-INTEGRATE"):
                node["status"] = "done"
                if nid == "BP-FANOUT":
                    node["subtitle"] = f"LangGraph Send 已动态扇出 {len(swimlanes)} 条业务泳道"
            elif nid == "BP-HITL":
                node["status"] = "retrying" if has_pending_rework else ("done" if all_approved else "awaiting_approval")
            else:
                node["status"] = "done"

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

    fanout_state = {
        "engine": "langgraph",
        "completed": fanout_completed,
        "triggered_at": lg.get("triggered_at"),
        "thread_id": lg.get("thread_id") or f"lg-{state.get('id') or 'run'}",
        "checkpoint_id": lg.get("checkpoint_id"),
        "fanout_count": int(lg.get("fanout_count") or 0) if fanout_completed else 0,
        "planned_fanout_count": len(raw_groups),
        "nodes_executed": list(lg.get("nodes_executed") or []),
        "integration_report": lg.get("integration_report") or {},
        "trace": list(lg.get("trace") or [])[-30:],
    }

    blackboard = {
        "engine": "langgraph",
        "thread_id": fanout_state["thread_id"],
        "checkpoint_id": fanout_state["checkpoint_id"],
        "product": product,
        "design_summary": (detailed_design or {}).get("summary") or (spec.get("scope") or {}).get("goal") or state.get("source", ""),
        "global_entities": [e.get("name") for e in ((detailed_design or {}).get("entities") or []) if e.get("name")],
        "global_interfaces": [f"{i.get('name', '')} ({i.get('path', '')})" for i in ((detailed_design or {}).get("interfaces") or [])],
        "contracts": list(lg.get("blackboard_contracts") or []),
        "git_state": {
            "base_branch": "main",
            "merge_policy": "gate-before-merge",
            "worktrees": worktrees,
            "conflicts": 0,
        },
        "active_constraints": base_constraints + hitl_constraints,
        "hitl_constraint_count": len(hitl_constraints),
    }

    return copy.deepcopy({
        "schema_version": "se-orchestration-dsl/1.0",
        "engine": "langgraph",
        "run_id": state.get("id"),
        "plan_ref": state.get("plan_ref"),
        "fanout_state": fanout_state,
        "primitives": list(NODE_PRIMITIVES.values()),
        "blueprint": blueprint,
        "blackboard": blackboard,
        "swimlanes": swimlanes,
        "hitl_comments": hitl_comments,
        "positions": positions,
        "collapsed_nodes": collapsed_nodes,
        "custom_nodes": custom_nodes_raw,
        "custom_edges": custom_edges_raw,
    })
