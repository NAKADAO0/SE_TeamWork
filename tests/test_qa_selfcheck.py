"""Tests for independent QA scaffold injection, pre-freeze self-check retries, and smart lane coverage."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.studio import qa_checks
from backend.studio.execution_core import ExecutionCore, _gate_tests_cover_targets


class QASelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_prepare_tests_orders_conftest_first_and_injects_only_scaffolds(self):
        ws = self.root / 'ws'
        (ws / 'scripts').mkdir(parents=True)
        (ws / 'app').mkdir(parents=True)
        (ws / 'scripts' / 'static_check.py').write_text(
            'import argparse\np = argparse.ArgumentParser()\np.add_argument("mode", choices=["security", "tests"])\n',
            encoding='utf-8',
        )
        # Backend business file MUST NOT be leaked to independent QA.
        (ws / 'app' / 'secret_impl.py').write_text('INTERNAL_ONLY_TOKEN = "do-not-leak"\n', encoding='utf-8')

        design = dict(
            target_stack=dict(backend='fastapi'),
            repo_layout=[
                dict(path='scripts/static_check.py', role='scaffold'),
                dict(path='app/secret_impl.py', role='backend'),
                dict(path='tests/test_static_check.py', role='test'),
                dict(path='tests/conftest.py', role='test'),
            ],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        plan = dict(tasks=[])
        seen = []

        class SpyProvider:
            def complete(self, messages):
                payload = json.loads(messages[1]['content'])
                target = payload['task']['allowed_files'][0]
                seen.append((target, payload['context']))
                if target.endswith('conftest.py'):
                    return json.dumps(dict(files=[dict(path=target, content='import os\nos.environ.setdefault("AUTH_TOKEN_SECRET", "rnd")\n')], summary='conftest'))
                return json.dumps(dict(files=[dict(path=target, content='def test_ok():\n    assert 1 == 1\n')], summary='test'))

        out = qa_checks.prepare_tests(SpyProvider(), design, plan, dict(rules=[]), lambda _: None, workspace_root=ws)
        self.assertEqual([t for t, _ in seen], ['tests/conftest.py', 'tests/test_static_check.py'])
        self.assertEqual([f['path'] for f in out], ['tests/conftest.py', 'tests/test_static_check.py'])
        # Scaffold is injected, backend implementation is NOT leaked.
        ctx_test = seen[1][1]
        self.assertIn('scripts/static_check.py', ctx_test['scaffold_contracts'])
        self.assertNotIn('app/secret_impl.py', ctx_test['scaffold_contracts'])
        self.assertNotIn('do-not-leak', json.dumps(ctx_test))
        self.assertIn('tests/conftest.py', ctx_test['qa_conftest'])

    def test_prepare_tests_self_checks_scaffold_test_and_retries_on_failure(self):
        ws = self.root / 'ws-selfcheck'
        (ws / 'scripts').mkdir(parents=True)
        (ws / 'scripts' / 'static_check.py').write_text(
            'import argparse, sys\n'
            'def main():\n'
            '    p = argparse.ArgumentParser(prog="static_check")\n'
            '    p.add_argument("mode", choices=["security", "tests"])\n'
            '    args = p.parse_args()\n'
            '    print("OK:" + args.mode)\n'
            'if __name__ == "__main__":\n'
            '    main()\n',
            encoding='utf-8',
        )
        design = dict(
            target_stack=dict(backend='fastapi'),
            repo_layout=[
                dict(path='scripts/static_check.py', role='scaffold'),
                dict(path='tests/test_static_check.py', role='test'),
            ],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        plan = dict(tasks=[])
        retries = []

        class FixOnRetryProvider:
            def __init__(self):
                self.calls = 0

            def complete(self, messages):
                self.calls += 1
                if self.calls == 1:
                    # Wrong CLI flag --path triggers real pytest failure before freezing.
                    bad = (
                        'import subprocess, sys\n'
                        'def test_cli():\n'
                        '    r = subprocess.run([sys.executable, "scripts/static_check.py", "--path", "."], capture_output=True, text=True)\n'
                        '    assert r.returncode == 0, r.stderr\n'
                    )
                    return json.dumps(dict(files=[dict(path='tests/test_static_check.py', content=bad)], summary='bad cli'))
                good = (
                    'import subprocess, sys\n'
                    'def test_cli():\n'
                    '    r = subprocess.run([sys.executable, "scripts/static_check.py", "security"], capture_output=True, text=True)\n'
                    '    assert r.returncode == 0 and "OK:security" in r.stdout\n'
                )
                return json.dumps(dict(files=[dict(path='tests/test_static_check.py', content=good)], summary='good cli'))

        provider = FixOnRetryProvider()
        out = qa_checks.prepare_tests(
            provider, design, plan, dict(rules=[]), lambda _: None,
            workspace_root=ws, on_retry=retries.append,
        )
        self.assertEqual(provider.calls, 2)
        self.assertEqual(len(retries), 1)
        self.assertIn('static_check: error:', retries[0])
        self.assertIn('OK:security', out[0]['content'])

    def test_gate_smart_coverage_skips_unrelated_scaffold_test_but_keeps_real_coverage_gate(self):
        core = ExecutionCore(self.root / '.local')
        self.addCleanup(core.close)
        box = core.workspace('RUN-SMART-COV')
        box.initialize()
        box.write_files([
            dict(path='scripts/tool.py', content='def hello():\n    return "ok"\n'),
            dict(path='app/__init__.py', content=''),
            dict(path='app/db.py', content='def connect():\n    return True\n'),
            dict(path='tests/test_tool.py', content='from scripts.tool import hello\ndef test_hello():\n    assert hello() == "ok"\n'),
            dict(path='tests/test_app.py', content='from app.db import connect\ndef test_connect():\n    assert connect() is True\n'),
        ], ['scripts/tool.py', 'app/__init__.py', 'app/db.py', 'tests/test_tool.py', 'tests/test_app.py'])
        base = box.commit('base')
        wt = box.worktree('WP1')

        design = dict(
            target_stack=dict(backend='fastapi', test_command='python -m pytest -q'),
            repo_layout=[
                dict(path='scripts/tool.py', role='scaffold'),
                dict(path='app/db.py', role='backend'),
                dict(path='tests/test_tool.py', role='test'),
                dict(path='tests/test_app.py', role='test'),
            ],
            api_contracts=[],
            db_ddl=[],
            smoke_scenarios=[],
        )
        self.assertFalse(_gate_tests_cover_targets(wt.root, ['tests/test_tool.py'], ['app/db.py'], design))
        self.assertTrue(_gate_tests_cover_targets(wt.root, ['tests/test_app.py'], ['app/db.py'], design))

        # Patch read() to supply blackboard base_commit and run real _gate() for unrelated scaffold test lane.
        state = dict(
            run_id='RUN-SMART-COV',
            design=design,
            options=dict(recovery=False, timeout=30, coverage_threshold=80, baseline=dict(files={}), project_policy=dict(rules=[])),
            constraints=[],
            lane=dict(
                id='WP1',
                tasks=[dict(id='T1', target_files=['app/db.py'], test_files=['tests/test_tool.py'])],
                task_ids=['T1'],
                allowed_files=['app/db.py'],
                gate_tests=['tests/test_tool.py'],
            ),
        )
        with patch.object(core, 'read', return_value=dict(blackboard=dict(base_commit=base))):
            res = core._gate(state)
        self.assertEqual(res['status'], 'passed', res['test_summary'])
        self.assertEqual(res['test_summary']['passed'], 1)
