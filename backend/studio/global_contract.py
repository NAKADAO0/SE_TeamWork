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
    design, spec = state["detailed_design"], state["spec"]
    stack = design.get("target_stack") or {}

    def cell(value):
        return " ".join(str(value or "—").split()).replace("|", "&#124;")

    lines = ["# 项目全局契约", "", "任务规划前已冻结。完整接口与业务流程见同版本详细设计。",
             "", "## 项目概述", "", design.get("summary") or design.get("title") or "暂无项目摘要", ""]
    for key, label in (("language", "语言"), ("backend", "运行框架"), ("database", "存储方式")):
        if stack.get(key):
            lines.append(f"- {label}：{stack[key]}")

    modules = {m["id"]: m for m in spec.get("modules") or [] if isinstance(m, dict) and m.get("id")}
    lines.extend(["", "## 模块职责", "", "| 模块名称 | 职责 | 负责文件 |", "| --- | --- | --- |"])
    for item in design.get("repo_layout") or []:
        owner = item.get("owner_module")
        module = modules.get(owner, {})
        name = module.get("name") or owner or item.get("role") or "未指定"
        duty = item.get("responsibility") or module.get("responsibility")
        lines.append(f"| {cell(name)} | {cell(duty)} | `{cell(item['path'])}` |")
    if not design.get("repo_layout"):
        lines.append("| 暂无文件清单 | — | — |")

    local = str(stack.get("backend", "")).lower() in {"windows-desktop", "android", "android-native", "none", "cli", "static"}
    interfaces = (design.get("interfaces") if local else design.get("api_contracts")) or design.get("interfaces")
    lines.extend(["", "## 公共接口", ""])
    if interfaces:
        lines.extend(["| 接口 | 功能 | 方式 |", "| --- | --- | --- |"])
        for api in interfaces:
            if isinstance(api, str):
                api = {"path": api}
            function = api.get("name") or api.get("output_result")
            lines.append(f"| `{cell(api.get('path'))}` | {cell(function)} | {cell(api.get('method'))} |")
    else:
        lines.append("未声明公共接口。")

    rules = render_project_dev_spec_markdown(contract["policy"], design.get("title"))
    lines.extend(["", "## 开发与测试规范", rules.partition("\n")[2].strip(),
                  "", "## 技术校验信息", "", "以下 SHA-256 摘要用于核对冻结版本。",
                  "", f"- 契约摘要 `{contract['digest']}`", f"- 需求规格摘要 `{contract['spec_digest']}`",
                  f"- 详细设计摘要 `{contract['design_digest']}`"])
    return "\n".join(lines)
