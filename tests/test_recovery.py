import pytest

from backend.studio import recovery
from test_execution_core import blueprint, FakeModel

from backend.studio.execution_core import ExecutionCore


@pytest.fixture
def engine(tmp_path):
    core = ExecutionCore(tmp_path)
    yield core
    core.close()


def state():
    keys = ['stock','orders','users']
    return dict(run_id='demo', options={'recovery':True}, design={}, blackboard=dict(active_constraints=[]),
                lanes={'stock':dict(status='awaiting_approval')},
                plan=dict(tasks=[dict(id=k,target_files=[k+'.py']) for k in keys],
                          workstreams=[dict(id=k,task_ids=[k]) for k in keys]))


def test_blocked_is_not_ready_or_integrated(engine,monkeypatch):
    s=state()
    monkeypatch.setattr(engine,'_deps',lambda s:dict(stock=set(),orders={'stock'},users=set()))
    assert [w['id'] for w in engine._ready(s)]==['users']
    s['lanes']['users']=dict(status='merged')
    assert engine._route(s)=='human'
    s['lanes']['stock']['status']='merged'
    assert [w['id'] for w in engine._ready(s)]==['orders']
    s['lanes']['orders']=dict(status='merged')
    assert engine._route(s)=='integration'


def test_file_conflict_is_not_independent(engine,monkeypatch):
    s=state()
    monkeypatch.setattr(engine,'_deps',lambda s:dict(stock=set(),orders={'stock'},users=set()))
    s['plan']['tasks'][-1]['target_files']=['stock.py']
    assert engine._route(s)=='human'



class Reviewed(FakeModel):
    high=False
    def complete(self,messages):
        if 'Code Review Agent' in messages[0]['content']:
            return '{"passed":true,"risk":"%s","reason":"checked"}'%('high' if self.high else 'normal')
        return super().complete(messages)


@pytest.mark.parametrize('error,expected',[
    ('HTTP 402','billing'),('chrome not found at path','environment'),
    ('ERROR collecting tests','test'),('AssertionError','code'),('契约冲突','contract'),
    ('timeout','transient'),('???','unknown')])
def test_router(error,expected):
    assert recovery.classify(error)[0]==expected


def test_recover_after_restart(tmp_path, monkeypatch):
    # Exercise generator retries without invoking an external repair CLI.
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    core=ExecutionCore(tmp_path,Reviewed(fail_always=True))
    try:
        result=core.execute('recover',*blueprint(),dict(recovery=True,max_retries=0))
        assert result['status']=='awaiting_approval'
        assert result['recovery_log'][-1]['kind']=='route'
        cp=result['checkpoint_id']
    finally:
        core.close()
    core=ExecutionCore(tmp_path,Reviewed())
    try:
        with pytest.raises(ValueError,match='检查点'):
            core.hitl('recover','T1',checkpoint='old')
        core.hitl('recover','T1','app/value.py','def value(): return 42\n',checkpoint=cp)
        result=core.execute('recover')
        assert result['status']=='complete',result['recovery_log'][-2:]
        assert result['report']['passed']
        assert core.execute('recover')['report']['commit_sha']==result['report']['commit_sha']
    finally:
        core.close()


def test_no_automatic_high_risk_approval(engine):
    engine.provider=Reviewed()
    engine.provider.high=True
    result=engine.execute('risk',*blueprint(),dict(recovery=True))
    assert result['status']=='awaiting_approval'
    review=next(x for x in result['recovery_log'] if x['kind']=='review')
    assert review['outcome']=='approval'
    with pytest.raises(ValueError):
        recovery.decide(engine,'risk',review['lane'],'stale',True)
    assert not any(x['kind']=='verified' for x in result['recovery_log'])


def test_missing_proof_blocks_integration(engine):
    data=state()
    data['lanes']['stock']['status']='merged'
    with pytest.raises(ValueError,match='缺少'):
        recovery.integration_evidence(engine,data,None)


def test_lossless_intake_rejects_changed_section():
    from backend.studio.spec_sections import index,materialize
    text=('# 标题\n|项目|仓库|\n'+'a'*16000+'\n')*5
    parts=index(text)
    assert text==''.join(text[x['start']:x['end']] for x in parts)
    data={'input_attachments':[dict(text=text,sections=parts,name='spec')]}
    assert len(materialize(data,lambda key,fn:fn(),lambda doc:dict(summary='文档')))==len(parts)
    parts[-1]['sha256']='stale'
    with pytest.raises(ValueError,match='指纹'):
        materialize(data,lambda key,fn:fn(),lambda doc:dict(summary='文档'))


def test_review_retry_with_real_git_and_pytest(engine, monkeypatch):
    # Exercise generator retries without invoking an external repair CLI.
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    engine.provider=Reviewed(fail_first=True)
    s=engine.execute('retry',*blueprint(),dict(recovery=True))
    assert s['status']=='complete',s['recovery_log'][-2:]
    assert set(s['report']['proofs'])=={'WP0','WP1','WP2'}
    assert any(e.get('route')=='retry' for e in s['recovery_log'])


def test_independent_worker_drains_before_hitl(engine, monkeypatch):
    # Exercise generator retries without invoking an external repair CLI.
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    import json
    class TwoLanes(Reviewed):
        def complete(self,messages):
            data=json.loads(messages[1]['content'])
            if data.get('task',{}).get('id')=='USERS':
                return json.dumps(dict(summary='independent',files=[
                    dict(path='app/users.py',content='def count(): return 2\n'),
                    dict(path='tests/test_users.py',content='from app.users import count\ndef test_count(): assert count()==2\n')]))
            return super().complete(messages)
    engine.provider=TwoLanes(fail_always=True)
    design,plan=blueprint()
    design['repo_layout'].extend([dict(path='app/users.py',role='backend'),dict(path='tests/test_users.py',role='test')])
    plan['tasks'].append(dict(id='U',target_files=['app/users.py'],test_files=['tests/test_users.py'],depends_on=[dict(task_id='T0')]))
    plan['workstreams'].append(dict(id='USERS',layer=1,task_ids=['U']))
    result=engine.execute('mixed',design,plan,dict(recovery=True,parallelism=1,max_retries=0))
    assert result['status']=='awaiting_approval'
    assert result['waiting']['WP2']['owners']==['WP1']
    assert result['lanes']['USERS']['status']=='merged'
    assert not result.get('report')
    engine.hitl('mixed','T1','app/value.py','def value(): return 42\n')
    final=engine.execute('mixed')
    assert final['status']=='complete',final['recovery_log'][-2:]
    assert sum(e['kind']=='verified' and e['lane']=='USERS' for e in final['recovery_log'])==1


def test_review_changes_invalidate_before_commit(engine):
    box=engine.workspace('scope')
    box.initialize()
    box.commit('start')
    s=dict(run_id='scope',options={},design={},lane=dict(id='L',tasks=[dict(id='T')],allowed_files=['test.py'],gate_tests=[]))
    engine.provider=Reviewed()
    (box.root/'test.py').write_text('x=1')
    rev=recovery.review(engine,s,box.diff(),dict(parent=box.git('rev-parse','HEAD')))
    s['lane']['tasks'][0]['title']='changed'
    with pytest.raises(ValueError,match='契约'):
        recovery.verified_commit(engine,s,box,rev,dict(exit_code=0,passed=1))


def test_invalid_review_and_missing_test_evidence(engine):
    s=dict(run_id='scope',options={},design={},lane=dict(id='L',tasks=[dict(id='T')],allowed_files=[],gate_tests=[]))
    class Bad:
        def complete(self,messages):
            return '{"passed":true}'
    engine.provider=Bad()
    with pytest.raises(ValueError,match='审查结果'):
        recovery.review(engine,s,[],dict(parent='base'))
    with pytest.raises(ValueError,match='证据'):
        recovery.verified_commit(engine,s,None,'v',dict(exit_code=0,passed=0))


def test_partial_retest_does_not_clear_sibling(engine):
    engine.emit('pair','node.status',dict(node='gate_node',workstream_id='W',status='awaiting_approval',
        test_summary=dict(stdout='FAILED t.py::a\nFAILED t.py::b')))
    assert recovery.missing_retests(engine,'pair','W',dict(exit_code=0,stdout='PASSED t.py::a'))==['t.py::b']
    assert not recovery.missing_retests(engine,'pair','W',dict(exit_code=0,stdout='PASSED t.py::a\nPASSED t.py::b'))


def test_wrong_fixture_goes_to_qa_without_editing_source(engine):
    import json
    class TestRepair:
        def complete(self,messages):
            if 'QA Agent' in messages[0]['content']:
                return json.dumps(dict(reason='bad fixture',edits=[dict(path='test_value.py',before='bad_fixture',after='tmp_path')]))
            return json.dumps(dict(approved=True,reason='fixture name only'))
    engine.provider=TestRepair()
    box=engine.workspace('fixture')
    box.initialize()
    (box.root/'test_value.py').write_text('def test_ok(bad_fixture): assert 1')
    (box.root/'source.py').write_text('x=2')
    state=dict(run_id='fixture',lane=dict(id='WP1',tasks=[dict(id='T1')],
              allowed_files=['test_value.py','source.py'],gate_tests=['test_value.py']),
              options={},design={},test_summary=dict(stderr='fixture not found'))
    recovery.qa_retry(engine,state,box)
    assert (box.root/'test_value.py').read_text()=='def test_ok(tmp_path): assert 1'
    assert (box.root/'source.py').read_text()=='x=2'
    assert recovery.history(engine,'fixture')[-1]['kind']=='test_change'


def test_high_risk_repair_rejected_before_apply(engine):
    engine.provider=Reviewed()
    engine.provider.high=True
    box=engine.workspace('patch')
    box.initialize()
    (box.root/'source.py').write_text('x=2')
    sha=box.commit('original')
    with pytest.raises(ValueError,match='独立审查'):
        recovery.approve_patch(engine,dict(run_id='patch',options=dict(recovery=True),design={}),
                               box,['source.py'],[dict(path='source.py',before='x=2',after='x=0')],
                               [dict(id='A',evidence='bug')])
    assert box.git('rev-parse','HEAD')==sha
    assert not box.git('status','--porcelain')


def test_after_commit_crash_does_not_duplicate_commit(engine):
    engine.provider=Reviewed()
    box=engine.workspace('restart')
    box.initialize()
    parent=box.commit('base')
    s=dict(run_id='restart',options={},design={},lane=dict(id='L',tasks=[dict(id='T')],allowed_files=['a.py'],gate_tests=[]))
    (box.root/'a.py').write_text('x=1')
    rev=recovery.review(engine,s,box.diff(),dict(parent=parent))
    recovery.record(engine,'restart','L','precommit',rev,dict(parent=parent,tests=dict(exit_code=0,passed=1)))
    sha=box.commit('Verified workstream L ['+rev+']')
    for _ in range(2):
        assert recovery.recover_commit(engine,s,box,sha)['status']=='passed'
    assert box.git('rev-parse','HEAD')==sha
    assert len([e for e in recovery.history(engine,'restart') if e['kind']=='verified'])==1


def test_three_failures_stop_retries(engine, monkeypatch):
    # Exercise generator retries without invoking an external repair CLI.
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    engine.provider=Reviewed(fail_always=True)
    result=engine.execute('budget',*blueprint(),dict(recovery=True,max_retries=2))
    attempts=[x for x in result['recovery_log'] if x['kind']=='route']
    assert [x['route'] for x in attempts]==['retry','retry','takeover']
    assert result['status']=='awaiting_approval'
    assert not result.get('report')


def test_approval_only_valid_for_reviewed_worktree(engine):
    engine.provider=Reviewed()
    engine.provider.high=True
    result=engine.execute('changed',*blueprint(),dict(recovery=True))
    review=next(x for x in result['recovery_log'] if x['kind']=='review')
    box=engine.workspace('changed').worktree(review['lane'])
    (box.root/'app/value.py').write_text('def value(): return 43')
    with pytest.raises(ValueError,match='文件已经改变'):
        recovery.decide(engine,'changed',review['lane'],review['revision'],True)
    assert not any(x['kind']=='decision' for x in recovery.history(engine,'changed'))


def test_context_contains_bounded_original_passage():
    from backend.studio.spec_sections import excerpts,index
    text='库存预警和补货明细\n'*9000+'PMS stock'
    data={'input_attachments':[dict(text=text,sections=index(text),name='spec')]}
    rows=excerpts(data,dict(topic='PMS stock'),'reviewer')
    assert any('PMS stock' in row['text'] for row in rows)
    assert sum(len(row['text']) for row in rows)<=9000
    assert all(text.startswith(row['text'],row['offset']) for row in rows)


def test_sandbox_decision_rechecks_same_snapshot(engine):
    engine.provider=Reviewed()
    engine.provider.high=True
    s=engine.execute('decision',*blueprint(),dict(recovery=True))
    event=next(x for x in s['recovery_log'] if x['kind']=='review')
    assert s['status']=='awaiting_approval'
    recovery.decide(engine,'decision',event['lane'],event['revision'],True)
    engine.provider.high=False
    result=engine.execute('decision')
    assert result['status']=='complete',result['recovery_log'][-2:]
    assert result['report']['passed']


def test_xml_handoff_rejects_sqlite_default_and_missing_csharp():
    spec={'requirements':[dict(goal='使用本地 XML 持久化')]}
    doc=dict(target_stack=dict(backend='windows-desktop',database='sqlite',test_command='studio-windows verify'),
             repo_layout=[dict(path='src/Program.cs')])
    with pytest.raises(ValueError,match='XML'):
        recovery.check_design(spec,doc)
    doc['target_stack']['database']='xml'
    recovery.check_design(spec,doc)
    doc['repo_layout']=[dict(path='app/App.csproj')]
    with pytest.raises(ValueError,match='src/'):
        recovery.check_design(spec,doc)


def test_same_review_cannot_reroll_rejection(engine):
    import json
    from backend.studio.codegen.policy import project_policy

    class Reviewer:
        calls = 0

        def complete(self, messages):
            self.calls += 1
            payload = json.loads(messages[1]['content'])
            assert payload['contract']['policy']['rules']['STYLE']
            assert payload['shared']['available_signatures']
            return json.dumps(dict(passed=False, risk='normal', owner='DEV',
                                   reason='wrong sign', suggestion='add back stock',
                                   retest='simulate save failure'))

    engine.provider = Reviewer()
    data = dict(run_id='same', design={}, context={'available_signatures': 'class Stock'},
                options={'project_policy': project_policy({})},
                lane=dict(id='L', tasks=[dict(id='T')], allowed_files=['x.py'], gate_tests=[]))
    diff = [dict(file_path='x.py', status='M', after_lines=['n -= 1'])]
    for _ in range(2):
        with pytest.raises(ValueError, match='add back stock.*simulate save failure'):
            recovery.review(engine, data, diff, dict(parent='base'))
    assert engine.provider.calls == 1
    assert recovery.history(engine, 'same')[-1]['reused_from']
    data['options']['project_policy']['version'] += 1
    with pytest.raises(ValueError, match='wrong sign'):
        recovery.review(engine, data, diff, dict(parent='base'))
    assert engine.provider.calls == 2
    data['context']['available_signatures'] = 'class StockV2'
    with pytest.raises(ValueError, match='wrong sign'):
        recovery.review(engine, data, diff, dict(parent='base'))
    assert engine.provider.calls == 3


def test_line_reference_resolves_exact_source_or_fails():
    from backend.studio.spec_sections import numbered_materials, resolve_reference
    raw = "title\r\n\r\n| value |  16  |"
    doc = dict(id="attachment:1:3", text=raw)
    assert "@3 | value |  16  |" in numbered_materials([doc])[0]["text"]
    assert doc["text"] == raw
    assert resolve_reference(raw, "@3") == "| value |  16  |"
    for invalid in ("@2", "@5", "@1-3", "value 16", " "):
        with pytest.raises(ValueError):
            resolve_reference(raw, invalid)


def test_execution_contract_revision_preserves_scope_and_checks_business_results():
    from copy import deepcopy
    from backend.studio.runtime import revise_execution_contract

    api = dict(name="order", method="POST", path="/orders")
    step = dict(method="POST", path="/orders", json={"qty": 2},
                expect_status=200, assert_json={"stock": 8})
    previous = dict(
        title="inventory", summary="preserve", introduction=dict(purpose="sale"),
        overview=dict(scope="stock"), interfaces=[dict(**api, output_result="stock")],
        entities=[dict(name="order", fields=[dict(name="n", type="int", description="quantity")])],
        flows=[dict(name="sale", steps=["submit"])], target_stack=dict(backend="windows-desktop"),
        repo_layout=[dict(path="src/Db.cs", role="backend", owner_module="M1", responsibility="Db")],
        api_contracts=[api], db_ddl=[dict(table="orders", sql="create table orders(n int)")],
        smoke_scenarios=[dict(name=str(i), steps=[deepcopy(step)]) for i in range(3)])
    patch = {k: deepcopy(previous[k]) for k in ("repo_layout", "target_stack", "smoke_scenarios")}
    patch["repo_layout"][0]["responsibility"] = "Db.Save(int n)"
    assert revise_execution_contract(previous, patch)["summary"] == "preserve"
    with pytest.raises(ValueError, match="仅返回"):
        revise_execution_contract(previous, dict(patch, summary="replace"))
    patch["smoke_scenarios"][0]["steps"][0]["assert_json"] = {}
    with pytest.raises(ValueError, match="断言"):
        revise_execution_contract(previous, patch)
    patch["repo_layout"][0]["owner_module"] = "M2"
    with pytest.raises(ValueError, match="遗漏"):
        revise_execution_contract(previous, patch)


def test_terminal_check_cycle_preserves_writes_and_task_dependencies():
    from backend.app.planner.workstreams import route_terminal_checks
    groups = [dict(id="QA", task_ids=["smoke", "check"]),
              dict(id="BUILD", task_ids=["program", "build"])]
    tasks = [
        dict(id="smoke", target_files=["Smoke.cs"]),
        dict(id="program", target_files=["Program.cs"]),
        dict(id="build", depends_on=[dict(task_id="smoke")]),
        dict(id="check", kind="verification", depends_on=[dict(task_id="program")]),
    ]
    result = route_terminal_checks(groups, tasks)
    assert result[0]["task_ids"] == ["smoke"]
    assert result[1]["task_ids"] == ["program", "build", "check"]
    assert groups[0]["task_ids"] == ["smoke", "check"]
    assert route_terminal_checks(result, tasks) == result
    tasks[-1]["target_files"] = ["Verifier.cs"]
    with pytest.raises(ValueError, match="成环"):
        route_terminal_checks(groups, tasks)


def test_large_windows_generates_in_task_order_with_sibling_context(engine):
    import json

    calls = []

    class Capture:
        def complete(self, messages):
            payload = json.loads(messages[1]['content'])
            calls.append(payload)
            path, = payload['task']['allowed_files']
            return json.dumps(dict(summary='ok', files=[
                dict(path=path, content='public class ' + path[4:-3] + ' {}')]))

    engine.provider = Capture()
    box = engine.workspace('large')
    box.initialize()
    box.commit('base')
    paths = ['src/Contracts.cs', 'src/Order.cs']
    layout = [dict(path=p, role='backend') for p in paths + [f'src/A{i}.cs' for i in range(12)]]
    items = [dict(id=str(i), target_files=[paths[i]]) for i in range(2)]
    items.append(dict(id='extra', target_files=[paths[1]]))
    items[1]['target_files'].append('src/A0.cs')
    paths.append('src/A0.cs')
    data = dict(run_id='large', options=dict(recovery=True), constraints=[], context={},
                design=dict(target_stack=dict(backend='windows-desktop'), repo_layout=layout),
                lane=dict(id='DEV', tasks=items, allowed_files=paths, gate_tests=[]))
    assert not engine._generate_files(data)['error']
    assert [p['task']['task_ids'] for p in calls] == [['0'], ['1', 'extra'], ['1', 'extra']]
    assert 'public class Contracts' in calls[1]['context']['available_signatures']
    assert 'public class A0' in calls[2]['context']['available_signatures']
    assert recovery.classify('未按当前 L2 任务生成文件')[0] == 'code'


def test_review_patch_scope_is_derived_from_reviewed_chunk_and_version(engine):
    import json

    class RejectOne:
        def complete(self, messages):
            path = json.loads(messages[1]['content'])['change']['path']
            return json.dumps(dict(passed=path != "Audit.cs", owner="DEV", risk="normal",
                                   reason="wrong actor", file="Other.cs"))

    engine.provider = RejectOne()
    box = engine.workspace("narrow")
    box.initialize()
    parent = box.commit("base")
    paths = ["Audit.cs", "Other.cs"]
    for name in paths:
        (box.root / name).write_text("class Example {}")
    data = dict(run_id="narrow", options={}, design={}, feedback={"failure_output": "wrong actor"},
                test_summary={"category": "code"},
                lane=dict(id="L", tasks=[dict(id="T", target_files=paths)],
                          allowed_files=paths, gate_tests=[]))
    with pytest.raises(ValueError, match="wrong actor"):
        recovery.review(engine, data, box.diff(), dict(parent=parent))
    assert recovery.rejected_files(engine, data, box, paths) == ["Audit.cs"]
    assert not recovery.rejected_files(engine, data, box, ["Other.cs"])
    (box.root / "Other.cs").write_text("class Changed {}")
    assert not recovery.rejected_files(engine, data, box, paths)


@pytest.mark.skipif(__import__('os').name != 'nt', reason='Windows csc')
def test_windows_library_gate_has_no_release_or_smoke_claim(engine):
    box = engine.workspace('compile')
    box.initialize()
    source = box.root / 'src' / 'Library.cs'
    source.parent.mkdir(exist_ok=True)
    source.write_text('public class Library { public int Read() { int x; return x; } }')
    bad = box.compile_windows_library(30, lambda *_: None)
    assert bad['exit_code'] and 'CS0165' in bad['stdout']
    source.write_text('public class Library { public int Read() { return 2; } }')
    good = box.compile_windows_library(30, lambda *_: None)
    assert good['exit_code'] == 0 and good['verification'] == 'compile_only'
    assert good['passed'] == 0 and 'smoke_passed' not in good
    assert not (box.root / '.studio-delivery' / 'StudioApp.exe').exists()


def test_interrupted_review_retries_only_interrupted_chunk(engine, monkeypatch):
    import json
    from http.client import RemoteDisconnected

    calls = []

    class Provider:
        def complete(self, messages):
            offset = json.loads(messages[1]['content'])['change']['offset']
            calls.append(offset)
            if len(calls) == 2:
                raise RemoteDisconnected("Remote end closed connection without response")
            return json.dumps(dict(passed=True, risk='normal', reason='checked'))

    monkeypatch.setattr(recovery.time, "sleep", lambda _: None)
    engine.provider = Provider()
    data = dict(run_id='net', design={}, options={},
                lane=dict(id='L', tasks=[dict(id='T')], allowed_files=['x.cs'], gate_tests=[]))
    changes = [dict(file_path='x.cs', status='M', after_lines=['x' * 17000])]
    recovery.review(engine, data, changes, dict(parent='p'))
    assert calls == [0, 16000, 16000]
    assert recovery.history(engine, 'net')[0]['kind'] == 'review_transport'
    assert recovery.classify('独立审查连接重试耗尽')[0] == 'review_transport'


def test_high_risk_rejection_cannot_be_routed_to_unattended_generation(engine):
    import json

    class Reject:
        def complete(self, messages):
            return json.dumps(dict(passed=False, risk='high', owner='DEV',
                                   reason='failed approval check', suggestion='repair authorization'))

    engine.provider = Reject()
    state = dict(run_id='financial', options={}, design={},
                 lane=dict(id='L', tasks=[dict(id='T')], allowed_files=[], gate_tests=[]))
    with pytest.raises(ValueError) as error:
        recovery.review(engine, state, [], dict(parent='p'))
    assert recovery.classify(error.value) == ('high_risk', '人工复核')
    assert 'repair authorization' in str(error.value)
    assert recovery.history(engine, 'financial')[-1]['outcome'] == 'rejected'


def test_recommend_notes_handles_missing_files_review_and_fallback():
    # 1. Missing files mismatch (real WP1_IMPL shape)
    lane = dict(tasks=[dict(
        id='T-MSG-I2',
        title='鉴权与限速',
        test_summary=dict(
            stderr=(
                "未按当前 L2 任务生成文件：期望 ['app/audit.py', 'app/auth.py', 'app/routers/auth.py']，"
                "实际 ['app/routers/auth.py']\n覆盖率 None 未满足 80%"
            )
        ),
    )])
    notes = recovery.recommend_notes('WP1_IMPL', lane, events=[])
    assert len(notes) >= 2
    assert notes[0]['label'] == '补齐缺失文件并重验'
    assert 'app/audit.py' in notes[0]['note']
    assert 'app/auth.py' in notes[0]['note']
    assert 'app/routers/auth.py' in notes[0]['note']
    assert 'ORCH-SCOPE-01' in notes[0]['rule_ids']
    assert any('80%' in n['note'] for n in notes)

    # 2. Rejected independent review with rule_ids
    review_events = [dict(
        lane='WP2',
        kind='review',
        outcome='rejected',
        rule_ids=['PROJ-STATE-01'],
        reviews=[dict(
            passed=False,
            file='app/order_service.py',
            rule_ids=['PROJ-STATE-01'],
            suggestion='将订单状态变更与流水写入同一事务',
            retest='并发重复回调返回 200 且仅记一条流水',
        )],
    )]
    review_notes = recovery.recommend_notes('WP2', dict(tasks=[]), events=review_events)
    assert review_notes[0]['label'] == '按独立审查意见修复'
    assert 'PROJ-STATE-01' in review_notes[0]['rule_ids']
    assert 'app/order_service.py' in review_notes[0]['note']

    # 3. Fallback when stderr is empty/unclassified
    fallback = recovery.recommend_notes('WP9', dict(tasks=[dict(id='T9', title='收尾')]), events=[])
    assert len(fallback) == 1
    assert 'WP9' in fallback[0]['note']


def test_pytest_unrecognized_arguments_classified_as_environment():
    assert recovery.classify('python -m pytest: error: unrecognized arguments: --cov=app') == ('environment', '环境')
    assert recovery.classify('pytest: error: invalid plugin flag') == ('environment', '环境')
    # Script-level CLI errors must NOT be misclassified as platform environment errors.
    assert recovery.classify('static_check: error: unrecognized arguments: --path foo') != ('environment', '环境')


def test_reflector_case_tag_ignores_pytest_parametrize_names():
    from backend.studio.codegen.reflector import reflect

    out = reflect(
        dict(
            exit_code=1,
            stdout='FAILED tests/test_static_check.py::test_scan[security] boom\n'
                   'FAILED tests/test_static_check.py::test_scan[tests] boom\n'
                   'AssertionError: [str] mismatch\n'
                   '[TC-01] order status mismatch\n'
                   '[PY-SEC-01] unsafe query detected\n',
            stderr='',
        ),
        [],
    )
    rules = {d['rule'] for d in out['diagnostics']}
    assert 'security' not in rules
    assert 'tests' not in rules
    assert 'str' not in rules
    assert 'TC-01' in rules
    assert 'PY-SEC-01' in rules
