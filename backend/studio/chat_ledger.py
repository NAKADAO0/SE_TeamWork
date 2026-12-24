"""Run-wide SQLite accounting. Only the short admission and settlement steps hold a write lock."""
import json
import math
import unicodedata
from contextlib import closing
from uuid import uuid4

from ..workflow import transaction
from .long_runs import Exhausted

METRICS = ('calls', 'input_tokens', 'output_tokens', 'seconds', 'repairs', 'cost', 'cached_tokens')


class Blocked(Exhausted):
    """Bypass ordinary model retries and use the existing execution pause path."""

    def __init__(self, code, node='', metric=''):
        self.code = code
        super().__init__(dict(reason=code, node=node, metric=metric))


def validate_budget(budget):
    if not isinstance(budget, dict) or budget.keys() - set(METRICS[:-1]) - {'strict_cost'}:
        raise ValueError('未知预算字段')
    for key, val in budget.items():
        if key == 'strict_cost':
            valid = type(val) is bool
        else:
            types = (int, float) if key in ('cost', 'seconds') else (int,)
            valid = type(val) in types and 0 <= val <= 1e16
        if not valid:
            raise ValueError('无效预算 ' + key)


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_model_config(
        run_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, config TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_model_calls(
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL, revision INTEGER NOT NULL,
        node TEXT NOT NULL, profile TEXT NOT NULL, fingerprint TEXT NOT NULL,
        status TEXT NOT NULL, reservation TEXT NOT NULL, actual TEXT, frozen INTEGER DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_calls_by_run ON chat_model_calls(run_id)")


def load(store, rid):
    with closing(store.connect()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_model_config'").fetchone():
            return None
        row = db.execute("SELECT revision,config FROM chat_model_config WHERE run_id=?", (rid,)).fetchone()
        return dict(json.loads(row[1]), revision=row[0]) if row else None


def _empty():
    return {k: 0 for k in METRICS}


def totals(db, rid):
    result = dict(settled=_empty(), reserved=_empty(), unknown=0, estimated=False, nodes={}, frozen=False)
    for node, profile, status, value, frozen in db.execute(
        """SELECT node,profile,status,coalesce(actual,reservation),frozen
           FROM chat_model_calls WHERE run_id=?""", (rid,)
    ):
        usage = json.loads(value)
        bucket = 'settled' if status == 'settled' else 'reserved'
        detail = result['nodes'].setdefault(node, dict(settled=_empty(), reserved=_empty(), estimated=False))
        detail['profile'] = profile
        for key in METRICS:
            detail[bucket][key] += usage.get(key, 0)
            result[bucket][key] += usage.get(key, 0)
        detail['estimated'] |= bool(usage.get('estimated'))
        result['estimated'] |= detail['estimated']
        result['unknown'] += int(status == 'unknown')
        result['frozen'] |= bool(frozen)
    return result


def reserve(store, rid, config, node, route, cap):
    call = uuid4().hex
    with transaction(store) as db:
        revision, = db.execute("SELECT revision FROM chat_model_config WHERE run_id=?", (rid,)).fetchone()
        if revision != config['revision']:
            raise Blocked('route_drift', node)
        usage = totals(db, rid)
        if usage['frozen']:
            raise Blocked('blocked_budget', node, 'overrun')
        for metric, limit in config['budget'].items():
            if metric == 'strict_cost':
                continue
            if usage['settled'][metric] + usage['reserved'][metric] + cap[metric] > limit:
                raise Blocked('blocked_budget', node, metric)
        db.execute("""INSERT INTO chat_model_calls
            (id,run_id,revision,node,profile,fingerprint,status,reservation)
            VALUES(?,?,?,?,?,?,'reserved',?)""",
                   (call, rid, revision, node, route['profile'], route['fingerprint'], json.dumps(cap)))
    return call


def settle(store, call, actual):
    with transaction(store) as db:
        if actual is None:
            db.execute("UPDATE chat_model_calls SET status='unknown' WHERE id=? AND status='reserved'", (call,))
            return
        row = db.execute("SELECT reservation FROM chat_model_calls WHERE id=? AND status!='settled'", (call,)).fetchone()
        if row:
            cap = json.loads(row[0])
            overrun = any(actual[key] > cap[key] for key in METRICS[:-1])
            db.execute("UPDATE chat_model_calls SET status='settled',actual=?,frozen=? WHERE id=?",
                       (json.dumps(actual), int(overrun), call))


def estimate(text):
    wide = sum(unicodedata.east_asian_width(c) in ('W', 'F') for c in text)
    return wide + math.ceil((len(text) - wide) / 3)


def measure(raw, incoming, outgoing, seconds, prices, repair):
    def count(key, fallback):
        v = raw.get(key)
        return v if type(v) is int and v >= 0 else fallback

    prompt = count('prompt_tokens', None)
    completion = count('completion_tokens', None)
    estimated = prompt is None or completion is None
    prompt = incoming if prompt is None else prompt
    completion = outgoing if completion is None else completion
    cached = min(prompt, count('prompt_cache_hit_tokens', 0))
    price = prices.get('input', 0)
    cost = ((prompt - cached) * price + cached * prices.get('cached', price)
            + completion * prices.get('output', 0)) / 1_000_000
    return dict(calls=1, input_tokens=prompt, output_tokens=completion, cached_tokens=cached,
                seconds=seconds, cost=cost, repairs=int(repair), estimated=estimated,
                price_version=prices.get('version'))

