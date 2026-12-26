"""Durable claims for the WP2 pilot. Unknown outcomes require human review."""

import json
import time


def claim(core, run, lane, key, seconds, rounds):
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS worker_jobs(
            run TEXT,lane TEXT,id TEXT PRIMARY KEY,deadline REAL,remaining INTEGER,result TEXT)""")
        row = db.execute("SELECT result FROM worker_jobs WHERE id=?", (key,)).fetchone()
        if row:
            if not row[0]:
                raise ValueError("previous attempt unresolved")
            return json.loads(row[0])
        previous = db.execute(
            "SELECT deadline,remaining,result FROM worker_jobs WHERE run=? AND lane=? ORDER BY rowid DESC LIMIT 1",
            (run, lane),
        ).fetchone()
        if previous and (not previous[2] or json.loads(previous[2]).get("error")):
            raise ValueError("unresolved candidate")
        deadline, remaining = (
            previous[:2] if previous else (time.time() + seconds, rounds)
        )
        db.execute(
            "INSERT INTO worker_jobs VALUES(?,?,?,?,?,NULL)",
            (run, lane, key, deadline, remaining),
        )


def reserve(core, key):
    with core.db() as db:
        cur = db.execute(
            "UPDATE worker_jobs SET remaining=remaining-1 WHERE id=? AND result IS NULL AND remaining>0 AND deadline>?",
            (key, time.time()),
        )
        if not cur.rowcount:
            raise ValueError("budget")
        return db.execute(
            "SELECT deadline FROM worker_jobs WHERE id=?", (key,)
        ).fetchone()[0]


def finish(core, key, result):
    with core.db() as db:
        db.execute(
            "UPDATE worker_jobs SET result=? WHERE id=?", (json.dumps(result), key)
        )


def has_job(core, run, lane):
    with core.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_jobs'"
        ).fetchone():
            return False
        return bool(
            db.execute(
                "SELECT 1 FROM worker_jobs WHERE run=? AND lane=?", (run, lane)
            ).fetchone()
        )


def restart(core, key):
    """One restart across the entire lane, even after graph recovery."""
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS worker_restarts(run TEXT,lane TEXT,PRIMARY KEY(run,lane))"
        )
        cur = db.execute(
            "INSERT OR IGNORE INTO worker_restarts SELECT run,lane FROM worker_jobs WHERE id=? AND result IS NULL",
            (key,),
        )
        if not cur.rowcount:
            raise ValueError("restart exhausted")
