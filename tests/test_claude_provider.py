import json
from unittest.mock import patch
from subprocess import CompletedProcess

import pytest
from backend.studio import chat_models
from backend.app.planner.providers import HttpProvider, ProviderError
from backend.workflow import live_llm_env_ready


def test_claude_routes(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    monkeypatch.setenv("CLAUDE_BIN", "claude")
    monkeypatch.setenv("AGY_BIN", "agy")
    with patch("shutil.which", side_effect=lambda name: name):
        assert live_llm_env_ready()
        assert {"agy","claude"}.issubset(chat_models.profiles())
        assert chat_models._build(chat_models._route("agy"),None).name == "agy"
        assert chat_models._build(chat_models._route("environment"),None).name == "claude"
        client = HttpProvider.from_env()
        with patch("backend.app.planner.providers.supervised") as run:
            run.return_value = CompletedProcess([], 0, json.dumps({"result": "test"}))
            assert client.complete([{"role":"user","content":"request"}]) == "test"
            args = run.call_args.args[0]
            assert args[args.index("--tools")+1] == ""
            assert "--no-session-persistence" in args and "request" in run.call_args.kwargs["input"]
            run.return_value = CompletedProcess([], 0, '{"is_error":true,"result":"failure"}')
            with pytest.raises(ProviderError):
                client.complete([])
