"""Reduced offline replay of RUN-2a666a98a6e9. Events retain their original sequence numbers."""
import json
from pathlib import Path

from backend.studio import autonomy, execution_core as core, qa_incremental as qa
from backend.studio.sandbox import Sandbox


CASE = json.loads((Path(__file__).parent / "fixtures/run_2a66.json").read_text("utf8"))


def state():
    plan = dict(tasks=[dict(id=k, kind=v[0], target_files=v[1], test_files=v[2])
                       for k, v in CASE["tasks"].items()],
                workstreams=[dict(id=k, task_ids=v) for k, v in CASE["lanes"].items()])
    tests = {p: "frozen" for t in plan["tasks"] for p in t["test_files"]}
    return dict(plan=plan, run_id=CASE["run"], constraints=[],
                design=dict(target_stack=dict(backend="fastapi")),
                options=dict(qa_budget=3, max_retries=2, baseline=dict(files=tests),
                             deferred_ui={p: dict(pending=["ui"]) for p in CASE["deferred"]}))


def test_real_failures_reach_superagent_after_patch_rejections():
    lanes = {}
    for key in ("WP2", "WP3"):
        original = latest = patches = None
        for seq, lane, rc, passed, failed, cov, stderr, lines in CASE["events"]:
            if key != lane:
                continue
            report = dict(exit_code=rc, passed=passed, failed=failed, coverage=cov,
                          stderr=stderr, stdout="\n".join(lines))
            summary, original, latest, patches = core._preserve_original_failure(
                report, original, latest, patches, attempt=seq)
        lanes[key] = dict(status="awaiting_approval", tasks=[dict(test_summary=summary)])
    facts = autonomy.evidence(state(), lanes, {}, "")
    assert "Could not determine home directory" in str(facts)
    assert "app.main" in str(facts) and "live_http_smoke" in str(facts)
    assert {x["lane"] for x in facts["checks"]} == {"WP2", "WP3"}
    assert all(x["patch_errors"] for x in facts["checks"])
    deps = {k: set(v) for k, v in CASE["deps"].items()}
    reschedule = autonomy.detect_reschedule_plan(state(), lanes, deps, facts)
    assert ["WP3", "WP2"] in reschedule["add_deps"]
    assert ["WP2", "WP3"] not in reschedule["add_deps"]


def test_mixed_lanes_wait_for_browser_producers_and_keep_unit_checks():
    s = state()
    deps = {k: set(v) for k, v in CASE["deps"].items()}
    verify = qa.dependencies(s["plan"], deps, s["options"]["deferred_ui"])
    # The old predicate considered the UI ready with furniture and devices still missing.
    merged = {"WP1","WP2","WP3","WP5"}
    assert all(deps[k] <= merged for k in verify)
    assert not qa.browser_ready(s["plan"], deps, verify, merged)
    assert qa.browser_ready(s["plan"], deps, verify, set(deps) - {"WP8"})
    for w in s["plan"]["workstreams"]:
        if w["id"] not in verify:
            continue
        lane = core.ExecutionCore._worker_input(dict(s, lane=w))["lane"]
        assert lane["deferred"] and not lane["gate_tests"]
        assert lane["deferred_tests"]
    s["plan"]["tasks"][4]["test_files"] = ["tests/test_math.py", "tests/smoke/test_r1_workspace.py"]
    data = dict(s, lane=s["plan"]["workstreams"][2])
    assert core.ExecutionCore._worker_input(data)["lane"]["gate_tests"] == ["tests/test_math.py"]


def test_nested_coverage_and_path_home_in_isolated_pytest(tmp_path):
    box = Sandbox(tmp_path)
    box.initialize()
    (tmp_path / "app").mkdir()
    (tmp_path / "app/config.py").write_text("from pathlib import Path\nDEFAULT_APP_DATA_DIR = Path.home() / '.studio'\n")
    (tmp_path / "test_home.py").write_text(
        "import os, sys, subprocess\nfrom app.config import DEFAULT_APP_DATA_DIR\n"
        "def test_home():\n"
        "    assert DEFAULT_APP_DATA_DIR.parent.is_dir()\n"
        "    assert str(DEFAULT_APP_DATA_DIR.parent) == os.environ['USERPROFILE'] == os.environ['HOME']\n"
        "    assert os.path.basename(os.environ['COVERAGE_FILE']) != 'coverage'\n"
        "    subprocess.run([sys.executable,'-m','coverage','run','app/config.py'],check=True)\n")
    result = box.run("python -m pytest -q test_home.py", 30, measure_coverage=True)
    assert result["exit_code"] == 0 and result["coverage"] == 100, result
    assert not (tmp_path / ".coverage").exists()


def test_smoke_process_also_supports_import_time_home(tmp_path):
    from backend.studio.smoke_runner import run_smoke
    (tmp_path / "app").mkdir()
    (tmp_path / "app/__init__.py").touch()
    (tmp_path / "app/main.py").write_text(
        "from pathlib import Path\nfrom fastapi import FastAPI\n"
        "assert Path.home().is_dir()\napp = FastAPI()\n")
    assert run_smoke(Sandbox(tmp_path), [], 15) == []


def test_cache_cleanup_keeps_tracked_source(tmp_path):
    box = Sandbox(tmp_path)
    box.initialize()
    source = tmp_path / "htmlcov" / "keep.py"
    source.parent.mkdir()
    source.write_text("value = 1")
    box.git("add", "-f", "htmlcov/keep.py")
    box.git("commit", "-m", "tracked fixture")
    box.clean_ephemeral()
    assert source.is_file()
