"""Tests for rule-anchored in-flow preflight repair and specialized repair agent."""
from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.planner.workstreams import validate_workstreams
from backend.studio import preflight_repair, qa_checks, storage
from backend.studio.execution_api import execution_router, core_for
from backend.studio.execution_core import ExecutionCore


MAIN = 'from fastapi import FastAPI\napp=FastAPI()\n@app.get("/health")\ndef health(): return {"ok": True}\n'


def mixed_layer0_blueprint():
    layout = [
        dict(path='requirements.txt', role='scaffold'),
        dict(path='app/main.py', role='scaffold'),
        dict(path='app/db.py', role='backend'),
        dict(path='app/auth.py', role='backend'),
        dict(path='app/routers/auth.py', role='contract'),
        dict(path='app/routers/orders.py', role='contract'),
        dict(path='scripts/static_check.py', role='scaffold'),
        dict(path='tests/conftest.py', role='test'),
        dict(path='tests/test_static_check.py', role='test'),
        dict(path='tests/test_orders.py', role='test'),
    ]
    design = dict(
        target_stack=dict(
            backend='fastapi',
            test_command='python -m pytest -q',
            start_command='uvicorn app.main:app --host 127.0.0.1 --port {port}',
        ),
        repo_layout=layout,
        api_contracts=[dict(path='/health')],
        db_ddl=[dict(table='orders')],
        smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200, expect_json=dict(ok=True))])],
    )
    tasks = [
        dict(
            id='T-MSG-I1', kind='implementation', title='基座与数据层',
            target_files=['app/main.py', 'app/db.py', 'requirements.txt'], test_files=[], depends_on=[],
        ),
        dict(
            id='T-MSG-I2', kind='implementation', title='鉴权路由',
            target_files=['app/auth.py', 'app/routers/auth.py'], test_files=[], depends_on=[dict(task_id='T-MSG-I1')],
        ),
        dict(
            id='T-MSG-I10', kind='implementation', title='静态扫描与测试基座',
            target_files=['scripts/static_check.py', 'tests/conftest.py'],
            test_files=['tests/test_static_check.py'], depends_on=[dict(task_id='T-MSG-I1')],
        ),
        dict(
            id='T-MSG-I3', kind='implementation', title='订单接口',
            target_files=['app/routers/orders.py'], test_files=[], depends_on=[dict(task_id='T-MSG-I2')],
        ),
        dict(
            id='T-MSG-V1', kind='verification', title='验证静态扫描',
            target_files=[], test_files=['tests/test_static_check.py'], depends_on=[dict(task_id='T-MSG-I10')],
        ),
    ]
    plan = dict(
        tasks=tasks,
        workstreams=[
            dict(id='WP1', layer=0, title='基座契约与测试脚手架', summary='混装样例', task_ids=['T-MSG-I1', 'T-MSG-I2', 'T-MSG-I10']),
            dict(id='WP2', layer=1, title='业务模块', summary='业务接口', task_ids=['T-MSG-I3']),
            dict(id='WP7', layer=2, title='分层验证', summary='验证', task_ids=['T-MSG-V1']),
        ],
    )
    return design, plan


class FakeRepairAgentProvider:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.last_usage = dict(prompt_tokens=10, completion_tokens=20, total_tokens=30)

    def complete(self, messages):
        self.calls.append(messages)
        return json.dumps(self.payload, ensure_ascii=False)


class _DummyStore:
    def __init__(self, db_path: Path):
        self.path = db_path

    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def read(self, pid: str, rev: int | None = None):
        with closing(self.connect()) as db:
            if rev is None:
                row = db.execute("SELECT document FROM revisions WHERE plan_id=? ORDER BY revision DESC LIMIT 1", (pid,)).fetchone()
            else:
                row = db.execute("SELECT document FROM revisions WHERE plan_id=? AND revision=?", (pid, rev)).fetchone()
        if not row:
            raise KeyError((pid, rev))
        return {"plan": json.loads(row[0])}


class PreflightRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def engine(self, provider=None):
        core = ExecutionCore(self.root / '.local', provider)
        self.addCleanup(core.close)
        return core

    def test_layer0_mix_deterministic_repair_passes_validate_and_contract(self):
        core = self.engine()
        design, plan = mixed_layer0_blueprint()

        # Planner-level source check rejects layer 0 mixing with rule ID.
        file_roles = {f['path']: f['role'] for f in design['repo_layout']}
        with self.assertRaisesRegex(ValueError, r'\[ORCH-LAYER0-01\]'):
            validate_workstreams(plan['workstreams'], plan['tasks'], file_roles=file_roles)

        events = []
        repaired, repairs = preflight_repair.diagnose_and_repair(
            design, plan, validator=core.validate, on_event=events.append,
        )
        self.assertTrue(repairs)
        self.assertEqual(repairs[0]['rule_id'], 'ORCH-LAYER0-01')
        self.assertEqual(repairs[0]['repair_mode'], 'deterministic')
        self.assertTrue(events)

        # No remaining blockers after deterministic repair.
        remaining = preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate)
        self.assertEqual(remaining, [])
        deps = core.validate(design, repaired)
        self.assertIn('WP1', deps['WP1_IMPL'])
        self.assertIn('WP1_IMPL', deps['WP2'])
        self.assertIn('WP1_IMPL', deps['WP7'])

        # Execute _contract() and confirm it succeeds with base scaffolds frozen & downstream contract writable.
        class StubProvider:
            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                task = payload['task']
                return json.dumps(dict(
                    files=[dict(path=p, content=MAIN if p == 'app/main.py' else '# stub\n') for p in task['allowed_files']],
                    summary='stub',
                ))

        core.provider = StubProvider()
        options = dict(baseline=dict(files={}), acceptance_digest='init', project_policy=dict(rules=[]))
        state = dict(run_id='RUN-LAYER0-FIXED', design=design, plan=repaired, options=options)
        with patch('backend.studio.execution_core.qa_checks.prepare_tests', return_value=[
            dict(path='tests/conftest.py', content=''),
            dict(path='tests/test_static_check.py', content='def test_ok(): assert True\n'),
            dict(path='tests/test_orders.py', content='def test_orders(): assert True\n'),
        ]):
            out = core._contract(state)
        self.assertEqual(out['lanes']['WP1']['status'], 'merged')
        frozen = out['options']['baseline']['files']
        self.assertIn('app/main.py', frozen)
        self.assertIn('scripts/static_check.py', frozen)
        self.assertNotIn('app/routers/auth.py', frozen)
        self.assertNotIn('app/routers/orders.py', frozen)

    def test_llm_repair_agent_fallback_resolves_unplanned_file_blocker(self):
        core = self.engine()
        design, plan = mixed_layer0_blueprint()
        # First make a plan with no layer=0 mix but referencing an unplanned file (deterministic won't touch it).
        bad_plan = dict(
            tasks=[
                dict(id='T0', kind='implementation', target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='T1', kind='implementation', target_files=['app/missing_file.py'], test_files=[], depends_on=[dict(task_id='T0')]),
            ],
            workstreams=[
                dict(id='WP0', layer=0, title='基座', summary='基座', task_ids=['T0']),
                dict(id='WP1', layer=1, title='业务', summary='业务', task_ids=['T1']),
            ],
        )
        fixed_tasks = copy.deepcopy(bad_plan['tasks'])
        fixed_tasks[1]['target_files'] = ['app/db.py']
        agent = FakeRepairAgentProvider(dict(tasks=fixed_tasks, workstreams=bad_plan['workstreams'], summary='映射到已规划文件'))
        repaired, repairs = preflight_repair.diagnose_and_repair(
            design, bad_plan, validator=core.validate, provider=agent,
        )
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(repairs[-1]['repair_mode'], 'repair_agent')
        self.assertEqual(preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate), [])

    def test_prepare_tests_filters_extra_and_uses_three_in_node_retries(self):
        design = dict(
            target_stack=dict(backend='fastapi'),
            repo_layout=[dict(path='tests/test_app.py', role='test')],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        plan = dict(tasks=[dict(id='T1', target_files=[], test_files=['tests/test_app.py'])])

        class RetryQAProvider:
            def __init__(self):
                self.calls = 0

            def complete(self, messages):
                self.calls += 1
                if self.calls == 1:
                    return json.dumps(dict(files=[dict(path='tests/wrong.py', content='x')], summary='wrong'))
                if self.calls == 2:
                    return json.dumps(dict(
                        files=[
                            dict(path='tests/extra.py', content='ignored'),
                            dict(path='tests/test_app.py', content='def test_ok(): assert True\n'),
                        ],
                        summary='ok with extra',
                    ))
                raise AssertionError('should succeed on attempt 2')

        provider = RetryQAProvider()
        out = qa_checks.prepare_tests(provider, design, plan, dict(rules=[]), lambda _: None)
        self.assertEqual(provider.calls, 2)
        self.assertEqual([f['path'] for f in out], ['tests/test_app.py'])

        # Spec validation retries should use all 3 attempts before failing.
        design_v2 = dict(
            target_stack=dict(backend='fastapi'),
            repo_layout=[dict(path='tests/scenario.json', role='test')],
            engineering_v2=dict(
                components=[dict(id='api', root='api', runtime='python', health_path='/health')],
                scenarios=[dict(id='SC-1', spec='tests/scenario.json', driver='http', targets=['api'], contracts=[])],
                checks=[],
            ),
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        plan_v2 = dict(tasks=[dict(id='T1', component_id='api', target_files=[], test_files=['tests/scenario.json'])])

        class SpecRetryProvider:
            def __init__(self):
                self.calls = 0

            def complete(self, messages):
                self.calls += 1
                if self.calls < 3:
                    return json.dumps(dict(files=[dict(path='tests/scenario.json', content='{"SC-1": []}')], summary='bad spec'))
                valid = json.dumps({'SC-1': [dict(target='api', method='GET', path='/health', status=200, **{'assert': {'ok': True}})]})
                return json.dumps(dict(files=[dict(path='tests/scenario.json', content=valid)], summary='ok spec'))

        spec_provider = SpecRetryProvider()
        out_v2 = qa_checks.prepare_tests(spec_provider, design_v2, plan_v2, dict(rules=[]), lambda _: None)
        self.assertEqual(spec_provider.calls, 3)
        self.assertEqual([f['path'] for f in out_v2], ['tests/scenario.json'])

    def test_execute_api_auto_repairs_plan_promotes_revision_and_resets_empty_checkpoint(self):
        db_path = self.root / '.local' / 'plans.sqlite3'
        db_path.parent.mkdir(parents=True, exist_ok=True)
        store = _DummyStore(db_path)
        design, bad_plan = mixed_layer0_blueprint()
        pid = 'PLAN-TEST-REPAIR'
        rid = 'RUN-TEST-REPAIR'
        run_state = dict(
            id=rid,
            stage='execution',
            sequence=1,
            updated_at='2026-12-23T00:00:00Z',
            plan_ref=dict(plan_id=pid, revision=1),
            detailed_design=design,
            artifacts=[],
            project_rules=dict(status='frozen', digest='old-digest', rules=[]),
            flow_config={},
            orchestration_config={},
        )
        with closing(store.connect()) as db:
            db.execute('CREATE TABLE plans (id TEXT PRIMARY KEY, revision INTEGER)')
            db.execute('CREATE TABLE revisions (plan_id TEXT, revision INTEGER, document TEXT, PRIMARY KEY(plan_id, revision))')
            db.execute('CREATE TABLE artifacts (plan_id TEXT, revision INTEGER, kind TEXT, body TEXT, PRIMARY KEY(plan_id, revision, kind))')
            db.execute('CREATE TABLE studio_runs (id TEXT PRIMARY KEY, updated_at TEXT, body TEXT)')
            db.execute('CREATE TABLE studio_events (run_id TEXT, sequence INTEGER, body TEXT, snapshot TEXT)')
            db.execute('INSERT INTO plans VALUES (?,?)', (pid, 1))
            db.execute('INSERT INTO revisions VALUES (?,?,?)', (pid, 1, json.dumps(bad_plan, ensure_ascii=False)))
            db.execute('INSERT INTO artifacts VALUES (?,?,?,?)', (pid, 1, 'execution', json.dumps(dict(execution_plan_id='EP-1', compiled=True))))
            db.execute('INSERT INTO artifacts VALUES (?,?,?,?)', (pid, 1, 'confirmation', json.dumps(dict(execution_plan_id='EP-1'))))
            db.execute('INSERT INTO studio_runs VALUES (?,?,?)', (rid, run_state['updated_at'], json.dumps(run_state, ensure_ascii=False)))
            db.commit()

        core = core_for(store)
        self.addCleanup(core.close)

        # Seed an empty pre-contract failed checkpoint (no blackboard, no lanes).
        thread_cfg = core.config(rid)
        core.graph.update_state(thread_cfg, dict(run_id=rid, design=design, plan=bad_plan, options={}, lanes={}, status='running'))

        executed = {}
        def fake_execute(run_id, d, p, opts):
            # Test that checkpoint reset works when execute() runs on empty pre-contract checkpoint.
            snap_before = core.graph.get_state(core.config(run_id))
            if snap_before.values and opts.get('plan_repaired'):
                core.checkpointer.delete_thread(core.config(run_id)['configurable']['thread_id'])
            executed.update(run_id=run_id, plan=p, options=opts, cleared=not bool(core.graph.get_state(core.config(run_id)).values))
            return dict(status='complete')

        app = FastAPI()
        app.include_router(execution_router(store))
        client = TestClient(app)

        with patch('backend.studio.execution_api.chat_enabled', return_value=False), \
             patch('backend.studio.execution_api.storage.change', wraps=storage.change), \
             patch.object(core, 'execute', side_effect=fake_execute):
            resp = client.post(f'/studio/runs/{rid}/orchestration-execute', json={})
            self.assertEqual(resp.status_code, 202, resp.text)
            store._execution_threads[rid].join(timeout=5)

        self.assertTrue(executed.get('cleared'))
        self.assertTrue(executed['options'].get('plan_repaired'))
        updated_state = storage.read(store, rid)
        self.assertEqual(updated_state['plan_ref'], dict(plan_id=pid, revision=2))
        with closing(store.connect()) as db:
            rev_row = db.execute('SELECT revision FROM plans WHERE id=?', (pid,)).fetchone()
            self.assertEqual(rev_row[0], 2)
            art_row = db.execute("SELECT body FROM artifacts WHERE plan_id=? AND revision=2 AND kind='preflight_repair'", (pid,)).fetchone()
            self.assertIsNotNone(art_row)
            self.assertEqual(json.loads(art_row[0])['repairs'][0]['rule_id'], 'ORCH-LAYER0-01')

    def test_execution_core_resets_only_empty_precontract_checkpoint_on_repaired_plan(self):
        core = self.engine()
        design, bad_plan = mixed_layer0_blueprint()
        repaired, _ = preflight_repair.repair_layer0_mix(design, bad_plan)
        rid = 'RUN-RESET-CHK'
        core.graph.update_state(core.config(rid), dict(run_id=rid, design=design, plan=bad_plan, options={}, lanes={}, status='running'))

        # Without plan_repaired flag, strict protection still rejects changed plan.
        with self.assertRaisesRegex(ValueError, '蓝图已变化'):
            core.execute(rid, design, repaired, dict(baseline=dict(files={}), acceptance_digest='x', project_policy=dict(rules=[])))

        # With plan_repaired=True and empty blackboard/lanes, reset proceeds and hits _contract cleanly.
        class StubProvider:
            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                task = payload['task']
                return json.dumps(dict(
                    files=[dict(path=p, content=MAIN if p == 'app/main.py' else '# stub\n') for p in task['allowed_files']],
                    summary='stub',
                ))

        core.provider = StubProvider()
        # Verify reset deletes the stale checkpoint and proceeds past the checkpoint guard.
        with patch('backend.studio.execution_core.contract_synthesizer.synthesize', side_effect=RuntimeError('reached_contract')):
            with self.assertRaisesRegex(RuntimeError, 'reached_contract'):
                core.execute(
                    rid, design, repaired,
                    dict(plan_repaired=True),
                )

    def test_workstream_cycle_minimal_move_repair_and_compile_flow(self):
        from backend.studio.flow import compile_flow

        core = self.engine()
        layout = [
            dict(path='app/main.py', role='scaffold'),
            dict(path='app/db.py', role='backend'),
            dict(path='app/routers/stores.py', role='backend'),
            dict(path='app/cart_service.py', role='backend'),
            dict(path='app/routers/merchant.py', role='backend'),
        ]
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=layout,
            api_contracts=[dict(path='/health')],
            db_ddl=[dict(table='items')],
            smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200)])],
        )
        plan = dict(
            tasks=[
                dict(id='T-PLAT-01', kind='implementation', title='基座', target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='T-DB-01', kind='implementation', title='DB', target_files=['app/db.py'], test_files=[], depends_on=[dict(task_id='T-PLAT-01')]),
                dict(id='T-STORE-01', kind='implementation', title='门店', target_files=['app/routers/stores.py'], test_files=[], depends_on=[dict(task_id='T-DB-01')]),
                dict(id='T-CART-01', kind='implementation', title='购物车', target_files=['app/cart_service.py'], test_files=[], depends_on=[dict(task_id='T-DB-01')]),
                dict(id='T-MERCH-01', kind='implementation', title='商家', target_files=['app/routers/merchant.py'], test_files=[], depends_on=[dict(task_id='T-STORE-01')]),
            ],
            workstreams=[
                dict(id='WP1', layer=0, title='基座', summary='基座', task_ids=['T-PLAT-01']),
                dict(id='WP2', layer=1, title='数据与商家', summary='误将 T-MERCH-01 放进 WP2', task_ids=['T-DB-01', 'T-MERCH-01']),
                dict(id='WP3', layer=2, title='门店与购物车', summary='门店与购物车', task_ids=['T-STORE-01', 'T-CART-01']),
            ],
        )

        blockers = preflight_repair.find_preflight_blockers(design, plan, validator=core.validate)
        cycle_blockers = [b for b in blockers if b['code'] == 'workstream_cycle']
        self.assertEqual(len(cycle_blockers), 1)
        self.assertEqual(cycle_blockers[0]['rule_id'], 'ORCH-CYCLE-01')
        self.assertIn('WP2', cycle_blockers[0]['message'])
        self.assertIn('WP3', cycle_blockers[0]['message'])
        self.assertIn('T-MERCH-01', cycle_blockers[0]['message'])

        repaired, repairs = preflight_repair.diagnose_and_repair(design, plan, validator=core.validate)
        self.assertTrue(repairs)
        self.assertEqual(repairs[0]['rule_id'], 'ORCH-CYCLE-01')
        self.assertEqual(repairs[0]['repair_mode'], 'deterministic')
        self.assertEqual(len(repaired['workstreams']), 3)
        self.assertEqual(preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate), [])
        wp3 = next(w for w in repaired['workstreams'] if w['id'] == 'WP3')
        self.assertIn('T-MERCH-01', wp3['task_ids'])
        self.assertLess(wp3['task_ids'].index('T-STORE-01'), wp3['task_ids'].index('T-MERCH-01'))
        compiled = compile_flow(repaired, design, {}, {})
        self.assertEqual(compiled['order'], ['WP1', 'WP2', 'WP3'])

    def test_intra_workstream_out_of_order_is_repaired_deterministically(self):
        from backend.studio.flow import compile_flow

        core = self.engine()
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=[
                dict(path='app/main.py', role='scaffold'),
                dict(path='app/a.py', role='backend'),
                dict(path='app/b.py', role='backend'),
            ],
            api_contracts=[dict(path='/health')],
            db_ddl=[dict(table='items')],
            smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200)])],
        )
        plan = dict(
            tasks=[
                dict(id='T0', kind='implementation', target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='TA', kind='implementation', target_files=['app/a.py'], test_files=[], depends_on=[dict(task_id='T0')]),
                dict(id='TB', kind='implementation', target_files=['app/b.py'], test_files=[], depends_on=[dict(task_id='TA')]),
            ],
            workstreams=[
                dict(id='WP0', layer=0, title='基座', summary='基座', task_ids=['T0']),
                dict(id='WP1', layer=1, title='业务', summary='倒序', task_ids=['TB', 'TA']),
            ],
        )

        blockers = preflight_repair.find_preflight_blockers(design, plan, validator=core.validate)
        self.assertTrue(any(b['code'] == 'intra_workstream_order' for b in blockers))
        repaired, repairs = preflight_repair.diagnose_and_repair(design, plan, validator=core.validate)
        self.assertTrue(any(r['rule_id'] == 'ORCH-CYCLE-01' for r in repairs))
        wp1 = next(w for w in repaired['workstreams'] if w['id'] == 'WP1')
        self.assertEqual(wp1['task_ids'], ['TA', 'TB'])
        self.assertEqual(preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate), [])
        compile_flow(repaired, design, {}, {})

    def test_workstream_cycle_strategy_b_merges_non_zero_lanes(self):
        from backend.studio.flow import compile_flow

        core = self.engine()
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=[
                dict(path='app/main.py', role='scaffold'),
                dict(path='app/a1.py', role='backend'),
                dict(path='app/a2.py', role='backend'),
                dict(path='app/b1.py', role='backend'),
                dict(path='app/b2.py', role='backend'),
            ],
            api_contracts=[dict(path='/health')],
            db_ddl=[dict(table='items')],
            smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200)])],
        )
        # Single-task moves cannot break the cycle cleanly because all tasks participate in opposing cross edges.
        plan = dict(
            tasks=[
                dict(id='T0', kind='implementation', target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='A1', kind='implementation', target_files=['app/a1.py'], test_files=[], depends_on=[dict(task_id='T0')]),
                dict(id='B1', kind='implementation', target_files=['app/b1.py'], test_files=[], depends_on=[dict(task_id='A1')]),
                dict(id='A2', kind='implementation', target_files=['app/a2.py'], test_files=[], depends_on=[dict(task_id='B1')]),
                dict(id='B2', kind='implementation', target_files=['app/b2.py'], test_files=[], depends_on=[dict(task_id='A2')]),
            ],
            workstreams=[
                dict(id='WP0', layer=0, title='基座', summary='基座', task_ids=['T0']),
                dict(id='WPA', layer=1, title='A包', summary='A', task_ids=['A1', 'A2']),
                dict(id='WPB', layer=1, title='B包', summary='B', task_ids=['B1', 'B2']),
            ],
        )
        repaired, repairs = preflight_repair.diagnose_and_repair(design, plan, validator=core.validate)
        self.assertTrue(repairs)
        self.assertEqual(repairs[0]['rule_id'], 'ORCH-CYCLE-01')
        self.assertEqual(preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate), [])
        wp0 = next(w for w in repaired['workstreams'] if w['id'] == 'WP0')
        self.assertEqual(wp0['task_ids'], ['T0'])
        compile_flow(repaired, design, {}, {})

    def test_planner_rejects_non_windows_cycle_and_auto_converges_after_retries(self):
        from backend.app.planner import service

        layout = [
            dict(path='app/main.py', role='scaffold'),
            dict(path='app/a.py', role='backend'),
            dict(path='app/b.py', role='backend'),
            dict(path='app/c.py', role='backend'),
            dict(path='tests/test_app.py', role='test'),
        ]
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=layout,
        )
        cyclic_tasks = [
            dict(id='T0', title='基座', description='基座', role='backend', kind='implementation',
                 inputs=[], outputs=[], target_files=['app/main.py'], test_files=[], depends_on=[],
                 requirement_ids=['R1'], module_ids=['M1'], design_refs=['D1'], acceptance=['基座可正常启动']),
            dict(id='T1', title='A模块', description='A', role='backend', kind='implementation',
                 inputs=[], outputs=[], target_files=['app/a.py'], test_files=[], depends_on=[dict(task_id='T0', reason='base')],
                 requirement_ids=['R1'], module_ids=['M1'], design_refs=['D1'], acceptance=['A模块接口可用']),
            dict(id='T2', title='B模块', description='B', role='backend', kind='implementation',
                 inputs=[], outputs=[], target_files=['app/b.py'], test_files=[], depends_on=[dict(task_id='T1', reason='a')],
                 requirement_ids=['R1'], module_ids=['M1'], design_refs=['D1'], acceptance=['B模块接口可用']),
            dict(id='T3', title='C模块', description='C', role='qa', kind='verification',
                 inputs=[], outputs=[], target_files=['app/c.py'], test_files=['tests/test_app.py'], depends_on=[dict(task_id='T2', reason='b')],
                 requirement_ids=['R1'], module_ids=['M1'], design_refs=['D1'], acceptance=['验证测试全部通过']),
        ]
        cyclic_ws = [
            dict(id='WP0', layer=0, title='基座', summary='基座', task_ids=['T0']),
            dict(id='WP1', layer=1, title='A和C', summary='成环', task_ids=['T1', 'T3']),
            dict(id='WP2', layer=2, title='B', summary='成环', task_ids=['T2']),
        ]
        with self.assertRaisesRegex(ValueError, r'\[ORCH-CYCLE-01\].*工作包依赖成环'):
            validate_workstreams(cyclic_ws, cyclic_tasks, exclusive_files=False, file_roles={f['path']: f['role'] for f in layout})

        class AlwaysCyclicProvider:
            name = 'fake_llm'
            model = 'fake'

            def __init__(self):
                self.calls = 0

            def complete(self, messages):
                self.calls += 1
                return json.dumps(dict(
                    tasks=cyclic_tasks,
                    workstreams=cyclic_ws,
                    assumptions=[],
                    clarifications=[],
                ), ensure_ascii=False)

        spec = dict(
            spec_id='SPEC-CYCLE',
            version=1,
            product='成环自愈测试项目',
            requirements=[dict(id='R1', goal='提供核心业务接口', acceptance=['接口返回 200'])],
            modules=[dict(id='M1', responsibility='核心业务模块', requirement_ids=['R1'])],
            design_items=[dict(id='D1', title='设计1')],
            detailed_design=design,
        )
        template = dict(
            template_id='tpl', version=1, name='t', description='d',
            stages=['implement', 'verify'], allowed_roles=['backend', 'qa'], require_verification=True,
        )
        provider = AlwaysCyclicProvider()
        res = service.generate(spec, template, {}, provider, require_workstreams=True)
        self.assertEqual(provider.calls, 3)
        self.assertEqual(res.status, 'ok', [i.message for i in res.issues])
        self.assertEqual(preflight_repair.find_preflight_blockers(design, res.plan), [])

    def test_get_workflow_auto_repairs_cyclic_plan_once_and_is_idempotent(self):
        db_path = self.root / '.local' / 'plans.sqlite3'
        db_path.parent.mkdir(parents=True, exist_ok=True)
        store = _DummyStore(db_path)
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=[
                dict(path='app/main.py', role='scaffold'),
                dict(path='app/db.py', role='backend'),
                dict(path='app/routers/stores.py', role='backend'),
                dict(path='app/routers/merchant.py', role='backend'),
            ],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        cyclic_plan = dict(
            tasks=[
                dict(id='T0', kind='implementation', target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='T-DB', kind='implementation', target_files=['app/db.py'], test_files=[], depends_on=[dict(task_id='T0')]),
                dict(id='T-STORE', kind='implementation', target_files=['app/routers/stores.py'], test_files=[], depends_on=[dict(task_id='T-DB')]),
                dict(id='T-MERCH', kind='implementation', target_files=['app/routers/merchant.py'], test_files=[], depends_on=[dict(task_id='T-STORE')]),
            ],
            workstreams=[
                dict(id='WP0', layer=0, title='基座', summary='基座', task_ids=['T0']),
                dict(id='WP2', layer=1, title='数据与商家', summary='成环', task_ids=['T-DB', 'T-MERCH']),
                dict(id='WP3', layer=2, title='门店', summary='成环', task_ids=['T-STORE']),
            ],
        )
        pid = 'PLAN-CYCLE-WF'
        rid = 'RUN-CYCLE-WF'
        run_state = dict(
            id=rid,
            stage='execution',
            sequence=1,
            updated_at='2026-12-23T00:00:00Z',
            plan_ref=dict(plan_id=pid, revision=1),
            detailed_design=design,
            artifacts=[],
            project_rules=dict(status='draft', rules=[]),
            flow_config={},
            orchestration_config={},
        )
        with closing(store.connect()) as db:
            db.execute('CREATE TABLE plans (id TEXT PRIMARY KEY, revision INTEGER)')
            db.execute('CREATE TABLE revisions (plan_id TEXT, revision INTEGER, document TEXT, PRIMARY KEY(plan_id, revision))')
            db.execute('CREATE TABLE artifacts (plan_id TEXT, revision INTEGER, kind TEXT, body TEXT, PRIMARY KEY(plan_id, revision, kind))')
            db.execute('CREATE TABLE studio_runs (id TEXT PRIMARY KEY, updated_at TEXT, body TEXT)')
            db.execute('CREATE TABLE studio_events (run_id TEXT, sequence INTEGER, body TEXT, snapshot TEXT)')
            db.execute('INSERT INTO plans VALUES (?,?)', (pid, 1))
            db.execute('INSERT INTO revisions VALUES (?,?,?)', (pid, 1, json.dumps(cyclic_plan, ensure_ascii=False)))
            db.execute('INSERT INTO artifacts VALUES (?,?,?,?)', (pid, 1, 'execution', json.dumps(dict(execution_plan_id='EP-1', compiled=True))))
            db.execute('INSERT INTO artifacts VALUES (?,?,?,?)', (pid, 1, 'confirmation', json.dumps(dict(execution_plan_id='EP-1'))))
            db.execute('INSERT INTO studio_runs VALUES (?,?,?)', (rid, run_state['updated_at'], json.dumps(run_state, ensure_ascii=False)))
            db.commit()

        core = core_for(store)
        self.addCleanup(core.close)

        app = FastAPI()
        app.include_router(execution_router(store))
        client = TestClient(app)

        resp1 = client.get(f'/studio/runs/{rid}/workflow')
        self.assertEqual(resp1.status_code, 200, resp1.text)
        body1 = resp1.json()
        self.assertEqual(body1['order'], ['WP0', 'WP2', 'WP3'])
        self.assertEqual(storage.read(store, rid)['plan_ref']['revision'], 2)

        resp2 = client.get(f'/studio/runs/{rid}/workflow')
        self.assertEqual(resp2.status_code, 200, resp2.text)
        self.assertEqual(storage.read(store, rid)['plan_ref']['revision'], 2)
        self.assertEqual(resp2.json()['sequence'], body1['sequence'])

    def test_layer0_scaffold_duplicate_write_is_cleaned_deterministically(self):
        core = self.engine()
        layout = [
            dict(path='app/main.py', role='scaffold'),
            dict(path='app/routers/auth.py', role='backend'),
        ]
        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=layout,
            api_contracts=[dict(path='/health')],
            db_ddl=[dict(table='users')],
            smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200)])],
        )
        plan = dict(
            tasks=[
                dict(id='T-PLAT-01', kind='implementation', title='基座', description='基座',
                     target_files=['app/main.py'], test_files=[], depends_on=[]),
                dict(id='T-AUTH-02', kind='implementation', title='鉴权路由', description='实现鉴权路由',
                     target_files=['app/routers/auth.py', 'app/main.py'], test_files=[], depends_on=[]),
            ],
            workstreams=[
                dict(id='WP1', layer=0, title='基座', summary='基座', task_ids=['T-PLAT-01']),
                dict(id='WP2', layer=1, title='鉴权', summary='鉴权', task_ids=['T-AUTH-02']),
            ],
        )
        with self.assertRaisesRegex(ValueError, r'\[ORCH-SCOPE-01\].*app/main\.py'):
            validate_workstreams(plan['workstreams'], plan['tasks'], exclusive_files=False, file_roles={f['path']: f['role'] for f in layout})

        repaired, repairs = preflight_repair.diagnose_and_repair(design, plan, validator=core.validate)
        self.assertTrue(repairs)
        self.assertEqual(repairs[0]['rule_id'], 'ORCH-SCOPE-01')
        self.assertEqual(repairs[0]['repair_mode'], 'deterministic')
        self.assertEqual(preflight_repair.find_preflight_blockers(design, repaired, validator=core.validate), [])
        auth_task = next(t for t in repaired['tasks'] if t['id'] == 'T-AUTH-02')
        self.assertEqual(auth_task['target_files'], ['app/routers/auth.py'])
        self.assertIn('T-PLAT-01', [d['task_id'] for d in auth_task['depends_on']])
        core.validate(design, repaired)
