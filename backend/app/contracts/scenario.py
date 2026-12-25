"""人为界定的项目场景输入契约（Project Scenario Input）。

本契约描述进入 Studio 规划之前的“权威场景输入”：
项目背景、业务规则、需求、约束、目标技术栈、编码/测试规范、交付要求和待确认事项。
它不替代下游的 DesignSpec / TaskPlan / ExecutionPlan，而是作为上游人工输入的
结构化来源，后续由场景编译器/规划器转换为设计规格与任务计划。

Schema 由 models.py 的数据类元数据导出到
``backend/app/contracts/schema/scenario_input.schema.json``。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .models import CONSTRAINT_STATUSES, ID_PATTERN, SCHEMA_VERSION, fld

SCENARIO_SCHEMA_VERSION = SCHEMA_VERSION
SCENARIO_TYPES = ("greenfield", "existing_project", "feature_iteration")
SCENARIO_PRIORITIES = ("P0", "P1", "P2", "P3")
REQUIREMENT_CATEGORIES = ("functional", "non_functional", "compliance")
BUSINESS_RULE_CATEGORIES = ("invariant", "workflow", "validation", "policy", "compliance")
CONSTRAINT_CATEGORIES = (
    "stack",
    "platform",
    "security",
    "infrastructure",
    "delivery",
    "coding_standard",
    "other",
)
DOCUMENT_KINDS = (
    "background",
    "requirements",
    "business_rule",
    "coding_standard",
    "architecture",
    "existing_code",
    "other",
)
STANDARD_CATEGORIES = (
    "style",
    "naming",
    "structure",
    "error_handling",
    "logging",
    "testing",
    "security",
    "performance",
    "delivery",
    "other",
)
STANDARD_LEVELS = ("must", "should", "may")
ASSUMPTION_STATUSES = ("assumed", "confirmed", "rejected")


@dataclass
class GlossaryTerm:
    """领域术语及统一解释。"""

    term: str = fld()
    definition: str = fld()


@dataclass
class ScenarioBackground:
    """项目背景、业务目标、相关方与领域术语。"""

    summary: str = fld(description="项目背景与业务上下文")
    goals: list[str] = fld(min_items=1, description="项目要达成的业务目标")
    stakeholders: list[str] = fld(default_factory=list, description="相关方/角色")
    glossary: list[GlossaryTerm] = fld(default_factory=list, description="领域术语表")


@dataclass
class BusinessRule:
    """不可违背或必须被验收覆盖的业务规则。"""

    id: str = fld(pattern=ID_PATTERN, description="业务规则稳定编号，如 BR-BOOK-01")
    title: str = fld()
    statement: str = fld(description="规则正文：什么时候必须/禁止发生什么")
    acceptance: str = fld(description="可验证的业务规则验收口径")
    priority: str = fld(choices=SCENARIO_PRIORITIES)
    category: str = fld(choices=BUSINESS_RULE_CATEGORIES)
    rationale: Optional[str] = fld(default=None, description="规则原因或业务来源")
    requirement_ids: list[str] = fld(
        default_factory=list,
        items_pattern=ID_PATTERN,
        description="受该规则约束的需求编号",
    )


@dataclass
class ScenarioRequirement:
    """功能/非功能/合规需求及其验收口径。"""

    id: str = fld(pattern=ID_PATTERN)
    title: str = fld()
    goal: str = fld(description="需求希望实现的行为")
    acceptance: str = fld(description="可验证的验收条件")
    category: str = fld(choices=REQUIREMENT_CATEGORIES)
    priority: str = fld(choices=SCENARIO_PRIORITIES)
    business_rule_ids: list[str] = fld(
        default_factory=list,
        items_pattern=ID_PATTERN,
        description="该需求必须满足的业务规则编号",
    )


@dataclass
class ScenarioConstraint:
    """技术/平台/安全/交付等约束；不适用和未说明必须分开记录。"""

    id: str = fld(pattern=ID_PATTERN)
    category: str = fld(choices=CONSTRAINT_CATEGORIES)
    detail: str = fld()
    status: str = fld(choices=CONSTRAINT_STATUSES)


@dataclass
class ScenarioTargetStack:
    """目标技术栈；字段为场景指定，不要求平台自动推断。"""

    language: str = fld()
    platform: str = fld(description="web / windows-desktop / cli / mobile 等")
    backend: Optional[str] = fld(default=None)
    frontend: Optional[str] = fld(default=None)
    database: Optional[str] = fld(default=None)
    deployment: Optional[str] = fld(default=None)


@dataclass
class CodingStandardRule:
    """一条可追踪、可验证的编码或测试规范。"""

    id: str = fld(pattern=ID_PATTERN, description="规范稳定编号，如 CS-PY-01")
    category: str = fld(choices=STANDARD_CATEGORIES)
    level: str = fld(choices=STANDARD_LEVELS, description="must / should / may")
    requirement: str = fld(description="规范要求正文")
    applies_to: list[str] = fld(default_factory=list, description="适用文件/目录 glob")
    correct_example: Optional[str] = fld(default=None)
    wrong_example: Optional[str] = fld(default=None)
    forbidden_patterns: list[str] = fld(default_factory=list, description="可执行的正则禁止模式")


@dataclass
class CodingStandards:
    """项目编码/测试规范集合。"""

    language: str = fld()
    style_guide: str = fld(description="PEP 8 / ESLint / C# 风格规范等")
    rules: list[CodingStandardRule] = fld(min_items=1)


@dataclass
class DeliveryRequirements:
    """交付产物、测试与质量门禁要求。"""

    artifacts: list[str] = fld(min_items=1, description="必须交付的产物")
    test_strategy: str = fld(description="测试分层与验证方式")
    quality_gates: list[str] = fld(default_factory=list)
    ci_requirements: list[str] = fld(default_factory=list)
    review_requirements: list[str] = fld(default_factory=list)


@dataclass
class ScenarioDocument:
    """场景引用的原始资料元数据；正文可由上层文档存储/分段索引提供。"""

    id: str = fld(pattern=ID_PATTERN)
    title: str = fld()
    kind: str = fld(choices=DOCUMENT_KINDS)
    location: str = fld(description="文件路径、URL 或上传资源标识")
    description: Optional[str] = fld(default=None)


@dataclass
class ScenarioAssumption:
    """人工或模型识别的假设，需与已确认事实区分。"""

    id: str = fld(pattern=ID_PATTERN)
    statement: str = fld()
    status: str = fld(choices=ASSUMPTION_STATUSES)


@dataclass
class ScenarioOpenQuestion:
    """规划前尚未解决的问题。"""

    id: str = fld(pattern=ID_PATTERN)
    question: str = fld()
    blocking: bool = fld(default=False, description="是否阻塞规划确认")


@dataclass
class ScenarioInput:
    """项目场景输入的根契约。"""

    schema_version: str = fld(choices=(SCENARIO_SCHEMA_VERSION,))
    scenario_id: str = fld(pattern=ID_PATTERN)
    version: int = fld(minimum=1)
    title: str = fld()
    project_type: str = fld(choices=SCENARIO_TYPES)
    background: ScenarioBackground = fld()
    business_logic: str = fld(description="核心业务流程、状态流转、关键交互与业务约束概览")
    business_rules: list[BusinessRule] = fld(min_items=1)
    requirements: list[ScenarioRequirement] = fld(min_items=1)
    constraints: list[ScenarioConstraint] = fld(min_items=1)
    target_stack: ScenarioTargetStack = fld()
    coding_standards: CodingStandards = fld()
    delivery: DeliveryRequirements = fld()
    assumptions: list[ScenarioAssumption] = fld(default_factory=list)
    open_questions: list[ScenarioOpenQuestion] = fld(default_factory=list)
    out_of_scope: list[str] = fld(default_factory=list)
    source_documents: list[ScenarioDocument] = fld(default_factory=list)


__all__ = [
    "ASSUMPTION_STATUSES",
    "BUSINESS_RULE_CATEGORIES",
    "CONSTRAINT_CATEGORIES",
    "DOCUMENT_KINDS",
    "REQUIREMENT_CATEGORIES",
    "SCENARIO_PRIORITIES",
    "SCENARIO_SCHEMA_VERSION",
    "SCENARIO_TYPES",
    "STANDARD_CATEGORIES",
    "STANDARD_LEVELS",
    "BusinessRule",
    "CodingStandardRule",
    "CodingStandards",
    "DeliveryRequirements",
    "GlossaryTerm",
    "ScenarioAssumption",
    "ScenarioBackground",
    "ScenarioConstraint",
    "ScenarioDocument",
    "ScenarioInput",
    "ScenarioOpenQuestion",
    "ScenarioRequirement",
    "ScenarioTargetStack",
]
