"""Deterministic V3 decision coordination, adapted from fxy's source-accounted cards.

Untrusted suggestions may be grouped, never promoted into human decisions or
proof of technical verification. Every original question keeps a source ID.
"""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json

from .convergence import topic_key
from .models import DecisionRequest, Synthesis

_TEAM_DETAIL = {"test_setup", "document_maintenance", "implementation_detail"}


def _fingerprint(request):
    # Even identical topic IDs cannot collapse different conditions, option
    # ordering (first option may be the recommendation), costs, or commitments.
    record = {k: v for k, v in request.items() if k != "id"}
    record["requirement_ids"] = sorted(set(record.get("requirement_ids", [])))
    return sha256(json.dumps(record, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


def merge_questions(draft: dict, state: dict, *, stage: str = "architecture") -> dict:
    """Prepare a V3 synthesis for review; no calls, epoch increments or quota changes.

    Coordinates public questions by *exact decision contract*, independently
    of the review. A purely ordinary, explicitly delegated technical choice
    with an actual recommendation is retained as an AI decision. It cannot
    stand in for an answer or satisfy a review blocker. New constraints get
    different convergence keys even if a model recycles its stable topic ID.
    """
    result = deepcopy(draft)
    original = list(result.get("decision_requests") or [])
    known_questions = {r["question"] for r in original}
    used = {r["id"] for r in original}
    for question in result.get("questions", []):
        if question not in known_questions:
            index = 1
            while f"Q{index}" in used:
                index += 1
            key = f"Q{index}"
            original.append({"id": key, "question": question})
            used.add(key)
            known_questions.add(question)
    ids = [r["id"] for r in original]
    if len(ids) != len(set(ids)):
        raise ValueError("V3 决策来源 ID 重复，不能可靠分发回答")

    # Existing stage-scoped ledger is evidence, not permission to resolve a
    # changed decision. Only exact, confirmed keys are advertised as answered.
    answered = {item.get("key") for item in state.get("decision_ledger", [])
                if item.get("stage_id") == stage and item.get("status") == "answered"}
    clusters, delegated, ai, public = {}, [], list(result.get("ai_decisions", [])), []
    for raw in original:
        req = DecisionRequest.model_validate(raw).model_dump()
        sig = _fingerprint(req)
        source = {"id": req["id"], "topic_key": req["topic_key"],
                  "question": req["question"], "requirement_ids": req["requirement_ids"]}
        if sig in clusters:
            clusters[sig]["sources"].append(source)
            continue
        coordinated = dict(req, topic_key="v3:" + sig)
        # A broad scope/acceptance/constraint or quoted constraint stays public
        # even if the model also marked the question as a technical detail.
        team = (req["category"] == "ordinary" and req.get("team_detail") in _TEAM_DETAIL
                and not req.get("constraint_quote") and not req["project_level"]
                and bool(req["recommendation"].strip()))
        if team:
            record = {"request_id": req["id"], "topic_key": coordinated["topic_key"],
                      "sources": [source], "choice": req["recommendation"],
                      "basis": req["team_detail"], "status": "delegated"}
            ai.append({"question": req["question"], "topic_key": coordinated["topic_key"],
                       "choice": req["recommendation"], "impact": req["impact"],
                       "reason": f"由团队确定 {req['team_detail']}，仍需在方案与评审中验证。"})
            delegated.append(record)
        else:
            # main.remaining_requests drops ordinary requests; a quoted external
            # constraint or a still-unresolved technical *choice* must not vanish.
            if coordinated["category"] == "ordinary":
                coordinated["category"] = "constraint" if req.get("constraint_quote") else "scope"
            public.append(coordinated)
            record = {"request_id": req["id"], "topic_key": coordinated["topic_key"], "sources": [source],
                      "status": "answered" if topic_key(coordinated) in answered else "open"}
        clusters[sig] = record

    candidate = dict(result, questions=[r["question"] for r in public], decision_requests=public, ai_decisions=ai)
    # Validate contract bounds before publication, including the synthesized
    # public list and the cumulative AI decision list. Never truncate to fit.
    Synthesis.model_validate(candidate)
    if Counter(s["id"] for rec in clusters.values() for s in rec["sources"]) != Counter(ids):
        raise ValueError("V3 决策来源未逐项覆盖")
    candidate["coordination"] = {"version": 1, "stage": stage,
                                 "questions": [c for c in clusters.values() if c["status"] != "delegated"],
                                 "delegated": delegated}
    return candidate
