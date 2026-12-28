"""Compare typed evidence only. Never execute assertions or infer conditions from prose."""
import ast
import json
import os

from . import recovery
from .contract_gate import test_name


class Blocked(ValueError):
    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__('冻结契约与验收断言冲突')


def parse_tests(path, source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [dict(location=path, unverified=True)]
    rows = []
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith('test_ac_'):
            continue
        row = dict(test_id=fn.name, location=f'{path}:{fn.lineno}', unverified=True)
        rows.append(row)
        try:
            meta = json.loads(ast.get_docstring(fn) or '{}')
        except ValueError:
            continue
        assertions = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        if not isinstance(meta, dict) or len(assertions) != 1 or assertions[0] not in fn.body:
            continue
        expr = assertions[0].test
        if (isinstance(expr, ast.Compare) and len(expr.ops)==1 and isinstance(expr.ops[0], ast.Eq)
                and isinstance(expr.left, ast.Attribute) and expr.left.attr=='status_code'
                and isinstance(expr.comparators[0], ast.Constant)
                and meta.get('given') and meta.get('when')):
            row.update(given=meta['given'], when=meta['when'], inputs=meta.get('inputs', {}),
                       expected_http_status=expr.comparators[0].value, unverified=False,
                       location=f'{path}:{expr.lineno}')
    return rows


def detect_conflicts(policy, baseline):
    rows = baseline.get('assertions', [])
    conflicts = []
    for rule in (policy.get('structured') or {}).get('rules', []):
        for ac in rule['acceptance_criteria']:
            name = test_name(ac['ac_id'])
            for row in rows:
                if row.get('unverified') or row.get('test_id') != name:
                    continue
                condition = [ac['given'], ac['when'], ac.get('inputs', {})]
                if condition != [row.get('given'), row.get('when'), row.get('inputs', {})]:
                    continue
                left, right = ac.get('expected_http_status'), row.get('expected_http_status')
                if left == right or not all(type(n) is int and 100 <= n <= 599 for n in (left, right)):
                    continue
                conflicts.append(dict(lane=rule['workstream'], rule_id=rule['id'], test_id=name,
                    condition=condition, field='expected_http_status', contract_expected=left,
                    test_expected=right, contract_location=rule['id']+'/'+ac['ac_id'],
                    test_location=row.get('location') or name, provisional=row.get('provisional',False), version=policy.get('revision', 1)))
    return conflicts


def preflight(options):
    enabled = options.setdefault('arbitration_enabled',
        os.getenv('WF_CONFLICT_ARBITRATION','1').lower() not in ('0','off','false'))
    if enabled:
        items = detect_conflicts(options['project_policy'], options['baseline'])
        if items:
            raise Blocked([dict(item, acceptance_digest=options['acceptance_digest']) for item in items])


def pending(events, lane):
    for event in reversed(events):
        if event['lane'] == lane and event['kind'] in ('arbitration_open', 'arbitration_decision'):
            if event['kind']=='arbitration_open' or event.get('action')=='request_baseline_revision':
                return event
            return None


def observe(core, run, lane, baseline, revision, attempt, item, *, certain=True):
    history = [e for e in recovery.history(core,run) if e['lane']==lane]
    opened = pending(history, lane)
    if opened:
        return opened
    previous = next((e for e in reversed(history) if e['kind'].startswith('arbitration_')), {})
    if not item:
        if previous.get('kind')=='arbitration_seen':
            recovery.record(core,run,lane,'arbitration_reset',revision,{})
        return None
    key = recovery.digest([baseline, lane, item['rule_id'], item['test_id'], item['condition'],
                           item['field'], item['contract_expected'], item['test_expected']])
    if any(e['kind']=='arbitration_decision' and e['conflict_id']==key for e in history):
        return None
    data = dict(conflict_id=key, acceptance_digest=baseline, attempt_id=attempt,
                evidence=item, reason_code='contract_conflict', status='awaiting_approval',
                actions=['recheck','request_baseline_revision'])
    if not certain:
        if previous.get('kind')!='arbitration_seen' or previous['conflict_id']!=key:
            recovery.record(core,run,lane,'arbitration_seen',revision,data)
            return None
        if previous['attempt_id']==attempt:
            return None
    recovery.record(core,run,lane,'arbitration_open',revision,data)
    return data


def validate(state, opened, body, revision):
    if (not opened or state.get('status')!='awaiting_approval'
            or not body.get('checkpoint') or body['checkpoint']!=state.get('checkpoint_id')
            or body.get('acceptance_digest')!=state['options']['acceptance_digest']
            or body.get('revision')!=revision
            or any(body.get(k)!=opened[k] for k in ('conflict_id','acceptance_digest','revision'))):
        raise ValueError('仲裁检查点、基线或源码版本已变化')
    if body.get('action') not in opened['actions'] or not isinstance(body.get('reason'),str) or not body['reason'].strip():
        raise ValueError('请选择裁决并填写理由')


def save(core, run, opened, body):
    data = dict(conflict_id=opened['conflict_id'], acceptance_digest=opened['acceptance_digest'],
                action=body['action'], reason=body['reason'][:1000], checkpoint=body['checkpoint'],
                evidence=opened['evidence'], reason_code='contract_conflict')
    with core.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("""SELECT data FROM recovery_log WHERE run=? AND kind='arbitration_decision'
            AND json_extract(data,'$.conflict_id')=? AND json_extract(data,'$.acceptance_digest')=?""",
            (run,data['conflict_id'],data['acceptance_digest'])).fetchone()
        if row:
            return json.loads(row[0])
        db.execute("INSERT INTO recovery_log(run,lane,kind,revision,data) VALUES(?,?,?,?,?)",
                   (run,opened['lane'],'arbitration_decision',opened['revision'],json.dumps(data)))
        db.execute("INSERT INTO execution_events(run_id,type,body) VALUES(?,?,?)",
                   (run,'recovery.arbitration_decision',json.dumps(dict(data,lane=opened['lane'],revision=opened['revision']))))
    return data


def source_revision(box):
    return recovery.digest([box.git('rev-parse','HEAD'), box.diff()])


def check_lane(core, state, box):
    from .sandbox import resolve_file
    opts, lane = state['options'], state['lane']
    run, key = state['run_id'], lane['id']
    policy = opts.get('project_policy') or {}
    if not isinstance(policy, dict) or not policy.get('structured'):
        return None
    events = recovery.history(core, run)
    opened = pending(events, key)
    if opened or not opts.get('arbitration_enabled'):
        return opened
    rows = []
    mutable = set(lane['allowed_files']) - set(opts.get('baseline',{}).get('files',{}))
    for name in lane['gate_tests']:
        if name.endswith('.py'):
            path = resolve_file(box.root,name)
            if path.is_file():
                rows.extend(dict(row, provisional=name in mutable)
                            for row in parse_tests(name, path.read_text('utf8')))
    unresolved = [x['location'] for x in rows if x.get('unverified')]
    if unresolved:
        core.emit(run,'arbitration.unverified',dict(lane=key, locations=unresolved))
    matches = [x for x in detect_conflicts(policy, dict(assertions=rows)) if x['lane']==key]
    rev = source_revision(box) if matches else ''
    # A test still owned by the generator needs a second distinct attempt.
    matches.sort(key=lambda item: item['provisional'])
    for item in matches or [None]:
        outcome = observe(core,run,key,opts['acceptance_digest'],rev,str(state['retry_count']),item,
                          certain=not (item and item['provisional']))
        if outcome or (item and item['provisional']):
            return outcome
    return None
