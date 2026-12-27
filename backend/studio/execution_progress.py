"""Small transactionally maintained projection; includes direct SQL event writers."""


def install(db):
    db.execute("CREATE INDEX IF NOT EXISTS run_seq ON execution_events(run_id,seq)")
    db.execute("CREATE INDEX IF NOT EXISTS run_type_seq ON execution_events(run_id,type,seq)")
    db.execute("""CREATE TABLE IF NOT EXISTS execution_summary(
        run_id TEXT PRIMARY KEY,last_seq INTEGER,last_progress TEXT,status TEXT,reason TEXT,tokens INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS execution_lane_summary(
        run_id TEXT,lane TEXT,status TEXT,PRIMARY KEY(run_id,lane))""")
    # Project the same SQL for historical events and live inserts.
    db.execute("""CREATE TRIGGER IF NOT EXISTS project_progress AFTER INSERT ON execution_events BEGIN
        INSERT INTO execution_summary VALUES(NEW.run_id,NEW.seq,NEW.created_at,'running','',0)
        ON CONFLICT(run_id) DO UPDATE SET last_seq=NEW.seq,
            last_progress=coalesce(nullif(NEW.created_at,''),last_progress);
        UPDATE execution_summary SET
          tokens=tokens+CASE WHEN NEW.type='model.usage' THEN coalesce(NEW.body->>'$.usage.total_tokens',0) ELSE 0 END,
          status=CASE
            WHEN NEW.type='node.status' AND NEW.body->>'$.node'='execution' THEN 'running'
            WHEN NEW.type='execution.error' OR (NEW.type='node.status' AND NEW.body->>'$.status'='failed') THEN 'failed'
            WHEN NEW.type='budget.stop' THEN 'paused'
            WHEN NEW.type='hitl.paused' THEN 'awaiting_approval'
            WHEN NEW.type='execution.settled' THEN NEW.body->>'$.status'
            ELSE status END,
          reason=CASE
            WHEN NEW.type='node.status' AND NEW.body->>'$.node'='execution' THEN ''
            WHEN NEW.type IN ('budget.stop','hitl.paused','supervision.incident','execution.error')
            THEN substr(coalesce(NEW.body->>'$.reason',NEW.body->>'$.error',''),1,240)
            ELSE reason END
          WHERE run_id=NEW.run_id;
        INSERT INTO execution_lane_summary
          SELECT NEW.run_id,coalesce(NEW.body->>'$.workstream_id',NEW.body->>'$.lane'),
                 CASE WHEN NEW.type='l2.task' THEN 'running' ELSE NEW.body->>'$.status' END
          WHERE NEW.type IN ('node.status','l2.task','lane.merged')
            AND coalesce(NEW.body->>'$.workstream_id',NEW.body->>'$.lane') IS NOT NULL
          ON CONFLICT(run_id,lane) DO UPDATE SET status=excluded.status;
    END""")
    if db.execute("SELECT 1 FROM execution_events LIMIT 1").fetchone() and not db.execute(
            "SELECT 1 FROM execution_summary LIMIT 1").fetchone():
        rebuild(db)


def rebuild(db):
    sql = db.execute("SELECT sql FROM sqlite_master WHERE name='project_progress'").fetchone()[0]
    db.execute("DELETE FROM execution_summary")
    db.execute("DELETE FROM execution_lane_summary")
    db.execute("CREATE TEMP TABLE replay_events AS SELECT * FROM execution_events WHERE 0")
    db.execute("CREATE TEMP TRIGGER replay_progress AFTER INSERT ON replay_events BEGIN" + sql.split("BEGIN",1)[1])
    # Replay in bounded chunks, including runs with very large historical diffs.
    cursor = 0
    while True:
        end = db.execute("SELECT max(seq) FROM (SELECT seq FROM execution_events WHERE seq>? ORDER BY seq LIMIT 100)", (cursor,)).fetchone()[0]
        if end is None:
            break
        db.execute("INSERT INTO replay_events SELECT * FROM execution_events WHERE seq>? AND seq<=? ORDER BY seq",(cursor,end))
        db.execute("DELETE FROM replay_events")
        cursor = end
    db.execute("DROP TABLE replay_events")


def summary(engine, rid):
    with engine.db() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT last_seq,last_progress,status,reason,tokens FROM execution_summary WHERE run_id=?", (rid,)).fetchone()
        if not row:
            return None
        lanes = db.execute("SELECT lane,status FROM execution_lane_summary WHERE run_id=? ORDER BY lane LIMIT 256",(rid,))
        states = {k:dict(id=k,status=v) for k,v in lanes}
        used = dict(db.execute("SELECT kind,sum(used) FROM execution_counts WHERE run=? GROUP BY kind",(rid,)))
        return dict(last_seq=row[0],last_progress=row[1],status=row[2],reason=row[3],
                    model_usage=dict(reported_total_tokens=row[4]),lanes=states,used=used,
                    active_lanes=[k for k,v in states.items() if v["status"]=="running"])


def compact(data):
    if not isinstance(data,dict):
        return {}
    out = {k:v[:240] if isinstance(v,str) else v for k,v in data.items()
           if k in ("lane","task","node","status","workstream_id","step","reason","metric","action",
                    "target","retry_count","id","passed") and isinstance(v,(str,int,float))}
    if isinstance(data.get("files"),list):
        out["files"] = [str(v)[:160] for v in data["files"][:10]]
    if isinstance(data.get("usage"),dict):
        out["usage"] = dict(total_tokens=data["usage"].get("total_tokens"))
    return out
