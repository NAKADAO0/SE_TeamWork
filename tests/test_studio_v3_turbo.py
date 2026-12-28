"""Unattended Turbo path via the real background supervisor.

The initial run creation authorizes Turbo and the workspace backend. There are
no manual confirm/start/retry API commands after that request. Test transport
substitutes only deterministic model JSON/CLI process/probe; actual gate and
real loopback HTTP/pytest are authoritative.
"""
import json
import sqlite3
from contextlib import closing
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from backend.api import create_app
from backend.studio import acceptance, contract_gate
from test_studio_v3_full_pipeline import FixtureProvider, inputs, install_fixtures, ROLE, WEB_TEST


TURBO_QA = r"""import os
import socket
import subprocess
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from app.main import app

@pytest.fixture(scope="module")
def endpoint():
    configured = os.environ.get("LIVE_HTTP_BASE_URL")
    if configured:
        yield configured
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                            "--host", "127.0.0.1", "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 12
        with httpx.Client(trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    if client.get(url + "/health", timeout=.4).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if proc.poll() is not None:
                    pytest.fail("service exited before health")
                time.sleep(.1)
            else:
                pytest.fail("loopback service not ready")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(3)


def test_ac_flow_01_1(endpoint):
    with httpx.Client(trust_env=False) as client:
        response = client.post(endpoint + "/quote", json={"units": 3})
        assert response.status_code == 200
        assert response.json() == {"total": 21}


def test_ac_flow_02_1(endpoint):
    with httpx.Client(trust_env=False) as client:
        response = client.post(endpoint + "/quote", json={"units": 4})
        assert response.status_code == 200
        assert response.json() == {"total": 28}


def test_ac_flow_03_1(endpoint):
    with httpx.Client(trust_env=False) as client:
        response = client.post(endpoint + "/quote", json={"units": -1})
        assert response.status_code == 422


def test_unit_coverage_and_health():
    # Separate API unit test measures host-code branch coverage; the three
    # business scenarios above already used real loopback HTTP.
    client = TestClient(app)
    assert client.get("/health").json() == {"ok": True}
    assert client.post("/quote", json={"units": 2}).json() == {"total": 14}
    assert client.post("/quote", json={"units": -2}).status_code == 422
"""


class TurboProvider(FixtureProvider):
    def stage(self,kind,context):
        result=super().stage(kind,context)
        if kind=="synthesis" and context.get("stage")=="product":
            # This product has no GUI. Do not accept a redundant visual review
            # section as a new UI obligation.
            roles={p["id"]:p.get("role",{}).get("id") for p in context.get("proposals",[])}
            for decision in result["decisions"]:
                if roles.get(decision["proposal_id"])=="design_qa":
                    decision.update(disposition="rejected",reason="API-only product; no graphical surface")
        return result

    def plan(self, payload):
        raw=super().plan(payload)
        raw["tasks"][2]["acceptance"] += ["件数3返回21", "件数4返回28", "负数返回HTTP422",
                                           "校验正整数输入", "查询固定单价", "计算并返回总价"]
        # Follow the generated rulebook's module ownership. Scaffold and QA
        # stay frozen/host-generated even while grouped in the module lane.
        raw["workstreams"]=[dict(id="WP1",title="M-CORE",summary="Complete quote API and independent acceptance",
                                 task_ids=[t["id"] for t in raw["tasks"]],layer=1)]
        return raw

    def complete(self,messages,**kwargs):
        if not ROLE.get():
            try:
                payload=json.loads(messages[1]["content"])
            except (ValueError,KeyError,IndexError):
                payload={}
            if all(key in payload for key in ("checks","target","stage")):
                sources=tuple(contract_gate._source_texts(payload["target"]))
                rows=[]
                choices={
                    "FLOW-01.1":["件数3返回21",'response.json() == {"total": 21}',"VALUES('CNY', 7)"],
                    "FLOW-02.1":["件数4返回28",'response.json() == {"total": 28}',"unit_price * ?"],
                    "FLOW-03.1":["负数返回HTTP422","response.status_code == 422","Field(gt=0)"],
                    "FLOW-04.1":["校验正整数输入","response.status_code == 422","Field(gt=0)"],
                    "FLOW-04.2":["查询固定单价","unit_price * ?","VALUES('CNY', 7)"],
                    "FLOW-04.3":["计算并返回总价",'response.json() == {"total": 21}',"return db.execute"],
                }
                for check in payload["checks"]:
                    ac=check["criterion"]["ac_id"]
                    quote=next((q for q in choices.get(ac,[]) if any(q in text for text in sources)),None)
                    rows.append([ac, bool(quote), quote or "fixture cannot locate criterion-specific evidence"])
                self.calls.append("audit:"+payload["stage"])
                return json.dumps({"rows":rows},ensure_ascii=False)
        return super().complete(messages,**kwargs)


def test_turbo_v3_runs_from_user_goal_without_manual_stages(tmp_path,monkeypatch):
    f=inputs()
    f["files"][WEB_TEST]=TURBO_QA
    provider=TurboProvider(f)
    calls=install_fixtures(monkeypatch,provider,repair=True)
    monkeypatch.setenv("WF_SUPERVISOR_MODE","bounded")
    with TestClient(create_app(tmp_path/"studio.sqlite")) as client:
        response=client.post("/studio/runs",json=dict(source=f["goal"],input_mode="requirements",design_flow="v3",
                        coding_worker_default="codex_workspace",roundtable=True,coordinated=True,turbo=True,auto_route=False))
        assert response.status_code==201,response.text
        rid=response.json()["id"]
        url="/studio/runs/"+rid
        deadline=time.monotonic()+90
        last={}
        while time.monotonic()<deadline:
            last=client.get(url).json()
            if last["status"] in ("failed","needs_input","needs_resolution","paused"):
                pytest.fail(str((last["stage"],last["status"],last.get("error"),last.get("design_blockers"),
                                 last.get("stages",{}).get(last["stage"]),provider.calls))[:10000])
            result=client.get(url+"/orchestration-execution")
            if result.status_code==200:
                state=result.json()["state"]
                if state["status"]=="complete":
                    break
                if state["status"] in ("failed","awaiting_approval","paused"):
                    pytest.fail(str((state["status"],state.get("report"),state.get("lane_failures"),
                                     state.get("lanes",{}).get("WP1"),provider.calls))[:10000])
            time.sleep(.2)
        else:
            pytest.fail(str((last.get("stage"),last.get("status"),last.get("error"),last.get("supervisor_actions"),provider.calls))[:10000])
        assert len(calls)==2 and not provider.legacy_dev
        assert all(last["stages"][s]["confirmed_by"]=="superagent" for s in ("requirements","product","architecture"))
        assert {a["action"] for a in last["supervisor_actions"]}>={"confirm","execute"}
        assert {ac["verify_method"] for rule in last["project_rules"]["structured"]["rules"] for ac in rule["acceptance_criteria"]}=={"live_http_smoke"}
        assert state["options"]["auto_supervise"] and state["options"]["turbo"]
        assert state["lanes"]["WP1"]["worker_result"]["cli_invoked"] is True
        report=state["report"]
        assert report["passed"] and report["test_summary"]["coverage"]>=80
        assert acceptance.valid_evidence(report,report["commit_sha"],state["options"]["acceptance_digest"])
        assert contract_gate.verified(last["project_rules"]["structured"],report)
        with closing(sqlite3.connect(tmp_path/"execution_events.sqlite3")) as records:
            actual=[(seq,kind,json.loads(value)) for seq,kind,value in records.execute(
                "SELECT seq,type,body FROM execution_events WHERE run_id=? ORDER BY seq",(rid,))]
        starts=[seq for seq,kind,d in actual if kind=="codex_worker.started" and d.get("lane")=="WP1"]
        failed=[seq for seq,kind,d in actual if kind=="node.status" and d.get("node")=="gate_node"
                and d.get("workstream_id")=="WP1" and d.get("test_summary",{}).get("failed",0)>0]
        assert len(starts)==2 and failed and starts[0]<failed[0]<starts[1]
        archive=client.get(url+"/workspace-archive")
        assert archive.status_code==200,archive.text
        candidate=tmp_path/"turbo-candidate.zip"
        candidate.write_bytes(archive.content)
        from tools.verify_acceptance import recheck
        assert recheck(candidate,state["design"],state["options"])["passed"]
        # No manual command is issued by this fixture after creation.
        events=client.get(url+"/events").json()
        assert not any(e.get("type")=="command.confirm" and "SuperAgent" not in str(e) for e in events)

