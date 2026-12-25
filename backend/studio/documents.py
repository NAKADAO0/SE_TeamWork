"""Generate and export the standard Markdown engineering specifications and review deliverables."""
from __future__ import annotations

from contextlib import closing
import os
import json
import re
from typing import Any

from fastapi import HTTPException

from ..chat_mode import chat_enabled
from .prompts import LABELS
from .models import interface_view


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        return "-"
    return text.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _product_name(state: dict[str, Any]) -> str:
    spec = state.get("spec") or {}
    for candidate in (
        spec.get("product"),
        ((state.get("stages") or {}).get("product") or {}).get("draft", {}).get("spec", {}).get("product"),
        ((state.get("stages") or {}).get("requirements") or {}).get("draft", {}).get("spec", {}).get("product"),
    ):
        if isinstance(candidate, dict) and candidate.get("name"):
            return str(candidate["name"])
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return "SE Studio 项目"


def _latest_artifact(state: dict[str, Any], stage_id: str) -> dict[str, Any] | None:
    for item in reversed(state.get("artifacts") or []):
        if item.get("stage_id") == stage_id and not item.get("superseded"):
            return item
    for item in reversed(state.get("artifacts") or []):
        if item.get("stage_id") == stage_id:
            return item
    return None


def _load_plan_bundle(state: dict[str, Any], store: Any = None) -> dict[str, Any]:
    plan_ref = state.get("plan_ref") or {}
    pid = plan_ref.get("plan_id")
    rev = plan_ref.get("revision")
    if not (store and pid):
        return {"plan": None, "review_gates": None}

    plan_doc = None
    review_gates = None
    try:
        plan_doc = store.read(pid, rev).get("plan")
    except Exception:
        plan_doc = None

    try:
        with closing(store.connect()) as conn:
            row = conn.execute(
                "SELECT body FROM artifacts WHERE plan_id=? AND revision=? AND kind='review_gates'",
                (pid, rev or 1),
            ).fetchone()
            if row and row[0]:
                review_gates = json.loads(row[0])
    except Exception:
        review_gates = None

    if (plan_doc and plan_doc.get("workstreams") and chat_enabled()
            and (state.get("detailed_design") or {}).get("target_stack", {}).get("backend") == "windows-desktop"):
        from ..app.planner.workstreams import route_terminal_checks
        try:
            groups = route_terminal_checks(plan_doc["workstreams"], plan_doc["tasks"])
        except ValueError:
            # Keep the original plan inspectable. Compilation reports the cycle.
            pass
        else:
            plan_doc = dict(plan_doc, workstreams=groups)
    return {"plan": plan_doc, "review_gates": review_gates}


def _decisions_lines(state: dict[str, Any], artifact: dict[str, Any] | None, stage_info: dict[str, Any]) -> list[str]:
    proposals = {
        e["key"]: e
        for e in (state.get("executions") or [])
        if e.get("role") and e.get("output")
    }
    decisions = (artifact or {}).get("decisions") or (stage_info.get("draft") or {}).get("decisions") or []
    outcome_map = {"accepted": "采纳", "rejected": "拒绝", "needs_evidence": "待补证据"}
    lines: list[str] = []
    for decision in decisions:
        source = proposals.get(decision.get("proposal_id"), {})
        actor = (source.get("role") or {}).get("name") or decision.get("proposal_id") or "圆桌成员"
        summary = (source.get("output") or {}).get("summary") or ""
        outcome = outcome_map.get(decision.get("disposition"), str(decision.get("disposition") or ""))
        reason = decision.get("reason") or ""
        lines.append(f"- **{actor}**（{outcome}）：{summary}。{reason}".strip())
    return lines


def _requirements_spec_md(state: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    stage_info = (state.get("stages") or {}).get("requirements") or {}
    artifact = _latest_artifact(state, "requirements")
    draft = stage_info.get("draft") or {}
    spec = (artifact or {}).get("spec") or draft.get("spec") or state.get("spec") or {}
    scope = spec.get("scope") or {}
    handoff = (artifact or {}).get("requirements_handoff") or {}
    requirements = handoff.get("requirements") or spec.get("requirements") or []
    keywords = (
        (artifact or {}).get("requirement_keywords")
        or draft.get("requirement_keywords")
        or spec.get("requirement_keywords")
        or []
    )
    ready = bool(artifact or draft.get("spec"))

    lines = [
        f"# {product} · 需求规格说明书",
        "",
        f"- **文档编号**：`DOC-SRS-{state.get('id', 'RUN')}`",
        f"- **版本状态**：v{(artifact or {}).get('version', 1)} · {'已确认' if stage_info.get('confirmed') else '圆桌收敛中'}",
        f"- **原始需求输入**：{state.get('source', '')}",
        "",
        "## 1. 引言与项目目标",
        scope.get("goal") or (state.get("input_brief") or {}).get("summary") or state.get("source") or "待补充项目目标。",
        "",
        "## 2. 核心需求关键词",
    ]
    if keywords:
        lines.append(" · ".join(f"`{kw}`" for kw in keywords))
    else:
        lines.append("- 待需求圆桌收敛后生成核心关键词。")
    lines.append("")

    lines.append("## 3. 范围定义")
    lines.append("### 3.1 本期纳入范围（In Scope）")
    for item in scope.get("included") or ["待明确纳入范围"]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("### 3.2 本期排除范围（Out of Scope）")
    for item in scope.get("excluded") or ["暂无显式排除项"]:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## 4. 功能需求与验收标准")
    if requirements:
        lines.extend([
            "| 需求编号 | 优先级 | 需求目标与核心场景 | 可验证验收标准 |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for req in requirements:
            acc = "；".join(str(x) for x in _as_list(req.get("acceptance")))
            lines.append(
                f"| `{_md_cell(req.get('id'))}` | {_md_cell(req.get('priority', 'P0'))} | {_md_cell(req.get('goal'))} | {_md_cell(acc)} |"
            )
    else:
        lines.append("尚未收敛功能需求清单。")
    lines.append("")

    constraints = spec.get("constraints") or []
    assumptions = (artifact or {}).get("assumptions") or spec.get("assumptions") or []
    lines.append("## 5. 非功能约束与前置假设")
    for con in constraints:
        detail = con.get("detail") if isinstance(con, dict) else con
        cat = con.get("category") if isinstance(con, dict) else "约束"
        if detail:
            lines.append(f"- **[{cat}]** {detail}")
    for item in assumptions:
        lines.append(f"- **[假设]** {item}")
    if not constraints and not assumptions:
        lines.append("- 暂无额外约束或假设。")
    lines.append("")

    decision_lines = _decisions_lines(state, artifact, stage_info)
    if decision_lines:
        lines.append("## 6. 圆桌收束结论")
        lines.extend(decision_lines)
        lines.append("")

    return "\n".join(lines), ready, list(keywords)


def _overview_design_md(state: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    stage_info = (state.get("stages") or {}).get("product") or {}
    artifact = _latest_artifact(state, "product")
    draft = stage_info.get("draft") or {}
    spec = (artifact or {}).get("spec") or draft.get("spec") or state.get("spec") or {}
    keywords = (
        (artifact or {}).get("product_keywords")
        or draft.get("product_keywords")
        or spec.get("product_keywords")
        or []
    )
    design_items = spec.get("design_items") or spec.get("design_refs") or []
    ready = bool(artifact or draft.get("spec"))

    lines = [
        f"# {product} · 概要设计说明书",
        "",
        f"- **文档编号**：`DOC-HLD-{state.get('id', 'RUN')}`",
        f"- **版本状态**：v{(artifact or {}).get('version', 1)} · {'已确认' if stage_info.get('confirmed') else '圆桌收敛中'}",
        f"- **概要结论**：{(artifact or {}).get('summary') or draft.get('summary') or '待产品圆桌生成概要设计结论。'}",
        "",
        "## 1. 产品方案核心关键词",
    ]
    if keywords:
        lines.append(" · ".join(f"`{kw}`" for kw in keywords))
    else:
        lines.append("- 待产品设计阶段收束关键词。")
    lines.append("")

    lines.append("## 2. 核心页面与产品设计条目")
    if design_items:
        lines.extend([
            "| 条目编号 | 类型 | 设计说明与交互边界 | 关联需求 |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for item in design_items:
            lines.append(
                f"| `{_md_cell(item.get('id'))}` | {_md_cell(item.get('kind') or item.get('type') or 'page')} | {_md_cell(item.get('description') or item.get('name'))} | {_md_cell('、'.join(item.get('requirement_ids', [])))} |"
            )
    else:
        lines.append("暂无交互条目记录。")
    lines.append("")

    lines.extend(_ui_checks(draft))
    decision_lines = _decisions_lines(state, artifact, stage_info)
    if decision_lines:
        lines.append("## 3. 产品圆桌讨论与取舍")
        lines.extend(decision_lines)
        lines.append("")

    return "\n".join(lines), ready, list(keywords)


def _extract_reqs_from_text(text: str, fallback: list[str] | None = None) -> tuple[str, list[str]]:
    raw = str(text or "").strip()
    reqs: list[str] = []
    m = re.search(r"[（(]\s*(REQ-[A-Z0-9_-]+(?:\s*[、,，]\s*REQ-[A-Z0-9_-]+)*)\s*[）)]\s*$", raw)
    if m:
        reqs = [part.strip() for part in re.split(r"[、,，]", m.group(1)) if part.strip()]
        raw = raw[: m.start()].strip()
    if not reqs and fallback:
        reqs = [str(r).strip() for r in fallback if str(r).strip()]
    return raw, reqs


def _split_requirement_parts(text: str) -> tuple[str, str, str]:
    body = str(text or "").strip()
    requirement = body
    operation = "-"
    expected = "-"
    op_match = re.search(r"操作[：:]\s*", body)
    res_match = re.search(r"结果[：:]\s*", body)
    if op_match and res_match and res_match.start() > op_match.start():
        requirement = body[: op_match.start()].strip()
        operation = body[op_match.end() : res_match.start()].strip()
        expected = body[res_match.end() :].strip()
    elif op_match:
        requirement = body[: op_match.start()].strip()
        operation = body[op_match.end() :].strip()
    elif res_match:
        requirement = body[: res_match.start()].strip()
        expected = body[res_match.end() :].strip()
    return requirement or "-", operation or "-", expected or "-"


def parse_ui_acceptance_items(checks: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize design QA / ui_acceptance entries into structured rows."""
    rows: list[dict[str, Any]] = []
    counter = 0

    def push_structured(entry: dict[str, Any], default_title: str, default_reqs: list[str]) -> None:
        nonlocal counter
        counter += 1
        req_ids = entry.get("requirement_ids") or entry.get("reqs") or default_reqs
        if isinstance(req_ids, str):
            req_ids = [p.strip() for p in re.split(r"[、,，\s]+", req_ids) if p.strip()]
        rows.append({
            "index": str(entry.get("id") or entry.get("index") or f"UI-QA-{counter:02d}"),
            "dimension": str(entry.get("dimension") or entry.get("title") or default_title or f"验收项 {counter}").strip(),
            "requirement": str(entry.get("requirement") or entry.get("content") or "-").strip(),
            "operation": str(entry.get("operation") or entry.get("steps") or "-").strip(),
            "expected": str(entry.get("expected") or entry.get("result") or "-").strip(),
            "reqs": [str(r).strip() for r in (req_ids or []) if str(r).strip()],
        })

    for item in checks or []:
        if not isinstance(item, dict):
            continue
        default_title = str(item.get("title") or "").strip()
        default_reqs = [str(r).strip() for r in (item.get("requirement_ids") or []) if str(r).strip()]
        nested = item.get("items")
        if isinstance(nested, list) and nested:
            for sub in nested:
                if isinstance(sub, dict):
                    push_structured(sub, default_title, default_reqs)
            continue
        if any(k in item for k in ("dimension", "requirement", "steps", "expected")):
            push_structured(item, default_title, default_reqs)
            continue

        content = str(item.get("content") or "").strip()
        if not content:
            continue
        raw_lines = [line.strip() for line in re.split(r"\r?\n+", content) if line.strip()]
        matched_any = False
        for line in raw_lines:
            m = re.match(r"^\d+[.、]\s*【([^】]+)】\s*(.*)$", line)
            if m:
                matched_any = True
                dimension = m.group(1).strip()
                rest, reqs = _extract_reqs_from_text(m.group(2), default_reqs)
                requirement, operation, expected = _split_requirement_parts(rest)
                counter += 1
                rows.append({
                    "index": f"UI-QA-{counter:02d}",
                    "dimension": dimension,
                    "requirement": requirement,
                    "operation": operation,
                    "expected": expected,
                    "reqs": reqs,
                })
        if not matched_any:
            rest, reqs = _extract_reqs_from_text(content, default_reqs)
            requirement, operation, expected = _split_requirement_parts(rest)
            counter += 1
            rows.append({
                "index": f"UI-QA-{counter:02d}",
                "dimension": default_title or f"验收项 {counter}",
                "requirement": requirement,
                "operation": operation,
                "expected": expected,
                "reqs": reqs,
            })
    return rows


def _ui_checks(document, heading: str = "## 设计 QA · 界面验收标准"):
    checks = document.get("ui_acceptance") or []
    rows = parse_ui_acceptance_items(checks)
    if not rows:
        return []
    lines = [
        heading,
        "",
        "| 编号 | 检查维度 | 验收要求 | 操作方法 | 预期结果 | 关联需求 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rows:
        reqs_cell = "、".join(f"`{r}`" for r in row["reqs"]) if row["reqs"] else "-"
        lines.append(
            f"| `{_md_cell(row['index'])}` | {_md_cell(row['dimension'])} | {_md_cell(row['requirement'])} "
            f"| {_md_cell(row['operation'])} | {_md_cell(row['expected'])} | {reqs_cell} |"
        )
    lines.append("")
    return lines


def _detailed_design_md(state: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    doc = state.get("detailed_design")
    if not doc:
        md = "\n".join([
            f"# {product} · 详细设计说明书",
            "",
            "> 总体架构确认后自动生成《详细设计说明书》。",
        ])
        return md, False, []

    lines = [
        f"# {doc.get('title') or f'{product} 详细设计说明书'}",
        "",
        f"> {doc.get('summary', '')}",
        "",
    ]
    if doc.get("introduction"):
        intro = doc["introduction"]
        overview = doc.get("overview") or {}
        lines.extend([
            "## 1. 引言",
            f"- **编写目的**：{intro.get('purpose', '')}",
        ])
        terms = intro.get("terms") or []
        if terms:
            lines.append("- **术语定义**：")
            for term in terms:
                lines.append(f"  - `{term.get('term', '')}`：{term.get('definition', '')}")
        lines.append("")

        lines.extend([
            "## 2. 模块概述",
            f"- **职责范围**：{overview.get('scope', '')}",
        ])
        deps = overview.get("dependencies") or []
        if deps:
            lines.append("- **上下游依赖**：")
            for dep in deps:
                lines.append(f"  - {dep}")
        lines.append("")

        lines.append("## 3. 数据结构设计")
        for idx, entity in enumerate(doc.get("entities") or [], 1):
            lines.append(f"### 3.{idx} {entity.get('name', '数据实体')}")
            if entity.get("owner"):
                lines.append("数据所有者 · " + entity["owner"])
                lines.extend("- " + c for c in entity["constraints"])
                lines.extend("- 关联实体 · " + r for r in entity["references"])
            if entity.get("description"):
                lines.append(entity["description"])
                lines.append("")
            lines.extend([
                "| 字段名 | 类型 | 必填 | 说明 |",
                "| :--- | :--- | :--- | :--- |",
            ])
            for field in entity.get("fields") or []:
                req = "是" if field.get("required", True) else "否"
                lines.append(
                    f"| `{_md_cell(field.get('name'))}` | `{_md_cell(field.get('type'))}` | {req} | {_md_cell(field.get('description'))} |"
                )
            lines.append("")

        lines.append("## 4. 接口设计")
        views = [interface_view(api) for api in doc.get("api_contracts", [])]
        for iface in doc.get("interfaces") or []:
            if iface in views:
                lines.append(f"- {iface['name']} · `{iface['path']}`（参数、响应及错误码见第 7 节）")
                continue
            lines.append(f"### {iface.get('name', '接口定义')}")
            lines.append(f"- **接口名称 / 路径**：`{iface.get('path', '')}`")
            if iface.get("input_params"):
                lines.append("- **输入参数**：")
                for p in iface["input_params"]:
                    lines.append(f"  - {p}")
            lines.append(f"- **输出结果**：{iface.get('output_result', '')}")
            if iface.get("error_codes"):
                lines.append("- **异常错误码**：")
                for e in iface["error_codes"]:
                    lines.append(f"  - {e}")
            lines.append("")

        lines.append("## 5. 处理流程与核心逻辑")
        for flow in doc.get("flows") or []:
            lines.append(f"### {flow.get('name', '核心流程')}")
            if flow.get("contract_ids"):
                lines.append("关联契约 · " + "、".join(flow["contract_ids"]))
            for idx, step in enumerate(flow.get("steps") or [], 1):
                lines.append(f"{idx}. {step}")
            if flow.get("exception_branches"):
                lines.append("- **异常分支**：")
                for branch in flow["exception_branches"]:
                    lines.append(f"  - {branch}")
            lines.append("")

        if doc.get("engineering_v2"):
            from .blueprint import compile_design
            engineering = compile_design(doc)
            lines.append("## 6. 工程组件与验收")
            for c in engineering["components"]:
                lines.append(f"- {c['id']} · `{c['root']}` · {c['adapter']} · 资源 {', '.join(c['requires']) or '无'}")
            lines.append("构建顺序 " + " → ".join(engineering["build_order"]))
            lines.append("必测项 " + "、".join(engineering["required"]))
            for key, info in engineering["bindings"].items():
                lines.append(f"- 契约 {key} v{info['version']} · {info['provider']} → {', '.join(info['consumers']) or '无消费者'}")
            lines.extend(f"- {k} → {', '.join(v)}" for k,v in engineering["coverage"].items())
            lines.extend(engineering["blockers"])
            lines.extend(f"- `{row['path']}` {row['responsibility']}" for row in doc["repo_layout"])
            lines.append("")
        elif doc.get("target_stack"):
            ts = doc["target_stack"]
            lines.append("## 6. 目标技术栈与工程结构")
            lines.append(f"- **技术栈**：`{ts.get('language', '')}` / `{ts.get('backend', '')}` / `{ts.get('database', '')}` / `{ts.get('frontend', '')}`")
            lines.append(f"- **安装命令**：`{ts.get('install_command', '')}`")
            lines.append(f"- **测试命令**：`{ts.get('test_command', '')}`")
            lines.append(f"- **启动命令**：`{ts.get('start_command', '')}`")
            if doc.get("repo_layout"):
                lines.append("- **目录规划**：")
                for item in doc["repo_layout"]:
                    lines.append(f"  - `{item.get('path', '')}` ({item.get('role', '')}, {item.get('owner_module', '')}): {item.get('responsibility', '')}")
            lines.append("")

        if doc.get("db_ddl") or doc.get("api_contracts") or doc.get("smoke_scenarios"):
            lines.append("## 7. 机器契约与冒烟场景")
            for tbl in doc.get("db_ddl") or []:
                lines.extend([f"### 数据表 `{tbl['table']}`", "", "```sql", tbl["sql"],
                              *(tbl.get("indexes") or []), "```", ""])
            for api in doc.get("api_contracts") or []:
                lines.extend([f"### {api['name']} · `{api['method']} {api['path']}`", "",
                              "```json", json.dumps(api, ensure_ascii=False, indent=2), "```", ""])
            for scenario in doc.get("smoke_scenarios") or []:
                lines.extend([f"### 冒烟场景 · {scenario['name']}", "", "```json",
                              json.dumps(scenario["steps"], ensure_ascii=False, indent=2), "```", ""])
    else:
        for idx, (key, heading) in enumerate(
            (("modules", "模块职责"), ("interfaces", "接口设计"), ("data", "数据设计"), ("flows", "关键流程"), ("verification", "验收验证")),
            1,
        ):
            lines.append(f"## {idx}. {heading}")
            for ch in doc.get(key) or []:
                lines.append(f"### {ch.get('title', '')}")
                for para in ch.get("paragraphs") or []:
                    lines.append(para)
                lines.append("")

    if "capabilities" in doc:
        lines.extend(_contract_lines(doc))
    lines.extend(_ui_checks(doc))
    return "\n".join(lines), True, []


def _execution_metrics_lines(state: dict[str, Any]) -> list[str]:
    """真实执行指标回填；无真实数据时降级为占位说明，绝不编造数字。"""
    report = state.get("report") or (state.get("execution") or {}).get("report") or {}
    tests = report.get("test_summary") or {}
    files = report.get("files") or []
    commit = report.get("commit_sha") or ""
    comments = state.get("hitl_comments") or []
    edits = state.get("hitl_edits") or {}
    retries = report.get("retry_count")
    if retries is None:
        retries = sum(
            int(t.get("retry_count") or 0)
            for t in (report.get("tasks") or [])
            if isinstance(t, dict)
        )

    if not report:
        return [
            "## 4. 真实执行指标",
            "",
            "- 本次运行尚未产生真实执行记录（未启动 L2 沙箱执行，或集成门禁未通过）。",
            "- 真实执行完成后，本表将自动回填：产物文件清单、commit_sha、单测通过率、覆盖率、自愈重试次数与 HITL 审批记录。",
            "",
        ]

    passed = tests.get("passed")
    failed = tests.get("failed")
    total = (passed or 0) + (failed or 0)
    rate = f"{(passed or 0) / total * 100:.1f}%" if total else "未统计"
    coverage = tests.get("coverage")
    coverage_text = f"{coverage:.1f}%" if isinstance(coverage, (int, float)) else "未统计"

    lines = [
        "## 4. 真实执行指标",
        "",
        "| 指标 | 实测值 | 来源 |",
        "| :--- | :--- | :--- |",
        f"| 产物文件数 | {len(files) if files else '未记录'} | 集成后 git diff |",
        f"| 提交 SHA | `{_md_cell(commit[:12]) if commit else '-'}` | Git 集成分支 |",
        f"| 单测通过率 | {rate}（通过 {passed if passed is not None else '-'} / 失败 {failed if failed is not None else '-'}） | 真实 pytest |",
        f"| 覆盖率 | {coverage_text} | coverage.py |",
        f"| 自愈重试次数 | {retries if retries else '0'} | LangGraph 条件边 |",
        f"| HITL 批注 / 改码 | {len(comments)} 条 / {len(edits)} 个文件 | 人工介入记录 |",
        "",
    ]
    if files:
        lines.extend(["**产物文件清单**", ""])
        for item in files[:50]:
            path = item.get("file_path") if isinstance(item, dict) else str(item)
            lines.append(f"- `{_md_cell(path)}`")
        if len(files) > 50:
            lines.append(f"- … 其余 {len(files) - 50} 个文件略")
        lines.append("")
    return lines


def _completion_report_md(state: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    plan = bundle.get("plan") or {}
    review_gates = bundle.get("review_gates") or {}
    current_review = review_gates.get("current") or {}
    tasks = plan.get("tasks") or []
    workstreams = plan.get("workstreams") or []
    execution = state.get("execution") or {}
    batches = execution.get("batches") or []
    stages = state.get("stages") or {}
    ready = bool(state.get("plan_ref") and execution)

    stage_rows = [
        ("输入简报", "已完成" if state.get("input_brief") else "待生成", (state.get("input_brief") or {}).get("summary", "")),
        ("需求分析", "已确认" if stages.get("requirements", {}).get("confirmed") else "进行中", stages.get("requirements", {}).get("confirmation_note", "")),
        ("产品设计", "已确认" if stages.get("product", {}).get("confirmed") else "进行中", stages.get("product", {}).get("confirmation_note", "")),
        ("详细设计文档", "已生成" if state.get("detailed_design") else "待生成", (state.get("detailed_design") or {}).get("summary", "")),
        ("系统架构", "已确认" if stages.get("architecture", {}).get("confirmed") else "进行中", stages.get("architecture", {}).get("confirmation_note", "")),
        ("任务规划与编排", f"{len(tasks)} 子任务 / {len(batches)} 批" if tasks else "待规划", (state.get("plan_ref") or {}).get("plan_id", "-")),
        ("验证与人工放行", "已批准放行" if review_gates.get("downstream_ready") or current_review.get("status") == "approved" else current_review.get("status", "待审查"), current_review.get("change_ref", "-")),
    ]

    lines = [
        f"# {product} · 项目完成情况说明书",
        "",
        f"- **运行编号**：`{state.get('id', '')}`",
        f"- **当前状态**：{state.get('status', '')}（计划 `{ (state.get('plan_ref') or {}).get('plan_id', '待生成') }`）",
        f"- **目标达成概述**：{((state.get('spec') or {}).get('scope') or {}).get('goal') or state.get('source', '')}",
        "",
        "## 1. 全流程阶段达成情况",
        "| 工程阶段 | 完成状态 | 核心记录 / 摘要 |",
        "| :--- | :--- | :--- |",
    ]
    for name, st, note in stage_rows:
        lines.append(f"| {_md_cell(name)} | {_md_cell(st)} | {_md_cell(note)} |")
    lines.append("")

    lines.append("## 2. 编排工作包与任务拆解交付总览")
    if workstreams:
        lines.extend([
            "| 工作包编号 | 大任务名称 | 包含子任务数 | 交付目标摘要 |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for wp in workstreams:
            lines.append(
                f"| `{_md_cell(wp.get('id'))}` | {_md_cell(wp.get('title'))} | {len(wp.get('task_ids') or [])} | {_md_cell(wp.get('summary'))} |"
            )
    elif tasks:
        lines.append(f"- 已生成 **{len(tasks)}** 项开发与验证子任务，分为 **{len(batches)}** 个并行执行批次。")
    else:
        lines.append("- 尚未生成工作包与任务规划。")
    lines.append("")

    lines.extend([
        "## 3. 工程产物清单",
        "- `《需求规格说明书》`（Markdown / HTML）",
        "- `《概要设计说明书》`（含产品方案核心关键词）",
        "- `《详细设计说明书》`（5 章节实体、接口与流程契约）",
        "- `《项目完成情况说明书》`、`《需求评审文档》`、`《基础实验评审表》`",
        "",
    ])
    lines.extend(_execution_metrics_lines(state))
    lines.append("## 5. 待跟踪假设与后续迭代建议")
    assumptions = (state.get("spec") or {}).get("assumptions") or plan.get("assumptions") or []
    for item in assumptions:
        lines.append(f"- {item}")
    if not assumptions:
        lines.append("- 核心闭环已就绪，可按版本规划推进后续增强特性。")
    lines.append("")

    return "\n".join(lines), ready, []


def _requirements_review_md(state: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    plan = bundle.get("plan") or {}
    tasks = plan.get("tasks") or []
    spec = state.get("spec") or {}
    reqs = spec.get("requirements") or []
    modules = spec.get("modules") or []
    req_stage = (state.get("stages") or {}).get("requirements") or {}
    req_review = req_stage.get("review") or {}
    ready = bool(reqs)

    lines = [
        f"# {product} · 需求评审文档",
        "",
        f"- **评审对象**：{product} 需求基线（`{spec.get('spec_id', state.get('id', ''))}`）",
        f"- **需求审查门禁**：{'通过（无阻断项）' if req_review.get('passed') else '待审查 / 需确认'}",
        f"- **负责人确认备注**：{req_stage.get('confirmation_note') or '待人工最终确认'}",
        "",
        "## 1. 需求逐项覆盖与可测试性评审表",
    ]
    if reqs:
        lines.extend([
            "| 需求编号 | 需求目标 | 归属模块 | 实现任务 | 验证任务 | 评审结论 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        for req in reqs:
            rid = str(req.get("id") or "")
            rel_mods = [m.get("id") for m in modules if rid in _as_list(m.get("requirement_ids"))]
            impl_ids = [t.get("id") for t in tasks if rid in _as_list(t.get("requirement_ids")) and t.get("kind") != "verification"]
            ver_ids = [t.get("id") for t in tasks if rid in _as_list(t.get("requirement_ids")) and t.get("kind") == "verification"]
            verdict = "已闭环（验收与任务对齐）" if req.get("acceptance") and (not tasks or (impl_ids and ver_ids)) else "需补充映射"
            lines.append(
                f"| `{_md_cell(rid)}` | {_md_cell(req.get('goal'))} | {_md_cell(', '.join(rel_mods) or '通用')} | {_md_cell(', '.join(impl_ids) or '-')} | {_md_cell(', '.join(ver_ids) or '-')} | {verdict} |"
            )
    else:
        lines.append("尚无需求条目。")
    lines.append("")

    lines.append("## 2. 历史评审与决策记录")
    history = [r for r in (state.get("review_history") or []) if r.get("stage") in ("requirements", "product")]
    if history:
        for item in history:
            act = "确认通过" if item.get("action") == "confirmed" else "退回修订"
            lines.append(f"- `{item.get('timestamp', '')}` · **{LABELS.get(item.get('stage', ''), item.get('stage', ''))}** v{item.get('version', 1)} · {act}：{item.get('note', '')}")
    else:
        lines.append("- 暂无历史人工审核记录。")
    lines.append("")

    lines.extend([
        "## 3. 范围守恒与签字结论",
        f"- **纳入项数量**：{len((spec.get('scope') or {}).get('included') or [])} 项",
        f"- **显式排除项数量**：{len((spec.get('scope') or {}).get('excluded') or [])} 项",
        f"- **评审结论**：{'同意冻结本需求基线并转入开发与验证阶段' if req_stage.get('confirmed') else '待负责人签字确认'}",
        "",
    ])
    lines.extend(_execution_metrics_lines(state))
    return "\n".join(lines), ready, []


def _experiment_review_md(state: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, bool, list[str]]:
    product = _product_name(state)
    plan = bundle.get("plan") or {}
    tasks = plan.get("tasks") or []
    execution = state.get("execution") or {}
    validation = state.get("validation") or {}
    review_gates = bundle.get("review_gates") or {}
    current = review_gates.get("current") or {}
    checks = current.get("checks") or {}
    reqs = (state.get("spec") or {}).get("requirements") or []
    ready = bool(execution or current)

    check_titles = {"quality": "规范与质量（AI_Review）", "logic": "需求与逻辑（AI_Review）", "dependencies": "安全与依赖（AI_Review）"}

    lines = [
        f"# {product} · 基础实验评审表",
        "",
        "## 1. 实验与验证基线信息",
        "| 检查项 | 数值 / 状态 |",
        "| :--- | :--- |",
        f"| 关联执行计划 | `{_md_cell((state.get('plan_ref') or {}).get('plan_id', '-'))}` (r{(state.get('plan_ref') or {}).get('revision', 1)}) |",
        f"| 编排批次数 / 任务数 | {len(execution.get('batches') or [])} 批 / {len(tasks)} 项 |",
        f"| 依赖校验错误数 | {len(validation.get('errors') or [])} 项 |",
        f"| 代码审查 Commit SHA | `{_md_cell((current.get('commit_sha') or '-')[:12])}` |",
        f"| 人工 Review 放行状态 | {_md_cell('已批准放行' if current.get('status') == 'approved' else (current.get('status') or '待审查'))} |",
        "",
        "## 2. 核心功能与边界基础实验评审表",
    ]
    ver_tasks = [t for t in tasks if t.get("kind") in ("verification", "integration")]
    if ver_tasks:
        lines.extend([
            "| 实验 / 用例编号 | 关联需求 | 验证主题 | 预期验收标准 | 评定结果 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ])
        for idx, task in enumerate(ver_tasks, 1):
            rids = ", ".join(str(r) for r in (task.get("requirement_ids") or []))
            acc = "；".join(str(a) for a in _as_list(task.get("acceptance")))
            status = "通过（规则/门禁就绪）" if current.get("status") == "approved" else "待运行验收"
            lines.append(
                f"| `EXP-{idx:02d} ({_md_cell(task.get('id'))})` | {_md_cell(rids)} | {_md_cell(task.get('title'))} | {_md_cell(acc)} | {status} |"
            )
    elif reqs:
        lines.extend([
            "| 实验编号 | 关联需求 | 验证要点 | 评定结果 |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for idx, req in enumerate(reqs, 1):
            acc = "；".join(str(a) for a in _as_list(req.get("acceptance")))
            lines.append(f"| `EXP-{idx:02d}` | `{_md_cell(req.get('id'))}` | {_md_cell(acc)} | 待任务编排后验证 |")
    else:
        lines.append("尚无实验评审项。")
    lines.append("")

    lines.append("## 3. 自动化代码审查与人工门禁评审结果")
    lines.extend([
        "| 审查维度 | 审查结论 | 详细评审意见 |",
        "| :--- | :--- | :--- |",
    ])
    for key, label in check_titles.items():
        attempts = checks.get(key) or []
        latest = attempts[-1] if attempts else {}
        outcome = latest.get("outcome") or "待报告"
        note = latest.get("note") or "尚未提交审查报告"
        lines.append(f"| {label} | {_md_cell(outcome)} | {_md_cell(note)} |")
    human_reason = current.get("decision_reason") or current.get("reason") or (
        "已批准放行" if current.get("status") == "approved" else "待项目负责人人工 Review"
    )
    lines.append(f"| 人工 Review 最终签字 | {_md_cell(current.get('status') or '待审查')} | {_md_cell(human_reason)} |")
    lines.append("")
    lines.extend(_execution_metrics_lines(state))

    return "\n".join(lines), ready, []


def _architecture_md(plan):
    lines = ["# 总体架构设计说明书", "", plan["summary"], "", "## 技术选型与运行方式"]
    lines.extend(f"- {k} · `{v}`" for k, v in plan["target_stack"].items())
    for name, key in [("系统分层", "layers"), ("模块通信", "communication"),
                      ("公共基础设施", "infrastructure"), ("事务与数据一致性", "consistency")]:
        lines.extend(["", "## " + name, plan[key]])
    lines.extend(["", "## 模块边界与依赖"])
    nodes = {r["module_id"]: f"M{i}" for i, r in enumerate(plan["boundaries"])}
    graph = ["```mermaid", "flowchart LR"]
    for row in plan["boundaries"]:
        mid = row["module_id"]
        lines.extend(["", f"### {mid} · `{row['directory']}`", row["responsibility"],
                      "- 关联需求 · " + ("、".join(row.get("requirement_ids", [])) or "无"),
                      "- 数据归属 · " + ("、".join(row["owns"]) or "无"),
                      "- 依赖模块 · " + ("、".join(row["depends_on"]) or "无")])
        graph.append(f'  {nodes[mid]}["{_md_cell(mid)}"]')
        graph.extend(f"  {nodes[mid]} --> {nodes[dep]}" for dep in row["depends_on"])
    lines.extend(["", *graph, "```", "", "## 工程入口与共享文件"])
    lines.extend(f"- `{f['path']}` · {f['owner_module']} · {f['responsibility']}" for f in plan["repo_layout"])
    lines.extend(["", "## 关键决策与约束", *["- " + d for d in plan["decisions"] + plan["constraints"]]])
    if plan.get("follow_ups"):
        lines.extend(["", "## 后续工作（无需答复）", *["- " + item for item in plan["follow_ups"]]])
    return "\n".join(lines), True, []


def _contract_lines(doc):
    lines = ["", "## 模块能力"]
    for cap in doc["capabilities"]:
        lines.append(f"- {cap['module_id']}（{'、'.join(cap['requirement_ids'])}） · {'、'.join(cap['abilities'])}")
    for title, field in [("公共类型", "shared_types"), ("枚举", "enums")]:
        if doc[field]:
            lines.extend(["", "## " + title])
            for name, value in doc[field].items():
                lines.append(f"- {name} · " + ("、".join(value) if isinstance(value, list) else value))
    lines.extend(_state_lines(doc))
    for c in doc["internal_contracts"]:
        lines.extend(["", f"## {c['id']} · {c['kind']}", f"提供方 {c['provider']}，调用方 {'、'.join(c['consumers'])}",
                      "", f"`{c['signature']}`", c["behavior"], "异常 · " + ("、".join(c["errors"]) or "无")])
    return lines


def _state_lines(doc):
    lines = []
    for machine in doc["state_machines"]:
        lines.extend(["", "## 状态机 · " + machine["entity"], machine["conflicts"], "", "```mermaid", "stateDiagram-v2"])
        names = {state: f"S{i}" for i, state in enumerate(doc["enums"][machine["enum"]])}
        lines.extend(f'    state "{s}" as {key}' for s, key in names.items())
        for t in machine["transitions"]:
            lines.append(f"    {names[t['source']]} --> {names[t['target']]}: {t['event']}")
        lines.extend(["```", ""])
        for t in machine["transitions"]:
            lines.append(f"- {t['source']} · {t['event']} · {t['condition']} · {t['target']} · {t['effect']}")
            if "actor" in t:
                lines.append(f"  - 操作者 · {t['actor']}，幂等 · {t['idempotency']}")
    if doc["invariants"]:
        lines.extend(["", "## 业务不变量", *["- " + v for v in doc["invariants"]]])
    return lines


DETAIL_FILES = (("data_model", "逻辑数据模型"), ("states", "状态机"),
                ("contracts", "公共接口契约"), ("flows", "核心业务流程"))


def detail_markdown(doc):
    """Render the four authoritative views without another model call."""
    def names(values):
        return "、".join(values) or "无"

    data = []
    for title, field in (("公共类型", "shared_types"), ("枚举", "enums")):
        if doc[field]:
            data.extend(["", "## " + title])
            for key, value in doc[field].items():
                data.append(f"- {key} · {names(value) if isinstance(value, list) else value}")
    for e in doc["entities"]:
        data.extend(["", f"## {e['name']} · {e['owner']}", e.get("description", ""),
                     "", "| 字段 | 类型 | 必填 | 说明 |", "| --- | --- | --- | --- |"])
        for f in e["fields"]:
            row = (f["name"], f["type"], "是" if f["required"] else "否", f["description"])
            data.append("| " + " | ".join(map(_md_cell, row)) + " |")
        data.extend(["", "关联实体 · " + names(e["references"]), *["- " + c for c in e["constraints"]]])
    api = []
    for c in doc["api_contracts"]:
        api.extend(["", f"## {c['id']} · {c['name']}", f"`{c['method']} {c['path']}`", "",
                    "- 所属模块 · " + c["owner"], "- 需要认证 · " + ("是" if c["auth_required"] else "否"),
                    "- 权限 · " + c["permission"], "- 幂等 · " + c["idempotency"],
                    "- 错误 · " + names(c["error_codes"])])
        for title, field in (("请求", "request_schema"), (f"响应 {c['success_status']}", "response_schema")):
            api.extend(["", "### " + title, "```json", json.dumps(c[field], ensure_ascii=False, indent=2), "```"])
    flows = []
    for f in doc["flows"]:
        flows.extend(["", "## " + f["name"], ""])
        for label, key in (("需求", "requirement_ids"), ("模块", "module_ids"),
                           ("接口", "contract_ids"), ("状态转换", "transitions")):
            flows.append(f"- {label} · {names(f[key])}")
        flows.extend(["", *[f"{i}. {step}" for i, step in enumerate(f["steps"], 1)],
                      "", "异常处理 · " + names(f["exception_branches"])])
    rows = dict(data_model=data, states=_state_lines(doc), contracts=api, flows=flows)
    return {key: "\n".join(["# " + title, "", *(rows[key] or ["本项目无适用条目。"])])
            for key, title in DETAIL_FILES}


def list_documents(state: dict[str, Any], store: Any = None) -> list[dict[str, Any]]:
    """Build Markdown engineering documents for a Studio run."""
    bundle = _load_plan_bundle(state, store)
    specs = [
        ("requirements_spec", "design_spec", "需求规格说明书", "requirements-spec.md", "requirements", _requirements_spec_md(state)),
        ("overview_design", "design_spec", "概要设计说明书", "overview-design.md", "product", _overview_design_md(state)),
        ("completion_report", "delivery", "项目完成情况说明书", "project-completion-report.md", "delivery", _completion_report_md(state, bundle)),
        ("requirements_review", "delivery", "需求评审文档", "requirements-review.md", "delivery", _requirements_review_md(state, bundle)),
        ("experiment_review", "delivery", "基础实验评审表", "experiment-review-table.md", "delivery", _experiment_review_md(state, bundle)),
    ]
    design = state.get("detailed_design") or {}
    if design.get("design_version") == 3:
        pages = detail_markdown(design)
        specs[2:2] = [(key, "design_spec", title, f"{i:02d}-{title}.md", "detailed_design",
                       (pages[key], True, [])) for i, (key, title) in enumerate(DETAIL_FILES, 1)]
    else:
        specs.insert(2, ("detailed_design", "design_spec", "详细设计说明书", "detailed-design.md",
                         "detailed_design", _detailed_design_md(state)))
    arch = state.get("stages", {}).get("architecture", {}).get("draft", {}).get("architecture")
    if arch:
        specs.insert(2, ("architecture", "design_spec", "总体架构", "architecture.md", "architecture", _architecture_md(arch)))
    docs: list[dict[str, Any]] = []
    for doc_id, group, title, filename, stage_id, (markdown, ready, keywords) in specs:
        docs.append({
            "id": doc_id,
            "group": group,
            "title": title,
            "filename": filename,
            "stage_id": stage_id,
            "ready": ready,
            "keywords": keywords,
            "markdown": markdown,
        })
    return docs


def _project_dev_spec_md(state: dict[str, Any], bundle: dict[str, Any]) -> tuple[str, bool, list[str]]:
    from .codegen.policy import render_project_dev_spec_markdown, resolve_project_rules

    rule_book = resolve_project_rules(state, bundle.get("plan"))
    markdown = render_project_dev_spec_markdown(rule_book, title=_product_name(state))
    ready = bool(state.get("detailed_design") or state.get("spec") or state.get("project_rules"))
    return markdown, ready, []


def get_document(state: dict[str, Any], doc_id: str, store: Any = None) -> dict[str, Any]:
    if doc_id == "project_dev_spec":
        bundle = _load_plan_bundle(state, store)
        markdown, ready, keywords = _project_dev_spec_md(state, bundle)
        return {
            "id": "project_dev_spec",
            "group": "rules",
            "title": "项目开发与测试规范（PROJECT_DEV_SPEC）",
            "filename": "PROJECT_DEV_SPEC.md",
            "stage_id": "detailed_design",
            "ready": ready,
            "keywords": keywords,
            "markdown": markdown,
        }
    for doc in list_documents(state, store):
        if doc["id"] == doc_id:
            return doc
    raise HTTPException(404, f"未找到工程文档：{doc_id}")
