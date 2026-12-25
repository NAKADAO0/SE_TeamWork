import io
import json

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.studio import chat_models, output_limits
from backend.app.planner.providers import HttpProvider


@pytest.fixture
def model(monkeypatch):
    for key, value in dict(STUDIO_CHAT_ENABLED='1', PM_BASE_URL='https://model.invalid',
                           PM_API_KEY='fake', PM_MODEL='test', LLM_PROVIDER='http').items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PM_MAX_TOKENS", raising=False)
    calls = []

    def respond(request, timeout):
        payload = json.loads(request.data)
        calls.append(payload)
        done = len(calls) == 4
        document = dict(summary='已记录', confirmed_facts=[], assumptions=[], open_questions=[])
        result = dict(choices=[dict(finish_reason='stop' if done else 'length',
                                    message=dict(content=json.dumps(document)))],
                      usage=dict(prompt_tokens=5, completion_tokens=32 if done else payload["max_tokens"]))
        return io.BytesIO(json.dumps(result).encode())

    monkeypatch.setattr("urllib.request.urlopen", respond)
    return calls


def test_confirm_each_expansion_and_reset(tmp_path, model):
    with TestClient(create_app(tmp_path / "chat.db")) as client:
        run = client.post("/studio/runs", json=dict(source="项目", roundtable=True, coordinated=False,
                          chat_governance={"budget": {"calls": 8}})).json()
        path = "/studio/runs/" + run["id"]

        def send(action, expected=200, **extra):
            seq = client.get(path).json()["sequence"]
            response = client.post(path + "/commands", json=dict(action=action, expected_sequence=seq, **extra))
            assert response.status_code == expected, response.text
            return client.get(path).json()

        for idx, action in enumerate(("start", "expand_output", "expand_output")):
            state = send(action)
            assert state["status"] == "paused", state.get("error")
            assert len(model) == idx + 1
            stop, = state["output_stops"].values()
            assert stop["current"] == 8192 * 2**idx
            send("resume", 409)
        assert stop["next_limit"] is None
        send("expand_output", 409)
        state = send("retry_output", note="合并重复说明")
        assert "合并重复说明" in model[-1]["messages"][-1]["content"]
        assert state["stage"] == "requirements" and not state["output_retries"]
        send("start")
        assert [x["max_tokens"] for x in model] == [8192, 16384, 32768, 32768, 8192]


def test_retry_respects_run_budget(tmp_path, model):
    with TestClient(create_app(tmp_path / "chat.db")) as client:
        run = client.post("/studio/runs", json=dict(source="项目", roundtable=True, coordinated=True,
                          chat_governance={"budget": {"output_tokens": 20000}})).json()
        path = "/studio/runs/" + run["id"]
        state = client.get(path).json()
        assert state["status"] == "paused" and len(model) == 1
        client.post(path + "/commands", json=dict(action="expand_output", expected_sequence=state["sequence"])).raise_for_status()
        assert client.get(path).json()["error"] == "blocked_budget"
        assert len(model) == 1


def test_node_isolation(model):
    retry = dict(node="A", limit=16384, note="")
    for node in ("B", "A"):
        with output_limits.operation(node, retry), pytest.raises(output_limits.Truncated):
            HttpProvider.from_env().complete([dict(role="user", content="生成")])
    assert [c["max_tokens"] for c in model] == [8192, 16384]


def test_interactive_confirmation(tmp_path, model):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from backend.store import PlanStore
    store = PlanStore(tmp_path / "chat.db")
    request = SimpleNamespace(headers={})

    def review():
        with pytest.raises(HTTPException) as exc:
            with output_limits.interactive(store, "run", "review", "代码审查", request):
                HttpProvider.from_env().complete([dict(role="user", content="生成")])
        return exc.value.detail

    stop = review()
    assert review() == stop and len(model) == 1
    request.headers.update({"x-output-request": stop["request_id"], "x-output-action": "expand"})
    assert review()["current"] == 16384
    review()
    assert len(model) == 2


def test_execution_graph_pauses_and_resumes_current_node(tmp_path, monkeypatch, model):
    from test_execution_core import blueprint, FakeModel
    from backend.studio.execution_core import ExecutionCore
    engine = ExecutionCore(tmp_path / ".local", HttpProvider.from_env())
    try:
        state = engine.execute("RUN-cut", *blueprint())
        assert state["status"] == "paused"
        stop = state["budget_stop"]
        assert stop["reason"] == "output_truncated"
        fake = FakeModel()

        def respond(request, timeout):
            payload = json.loads(request.data)
            model.append(payload)
            result = dict(choices=[dict(finish_reason='stop', message=dict(content=fake.complete(payload["messages"])))])
            return io.BytesIO(json.dumps(result).encode())

        monkeypatch.setattr("urllib.request.urlopen", respond)
        token = output_limits.execution_retry.set(output_limits.approve(stop, True))
        try:
            state = engine.execute("RUN-cut")
        finally:
            output_limits.execution_retry.reset(token)
        assert state["status"] == "complete"
        assert [x["max_tokens"] for x in model[:3]] == [8192, 16384, 8192]
    finally:
        engine.close()


def test_next_route_keeps_its_own_limit(tmp_path, model, monkeypatch):
    from backend.store import PlanStore
    store = PlanStore(tmp_path / "chat.db")
    monkeypatch.setenv("WF_CHAT_PROFILES", json.dumps({
        "small": dict(model="review-model", endpoint="https://model.invalid", max_tokens=4096),
    }))
    chat_models.configure(store, "run", {"routes": {"default": "environment", "review": "small"}})
    with chat_models.scope(store, "run"):
        with output_limits.operation("design"), pytest.raises(output_limits.Truncated) as first:
            chat_models.provider("detailed_design").complete([dict(role="user", content="生成")])
        retry = output_limits.approve(first.value.args[0], True)
        with output_limits.operation("design", retry), pytest.raises(output_limits.Truncated):
            chat_models.provider("detailed_design").complete([dict(role="user", content="生成")])
        with output_limits.operation("audit", retry), pytest.raises(output_limits.Truncated) as last:
            chat_models.provider("review").complete([dict(role="user", content="生成")])
    assert [c["max_tokens"] for c in model] == [8192, 16384, 4096]
    assert last.value.args[0]["next_limit"] is None
    assert "上次输出" not in str(model[-1]["messages"])


def test_old_design_failure_uses_measured_limit(tmp_path, model):
    from backend.store import PlanStore
    store = PlanStore(tmp_path / "chat.db")
    chat_models.configure(store, "old", {"routes": {"default": "environment"}})
    with chat_models.scope(store, "old"), output_limits.operation("detailed_design:2"), pytest.raises(output_limits.Truncated):
        chat_models.provider("detailed_design", selector="architect").complete([dict(role="user", content="生成")])
    state = dict(id="old", stage="detailed_design", status="failed", planning_epoch=2,
                 error="finish_reason=length", executions=[dict(key="detailed_design:2", id="old-call", status="failed")])
    stop = output_limits.legacy_stops(store, state)["detailed_design:2"]
    assert (stop["current"], stop["next_limit"]) == (8192, 16384)
    assert not output_limits.legacy_stops(store, dict(state, planning_epoch=3))
