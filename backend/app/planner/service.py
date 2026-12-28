"""生成主流程：预检 → 调用 → 校验 → 最多一次修复 → 返回四种状态之一。"""
import hashlib
import os
import json
import time
import uuid

from . import fields as F
from .models import GenerationResult, PlanIssue, ProviderError, Trace
from .prompt import PROMPT_VERSION, build_messages, build_repair_messages
from .providers import Provider
from .rules import errors, precheck, validate
from .workstreams import validate_traceability, validate_workstreams

# 给成员 5 的作业状态映射，直接照抄即可
JOB_STATUS = {
    "ok": "succeeded",
    "needs_clarification": "needs_clarification",
    "invalid_output": "invalid_output",
    "failed": "failed",
}

MAX_ATTEMPTS = 2  # 首次 + 一次修复，对应 V03


def _int(value, default=1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def spec_id_of(spec: dict) -> str:
    """规格没有 spec_id 时，用内容摘要生成一个稳定的编号，保证同输入同编号。"""
    raw = json.dumps(spec, ensure_ascii=False, sort_keys=True)
    return "SPEC-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def _sanitize_tasks(tasks: list, top_assumptions: list, top_clarifications: list) -> list:
    """只剥离模型误放到 task 内部的顶层字段及规范化 design 输入的产物类型别名，不捏造业务内容。"""
    allowed_task_keys = {F.out(F.TASK, k) for k in F.TASK}
    cleaned = []
    for raw_t in tasks:
        if not isinstance(raw_t, dict):
            cleaned.append(raw_t)
            continue
        t = dict(raw_t)
        # 若模型把 assumptions/clarifications 放到了任务内部，提到顶层并移除多余键
        extra_assump = t.pop("assumptions", None)
        if isinstance(extra_assump, list):
            for a in extra_assump:
                if isinstance(a, str) and a.strip() and a not in top_assumptions:
                    top_assumptions.append(a)
        extra_clar = t.pop("clarifications", None)
        if isinstance(extra_clar, list):
            for c in extra_clar:
                if isinstance(c, dict) and c not in top_clarifications:
                    top_clarifications.append(c)

        # 规范化输入引用：source=design 的 type 统一对齐契约枚举 design_contract
        if isinstance(t.get("inputs"), list):
            norm_inputs = []
            for inp in t["inputs"]:
                if isinstance(inp, dict):
                    item = {k: inp[k] for k in ("source", "ref", "type") if k in inp}
                    if item.get("source") == "design":
                        item["type"] = "design_contract"
                    norm_inputs.append(item)
                else:
                    norm_inputs.append(inp)
            t["inputs"] = norm_inputs

        if isinstance(t.get("outputs"), list):
            t["outputs"] = [
                {k: out[k] for k in ("id", "type", "description") if k in out}
                if isinstance(out, dict) else out
                for out in t["outputs"]
            ]

        if isinstance(t.get("depends_on"), list):
            t["depends_on"] = [
                {k: dep[k] for k in ("task_id", "reason") if k in dep}
                if isinstance(dep, dict) else dep
                for dep in t["depends_on"]
            ]

        cleaned.append({k: v for k, v in t.items() if k in allowed_task_keys})
    return cleaned


def envelope(plan: dict, spec: dict, template: dict, config: dict,
             mode: str, trace_id: str) -> dict:
    """补上成员 3 的 TaskPlan schema 要求的外层字段。

    schema 见 backend/app/contracts/schema/task_plan.schema.json（main 分支）。
    """
    if not isinstance(plan, dict):
        return plan

    roles = template.get("allowed_roles") or ["backend"]
    raw_tasks = F.pick(plan, F.PLAN, "tasks", []) or []
    assumptions = list(F.pick(plan, F.PLAN, "assumptions", []) or [])
    clarifications = list(F.pick(plan, F.PLAN, "clarifications", []) or [])
    tasks = _sanitize_tasks(raw_tasks, assumptions, clarifications)

    return {
        F.out(F.PLAN, "schema_version"): F.SCHEMA_VERSION,
        F.out(F.PLAN, "plan_id"): str(F.pick(plan, F.PLAN, "plan_id", "") or f"PLAN-{trace_id}"),
        F.out(F.PLAN, "revision"): _int(F.pick(plan, F.PLAN, "revision", 1)),
        F.out(F.PLAN, "spec_ref"): {
            "spec_id": str(spec.get("spec_id") or spec_id_of(spec)),
            "version": _int(spec.get("version"), 1),
        },
        F.out(F.PLAN, "template_ref"): {
            "template_id": str(template.get("template_id") or "default"),
            "version": _int(template.get("version"), 1),
        },
        F.out(F.PLAN, "config"): {
            "max_concurrency": _int(config.get("max_concurrency"), 2),
            "role_capacity": config.get("role_capacity") or {r: 1 for r in roles},
            "ordering": config.get("ordering") or ["priority", "task_id"],
        },
        F.out(F.PLAN, "generation_mode"): mode,
        F.out(F.PLAN, "tasks"): tasks,
        F.out(F.PLAN, "assumptions"): assumptions,
        F.out(F.PLAN, "clarifications"): clarifications,
    }


def _parse(raw: str):
    """容忍被 markdown 围栏包裹的输出；剥离后仍要过校验。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    try:
        return json.loads(text), None
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1]), None
            except ValueError:
                pass
    return None, PlanIssue("E001", "error", "输出不是合法 JSON")


def _validate_with_contracts(plan: dict, spec: dict, template: dict) -> list[PlanIssue]:
    """当输入为完整契约 DesignSpec 时，叠加成员 3 权威校验器以确保零契约误差。"""
    if (
        spec.get("schema_version") != F.SCHEMA_VERSION
        or not spec.get("modules")
        or not spec.get("design_items")
        or not spec.get("constraints")
    ):
        return []
    try:
        from ..validation.validator import validate_task_plan
    except Exception:
        return []
    tpl_doc = {
        "schema_version": F.SCHEMA_VERSION,
        "template_id": str(template.get("template_id") or "default"),
        "version": _int(template.get("version"), 1),
        "name": str(template.get("name") or "默认模板"),
        "description": str(template.get("description") or "工作流模板"),
        "stages": list(template.get("stages") or ["design", "implement", "verify", "integrate"]),
        "allowed_roles": list(template.get("allowed_roles") or ["backend", "frontend", "qa"]),
        "require_verification": bool(template.get("require_verification", True)),
    }
    report = validate_task_plan(plan, spec=spec, template=tpl_doc)
    return [
        PlanIssue(
            code=i.code,
            severity=i.severity,
            message=i.message,
            object_id=i.object_id,
            field_path=i.field_path,
        )
        for i in report.issues
    ]


def _run_validation(plan: dict, spec: dict, template: dict, *, require_handoff=False) -> list[PlanIssue]:
    issues = validate(plan, spec, template)
    existing = {(i.severity, i.field_path, i.message) for i in issues}
    for extra in _validate_with_contracts(plan, spec, template):
        key = (extra.severity, extra.field_path, extra.message)
        if key not in existing:
            existing.add(key)
            issues.append(extra)
    # A multi-requirement plan with separate verification should contain a
    # concrete handoff. Leave genuinely serial or single-role templates alone.
    if (require_handoff and not errors(issues) and len(F.pick(spec, F.SPEC, "requirements", []) or []) > 1
            and template.get("require_verification", True)
            and {"qa"} < set(template.get("allowed_roles") or [])):
        tasks = F.pick(plan, F.PLAN, "tasks", []) or []
        roles = {F.pick(task, F.TASK, "id"): F.pick(task, F.TASK, "role") for task in tasks
                 if isinstance(task, dict)}
        has_handoff = any(
            (source_role := roles.get(F.pick(dep, F.DEPEND, "task_id") if isinstance(dep, dict) else dep))
            and source_role != F.pick(task, F.TASK, "role")
            for task in tasks if isinstance(task, dict)
            for dep in (F.pick(task, F.TASK, "depends_on", []) or []) if isinstance(dep, (dict, str))
        )
        if not has_handoff:
            issues.append(PlanIssue("E_ROLE_HANDOFF", "error",
                "多需求计划缺少跨角色交接。请明确一条实际的实现→验证或实现→集成依赖，写明消费的产物；不要凭空添加依赖。",
                field_path="tasks[].depends_on"))
    return issues


def generate(
    spec: dict,
    template: dict,
    config: dict,
    provider: Provider,
    trace_id: str | None = None,
    *,
    require_workstreams: bool = False,
    proposal_handoff: dict | None = None,
    previous_output: str | None = None,
) -> GenerationResult:
    started = time.time()
    trace = Trace(
        mode=provider.name,
        model=str(getattr(provider, "model", "") or ""),
        prompt_version=PROMPT_VERSION,
        trace_id=trace_id or uuid.uuid4().hex[:12],
    )

    # 1. 规格不够用就直接说，不调模型（可复现，不依赖模型心情）
    gaps = precheck(spec)
    if gaps:
        trace.attempts = 0
        trace.latency_ms = int((time.time() - started) * 1000)
        return GenerationResult("needs_clarification", gaps=gaps, trace=trace)

    messages = build_messages(spec, template, config, proposal_handoff)

    # 2. 首次调用
    try:
        raw = previous_output if previous_output is not None else provider.complete(messages)
    except ProviderError as e:
        trace.attempts = 1
        trace.latency_ms = int((time.time() - started) * 1000)
        return GenerationResult("failed", issues=[PlanIssue("E900", "error", str(e))], trace=trace)

    generation_mode = (
        provider.name
        if provider.name in ("live_llm", "offline_rule", "fixture_replay", "curated_example")
        else "live_llm"
    )
    live = generation_mode == "live_llm"

    # Studio 单独传递本轮蓝图，独立规划调用仍可从规格读取。
    design = (proposal_handoff or {}).get("detailed_design") or spec.get("detailed_design")
    layout = design.get("repo_layout") if isinstance(design, dict) else None
    windows = isinstance(design, dict) and (design.get("target_stack") or {}).get("backend") == "windows-desktop"
    allowed_files = None
    file_roles = None
    if isinstance(layout, list):
        allowed_files = {
            item["path"] for item in layout
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }
        file_roles = {
            item["path"]: item.get("role", "") for item in layout
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }
        # 兼容项目严格规则契约中显式声明的 owned_files，避免与 repo_layout 轻微命名差异互锁。
        handoff_rules = (proposal_handoff or {}).get("project_rules") or spec.get("project_rules") or {}
        if isinstance(handoff_rules, dict):
            strict_ws = (
                ((handoff_rules.get("structured") or {}).get("workstreams"))
                or (((handoff_rules.get("strict_contract") or {}).get("contract") or {}).get("workstreams"))
                or []
            )
            for ws in strict_ws:
                if not isinstance(ws, dict):
                    continue
                for rel in (ws.get("owned_files") or []):
                    if not isinstance(rel, str) or not rel.strip():
                        continue
                    norm = rel.strip().replace("\\", "/")
                    allowed_files.add(norm)
                    if norm not in file_roles:
                        if norm.startswith("tests/"):
                            file_roles[norm] = "test"
                        elif norm.startswith("static/"):
                            file_roles[norm] = "frontend"
                        elif norm.startswith("docs/"):
                            file_roles[norm] = "docs"
                        else:
                            file_roles[norm] = "backend"

    def inspect_output(output):
        payload, parse_issue = _parse(output)
        if parse_issue:
            return None, [parse_issue]
        if not isinstance(payload, dict):
            return None, [PlanIssue("E001", "error", "规划输出的顶层须为 JSON 对象。")]
        plan = envelope(payload, spec, template, config, generation_mode, trace.trace_id)
        if windows and proposal_handoff and all(
                isinstance(t, dict) for t in plan['tasks']):
            from ...chat_mode import chat_enabled
            if chat_enabled():
                from .workstreams import assign_crosscutting_writes
                assign_crosscutting_writes(plan['tasks'], payload.get('workstreams'))
        issues = _run_validation(plan, spec, template, require_handoff=live)
        if require_workstreams or "workstreams" in payload:
            if not all(isinstance(task, dict) for task in plan["tasks"]):
                return plan, issues
            try:
                groups = payload.get("workstreams")
                try:
                    plan["workstreams"] = validate_workstreams(
                        groups, plan["tasks"], allowed_files=allowed_files, exclusive_files=windows,
                        file_roles=file_roles,
                    )
                except ValueError as conflict:
                    if not proposal_handoff or "存在 target_files 冲突" not in str(conflict):
                        raise
                    # Keep writes to the same file within one worktree.
                    validate_workstreams(
                        [dict(group, layer=None) if isinstance(group, dict) else group for group in groups],
                        plan["tasks"], allowed_files=allowed_files,
                    )
                    groups = [dict(group) for group in groups]
                    files = {task["id"]: set(task.get("target_files", [])) for task in plan["tasks"]}
                    while True:
                        owners = {}
                        pair = None
                        for index, group in enumerate(groups):
                            for tid in group.get("task_ids", []):
                                for path in files.get(tid, ()):
                                    key = (group.get("layer"), path)
                                    owner = owners.setdefault(key, index)
                                    if owner != index and key[0] is not None:
                                        pair = owner, index
                                        break
                                if pair:
                                    break
                            if pair:
                                break
                        if not pair:
                            break
                        owner, index = pair
                        groups[owner]["task_ids"] = groups[owner]["task_ids"] + groups.pop(index)["task_ids"]
                    plan["workstreams"] = validate_workstreams(
                        groups, plan["tasks"], allowed_files=allowed_files, file_roles=file_roles,
                    )
                validate_traceability(plan["tasks"], spec)
                if isinstance(design, dict) and design.get("engineering_v2") is not None:
                    from ...studio.blueprint import compile_design
                    compile_design(design, plan)
            except ValueError as exc:
                issues.append(PlanIssue("E_WORKSTREAMS", "error", str(exc), field_path="workstreams"))
        return plan, issues

    trace.attempts = int(previous_output is None)
    plan, issues = inspect_output(raw)
    if previous_output is not None and errors(issues):
        return GenerationResult("invalid_output", issues=issues, trace=trace, rejected_output=raw)

    # 3. 有 error 才修复（最多 2 轮自动打回）；只有 warning 直接通过
    if errors(issues):
        cur_raw = raw
        cur_plan = plan
        cur_issues = issues
        for attempt in range(2, 4):
            messages = build_repair_messages(spec, template, config, cur_raw, errors(cur_issues), proposal_handoff)
            try:
                cur_raw = provider.complete(messages)
                trace.attempts = attempt
            except ProviderError as e:
                trace.latency_ms = int((time.time() - started) * 1000)
                return GenerationResult(
                    "failed",
                    issues=[PlanIssue("E900", "error", "修复调用失败：" + str(e))],
                    trace=trace,
                    rejected_output=cur_raw,
                )
            cur_plan, cur_issues = inspect_output(cur_raw)
            if not errors(cur_issues):
                plan, issues = cur_plan, cur_issues
                break
        else:
            # 若 2 轮后仍仅剩第 0 层混装、工作包依赖成环或基座 scaffold 重复写类阻塞，使用确定性修复自动收敛。
            err_list = errors(cur_issues)
            if (
                isinstance(design, dict)
                and cur_plan
                and err_list
                and all(
                    i.code == "E_WORKSTREAMS"
                    and (
                        "ORCH-LAYER0-01" in i.message
                        or "ORCH-CYCLE-01" in i.message
                        or "ORCH-SCOPE-01" in i.message
                        or "工作包依赖成环" in i.message
                    )
                    for i in err_list
                )
            ):
                from ...studio.preflight_repair import (
                    repair_duplicate_writes,
                    repair_layer0_mix,
                    repair_workstream_cycle,
                )
                repair_input = dict(cur_plan)
                if not repair_input.get("workstreams"):
                    parsed_raw, _ = _parse(cur_raw)
                    if isinstance(parsed_raw, dict) and isinstance(parsed_raw.get("workstreams"), list):
                        repair_input["workstreams"] = parsed_raw["workstreams"]
                fixed_plan, layer_repairs = repair_layer0_mix(design, repair_input)
                fixed_plan, cycle_repairs = repair_workstream_cycle(design, fixed_plan)
                dup_repairs = []
                for _ in range(4):
                    next_plan, step_dups = repair_duplicate_writes(design, fixed_plan)
                    if not step_dups:
                        break
                    fixed_plan = next_plan
                    dup_repairs.extend(step_dups)
                if layer_repairs or cycle_repairs or dup_repairs:
                    fixed_plan, fixed_issues = inspect_output(json.dumps(fixed_plan, ensure_ascii=False))
                    if not errors(fixed_issues):
                        plan, issues = fixed_plan, fixed_issues
                        cur_issues = fixed_issues
            if errors(cur_issues):
                trace.latency_ms = int((time.time() - started) * 1000)
                return GenerationResult(
                    "invalid_output",
                    issues=cur_issues,
                    trace=trace,
                    rejected_output=cur_raw,
                )

    trace.latency_ms = int((time.time() - started) * 1000)
    return GenerationResult("ok", plan=plan, issues=issues, trace=trace)


def summary(result: GenerationResult) -> str:
    """给 CLI 和界面用的一行摘要。"""
    t = result.trace
    head = {
        "ok": "生成成功",
        "needs_clarification": "规格信息不足",
        "invalid_output": "输出不合法",
        "failed": "调用失败",
    }[result.status]
    parts = [head, f"模式={t.mode}", f"尝试={t.attempts} 次", f"{t.latency_ms} ms"]
    if result.plan:
        parts.append(f"任务={len(result.plan.get(F.out(F.PLAN, 'tasks'), []))} 个")
    if result.gaps:
        parts.append(f"缺口={len(result.gaps)} 项")
    if result.issues:
        parts.append(f"问题={len(result.issues)} 项")
    return "｜".join(parts)
