"""Compile declarative engineering plans. A registered capability is not a shell command."""
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .sandbox import resolve_file, uses_maven

Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")]
# Planning catalogue. Executor registration is separate from schema support.
ADAPTERS = {"python.pytest", "jvm.maven", "web.node", "android.gradle",
            "desktop.windows", "client.miniapp"}
PROVIDERS = {"sql.mysql", "sql.postgres", "sql.sqlite", "cache.redis", "external"}
DRIVERS = {"journey", "http", "browser", "external", "junit", "pytest", "device"}


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Component(Spec):
    id: Id
    root: str
    adapter: Id
    build_after: list[Id] = []
    health_path: str | None = Field(None, pattern=r"^/[a-zA-Z0-9_./-]*$")
    min_version: str | None = Field(None, pattern=r"^[0-9]+(\.[0-9]+){0,2}$")
    requires: list[Id] = []
    provides: list[Id] = []
    consumes: list[Id] = []
    delivery: Literal["bundled", "source_only"] = "source_only"
    packaging_note: str | None = None


class Resource(Spec):
    id: Id
    provider: Id
    scope: Literal["run", "workstream"] = "run"
    migration_owner: Id | None = None
    migrations: list[str] = []
    seeds: list[str] = []


class Contract(Spec):
    id: Id
    source: str
    kind: Id
    version: int = Field(ge=1)


class Requirement(Spec):
    id: Id
    required: bool = True
    scenarios: list[Id]


class Check(Spec):
    id: Id
    driver: Id
    spec: str
    targets: list[Id] = []
    mode: Literal["local","mock","test","live"] | None = None
    contracts: list[Id] = []
    resources: list[Id] = []


class Profile(Spec):
    extends: Id | None = None
    required: list[Id]


class Engineering(Spec):
    schema_version: Literal[2]
    components: list[Component] = Field(min_length=1)
    resources: list[Resource] = []
    contracts: list[Contract] = []
    requirements: list[Requirement] = Field(min_length=1)
    scenarios: list[Check] = Field(min_length=1)
    checks: list[Check] = []
    profiles: dict[Id, Profile] = Field(min_length=1)
    delivery_mode: Literal["source_only", "artifacts"] = "source_only"


def normalize_v1(design):
    stack = design.get("target_stack") or {}
    adapter = "jvm.maven" if uses_maven(design) else {
        "fastapi": "python.pytest", "python-cli": "python.pytest",
        "windows-desktop": "desktop.windows", "android-native": "android.gradle",
    }.get(stack.get("backend"), "legacy")
    return dict(schema_version=1, components=[dict(id="main", root=".", adapter=adapter)],
                build_order=["main"], build_deps={"main": []}, blockers=[],
                required=["main.verify"], coverage={})


def index(items):
    values = {item.id: item for item in items}
    if len(values) != len(items):
        raise ValueError("工程蓝图包含重复 ID")
    return values


def require(refs, allowed):
    missing = set(refs).difference(allowed)
    if missing:
        raise ValueError("工程蓝图未知引用 " + ", ".join(sorted(missing)))


def owner(path, components):
    resolve_file(Path.cwd(), path)
    matches = [c.id for c in components.values() if c.root == "." or path.startswith(c.root + "/")]
    if len(matches) != 1:
        raise ValueError("文件缺少唯一组件归属 " + path)
    return matches[0]


def compile_engineering(raw, tasks=None, profile="local", layout=None):
    spec = Engineering.model_validate(raw)
    components = index(spec.components)
    resources = index(spec.resources)
    contracts = index(spec.contracts)
    requirements = index(spec.requirements)
    checks = index(spec.scenarios + spec.checks)
    roots, providers, deps = set(), {}, {}
    for c in spec.components:
        require([c.adapter], ADAPTERS)
        if c.root != ".":
            resolve_file(Path.cwd(), c.root)
        root = c.root.casefold() + "/"
        if any(root.startswith(r) or r.startswith(root) for r in roots) or (
                c.root == "." and len(components) > 1):
            raise ValueError("组件目录重叠 " + c.root)
        roots.add(root)
        require(c.build_after, components)
        require(c.requires, resources)
        require(c.provides + c.consumes, contracts)
        deps[c.id] = sorted(set(c.build_after))
        for key in c.provides:
            if key in providers:
                raise ValueError("契约重复提供 " + key)
            providers[key] = c.id
    require(contracts, providers)
    for contract in spec.contracts:
        resolve_file(Path.cwd(), contract.source)
    for resource in spec.resources:
        require([resource.provider], PROVIDERS)
        for path in resource.migrations + resource.seeds:
            resolve_file(Path.cwd(), path)
            if not resource.migration_owner or owner(path, components) != resource.migration_owner:
                raise ValueError("迁移与种子文件需要指定所属组件")
        if resource.migration_owner:
            require([resource.migration_owner], components)
            require([resource.id], components[resource.migration_owner].requires)
    order = list(TopologicalSorter(deps).static_order())
    actions = {f"{key}.{action}" for key in components for action in ("build","verify","test")}
    if actions.intersection(checks):
        raise ValueError("检查 ID 与组件动作冲突")
    scenario_ids = set(index(spec.scenarios))
    pytest_specs = set()
    for check in checks.values():
        if check.id in scenario_ids and not check.targets:
            raise ValueError("场景缺少目标组件 " + check.id)
        require([check.driver], DRIVERS)
        require(check.targets, components)
        require(check.contracts, contracts)
        require(check.resources, resources)
        for key in check.contracts:
            if providers[key] not in check.targets:
                raise ValueError("契约提供方未纳入验收场景 " + key)
        for key in check.resources:
            if not any(key in components[t].requires for t in check.targets):
                raise ValueError("场景资源未绑定目标组件 " + key)
        if check.driver == "external" and check.mode not in ("mock","test","live"):
            raise ValueError("外部检查须声明 mock、test 或 live")
        if check.mode in ("test","live") and check.driver not in ("external","device"):
            raise ValueError("真实或测试环境必须通过专用适配器")
        if check.contracts and check.driver not in ("http","external"):
            raise ValueError("接口契约验证须使用 HTTP 或外部驱动")
        resolve_file(Path.cwd(), check.spec)
        if check.driver == "pytest":
            if (len(check.targets) != 1 or components[check.targets[0]].adapter != "python.pytest"
                    or owner(check.spec, components) != check.targets[0]):
                raise ValueError("pytest 场景须绑定测试文件所属的一个 Python 组件 " + check.id)
            if not check.spec.endswith(".py") or check.mode not in (None, "local"):
                raise ValueError("pytest 场景须使用本地 Python 测试文件 " + check.id)
            if check.spec.casefold() in pytest_specs or any(
                    c.driver != "pytest" and c.spec.casefold() == check.spec.casefold() for c in checks.values()):
                raise ValueError("独立 pytest 场景不可重复使用同一测试文件 " + check.spec)
            pytest_specs.add(check.spec.casefold())
    coverage = {}
    mandatory = {key + ".build" for key in components}
    for req in spec.requirements:
        require(req.scenarios, scenario_ids)
        if req.required:
            if not req.scenarios:
                raise ValueError("必选需求缺少场景 " + req.id)
            mandatory.update(req.scenarios)
        coverage[req.id] = req.scenarios
    require([profile], spec.profiles)
    parents = {}
    for key, entry in spec.profiles.items():
        require(entry.required, actions.union(checks))
        parents[key] = [entry.extends] if entry.extends else []
        require(parents[key], spec.profiles)
    selections = {}
    for key in TopologicalSorter(parents).static_order():
        entry = spec.profiles[key]
        selections[key] = selections.get(entry.extends, mandatory).union(entry.required)

    writes, assigned = {}, set()
    paths = [item["path"] for item in layout or []]
    if len(set(p.casefold() for p in paths)) != len(paths):
        raise ValueError("工程文件路径重复")
    for path in paths:
        owner(path, components)
    for task in tasks or []:
        cid = task.get("component_id")
        if cid not in components:
            raise ValueError("任务缺少有效 component_id")
        refs = task.get("requirement_ids") or []
        require(refs, requirements)
        assigned.update(refs)
        require(task.get("contract_refs") or [], components[cid].consumes + components[cid].provides)
        require(task.get("delivery_checks") or [], selections[profile])
        reads = task.get("read_files") or []
        files = (task.get("target_files") or []) + (task.get("test_files") or [])
        if layout is not None:
            require(files + reads, paths)
        for path in reads:
            resolve_file(Path.cwd(), path)
        for path in files:
            if owner(path, components) != cid or path.casefold() in writes:
                raise ValueError("文件跨组件或重复写入 " + path)
            writes[path.casefold()] = task["id"]
    if tasks is not None:
        require([r.id for r in spec.requirements if r.required], assigned)
        require([p.casefold() for p in paths], writes)
    check_specs = []
    for key in sorted(selections[profile]):
        if key in checks:
            check_specs.append(dict(check_id=key, **checks[key].model_dump(exclude={"id"})))
        else:
            cid, action = key.rsplit(".", 1)
            check_specs.append(dict(check_id=key, targets=[cid], driver=components[cid].adapter, action=action))
    from .runners import preflight
    result = dict(schema_version=2, checks=check_specs,
                resources=[r.model_dump() for r in spec.resources],
                bindings={key:dict(provider=providers[key],
                    consumers=sorted(c.id for c in spec.components if key in c.consumes),
                    version=contracts[key].version) for key in contracts},
                contracts=[c.model_dump() for c in spec.contracts],
                components=[c.model_dump() for c in spec.components],
                build_deps=deps, build_order=order, profile=profile, coverage=coverage,
                required=sorted(selections[profile]), writers=writes,
                readiness={c.id: c.requires for c in spec.components},
                blockers=[])
    result["blockers"] = preflight(result, layout)
    return result


def compile_design(design, plan=None):
    if design.get("engineering_v2") is None:
        if (design.get("target_stack") or {}).get("backend") == "multi-component":
            raise ValueError("缺少 engineering_v2")
        return normalize_v1(design)
    return compile_engineering(design["engineering_v2"], plan["tasks"] if plan is not None else None,
                               layout=design.get("repo_layout"))
