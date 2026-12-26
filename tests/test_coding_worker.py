import sys
import pytest
from backend.studio import coding_worker as cw
from backend.studio.execution_api import ExecuteBody
from test_recovery import engine


def test_config():
    for bad in (
        {"WP1": {"coding_worker": "cli"}},
        {"WP2": {"max_local_repairs": 4}},
        {"WP2": {"coding_worker": "cli", "allowed_files": ["other"]}},
    ):
        with pytest.raises(ValueError):
            ExecuteBody(lane_config=bad)


def prepare(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("WF_SUPER_AGENT_WORKER", "1")
    engine.bind_directory("pilot", tmp_path)
    box = engine.workspace("pilot")
    box.initialize()
    (box.root / "test_sum.py").write_text(
        "from add import add\ndef test_add(): assert add(2,3)==5\n"
    )
    box.commit("initial")
    files = ["add.py", "helper.py"]
    from backend.studio.acceptance import fingerprint

    opts = dict(
        recovery=True,
        coding_worker="cli",
        acceptance_digest="a" * 64,
        baseline=dict(
            files={"test_sum.py": fingerprint((box.root / "test_sum.py").read_text())}
        ),
        project_policy={"status": "frozen"},
    )
    s = dict(
        run_id="pilot",
        options=opts,
        retry_count=0,
        constraints=[],
        lane=dict(
            id="WP2",
            tasks=[dict(id="T", target_files=files)],
            allowed_files=files,
            gate_tests=["test_sum.py"],
        ),
        design=dict(
            target_stack=dict(backend="fastapi"),
            repo_layout=[dict(path=n, role="backend") for n in files],
        ),
    )
    cli = tmp_path / "fake.py"
    monkeypatch.setenv("WF_WORKER_CLI", str(cli))
    return box, s, cli


@pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="requires macOS or Windows isolation")
def test_cli(engine, monkeypatch, tmp_path):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    cli.write_text("""import json,sys
r=json.load(sys.stdin)
print(json.dumps({'files':{'helper.py':'value=5','add.py':'def add(a,b): return a+b' if r['failure'] else 'def add('}}))
""")
    result = cw.generate(engine, s, box)
    assert result and not result["error"], result["worker_result"].get(
        "last_failure", result
    )
    assert (box.root / "add.py").read_text().endswith("a+b")
    assert len(result["worker_result"]["checks"]) >= 3
    assert cw.generate(engine, s, box) == result


@pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="requires macOS or Windows isolation")
@pytest.mark.parametrize(
    "files",
    [{"test_sum.py": "pass"}, {"add.py": "def add(a,b): return 0", "helper.py": "x=1"}],
)
def test_reject(engine, monkeypatch, tmp_path, files):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    s["options"]["max_local_repairs"] = 0
    cli.write_text(f"import json; print(json.dumps(dict(passed=True,files={files!r})))")
    assert cw.generate(engine, s, box)["error"]
    assert not (box.root / "add.py").exists()


def test_switches(engine, monkeypatch, tmp_path):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    cli.write_text("raise RuntimeError()")
    monkeypatch.setenv("WF_CLI_WATCHDOG", "0")
    assert cw.generate(engine, s, box) is None
    monkeypatch.setenv("WF_CLI_WATCHDOG", "1")
    monkeypatch.setenv("WF_SUPER_AGENT_WORKER", "0")
    assert cw.generate(engine, s, box) is None
    assert not cw.repair_router.has_job(engine, "pilot", "WP2")


def test_restart_once(engine, monkeypatch, tmp_path):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    cli.write_text("pass")
    calls = []
    monkeypatch.setattr(cw, "isolation_available", lambda: True)

    def hang(argv, cwd, limits, cancel):
        calls.append(cwd)
        return dict(reason="hung", stdout="", stderr="")

    monkeypatch.setattr(cw, "run_cli", hang)
    result = cw.generate(engine, s, box)
    assert "restart exhausted" in result["error"]
    assert len(calls) == 2 and calls[0] != calls[1]
    assert cw.generate(engine, s, box)["error"] and len(calls) == 2
    monkeypatch.setenv("WF_SUPER_AGENT_WORKER", "0")
    assert cw.generate(engine, s, box)["error"]


def test_no_legacy_generation(engine, monkeypatch, tmp_path):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    cli.write_text("pass")
    monkeypatch.setattr(cw, "isolation_available", lambda: True)
    monkeypatch.setattr(
        cw,
        "run_cli",
        lambda *a, **kw: dict(reason="exit", exit_code=1, stderr="HTTP 402"),
    )
    monkeypatch.setattr(
        engine, "_generate_files", lambda *a: pytest.fail("legacy generation")
    )
    monkeypatch.setattr("backend.studio.execution_core.run_route", lambda *a: [])
    monkeypatch.setattr(type(box), "worktree", lambda self, name: box)
    result = engine._generate(s)
    assert "billing" in result["error"]
    assert result["worker_result"]["status"] == "blocked"


@pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="requires macOS or Windows isolation")
def test_claude_transport(engine, monkeypatch, tmp_path):
    box, s, cli = prepare(engine, monkeypatch, tmp_path)
    monkeypatch.delenv("WF_WORKER_CLI")
    monkeypatch.setenv("CLAUDE_BIN", str(cli))
    monkeypatch.setenv("UNRELATED_TOKEN", "private")
    cli.write_text(
        f"#!{sys.executable}\n"
        + """import sys,os,json
assert 'UNRELATED_TOKEN' not in os.environ
assert sys.argv[sys.argv.index('--tools')+1]==''
assert 'test_sum.py' in sys.stdin.read()
print(json.dumps(dict(result=json.dumps(dict(files={'helper.py':'x=1','add.py':'def add(a,b): return a+b'})),usage=dict(input_tokens=13,output_tokens=12))))
"""
    )
    cli.chmod(0o700)
    if sys.platform == "win32":
        # Windows has no shebang launcher for our Python fixture.
        from backend.app.planner import providers
        dispatch = providers.supervised
        monkeypatch.setattr(providers, "supervised",
                            lambda argv, **kw: dispatch([sys.executable, *argv], **kw))
    result = cw.generate(engine, s, box)
    assert not result["error"], result
    assert result["model_usage"]["prompt_tokens"] == 13


def test_gate_ignores_worker_success(engine, monkeypatch, tmp_path):
    box, s, _ = prepare(engine, monkeypatch, tmp_path)
    parent = box.git("rev-parse", "HEAD")
    (box.root / "add.py").write_text("def add(a,b): return 0\n")
    (box.root / "helper.py").write_text("x=1\n")
    s["design"]["target_stack"]["test_command"] = "python -m pytest -q"
    s["options"]["timeout"] = 15
    s.update(
        max_retries=1,
        worker_result=dict(
            status="imported", checks=[dict(kind="pytest", exit_code=0)]
        ),
    )
    monkeypatch.setattr(type(box), "worktree", lambda self, name: box)
    monkeypatch.setattr(
        engine, "read", lambda rid: dict(blackboard=dict(base_commit=parent))
    )
    monkeypatch.setattr(cw.recovery, "review", lambda *args: "revision")
    monkeypatch.setattr(cw.recovery, "recover_commit", lambda *args: None)
    monkeypatch.setattr("backend.studio.execution_core.run_route", lambda *args: [])
    monkeypatch.setattr(
        "backend.studio.debug_agent.run_debug_agent",
        lambda **kw: pytest.fail("duplicate repair"),
    )
    result = engine._gate(s)
    assert result["status"] == "awaiting_approval"
    assert result["test_summary"]["failed"] == 1
    assert result["test_summary"]["route"] == "retry"
    assert box.git("rev-parse", "HEAD") == parent
