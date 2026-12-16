"""Public, run-local memory and typed output for the intake discussion."""
from typing import Literal
from pydantic import BaseModel, Field, model_validator

from .prompts import STAGES


LAB1_TEAM = {
    "coordinator": ("协调 Agent", "主持议题、安排并行与接力任务并收束提案"),
    "product": ("产品 Agent", "明确目标人群、产品范围和排除项"),
    "interaction": ("交互设计 Agent", "设计主任务页面的信息层级、布局、视觉规范和交互状态"),
    "design_qa": ("设计 QA Agent", "对照需求检查产品初稿，为可用性、视觉一致性与异常恢复给出可验收的修正方案"),
    "requirements": ("需求 Agent", "提炼需求来源、业务规则和验收条件"),
    "planner": ("规划 Agent", "分析交付依赖、实施顺序与任务边界"),
    "developer": ("开发 Agent", "说明实现边界、技术风险与可行条件"),
    "tester": ("测试 Agent", "检查验收条件、异常场景和证据"),
    "delivery": ("交付 Agent", "核对交接资料、版本和验收责任"),
    "reviewer": ("评审 Agent", "独立复核结论、证据和阻断项"),
    "architect": ("架构 Agent", "设计模块、数据约束与接口"),
}


def member(role_id):
    name, focus = LAB1_TEAM[role_id]
    return dict(id=role_id, name=name, focus=focus)


class Assignment(BaseModel):
    role: Literal["product", "requirements", "planner", "developer", "tester", "delivery", "architect", "interaction", "design_qa"]
    task: str = Field(min_length=1, max_length=500)


class Agenda(BaseModel):
    summary: str = Field(min_length=1, max_length=1200)
    batches: list[list[Assignment]] = Field(min_length=1, max_length=7)

    @model_validator(mode="after")
    def check_panel(self):
        ids = [task.role for batch in self.batches for task in batch]
        if any(not batch for batch in self.batches) or len(set(ids)) != len(ids) or len(ids) < 2:
            raise ValueError("至少两位不同成员，每人只分派一次，每组不能为空")
        return self


class IntakeEvidence(BaseModel):
    material_id: str
    quote: str = Field(min_length=1)


class IntakeQuestion(BaseModel):
    topic_key: str = Field(pattern=r"^[a-z0-9_-]{1,80}$")
    question: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    evidence: list[IntakeEvidence] = Field(min_length=1, max_length=8)
    examples: list[str] = Field(default_factory=list, max_length=3)


class InputBrief(BaseModel):
    summary: str = Field(min_length=1, max_length=6000)
    confirmed_facts: list[IntakeEvidence] = Field(max_length=40)
    assumptions: list[str] = Field(max_length=20)
    open_questions: list[str] = Field(max_length=15)
    clarification: IntakeQuestion | None = None


MEMORY_LIMIT = 8
STAGE_ORDER = ("input", *STAGES)


def remember(state, execution):
    """Commit a role's public statement in the same transaction as node success."""
    role = execution.get("role")
    role_id = role["id"] if role else {"generate": "@host", "review": "@reviewer"}.get(execution["node_id"])
    if not role_id:
        return
    output = execution["output"]
    entry = dict(execution_id=execution["id"], proposal_id=execution["key"], stage=execution["stage_id"],
                 summary=output.get("summary", "")[:800])
    if role:
        entry["sections"] = [dict(title=section["title"][:120], content=section["content"][:400])
                             for section in output.get("sections", [])[:3]]
        entry["replies"] = [dict(proposal_id=reply["proposal_id"], position=reply["position"],
                                 reason=reply["reason"][:300], change=reply.get("change", "")[:300])
                            for reply in output.get("replies", [])[:3]]
    memory = state.setdefault("role_memories", {}).setdefault(role_id, [])
    memory.append(entry)
    del memory[:-MEMORY_LIMIT]


def message_ids(messages, stage):
    return [message["id"] for message in messages if message["stage"] == stage]


def design_checks(proposals, decisions):
    """Only accepted QA proposals are implementation constraints."""
    accepted = {d["proposal_id"] for d in decisions if d["disposition"] == "accepted"}
    return [section for post in proposals
            if post["role"]["id"] == "design_qa" and post["id"] in accepted
            for section in post.get("sections", [])]


def model_context(state, context, role_id=None):
    stage = context["stage"]
    upstream = STAGE_ORDER[:STAGE_ORDER.index(stage)]
    human = [m for m in state.get("roundtable_messages", []) if m["stage"] in (*upstream, stage)]
    approved = []
    for name in upstream:
        info = state["stages"].get(name, {})
        if not info.get("confirmed"):
            continue
        draft = info["draft"]
        own_ids = {p["id"] for p in info.get("discussion", []) if p["role"]["id"] == role_id}
        approved.append(dict(stage=name, summary=draft["summary"], confirmation_note=info.get("confirmation_note", ""),
                             role_decisions=[item for item in draft.get("decisions", []) if item["proposal_id"] in own_ids]))
    return dict(context, input_brief=state.get("input_brief") if stage != "input" else None,
                roundtable_messages=human, role_memory=state.get("role_memories", {}).get(role_id, []),
                approved_outcomes=approved)
