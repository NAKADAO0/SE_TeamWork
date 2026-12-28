"""Unit tests for the controlled local workflow Debug Agent."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.studio import debug_agent


class _FakeCore:
    def __init__(self):
        self.records = []
        self.events = []

    def emit(self, run_id, event_type, body):
        self.events.append((run_id, event_type, body))


def _init_git_repo(root: Path) -> None:
    subprocess.run(['git', 'init'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.name', 'Test'], cwd=root, check=True, capture_output=True)
    (root / 'app.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
    (root / 'test_app.py').write_text('from app import add\nassert add(1, 2) == 3\n', encoding='utf-8')
    subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'init'], cwd=root, check=True, capture_output=True)


class DebugAgentTests(unittest.TestCase):
    def test_build_prompt_includes_context_and_boundaries(self):
        prompt = debug_agent.build_prompt(
            run_id='RUN-1',
            stage='gate_node',
            lane_id='WP4',
            category='code',
            owner='DEV',
            error_detail='AssertionError: expected 403 got 200',
            allowed_files=['app/order_service.py'],
            protected_files=['tests/test_orders.py'],
            extra_context={'retry_count': 2},
        )
        self.assertIn('RUN-1', prompt)
        self.assertIn('WP4', prompt)
        self.assertIn('AssertionError: expected 403 got 200', prompt)
        self.assertIn('app/order_service.py', prompt)
        self.assertIn('tests/test_orders.py', prompt)
        self.assertIn('"root_cause"', prompt)

    def test_extract_summary_json(self):
        text = '分析完成。\n```json\n{"root_cause":"运算符写反","fix_summary":"减法改加法","modified_files":["app.py"],"needs_human":false}\n```'
        parsed = debug_agent.extract_summary_json(text)
        self.assertEqual(parsed['root_cause'], '运算符写反')
        self.assertEqual(parsed['modified_files'], ['app.py'])

    def test_run_debug_agent_fixes_via_stdin_and_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            core = _FakeCore()
            captured = {}

            def fake_run(cmd, **kwargs):
                captured['cmd'] = cmd
                captured['input'] = kwargs.get('input', '')
                self.assertNotEqual(Path(kwargs['cwd']), root)
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout='```json\n{"root_cause":"返回了 a-b","edits":[{"path":"app.py","old":"a - b","new":"a + b"}],"fix_summary":"改为 a+b","modified_files":["app.py"],"verification_notes":"py_compile ok","needs_human":false}\n```',
                    stderr='',
                )

            real_run = subprocess.run
            def selective_run(cmd, **kwargs):
                if cmd and cmd[0] == 'agy.exe':
                    return fake_run(cmd, **kwargs)
                return real_run(cmd, **kwargs)

            with mock.patch.object(debug_agent, 'resolve_agy_bin', return_value='agy.exe'), \
                 mock.patch.object(debug_agent, 'supervised', side_effect=selective_run), \
                 mock.patch.object(debug_agent.recovery, 'record', side_effect=lambda c, r, l, k, rev, d: c.records.append((r, l, k, rev, d))):
                res = debug_agent.run_debug_agent(
                    core=core,
                    run_id='RUN-TEST',
                    workdir=root,
                    stage='gate_node',
                    lane_id='WP1',
                    error_detail='AssertionError: add(1,2) != 3',
                    allowed_files=['app.py'],
                    protected_files=['test_app.py'],
                )

            self.assertNotIn('-p', captured['cmd'])
            self.assertIn('--mode', captured['cmd'])
            self.assertIn('plan', captured['cmd'])
            self.assertIn('AssertionError: add(1,2) != 3', captured['input'])
            self.assertEqual(res['status'], 'fixed')
            self.assertTrue(res['fixed'])
            self.assertEqual(res['modified_files'], ['app.py'])
            self.assertFalse(res['boundary_violation'])
            self.assertEqual(len(core.records), 1)
            self.assertEqual(core.records[0][2], 'debug_agent')

    def test_run_debug_agent_reverts_protected_file_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            orig_test = (root / 'test_app.py').read_text(encoding='utf-8')
            real_run = subprocess.run

            def selective_run(cmd, **kwargs):
                if cmd and cmd[0] == 'agy.exe':
                    self.assertNotEqual(Path(kwargs['cwd']), root)
                    return subprocess.CompletedProcess(cmd, 0, stdout='{"root_cause":"x","edits":[{"path":"test_app.py","old":"assert","new":"pass"}],"needs_human":false}', stderr='')
                return real_run(cmd, **kwargs)

            with mock.patch.object(debug_agent, 'resolve_agy_bin', return_value='agy.exe'), \
                 mock.patch.object(debug_agent, 'supervised', side_effect=selective_run), \
                 mock.patch.object(debug_agent.recovery, 'record'):
                res = debug_agent.run_debug_agent(
                    core=_FakeCore(),
                    run_id='RUN-BOUND',
                    workdir=root,
                    stage='gate_node',
                    lane_id='WP1',
                    error_detail='AssertionError',
                    allowed_files=['app.py'],
                    protected_files=['test_app.py'],
                )

            self.assertEqual(res['status'], 'blocked_boundary')
            self.assertTrue(res['boundary_violation'])
            self.assertFalse(res['fixed'])
            self.assertIn('test_app.py', res['reverted_violations'])
            self.assertEqual((root / 'test_app.py').read_text(encoding='utf-8'), orig_test)

    def test_dry_run_uses_plan_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            captured = {}
            real_run = subprocess.run

            def selective_run(cmd, **kwargs):
                if cmd and cmd[0] == 'agy.exe':
                    captured['cmd'] = cmd
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout='```json\n{"root_cause":"逻辑错误","fix_summary":"建议改加号","needs_human":false}\n```', stderr=''
                    )
                return real_run(cmd, **kwargs)

            with mock.patch.object(debug_agent, 'resolve_agy_bin', return_value='agy.exe'), \
                 mock.patch.object(debug_agent, 'supervised', side_effect=selective_run), \
                 mock.patch.object(debug_agent.recovery, 'record'):
                res = debug_agent.run_debug_agent(
                    core=_FakeCore(),
                    run_id='RUN-DRY',
                    workdir=root,
                    stage='gate_node',
                    lane_id='WP1',
                    error_detail='SyntaxError',
                    allowed_files=['app.py'],
                    dry_run=True,
                )

            self.assertIn('plan', captured['cmd'])
            self.assertEqual(res['status'], 'analyzed')
            self.assertFalse(res['fixed'])

    def test_timeout_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_run = subprocess.run

            def selective_run(cmd, **kwargs):
                if cmd and cmd[0] == 'agy.exe':
                    raise subprocess.TimeoutExpired(cmd, timeout=30)
                return real_run(cmd, **kwargs)

            with mock.patch.object(debug_agent, 'resolve_agy_bin', return_value='agy.exe'), \
                 mock.patch.object(debug_agent, 'supervised', side_effect=selective_run), \
                 mock.patch.object(debug_agent.recovery, 'record'):
                res = debug_agent.run_debug_agent(
                    core=_FakeCore(),
                    run_id='RUN-TO',
                    workdir=root,
                    stage='gate_node',
                    lane_id='WP1',
                    error_detail='AssertionError',
                    allowed_files=['app.py'],
                    timeout=30,
                )

            self.assertEqual(res['status'], 'timeout')
            self.assertFalse(res['fixed'])

    def test_should_auto_invoke_guards(self):
        core = _FakeCore()
        with mock.patch.dict(os.environ, {'WF_DEBUG_AGENT_ENABLED': '1', 'WF_DEBUG_AGENT_MAX_ROUNDS': '2'}):
            with mock.patch.object(debug_agent.recovery, 'history', return_value=[]):
                self.assertTrue(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'code', ['app.py']))
                self.assertTrue(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'high_risk', ['app.py']))
                self.assertFalse(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'billing', ['app.py']))
                self.assertFalse(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'code', []))
            with mock.patch.object(
                debug_agent.recovery,
                'history',
                return_value=[
                    {'kind': 'debug_agent', 'lane': 'WP1'},
                    {'kind': 'debug_agent', 'lane': 'WP1'},
                ],
            ):
                self.assertFalse(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'code', ['app.py']))
        with mock.patch.dict(os.environ, {'WF_DEBUG_AGENT_ENABLED': '0'}):
            self.assertFalse(debug_agent.should_auto_invoke(core, 'R', 'WP1', 'code', ['app.py']))


if __name__ == '__main__':
    unittest.main()
