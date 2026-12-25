import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.store import PlanStore
from backend.studio import chat_delivery as cd, storage, chat_guard
from backend.studio.execution_api import close_execution, core_for
from backend.studio.sandbox import Sandbox


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = Sandbox(tmp_path / "external project")
    repo.initialize()
    repo.git("checkout", "-b", "feature")
    (repo.root / "app.py").write_bytes(b"answer = 42\n")
    repo.commit("baseline")
    monkeypatch.setenv("STUDIO_REPOSITORIES", json.dumps({"example": str(repo.root)}))
    store = PlanStore(tmp_path / "state" / "studio.sqlite3")
    store.initialize()
    storage.initialize(store)
    rid = storage.create(store, "change", "requirements", {})["id"]
    engine = core_for(store)
    app = FastAPI()
    app.include_router(cd.router(store), prefix="/studio")
    try:
        with TestClient(app) as client:
            yield store, engine, repo, client, rid
    finally:
        close_execution(store)


def test_import(project):
    store, engine, repo, client, rid = project
    def metadata():
        return [repo.git(*args.split()) for args in ("show-ref", "status --porcelain", "worktree list", "rev-parse HEAD")]
    api = "/studio/runs/" + rid + "/import-baseline"
    body = dict(repo_id="example", revision="feature", files=["app.py"], trusted_local_tests=True)
    assert client.get("/studio/repositories").json()[0]["branch"] == "feature"
    assert client.post(api, json=dict(body, files=[])).status_code == 422
    assert client.post(api, json=dict(body, trusted_local_tests=False)).status_code == 403
    for override in (dict(repo_id="unknown"), dict(revision="--help"), dict(revision="missing"), dict(files=["../x"])):
        res = client.post(api, json=dict(body, **override))
        assert res.status_code in (404,422), res.text
    (repo.root/"app.py").write_text("dirty")
    assert client.post(api, json=body).status_code == 409
    before = metadata()
    response = client.post(api, json=dict(body, committed_only=True))
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["repository"]["dirty"]
    assert metadata() == before
    state["detailed_design"] = dict(repo_layout=[dict(path="app.py",role="backend")])
    plan = dict(tasks=[dict(id="T",target_files=["app.py"],depends_on=[])],
                workstreams=[dict(id="L",task_ids=["T"])])
    iteration = cd.iteration_for(state,plan)
    assert iteration["delta"]["files"] == ["app.py"]
    child = dict(parent=rid, baseline="new", delta=dict(files=["child.py"]))
    assert cd.iteration_for(dict(state, iteration=child), plan) == child
    base = engine.workspace(iteration["parent"])
    assert base.git("rev-parse","HEAD") == iteration["baseline"] == before[-1]
    assert (base.root/"app.py").read_bytes() == b"answer = 42\n"
    assert not base.git("remote")
    assert client.post(api, json=dict(body, committed_only=True)).status_code == 409


def test_lineage(project):
    store, engine, repo, client, rid = project
    def child(parent, version):
        state = storage.create(store,"next","requirements",{})
        return storage.change(store,state["id"],"iteration.created",mutate=lambda s:s.update(
            project_id=rid, version=version, iteration=dict(parent=parent, baseline=str(version), change="next")))["id"]
    b = child(rid,1)
    c = child(b,2)
    d = child(rid,3)
    result = client.get("/studio/runs/"+c+"/lineage").json()
    assert result["root_run_id"] == rid
    versions = {v["run_id"]:v for v in result["versions"]}
    assert versions[c]["parent_run_id"] == b
    assert versions[d]["parent_run_id"] == rid
    assert len(versions) == 4


def test_rtm(project, monkeypatch):
    store,engine,repo,client,rid = project
    ws = engine.workspace(rid)
    ws.initialize()
    (ws.root/"app.py").write_text("x=1")
    sha = ws.commit("verified")
    state = storage.change(store,rid,"spec",mutate=lambda s:s.update(
        spec=dict(requirements=[dict(id="R")],modules=[dict(id="M",requirement_ids=["R"])])))
    chat_guard.enable(engine,rid,state)
    report = dict(passed=True,commit_sha=sha,acceptance_digest="digest",baseline=dict(cases={"R":"test_key"}),
                  checks=[dict(check_id=k,status="passed",commit=sha,baseline_digest="digest") for k in ("main.verify","case.R")])
    execution = dict(run_id=rid,status="complete",options=dict(acceptance_digest="digest"),
                     plan=dict(tasks=[dict(id="T",requirement_ids=["R"],module_ids=["M"],target_files=["app.py"])]),
                     lanes={"L":dict(tasks=[dict(id="T",status="done")],status="merged",sandbox=dict(commit_sha=sha))},
                     design={},report=report)
    monkeypatch.setattr(engine,"read",lambda _:execution)
    url = "/studio/runs/"+rid+"/rtm"
    assert not client.get(url).json()["releasable"]
    chat_guard.seal(engine,execution,report)
    result = client.get(url).json()
    assert result["releasable"] and result["coverage"] == 1, result
    (ws.root/"app.py").write_text("x=2")
    assert client.get(url).json()["evidence_status"] == "stale"


def test_offline_suite(project, tmp_path, monkeypatch):
    *_,client,rid = project
    monkeypatch.setattr(cd,"BENCHMARK_PATH",tmp_path/"report.json")
    assert client.get("/studio/chat-benchmark").json()["status"] == "not_run"
    from tools.verify_chat_delivery import run
    result = run(cd.BENCHMARK_PATH)
    assert result["status"] == "passed" and result["false_green_rate"] == 0
    assert client.get("/studio/chat-benchmark").json() == result

