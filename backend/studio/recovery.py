"""Sandbox-only scheduling. Readiness and UI share a single dependency calculation."""
import hashlib
import json
import re
import time
from pathlib import PurePosixPath

from .codegen.policy import compact_policy_for_prompt
from .iterations import ask


def schedule(state, deps):
    lanes = state['lanes']
    tasks = {t['id']:t for t in state['plan']['tasks']}
    waves = state['plan']['workstreams']
    merged = {k for k,v in lanes.items() if v['status']=='merged'}
    blocked = {k for k,v in lanes.items() if v['status']=='awaiting_approval'}
    def scope(w):
        return {str(PurePosixPath(p.replace('\\','/'))).casefold()
                for key in w['task_ids'] for field in ('target_files','test_files')
                for p in tasks[key].get(field,[])}
    reserved = {w['id']:scope(w) for w in waves if w['id'] in blocked}
    waits, ready = {}, []
    for w in waves:
        key = w['id']
        if key in merged:
            continue
        files = scope(w)
        conflicts = [owner for owner, paths in reserved.items() if paths & files]
        if key in blocked:
            waits[key] = dict(reason='等待接管', owners=[key])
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


def record(core,run,lane,kind,revision,data):
    obj=dict(lane=lane,kind=kind,revision=revision,**data)
    with core.db() as db:
        db.execute('INSERT INTO recovery_log(run,lane,kind,revision,data) VALUES(?,?,?,?,?)',
                   (run,lane,kind,revision,json.dumps(data,ensure_ascii=False)))
        db.execute('INSERT INTO execution_events(run_id,type,body) VALUES(?,?,?)',
                   (run,'recovery.'+kind,json.dumps(obj,ensure_ascii=False)))


def history(core,run):
    with core.db() as db:
        rows=db.execute('SELECT seq,lane,kind,revision,data,created FROM recovery_log WHERE run=? ORDER BY seq',(run,)).fetchall()
    return [dict(seq=n,lane=l,kind=k,revision=v,created=t,**json.loads(d)) for n,l,k,v,d,t in rows]


def classify(message):
    msg=str(message).lower()
    for category,owner,markers in [
        ('high_risk','人工复核',['高风险审查退回','高风险操作等待用户审批']),
        ('billing','配置',['http 402','insufficient_balance','insufficient account balance']),
        ('environment','环境',['not found at','playwright install','no module named','command not found','未找到','找不到指定']),
        ('review_transport','审查',['独立审查连接重试耗尽']),
        ('transient','重试',['remote end closed connection','connection reset','http 504','timeout','timed out','超时','http 429','http 503','http 502']),
        ('test','QA',['error collecting','fixture not found','测试用例错误','测试本身']),
        ('contract','架构',['契约冲突','契约不一致','合并冲突','merge conflict']),
        ('code','DEV',['assert','error cs','syntaxerror','failed','缺少泳道文件','编译失败','未按当前 l2 任务生成文件']),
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
            return ask(core.provider, prompt, payload, on_usage)
        except Exception as exc:
            if classify(exc)[0] != 'transient':
                raise
            record(core, run, lane, 'review_transport', revision,
                   dict(chunk=index, attempt=attempt + 1, exhausted=attempt == 2))
            if attempt == 2:
                raise ValueError('独立审查连接重试耗尽，请保留源码并重新审查') from exc
            time.sleep(2 ** attempt)


def review(core,state,changes,tests):
    run, lane=state['run_id'],state['lane']['id']
    spec=contract(state)
    version=digest(spec)
    revision=digest([version,changes,tests['parent']])
    if not spec['tasks']:
        raise ValueError('缺少任务契约')
    if any(d['file_path'] not in spec['files'] for d in changes):
        raise ValueError('修改超出任务契约')

    findings=[]
    policy=spec['acceptance']
    if policy['tier']=='high':
        findings.append('高风险 · '+policy['criterion']+' · 灰度与回滚：'+policy['rollback'])
    if policy['tier']=='explore':
        if not any(d['file_path']==policy['demo'] and any(line.strip() for line in d['after_lines']) for d in changes):
            raise ValueError('缺少必需演示文件')
        findings.append('探索转正需审批 · '+policy['demo']+' · '+policy['criterion'])
    chunks=[]
    for d in changes:
        code='\n'.join(d['after_lines'])
        if re.search(r'(?i)\b(drop\s+(table|database)|truncate\s+table|delete\s+from\s+\w+\s*;|remove-item\s+-recurse)\b',code):
            findings.append(d['file_path']+' 存在批量删除操作')
        for start in range(0,max(len(code),1),16000):
            chunks.append(dict(path=d['file_path'],status=d['status'],offset=start,code=code[start:start+16000]))
    shared = {key: state.get('context', {}).get(key, '') for key in
              ('available_signatures', 'directory_tree')}
    shared['changed_files'] = [d['file_path'] for d in changes]
    shared['stack'] = state['design'].get('target_stack', {})
    review_key = digest([revision, shared, 'review-v2'])
    prior = next((e for e in reversed(history(core,run))
                  if e['lane'] == lane and e['kind'] == 'review'
                  and e.get('review_key') == review_key), None)
    reviews = []
    for index, chunk in enumerate(chunks or [None]):
        if prior:
            data = prior['reviews'][index]
        else:
            data=review_chunk(core, run, lane, revision, index,
                '你是独立只读 Code Review Agent。对照冻结契约和本段代码检查功能、安全、测试绕过及高风险写入。'
                '遵循 contract.policy。仅在有具体证据时阻断，分片外的定义不能假定缺失。分条指出预期与实际，给出修复和复验方法。输出 JSON '
                '{"passed":true,"risk":"normal|high","reason":"依据含条款和位置","suggestion":"修改建议","retest":"如何复验","owner":"DEV|QA|架构"}。',
                dict(contract=spec,change=chunk,planned_tests=spec['tests'],shared=shared),
                lambda u:core.emit(run,'model.usage',dict(node='independent_review',lane=lane,usage=u)))
        if not isinstance(data,dict) or type(data.get('passed')) is not bool or data.get('risk') not in ('normal','high') or not str(data.get('reason') or '').strip():
            raise ValueError('独立审查结果无效')
        if chunk:
            data = dict(data, file=chunk['path'], offset=chunk['offset'])
        reviews.append(data)
        if data['risk']=='high':
            findings.append(str(data['reason'])[:600])
    failed=next((r for r in reviews if not r['passed']),None)
    evidence=dict(contract=spec,contract_hash=version,diff_hash=digest(changes),
                  review_key=review_key, reused_from=prior['seq'] if prior else None,
                  files=[d['file_path'] for d in changes],reviews=reviews,risks=findings,
                  parent=tests['parent'],
                  outcome='rejected' if failed else 'approval' if findings else 'reviewed')
    record(core,run,lane,'review',revision,evidence)
    if failed:
        details = []
        for item in reviews:
            if not item['passed']:
                details.append(' · '.join(str(item[k])[:800] for k in
                               ('owner','reason','suggestion','retest') if item.get(k)))
        category = {'DEV':'failed','QA':'测试用例错误','架构':'契约冲突'}
        label = '高风险审查退回' if findings else category.get(failed.get('owner'), '审查未通过')
        raise ValueError(label + ' ' + '\n'.join(details)[:12000])
    if findings:
        decision=next((x for x in reversed(history(core,run)) if x['lane']==lane and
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
    if not issues or any(r.get('owner') != 'DEV' or r.get('file') not in allowed
                         or r.get('risk') != 'normal' for r in issues):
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


def decide(core,run,lane,revision,approved):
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
    record(core,run,lane,'decision',revision,dict(approved=approved,actor='local-user'))
    if approved:
        core.hitl(run,worker['lane']['tasks'][0]['id'],comment='用户已批准当前版本',recheck=True)

def recover_commit(core,state,box,head):
    """Reconcile Git after a process exit between commit and worker checkpoint."""
    run,lane=state['run_id'],state['lane']['id']
    subject=box.git('log','-1','--format=%s')
    match=re.fullmatch(r'Verified workstream '+re.escape(lane)+r' \[([0-9a-f]{64})\]',subject)
    if not match or box.git('status','--porcelain'):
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
              dict(spec=contract(state),tests=before,error=state['test_summary']),usage)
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

def approve_patch(core,state,root,allowed,edits,issues):
    """Review proposed integration edits before touching the merged workspace."""
    if not state['options'].get('recovery'):
        return
    if not edits or any(edit.get('path') not in allowed for edit in edits):
        raise ValueError('没有可审查的授权修改')
    run=state['run_id']
    baseline=root.git('rev-parse','HEAD')
    revision=digest([baseline,edits])
    data=ask(core.provider,
        '作为独立 Code Review Agent 审查集成补丁。禁止削弱测试、删除断言、跳过业务校验。'
        '涉及高风险修改、批量删除、架构变化或证据不足时退回人工。'
        '输出 JSON {"passed":true,"risk":"normal|high","reason":"依据及条款"}。',
        dict(issues=[dict(id=q['id'],evidence=q['evidence']) for q in issues],
             edits=edits,contracts=state['design'].get('api_contracts',[])),
        lambda u:core.emit(run,'model.usage',dict(node='patch_review',usage=u)))
    record(core,run,'integration','patch_review',revision,
           dict(review=data,baseline=baseline,issues=[q['id'] for q in issues]))
    if data.get('passed') is not True or data.get('risk')!='normal' or not data.get('reason'):
        raise ValueError('补丁独立审查未通过，请接管对应泳道')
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
