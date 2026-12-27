"""Per-invocation scheduling. Only lane IDs and normal worker results enter LangGraph state."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from threading import Lock
from time import perf_counter

active = ContextVar("execution_dispatch", default=None)


@contextmanager
def session():
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="studio-lane") as pool:
        token = active.set(Dispatch(pool))
        try:
            yield
        finally:
            active.reset(token)


def capacity(state):
    return max(1, min(4, state["options"].get("parallelism", 4)))


def eligible(state, ready, busy=(), *, initial=False):
    """Keep verification, integration and undeclared scopes at batch boundaries."""
    slots = capacity(state) - len(busy)
    if slots <= 0:
        return []
    tasks = {t["id"]: t for t in state["plan"]["tasks"]}

    from .file_scopes import compatible
    candidates = []
    for lane in ready:
        if any(tasks[tid].get("kind") in ("verification", "integration")
               or not tasks[tid].get("target_files") for tid in lane["task_ids"]):
            if initial:
                return []
            continue
        candidates.append(lane)
    return compatible(state["plan"], candidates, busy)[:slots]


class Dispatch:
    def __init__(self, pool):
        from .quick_draft import Drafts
        self.drafts = Drafts(pool)
        self.pool = pool
        self.running = {}
        self.ready_at = {}
        self.finished = {}
        self.lock = Lock()

    def observe(self, lanes):
        now = perf_counter()
        with self.lock:
            for lane in lanes:
                if lane["id"] not in self.running:
                    self.ready_at.setdefault(lane["id"], now)

    def start(self, key):
        now = perf_counter()
        with self.lock:
            return round((now - self.ready_at.pop(key, now)) * 1000, 2)

    def finish(self, key):
        with self.lock:
            self.finished[key] = perf_counter()

    def merge_wait(self):
        now = perf_counter()
        with self.lock:
            # Other workers can finish while the graph is checkpointing.
            return {k: round((now - self.finished.pop(k)) * 1000, 2)
                    for k in list(self.finished) if k not in self.running}

    def tick(self, core, state):
        # Restore unfinished lanes from their own durable worker checkpoints.
        known = {w["id"]: w for w in state["plan"]["workstreams"]}
        restore = [known[k] for k in state.get("inflight", []) if k not in self.running]
        with core.db() as db:
            pause = db.execute("SELECT requested FROM execution_pause WHERE run_id=?",
                               (state["run_id"],)).fetchone()
        drain = bool(pause and pause[0]) or state["status"] == "awaiting_approval"
        selected = restore
        # A second lane may have failed during the previous merge. Consume it first.
        if not drain and not restore and not any(f.done() for f in self.running.values()):
            ready = core._stage_ready(state)
            self.observe(ready)
            selected = eligible(state, ready, self.running)
        worker = core._tracked("module_sandbox_worker", core._lane)
        for lane in selected:
            payload = core._payload(state, lane)
            self.running[lane["id"]] = self.pool.submit(copy_context().run, worker, payload)
        if not self.running:
            # A pause arrived between dispatch and first admission.
            return dict(inflight=[])
        done, _ = wait(self.running.values(), return_when=FIRST_COMPLETED)
        results = {}
        for key, future in list(self.running.items()):
            if future in done:
                results.update(self.running.pop(key).result()["lanes"])
        if drain or any(v["status"] != "passed" for v in results.values()):
            # Resolve all in-flight writes before human intervention or autonomous repair.
            for future in self.running.values():
                results.update(future.result()["lanes"])
            self.running.clear()
        return dict(lanes=results, inflight=list(self.running))


def summary(rows):
    stages, lanes = {}, {}
    for event in rows:
        stage = stages.setdefault(event["node"], dict(count=0, total_ms=0, max_ms=0))
        duration = event["duration_ms"]
        stage["count"] += 1
        stage["total_ms"] = round(stage["total_ms"] + duration, 2)
        stage["max_ms"] = max(stage["max_ms"], duration)
        if "ready_wait_ms" in event:
            lane = lanes.setdefault(event["lane"], {})
            for field in ("ready_wait_ms", "duration_ms"):
                lane[field] = round(lane.get(field, 0) + event[field], 2)
        for key, elapsed in event.get("merge_wait_ms", {}).items():
            lane = lanes.setdefault(key, {})
            lane["merge_wait_ms"] = round(lane.get("merge_wait_ms", 0) + elapsed, 2)
    return dict(stages=stages, lanes=lanes)
