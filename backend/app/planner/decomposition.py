"""One global review followed by bounded, independent work-package calls."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from .models import ProviderError
from .module_contracts import Skeleton, candidates, check_skeleton
from .plan_merge import LocalPlan, check_local, export_coverage, merge
from .prompt import GLOBAL_PM, LOCAL_PM


def enabled(spec, handoff):
    mode = os.getenv("PM_PLANNING_MODE", "auto")
    design = (handoff or {}).get("detailed_design") or {}
    layout = design.get("repo_layout") or []
    if mode == "single" or not (design.get("target_stack") or {}).get("backend"):
        return False
    if not all(isinstance(f, dict) and f.get("owner_module") and f.get("path") and f.get("role") for f in layout):
        return False
    return bool(spec.get("requirements") and spec.get("modules") and len({f["owner_module"] for f in layout}) >= 2
                and (mode == "packages" or (mode == "auto" and handoff.get("global_contract")
                                            and len(spec["requirements"]) >= 2)))


def local_context(p, units, edges, spec, template, handoff):
    selected = [units[u] for u in p.units]
    files = [f for u in selected for f in u["files"]]
    modules = [m for u in selected for m in u["modules"]]
    ids = set(p.implements + p.verifies)
    for m in modules:
        ids.update(m.get("requirement_ids", []))
    reqs = [r for r in spec["requirements"] if not ids or r["id"] in ids]
    items = [d for d in spec.get("design_items", []) if not ids or not d.get("requirement_ids")
             or ids.intersection(d["requirement_ids"])]
    design = handoff["detailed_design"]
    ui = design.get("ui_acceptance") or handoff.get("ui_acceptance") or []
    return dict(package=p.model_dump(), base=selected[0]["base"], files=files, modules=modules,
                requirements=reqs, design_items=items, target_stack=design["target_stack"],
                global_contract=handoff.get("global_contract"), product=spec.get("product"),
                constraints=spec.get("constraints"), api_contracts=design.get("api_contracts", []),
                confirmation_notes=handoff.get("confirmation_notes", {}),
                human_decisions=handoff.get("human_decisions", []),
                ui_acceptance=[c for c in ui if not c.get("requirement_ids") or ids.intersection(c["requirement_ids"])],
                roles=template.get("allowed_roles") or ["backend", "frontend", "qa"],
                stages=template.get("stages") or ["implement", "verify", "integrate"],
                exports={e.id: e.deliverable for e in edges if e.producer == p.id},
                consumes={e.id: e.deliverable for e in edges if e.consumer == p.id})


def decompose(provider, spec, template, config, handoff, trace, inspect):
    units = candidates(spec, handoff["detailed_design"])
    lock = Lock()
    calls = {}

    def request(label, prompt, data, schema, check):
        messages = [dict(role="system", content=prompt),
                    dict(role="user", content=json.dumps(data, ensure_ascii=False))]
        for attempt in range(calls.get(label, 0), 2):
            with lock:
                trace.attempts += 1
                calls[label] = attempt + 1
            try:
                raw = provider.complete(messages)
                text = raw.strip().removeprefix("```json").removesuffix("```").strip()
                return check(schema.model_validate_json(text))
            except (ProviderError, ValueError) as exc:
                if isinstance(exc, ProviderError) and "finish_reason=length" not in str(exc):
                    raise
                if attempt:
                    raise ValueError(f"{label} 修复后仍失败：{str(exc)[:600]}") from exc
                messages.append(dict(role="user", content=f"上次输出有误：{str(exc)[:600]}。仅重写本次精简完整 JSON。"))

    def review(skeleton):
        ordered = check_skeleton(skeleton, units, spec, template.get("require_verification", True))
        return ordered, skeleton.transfers

    # The approved design already includes paths and responsibilities.
    groups = {key: dict(base=u["base"], paths=[f["path"] for f in u["files"]])
              for key, u in units.items()}
    data = dict(design_spec=spec, proposal_handoff=handoff, units=groups, workflow_template=template)
    packages, edges = request("全局工作包", GLOBAL_PM, data, Skeleton, review)
    contexts = {p.id: local_context(p, units, edges, spec, template, handoff) for p in packages}

    coverage = {}
    for p in packages:
        inherited = {e.id: coverage[e.producer] for e in edges if e.consumer == p.id}
        contexts[p.id]["upstream_coverage"] = inherited
        coverage[p.id] = sorted(set(p.implements).union(*inherited.values()))

    def generate_local(p):
        context = contexts[p.id]
        return p.id, request(p.id, LOCAL_PM, context, LocalPlan, lambda plan: check_local(plan, context))

    workers = min(4, len(packages), max(1, config.get("max_concurrency") or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        plans = dict(pool.map(generate_local, packages))
    def reconcile(repairs):
        # Package-level coverage is only a hint. Verify the actual exporting task.
        actual = {}
        for p in packages:
            context = contexts[p.id]
            context["upstream_coverage"] = {x: actual[x] for x in context["consumes"]}
            reasons = repairs.get(p.id, [])
            try:
                produced = export_coverage(plans[p.id], context)
            except ValueError as exc:
                reasons.append(str(exc))
            if reasons:
                if calls[p.id] >= 2:
                    raise ValueError(f"{p.id}：{'；'.join(reasons)}")
                context["repair"] = reasons
                plans[p.id] = generate_local(p)[1]
                produced = export_coverage(plans[p.id], context)
            actual.update(produced)

    reconcile({})
    payload = merge(packages, contexts, plans)
    plan, issues = inspect(payload)
    failures = [i for i in issues if i.severity == "error"]
    if not failures:
        return plan, issues
    owners = {tid: w["id"] for w in payload["workstreams"] for tid in w["task_ids"]}
    repairs = {}
    for issue in failures:
        owner = owners.get(issue.object_id)
        if not owner or calls[owner] >= 2:
            return plan, issues
        repairs.setdefault(owner, []).append(issue.message)
    reconcile(repairs)
    return inspect(merge(packages, contexts, plans))
