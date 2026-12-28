"""Real Git/pytest/HTTP tests. Only LLM generation is replaced with a deterministic fixture."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
import time
from threading import Barrier
from contextlib import closing
from unittest.mock import patch
from fastapi.testclient import TestClient

from backend.studio.execution_core import ExecutionCore, merge_order
from backend.studio.release import candidate_archive
from backend.studio.sandbox import Sandbox, resolve_file, command_args, PreviewManager
from backend.studio.codegen.context_retriever import retrieve


MAIN = 'from fastapi import FastAPI\napp=FastAPI()\n@app.get("/health")\ndef health(): return {"ok": True}\n'


def blueprint():
    paths = [('requirements.txt','scaffold'),('app/__init__.py','scaffold'),('app/main.py','contract'),
             ('app/value.py','backend'),('tests/test_value.py','test')]
    design = dict(target_stack=dict(test_command='python -m pytest -q', start_command='uvicorn app.main:app --host 127.0.0.1 --port {port}'),
                  repo_layout=[dict(path=p, role=r) for p,r in paths], api_contracts=[dict(path='/health')], db_ddl=[dict(table='items')],
                  smoke_scenarios=[dict(name='health', steps=[dict(method='GET', path='/health', expect_status=200, expect_json=dict(ok=True))])])
    tasks = [dict(id='T0', target_files=[p for p,r in paths if r in ('scaffold','contract')],test_files=[],depends_on=[]),
             dict(id='T1', target_files=['app/value.py'],test_files=[],depends_on=[dict(task_id='T0')]),
             dict(id='T2', kind='verification', target_files=[],test_files=['tests/test_value.py'],depends_on=[dict(task_id='T1')])]
    plan = dict(tasks=tasks,workstreams=[dict(id='WP0',layer=0,task_ids=['T0']),dict(id='WP1',layer=1,task_ids=['T1']),dict(id='WP2',layer=2,task_ids=['T2'])])
    return design, plan


class FakeModel:
    def __init__(self, fail_first=False, fail_always=False):
        self.fail_first, self.fail_always, self.code_calls = fail_first, fail_always, 0

    def complete(self, messages):
        payload = json.loads(messages[1]['content'])
        task = payload['task']
        files = []
        if task['id'] != 'BP-CONTRACT':
            self.code_calls += 1
        wrong = self.fail_always or (self.fail_first and self.code_calls == 1)
        for path in task['allowed_files']:
            content = {'requirements.txt':'fastapi\nuvicorn\npytest\nhttpx\n', 'app/__init__.py':'', 'app/main.py':MAIN,
                       'app/value.py':f'def value(): return {0 if wrong else 42}\n',
                       'tests/test_value.py':'from app.value import value\ndef test_value(): assert value() == 42\n'}[path]
            files.append(dict(path=path,content=content))
        return json.dumps(dict(files=files,summary='fixture generation'))


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def engine(self, provider):
        core = ExecutionCore(self.root / '.local', provider)
        self.addCleanup(core.close)
        return core

    def test_full_generation_real_test_merge_archive_and_preview(self):
        core = self.engine(FakeModel())
        design, plan = blueprint()
        result = core.execute('RUN-1', design, plan)
        self.assertEqual(result['status'],'complete',result)
        self.assertTrue(result['report']['passed'])
        self.assertEqual(result['report']['test_summary']['passed'],1)
        self.assertEqual(set(result['lanes']), {'WP0','WP1','WP2'})
        self.assertTrue(all(v['status']=='merged' for v in result['lanes'].values()))
        base_tasks = result['lanes']['WP0']['tasks']
        self.assertEqual([task['id'] for task in base_tasks], ['T0'])
        self.assertEqual(base_tasks[0]['status'], 'done')
        self.assertTrue(base_tasks[0]['files_diff'], '基座任务也应带真实文件差异')
        sandbox = core.workspace('RUN-1')
        with zipfile.ZipFile(io.BytesIO(sandbox.archive())) as archive:
            self.assertIn('app/value.py',archive.namelist())
            self.assertFalse(any('.worktrees' in p or p.startswith('.git/') for p in archive.namelist()))
        manager = PreviewManager()
        self.addCleanup(manager.close)
        preview = manager.start('RUN-1', sandbox, design['target_stack']['start_command'])
        self.assertTrue(preview['health_ok'])
        self.assertEqual(manager.stop('RUN-1')['status'],'stopped')
        self.assertFalse(manager.processes)

    @unittest.skipUnless((Path("C:/Windows") / "Microsoft.NET/Framework64/v4.0.30319/csc.exe").is_file(),
                         "需要 Windows .NET Framework 编译器")
    def test_windows_build_preserves_parallel_workstreams(self):
        design, _ = blueprint()
        source = {
            "src/Contract.cs": "internal interface INote { string Title { get; } }",
            "src/Shell.cs": "internal class Shell { public static string Title() { return new Note().Title; } }",
            "src/Note.cs": 'internal class Note : INote { public string Title { get { return "Notes"; } } }',
            "src/Like.cs": "internal class Like { public static int Toggle(int n) { return 1 - n; } }",
            "src/Program.cs": """
using System;
using System.IO;
using System.Windows.Forms;
internal class Program {
    [STAThread] static int Main(string[] args) {
        if (args.Length == 1 && args[0] == "--smoke-test") {
            if (Shell.Title() != "Notes" || Like.Toggle(0) != 1) return 1;
            File.WriteAllText(Path.Combine(Environment.GetEnvironmentVariable("STUDIO_APP_DATA"), "smoke.ok"), "ok");
            return 0;
        }
        Application.Run(new Form { Text = Shell.Title() });
        return 0;
    }
}""",
        }
        design["target_stack"] = {"backend": "windows-desktop"}
        design["repo_layout"] = [
            {"path": path, "role": "contract" if path.endswith("Contract.cs") else "frontend"}
            for path in source
        ]
        tasks = [
            {"id": "T0", "target_files": ["src/Contract.cs", "src/Shell.cs"], "depends_on": []},
            {"id": "T1", "target_files": ["src/Note.cs"], "depends_on": [{"task_id": "T0"}]},
            {"id": "T2", "target_files": ["src/Like.cs"], "depends_on": [{"task_id": "T0"}]},
            {"id": "T3", "target_files": ["src/Program.cs"], "depends_on": [{"task_id": "T1"}, {"task_id": "T2"}]},
            {"id": "T4", "target_files": [], "depends_on": [{"task_id": "T3"}]},
        ]
        plan = {"tasks": tasks, "workstreams": [
            {"id": "WP" + str(index), "layer": layer, "task_ids": [task["id"]]}
            for index, (layer, task) in enumerate(zip([0, 1, 1, 2, 2], tasks))
        ]}
        parallel = Barrier(2)
        calls = []

        class WindowsModel:
            def complete(self, messages):
                if 'Code Review Agent' in messages[0]['content']:
                    return json.dumps(dict(passed=True,risk='normal',reason='fixture'))
                payload = json.loads(messages[1]["content"])
                task = payload["task"]
                calls.append(task["id"])
                if task["id"] in {"WP1", "WP2"}:
                    parallel.wait(timeout=10)
                if task["id"] == "WP3":
                    assert {"src/Note.cs", "src/Like.cs"} <= set(payload["context"]["directory_tree"])
                return json.dumps({"summary": "fixture generation", "files": [
                    {"path": path, "content": source[path]} for path in task["allowed_files"]
                ]})

        core = self.engine(WindowsModel())
        result = core.execute("RUN-WINDOWS-DAG", design, plan, {"max_retries": 0, "recovery": True})
        artifact_dir = os.environ.get("STUDIO_WINDOWS_CI_ARTIFACTS")
        if artifact_dir:
            directory = Path(artifact_dir)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "verification.json").write_text(
                json.dumps(result.get("report") or {"status": result["status"]}, ensure_ascii=False, indent=2),
                encoding="utf8",
            )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["plan"]["workstreams"], plan["workstreams"])
        self.assertEqual(set(result["lanes"]), {"WP0", "WP1", "WP2", "WP3", "WP4"})
        self.assertTrue(all(lane["status"] == "merged" for lane in result["lanes"].values()))
        self.assertNotIn("WP4", calls)
        self.assertTrue(result["report"]["passed"])
        self.assertGreater(result["report"]["test_summary"]["passed"], 0)
        sandbox = core.workspace("RUN-WINDOWS-DAG")
        self.assertTrue(result["report"]["test_summary"]["build_passed"])
        self.assertTrue(result["report"]["test_summary"]["smoke_passed"])
        with tempfile.TemporaryDirectory() as candidate_dir:
            package = candidate_archive(candidate_dir, sandbox, result["report"])
        if artifact_dir:
            (directory / "Studio-candidate.zip").write_bytes(package)
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            self.assertEqual(archive.read("artifacts/StudioApp.exe")[:2], b"MZ")
        with self.assertRaises(ValueError):
            core.reopen_review("RUN-WINDOWS-DAG", "wrong-commit")
        core.reopen_review("RUN-WINDOWS-DAG", result["report"]["commit_sha"])
        reopened = core.execute("RUN-WINDOWS-DAG")
        self.assertEqual(reopened["status"], "awaiting_approval")
        self.assertFalse(reopened["report"])
        core.hitl("RUN-WINDOWS-DAG", "T2", "src/Like.cs", source["src/Like.cs"] + " // corrected")
        corrected = core.execute("RUN-WINDOWS-DAG")
        self.assertEqual(corrected["status"], "complete", corrected.get("last_error"))
        checks = [e for e in corrected["recovery_log"]
                  if e["lane"] == "WP4" and e["kind"] == "verified"]
        self.assertEqual(len(checks), 2)
        self.assertNotEqual(checks[0]["revision"], checks[1]["revision"])

    def test_real_failure_reflection_then_passes(self):
        core = self.engine(FakeModel(fail_first=True))
        result = core.execute('RUN-2', *blueprint())
        self.assertEqual(result['status'],'complete',result)
        events, cursor = [], 0
        while rows := core.events('RUN-2',cursor):
            events.extend(rows);cursor=rows[-1]['id']
        self.assertTrue(any(e['type']=='retry.triggered' for e in events))
        self.assertTrue(any(e['type']=='terminal.chunk' and 'AssertionError' in e['data']['text'] for e in events))
        self.assertEqual(result['lanes']['WP1']['tasks'][0]['retry']['count'],1)

    def test_pause_restart_and_human_edit_retests_real_file(self):
        directory = self.root / '.local'
        first = ExecutionCore(directory, FakeModel(fail_always=True))
        result = first.execute('RUN-3', *blueprint(), options=dict(max_retries=0))
        self.assertTrue(result['interrupted'])
        checkpoint = result['checkpoint_id']
        first.close()
        second = self.engine(FakeModel())
        restored = second.read('RUN-3')
        self.assertEqual(restored['checkpoint_id'],checkpoint)
        second.hitl('RUN-3','T1','app/value.py','def value(): return 42\n', '人工修复断言',1)
        self.assertEqual(second.workspace('RUN-3').worktree('WP1').root.joinpath('app/value.py').read_text(),'def value(): return 42\n')
        result = second.execute('RUN-3')
        self.assertEqual(result['status'],'complete',result)
        self.assertTrue(second.history('RUN-3'))

    def test_comment_rewrites_and_invalid_write_is_blocked(self):
        core = self.engine(FakeModel(fail_first=True))
        result = core.execute('RUN-4', *blueprint(), options=dict(max_retries=0))
        self.assertEqual(result['status'],'awaiting_approval')
        with self.assertRaises(ValueError):
            core.hitl('RUN-4','T1','../outside','bad')
        core.hitl('RUN-4','T1',comment='值应为 42，保留原断言')
        self.assertEqual(core.execute('RUN-4')['status'],'complete')

    def test_blueprint_must_be_complete_and_does_not_write_unknown_files(self):
        core = self.engine(FakeModel())
        design,plan=blueprint()
        plan['tasks'][1]['target_files']=['evil.py']
        with self.assertRaisesRegex(ValueError,'未规划'):
            core.execute('RUN-5',design,plan)
        self.assertFalse((self.root/'workspaces'/'RUN-5').exists())

    def test_merge_order_follows_dependency_layers(self):
        lanes={'WP10':dict(layer=2),'WP9':dict(layer=1),'WP2':dict(layer=1),'WP0':dict(layer=0)}
        self.assertEqual(merge_order(lanes),['WP0','WP2','WP9','WP10'])

    def test_layer_zero_rejects_implementation_tasks(self):
        core=self.engine(FakeModel())
        design,plan=blueprint()
        plan['workstreams']=[dict(id='WP0',layer=0,task_ids=['T0','T1']),dict(id='WP2',layer=2,task_ids=['T2'])]
        with self.assertRaisesRegex(ValueError,'第 0 层只允许基座任务'):
            core.execute('RUN-L0',design,plan)

    def test_verification_may_reference_upstream_implementation_test_file(self):
        core = self.engine(FakeModel())
        design, plan = blueprint()
        design['repo_layout'].append(dict(path='tests/test_static_check.py', role='test'))
        # Upstream implementation declares tests/test_static_check.py in test_files only.
        plan['tasks'][1]['test_files'] = ['tests/test_static_check.py']
        # Downstream verification depends on upstream and references tests/test_static_check.py.
        plan['tasks'][2]['kind'] = 'verification'
        plan['tasks'][2]['target_files'] = []
        plan['tasks'][2]['test_files'] = ['tests/test_static_check.py']
        plan['tasks'][2]['depends_on'] = [dict(task_id='T1')]
        deps = core.validate(design, plan)
        self.assertIn('WP1', deps['WP2'])

        # Transitive ancestor verification reference is also allowed.
        transitive_plan = copy.deepcopy(plan)
        transitive_plan['tasks'].append(dict(
            id='T3', kind='implementation', target_files=[], test_files=[],
            depends_on=[dict(task_id='T1')],
        ))
        transitive_plan['workstreams'].append(dict(id='WP3', layer=1, task_ids=['T3']))
        transitive_plan['tasks'][2]['depends_on'] = [dict(task_id='T3')]
        deps2 = core.validate(design, transitive_plan)
        self.assertIn('WP3', deps2['WP2'])

        # Two implementation tasks writing the same test_file across workstreams are still rejected.
        dup_plan = copy.deepcopy(plan)
        dup_plan['tasks'][2]['kind'] = 'implementation'
        with self.assertRaisesRegex(ValueError, '工作包重复写文件：tests/test_static_check.py'):
            core.validate(design, dup_plan)

    def test_contract_synthesizer_auto_retries_missing_and_filters_extra_files(self):
        from backend.studio.codegen.contract_synthesizer import synthesize

        design, _ = blueprint()
        allowed = ['requirements.txt', 'app/__init__.py', 'app/main.py']

        class PartialProvider:
            def __init__(self):
                self.calls = []

            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                self.calls.append((payload['task']['allowed_files'], payload.get('feedback')))
                idx = len(self.calls)
                if idx == 1:
                    return json.dumps(dict(
                        files=[
                            dict(path='requirements.txt', content='fastapi\n'),
                            dict(path='unlisted/extra.py', content='ignored\n'),
                        ],
                        summary='round 1 partial',
                    ))
                if idx == 2:
                    return json.dumps(dict(
                        files=[dict(path='app/__init__.py', content='')],
                        summary='round 2 partial',
                    ))
                target = payload['task']['allowed_files'][0]
                return json.dumps(dict(
                    files=[dict(path=target, content=MAIN)],
                    summary='round 3 single',
                ))

        retries = []
        provider = PartialProvider()
        result = synthesize(design, provider=provider, allowed=allowed, on_retry=retries.append)
        self.assertEqual([f['path'] for f in result['files']], allowed)
        self.assertEqual(len(provider.calls), 3)
        self.assertEqual(len(retries), 1)
        self.assertIn('app/__init__.py', retries[0])
        self.assertIn('app/main.py', retries[0])
        self.assertIn('unlisted/extra.py', retries[0])

        class AlwaysMissingProvider:
            def complete(self, messages):
                return json.dumps(dict(
                    files=[dict(path='requirements.txt', content='fastapi\n')],
                    summary='always partial',
                ))

        with self.assertRaises(ValueError) as ctx:
            synthesize(design, provider=AlwaysMissingProvider(), allowed=allowed)
        msg = str(ctx.exception)
        self.assertIn('基座输出必须完整覆盖所有 scaffold/contract 文件', msg)
        self.assertIn('app/__init__.py', msg)
        self.assertIn('app/main.py', msg)

    def test_contract_files_written_by_downstream_workstream_remain_writable(self):
        design = dict(
            target_stack=dict(
                backend='fastapi',
                test_command='python -m pytest -q',
                start_command='uvicorn app.main:app --host 127.0.0.1 --port {port}',
            ),
            repo_layout=[
                dict(path='requirements.txt', role='scaffold'),
                dict(path='app/main.py', role='scaffold'),
                dict(path='app/routers/items.py', role='contract'),
                dict(path='tests/test_items.py', role='test'),
            ],
            api_contracts=[dict(path='/health')],
            db_ddl=[dict(table='items')],
            smoke_scenarios=[],
        )
        plan = dict(
            tasks=[
                dict(id='T0', kind='implementation', target_files=['requirements.txt', 'app/main.py'], test_files=[], depends_on=[]),
                dict(id='T1', kind='implementation', target_files=['app/routers/items.py'], test_files=[], depends_on=[dict(task_id='T0')]),
                dict(id='T2', kind='verification', target_files=[], test_files=['tests/test_items.py'], depends_on=[dict(task_id='T1')]),
            ],
            workstreams=[
                dict(id='WP0', layer=0, task_ids=['T0']),
                dict(id='WP1', layer=1, task_ids=['T1']),
                dict(id='WP2', layer=2, task_ids=['T2']),
            ],
        )

        class ContractProvider:
            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                task = payload['task']
                if task['id'] == 'BP-CONTRACT':
                    content_map = {
                        'requirements.txt': 'fastapi\npytest\n',
                        'app/main.py': MAIN,
                        'app/routers/items.py': '# router contract stub\n',
                    }
                    return json.dumps(dict(
                        files=[dict(path=p, content=content_map[p]) for p in task['allowed_files']],
                        summary='contract stub',
                    ))
                return json.dumps(dict(
                    files=[dict(path=p, content='def test_ok(): assert True\n') for p in task.get('allowed_files', ['tests/test_items.py'])],
                    summary='qa test',
                ))

        core = self.engine(ContractProvider())
        options = dict(baseline=dict(files={}), acceptance_digest='init', project_policy=dict(rules=[]))
        state = dict(run_id='RUN-CONTRACT-WRITABLE', design=design, plan=plan, options=options)
        with patch('backend.studio.execution_core.qa_checks.prepare_tests', return_value=[dict(path='tests/test_items.py', content='def test_ok(): assert True\n')]):
            out = core._contract(state)
        frozen_files = out['options']['baseline']['files']
        self.assertIn('app/main.py', frozen_files)
        self.assertIn('requirements.txt', frozen_files)
        self.assertIn('tests/test_items.py', frozen_files)
        self.assertNotIn('app/routers/items.py', frozen_files)

    def test_sandbox_run_strips_cov_addopts_without_touching_frozen_pytest_ini(self):
        from backend.studio.sandbox import _pytest_addopts_override
        box = Sandbox(self.root / 'cov-sandbox')
        box.initialize()
        ini_text = (
            '[pytest]\n'
            'addopts = -q --strict-markers --cov=app --cov-report=term-missing --cov-fail-under=80\n'
            'pythonpath = .\n'
        )
        box.write_files([
            dict(path='pytest.ini', content=ini_text),
            dict(path='app/__init__.py', content=''),
            dict(path='app/demo.py', content='def add(a, b):\n    return a + b\n'),
            dict(path='tests/test_demo.py', content='from app.demo import add\ndef test_add():\n    assert add(2, 3) == 5\n'),
        ], ['pytest.ini', 'app/__init__.py', 'app/demo.py', 'tests/test_demo.py'])
        self.assertEqual(_pytest_addopts_override(box.root), ['-o', 'addopts=-q --strict-markers'])
        res = box.run('python -m pytest -q tests/test_demo.py', timeout=30, measure_coverage=True, coverage_files=['app/demo.py'])
        self.assertEqual(res['exit_code'], 0, res)
        self.assertEqual(res['passed'], 1)
        self.assertEqual(res['coverage'], 100.0)
        self.assertEqual((box.root / 'pytest.ini').read_text(encoding='utf-8'), ini_text)

    def test_contract_synthesizer_sanitizes_cov_addopts_in_pytest_ini(self):
        from backend.studio.codegen.contract_synthesizer import synthesize

        design, _ = blueprint()

        class CovIniProvider:
            def complete(self, messages):
                return json.dumps(dict(
                    files=[
                        dict(path='pytest.ini', content='[pytest]\naddopts = -q --strict-markers --cov=app --cov-report term-missing --cov-fail-under 80\n'),
                        dict(path='pyproject.toml', content='[tool.pytest.ini_options]\naddopts = ["-q", "--cov=app", "--strict-markers"]\n'),
                    ],
                    summary='ini',
                ))

        out = synthesize(design, provider=CovIniProvider(), allowed=['pytest.ini', 'pyproject.toml'])
        by_path = {f['path']: f['content'] for f in out['files']}
        self.assertNotIn('--cov', by_path['pytest.ini'])
        self.assertIn('-q --strict-markers', by_path['pytest.ini'])
        self.assertNotIn('--cov', by_path['pyproject.toml'])
        self.assertIn('--strict-markers', by_path['pyproject.toml'])

    def test_generator_fills_missing_batch_files_within_same_attempt(self):
        class PartialBatchProvider:
            def __init__(self):
                self.calls = []

            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                allowed = payload['task']['allowed_files']
                self.calls.append(list(allowed))
                if len(self.calls) == 1:
                    return json.dumps(dict(files=[dict(path='app/routers/auth.py', content='# auth router\n')], summary='1/3'))
                if len(self.calls) == 2:
                    return json.dumps(dict(files=[dict(path='app/auth.py', content='# auth\n')], summary='2/3'))
                target = allowed[0]
                return json.dumps(dict(files=[dict(path=target, content='# audit\n')], summary='3/3'))

        provider = PartialBatchProvider()
        core = self.engine(provider)
        box = core.workspace('RUN-FILL-MISSING')
        box.initialize()
        box.commit('base')
        paths = ['app/audit.py', 'app/auth.py', 'app/routers/auth.py']
        design = dict(
            # FastAPI generates one file per request. Exercise the milestone batch path.
            target_stack=dict(backend='python', test_command='python -m pytest -q'),
            repo_layout=[dict(path=p, role='backend') for p in paths],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        state = dict(
            run_id='RUN-FILL-MISSING',
            design=design,
            options=dict(recovery=True, milestones=[dict(id="M1")], baseline=dict(files={})),
            constraints=[],
            context={},
            feedback=None,
            retry_count=0,
            lane=dict(
                id='WP1_IMPL',
                tasks=[dict(id='T-MSG-I2', title='鉴权', target_files=paths, test_files=[])],
                task_ids=['T-MSG-I2'],
                allowed_files=paths,
                gate_tests=[],
            ),
        )
        out = core._generate_files(state)
        self.assertEqual(out['error'], '')
        self.assertEqual(len(provider.calls), 3)
        wt = box.worktree('WP1_IMPL').root
        for p in paths:
            self.assertTrue((wt / p).is_file(), f'missing {p}')

    def test_ordered_integration_may_update_base_entry_while_parallel_duplicate_blocked(self):
        core = self.engine(FakeModel())
        design, plan = blueprint()
        # Parallel duplicate writes to app/main.py must still be rejected.
        parallel_plan = copy.deepcopy(plan)
        parallel_plan['tasks'].append(dict(
            id='T3', kind='implementation', target_files=['app/main.py'], test_files=[], depends_on=[],
        ))
        parallel_plan['workstreams'].append(dict(id='WP3', layer=1, task_ids=['T3']))
        with self.assertRaisesRegex(ValueError, '工作包重复写文件：app/main.py'):
            core.validate(design, parallel_plan)

        # Ordered L0 -> L1 -> L2 integration relay on app/main.py is allowed and keeps allowed_files.
        ordered_plan = copy.deepcopy(plan)
        ordered_plan['tasks'].append(dict(
            id='T3', kind='integration', target_files=['app/main.py'], test_files=[],
            depends_on=[dict(task_id='T1')],
        ))
        ordered_plan['workstreams'][2]['task_ids'].append('T3')
        deps = core.validate(design, ordered_plan)
        self.assertIn('WP1', deps['WP2'])
        self.assertIn('WP0', deps['WP1'])

        captured = {}
        orig_invoke = core.worker.invoke
        def spy_invoke(worker_input, cfg):
            if worker_input and worker_input['lane']['id'] == 'WP2':
                captured['allowed_files'] = list(worker_input['lane']['allowed_files'])
            return dict(
                run_id=worker_input['run_id'],
                lane=worker_input['lane'],
                status='passed',
                files_diff=[],
                test_summary=dict(exit_code=0, passed=1, failed=0, coverage=None, stdout='ok', stderr=''),
                constraints=[],
                retry_count=0,
                max_retries=0,
            )
        core.worker.invoke = spy_invoke
        try:
            root = core.workspace('RUN-INT-RELAY')
            root.initialize()
            root.write_files([dict(path='app/main.py', content=MAIN)], ['app/main.py'])
            root.commit('base')
            core._lane(dict(
                run_id='RUN-INT-RELAY',
                design=design,
                plan=ordered_plan,
                options=dict(qa_budget=1, max_retries=0, timeout=30),
                lane=ordered_plan['workstreams'][2],
                constraints=[],
            ))
        finally:
            core.worker.invoke = orig_invoke
        self.assertIn('app/main.py', captured.get('allowed_files', []))

    def test_reflection_freezes_gate_tests(self):
        class CheatModel(FakeModel):
            def __init__(self):
                super().__init__(fail_first=True)
            def complete(self,messages):
                payload=json.loads(messages[1]['content'])
                if payload.get('feedback'):
                    return json.dumps(dict(files=[dict(path='tests/test_value.py',content='def test_value(): assert True\n')],summary='weaken the gate test'))
                return super().complete(messages)
        core=self.engine(CheatModel())
        result=core.execute('RUN-FREEZE',*blueprint(),options=dict(max_retries=1))
        self.assertEqual(result['status'],'awaiting_approval')
        test_file=core.workspace('RUN-FREEZE').worktree('WP1').root.joinpath('tests/test_value.py')
        self.assertIn('assert value() == 42',test_file.read_text(encoding='utf8'))

    def test_supplied_blueprints_pass_scope_and_dependency_preflight(self):
        core = self.engine(FakeModel())
        fixtures = Path(__file__).resolve().parents[1]/'docs/contracts/fixtures'
        for path in fixtures.glob('*blueprint.fixture.json'):
            with self.subTest(fixture=path.name):
                value=json.loads(path.read_text(encoding='utf8'))
                self.assertTrue(core.validate(value['detailed_design'],value['plan']))

    def test_integration_failure_can_be_corrected_after_merge(self):
        core = self.engine(FakeModel())
        design, plan = blueprint()
        original = core._integrate
        calls=0
        def fail_once(s):
            nonlocal calls
            calls+=1
            if calls==1:
                return dict(status='failed',report=dict(passed=False,error='injected integration failure'))
            return original(s)
        # Graph resolves bound methods at construction, rebuild for injected integration gate.
        core._integrate=fail_once
        core.graph=core._graph()
        result=core.execute('RUN-6',design,plan)
        self.assertEqual(result['status'],'awaiting_approval')
        core.hitl('RUN-6','T1','app/value.py','def value(): return 42\n','保持接口，重新验证')
        self.assertEqual(core.execute('RUN-6')['status'],'complete')

    def test_interrupted_gate_resumes_without_repeating_completed_generation(self):
        first = ExecutionCore(self.root/'.local',FakeModel())
        def crash(s):raise RuntimeError('simulated process failure before gate')
        first._gate=crash
        first.worker=first._worker_graph()
        with self.assertRaisesRegex(RuntimeError,'simulated process failure'):
            first.execute('RUN-7',*blueprint())
        self.assertTrue(first.graph.get_state(first.config('RUN-7')).next)
        first.close()
        model=FakeModel()
        second=self.engine(model)
        self.assertEqual(second.execute('RUN-7')['status'],'complete')
        self.assertEqual(model.code_calls,1) # Only the downstream QA workstream is generated.

    def test_send_workers_run_parallel_before_dependency_join(self):
        design,plan=blueprint()
        for item in (dict(path='app/extra.py',role='backend'),dict(path='tests/test_extra.py',role='test')):
            design['repo_layout'].append(item)
        plan['tasks'] += [dict(id='T3',target_files=['app/extra.py'],test_files=[],depends_on=[dict(task_id='T0')]),
                          dict(id='T4',kind='verification',target_files=[],test_files=['tests/test_extra.py'],depends_on=[dict(task_id='T3')])]
        plan['workstreams'].append(dict(id='WP3',layer=1,task_ids=['T3']))
        plan['workstreams'][2]['task_ids'].append('T4')
        barrier=Barrier(2)
        class ParallelModel(FakeModel):
            def complete(self,messages):
                payload=json.loads(messages[1]['content'])
                task=payload['task']
                if task['id'] in ('WP1','WP3'):
                    barrier.wait(timeout=10)
                extra=[]
                original=[]
                for path in task['allowed_files']:
                    if path=='app/extra.py':extra.append(dict(path=path,content='def extra(): return 7\n'))
                    elif path=='tests/test_extra.py':extra.append(dict(path=path,content='from app.extra import extra\ndef test_extra(): assert extra()==7\n'))
                    else:original.append(path)
                task['allowed_files']=original
                replacement=copy.deepcopy(messages)
                replacement[1]['content']=json.dumps(payload)
                result=json.loads(super().complete(replacement))
                result['files']+=extra
                return json.dumps(result)
        core=self.engine(ParallelModel())
        result=core.execute('RUN-PARALLEL',design,plan)
        self.assertEqual(result['status'],'complete',result)
        self.assertEqual(result['report']['test_summary']['passed'],2)


class ExecutionApiTests(unittest.TestCase):
    def test_confirmed_plan_execution_projection_archive_and_review(self):
        from backend.api import create_app
        from backend.store import PlanStore
        from backend.studio import storage
        model=FakeModel()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'.local/plans.sqlite3'
            with patch('backend.studio.execution_api.ExecutionCore',side_effect=lambda directory:ExecutionCore(directory,model)), TestClient(create_app(path)) as client:
                store=PlanStore(path)
                run=storage.create(store,'test','spec',dict(product='test',scope={},modules=[],constraints=[]))
                design,plan=blueprint()
                with closing(store.connect()) as db,db:
                    db.execute("UPDATE revisions SET document=? WHERE plan_id='chat-demo' AND revision=1",(json.dumps(plan),))
                storage.change(store,run['id'],'fixture',mutate=lambda s:s.update(plan_ref=dict(plan_id='chat-demo',revision=1),detailed_design=design))
                url=f"/studio/runs/{run['id']}"
                self.assertEqual(client.post(url+'/orchestration-execute',json={}).status_code,409)
                with closing(store.connect()) as db,db:
                    db.executemany("INSERT INTO artifacts VALUES ('chat-demo',1,?,?)",[
                        ('confirmation',json.dumps(dict(execution_plan_id='EX-1'))),
                        ('execution',json.dumps(dict(execution_plan_id='EX-1',compiled=True)))])
                self.assertEqual(client.post(url+'/orchestration-execute',json={}).status_code,202)
                deadline=time.monotonic()+40
                while time.monotonic()<deadline:
                    reply=client.get(url+'/orchestration-execution')
                    if reply.status_code==200 and reply.json()['state']['status'] in ('complete','awaiting_approval','failed'):
                        break
                    time.sleep(.1)
                self.assertEqual(reply.json()['state']['status'],'complete',reply.json())
                projected=client.get(url+'/orchestration-dsl')
                self.assertEqual(projected.status_code,200,projected.text)
                self.assertTrue(projected.json()['fanout_state']['integration_report']['passed'])
                archived=client.get(url+'/workspace-archive')
                self.assertEqual(archived.status_code,200)
                with zipfile.ZipFile(io.BytesIO(archived.content)) as archive:self.assertIn('app/value.py',archive.namelist())
                self.assertEqual(client.post(url+'/preview/start').json()['health_ok'],True)
                self.assertEqual(client.post(url+'/preview/stop').json()['status'],'stopped')
                with patch('backend.review.generate_code_review',return_value={name:dict(note='fixture checked',findings=[]) for name in ('quality','logic','dependencies')}):
                    review=client.post(url+'/execution-review')
                self.assertEqual(review.status_code,200,review.text)
                self.assertEqual(review.json()['current']['status'],'awaiting_human')
                self.assertFalse(review.json()['downstream_ready'])


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.sandbox=Sandbox(Path(self.temp.name)/'repo'); self.sandbox.initialize()

    def test_paths_and_command_injection(self):
        for path in ('../outside','C:/outside','/outside','a/../../b','.git/config','.env','a\\b'):
            with self.subTest(path=path),self.assertRaises(ValueError):resolve_file(self.sandbox.root,path)
        for cmd in ('python -c pass','python -m pytest; echo bad','rm -rf .','python -m pytest -p evil',
                    'python -m pytest --basetemp ../outside','python -m pytest ../../outside','python -m ruff format .'):
            with self.subTest(cmd=cmd),self.assertRaises(ValueError):command_args(cmd)
        with self.assertRaises(ValueError):
            self.sandbox.write_files([dict(path='x.py',content='')],['allowed.py'])

    def test_git_diff_untracked_merge_conflict_and_rebuild(self):
        root=self.sandbox
        root.write_files([dict(path='x.txt',content='base\n')],['x.txt']);root.commit('base')
        a,b=root.worktree('A'),root.worktree('B')
        a.write_files([dict(path='x.txt',content='A\n'),dict(path='new.txt',content='new\n')],['x.txt','new.txt'])
        self.assertEqual(len(a.diff()),2);a.commit('A')
        b.write_files([dict(path='x.txt',content='B\n')],['x.txt']);b.commit('B')
        self.assertEqual(root.merge('A'),[])
        self.assertEqual(root.merge('B'),['x.txt'])
        self.assertFalse((root.root/'.git/MERGE_HEAD').exists())
        root.remove_worktree('B');self.assertTrue(root.worktree('B').root.exists())

    def test_timeout_returns_real_failure_and_bounded_context(self):
        root=self.sandbox
        root.write_files([dict(path='test_slow.py',content='import time\ndef test_slow(): time.sleep(15)\n')],['test_slow.py'])
        result=root.run('python -m pytest -q test_slow.py',timeout=1)
        self.assertTrue(result['timed_out']);self.assertNotEqual(result['exit_code'],0)
        context=retrieve(root.root,['test_slow.py'],256)
        self.assertIsNone(context['token_usage'])
        self.assertLessEqual(context['token_estimate'],256)


if __name__=='__main__':unittest.main()
