"""Compile local task references and explicit package transfers into TaskPlan."""
from graphlib import TopologicalSorter
from typing import Literal

from pydantic import Field

from .module_contracts import Packet


class Task(Packet):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,30}$")
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    kind: Literal["implementation", "verification", "integration", "support"]
    role: str
    stage: str
    requirement_ids: list[str] = Field(min_length=1)
    design_refs: list[str] = []
    files: list[str] = []
    acceptance: list[str] = Field(min_length=1)
    hours: int = Field(ge=1)
    basis: str = Field(min_length=1)
    depends_on: dict[str, str] = {}
    exports: list[str] = []
    consumes: list[str] = []


class LocalPlan(Packet):
    tasks: list[Task] = Field(min_length=1)
    assumptions: list[str] = []
    questions: list[str] = []


def check_local(plan, context):
    p = context["package"]
    tasks = {t.id: t for t in plan.tasks}
    if len(tasks) != len(plan.tasks):
        raise ValueError("包内任务 ID 重复")
    files = {f["path"] for f in context["files"]}
    if files != {f for t in plan.tasks for f in t.files}:
        raise ValueError("须覆盖且仅写入本包文件：" + str(sorted(files)))
    for field, kind in (("implements", "implementation"), ("verifies", "verification")):
        missing = set(p[field]) - {r for t in plan.tasks if t.kind == kind for r in t.requirement_ids}
        if missing:
            raise ValueError(f"缺少 {kind} 任务：{sorted(missing)}")
    exports = [x for t in plan.tasks for x in t.exports]
    if sorted(exports) != sorted(context["exports"]):
        raise ValueError("每个 exports 交付编号必须由唯一任务产出")
    if {x for t in plan.tasks for x in t.consumes} != set(context["consumes"]):
        raise ValueError("consumes 必须覆盖全部且仅限声明的上游交付")
    for t in plan.tasks:
        if t.role not in context["roles"] or t.stage not in context["stages"]:
            raise ValueError(f"{t.id} 角色或阶段超出模板")
        if context["base"] and t.kind != "support":
            raise ValueError("基座只允许 support 任务")
        if set(t.requirement_ids) - {r["id"] for r in context["requirements"]}:
            raise ValueError(f"{t.id} 需求引用越界")
        if set(t.design_refs) - {d["id"] for d in context["design_items"]}:
            raise ValueError(f"{t.id} 设计引用越界")
        if any(len(a) < 4 for a in t.acceptance):
            raise ValueError(f"{t.id} 验收条件至少四个字")
        if set(t.depends_on) - tasks.keys() or not all(t.depends_on.values()):
            raise ValueError(f"{t.id} 本地依赖不存在或缺少原因")
    order = TopologicalSorter({t.id: t.depends_on for t in plan.tasks}).static_order()
    ordered = [tasks[key] for key in order]
    result = plan.model_copy(update={"tasks": ordered})
    export_coverage(result, context)
    return result


def export_coverage(plan, context):
    covered = {}
    for t in plan.tasks:
        sources = [covered[k] for k in t.depends_on]
        sources.extend(context["upstream_coverage"][x] for x in t.consumes)
        covered[t.id] = set().union(*sources)
        if t.kind == "implementation":
            covered[t.id].update(t.requirement_ids)
        if t.kind == "verification":
            missing = set(t.requirement_ids) - covered[t.id]
            if missing:
                raise ValueError(f"{t.id} 必须依赖被测实现或消费上游交付：{sorted(missing)}")
    return {x: sorted(covered[t.id]) for t in plan.tasks for x in t.exports}


def merge(packages, contexts, plans):
    result = dict(tasks=[], workstreams=[], assumptions=[], clarifications=[])
    exports, outputs = {}, {}
    types = dict(implementation="implementation", verification="verification_report",
                 integration="integration_report", support="support_artifact")
    for p in packages:
        ctx, local = contexts[p.id], plans[p.id]
        files = {f["path"]: f for f in ctx["files"]}
        ids = {t.id: f"{p.id}-{t.id}" for t in local.tasks}
        layer = 0 if ctx["base"] else 2 if any(t.kind == "integration" for t in local.tasks) else 1
        result["workstreams"].append(dict(id=p.id, title=p.title, summary=p.summary,
                                          layer=layer, task_ids=list(ids.values())))
        result["assumptions"].extend(local.assumptions)
        for q in local.questions:
            result["clarifications"].append(dict(id=f"Q{len(result['clarifications'])+1}",
                                                 question=q, related_ids=list(ids.values())))
        for t in local.tasks:
            tid = ids[t.id]
            inputs = [dict(source="design", ref=ref, type="design_contract") for ref in t.design_refs]
            deps = {ids[k]: reason for k, reason in t.depends_on.items()}
            for x in t.consumes:
                source = exports[x]
                deps[source] = ctx["consumes"][x]
            for source in deps:
                out = outputs[source]
                inputs.append(dict(source="task_output", ref=f"{source}/{out['id']}", type=out["type"]))
            description = "；".join(ctx["exports"][x] for x in t.exports) or t.title
            outputs[tid] = dict(id=f"OUT-{tid}", type=types[t.kind], description=description)
            exports.update({x: tid for x in t.exports})
            owners = {files[path]["owner_module"] for path in t.files}
            modules = [m["id"] for m in ctx["modules"] if m["id"] in owners or
                       (not owners and set(m.get("requirement_ids", [])) & set(t.requirement_ids))]
            result["tasks"].append(dict(
                id=tid, title=t.title, description=t.description, kind=t.kind, stage=t.stage, role=t.role,
                requirement_ids=t.requirement_ids, module_ids=modules, design_refs=t.design_refs,
                target_files=[f for f in t.files if files[f]["role"] != "test"],
                test_files=[f for f in t.files if files[f]["role"] == "test"],
                inputs=inputs, outputs=[outputs[tid]], acceptance=t.acceptance,
                depends_on=[dict(task_id=k, reason=v) for k, v in deps.items()],
                priority=len(result["tasks"])+1, estimated_effort=dict(value=t.hours, unit="人时", basis=t.basis)))
    return result
