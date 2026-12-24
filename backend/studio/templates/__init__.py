"""Declarative project orchestration templates and two-stage Router."""
from __future__ import annotations

from .presets import (
    apply_template_to_policy_design,
    resolve_run_template,
    template_execution_defaults,
    template_prompt_context,
)
from .registry import TEMPLATE_REGISTRY, TemplateRegistry
from .router import PROJECT_ROUTER, ProjectRouter
from .schema import (
    ProjectTemplate,
    RouteCandidate,
    RouteDecision,
    RuntimeStack,
    TemplateBinding,
    compute_template_digest,
)

__all__ = [
    "PROJECT_ROUTER",
    "ProjectRouter",
    "ProjectTemplate",
    "RouteCandidate",
    "RouteDecision",
    "RuntimeStack",
    "TEMPLATE_REGISTRY",
    "TemplateBinding",
    "TemplateRegistry",
    "apply_template_to_policy_design",
    "compute_template_digest",
    "resolve_run_template",
    "template_execution_defaults",
    "template_prompt_context",
]
