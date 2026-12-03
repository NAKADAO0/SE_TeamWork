"""Reuse existing route services without changing their prompts, contracts or business rules.

The existing services are closure-based route handlers. This adapter binds their
public inputs once; a future service extraction only needs to replace this file.
"""
from fastapi import BackgroundTasks
from ..workflow import JobRequest, SpecConfirmation
from ..delivery import Revision, CompileRequest, Confirmation

def pm_handoff(state):
    if not state.get("roundtable"):
        return None
    brief = state.get("input_brief") or {}
    packet = {"run_id": state["id"], "project_input": state["source"],
              "input_brief": {k: brief[k] for k in ("summary", "confirmed_facts", "assumptions", "open_questions") if k in brief},
              "proposals": []}
    for stage in ("requirements", "product"):
        info = state["stages"].get(stage, {})
        artifact = next((a for a in reversed(state["artifacts"]) if a["stage_id"] == stage and not a.get("superseded")), None)
        if not artifact or not info.get("confirmed"):
            raise ValueError("PM 规划需要已确认的需求与产品设计 Proposal")
        packet["proposals"].append({**{k: artifact[k] for k in ("stage_id", "version", "summary", "requirement_keywords", "product_keywords", "spec", "assumptions", "decisions", "vote_results") if k in artifact},
                                    "confirmation_note": info.get("confirmation_note", ""),
                                    "confirmed_at": info.get("confirmed_at"),
                                    "discussion": [{"id": d["id"], "role": d["role"]["name"], "summary": d["summary"]} for d in info.get("discussion", [])]})
    if state.get("detailed_design"):
        packet["detailed_design"] = state["detailed_design"]
    return packet


class PlanningAdapter:
    def __init__(self, workflow, delivery):
        self.handlers = {route.path: route.endpoint for route in [*workflow.routes, *delivery.routes]}

    def create_spec(self, spec):
        value = self.handlers["/specs"](spec)
        self.handlers["/specs/{sid}/confirm"](value["spec_id"], SpecConfirmation(expected_version=1))
        return {"spec_id": value["spec_id"], "version": 1}

    def plan(self, spec_ref, handoff=None):
        background = BackgroundTasks()
        submitted = self.handlers["/planning-jobs"](JobRequest(spec_ref=spec_ref, mode="live_llm", proposal_handoff=handoff), background)
        for task in background.tasks:
            task.func(*task.args, **task.kwargs)
        result = self.handlers["/planning-jobs/{jid}"](submitted["job_id"])
        if result["status"] != "succeeded":
            raise ValueError("PM 规划未通过：" + str(result))
        return result["plan_ref"]

    def validate(self, ref):
        return self.handlers["/plans/{pid}/validate"](ref["plan_id"], Revision(revision=ref["revision"]))

    def compile(self, ref, config=None):
        return self.handlers["/plans/{pid}/compile"](ref["plan_id"], CompileRequest(revision=ref["revision"], config=config))

    def confirm(self, ref, execution_id):
        return self.handlers["/plans/{pid}/confirm"](ref["plan_id"], Confirmation(revision=ref["revision"], execution_plan_id=execution_id))
