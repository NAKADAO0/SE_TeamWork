"""Adapters applying a bound ProjectTemplate to rules, prompts, and execution defaults."""
from __future__ import annotations

from typing import Any

from .registry import TEMPLATE_REGISTRY, TemplateRegistry
from .schema import ProjectTemplate


def resolve_run_template(
    state: dict[str, Any] | None,
    registry: TemplateRegistry | None = None,
) -> ProjectTemplate | None:
    if not isinstance(state, dict):
        return None
    binding = state.get("project_template")
    if not isinstance(binding, dict):
        return None
    tid = str(binding.get("template_id") or "").strip()
    if not tid:
        return None
    reg = registry or TEMPLATE_REGISTRY
    try:
        return reg.get(tid)
    except KeyError:
        return None


def apply_template_to_policy_design(
    state: dict[str, Any] | None,
    design: dict[str, Any] | None,
    registry: TemplateRegistry | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Fill missing target_stack from the bound template and return extra domain invariants."""
    base = dict(design or {})
    tpl = resolve_run_template(state, registry=registry)
    if tpl is None:
        return base, []
    stack = dict(base.get("target_stack") or {})
    if not stack.get("backend"):
        base["target_stack"] = tpl.runtime_stack.model_dump(exclude={"artifact_type"})
    return base, list(tpl.policy_preset.extra_invariants)


def template_prompt_context(
    state: dict[str, Any] | None,
    kind: str,
    registry: TemplateRegistry | None = None,
) -> str:
    tpl = resolve_run_template(state, registry=registry)
    if tpl is None:
        return ""
    directive = getattr(tpl.prompt_directives, kind, "") or ""
    stack = tpl.runtime_stack
    header = (
        f"当前项目模板：{tpl.name}（{tpl.id}），目标栈："
        f"{stack.language} / {stack.backend} / {stack.database}，"
        f"test_command={stack.test_command}。"
    )
    return f"{header}{directive}".strip()


def template_execution_defaults(
    state: dict[str, Any] | None,
    registry: TemplateRegistry | None = None,
) -> dict[str, Any]:
    tpl = resolve_run_template(state, registry=registry)
    if tpl is None:
        return {}
    topo = tpl.workflow_topology
    defaults: dict[str, Any] = {
        "max_retries": topo.max_retries,
        "parallelism": topo.default_parallelism,
        "qa_budget": topo.qa_budget,
    }
    if topo.coverage_threshold is not None:
        defaults["coverage_threshold"] = topo.coverage_threshold
    return defaults
