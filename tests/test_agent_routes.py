import pytest
from backend.studio.flow import compile_flow


def route():
    return dict(entry='a',nodes=[
        dict(id='a',name='分析 Agent',prompt='检查范围',next='c',when='iteration',yes='b',limit=1),
        dict(id='b',name='复核 Agent',prompt='复核范围',next='end',when='pass',yes='a',limit=1),
        dict(id='c',name='收束 Agent',prompt='汇总',next='end')])


def build(routes):
    return compile_flow(dict(tasks=[dict(id='T')],workstreams=[dict(id='W',layer=1,task_ids=['T'])]),
                        dict(target_stack={'backend':'fastapi'}),{},dict(routes=routes))


@pytest.mark.parametrize('scope',['l1:plan','l1:integration','l2:W','l3:W','review:W'])
def test_edited_graph_executes_and_stops_at_limit(scope):
    flow=build({scope:route()})
    from backend.studio.agent_routes import walk
    calls=[]
    def respond(node,history):
        calls.append(node['id'])
        return {'decision':'pass','note':'ok'}
    history=walk(flow['routes'][scope],dict(iteration=True),respond)
    assert calls==['a','b','a','c']
    assert history[2]['reason']=='limit'
    assert history[2]['target']=='c'
    calls.clear()
    walk(flow['routes'][scope],dict(iteration=False),respond)
    assert calls==['a','c']


def test_bad_topologies_rejected():
    for change in [dict(next='a'),dict(yes='ghost'),dict(limit=-1),dict(when='eval'),dict(id='b')]:
        r=route()
        r['nodes'][0].update(change)
        with pytest.raises(ValueError):
            build({'l1:plan':r})
    with pytest.raises(ValueError):
        build({'l2:X':route()})


def test_explicit_block_cannot_fall_through():
    from backend.studio.agent_routes import walk
    graph=route()
    graph['nodes'][-1]['next']='block'
    with pytest.raises(ValueError,match='阻断'):
        walk(build({'l3:W':graph})['routes']['l3:W'],{},lambda *a:dict(decision='revise',note='证据缺失'))


def test_agent_positions_survive_compilation():
    graph = route()
    node = graph['nodes'][0]
    node['position'] = {'x': -124, 'y': 145}
    compiled = build({'l1:plan': graph})
    assert compiled['routes']['l1:plan']['nodes'][0]['position'] == node['position']
    for invalid in ({'x': 0}, {'x': True, 'y': 0}, {'x': 0, 'y': 100001}):
        node['position'] = invalid
        with pytest.raises(ValueError):
            build({'l1:plan': graph})
