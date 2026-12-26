"""Read-only P4 adviser. Only the scheduler can apply a validated decision."""

import json
import os
import re
import threading
import time
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from queue import Empty, Queue

from . import long_runs, recovery

MODES = ("off", "shadow", "bounded")
TIMEOUT = 0.5
COLUMN = re.compile(
    r"\bno such column:\s*([a-z_]\w*\.[a-z_]\w*)\b(?!\.)", re.IGNORECASE
)
TABLE = re.compile(
    r"\bno such table:\s*([a-z_]\w*(?:\.[a-z_]\w*)?)\b(?!\.)", re.IGNORECASE
)


def configured():
    value = os.getenv("WF_SUPERVISOR_MODE", "off").strip().lower()
    return value if value in MODES else "off"


def mode(options):
    saved = options.get("supervisor_mode")
    if not options.get("recovery") or saved not in MODES:
        return "off"
    # A live rollback can only reduce the authority frozen at run creation.
    return MODES[min(MODES.index(saved), MODES.index(configured()))]


def budget():
    window = long_runs.active.get()
    if not window:
        return {}
    with window.lock:
        used = dict(window.counts, seconds=int(time.monotonic() - window.started))
        return {
            k: {"limit": v, "left": max(0, v - used[k])}
            for k, v in window.limits.items()
        }


def _interfaces(state):
    components = {
        c["id"]: c
        for c in (state.get("design", {}).get("engineering_v2") or {}).get(
            "components", []
        )
    }
    tasks = {t["id"]: t for t in state["plan"]["tasks"]}
    owners = defaultdict(set)
    for wave in state["plan"]["workstreams"]:
        for tid in wave["task_ids"]:
            task = tasks[tid]
            component = components.get(task.get("component_id"), {})
            for ref in task.get("contract_refs") or ():
                if ref in component.get("provides", []):
                    owners[ref].add(wave["id"])
    return {ref: next(iter(ids)) for ref, ids in owners.items() if len(ids) == 1}


def _failure(summary, base, acceptance, refs):
    commit = base or summary.get("base_commit")
    if not commit or not acceptance:
        return None
    text = (
        str(summary.get("stderr") or "")[-6000:]
        + "\n"
        + str(summary.get("stdout") or "")[-6000:]
    )
    if summary.get("category") in (
        "billing",
        "high_risk",
        "contract",
    ) or recovery.classify(text)[0] in ("billing", "high_risk", "contract"):
        return None
    interface = summary.get("contract_id") or summary.get("interface_id")
    if not interface and len(refs) == 1:
        interface = refs[0]
    if (interface and not isinstance(interface, str)) or (
        refs and interface not in refs
    ):
        return None
    matches = {
        (kind, match.casefold())
        for kind, pattern in (("column", COLUMN), ("table", TABLE))
        for match in pattern.findall(text)
    }
    if len(matches) > 1:
        return None
    if matches:
        kind, field = matches.pop()
    else:
        kind, field = summary.get("error_code"), summary.get("field")
        if not (
            interface
            and isinstance(kind, str)
            and kind
            and isinstance(field, str)
            and field
        ):
            return None
    fingerprint = recovery.digest([acceptance, commit, interface, kind, field])
    return fingerprint, interface


def snapshot(state, deps):
    opts = state["options"]
    stage = long_runs.current(state)
    ready, waits = recovery.schedule(state, deps)
    allowed = set(stage["lanes"]) if stage else set(deps)
    board = state.get("blackboard", {})
    acceptance = opts.get("acceptance_digest")
    tasks = {t["id"]: t for t in state["plan"]["tasks"]}
    evidence = {}
    merged = {}
    retries = {}
    approvals = []
    for key, lane in state["lanes"].items():
        if lane["status"] == "merged":
            merged[key] = lane.get("merged_commit") or board.get("base_commit")
        if lane["status"] != "awaiting_approval":
            continue
        approvals.append(key)
        # The human-readable annotation must not change the scheduling digest on replay.
        if key in waits:
            waits[key]["reason"] = "等待接管"
        if lane.get("conflicts"):
            continue
        for index, task in enumerate(lane.get("tasks", [])):
            retry = task.get("retry") or {}
            if retry.get("max", 0) > 0:
                retries[key] = max(0, retry["max"] - retry.get("count", 0))
            summary = task.get("test_summary") or {}
            if summary.get("exit_code") == 0 or summary.get("policy_violations"):
                continue
            refs = tasks.get(task.get("id"), {}).get("contract_refs") or []
            failure = _failure(summary, lane.get("base_commit"), acceptance, refs)
            if failure:
                fingerprint, interface = failure
                evidence[f"{key}/{index}/{fingerprint}"] = {
                    "lane": key,
                    "fingerprint": fingerprint,
                    "interface": interface,
                }
    return {
        "run_id": state["run_id"],
        "baseline": acceptance,
        "head": state.get("main_commit"),
        "dag": {k: sorted(v) for k, v in deps.items()},
        "merged": merged,
        "milestone": deepcopy(stage),
        "regressions": len(state.get("regressions", [])),
        "approvals": sorted(approvals),
        "waiting": waits,
        "evidence": evidence,
        "ready": [w["id"] for w in ready if w["id"] in allowed],
        "parallelism": opts.get("parallelism", 4),
        "owners": _interfaces(state),
        "retries": retries,
        "budget": deepcopy(state.get("supervisor_budget", {})),
    }


def _rules(view):
    groups = defaultdict(list)
    for ref, row in view["evidence"].items():
        groups[row["fingerprint"]].append(ref)
    ready = view["ready"]
    digest = recovery.digest(view)
    for _, refs in sorted(groups.items()):
        lanes = sorted({view["evidence"][r]["lane"] for r in refs})
        if len(lanes) < 2:
            continue
        interface = view["evidence"][refs[0]]["interface"]
        owner = view["owners"].get(interface)
        if owner in ready:
            action, reason = "prioritize", "多个泳道报告同一接口故障，优先验证提供方"
        elif owner in view["merged"]:
            action, reason = (
                "request_revision",
                "公共接口提供方已合并，请人工核对修订范围",
            )
        else:
            action, reason = "request_human", "同一基座出现重复故障，请联合接管"
        yield {
            "action": action,
            "affected_lanes": lanes,
            "owner_lane": owner,
            "evidence_refs": sorted(refs),
            "snapshot_digest": digest,
            "reason": reason,
        }
    near = [k for k, v in view["budget"].items() if v["left"] * 5 <= v["limit"]]
    if near and len(ready) > 1:
        owner = max(
            ready, key=lambda k: sum(k in parents for parents in view["dag"].values())
        )
        if owner != ready[0]:
            yield {
                "action": "prioritize",
                "affected_lanes": [owner],
                "owner_lane": owner,
                "evidence_refs": ["budget/" + k for k in sorted(near)],
                "snapshot_digest": digest,
                "reason": "剩余预算不超过 20%，优先验证下游依赖较多的泳道",
            }


def propose(view):
    return list(_rules(view))


def _bounded(view):
    result = Queue(maxsize=1)

    def run():
        try:
            result.put(propose(deepcopy(view)))
        except Exception:  # noqa: BLE001 - adviser failure must not stop the scheduler
            result.put(None)

    threading.Thread(target=run, daemon=True).start()
    try:
        return result.get(timeout=TIMEOUT)
    except Empty:
        return None


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS supervisor_decisions(
        run TEXT, kind TEXT, key TEXT, PRIMARY KEY(run,kind,key))""")


def _record(core, rid, kind, key, body):
    """Atomic insert of the replay marker and its public event."""
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")

        if db.execute(
            "INSERT OR IGNORE INTO supervisor_decisions VALUES(?,?,?)", (rid, kind, key)
        ).rowcount:
            db.execute(
                "INSERT INTO execution_events(run_id,type,body,created_at) VALUES(?,?,?,?)",
                (
                    rid,
                    "supervisor." + kind,
                    json.dumps(dict(body, decision_id=key), ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )


def observe(core, state, deps):
    """Compute checkpoint updates after the batch. Never alter the input state."""
    active = mode(state["options"])
    if active == "off":
        return {}
    view = snapshot(state, deps)
    expected = list(_rules(view))
    if not expected:
        return {"supervisor_priority": None}
    rid = state["run_id"]
    digest = recovery.digest(view)
    with core.db() as db:
        seen = {
            (kind, key)
            for kind, key in db.execute(
                "SELECT kind,key FROM supervisor_decisions WHERE run=?", (rid,)
            )
        }
    if ("rejected", digest) in seen:
        return {"supervisor_priority": None}
    keys = [
        recovery.digest([digest, item["action"], item["evidence_refs"]])
        for item in expected
    ]
    replay = all(("proposed", key) in seen for key in keys)
    proposals = expected if replay else _bounded(view)
    if (
        type(proposals) is not list
        or proposals != expected
        or snapshot(state, deps) != view
    ):
        if active == "bounded":
            _record(
                core,
                rid,
                "rejected",
                digest,
                {"snapshot_digest": digest, "reason": "监督建议超时、无效或已过期"},
            )
        return {"supervisor_priority": None}
    lanes = {}
    priority = None
    for key, item in zip(keys, expected):
        action = item["action"]
        owner = item["owner_lane"]
        actual = view["ready"][: view["parallelism"]]
        suggested = (
            sorted(view["ready"], key=lambda lane: lane != owner)[: view["parallelism"]]
            if action == "prioritize"
            else actual
        )
        body = dict(
            item,
            mode=active,
            original_dispatch=actual,
            suggested_dispatch=suggested,
            changes_dispatch=actual != suggested,
        )
        if active == "shadow":
            body["dispatch"] = actual
        if action == "prioritize" and not priority:
            priority = {"owner": owner, "key": key, "body": body}
        _record(core, rid, "proposed", key, body)
        if active == "shadow" or action == "prioritize":
            continue
        # Only annotate already blocked lanes. All existing HITL checks still apply.
        fingerprint = view["evidence"][item["evidence_refs"][0]]["fingerprint"]
        request = recovery.digest([action, owner, fingerprint])
        for lane in item["affected_lanes"]:
            lanes[lane] = dict(
                lanes.get(lane, state["lanes"][lane]), supervisor_wait=item["reason"]
            )
        _record(core, rid, "applied", request, dict(body, proposal_id=key))
    updates = {"supervisor_priority": priority if active == "bounded" else None}
    if lanes:
        updates["lanes"] = lanes
    return updates


def order(core, state, deps, ready):
    decision = state.get("supervisor_priority")
    if not decision or mode(state["options"]) != "bounded":
        return ready
    view = snapshot(state, deps)
    owner = decision["owner"]
    body = decision["body"]
    if (
        body["snapshot_digest"] != recovery.digest(view)
        or owner not in view["ready"]
        or [w["id"] for w in ready] != view["ready"]
        or not any(
            all(body.get(k) == v for k, v in rule.items()) for rule in _rules(view)
        )
        or body["action"] != "prioritize"
        or owner != body["owner_lane"]
    ):
        _record(
            core,
            state["run_id"],
            "rejected",
            decision["key"],
            {"reason": "调度快照已变化"},
        )
        return ready
    ordered = sorted(ready, key=lambda w: w["id"] != owner)
    _record(
        core,
        state["run_id"],
        "applied",
        decision["key"],
        dict(body, dispatch=[w["id"] for w in ordered[: view["parallelism"]]]),
    )
    return ordered


def history(core, rid, options):
    with core.db() as db:
        rows = db.execute(
            """SELECT type,body FROM execution_events WHERE run_id=?
                           AND type LIKE 'supervisor.%' ORDER BY seq DESC LIMIT 30""",
            (rid,),
        ).fetchall()
    return {
        "mode": mode(options),
        "events": [
            dict(json.loads(body), kind=kind.split(".")[1]) for kind, body in rows
        ],
    }


def integration_owners(view, paths, tasks):
    """Suggest owners from exact source locations. No permission to edit is implied."""
    return sorted({task["id"] for task in tasks
                   if task["id"] in view["merged_tasks"]
                   and paths.intersection(task.get("target_files", []))})
