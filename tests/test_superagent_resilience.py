"""Regression tests for SuperAgent original-failure preservation, rescheduling, and sandbox self-healing."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.studio import autonomy, execution_core, qa_incremental, sandbox, supervisor


def _sample_state(lanes=None, *, dynamic_deps=None, deferred_lane_tests=None, extra_deps=None):
    tasks = [
        dict(id="T1", kind="scaffold", target_files=["app/__init__.py"], test_files=[]),
        dict(id="T2", kind="implementation", target_files=["app/main.py"], test_files=["tests/test_api.py"],
             depends_on=[dict(task_id="T1")]),
        dict(id="T3", kind="implementation", target_files=["static/js/app.js"], test_files=["tests/test_ui.py"],
             depends_on=[dict(task_id="T1")]),
        dict(id="T7", kind="implementation", target_files=["app/plans.py"], test_files=["tests/test_plans.py"],
             depends_on=[dict(task_id="T2"), *(extra_deps or [])]),
        dict(id="T8", kind="verification", target_files=[], test_files=["tests/test_api.py", "tests/test_ui.py", "tests/test_plans.py"],
             depends_on=[dict(task_id="T2"), dict(task_id="T3"), dict(task_id="T7")]),
    ]
    workstreams = [
        dict(id="WP1", layer=0, task_ids=["T1"]),
        dict(id="WP2", layer=1, task_ids=["T2"]),
        dict(id="WP3", layer=1, task_ids=["T3"]),
        dict(id="WP7", layer=2, task_ids=["T7"]),
        dict(id="WP8", layer=3, task_ids=["T8"]),
    ]
    options = dict(
        turbo=True,
        recovery=True,
        auto_supervise=True,
        max_retries=2,
        qa_budget=2,
        acceptance_digest="acc-digest",
        project_policy=dict(structured={"active": True}),
        baseline=dict(files={"tests/test_api.py": "h1", "tests/test_ui.py": "h2", "tests/test_plans.py": "h3"}),
    )
    if dynamic_deps:
        options["dynamic_deps"] = dynamic_deps
    if deferred_lane_tests:
        options["deferred_lane_tests"] = deferred_lane_tests
    return dict(
        run_id="RUN-resilience01",
        main_commit="sha-main",
        design=dict(
            target_stack=dict(backend="fastapi"),
            repo_layout=[
                dict(path="app/__init__.py", role="scaffold"),
                dict(path="app/main.py", role="backend"),
                dict(path="static/js/app.js", role="frontend"),
                dict(path="app/plans.py", role="backend"),
                dict(path="tests/test_api.py", role="test"),
                dict(path="tests/test_ui.py", role="test"),
                dict(path="tests/test_plans.py", role="test"),
            ],
            api_contracts=[],
            smoke_scenarios=[],
        ),
        plan=dict(workstreams=workstreams, tasks=tasks),
        options=options,
        constraints=[],
        lanes=lanes or {},
    )


def _mock_engine(tmp_path):
    engine = Mock()
    root = engine.workspace.return_value
    root.root = tmp_path
    root.git.side_effect = lambda cmd, *a: "sha-main" if cmd == "rev-parse" else ""
    root.worktree.return_value.root = tmp_path
    root.worktree.return_value.git.return_value = ""
    engine.config.side_effect = lambda rid, k: k
    engine.worker.get_state.side_effect = lambda k: SimpleNamespace(
        values=dict(lane=dict(allowed_files=["app/main.py", "static/js/app.js", "app/plans.py"]))
    )
    db_path = tmp_path / "studio.db"
    engine.db = lambda: sqlite3.connect(db_path)
    with engine.db() as conn:
        conn.execute("CREATE TABLE execution_pause(run_id TEXT, requested INTEGER)")
    return engine


# ---------------------------------------------------------------------------
# 1. Original failure preservation for SuperAgent & Supervisor
# ---------------------------------------------------------------------------

def test_original_failure_preserved_across_patch_wrapper_errors():
    real_fail = dict(
        exit_code=1,
        passed=3,
        failed=2,
        skipped=0,
        coverage=62.5,
        missing_lines={"app/main.py": [12, 13, 44]},
        stdout="FAILED tests/test_api.py::test_ac_create - AssertionError: 404 == 201\n"
               "E   ModuleNotFoundError: No module named 'app.routes'\n",
        stderr="测试未全部通过，失败 2，跳过 0，通过 3",
    )
    r1, orig1, last1, patches1 = execution_core._preserve_original_failure(
        real_fail, {}, {}, [], attempt=0
    )
    assert orig1["exit_code"] == 1
    assert orig1["coverage"] == 62.5
    assert "app.routes" in orig1["missing_modules"]
    assert any("test_ac_create" in c for c in orig1["failed_cases"])
    assert patches1 == []

    # Subsequent retry fails inside local patcher with empty stdout and coverage=None.
    patch_wrapper = dict(
        exit_code=-1,
        passed=0,
        failed=0,
        coverage=None,
        stdout="",
        stderr="未得到可执行的局部修改，或修改数量超限（3 > 2）",
    )
    r2, orig2, last2, patches2 = execution_core._preserve_original_failure(
        patch_wrapper,
        orig1,
        last1,
        patches1,
        error_text=patch_wrapper["stderr"],
        attempt=1,
    )
    assert r2["patch_error"].startswith("未得到可执行的局部修改")
    assert len(patches2) == 1
    assert r2["original_failure"] == orig1
    assert r2["original_coverage"] == 62.5
    assert r2["missing_lines"] == {"app/main.py": [12, 13, 44]}
    assert "app.routes" in r2["missing_modules"]
    assert orig2 == orig1 and last2 == last1


def test_autonomy_evidence_and_escalation_see_original_failure():
    real_orig = dict(
        exit_code=1,
        passed=1,
        failed=1,
        coverage=54.0,
        missing_lines={"app/main.py": [2, 3]},
        stdout="FAILED tests/test_api.py::test_ac_01\nE   AssertionError: expected 200 got 404",
        stderr="AssertionError: expected 200 got 404",
        failed_cases=["FAILED tests/test_api.py::test_ac_01"],
        missing_modules=[],
    )
    wrapper_summary = dict(
        exit_code=-1,
        passed=0,
        failed=0,
        coverage=None,
        stdout="",
        stderr="未得到可执行的局部修改，或修改数量超限",
        patch_error="未得到可执行的局部修改，或修改数量超限",
        patch_errors=["未得到可执行的局部修改，或修改数量超限"],
        original_failure=real_orig,
        last_real_failure=real_orig,
        original_coverage=54.0,
        missing_lines={"app/main.py": [2, 3]},
    )
    state = _sample_state()
    lanes = {
        "WP2": dict(
            status="awaiting_approval",
            original_failure=real_orig,
            tasks=[dict(id="T2", test_summary=wrapper_summary)],
        )
    }
    files = {"app/main.py": "def create():\n    x = 1\n    return x\n"}
    facts = autonomy.evidence(state, lanes, files, "")
    assert facts["original_failures"]
    assert facts["original_failures"][0]["lane"] == "WP2"
    assert facts["original_failures"][0]["coverage"] == 54.0
    assert "expected 200 got 404" in facts["checks"][0]["stderr"]
    assert facts["checks"][0]["patch_error"].startswith("未得到可执行的局部修改")
    assert facts["missing"] == {"app/main.py": [2, 3]}
    assert facts["uncovered"] == [(2, "app/main.py", "create")]

    sig1, _ = autonomy.escalation([], ["WP2"], facts)
    # Changing the patcher wrapper message must NOT change the incident fingerprint anchored on original_failure.
    wrapper_summary["patch_error"] = "修改数量超限 9 > 2"
    wrapper_summary["stderr"] = "修改数量超限 9 > 2"
    facts2 = autonomy.evidence(state, lanes, files, "")
    sig2, _ = autonomy.escalation([], ["WP2"], facts2)
    assert sig1 == sig2


def test_supervisor_failure_reads_original_failure():
    summary = dict(
        exit_code=-1,
        stderr="未得到可执行的局部修改",
        stdout="",
        original_failure=dict(
            stderr="sqlite3.OperationalError: no such column: orders.total_cents",
            stdout="",
        ),
    )
    hit = supervisor._failure(summary, "sha-base", "acc-1", ["orders-api"])
    assert hit is not None
    assert hit[1] == "orders-api"


# ---------------------------------------------------------------------------
# 2. Dynamic dependency and validation rescheduling
# ---------------------------------------------------------------------------

def test_validate_dynamic_deps_prevents_cycles_and_self_loops():
    base = {"WP1": set(), "WP2": {"WP1"}, "WP3": {"WP1"}, "WP7": {"WP2"}}
    merged, applied = execution_core.validate_dynamic_deps(base, [["WP3", "WP2"]])
    assert applied == [["WP3", "WP2"]]
    assert "WP2" in merged["WP3"]

    with pytest.raises(ValueError, match="自依赖"):
        execution_core.validate_dynamic_deps(base, [["WP2", "WP2"]])

    with pytest.raises(ValueError, match="循环依赖"):
        execution_core.validate_dynamic_deps(base, [["WP2", "WP7"]])


def test_deterministic_reschedule_resolves_missing_module_provider(monkeypatch, tmp_path):
    lanes = {
        "WP1": dict(status="merged", tasks=[]),
        "WP2": dict(status="pending", tasks=[]),
        "WP3": dict(
            status="awaiting_approval",
            tasks=[dict(
                id="T3",
                test_summary=dict(
                    exit_code=2,
                    stdout="ERROR collecting tests/test_ui.py\nModuleNotFoundError: No module named 'app.main'",
                    stderr="ModuleNotFoundError: No module named 'app.main'",
                    original_failure=dict(
                        exit_code=2,
                        stdout="ERROR collecting tests/test_ui.py\nModuleNotFoundError: No module named 'app.main'",
                        stderr="ModuleNotFoundError: No module named 'app.main'",
                        missing_modules=["app.main"],
                    ),
                ),
            )],
        ),
        "WP7": dict(status="pending", tasks=[]),
        "WP8": dict(status="pending", tasks=[]),
    }
    state = _sample_state(lanes=lanes)
    engine = _mock_engine(tmp_path)
    ledger = []
    monkeypatch.setattr(autonomy.recovery, "history", lambda *a: ledger)
    monkeypatch.setattr(autonomy.recovery, "record", lambda e, r, k, kind, rev, data: ledger.append(dict(kind=kind, **data)))
    propose_spy = Mock(side_effect=AssertionError("deterministic reschedule should not call LLM"))
    monkeypatch.setattr(autonomy, "propose", propose_spy)

    updated = autonomy.repair(engine, state, lanes)
    assert updated
    assert updated["options"]["dynamic_deps"]["WP3"] == ["WP2"]
    assert "WP2" in updated["options"]["priority_lanes"]
    assert lanes["WP3"]["status"] == "pending"
    assert ledger[-1]["kind"] == "autonomous_reschedule"
    assert engine.emit.call_args.args[1] == "supervisor.rescheduled"


def test_deterministic_reschedule_defers_cyclic_cross_lane_test(monkeypatch, tmp_path):
    # WP7 depends on WP2; if WP2's single-lane test imports app.plans (owned by unmerged WP7),
    # adding WP2 -> WP7 would form a cycle, so platform must defer tests/test_api.py instead of cycling.
    lanes = {
        "WP1": dict(status="merged", tasks=[]),
        "WP2": dict(
            status="awaiting_approval",
            tasks=[dict(
                id="T2",
                test_summary=dict(
                    exit_code=2,
                    stdout="ERROR collecting tests/test_api.py\nModuleNotFoundError: No module named 'app.plans'",
                    stderr="ModuleNotFoundError: No module named 'app.plans'",
                ),
            )],
        ),
        "WP3": dict(status="pending", tasks=[]),
        "WP7": dict(status="pending", tasks=[]),
        "WP8": dict(status="pending", tasks=[]),
    }
    state = _sample_state(lanes=lanes)
    engine = _mock_engine(tmp_path)
    ledger = []
    monkeypatch.setattr(autonomy.recovery, "history", lambda *a: ledger)
    monkeypatch.setattr(autonomy.recovery, "record", lambda e, r, k, kind, rev, data: ledger.append(dict(kind=kind, **data)))
    monkeypatch.setattr(autonomy, "propose", Mock(side_effect=AssertionError("should reschedule deterministically")))

    updated = autonomy.repair(engine, state, lanes)
    assert updated
    assert "WP2" not in (updated["options"].get("dynamic_deps") or {})
    assert updated["options"]["deferred_lane_tests"]["WP2"] == ["tests/test_api.py"]
    assert lanes["WP2"]["status"] == "pending"

    # Pure verification lane WP8 must NEVER be allowed to defer tests.
    with pytest.raises(ValueError, match="禁止延后纯验证/集成泳道测试"):
        autonomy.apply_reschedule(engine, state, lanes, dict(
            action="reschedule",
            cause="try skip verifier",
            defer_tests={"WP8": ["tests/test_api.py"]},
        ))


def test_superagent_llm_reschedule_and_unmerged_owner_hint(monkeypatch, tmp_path):
    lanes = {
        "WP1": dict(status="merged", tasks=[]),
        "WP2": dict(
            status="awaiting_approval",
            tasks=[dict(id="T2", test_summary=dict(exit_code=1, stdout="FAILED tests/test_api.py - 404 /api/v1/plans", stderr=""))],
        ),
        "WP3": dict(status="pending", tasks=[]),
        "WP7": dict(status="pending", tasks=[]),
        "WP8": dict(status="pending", tasks=[]),
    }
    state = _sample_state(lanes=lanes)
    engine = _mock_engine(tmp_path)
    ledger = []
    monkeypatch.setattr(autonomy.recovery, "history", lambda *a: ledger)
    monkeypatch.setattr(autonomy.recovery, "record", lambda e, r, k, kind, rev, data: ledger.append(dict(lane=k, kind=kind, revision=rev, **data)))

    # First turn tries to edit unmerged WP7 -> receives reschedule hint; second turn emits action="reschedule".
    seen_failures = []
    responses = [
        dict(action="implementation", paths=["app/plans.py"], cause="need plans route"),
        dict(action="reschedule", cause="defer cross-lane test until WP7 merges",
             defer_tests={"WP2": ["tests/test_api.py"]}, prioritize=["WP7"]),
    ]

    def fake_propose(eng, st, files, facts, allowed, topology=None):
        seen_failures.append(facts.get("revision_failure"))
        assert "WP7" in (topology or {})
        return responses.pop(0)

    monkeypatch.setattr(autonomy, "propose", fake_propose)
    updated = autonomy.repair(engine, state, lanes)
    assert updated
    assert "action='reschedule'" in (seen_failures[1] or "")
    assert updated["options"]["deferred_lane_tests"]["WP2"] == ["tests/test_api.py"]
    assert lanes["WP2"]["status"] == "pending"

    # Re-applying the exact same reschedule must be rejected.
    state_after = dict(state, options=updated["options"])
    with pytest.raises(ValueError, match="空重调度方案|重复"):
        autonomy.apply_reschedule(engine, state_after, lanes, dict(
            action="reschedule",
            cause="duplicate",
            defer_tests={"WP2": ["tests/test_api.py"]},
        ))


def test_worker_input_filters_deferred_tests_only_on_impl_lanes():
    state = _sample_state(deferred_lane_tests={"WP2": ["tests/test_api.py"], "WP8": ["tests/test_api.py"]})
    wp2_in = execution_core.ExecutionCore._worker_input(dict(state, lane=state["plan"]["workstreams"][1]))
    assert wp2_in["lane"]["gate_tests"] == []
    assert wp2_in["lane"]["deferred_tests"] == ["tests/test_api.py"]

    wp8_in = execution_core.ExecutionCore._worker_input(dict(state, lane=state["plan"]["workstreams"][4]))
    assert "tests/test_api.py" in wp8_in["lane"]["gate_tests"]


# ---------------------------------------------------------------------------
# 3. Sandbox ephemeral artifacts & test-environment self-healing
# ---------------------------------------------------------------------------

def test_sandbox_clean_ephemeral_and_dirty_status_ignore_coverage_and_wal(tmp_path):
    box = sandbox.Sandbox(tmp_path / "repo")
    box.initialize()
    box.write_files([dict(path="app/main.py", content="def hello():\n    return 'ok'\n")], ["app/main.py"])
    box.commit("init")

    # Drop transient artifacts (including binary .coverage, pytest temp dirs, sqlite WAL files, pycache).
    (box.root / ".coverage").write_bytes(b"SQLite format 3\x00binary")
    (box.root / ".coverage.worker.1").write_bytes(b"binary")
    (box.root / ".pytest-tmp-abc").mkdir()
    (box.root / ".pytest-tmp-abc" / "tmp.txt").write_text("x", encoding="utf8")
    (box.root / "app.db-wal").write_bytes(b"wal")
    (box.root / "app.db-shm").write_bytes(b"shm")
    (box.root / "__pycache__").mkdir()
    (box.root / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"pyc")

    # diff() must never include ephemeral binary files like .coverage.
    diffs = box.diff()
    assert not any(d["file_path"].startswith(".coverage") for d in diffs)
    assert diffs == []

    # dirty_status() must clean ephemeral artifacts and report clean workspace.
    assert box.dirty_status() == ""
    assert not (box.root / ".coverage").exists()
    assert not (box.root / ".pytest-tmp-abc").exists()

    # Worktree must also inherit excludes and stay clean after ephemeral noise.
    wt = box.worktree("WP2")
    (wt.root / ".coverage").write_bytes(b"SQLite format 3\x00")
    assert wt.diff() == []
    assert wt.dirty_status() == ""

    # Real source modification MUST still be reported as dirty!
    (wt.root / "app/main.py").write_text("def hello():\n    return 'changed'\n", encoding="utf8")
    assert "app/main.py" in wt.dirty_status()


def test_sandbox_run_isolates_coverage_and_heals_env_failure(tmp_path, monkeypatch):
    box = sandbox.Sandbox(tmp_path / "proj")
    box.initialize()
    box.write_files(
        [
            dict(path="app/__init__.py", content=""),
            dict(path="app/calc.py", content="def add(a, b):\n    return a + b\n"),
            dict(path="tests/test_calc.py", content="from app.calc import add\ndef test_add():\n    assert add(1, 2) == 3\n"),
        ],
        ["app/__init__.py", "app/calc.py", "tests/test_calc.py"],
    )
    box.commit("init")

    # Verify _diagnose_env_failure classifications.
    assert sandbox._diagnose_env_failure(
        ["python", "-m", "pytest"],
        dict(exit_code=4, stderr="ERROR: unrecognized arguments: --cov=app", stdout=""),
    )["kind"] == "pytest_cov_unrecognized"
    assert sandbox._diagnose_env_failure(
        ["python", "-m", "pytest"],
        dict(exit_code=1, stderr="coverage.exceptions.DataError: Couldn't use data file '.execution-metrics/coverage'", stdout=""),
    )["kind"] == "coverage_data_corrupted"
    assert sandbox._diagnose_env_failure(
        ["python", "-m", "pytest"],
        dict(exit_code=1, stderr="PermissionError: [WinError 5] Access is denied: '.pytest_cache/v'", stdout=""),
    )["kind"] == "stale_temp_or_cache"

    # Simulate a corrupted coverage data failure on the first execution that heals on the retry.
    events = []
    real_spawn = box.spawn
    calls = {"n": 0}

    class _FailProc:
        returncode = 1
        pid = 0
        def __init__(self):
            import io
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"coverage.exceptions.DataError: Couldn't use data file '.execution-metrics/coverage'\n")
        def poll(self):
            return self.returncode
        def wait(self, timeout=None):
            return self.returncode

    def flaky_spawn(args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FailProc()
        return real_spawn(args, **kwargs)

    monkeypatch.setattr(box, "spawn", flaky_spawn)
    res = box.run("python -m pytest -q tests/test_calc.py", timeout=30,
                  emit=lambda kind, data: events.append((kind, data)), measure_coverage=True)
    assert calls["n"] == 2
    assert res["exit_code"] == 0
    assert res["passed"] == 1
    assert res.get("env_healed", {}).get("kind") == "coverage_data_corrupted"
    assert any(k == "platform.env_healed" for k, _ in events)
    assert not (box.root / ".coverage").exists()
    assert box.dirty_status() == ""


def test_qa_incremental_blocks_urlopen_status_code_bug_before_freeze():
    broken = (
        "import urllib.request\n"
        "def test_ac_static():\n"
        "    with urllib.request.urlopen('http://127.0.0.1:8000/') as resp:\n"
        "        assert resp.status_code == 200\n"
    )
    feedback = qa_incremental.syntax_feedback("tests/test_static.py", broken, 0)
    assert "status_code" in feedback and ".status" in feedback

    good_urllib = (
        "import urllib.request\n"
        "def test_ac_static():\n"
        "    with urllib.request.urlopen('http://127.0.0.1:8000/') as resp:\n"
        "        assert resp.status == 200\n"
    )
    assert qa_incremental.syntax_feedback("tests/test_static.py", good_urllib, 0) == ""

    good_httpx = (
        "def test_ac_api(client):\n"
        "    resp = client.get('/')\n"
        "    assert resp.status_code == 200\n"
    )
    assert qa_incremental.syntax_feedback("tests/test_api.py", good_httpx, 0) == ""


def test_qa_incremental_blocks_webgl2renderer_and_pytest_fail_placeholder():
    bad_three = (
        "def test_ac_flow_01_1(client):\n"
        "    body = client.get('/static/js/viewport.js').content\n"
        "    assert b'WebGL2Renderer' in body\n"
    )
    fb = qa_incremental.syntax_feedback("tests/smoke/test_r1.py", bad_three, 0)
    assert "WebGL2Renderer" in fb and "WebGLRenderer" in fb

    good_three = (
        "def test_ac_flow_01_1(client):\n"
        "    body = client.get('/static/js/viewport.js').content\n"
        "    assert b'WebGLRenderer' in body\n"
    )
    assert qa_incremental.syntax_feedback("tests/smoke/test_r1.py", good_three, 0) == ""

    bad_placeholder = (
        "import pytest\n"
        "def test_required_acceptance_functions_are_not_defined_here():\n"
        "    pytest.fail('missing')\n"
    )
    fb2 = qa_incremental.syntax_feedback("tests/test_plan.py", bad_placeholder, 0)
    assert "pytest.fail" in fb2


def test_detect_qa_harness_defects_and_subdir_qa_candidate():
    state = _sample_state()
    state["options"]["baseline"]["files"]["tests/smoke/test_r1_workspace.py"] = "h_smoke"
    state["options"]["baseline"]["files"]["tests/test_plan_recovery.py"] = "h_rec"
    files = {
        "app/auth_context.py": "def resolve(request):\n    ctx = request.scope.get('auth_context')\n",
        "tests/smoke/test_r1_workspace.py": (
            "def test_ac_flow_01_1():\n"
            "    assert b'WebGL2Renderer' in body\n"
            "def test_ac_flow_11_1(page):\n"
            "    page.get_by_role('button', name='家具').click()\n"
        ),
        "tests/test_plan_recovery.py": (
            "def test_ac_flow_14_6():\n"
            "    cmd = ['python', '-m', 'uvicorn', 'app.main:app']\n"
            "    assert resp.status == 201\n"
        ),
    }
    facts = dict(
        checks=[dict(
            lane="WP7",
            stdout=(
                "FAILED tests/smoke/test_r1_workspace.py::test_ac_flow_01_1 - assert b'WebGL2Renderer' in body\n"
                "FAILED tests/test_plan_recovery.py::test_ac_flow_14_6 - assert 401 == 201\n"
                "TimeoutError: waiting for get_by_role(\"button\", name=\"家具\")\n"
            ),
            stderr="",
        )],
        original_failures=[],
    )
    defects = autonomy.detect_qa_harness_defects(state, {}, files, facts)
    kinds = {d["kind"] for d in defects}
    assert "nonexistent_api_assertion" in kinds
    assert "bare_uvicorn_auth_contradiction" in kinds
    assert "ui_selector_mismatch" in kinds

    # Verify autonomy.candidate accepts subdirectory frozen test paths like tests/smoke/test_*.py.
    proposal = autonomy.candidate(state, files, dict(
        edits=[dict(
            path="tests/smoke/test_r1_workspace.py",
            old="assert b'WebGL2Renderer' in body",
            new="assert b'WebGLRenderer' in body",
        )]
    ))
    assert "tests/smoke/test_r1_workspace.py" in proposal["tests"]
    assert "WebGLRenderer" in proposal["tests"]["tests/smoke/test_r1_workspace.py"]


def test_extract_readonly_ui_contract_from_frozen_tests(tmp_path):
    test_dir = tmp_path / "tests" / "smoke"
    test_dir.mkdir(parents=True)
    (test_dir / "test_ui.py").write_text(
        "def test_ac_ui(page):\n"
        "    page.goto('/static/index.html')\n"
        "    page.get_by_role('button', name='家具').click()\n"
        "    page.get_by_label('X 位置').fill('1.5')\n"
        "    page.locator('[data-furniture-id]').first.click()\n"
        "    assert page.get_by_text('主灯：关闭，0%').is_visible()\n"
        "    s = page.evaluate('() => window.planState && window.innerWidth')\n"
        "    url = '/static/js/viewport.js'\n",
        encoding="utf8",
    )
    contract = execution_core._extract_readonly_ui_contract(
        tmp_path, {"tests/smoke/test_ui.py": "hash1"}
    )
    assert "button:家具" in contract["roles"]
    assert "X 位置" in contract["labels"]
    assert "[data-furniture-id]" in contract["selectors"]
    assert "主灯：关闭，0%" in contract["texts"]
    assert "planState" in contract["window_globals"]
    assert "innerWidth" not in contract["window_globals"]
    assert "/static/js/viewport.js" in contract["static_assets"]
