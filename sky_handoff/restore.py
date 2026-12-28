"""Restore a single paused Studio checkpoint into a new local database."""
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.store import PlanStore
from backend.studio import chat_ledger, storage

HERE = Path(__file__).resolve().parent
TARGET = HERE.parent / ".local/plans.sqlite3"


def main():
    if TARGET.exists() or os.getenv("PLAN_DB"):
        raise SystemExit("请使用全新克隆且取消 PLAN_DB，禁止覆盖已有运行")
    sums = dict(reversed(line.split()) for line in (HERE / "SHA256SUMS").read_text().splitlines())

    def load(name):
        data = (HERE / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != sums["sky_handoff/" + name]:
            raise SystemExit("校验失败 " + name)
        return json.loads(data)

    bundle = load("checkpoint.json")
    state, event = bundle["state"], bundle["event"]
    rid, seq = state["id"], state["sequence"]
    if (state["status"] != "needs_resolution" or state["plan_ref"]
            or (rid, seq) != (event["run_id"], event["sequence"])
            or state["project_rules"]["structured"] != load("rules.json")
            or any(row[1] != rid or row[6] == "reserved" for row in bundle["chat_model_calls"])):
        raise SystemExit("检查点不一致或存在未结束调用")
    TARGET.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=TARGET.parent) as tmp:
        store = PlanStore(Path(tmp) / "restore.sqlite3")
        store.initialize()
        storage.initialize(store)
        with closing(store.connect()) as db, db:
            chat_ledger.initialize(db)
            db.execute("""CREATE TABLE studio_overrun_approvals(call_id TEXT PRIMARY KEY,
                run_id TEXT, sequence INTEGER, reservation TEXT, actual TEXT, ceiling INTEGER,
                reason TEXT, approved_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TABLE studio_approval_holds(approval_id TEXT, unknown_id TEXT,
                reservation TEXT, PRIMARY KEY(approval_id,unknown_id))""")
            body = json.dumps(state, ensure_ascii=False)
            db.execute("INSERT INTO studio_runs VALUES(?,?,?)", (rid, state["updated_at"], body))
            db.execute("INSERT INTO studio_events VALUES(?,?,?,?)",
                       (rid, seq, json.dumps(event), storage._encode_snapshot(body)))
            for table, width in (("chat_model_config", 3), ("chat_model_calls", 10),
                                 ("studio_overrun_approvals", 8), ("studio_approval_holds", 3)):
                fields = ",".join(["?"] * width)
                db.executemany(f"INSERT INTO {table} VALUES({fields})", bundle[table])
        if storage.read(store, rid) != storage.read(store, rid, seq) or not chat_ledger.load(store, rid):
            raise SystemExit("回读检查失败")
        os.link(store.path, TARGET)
    print(rid, seq, state["stage"], state["status"], TARGET)


if __name__ == "__main__":
    main()
