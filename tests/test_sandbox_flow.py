import pytest
from backend.studio.iterations import delta_for

def sample():
    design = dict(target_stack={'backend':'fastapi'}, repo_layout=[
        dict(path='app/index.html',role='frontend'),dict(path='tests/test_app.py',role='test')])
    plan = dict(tasks=[
        dict(id='a',target_files=['app/index.html'],depends_on=[]),
        dict(id='b',target_files=[],kind='verification',test_files=['tests/test_app.py'],depends_on=[dict(task_id='a')]),
        dict(id='c',target_files=[],kind='integration',depends_on=[])],
        workstreams=[dict(id=x.upper(),layer=1,task_ids=[x]) for x in 'abc'])
    return design,plan

def test_web_impact_runs_consumers_without_granting_writes():
    d,p=sample()
    delta=delta_for(p,d,['app/index.html'])
    assert delta['reused']==['C']
    assert delta['checks']==['B']
    with pytest.raises(ValueError):
        delta_for(p,d,['tests/test_app.py'])

def test_compiler_locks_graph_and_validates_edges():
    from backend.studio.flow import compile_flow
    d,p=sample()
    cfg=dict(edges=[['B','C']],before_integration=['tests'],steps={'A':['diff','tests']})
    f=compile_flow(p,d,{},cfg)
    assert f['deps']['C']==['B']
    assert f['lanes']['A']['steps']==['diff','tests']
    assert f['digest']!=compile_flow(p,d,{}, {})['digest']
    for invalid in [dict(edges=[['B','A']]),dict(steps={'A':['shell']}),dict(edges=[['B','missing']])]:
        with pytest.raises(ValueError):
            compile_flow(p,d,{},invalid)

def test_defects_close_only_after_same_check_passes():
    from backend.studio.flow import reconcile
    r={'test_summary':dict(exit_code=0,passed=1),'smoke_scenarios':[dict(name='home',passed=False),dict(name='api',passed=False)],'commit_sha':'a','passed':False}
    issues=reconcile([],r)
    assert len(issues)==2
    r['smoke_scenarios']=[dict(name='home',passed=True)]
    r['commit_sha']='b'
    updated=reconcile(issues,r)
    assert updated[0]['verified_at']=='b'
    assert updated[1]['status']!='verified'
    assert issues[0]['status']=='open'

 
def test_lane_issues_require_positive_retest_and_keep_first_evidence():
    from backend.studio.flow import lane_ledger
    rows = [(1,'node.status',dict(workstream_id='W',status='awaiting_approval',test_summary={'stdout':'FAILED test_a\nFAILED test_b'})),
            (2,'retry.triggered',dict(workstream_id='W')),
            (3,'node.status',dict(workstream_id='W',status='awaiting_approval',test_summary={'stdout':'FAILED test_b'})),
            (4,'node.status',dict(workstream_id='Z',status='passed'))]
    ledger=lane_ledger(rows)
    assert len(ledger)==2 and not any(item['resolved'] for item in ledger)
    rows.append((5,'node.status',dict(workstream_id='W',status='passed')))
    verified=lane_ledger(rows)
    assert all(i['resolved'] and i['verified_seq']==5 and i['automatic'] for i in verified)
    assert verified[1]['failures']==[1,3]

def test_custom_dependency_enforced_on_scheduler():
    from backend.studio.flow import compile_flow
    from backend.studio.execution_core import ExecutionCore
    d,p=sample()
    f=compile_flow(p,d,{},dict(edges=[['B','C']]))
    state=dict(plan=p,options={'flow':f},lanes={'A':{'status':'merged'}})
    core=object.__new__(ExecutionCore)
    assert [w['id'] for w in core._ready(state)]==['B']
    state['lanes']['B']={'status':'merged'}
    assert [w['id'] for w in core._ready(state)]==['C']

def test_recorded_review_preserves_human_return_and_resume():
    from backend.studio.flow import execution_trace
    events=[(7,'review.reopened',{'commit_sha':'abcdef'}),(9,'flow.step',{'node':'dispatch','status':'running'})]
    trace=execution_trace(events,'d')
    assert trace[0]['node']=='human' and trace[0]['seq']==7
    assert trace[1]['node']=='human' and trace[1]['status']=='done'
    assert trace[-1]['node']=='dispatch'


def test_individual_acceptance_evidence_and_reopen():
    from backend.studio.flow import reconcile
    report = dict(test_summary=dict(exit_code=0,passed=1),commit_sha='a',
                  acceptance=[dict(name='mobile',passed=False,evidence='overflow',source='ui.html')])
    first = reconcile([],report)
    first[0]['attempts'].append(dict(baseline='a'))
    assert reconcile(first,dict(report,acceptance=[]))[0]['status']=='missing'
    report['acceptance'][0]['passed']=True
    passed = reconcile(first,dict(report,commit_sha='b'))
    assert passed[0]['verified_at']=='b'
    report['acceptance'][0]['passed']=False
    reopened = reconcile(passed,dict(report,commit_sha='c'))
    assert len(reopened)==1 and reopened[0]['id']==first[0]['id']
    assert reopened[0]['attempts']==first[0]['attempts']
    assert reopened[0]['status']=='open' and 'verified_at' not in reopened[0]


def test_unrelated_passing_suite_cannot_close_failed_pytest():
    from backend.studio.flow import reconcile
    def check(previous, output, code):
        return reconcile(previous,dict(commit_sha='a',test_summary=dict(exit_code=code,passed=1,stdout=output)))
    first=check([], 'FAILED tests/ui.py::test_mobile',1)
    assert check(first,'PASSED tests/ui.py::test_desktop',0)[0]['status']=='missing'
    assert check(first,'PASSED tests/ui.py::test_mobile',0)[0]['status']=='verified'


def test_policies_bind_to_frozen_canvas():
    from backend.studio.flow import compile_flow
    design,plan=sample()
    def compile_policy(**p):
        return compile_flow(plan,design,{},dict(policies={'A':p}))
    with pytest.raises(ValueError,match='灰度'):
        compile_policy(tier='high',criterion='stock')
    with pytest.raises(ValueError,match='演示文件'):
        compile_policy(tier='explore',criterion='stock',demo='unknown.html')
    f=compile_policy(tier='explore',criterion='stock',demo='app/index.html')
    g=compile_policy(tier='high',criterion='stock',rollback='restore')
    assert f['digest']!=g['digest']
