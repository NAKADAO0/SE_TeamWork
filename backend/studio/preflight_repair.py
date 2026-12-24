"""Rule-anchored in-flow preflight diagnosis and automatic plan repair.

Strictly stays within the execution/orchestration flow: never jumps back to
requirements or design phases. Every repair references a concrete project rule ID.
"""
from __future__ import annotations

import copy
import heapq
import json
import re
from graphlib import CycleError, TopologicalSorter
from typing import Any, Callable


RULE_LAYER0 = "ORCH-LAYER0-01"
RULE_SCOPE = "ORCH-SCOPE-01"
RULE_CONTRACT = "ORCH-CONTRACT-01"
RULE_CYCLE = "ORCH-CYCLE-01"

_BASE_ROLES = {"scaffold", "contract"}


def _unique_id(base: str, existing: set[str]) -> str:
    candidate = base
    idx = 1
    while candidate in existing:
        candidate = f"{base}_{idx}"
        idx += 1
    return candidate


def _file_roles(design: dict[str, Any]) -> dict[str, str]:
    return {
        item["path"]: item.get("role", "")
        for item in (design.get("repo_layout") or [])
        if isinstance(item, dict) and item.get("path")
    }


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _add_dep(task: dict[str, Any], dep_task_id: str) -> None:
    if task.get("id") == dep_task_id:
        return
    deps = list(task.get("depends_on") or [])
    if not any((d.get("task_id") if isinstance(d, dict) else d) == dep_task_id for d in deps):
        deps.append({"task_id": dep_task_id})
    task["depends_on"] = deps


def _dep_ids(task: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for d in (task.get("depends_on") or []):
        tid = d.get("task_id") if isinstance(d, dict) else d
        if isinstance(tid, str) and tid:
            out.append(tid)
    return out


def _topo_sort_ids(task_ids: list[str], by_id: dict[str, dict[str, Any]]) -> list[str] | None:
    """Stable Kahn topological sort within task_ids; returns None if a task-level cycle exists."""
    unique_ids = _dedupe(list(task_ids))
    member_set = set(unique_ids)
    pos = {tid: idx for idx, tid in enumerate(unique_ids)}
    indeg: dict[str, int] = {tid: 0 for tid in unique_ids}
    adj: dict[str, list[str]] = {tid: [] for tid in unique_ids}

    for tid in unique_ids:
        task = by_id.get(tid) or {}
        seen_deps: set[str] = set()
        for src in _dep_ids(task):
            if src in member_set and src != tid and src not in seen_deps:
                seen_deps.add(src)
                adj[src].append(tid)
                indeg[tid] += 1

    heap: list[tuple[int, str]] = [(pos[tid], tid) for tid in unique_ids if indeg[tid] == 0]
    heapq.heapify(heap)
    ordered: list[str] = []
    while heap:
        _, cur = heapq.heappop(heap)
        ordered.append(cur)
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(heap, (pos[nxt], nxt))

    if len(ordered) != len(unique_ids):
        return None
    return ordered


def _find_task_cycle(tasks: list[dict[str, Any]]) -> list[str]:
    by_id = {t["id"]: t for t in (tasks or []) if isinstance(t, dict) and t.get("id")}
    graph = {tid: [d for d in _dep_ids(t) if d in by_id] for tid, t in by_id.items()}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        return sorted(set(exc.args[1]))
    return []


def _find_workstream_sccs(
    workstreams: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
) -> tuple[list[list[str]], list[dict[str, str]]]:
    """Return non-trivial strongly connected components (size >= 2) and all intra-SCC cross edges."""
    owner = {
        tid: ws["id"]
        for ws in (workstreams or [])
        if isinstance(ws, dict) and ws.get("id")
        for tid in (ws.get("task_ids") or [])
        if isinstance(tid, str)
    }
    nodes = [ws["id"] for ws in (workstreams or []) if isinstance(ws, dict) and ws.get("id")]
    graph: dict[str, set[str]] = {nid: set() for nid in nodes}
    all_edges: list[dict[str, str]] = []
    seen_edge: set[tuple[str, str, str, str]] = set()
    for task in (tasks or []):
        if not isinstance(task, dict) or not task.get("id"):
            continue
        dst_tid = task["id"]
        dst_ws = owner.get(dst_tid)
        if not dst_ws:
            continue
        for src_tid in _dep_ids(task):
            src_ws = owner.get(src_tid)
            if src_ws and src_ws != dst_ws:
                graph[src_ws].add(dst_ws)
                sig = (src_ws, src_tid, dst_ws, dst_tid)
                if sig not in seen_edge:
                    seen_edge.add(sig)
                    all_edges.append({
                        "src_ws": src_ws,
                        "src_task": src_tid,
                        "dst_ws": dst_ws,
                        "dst_task": dst_tid,
                    })

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])
        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            if len(comp) >= 2:
                sccs.append(sorted(comp))

    for nid in nodes:
        if nid not in indices:
            strongconnect(nid)

    scc_nodes = {nid for comp in sccs for nid in comp}
    scc_edges = [
        e for e in all_edges
        if e["src_ws"] in scc_nodes and e["dst_ws"] in scc_nodes
    ]
    return sccs, scc_edges


def _find_workstream_cycle(
    workstreams: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, str]]]:
    sccs, scc_edges = _find_workstream_sccs(workstreams, tasks)
    if not sccs:
        return [], []
    # Return the union of nodes inside non-trivial SCCs so diagnostics expose full nested cycles.
    cycle_ws = sorted({nid for comp in sccs for nid in comp})
    return cycle_ws, scc_edges


def _find_intra_order_violations(
    workstreams: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {t["id"]: t for t in (tasks or []) if isinstance(t, dict) and t.get("id")}
    violations: list[dict[str, Any]] = []
    for ws in (workstreams or []):
        if not isinstance(ws, dict) or not ws.get("id"):
            continue
        ids = [tid for tid in (ws.get("task_ids") or []) if isinstance(tid, str)]
        id_set = set(ids)
        seen: set[str] = set()
        bad: list[str] = []
        for tid in ids:
            task = by_id.get(tid) or {}
            if any(dep in id_set and dep not in seen for dep in _dep_ids(task)):
                bad.append(tid)
            seen.add(tid)
        if bad:
            violations.append({"workstream_id": ws["id"], "task_ids": bad})
    return violations


def _has_same_layer_file_conflict(
    workstreams: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
) -> bool:
    seen: dict[int, dict[str, str]] = {}
    for ws in (workstreams or []):
        layer = ws.get("layer")
        if not isinstance(layer, int):
            continue
        ws_id = ws["id"]
        layer_map = seen.setdefault(layer, {})
        ws_files: set[str] = set()
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid) or {}
            ws_files.update(task.get("target_files") or [])
        for path in ws_files:
            owner = layer_map.get(path)
            if owner and owner != ws_id:
                return True
            layer_map[path] = ws_id
    return False


def _has_layer0_mix(
    design: dict[str, Any],
    workstreams: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
) -> bool:
    backend = ((design or {}).get("target_stack") or {}).get("backend")
    if backend == "windows-desktop":
        return False
    roles = _file_roles(design or {})
    for ws in (workstreams or []):
        if ws.get("layer") != 0:
            continue
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid) or {}
            bound = list(task.get("target_files") or []) + list(task.get("test_files") or [])
            if any(roles.get(p) not in _BASE_ROLES for p in bound):
                return True
    return False


def _multi_ws_write_files(
    workstreams: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
) -> set[str]:
    owners: dict[str, set[str]] = {}
    for ws in (workstreams or []):
        ws_id = ws.get("id")
        if not ws_id:
            continue
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid) or {}
            paths = list(task.get("target_files") or [])
            if task.get("kind") != "verification":
                paths.extend(task.get("test_files") or [])
            for path in paths:
                if isinstance(path, str) and path:
                    owners.setdefault(path, set()).add(ws_id)
    return {path for path, ws_ids in owners.items() if len(ws_ids) >= 2}


def _find_layer0_scaffold_duplicates(
    design: dict[str, Any],
    plan: dict[str, Any],
) -> list[dict[str, Any]]:
    backend = ((design or {}).get("target_stack") or {}).get("backend")
    if backend == "windows-desktop":
        return []
    roles = _file_roles(design or {})
    by_id = {t["id"]: t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")}
    layer0_owners: dict[str, tuple[str, str]] = {}
    for ws in (plan.get("workstreams") or []):
        if ws.get("layer") != 0:
            continue
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid) or {}
            for path in (task.get("target_files") or []):
                if roles.get(path) == "scaffold" and path not in layer0_owners:
                    layer0_owners[path] = (ws["id"], tid)
    if not layer0_owners:
        return []
    dups: list[dict[str, Any]] = []
    for ws in (plan.get("workstreams") or []):
        if ws.get("layer") == 0:
            continue
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid) or {}
            for path in (task.get("target_files") or []):
                if path in layer0_owners:
                    base_ws, base_tid = layer0_owners[path]
                    dups.append({
                        "file": path,
                        "base_ws": base_ws,
                        "base_task": base_tid,
                        "dup_ws": ws["id"],
                        "dup_task": tid,
                    })
    return dups


def _validator_error_kind(msg: str) -> str:
    for prefix in ("工作包重复写文件：", "未规划文件：", "包内任务顺序违反依赖", "工作包依赖成环", "空工作包"):
        if prefix in msg:
            return prefix
    return msg.split("：", 1)[0][:40]


def find_preflight_blockers(
    design: dict[str, Any],
    plan: dict[str, Any],
    validator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
) -> list[dict[str, Any]]:
    """Return structured, rule-anchored blockers for a design+plan pair."""
    blockers: list[dict[str, Any]] = []
    if validator is not None:
        try:
            validator(design, plan)
        except ValueError as exc:
            msg = str(exc)
            files: list[str] = []
            for marker in ("工作包重复写文件：", "未规划文件："):
                if marker in msg:
                    files = [msg.split(marker, 1)[1].strip()]
                    break
            blockers.append({
                "rule_id": RULE_SCOPE,
                "code": "validation_error",
                "message": msg,
                "workstream_ids": [],
                "task_ids": [],
                "files": files,
            })

    backend = ((design or {}).get("target_stack") or {}).get("backend")
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    workstreams = [w for w in (plan.get("workstreams") or []) if isinstance(w, dict) and w.get("id")]
    if backend != "windows-desktop":
        roles = _file_roles(design or {})
        by_id = {t["id"]: t for t in tasks}
        for ws in workstreams:
            if ws.get("layer") != 0:
                continue
            bad_tasks: list[str] = []
            bad_files: list[str] = []
            details: list[str] = []
            for tid in (ws.get("task_ids") or []):
                task = by_id.get(tid)
                if not task:
                    continue
                bound = list(task.get("target_files") or []) + list(task.get("test_files") or [])
                foreign = [p for p in bound if roles.get(p) not in _BASE_ROLES]
                if foreign:
                    bad_tasks.append(tid)
                    bad_files.extend(foreign)
                    details.append(f"{tid}: {', '.join(foreign)}")
            if bad_tasks:
                blockers.append({
                    "rule_id": RULE_LAYER0,
                    "code": "layer0_non_base_files",
                    "message": (
                        f"第 0 层工作包 {ws['id']} 仅允许基座文件（scaffold/contract）；"
                        f"违例任务：{'; '.join(details)}"
                    ),
                    "workstream_ids": [ws["id"]],
                    "task_ids": bad_tasks,
                    "files": _dedupe(bad_files),
                })

    task_cycle = _find_task_cycle(tasks)
    if task_cycle:
        blockers.append({
            "rule_id": RULE_CYCLE,
            "code": "task_cycle",
            "message": f"任务级依赖成环：{', '.join(task_cycle)}",
            "workstream_ids": [],
            "task_ids": task_cycle,
            "files": [],
        })
    else:
        cycle_ws, cross_edges = _find_workstream_cycle(workstreams, tasks)
        if cycle_ws:
            edge_summary = "; ".join(
                f"{e['src_ws']}({e['src_task']})->{e['dst_ws']}({e['dst_task']})"
                for e in cross_edges
            )
            blockers.append({
                "rule_id": RULE_CYCLE,
                "code": "workstream_cycle",
                "message": f"工作包依赖成环（{', '.join(cycle_ws)}）；跨包依赖边：{edge_summary}",
                "workstream_ids": cycle_ws,
                "task_ids": _dedupe([e["src_task"] for e in cross_edges] + [e["dst_task"] for e in cross_edges]),
                "files": [],
                "detail": {"cross_edges": cross_edges},
            })

    for violation in _find_intra_order_violations(workstreams, tasks):
        blockers.append({
            "rule_id": RULE_CYCLE,
            "code": "intra_workstream_order",
            "message": (
                f"工作包 {violation['workstream_id']} 包内任务顺序违反依赖："
                f"{', '.join(violation['task_ids'])}"
            ),
            "workstream_ids": [violation["workstream_id"]],
            "task_ids": violation["task_ids"],
            "files": [],
        })
    return blockers


def repair_layer0_mix(design: dict[str, Any], plan: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministically split non-base tasks out of layer=0 workstreams into layer=1."""
    backend = ((design or {}).get("target_stack") or {}).get("backend")
    if backend == "windows-desktop":
        return copy.deepcopy(plan), []

    repaired = copy.deepcopy(plan)
    roles = _file_roles(design)
    tasks = repaired.get("tasks") or []
    by_id = {t["id"]: t for t in tasks if isinstance(t, dict) and t.get("id")}
    workstreams = repaired.get("workstreams") or []
    existing_task_ids = set(by_id.keys())
    existing_ws_ids = {w["id"] for w in workstreams if isinstance(w, dict) and w.get("id")}

    new_workstreams: list[dict[str, Any]] = []
    repairs: list[dict[str, Any]] = []

    for ws in workstreams:
        if ws.get("layer") != 0:
            new_workstreams.append(ws)
            continue

        task_ids = list(ws.get("task_ids") or [])
        pure_base_tasks: list[dict[str, Any]] = []
        mixed_tasks: list[dict[str, Any]] = []

        for tid in task_ids:
            task = by_id.get(tid)
            if not task:
                continue
            bound = list(task.get("target_files") or []) + list(task.get("test_files") or [])
            foreign = [p for p in bound if roles.get(p) not in _BASE_ROLES]
            if foreign:
                mixed_tasks.append(task)
            else:
                pure_base_tasks.append(task)

        if not mixed_tasks:
            new_workstreams.append(ws)
            continue

        # 仅抽离只读 scaffold 文件到第 0 层纯基座任务；contract 文件随原实现任务迁入 layer=1。
        extracted_scaffolds: list[str] = []
        for task in mixed_tasks:
            for p in list(task.get("target_files") or []):
                if roles.get(p) == "scaffold" and p not in extracted_scaffolds:
                    extracted_scaffolds.append(p)

        if pure_base_tasks:
            base_task = pure_base_tasks[0]
            base_tid = base_task["id"]
            if extracted_scaffolds:
                base_task["target_files"] = _dedupe(list(base_task.get("target_files") or []) + extracted_scaffolds)
            kept_task_ids = [t["id"] for t in pure_base_tasks]
        else:
            # 没有纯基座任务时，新建一个只绑定已抽离 scaffold（或剩余未被下游写的纯基座文件）的基座任务。
            base_tid = _unique_id("T-BASE-0", existing_task_ids)
            existing_task_ids.add(base_tid)
            base_task = {
                "id": base_tid,
                "kind": "implementation",
                "title": "基座脚手架与接口契约",
                "description": f"根据规则 {RULE_LAYER0} 自动拆分第 0 层纯基座文件",
                "target_files": list(extracted_scaffolds),
                "test_files": [],
                "depends_on": [],
                "acceptance": ["按项目设计建立可运行的第 0 层基座脚手架文件"],
            }
            tasks.insert(0, base_task)
            by_id[base_tid] = base_task
            kept_task_ids = [base_tid]

        moved_tasks: list[dict[str, Any]] = []
        for task in mixed_tasks:
            remaining_targets = [p for p in (task.get("target_files") or []) if p not in extracted_scaffolds]
            remaining_tests = list(task.get("test_files") or [])
            if not remaining_targets and not remaining_tests:
                # 抽离 scaffold 后任务已空，直接留在第 0 层工作包中，避免空迁。
                kept_task_ids.append(task["id"])
                continue
            task["target_files"] = remaining_targets
            task["test_files"] = remaining_tests
            _add_dep(task, base_tid)
            moved_tasks.append(task)

        ws["task_ids"] = kept_task_ids
        new_workstreams.append(ws)

        if moved_tasks:
            impl_ws_id = _unique_id(f"{ws['id']}_IMPL", existing_ws_ids)
            existing_ws_ids.add(impl_ws_id)
            impl_ws = {
                "id": impl_ws_id,
                "layer": 1,
                "title": f"{ws.get('title') or ws['id']}（基础实现）",
                "summary": f"按项目规则 {RULE_LAYER0} 从第 0 层自动拆出的基础实现与测试脚手架任务",
                "task_ids": [t["id"] for t in moved_tasks],
            }
            new_workstreams.append(impl_ws)
            repairs.append({
                "rule_id": RULE_LAYER0,
                "target_step": ws["id"],
                "repair_mode": "deterministic",
                "reason": (
                    f"第 0 层工作包 {ws['id']} 混入了非基座任务 "
                    f"{', '.join(t['id'] for t in moved_tasks)}，已自动拆分至 {impl_ws_id} (layer=1) 并依赖 {base_tid}"
                ),
                "detail": {
                    "base_workstream": ws["id"],
                    "base_task": base_tid,
                    "extracted_scaffolds": extracted_scaffolds,
                    "created_workstream": impl_ws_id,
                    "moved_tasks": [t["id"] for t in moved_tasks],
                },
            })

    repaired["tasks"] = tasks
    repaired["workstreams"] = new_workstreams
    return repaired, repairs


def repair_workstream_cycle(
    design: dict[str, Any],
    plan: dict[str, Any],
    validator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministically break packaging-only workstream cycles and normalize intra-lane task order."""
    tasks_orig = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    if _find_task_cycle(tasks_orig):
        return copy.deepcopy(plan), []

    repaired = copy.deepcopy(plan)
    tasks = [t for t in (repaired.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    by_id = {t["id"]: t for t in tasks}
    workstreams = repaired.get("workstreams") or []
    repairs: list[dict[str, Any]] = []
    orig_multi_ws = _multi_ws_write_files(workstreams, by_id)

    def _candidate_ok(cand_ws: list[dict[str, Any]], prev_scc_size: int) -> tuple[bool, int]:
        if not cand_ws or any(not (w.get("task_ids") or []) for w in cand_ws):
            return False, prev_scc_size
        if _has_layer0_mix(design, cand_ws, by_id):
            return False, prev_scc_size
        if _has_same_layer_file_conflict(cand_ws, by_id):
            return False, prev_scc_size
        if not (_multi_ws_write_files(cand_ws, by_id) <= orig_multi_ws):
            return False, prev_scc_size
        cand_sccs, _ = _find_workstream_sccs(cand_ws, tasks)
        new_scc_size = sum(len(c) for c in cand_sccs)
        if new_scc_size >= prev_scc_size:
            return False, new_scc_size
        return True, new_scc_size

    max_iters = max(4, len(workstreams) + 4)
    for _ in range(max_iters):
        sccs, all_scc_edges = _find_workstream_sccs(workstreams, tasks)
        if not sccs:
            break
        prev_scc_size = sum(len(c) for c in sccs)
        comp = sccs[0]
        comp_set = set(comp)
        comp_edges = [e for e in all_scc_edges if e["src_ws"] in comp_set and e["dst_ws"] in comp_set]
        target_scc_size = prev_scc_size - len(comp)
        ws_map = {w["id"]: idx for idx, w in enumerate(workstreams)}

        # Strategy A: only accept minimal task moves that completely break the current SCC.
        edge_groups: dict[tuple[str, str], list[dict[str, str]]] = {}
        for edge in comp_edges:
            edge_groups.setdefault((edge["src_ws"], edge["dst_ws"]), []).append(edge)

        candidates: list[tuple[int, str, str, list[str], int]] = []
        seen_moves: set[tuple[str, str, tuple[str, ...]]] = set()

        def _add_candidate(from_ws: str, to_ws: str, tids: list[str], bias: int) -> None:
            if from_ws == to_ws or from_ws not in ws_map or to_ws not in ws_map:
                return
            tids_u = _dedupe(tids)
            from_all = list(workstreams[ws_map[from_ws]].get("task_ids") or [])
            if not (0 < len(tids_u) < len(from_all)):
                return
            key = (from_ws, to_ws, tuple(sorted(tids_u)))
            if key in seen_moves:
                return
            seen_moves.add(key)
            candidates.append((len(tids_u), from_ws, to_ws, tids_u, bias))

        for (src_ws, dst_ws), edges in edge_groups.items():
            if src_ws not in ws_map or dst_ws not in ws_map:
                continue
            dst_tids = _dedupe([e["dst_task"] for e in edges])
            src_tids = _dedupe([e["src_task"] for e in edges])
            _add_candidate(dst_ws, src_ws, dst_tids, 0)
            _add_candidate(src_ws, dst_ws, src_tids, 1)
            for tid in dst_tids:
                for target_ws in comp:
                    _add_candidate(dst_ws, target_ws, [tid], 2)
            for tid in src_tids:
                for target_ws in comp:
                    _add_candidate(src_ws, target_ws, [tid], 2)
        candidates.sort(key=lambda item: (item[0], item[4], item[1], item[2]))

        best_full: tuple[list[dict[str, Any]], dict[str, Any]] | None = None

        for _, from_ws_id, to_ws_id, moved_tids, _ in candidates:
            cand_ws = copy.deepcopy(workstreams)
            from_idx, to_idx = ws_map[from_ws_id], ws_map[to_ws_id]
            moved_set = set(moved_tids)
            from_ordered = _topo_sort_ids(
                [tid for tid in cand_ws[from_idx]["task_ids"] if tid not in moved_set],
                by_id,
            )
            to_ordered = _topo_sort_ids(
                list(cand_ws[to_idx]["task_ids"]) + moved_tids,
                by_id,
            )
            if from_ordered is None or to_ordered is None:
                continue
            cand_ws[from_idx]["task_ids"] = from_ordered
            cand_ws[to_idx]["task_ids"] = to_ordered

            ok, new_scc_size = _candidate_ok(cand_ws, prev_scc_size)
            if not ok or new_scc_size > target_scc_size:
                continue
            best_full = (cand_ws, {
                "rule_id": RULE_CYCLE,
                "target_step": to_ws_id,
                "repair_mode": "deterministic",
                "reason": (
                    f"检测到工作包依赖成环（{', '.join(comp)}），"
                    f"已将跨环任务 {', '.join(moved_tids)} 从 {from_ws_id} 迁入 {to_ws_id} 并按依赖拓扑序重排"
                ),
                "detail": {
                    "cycle_workstreams": comp,
                    "from_workstream": from_ws_id,
                    "to_workstream": to_ws_id,
                    "moved_tasks": moved_tids,
                    "remaining_cycle_size": new_scc_size,
                },
            })
            break

        if best_full is not None:
            workstreams, rec = best_full
            repairs.append(rec)
            continue

        # Strategy B: safely merge all non-layer-0 workstreams participating in the current SCC.
        merge_indices = [
            idx for idx, w in enumerate(workstreams)
            if w["id"] in comp_set and w.get("layer") != 0
        ]
        if len(merge_indices) < 2:
            break
        cand_ws = copy.deepcopy(workstreams)
        keeper_idx = merge_indices[0]
        keeper = cand_ws[keeper_idx]
        merged_ids: list[str] = []
        combined = list(keeper.get("task_ids") or [])
        for idx in merge_indices[1:]:
            combined.extend(cand_ws[idx].get("task_ids") or [])
            merged_ids.append(cand_ws[idx]["id"])
        ordered_combined = _topo_sort_ids(combined, by_id)
        if ordered_combined is None:
            break
        keeper["task_ids"] = ordered_combined
        for idx in reversed(merge_indices[1:]):
            cand_ws.pop(idx)

        ok, new_scc_size = _candidate_ok(cand_ws, prev_scc_size)
        if not ok:
            break
        workstreams = cand_ws
        repairs.append({
            "rule_id": RULE_CYCLE,
            "target_step": keeper["id"],
            "repair_mode": "deterministic",
            "reason": (
                f"检测到工作包依赖成环（{', '.join(comp)}），无法通过最小任务迁移解环，"
                f"已将 {', '.join(merged_ids)} 安全归并至 {keeper['id']} 并按依赖拓扑序重排"
            ),
            "detail": {
                "cycle_workstreams": comp,
                "keeper": keeper["id"],
                "merged": merged_ids,
                "remaining_cycle_size": new_scc_size,
            },
        })

    # Normalize intra-workstream task ordering so compile_flow never rejects out-of-order task_ids.
    for violation in _find_intra_order_violations(workstreams, tasks):
        ws = next((w for w in workstreams if w.get("id") == violation["workstream_id"]), None)
        if not ws:
            continue
        ordered = _topo_sort_ids(list(ws.get("task_ids") or []), by_id)
        if ordered and ordered != ws.get("task_ids"):
            ws["task_ids"] = ordered
            repairs.append({
                "rule_id": RULE_CYCLE,
                "target_step": ws["id"],
                "repair_mode": "deterministic",
                "reason": (
                    f"工作包 {ws['id']} 包内任务顺序违反依赖（{', '.join(violation['task_ids'])}），"
                    "已按依赖拓扑序自动重排"
                ),
                "detail": {"workstream_id": ws["id"], "task_ids": ordered},
            })

    repaired["workstreams"] = workstreams
    return repaired, repairs


def repair_duplicate_writes(
    design: dict[str, Any],
    plan: dict[str, Any],
    validator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministically resolve cross-workstream duplicate writes by scaffold ownership or safe merges."""
    dup_path = ""
    if validator is not None:
        try:
            validator(design, plan)
            return copy.deepcopy(plan), []
        except ValueError as exc:
            msg = str(exc)
        if "工作包重复写文件：" not in msg:
            return copy.deepcopy(plan), []
        dup_path = msg.split("工作包重复写文件：", 1)[1].strip()
    else:
        scaffold_dups = _find_layer0_scaffold_duplicates(design, plan)
        if not scaffold_dups:
            return copy.deepcopy(plan), []
        dup_path = scaffold_dups[0]["file"]

    repaired = copy.deepcopy(plan)
    tasks = repaired.get("tasks") or []
    by_id = {t["id"]: t for t in tasks if isinstance(t, dict) and t.get("id")}
    workstreams = repaired.get("workstreams") or []
    roles = _file_roles(design or {})

    writer_ws_indices: list[int] = []
    layer0_base_tid: str | None = None
    layer0_ws_id: str | None = None
    for idx, ws in enumerate(workstreams):
        for tid in (ws.get("task_ids") or []):
            task = by_id.get(tid)
            if not task:
                continue
            targets = list(task.get("target_files") or [])
            tests = list(task.get("test_files") or [])
            if dup_path in targets or dup_path in tests:
                if idx not in writer_ws_indices:
                    writer_ws_indices.append(idx)
                if ws.get("layer") == 0 and dup_path in targets and layer0_base_tid is None:
                    layer0_base_tid = tid
                    layer0_ws_id = ws["id"]

    if len(writer_ws_indices) < 2:
        return copy.deepcopy(plan), []

    # Layer-0 scaffold single-owner cleanup (ORCH-SCOPE-01): strip redundant writes from downstream tasks.
    if roles.get(dup_path) == "scaffold" and layer0_base_tid is not None:
        cleaned_tasks: list[str] = []
        cleaned_ws: list[str] = []
        note = f"（{dup_path} 由第 0 层基座任务 {layer0_base_tid} 统一生成与维护，本任务仅消费不重复改写）"
        for idx in writer_ws_indices:
            ws = workstreams[idx]
            if ws.get("layer") == 0:
                continue
            for tid in (ws.get("task_ids") or []):
                task = by_id.get(tid)
                if not task:
                    continue
                targets = list(task.get("target_files") or [])
                tests = list(task.get("test_files") or [])
                if dup_path not in targets:
                    continue
                remaining_targets = [p for p in targets if p != dup_path]
                if not remaining_targets and not tests:
                    continue
                task["target_files"] = remaining_targets
                _add_dep(task, layer0_base_tid)
                desc = str(task.get("description") or "")
                if note not in desc:
                    task["description"] = f"{desc} {note}".strip()
                cleaned_tasks.append(tid)
                if ws["id"] not in cleaned_ws:
                    cleaned_ws.append(ws["id"])
        if cleaned_tasks:
            return repaired, [{
                "rule_id": RULE_SCOPE,
                "target_step": cleaned_ws[0],
                "repair_mode": "deterministic",
                "reason": (
                    f"检测到非第 0 层任务 {', '.join(cleaned_tasks)} 重复声明写入第 0 层基座文件 {dup_path}，"
                    f"已移除冗余写入并保留 {layer0_ws_id}({layer0_base_tid}) 为单一所有者"
                ),
                "detail": {
                    "file": dup_path,
                    "base_workstream": layer0_ws_id,
                    "base_task": layer0_base_tid,
                    "cleaned_tasks": cleaned_tasks,
                    "cleaned_workstreams": cleaned_ws,
                },
            }]

    # 优先尝试将冲突工作包（非 layer=0）合并为一个串行工作包，避免破坏第 0 层隔离。
    non_zero = [i for i in writer_ws_indices if workstreams[i].get("layer") != 0]
    if len(non_zero) < 2:
        return copy.deepcopy(plan), []

    keeper_idx = non_zero[0]
    keeper = workstreams[keeper_idx]
    merged_ids: list[str] = []
    to_remove = sorted(non_zero[1:], reverse=True)
    for idx in reversed(to_remove):
        other = workstreams[idx]
        keeper["task_ids"] = _dedupe(list(keeper.get("task_ids") or []) + list(other.get("task_ids") or []))
        merged_ids.append(other["id"])
    ordered_keeper = _topo_sort_ids(list(keeper.get("task_ids") or []), by_id)
    if ordered_keeper is not None:
        keeper["task_ids"] = ordered_keeper
    for idx in to_remove:
        workstreams.pop(idx)

    try:
        validator(design, repaired)
    except ValueError as exc:
        if "工作包重复写文件：" in str(exc) and str(exc).split("工作包重复写文件：", 1)[1].strip() == dup_path:
            return copy.deepcopy(plan), []
        # 合并已消除当前文件冲突，后续轮次可继续处理其他冲突。

    return repaired, [{
        "rule_id": RULE_SCOPE,
        "target_step": keeper["id"],
        "repair_mode": "deterministic",
        "reason": f"检测到跨工作包重复写文件 {dup_path}，已自动将 {', '.join(merged_ids)} 归并至 {keeper['id']} 以保持单一写入归属",
        "detail": {"file": dup_path, "keeper": keeper["id"], "merged": merged_ids},
    }]


def _extract_json_block(raw: str) -> str:
    text = (raw or "").strip()
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        return match.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return text


def llm_repair_plan(
    design: dict[str, Any],
    plan: dict[str, Any],
    blockers: list[dict[str, Any]],
    provider: Any,
    on_usage: Callable[[Any], None] | None = None,
) -> dict[str, Any] | None:
    """Specialized orchestration-plan repair agent fallback (never touches spec/design)."""
    if provider is None or not hasattr(provider, "complete") or not blockers:
        return None

    layout_paths = {
        item["path"]
        for item in (design.get("repo_layout") or [])
        if isinstance(item, dict) and item.get("path")
    }
    orig_task_ids = {t["id"] for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")}

    system_prompt = (
        "你是专门的编排计划修复 Agent。严禁修改需求文档、接口设计或 repo_layout。"
        "你只能依据传入的项目规则 rule_id 和具体报错明细，修复 tasks 的 target_files/test_files/depends_on "
        "与 workstreams 的 layer/task_ids。所有文件路径必须属于 repo_layout，保留全部原任务 ID"
        "（如拆分第 0 层基座任务可新增纯基座任务），且所有工作包间跨包依赖严禁成环、包内 task_ids 必须按 depends_on 拓扑序排列。"
        '仅输出严格 JSON：{"tasks":[...],"workstreams":[...],"summary":"修复说明"}。'
    )
    user_payload = {
        "blockers": blockers,
        "repo_layout": design.get("repo_layout") or [],
        "tasks": plan.get("tasks") or [],
        "workstreams": plan.get("workstreams") or [],
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    try:
        from . import chat_models
        provider = chat_models.provider('repair', provider)
        raw = provider.complete(messages)
    finally:
        if callable(on_usage):
            on_usage(getattr(provider, "last_usage", None))

    try:
        parsed = json.loads(_extract_json_block(raw))
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    new_tasks = parsed.get("tasks")
    new_ws = parsed.get("workstreams")
    if not isinstance(new_tasks, list) or not isinstance(new_ws, list) or not new_tasks or not new_ws:
        return None

    new_ids = {t.get("id") for t in new_tasks if isinstance(t, dict) and t.get("id")}
    if not orig_task_ids <= new_ids:
        return None
    for task in new_tasks:
        if not isinstance(task, dict):
            return None
        for p in list(task.get("target_files") or []) + list(task.get("test_files") or []):
            if layout_paths and p not in layout_paths:
                return None

    candidate = copy.deepcopy(plan)
    candidate["tasks"] = new_tasks
    candidate["workstreams"] = new_ws
    return candidate


def diagnose_and_repair(
    design: dict[str, Any],
    plan: dict[str, Any],
    *,
    validator: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
    provider: Any = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    on_usage: Callable[[Any], None] | None = None,
    max_rounds: int = 3,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run bounded rule-anchored repair loop and return (repaired_plan, repair_records)."""
    current = copy.deepcopy(plan)
    repairs: list[dict[str, Any]] = []

    def emit(event: dict[str, Any]) -> None:
        if callable(on_event):
            on_event(event)

    for round_idx in range(1, max_rounds + 1):
        blockers = find_preflight_blockers(design, current, validator=validator)
        if not blockers:
            return current, repairs

        progressed = False
        if any(b.get("code") == "layer0_non_base_files" for b in blockers):
            candidate, step_repairs = repair_layer0_mix(design, current)
            if step_repairs:
                current = candidate
                repairs.extend(step_repairs)
                for rec in step_repairs:
                    emit({**rec, "round": round_idx})
                progressed = True

        remaining = find_preflight_blockers(design, current, validator=validator)
        if not remaining:
            return current, repairs

        if any(b.get("code") in ("workstream_cycle", "intra_workstream_order") for b in remaining):
            candidate, step_repairs = repair_workstream_cycle(design, current, validator=validator)
            if step_repairs:
                current = candidate
                repairs.extend(step_repairs)
                for rec in step_repairs:
                    emit({**rec, "round": round_idx})
                progressed = True

        remaining = find_preflight_blockers(design, current, validator=validator)
        if not remaining:
            return current, repairs

        if any("工作包重复写文件：" in (b.get("message") or "") for b in remaining):
            candidate, step_repairs = repair_duplicate_writes(design, current, validator=validator)
            if step_repairs:
                current = candidate
                repairs.extend(step_repairs)
                for rec in step_repairs:
                    emit({**rec, "round": round_idx})
                progressed = True

        remaining = find_preflight_blockers(design, current, validator=validator)
        if not remaining:
            return current, repairs

        if not progressed and provider is not None:
            candidate = llm_repair_plan(design, current, remaining, provider, on_usage=on_usage)
            if candidate is not None:
                after_blockers = find_preflight_blockers(design, candidate, validator=validator)
                if len(after_blockers) < len(remaining) or not after_blockers:
                    rec = {
                        "rule_id": remaining[0]["rule_id"],
                        "target_step": (remaining[0].get("workstream_ids") or ["plan"])[0],
                        "repair_mode": "repair_agent",
                        "reason": (
                            f"确定性修复未完全收敛，已调用专门编排修复 Agent 依据规则 "
                            f"{', '.join(_dedupe([b['rule_id'] for b in remaining]))} 完成修复"
                        ),
                        "detail": {
                            "before_blockers": [b["message"] for b in remaining],
                            "after_blockers": [b["message"] for b in after_blockers],
                        },
                        "round": round_idx,
                    }
                    current = candidate
                    repairs.append(rec)
                    emit(rec)
                    progressed = True

        if not progressed:
            break

    return current, repairs
