"""Freeze the approved design and development rules before task planning."""
from ..app.contracts.models import content_digest
from .codegen.policy import project_policy, render_project_dev_spec_markdown


def freeze_contract(state):
    design = state["detailed_design"]
    body = dict(spec_digest=content_digest(state["spec"]), design_digest=content_digest(design),
                policy=project_policy(design))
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
    contract = checked_contract(state)
    design = state["detailed_design"]
    lines = ["# 项目全局契约", "", "任务规划前已冻结。完整接口与业务流程见同版本详细设计。",
             "", f"- 契约摘要 `{contract['digest']}`", f"- 需求规格摘要 `{contract['spec_digest']}`",
             f"- 详细设计摘要 `{contract['design_digest']}`", "", "## 工程文件边界", ""]
    for item in design.get("repo_layout", []):
        lines.append(f"- `{item['path']}` · {item.get('owner_module') or item.get('role') or '未指定'}")
    lines.extend(["", "## 公共接口", ""])
    for api in design.get("api_contracts", []):
        lines.append(f"- `{api.get('method', '')} {api.get('path') or api.get('name', '')}`" if isinstance(api, dict) else f"- {api}")
    lines.extend(["", render_project_dev_spec_markdown(contract["policy"], design.get("title"))])
    return "\n".join(lines)
