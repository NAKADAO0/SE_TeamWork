"""Run-local review evidence and process-wide model request limits."""
import ast
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Lock, BoundedSemaphore

from ..app.planner.providers import HttpProvider

_SERIAL = Lock()
_POOLS = {}
_SLOTS = {}
_LOCK = Lock()


def enabled():
    return os.getenv('WF_REVIEW_CHUNK_CACHE', '1').lower() not in ('0', 'false', 'off')


def limit():
    try:
        return min(4, max(1, int(os.getenv('WF_REVIEW_CONCURRENCY', '3'))))
    except ValueError:
        return 1


def identity(provider):
    from .recovery import digest
    backend = getattr(provider, 'backend', provider)
    return digest([type(backend).__module__, type(backend).__qualname__,
                   getattr(backend, 'name', ''), getattr(backend, 'base_url', ''),
                   getattr(backend, 'model', ''), getattr(provider, 'model', ''),
                   getattr(provider, 'max_tokens', None)])


def dependencies(changes, parent, shared):
    """Only prove independence for isolated literal Python assignments."""
    from .recovery import digest
    texts = {d['file_path']: '\n'.join(d['after_lines']) for d in changes}
    for path, text in texts.items():
        try:
            if not path.endswith('.py') or not all(
                isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and all(isinstance(t, ast.Name) for t in node.targets)
                for node in ast.parse(text).body):
                break
        except (ValueError, SyntaxError):
            break
    else:
        return {p: digest([parent, shared.get('available_signatures'), src]) for p, src in texts.items()}
    combined = digest([parent, shared.get('available_signatures'), texts])
    return dict.fromkeys(texts, combined)


def chunk_key(payload, reviewer, prompt, acceptance_digest, dependency_digest):
    from .recovery import digest
    return digest(['review-chunk-v1', reviewer, prompt, acceptance_digest, dependency_digest, payload])


def index(history, lane):
    cached = {}
    for event in history:
        if event['lane'] != lane or event['kind'] != 'review' or event.get('outcome') != 'reviewed':
            continue
        for pos, row in enumerate(event.get('reviews') or []):
            if (isinstance(row, dict) and row.get('chunk_key') and row.get('index') == pos
                    and row.get('passed') is True and row.get('risk') == 'normal'
                    and isinstance(row.get('reason'), str) and row['reason'].strip()):
                cached[row['chunk_key']] = (event['seq'], row)
    return cached


def execute(provider, jobs, metrics, call):
    safe = type(provider) is HttpProvider or getattr(provider, 'review_thread_safe', False) is True
    size = limit()
    with _LOCK:
        if size not in _POOLS:
            _POOLS[size] = ThreadPoolExecutor(size, thread_name_prefix='review')
            _SLOTS[size] = BoundedSemaphore(size)
        pool = _POOLS[size]
        slots = _SLOTS[size]

    def invoke(i, queued):
        with slots:
            return measured(i, queued)

    def measured(i, queued):
        start = time.monotonic()
        timing = metrics['chunks'][i]
        timing['queue_ms'] = round((start - queued)*1000, 3)
        try:
            return call(i)
        except Exception:
            timing['failed'] = True
            raise
        finally:
            timing['wall_ms'] = round((time.monotonic()-start)*1000, 3)

    futures = {}
    try:
        if not safe or size == 1:
            results = {}
            for i in jobs:
                queued = time.monotonic()
                with _SERIAL:
                    results[i] = invoke(i, queued)
            return results
        for i in jobs:
            futures[i] = pool.submit(copy_context().run, invoke, i, time.monotonic())
        return {i: future.result() for i, future in futures.items()}
    finally:
        for future in futures.values():
            future.exception()
        metrics['queue_ms'] = sum(t.get('queue_ms', 0) for t in metrics['chunks'])
