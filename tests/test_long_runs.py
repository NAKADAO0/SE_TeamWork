import pytest

from backend.studio import iterations
from backend.studio.execution_core import ExecutionCore
from tools.verify_component_example import FixtureProvider, example


def test_transitive_contract_impact():
    design, plan = example()
    for task in plan["tasks"]:
        task["depends_on"] = []
    delta = iterations.delta_for(plan, design, ["service/main.py"])
    assert "implement-web" in delta["regression"]
    assert "WP11" in delta["checks"]
    spec = design["engineering_v2"]
    spec["components"][1]["requires"] = ["db"]
    spec["components"][1]["consumes"] = []
    assert "implement-web" in iterations.affected_tasks(
        plan, design, ["service/schema.sql"]
    )
    assert len(iterations.affected_tasks(plan, design, ["unknown"])) == len(
        plan["tasks"]
    )


def test_invalid_milestone_rejected(tmp_path, component_tools):
    design, plan = example()
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        with pytest.raises(ValueError, match="里程碑"):
            engine.execute(
                "bad",
                design,
                plan,
                dict(milestones=[dict(id="x", lanes=["bad"], checks=[])]),
            )
    finally:
        engine.close()


def test_budget_pause_and_resume(tmp_path, component_tools):
    design, plan = example()
    opts = dict(
        run_budget=dict(calls=1),
        timeout=60,
        token_budget=16000,
        recovery=True,
        milestones=[
            dict(id="api", lanes=["WP10"], checks=["service.verify"]),
            dict(id="ui", lanes=["WP11", "WP20"], checks=[]),
        ],
    )
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        result = engine.execute("resume", design, plan, opts)
        assert result["status"] == "paused"
        assert result["budget_stop"]["calls"] == 1
    finally:
        engine.close()
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        partial = engine.execute("resume", options=dict(run_budget=dict(calls=5)))
        assert partial["status"] == "paused"
        (first,) = partial["regressions"]
        assert first["id"] == "api"
    finally:
        engine.close()
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        result = engine.execute("resume", options=dict(run_budget=dict(calls=40)))
        assert result["regressions"][0] == first
        assert (
            sum(
                t["lane"] == "WP10" and t["step"] == "generate"
                for t in result["task_steps"]
            )
            == 1
        )
        assert result["status"] == "complete", result["report"]["test_summary"][
            "stderr"
        ]
        assert [r["id"] for r in result["regressions"]] == ["api", "ui"]
        assert result["regressions"][0]["required"] == [
            "service.build",
            "service.verify",
        ]
        assert len(result["report"]["checks"]) == 6
    finally:
        engine.close()


def test_additive_change_bound_to_commit_and_consumer(tmp_path):
    import json

    from backend.studio.contracts import Registry

    design, plan = example()
    for task in plan["tasks"]:
        task["depends_on"] = []
    api = tmp_path / "service/api.yaml"
    api.parent.mkdir()
    original = {
        "openapi": "3.0.0",
        "paths": {"/old": {"get": {"responses": {"200": {"description": "ok"}}}}},
    }
    api.write_text(json.dumps(original))
    registry = Registry(design["engineering_v2"], tmp_path)
    extra = {"/new": original["paths"]["/old"]}
    change = iterations.proposal(
        plan, design, registry, "a", "availability", extra, "new"
    )
    assert change["version"] == 2
    assert "implement-web" in change["delta"]["tasks"]
    assert (
        change["digest"]
        != iterations.proposal(
            plan, design, registry, "b", "availability", extra, "new"
        )["digest"]
    )
    assert "/old" in json.loads(change["content"])["paths"]
    with pytest.raises(ValueError):
        iterations.proposal(
            plan, design, registry, "a", "availability", original["paths"], "new"
        )


def test_time_and_repair_windows():
    from backend.studio.long_runs import Exhausted, Window

    window = Window({"repairs": 1, "seconds": 5}, None)
    window.reserve("repairs")
    with pytest.raises(Exhausted):
        window.reserve("repairs")
    window.started -= 6
    with pytest.raises(Exhausted):
        window.reserve("calls")


def test_budget_checkpoint_skips_completed_outputs(tmp_path, component_tools):
    design, plan = example()
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        engine.execute(
            "tiny", design, plan, dict(run_budget=dict(calls=1), recovery=True)
        )
        second = engine.execute("tiny")
        assert second["status"] == "paused"
        with engine.db() as db:
            names = [
                row[0]
                for row in db.execute(
                    "SELECT json_extract(body,'$.node') FROM execution_events WHERE type='model.usage'"
                )
            ]
        assert names == ["BP-CONTRACT", "independent_qa"]
    finally:
        engine.close()


def test_routing():
    from backend.studio.long_runs import route_failure

    def route(reason):
        return route_failure(
            dict(
                test_summary=dict(stderr=reason),
                checks=[
                    dict(
                        status="failed",
                        targets=["ui"],
                        driver="browser",
                        check_id="click",
                    )
                ],
            )
        )

    assert route("契约不一致")["owner"] == "design"
    assert route("测试用例错误")["owner"] == "qa"
    assert route("playwright install")["owner"] == "environment"
    assert route("Missing visible text")["owners"] == ["ui"]


def test_qa_must_supply_actual_scenarios():
    from backend.studio import qa_checks

    checks = [dict(id="one", driver="http", targets=["app"], contracts=["api"])]
    for text in ["import pytest", "{}", '{"one":[]}']:
        with pytest.raises(ValueError, match="QA"):
            qa_checks.validate_specs(text, checks)


def test_readonly_review_gets_frozen_inputs(tmp_path):
    from backend.studio import recovery

    design, plan = example()
    path = "service/tests/test_main.py"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_text("assert True")
    lane = dict(tasks=[dict(test_files=[path], target_files=[])], allowed_files=[])
    state = dict(design=design, lane=lane, options=dict(iteration={}))
    assert recovery.review_inputs(state, tmp_path) == {path: "assert True"}


def test_frozen_input_rejects_drift(tmp_path, component_tools):
    design, plan = example()
    engine = ExecutionCore(tmp_path, FixtureProvider())
    try:
        engine.execute(
            "drift", design, plan, dict(run_budget=dict(calls=1), token_budget=16000)
        )
        with pytest.raises(ValueError, match="输入摘要"):
            engine.execute("drift", options=dict(token_budget=4000))
    finally:
        engine.close()


def test_repair_cannot_edit_previous_qa_or_other_components():
    from backend.studio.long_runs import repair_scope

    design, plan = example()
    state = dict(
        design=design,
        plan=plan,
        options=dict(baseline=dict(files={"service/api.yaml": "x"})),
        lanes={w["id"]: dict(status="merged") for w in plan["workstreams"]},
    )
    route = dict(owner="implementation", owners=["service"])
    assert repair_scope(state, route) == ["service/main.py"]
    assert not repair_scope(state, dict(route, owner="qa"))
    state["options"]["iteration"] = dict(delta=dict(files=["web/index.html"]))
    assert not repair_scope(state, route)


def test_browser_can_assert_visible_text_on_selected_element(tmp_path):
    import threading
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    from backend.studio.browser_check import main
    from backend.studio.runners import browser

    if not browser():
        pytest.skip("browser unavailable")
    pytest.importorskip("playwright")
    (tmp_path / "index.html").write_text('<p id="status">Ready</p>')
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            main(
                dict(
                    browser=browser(),
                    targets=dict(ui=f"http://127.0.0.1:{server.server_port}"),
                    steps=[
                        dict(op="open", target="ui"),
                        dict(op="expect", selector="#status", text="Ready", timeout=1),
                    ],
                )
            )
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def component_tools():
    from backend.studio.blueprint import compile_design

    blockers = compile_design(*example())["blockers"]
    if blockers:
        pytest.skip("local component tools unavailable: " + str(blockers))


def test_reviewed_repair_reruns_all_checks(tmp_path, component_tools):
    import json

    class Repair(FixtureProvider):
        def complete(self, messages):
            data = json.loads(messages[1]["content"])
            if "allowed" in data:
                assert "web/index.ts" in data["allowed"]
                return json.dumps(
                    dict(
                        edits=[
                            dict(
                                path="web/index.ts",
                                before='"dblclick"',
                                after='"click"',
                            )
                        ]
                    )
                )
            if "edits" in data:
                return json.dumps(
                    dict(passed=True, risk="normal", reason="restore original click")
                )
            return super().complete(messages)

    design, plan = example()
    engine = ExecutionCore(tmp_path, Repair(fault="button"))
    try:
        opts = dict(
            timeout=90,
            recovery=True,
            token_budget=16000,
            run_budget=dict(repairs=1, calls=30),
            milestones=[dict(id="release", lanes=["WP10", "WP11", "WP20"], checks=[])],
        )
        result = engine.execute("repair", design, plan, opts)
        assert result["status"] == "complete", result.get("report", {}).get(
            "test_summary"
        )
        assert len(result["report"]["checks"]) == 6
        assert any(x["kind"] == "patch_review" for x in result["recovery_log"])
        assert result["regressions"][0]["commit_sha"] == engine.workspace("repair").git(
            "rev-parse", "HEAD"
        )
    finally:
        engine.close()


def test_cumulative_execution_preserves_stage_order():
    from backend.studio.long_runs import ordered

    checks = [dict(check_id=k) for k in ("A", "B", "C")]
    stages = [dict(checks=["C"]), dict(checks=["B", "C"]), dict(checks=["A", "B", "C"])]
    assert [r["check_id"] for r in ordered(checks, stages)] == ["C", "B", "A"]
    assert ordered(checks, []) == checks


def test_implementation_review_gets_associated_scenario(tmp_path):
    from backend.studio.recovery import review_inputs

    design, plan = example()
    path = "web/tests/booking.yaml"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_text("frozen")
    lane = dict(
        tasks=[dict(component_id="web", test_files=[], target_files=["web/index.ts"])],
        allowed_files=["web/index.ts"],
    )
    state = dict(
        design=design, lane=lane, options=dict(baseline=dict(files={path: "digest"}))
    )
    assert review_inputs(state, tmp_path) == {path: "frozen"}
