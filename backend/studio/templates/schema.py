"""Pydantic schemas for declarative project orchestration templates and routing decisions."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field


class RuntimeStack(BaseModel):
    language: str = "python"
    backend: str = "fastapi"
    database: str = "sqlite"
    frontend: str = "vanilla-web"
    package_manager: str = "pip"
    test_command: str = "python -m pytest -q"
    start_command: str = "python -m uvicorn app.main:app --host 127.0.0.1 --port {port}"
    artifact_type: str = "web-zip"


class RoutingSignals(BaseModel):
    strong_keywords: list[str] = Field(default_factory=list)
    support_keywords: list[str] = Field(default_factory=list)
    negative_keywords: list[str] = Field(default_factory=list)
    base_priority: int = 0


class WorkflowTopology(BaseModel):
    stages: list[str] = Field(default_factory=lambda: ["implement", "verify", "integrate"])
    allowed_roles: list[str] = Field(default_factory=lambda: ["backend", "frontend", "qa"])
    default_parallelism: int = Field(default=2, ge=1, le=8)
    max_retries: int = Field(default=2, ge=1, le=5)
    coverage_threshold: int | None = Field(default=None, ge=0, le=100)
    default_lane_tier: Literal["deterministic", "explore", "high"] = "deterministic"
    high_risk_keywords: list[str] = Field(default_factory=list)
    qa_budget: int = Field(default=1, ge=0, le=6)


class PolicyPreset(BaseModel):
    acceptance_profile: str | None = None
    extra_invariants: list[str] = Field(default_factory=list)
    extra_rule_ids: list[str] = Field(default_factory=list)


class PromptDirectives(BaseModel):
    detailed_design: str = ""
    planning: str = ""
    requirements: str = ""
    product: str = ""


class DeliveryConfig(BaseModel):
    smoke_mode: str = "http_api"
    preview_supported: bool = True
    git_delivery_supported: bool = True


class ProjectTemplate(BaseModel):
    schema_version: str = "se-project-template/1.0"
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    version: int = Field(default=1, ge=1)
    name: str = Field(min_length=1, max_length=80)
    category: str = "general"
    summary: str = ""
    runtime_stack: RuntimeStack = Field(default_factory=RuntimeStack)
    routing_signals: RoutingSignals = Field(default_factory=RoutingSignals)
    workflow_topology: WorkflowTopology = Field(default_factory=WorkflowTopology)
    policy_preset: PolicyPreset = Field(default_factory=PolicyPreset)
    prompt_directives: PromptDirectives = Field(default_factory=PromptDirectives)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)


class RouteCandidate(BaseModel):
    template_id: str
    name: str
    backend: str
    score: float
    matched_signals: list[str] = Field(default_factory=list)


class RouteDecision(BaseModel):
    selected_template_id: str
    confidence: float = Field(ge=0.0, le=1.0)
    low_confidence: bool = False
    auto_proceed: bool = True
    method: Literal["deterministic", "llm", "fallback"] = "deterministic"
    reason: str
    candidates: list[RouteCandidate] = Field(default_factory=list)


class TemplateBinding(BaseModel):
    template_id: str
    template_name: str
    template_version: int = 1
    template_digest: str
    runtime_backend: str
    selection_source: Literal["router_auto", "router_llm", "human_override"] = "router_auto"
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)
    low_confidence: bool = False
    reason: str = ""
    alternatives: list[str] = Field(default_factory=list)
    status: Literal["draft", "frozen"] = "draft"


def compute_template_digest(template: ProjectTemplate | dict) -> str:
    payload = template.model_dump() if isinstance(template, ProjectTemplate) else template
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
