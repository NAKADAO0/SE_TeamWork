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
            "baseline": {"required": plan["required"], "files": {spec: acceptance.fingerprint(test)}}}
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
