import json
from types import SimpleNamespace
import pytest
from backend.studio import agent_routes as ar
from backend.studio.execution_core import ExecutionCore
from backend.studio.collaboration import Bus, validate


def graph(name, **contract):
    return dict(entry=name,nodes=[dict(id=name,name=name,prompt='check',next='end',contract=contract)])


def compile_graph():
    routes={'l1:plan':graph('lead',output='scope',fields=['fields'],kind='PROPOSAL'),
            'l2:A':graph('api',inputs=['scope'],peer='l2:B/web',output='api'),
            'l2:B':graph('web',inputs=['scope']),
            'l3:A':graph('dev',inputs=['api'])}
    deps={'A':[], 'B':[]}
    result=ar.compile_routes(routes,{x:dict(mode='work') for x in deps})
    validate(result,deps)
    return result


@pytest.fixture
def core(tmp_path):
    c=ExecutionCore(tmp_path)
    yield c
    c.close()


def state():
    flow=dict(routes=compile_graph(),digest='test',order=['A','B'],lanes={'A':dict(tasks=['t'])})
    return dict(run_id='one',options=dict(flow=flow),design=dict(target_stack={}),lane=dict(id='A'))


def test_contract_and_peer_delivery(core,monkeypatch):
    calls=[]
    def ask(provider,prompt,data,record,**kwargs):
        calls.append(data)
        return [dict(decision='pass',note='ok',output={'fields':'intro'}),
                dict(question='what about title?'),dict(decision='revise',note='include title'),
                dict(decision='pass',note='title + intro'),dict(decision='pass',note='ok')][len(calls)-1]
    monkeypatch.setattr(ar,'ask',ask)
    s=state()
    for scope in ['l1:plan','l2:A','l3:A']:
        ar.run_route(core,s,scope,None,[])
    assert calls[3]['inputs']['scope']['kind']=='PROPOSAL'
    assert calls[3]['consultation']['note']=='include title'
    assert calls[4]['inputs']['api']['value']['note']=='title + intro'
    rows=Bus(core,s).read()['messages']
    pair=[m for m in rows if m['kind'] in ('REQUEST','OBJECTION')]
    assert len(pair)==2 and pair[0]['thread']==pair[1]['thread']
    assert all(m['received'] for m in rows if m['recipient']!='l2:B/web' or m['kind']=='REQUEST')
    assert not next(m for m in rows if m['recipient']=='l2:B/web' and m['topic'])['received']


def test_versions_conflict_and_isolation(core):
    s=state()
    bus=Bus(core,s)
    for v in (1,2):
        snap=bus.snapshot([], 'key')
        assert bus.publish('a',snap,'key',{'name':v},['b'])==v
    with pytest.raises(ValueError,match='版本'):
        bus.publish('a',snap,'key',{},[])
    with pytest.raises(ValueError,match='写入者'):
        bus.publish('b',bus.snapshot([], 'key'),'key',{},[])
    with pytest.raises(ValueError,match='没有收到'):
        bus.inbox('x',bus.snapshot(['key']))
    with pytest.raises(ValueError,match='缺少输入'):
        Bus(core,dict(s,run_id='two')).snapshot(['key'])
    assert [f['version'] for f in bus.read()['facts']]==[2,1]


def test_contracts_reject_invalid_sources():
    routes=compile_graph()
    deps={'A':[], 'B':[]}
    c=routes['l2:B']['nodes'][0]['contract']
    c['inputs']=['api']
    with pytest.raises(ValueError,match='依赖'):
        validate(routes,deps)
    validate(routes,dict(deps,B=['A']))
    c['output']='api'
    with pytest.raises(ValueError,match='写入者'):
        validate(routes,deps)


@pytest.mark.parametrize('result',[{}, {'fields':''},{'fields':1},{'a':'x'}])
def test_invalid_output_never_published(core,monkeypatch,result):
    monkeypatch.setattr(ar,'ask',lambda *args, **kwargs:dict(decision='pass',note='ok',output=result))
    s=state()
    with pytest.raises(ValueError,match='字段'):
        ar.run_route(core,s,'l1:plan',None,[])
    assert not Bus(core,s).read()['facts']


def test_block_no_delivery(core,monkeypatch):
    s=state()
    s['options']['flow']['routes']['l1:plan']['nodes'][0]['next']='block'
    monkeypatch.setattr(ar,'ask',lambda *args, **kwargs:dict(decision='revise',note='stop',output={'fields':'ok'}))
    with pytest.raises(ValueError,match='阻断'):
        ar.run_route(core,s,'l1:plan',None,[])
    assert not Bus(core,s).read()['facts']


def test_compat_existing():
    routes = {
        'l1:plan': graph('lead', output='scope', fields=['fields'], kind='PROPOSAL'),
        'l2:A': graph('api', inputs=['scope'], output='api'),
        'l2:B': graph('web', inputs=['scope']),
    }
    deps = {'A': [], 'B': []}
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    validate(result, deps)
    # 中文、下划线、版本号点号、省略输出均保持兼容
    routes['l2:B']['nodes'][0]['contract']['output'] = '交付物_v1.2'
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    validate(result, deps)
    routes['l2:B']['nodes'][0]['contract']['output'] = ''
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    validate(result, deps)


def test_new_behavior():
    deps = {'A': [], 'B': []}
    # 仅由点号和短横线组成的非空名称必须被拒绝
    for bad in ('.', '-', '..', '--', '.-', '-.'):
        routes = {
            'l1:plan': graph('lead', output='scope', fields=['fields'], kind='PROPOSAL'),
            'l2:A': graph('api', inputs=['scope'], output=bad),
            'l2:B': graph('web', inputs=['scope']),
        }
        result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
        with pytest.raises(ValueError):
            validate(result, deps)
    # inputs 中同样禁止
    routes = {
        'l1:plan': graph('lead', output='scope', fields=['fields'], kind='PROPOSAL'),
        'l2:A': graph('api', inputs=['scope'], output='api'),
        'l2:B': graph('web', inputs=['scope']),
    }
    routes['l2:B']['nodes'][0]['contract']['inputs'] = ['scope', '.']
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    with pytest.raises(ValueError):
        validate(result, deps)
    # fields 中同样禁止
    routes = {
        'l1:plan': graph('lead', output='scope', fields=['fields', '-'], kind='PROPOSAL'),
        'l2:A': graph('api', inputs=['scope'], output='api'),
        'l2:B': graph('web', inputs=['scope']),
    }
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    with pytest.raises(ValueError):
        validate(result, deps)
    # 省略输出（空字符串）仍然允许
    routes = {
        'l1:plan': graph('lead', output='scope', fields=['fields'], kind='PROPOSAL'),
        'l2:A': graph('api', inputs=['scope']),
        'l2:B': graph('web', inputs=['scope']),
    }
    result = ar.compile_routes(routes, {x: dict(mode='work') for x in deps})
    validate(result, deps)
