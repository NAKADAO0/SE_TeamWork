"""Faults live only in disposable fixtures. Real Git, pytest, coverage and HTTP smoke."""
import json
import sys
import pytest
from backend.studio import acceptance, integration_repair as repair, recovery
from backend.studio.execution_core import ExecutionCore
from test_recovery import engine

MAIN="""from fastapi import FastAPI
app=FastAPI()
@app.get('/health')
def health(): return {'ok': True}
"""
SKY={
"orders":"def order(price,qty): return {'amount':price*qty}\n",
"payments":"""def pay(store,order):
    return store.setdefault('paid',order['amount']+1)
""",
}
OMS={
"orders":"def order(qty): return {'qty':qty}\n",
"inventory":"def reserve(stock,order): return stock-order['qty']\n",
"audit":"def audit(order): return {'change':order['qty']}\n",
}
SKY_TEST="""import json
from app.orders import order
from app.payments import pay

def test_unit():
    from app.main import health
    assert health()['ok']
    assert order(4,2)['amount']==8
    store={}
    assert pay(store,order(1,1))==pay(store,order(1,1))

def test_flow(tmp_path):
    snapshot=order(4,2)
    store={}
    paid=pay(store,snapshot)
    file=tmp_path/'state.json'
    file.write_text(json.dumps(store))
    restarted=json.loads(file.read_text())
    assert pay(restarted,order(5,3))==paid
    assert paid==snapshot['amount']==8
"""
OMS_TEST="""from app.orders import order
from app.inventory import reserve
from app.audit import audit

def test_unit():
    from app.main import health
    assert health()['ok']
    assert order(2)=={'qty':2}
    assert reserve(10,order(2))==8
    assert 'change' in audit(order(2))

def test_flow():
    created=order(3)
    after=reserve(10,created)
    assert audit(created)['change']==after-10==-created['qty']
"""

class Reviewer:
    def complete(self,messages,**kw):
        assert 'Code Review' in messages[0]['content']
        return json.dumps(dict(passed=True,risk='normal',reason='verified fixture patch'))


def setup(engine,tmp_path,monkeypatch,kind='sky'):
    rid='repair'
    for k in ('WF_INTEGRATION_REPAIR','WF_CLI_WATCHDOG','WF_SUPER_AGENT_WORKER'):
        monkeypatch.setenv(k,'1')
    monkeypatch.setenv('WF_SUPERVISOR_MODE','bounded')
    engine.provider=Reviewer()
    engine.bind_directory(rid,tmp_path)
    box=engine.workspace(rid)
    box.initialize()
    modules=SKY if kind=='sky' else OMS
    test='tests/test_flow.py'
    files={'app/'+k+'.py':v for k,v in modules.items()}
    files.update({'app/main.py':MAIN,'app/__init__.py':'\n',test:SKY_TEST if kind=='sky' else OMS_TEST})
    box.write_files([dict(path=p,content=v) for p,v in files.items()],list(files))
    box.commit('merged modules')
    parent=box.git('rev-parse','HEAD')
    tasks=[dict(id=k,target_files=['app/'+k+'.py'],test_files=[],depends_on=[]) for k in modules]
    tasks.append(dict(id='check',target_files=[],test_files=[test],depends_on=[dict(task_id=k) for k in modules]))
    plan=dict(tasks=tasks,workstreams=[dict(id=t['id'],task_ids=[t['id']]) for t in tasks])
    design=dict(target_stack=dict(backend='fastapi',test_command='python -m pytest -q'),
        api_contracts=[],repo_layout=[dict(path=p,role='test' if p==test else 'backend') for p in files],
        smoke_scenarios=[dict(name='health',steps=[dict(method='GET',path='/health',expect_status=200,expect_json={'ok':True})])])
    baseline=dict(files={test:acceptance.fingerprint(files[test])},cases={})
    opts=dict(recovery=True,supervisor_mode='bounded',integration_repair=True,qa_budget=3,timeout=20,
              coverage_threshold=80,baseline=baseline,acceptance_digest=acceptance.fingerprint(baseline),project_policy=dict(status='frozen'))
    state=dict(run_id=rid,design=design,plan=plan,options=opts,blackboard=dict(base_commit=parent,active_constraints=[]),
               lanes={t['id']:dict(status='merged',merged_commit=parent) for t in tasks},main_commit=parent)
    for lane in state['lanes']:
        recovery.record(engine,rid,lane,'review',parent,dict(outcome='reviewed'))
        recovery.record(engine,rid,lane,'verified',parent,dict(commit=parent))
    cli=tmp_path/'worker.py'
    monkeypatch.setenv('WF_WORKER_CLI',str(cli))
    fixed={'app/payments.py':SKY['payments'].replace('+1','')} if kind=='sky' else {'app/audit.py':OMS['audit'].replace(':order',':-order')}
    cli.write_text("import json,sys\nr=json.load(sys.stdin)\nassert r['lane_id']=='integration'\nprint(json.dumps({'files':"+repr(fixed)+"}))")
    return box,state,cli


def failed(engine,s):
    s.update(engine._integrate(s))
    assert s['status']=='failed',s['report']
    assert [q['key'] for q in s['qa']]==['test:tests/test_flow.py::test_flow'],s['report']['test_summary']
    assert engine._after_integration(s)=='integration_repair',s['qa']


sandbox_only=pytest.mark.skipif(sys.platform not in ('darwin','win32'),reason='P2 sandbox')

@sandbox_only
@pytest.mark.parametrize('kind',['sky','oms'])
def test_repair_and_revalidate(engine,tmp_path,monkeypatch,kind):
    box,s,cli=setup(engine,tmp_path,monkeypatch,kind)
    failed(engine,s)
    assert 'PASSED tests/test_flow.py::test_unit' in s['report']['test_summary']['stdout']
    before=s['main_commit']
    updated=repair.execute(engine,s,'integration_repair')
    assert updated['status']=='running',recovery.history(engine,'repair')[-1].get('reason')
    assert repair.execute(engine,s,'integration_repair')==updated
    assert box.git('rev-parse','HEAD^')==before
    s.update(updated)
    s.update(engine._integrate(s))
    assert s['report']['passed'],s['report']['test_summary']
    assert s['qa'][0]['verified_at']==s['main_commit']!=before
    assert all(l['status']=='merged' for l in s['lanes'].values())
    assert [r['phase'] for r in recovery.history(engine,'repair') if r['kind']=='integration_repair']==['planned','started','prepared','committed','retested']


def synthetic(engine,tmp_path,monkeypatch):
    box,s,cli=setup(engine,tmp_path,monkeypatch)
    s.update(status="failed",report=dict(passed=False,commit_sha=s["main_commit"],acceptance_digest=s["options"]["acceptance_digest"]),
        qa=[dict(id="QA-01",key="test:tests/test_flow.py::test_flow",status="open",evidence="AssertionError: expected 8 got 9",attempts=[])])
    return box,s,cli


@pytest.mark.parametrize("cause",["billing","environment","contract","high_risk","test"])
def test_non_code_never_dispatched(engine,tmp_path,monkeypatch,cause):
    _,s,_=synthetic(engine,tmp_path,monkeypatch)
    s["qa"][0]["category"]=cause
    assert engine._after_integration(s)=="human"


def test_routing_and_rollback(engine,tmp_path,monkeypatch):
    _,s,_=synthetic(engine,tmp_path,monkeypatch)
    assert engine._after_integration(s)=="integration_repair"
    monkeypatch.setattr(repair.long_runs,"needs_patch",lambda _:True)
    assert engine._after_integration(s)=="milestone_repair"
    monkeypatch.setattr(repair.long_runs,"needs_patch",lambda _:False)
    s["qa"][0]["source"]="app/payments.py"
    assert engine._after_integration(s)=="qa_rework"
    s["qa"][0]["source"]="tests/test_flow.py"
    assert engine._after_integration(s)=="human"
    s["qa"][0]["source"]="app/payments.py"
    s["options"]["iteration"]={"delta":{"files":["app/orders.py"]}}
    assert engine._after_integration(s)=="human"
    s["qa"][0]["source"]=None
    s["qa"][0]["key"]="test:build"
    assert engine._after_integration(s)=="human"
    monkeypatch.setenv("WF_INTEGRATION_REPAIR","0")
    repair.configure(s["options"])
    assert engine._after_integration(s)=="qa_rework"


def test_durable_shared_budget(engine,tmp_path,monkeypatch):
    _,s,_=synthetic(engine,tmp_path,monkeypatch)
    original=repair.plan(s)
    job,deadline=repair.reserve(engine,s,original)
    with pytest.raises(repair.Blocked,match="in_progress"):
        repair.reserve(engine,s,original)
    repair.transition(engine,"repair",job,"retested")
    reopened=ExecutionCore(engine.directory)
    try:
        second=dict(original,parent_sha='another',route='qa_rework')
        job,end=repair.reserve(reopened,s,second)
        assert end==deadline and job['attempt']==2
        repair.transition(reopened,"repair",job,"retested")
        with pytest.raises(repair.Blocked,match="root_budget"):
            repair.reserve(reopened,s,original)
        job,_=repair.reserve(reopened,s,dict(original,roots=['new']))
        repair.transition(reopened,"repair",job,"retested")
        with pytest.raises(repair.Blocked,match="run_budget"):
            repair.reserve(reopened,s,dict(original,roots=['other']))
    finally:
        reopened.close()


@sandbox_only
@pytest.mark.parametrize("case",["outside","regression","stale","approval","drift","pause","not_reproduced"])
def test_no_failed_candidate_lands(engine,tmp_path,monkeypatch,case):
    box,s,cli=synthetic(engine,tmp_path,monkeypatch)
    if case=='outside':
        cli.write_text("""print('{"files":{"tests/test_flow.py":"pass"}}')""")
    if case=='regression':
        cli.write_text("""import json; print(json.dumps({'files':{'app/payments.py':"def pay(store,order): return store.setdefault('paid',order['amount']) if order['amount']!=1 else 1/0"}}))""")
    if case=='not_reproduced':
        s["qa"][0]["key"]="test:tests/test_flow.py::test_unit"
    if case=='approval':
        engine.provider.complete=lambda *a,**kw:json.dumps(dict(passed=True,risk="high",reason="needs approval"))
    if case in ('stale','drift','pause'):
        original=repair._candidate
        def race(*args):
            commit=original(*args)
            if case=='stale':
                box.git("commit","--allow-empty","-m","concurrent change")
            elif case=='pause':
                monkeypatch.setenv("WF_INTEGRATION_REPAIR","0")
            else:
                s['options']['acceptance_digest']='changed'
            return commit
        monkeypatch.setattr(repair,'_candidate',race)
    assert repair.execute(engine,s,"integration_repair")['status']=='awaiting_approval'
    assert (box.root/'app/payments.py').read_text()==SKY['payments']
    assert box.git("status","--porcelain")==""
    assert box.git('rev-list','--count','HEAD')==('2' if case=='stale' else '1')
    last=recovery.history(engine,'repair')[-1]
    assert last['phase']=='rejected'
    if case=='regression':
        assert last['reason']=='regression'


@sandbox_only
def test_recover_after_fast_forward_before_checkpoint(engine,tmp_path,monkeypatch):
    box,s,cli=synthetic(engine,tmp_path,monkeypatch)
    transition=repair.transition
    class Crash(BaseException):
        pass
    def interrupted(core,rid,job,phase,*a,**kw):
        if phase=='committed':
            raise Crash
        return transition(core,rid,job,phase,*a,**kw)
    monkeypatch.setattr(repair,'transition',interrupted)
    with pytest.raises(Crash):
        repair.execute(engine,s,'integration_repair')
    monkeypatch.setattr(repair,'transition',transition)
    cli.unlink()
    reopened=ExecutionCore(engine.directory)
    try:
        recovered=repair.execute(reopened,s,'integration_repair')
        assert recovered['status']=='running'
        assert box.git('rev-list','--count','HEAD')=='2'
        assert recovered['qa'][0]['status']=='retesting'
        assert recovered['report']=={}
        assert recovered['main_commit']==box.git('rev-parse','HEAD')
    finally:
        reopened.close()


@sandbox_only
def test_single_module_qa_rework_runs_isolated(engine,tmp_path,monkeypatch):
    box,s,_=setup(engine,tmp_path,monkeypatch,'sky')
    failed(engine,s)
    s['qa'][0]['source']='app/payments.py'
    assert engine._after_integration(s)=='qa_rework'
    def complete(messages,**kw):
        text=messages[0]['content']
        if 'Code Review' in text:
            return json.dumps(dict(passed=True,risk='normal',reason='verified single-module patch'))
        return json.dumps(dict(summary='fix amount',edits=[dict(path='app/payments.py',before="order['amount']+1",after="order['amount']")]))
    engine.provider.complete=complete
    before=s['main_commit']
    updated=engine._qa_rework(s)
    assert updated['status']=='running'
    s.update(updated)
    s.update(engine._integrate(s))
    assert s['report']['passed'],s['report']['test_summary']
    assert s['qa'][0]['verified_at']==s['main_commit']!=before


def test_codex_owner_ticket_and_mixed_block(engine,tmp_path,monkeypatch):
    _,s,_=synthetic(engine,tmp_path,monkeypatch)
    s["options"]["lane_config"] = {"orders":{"coding_worker":"codex_workspace"},
                                    "payments":{"coding_worker":"codex_workspace"}}
    assert repair.plan(s)["executor"] == "codex_workspace"
    s["options"]["lane_config"]["payments"]["coding_worker"] = "legacy"
    with pytest.raises(repair.Blocked, match="mixed_executor"):
        repair.plan(s)
    assert engine._after_integration(s) == "human"


def test_codex_integration_candidate_stays_unverified(engine,tmp_path,monkeypatch):
    from backend.studio import codex_worker as worker
    box,s,_=synthetic(engine,tmp_path,monkeypatch)
    monkeypatch.setenv("WF_CODEX_WORKSPACE","1")
    s["options"]["lane_config"]={"orders":{"coding_worker":"codex_workspace"},
                                 "payments":{"coding_worker":"codex_workspace"}}
    worker.freeze_options(s["options"])
    ticket,deadline=repair.reserve(engine,s,repair.plan(s))
    calls=[]
    def transport(root, req, timeout, cancel):
        calls.append(req)
        assert not (root/"tests/test_flow.py").exists()
        assert not (root/".git").exists()
        assert req["lane_id"]=="integration" and sorted(req["allowed"]) == ["app/orders.py", "app/payments.py"]
        (root/"app/payments.py").write_text(SKY["payments"].replace("+1",""))
        return dict(reason="exit",exit_code=0)
    monkeypatch.setattr(worker,"run_workspace",transport)
    changed=worker.integration_candidate(engine,s,ticket,box,deadline,lambda:False)
    assert changed == {"app/payments.py":SKY["payments"].replace("+1","")}
    assert box.root.joinpath("app/payments.py").read_text()==SKY["payments"]
    assert len(calls)==1
