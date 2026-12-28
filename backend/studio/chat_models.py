"""Opt-in project conversation routing. Clients may choose names, never keys, URLs or executables."""
import hashlib
import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from . import research
from ..app.planner.providers import (
    HttpProvider, OpenCodeProvider, AgyProvider, ClaudeCodeProvider, resolve_claude_bin, CodexProvider, resolve_codex_bin, OfflineProvider, ReplayProvider,
    resolve_opencode_bin, resolve_agy_bin, chat_factory,
)
from ..app.planner.models import ProviderError
from ..workflow import transaction
from . import chat_ledger as ledger
from .chat_ledger import Blocked
from .long_runs import Window
from .prompts import VERSION

_active = ContextVar("project_conversation", default=None)
_NAME = re.compile(r"[A-Za-z0-9_@./:-]{1,96}")


def _catalog():
    raw = json.loads(os.getenv('WF_CHAT_PROFILES') or '{}')
    if not isinstance(raw, dict) or any(not _NAME.fullmatch(k) or not isinstance(v, dict) for k, v in raw.items()):
        raise ValueError('服务端模型配置无效')
    return raw


def profiles():
    choices = set(_catalog()) - {'environment'}
    if resolve_codex_bin():
        choices.add("codex")
    if resolve_claude_bin():
        choices.add("claude")
    if resolve_agy_bin():
        choices.add("agy")
    return ['environment', *sorted(choices)]


def _route(profile, selector=''):
    if profile == 'environment' or (profile in ('agy', 'claude', 'codex') and profile not in _catalog()):
        env_provider = os.getenv('LLM_PROVIDER', '').strip().lower() if profile == 'environment' else profile
        native = env_provider in ('opencode', 'agy')
        if env_provider == 'codex':
            item = dict(executor='native', model=os.getenv('CODEX_MODEL') or '', endpoint='',
                        binary=os.getenv('CODEX_BIN') or 'codex',
                        isolated=os.getenv('WF_CHAT_NATIVE_ISOLATED', '1') == '1',
                        timeout=int(os.getenv('CODEX_TIMEOUT') or 480),
                        max_tokens=int(os.getenv('PM_MAX_TOKENS') or 8192))
        elif env_provider in ('claude', 'claude-code'):
            item = dict(executor='native', model=os.getenv('CLAUDE_MODEL') or '', endpoint='',
                        binary=os.getenv('CLAUDE_BIN') or 'claude',
                        isolated=os.getenv('WF_CHAT_NATIVE_ISOLATED', '1') == '1',
                        timeout=int(os.getenv('CLAUDE_TIMEOUT') or 360),
                        max_tokens=int(os.getenv('PM_MAX_TOKENS') or 8192))
        elif env_provider == 'agy':
            model = os.getenv('AGY_MODEL') or ''
            model = os.getenv('STUDIO_MODEL_' + selector.upper().replace('-', '_')) or model
            item = dict(executor='native', model=model, endpoint='',
                        binary=os.getenv('AGY_BIN') or 'agy',
                        isolated=os.getenv('WF_CHAT_NATIVE_ISOLATED', '1') == '1',
                        timeout=int(os.getenv('AGY_TIMEOUT') or 240),
                        max_tokens=int(os.getenv('PM_MAX_TOKENS') or 8192))
        else:
            model = (os.getenv('OPENCODE_MODEL') if native else '') or os.getenv('PM_MODEL', '')
            model = os.getenv('STUDIO_MODEL_' + selector.upper().replace('-', '_')) or model
            item = dict(executor='native' if native else 'managed', model=model,
                        endpoint=os.getenv('OPENCODE_BASE_URL' if native else 'PM_BASE_URL', ''),
                        binary=os.getenv('OPENCODE_BIN') or 'opencode',
                        isolated=os.getenv('WF_CHAT_NATIVE_ISOLATED') == '1',
                        timeout=int(os.getenv('OPENCODE_TIMEOUT' if native else 'PM_TIMEOUT') or 180),
                        max_tokens=int(os.getenv('PM_MAX_TOKENS') or 8192))
    else:
        item = _catalog().get(profile)
        if not item or not item.get('model'):
            raise ValueError('未登记的模型配置')
    endpoint = item.get('endpoint', '')
    parsed = urlsplit(endpoint)
    if endpoint and (parsed.scheme not in ('http', 'https') or not parsed.hostname
                     or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError('模型地址无效')
    executor = item.get('executor', 'managed')
    if executor not in ('managed', 'native'):
        raise ValueError('执行器无效')
    prices = item.get('prices', {})
    if not isinstance(prices, dict) or any(type(v) not in (float, int) or not 0 <= v <= 1e12
                                          for k, v in prices.items() if k != 'version'):
        raise ValueError('模型价格无效')
    for key in ('max_tokens', 'timeout'):
        if key in item and (type(item[key]) is not int or item[key] < 1):
            raise ValueError('模型上限无效')
    spec = dict(profile=profile, executor=executor, endpoint=endpoint, model=item.get('model'),
                binary=item.get('binary', 'opencode'), isolated=item.get('isolated') is True,
                timeout=item.get('timeout', 180), max_tokens=item.get('max_tokens', 8192),
                prices=prices, version=item.get('version', '1'), prompts=VERSION)
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    return dict(spec, fingerprint=digest, key_env=item.get('key_env', 'PM_API_KEY'))


def validate(config):
    if not isinstance(config, dict) or config.keys() - {'budget', 'routes'}:
        raise ValueError('仅可配置 budget 和 routes')
    limits, routes = config.get('budget', {}), config.get('routes', {})
    ledger.validate_budget(limits)
    if not isinstance(routes, dict) or any(not isinstance(k, str) or not _NAME.fullmatch(k)
                                          or not isinstance(v, str) for k, v in routes.items()):
        raise ValueError('节点模型配置无效')
    routes = dict(routes)
    routes.setdefault('default', os.getenv('WF_CHAT_DEFAULT') or 'environment')
    for name in set(routes.values()):
        _route(name)
    return dict(budget=limits, routes=routes)


def ready(config):
    name = (config.get('routes') or {}).get('default') or os.getenv('WF_CHAT_DEFAULT')
    return bool(name and name != 'environment' and name in profiles())


def _bindings(routes):
    result = {k: _route(v, k)['fingerprint'] for k, v in routes.items()}
    if routes['default'] == 'environment':
        for name in os.environ:
            if name.startswith('STUDIO_MODEL_'):
                node = name[len('STUDIO_MODEL_'):].lower()
                result.setdefault(node, _route('environment', node)['fingerprint'])
    return result


def configure(store, rid, config):
    config = validate(config)
    config['fingerprints'] = _bindings(config['routes'])
    with transaction(store) as db:
        ledger.initialize(db)
        if db.execute("SELECT 1 FROM chat_model_calls WHERE run_id=? AND status='reserved'", (rid,)).fetchone():
            raise ValueError('模型请求仍在执行中')
        db.execute("""INSERT INTO chat_model_config VALUES (?,1,?)
                      ON CONFLICT(run_id) DO UPDATE SET config=excluded.config, revision=revision+1""",
                   (rid, json.dumps(config)))
    return summary(store, rid)


def inherit(db, parent, child):
    """The iteration API creates a fresh Run. Carry forward configured policy, never secrets."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_model_config'").fetchone():
        db.execute("""INSERT INTO chat_model_config(run_id,revision,config)
                      SELECT ?,1,config FROM chat_model_config WHERE run_id=?""", (child, parent))


def summary(store, rid):
    with transaction(store) as db:
        ledger.initialize(db)
        usage = ledger.totals(db, rid)
        row = db.execute("SELECT revision,config FROM chat_model_config WHERE run_id=?", (rid,)).fetchone()
    config = json.loads(row[1]) if row else dict(budget={}, routes={}, fingerprints={})
    return dict(**config, **usage, profiles=profiles(), revision=row[0] if row else 0, enabled=bool(row))


@contextmanager
def scope(store, rid):
    config = ledger.load(store, rid)
    token = _active.set((store, rid, config) if config else None)
    enabled = research.settings(store,rid)
    search_token = research.current.set(enabled)
    factory = chat_factory.set(provider if config or enabled else None)
    try:
        yield
    finally:
        research.current.reset(search_token)
        chat_factory.reset(factory)
        _active.reset(token)


def _resolve(config, node, selector):
    routes = config['routes']
    group = node.split('.', 1)[0]
    key = next((k for k in (node, selector, group) if k in routes), 'default')
    selected = selector or node
    try:
        route = _route(routes[key], selected if key == 'default' else key)
    except ValueError:
        raise Blocked('route_drift', node) from None
    fingerprints = config['fingerprints']
    expected = fingerprints.get(selected.lower().replace('-', '_'), fingerprints[key]) if key == 'default' else fingerprints[key]
    if route['fingerprint'] != expected:
        raise Blocked('route_drift', node)
    return route


def _is_agy_binary(binary: str) -> bool:
    name = os.path.basename(str(binary or '')).lower()
    return name in ('agy', 'agy.exe', 'agy.cmd')


def _build(route, factory):
    if route['executor'] == 'native':
        binary = route.get('binary', '')
        if os.path.basename(binary).lower() in ('codex', 'codex.exe', 'codex.cmd') or (
                os.getenv('CODEX_BIN') and binary == os.getenv('CODEX_BIN')):
            executable = resolve_codex_bin(binary)
            if not route['isolated'] or not executable:
                raise Blocked('profile_unavailable')
            return CodexProvider(route['model'], executable, route['timeout'], os.getenv('CODEX_EFFORT', 'low'))
        if os.path.basename(binary).lower() in ('claude', 'claude.exe', 'claude.cmd') or (
                os.getenv('CLAUDE_BIN') and binary == os.getenv('CLAUDE_BIN')):
            executable = resolve_claude_bin(binary)
            if not route['isolated'] or not executable:
                raise Blocked('profile_unavailable')
            return ClaudeCodeProvider(route['model'], executable, route['timeout'], os.getenv('CLAUDE_EFFORT', ''))
        if _is_agy_binary(route.get('binary', '')):
            if not route['isolated'] or not resolve_agy_bin(route['binary']):
                raise Blocked('profile_unavailable')
            return AgyProvider(route['model'], route['binary'], route['timeout'], effort=os.getenv('AGY_EFFORT', ''))
        if not route['isolated'] or not (route['endpoint'] or resolve_opencode_bin(route['binary'])):
            raise Blocked('profile_unavailable')
        return OpenCodeProvider(route['model'], route['endpoint'], route['binary'], route['timeout'])
    if route['profile'] == 'environment':
        client = (factory or HttpProvider.from_env)()
        if route['model']:
            client.model = route['model']
        return client
    key = os.getenv(route['key_env'])
    if not route['endpoint'] or not key:
        raise Blocked('profile_unavailable')
    return HttpProvider(route['endpoint'], key, route['model'], route['timeout'], route['max_tokens'])


def provider(node, injected=None, *, selector='', factory=None, repair=False):
    from .execution_limits import active, Resilient
    from . import model_slots
    if isinstance(injected, (Resilient, model_slots.Client)):
        return injected
    backend = _provider(node, injected, selector, factory, repair)
    if research.current.get() and not isinstance(backend, (Metered, OfflineProvider, ReplayProvider, research.Enriched)):
        backend = research.Enriched(backend, "repair" if repair else node)
    limits = active.get()
    if limits:
        return Resilient(backend, limits, node)
    return model_slots.Client(backend, node) if model_slots.active.get() else backend


def _provider(node, injected, selector, factory, repair):
    context = _active.get()
    if not context:
        return injected or (factory or HttpProvider.from_env)()
    if isinstance(injected, (OfflineProvider, ReplayProvider, Metered)):
        return injected
    return Metered(context, node, selector, injected, factory, repair)


class Metered:
    def __init__(self, context, node, selector, injected, factory, repair):
        self.store, self.rid, self.config = context
        self.node, self.selector = node, selector
        self.window = injected if isinstance(injected, Window) else None
        if self.window:
            injected = self.window.provider
        route = _resolve(self.config, node, selector)
        if isinstance(injected, (HttpProvider, OpenCodeProvider, AgyProvider, ClaudeCodeProvider, CodexProvider)):
            injected = None
        self.backend = injected or _build(route, factory)
        self.name = getattr(self.backend, 'name', 'live_llm')
        self.model = route['model']
        self.max_tokens = route['max_tokens']
        self.last_usage = None
        self.repair = repair or node == 'repair'

    def complete(self, messages, **kwargs):
        messages = research.augment(messages, 'repair' if self.repair else self.node)
        route = _resolve(self.config, self.node, self.selector)
        budget = self.config['budget']
        prices = route['prices']
        priced = 'cost' in budget or budget.get('strict_cost')
        if priced and (route['executor'] != 'managed' or not {'input','output','version'} <= prices.keys()):
            raise Blocked('blocked_budget', self.node, 'unbounded_cost')
        text = json.dumps(messages, ensure_ascii=False)
        upper = len(text.encode()) + 16 * len(messages)
        output = min(self.max_tokens, route['max_tokens'])
        # Codex exec does not receive the HTTP max_tokens setting. Reserve a
        # separate conservative allowance before invoking this unbounded CLI.
        # Actual metering, overrun holds and aggregate admission remain intact.
        if isinstance(self.backend, CodexProvider):
            output = max(output, int(os.getenv('STUDIO_CODEX_OUTPUT_RESERVE', '32768')))
        timeout = route['timeout']
        if isinstance(self.backend, HttpProvider):
            self.backend.max_tokens = output
            kwargs.setdefault('json_object', True)
        elif isinstance(self.backend, (OpenCodeProvider, AgyProvider, ClaudeCodeProvider, CodexProvider)):
            kwargs.pop('json_object', None)
        if self.window:
            self.window.reserve('calls')
        bound = dict(prices, input=max(prices.get('input', 0), prices.get('cached', 0)))
        cap = ledger.measure({}, upper, output, timeout, bound, self.repair)
        call = ledger.reserve(self.store, self.rid, self.config, self.node, route, cap)
        started = time.monotonic()
        response = None
        self.last_usage = None
        try:
            response = self.backend.complete(messages, **kwargs)
            return response
        finally:
            raw = getattr(self.backend, 'last_usage', None)
            self.last_usage = raw if isinstance(raw, dict) else None
            actual = ledger.measure(self.last_usage or {}, ledger.estimate(text),
                                    ledger.estimate(response or ''), time.monotonic()-started,
                                    prices, self.repair)
            if actual['estimated'] and (response is None or priced):
                actual = None
            ledger.settle(self.store, call, actual)
            self.repair = True

