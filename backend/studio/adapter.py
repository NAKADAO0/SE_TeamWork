"""Reuse existing route services without changing their prompts, contracts or business rules.

The existing services are closure-based route handlers. This adapter binds their
public inputs once; a future service extraction only needs to replace this file.
"""
from fastapi import BackgroundTasks
from ..workflow import JobRequest, SpecConfirmation
from ..delivery import Revision, CompileRequest, Confirmation
from .codegen.policy import compact_rules_for_design, resolve_project_rules

def architecture_handoff(state):
    stage = state.get("stages", {}).get("architecture", {})
    if not stage.get("confirmed") or not (stage.get("architecture_topics") or stage.get("operator_resolution")):
        return {}
    draft = stage["draft"]
    posts = {item["id"]: item for item in stage.get("discussion", [])}
    return {"architecture_decisions": {
        "confirmed_at": stage.get("confirmed_at"),
        "topics": stage.get("architecture_topics", []),
        **({"supplemental_checks":draft["supplemental_checks"]} if draft.get("supplemental_checks") else {}),
        **({"verification_plan":draft["verification_plan"]} if draft.get("verification_plan") else {}),
        "decisions": [
            dict(decision, topic_id=posts.get(decision["proposal_id"], {}).get("role", {}).get("topic_id"))
            for decision in draft.get("decisions", [])
        ],
        "human_decisions": [item for item in state.get("decision_ledger", [])
                            if item.get("stage_id") == "architecture" and item.get("status") == "answered"],
    }}


def pm_handoff(state):
    if state.get("imported_design"):
        product = state.get("stages", {}).get("product", {})
        proposals = []
        if product.get("imported_from_design") or product.get("confirmed"):
            artifact = next((item for item in reversed(state.get("artifacts", []))
                             if item["stage_id"] == "product" and not item.get("superseded")), None)
            if artifact:
                proposals.append({key: artifact[key] for key in
                                  ("stage_id", "version", "summary", "spec", "product_keywords")
                                  if key in artifact})
        rules_packet = (
            {"project_rules": compact_rules_for_design(resolve_project_rules(state), "planning")}
            if (state.get("spec") or state.get("detailed_design") or state.get("project_rules"))
            else {}
        )
        return {
            "run_id": state["id"],
            "project_input": state["source"],
            "input_brief": {"summary": state["source"]},
            "proposals": proposals,
            "detailed_design": state["detailed_design"],
            "imported_design": state["imported_design"],
            **rules_packet,
            **architecture_handoff(state),
        }
    if not state.get("roundtable"):
        return None
    brief = state.get("input_brief") or {}
    packet = {"run_id": state["id"], "project_input": state["source"],
              "input_brief": {k: brief[k] for k in ("summary", "confirmed_facts", "assumptions", "open_questions") if k in brief},
              "proposals": []}
    if (state.get("project_template") or {}).get("template_id") == "threejs-web":
        from .templates import template_prompt_context
        packet["web_plan"] = template_prompt_context(state, "planning")
    for stage in ("requirements", "product"):
        info = state["stages"].get(stage, {})
        artifact = next((a for a in reversed(state["artifacts"]) if a["stage_id"] == stage and not a.get("superseded")), None)
        if not artifact or not info.get("confirmed"):
            raise ValueError("PM 规划需要已确认的需求与产品设计 Proposal")
        if stage == "product" and info.get("draft", {}).get("ui_acceptance"):
            packet["ui_acceptance"] = info["draft"]["ui_acceptance"]
        packet["proposals"].append({**{k: artifact[k] for k in ("stage_id", "version", "summary", "requirement_keywords", "product_keywords", "spec", "assumptions", "decisions", "vote_results") if k in artifact},
                                    "confirmation_note": info.get("confirmation_note", ""),
                                    "confirmed_at": info.get("confirmed_at"),
                                    "discussion": [{"id": d["id"], "role": d["role"]["name"], "summary": d["summary"]} for d in info.get("discussion", [])]})
    revision = state.get("design_revision")
    if revision:
        # Keep the historical proposals in storage. Do not feed obsolete
        # acceptance text back into the design or planning model.
        packet["ui_acceptance"] = revision["ui_acceptance"]
        packet["current_spec"] = state["spec"]
        packet["revision_note"] = revision["reason"]
        for proposal in packet["proposals"]:
            proposal["spec"] = state["spec"]
            for key in ("summary","assumptions","discussion","decisions","vote_results"):
                proposal.pop(key, None)
            proposal["source"] = "reconciled_spec"
    if state.get("detailed_design"):
        packet["detailed_design"] = state["detailed_design"]
    if state.get("spec") or state.get("detailed_design") or state.get("project_rules"):
        packet["project_rules"] = compact_rules_for_design(resolve_project_rules(state), "planning")
    return dict(packet, **architecture_handoff(state))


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
