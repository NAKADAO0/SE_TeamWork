import json
from pathlib import Path

import pytest
from backend.studio.codegen.module_coder import CodeOutput
from backend.studio.codegen.policy import project_policy, check_files_against_policy
from backend.studio.sandbox import Sandbox

OMS = Path("examples/enterprise-supply-chain-oms")


def test_provider_metadata_does_not_discard_good_source():
    data = CodeOutput.model_validate({"files": [{"path": "x.py", "content": "x=1", "summary": "ok"}]})
    assert data.summary
    with pytest.raises(ValueError):
        CodeOutput.model_validate({"files": [{"path": "x.py", "content": "x=1"}] * 2})


def test_external_coverage_assertion_runs_after_real_cases(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app/__init__.py").touch()
    (tmp_path / "app/value.py").write_text(
        "def value(flag):\n    if flag:\n        return 1\n    return 2\n"
    )
    (tmp_path / "tests/test_a_coverage_gate.py").write_text(
        "import os\nimport coverage\nfrom pathlib import Path\n"
        "def test_fastapi_branch_coverage_gate():\n"
        "    path = Path(os.environ['COVERAGE_FILE'])\n"
        "    assert path.is_file()\n"
        "    measured = coverage.Coverage(data_file=str(path), config_file=False)\n"
        "    measured.load()\n"
        "    assert measured.get_data().has_arcs()\n"
        "    assert measured.report() == 100\n"
    )
    (tmp_path / "tests/test_z_value.py").write_text(
        "from app.value import value\n"
        "def test_value():\n    assert value(True) == 1\n    assert value(False) == 2\n"
    )

    result = Sandbox(tmp_path).run("python -m pytest -q", 30, measure_coverage=True)

    assert result["exit_code"] == 0, result
    assert result["passed"] == 2 and result["failed"] == 0 and result["skipped"] == 0
    assert result["coverage"] == 100


def test_no_weakening_and_contract_changes_are_detected(tmp_path):
    design = {"target_stack": {"backend": "fastapi"}, "api_contracts": [{"path": "/a"}]}
    policy = project_policy(design, overrides={"detailed_rules": [
        dict(rule_id="PY-QA-WEAK-01", enabled=False, severity="warning")
    ]})
    (tmp_path / "test_x.py").write_text("def test_empty(): assert True\n")
    errors = check_files_against_policy(tmp_path, ["test_x.py"], policy)
    assert any(e["severity"] == "error" for e in errors)
    assert policy["digest"] != project_policy(dict(design, api_contracts=[{"path": "/b"}]))["digest"]


def test_web_search_is_configuration_only():
    from backend.studio.codegen.policy import validate_rule_overrides
    with pytest.raises(ValueError):
        validate_rule_overrides({"web_search": {"enabled": True}})
    cfg = validate_rule_overrides({"web_search": {"mode": "force", "max_keyword": 2}})
    pol = project_policy({}, overrides=cfg)
    assert pol["web_search"]["enabled"] is False and pol["web_search"]["max_keyword"] == 2
    assert pol["digest"] != project_policy({})["digest"]


def test_skip_cannot_be_green(tmp_path):
    (tmp_path / "test_value.py").write_text(
        "import pytest\ndef test_one(): assert 2+2 == 4\n@pytest.mark.skip\ndef test_two(): assert False\n")
    result = Sandbox(tmp_path).run("python -m pytest -q", measure_coverage=True)
    assert result["exit_code"] != 0 and result["skipped"] == 1


def test_missing_lines_are_actionable_and_patch_does_not_edit_qa(tmp_path):
    from backend.studio.acceptance import assess
    (tmp_path / "app").mkdir()
    (tmp_path / "app/value.py").write_text("def value(n):\n    if n:\n        return n\n    return 0\n")
    (tmp_path / "test_value.py").write_text("from app.value import value\ndef test_value(): assert value(3)==3\n")
    r = Sandbox(tmp_path).run("python -m pytest -q", measure_coverage=True)
    assert not assess(r, {"coverage_threshold": 90})
    assert "app/value.py" in r["stderr"] and 4 in r["missing_lines"]["app/value.py"]


def test_independent_qa_before_generation(tmp_path):
    from backend.studio.qa_checks import prepare_tests
    calls = []

    class Provider:
        def complete(self, conversation):
            calls.append(conversation[0]['content'])
            return json.dumps(dict(files=[dict(path="tests/test_api.py",
                                 content="def test_value(): assert len([1])==1")]))

    d = dict(target_stack=dict(backend="fastapi"), repo_layout=[dict(path="tests/test_api.py", role="test")])
    tests = prepare_tests(Provider(), d, {}, project_policy(d), lambda _: None)
    assert len(tests) == 1 and "QA" in calls[0] and tests[0]["path"] == "tests/test_api.py"


def test_same_gate_two_providers_and_disabled_recovery(tmp_path):
    from backend.studio.execution_core import ExecutionCore
    from test_execution_core import blueprint, FakeModel

    class Provider(FakeModel):
        def __init__(self, value):
            super().__init__()
            self.value = value
            self.roles = []

        def complete(self, messages):
            task = json.loads(messages[1]["content"])["task"]
            self.roles.append(task["id"])
            if task["id"] == "QA":
                return json.dumps({"files": [dict(path="tests/test_value.py", content=(
                    "from app.value import value\nfrom app.main import health\n"
                    "def test_value(): assert value() == 42 and health()['ok']\n"))]})
            if task["id"] == "WP1":
                assert task["allowed_files"] == ["app/value.py"]
                return json.dumps({"files": [dict(path="app/value.py", content=f"def value(): return {self.value}\n")]})
            return super().complete(messages)

    d, p = blueprint()
    d["target_stack"]["backend"] = "fastapi"
    digests = []
    for value in (42, 43):
        provider = Provider(value)
        engine = ExecutionCore(tmp_path / str(value) / "state", provider)
        try:
            state = engine.execute("RUN-CHECK", d, p, {"max_retries": 0})
            assert provider.roles[:3] == ["BP-CONTRACT", "QA", "WP1"]
            assert state["status"] == ("complete" if value == 42 else "awaiting_approval")
            digests.append(state["options"]["acceptance_digest"])
        finally:
            engine.close()
    assert len(set(digests)) == 1


def test_replay_rejects_unplanned_files_before_running(tmp_path):
    import zipfile
    from tools.verify_acceptance import recheck
    candidate = tmp_path / "candidate.zip"
    with zipfile.ZipFile(candidate, "w") as package:
        package.writestr("../unexpected.py", "raise RuntimeError")
    result = recheck(candidate, {"repo_layout": []}, {"acceptance_digest": "demo"})
    assert not result["passed"] and "文件清单" in result["error"]


def test_repair_gets_actual_dependency_error():
    from backend.studio.codegen.reflector import reflect
    result = reflect({"exit_code": 1, "stdout": 'HTTP 422 "loc":["body"] Field required'}, [])
    assert "Depends" in result["instruction"]


def test_frozen_case_rejects_modified_file_and_false_coverage(tmp_path):
    from backend.studio.acceptance import assets, assess, freeze, inspect_files
    d = json.loads((OMS / "detailed-design.json").read_text("utf8"))
    plan = json.loads((OMS / "acceptance-plan.json").read_text("utf8"))
    options = {}
    freeze(d, plan, options)
    _, files = assets(d)
    box = Sandbox(tmp_path)
    box.write_files([dict(path=p, content=c) for p, c in files.items()], list(files))
    assert not inspect_files(tmp_path, d, options, final=False)
    (tmp_path / "tests/test_orders.py").write_text("def test_bypass(): assert True\n")
    assert any("test_orders" in e for e in inspect_files(tmp_path, d, options, final=False))
    assert not assess(dict(exit_code=0, passed=1, coverage=100), options)
    with pytest.raises(ValueError):
        freeze(d, plan, dict(verify_command="python -m pytest tests/test_auth.py"))


def test_frozen_oms_requires_all_cases_and_coverage(tmp_path):
    from backend.studio.acceptance import freeze, assess, inspect_files
    d = json.loads((OMS / "detailed-design.json").read_text("utf8"))
    options = {"coverage_threshold": 1}
    freeze(d, {}, options)
    assert options["coverage_threshold"] >= 80
    assert len(options["baseline"]["cases"]) >= 10
    assert inspect_files(tmp_path, d, options)
    result = dict(exit_code=0, passed=1, failed=0, coverage=99, coverage_source="coverage.py")
    assert not assess(result, options, final=True)
    assert "REQ-OMS" in result["stderr"]
    options["project_policy"]["test_matrix"].clear()
    with pytest.raises(ValueError):
        freeze(d, {}, options)
