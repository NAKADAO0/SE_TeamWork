from concurrent.futures import ThreadPoolExecutor, Future
from contextlib import closing
from threading import Event, Barrier
from types import SimpleNamespace

import pytest

from backend.studio import chat_models, model_slots, rolling, recovery, quick_draft, qa_incremental as qa
from backend.studio.execution_core import ExecutionCore
from backend.studio.execution_api import sandbox_options
from backend.studio.long_runs import Exhausted
from tools.benchmark_dispatch import scenario


def test_rw_scope_is_shared_by_admission_and_recovery():
    _, plan = scenario()
    plan["tasks"][1]["read_files"] = ["APP\\Shared"]
    plan["tasks"][3]["target_files"] = ["app/shared/price.py"]
    plan["tasks"][4]["read_files"] = ["app/shared"]
    state = dict(plan=plan, lanes={"WP0": dict(status="merged")}, options={})
    candidates = plan["workstreams"][3:]
    assert rolling.eligible(state, candidates, {"WP1"}) == [candidates[1]]
    deps = {w["id"]: set() for w in plan["workstreams"]}
    ready, waiting = recovery.schedule(state, deps)
    assert waiting["WP3"]["owners"] == ["WP1"]
    assert candidates[1] in ready


def test_model_slots_independent_of_tasks_and_released_on_error(tmp_path, monkeypatch):
    monkeypatch.setenv("WF_MODEL_PER_MODEL", "1")
    monkeypatch.setenv("WF_MODEL_TOTAL", "2")
    held, release, other, second = (Event() for _ in range(4))
    with closing(ExecutionCore(tmp_path)) as core, ThreadPoolExecutor(3) as pool:
        def call(key, model, event):
            with model_slots.session(core, key, dict(model_parallelism=2)):
                with model_slots.slot(model, "coding"):
                    event.set()
                    if key == "first":
                        assert release.wait(5)
                        raise ValueError("test")
        first = pool.submit(call, "first", "a", held)
        assert held.wait(3)
        blocked = pool.submit(call, "next", "a", second)
        pool.submit(call, "other", "b", other).result(timeout=3)
        assert other.is_set() and not second.is_set()
        release.set()
        with pytest.raises(ValueError, match="test"):
            first.result()
        blocked.result(timeout=3)
        assert second.is_set()


def test_model_queued_pause_does_not_invoke_provider(tmp_path):
    with closing(ExecutionCore(tmp_path)) as core, model_slots.session(core, "r", dict(model_parallelism=1)):
        client = chat_models.provider("coding", SimpleNamespace(complete=lambda _: pytest.fail("invoked")))
        with core.db() as db:
            db.execute("INSERT INTO execution_pause VALUES ('r',1,'test')")
        with pytest.raises(Exhausted):
            client.complete([])
        assert model_slots.active.get().used == 0


@pytest.mark.parametrize("reject", [True, False])
def test_fixes_share_snapshot_and_preserve_siblings(tmp_path, monkeypatch, reject):
    barrier = Barrier(2)
    source = "def test_ac_a(): assert x == 1\ndef test_ac_b(): assert y == 1\ndef test_ac_passed(): assert z\n"
    def propose(name, code, failures, *args):
        assert code == source
        barrier.wait(timeout=4)
        if "A" in failures:
            if reject:
                return code.replace("assert z", "assert True")
            return code.replace("x == 1", "x == 2")
        return code.replace("y == 1", "y == 2")
    monkeypatch.setattr(qa, "_repair", propose)
    failures = dict(A="wrong", B="wrong")
    with closing(ExecutionCore(tmp_path)) as core, model_slots.session(core, "r", {}):
        progress = qa.Progress(core, "r", "test")
        out = qa.repair_wave("tests/t.py", source, ["A","B"], failures, dict(A=1,B=2), dict(A=0,B=0),
                             progress, {"passed": True}, lambda _: {}, core, "r", False, lambda _: None, 1)
        assert "assert z" in out and "y == 2" in out
        assert ("x == 2" in out) == (not reject)
        assert list(failures) == (["A"] if reject else [])
        assert progress.load()["code"] == out


def test_low_risk_only_and_config():
    assert not quick_draft.low_risk(dict(target_files=["app/auth.py"]))
    assert not quick_draft.low_risk(dict(target_files=["app/view.py"], start_when="verified"))
    assert not quick_draft.low_risk(dict(target_files=["app/view.py"], risk_level="high"))
    assert quick_draft.low_risk(dict(target_files=["app/view.py"]))
    cfg = dict(early_development=True, model_parallelism=2, repair_parallelism=3, parallelism=4)
    opts = sandbox_options(dict(orchestration_config={"BP-FANOUT": cfg}), scenario()[1], {})
    assert all(opts[k] == v for k,v in cfg.items())


@pytest.mark.parametrize("outcome", ["failed", "changed", "approved"])
def test_no_promoting_failed_or_stale_drafts(tmp_path, outcome):
    events = []
    core = SimpleNamespace(emit=lambda rid, kind, data: events.append(kind))
    future = Future()
    future.set_result({"files": []})
    drafts = quick_draft.Drafts(None)
    source = tmp_path / "upstream.py"
    source.write_text("a=1")
    prompt = [{}, {"content": '{"constraints":[]}'}]
    digest = quick_draft.fingerprint(prompt, {})
    drafts.pending = quick_draft.Candidate("up", "down", {"upstream.py":quick_draft.provenance.sha(source)}, digest, future)
    drafts.confirm(core, "test", dict(up=dict(status="awaiting_approval" if outcome == "failed" else "merged")))
    if outcome == "changed":
        source.write_text("a=2")
    result = drafts.take(core, dict(run_id="test", lane=dict(id="down"), options={}), prompt, SimpleNamespace(root=tmp_path))
    assert (result is not None) == (outcome == "approved")
    assert events == (["draft.reused"] if outcome == "approved" else ["draft.discarded"])


def test_actual_gate_rejects_parent_and_never_writes_child(tmp_path):
    from tools.benchmark_dispatch import Model
    model = Model(0)
    model.fail_always = True
    design, plan = scenario()
    plan["tasks"][1]["test_files"] = plan["tasks"].pop(2)["test_files"]
    plan["workstreams"].pop(2)
    plan["tasks"][2]["depends_on"] = [dict(task_id="T1")]
    with closing(ExecutionCore(tmp_path, model)) as core:
        state = core.execute("reject", design, plan, dict(early_development=True, parallelism=2,
                                                         model_parallelism=1, max_retries=0))
        assert state["status"] == "awaiting_approval"
        assert state["draft_stats"] == dict(started=1, discarded=1, reused=0)
        assert state["model_slots"]["peak"] == 1
        assert "WP3" not in state["lanes"]
        main = core.workspace("reject").root
        assert not (main / "app/price.py").exists()
        assert not (main / ".worktrees/WP3").exists()


def test_run_capacity_and_reuse_after_transport_error(tmp_path):
    from contextvars import copy_context
    release, held, second = Event(), Event(), Event()
    with closing(ExecutionCore(tmp_path)) as core, model_slots.session(core, "r", dict(model_parallelism=1)):
        def run(key):
            with model_slots.slot(key, "coding"):
                if key == "first":
                    held.set()
                    assert release.wait(4)
                else:
                    second.set()
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(copy_context().run, run, "first")
            assert held.wait(3)
            next_call = pool.submit(copy_context().run, run, "other_model")
            assert not second.wait(0.1)
            release.set()
            first.result()
            next_call.result()
            assert second.is_set()

def test_real_chain_keeps_all_gates_and_one_model_slot(tmp_path):
    from tools.benchmark_dispatch import Model
    model = Model(0)
    design, plan = scenario()
    plan["tasks"][1]["test_files"] = plan["tasks"].pop(2)["test_files"]
    plan["workstreams"].pop(2)
    plan["tasks"][2]["depends_on"] = [dict(task_id="T1")]
    with closing(ExecutionCore(tmp_path, model)) as core:
        state = core.execute("chain", design, plan, dict(early_development=True, parallelism=2,
                                                        model_parallelism=1))
        assert state["status"] == "complete"
        assert state["report"]["test_summary"]["passed"] == 3
        assert state["timing"]["stages"]["gate_node"]["count"] == 3
        assert state["draft_stats"] == dict(started=2, reused=2, discarded=0)
        assert state["model_slots"]["peak"] == 1
        assert len(model.calls) == 4
