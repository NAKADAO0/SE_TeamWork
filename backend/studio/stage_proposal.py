"""Render a specific saved roundtable artifact with its human review record."""
from html import escape

from .documents import parse_ui_acceptance_items
from .prompts import LABELS


def proposal_html(state, artifact):
    spec = artifact["spec"]
    stage = artifact["stage_id"]
    version = artifact["version"]
    reviews = [r for r in state.get("review_history", [])
               if r["stage"] == stage and r["version"] == version]
    status = "待人工审核"
    if reviews:
        status = "已确认" if reviews[-1]["action"] == "confirmed" else "已退回"
    if artifact.get("superseded"):
        status += " · 历史版本"
    title = f"{spec.get('product') or '项目'} · {LABELS[stage]} Proposal"
    sections = []

    def section(heading, entries):
        items = "".join(f"<li>{escape(str(item))}</li>" for item in entries if item)
        if items:
            sections.append(f"<section><h2>{heading}</h2><ul>{items}</ul></section>")

    scope = spec.get("scope", {})
    if stage == "requirements":
        section("项目目标", [scope.get("goal") or state.get("source")])
        req_keywords = artifact.get("requirement_keywords") or spec.get("requirement_keywords") or []
        section("需求分析关键词", req_keywords)
    else:
        section("阶段结论", [artifact["summary"], scope.get("goal")])
    section("纳入范围", scope.get("included", []))
    section("排除范围", scope.get("excluded", []))
    handoff = artifact.get("requirements_handoff")
    requirements = handoff["requirements"] if handoff else spec.get("requirements", [])
    section("需求与验收", [f"{r.get('id', '')} · {r.get('goal', '')}。验收：{r.get('acceptance', '')}"
                       for r in requirements])
    if handoff:
        groups = {heading: [] for heading in ("需要负责人决定", "团队可补写", "待复查", "已落实")}
        for issue in handoff["open_issues"]:
            heading = {"decision": "需要负责人决定", "team": "团队可补写", "review": "待复查"}[issue["owner"]]
            refs = "、".join(issue["requirement_ids"]) or ("项目级" if issue["project_level"] else "待关联")
            details = [issue["impact"],
                       *(f"{o['label']} · {o['description']}" for o in issue["options"]),
                       *(f"v{e['version']} {e['id']} · {e['text']}" for e in issue["evidence"])]
            groups[heading].append((f"{refs} · {issue['question']}", details))
        for item in handoff["implemented"]:
            details = [item["review"], *(f"{c['requirement_id']} · {c['before']} → {c['after']}" for c in item["changes"])]
            groups["已落实"].append((item["issue"]["question"], details))
        for heading, questions in groups.items():
            if questions:
                items = []
                for question, details in questions:
                    body = "".join(f"<p>{escape(detail)}</p>" for detail in details if detail)
                    items.append(f"<li><strong>{escape(question)}</strong>{body}</li>")
                sections.append(f"<section><h2>{heading}</h2><ul>{''.join(items)}</ul></section>")
    if stage == "product":
        keywords = artifact.get("product_keywords") or spec.get("product_keywords") or []
        section("产品方案关键词", keywords)
        section("产品设计", [f"{item.get('id', '')} · {item.get('description', '')}" for item in spec.get("design_items", [])])
        checks = artifact.get("ui_acceptance", [])
        draft = state.get("stages", {}).get("product", {}).get("draft") or {}
        if "ui_acceptance" not in artifact and not artifact.get("superseded") and draft.get("spec") == spec:
            checks = draft.get("ui_acceptance", [])
        section("设计 QA · 界面验收标准", [f"{item['title']} · {item['content']}" for item in checks])
    section("约束", [c.get("detail") if isinstance(c, dict) else c for c in spec.get("constraints", [])])
    section("待验证假设", artifact.get("assumptions", []))
    proposals = {e["key"]: e for e in state["executions"] if e.get("role") and e.get("output")}
    decisions = []
    for decision in artifact.get("decisions", []):
        source = proposals.get(decision["proposal_id"], {})
        actor = (source.get("role") or {}).get("name", decision["proposal_id"])
        summary = source.get("output", {}).get("summary", "")
        outcome = {"accepted": "采纳", "rejected": "拒绝", "needs_evidence": "待补证据"}.get(decision["disposition"], decision["disposition"])
        decisions.append(f"{actor} · {summary} · {outcome}。{decision['reason']}")
    section("圆桌讨论与取舍", decisions)
    for vote in artifact.get("vote_results", []):
        options = ["全部否决", *vote["options"]]
        section("方案表决", [vote["issue"], *(f"{option}（{count} 票）" for option, count in zip(options, vote["counts"])),
                        "结论：" + (options[vote["winner"]] if vote["winner"] else vote["outcome"])])
    section("人工审核记录", [f"{r['timestamp']} · {'确认' if r['action'] == 'confirmed' else '退回修改'} {r['note']}" for r in reviews])
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(title)}</title><style>body{{font:16px/1.65 system-ui;margin:2rem auto;max-width:52rem;'
            'padding:0 1rem;color:#19372f}li{margin:.5rem 0;overflow-wrap:anywhere}h2{font-size:1.2rem}</style>'
            f'<main><h1>{escape(title)}</h1><p>v{version} · {status} · {escape(state["id"])}</p>'
            + "".join(sections) + '</main></html>')


def detailed_design_html(state):
    doc = state["detailed_design"]
    product = (state.get("spec") or {}).get("product") or "系统"
    if doc.get("design_version") == 3:
        from .documents import detail_markdown
        content = escape("\n\n".join(detail_markdown(doc).values()))
        return '<!doctype html><meta charset="utf-8"><pre style="white-space:pre-wrap">' + content + '</pre>'
    if doc.get("introduction"):
        title = escape(doc.get("title") or f"{product} 详细设计说明书")
        intro = doc["introduction"]
        overview = doc["overview"]
        sections = [
            "<h2>1. 引言</h2>",
            "<ul>",
            f"<li><strong>编写目的</strong>：{escape(intro['purpose'])}</li>",
        ]
        terms = intro.get("terms") or []
        if terms:
            term_items = "".join(
                f"<li><code>{escape(t['term'])}</code>：{escape(t['definition'])}</li>"
                for t in terms
            )
            sections.append(f"<li><strong>术语定义</strong>：<ul>{term_items}</ul></li>")
        sections.append("</ul>")

        sections.append("<h2>2. 模块概述</h2><ul>")
        sections.append(f"<li><strong>职责范围</strong>：{escape(overview['scope'])}</li>")
        deps = overview.get("dependencies") or []
        if deps:
            dep_items = "".join(f"<li>{escape(d)}</li>" for d in deps)
            sections.append(f"<li><strong>上下游依赖</strong>：<ul>{dep_items}</ul></li>")
        sections.append("</ul>")

        sections.append("<h2>3. 数据结构设计</h2>")
        for idx, entity in enumerate(doc.get("entities") or [], start=1):
            sections.append(f"<h3>3.{idx} {escape(entity['name'])}</h3>")
            if entity.get("description"):
                sections.append(f"<p>{escape(entity['description'])}</p>")
            rows = "".join(
                "<tr>"
                f"<td><code>{escape(f['name'])}</code></td>"
                f"<td><code>{escape(f['type'])}</code></td>"
                f"<td>{'是' if f.get('required', True) else '否'}</td>"
                f"<td>{escape(f['description'])}</td>"
                "</tr>"
                for f in entity.get("fields") or []
            )
            sections.append(
                "<table><thead><tr><th>字段名</th><th>类型</th><th>必填</th><th>说明</th></tr></thead>"
                f"<tbody>{rows}</tbody></table>"
            )

        sections.append("<h2>4. 接口设计</h2>")
        for iface in doc.get("interfaces") or []:
            sections.append(f"<h3>{escape(iface['name'])}</h3><ul>")
            sections.append(f"<li><strong>接口名称 / 路径</strong>：<code>{escape(iface['path'])}</code></li>")
            params = iface.get("input_params") or []
            if params:
                p_items = "".join(f"<li>{escape(p)}</li>" for p in params)
                sections.append(f"<li><strong>输入参数</strong>：<ul>{p_items}</ul></li>")
            sections.append(f"<li><strong>输出结果</strong>：{escape(iface['output_result'])}</li>")
            errs = iface.get("error_codes") or []
            if errs:
                e_items = "".join(f"<li>{escape(e)}</li>" for e in errs)
                sections.append(f"<li><strong>异常错误码</strong>：<ul>{e_items}</ul></li>")
            sections.append("</ul>")

        sections.append("<h2>5. 处理流程与核心逻辑</h2>")
        for flow in doc.get("flows") or []:
            sections.append(f"<h3>{escape(flow['name'])}</h3>")
            step_items = "".join(f"<li>{escape(step)}</li>" for step in flow.get("steps") or [])
            sections.append(f"<ol>{step_items}</ol>")
            branches = flow.get("exception_branches") or []
            if branches:
                b_items = "".join(f"<li>{escape(b)}</li>" for b in branches)
                sections.append(f"<p><strong>异常分支</strong>：</p><ul>{b_items}</ul>")

        qa_rows = parse_ui_acceptance_items(doc.get("ui_acceptance") or [])
        if qa_rows:
            sections.append("<h2>设计 QA · 界面验收标准</h2>")
            body_rows = "".join(
                "<tr>"
                f"<td><code>{escape(row['index'])}</code></td>"
                f"<td>{escape(row['dimension'])}</td>"
                f"<td>{escape(row['requirement'])}</td>"
                f"<td>{escape(row['operation'])}</td>"
                f"<td>{escape(row['expected'])}</td>"
                f"<td>{'、'.join(f'<code>{escape(r)}</code>' for r in row['reqs']) if row['reqs'] else '-'}</td>"
                "</tr>"
                for row in qa_rows
            )
            sections.append(
                "<table><thead><tr><th>编号</th><th>检查维度</th><th>验收要求</th>"
                "<th>操作方法</th><th>预期结果</th><th>关联需求</th></tr></thead>"
                f"<tbody>{body_rows}</tbody></table>"
            )

        if "capabilities" in doc:
            from .documents import _contract_lines
            sections.append("<pre style='white-space:pre-wrap'>" + escape("\n".join(_contract_lines(doc))) + "</pre>")

        return (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title>"
            "<style>body{max-width:56rem;margin:auto;padding:2rem;font:15px/1.7 system-ui;color:#1f2329;overflow-wrap:anywhere}"
            "table{width:100%;border-collapse:collapse;margin:.8rem 0 1.4rem;font-size:14px}"
            "th,td{border:1px solid #d9dce3;padding:8px 10px;text-align:left;vertical-align:top}"
            "th{background:#f5f6f8;font-weight:600}code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:90%}"
            "h2{margin-top:1.8rem;border-bottom:1px solid #e5e7eb;padding-bottom:.35rem}</style>"
            f"<main><h1>{title}</h1><p>{escape(doc['summary'])}</p>" + "".join(sections) + "</main></html>"
        )

    title = escape(product) + " · 详细设计文档"
    sections = []
    for key, heading in (("modules","模块职责"), ("interfaces","接口设计"), ("data","数据设计"),
                         ("flows","关键流程与异常处理"), ("verification","验收与验证")):
        sections.append(f"<h2>{heading}</h2>")
        for chapter in doc[key]:
            sections.append("<h3>" + escape(chapter["title"]) + "</h3>")
            sections.extend("<p>" + escape(p) + "</p>" for p in chapter["paragraphs"])
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title><style>body{{max-width:56rem;margin:auto;padding:2rem;font:16px/1.7 system-ui;overflow-wrap:anywhere}}</style>"
            f"<main><h1>{title}</h1><p>{escape(doc['summary'])}</p>" + "".join(sections) + "</main></html>")
