import sqlite3
import threading
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from backend.studio import qa_checks, qa_incremental as qa


def test_parallel_generation_and_barrier():
    started = threading.Barrier(2, timeout=3)
    current = ContextVar("route")
    current.set("codex")
    def scaffold():
        assert current.get() == "codex"
        started.wait()
        return "ready"
    def independent(join):
        started.wait()
        assert join() == "ready"
        return ["test"]
    assert qa_checks.parallel_base(scaffold, independent) == ["test"]
    def broken():
        raise RuntimeError("base failed")
    with pytest.raises(RuntimeError, match="base failed"):
        qa_checks.parallel_base(broken, lambda join: ["never freeze"])


def test_only_failed_function_is_writable():
    one = "def test_ac_one():\n    assert x == 1\n"
    two = "def test_ac_two():\n    assert y == 2\n"
    source = "import sys\n" + one + two
    allowed = {"test_ac_two"}
    assert qa.merge_functions(source, source.replace("== 2", "== 3"), allowed) == source.replace("== 2", "== 3")
    for wrong in (source.replace("== 1", "== 3"), source.replace("import sys", "import os"), source + "x = 2\n"):
        with pytest.raises(ValueError):
            qa.merge_functions(source, wrong, allowed)
    assert qa.merge_functions(one, one + "\n" + two, allowed).endswith(two)


def test_repair_resumes_only_unverified_items(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "out.db")
    db.execute("CREATE TABLE execution_outputs(run_id TEXT,key TEXT,output TEXT,PRIMARY KEY(run_id,key))")
    core = SimpleNamespace(db=lambda: db)
    pairs = [({}, dict(ac_id=str(i))) for i in range(8)]
    draft = "".join(f"def test_ac_{i}():\n    assert value == {i}\n" for i in range(8))
    calls = []
    def audit(doc, stage, data, provider, subset):
        ids = [a["ac_id"] for _, a in subset]
        calls.append(ids)
        if len(calls) == 2:
            raise TimeoutError()
        return dict(rows=[dict(ac_id=k, passed=k != "7" or "== 9" in data["test.py"],
                               evidence="check value") for k in ids])
    def debug(**kw):
        assert kw["extra_context"]["ids"] == ["7"]
        file = kw["workdir"] / "test.py"
        file.write_text(file.read_text().replace("== 7", "== 9"))
        return dict(status="fixed")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "1")
    monkeypatch.setattr(qa.gate, "audit", audit)
    monkeypatch.setattr(qa.debug_agent, "run_debug_agent", debug)
    def run():
        return qa.review("test.py", draft, {}, pairs, None, {}, qa.Progress(core, "r", "key"),
                         lambda failed: dict(fixtures={}, ids=[a["ac_id"] for _, a in failed]),
                         lambda code: None, lambda message: None, core, "r")
    with pytest.raises(TimeoutError):
        run()
    assert run() == draft.replace("== 7", "== 9")
    assert run() == draft.replace("== 7", "== 9")
    assert calls == [list("012345"), ["6", "7"], ["6", "7"], ["7"]]
    db.close()


def test_blocked_item_does_not_discard_repaired_sibling(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "history.db")
    db.execute("CREATE TABLE execution_outputs(run_id TEXT,key TEXT,output TEXT,PRIMARY KEY(run_id,key))")
    core = SimpleNamespace(db=lambda: db)
    progress = qa.Progress(core, "run", "case")
    pairs = [({}, dict(ac_id=k)) for k in ("A", "B")]
    draft = "def test_ac_a(): assert x == 1\ndef test_ac_b(): assert y == 1\n"
    calls = []
    def audit(doc, stage, data, provider, subset):
        return dict(rows=[dict(ac_id=a['ac_id'], passed=a['ac_id'] == 'B' and 'y == 2' in data['test.py'],
                               evidence='wrong status') for _, a in subset])
    def patch(name, code, failures, context, core, rid):
        calls.append(list(failures))
        if 'A' in failures:
            raise ValueError("blocked")
        return code.replace('y == 1', 'y == 2')
    monkeypatch.setattr(qa.gate, "audit", audit)
    monkeypatch.setattr(qa, "_repair", patch)
    monkeypatch.setattr(qa.debug_agent, "enabled", lambda: True)
    monkeypatch.setattr(qa.debug_agent, "max_rounds", lambda: 2)
    with pytest.raises(ValueError, match="blocked"):
        qa.review("test.py", draft, {}, pairs, None, {}, progress, lambda _: {},
                  lambda _: None, lambda _: None, core, "run")
    assert calls == [["A"], ["B"], ["A"]]
    assert list(progress.load()["passed"]) == ["B"]
    assert "y == 2" in progress.load()["code"]
    db.close()


def test_delayed_browser_checks_are_not_passed(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "defer.db")
    db.execute("CREATE TABLE execution_outputs(run_id TEXT,key TEXT,output TEXT,PRIMARY KEY(run_id,key))")
    progress = qa.Progress(SimpleNamespace(db=lambda: db), "r", "f")
    pairs = [({}, dict(ac_id=n, verify_method="manual_or_browser_check")) for n in ["UI-1", "UI-2"]]
    code = "def test_ac_ui_1(): assert a\n\ndef test_ac_ui_2(): assert b\n"
    progress.save(code, {"UI-1": dict(passed=True, evidence="assert a")})
    deferred = {}
    result = qa.review("test_ui.py", code, {}, pairs, None, {}, progress, None,
                       lambda _: pytest.fail("premature browser check"), lambda _: None, None, "r", defer=deferred)
    assert result == code
    assert deferred["test_ui.py"]["pending"] == ["UI-2"]
    assert list(progress.load()["passed"]) == ["UI-1"]
    plan = dict(tasks=[dict(id="web", target_files=["static/app.js"]),
                       dict(id="tests", test_files=["test_ui.py"])],
                workstreams=[dict(id="WP6", task_ids=["web"]), dict(id="WP7", task_ids=["tests"])])
    deps = {"WP6": {"WP1"}, "WP7": {"WP2"}}
    assert qa.dependencies(plan, deps, deferred) == {"WP7"}
    assert deps["WP7"] == {"WP6", "WP2"}
    db.close()


def test_repair_can_go_beyond_two_attempts(monkeypatch):
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "1")
    monkeypatch.delenv("WF_DEBUG_AGENT_MAX_ROUNDS", raising=False)
    attempts = []
    def patch(*args):
        attempts.append(1)
        if len(attempts) < 3:
            raise ValueError("retry")
        return "def test_ac_x(): assert ok"
    monkeypatch.setattr(qa, "_repair", patch)
    monkeypatch.setattr(qa.gate, "audit", lambda *a, **kw: dict(rows=[dict(ac_id="X", passed=True, evidence="assert ok")]))
    code = qa.review("x.py", "", {}, [({}, dict(ac_id="X"))], None, {}, qa.Progress(None,"r","x"),
                     lambda _: {}, lambda _: None, lambda _: None, None, "r")
    assert len(attempts) == 3 and "assert ok" in code


def test_browser_review_after_merge_preserves_other_tests(tmp_path, monkeypatch):
    from backend.studio import acceptance
    from backend.studio.sandbox import Sandbox
    root = Sandbox(tmp_path / "web")
    root.initialize()
    name = "tests/test_smoke.py"
    code = "def test_ac_ui_1(): assert prior\n\ndef test_ac_ui_2(): assert response\n"
    paths = [name, "static/index.html", "static/app.js"]
    root.write_files([dict(path=k, content=v) for k, v in zip(paths, [code, "<body>test</body>", "init()"])], paths)
    root.commit("fixture")
    db = sqlite3.connect(tmp_path / "checks.db")
    db.execute("CREATE TABLE execution_outputs(run_id TEXT,key TEXT,output TEXT,PRIMARY KEY(run_id,key))")
    engine = SimpleNamespace(db=lambda: db, emit=lambda *a: None, _step=lambda *a: None, provider=None)
    design = dict(repo_layout=[dict(path=p) for p in paths])
    doc = dict(rules=[dict(id="UI", requirement="browser", acceptance_criteria=[dict(ac_id="UI-2")])])
    options = dict(project_policy=dict(structured=doc), baseline=dict(files={name: acceptance.fingerprint(code)}),
                   acceptance_digest="base", deferred_ui={name: dict(ids=["UI-1","UI-2"], pending=["UI-2"])})
    def repair(path, src, errors, context, *args):
        assert list(errors) == ["UI-2"]
        assert context["workspace_inputs"]["static/app.js"] == "init()"
        return src.replace("assert response", "assert playwright_response")
    def audit(*args, **kw):
        return dict(rows=[dict(ac_id="UI-2", passed=True, evidence="assert playwright_response")])
    monkeypatch.setattr(qa, "_repair", repair)
    monkeypatch.setattr(qa.gate, "audit", audit)
    monkeypatch.setattr(qa.debug_agent, "enabled", lambda: True)
    qa.finalize_ui(engine, dict(run_id="r", design=design), root, options)
    updated = (root.root / name).read_text()
    assert "assert prior" in updated and "assert playwright_response" in updated
    assert options["baseline"]["files"][name] == acceptance.fingerprint(updated)
    assert name in options["browser_checks"] and "deferred_ui" not in options
    assert not root.git("status", "--porcelain")
    db.close()


def test_qa_repair_budget_is_scoped_to_criterion(monkeypatch):
    from backend.studio import debug_agent
    from backend.studio.execution_limits import active
    from types import SimpleNamespace
    calls = []
    class Limits:
        def call(self, *args):
            calls.append(args)
            raise RuntimeError("stop before model")
    token = active.set(Limits())
    try:
        import tempfile
        import pytest
        with tempfile.TemporaryDirectory() as tmp:
            with pytest.raises(RuntimeError, match="stop before model"):
                debug_agent.run_debug_agent(core=None, run_id="r", workdir=tmp, stage="qa_contract",
                    lane_id="WP1", error_detail="failure", allowed_files=["tests/test_auth.py"],
                    budget_scope="FLOW-02.1")
        assert calls == [(("debug", "WP1:qa_contract:tests/test_auth.py:FLOW-02.1"),)]
    finally:
        active.reset(token)


def test_repair_receives_protected_source_without_sibling_tests(monkeypatch):
    from pathlib import Path
    def repair(**kwargs):
        assert kwargs["extra_context"]["readonly_implementation"] == {"app/auth.py":"ROLE = 'reader'"}
        assert "暴露缺陷" in kwargs["extra_context"]["repair_contract"]
        assert "app/auth.py" in kwargs["protected_files"]
        target = Path(kwargs["workdir"]) / "tests/test_books.py"
        target.write_text("def test_ac_a():\n    assert x == 2\n", encoding="utf8")
        return {"status":"fixed"}
    monkeypatch.setattr(qa.debug_agent, "run_debug_agent", repair)
    context = dict(fixtures={}, workspace_inputs={"app/auth.py":"ROLE = 'reader'", "tests/other.py":"# test"})
    result = qa._repair("tests/test_books.py", "def test_ac_a():\n    assert x == 1\n",
                        {"A":"failed"}, context, None, "run")
    assert "x == 2" in result


def test_harness_keeps_assertions_and_scopes_to_acceptance():
    from backend.studio import qa_harness
    source = "def test_ac_x():\n    row = page.get_by_role('row').filter(has_text='reader')\n    assert row.is_visible()\n"
    sibling = source.replace("test_ac_x","test_original")
    changes = qa_harness.adapt(source+sibling, "element('article', loan.reader_name)")
    result = qa_harness.apply(source+sibling, changes)
    assert "article" in result and result.endswith(sibling)
    assert result.count("assert row.is_visible()") == 2
    assert not qa_harness.adapt(result, "element('article', loan.reader_name)")


def test_harness_opt_in(monkeypatch):
    from backend.studio import qa_harness
    name = "tests/test_app.py"
    state = dict(run_id="r",options=dict(turbo=True,browser_checks={name:{}}))
    monkeypatch.setenv("WF_QA_HARNESS_FILE",name)
    monkeypatch.setenv("WF_SUPERVISE_RUN","other")
    assert not qa_harness.requested(state)
    monkeypatch.setenv("WF_SUPERVISE_RUN","r")
    assert qa_harness.requested(state) == name
