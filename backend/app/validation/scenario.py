"""场景输入契约校验：JSON Schema 结构检查 + 编号/引用语义检查。"""
from __future__ import annotations

from typing import Any

from ..contracts.models import ValidationIssue
from ..contracts.scenario import ScenarioInput
from ..contracts.schema import model_schema
from . import codes as C
from .structure import check_structure


def _issue(
    *,
    code: str,
    path: str,
    message: str,
    scenario_id: str,
    related_ids: list[str] | None = None,
    suggested_action: str = "修正场景输入中的编号或引用关系后重新校验",
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        severity="error",
        object_id=scenario_id or "document",
        field_path=path,
        message=message,
        related_ids=list(related_ids or []),
        suggested_action=suggested_action,
    )


def _duplicates(
    items: list[dict[str, Any]],
    *,
    path: str,
    label: str,
    code: str,
    scenario_id: str,
    issues: list[ValidationIssue],
) -> None:
    seen: dict[str, int] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        ident = item.get("id")
        if not isinstance(ident, str):
            continue
        if ident in seen:
            issues.append(
                _issue(
                    code=code,
                    path=f"{path}[{index}].id",
                    message=f"{label}编号重复：{ident}（首次出现在 {path}[{seen[ident]}].id）",
                    scenario_id=scenario_id,
                    related_ids=[ident],
                )
            )
        else:
            seen[ident] = index


def _unknown_references(
    owners: list[dict[str, Any]],
    *,
    path: str,
    field: str,
    target_ids: set[str],
    target_label: str,
    code: str,
    scenario_id: str,
    issues: list[ValidationIssue],
) -> None:
    for index, owner in enumerate(owners):
        for ref_index, ref in enumerate(owner.get(field) or []):
            if ref not in target_ids:
                issues.append(
                    _issue(
                        code=code,
                        path=f"{path}[{index}].{field}[{ref_index}]",
                        message=f"引用了不存在的{target_label}：{ref}",
                        scenario_id=scenario_id,
                        related_ids=[ref],
                    )
                )


def validate_scenario_input(document: Any) -> list[ValidationIssue]:
    """校验场景输入；返回值沿用 ValidationIssue，error 表示不可进入规划。"""
    scenario_id = str(document.get("scenario_id") or "") if isinstance(document, dict) else ""
    issues = check_structure(
        document,
        model_schema("scenario_input", ScenarioInput),
        object_id=scenario_id or "document",
    )
    if issues:
        return issues

    requirements = document.get("requirements") or []
    rules = document.get("business_rules") or []
    _duplicates(
        requirements,
        path="requirements",
        label="需求",
        code=C.SCENARIO_REQUIREMENT_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        rules,
        path="business_rules",
        label="业务规则",
        code=C.SCENARIO_BUSINESS_RULE_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        document.get("constraints") or [],
        path="constraints",
        label="约束",
        code=C.SCENARIO_CONSTRAINT_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        (document.get("coding_standards") or {}).get("rules") or [],
        path="coding_standards.rules",
        label="编码规范",
        code=C.SCENARIO_STANDARD_RULE_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        document.get("assumptions") or [],
        path="assumptions",
        label="假设",
        code=C.SCENARIO_ASSUMPTION_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        document.get("open_questions") or [],
        path="open_questions",
        label="待确认问题",
        code=C.SCENARIO_QUESTION_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )
    _duplicates(
        document.get("source_documents") or [],
        path="source_documents",
        label="来源文档",
        code=C.SCENARIO_DOCUMENT_ID_DUPLICATE,
        scenario_id=scenario_id,
        issues=issues,
    )

    requirement_ids = {item["id"] for item in requirements if isinstance(item, dict) and item.get("id")}
    rule_ids = {item["id"] for item in rules if isinstance(item, dict) and item.get("id")}
    _unknown_references(
        rules,
        path="business_rules",
        field="requirement_ids",
        target_ids=requirement_ids,
        target_label="需求",
        code=C.SCENARIO_RULE_REQUIREMENT_UNKNOWN,
        scenario_id=scenario_id,
        issues=issues,
    )
    _unknown_references(
        requirements,
        path="requirements",
        field="business_rule_ids",
        target_ids=rule_ids,
        target_label="业务规则",
        code=C.SCENARIO_REQUIREMENT_RULE_UNKNOWN,
        scenario_id=scenario_id,
        issues=issues,
    )
    return issues


__all__ = ["validate_scenario_input"]
