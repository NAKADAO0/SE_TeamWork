"""Local Python business scenarios run real, independently pinned pytest files."""
import hashlib
import json
from pathlib import Path

import pytest

from backend.studio import acceptance, blueprint, runners
from backend.studio.sandbox import Sandbox


def fixture(tmp_path, test, **override):
    app, spec = "cli/counter.py", "cli/tests/test_counter_behavior.py"
    body = "import sys\nif __name__ == '__main__': print(int(sys.argv[1]) + 1)\n"
    root = Sandbox(tmp_path / "repo")
    root.initialize()
    files = {app: body, spec: test,
             "cli/tests/test_unrelated.py": "def test_unrelated(): assert True\n"}
    root.write_files([{"path": p, "content": content} for p, content in files.items()], files)
    root.commit("fixture source and independent QA")
    raw = dict(schema_version=2, components=[dict(id="counter", root="cli", adapter="python.pytest")],
               requirements=[dict(id="R1", scenarios=["S-COUNT"])],
               scenarios=[dict(id="S-COUNT", driver="pytest", targets=["counter"], spec=spec)],
               profiles={"local": {"required": []}})
    raw.update(override)
    design = dict(engineering_v2=raw, repo_layout=[
        dict(path=p, role="backend" if p == app else "test") for p in files])
    plan = blueprint.compile_design(design)
    opts = {"timeout": 12, "acceptance_digest": "frozen-acceptance",
            "baseline": dict(acceptance.standard(design), files={spec: acceptance.fingerprint(test)})}
    acceptance.bind_pytest_files(root.root, opts)
    return root, design, plan, opts, spec


TEST_SCRIPT = """import subprocess, sys
from pathlib import Path

def test_count_business_case():
    result = subprocess.run([sys.executable, str(Path.cwd() / "counter.py"), "4"],
                            timeout=5, capture_output=True, check=True, text=True)
    assert result.stdout.strip() == "5"
"""


def test_registered_real_cli_without_fake_http_and_only_exact_frozen_qa(tmp_path):
    root, design, plan, opts, spec = fixture(tmp_path, TEST_SCRIPT)
    assert not plan["blockers"]
    report = runners.execute(root, design, plan, opts, tmp_path / "leases")
    assert report["passed"], report["test_summary"]
    assert report["ports"] == []
    row = next(c for c in report["checks"] if c["check_id"] == "S-COUNT")
    evidence = row["evidence"]
    assert evidence["passed"] == 1 and evidence["failed"] == 0 and evidence["skipped"] == 0
    assert evidence["passed_cases"][0].endswith("::test_count_business_case")
    assert evidence["spec"] == spec and evidence["qa_sha256"] == hashlib.sha256(TEST_SCRIPT.encode()).hexdigest()
    assert evidence["frozen_fingerprint"] == opts["baseline"]["files"][spec]
    assert {r["check_id"] for r in report["checks"]} == {"S-COUNT", "counter.build"}
    assert report["commit_sha"] == root.git("rev-parse", "HEAD") and not root.git("status", "--porcelain")
    assert runners.verify_binding(report, report["commit_sha"], opts["acceptance_digest"])
    assert report["cleanup"] and not list((tmp_path / "leases").iterdir())


@pytest.mark.parametrize("script", ["def test_wrong(): assert 3 == 4\n",
                                    "import pytest\ndef test_gap(): pytest.skip('pending')\n",
                                    "def helper(): return 123\n"])
def test_skipped_failing_or_empty_cannot_fall_back_to_unrelated_passing_test(tmp_path, script):
    root, design, plan, opts, _ = fixture(tmp_path, script)
    report = runners.execute(root, design, plan, opts, tmp_path / "leases")
    assert not report["passed"] and report["cleanup"]
    assert {r["check_id"]: r["status"] for r in report["checks"]} == {
        "S-COUNT": "failed", "counter.build": "passed"}
    assert not any(i["passed"] for i in report["smoke_scenarios"])


@pytest.mark.parametrize("hashes", [{}, {"cli/tests/test_counter_behavior.py": "changed"}])
def test_missing_or_changed_frozen_source_fails_closed(tmp_path, hashes):
    root, design, plan, opts, spec = fixture(tmp_path, TEST_SCRIPT)
    opts["baseline"]["files"] = hashes
    result = runners.execute(root, design, plan, opts, tmp_path / "leases")
    assert not result["passed"] and "冻结指纹" in result["test_summary"]["stderr"]


@pytest.mark.parametrize("change", [
    {"targets": ["other"]}, {"targets": ["counter", "other"]},
    {"spec": "cli/tests/case.json"}, {"spec": "../tests/case.py"},
    {"spec": "other/test_counter.py"}, {"mode": "mock"},
])
def test_wrong_owner_adapter_path_or_mode_rejected(tmp_path, change):
    _, design, _, _, _ = fixture(tmp_path, TEST_SCRIPT)
    raw = design["engineering_v2"]
    raw["components"].append(dict(id="other", root="other", adapter="web.node"))
    raw["scenarios"][0].update(change)
    with pytest.raises(ValueError):
        blueprint.compile_engineering(raw)


def test_same_file_cannot_double_count_different_scenarios(tmp_path):
    _, design, _, _, _ = fixture(tmp_path, TEST_SCRIPT)
    raw = design["engineering_v2"]
    raw["scenarios"].append(dict(raw["scenarios"][0], id="S-ALSO"))
    with pytest.raises(ValueError, match="重复"):
        blueprint.compile_engineering(raw)


def test_check_does_not_relax_contract_or_http_health_gate(tmp_path):
    _, design, _, _, spec = fixture(tmp_path, TEST_SCRIPT)
    raw = design["engineering_v2"]
    raw.update(contracts=[dict(id="ORDER", kind="openapi", source="cli/contract.json", version=1)])
    raw["components"][0]["provides"] = ["ORDER"]
    raw["scenarios"][0]["contracts"] = ["ORDER"]
    with pytest.raises(ValueError, match="HTTP"):
        blueprint.compile_engineering(raw)
    raw["scenarios"][0].update(driver="http", spec="cli/case.json")
    assert any("健康路径" in b for b in blueprint.compile_design(design)["blockers"])


def test_qa_writes_real_python_for_pytest_spec_and_rejects_json_then_recovers(tmp_path, monkeypatch):
    from backend.studio import qa_checks
    from backend.studio.codegen import module_coder

    _, design, _, _, spec = fixture(tmp_path, TEST_SCRIPT)
    design["target_stack"] = {"backend": "python-cli", "language": "python", "test_command": "python -m pytest -q"}
    design["repo_layout"] = [row for row in design["repo_layout"] if row["path"] == spec]
    calls = []
    def fake(conversation, provider, on_usage):
        calls.append((conversation[0]["content"], conversation[-1]["content"]))
        content = '{"S-COUNT":[{"status":200}]}' if len(calls) == 1 else TEST_SCRIPT
        return {"summary": "business test", "files": [{"path": spec, "content": content}]}
    monkeypatch.setattr(module_coder, "generate", fake)
    generated = qa_checks.prepare_tests(None, design, {}, {}, None)
    assert generated == [{"path": spec, "content": TEST_SCRIPT}]
    assert len(calls) == 2 and "driver=pytest" in calls[0][0] and "不能是 JSON" in calls[1][1]
    with pytest.raises(ValueError, match="断言"):
        qa_checks.validate_pytest_scenario("def test_main(): assert 1==1")
    with pytest.raises(ValueError, match="可解析"):
        qa_checks.validate_pytest_scenario("def test_main(")


def test_python_program_cannot_double_as_json_scenario(tmp_path):
    _, design, _, _, spec = fixture(tmp_path, TEST_SCRIPT)
    raw = design["engineering_v2"]
    raw["scenarios"].append(dict(id="S-HTTP", driver="http", targets=["counter"], spec=spec))
    with pytest.raises(ValueError, match="同一测试文件"):
        blueprint.compile_engineering(raw)


def test_binding_rejects_missing_or_mismatched_pytest_proof(tmp_path):
    from copy import deepcopy
    root, design, plan, opts, spec = fixture(tmp_path, TEST_SCRIPT)
    original = runners.execute(root, design, plan, opts, tmp_path / "leases")
    assert original["passed"], original
    assert original["test_summary"]["passed_cases"] == ["test_counter_behavior::test_count_business_case"]
    for change in [{"spec": "different.py"}, {"qa_sha256": "0"*64}, {"frozen_fingerprint": None},
                   {"passed": 0}, {"passed": True}, {"skipped": 1}, {"failed": 1},
                   {"passed_cases": ["different::test_passing_but_wrong"]},
                   {"passed_cases": []}]:
        invalid = deepcopy(original)
        row = next(c for c in invalid["checks"] if c["driver"] == "pytest")
        row["evidence"].update(change)
        assert not acceptance.valid_evidence(invalid, invalid["commit_sha"], opts["acceptance_digest"]), change
    for change in [{"evidence": None}, {"driver": "http"}, {"targets": ["other"]}]:
        invalid = deepcopy(original)
        next(c for c in invalid["checks"] if c["driver"] == "pytest").update(change)
        assert not runners.verify_binding(invalid, invalid["commit_sha"], opts["acceptance_digest"])
    frozen = deepcopy(opts)
    acceptance.bind_pytest_files(root.root, opts)
    assert frozen == opts


def test_v3_architecture_matrix_binds_all_design_inputs_without_legacy_drift():
    from backend.studio import contract_gate as gate
    from copy import deepcopy
    draft = {"spec": {}, "summary": "架构", "decisions": [], "architecture": {"modules": ["cart"]},
             "logical_design": {"states": ["draft"]}, "execution_design": {"profile": "local"}}
    assert list(gate.artifact("architecture", draft)) == ["spec", "summary", "decisions"]
    old = gate.fingerprint(gate.artifact("architecture", dict(draft, design_version=3)))
    for key in ("architecture", "logical_design", "execution_design"):
        changed = deepcopy(draft)
        changed[key].update(reviewed=False)
        assert old != gate.fingerprint(gate.artifact("architecture", dict(changed, design_version=3)))
