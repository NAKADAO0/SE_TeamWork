"""Durable claims for the WP2 pilot. Unknown outcomes require human review."""

import json
import time
import uuid
from datetime import datetime


def claim(core, run, lane, key, seconds, rounds, *, retry_token=None, evidence=None):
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
            "SELECT deadline,remaining,result,id FROM worker_jobs WHERE run=? AND lane=? ORDER BY rowid DESC LIMIT 1",
            (run, lane),
        ).fetchone()
        if previous and (not previous[2] or json.loads(previous[2]).get("error")):
            if not previous[2] or not retry_token or previous[0] <= time.time() or previous[1] <= 0:
                raise ValueError("unresolved candidate")
            _install_retry(db)
            stored = db.execute("SELECT token,evidence,consumed FROM codex_worker_retry WHERE prior=?",
                                (previous[3],)).fetchone()
            if not stored or stored[0] != retry_token or stored[2] or json.loads(stored[1]) != evidence:
                raise ValueError("unresolved candidate")
            db.execute("UPDATE codex_worker_retry SET consumed=1 WHERE prior=?", (previous[3],))
        elif retry_token:
            raise ValueError("stale retry authorization")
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


def _install_retry(db):
    db.execute("""CREATE TABLE IF NOT EXISTS codex_worker_retry(
        prior TEXT PRIMARY KEY,token TEXT NOT NULL,evidence TEXT NOT NULL,consumed INTEGER NOT NULL)""")


def remaining(core, key):
    with core.db() as db:
        row = db.execute("SELECT deadline,remaining FROM worker_jobs WHERE id=?", (key,)).fetchone()
    return row if row else (0, 0)


def authorize_codex_retry(core, run, lane, prior, evidence):
    """One extra authorized attempt against an unchanged terminal candidate.

    Unknown in-flight outcomes and expired rounds/deadlines are never reset.
    The subsequent claim consumes this token atomically and retains the budget.
    """
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT deadline,remaining,result,id FROM worker_jobs WHERE run=? AND lane=? "
                         "ORDER BY rowid DESC LIMIT 1", (run, lane)).fetchone()
        if not row or row[3] != prior or not row[2] or row[0] <= time.time() or row[1] <= 0:
            raise ValueError("retry unavailable: unknown outcome or exhausted budget")
        result = json.loads(row[2])
        info = result.get("worker_result") or {}
        if (not result.get("error") or info.get("requested_backend") != "codex_workspace"
                or info.get("status") != "blocked" or not info.get("no_import")
                or (info.get("cli_invoked") and not info.get("process_reaped"))
                or info.get("recovery_action") not in ("retry_same_version", "wait_quota")
                or any(info.get(k) != v for k, v in evidence.items())
                or set(evidence) != {"source_digest", "scope_digest", "base_commit", "acceptance_digest"}):
            raise ValueError("retry unavailable: candidate outcome or binding changed")
        if info.get("recovery_action") == "wait_quota":
            wait = info.get("quota_wait") or {}
            try:
                now = datetime.now().astimezone()
                retry, expires = (datetime.fromisoformat(wait[k]) for k in ("retry_at", "expires_at"))
                if not retry <= now < expires or retry.timestamp() >= row[0]:
                    raise ValueError
            except (KeyError, ValueError, TypeError):
                raise ValueError("quota reset not due or outside original budget") from None
        _install_retry(db)
        if db.execute("SELECT 1 FROM codex_worker_retry WHERE prior=?", (prior,)).fetchone():
            raise ValueError("retry already authorized")
        token = uuid.uuid4().hex
        db.execute("INSERT INTO codex_worker_retry VALUES(?,?,?,0)", (prior, token, json.dumps(evidence)))
        return token
