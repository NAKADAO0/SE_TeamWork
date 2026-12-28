import pytest
from backend.studio import arbitration as arb, recovery
from test_recovery import engine

AC = dict(ac_id='MERCH-04-3', given='pending', when='reject', expected_http_status=400)
POLICY = dict(structured=dict(rules=[dict(id='MERCH-03', workstream='WP2', acceptance_criteria=[AC])]))
TEST = dict(test_id='test_ac_merch_04_3', given='pending', when='reject',
            expected_http_status=409, location='tests/order.py:12')
BASE = dict(assertions=[TEST])


def test_preflight(monkeypatch):
    assert arb.detect_conflicts(POLICY, BASE)[0]['lane'] == 'WP2'
    for changes in [dict(given='stale'), dict(when='accept'), dict(expected_http_status=400),
                    dict(inputs={'expired': True}), dict(expected_http_status=None)]:
        assert not arb.detect_conflicts(POLICY, dict(assertions=[dict(TEST, **changes)]))
    opts = dict(project_policy=POLICY, baseline=BASE, acceptance_digest='a')
    with pytest.raises(arb.Blocked):
        arb.preflight(opts)
    monkeypatch.setenv('WF_CONFLICT_ARBITRATION','0')
    arb.preflight({k:v for k,v in opts.items() if k!='arbitration_enabled'})


def test_attempts(engine):
    conflict = arb.detect_conflicts(POLICY, BASE)[0]
    def step(n, item=conflict):
        return arb.observe(engine, 'run', 'WP2', 'a', 'rev', str(n), item, certain=False)
    assert not step(1)
    assert not step(1)
    assert not step(2, None)
    assert not step(3)
    assert step(4)['reason_code'] == 'contract_conflict'
    events = recovery.history(engine, 'run')
    opened = arb.pending(events, 'WP2')
    assert opened['revision'] == 'rev'
    body = dict(action='recheck', reason='verified', acceptance_digest='a', checkpoint='c',
                revision='rev', conflict_id=opened['conflict_id'])
    state = dict(checkpoint_id='c', options=dict(acceptance_digest='a'), status='awaiting_approval')
    for field in ('revision', 'checkpoint', 'acceptance_digest'):
        with pytest.raises(ValueError):
            arb.validate(state, opened, dict(body, **{field:'old'}), 'rev')
    arb.validate(state, opened, body, 'rev')
    assert arb.save(engine,'run',opened,body) == arb.save(engine,'run',opened,body)
    assert not arb.pending(recovery.history(engine,'run'), 'WP2')


def test_python_evidence():
    code = 'def test_ac_merch_04_3():\n    assert response.status_code == 409'
    assert arb.parse_tests('a.py', code)[0]['unverified']
    marked = code.replace('    assert', '''    """{"given":"pending","when":"reject"}"""
    assert''')
    assert arb.detect_conflicts(POLICY, dict(assertions=arb.parse_tests('a.py', marked)))
    assert not arb.detect_conflicts(POLICY, dict(assertions=arb.parse_tests('a.py', code)))


def test_gate_restart_and_recheck(engine, monkeypatch):
    import json
    from test_recovery import Reviewed
    from test_execution_core import blueprint
    from backend.studio.execution_core import ExecutionCore

    class Model(Reviewed):
        def complete(self, messages):
            data = json.loads(messages[1]['content'])
            if data.get('task', {}).get('id') == 'USERS':
                return json.dumps(dict(summary='independent', files=[
                    dict(path='app/users.py',content='def count(): return 2\n'),
                    dict(path='tests/test_users.py',content='from app.users import count\ndef test_count(): assert count()==2\n')]))
            return super().complete(messages)

    from backend.studio import debug_agent
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "1")
    calls = []
    def debug(*args, **kwargs):
        calls.append(kwargs)
        return dict(fixed=False)
    monkeypatch.setattr(debug_agent, "run_debug_agent", debug)
    model = engine.provider = Model()
    design, plan = blueprint()
    design['repo_layout'].extend([dict(path='app/users.py',role='backend'),dict(path='tests/test_users.py',role='test')])
    plan['tasks'].append(dict(id='U',target_files=['app/users.py'],test_files=['tests/test_users.py'],depends_on=[dict(task_id='T0')]))
    plan['workstreams'].append(dict(id='USERS',layer=1,task_ids=['U']))
    conflict = dict(arb.detect_conflicts(POLICY, BASE)[0], lane='WP1')
    def inject(core, state, box):
        if state['lane']['id']=='WP1':
            return arb.observe(core,'mixed','WP1',state['options']['acceptance_digest'],
                               arb.source_revision(box),str(state['retry_count']),conflict)
    monkeypatch.setattr(arb,'check_lane',inject)
    result = engine.execute('mixed',design,plan,dict(recovery=True,parallelism=1,max_retries=2))
    assert not calls
    assert result['status']=='awaiting_approval'
    assert result['waiting']['WP2']['owners']==['WP1']
    assert result['lanes']['USERS']['status']=='merged'
    assert not any(e.get('route')=='retry' for e in result['recovery_log'])
    restarted = ExecutionCore(engine.directory)
    restarted.provider = model
    try:
        monkeypatch.setenv('WF_CONFLICT_ARBITRATION','0')
        state = restarted.read('mixed')
        opened = arb.pending(state['recovery_log'],'WP1')
        with pytest.raises(ValueError, match='契约冲突'):
            restarted.hitl('mixed','T1',recheck=True)
        body = dict(lane='WP1',action='recheck',reason='manual inspection',
                    checkpoint=state['checkpoint_id'], revision=opened['revision'],
                    conflict_id=opened['conflict_id'], acceptance_digest=opened['acceptance_digest'])
        def decide():
            return restarted.hitl('mixed','T1',checkpoint=body['checkpoint'],recheck=True,arbitration_body=body)
        assert decide()['status']=='ready_to_resume'
        assert decide()['status']=='already_decided'
        assert restarted.execute('mixed')['status']=='complete'
    finally:
        restarted.close()


def test_worktree_attempts(engine):
    box=engine.workspace('lanecheck')
    box.initialize()
    box.commit('initial')
    name='test_orders.py'
    (box.root/name).write_text('''def test_ac_merch_04_3():
    """{"given":"pending","when":"reject"}"""
    assert response.status_code == 409
''')
    opts=dict(arbitration_enabled=True,project_policy=POLICY,acceptance_digest='base')
    state=dict(run_id='lanecheck',lane=dict(id='WP2',gate_tests=[name],allowed_files=[name]),
               options=opts,retry_count=0)
    assert not arb.check_lane(engine,state,box)
    assert not arb.check_lane(engine,state,box)
    state['retry_count']=1
    assert arb.check_lane(engine,state,box)['reason_code']=='contract_conflict'
    opts['arbitration_enabled']=False
    assert arb.check_lane(engine,state,box)['reason_code']=='contract_conflict'
