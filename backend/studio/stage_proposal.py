"""Render a specific saved roundtable artifact with its human review record."""
from html import escape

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
        section("模块职责", [f"{m.get('id', '')} · {m.get('responsibility', '')}" for m in spec.get("modules", [])])
        section("产品设计", [f"{item.get('id', '')} · {item.get('description', '')}" for item in spec.get("design_items", [])])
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
    title = escape(state["spec"]["product"]) + " · 详细设计文档"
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
