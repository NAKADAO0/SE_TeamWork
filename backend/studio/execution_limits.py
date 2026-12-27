"""Persistent execution counters shared by LangGraph workers and resumed checkpoints."""
import time
from contextlib import contextmanager
from contextvars import ContextVar

from ..app.planner.providers import HttpProvider
from .long_runs import Exhausted

active = ContextVar("execution_limits", default=None)
task = ContextVar("execution_task", default="")
DEFAULTS = dict(calls=200, task_calls=15, generations=3, debug=3, identical=2)


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS execution_counts(
        run TEXT, kind TEXT, scope TEXT, used INTEGER NOT NULL,
        PRIMARY KEY(run,kind,scope))""")


@contextmanager
def task_scope(key):
    token = task.set(key)
    try:
        yield
    finally:
        task.reset(token)


class Limits:
    def __init__(self, core, rid, overrides):
        self.core, self.rid = core, rid
        self.caps = DEFAULTS | (overrides or {})

    def reserve(self, *keys):
        # One transaction for all dimensions. A refused call consumes no credit.
        with self.core.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for kind, scope in keys:
                row = db.execute("SELECT used FROM execution_counts WHERE run=? AND kind=? AND scope=?",
                                 (self.rid, kind, scope)).fetchone()
                if row and row[0] >= self.caps[kind]:
                    raise Exhausted(dict(reason=kind, scope=scope, used=row[0], limit=self.caps[kind]))
                db.execute("""INSERT INTO execution_counts VALUES(?,?,?,1)
                              ON CONFLICT(run,kind,scope) DO UPDATE SET used=used+1""",
                           (self.rid, kind, scope))

    def call(self, *extra):
        keys = [("calls", ""), *extra]
        if task.get():
            keys.append(("task_calls", task.get()))
        self.reserve(*keys)

    def wait(self, delay, attempt, node):
        self.core.emit(self.rid, "transport.retry", dict(node=node, task=task.get(),
                       delay=delay, attempt=attempt))
        for _ in range(delay):
            with self.core.db() as db:
                row = db.execute("SELECT requested FROM execution_pause WHERE run_id=?", (self.rid,)).fetchone()
            if row and row[0]:
                raise Exhausted(dict(reason="force_stop" if row[0] == 2 else "pause_requested", node=node))
            time.sleep(1)


class Resilient:
    """Retry the exact provider request. Every attempt still passes through Metered/Window."""
    def __init__(self, backend, limits, node, *, deadline=None):
        self.deadline = deadline
        self.backend, self.limits, self.node = backend, limits, node

    def __getattr__(self, key):
        return getattr(self.backend, key)

    def complete(self, messages, **kwargs):
        from .recovery import classify
        if isinstance(self.backend, HttpProvider):
            kwargs.setdefault("json_object", True)
        for attempt in range(7):
            if self.deadline is not None:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0 or (kwargs.get("cancel") and kwargs["cancel"]()):
                    raise ValueError("cancelled or stale")
                self.backend.timeout = remaining
            from .model_slots import slot
            try:
                with slot(self.backend, self.node, kwargs.get("cancel"), self.deadline):
                    if self.deadline is not None:
                        self.backend.timeout = max(0.001, self.deadline - time.monotonic())
                    self.limits.call()
                    return self.backend.complete(messages, **kwargs)
            except Exception as exc:
                if classify(exc)[0] != "transient":
                    raise
                # Long model timeouts already spent minutes waiting.
                timeout = any(x in str(exc).lower() for x in ("timeout", "timed out", "超时"))
                if attempt >= (1 if timeout else 6):
                    raise Exhausted(dict(reason="transport", node=self.node, scope=task.get(),
                                         attempts=attempt + 1)) from exc
                delay = (2, 5, 15, 30, 60, 120)[attempt]
                if self.deadline is not None and time.monotonic() + delay >= self.deadline:
                    raise
                self.limits.wait(delay, attempt + 1, self.node)
