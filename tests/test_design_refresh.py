import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from backend.studio import contract_gate as gate, runtime, chat_models
from backend.studio.api import Command
from backend.studio.design_refresh import refresh
from backend.studio.supervisor import workflow_action


def sample():
    spec = dict(design_items=[dict(id="I12", description="订单项冻结菜名、规格和数量；再次查询订单快照不变。")],
                requirements=[dict(id="R4",acceptance="不改变库存")])
    state = dict(stage="architecture",status="paused", spec=spec, coordinated=True,turbo=True,
                 detailed_design={"summary":"过期设计"}, project_rules={"structured":{"rules":[{}]}},
                 stages={"product":{"confirmed":True,"draft":{"ui_acceptance":[{"content":"原场景"}]}},
                         "architecture":{"discussion":[{"id":"P1"}],"review":{"passed":False}}},
                 contract_reviews={"architecture":{"version":"old"}},artifacts=[dict(stage_id="architecture")])
    command = Command(action="refresh_design",expected_sequence=1,note="按当前规则重建",
                      spec=deepcopy(spec),ui_revisions={0:"新场景"})
    return state,command


def test_refresh_rolls_back_only_stale_design():
    state,body=sample()
    original=deepcopy(state)
    refresh(state,body)
    assert state["stage"]=="detailed_design" and "detailed_design" not in state
    assert state["contract_reviews"]=={} and state["artifacts"][0]["superseded"]
    assert state["project_rules"]==original["project_rules"]
    assert state["stages"]["product"]==original["stages"]["product"]
    assert state["design_revision"]["ui_acceptance"]==[dict(content="新场景")]
    assert not state["stages"]["architecture"]["confirmed"]
    state.update(stage="architecture",status="needs_resolution")
    assert workflow_action(state) is None


@pytest.mark.parametrize("change",["frozen","live","planning","requirements","ui"])
def test_refresh_rejects_invalid_transitions(change):
    state,body=sample()
    if change=="frozen":state["project_rules"]["status"]="frozen"
    if change=="live":state["status"]="running"
    if change=="planning":state["plan_ref"]={"plan_id":"p"}
    if change=="requirements":body.spec["requirements"]=[]
    if change=="ui":body.ui_revisions={20:"不存在"}
    before=deepcopy(state)
    with pytest.raises(HTTPException):refresh(state,body)
    assert before==state


@pytest.mark.parametrize("answer,ok", [("@1",True),("@999",False),("订单明细冻结菜名、规格和数量",False)])
def test_reference_recovered_only_from_source(answer,ok):
    state,_=sample()
    doc=dict(rules=[dict(id="CUST-05",requirement="冻结快照",workstream="WP",
                         acceptance_criteria=[dict(ac_id="CUST-05.1",verify_method="pytest")])])
    client=Mock()
    client.complete.return_value=json.dumps({"rows":[["CUST-05.1",True,answer]]})
    artifact={"spec":state["spec"]}
    matrix=gate.audit(doc,"architecture",artifact,provider=client)
    assert gate.valid(matrix,doc,"architecture",artifact)==ok
    if ok:assert matrix["rows"][0]["evidence"]=="订单项冻结菜名、规格和数量；"


def test_pinned_synthesis_still_requires_decisions(monkeypatch):
    state,_=sample()
    client=Mock()
    client.complete.return_value=json.dumps(dict(summary="已分析",decisions=[],spec={"requirements":[]}))
    monkeypatch.setattr(chat_models,"provider",lambda *a,**k:client)
    value=runtime.call_model("synthesis",dict(stage="architecture",baseline=state["spec"],pinned_spec=True,proposals=[]))
    assert value["spec"]==state["spec"]
    with pytest.raises(ValueError):runtime.validate_decisions(value,[{"id":"P1"}])


def test_codex_reservation_is_not_http_limit(monkeypatch):
    route=dict(max_tokens=8192,model="m",timeout=480,prices={})
    monkeypatch.setattr(chat_models,"_resolve",lambda *a:route)
    monkeypatch.setattr(chat_models,"_build",lambda *a:chat_models.CodexProvider("m","codex",480))
    monkeypatch.setattr(chat_models.CodexProvider,"complete",lambda *a,**kw:'好'*17451)
    cap=Mock()
    settle=Mock()
    monkeypatch.setattr(chat_models.ledger,"reserve",cap)
    monkeypatch.setattr(chat_models.ledger,"settle",settle)
    model=chat_models.Metered((None,"rid",{"budget":{}}),"detailed_design","",None,None,False)
    model.complete([])
    assert cap.call_args.args[-1]["output_tokens"]==32768
    assert settle.call_args.args[-1]["output_tokens"]==17451


def test_refresh_normalizes_stack_before_coverage_and_preview():
    from backend.studio.design_refresh import executable_design
    from backend.studio.acceptance import standard
    raw = dict(target_stack=dict(backend="FastAPI + stdlib sqlite3",
               start_command="uvicorn app.main:app --host 127.0.0.1 --port 8000"),
               api_contracts=[dict(method="GET",path="/one、/two")])
    design=executable_design(raw)
    assert design["target_stack"]["start_command"].endswith("--port {port}")
    assert standard(design)["coverage_floor"]==80
    assert [c["path"] for c in design["api_contracts"]]==["/one","/two"]
    assert raw['target_stack']['backend']!='fastapi'


def test_adjudication_does_not_approve_or_lose_the_baseline():
    from backend.studio.design_refresh import adjudicate
    state,body=sample()
    refresh(state,body)
    state.update(stage='architecture',status='needs_resolution',detailed_design={'title':'新稿'})
    arch=state['stages']['architecture']
    arch.update(review={'passed':False},discussion=arch['seed_discussion'])
    state['contract_reviews']['architecture']={'version':'old'}
    command=Command(action='adjudicate',note='依据已批准规格拒绝过时要求',expected_sequence=4)
    with pytest.raises(HTTPException):adjudicate(state,command)
    command.dispositions=[dict(proposal_id='P1',disposition='rejected',reason='旧要求已修订')]
    adjudicate(state,command)
    assert state['status']=='running' and state['spec']==body.spec
    assert 'architecture' not in state['contract_reviews']
    assert not state['stages']['architecture']['confirmed']
    assert state['stages']['architecture']['operator_resolution']['decisions']==command.dispositions


def test_supervisor_cannot_roll_back_pinned_resolution():
    from backend.studio.autonomy import planning_response
    state,body=sample()
    refresh(state,body)
    state.update(stage="architecture",status="needs_resolution")
    state["stages"]["architecture"]["review"]={"issues":[{"message":"待裁决"}]}
    assert planning_response(None,state) is None


def test_verification_plan_has_probes_and_cannot_certify_itself():
    from pathlib import Path
    from backend.studio.design_refresh import verification_plan
    doc=json.loads((Path(__file__).parents[1]/"docs/sky-takeout-v1.2/05-project-rules.structured.json").read_text())
    plan=verification_plan(doc)
    assert len(plan)==len({r["case"] for r in plan})==60
    assert all(r["instrumentation"] and r["operation"] and "passed" not in r for r in plan)
    data=gate.artifact("architecture",dict(verification_plan=plan))
    assert not gate._located(tuple(gate._source_texts(data)),plan[0]["expected"])
    previous=gate.fingerprint(data)
    plan[0]["assertion"]="unverified"
    assert previous!=gate.fingerprint(gate.artifact("architecture",dict(verification_plan=plan)))


def test_challenge_requires_complete_evidence_and_one_attempt(monkeypatch):
    from backend.studio.design_refresh import request_verification, verify_findings
    state,body=sample()
    refresh(state,body)
    doc=dict(rules=[dict(id="R",workstream="WP",acceptance_criteria=[dict(ac_id="R1")])])
    state["project_rules"]["structured"]=doc
    state.update(stage='architecture',status='needs_resolution',detailed_design={'title':'新稿'})
    a=state['stages']['architecture']
    draft=dict(spec=body.spec,summary='原始规格',decisions=[dict(proposal_id='P1')])
    a.update(operator_resolution=True,draft=draft,discussion=a['seed_discussion'],
             review=dict(issues=[dict(id='X',severity='blocking',message='旧稿冲突')]))
    with pytest.raises(HTTPException):request_verification(state,'申请复核')
    state['contract_reviews']['architecture']=dict(version=gate.VERSION,contract=gate.fingerprint(doc),
        stage='architecture',artifact=gate.fingerprint(gate.artifact('architecture',draft)),
        rows=[dict(rule_id='R',ac_id='R1',passed=True,evidence='已定位')])
    request_verification(state,'核实原文')
    state['status']='needs_resolution'
    with pytest.raises(HTTPException):request_verification(state,'不应二次执行')
    client=Mock()
    monkeypatch.setattr(chat_models,'provider',lambda *a,**k:client)
    client.complete.return_value=json.dumps(dict(summary='未返回证据',passed=True,issues=[]))
    with pytest.raises(ValueError):verify_findings(state,draft)
    client.complete.return_value=json.dumps(dict(summary='未通过',passed=False,issues=[dict(id='X',message='缺口',severity='blocking')]))
    assert not verify_findings(state,draft)['passed']
    with pytest.raises(ValueError):verify_findings(state,dict(draft,summary='篡改'))


def test_new_evidence_only_rechecks_failed_criterion_and_binds_base():
    doc=dict(rules=[dict(id="R",requirement="验证",workstream="WP",
              acceptance_criteria=[dict(ac_id=x,verify_method="pytest") for x in ["a","b"]])])
    draft={"summary":"已有证据需要保留"}
    p=Mock()
    p.complete.return_value=json.dumps({"rows":[["a",True,"已有证据需要保留"],["b",False,"缺证据"]]})
    old=gate.audit(doc,"architecture",draft,provider=p)
    draft["supplemental_checks"]={"b":"补入独立核验方案"}
    p.complete.return_value=json.dumps({"rows":[["b",True,"补入独立核验方案"]]})
    result=gate.audit_supplement(doc,draft,old,p)
    assert result["rechecked"]==["b"] and gate.valid(result,doc,"architecture",draft)
    assert not gate.valid(old,doc,"architecture",draft)
    with pytest.raises(ValueError):gate.audit_supplement(doc,dict(draft,summary="另一版本"),old,p)
    p.complete.return_value=json.dumps({"rows":[["b",False,"独立核验未通过"]]})
    assert not gate.valid(gate.audit_supplement(doc,draft,old,p),doc,"architecture",draft)
