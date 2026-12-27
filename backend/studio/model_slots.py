"""Process-wide admission for model transports, independent of worktree occupancy."""
import os
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition
from time import perf_counter, monotonic

from .long_runs import Exhausted

active = ContextVar("model_queue", default=None)
private_repair = ContextVar("isolated_debug_root", default=None)
_condition = Condition()
_waiting = []
_models = Counter()


def limit(name, default):
    try:
        return max(1, min(64, int(os.getenv(name, default))))
    except ValueError:
        return default


class Quota:
    def __init__(self, core, rid, options):
        self.core, self.rid = core, rid
        self.capacity = options.get("model_parallelism", 4)
        self.repairs = options.get("repair_parallelism", 2)
        self.used = 0

    def check(self, cancel, deadline):
        if (cancel and cancel()) or (deadline is not None and monotonic() >= deadline):
            raise ValueError("cancelled or stale")
        with self.core.db() as db:
            pause = db.execute("SELECT requested FROM execution_pause WHERE run_id=?", (self.rid,)).fetchone()
        if pause and pause[0]:
            raise Exhausted(dict(reason="force_stop" if pause[0] == 2 else "pause_requested", node="model_queue"))


@contextmanager
def session(core, rid, options):
    token = active.set(Quota(core, rid, options))
    try:
        yield
    finally:
        active.reset(token)


@contextmanager
def slot(client, node, cancel=None, deadline=None):
    quota = active.get()
    if not quota:
        yield
        return
    model = client if isinstance(client, str) else (getattr(client, "model", None)
            or getattr(client, "name", None) or type(client).__name__)
    total, per_model = limit("WF_MODEL_TOTAL", 8), limit("WF_MODEL_PER_MODEL", 4)
    ticket = (object(), quota, model)
    queued = perf_counter()
    with _condition:
        _waiting.append(ticket)
    try:
        while True:
            quota.check(cancel, deadline)
            with _condition:
                # A saturated model must not block a different idle model.
                first = next((t for t in _waiting if t[1].used < t[1].capacity
                              and _models[t[2]] < per_model), None)
                if first is ticket and sum(_models.values()) < total:
                    _models[model] += 1
                    quota.used += 1
                    peak = quota.used
                    break
                _condition.wait(0.2)
    finally:
        with _condition:
            _waiting.remove(ticket)
            _condition.notify_all()
    start = perf_counter()
    try:
        yield
    finally:
        end = perf_counter()
        with _condition:
            quota.used -= 1
            _models[model] -= 1
            if not _models[model]:
                del _models[model]
            _condition.notify_all()
        quota.core.emit(quota.rid, "model.slot", dict(node=node, occupied=peak,
                        wait_ms=round((start-queued)*1000, 2), duration_ms=round((end-start)*1000, 2)))


class Client:
    def __init__(self, backend, node):
        self.backend, self.node = backend, node

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def complete(self, messages, **kwargs):
        from ..app.planner.providers import HttpProvider
        if isinstance(self.backend, HttpProvider):
            kwargs.setdefault("json_object", True)
        with slot(self.backend, self.node, kwargs.get("cancel")):
            return self.backend.complete(messages, **kwargs)
