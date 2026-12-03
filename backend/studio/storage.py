"""Atomic run state and ordered, replayable events in the existing SQLite database."""
import copy
import json
import lzma
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException
from ..workflow import transaction


def now():
    return datetime.now(timezone.utc).isoformat()


def initialize(store):
    with closing(store.connect()) as db, db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS studio_runs(id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS studio_events(run_id TEXT NOT NULL REFERENCES studio_runs(id), sequence INTEGER NOT NULL,
            body TEXT NOT NULL, snapshot TEXT NOT NULL, PRIMARY KEY(run_id,sequence));
        ''')
    # A single-process runtime never silently resumes an interrupted external call.
    for run in list_runs(store, limit=-1):
        if (run.get("coordinated") and run["stage"] == "architecture" and run["status"] == "ready"
                and run["stages"].get("product", {}).get("confirmed") and not run.get("detailed_design")
                and not any(e["stage_id"] == "architecture" for e in run["executions"])):
            change(store, run["id"], "detailed_design.scheduled", mutate=lambda s: s.update(stage="detailed_design"))
        if run["status"] in ("running", "pausing", "confirming"):
            def interrupt(state):
                state.update(status="paused", error="服务重启，请继续运行", pause_requested=False)
                for execution in state["executions"]:
                    if execution["status"] == "running":
                        execution.update(status="interrupted", ended_at=now())
            change(store, run["id"], "run.interrupted", {"reason": "服务重启，运行已暂停；可继续，历史结果保留。"},
                   interrupt)


def sample_rows():
    path = Path(__file__).resolve().parents[2] / "examples/wechat-roundtable/workspace.jsonl.xz"
    with lzma.open(path, "rt", encoding="utf8") as archive:
        for line in archive:
            yield json.loads(line)


def load_wechat_sample(store):
    rid = "RUN-" + uuid4().hex[:12]
    history = []
    for event, state in sample_rows():
        event["run_id"] = rid
        history.append((rid, event["sequence"], json.dumps(event, ensure_ascii=False), "wechat-sample-v1"))
    state.update(id=rid, updated_at=now())
    with transaction(store) as db:
        db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (rid, state["updated_at"], json.dumps(state, ensure_ascii=False)))
        db.executemany("INSERT INTO studio_events VALUES (?,?,?,?)", history)
    return {"id": rid}


def load_xiaohongshu_sample(store):
    path = Path(__file__).resolve().parents[2] / "examples/xiaohongshu-mvp/workspace.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    rid = "RUN-" + uuid4().hex[:12]
    pid = "PLAN-" + uuid4().hex[:10].upper()
    ts = now()

    state = copy.deepcopy(bundle["state"])
    plan_bundle = copy.deepcopy(bundle["plan"])
    rev = int(plan_bundle.get("revision", 1))
    state.update(id=rid, created_at=ts, updated_at=ts, plan_ref={"plan_id": pid, "revision": rev})
    if isinstance(state.get("execution"), dict) and "plan_id" in state["execution"]:
        state["execution"]["plan_id"] = pid
    for item in state.get("executions") or []:
        if item.get("node_id") == "plan" and isinstance(item.get("output"), dict):
            item["output"]["plan_id"] = pid

    plan_doc = plan_bundle["document"]
    plan_doc["plan_id"] = pid
    artifact_rows = []
    for kind, art_body in (plan_bundle.get("artifacts") or {}).items():
        if isinstance(art_body, dict) and "plan_id" in art_body:
            art_body["plan_id"] = pid
        artifact_rows.append((pid, rev, kind, json.dumps(art_body, ensure_ascii=False)))

    state_json = json.dumps(state, ensure_ascii=False)
    history = []
    for event in copy.deepcopy(bundle["events"]):
        event["run_id"] = rid
        if isinstance(event.get("plan_ref"), dict):
            event["plan_ref"] = {"plan_id": pid, "revision": rev}
        history.append((rid, event["sequence"], json.dumps(event, ensure_ascii=False), state_json))

    with transaction(store) as db:
        db.execute("INSERT INTO plans VALUES (?,?)", (pid, rev))
        db.execute("INSERT INTO revisions VALUES (?,?,?)", (pid, rev, json.dumps(plan_doc, ensure_ascii=False)))
        db.executemany("INSERT INTO artifacts VALUES (?,?,?,?)", artifact_rows)
        db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (rid, ts, state_json))
        db.executemany("INSERT INTO studio_events VALUES (?,?,?,?)", history)
    return {"id": rid}


def read(store, rid, sequence=None):
    with closing(store.connect()) as db:
        if sequence is not None:
            row = db.execute("SELECT snapshot FROM studio_events WHERE run_id=? AND sequence=?", (rid, sequence)).fetchone()
        else:
            row = db.execute("SELECT body FROM studio_runs WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "运行或历史事件不存在")
    if row[0] == "wechat-sample-v1":
        for event, snapshot in sample_rows():
            if event["sequence"] == sequence:
                snapshot["id"] = rid
                return snapshot
    return json.loads(row[0])


def list_runs(store, limit=50):
    with closing(store.connect()) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT body FROM studio_runs ORDER BY updated_at DESC LIMIT ?", (limit,))]


def create(store, source, input_mode, spec, roundtable=False, coordinated=False):
    rid = "RUN-" + uuid4().hex[:12]
    state = dict(id=rid, source=source, input_mode=input_mode, status="ready", stage="requirements", sequence=0,
                 created_at=now(), updated_at=now(), spec=spec, stages={}, executions=[], artifacts=[],
                 feedback=[], answers=[], plan_ref=None, error=None, pause_requested=False)
    if roundtable:
        state.update(stage="input", roundtable=True, roundtable_messages=[], review_history=[])
    if coordinated:
        state.update(coordinated=True, status="running")
    with transaction(store) as db:
        db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (rid, state["updated_at"], json.dumps(state, ensure_ascii=False)))
    return change(store, rid, "run.created", {"input_mode": input_mode})


def change(store, rid, event_type, payload=None, mutate=None, expected=None):
    with transaction(store) as db:
        row = db.execute("SELECT body FROM studio_runs WHERE id=?", (rid,)).fetchone()
        if not row:
            raise HTTPException(404, "运行不存在")
        state = json.loads(row[0])
        if expected is not None and state["sequence"] != expected:
            raise HTTPException(409, "运行已更新，请刷新后操作")
        if mutate and mutate(state) is False:
            # Idempotent retry of an already accepted human message.
            return state
        state["sequence"] += 1
        state["updated_at"] = now()
        event = dict(event_id=uuid4().hex, run_id=rid, sequence=state["sequence"], type=event_type,
                     stage_id=state["stage"], timestamp=state["updated_at"])
        event.update(payload or {})
        body = json.dumps(state, ensure_ascii=False)
        db.execute("UPDATE studio_runs SET updated_at=?,body=? WHERE id=?", (state["updated_at"], body, rid))
        db.execute("INSERT INTO studio_events VALUES (?,?,?,?)", (rid, state["sequence"], json.dumps(event, ensure_ascii=False), body))
    return copy.deepcopy(state)


def events(store, rid, after=0):
    read(store, rid)
    with closing(store.connect()) as db:
        return [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM studio_events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 1000", (rid, after))]
