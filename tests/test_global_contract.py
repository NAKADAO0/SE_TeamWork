import json
from unittest.mock import Mock

import pytest

from backend.app.planner.prompt import build_messages
from backend.studio import runtime
from backend.studio.global_contract import checked_contract, contract_markdown


def test_frozen_before_planning_and_reused(monkeypatch):
    state = dict(id="run", source="预约", sequence=1, spec={"version": 1}, imported_design=True,
                 detailed_design=dict(title="预约", target_stack={"backend": "fastapi"},
                                      repo_layout=[dict(path="app.py", owner_module="booking")],
                                      smoke_scenarios=[dict(name="新增预约")]))
    events = []

    def change(store, rid, event, payload=None, mutate=None, expected=None):
        events.append(event)
        mutate(state)
        return state

    monkeypatch.setattr(runtime, "checkpoint", lambda *args: state)
    monkeypatch.setattr(runtime.db, "change", change)
    monkeypatch.setattr(runtime, "operation", lambda store, rid, key, node, invoke: invoke())

    def plan(ref, handoff):
        assert events[0] == "global_contract.frozen"
        contract = checked_contract(state)
        messages = build_messages(state["spec"], {}, {}, handoff)
        frozen = json.loads(messages[1]["content"])["proposal_handoff"]["global_contract"]
        assert frozen["digest"] == contract["digest"]
        assert frozen["acceptance"][0]["target"] == "新增预约"
        assert frozen["rules"] == contract["policy"]["rules"]
        return "plan"

    adapter = Mock(plan=plan, validate=lambda ref: {}, compile=lambda ref: {})
    runtime.planning_work(None, "run", adapter)
    runtime.planning_work(None, "run", adapter)
    assert events.count("global_contract.frozen") == 1
    doc = contract_markdown(state)
    assert "app.py" in doc and "新增预约" in doc and state["global_contract"]["digest"] in doc
    state["detailed_design"]["title"] = "已修改"
    with pytest.raises(ValueError, match="重新规划"):
        checked_contract(state)


def test_contract_document_endpoint(tmp_path):
    from fastapi.testclient import TestClient
    from backend.api import create_app
    from backend.store import PlanStore
    from backend.studio import storage
    from backend.studio.global_contract import freeze_contract

    path = tmp_path / "contracts.sqlite3"
    with TestClient(create_app(path)) as client:
        rid = client.post("/studio/runs", json={"source": "预约"}).json()["id"]
        url = f"/studio/runs/{rid}/documents/global_contract"
        assert client.get(url).status_code == 404

        def freeze(state):
            state["detailed_design"] = dict(title="预约", summary="预约管理")
            state["global_contract"] = freeze_contract(state)

        state = storage.change(PlanStore(path), rid, "global_contract.frozen", mutate=freeze)
        response = client.get(url, params={"sequence": state["sequence"], "download": True})
        assert response.status_code == 200
        assert state["global_contract"]["digest"] in response.text
        assert "global-contract.md" in response.headers["content-disposition"]
