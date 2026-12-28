"""Formal same-version Codex transport recovery; deterministic local CLI seam."""
import json
import time
from contextlib import closing

from fastapi.testclient import TestClient
from backend.api import create_app
from backend.store import PlanStore
from backend.studio import codex_worker, storage
from backend.studio.execution_core import ExecutionCore
from test_studio_codex_e2e import FixtureProvider, fixed_inputs, LANE, SOURCE, event_rows


def test_terminal_transport_failure_explicit_hitl_recheck(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    monkeypatch.setenv("WF_CODEX_WORKSPACE", "1")
    monkeypatch.setattr(codex_worker, "capability_probe", lambda: dict(available=True, reason="fixture"))
    monkeypatch.setattr(codex_worker, "isolation_available", lambda: True)
    provider = FixtureProvider()
    cores = []
    def factory(directory):
        core = ExecutionCore(directory, provider)
        cores.append(core)
        return core
    monkeypatch.setattr("backend.studio.execution_api.ExecutionCore", factory)
    calls = []
    def transport(root, request, timeout, cancel):
        calls.append(request)
        if len(calls) <= 2:
            return dict(reason="exit", exit_code=1, stderr="connection reset")
        p = root / SOURCE
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text("def value(): return 42\n")
        return dict(reason="exit", exit_code=0)
    monkeypatch.setattr(codex_worker, "run_workspace", transport)

    path = tmp_path / "studio" / "plans.sqlite3"
    with TestClient(create_app(path)) as client:
        store = PlanStore(path)
        run = storage.create(store, "retry", "spec", dict(product="test",scope={},modules=[],constraints=[]))
        rid = run["id"]
        design, plan = fixed_inputs()
        with closing(store.connect()) as db, db:
            db.execute("UPDATE revisions SET document=? WHERE plan_id='chat-demo' AND revision=1", (json.dumps(plan),))
            db.executemany("INSERT INTO artifacts VALUES ('chat-demo',1,?,?)", [
                ("confirmation", json.dumps(dict(execution_plan_id="EX-1"))),
                ("execution", json.dumps(dict(execution_plan_id="EX-1", compiled=True))),
            ])
        storage.change(store,rid,"fixture",mutate=lambda s:s.update(plan_ref=dict(plan_id="chat-demo",revision=1),detailed_design=design))
        url = f"/studio/runs/{rid}"
        body = dict(max_retries=1,timeout=60,lane_config={LANE:dict(coding_worker="codex_workspace",
                           max_local_repairs=3,lane_timeout_s=240)})
        response = client.post(url+"/orchestration-execute",json=body)
        assert response.status_code==202,response.text

        def wait_terminal():
            deadline=time.monotonic()+80
            while time.monotonic()<deadline:
                response=client.get(url+"/orchestration-execution")
                if response.status_code==200:
                    state=response.json()["state"]
                    if state["status"] in ("complete","failed","paused","awaiting_approval"):
                        return state
                time.sleep(.1)
            raise AssertionError("timed out")
        state=wait_terminal()
        assert state["status"]=="awaiting_approval",state["status"]
        info=state["lanes"][LANE]["worker_result"]
        assert info["recovery_action"]=="retry_same_version"
        first=info["candidate_id"]
        assert len(calls)==2
        prior_budget=codex_worker.repair_router.remaining(cores[0],first)
        task=state["lanes"][LANE]["tasks"][0]["id"]
        response=client.post(url+"/orchestration-hitl",json=dict(task_id=task,recheck=True,
                            checkpoint=state["checkpoint_id"],comment="Retry known terminal failure"))
        assert response.status_code==200,response.text
        final=wait_terminal()
        assert final["status"]=="complete",final["status"]
        assert final["report"]["passed"] and len(calls)==3
        second=final["lanes"][LANE]["worker_result"]["candidate_id"]
        assert second!=first
        assert codex_worker.repair_router.remaining(cores[0],second)==(prior_budget[0],prior_budget[1]-1)
        assert not provider.unexpected_dev
