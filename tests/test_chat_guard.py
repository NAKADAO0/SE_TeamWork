import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from backend.studio.execution_core import ExecutionCore
from backend.studio.sandbox import Sandbox
from backend.studio import chat_guard


class Governance(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.engine = ExecutionCore(Path(temp) / 'execution')
        self.addCleanup(self.engine.close)
        self.rid = 'test'
        chat_guard.enable(self.engine, self.rid, {'spec': {'id': 'R1'}})
        self.root = self.engine.workspace(self.rid)
        self.root.initialize()
        self.root.write_files([dict(path='a.py', content='x=1')], ['a.py'])

    def test_wal(self):
        with patch.object(chat_guard.Guard, 'finish', side_effect=RuntimeError('crash')):
            with self.assertRaisesRegex(RuntimeError, 'crash'):
                self.root.commit('initial')
        for _ in range(2):
            chat_guard.enable(self.engine, self.rid)
        self.assertEqual(self.root.git('rev-list', '--count', 'HEAD'), '1')
        self.assertEqual(chat_guard.summary(self.engine, self.rid)['pending'], 0)
        self.assertEqual(self.root.commit('initial'), self.root.git('rev-parse', 'HEAD'))
        self.assertEqual(self.root.git('rev-list', '--count', 'HEAD'), '1')

    def test_evidence(self):
        head = self.root.commit('initial')
        state = dict(run_id=self.rid, status='complete', design={'id':'D'}, plan={'id':'P'},
                     options=dict(acceptance_digest='A'))
        report = dict(commit_sha=head, passed=True, acceptance_digest='A',
                      checks=[dict(check_id='main.verify', commit=head,
                                   baseline_digest='A', status='passed')])
        chat_guard.seal(self.engine, state, report)
        state['report'] = report
        chat_guard.require(self.engine, self.rid, state, {'spec':{'id':'R1'}})
        for key in ('design', 'plan', 'options', 'report'):
            with self.assertRaises(HTTPException):
                chat_guard.require(self.engine, self.rid, {**state, key:{}})
        with self.assertRaises(HTTPException):
            chat_guard.require(self.engine, self.rid, state, {'spec':{'id':'R2'}})
        (self.root.root / 'a.py').write_text('invalid')
        with self.assertRaises(HTTPException):
            chat_guard.require(self.engine, self.rid, state)

    def test_permissions(self):
        for name in ('../bad', 'key.pem', '.ssh/id_rsa', '.github/workflows/a.yml', '.env', '.git/config'):
            with self.assertRaises(ValueError):
                self.root.write_files([dict(path=name, content='bad')], [name])
        with self.assertRaises(ValueError):
            self.root.run('python -c "print(1)"')
        with self.assertRaises(ValueError):
            self.root.git('push', 'origin', 'HEAD')
        self.assertGreater(chat_guard.summary(self.engine, self.rid)['tools']['denied'], 0)
        self.assertIsNone(chat_guard.for_run(self.engine, 'legacy'))


    def test_lanes_and_conflict(self):
        self.root.commit('initial')
        a, b = self.root.worktree('A'), self.root.worktree('B')
        for index, box in enumerate((a,b)):
            box.write_files([dict(path='x.py',content=f'x={index}')], ['x.py'])
            box.commit('lane')
        self.assertEqual(self.root.merge('A'), [])
        self.assertEqual(self.root.merge('B'), ['x.py'])
        self.assertEqual(chat_guard.summary(self.engine, self.rid)['pending'], 0)

    def test_external_commit_blocks_reconciliation(self):
        with patch.object(chat_guard.Guard, 'finish', side_effect=RuntimeError('crash')):
            with self.assertRaises(RuntimeError):
                self.root.commit('initial')
        external = Sandbox(self.root.root)
        external.commit('external')
        for _ in range(2):
            with self.assertRaises(ValueError):
                chat_guard.enable(self.engine,self.rid)
        self.assertEqual(self.root.git('rev-list','--count','HEAD'), '2')

    def test_process_termination(self):
        import sys
        proc = self.root.spawn([sys.executable, '-c', 'import time;time.sleep(20)'], cwd=self.root.root)
        try:
            chat_guard.cancel(self.engine,self.rid)
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(ValueError):
                self.root.run('python -m pytest')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            self.root.guard.done(proc)

    def test_execution(self):
        from tests.test_execution_core import FakeModel, blueprint
        rid = 'guarded'
        self.engine.provider = FakeModel()
        chat_guard.enable(self.engine,rid,{'flow_config':{'version':1}})
        result = self.engine.execute(rid,*blueprint())
        self.assertEqual(result['status'],'complete')
        chat_guard.require(self.engine,rid,result)
        self.assertEqual(chat_guard.summary(self.engine,rid)['status'],'verified')
        with patch.object(self.engine,'chat_store',object(),create=True), patch(
                'backend.studio.storage.read',return_value={'flow_config':{'version':2}}):
            self.assertEqual(chat_guard.summary(self.engine,rid)['status'],'stale')
        source = self.engine.workspace(rid).root / 'app/value.py'
        source.write_text('x=4')
        with self.assertRaises(HTTPException):
            chat_guard.require(self.engine,rid,result)
        self.assertEqual(chat_guard.summary(self.engine,rid)['status'],'stale')
