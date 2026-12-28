"""Focused boundary tests; fake child transport is not a true Codex model run."""
import pytest
from pathlib import Path

from backend.studio import codex_worker as worker
from backend.studio.acceptance import fingerprint
from backend.studio.execution_api import ExecuteBody
from test_recovery import engine


def setup_case(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("WF_CODEX_WORKSPACE", "1")
    monkeypatch.setattr(worker, "isolation_available", lambda: True)
    engine.bind_directory("codex-test", tmp_path)
    box = engine.workspace("codex-test")
    box.initialize()
    box.root.joinpath("test_sum.py").write_text("def test_hidden(): assert True\n", "utf8")
    box.root.joinpath("reference.py").write_text("VALUE=5\n", "utf8")
    box.commit("initial")
    options = dict(recovery=True, coding_worker=worker.BACKEND, acceptance_digest="a" * 64,
                   baseline={"files": {"test_sum.py": fingerprint("def test_hidden(): assert True\n")}},
                   project_policy={"status": "frozen"},
                   lane_config={"WP77": {"coding_worker": worker.BACKEND}})
    worker.freeze_options(options)
    state = dict(run_id="codex-test", options=options, retry_count=0, constraints=[],
                 lane=dict(id="WP77", tasks=[dict(id="T", target_files=["add.py", "helper.py"])],
                           allowed_files=["add.py", "helper.py"], gate_tests=["test_sum.py"]),
                 design=dict(target_stack={"backend": "fastapi"},
                             repo_layout=[dict(path=n, role="backend") for n in
                                          ("add.py", "helper.py", "reference.py")] +
                                         [dict(path="test_sum.py", role="test")]))
    return box, state


def good(root, request, timeout, cancel):
    assert not (root / "test_sum.py").exists()
    assert not (root / ".git").exists()
    assert (root / "reference.py").read_text() == "VALUE=5\n"
    assert request["allowed"] == ["add.py", "helper.py"]
    assert timeout > 0 and not cancel()
    (root / "helper.py").write_text("value=5\n")
    (root / "add.py").write_text("def add(a,b): return a+b\n")
    return dict(reason="exit", exit_code=0)


def test_any_lane_opt_in():
    assert ExecuteBody(lane_config={"WP77": {"coding_worker": worker.BACKEND}}).lane_config["WP77"][
        "coding_worker"] == worker.BACKEND
    with pytest.raises(ValueError):
        ExecuteBody(lane_config={"WP77": {"coding_worker": "cli"}})
    with pytest.raises(ValueError):
        ExecuteBody(lane_config={"WP77": {"coding_worker": worker.BACKEND, "allowed_files": ["foo"]}})


def test_import_and_replay(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    calls = []
    def transport(*args):
        calls.append(args[0])
        return good(*args)
    monkeypatch.setattr(worker, "run_workspace", transport)
    result = worker.generate(engine, s, box)
    assert not result["error"], result
    assert result["worker_result"]["actual_backend"] == worker.BACKEND
    assert result["worker_result"]["cli_invoked"] is True
    assert result["worker_result"]["changed_paths"] == ["add.py", "helper.py"]
    assert len(calls) == 1
    assert box.root.joinpath("add.py").read_text() == "def add(a,b): return a+b\n"
    assert box.root.joinpath("test_sum.py").read_text() == "def test_hidden(): assert True\n"
    assert worker.generate(engine, s, box) == result and len(calls) == 1
    box.root.joinpath("add.py").write_text("tampered\n")
    assert "stale_replay" in worker.generate(engine, s, box)["error"] and len(calls) == 1


@pytest.mark.parametrize("mutation", ["extra", "reference", "test", "link", "hardlink",
                                       "delete", "bad_syntax", "executable", "stale", "nochange"])
def test_candidate_rejected_atomically(engine, monkeypatch, tmp_path, mutation):
    import os
    box, s = setup_case(engine, monkeypatch, tmp_path)
    def transport(root, request, timeout, cancel):
        if mutation == "nochange":
            return dict(reason="exit", exit_code=0)
        good(root, request, timeout, cancel)
        if mutation == "extra":
            (root / "unexpected").mkdir()
        elif mutation == "reference":
            (root / "reference.py").write_text("modified\n")
        elif mutation == "test":
            (root / "test_sum.py").write_text("pass")
        elif mutation == "link":
            (root / "outside").symlink_to(box.root / "reference.py")
        elif mutation == "hardlink":
            os.link(root / "reference.py", root / "outside")
        elif mutation == "delete":
            (root / "reference.py").unlink()
        elif mutation == "bad_syntax":
            (root / "add.py").write_text("def add(")
        elif mutation == "executable":
            (root / "helper.py").chmod(0o755)
        elif mutation == "stale":
            (box.root / "reference.py").write_text("VALUE=6\n")
        return dict(reason="exit", exit_code=0)
    monkeypatch.setattr(worker, "run_workspace", transport)
    result = worker.generate(engine, s, box)
    assert result["error"], result
    assert not box.root.joinpath("add.py").exists()
    assert not box.root.joinpath("helper.py").exists()
    assert box.root.joinpath("test_sum.py").read_text() == "def test_hidden(): assert True\n"


def test_selected_unavailable_not_legacy(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    monkeypatch.setattr(worker, "isolation_available", lambda: False)
    monkeypatch.setattr(worker, "run_workspace", lambda *_: pytest.fail("must not launch"))
    result = worker.generate(engine, s, box)
    assert result["error"] == "Codex workspace blocked: isolation_unavailable"
    assert result["worker_result"]["status"] == "blocked"
    assert not result["worker_result"]["cli_invoked"] and not result["worker_result"]["transport_started"]
    assert result["worker_result"]["actual_backend"] == worker.BACKEND
    assert worker.generate(engine, s, box) == result


def test_disabled_at_start_never_upgrades(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    s["options"]["codex_workspace_settings"]["enabled"] = False
    monkeypatch.setattr(worker, "run_workspace", lambda *_: pytest.fail("must not launch"))
    assert "disabled" in worker.generate(engine, s, box)["error"]


def test_host_write_failure_rolls_back(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    monkeypatch.setattr(worker, "run_workspace", good)
    write = box.write_files
    def broken(files, allowed, **kwargs):
        write(files[:1], allowed, **kwargs)
        raise OSError("inject write failure")
    monkeypatch.setattr(box, "write_files", broken)
    result = worker.generate(engine, s, box)
    assert result["error"], result
    assert not box.root.joinpath("add.py").exists()
    assert not box.root.joinpath("helper.py").exists()


def test_cancel_prevents_promotion(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    def transport(*args):
        result = good(*args)
        monkeypatch.setenv("WF_CODEX_WORKSPACE", "0")
        return result
    monkeypatch.setattr(worker, "run_workspace", transport)
    result = worker.generate(engine, s, box)
    assert "cancelled_or_stale" in result["error"], result
    assert not box.root.joinpath("add.py").exists()


def test_success_exit_with_no_changed_existing_files(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    for name in ("add.py", "helper.py"):
        box.root.joinpath(name).write_text("value=1\n")
    monkeypatch.setattr(worker, "run_workspace", lambda *_: dict(reason="exit", exit_code=0))
    result = worker.generate(engine, s, box)
    assert "empty_candidate" in result["error"]


def test_mixed_unsupported_implementation_cannot_pass(engine, monkeypatch, tmp_path):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    s["design"]["repo_layout"].append(dict(path="config.json", role="backend"))
    s["lane"]["allowed_files"].append("config.json")
    s["lane"]["tasks"][0]["target_files"].append("config.json")
    monkeypatch.setattr(worker, "run_workspace", lambda *_: pytest.fail("must not launch"))
    assert "unsupported_scope" in worker.generate(engine, s, box)["error"]


@pytest.mark.parametrize("error,category", [("hit your usage limit", "quota"), ("insufficient account balance", "billing")])
def test_redacted_provider_category_preserved(engine, monkeypatch, tmp_path, error, category):
    box, s = setup_case(engine, monkeypatch, tmp_path)
    monkeypatch.setattr(worker, "run_workspace", lambda *_: dict(reason="exit", exit_code=1,
                               stdout=error+" private diagnostic content"))
    result = worker.generate(engine, s, box)
    assert result["worker_result"]["error_category"] == category
    assert result["worker_result"]["cli_invoked"] is True
    assert "private diagnostic content" not in repr(result)
    assert "private diagnostic content" not in repr(engine.events(s["run_id"]))


def test_usage_from_unique_completed_event():
    assert worker._usage('{"type":"turn.completed","usage":{"input_tokens":12,"cached_input_tokens":2,"output_tokens":5}}') == {
        "prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17, "cached_input_tokens": 2}
    assert worker._usage('{"type":"turn.completed","usage":{"input_tokens":12,"output_tokens":-5}}') is None
    assert worker._usage('{"type":"turn.completed","usage":{}}\n{"type":"turn.completed","usage":{}}') is None
