import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.app.planner.providers import ClaudeCodeProvider
from backend.studio import chat_models, execution_limits as limits, recovery, provenance, long_runs
from backend.studio.execution_core import ExecutionCore
from test_recovery import engine
from test_review_cache import sample


def test_network_retry_and_pause(engine, monkeypatch):
    delays = []
    counter = limits.Limits(engine, "net", {})
    monkeypatch.setattr(counter, "wait", lambda d, *_: delays.append(d))
    class Model:
        calls = 0
        def complete(self, messages):
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("Claude Code 调用失败 ENOTFOUND")
            return "ok"
    token = limits.active.set(counter)
    try:
        assert chat_models.provider("coding", Model()).complete([]) == "ok"
        assert delays == [2, 5]
        for msg in ["HTTP 402", "高风险操作等待用户审批"]:
            def fail(self, messages):
                raise RuntimeError(msg)
            monkeypatch.setattr(Model, "complete", fail)
            with pytest.raises(RuntimeError):
                chat_models.provider("coding", Model()).complete([])
        assert delays == [2, 5]
        msg = "HTTP 429"
        with pytest.raises(long_runs.Exhausted) as stop:
            chat_models.provider("coding", Model()).complete([])
        assert stop.value.args[0]["reason"] == "transport"
    finally:
        limits.active.reset(token)


def test_durable_concurrent_budget(tmp_path):
    core = ExecutionCore(tmp_path)
    cap = limits.Limits(core, "run", dict(calls=4))
    def reserve(i):
        try:
            cap.call()
            return True
        except long_runs.Exhausted:
            return False
    with ThreadPoolExecutor(5) as pool:
        assert sum(pool.map(reserve, range(12))) == 4
    core.close()
    core = ExecutionCore(tmp_path)
    try:
        with pytest.raises(long_runs.Exhausted):
            limits.Limits(core, "run", dict(calls=4)).call()
        other = limits.Limits(core, "next", dict(task_calls=1, calls=2))
        with limits.task_scope("A"):
            other.call()
            with pytest.raises(long_runs.Exhausted):
                other.call()
        other.call()
    finally:
        core.close()


def test_provenance_merge_and_drift(engine):
    root = engine.workspace("audit")
    root.initialize()
    root.commit("base")
    box = root.worktree("L")
    with limits.task_scope("task"):
        box.write_files([dict(path="a.py", content="x = 1")], ["a.py"])
        box.write_files([dict(path="a.py", content="x = 2")], ["a.py"], source="human")
    box.commit("edit")
    parent = root.git("rev-parse","HEAD")
    assert not root.merge("L")
    provenance.merged(engine, "audit", root, "L", parent)
    def source():
        return next(f["source"] for f in provenance.snapshot(engine,"audit",root)["files"] if f["path"]=="a.py")
    assert source() == "human"
    assert provenance.history(engine, "audit")[-1]["task"] == "task"
    (root.root / "a.py").write_text("x = 3")
    assert source() == "unattributed"


def test_targeted_patch_and_frozen_sibling(engine):
    box = engine.workspace("patch")
    box.initialize()
    box.commit("base")
    work = box.worktree("L")
    paths = ["a.py","b.py","test.py"]
    work.write_files([dict(path=p, content="x = 0") for p in paths], paths)
    class Model:
        def complete(self, messages):
            payload = json.loads(messages[-1]["content"])
            assert payload["allowed"] == ["b.py"]
            assert list(payload["files"]) == ["b.py"]
            return json.dumps(dict(edits=[dict(path="b.py",before="x = 0",after="x = 1")]))
    engine.provider = Model()
    s = dict(run_id="patch", design=dict(target_stack=dict(backend="fastapi"),
             repo_layout=[dict(path=p, role="backend") for p in paths]),
             lane=dict(id="L", tasks=[dict(id="T",target_files=paths)], task_ids=["T"],
                       gate_tests=["test.py"], allowed_files=paths),
             options=dict(recovery=True), constraints=[], context={}, feedback=dict(failure_output="b.py:1"),
             test_summary=dict(category="code",stderr="b.py:1"))
    assert not engine._generate_files(s)["error"]
    assert [(work.root / p).read_text() for p in paths] == ["x = 0","x = 1","x = 0"]


def test_cli_review_concurrency(engine, monkeypatch):
    lock = threading.Lock()
    clients = []
    running = peak = 0
    def complete(self, messages):
        nonlocal running, peak
        with lock:
            clients.append(self)
            running += 1
            peak = max(peak, running)
        time.sleep(.04)
        with lock:
            running -= 1
        return json.dumps(dict(passed=True, risk="normal", reason="checked"))
    monkeypatch.setattr(ClaudeCodeProvider, "complete", complete)
    monkeypatch.setenv("WF_REVIEW_CONCURRENCY","3")
    engine.provider = ClaudeCodeProvider("fixture")
    state, changes = sample()
    token = limits.active.set(limits.Limits(engine,"demo",{}))
    try:
        for i in range(2):
            recovery.review(engine,state,changes,dict(parent="p"))
        assert len(clients) == len(set(map(id,clients))) == 8
        assert 1 < peak <= 3
    finally:
        limits.active.reset(token)

def test_draft_replay_and_external_write(engine, monkeypatch):
    from backend.studio.codegen import module_coder
    root = engine.workspace("draft")
    root.initialize()
    root.commit("base")
    box = root.worktree("L")
    calls = []
    def context(s, sandbox):
        assert sandbox is box and s["lane"]["allowed_files"] == ["x.py"]
        return dict(context={})
    monkeypatch.setattr(engine, "_context", context)
    monkeypatch.setattr(module_coder, "messages", lambda *a: [dict(content="")])
    def generate(*args):
        calls.append(1)
        return dict(files=[dict(path="x.py", content="x=1")])
    monkeypatch.setattr(module_coder, "generate", generate)
    def run():
        engine._generate_batch(dict(options={},constraints=[],design={}), dict(id="L",allowed_files=["x.py"]),
                               dict(id="T"), ["x.py"], {}, False, False, "draft", box, None)
    token = limits.active.set(limits.Limits(engine, "draft", dict(generations=1)))
    try:
        run()
        run()
        assert calls == [1]
        (box.root / "x.py").write_text("x=2")
        with pytest.raises(ValueError, match="工作区已变化"):
            run()
        assert (box.root / "x.py").read_text() == "x=2"
    finally:
        limits.active.reset(token)


def test_checkpoint_budget_and_resume(engine, monkeypatch):
    from test_recovery import Reviewed, blueprint
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    engine.provider = Reviewed()
    result = engine.execute("limit", *blueprint(), dict(recovery=True, execution_limits=dict(calls=1)))
    assert result["status"] == "paused" and result["budget_stop"]["reason"] == "calls"
    assert engine.execute("limit")["status"] == "paused"
    result = engine.execute("limit", options=dict(execution_limits=dict(calls=50)))
    assert result["status"] == "complete"
    assert result["report"]["passed"]
    assert provenance.snapshot(engine, "limit", engine.workspace("limit"))["unknown"] == 0

def test_interrupted_review_only_retries_missing_chunk(engine, monkeypatch):
    monkeypatch.setenv("WF_REVIEW_CONCURRENCY","1")
    class Reviewer:
        model = "test"
        calls = []
        def complete(self, messages):
            name = json.loads(messages[-1]["content"])["change"]["path"]
            self.calls.append(name)
            if len(self.calls)==3:
                raise ValueError("interrupted")
            return json.dumps(dict(passed=True,risk="normal",reason="verified"))
    engine.provider = reviewer = Reviewer()
    state, changes = sample()
    state["options"]["recovery"] = True
    with pytest.raises(ValueError, match="interrupted"):
        recovery.review(engine,state,changes,dict(parent="a"))
    assert not recovery.history(engine,"demo")
    recovery.review(engine,state,changes,dict(parent="a"))
    assert reviewer.calls == ["0.py","1.py","2.py"] + [str(i)+".py" for i in range(2,8)]
    recovery.review(engine,state,changes,dict(parent="new"))
    assert len(reviewer.calls)==17


def test_network_failure_does_not_split_requirements(monkeypatch):
    from backend.studio import batch_review
    from backend.app.planner.models import ProviderError
    monkeypatch.setattr(batch_review.time, "sleep", lambda _:None)
    class Client:
        calls = 0
        def complete(self, messages):
            self.calls += 1
            raise ProviderError("ENOTFOUND")
    model = Client()
    pairs = [(dict(id="R",requirement="check"),dict(ac_id=str(i))) for i in range(6)]
    with pytest.raises(ProviderError):
        batch_review.review_batch("planning", pairs, {}, model)
    assert model.calls == 3
