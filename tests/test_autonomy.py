import json
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.studio import autonomy, supervisor, qa_harness


def test_enrollment_and_restart(tmp_path,monkeypatch):
    monkeypatch.delenv("WF_SUPERVISE_RUN", raising=False)
    monkeypatch.delenv("WF_SUPERVISOR_MODE", raising=False)
    db = tmp_path/"studio.db"
    store = SimpleNamespace(connect=lambda:sqlite3.connect(db))
    ids = ["RUN-"+str(i)*12 for i in range(4)]
    with store.connect() as conn:
        conn.execute("CREATE TABLE studio_runs(body TEXT)")
        for i,k in enumerate(ids[:3]):
            conn.execute("INSERT INTO studio_runs VALUES (?)",(json.dumps(
                dict(id=k,auto_supervise=i!=1,turbo=i!=2)),))
    started = threading.Event()
    running = []
    def run(store,rid,stop):
        running.append(rid)
        if len(running)==2:
            started.set()
        stop.wait(3)
    monkeypatch.setattr(supervisor,"supervise_run",run)
    stop = supervisor.start_supervision(store)
    try:
        store.register_supervision(ids[3])
        store.register_supervision(ids[3])
        assert started.wait(2)
        assert sorted(running)==[ids[0],ids[3]]
    finally:
        stop.set()
    monkeypatch.setenv("WF_SUPERVISOR_MODE","off")
    assert not supervisor.enabled_for(dict(turbo=True,coordinated=True))


def test_diagnostic_inventory_and_ownership():
    files={"app/a.py":"def verify():\n    return 1", "app/b.py":"def verify():\n    return 2"}
    data=autonomy.inventory(files,{"app/a.py":[1,2]})
    assert len(data["duplicates"]["verify"]) == 2
    assert data["uncovered"] == [(2,"app/a.py","verify")]
    plan=dict(workstreams=[dict(id=k,task_ids=[k]) for k in ("a","b")],
              tasks=[dict(id=k,target_files=["app/"+k+".py","common.py"]) for k in ("a","b")])
    assert autonomy.owners(plan)=={"app/a.py":("a","a"),"app/b.py":("b","b")}


def test_candidate_checks_scope_and_assertions():
    path="tests/test_a.py"
    state=dict(main_commit="abc",options=dict(baseline=dict(files={path:"frozen"})),design=dict(smoke_scenarios=[]))
    files={path:"def test_ac_a(): assert get(old)"}
    def prepare(p,new):
        return autonomy.candidate(state,files,dict(edits=[dict(path=p,old="assert get(old)",new=new)]))
    assert prepare(path,"assert get(correct)")["tests"][path].endswith("get(correct)")
    for p,text in [(path,"pass"),("app/main.py","assert get(correct)"),(path,"pytest.skip(); assert get(old)")]:
        with pytest.raises(ValueError):
            prepare(p,text)


@pytest.mark.parametrize("legacy",[True,False])
def test_joint_plan_reopens_only_owners(monkeypatch,tmp_path,legacy):
    state=dict(run_id="r", options=dict(turbo=True,recovery=True,auto_supervise=True,
               project_policy=dict(structured={"active":True}),baseline=dict(files={})),
               design=dict(repo_layout=[]),plan=dict(
               workstreams=[dict(id=k,task_ids=[k]) for k in ("a","b","v")],
               tasks=[dict(id=k,target_files=["app/"+k+".py"] if k!="v" else []) for k in ("a","b","v")]))
    lanes={k:dict(status="merged" if k!="v" else "awaiting_approval",tasks=[]) for k in ("a","b","v")}
    engine=Mock()
    root=engine.workspace.return_value
    root.root=tmp_path
    root.git.side_effect=lambda cmd,*a: "sha" if cmd=="rev-parse" else ""
    root.worktree.return_value.git.return_value=""
    engine.config.side_effect=lambda rid,k:k
    engine.worker.get_state.side_effect=lambda k: SimpleNamespace(values=dict(lane=dict(allowed_files=["app/"+k+".py"])))
    engine.db=lambda:sqlite3.connect(tmp_path/"db")
    with engine.db() as conn:
        conn.execute("CREATE TABLE execution_pause(run_id TEXT, requested INTEGER)")
    ledger=[]
    monkeypatch.setattr(autonomy.recovery,"history",lambda *a:ledger)
    monkeypatch.setattr(autonomy.recovery,"record",lambda e,r,k,kind,rev,data:ledger.append(dict(lane=k,kind=kind,revision=rev,**({} if legacy else data))))
    proposal=Mock(return_value=dict(action="implementation",paths=["app/a.py","app/b.py"],cause="inconsistent shape",contract="one object"))
    monkeypatch.setattr(autonomy,"propose",proposal)
    assert autonomy.repair(engine,state,lanes)==dict(main_commit="sha")
    assert all(v["status"]=="pending" for v in lanes.values())
    assert engine.worker.update_state.call_count==2
    if not legacy:
        for strategy in ("rewrite","replan","global"):
            for lane in ("a","b"):
                lanes[lane]["status"]="merged"
            lanes["v"]["status"]="awaiting_approval"
            assert autonomy.repair(engine,state,lanes)
            assert ledger[-1]["strategy"] == strategy
            request=engine.worker.update_state.call_args.args[1]["constraints"][-1]
            assert request["repair_strategy"] == strategy
            assert request["repair_paths"] == ["app/b.py"]
    lanes["v"]["status"]="awaiting_approval"
    assert not autonomy.repair(engine,state,lanes)
    assert proposal.call_count == (1 if legacy else 4)
    state["options"]["turbo"]=False
    assert not autonomy.repair(engine,state,lanes,"different")


def test_generated_proposal_and_gates(monkeypatch):
    opts=dict(turbo=True,auto_supervise=True,recovery=True,
              project_policy={"structured":{}},baseline={"files":{"tests/test_one.py":"sha"}})
    state=dict(options=opts,main_commit="rev",design=dict(smoke_scenarios=[dict(steps=[dict(path="/",expect_status=200)])]))
    answer=dict(action="qa",cause="wrong selector",edits=[dict(path="tests/test_one.py",
        old="select(old)",new="select(correct)")],fixtures={"0.0":dict(json={"q":"test"})})
    client=Mock()
    client.complete.return_value=json.dumps(answer)
    monkeypatch.setattr(autonomy.chat_models,"provider",lambda *a,**k:client)
    monkeypatch.setattr(autonomy.gate,"criteria",lambda d:[])
    files={"tests/test_one.py":"def test_ac_a(): assert select(old)"}
    with pytest.raises(ValueError):
        autonomy.propose(Mock(),state,files,{}, {})
    token=autonomy.execution_limits.active.set(Mock())
    try:
        plan=autonomy.propose(Mock(),state,files,{}, {})
    finally:
        autonomy.execution_limits.active.reset(token)
    revision=autonomy.candidate(state,files,plan)
    assert revision["tests"]["tests/test_one.py"].endswith("assert select(correct)")
    assert revision["commit"]=="rev"
    with pytest.raises(ValueError):
        autonomy.candidate(state,files,dict(plan,fixtures={"0.0":{"expect_status":404}}))
    plan["edits"][0]["new"]="True"
    with pytest.raises(ValueError):
        autonomy.candidate(state,files,plan)


def test_no_action_for_pause_or_payment():
    state=dict(turbo=True,coordinated=True,status="failed",stage="product",error="usage limit")
    assert not autonomy.planning_response(Mock(),state)
    assert not supervisor.enabled_for(dict(state,pause_requested=True))
    assert not supervisor.enabled_for(dict(state,step_remaining=1))
    assert not supervisor.enabled_for(dict(state,turbo=False))


def test_integrator_runs_tests_without_claiming_them():
    from backend.studio.runtime import normalize_verification
    from backend.studio.contract_gate import ownership_errors
    plan=dict(tasks=[dict(id="qa",kind="verification",test_files=["tests/test_a.py"]),
                     dict(id="int",kind="integration",test_files=["tests/test_a.py","tests/test_other.py"])],
              workstreams=[dict(id="wp",task_ids=["int"])])
    doc=dict(workstreams=[dict(id="qa",owned_files=["tests/test_a.py"])],
             rules=[dict(workstream="wp",acceptance_criteria=[
                 dict(ac_id="FLOW-01.1",when="POST /example",then="HTTP 201",verify_method="live_http_smoke")])])
    result=normalize_verification(plan,doc)
    assert ownership_errors(doc,plan)
    assert not ownership_errors(doc,result)
    assert result["tasks"][1]["test_files"]==["tests/test_other.py"]
    assert "POST /example → HTTP 201" in result["tasks"][1]["acceptance"][-1]
    assert result==normalize_verification(result,doc)


def test_generated_invariants_follow_contract_and_preserve_overrides():
    from backend.studio.codegen.policy import project_policy
    design = dict(db_ddl=[dict(table="items", sql="stock INTEGER, sku TEXT UNIQUE")],
                  api_contracts=[dict(path="/orders", error_codes=["409 OUT_OF_STOCK"]),
                                 dict(path="/items", error_codes=["409 SKU_CONFLICT"]),
                                 dict(path="/accounts", error_codes=["409 NAME_CONFLICT"])])

    def codes(**kwargs):
        return {inv["invariant_id"]: inv["expected_error_code"]
                for inv in project_policy(design, **kwargs)["domain_invariants"]}

    key = "INV-NONNEG-ITEMS"
    assert codes()[key] == "409 OUT_OF_STOCK"
    assert codes()["INV-UNIQUE-ITEMS"] == "409 SKU_CONFLICT"
    design["api_contracts"].append(dict(path="/sales", error_codes=["409 LOW_STOCK"]))
    assert codes()[key] == "409"
    explicit = dict(invariant_id=key, expected_error_code="409 CUSTOM")
    assert codes(overrides=dict(domain_invariants=[explicit]))[key] == "409 CUSTOM"


def test_syntax_failure_rebuilds_before_auditing(monkeypatch):
    from backend.studio import qa_checks
    from backend.studio.codegen import module_coder
    name = "tests/test_stock.py"
    design = dict(target_stack=dict(backend="fastapi"), repo_layout=[dict(path=name, role="test")],
                  api_contracts=[], db_ddl=[], smoke_scenarios=[])
    calls = []

    def generate(prompt, *_):
        calls.append(prompt[-1]["content"])
        code = "    assert broken" if len(calls)<3 else "def test_stock(): assert stock == 1"
        return dict(files=[dict(path=name, content=code)])

    monkeypatch.setattr(module_coder, "generate", generate)
    files = qa_checks.prepare_tests(None, design, dict(tasks=[]), dict(rules=[]), None, autonomous=True)
    assert "unexpected indent" in calls[1] and "从头重建" in calls[2]
    assert files[0]["content"].startswith("def test_stock")


def test_repair_modes(monkeypatch):
    from backend.studio import qa_incremental as qa
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED","1")
    monkeypatch.setenv("WF_DEBUG_AGENT_MAX_ROUNDS","3")
    modes = []

    def patch(name, code, failures, context, *_):
        modes.append(context["repair_strategy"])
        if len(modes)<3:
            raise ValueError("same")
        return "def test_ac_x(): assert ok"

    monkeypatch.setattr(qa, "_repair", patch)
    monkeypatch.setattr(qa.gate, "audit", lambda *a, **kw: dict(rows=[dict(ac_id="X", passed=True, evidence="ok")]))
    qa.review("x.py", "", {}, [({}, dict(ac_id="X"))], None, {}, qa.Progress(None,"r","x"),
              lambda _: {}, lambda _: None, lambda _: None, None, "r", autonomous=True)
    assert modes == ["local","context","rewrite"]


def test_auto_contract_refresh_rechecks_and_protects_manual():
    book = dict(rule_source="auto", status="draft", revision=1, change_log=[dict(actor="system")],
                domain_invariants=[dict(invariant_id="INV-NONNEG-STOCK",entity="stock",expected_error_code="409")])
    state = dict(turbo=True,coordinated=True,auto_supervise=True, stage="architecture", status="needs_resolution",
                 project_rules=book,contract_reviews=dict(architecture={"passed":True}),
                 detailed_design=dict(db_ddl=[dict(table="stock",sql="stock INTEGER")],
                                      api_contracts=[dict(path="/orders",error_codes=["409 OUT_OF_STOCK"])]),
                 stages=dict(architecture=dict(review=dict(issues=[]),discussion=[1],draft={})))
    assert supervisor.workflow_action(state) == "reconcile_contract"
    book["status"]="frozen"
    assert not supervisor.contract_updates(state)
    book["status"]="draft"
    book["change_log"].append(dict(actor="user"))
    assert not supervisor.contract_updates(state)
    book["change_log"].pop()
    supervisor.reconcile_contract(state)
    assert not supervisor.contract_updates(state)
    assert "architecture" not in state["contract_reviews"]
    assert book["domain_invariants"][0]["expected_error_code"]=="409 OUT_OF_STOCK"


def test_default_selection_includes_unanswered_requests(monkeypatch):
    from contextlib import nullcontext
    client=Mock()
    client.complete.return_value=json.dumps(dict(defer=False,note="use pagination with 20 items"))
    monkeypatch.setattr(autonomy.chat_models,"scope",lambda *a:nullcontext())
    monkeypatch.setattr(autonomy.chat_models,"provider",lambda *a,**k:client)
    state=dict(id="r",stage="requirements",source="catalog",status="needs_input",
               stages=dict(requirements=dict(draft=dict(decision_requests=[dict(question="page size?")]))))
    assert autonomy.planning_response(None,state)[0]=="answer"
    assert "page size?" in client.complete.call_args.args[0][1]["content"]
    state["imported_design"]=True
    assert not autonomy.planning_response(None,state)


def test_recurring_incident_ignores_line_offsets():
    facts=dict(error="line 12: TypeError: unexpected argument",checks=[])
    key,_=autonomy.escalation([],["w"],facts)
    facts["error"]=facts["error"].replace("12","24")
    history=[dict(incident=key),dict(incident="another")]
    _,prior=autonomy.escalation(history,["w"],facts)
    assert len(prior)==1
    assert not autonomy.escalation(history,["other"],facts)[1]


def test_rewrite_transplants_only_failed_test(monkeypatch):
    from backend.studio import qa_incremental as qa
    original = "def test_ac_x(): assert a == 1\n\ndef test_ac_y(): assert y == 1\n"
    def rewrite(**kwargs):
        path=kwargs["workdir"]/"test_x.py"
        content=path.read_text(encoding="utf8")
        assert "test_ac_y" not in content and "rewrite test_ac_x" in content
        assert "assert a == 1" in kwargs["extra_context"]["previous_tests"]["test_ac_x"]
        path.write_text(content.replace("raise AssertionError('rewrite test_ac_x')","assert get_a() == 1"),encoding="utf8")
        return dict(status="fixed")
    monkeypatch.setattr(qa.debug_agent,"run_debug_agent",rewrite)
    updated=qa._repair("test_x.py", original, {"X":"bad"},dict(fixtures={},repair_strategy="rewrite"),None,"r")
    assert "get_a() == 1" in updated
    assert updated.endswith("def test_ac_y(): assert y == 1\n")
