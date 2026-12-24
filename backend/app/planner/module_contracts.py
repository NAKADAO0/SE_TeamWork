"""Extract immutable file groups. Unknown owners never become invented module IDs."""
from graphlib import TopologicalSorter
from pydantic import BaseModel, ConfigDict, Field


class Packet(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Package(Packet):
    id: str = Field(pattern=r"^WP[1-9][0-9]?$")
    title: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=1, max_length=160)
    units: list[str] = Field(min_length=1)
    implements: list[str]
    verifies: list[str]


class Transfer(Packet):
    id: str = Field(pattern=r"^X[0-9]+$")
    producer: str
    consumer: str
    deliverable: str = Field(min_length=1)


class Skeleton(Packet):
    packages: list[Package] = Field(min_length=2, max_length=8)
    transfers: list[Transfer]


def candidates(spec, design):
    modules = {m["id"]: m for m in spec["modules"]}
    groups, paths = {}, set()
    desktop = design["target_stack"]["backend"] == "windows-desktop"
    for item in design["repo_layout"]:
        path, owner = item["path"], item["owner_module"]
        if path in paths:
            raise ValueError(f"蓝图重复声明文件 {path}")
        paths.add(path)
        base = not desktop and item["role"] in ("contract", "scaffold")
        key = ("base",) if base else ("module", owner)
        unit = groups.setdefault(key, dict(base=base, modules=[], files=[]))
        if owner in modules and modules[owner] not in unit["modules"]:
            unit["modules"].append(modules[owner])
        unit["files"].append(item)
    return {f"U{i}": value for i, value in enumerate(groups.values(), 1)}


def check_skeleton(skeleton, units, spec, verify):
    packages = {p.id: p for p in skeleton.packages}
    if len(packages) != len(skeleton.packages):
        raise ValueError("工作包编号重复")
    if sorted(u for p in packages.values() for u in p.units) != sorted(units):
        raise ValueError("每个候选单元须恰好归组一次")
    reqs = {r["id"] for r in spec["requirements"]}
    for field in ("implements", "verifies"):
        covered = {r for p in packages.values() for r in getattr(p, field)}
        if covered - reqs or ((verify or field == "implements") and covered != reqs):
            raise ValueError(f"{field} 需求覆盖有误：{sorted(covered ^ reqs)}")
    for p in packages.values():
        if len({units[u]["base"] for u in p.units}) != 1:
            raise ValueError("基座须独立成包")
        if units[p.units[0]]["base"] and (p.implements or p.verifies):
            raise ValueError("自动生成的基座不能代替业务实现或验证")
    graph = TopologicalSorter({key: [] for key in packages})
    seen = set()
    for edge in skeleton.transfers:
        if edge.id in seen or edge.producer not in packages or edge.consumer not in packages:
            raise ValueError("交付编号重复或工作包不存在")
        if units[packages[edge.consumer].units[0]]["base"]:
            raise ValueError("基座不能依赖后续工作包")
        seen.add(edge.id)
        graph.add(edge.consumer, edge.producer)
    ordered = [packages[key] for key in graph.static_order()]
    available = {}
    for p in ordered:
        upstream = [available[e.producer] for e in skeleton.transfers if e.consumer == p.id]
        available[p.id] = set(p.implements).union(*upstream)
        missing = set(p.verifies) - available[p.id]
        if missing:
            raise ValueError(f"{p.id} 验证缺少来自实现包的交付路径：{sorted(missing)}")
    return ordered
