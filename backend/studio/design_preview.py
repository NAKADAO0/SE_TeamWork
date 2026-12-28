"""Read-only V3 logic/engineering preflight. Never writes or confirms a plan.

V3 describes the business domain (adapted from fxy's design_steps); engineering
V2 describes executable components. Keep both separate from legacy DetailedDesign.
"""
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import blueprint
from .contract_gate import fingerprint
from .models import ApiContract, DataEntity, ProcessFlow
from .sandbox import resolve_file

Text = Annotated[str, Field(min_length=1, max_length=16000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Boundary(Strict):
    module_id: Text
    requirement_ids: list[Text] = Field(min_length=1)
    responsibility: Text
    directory: Text
    depends_on: list[Text] = Field(default_factory=list)
    owns: list[Text] = Field(default_factory=list)


class Layout(Strict):
    path: Text
    kind: Literal["file", "directory"]
    role: Literal["scaffold", "contract", "backend", "frontend", "test"]
    owner_module: Text
    responsibility: Text


class Entity(DataEntity):
    model_config = ConfigDict(extra="forbid")
    owner: Text
    constraints: list[Text] = Field(default_factory=list)
    references: list[Text] = Field(default_factory=list)


class Transition(Strict):
    source: Text
    event: Text
    target: Text
    condition: Text
    effect: Text
    actor: Text
    idempotency: Text


class StateMachine(Strict):
    entity: Text
    enum: Text
    transitions: list[Transition] = Field(min_length=1)
    conflicts: Text


class Endpoint(ApiContract):
    model_config = ConfigDict(extra="forbid")
    id: Text
    owner: Text
    success_status: int = Field(ge=200, le=299)
    permission: Text
    idempotency: Text
    auth_required: bool
    request_schema: dict[str, object]
    response_schema: dict[str, object]
    error_codes: list[Text]


class Flow(ProcessFlow):
    model_config = ConfigDict(extra="forbid")
    requirement_ids: list[Text] = Field(min_length=1)
    module_ids: list[Text] = Field(min_length=1)
    contract_ids: list[Text] = Field(default_factory=list)
    transitions: list[Text] = Field(default_factory=list)


class LogicalDesign(Strict):
    design_version: Literal[3] = 3
    target_stack: dict[str, str]
    boundaries: list[Boundary] = Field(min_length=1, max_length=300)
    repo_layout: list[Layout] = Field(min_length=1, max_length=5000)
    entities: list[Entity] = Field(default_factory=list)
    shared_types: dict[str, Text] = Field(default_factory=dict)
    enums: dict[str, list[Text]] = Field(default_factory=dict)
    state_machines: list[StateMachine] = Field(default_factory=list)
    invariants: list[Text] = Field(default_factory=list)
    api_contracts: list[Endpoint] = Field(default_factory=list)
    flows: list[Flow] = Field(min_length=1, max_length=3000)


class PreviewBody(Strict):
    expected_sequence: int = Field(ge=1)
    logical: LogicalDesign
    engineering: blueprint.Engineering | None = None
    component_mapping: dict[str, str] = Field(default_factory=dict)
    profile: blueprint.Id = "local"


def _refs(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "$ref" and isinstance(child, str):
                yield child.rsplit("/", 1)[-1]
            else:
                yield from _refs(child)
    elif isinstance(value, list):
        for item in value:
            yield from _refs(item)


def preview(state, body: PreviewBody, *, legacy=False):
    """Report structural and runner blockers separately, using the run's own spec."""
    doc = body.logical
    specification = state.get("spec") or {}
    required = {r["id"] for r in specification.get("requirements", [])}
    issues = []

    def issue(code, ref, message):
        issues.append(dict(code=code, reference=ref, message=message))

    def exact_set(values, allowed, code, ref, *, complete=False):
        observed = set(values)
        if observed - allowed:
            issue(code, ref, "未知引用: " + ", ".join(sorted(observed - allowed)))
        if complete and allowed - observed:
            issue(code, ref, "缺少引用: " + ", ".join(sorted(allowed - observed)))

    def index(items, key, code):
        rows = {}
        for row in items:
            ref = key(row)
            if ref in rows:
                issue(code, ref, "重复编号")
            rows[ref] = row
        return rows

    if not required:
        issue("requirements_missing", "spec", "本次运行尚无结构化需求，先完成需求分析")
    backend = doc.target_stack.get("backend", "").strip().lower()
    if not backend:
        issue("stack_missing", "target_stack", "缺少明确的技术栈")
    modules = index(doc.boundaries, lambda b: b.module_id, "module_duplicate")
    ids = set(modules)
    exact_set([r for b in doc.boundaries for r in b.requirement_ids], required,
              "module_requirements", "boundaries", complete=True)
    directories = {}
    for b in doc.boundaries:
        exact_set(b.depends_on, ids - {b.module_id}, "module_dependency", b.module_id)
        try:
            if b.directory != ".":
                resolve_file(Path.cwd(), b.directory)
            key = b.directory.casefold()
            if key in directories:
                issue("module_directory", b.module_id, "目录与其他模块重复")
            directories[key] = b.module_id
        except ValueError as exc:
            issue("module_directory", b.module_id, str(exc))
    try:
        TopologicalSorter({b.module_id: b.depends_on for b in doc.boundaries}).prepare()
    except CycleError:
        issue("module_cycle", "boundaries", "模块依赖存在环")

    paths = index(doc.repo_layout, lambda r: r.path.casefold(), "layout_duplicate")
    files = [r for r in doc.repo_layout if r.kind == "file"]
    for r in doc.repo_layout:
        try:
            resolve_file(Path.cwd(), r.path)
        except ValueError as exc:
            issue("layout_path", r.path, str(exc))
        if r.owner_module not in modules:
            issue("layout_owner", r.path, "未知模块 " + r.owner_module)
        else:
            root = modules[r.owner_module].directory
            if root != "." and not (r.path.startswith(root + "/") or (r.path == root and r.kind == "directory")):
                issue("layout_owner", r.path, "文件或目录不在声明的模块目录内 " + root)
        parent = r.path.casefold().split("/")[:-1]
        while parent:
            prior = paths.get("/".join(parent))
            if prior and prior.kind == "file":
                issue("layout_kind", r.path, "声明的上级是文件而非目录 " + prior.path)
                break
            parent.pop()

    entities = index(doc.entities, lambda e: e.name, "entity_duplicate")
    names = set(entities)
    owners = {}
    for b in doc.boundaries:
        exact_set(b.owns, names, "entity_ownership", b.module_id)
        for name in b.owns:
            if name in owners:
                issue("entity_ownership", name, "实体存在多个所有者")
            owners[name] = b.module_id
    for e in doc.entities:
        if e.owner not in modules or e.owner != owners.get(e.name):
            issue("entity_ownership", e.name, "实体的 owner 未与模块 owns 一致绑定")
        exact_set(e.references, names, "entity_reference", e.name)
        index(e.fields, lambda f: f.name, "field_duplicate:" + e.name)
    enums = set(doc.enums)
    shared = set(doc.shared_types)
    if (names & enums) or (names & shared) or (enums & shared):
        issue("type_ambiguous", "shared_types", "实体、枚举、共享类型存在同名定义")
    for name, values in doc.enums.items():
        if not values or len(set(values)) != len(values):
            issue("enum_values", name, "枚举为空或值重复")
    index(doc.state_machines, lambda s: s.entity, "state_machine_duplicate")
    events = set()
    for m in doc.state_machines:
        exact_set([m.entity], names, "state_entity", m.entity)
        exact_set([m.enum], enums, "state_enum", m.entity)
        for t in m.transitions:
            events.add(m.entity + "." + t.event)
            exact_set([t.source, t.target], set(doc.enums.get(m.enum, [])), "state_value", m.entity + "." + t.event)

    endpoints = index(doc.api_contracts, lambda c: c.id, "contract_duplicate")
    index(doc.api_contracts, lambda c: c.method + " " + c.path, "contract_route_duplicate")
    for c in doc.api_contracts:
        exact_set([c.owner], ids, "contract_owner", c.id)
        exact_set([*_refs(c.request_schema), *_refs(c.response_schema)], names | enums | shared,
                  "contract_type", c.id)
    index(doc.flows, lambda f: f.name, "flow_duplicate")
    exact_set([r for f in doc.flows for r in f.requirement_ids], required,
              "flow_requirements", "flows", complete=True)
    for f in doc.flows:
        exact_set(f.requirement_ids, required, "flow_requirement", f.name)
        exact_set(f.module_ids, ids, "flow_module", f.name)
        exact_set(f.contract_ids, set(endpoints), "flow_contract", f.name)
        exact_set(f.transitions, events, "flow_transition", f.name)
        for cid in f.contract_ids:
            if cid in endpoints and endpoints[cid].owner not in f.module_ids:
                issue("flow_contract_owner", f.name, "流程未包含接口所有者 " + cid)

    policy = state.get("project_rules") or {}
    prior = state.get("detailed_design") or {}
    old_backend = (prior.get("target_stack") or {}).get("backend", "").lower()
    floor = (policy.get("standard") or {}).get("coverage_floor")
    if old_backend == "fastapi" or backend == "fastapi":
        floor = max(80, floor or 0)
    compiled = None
    runner_blockers = []
    if body.engineering is None:
        if not legacy:
            issue("engineering_missing", "engineering", "尚缺可执行组件与验收场景；不猜测文件名或运行命令")
    else:
        eng = body.engineering
        component_ids = {c.id for c in eng.components}
        exact_set(body.component_mapping.keys(), ids, "component_mapping", "component_mapping", complete=True)
        exact_set(body.component_mapping.values(), component_ids, "component_mapping", "component_mapping", complete=True)
        exact_set([r.id for r in eng.requirements], required, "engineering_requirements", "requirements", complete=True)
        for r in eng.requirements:
            if not r.required:
                issue("acceptance_downgrade", r.id, "不得把当前需求降为非必选")
        eng_contracts = {c.id for c in eng.contracts}
        for cid, c in endpoints.items():
            if cid not in eng_contracts:
                issue("engineering_contract", cid, "没有对应的工程契约")
            elif not any(cid in part.provides and part.id == body.component_mapping.get(c.owner) for part in eng.components):
                issue("engineering_contract_owner", cid, "工程契约提供方与逻辑模块所有者不匹配")
        try:
            raw = eng.model_dump(mode="json")
            layout = [r.model_dump(exclude={"kind"}) for r in files]
            compiled = blueprint.compile_engineering(raw, profile=body.profile, layout=layout)
            for r in files:
                if blueprint.owner(r.path, {c.id: c for c in eng.components}) != body.component_mapping.get(r.owner_module):
                    issue("component_file_owner", r.path, "工程组件与逻辑模块文件归属不一致")
            selected = set(compiled["required"])
            checked_contracts = {cid for c in eng.scenarios if c.id in selected for cid in c.contracts}
            for cid in endpoints:
                if cid not in checked_contracts:
                    issue("contract_acceptance", cid, "当前 profile 的必选工程验收没有覆盖该接口")
            runner_blockers = list(compiled["blockers"])
        except (ValueError, ValidationError) as exc:
            issue("engineering_invalid", "engineering", str(exc))
        if floor is not None:
            # Current multi-component runner doesn't implement the legacy coverage floor.
            issue("coverage_migration", "engineering", f"当前工程 V2 不能证明已声明的 {floor}% 覆盖率门槛，先保留旧验收路径")

    inputs = body.model_dump(mode="json", exclude={"expected_sequence"})
    digest = fingerprint(["design-preview-v1", specification, policy, prior, inputs])
    return dict(preview_version=1, run_id=state["id"], sequence=state["sequence"], digest=digest,
                preview_ready=not issues and not runner_blockers, confirmed=False, executable=False,
                issues=issues, runner_blockers=runner_blockers, engineering=compiled,
                retained_acceptance=dict(digest=policy.get("digest"), status=policy.get("status"),
                                         coverage_floor=floor, unchanged=True))
