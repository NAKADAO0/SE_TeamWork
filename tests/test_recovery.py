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
