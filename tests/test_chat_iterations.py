import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.store import PlanStore
from backend.studio import storage
from backend.studio.iteration_api import iteration_router
from backend.studio.execution_api import sandbox_options
from backend.studio.execution_core import ExecutionCore
from backend.studio.iterations import delta_for, apply_edits
from backend.studio.sandbox import Sandbox
from backend.studio.codegen.module_coder import regenerate_files


def example():
    paths = [('src/App.cs', 'frontend'), ('src/Data.cs', 'backend'), ('src/Test.cs', 'test')]
    design = dict(repo_layout=[dict(path=p, role=r) for p, r in paths],
                  target_stack=dict(backend='windows-desktop'), api_contracts=[{}],
                  db_ddl=[{}], smoke_scenarios=[{}])
    tasks = [dict(id=str(i), target_files=[p], test_files=[],
                  depends_on=[dict(task_id=str(i-1))] if i else []) for i,(p,_) in enumerate(paths)]
    return design, dict(tasks=tasks, workstreams=[dict(id='W'+t['id'], task_ids=[t['id']]) for t in tasks])


def test_delta_keeps_dependencies_and_freezes_tests():
    design, plan = example()
    delta = delta_for(plan, design, ['src/Data.cs'])
    assert delta['tasks'] == ['1']
    assert delta['regression'] == ['2']
    assert delta['reused'] == ['W0', 'W2']
    for paths in ([], ['src/Test.cs'], ['../App.cs']):
        with pytest.raises(ValueError):
            delta_for(plan, design, paths)


def test_workspace_never_adopts_existing_directory(tmp_path):
    core = ExecutionCore(tmp_path/'state')
    try:
        (tmp_path/'existing').mkdir()
        with pytest.raises(ValueError):
            core.bind_directory('existing', tmp_path)
        core.bind_directory('new', tmp_path)
        assert core.workspace('new').root == tmp_path/'new'
        with pytest.raises(ValueError):
            core.bind_directory('new', tmp_path/'existing')
    finally:
        core.close()


def test_checkpoint_and_iteration_require_current_commit(tmp_path, monkeypatch):
    store = PlanStore(tmp_path/'state'/'studio.sqlite3')
    store.initialize()
    storage.initialize(store)
    design, plan = example()
    parent = storage.create(store, 'App', 'requirements', {})
    rid = parent['id']
    storage.change(store, rid, 'ready', mutate=lambda s:s.update(
        detailed_design=design, status='complete', plan_ref=dict(plan_id='original',revision=1)))
    engine = ExecutionCore(tmp_path/'state')
    store._execution_core = engine
    try:
        root = engine.workspace(rid)
        root.initialize()
        sha = root.commit('verified')
        monkeypatch.setattr(engine, 'read', lambda _:dict(status='complete', report=dict(passed=True,commit_sha=sha)))
        monkeypatch.setattr(store, 'read', lambda *args:dict(plan=plan))
        monkeypatch.setattr('backend.studio.iteration_api.impact', lambda *args:delta_for(plan, design, ['src/App.cs']))
        class Adapter:
            def validate(self, ref):
                return dict(errors=[])
            def compile(self, ref):
                return dict(compiled=True)
        app = FastAPI()
        app.include_router(iteration_router(store, Adapter()))
        with TestClient(app) as client:
            url = '/runs/'+rid
            new = dict(change='Change the title')
            assert client.post(url+'/iterations',json=new).status_code == 409
            sign = dict(reviewer='QA',note='read',commit_sha='0'*40)
            assert client.post(url+'/checkpoint',json=sign).status_code == 409
            sign.update(commit_sha=sha)
            assert client.post(url+'/checkpoint',json=sign).status_code == 200
            response = client.post(url+'/iterations',json=new)
            assert response.status_code == 201, response.text
            child = response.json()
            assert child['iteration']['baseline'] == sha
            assert child['project_id']==rid and child['version']==1
            assert child['status']=='awaiting_confirmation' and 'architecture_checkpoint' not in child
            assert child['plan_ref']['plan_id'] != 'original'
            assert client.put('/runs/'+child['id']+'/workspace',json=dict(path=str(tmp_path)),
                              headers={'origin':'http://outside.example'}).status_code == 403
            root.commit('changed')
            assert client.post(url+'/iterations',json=new).status_code == 409
    finally:
        engine.close()


def test_dispatch_limits():
    _, plan = example()
    cfg = {'BP-FANOUT':dict(parallelism=2, qa_budget=1), 'W0':dict(max_retries=4)}
    opts = sandbox_options(dict(orchestration_config=cfg),plan,{})
    assert opts['parallelism']==2 and opts['qa_budget']==1
    assert opts['lane_config']=={'W0':dict(max_retries=4)}
    cfg['BP-FANOUT']['qa_budget']=4
    with pytest.raises(ValueError):
        sandbox_options(dict(orchestration_config=cfg),plan,{})


def test_smoke_with_included_fastapi_router(tmp_path):
    from backend.studio.smoke_runner import run_smoke
    root = Sandbox(tmp_path)
    (tmp_path/'app').mkdir()
    (tmp_path/'app/__init__.py').touch()
    (tmp_path/'app/main.py').write_text("""
from fastapi import FastAPI, APIRouter
app = FastAPI()
router = APIRouter()
@router.get('/events')
def events():
    return [1,2]
app.include_router(router, prefix='/api')
""")
    scenario = dict(name='events', steps=[dict(path='/api/events', method='GET', expect_status=200, assert_json=[1,2])])
    result = run_smoke(root, [scenario], 30)[0]
    assert result['passed'] and '/api/events' in result['registered_routes']


def test_qa_patch_is_atomic_and_rejects_out_of_scope(tmp_path):
    root = Sandbox(tmp_path)
    root.write_files([dict(path='windows.cs',content='line\r\nnext')], ['windows.cs'])
    assert (tmp_path/'windows.cs').read_text() == 'line\nnext'
    (tmp_path/'a').write_text('old')
    edit = dict(path='a', before='old', after='new')
    for bad in [dict(edit, path='../b'), dict(edit, path='tests'), dict(edit, before='missing')]:
        with pytest.raises(ValueError):
            apply_edits(root, ['a'], [edit, bad])
        assert (tmp_path/'a').read_text() == 'old'


class Fixture:
    def complete(self, messages):
        body = json.loads(messages[-1]['content'])
        if 'task' in body:
            return json.dumps(dict(files=[dict(path=path, content='old') for path in body['task']['allowed_files']], summary='create'))
        return json.dumps(dict(summary='fix', edits=[dict(path='src/App.cs', before='old', after='fixed')]))


def test_incomplete_manifest_splits_generation():
    order = []
    class Single:
        def complete(self, messages):
            doc = json.loads(messages[1]['content'])
            path, = doc['task']['allowed_files']
            assert [f['path'] for f in doc['context']['generated_in_package']] == order
            order.append(path)
            return json.dumps(dict(files=[dict(path=path, content='cs')], summary='one file'))
    names = ['src/Program.cs', 'src/Form.cs', 'src/Form.Designer.cs']
    result = regenerate_files(dict(allowed_files=names), {}, [], example()[0], {}, Single(), lambda x:None)
    assert order == [*reversed(names)]
    assert len(result['files']) == 3


def test_qa_retests_then_delta_reuses_git(tmp_path, monkeypatch):
    def verify(root, *args, **kwargs):
        good = (root.root/'src/App.cs').read_text() == 'fixed'
        if good:
            (root.root/'.studio-delivery').mkdir(exist_ok=True)
            (root.root/'.studio-delivery/StudioApp.exe').write_bytes(b'test')
        return dict(exit_code=int(not good), passed=int(good), coverage=None,
                    stdout='' if good else 'src/App.cs(1,1): error CS1002', stderr='')
    monkeypatch.setattr(Sandbox, 'run', verify)
    core = ExecutionCore(tmp_path/'state', Fixture())
    try:
        design, plan = example()
        state = core.execute('base', design, plan, dict(qa_budget=3))
        assert state['status'] == 'complete'
        assert state['qa'][0]['status'] == 'verified'
        assert state['qa'][0]['files'] == ['src/App.cs']
        sha = state['report']['commit_sha']
        iteration = dict(parent='base', baseline=sha, change='update data',
                         delta=delta_for(plan, design, ['src/Data.cs']))
        class Patch:
            def complete(self, messages):
                return json.dumps(dict(summary='edit', edits=[dict(path='src/Data.cs', before='old', after='new')]))
        core.provider = Patch()
        state = core.execute('next', design, plan, dict(iteration=iteration))
        assert state['report']['passed'] and state['report']['base_commit'] == sha
        assert state['lanes']['W0']['reused']
        assert core.workspace('next').git('diff','--name-only',sha,'HEAD') == 'src/Data.cs'
        assert (core.workspace('base').root/'src/Data.cs').read_text() == 'old'
    finally:
        core.close()


def test_qa_stops_at_budget_and_requires_manual_review(tmp_path, monkeypatch):
    def failed(root, *args, **kwargs):
        return dict(exit_code=1, passed=0, coverage=None, stdout='src/App.cs(1,1): error CS1002', stderr='')
    monkeypatch.setattr(Sandbox, 'run', failed)
    core = ExecutionCore(tmp_path/'state', Fixture())
    try:
        state = core.execute('base', *example(), dict(qa_budget=1))
        assert state['status']=='awaiting_approval' and not state['report']['passed']
        assert len(state['qa']) == 1 and state['qa'][0]['status']=='unresolved'
        assert (core.workspace('base').root/'src/Test.cs').read_text()=='old'
    finally:
        core.close()


def test_hitl_reopens_transitive_readonly_checks():
    from backend.studio.execution_core import _affected_checks, _pending_lanes

    assert _pending_lanes('WP1') == ['WP1']
    assert _pending_lanes('["WP1","WP2"]') == ['WP1', 'WP2']
    plan = dict(tasks=[dict(id='A', target_files=['app.py']), dict(id='B'), dict(id='C'), dict(id='D')],
                workstreams=[dict(id=name, task_ids=[name]) for name in 'ABCD'])
    deps = {'A': set(), 'B': {'A'}, 'C': {'B'}, 'D': set()}
    assert _affected_checks(plan, deps, {'A'}) == {'B', 'C'}


def test_rerun_execution_clones_clean_version_and_confirms_plan(tmp_path):
    from contextlib import closing
    from backend.review import confirmed_snapshot

    store = PlanStore(tmp_path / 'state' / 'studio.sqlite3')
    store.initialize()
    storage.initialize(store)
    design, plan = example()
    parent = storage.create(store, 'App', 'requirements', {})
    rid = parent['id']
    storage.change(store, rid, 'ready', mutate=lambda s: s.update(
        detailed_design=design,
        status='complete',
        plan_ref=dict(plan_id='orig-plan', revision=1),
        project_rules=dict(status='frozen', digest='old-frozen-digest', detailed_rules=[]),
        project_template=dict(template_id='win-desktop-business', status='frozen'),
    ))
    with closing(store.connect()) as db:
        db.execute('CREATE TABLE IF NOT EXISTS artifacts (plan_id TEXT, revision INTEGER, kind TEXT, body TEXT, PRIMARY KEY(plan_id, revision, kind))')
        db.execute('INSERT INTO plans VALUES (?,1)', ('orig-plan',))
        db.execute('INSERT INTO revisions VALUES (?,1,?)', ('orig-plan', json.dumps(plan, ensure_ascii=False)))
        db.commit()

    engine = ExecutionCore(tmp_path / 'state')
    store._execution_core = engine
    confirmed_calls = []

    class Adapter:
        def validate(self, ref):
            return dict(errors=[])

        def compile(self, ref):
            return dict(compiled=True, execution_plan_id='EP-NEW-1')

        def confirm(self, ref, exec_id):
            confirmed_calls.append((ref, exec_id))
            with closing(store.connect()) as db:
                db.execute('INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)', (
                    ref['plan_id'], ref['revision'], 'execution',
                    json.dumps(dict(execution_plan_id=exec_id, compiled=True)),
                ))
                db.execute('INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)', (
                    ref['plan_id'], ref['revision'], 'confirmation',
                    json.dumps(dict(execution_plan_id=exec_id)),
                ))
                db.commit()
            return dict(confirmed=True)

    try:
        app = FastAPI()
        app.include_router(iteration_router(store, Adapter()))
        with TestClient(app) as client:
            resp = client.post(f'/runs/{rid}/rerun-execution', json={})
            assert resp.status_code == 201, resp.text
            child = resp.json()
            assert child['id'] != rid
            assert child['project_id'] == rid
            assert child['version'] == 1
            assert child['rerun_from'] == rid
            assert child['status'] == 'complete'
            assert child['stage'] == 'confirmation'
            assert child['plan_ref']['plan_id'] != 'orig-plan'
            assert 'project_rules' not in child
            assert child['project_template']['status'] == 'draft'
            assert child['detailed_design'] == design
            assert len(confirmed_calls) == 1
            with closing(store.connect()) as db:
                assert confirmed_snapshot(db, child['plan_ref']['plan_id'], 1) is not None
            # Original V1.0 record remains untouched.
            orig = storage.read(store, rid)
            assert orig['plan_ref'] == dict(plan_id='orig-plan', revision=1)
            assert orig['project_rules']['status'] == 'frozen'
            from backend.studio import recovery
            recovery.record(engine,rid,'WP1','arbitration_decision','v1',
                            dict(action='request_baseline_revision',conflict_id='c1',
                                 acceptance_digest='old',reason='revise status'))
            revised = client.post(f'/runs/{rid}/rerun-execution', json={}).json()
            assert revised['baseline_revision']['conflicts'] == ['c1']
            assert revised['project_rules']['status']=='draft'
            assert revised['rerun_from']==rid
            assert storage.read(store,rid)['project_rules']==orig['project_rules']
    finally:
        engine.close()


def test_rewind_to_design_end_and_execution_start(tmp_path):
    from contextlib import closing

    store = PlanStore(tmp_path / 'state' / 'studio.sqlite3')
    store.initialize()
    storage.initialize(store)
    design, plan = example()
    parent = storage.create(store, 'App', 'requirements', {})
    rid = parent['id']
    storage.change(store, rid, 'ready', mutate=lambda s: s.update(
        detailed_design=design,
        spec=dict(product='App'),
        stages=dict(
            requirements=dict(confirmed=True, draft=dict(summary='req')),
            product=dict(confirmed=True, draft=dict(summary='prod')),
            architecture=dict(confirmed=True, draft=dict(summary='arch')),
        ),
        artifacts=[
            dict(stage_id='requirements', version=1, summary='r', spec=dict(requirements=[])),
            dict(stage_id='product', summary='p'),
            dict(stage_id='architecture', summary='a'),
        ],
        status='complete',
        stage='confirmation',
        plan_ref=dict(plan_id='orig-plan', revision=1),
        project_rules=dict(status='frozen', digest='old-digest', detailed_rules=[]),
        project_template=dict(template_id='win-desktop-business', status='frozen'),
    ))
    with closing(store.connect()) as db:
        db.execute('CREATE TABLE IF NOT EXISTS artifacts (plan_id TEXT, revision INTEGER, kind TEXT, body TEXT, PRIMARY KEY(plan_id, revision, kind))')
        db.execute('INSERT INTO plans VALUES (?,1)', ('orig-plan',))
        db.execute('INSERT INTO revisions VALUES (?,1,?)', ('orig-plan', json.dumps(plan, ensure_ascii=False)))
        db.commit()

    engine = ExecutionCore(tmp_path / 'state')
    store._execution_core = engine

    class Adapter:
        def validate(self, ref):
            return dict(errors=[])

        def compile(self, ref):
            return dict(compiled=True, execution_plan_id='EP-RW-1')

        def confirm(self, ref, exec_id):
            return dict(confirmed=True)

    try:
        app = FastAPI()
        app.include_router(iteration_router(store, Adapter()))
        with TestClient(app) as client:
            # 1. Rewind to design_end (V1.1)
            r1 = client.post(f'/runs/{rid}/rewind', json=dict(target='design_end'))
            assert r1.status_code == 201, r1.text
            c1 = r1.json()
            assert c1['version'] == 1
            assert c1['project_id'] == rid
            assert c1['stage'] == 'architecture'
            assert c1['status'] == 'ready'
            assert c1['plan_ref'] is None
            assert c1['execution'] is None
            assert c1['rewind_from'] == rid
            assert c1['rewind_target'] == 'design_end'
            assert 'architecture' not in c1['stages']
            assert 'requirements' in c1['stages'] and 'product' in c1['stages']
            assert [a['stage_id'] for a in c1['artifacts']] == ['requirements', 'product']
            assert c1['detailed_design'] == design
            assert 'project_rules' not in c1
            assert c1['project_template']['status'] == 'draft'

            # 2. Rewind to execution_start (V1.2)
            r2 = client.post(f'/runs/{rid}/rewind', json=dict(target='execution_start'))
            assert r2.status_code == 201, r2.text
            c2 = r2.json()
            assert c2['version'] == 2
            assert c2['stage'] == 'confirmation'
            assert c2['status'] == 'complete'
            assert c2['plan_ref']['plan_id'] != 'orig-plan'
            assert c2['detailed_design'] == design

            # Original V1.0 remains intact.
            orig = storage.read(store, rid)
            assert orig['plan_ref'] == dict(plan_id='orig-plan', revision=1)
            assert 'architecture' in orig['stages']
            assert orig['project_rules']['status'] == 'frozen'
    finally:
        engine.close()
