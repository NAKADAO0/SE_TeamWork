"""Versioned incident routing. Never grants approval or changes an acceptance result."""
import json
from contextlib import contextmanager
from . import recovery, acceptance


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS execution_incidents(
        run TEXT, fingerprint TEXT, decision TEXT, PRIMARY KEY(run,fingerprint))""")


@contextmanager
def lease(directory, rid):
    # Kernel releases the lock on process exit. Never steal a live worker's lease.
    with (directory / ("run-" + acceptance.fingerprint(rid) + ".lock")).open("a+b") as f:
        f.seek(0)
        try:
            import os
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("该项目已在执行") from exc
        yield


def check_pause(core,rid):
    from .long_runs import Exhausted
    with core.db() as db:
        row = db.execute("SELECT requested FROM execution_pause WHERE run_id=?",(rid,)).fetchone()
    if row and row[0]:
        raise Exhausted(dict(reason="force_stop" if row[0]==2 else "pause_requested"))


def route(core, state, source, failure="", budget=None):
    rid = state["run_id"]
    lanes = state.get("lanes") or {}
    blocked = sorted(k for k,v in lanes.items() if v.get("status")=="awaiting_approval")
    evidence = [(k, (t.get("test_summary") or {}).get("stderr","") or "")
                for k in blocked for t in lanes[k].get("tasks",[]) if t.get("test_summary")]
    evidence = [(k,str(msg)[:1200]) for k,msg in evidence]
    reason = (budget or {}).get("reason")
    if reason in ("force_stop","pause_requested"):
        return {}
    category = recovery.classify(str(failure) + str(evidence))[0]
    if reason:
        category = "transport" if reason=="transport" else "budget"
    status, action = {
        "quota": ("waiting_provider","wait_provider"),
        "billing": ("needs_authority","check_billing"),
        "transport": ("waiting_provider","probe_provider"),
        "transient": ("waiting_provider","probe_provider"),
        "high_risk": ("needs_authority","review_risk"),
        "budget": ("quarantined","check_budget"),
        "output_limit": ("quarantined","split_generation"),
        "contract": ("quarantined","check_contract"),
    }.get(category, ("quarantined","require_new_evidence"))
    opts = state.get("options") or {}
    parent = state.get("main_commit") or (state.get("blackboard") or {}).get("base_commit")
    baseline = [opts.get("acceptance_digest"),opts.get("project_policy_digest")]
    key = acceptance.fingerprint([parent,baseline,blocked,evidence,source,str(failure),budget])
    result = dict(id=key,source=source,status=status,action=action,category=category,
                  lanes=blocked,parent=parent,baseline=baseline,reason=reason or category,
                  evidence_hash=acceptance.fingerprint(evidence),budget=budget)
    raw = json.dumps(result,ensure_ascii=False)
    with core.db() as db:
        if db.execute("INSERT OR IGNORE INTO execution_incidents VALUES(?,?,?)",(rid,key,raw)).rowcount:
            db.execute("""INSERT INTO execution_events(run_id,type,body,created_at)
                          VALUES(?,'supervision.incident',?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",(rid,raw))
    return result
