from fastapi.testclient import TestClient

from backend.api import create_app
from backend.store import PlanStore
from backend.studio import storage


def test_chat_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    path = tmp_path / "state" / "plans.sqlite3"
    with TestClient(create_app(path)) as client:
        for page in ("/", "/frontend/", "/frontend/studio.html", "/frontend/git-delivery.html"):
            assert client.get(page).url.path == "/frontend/chat.html"
        store = PlanStore(path)
        rid = storage.create(store, "Inventory", "requirements", {})["id"]
        url = f"/studio/runs/{rid}"
        rules = url + "/project-rules"
        assert client.put(rules, json={"rule_source": "auto"}).status_code == 409
        design = dict(title="Inventory", summary="Inventory", target_stack={"backend": "fastapi"},
                      smoke_scenarios=[dict(name="stock", steps=[dict(method="GET", path="/stock", expect_status=200)])])
        state = storage.change(store, rid, "ready", mutate=lambda s: s.update(
            stage="architecture", detailed_design=design))
        assert client.post(url + "/commands", json={"action": "start", "expected_sequence": state["sequence"]}).status_code == 409
        auto = client.put(rules, json={"rule_source": "auto"}).json()["rules"]
        doc = auto["structured"]
        assert doc["rules"][0]["acceptance_criteria"][0]["expected_http_status"] == 200
        bad = dict(doc, rules=[])
        assert client.put(rules, json={"rule_source": "upload", "structured": bad}).status_code == 422
        doc["rules"][0]["requirement"] = "Verify stock"
        result = client.put(rules, json={"rule_source": "upload", "structured": doc})
        assert result.status_code == 200, result.text
        saved = client.get(url).json()["project_rules"]
        assert saved["structured"] == doc
        assert saved["rule_source"] == "upload"
        assert saved["digest"] != auto["digest"]
        assert len([r for r in saved["detailed_rules"] if r.get("source") == "structured"]) == 1
