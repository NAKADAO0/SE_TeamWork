import pytest
from fastapi.testclient import TestClient
from backend.api import create_app
from backend.studio import chat_models
from backend.studio.long_runs import Exhausted


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    from backend.store import PlanStore
    store = PlanStore(tmp_path / "chat.db")
    monkeypatch.setattr("backend.api.PlanStore", lambda path: store)
    app = create_app()
    app.state.store = store
    with TestClient(app) as client:
        yield client, app


def test_settings_isolated(chat):
    client, app = chat
    def create(**kw):
        response = client.post("/studio/runs", json=dict(source="项目", **kw))
        assert response.status_code == 201, response.text
        return "/studio/runs/" + response.json()["id"] + "/chat-governance"
    old = create()
    new = create(chat_governance={"budget": {"calls": 3}})
    assert not client.get(old).json()["enabled"]
    assert client.get(new).json()["budget"] == {"calls": 3}
    assert client.put(new, json={"budget": {"calls": -1}}).status_code == 422
    assert client.put(new, json={}, headers={"Origin": "http://invalid"}).status_code == 403
    assert client.put(old, json={}).json()["enabled"]
    assert client.post(new.replace("governance", "force-stop")).status_code == 409


def test_safe_points(chat, monkeypatch):
    client, app = chat
    rid = client.post("/studio/runs", json=dict(source="项目", chat_governance={})).json()["id"]
    from backend.studio import chat_guard
    from backend.studio.execution_api import core_for
    store = app.state.store
    engine = core_for(store)
    chat_guard.enable(engine, rid)
    monkeypatch.setattr(engine, "read", lambda _: {"status":"running"})
    path = "/studio/runs/" + rid
    with chat_models.scope(store, rid):
        assert client.post(path+"/orchestration-pause", json={}).status_code == 202
        engine._chat_checkpoint(rid, "merge", after=True)
        with pytest.raises(Exhausted, match="pause_requested"):
            engine._chat_checkpoint(rid, "merge")
        assert client.post(path+"/chat-force-stop").status_code == 202
        with pytest.raises(Exhausted, match="force_stop"):
            engine._chat_checkpoint(rid, "merge", after=True)
