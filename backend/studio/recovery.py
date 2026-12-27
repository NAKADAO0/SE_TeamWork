"""Sandbox-only scheduling. Readiness and UI share a single dependency calculation."""
import hashlib
import json
import re
import time
from datetime import datetime, timedelta

from .codegen.policy import compact_policy_for_prompt
from .iterations import ask


def schedule(state, deps):
    lanes = state['lanes']
    waves = state['plan']['workstreams']
    from .long_runs import current
    stage = current(state)
    eligible = set(stage['lanes']) if stage else set(deps)
    merged = {k for k,v in lanes.items() if v['status']=='merged'}
    blocked = {k for k,v in lanes.items() if v['status']=='awaiting_approval'}
    from .file_scopes import scopes, conflict
    ranges = scopes(state["plan"])
    reserved = {key: ranges[key] for key in blocked if key in ranges}
    waits, ready = {}, []
    for w in waves:
        key = w['id']
        if key in merged:
            continue
        files = ranges[key]
        conflicts = [owner for owner, paths in reserved.items() if conflict(paths, files)]
        if key in blocked:
            waits[key] = dict(reason=lanes[key].get('supervisor_wait') or '等待接管', owners=[key])
        elif key not in eligible:
            waits[key] = dict(reason='等待里程碑', owners=[])
        elif deps[key]-merged:
            waits[key] = dict(reason='等待依赖', owners=sorted(deps[key]-merged))
        elif conflicts:
            waits[key] = dict(reason='共享文件', owners=conflicts)
        else:
            ready.append(w)
            reserved[key] = files
    return ready, waits



def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_log(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL, lane TEXT NOT NULL,
        kind TEXT NOT NULL, revision TEXT NOT NULL, data TEXT NOT NULL,
        created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS recovery_run ON recovery_log(run,lane,seq)")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_decision ON recovery_log(run,lane,revision)
                  WHERE kind='decision'""")


    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS arbitration_unique ON recovery_log(
        run,json_extract(data,'$.conflict_id'),json_extract(data,'$.acceptance_digest'))
        WHERE kind='arbitration_decision'""")


def record(core,run,lane,kind,revision,data,*,db=None):
    if db is None:
        with core.db() as connection:
            return record(core,run,lane,kind,revision,data,db=connection)
    obj=dict(lane=lane,kind=kind,revision=revision,**data)
    db.execute('INSERT INTO recovery_log(run,lane,kind,revision,data) VALUES(?,?,?,?,?)',
               (run,lane,kind,revision,json.dumps(data,ensure_ascii=False)))
    db.execute('INSERT INTO execution_events(run_id,type,body) VALUES(?,?,?)',
               (run,'recovery.'+kind,json.dumps(obj,ensure_ascii=False)))


def history(core,run):
    with core.db() as db:
        rows=db.execute('SELECT seq,lane,kind,revision,data,created FROM recovery_log WHERE run=? ORDER BY seq',(run,)).fetchall()
    return [dict(seq=n,lane=l,kind=k,revision=v,created=t,**json.loads(d)) for n,l,k,v,d,t in rows]


_RESET = re.compile(
    r"try again at\s+(?:(?P<month>[a-z]+)\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+"
    r"(?P<year>\d{4})\s+)?(?P<hour>1[012]|0?[1-9]):(?P<minute>[0-5]\d)\s*(?P<period>AM|PM)\.?\s*$",
    re.I)
_MONTHS = {label: i for i, name in enumerate(
    "january february march april may june july august september october november december".split(), 1)
    for label in (name, name[:3])}


def quota_window(error, created):
    """Codex prints host-local time. Anchor to the failure, never to the latest poll."""
    if not created or not error or "codex cli" not in error.lower() or "hit your usage limit" not in error.lower():
        return None
    match = _RESET.search(error)
    if not match:
        return None
    try:
        start = datetime.fromisoformat(created).astimezone()
        local = start.replace(tzinfo=None, second=0, microsecond=0)
        due = local.replace(hour=int(match["hour"]) % 12 + 12 * (match["period"].upper() == "PM"),
                            minute=int(match["minute"]))
        if match["month"]:
            month = _MONTHS.get(match["month"].lower())
            if not month:
                return None
            due = due.replace(year=int(match["year"]), month=month, day=int(match["day"]))
            if due < local:
                return None
        elif due < local:
            due += timedelta(days=1)
        retry = (due + timedelta(minutes=1)).astimezone()
        expires = (retry if match["month"] else start) + timedelta(days=1)
    except (ValueError, OverflowError, OSError):
        return None
    return retry, expires


def provider_wait(state, error):
    """Only failed provider calls on enrolled runs can schedule their own retry."""
    if not (state.get("auto_supervise") and state.get("turbo") and state.get("coordinated")
            and state.get("executions") and not state.get("pause_requested")
            and state.get("step_remaining") is None and not state.get("baseline_revision")):
        return None
    node = state["executions"][-1]
    if (node.get("status") != "failed" or node.get("stage_id") != state["stage"]
            or node.get("error") != error):
        return None
    window = quota_window(error, node.get("ended_at"))
    if not window:
        return None
    retry, expires = window
    # An undated clock repeated just after a probe must not roll over into
    # another day of waiting for the same operation.
    reset = _RESET.search(error)
    stamp = retry.isoformat() if reset["month"] else retry.strftime("%H:%M")
    key = digest([state["stage"], node["key"], stamp])
    if any(item.get("quota_key") == key for item in state.get("supervisor_actions", [])):
        return None
    return dict(category="quota", provider="codex", key=key, stage=state["stage"], node=node["node_id"],
                execution_id=node["id"], retry_at=retry.isoformat(), expires_at=expires.isoformat())


def classify(message):
    msg=str(message).lower()
    if re.search(r"\binsufficient_balance\b", msg, re.ASCII):
        return "billing", "配置"
    for category,owner,markers in [
        ('high_risk','人工复核',['高风险审查退回','高风险操作等待用户审批']),
        ('quota','等待模型额度恢复',['usage limit', 'quota exceeded']),
        ('output_limit','拆分生成',['finish_reason=length','输出被截断','maximum output tokens']),
        ('billing','配置',['http 402','insufficient account balance']),
        ('repair_exhausted','等待新证据',['相同输入的重写已被拒绝']),
        ('transient','重试',['enotfound','eai_again','getaddrinfo failed','temporary failure in name resolution',
                            'name or service not known','econnreset','econnrefused','etimedout',
                            "can't reach the api server",'connection refused','network is unreachable',
                            'connection aborted','rate limit exceeded','too many requests','http 500']),
        ('workspace_changed','人工复核',['工作区已变化','调试期间原文件已变化','stale candidate']),
        ('environment','环境',['not found at','playwright install','no module named','command not found','未找到','找不到指定','pytest: error:']),
        ('review_transport','审查',['独立审查连接重试耗尽']),
        ('transient','重试',['remote end closed connection','connection reset','http 504','timeout','timed out','超时','http 429','http 503','http 502']),
        ('test','QA',['error collecting','fixture not found','测试用例错误','测试本身']),
        ('contract','架构',['契约冲突','契约不一致','合并冲突','merge conflict']),
        ('code','DEV',['assert','error cs','syntaxerror','failed','缺少泳道文件','编译失败','未按当前 l2 任务生成文件','覆盖率',
                       'py-sec-','py-impl-','py-pep8-','py-qa-','cs5-','cs-smoke-','proj-sec-','proj-state-',
                       '命中禁止模式','禁止通过字符串拼接','validation error for codeoutput','生成文件清单不匹配']),
    ]:
        if any(x in msg for x in markers):
            return category,owner
    return 'unknown','接管'


def contract(state):
    lane=state['lane']
    raw_policy = state['options'].get('project_policy', 1)
    return dict(tasks=lane['tasks'],files=sorted(lane['allowed_files']),tests=lane['gate_tests'],
                api=digest(state['design'].get('api_contracts',[])),
                workflow=state['options'].get('flow',{}).get('digest'),
                checks=['scope','review','integration'],
                policy=compact_policy_for_prompt(raw_policy, lane.get('allowed_files')),
                acceptance=state['options'].get('flow',{}).get('lanes',{}).get(lane['id'],{}).get(
                    'policy',dict(tier='deterministic')))


def review_chunk(core, run, lane, revision, index, prompt, payload, on_usage):
    """Retry only the interrupted request, never a valid verdict or the generator."""
    for attempt in range(3):
        try:
            from .review_cache import isolated
            return ask(isolated(core.provider), prompt, payload, on_usage)
        except Exception as exc:
            if classify(exc)[0] != 'transient':
                raise
            record(core, run, lane, 'review_transport', revision,
                   dict(chunk=index, attempt=attempt + 1, exhausted=attempt == 2))
            if attempt == 2:
                raise ValueError('独立审查连接重试耗尽，请保留源码并重新审查') from exc
            time.sleep(2 ** attempt)


def review_inputs(state, root):
    """A verification lane can have an empty diff because QA ran before DEV."""
    from .sandbox import resolve_file
    lane = state["lane"]
    if not state["design"].get("engineering_v2"):
        return {}
    paths = {p for task in lane["tasks"] for p in task.get("test_files", [])}
    spec = state["design"]["engineering_v2"]
    frozen = state["options"].get("baseline",{}).get("files",{})
    owners = {task.get("component_id") for task in lane["tasks"]}
    paths.update(c["spec"] for c in spec.get("scenarios",[]) if c["spec"] in frozen
                 and owners.intersection(c["targets"]))
    if not lane["allowed_files"]:
        paths.update(p for task in lane["tasks"] for p in task.get("target_files", []))
    return {p: resolve_file(root,p).read_text("utf8") for p in sorted(paths)}


def repairable_review(reviews, enabled):
    rejected = [r for r in reviews if not r["passed"]]
    return bool(enabled and rejected and all(r.get("owner")=="DEV" for r in rejected))


def review(core,state,changes,tests):
    from uuid import uuid4
    started = time.monotonic()
    metrics = dict(run_id=state['run_id'], lane=state['lane']['id'], revision=None,
                   attempt_id=uuid4().hex, total=0, hits=0, misses=0, queue_ms=0,
                   failed=True, chunks=[])
    try:
        result = _review(core,state,changes,tests,metrics)
        metrics['failed'] = False
        return result
    finally:
        metrics['wall_ms'] = round((time.monotonic()-started)*1000, 3)
        core.emit(state['run_id'], 'review.metrics', metrics)


DESTRUCTIVE = re.compile(r'(?i)\b(drop\s+(table|database)|truncate\s+table|delete\s+from\s+\w+\s*;|remove-item\s+-recurse\b)')


def static_gate(state, changes):
    spec = contract(state)
    if not spec['tasks'] or any(d['file_path'] not in spec['files'] for d in changes):
        return True
    return spec['acceptance']['tier'] != 'deterministic' or any(
        DESTRUCTIVE.search('\n'.join(d['after_lines'])) for d in changes)


def _review(core,state,changes,tests,metrics):
    turbo = state['options'].get('turbo')
    from . import review_cache as cache, chat_models
    run, lane=state['run_id'],state['lane']['id']
    spec=contract(state)
    version=digest(spec)
    revision=digest([version,changes,tests['parent']])
    metrics['revision'] = revision
    if not spec['tasks']:
        raise ValueError('缺少任务契约')
    if any(d['file_path'] not in spec['files'] for d in changes):
        raise ValueError('修改超出任务契约')

    static_findings=[]
    policy=spec['acceptance']
    if policy['tier']=='high':
        static_findings.append('高风险 · '+policy['criterion']+' · 灰度与回滚：'+policy['rollback'])
    if policy['tier']=='explore':
        if not any(d['file_path']==policy['demo'] and any(line.strip() for line in d['after_lines']) for d in changes):
            raise ValueError('缺少必需演示文件')
        static_findings.append('探索转正需审批 · '+policy['demo']+' · '+policy['criterion'])
    chunks=[]
    for d in changes:
        code='\n'.join(d['after_lines'])
        if DESTRUCTIVE.search(code):
            static_findings.append(d['file_path']+' 存在批量删除操作')
        for start,fragment in cache.fragments(d['file_path'],code):
            chunks.append(dict(path=d['file_path'], status=d['status'], offset=start, total_chars=len(code),
                               continues=start + len(fragment) < len(code), code=fragment))
    findings=list(static_findings)
    shared = {key: state.get('context', {}).get(key, '') for key in
              ('available_signatures', 'directory_tree')}
    shared['changed_files'] = [d['file_path'] for d in changes]
    if tests.get('inputs'):
        shared['readonly_files'] = tests['inputs']
        shared['verification'] = 'readonly_files 是独立 QA 冻结的验收输入，场景 JSON 按实际操作顺序执行。请逐步对照交互和响应审核，不能额外假设未声明的行为。'
        shared['scenarios'] = [c for c in state['design']['engineering_v2']['scenarios']
                               if c['spec'] in tests['inputs']]
    shared['stack'] = state['design'].get('target_stack', {})
    if state.get('options', {}).get('baseline', {}).get('cases'):
        shared['qa_cases'] = state['options']['baseline']['cases']
        shared['frozen_contract'] = state['options']['baseline']['contract']
    all_history = history(core,run)
    # Only explicitly frozen read-only lanes can omit the independent verdict.
    frozen = state.get('options', {}).get('baseline', {}).get('files') or {}
    frozen_qa = bool(spec['tests']) and set(spec['tests']).issubset(frozen)
    if (not changes and not static_findings and not spec['files']
            and (state.get('design', {}).get('engineering_v2') or frozen_qa)):
        review_key = digest([revision, shared, 'review-deterministic-empty'])
        reviews = [dict(
            passed=True,
            risk='normal',
            owner='QA',
            rule_ids=[],
            deterministic=True,
            reason='纯冻结验证工作包无源码变更，已通过 Layer 0 冻结基线校验，跳过空 Diff 模型审查',
        )]
        evidence = dict(
            contract=spec, contract_hash=version, diff_hash=digest(changes),
            review_key=review_key, reused_from=None, files=[], reviews=reviews,
            risks=[], static_risks=[], rule_ids=[], parent=tests['parent'],
            outcome='reviewed',
        )
        record(core, run, lane, 'review', revision, evidence)
        return revision
    prompt = ('你是独立只读 Code Review Agent。对照冻结契约和本段代码检查功能、安全、测试绕过及高风险写入。'
                '遵循 contract.policy。仅在有具体证据时阻断，分片外的定义不能假定缺失。'
                '通用约束：(1) 退回必须引用 contract.policy 中真实存在的条款编号（填入 rule_ids 数组）及具体代码位置；'
                '(2) 若 shared.readonly_files 存在冻结验收场景，交互元素 ID、操作顺序与断言文案以冻结场景为唯一事实依据，'
                '禁止提出与冻结场景冲突的要求；'
                '(3) 只能依据当前分片 change.code 中实际存在的代码证据作出阻断，严禁仅凭推测或历史问题退回；'
                '(4) 严禁要求回退到需求分析或设计流程，仅在本流程内给出可执行的本泳道修改与复验步骤；'
                '(5) 若 change.continues 为 true 或为截断分片，仅检查本分片可见代码是否有明确缺陷，严禁以“分片截断/缺少剩余分片/证据不足”为由判 passed=false 或 SCOPE 退回；分片末尾若恰好切断字符串/模板字符串/括号/语句，严禁误判为语法错误；'
                '(6) 若任务契约自身同时要求了同一目录的别名文件（如 repo_layout 的 style.css 与 strict_contract 的 styles.css），二者并存不得仅因文件别名冲突判 SCOPE 退回。'
                '输出 JSON {"passed":true,"risk":"normal|high","rule_ids":["RULE-ID"],"reason":"依据含条款和位置","suggestion":"修改建议","retest":"如何复验","owner":"DEV|QA|架构"}。')
    provider = chat_models.provider('review', core.provider)
    reviewer = cache.identity(provider)
    acceptance = state['options'].get('acceptance_digest')
    # Legacy whole-review mode carries the previous rejection into a revised draft.
    # Keep history out of the P0 per-chunk cache and bind it to the same contract and base.
    optimize = cache.enabled() and bool(getattr(provider, 'model', '') or
                                       getattr(cache.underlying(provider), 'bin_path', ''))
    if not optimize:
        previous = next((e for e in reversed(all_history)
                         if e['lane'] == lane and e['kind'] == 'review'
                         and e.get('parent') == tests['parent'] and e.get('contract_hash') == version
                         and e.get('revision') != revision), None)
        if previous and previous.get('outcome') == 'rejected':
            shared['prior_review_summary'] = [
                dict(file=item.get('file'), reason=str(item.get('reason', ''))[:300])
                for item in previous['reviews'] if not item.get('passed')][:6]
    review_key = digest([revision, shared,
                         'review-v6', reviewer, prompt, acceptance])
    prior = None if optimize else next((e for e in reversed(all_history)
                  if e['lane'] == lane and e['kind'] == 'review'
                  and e.get('review_key') == review_key), None)
    cached = cache.index(all_history, lane) if optimize and (turbo or not static_findings) else {}
    deps = cache.dependencies(changes, tests['parent'], shared, turbo)
    payloads = [cache.focused(spec, shared, c, state['options'].get('project_policy', 1)) if turbo and c else dict(contract=spec, change=c, planned_tests=spec['tests'], shared=shared)
                for c in chunks or [None]]
    keys = [cache.chunk_key(p, reviewer, prompt, acceptance, deps.get((p['change'] or {}).get('path')))
            for p in payloads]
    resumable = optimize and (turbo or not static_findings) and state['options'].get('recovery')
    if resumable:
        partial = cache.saved(core, run, {'verified-review:' + key for key in keys})
        for key in keys:
            row = partial.get('verified-review:' + key)
            if row and row.get('risk') in (('normal','high') if turbo else ('normal',)) and row.get('passed') is True:
                cached.setdefault(key, (None, row))
    jobs = [i for i,k in enumerate(keys) if not prior and k not in cached]
    metrics.update(total=len(keys), hits=len(keys)-len(jobs), misses=len(jobs),
                   chunks=[dict(index=i, hit=i not in jobs) for i in range(len(keys))])
    usage = [[] for _ in keys]
    def request(i):
        row = review_chunk(core, run, lane, revision, i, prompt, payloads[i], usage[i].append)
        if (resumable and isinstance(row, dict) and row.get('passed') is True
                and row.get('risk') in (('normal','high') if turbo else ('normal',)) and isinstance(row.get('reason'), str) and row['reason'].strip()):
            cache.save(core, run, 'verified-review:' + keys[i], row)
        return row
    try:
        results = cache.execute(provider, jobs, metrics, request)
    finally:
        for entries in usage:
            for u in entries:
                core.emit(run,'model.usage',dict(node='independent_review',lane=lane,usage=u))
    reviews = []
    for index, chunk in enumerate(chunks or [None]):
        source = None
        if prior:
            source, data = prior['seq'], prior['reviews'][index]
        elif keys[index] in cached:
            source, data = cached[keys[index]]
        else:
            data = results[index]
        if not isinstance(data,dict) or type(data.get('passed')) is not bool or data.get('risk') not in ('normal','high') or not str(data.get('reason') or '').strip():
            raise ValueError('独立审查结果无效')
        data = dict(data, chunk_key=keys[index], source_seq=source, index=index)
        raw_rule_ids = data.get('rule_ids')
        if isinstance(raw_rule_ids, list):
            data = dict(data, rule_ids=[str(x).strip() for x in raw_rule_ids if str(x).strip()][:10])
        if chunk:
            data = dict(data, file=chunk['path'], offset=chunk['offset'])
        reviews.append(data)
        if data['risk']=='high':
            findings.append(str(data['reason'])[:600])
    failed=next((r for r in reviews if not r['passed']),None)
    rule_ids=sorted({rid for r in reviews if not r['passed'] for rid in (r.get('rule_ids') or [])})
    requires_approval = static_findings if turbo else findings
    evidence=dict(contract=spec,contract_hash=version,diff_hash=digest(changes),
                  review_key=review_key, reused_from=prior['seq'] if prior else None,
                  files=[d['file_path'] for d in changes],reviews=reviews,risks=findings,
                  static_risks=static_findings,rule_ids=rule_ids,
                  parent=tests['parent'],
                  outcome='rejected' if failed else 'approval' if requires_approval else 'reviewed')
    if not failed and findings and not requires_approval:
        evidence['decision_by']='policy'
    record(core,run,lane,'review',revision,evidence)
    if failed:
        details = []
        for item in reviews:
            if not item['passed']:
                tags = ('[' + ','.join(item['rule_ids']) + '] ') if item.get('rule_ids') else ''
                details.append(tags + ' · '.join(str(item[k])[:800] for k in
                               ('owner','reason','suggestion','retest') if item.get(k)))
        category = {'DEV':'failed','QA':'测试用例错误','架构':'契约冲突'}
        label = '高风险审查退回' if findings else category.get(failed.get('owner'), '审查未通过')
        allow_dev_retry = bool(state['options'].get('turbo') or state['options'].get('milestones') or (
            state['design'].get('engineering_v2') and state['options'].get('recovery')
        ))
        if not static_findings and repairable_review(reviews, allow_dev_retry):
            label = 'failed 独立审核退回实现，修正后必须重新审查'
        raise ValueError(label + ' ' + '\n'.join(details)[:12000])
    if requires_approval:
        decision=next((x for x in reversed(all_history) if x['lane']==lane and
                       x['kind']=='decision' and x['revision']==revision),None)
        if not decision or not decision['approved']:
            raise ValueError('高风险操作等待用户审批或已退回')
    return revision

def rejected_files(core, state, box, allowed):
    """Only rework files cited by the independent review of this exact draft."""
    if not state.get('feedback') or state.get('test_summary', {}).get('category') != 'code':
        return []
    latest = next((row for row in reversed(history(core, state['run_id']))
                   if row['kind'] == 'review' and row['lane'] == state['lane']['id']), None)
    if not latest or latest['outcome'] != 'rejected':
        return []
    if (latest['parent'] != box.git('rev-parse', 'HEAD')
            or latest['diff_hash'] != digest(box.diff())
            or latest['contract_hash'] != digest(contract(state))):
        return []
    issues = [r for r in latest['reviews'] if not r['passed']]
    static_risks = latest.get('static_risks')
    if static_risks is None:
        has_static = any(r.get('risk') != 'normal' for r in issues)
    else:
        has_static = bool(static_risks)
    if not issues or has_static or any(r.get('owner') != 'DEV' or r.get('file') not in allowed for r in issues):
        return []
    return sorted({r['file'] for r in issues})


def verified_commit(core,state,sandbox,revision,summary):
    run, lane=state['run_id'],state['lane']['id']
    if not revision or summary.get('exit_code')!=0 or not (summary.get('passed') or
            summary.get('verification') in ('file_scope','compile_only') and summary.get('checked_files')):
        raise ValueError('缺少测试或审查证据')
    parent=sandbox.git('rev-parse','HEAD')
    if digest([digest(contract(state)),sandbox.diff(),parent])!=revision:
        raise ValueError('审查后代码或契约发生变化，必须复验')
    record(core,run,lane,'precommit',revision,dict(parent=parent,tests=summary))
    sha=sandbox.commit('Verified workstream '+lane+' ['+revision+']')
    record(core,run,lane,'verified',revision,dict(commit=sha,rollback=parent,
           tests={k:summary.get(k) for k in ('exit_code','verification','passed','failed','coverage','checked_files')},
           pending_integration=True))
    return sha


def validate_decision(core,run,lane,revision):
    current=core.read(run)
    if current.get('status')!='awaiting_approval':
        raise ValueError('当前未等待审批')
    worker=core.worker.get_state(core.config(run,lane)).values
    reviews=[x for x in history(core,run) if x['lane']==lane and x['kind']=='review']
    if not worker or not reviews or reviews[-1]['outcome']!='approval' or reviews[-1]['revision']!=revision:
        raise ValueError('审批版本已失效')
    box=core.workspace(run).worktree(lane)
    if digest([digest(contract(worker)),box.diff(),box.git('rev-parse','HEAD')])!=revision:
        raise ValueError('文件已经改变，请重新审查')
    return worker


def decide(core,run,lane,revision,approved):
    worker = validate_decision(core,run,lane,revision)
    record(core,run,lane,'decision',revision,dict(approved=approved,actor='local-user'))
    if approved:
        core.hitl(run,worker['lane']['tasks'][0]['id'],comment='用户已批准当前版本',recheck=True)

def recover_commit(core,state,box,head):
    """Reconcile Git after a process exit between commit and worker checkpoint."""
    run,lane=state['run_id'],state['lane']['id']
    subject=box.git('log','-1','--format=%s')
    match=re.fullmatch(r'Verified workstream '+re.escape(lane)+r' \[([0-9a-f]{64})\]',subject)
    from .sandbox import is_workspace_dirty
    if not match or is_workspace_dirty(box):
        return
    revision=match.group(1)
    events=[x for x in history(core,run) if x['lane']==lane and x['revision']==revision]
    saved=next((x for x in reversed(events) if x['kind']=='precommit'),None)
    if not saved or saved['parent']!=box.git('rev-parse','HEAD^'):
        return
    diff=box.diff(saved['parent'])
    if digest([digest(contract(state)),diff,saved['parent']])!=revision:
        raise ValueError('提交与原始审查不一致')
    if not any(x['kind']=='verified' and x['commit']==head for x in events):
        record(core,run,lane,'verified',revision,dict(commit=head,rollback=saved['parent'],
               tests=saved['tests'],recovered=True,pending_integration=True))
    return dict(status='passed',test_summary=saved['tests'],files_diff=diff)

def qa_retry(core,state,box):
    """Only propose test-only changes before acceptance. Never rewrite a locked check."""
    from .iterations import apply_edits
    from .sandbox import resolve_file
    lane=state['lane']
    allowed=set(lane['gate_tests']) & set(lane['allowed_files'])
    if not allowed or state['options'].get('iteration'):
        raise ValueError('已冻结测试，需变更契约')
    before={p:resolve_file(box.root,p).read_text(encoding='utf8') for p in sorted(allowed)}
    contract_id=digest(contract(state))
    def usage(u):
        core.emit(state['run_id'],'model.usage',dict(node='qa_correction',lane=lane['id'],usage=u))
    patch=ask(core.provider,
              '你是 QA Agent，仅修复测试自身的语法、导入或夹具问题，保留全部业务断言。'
              '只输出 JSON {"edits":[{"path":"文件","before":"唯一片段","after":"修复片段"}],"reason":"根因"}。',
              dict(spec=contract(state),tests=before,error=state['test_summary']),usage,node='repair')
    verdict=ask(core.provider,'独立审核测试修订。如果减少断言、放宽预期、跳过测试或偏离需求则拒绝。'
                '只输出 JSON {"approved":true,"reason":"审查依据"}。',
                dict(spec=contract(state),tests=before,patch=patch),usage)
    if verdict.get('approved') is not True or not verdict.get('reason'):
        raise ValueError('测试变更审查失败')
    files=apply_edits(box,allowed,patch['edits'])
    record(core,state['run_id'],lane['id'],'test_change',contract_id,dict(
        files=files,reason=patch['reason'],review=verdict,previous=digest(before),
        updated=digest({p:resolve_file(box.root,p).read_text(encoding='utf8') for p in before})))
    return dict(error='',prompt_preview=[],model_usage=None)


def integration_evidence(core,state,root):
    records=history(core,state['run_id'])
    proofs={}
    for lane,data in state['lanes'].items():
        if data.get('sandbox',{}).get('isolation')=='base':
            proofs[lane]=state['blackboard']['base_commit']
            continue
        proof=next((e for e in reversed(records) if e['kind']=='verified' and e['lane']==lane),None)
        if not proof or not any(e['kind']=='review' and e['lane']==lane and
                                e['revision']==proof['revision'] for e in records):
            raise ValueError('缺少审查或测试证据：'+lane)
        root.git('merge-base','--is-ancestor',proof['commit'],'HEAD')
        proofs[lane]=proof['commit']
    if set(proofs)!={w['id'] for w in state['plan']['workstreams']}:
        raise ValueError('存在未验收的泳道')
    return proofs

def verify_deferred_cases(core, run, summary):
    """Require positive, named results for all cases moved to integration."""
    with core.db() as db:
        rows = db.execute("""SELECT body FROM execution_events WHERE run_id=? AND type='node.status'
                            AND json_extract(body,'$.node')='gate_node'
                            AND json_extract(body,'$.status')='passed'""", (run,)).fetchall()
    pending = set()
    files = set()
    for raw, in rows:
        gate = json.loads(raw).get('test_summary') or {}
        pending.update(gate.get('pending_integration_cases', []))
        files.update(p for p in gate.get('deferred_tests', []) if p.split('/')[-1].startswith('test_'))
    passed = set(re.findall(r'^PASSED (\S+)', summary.get('stdout', ''), re.M))
    missing = sorted((pending - passed) | (files - {case.split('::')[0] for case in passed}))
    summary['deferred_retests'] = dict(required=sorted(pending), files=sorted(files), missing=missing)
    if missing:
        summary.update(exit_code=summary.get('exit_code') or 1,
                       stderr=summary.get('stderr', '') + '\n缺少延期复验结果：' + ', '.join(missing))


def missing_retests(core,run,lane,summary):
    """A passing subset cannot close a named pytest failure."""
    if summary.get('exit_code')!=0:
        return []
    with core.db() as db:
        rows=db.execute("""SELECT body FROM execution_events WHERE run_id=? AND type='node.status'
                         AND json_extract(body,'$.node')='gate_node'
                         AND json_extract(body,'$.workstream_id')=? ORDER BY seq""",(run,lane)).fetchall()
    previous=set()
    for raw, in rows:
        event=json.loads(raw)
        if event['status']=='passed':
            previous.clear()
        else:
            previous.update(re.findall(r'^(?:FAILED|ERROR) (\S+::\S+)',event['test_summary'].get('stdout',''),re.M))
    passed=set(re.findall(r'^PASSED (\S+)',summary.get('stdout',''),re.M))
    return sorted(previous-passed)

def approve_patch(core,state,root,allowed,edits,issues,*,context_extra=None):
    """Review proposed integration edits before touching the merged workspace."""
    if not state['options'].get('recovery'):
        return
    if not edits or any(edit.get('path') not in allowed for edit in edits):
        raise ValueError('没有可审查的授权修改')
    run=state['run_id']
    baseline=root.git('rev-parse','HEAD')
    revision=digest([baseline,edits])
    payload=dict(issues=[dict(id=q['id'],evidence=q['evidence']) for q in issues],
                 edits=edits,contracts=state['design'].get('api_contracts',[]))
    if isinstance(context_extra,dict) and context_extra:
        payload.update(context_extra)
    data=ask(core.provider,
        '作为独立 Code Review Agent 审查集成补丁。仅在削弱/跳过测试断言、修改冻结测试或契约、越界文件写入、'
        '引入批量删除、破坏契约或证据确实不足时才退回人工；若补丁合法修复了问题且保留全部校验与断言，应放行。'
        '严禁要求回退到需求分析或设计流程。输出 JSON {"passed":true,"risk":"normal|high","rule_ids":["RULE-ID"],"reason":"依据及条款"}。',
        payload,
        lambda u:core.emit(run,'model.usage',dict(node='patch_review',usage=u)))
    rule_ids=[str(x).strip() for x in (data.get('rule_ids') or []) if str(x).strip()][:10] if isinstance(data,dict) and isinstance(data.get('rule_ids'),list) else []
    record(core,run,'integration','patch_review',revision,
           dict(review=data,rule_ids=rule_ids,baseline=baseline,issues=[q['id'] for q in issues]))
    if data.get('passed') is not True or data.get('risk')!='normal' or not data.get('reason'):
        detail = str((data or {}).get('reason') or '').strip()[:300]
        raise ValueError('补丁独立审查未通过，请接管对应泳道' + ('：' + detail if detail else ''))
    if root.git('rev-parse','HEAD')!=baseline or root.git('status','--porcelain'):
        raise ValueError('审查期间基线已改变，停止写入')


def check_design(spec, document):
    stack=document['target_stack']
    if stack['backend']!='windows-desktop':
        return
    baseline=json.dumps(spec.get('requirements',[]),ensure_ascii=False).lower()
    if ('xml' in baseline and 'sqlite' not in baseline and
            re.search(r'本地.{0,8}xml|xml.{0,8}(持久化|保存|存储|重启)',baseline) and
            'xml' not in stack['database'].lower()):
        raise ValueError('需求指定本地 XML，target_stack.database 必须明确填写 xml，不可沿用默认 SQLite')
    if stack['test_command'].strip()!='studio-windows verify':
        raise ValueError('Windows 测试命令须为 studio-windows verify')
    if not any(row['path'].startswith('src/') and row['path'].endswith('.cs') for row in document['repo_layout']):
        raise ValueError('Windows 编译器只编译 src/ 下的 .cs 源文件，请提供应用与冒烟测试源码')


def _parse_path_list(raw):
    items = re.findall(r"""['"]([^'"]+)['"]""", raw or '')
    if items:
        return list(dict.fromkeys(p.strip() for p in items if p.strip()))
    return list(dict.fromkeys(p.strip() for p in (raw or '').split(',') if p.strip()))


def recommend_notes(lane_id, lane_data, events=None, qa_items=None):
    """Generate 1-3 concrete, rule-anchored recommended takeover notes for a blocked lane."""
    lane_data = lane_data if isinstance(lane_data, dict) else {}
    tasks = [t for t in (lane_data.get('tasks') or []) if isinstance(t, dict)]
    events = [e for e in (events or []) if isinstance(e, dict) and e.get('lane') == lane_id]
    qa_items = [q for q in (qa_items or []) if isinstance(q, dict) and q.get('lane') == lane_id and q.get('status') != 'verified']

    texts = []
    for t in tasks:
        ts = t.get('test_summary') or {}
        for k in ('stderr', 'stdout'):
            val = str(ts.get(k) or '').strip()
            if val and val not in texts:
                texts.append(val)
    latest_route = next((e for e in reversed(events) if e.get('kind') == 'route'), None)
    if latest_route and str(latest_route.get('reason') or '').strip():
        reason_text = str(latest_route['reason']).strip()
        if reason_text not in texts:
            texts.append(reason_text)
    combined = '\n'.join(texts)

    suggestions = []
    seen_notes = set()

    def add(label, rule_ids, note):
        clean = str(note or '').strip()
        if not clean or clean in seen_notes:
            return
        seen_notes.add(clean)
        suggestions.append(dict(
            label=str(label),
            rule_ids=list(dict.fromkeys(str(r).strip() for r in (rule_ids or []) if str(r).strip())),
            note=clean,
        ))

    # 1. 缺文件 / 未按当前 L2 任务生成文件
    mismatch = re.search(r'未按当前\s*L2\s*任务生成文件[：:]\s*期望\s*\[([^\]]*)\][，,]\s*实际\s*\[([^\]]*)\]', combined)
    if mismatch:
        expected = _parse_path_list(mismatch.group(1))
        actual = set(_parse_path_list(mismatch.group(2)))
        missing = [p for p in expected if p not in actual]
        target_desc = '、'.join(missing) if missing else '、'.join(expected)
        actual_desc = '、'.join(sorted(actual)) if actual else '无'
        add(
            '补齐缺失文件并重验',
            ['ORCH-SCOPE-01'],
            f"请严格补齐本泳道缺失的声明文件：{target_desc}（上一轮仅生成：{actual_desc}）。"
            "保持已生成文件与冻结接口契约一致，禁止跳过测试、修改冻结测试或输出白名单之外的文件；完成后重新执行全量测试并确认覆盖率达标。",
        )

    # 2. 独立审查退回
    latest_review = next((e for e in reversed(events) if e.get('kind') == 'review'), None)
    if latest_review and latest_review.get('outcome') == 'rejected':
        issues = [r for r in (latest_review.get('reviews') or []) if isinstance(r, dict) and not r.get('passed')]
        rule_ids = list(latest_review.get('rule_ids') or [])
        parts = []
        for item in issues[:4]:
            r_tags = item.get('rule_ids') or []
            rule_ids.extend(r_tags)
            loc = str(item.get('file') or '').strip()
            advice = str(item.get('suggestion') or item.get('reason') or '').strip()[:240]
            retest = str(item.get('retest') or '').strip()[:120]
            seg = f"{loc + '：' if loc else ''}{advice}"
            if retest:
                seg += f"（复验：{retest}）"
            if seg:
                parts.append(seg)
        if parts:
            add(
                '按独立审查意见修复',
                rule_ids,
                f"请按独立审查退回意见逐项修复：{'；'.join(parts)}。修复时保留全部校验与冻结测试断言，完成后重新提交审查与测试。",
            )

    # 3. 覆盖率未满足要求
    cov_match = re.search(r'覆盖率\s*([^\s未]+)\s*未满足\s*([0-9]+%?)', combined)
    if cov_match:
        actual_cov, target_cov = cov_match.group(1), cov_match.group(2)
        if not target_cov.endswith('%'):
            target_cov += '%'
        add(
            '修复阻断并补足覆盖率',
            ['PROJ-QA-01'],
            f"当前覆盖率 {actual_cov} 未达到 {target_cov}：请先修复导致测试未执行或文件缺失的阻断项，确保本泳道所有声明模块均被真实实现、导入并被现有测试覆盖（禁止删除校验、伪造断言或 skip）。",
        )

    # 4. 契约冲突 / 合并冲突
    if re.search(r'契约冲突|契约不一致|合并冲突|merge conflict', combined, re.I):
        add(
            '按冻结契约对齐接口',
            ['ORCH-SCOPE-01'],
            "请以冻结的 api_contracts 与上游接口签名为唯一依据，对齐路由路径、参数、状态码和返回结构，消除冲突后重新执行全部验证且不得改动冻结测试。",
        )

    # 5. 测试断言失败 / 语法编译错误 / 静态规则违例
    hit_rules = re.findall(r'\b(?:PY|CS5?|PROJ|ORCH|TXN)-[A-Z0-9-]+', combined)
    if re.search(r'(?:assert|error cs|syntaxerror|traceback|failed|命中禁止模式|禁止通过字符串拼接)', combined, re.I) or hit_rules:
        first_err = next(
            (line.strip()[:220] for line in combined.splitlines()
             if re.search(r'(?:assert|error|syntaxerror|failed|禁止|未按|覆盖率)', line, re.I)),
            '',
        )
        add(
            '修复核心报错并保持冻结测试',
            hit_rules[:4] or ['PROJ-QA-01'],
            f"请围绕核心报错修复实现：{first_err or '参见下方测试 stderr'}。严禁修改、弱化或跳过冻结测试，修复后复跑对应验证并检查受影响边界条件。",
        )

    # 6. 集成验收缺陷
    if qa_items:
        qa_desc = '；'.join(f"{q.get('key', q.get('id', '缺陷'))}（{str(q.get('summary') or q.get('evidence') or '')[:120]}）" for q in qa_items[:3])
        add(
            '修复集成验收缺陷',
            ['PROJ-QA-01'],
            f"请仅在当前泳道可写文件范围内修复以下未核销集成缺陷：{qa_desc}，保留已有权限与事务校验并复验对应场景。",
        )

    # 7. 兜底推荐
    if not suggestions:
        first_task = tasks[0] if tasks else {}
        title = str(first_task.get('title') or lane_id)
        snippet = (combined.splitlines()[0].strip()[:180] if combined else '参见执行记录与测试输出')
        add(
            '按报错定向修复并复验',
            [],
            f"请针对泳道 {lane_id}（{title}）的最新阻断原因定向修复实现：{snippet}。保留冻结契约与测试断言，修复后重新执行测试验证。",
        )

    return suggestions[:3]
