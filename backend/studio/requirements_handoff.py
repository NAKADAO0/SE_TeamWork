"""Versioned requirements and independent review evidence."""
import re


def artifacts(state):
    return [item for item in state["artifacts"] if item["stage_id"] == "requirements"]


def build(artifact, draft, review, previous=None, answers=()):
    requirements = artifact["spec"].get("requirements", [])
    by_id = {item["id"]: item for item in requirements if item.get("id")}
    issues = {}
    for source, entries in (
        ("proposal", draft.get("decision_requests") or [
            {"id": f"Q{i}", "question": question} for i, question in enumerate(draft.get("questions", []), 1)
        ]),
        ("review", review.get("issues", [])),
    ):
        for entry in entries:
            raw = entry.get("message") or entry["question"]
            question = entry.get("question") or raw
            ids = entry.get("requirement_ids") or [
                key for key in by_id if re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", raw, re.ASCII)
            ]
            ids = list(dict.fromkeys(key for key in ids if key in by_id))
            issue = issues.setdefault(question, dict(
                id=entry["id"] if source == "proposal" else "review:" + entry["id"],
                question=question, requirement_ids=[], project_level=False, owner="review",
                impact="", options=[], recommendation="", evidence=[], topic_key=entry.get("topic_key", ""),
            ))
            issue["requirement_ids"] = list(dict.fromkeys(issue["requirement_ids"] + ids))
            issue["project_level"] |= bool(entry.get("project_level"))
            issue["evidence"].append(dict(source=source, id=entry["id"], text=raw, blocking=entry.get("severity") == "blocking", version=artifact["version"]))
            if (source == "proposal" and entry.get("category") != "ordinary") or entry.get("requires_user"):
                issue["owner"] = "decision"
            elif issue["owner"] != "decision" and (entry.get("team_can_complete") or entry.get("category") == "ordinary"):
                issue["owner"] = "team"
            for field in ("impact", "options", "recommendation"):
                if entry.get(field):
                    issue[field] = entry[field]

    implemented = []
    if previous:
        before = {item["id"]: item for item in previous["requirements"] if item.get("id")}
        verified = {item["issue_id"]: item for item in (review.get("verified_answers") or []) if item.get("evidence")}
        for old in previous["open_issues"]:
            current = issues.get(old["question"])
            if current:
                current["id"] = old["id"]
                continue
            check = verified.get(old["id"])
            answer = next((item for item in reversed(answers) if item.get("action") == "answer"
                           and any(q["id"] == old["id"] and q["question"] == old["question"] for q in item.get("questions", []))), None)
            changes = [
                dict(requirement_id=key, field=field, before=before[key].get(field), after=by_id[key].get(field))
                for key in old["requirement_ids"] if key in before and key in by_id
                for field in ("goal", "acceptance") if before[key].get(field) != by_id[key].get(field)
            ]
            if answer and check and changes:
                implemented.append(dict(issue=old, answer=answer, review=check["evidence"], changes=changes))
            elif old["owner"] == "decision" or any(e.get("blocking") for e in old["evidence"]):
                issues[old["question"]] = old
    return dict(version=artifact["version"], requirements=requirements, open_issues=list(issues.values()),
                implemented=implemented, reviewed=bool(review))


def populate_legacy(state):
    """Recover only evidence tied to the saved execution, never the current stage draft."""
    calls = [call for call in state.get("executions", []) if call["stage_id"] == "requirements"]
    writes = [(i, call) for i, call in enumerate(calls) if call["node_id"] == "artifact"
              and (call.get("output") or {}).get("saved")]
    for artifact in artifacts(state):
        if "requirements_handoff" in artifact:
            continue
        draft, review = artifact, {}
        created_at = artifact.get("created_at", "")
        matches = [(pos, call) for pos, call in writes
                   if call.get("started_at", "") <= created_at <= call.get("ended_at", "") and created_at]
        if len(matches) == 1:
            pos, write = matches[0]
            prefix = write["key"]
            review_key = prefix.removesuffix("artifact") + "review"
            generation = next((call["output"] for call in reversed(calls[:pos])
                               if call["node_id"] == "generate" and call.get("output")), None)
            if generation and generation.get("spec") == artifact["spec"]:
                draft = generation
                review = next((call["output"] for call in calls[pos+1:]
                               if call["key"] == review_key and call.get("output")), {})
        artifact["requirements_handoff"] = build(artifact, draft, review)
    return state


def confirmed(state):
    info = state["stages"].get("requirements", {})
    if not info.get("confirmed"):
        return None
    version = info.get("confirmed_version")
    artifact = next((item for item in reversed(artifacts(state)) if not item.get("superseded")
                     and (item["version"] == version if version else item["spec"] == info["draft"]["spec"])), None)
    return artifact.get("requirements_handoff") if artifact else None


def answer_requests(state):
    artifact = next((item for item in reversed(artifacts(state)) if not item.get("superseded")), None)
    return [issue for issue in (artifact or {}).get("requirements_handoff", {}).get("open_issues", [])
            if issue["owner"] == "decision"]
