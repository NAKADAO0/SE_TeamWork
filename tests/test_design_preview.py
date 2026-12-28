import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.studio.design_preview import PreviewBody, preview


SPEC = json.loads((Path(__file__).resolve().parents[1] / "examples/contracts/chat/design-spec.json").read_text())


@pytest.fixture
def payload():
    endpoints = [dict(id="SEND", name="send", owner="message", method="POST", path="/messages",
                      success_status=201, permission="member", idempotency="client id", auth_required=True,
                      request_schema={"type": "object"}, response_schema={"$ref": "Message"}, error_codes=["403"]),
                 dict(id="HISTORY", name="history", owner="message", method="GET", path="/messages",
                      success_status=200, permission="member", idempotency="read", auth_required=True,
                      request_schema={}, response_schema={"$ref": "Message"}, error_codes=["403"])]
    rows = [("project", "directory", "backend"), ("project/main.py", "file", "backend"),
            ("project/schema.json", "file", "contract"), ("project/send-case.json", "file", "test"),
            ("project/history-case.json", "file", "test"), ("project/Dockerfile", "file", "scaffold")]
    layout = [dict(path=p, kind=k, role=r, owner_module="message", responsibility=p) for p, k, r in rows]
    logical = dict(target_stack={"backend": "multi-component"}, boundaries=[dict(module_id="message",
                   requirement_ids=["R1", "R2"], responsibility="messages", directory="project", owns=["Message"])],
                   repo_layout=layout, entities=[dict(name="Message", owner="message", fields=[
                       dict(name="id", type="string", description="ID")])], enums={"Delivery": ["queued", "sent"]},
                   state_machines=[dict(entity="Message", enum="Delivery", conflicts="reject duplicate",
                      transitions=[dict(source="queued", event="deliver", target="sent", condition="member",
                        effect="save", actor="member", idempotency="once")])], api_contracts=endpoints,
                   flows=[dict(name="messages", steps=["send", "list"], requirement_ids=["R1", "R2"],
                               module_ids=["message"], contract_ids=["SEND", "HISTORY"], transitions=["Message.deliver"])])
    engineering = dict(schema_version=2, components=[dict(id="api", root="project", adapter="python.pytest",
                     health_path="/health", provides=["SEND", "HISTORY"])],
                     contracts=[dict(id=c, source="project/schema.json", kind="openapi", version=1) for c in ["SEND", "HISTORY"]],
                     requirements=[dict(id="R1", scenarios=["send"]), dict(id="R2", scenarios=["history"])],
                     scenarios=[dict(id=s, driver="http", targets=["api"], spec=f"project/{s}-case.json", contracts=[c])
                                for s, c in [("send", "SEND"), ("history", "HISTORY")]],
                     profiles={"local": {"required": ["api.verify"]}})
    return dict(expected_sequence=1, logical=logical, engineering=engineering, component_mapping={"message": "api"})


def assess(payload, **extra):
    state = dict(id="test", sequence=1, spec=copy.deepcopy(SPEC), **extra)
    return preview(state, PreviewBody.model_validate(payload))


def codes(result):
    return {item["code"] for item in result["issues"]}


def test_actual_preview_route_unchanged_run(tmp_path, payload, monkeypatch):
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    with TestClient(create_app(tmp_path / "studio.sqlite")) as client:
        created = client.post("/studio/runs", json={"source": json.dumps(SPEC), "input_mode": "spec",
                                                  "auto_route": False, "roundtable": False}).json()
        rid = created["id"]
        before = client.get(f"/studio/runs/{rid}").json()
        req = dict(payload, expected_sequence=before["sequence"])
        url = f"/studio/runs/{rid}/design-preview"
        first = client.post(url, json=req)
        assert first.status_code == 200, first.text
        report = first.json()
        assert report["preview_ready"], report
        assert report["engineering"]["coverage"] == {"R1": ["send"], "R2": ["history"]}
        assert {"api.build", "api.verify", "send", "history"} <= set(report["engineering"]["required"])
        assert not report["confirmed"] and not report["executable"]
        assert client.post(url, json=req).json()["digest"] == report["digest"]
        req["logical"]["repo_layout"][-1]["responsibility"] += " changed"
        assert client.post(url, json=req).json()["digest"] != report["digest"]
        assert client.post(url, json=dict(req, expected_sequence=before["sequence"] + 1)).status_code == 409
        assert client.get(f"/studio/runs/{rid}").json() == before


def test_missing_contracts_are_precise(payload):
    payload["logical"]["flows"][0]["contract_ids"].append("REFUND-LIST")
    payload["logical"]["api_contracts"][1]["response_schema"] = {"$ref": "Refund"}
    payload["engineering"]["contracts"] = payload["engineering"]["contracts"][:1]
    payload["engineering"]["components"][0]["provides"] = ["SEND"]
    payload["engineering"]["scenarios"][1]["contracts"] = []
    result = assess(payload)
    assert {"flow_contract", "contract_type", "engineering_contract", "contract_acceptance"} <= codes(result)
    assert not result["preview_ready"]
    assert any(i["reference"] == "messages" and "REFUND-LIST" in i["message"] for i in result["issues"])
    assert any(i["reference"] == "HISTORY" and "Refund" in i["message"] for i in result["issues"])


def test_layout_explicit_path_and_no_filename_inference(payload):
    assert assess(payload)["preview_ready"]
    payload["logical"]["repo_layout"][0]["kind"] = "file"
    result = assess(payload)
    assert "layout_kind" in codes(result)
    payload["logical"]["repo_layout"][4]["path"] = "../outside"
    assert "layout_path" in codes(assess(payload))


def test_legacy_coverage_preserved_and_optional_req_rejected(payload):
    payload["engineering"]["requirements"][0]["required"] = False
    result = assess(payload, detailed_design={"target_stack": {"backend": "fastapi"}},
                    project_rules={"digest": "frozen-rules", "status": "frozen", "standard": {"coverage_floor": 85}})
    assert {"acceptance_downgrade", "coverage_migration"} <= codes(result)
    assert result["retained_acceptance"] == dict(digest="frozen-rules", status="frozen", coverage_floor=85, unchanged=True)
    assert not result["preview_ready"] and not result["executable"]


def test_no_implicit_engineering_generation(payload):
    payload["engineering"] = None
    result = assess(payload)
    assert "engineering_missing" in codes(result)
    assert result["engineering"] is None and not result["preview_ready"]


def test_compiler_actual_runner_block(payload):
    payload["engineering"]["components"][0]["adapter"] = "client.miniapp"
    result = assess(payload)
    assert result["runner_blockers"]
    assert any("client.miniapp" in i for i in result["runner_blockers"])
    assert not result["preview_ready"]


def test_unused_acceptance_scenario_is_not_coverage(payload):
    # The main compiler accepts the extra scenario but it does NOT belong to
    # this selected profile or any mandatory requirement's scenario set.
    payload["engineering"]["requirements"][1]["scenarios"] = ["send"]
    result = assess(payload)
    assert result["engineering"] is not None
    assert "history" not in result["engineering"]["required"]
    assert any(i["code"] == "contract_acceptance" and i["reference"] == "HISTORY" for i in result["issues"])
    assert not result["preview_ready"]


def test_missing_security_semantics_is_schema_error(payload):
    del payload["logical"]["api_contracts"][0]["auth_required"]
    with pytest.raises(ValueError, match="auth_required"):
        PreviewBody.model_validate(payload)
