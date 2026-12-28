import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from backend.studio import recovery
from test_recovery import engine


class FakeModel:
    model = 'v1'
    review_thread_safe = True
    active = peak = calls = 0
    fail = None
    lock = threading.Lock()

    def complete(self, messages):
        name = json.loads(messages[1]['content'])['change']['path']
        with self.lock:
            self.calls += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(.02 if name == '0.py' else .01)
            if name == self.fail:
                raise ValueError('broken')
            return json.dumps(dict(passed=True, risk='normal', reason=name))
        finally:
            with self.lock:
                self.active -= 1


def sample(lane='A'):
    files = [f'{i}.py' for i in range(8)]
    return (dict(run_id='demo', design={}, options={}, lane=dict(
        id=lane, tasks=[dict(id='T')], allowed_files=files, gate_tests=[])),
        [dict(file_path=f, status='M', after_lines=['x = 1']) for f in files])


def test_measure(engine, monkeypatch):
    engine.provider = model = FakeModel()
    state, changes = sample()
    counts = []
    for n in [1, 2, 2]:
        changes[0]['after_lines'] = [f'x = {n}']
        before = model.calls
        start = time.monotonic()
        recovery.review(engine, state, changes, dict(parent='p'))
        counts.append(model.calls-before)
        print(counts[-1], round((time.monotonic()-start)*1000, 1))
    assert counts == [8, 1, 0]
    model.model = 'v2'
    recovery.review(engine, state, changes, dict(parent='p'))
    assert model.calls == 17
    state['design']['api_contracts'] = ['new']
    recovery.review(engine, state, changes, dict(parent='p'))
    assert model.calls == 25


def test_shared_limit(engine, monkeypatch):
    engine.provider = model = FakeModel()
    monkeypatch.setenv('WF_REVIEW_CONCURRENCY', '3')
    def run(lane):
        recovery.review(engine, *sample(lane), dict(parent='p'))
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, 'AB'))
    assert 1 < model.peak <= 3
    for event in recovery.history(engine, 'demo'):
        assert [r['reason'] for r in event['reviews']] == [f'{i}.py' for i in range(8)]
    model.fail = '3.py'
    with pytest.raises(ValueError, match='broken'):
        run('C')
    assert not any(e['lane']=='C' for e in recovery.history(engine, 'demo'))


def test_conservative_and_rollback(engine, monkeypatch):
    engine.provider = model = FakeModel()
    state, changes = sample()
    def review():
        recovery.review(engine, state, changes, dict(parent='p'))
    changes[1]['after_lines'] = ['import other']
    review()
    changes[0]['after_lines'] = ['x = 2']
    review()
    assert model.calls == 16
    monkeypatch.setenv('WF_REVIEW_CHUNK_CACHE', '0')
    review()
    assert model.calls == 16
    assert recovery.history(engine,'demo')[-1]['reused_from']
    state['options']['acceptance_digest'] = 'new'
    review()
    assert model.calls == 24
