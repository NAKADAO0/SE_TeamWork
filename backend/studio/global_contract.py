"""Freeze the approved design and development rules before task planning."""
from ..app.contracts.models import content_digest
from .codegen.policy import project_policy


def freeze_contract(state):
    design = state["detailed_design"]
    body = dict(spec_digest=content_digest(state["spec"]), design_digest=content_digest(design),
                policy=project_policy(design, spec=state["spec"]))
    return dict(body, digest=content_digest(body))


def checked_contract(state):
    contract = state["global_contract"]
    body = {k: v for k, v in contract.items() if k != "digest"}
    if (content_digest(body) != contract["digest"]
            or content_digest(state["spec"]) != contract["spec_digest"]
            or content_digest(state["detailed_design"]) != contract["design_digest"]):
        raise ValueError("全局契约与当前规格或详细设计不一致，请重新规划")
    return contract


def planning_contract(contract):
    policy = contract["policy"]
    return dict(digest=contract["digest"], rules=policy["rules"],
                detailed_rules=[{k: rule.get(k) for k in ("rule_id", "severity", "title", "requirement")}
                                for rule in policy["detailed_rules"]],
                acceptance=[dict(id=row["criterion_id"], target=row["target"], check=row["what_to_test"])
                            for row in policy["test_matrix"]])


def contract_markdown(state):
    """Show shared rules without repeating the source specifications."""
    contract = checked_contract(state)
    policy = contract["policy"]
    lines = ["# 项目全局契约", "", "任务规划前已冻结，适用于所有工作包。", "",
             "## 工程协作约束", ""]
    rules = policy["rules"]
    if rules.get("SCOPE"):
        lines.append(f"- {rules['SCOPE']}")
    lines.extend(["", "## 开发与质量约束", ""])
    lines.extend(f"- {value}" for key, value in rules.items() if key != "SCOPE")
    details = policy.get("detailed_rules") or []
    lines.extend(f"- {rule['requirement']}" for rule in details if rule.get("requirement"))
    lines.extend(["", "## 冻结依据", "",
                  "业务范围与验收要求见需求规格说明书，文件归属和接口定义见详细设计说明书。",
                  "", "## 技术详情", ""])
    for rule in details:
        lines.extend([f"### {rule['title']}", ""])
        for key, label in (("correct_example", "正确示例"), ("wrong_example", "错误示例")):
            if rule.get(key):
                lines.extend([f"**{label}**", "```", rule[key], "```", ""])
        for key, label in (("detailed_error_reason", "错误原因"), ("fix_suggestion", "修复建议")):
            if rule.get(key):
                lines.extend([f"**{label}**：{rule[key]}", ""])
    lines.extend(["## 技术校验信息", "", "以下 SHA-256 摘要用于核对冻结版本。",
                  "", f"- 契约摘要 `{contract['digest']}`", f"- 需求规格摘要 `{contract['spec_digest']}`",
                  f"- 详细设计摘要 `{contract['design_digest']}`"])
    return "\n".join(lines)
