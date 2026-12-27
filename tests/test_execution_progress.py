import json
import time
import pytest
from backend.studio import execution_progress as progress, incident, execution_limits, long_runs
from backend.studio.execution_core import ExecutionCore


@pytest.fixture
def core(tmp_path):
    engine = ExecutionCore(tmp_path)
    yield engine
    engine.close()


def test_replay_and_latency(core):
    core.emit("r","node.status",dict(workstream_id="WP1",status="running",test_summary="x"*1000000))
    core.emit("r","model.usage",dict(usage=dict(total_tokens=25)))
    with core.db() as db:
        db.execute("INSERT INTO execution_events(run_id,type,body) VALUES('r','budget.stop','{\"reason\":\"debug\"}')")
    expected = progress.summary(core,"r")
    assert expected["reason"]=="debug" and expected["status"]=="paused"
    assert expected["model_usage"]["reported_total_tokens"]==25
    assert expected["last_seq"]==3
    with core.db() as db:
        progress.rebuild(db)
    times=[]
    for _ in range(100):
        start=time.perf_counter()
        result=progress.summary(core,"r")
        size=len(json.dumps(result).encode())
        times.append((time.perf_counter()-start)*1000)
        assert result==expected and size<100000
    print("summary bytes", size,"p95 ms", sorted(times)[94])
    assert sorted(times)[94]<100
    assert "test_summary" not in progress.compact(core.events("r")[0]["data"])


def test_budget_restart(tmp_path):
    engine=ExecutionCore(tmp_path)
    def use(ac):
        execution_limits.Limits(engine,"r",{}).call(("debug","WP1:qa_contract:tests/test_auth.py:"+ac))
    try:
        for ac in "ABCD":
            use(ac)
        use("A")
        use("A")
    finally:
        engine.close()
    engine=ExecutionCore(tmp_path)
    try:
        with pytest.raises(long_runs.Exhausted):
            use("A")
        with engine.db() as db:
            assert db.execute("SELECT used FROM execution_counts WHERE kind='calls'").fetchone()==(6,)
            db.execute("INSERT INTO execution_pause VALUES('r',2,'stop')")
        with pytest.raises(long_runs.Exhausted):
            use("D")
    finally:
        engine.close()


def test_single_writer(core):
    with incident.lease(core.directory,"r"):
        with pytest.raises(ValueError):
            with incident.lease(core.directory,"r"):
                pytest.fail()
    with incident.lease(core.directory,"r"):
        pass


@pytest.mark.parametrize("failure,action",[("usage limit","wait_provider"),("HTTP 402","check_billing"),
    ("finish_reason=length","split_generation"),("timeout","probe_provider")])
def test_deduplicate(core,failure,action):
    state=dict(run_id="r",main_commit="abc",options=dict(acceptance_digest="v1"))
    a=incident.route(core,state,"runtime",failure)
    assert a["action"]==action
    assert a==incident.route(core,state,"runtime",failure)
    assert len(core.events("r"))==1
    assert incident.route(core,dict(state,main_commit="xyz"),"runtime",failure)["id"]!=a["id"]
    state["options"]["acceptance_digest"]="v2"
    assert incident.route(core,state,"runtime",failure)["id"]!=a["id"]


def test_api_without_checkpoint_reads(core,monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.studio.execution_api import execution_router
    from backend.studio import storage
    store=SimpleNamespace(_execution_core=core,_execution_threads={})
    monkeypatch.setattr(storage,"read",lambda *_:{})
    monkeypatch.setattr(core,"read",lambda *_:pytest.fail("full read"))
    app=FastAPI()
    app.include_router(execution_router(store))
    core.emit("r","node.status",dict(status="running",node="execution"))
    core.emit("r","node.status",dict(status="running",workstream_id="WP1",test_summary="secret detail"))
    core.emit("r","execution.settled",dict(status="complete"))
    with TestClient(app) as client:
        root="/studio/runs/r/"
        times=[]
        for _ in range(100):
            start=time.perf_counter()
            resp=client.get(root+"execution-summary")
            times.append((time.perf_counter()-start)*1000)
            assert resp.json()["last_seq"]==3 and len(resp.content)<100000
        print("endpoint bytes",len(resp.content),"p95 ms",sorted(times)[94])
        assert sorted(times)[94]<100
        assert client.get(root+"execution-events?after=2").json()["events"][0]["id"]==3
        body=client.get(root+"orchestration-stream?after=1&compact=true",headers={"Last-Event-ID":"2"}).text
        assert "id: 3" in body and "id: 2" not in body and "execution.idle" in body


def test_supervised_gate(core,monkeypatch):
    from test_recovery import Reviewed,blueprint
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED","0")
    core.provider=Reviewed(fail_always=True)
    state=core.execute("blocked",*blueprint(),dict(recovery=True,turbo=True,auto_supervise=True,max_retries=0))
    assert state["status"]=="awaiting_approval"
    assert not (state.get("report") or {}).get("passed")
    with core.db() as db:
        assert db.execute("SELECT count(*) FROM execution_incidents").fetchone()==(1,)


def test_model_replay_bound_to_parent_and_baseline(core, monkeypatch):
    from unittest.mock import Mock
    from backend.studio import autonomy
    state=dict(run_id="r",main_commit="a",design={},options=dict(
        acceptance_digest="v1",project_policy=dict(structured=dict(rules=[]))))
    client=Mock()
    client.complete.return_value='{"cause":"missing dependency","action":"defer"}'
    monkeypatch.setattr(autonomy.chat_models,"provider",lambda *a,**kw:client)
    token=execution_limits.active.set(execution_limits.Limits(core,"r",{}))
    try:
        for commit,digest in [("a","v1"),("a","v1"),("b","v1"),("b","v2")]:
            state["main_commit"]=commit
            state["options"]["acceptance_digest"]=digest
            autonomy.propose(core,state,{}, {}, {})
        assert client.complete.call_count==3
    finally:
        execution_limits.active.reset(token)


def test_chunk_boundary_and_deadline(core):
    from backend.studio.review_cache import fragments
    src="a=1\n"*10+"@decorator\ndef foo():\n    return 0\n"
    chunks=list(fragments("app.py",src,50))
    assert chunks[1][1].startswith("@decorator")
    assert "".join(body for _,body in chunks)==src

    class Model:
        timeout=480
        def complete(self,messages):
            return self.timeout
    model=Model()
    limits=execution_limits.Limits(core,"r",{})
    with execution_limits.lane_window(True):
        assert 0<execution_limits.Resilient(model,limits,"review").complete([])<=120
        assert 0<execution_limits.Resilient(model,limits,"coding").complete([])<=240
    assert model.timeout==480
