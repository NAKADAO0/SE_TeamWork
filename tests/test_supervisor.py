import json
import time
from copy import deepcopy
import pytest

from backend.studio import supervisor as sup, recovery
from backend.studio.execution_core import ExecutionCore
from test_recovery import engine


@pytest.fixture
def batch(monkeypatch, engine):
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "bounded")
    keys = ["A", "B", "C", "D"]
    state = dict(
        run_id="demo",
        options={
            "recovery": True,
            "acceptance_digest": "a",
            "supervisor_mode": "bounded",
            "parallelism": 1,
        },
        blackboard={"base_commit": "base", "active_constraints": []},
        plan=dict(
            tasks=[dict(id=k, target_files=[k]) for k in keys],
            workstreams=[dict(id=k, task_ids=[k]) for k in keys],
        ),
        lanes={},
        design={
            "engineering_v2": {
                "components": [dict(id="provider", provides=["account"])]
            }
        },
    )
    state["plan"]["tasks"][-1].update(
        component_id="provider", contract_refs=["account"]
    )
    for k in keys[:2]:
        state["lanes"][k] = dict(
            id=k,
            status="awaiting_approval",
            tasks=[
                dict(
                    test_summary=dict(
                        stderr="sqlite3.OperationalError: no such column: users.email PRIVATE_TOKEN",
                        base_commit="base",
                        contract_id="account",
                    )
                )
            ],
        )
    deps = {k: set() for k in keys}
    monkeypatch.setattr(engine, "_deps", lambda _: deps)
    return state, deps


def routed(engine, s):
    result = engine._route(s)
    return (
        result
        if isinstance(result, str)
        else [send.arg["lane"]["id"] for send in result]
    )


def test_shadow_and_bounded(engine, batch, monkeypatch):
    s, deps = batch
    original = deepcopy(s)
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "shadow")
    assert routed(engine, dict(s, **sup.observe(engine, s, deps))) == ["C"]
    assert s == original
    assert [e["type"] for e in engine.events("demo")] == ["supervisor.proposed"]
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "bounded")
    s.update(sup.observe(engine, s, deps))
    for _ in range(2):
        assert routed(engine, s) == ["D"]
    events = engine.events("demo")
    assert len([e for e in events if e["type"] == "supervisor.applied"]) == 1
    assert "PRIVATE_TOKEN" not in json.dumps(events)
    s["lanes"]["D"] = dict(status="merged")
    assert routed(engine, s) == ["C"]
    assert engine.events("demo")[-1]["type"] == "supervisor.rejected"


@pytest.mark.parametrize(
    "key,value",
    [
        ("base_commit", "other"),
        ("base_commit", ""),
        ("contract_id", "other"),
        ("stderr", "sqlite3.OperationalError: no such column: users.id"),
        ("stderr", "no such column: email"),
        ("category", "billing"),
    ],
)
def test_no_false_group(batch, key, value):
    s, deps = batch
    s["lanes"]["A"]["tasks"][0]["test_summary"][key] = value
    assert not sup.propose(sup.snapshot(s, deps))


def test_revision_restart_rollback_and_file_ownership(engine, batch, monkeypatch):
    s, deps = batch
    s["lanes"]["D"] = dict(status="merged", merged_commit="xyz")
    s["plan"]["tasks"][2]["target_files"] = ["A"]
    updates = sup.observe(engine, s, deps)
    s["lanes"].update(updates["lanes"])
    reopened = ExecutionCore(engine.directory)
    try:
        sup.observe(reopened, s, deps)
        events = sup.history(reopened, "demo", s["options"])["events"]
        requests = [e for e in events if e["kind"] == "applied"]
        assert len(requests) == 1 and requests[0]["action"] == "request_revision"
        assert requests[0]["affected_lanes"] == ["A", "B"]
    finally:
        reopened.close()
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    assert routed(engine, s) == "human"
    waits = recovery.schedule(s, deps)[1]
    assert "修订" in waits["A"]["reason"]
    assert waits["C"]["owners"] == ["A"]
    assert s["lanes"]["D"]["status"] == "merged"


@pytest.mark.parametrize(
    "invalid", ["action", "evidence_refs", "snapshot_digest", "timeout", "raise"]
)
def test_reject(engine, batch, monkeypatch, invalid):
    s, deps = batch

    def fake(snapshot):
        if invalid == "timeout":
            time.sleep(0.1)
        if invalid == "raise":
            raise ValueError()
        snapshot["ready"].clear()
        return [{invalid: "approve"}]

    monkeypatch.setattr(sup, "propose", fake)
    monkeypatch.setattr(sup, "TIMEOUT", 0.01)
    result = sup.observe(engine, s, deps)
    assert routed(engine, dict(s, **result)) == ["C"]
    assert [e["type"] for e in engine.events("demo")] == ["supervisor.rejected"]


def test_milestone_precedes_files_and_sorting(engine, batch):
    s, deps = batch
    s["options"]["milestones"] = [
        dict(id="m1", lanes=["D"]),
        dict(id="m2", lanes=["A", "B", "C"]),
    ]
    s["plan"]["tasks"][2]["target_files"] = ["D"]
    assert routed(engine, s) == ["D"]
    s["lanes"]["D"] = dict(status="merged")
    assert routed(engine, s) == "regression"
    s["regressions"] = [dict(id="m1")]
    assert routed(engine, s) == ["C"]
    s["lanes"]["C"] = dict(status="merged")
    assert routed(engine, s) == "human"


def test_budget_priority_and_permissions(engine, batch):
    s, deps = batch
    s["lanes"] = {}
    deps["B"] = {"D"}
    s["supervisor_budget"] = {"calls": dict(limit=10, left=2)}
    s.update(sup.observe(engine, s, deps))
    assert routed(engine, s) == ["D"]
    s["options"].pop("supervisor_mode")
    assert routed(engine, s) == ["A"]
    assert not sup.observe(engine, s, deps)
    s["options"]["supervisor_mode"] = "shadow"
    assert routed(engine, s) == ["A"]


def test_merge_checkpoint(engine, batch, tmp_path):
    s, deps = batch
    engine.bind_directory("demo", tmp_path)
    root = engine.workspace("demo")
    root.initialize()
    root.commit("base")
    result = engine._merge(s)
    assert result["supervisor_priority"]["owner"] == "D"
    assert routed(engine, dict(s, **result)) == ["D"]


def test_no_trigger(engine, batch, monkeypatch):
    s, deps = batch
    s["lanes"].pop("B")
    monkeypatch.setattr(sup, "propose", lambda view: pytest.fail("unnecessary call"))
    assert sup.observe(engine, s, deps) == {"supervisor_priority": None}
    assert not engine.events("demo")


def test_contract_refs_from_plan_and_immutable_replay(engine, batch, monkeypatch):
    s, deps = batch
    for task, key in zip(s["plan"]["tasks"], ["A", "B"]):
        task["contract_refs"] = ["account"]
        summary = s["lanes"][key]["tasks"][0]
        summary["id"] = key
        summary["test_summary"].pop("contract_id")
    result = sup.observe(engine, s, deps)
    assert result["supervisor_priority"]["owner"] == "D"
    monkeypatch.setattr(
        sup, "propose", lambda _: pytest.fail("proposal was already recorded")
    )
    assert sup.observe(engine, s, deps) == result


def test_real_checkpoint_preserves_mode_and_approval(tmp_path, monkeypatch):
    from test_recovery import Reviewed, blueprint

    monkeypatch.setenv("WF_SUPERVISOR_MODE", "shadow")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    core = ExecutionCore(tmp_path, Reviewed(fail_always=True))
    try:
        state = core.execute(
            "p4-check",
            *blueprint(),
            dict(recovery=True, max_retries=0, supervisor_mode="bounded"),
        )
        assert state["status"] == "awaiting_approval"
        assert state["options"]["supervisor_mode"] == "shadow"
        assert state["lanes"]["WP1"]["base_commit"]
    finally:
        core.close()
    core = ExecutionCore(tmp_path, Reviewed())
    try:
        monkeypatch.setenv("WF_SUPERVISOR_MODE", "bounded")
        assert core.read("p4-check")["supervision"]["mode"] == "shadow"
        monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
        with pytest.raises(ValueError, match="接管"):
            core.execute("p4-check")
        core.hitl(
            "p4-check",
            "T1",
            "app/value.py",
            "def value(): return 42\n",
            checkpoint=state["checkpoint_id"],
        )
        resumed = core.execute("p4-check")
        assert resumed["report"]["passed"] and resumed["status"] == "complete"
    finally:
        core.close()


def test_merge_conflict_does_not_start_debug(engine, batch, tmp_path, monkeypatch):
    s, deps = batch
    engine.bind_directory("demo", tmp_path)
    root = engine.workspace("demo")
    root.initialize()
    root.commit("base")
    s["lanes"] = {
        lane: dict(status="passed", tasks=[], sandbox={}) for lane in ("A", "B")
    }
    monkeypatch.setattr(
        type(root), "merge", lambda self, key: ["conflict.py"] if key == "A" else []
    )
    monkeypatch.setattr(
        "backend.studio.debug_agent.run_debug_agent",
        lambda **kw: pytest.fail("unsafe merge edit"),
    )
    result = engine._merge(s)
    assert result["lanes"]["A"]["status"] == "awaiting_approval"
    assert result["lanes"]["B"]["status"] == "merged"
    assert routed(engine, dict(s, **result)) == ["C"]


def test_unowned_duplicate_is_one_joint_wait(engine, batch):
    s, deps = batch
    s["design"] = {}
    result = sup.observe(engine, s, deps)
    s["lanes"].update(result["lanes"])
    assert routed(engine, s) == ["C"]
    assert "联合接管" in recovery.schedule(s, deps)[1]["A"]["reason"]
    assert (
        sup.history(engine, "demo", s["options"])["events"][0]["action"]
        == "request_human"
    )
    s["lanes"]["C"] = dict(status="merged")
    s["lanes"]["D"] = dict(status="merged")
    assert routed(engine, s) == "human"


def test_quota_resume_deadline():
    from datetime import datetime, timedelta
    start = datetime.now().astimezone().replace(hour=23, minute=55, second=0, microsecond=0)
    error = "Codex CLI ERROR: you hit your usage limit. try again at 12:05 AM."
    due = start + timedelta(minutes=11)
    assert not sup.quota_due(error, start.isoformat(), due - timedelta(seconds=1))
    assert sup.quota_due(error, start.isoformat(), due)
    assert not sup.quota_due(error, start.isoformat(), due + timedelta(days=1))
    assert not sup.quota_due("other error", start.isoformat(), due)


def test_quota_resume_guards(engine, monkeypatch):
    from unittest.mock import Mock
    store = Mock()
    rid = "quota-test"
    caps = dict(calls=200, task_calls=25, generations=3, debug=6, identical=2)
    state = dict(checkpoint_id="cp", execution_limits=dict(caps=caps), waiting={"WP5": {}})
    monkeypatch.setattr(sup, "quota_due", lambda *args: True)
    with engine.db() as db:
        db.execute("INSERT INTO execution_events(run_id,type,body) VALUES(?,?,?)", (rid,"execution.error","{}"))
        db.execute("INSERT INTO execution_pause(run_id,requested) VALUES(?,1)", (rid,))
    assert not sup.resume_quota(store, engine, rid, state)
    with engine.db() as db:
        db.execute("UPDATE execution_pause SET requested=0 WHERE run_id=?", (rid,))
    assert sup.resume_quota(store, engine, rid, state)
    assert store.supervised_launch.call_args.args[1].execution_limits.calls == 200
    assert not sup.resume_quota(store, engine, rid, state)
    store.supervised_launch.assert_called_once()


def test_traceback_owner_only_unique_merged_source():
    state = dict(plan=dict(tasks=[dict(id="t", target_files=["app/routes.py"])],
                           workstreams=[dict(id="a", task_ids=["t"])]),
                 lanes={"a": dict(status="merged")})
    trace = r"app\routes.py:291: in add_loan"
    assert sup.traceback_owner(state, trace) == ("a", "t", "app/routes.py")
    assert not sup.traceback_owner(state, "tests/test_auth.py:14: in test_auth")
    state["lanes"]["a"]["status"] = "pending"
    assert not sup.traceback_owner(state, trace)


def test_refresh_requires_current_frozen_content(tmp_path):
    from backend.studio.acceptance import fingerprint
    state = dict(design={}, options=dict(baseline=dict(files={"check.py": fingerprint("ok")})))
    old = dict(options=dict(baseline=dict(files={})))
    assert not sup.baseline_synced(tmp_path, state, old)
    (tmp_path / "check.py").write_text("ok")
    assert sup.baseline_synced(tmp_path, state, old)
    assert not sup.baseline_synced(tmp_path, state, state)


def test_paired_targets_require_merged_service_and_transaction_advice():
    state = dict(plan=dict(tasks=[dict(id=k,target_files=["app/"+k+".py"]) for k in ("api","svc")],
                           workstreams=[dict(id=k,task_ids=[k]) for k in ("api","svc")]),
                 lanes={"svc":dict(status="merged")})
    item = dict(owner="DEV",file="app/api.py",reason="svc.read()",suggestion="事务内返回")
    assert sup.paired_targets(state,"api",item)[1][2] == "app/svc.py"
    assert not sup.paired_targets(state,"api",dict(item,suggestion=""))


def test_paired_followup_once():
    target = dict(kind="takeover",seq=5,actor="superagent",file="app/api.py",lane="b",revision="r")
    history = [target,dict(kind="paired_repair",seq=6,lane="a")]
    assert sup.paired_followup(history, "assert 400 == 201") == target
    assert not sup.paired_followup(history, "assert 200 == 403")
    history.append(dict(kind="paired_followup",revision="r"))
    assert not sup.paired_followup(history, "assert 400 == 201")
