"""Deterministic interleavings. The real Git/pytest counterpart is tools/benchmark_dispatch.py."""
from contextlib import closing
from threading import Event
import pytest

from backend.studio import qa_incremental as qa, rolling
from backend.studio.execution_core import ExecutionCore
from tools.benchmark_dispatch import scenario


class Probe(ExecutionCore):
    def __init__(self, path, mode="pass"):
        self.mode = mode
        self.started = []
        self.release = Event()
        self.finished = Event()
        super().__init__(path)

    def _contract(self, s):
        return dict(blackboard=dict(active_constraints=[]), lanes={"WP0": dict(status="merged")})

    def _lane(self, s):
        key = s["lane"]["id"]
        self.started.append(key)
        status = "passed"
        if key == "WP1":
            if self.mode in ("pass", "crash"):
                assert self.release.wait(5), "slot was not refilled"
            self.finished.set()
        if key == "WP3":
            if self.mode == "fail":
                status = "awaiting_approval"
            if self.mode == "pause":
                self.request_pause(s["run_id"], "test")
        if key == "WP4":
            self.release.set()
            if self.mode == "crash":
                raise RuntimeError("interrupted refill")
        return dict(lanes={key: dict(status=status)})

    def _merge(self, s):
        lanes = {k: dict(status="merged" if v["status"] == "passed" else v["status"])
                 for k, v in s["lanes"].items()}
        failed = any(v["status"] == "awaiting_approval" for v in lanes.values())
        return dict(lanes=lanes, status="awaiting_approval" if failed else "running")

    def _integrate(self, s):
        assert not s.get("inflight") and len(s["lanes"]) == 5
        return dict(status="complete")


@pytest.mark.parametrize("recovery", [True, False])
def test_refill_before_slow_sibling_and_drain_before_control(tmp_path, recovery, monkeypatch):
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    with closing(Probe(tmp_path)) as core:
        state = core.execute("test", *scenario(), dict(parallelism=2, recovery=recovery))
        assert state["status"] == "complete"
        assert sorted(core.started[:2]) == ["WP1", "WP3"]
        assert core.started[2:] == ["WP4", "WP2"]
        assert state["timing"]["stages"]["module_sandbox_worker"]["count"] == 4
        assert all("merge_wait_ms" in item for item in state["timing"]["lanes"].values())


@pytest.mark.parametrize("mode,status", [("fail", "awaiting_approval"), ("pause", "paused")])
def test_stop_drains_workers_without_unlocking_successors(tmp_path, mode, status):
    with closing(Probe(tmp_path, mode)) as core:
        state = core.execute("test", *scenario(), dict(parallelism=2))
        assert state["status"] == status
        assert core.finished.is_set() and "WP4" not in core.started
        assert not state.get("inflight")


def test_reopen_after_refill_exception_preserves_merged_work(tmp_path):
    with closing(Probe(tmp_path, "crash")) as core:
        with pytest.raises(RuntimeError, match="interrupted refill"):
            core.execute("test", *scenario(), dict(parallelism=2))
    with closing(Probe(tmp_path, "resume")) as core:
        assert core.execute("test")["status"] == "complete"
        assert "WP3" not in core.started


def test_scope_and_control_excluded_from_refill():
    _, plan = scenario()
    state = dict(plan=plan, options=dict(parallelism=2))
    plan["tasks"][3]["target_files"] = ["APP\\Value.py"]
    assert not rolling.eligible(state, plan["workstreams"][1:4], {"WP1"})


def test_rejected_repair_escalates_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(qa.debug_agent, "enabled", lambda: True)
    monkeypatch.setattr(qa.debug_agent, "max_rounds", lambda: 1)
    monkeypatch.setattr(qa.gate, "test_errors", lambda *a: ["missing assertion"])
    modes = []

    def reject(name, code, failures, ctx, *args):
        modes.append(ctx.get("repair_strategy", "local"))
        raise ValueError("unexpected indent")

    monkeypatch.setattr(qa, "_repair", reject)
    for value in (1, 1, 1, 2):
        with closing(ExecutionCore(tmp_path)) as core:
            progress = qa.Progress(core, "same", "draft" + str(value))
            with pytest.raises(ValueError, match="unexpected indent"):
                qa.review("test_a.py", f"def test_ac_x(): assert {value}", {}, [({}, dict(ac_id="X"))],
                          None, {}, progress, lambda _: {}, lambda _: None, lambda _: None, core, "same")
            assert not progress.load()["passed"]
    assert modes == ["local", "context", "rewrite", "local"]


def test_reflection_escalates_only_on_unchanged_diff(tmp_path):
    with closing(ExecutionCore(tmp_path)) as core:
        s = dict(run_id="test", lane=dict(id="WP1"), options={}, constraints=[], retry_count=0,
                 files_diff=[dict(path="a.py", after_lines=["x = 1"])],
                 test_summary=dict(stderr="failed in 1.4s"))
        s.update(core._reflect(s))
        assert "repair_strategy" not in s["feedback"]
        s["test_summary"]["stderr"] = "failed in 2.7s"
        s.update(core._reflect(s))
        assert s["feedback"]["repair_strategy"] == "trace_root_cause"
        s["files_diff"][0]["after_lines"] = ["x = 2"]
        assert "repair_strategy" not in core._reflect(s)["feedback"]


def test_capacity_and_verification_barrier():
    _, plan = scenario()
    state = dict(plan=plan, options=dict(parallelism=2))
    assert not rolling.eligible(state, plan["workstreams"], {"WP1", "WP3"})
    assert not rolling.eligible(state, plan["workstreams"][1:3], initial=True)
