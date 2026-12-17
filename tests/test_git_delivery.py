import json
import pytest
from backend.studio import git_delivery as gd


def feature(**kwargs):
    return gd.Feature(**dict({"goal":"reject blank names","source":"backend/sample.py","test":"tests/test_sample.py"},**kwargs))


def test_dependency_order():
    changes=gd.Change(title="increment",features=[
        feature(),feature(source="backend/b.py",test="tests/test_b.py"),
        feature(test="tests/test_c.py",depends_on=["F2"])])
    assert [n["deps"] for n in gd.plan(changes)]==[[],[],["F1","F2"]]


@pytest.mark.parametrize("invalid",[dict(source="backend/../secrets.py"),dict(test="tests/conftest.py"),dict(depends_on=["F1"])])
def test_reject_invalid_plan(invalid):
    with pytest.raises(ValueError):
        gd.plan(gd.Change(title="increment",features=[feature(**invalid)]))


@pytest.mark.parametrize("states,expected",[
    ([], "ci"),(["SUCCESS","IN_PROGRESS"],"ci"),(["FAILURE","SUCCESS"],"failed"),
    (["SUCCESS","SKIPPED"],"passed"),(["SKIPPED"],"ci")])
def test_ci(states,expected):
    info=dict(headRefOid="abc",baseRefName="main",statusCheckRollup=[dict(name="test",conclusion=s) for s in states])
    assert gd.check_results(dict(head="abc"),info)[0]==expected
    assert gd.check_results(dict(head="other"),info)==("stale",[])


def test_router_with_real_git_and_pytest(tmp_path,monkeypatch):
    monkeypatch.setattr(gd,"DATA",tmp_path)
    repo=tmp_path/"repo"
    repo.mkdir()
    box=gd.Sandbox(repo)
    box.initialize()
    for directory in ("backend","tests"):
        (repo/directory).mkdir()
    (repo/"backend/sample.py").write_text("def valid(s):\n    return True\n")
    (repo/"tests/test_sample.py").write_text("from backend.sample import valid\n\ndef test_old():\n    assert valid('a')\n")
    for target in ("test_agent_routes","test_sandbox_flow"):
        (repo/f"tests/{target}.py").write_text("def test_ok():\n    assert True\n")
    box.git("add",".")
    box.git("commit","-m","baseline")
    monkeypatch.setattr(gd,"checkout",lambda job:box)
    change=gd.Change(title="increment",features=[feature()])
    job=dict(id="123abc",base=box.git("rev-parse","HEAD"),nodes=gd.plan(change),events=[])
    responses=iter([
        dict(code="def test_compat_existing():\n    assert False\ndef test_new_behavior():\n    assert not valid('')"),
        dict(code="def test_compat_existing():\n    assert valid('a')\ndef test_new_behavior():\n    assert not valid('')"),
        dict(edits=[dict(path="backend/sample.py",before="return True",after="return bool(s)")])])
    monkeypatch.setattr(gd,"model",lambda *args:next(responses))
    gd.run(job)
    stored=json.loads((tmp_path/job["id"]/"run.json").read_text(encoding="utf8"))
    assert stored["status"]=="verified",stored["events"][-1]
    assert [e["passed"] for e in stored["events"] if e["action"]=="compatibility"]==[False,True]
    assert box.git("rev-list","--count",job["base"]+"..HEAD")=="2"
    box.git("commit","--allow-empty","-m","stale")
    with pytest.raises(ValueError,match="变化"):
        gd.publish(job,box)


@pytest.mark.parametrize("events", [[], [{"action":"Gate","commit":"old"}], [{"action":"commit","commit":"new"}]])
def test_publish_requires_matching_gate_before_network(events):
    with pytest.raises(ValueError,match="审查证据"):
        gd.publish(dict(events=events,head="new"),None)
