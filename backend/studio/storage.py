"""Atomic run state and ordered, replayable events in the existing SQLite database."""
import base64
import copy
import json
import lzma
import zlib
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException
from ..workflow import transaction
from .requirements_handoff import populate_legacy


def _encode_snapshot(state_json: str) -> str:
    """Compress full JSON snapshots transparently to curb studio_events DB growth."""
    raw = str(state_json or "")
    if raw.startswith("zjson:") or len(raw) < 1024:
        return raw
    compressed = zlib.compress(raw.encode("utf-8"), level=6)
    return "zjson:" + base64.b64encode(compressed).decode("ascii")


def _decode_snapshot(raw: str) -> str:
    text = str(raw or "")
    if not text.startswith("zjson:"):
        return text
    payload = base64.b64decode(text[6:].encode("ascii"))
    return zlib.decompress(payload).decode("utf-8")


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
        if (run.get("design_flow")!="v3" and run.get("coordinated") and run["stage"] == "architecture" and run["status"] == "ready"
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


SAMPLE_VERSION = "wechat-sample-v2"
SAMPLE_ARCHIVES = {"wechat-sample-v1": "workspace-v1.jsonl.xz", SAMPLE_VERSION: "workspace.jsonl.xz"}


def sample_rows(version=SAMPLE_VERSION):
    path = Path(__file__).resolve().parents[2] / "examples/wechat-roundtable" / SAMPLE_ARCHIVES[version]
    with lzma.open(path, "rt", encoding="utf8") as archive:
        for line in archive:
            yield json.loads(line)


def load_wechat_sample(store):
    rid = "RUN-" + uuid4().hex[:12]
    history = []
    for event, state in sample_rows():
        event["run_id"] = rid
        history.append((rid, event["sequence"], json.dumps(event, ensure_ascii=False), SAMPLE_VERSION))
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
        history.append((rid, event["sequence"], json.dumps(event, ensure_ascii=False), _encode_snapshot(state_json)))

    with transaction(store) as db:
        db.execute("INSERT INTO plans VALUES (?,?)", (pid, rev))
        db.execute("INSERT INTO revisions VALUES (?,?,?)", (pid, rev, json.dumps(plan_doc, ensure_ascii=False)))
        db.executemany("INSERT INTO artifacts VALUES (?,?,?,?)", artifact_rows)
        db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (rid, ts, state_json))
        db.executemany("INSERT INTO studio_events VALUES (?,?,?,?)", history)
    return {"id": rid}


def load_erp_desktop_sample(store):
    target_rid = "RUN-53a5a94821a8"
    with closing(store.connect()) as db:
        existing = db.execute("SELECT id FROM studio_runs WHERE id=?", (target_rid,)).fetchone()
    if existing:
        return read(store, target_rid)

    path = Path(__file__).resolve().parents[2] / "examples/erp-desktop-full/run_snapshot.json"
    if not path.is_file():
        raise HTTPException(404, "未找到跨境 ERP 样例快照文件")
    bundle = json.loads(path.read_text(encoding="utf-8"))
    state = copy.deepcopy(bundle["state"])
    rid = state.get("id") or target_rid
    ts = state.get("updated_at") or now()
    state_json = json.dumps(state, ensure_ascii=False)
    history = []
    for event in copy.deepcopy(bundle.get("events") or []):
        history.append((rid, event["sequence"], json.dumps(event, ensure_ascii=False), _encode_snapshot(state_json)))

    plan_ref = state.get("plan_ref") or {}
    pid = plan_ref.get("plan_id")
    rev = int(plan_ref.get("revision", 1)) if pid else 1
    exec_state = (bundle.get("execution") or {}).get("state") or {}
    plan_doc = exec_state.get("plan")
    exec_info = state.get("execution") or {}

    with transaction(store) as db:
        if pid and plan_doc:
            db.execute("INSERT OR IGNORE INTO plans VALUES (?,?)", (pid, rev))
            db.execute("INSERT OR IGNORE INTO revisions VALUES (?,?,?)", (pid, rev, json.dumps(plan_doc, ensure_ascii=False)))
            if exec_info:
                db.execute("INSERT OR IGNORE INTO artifacts VALUES (?,?,?,?)", (pid, rev, "execution", json.dumps(exec_info, ensure_ascii=False)))
                db.execute("INSERT OR IGNORE INTO artifacts VALUES (?,?,?,?)", (pid, rev, "confirmation", json.dumps({"execution_plan_id": exec_info.get("execution_plan_id", "")}, ensure_ascii=False)))
        db.execute("INSERT OR REPLACE INTO studio_runs VALUES (?,?,?)", (rid, ts, state_json))
        db.executemany("INSERT OR REPLACE INTO studio_events VALUES (?,?,?,?)", history)
    return read(store, rid)


def read(store, rid, sequence=None):
    with closing(store.connect()) as db:
        if sequence is not None:
            row = db.execute("SELECT snapshot FROM studio_events WHERE run_id=? AND sequence=?", (rid, sequence)).fetchone()
        else:
            row = db.execute("SELECT body FROM studio_runs WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "运行或历史事件不存在")
    if row[0] in SAMPLE_ARCHIVES:
        for event, snapshot in sample_rows(row[0]):
            if event["sequence"] == sequence:
                snapshot["id"] = rid
                return populate_legacy(snapshot)
    decoded = _decode_snapshot(row[0]) if sequence is not None else row[0]
    return populate_legacy(json.loads(decoded))


def list_runs(store, limit=50):
    with closing(store.connect()) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT body FROM studio_runs ORDER BY updated_at DESC LIMIT ?", (limit,))]


def create(store, source, input_mode, spec, roundtable=False, coordinated=False, input_attachments=None, project_template=None, design_flow="legacy"):
    rid = "RUN-" + uuid4().hex[:12]
    state = dict(id=rid, source=source, input_mode=input_mode, status="ready", stage="requirements", sequence=0,
                 created_at=now(), updated_at=now(), spec=spec, stages={}, executions=[], artifacts=[],
                 feedback=[], answers=[], plan_ref=None, error=None, pause_requested=False)
    if design_flow=="v3":
        state["design_flow"]="v3"
    if roundtable:
        state.update(stage="input", roundtable=True, roundtable_messages=[], review_history=[])
    if input_attachments:
        state["input_attachments"] = input_attachments
    if project_template:
        state["project_template"] = project_template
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
        db.execute("INSERT INTO studio_events VALUES (?,?,?,?)", (rid, state["sequence"], json.dumps(event, ensure_ascii=False), _encode_snapshot(body)))
    return copy.deepcopy(state)


def compact_studio_events(store) -> dict:
    """Offline/maintenance helper to transparently compress legacy plain-text snapshots."""
    converted = 0
    saved_bytes = 0
    with transaction(store) as db:
        rows = db.execute("SELECT run_id, sequence, snapshot FROM studio_events").fetchall()
        for run_id, seq, snap in rows:
            if not isinstance(snap, str) or snap in SAMPLE_ARCHIVES or snap.startswith("zjson:"):
                continue
            encoded = _encode_snapshot(snap)
            if encoded.startswith("zjson:") and len(encoded) < len(snap):
                db.execute(
                    "UPDATE studio_events SET snapshot=? WHERE run_id=? AND sequence=?",
                    (encoded, run_id, seq),
                )
                converted += 1
                saved_bytes += len(snap) - len(encoded)
    return {"converted": converted, "saved_bytes": saved_bytes}


def events(store, rid, after=0):
    read(store, rid)
    with closing(store.connect()) as db:
        return [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM studio_events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 1000", (rid, after))]
