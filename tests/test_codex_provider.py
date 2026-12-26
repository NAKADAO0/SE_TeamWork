import json
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, patch

import pytest

from backend.app.planner.providers import CodexProvider, HttpProvider, ProviderError
from backend.studio import chat_models, contract_gate, debug_agent
from backend.workflow import live_llm_env_ready


def test_codex_route_and_cli(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "codex")
    monkeypatch.setenv("CODEX_MODEL", "gpt-6-luna")
    monkeypatch.setenv("CODEX_EFFORT", "medium")
    with patch("shutil.which", side_effect=lambda name: name):
        assert live_llm_env_ready()
        assert {"agy", "claude", "codex"} <= set(chat_models.profiles())
        for profile in ("environment", "codex"):
            client = chat_models._build(chat_models._route(profile), None)
            assert isinstance(client, CodexProvider)
            assert client.effort == "medium"
        client = HttpProvider.from_env()

    def run(cmd, **kw):
        assert cmd[1] == "exec" and cmd[-1] == "-"
        assert "gpt-6-luna" in cmd and 'model_reasoning_effort="medium"' in cmd
        assert "read-only" in cmd and "--ephemeral" in cmd
        assert "请求" in kw["input"] and "请求" not in str(cmd)
        Path(cmd[-2]).write_text("回答", encoding="utf8")
        return CompletedProcess(cmd, 0, "", "")

    with patch("backend.app.planner.providers.supervised", run):
        assert client.complete([dict(role="user", content="请求")]) == "回答"
    with patch("backend.app.planner.providers.supervised", return_value=CompletedProcess([], 1, "", "error")):
        with pytest.raises(ProviderError):
            client.complete([])


def test_raw_citation():
    quote = 'assert row["review_status"] == "approved"\n    assert int(row["enabled"]) == 1'
    detail = r'assert proc.returncode == 0, f"安全静态检查未通过: {proc.stdout}\n{proc.stderr}"'
    ac = dict(ac_id="CUST-01.1", verify_method="pytest")
    doc = dict(rules=[dict(id="CUST-01", workstream="WP1", requirement="test", acceptance_criteria=[ac])])
    def audit(note):
        reviewer = Mock()
        reviewer.complete.return_value = json.dumps({"rows": [[ac["ac_id"], True, note]]})
        return contract_gate.failures(contract_gate.audit(
            doc, "tests", {"a.py": quote.replace("\n", "\r\n"), "b.py": detail}, provider=reviewer))
    assert not audit(quote)
    assert not audit(detail)
    assert audit(quote.replace("approved", "pending"))
    assert audit(quote + detail)


def test_debug_exact_patch(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "codex")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "1")
    path = tmp_path / "app.py"
    path.write_text("x = 0")
    with patch.object(CodexProvider, "from_env") as model:
        model.return_value.complete.return_value = json.dumps(dict(
            root_cause="bad constant", edits=[dict(path="app.py", old="x = 0", new="x = 1")]))
        def fix(protected):
            return debug_agent.run_debug_agent(core=None, run_id="r", workdir=tmp_path, stage="gate",
                lane_id="W", error_detail="wrong", allowed_files=["app.py"], protected_files=protected)
        assert not fix(["app.py"])["fixed"]
        assert path.read_text() == "x = 0"
        assert fix([])["fixed"]
        assert path.read_text() == "x = 1"


def test_real_recovery_history(tmp_path):
    import sqlite3
    from types import SimpleNamespace
    from backend.studio import recovery
    db = sqlite3.connect(tmp_path / "history.sqlite")
    db.execute("CREATE TABLE execution_events(run_id TEXT,type TEXT,body TEXT)")
    recovery.install(db)
    core = SimpleNamespace(db=lambda: db, emit=Mock())
    debug_agent._persist(core, "run", "WP1", "rev", dict(lane="WP1", status="analyzed", cli_output="private"))
    assert debug_agent.rounds_used(core, "run", "WP1") == 1
    assert "cli_output" not in debug_agent.history(core, "run")[0]
    db.close()


def test_first_qa_failure_debug_then_reaudit(tmp_path, monkeypatch):
    from backend.studio import qa_checks
    from backend.studio.codegen import module_coder
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "1")
    name = "tests/test_auth.py"
    design = dict(repo_layout=[dict(path=name, role="test")], target_stack=dict(backend="fastapi"),
                  api_contracts=["POST /register"], db_ddl="CREATE TABLE users")
    rule = dict(id="CUST-01", workstream="WP2", requirement="registration",
                acceptance_criteria=[dict(ac_id="CUST-01.1", verify_method="pytest")])
    code = "def test_ac_cust_01_1():\n    assert resp.status_code == 200\n"
    events = []
    def generate(*args):
        events.append("generate")
        return dict(files=[dict(path=name, content=code)])
    def audit(doc, stage, files, **kw):
        events.append("audit")
        return dict(rows=[dict(ac_id="CUST-01.1", passed="== 201" in files[name], evidence="expect 201")])
    def debug(**kw):
        events.append("debug")
        assert kw["extra_context"]["design"]["db_ddl"] == design["db_ddl"]
        assert kw["extra_context"]["criteria"][0]["criterion"]["ac_id"] == "CUST-01.1"
        (kw["workdir"] / name).write_text(code.replace("200", "201"))
        return dict(status="fixed")
    monkeypatch.setattr(module_coder, "generate", generate)
    monkeypatch.setattr(module_coder, "messages", lambda *args: [dict(content="")])
    monkeypatch.setattr(contract_gate, "audit", audit)
    monkeypatch.setattr(debug_agent, "run_debug_agent", debug)
    files = qa_checks.prepare_tests(None, design, {}, dict(structured=dict(rules=[rule])), lambda _: None,
                                    debug_core=Mock(), debug_run_id="run")
    assert "== 201" in files[0]["content"]
    assert events == ["generate", "audit", "debug", "audit"]


def test_debug_transport_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://localhost:8123")
    monkeypatch.setenv("PM_API_KEY", "fake")
    def run(cmd, **kw):
        assert kw["env"]["HTTPS_PROXY"] == "http://localhost:8123"
        assert "PM_API_KEY" not in kw["env"]
        assert "sandbox_workspace_write.network_access=false" in cmd
        assert any(arg.startswith("shell_environment_policy.exclude=") for arg in cmd)
        Path(cmd[-2]).write_text("ok", encoding="utf8")
        return CompletedProcess(cmd, 0, "", "")
    with patch("backend.app.planner.providers.supervised", run):
        assert CodexProvider("", "codex", 30).complete([], debug_workspace=str(tmp_path)) == "ok"
