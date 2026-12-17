"""Validate PM work packages separately from the TaskPlan interoperability schema."""
import re


def validate_workstreams(raw, tasks, allowed_files=None, *, exclusive_files=False):
    """Return a normalized partition of the real task IDs or request a model repair."""
    task_map = {task["id"]: task for task in tasks if isinstance(task.get("id"), str)}
    ids = set(task_map.keys())
    if not isinstance(raw, list) or not (2 if len(ids) >= 4 else 1) <= len(raw) <= min(8, len(ids)):
        raise ValueError("请给出 1–8 个工作包；达到四个小任务时至少分为两个工作包。")
    groups, names, assigned = [], set(), set()
    layer_files: dict[int | None, dict[str, str]] = {}
    unplanned = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("每个工作包须包含 id、title、summary 和 task_ids。")
        key, title, summary, children = (item.get(k) for k in ("id", "title", "summary", "task_ids"))
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", key) or key in names:
            raise ValueError("工作包编号须唯一，只能使用字母、数字、下划线和连字符。")
        if not isinstance(title, str) or not isinstance(summary, str) or not 1 <= len(title.strip()) <= 60 or not 1 <= len(summary.strip()) <= 160:
            raise ValueError("工作包须有明确的标题和产出简介。")
        if not isinstance(children, list) or not children:
            raise ValueError("每个工作包至少包含一个小任务。")
        ws_files: set[str] = set()
        for tid in children:
            if not isinstance(tid, str) or tid not in ids or tid in assigned:
                raise ValueError("小任务必须真实存在，且不能在多个工作包重复出现。")
            assigned.add(tid)
            for field in ("target_files", "test_files"):
                paths = task_map[tid].get(field, [])
                if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
                    raise ValueError(f"任务 {tid} 的 {field} 必须是文件路径数组。")
                if allowed_files is not None:
                    unplanned.extend(f"{tid}.{field}: {path}" for path in paths if path not in allowed_files)
            ws_files.update(task_map[tid].get("target_files", []))
            if exclusive_files:
                ws_files.update(task_map[tid].get("test_files", []))
        layer = item.get("layer")
        if exclusive_files:
            seen = layer_files.setdefault(None, {})
            for path in sorted(ws_files):
                owner = seen.setdefault(path, key)
                if owner != key:
                    raise ValueError(f"工作包 {owner} 与 {key} 重复声明写入 {path}。保留 {owner} 为单一文件所有者，必须将 {key} 及其他工作包所有任务的 target_files 和 test_files 中的 {path} 移除（置为 []），仅通过 depends_on 消费。")
        elif isinstance(layer, int):
            seen = layer_files.setdefault(layer, {})
            for f in ws_files:
                if f in seen and seen[f] != key:
                    raise ValueError(f"同层(layer={layer})工作包 {seen[f]} 与 {key} 存在 target_files 冲突：{f}")
                seen[f] = key
        names.add(key)
        entry = {"id": key, "title": title.strip(), "summary": summary.strip(), "task_ids": children[:]}
        if isinstance(layer, int):
            entry["layer"] = layer
        groups.append(entry)
    if unplanned:
        raise ValueError("以下路径未在 repo_layout 中声明：" + "；".join(unplanned)
                         + "。请逐项改用已声明的同类文件，允许将多条断言合并到相关测试文件。")
    if assigned != ids:
        raise ValueError("有小任务未归入工作包，请将全部小任务恰好归组一次。")
    return route_terminal_checks(groups, tasks) if exclusive_files else groups


def validate_traceability(tasks, spec):
    """Ensure requirement_ids, module_ids, and design_refs in tasks have no dangling references."""
    req_ids = {r["id"] for r in (spec.get("requirements") or []) if isinstance(r, dict) and r.get("id")}
    mod_ids = {m["id"] for m in (spec.get("modules") or []) if isinstance(m, dict) and m.get("id")}
    design_ids = {d["id"] for d in (spec.get("design_items") or []) if isinstance(d, dict) and d.get("id")}
    for task in tasks:
        tid = task.get("id", "<unknown>")
        for rid in task.get("requirement_ids") or []:
            if rid not in req_ids:
                raise ValueError(f"任务 {tid} 引用了不存在的 requirement_id: {rid}")
        for mid in task.get("module_ids") or []:
            if mid not in mod_ids:
                raise ValueError(f"任务 {tid} 引用了不存在的 module_id: {mid}")
        for did in task.get("design_refs") or []:
            if did not in design_ids:
                raise ValueError(f"任务 {tid} 引用了不存在的 design_ref: {did}")


def assign_crosscutting_writes(tasks, groups):
    """Delegate a duplicate write only when the plan already names its sole producer."""
    if not isinstance(groups, list) or not all(isinstance(g, dict) for g in groups):
        return []
    by_task = {tid: g.get("id") for g in groups for tid in (g.get("task_ids") or [])
               if isinstance(tid, str)}
    writes = {}
    for task in tasks:
        paths = task.get("target_files", [])
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            return []
        for path in paths:
            writes.setdefault(path, []).append(task)
    moved = []
    for path, writers in writes.items():
        if len(writers) != 2:
            continue
        a, b = writers
        if by_task.get(a.get('id')) == by_task.get(b.get('id')):
            continue
        for owner, consumer in ((a, b), (b, a)):
            deps = {d.get("task_id") for d in consumer.get("depends_on", []) if isinstance(d, dict)}
            if owner.get("id") not in deps or len(consumer["target_files"]) < 2:
                continue
            text = consumer.get("description")
            if not text or not owner.get("description"):
                continue
            consumer["target_files"].remove(path)
            owner["description"] += f" 协作约束：承担 {consumer['id']} 中仅涉及 {path} 的部分。{text}"
            consumer["description"] += f" {path} 由上游 {owner['id']} 实现，本任务仅消费其产物。"
            moved.append((path, owner["id"], consumer["id"]))
            break
    return moved


def route_terminal_checks(groups, tasks):
    """Resolve packaging-only cycles without moving writers or changing task edges."""
    from graphlib import CycleError, TopologicalSorter

    dependencies = {t['id']: {e['task_id'] for e in t.get('depends_on', [])} for t in tasks}
    downstream = set().union(*dependencies.values())

    def cycle(packages):
        owners = {tid: g['id'] for g in packages for tid in g['task_ids']}
        graph = {g['id']: set() for g in packages}
        for tid, sources in dependencies.items():
            if tid not in owners or not sources <= owners.keys():
                return set()  # leave invalid IDs to task validation
            graph[owners[tid]].update(owners[k] for k in sources if owners[k] != owners[tid])
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            return set(error.args[1])
        return set()

    involved = cycle(groups)
    if not involved:
        return groups
    for task in tasks:
        key = task['id']
        if (task.get('kind') != 'verification' or key in downstream
                or task.get('target_files') or task.get('test_files')):
            continue
        source = next(g for g in groups if key in g['task_ids'])
        if source['id'] not in involved or len(source['task_ids']) == 1:
            continue
        for dest in groups:
            if (dest == source or dest['id'] not in involved
                    or not dependencies[key].intersection(dest['task_ids'])):
                continue
            moved = [dict(g, task_ids=[t for t in g['task_ids'] if t != key]
                          + ([key] if g == dest else [])) for g in groups]
            if not cycle(moved):
                return moved
    raise ValueError("工作包依赖成环，请将终端验证移到依赖完成后并保持文件唯一归属：" + ", ".join(sorted(involved)))
