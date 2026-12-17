import pytest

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

from backend.studio import recovery
from test_execution_core import blueprint, FakeModel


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


def test_recover_after_restart(tmp_path):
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


def test_review_retry_with_real_git_and_pytest(engine):
    engine.provider=Reviewed(fail_first=True)
    s=engine.execute('retry',*blueprint(),dict(recovery=True))
    assert s['status']=='complete',s['recovery_log'][-2:]
    assert set(s['report']['proofs'])=={'WP0','WP1','WP2'}
    assert any(e.get('route')=='retry' for e in s['recovery_log'])
