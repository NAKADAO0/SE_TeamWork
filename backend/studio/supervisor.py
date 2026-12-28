"""Bounded scheduling and recovery through validated Studio commands."""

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
    from .execution_limits import active
    limits = active.get()
    if not window:
        if not limits:
            return {}
        with limits.core.db() as db:
            row = db.execute("SELECT used FROM execution_counts WHERE run=? AND kind='calls' AND scope=''",
                             (limits.rid,)).fetchone()
        cap = limits.caps["calls"]
        return {"calls": {"limit": cap, "left": max(0, cap - (row[0] if row else 0))}}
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
    parts = [
        str(summary.get("stderr") or "")[-6000:],
        str(summary.get("stdout") or "")[-6000:],
    ]
    for preserved_key in ("last_real_failure", "original_failure"):
        preserved = summary.get(preserved_key)
        if isinstance(preserved, dict):
            parts.append(str(preserved.get("stderr") or "")[-4000:])
            parts.append(str(preserved.get("stdout") or "")[-4000:])
    text = "\n".join(p for p in parts if p)
    if summary.get("category") in (
        "billing",
        "quota",
        "repair_exhausted",
        "high_risk",
        "contract",
    ) or recovery.classify(text)[0] in ("billing", "quota", "repair_exhausted", "high_risk", "contract"):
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


def _review_cleared(state, current, draft):
    """A reviewed discussion note is history, never a substitute for an answer."""
    review = current.get("review") or {}
    if (not review.get("passed") or any(current.get(k) for k in
            ("hard_conflicts", "provisional", "unresolved_requests", "questions"))
            or draft.get("questions") or draft.get("decision_requests")
            or any(i.get("requires_user") or i.get("severity") == "blocking"
                   for i in review.get("issues", []))
            or any(d.get("disposition") == "needs_evidence" for d in draft.get("decisions", []))):
        return False
    notes = draft.get("disagreements")
    if not notes:
        return True
    return (current.get("discussion_notes") == notes
            and any(a.get("stage_id") == state["stage"] and a.get("action") == "answer"
                    for a in state.get("answers", []))
            and any(v.get("issue_id") and v.get("evidence") for v in review.get("verified_answers", [])))


def turbo_next(state):
    stage = state["stage"]
    if (not state.get("turbo") or not state.get("coordinated") or state.get("pause_requested")
            or state.get("step_remaining") is not None):
        return None
    rules = (state.get("project_rules") or {}).get("structured")
    if state.get("design_flow")=="v3":
        if stage=="planning" and state.get("design_prepared") and state.get("status")=="ready":
            return "start_planning"
        if stage=="architecture" and state["stages"].get("product",{}).get("confirmed"):
            current=state["stages"].get(stage,{})
            if state.get("status")=="ready":
                return "start_architecture"
            if (state.get("status")=="awaiting_confirmation" and current.get("review",{}).get("passed")
                    and not any(current.get(k) for k in ("hard_conflicts","provisional","unresolved_requests","questions"))
                    and current.get("draft",{}).get("architecture")):
                return "advance_detailed_design"
            return None
    if (stage == "architecture" and rules and state.get("detailed_design") and not state.get("plan_ref")
            and not state.get("imported_design") and state["stages"].get("product", {}).get("confirmed")):
        if state["status"] == "ready":
            return "start_architecture"
        current = state["stages"].get(stage, {})
        draft = current.get("draft") or {}
        from . import contract_gate
        if (state["status"] == "awaiting_confirmation" and current.get("review", {}).get("passed")
                and not any(current.get(k) for k in ("hard_conflicts", "provisional", "unresolved_requests",
                                                       "blueprint_spec_digest", "questions"))
                and draft.get("spec") and not draft.get("decision_requests")
                and contract_gate.valid(state.get("contract_reviews", {}).get(stage), rules, stage, draft)):
            return "advance_planning"
        return None
    current = state["stages"].get(stage, {})
    draft = current.get("draft") or {}
    if stage == "input" and state["status"] == "needs_input" and draft.get("clarification"):
        if not any(r["delegated"] for r in current.get("resolutions", [])):
            return "delegate"
    if (stage in ("requirements", "product") and state["status"] == "awaiting_confirmation"
            and draft.get("spec") and _review_cleared(state, current, draft)
            and all(m["id"] in draft.get("roundtable_message_ids", [])
                    for m in state.get("roundtable_messages", []) if m["stage"] == stage)):
        return "confirm"

def repair_answered(state, review, requests, hard, revision):
    """A verified answer can justify a rewrite, never an approval."""
    return bool(state.get("turbo") and state.get("coordinated") and state["stage"] == "requirements"
                and revision == 0 and not requests and not hard and review.get("verified_answers")
                and not state.get("pause_requested") and state.get("step_remaining") is None
                and any(a.get("action") == "answer" and a.get("stage_id") == "requirements"
                        for a in state.get("answers", []))
                and any(issue.get("requires_user") for issue in review.get("issues", [])))


def workflow_action(state, *, now=None):
    """Bounded lifecycle recovery. Only the service can opt a run into execution."""
    if (not state.get("turbo") or not state.get("coordinated") or state.get("pause_requested")
            or state.get("step_remaining") is not None or state.get("baseline_revision")):
        return None
    stage, status = state["stage"], state["status"]
    taken = state.get("supervisor_actions", [])
    def available(action):
        return not any(t["action"] == action and t["stage"] == stage for t in taken)
    if status == "failed" and recovery.classify(state.get("error") or "")[0] == "quota":
        wait = state.get("provider_wait")
        if not wait or not enabled_for(state) or wait != recovery.provider_wait(state, state["error"]):
            return None
        now = now or datetime.now().astimezone()
        if datetime.fromisoformat(wait["retry_at"]) <= now < datetime.fromisoformat(wait["expires_at"]):
            return "resume"
        return None
    if status == "failed" and available("resume"):
        error = state.get("error") or ""
        if ("返回格式无效" in error or "任务规则校验未通过" in error or
                recovery.classify(error)[0] == "transient"):
            return "resume"
    if (state.get("design_flow")=="v3" and stage=="architecture"
            and status in ("needs_input","needs_resolution")):
        # V3 logical review/delegation is separate from legacy heuristics which
        # assume an executable detailed design already exists.
        return None
    if (stage == "architecture" and status in ("needs_input", "needs_resolution")
            and available("reconcile_contract") and contract_updates(state)):
        return "reconcile_contract"
    if (stage == "architecture" and status in ("needs_input", "needs_resolution")
            and available("refresh_generated_rules") and stale_generated_rules(state)):
        return "refresh_generated_rules"
    if stage == "architecture" and status in ("needs_input", "needs_resolution") and available("replan"):
        if login_clarification(state):
            return "replan"
    if stage == "architecture" and status == "needs_resolution" and available("replan"):
        cur = state["stages"][stage]
        hard = cur.get("hard_conflicts", [])
        if (hard and all(i["id"].startswith("AC-") for i in hard)
                and not cur.get("questions") and not cur.get("unresolved_requests")
                and not any(i.get("requires_user") for i in cur["review"]["issues"])):
            return "replan"
    if stage != "confirmation" or not state.get("plan_ref"):
        return None
    if (not state.get("validation") or state["validation"].get("errors")
            or not state.get("execution", {}).get("execution_plan_id")
            or state["execution"].get("compiled") is False
            or (not (state.get("project_rules") or {}).get("structured") and not
                (state.get("design_flow")=="v3" and state.get("design_plan")))
            or not state["stages"].get("architecture", {}).get("confirmed")):
        return None
    if status == "awaiting_confirmation" and available("confirm"):
        return "confirm"
    if status == "complete" and available("execute"):
        return "execute"


def supervise_run(store, rid, stop):
    """Use normal command and launch handlers, including their review and snapshot guards."""
    import asyncio
    from fastapi import BackgroundTasks
    from . import storage
    from .api import Command
    from .execution_api import ExecuteBody, core_for
    while not stop.wait(3):
        state = storage.read(store, rid)
        if not enabled_for(state) or stop.is_set():
            continue
        # Restore pre-upgrade failures using their original provider timestamp.
        if state["status"] == "failed" and not state.get("provider_wait"):
            wait = recovery.provider_wait(state, state.get("error"))
            if wait and datetime.now().astimezone() < datetime.fromisoformat(wait["expires_at"]):
                state = storage.change(store, rid, "supervisor.quota_wait", wait,
                                       lambda s: s.update(provider_wait=wait), state["sequence"])
        action = workflow_action(state)
        if state.get("status") == "complete":
            thread = getattr(store, "_execution_threads", {}).get(rid)
            if thread and thread.is_alive():
                continue
            core = core_for(store)
            current = core.read(rid)
            if current:
                if current.get("status") == "complete":
                    return
                from . import codex_worker
                if (not supervise_budget(store, rid) and not codex_worker.supervise_quota(store, core, rid, current)
                        and not supervise_rejections(store, rid)):
                    from . import autonomy
                    autonomy.recover(store, core, current)
                continue
        note = "已校验的流程自动推进"
        if not action and state.get("auto_supervise"):
            if state.get("design_flow")=="v3" and state.get("stage") in ("requirements","product","architecture"):
                current=state.get("stages",{}).get(state["stage"],{})
                if current.get("questions") or current.get("draft",{}).get("decision_requests") or any(i.get("requires_user") for i in current.get("review",{}).get("issues",[])):
                    continue  # public critical cards cannot be answered on the user's behalf
            from .autonomy import planning_response
            response = planning_response(store,state)
            if response:
                action,note = response
        if not action:
            continue
        entry = dict(action=action, stage=state["stage"], actor="superagent", time=storage.now())
        if action == "resume" and state.get("provider_wait"):
            entry["quota_key"] = state["provider_wait"]["key"]
            note = "模型额度等待结束，从失败节点复试"
        try:
            state = storage.change(store, rid, "supervisor.workflow", entry,
                lambda s: s.setdefault("supervisor_actions", []).append(entry), state["sequence"])
        except Exception as exc:
            if getattr(exc, "status_code", None) == 409:
                continue
            raise
        try:
            if action in ("replan", "refresh_generated_rules", "reconcile_contract"):
                from .runtime import work
                storage.change(store, rid, "supervisor.architecture_repair", entry,
                               reconcile_contract if action == "reconcile_contract" else
                               refresh_generated_rules if action == "refresh_generated_rules"
                               else prepare_architecture_repair, state["sequence"])
                work(store, rid, store.supervised_adapter)
                continue
            if action == "execute":
                store.supervised_launch(rid, ExecuteBody(submit_review=False, timeout=300,
                    execution_limits=dict(calls=200, task_calls=25, generations=3, debug=6, identical=2)))
                continue
            tasks = BackgroundTasks()
            store.supervised_command(rid, Command(action=action, expected_sequence=state["sequence"],
                                     note="SuperAgent · " + note), tasks)
            asyncio.run(tasks())
        except Exception as exc:
            def deferred(s):
                if entry.get("quota_key") and (s.get("provider_wait") or {}).get("key") == entry["quota_key"]:
                    s.pop("provider_wait")
            storage.change(store, rid, "supervisor.deferred",
                           dict(action=action, reason=str(getattr(exc, "detail", exc))[:800]), deferred)
            if entry.get("quota_key"):
                continue
            return


def enabled_for(state):
    return (os.environ.get("WF_SUPERVISOR_MODE","bounded").lower() == "bounded"
            and state.get("turbo") and state.get("coordinated") and not state.get("pause_requested")
            and state.get("step_remaining") is None and not state.get("baseline_revision"))


def start_supervision(store):
    """Enroll new Turbo runs and restore only runs explicitly enrolled by this service."""
    import logging
    from contextlib import closing
    stop, lock, threads = threading.Event(), threading.Lock(), {}

    def monitor(rid):
        try:
            while not stop.is_set():
                try:
                    supervise_run(store, rid, stop)
                    return
                except Exception:
                    logging.exception("Supervisor deferred %s", rid)
                    if stop.wait(15):
                        return
        finally:
            with lock:
                threads.pop(rid, None)

    def register(rid):
        if (not re.fullmatch(r"RUN-[0-9a-f]{12}",rid) or stop.is_set()
                or os.getenv("WF_SUPERVISOR_MODE","bounded").lower() != "bounded"):
            return
        with lock:
            if rid not in threads:
                worker = threading.Thread(target=monitor,args=(rid,),daemon=True,name="studio-"+rid)
                threads[rid] = worker
                worker.start()

    store.register_supervision = register
    with closing(store.connect()) as db:
        for (rid,) in db.execute("SELECT json_extract(body,'$.id') FROM studio_runs "
                                 "WHERE json_extract(body,'$.auto_supervise')=1 "
                                 "AND json_extract(body,'$.turbo')=1"):
            register(rid)
    register(os.getenv("WF_SUPERVISE_RUN",""))
    return stop


def login_clarification(state):
    """Resolve only a generated login-session circularity, using the explicit design contract."""
    cur = state["stages"].get("architecture", {})
    issues = [i for i in cur.get("review", {}).get("issues", []) if i.get("requires_user")]
    issues = [i for i in issues if not (i.get("category") == "acceptance"
              and re.search(r"FLOW-\d+\.\d+", i["message"]))]
    if not issues or cur.get("unresolved_requests"):
        return ""
    if any("登录" not in question or "INV-AUTH-" not in question for question in cur.get("questions", [])):
        return ""
    for contract in state.get("detailed_design", {}).get("api_contracts", []):
        path = contract.get("path", "")
        if (contract.get("method") == "POST" and path.rstrip("/").endswith(("/login", "/signin"))
                and contract.get("auth_required") is False and "password" in contract.get("request_schema", {})
                and any("401" in str(code) for code in contract.get("error_codes", []))
                and all(path in i["message"] and "登录" in i["message"] for i in issues)):
            return (f"按现有契约 {path} 的 auth_required=false 表示登录前无需既有会话；"
                    "登录请求须校验提交的凭据和作用域，失败返回401且不创建会话。"
                    "受保护业务接口仍须校验会话、租户与权限。请由独立审查重新验证。")
    return ""

def prepare_architecture_repair(state):
    cur = state["stages"]["architecture"]
    feedback = deepcopy(cur["review"])
    clarification = login_clarification(state)
    if clarification:
        feedback["contract_clarification"] = clarification
    cur.update(epoch=cur.get("epoch", 1)+1, seed_discussion=cur["discussion"],
               repair_review=feedback, repair_draft=deepcopy(cur["draft"]))
    state.get("contract_reviews", {}).pop("architecture", None)
    state.update(status="running", error=None)

def contract_updates(state):
    """Refresh only generated conflict codes with an unambiguous API match."""
    from .codegen.policy import _collect_project_context, _synthesize_domain_invariants
    book = state.get("project_rules") or {}
    history = book.get("change_log") or []
    if (not state.get("auto_supervise") or state.get("plan_ref") or state.get("imported_design")
            or book.get("status") != "draft" or book.get("rule_source") != "auto"
            or not history or any(h.get("actor") not in ("system", "superagent") for h in history)
            or not state.get("stages", {}).get("architecture", {}).get("discussion")):
        return {}
    ctx = _collect_project_context(state.get("detailed_design"))
    fresh = {item["invariant_id"]: item for item in _synthesize_domain_invariants(ctx)}
    changes = {}
    for item in book.get("domain_invariants", []):
        key = item.get("invariant_id", "")
        if not key.startswith(("INV-NONNEG-", "INV-UNIQUE-")) or key not in fresh:
            continue
        code = fresh[key]["expected_error_code"]
        if (item.get("entity") == fresh[key]["entity"] and code.startswith("409 ")
                and code != item.get("expected_error_code")):
            changes[key] = code
    return changes


def reconcile_contract(state):
    from .codegen.policy import compute_policy_digest
    from .storage import now
    changes = contract_updates(state)
    if not changes:
        raise ValueError("无可自动更新的派生规则")
    book = state["project_rules"]
    replacements = defaultdict(set)
    for item in book["domain_invariants"]:
        if item.get("invariant_id") in changes:
            replacements[item.get("expected_error_code")].add(changes[item["invariant_id"]])
            item["expected_error_code"] = changes[item["invariant_id"]]
    book["revision"] += 1
    book["change_log"].append(dict(revision=book["revision"], actor="superagent",
                                   reason="同步接口契约 "+json.dumps(changes), time=now()))
    book["digest"] = compute_policy_digest(book)
    prepare_architecture_repair(state)
    current = state["stages"]["architecture"]
    current["repair_review"]["contract_clarification"] = (
        "按接口契约同步派生不变量，复核全部受影响的测试映射和架构："+json.dumps(changes))
    current["repair_review"]["contract_changes"] = changes
    resolved = _resolve_code_questions(current["repair_draft"], replacements)
    if resolved:
        current["repair_review"]["resolved_requests"] = resolved
        state.setdefault("decision_ledger", []).extend(
            dict(stage_id="architecture", key=row["id"], status="resolved", actor="superagent",
                 rule_revision=book["revision"], **row) for row in resolved)


def _resolve_code_questions(draft, replacements):
    """Close only a precise old/new conflict in an automatically generated draft.

    Keep the original artifact and proposal votes intact. The resulting candidate
    must still pass both the architecture review and the current contract matrix.
    """
    resolved = []
    codes = re.compile(r"\b409\s+[A-Z][A-Z_0-9]*\b", re.ASCII)
    for req in list(draft.get("decision_requests", [])):
        question, key = req.get("question", ""), req.get("id", "")
        if (req.get("category") != "constraint" or not re.fullmatch(r"Q\d+", key)
                or draft.get("questions", []).count(question) != 1
                or sum(r.get("id") == key for r in draft["decision_requests"]) != 1
                or not re.search("错误码|错误代码", question)
                or re.search(r"[？?]\s*\S|是否允许|是否支持|是否开放", question)):
            continue
        values = set(codes.findall(question))
        matches = [(old, next(iter(new))) for old, new in replacements.items()
                   if len(new) == 1 and len(values) == 2 and values == {old, *new}]
        if len(matches) != 1:
            continue
        old, new = matches[0]
        ref = re.compile(r"(?<![A-Za-z0-9_])" + key + r"(?![A-Za-z0-9_])")
        decision = f"按接口契约返回 {new}"
        # Edit only clauses naming this request or explicitly contrasting this pair.
        def update(text):
            parts = re.split(r"([。；\n])", text)
            for index, part in enumerate(parts):
                if ref.search(part):
                    parts[index] = re.sub(r"(?:待|等待|需)?\s*" + ref.pattern +
                                          r"\s*(?:人工|用户)?(?:决定|确认|选择|裁决)?", decision, part)
                if set(codes.findall(part)) == {old, new} and "契约" in part:
                    parts[index] = part.replace(old, new)
                    if index+2 < len(parts) and re.fullmatch(
                            r"这是未解决的规范冲突[，,]须由用户选择[^。；]*", parts[index+2]):
                        if re.fullmatch(r"项目[^，；。]{0,20}不变量要求\s*" + re.escape(old)
                                        + r"，而(?:冻结)?接口契约指定\s*" + re.escape(new), part):
                            parts[index] = "项目不变量与接口契约已统一"
                        parts[index+2] = decision
            return "".join(parts)
        for item in draft.get("spec", {}).get("design_items", []):
            item["description"] = update(item["description"])
        draft["questions"].remove(question)
        draft["decision_requests"].remove(req)
        remaining = []
        for note in draft.get("disagreements", []):
            clauses = re.split(r"(?<=[。；\n])", note)
            kept = "".join(part for part in clauses if not (
                "错误码" in part and set(re.findall(r"Q\d+", part)) == {key}
                and not re.search(r"是否|[？?]", part)
                and re.search(ref.pattern + r"\s*(?:人工|用户)?(?:选择|决定|确认|裁决)[。；]?\s*$", part)))
            if kept.strip():
                remaining.append(kept)
        draft["disagreements"] = remaining
        if "summary" in draft:
            parts = draft["summary"].split("。")
            for i, part in enumerate(parts):
                subject = re.match(r"([^，；。]{2,16}错误码)", part)
                if (subject and subject[1].removesuffix("错误码") in question and "冲突" in part
                        and "；" not in part and re.search("待|决定|选择|确认", part)):
                    parts[i] = subject[1] + decision
            draft["summary"] = "。".join(parts)
        resolved.append(dict(id=key, question=question, previous=old, choice=new))
    return resolved


def stale_generated_rules(state):
    book = state.get("project_rules") or {}
    history = book.get("change_log") or []
    return (book.get("status") == "draft" and book.get("rule_source") == "auto"
            and history and all(h.get("actor") in ("system", "superagent") for h in history)
            and not state.get("plan_ref") and not state.get("imported_design")
            and any("响应符合 {}" in a["then"] for r in book["structured"]["rules"]
                    for a in r["acceptance_criteria"])
            and bool(state["stages"]["architecture"].get("discussion")))


def refresh_generated_rules(state):
    from .runtime import turbo_rules
    book = state["project_rules"]
    if not stale_generated_rules(state):
        raise ValueError("只能更新尚未冻结且没有人工修改的自动草稿")
    generated = dict(book, domain_invariants=[r for r in book.get("domain_invariants", [])
                    if not (r.get("invariant_id", "").startswith("INV-AUTH-")
                            and r.get("entity", "").endswith(("/login", "/signin")))])
    updated = turbo_rules(state, generated)
    prior = json.dumps(book["structured"], ensure_ascii=False).replace("，响应符合 {}", "")
    if json.loads(prior) != updated["structured"]:
        raise ValueError("规则变化超出空断言修正范围")
    state["project_rules"] = updated
    prepare_architecture_repair(state)
    review = state["stages"]["architecture"]["repair_review"]
    review["contract_clarification"] = ("按新生成的登录不变量和已确认接口契约复核。登录时校验口令、"
        "固定租户与作用域；不依赖既有会话。空的 assert_json 表示不校验 JSON 字段，"
        "不是返回空对象。架构阶段设计验收方法，测试结果只在执行阶段产生。")

def supervise_rejections(store, rid):
    from .execution_api import core_for, ExecuteBody
    from . import arbitration
    core = core_for(store)
    state = core.read(rid)
    if not state or state.get("status") != "awaiting_approval" or not state.get("options", {}).get("turbo"):
        return False
    history = recovery.history(core, rid)
    selected = []
    for lane, info in state.get("lanes", {}).items():
        if info.get("status") != "awaiting_approval" or arbitration.pending(history, lane):
            continue
        latest = next((e for e in reversed(history) if e["lane"] == lane and e["kind"] == "review"), None)
        route = next((e for e in reversed(history) if e["lane"] == lane and e["kind"] == "route"), None)
        if (not latest or latest.get("outcome") != "rejected" or latest.get("static_risks")
                or not recovery.repairable_review(latest.get("reviews", []), True)
                or not route or route["seq"] < latest["seq"]):
            continue
        if any(e["kind"] == "supervisor_repair" and e.get("actor") == "superagent"
               and e.get("review_revision") == latest["revision"] for e in history):
            continue
        tasks = next((w["task_ids"] for w in state["plan"]["workstreams"] if w["id"] == lane), [])
        if tasks:
            selected.append((lane, tasks[0], latest, route))
    if not selected and state.get("options", {}).get("browser_checks"):
        return supervise_verifier(store, core, rid, state, history)
    for lane, task, review, route in selected:
        core.hitl(rid, task, comment="SuperAgent 根据独立审查缺陷修复并重新运行所有门禁：" +
                  str(route.get("reason", ""))[:3000], actor="superagent")
        recovery.record(core, rid, lane, "supervisor_repair", review["revision"],
                        dict(review_revision=review["revision"], actor="superagent"))
    if selected:
        store.supervised_launch(rid, ExecuteBody(submit_review=False))
    return bool(selected)

def quota_due(error, created, now):
    window = recovery.quota_window(error, created)
    return bool(window and window[0] <= now < window[1])


def resume_quota(store, core, rid, state):
    from datetime import datetime
    from .execution_api import ExecuteBody
    if state.get("interrupted") or not state.get("checkpoint_id"):
        return False
    body = ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"])
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT type,created_at,body FROM execution_events WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                         (rid,)).fetchone()
        if not row or row[0] != "execution.error" or db.execute(
                "SELECT 1 FROM execution_pause WHERE run_id=? AND requested<>0", (rid,)).fetchone():
            return False
        error = state.get("last_error") or ""
        if json.loads(row[2]).get("error", "") != error or not quota_due(error, row[1], datetime.now().astimezone()):
            return False
        if db.execute("SELECT 1 FROM recovery_log WHERE run=? AND kind='quota_resume' AND revision=?",
                      (rid,state["checkpoint_id"])).fetchone():
            return False
        recovery.record(core, rid, "supervisor", "quota_resume", state["checkpoint_id"],
                        dict(actor="superagent"), db=db)
    try:
        store.supervised_launch(rid, body)
    except Exception as exc:
        core.emit(rid, "execution.error", dict(error=f"额度恢复后启动失败，请检查配置后手动继续。{exc}"))
        return False
    return True


def supervise_budget(store, rid):
    from .execution_api import core_for, ExecuteBody
    core = core_for(store)
    state = core.read(rid)
    if not state or not state.get("options", {}).get("turbo"):
        return False
    if state.get("status") == "failed":
        return resume_quota(store, core, rid, state)
    if state.get("status") != "paused":
        return False
    stop = state.get("budget_stop") or {}
    caps = (state.get("execution_limits") or {}).get("caps") or {}
    if stop.get("reason") != "task_calls" or stop.get("limit") != caps.get("task_calls"):
        return False
    if any(e.get("kind") == "supervisor_budget" and e.get("scope") == stop.get("scope")
           for e in recovery.history(core, rid)):
        return False
    tasks = {t["id"]: t for t in state["plan"]["tasks"]}
    task = tasks.get(stop.get("scope")) or {}
    if len(task.get("target_files", [])) < 2:
        return False
    updated = dict(caps, task_calls=min(caps["task_calls"] + 10, 40))
    recovery.record(core, rid, "supervisor", "supervisor_budget", stop["scope"],
                    dict(scope=stop["scope"], previous=caps["task_calls"],
                         limit=updated["task_calls"], actor="superagent"))
    store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=updated))
    return True

def traceback_owner(state, output):
    import re
    frames = re.findall(r"^(app/[\w./-]+\.py):\d+: in ", output.replace("\\", "/"), re.M)
    if not frames:
        return None
    tasks = [t["id"] for t in state["plan"]["tasks"] if frames[-1] in t.get("target_files", [])]
    if len(tasks) != 1:
        return None
    for w in state["plan"]["workstreams"]:
        if tasks[0] in w["task_ids"] and state["lanes"].get(w["id"], {}).get("status") == "merged":
            return w["id"], tasks[0], frames[-1]


def supervise_verifier(store, core, rid, state, history):
    from . import arbitration
    from .execution_api import ExecuteBody
    for lane, info in state["lanes"].items():
        if info["status"] != "awaiting_approval" or arbitration.pending(history, lane):
            continue
        tasks = info.get("tasks") or []
        if tasks and any(e["kind"] == "paired_followup" for e in history):
            worker = core.worker.get_state(core.config(rid, lane)).values
            prior = (worker.get("constraints") or [{}])[-1]
            debug = next((e for e in reversed(history) if e["lane"] == lane and e["kind"] == "debug_agent"
                          and e.get("stage") == "verifier_repair"), {})
            if (prior.get("verifier_repair") and debug.get("status") == "needs_human"
                    and not any(e["kind"] == "context_retry" and e["lane"] == lane for e in history)):
                core.hitl(rid, prior["task_id"], file_path=prior["file_path"], actor="superagent",
                          comment=prior["comment"] + " 已补充失败用例和调用方源码，逐项对照响应校验模型。",
                          checkpoint=state["checkpoint_id"])
                recovery.record(core, rid, lane, "context_retry", state["checkpoint_id"], dict(actor="superagent"))
                store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
                return True
        if tasks and any(e["kind"] == "verifier_repair" and e["lane"] == lane for e in history):
            worker = core.worker.get_state(core.config(rid, lane)).values
            previous = (worker.get("constraints") or [{}])[-1]
            if previous.get("verifier_repair") and baseline_synced(
                    core.workspace(rid).worktree(lane).root, state, worker):
                core.hitl(rid, previous["task_id"], file_path=previous["file_path"],
                          comment=previous["comment"], actor="superagent", checkpoint=state["checkpoint_id"])
                store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
                return True
            review = next((e for e in reversed(history) if e["lane"] == lane and e["kind"] == "review"), {})
            if (review.get("outcome") == "rejected" and not review.get("static_risks")
                    and not any(e["kind"] == "paired_repair" and e["revision"] == review["revision"] for e in history)):
                for item in review["reviews"]:
                    pair = paired_targets(state, lane, item)
                    if not pair or arbitration.pending(history, pair[1][0]):
                        continue
                    note = "SuperAgent verifier traceback\\n" + " 与另一工作包分别修复调用方和服务方，遵守同一返回协议。"
                    note += "按原接口顺序在同一事务内返回主记录和关联的单条记录快照的二元组，第二个元素禁止返回列表，禁止提交后补查。" + str(item)
                    for _, task, path in pair:
                        core.hitl(rid, task, file_path=path, comment=note, actor="superagent",
                                  checkpoint=state["checkpoint_id"])
                    recovery.record(core, rid, lane, "paired_repair", review["revision"], dict(actor="superagent"))
                    store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
                    return True
        if not tasks or not all(t.get("primitive") == "verifier" for t in tasks):
            continue
        test = tasks[0].get("test_summary") or {}
        if not (test.get("timed_out") or test.get("failed")) or test.get("policy_violations"):
            continue
        rev = state["checkpoint_id"]
        box = core.workspace(rid).worktree(lane)
        from . import qa_harness
        name = qa_harness.requested(state)
        if ("httpx.ConnectError" in (test.get("stdout") or "")
                and any("LIVE_HTTP_BASE_URL" in p.read_text(encoding="utf8") for p in
                        (box.root / "tests").glob("test_*.py") if not p.is_symlink())
                and not any(e["kind"] == "live_http_recheck" and e["revision"] == state["main_commit"]
                            for e in history)):
            core.hitl(rid, tasks[0]["id"], actor="superagent", recheck=True, checkpoint=rev)
            recovery.record(core, rid, lane, "live_http_recheck", state["main_commit"], dict(actor="superagent"))
            store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
            return True
        if name and not any(e["kind"] == "harness_revision" and e["revision"] == name for e in history):
            core.hitl(rid, tasks[0]["id"], actor="superagent", recheck=True, checkpoint=rev)
            recovery.record(core, rid, lane, "harness_revision", name, dict(actor="superagent"))
            store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
            return True
        head = box.git("rev-parse", "main")
        from .sandbox import is_workspace_dirty
        if (box.git("rev-parse", "HEAD") != head and not is_workspace_dirty(box)
                and box.git("merge-base", "HEAD", "main") == box.git("rev-parse", "HEAD")
                and not any(e["kind"] == "verifier_refresh" and e["lane"] == lane
                            and e["revision"] == head for e in history)):
            box.git("merge", "--ff-only", "main")
            core.hitl(rid, tasks[0]["id"], actor="superagent", recheck=True, checkpoint=rev)
            recovery.record(core, rid, lane, "verifier_refresh", head, dict(actor="superagent"))
            store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
            return True
        follow = paired_followup(history, test.get("stdout", ""))
        if (follow and state["lanes"].get(follow["lane"], {}).get("status") == "merged"
                and not arbitration.pending(history, follow["lane"])):
            note = ("SuperAgent verifier traceback\n" + test["stdout"][:900]
                    + " 核对调用方对返回值的校验与服务端类型注解，尤其是单个对象与列表。"
                    "按调用方的真实响应结构修复服务层同类方法，保留事务原子性。")
            core.hitl(rid, follow["task"], file_path=follow["file"], comment=note, actor="superagent", checkpoint=rev)
            core.hitl(rid, tasks[0]["id"], actor="superagent", recheck=True, checkpoint=rev)
            recovery.record(core, rid, lane, "paired_followup", follow["revision"], dict(actor="superagent"))
            store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
            return True
        if any(e["kind"] == "verifier_probe" and e["revision"] == rev for e in history):
            continue
        recovery.record(core, rid, lane, "verifier_probe", rev, dict(actor="superagent"))
        box = core.workspace(rid).worktree(lane)
        probe = box.run("python -m pytest -q --tb=short -x", state["options"]["timeout"])
        output = probe.get("stdout", "")
        owner = traceback_owner(state, output)
        if not owner or probe.get("timed_out") or not probe.get("exit_code"):
            continue
        target, task, path = owner
        if arbitration.pending(history, target):
            continue
        key = recovery.digest([path, output.split("E   ")[-1].splitlines()[:1]])
        if any(e["kind"] == "verifier_repair" and e["revision"] == key for e in history):
            continue
        core.hitl(rid, task, file_path=path, actor="superagent", checkpoint=rev,
                  comment="SuperAgent verifier traceback\n" + output[-1800:])
        core.hitl(rid, tasks[0]["id"], actor="superagent", recheck=True, checkpoint=rev)
        recovery.record(core, rid, target, "verifier_repair", key, dict(actor="superagent", source=lane))
        store.supervised_launch(rid, ExecuteBody(submit_review=False, execution_limits=state["execution_limits"]["caps"]))
        return True
    return False


def baseline_synced(root, state, worker):
    from .acceptance import inspect_files
    options = state["options"]
    return (bool(options.get("baseline", {}).get("files"))
            and worker["options"].get("baseline") != options["baseline"]
            and not inspect_files(root, state["design"], options, final=False))


def paired_targets(state, lane, review):
    import re
    if review.get("passed") or review.get("owner") != "DEV":
        return None
    paths = {path: (w["id"], t["id"], path)
             for w in state["plan"]["workstreams"] for t in state["plan"]["tasks"]
             if t["id"] in w["task_ids"] for path in t.get("target_files", [])
             if path.startswith("app/") and path.endswith(".py")}
    caller = paths.get(review.get("file"))
    if not caller or caller[0] != lane:
        return None
    modules = set(re.findall(r"\b([a-zA-Z_]\w*)\.\w+", review.get("reason", "")))
    others = [v for p,v in paths.items() if p[4:-3] in modules and v[0] != lane
              and state["lanes"].get(v[0], {}).get("status") == "merged"]
    if len(others) == 1 and "事务" in review.get("suggestion", "") and "返回" in review["suggestion"]:
        return [caller, others[0]]


def paired_followup(history, stdout):
    import re
    if not re.search(r"assert 4\d\d == 2\d\d", stdout):
        return None
    pair = next((e for e in reversed(history) if e["kind"] == "paired_repair"), None)
    if not pair:
        return None
    target = next((e for e in reversed(history) if e["kind"] == "takeover"
                   and e["seq"] == pair["seq"] - 1 and e.get("actor") == "superagent"
                   and e.get("file") and e["lane"] != pair["lane"]), None)
    if target and not any(e["kind"] == "paired_followup" and e["revision"] == target["revision"] for e in history):
        return target
