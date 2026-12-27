"""Run-local review evidence and process-wide model request limits."""
import ast
import re
import json
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import Lock, BoundedSemaphore

from copy import copy
from ..app.planner.providers import HttpProvider, ClaudeCodeProvider, CodexProvider, AgyProvider
from .execution_limits import Resilient

_CLI = (ClaudeCodeProvider, CodexProvider, AgyProvider)


def isolated(provider):
    # CLI clients keep mutable last_usage and process handles. Never share them.
    if type(provider) in _CLI:
        return copy(provider)
    return provider


def underlying(provider):
    from .model_slots import Client
    if isinstance(provider, (Resilient, Client)):
        provider = provider.backend
    return getattr(provider, "backend", provider)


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
    backend = underlying(provider)
    return digest([type(backend).__module__, type(backend).__qualname__,
                   getattr(backend, 'name', ''), getattr(backend, 'base_url', ''),
                   getattr(backend, 'model', ''), getattr(provider, 'model', ''),
                   getattr(provider, 'max_tokens', None), getattr(backend,'effort',''),
                   str(getattr(backend,'bin_path',''))])


def fragments(path, text, limit=16000):
    """Prefer boundaries before top-level definitions, preserving every character."""
    cuts = []
    if path.endswith(".py") and len(text)>limit:
        try:
            tree = ast.parse(text)
        except (ValueError,SyntaxError):
            pass
        else:
            offsets = [0]
            for line in text.splitlines(keepends=True):
                offsets.append(offsets[-1]+len(line))
            for node in tree.body:
                if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                    first = min([node.lineno]+[d.lineno for d in node.decorator_list])
                    cuts.append(offsets[first-1])
    start = 0
    while start<len(text) or start==0:
        end = min(len(text),start+limit)
        if end<len(text):
            end = max((c for c in cuts if start<c<=end),default=end)
        yield start,text[start:end]
        if end==len(text):
            break
        start = end


def dependencies(changes, parent, shared, turbo=False):
    """Track Python imports transitively. Keep unknown/dynamic inputs conservative."""
    from .recovery import digest
    texts = {d['file_path']: '\n'.join(d['after_lines']) for d in changes}
    base = [parent, shared.get('available_signatures')]
    fallback = dict.fromkeys(texts, digest([base, texts]))
    imports = {}
    for path, text in texts.items():
        try:
            if not path.endswith('.py'):
                if turbo and path.endswith(('.css', '.html', '.js')):
                    continue
                return fallback
            tree = ast.parse(text)
            if not turbo and not all(isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                    and all(isinstance(t, ast.Name) for t in n.targets) for n in tree.body):
                return fallback
            names = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names.update((getattr(node, 'module', '') or '').split('.'))
                    for alias in node.names:
                        names.update(alias.name.split('.'))
                if isinstance(node, ast.Name) and node.id in ('importlib','__import__','exec','eval','open'):
                    return fallback
            imports[path] = names
        except (ValueError, SyntaxError):
            return fallback
    result = fallback.copy()
    if turbo and not imports:
        # Pure presentation changes do not alter selectors used by HTML/JS.
        # Unknown syntax or imports retain the full stylesheet as evidence.
        interfaces = {}
        for name, source in texts.items():
            if name.endswith('.css') and not re.search(r'@import|url\(|var\(|--[\w-]+', source):
                interfaces[name] = re.sub(
                    r'(?i)(?<![\w-])(color|background-color|border-color)\s*:\s*#[0-9a-f]{3,8}(?=\s*[;}])',
                    r'\1:<color>', source)
            else:
                interfaces[name] = source
        for name, source in texts.items():
            if not name.endswith('.css'):
                result[name] = digest([base, interfaces, source])
    for path, names in imports.items():
        related = {path}
        pending = [path]
        while pending:
            current = pending.pop()
            for candidate in imports:
                stem = candidate.split('/')[-1][:-3]
                if candidate not in related and (stem == '__init__' or stem in imports[current]):
                    related.add(candidate)
                    pending.append(candidate)
        result[path] = digest([base, {k:v for k,v in texts.items() if k in related or k not in imports}])
    return result


def focused(spec, shared, chunk, policy):
    path = chunk['path']
    tasks = [t for t in spec['tasks'] if not isinstance(t, dict) or not t.get('target_files')
             or path in t['target_files']]
    from .codegen.policy import compact_policy_for_prompt
    context = dict(shared)
    if tasks and len(tasks) < len(spec['tasks']) and all(isinstance(t, dict) for t in tasks):
        tests = {name for t in tasks for name in t.get('test_files', [])}
        excluded = {name for t in spec['tasks'] if t not in tasks for name in t.get('test_files', [])} - tests
        if excluded and context.get('readonly_files'):
            context['readonly_files'] = {p: v for p, v in context['readonly_files'].items()
                                         if p not in excluded or any(c.get('spec') == p for c in context.get('scenarios', []))}
    spec = dict(spec, policy=compact_policy_for_prompt(policy, [path]))
    context.pop('directory_tree', None)  # contract.files remains authoritative
    return dict(contract=dict(spec, tasks=tasks or spec['tasks']), change=chunk, shared=context)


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


def saved(core, rid, keys):
    # Committed before sibling futures finish, so a transport pause loses no checked chunks.
    with core.db() as db:
        return {key: json.loads(value) for key,value in db.execute(
            "SELECT key,output FROM execution_outputs WHERE run_id=? AND key LIKE 'verified-review:%'",
            (rid,)) if key in keys}


def save(core, rid, key, value):
    with core.db() as db:
        db.execute("INSERT OR REPLACE INTO execution_outputs VALUES (?,?,?)",
                   (rid, key, json.dumps(value, ensure_ascii=False)))


def execute(provider, jobs, metrics, call, *, on_result=None):
    safe = (type(underlying(provider)) in (HttpProvider, *_CLI)
            or getattr(provider, 'review_thread_safe', False) is True)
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
    reviewer_failed = False
    try:
        if not safe or size == 1:
            results = {}
            for i in jobs:
                queued = time.monotonic()
                with _SERIAL:
                    results[i] = invoke(i, queued)
                if on_result:
                    on_result(i, results[i])
            return results
        pending = iter(jobs)
        results = {}
        while True:
            for i in pending:
                futures[pool.submit(copy_context().run, invoke, i, time.monotonic())] = i
                if len(futures) == size:
                    break
            if not futures:
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            # Persist successes before propagating a concurrent provider error.
            for future in sorted(done, key=lambda f: f.exception() is not None):
                i = futures.pop(future)
                reviewer_failed = future.exception() is not None
                results[i] = future.result()
                if on_result:
                    on_result(i, results[i])
        return results
    finally:
        running = [future for future in futures if not future.cancel()]
        if running:
            # An in-flight reviewer can still write metering data. Drain it before
            # releasing the run lock, without admitting further queued chunks.
            wait(running)
            if reviewer_failed and on_result:
                for future in running:
                    if future.exception() is None:
                        on_result(futures[future], future.result())
        metrics['queue_ms'] = sum(t.get('queue_ms', 0) for t in metrics['chunks'])
