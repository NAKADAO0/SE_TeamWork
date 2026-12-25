"""Executable sandbox definitions. Only registered checks can be scheduled."""
import copy
import hashlib
import json
import re
from graphlib import TopologicalSorter, CycleError
from .sandbox import verification_command
from .agent_routes import compile_routes
from .collaboration import validate as validate_contracts


def compile_flow(plan, design, options, config):
    if not isinstance(config, dict) or config.keys() - {'edges','steps','before_integration','routes','policies'}:
        raise ValueError('工作流包含未注册的配置项')
    groups = plan['workstreams']
    tasks = {t['id']:t for t in plan['tasks']}
    owner = {i:w['id'] for w in groups for i in w['task_ids']}
    deps = {w['id']:set() for w in groups}
    for i,t in tasks.items():
        for edge in t.get('depends_on', []):
            src = owner[edge['task_id']]
            if src != owner[i]:
                deps[owner[i]].add(src)
    original = {k:sorted(v) for k,v in deps.items()}
    delta = options.get('iteration',{}).get('delta',{})
    from .blueprint import compile_design
    engineering = compile_design(design, plan)
    web = design.get('target_stack', {}).get('backend') == 'fastapi'
    choices = ['diff','tests','smoke'] if web else ['diff','tests']

    if engineering['schema_version'] == 2:
        choices = ['diff']

    def checks(values):
        if not isinstance(values,list) or any(x not in choices for x in values) or len(set(values))!=len(values):
            raise ValueError('检查节点重复或不受支持')
        return values

    steps = config.get('steps',{})
    if not isinstance(steps,dict) or steps.keys()-deps.keys():
        raise ValueError('工作包不存在')
    lanes = {}
    for w in groups:
        key = w['id']
        mode = ('reuse' if key in delta.get('reused',[]) else
                'contract' if w.get('layer')==0 and design.get('target_stack', {}).get('backend')!='windows-desktop' else
                'verify' if key in delta.get('checks',[]) else 'patch' if delta else 'work')
        ids = w['task_ids']
        if mode in ('verify','patch'):
            ids = [i for i in ids if i in delta['regression' if mode=='verify' else 'tasks']]
        if not ids:
            raise ValueError('空工作包 '+key)
        if mode in ('reuse','contract') and steps.get(key):
            raise ValueError('基座与复用包不可插入检查')
        seen = set()
        for i in ids:
            if any(e['task_id'] in ids and e['task_id'] not in seen for e in tasks[i].get('depends_on',[])):
                raise ValueError('包内任务顺序违反依赖 '+i)
            seen.add(i)
        lanes[key]=dict(mode=mode, tasks=ids, title=w.get('title',key), steps=checks(steps.get(key,[])))
    policies=config.get('policies',{})
    if not isinstance(policies,dict) or policies.keys()-lanes.keys():
        raise ValueError('验收策略引用未知泳道')
    for key,policy in policies.items():
        if (not isinstance(policy,dict) or policy.keys()-{'tier','criterion','demo','rollback'}
                or lanes[key]['mode'] not in ('work','patch')
                or policy.get('tier') not in ('high','explore','deterministic')
                or not all(isinstance(v,str) and len(v)<=1000 for v in policy.values())
                or not policy.get('criterion','').strip()):
            raise ValueError('必须指定可执行泳道、分级和验收条款')
        if policy['tier']=='high' and not policy.get('rollback','').strip():
            raise ValueError('请填写灰度范围和回滚方案')
        if policy['tier']=='explore' and not any(policy.get('demo') in tasks[t].get('target_files',[]) for t in lanes[key]['tasks']):
            raise ValueError('请指定本泳道交付的演示文件')
        lanes[key]['policy']=policy
    edges = config.get('edges',[])
    if not isinstance(edges,list):
        raise ValueError('依赖格式错误')
    for edge in edges:
        if not isinstance(edge,list) or len(edge)!=2 or not all(isinstance(x,str) and x in deps for x in edge):
            raise ValueError('依赖引用未知工作包')
        a,b=edge
        if a in deps[b] or lanes[b]['mode'] in ('contract','reuse'):
            raise ValueError('无效或重复的工作包依赖')
        deps[b].add(a)
    try:
        order=list(TopologicalSorter(deps).static_order())
    except CycleError as exc:
        raise ValueError('工作包依赖成环') from exc
    compiled=dict(routes=compile_routes(config.get('routes',{}),lanes),lanes=lanes,deps={k:sorted(v) for k,v in deps.items()},original=original,
                  choices=choices, order=order, before_integration=checks(config.get('before_integration',[])),
                  config=copy.deepcopy(config),parallelism=options.get('parallelism',4),
                  qa_budget=options.get('qa_budget',0))
    validate_contracts(compiled["routes"],deps)
    if engineering["schema_version"] == 2:
        compiled["engineering"] = engineering
    digest_parts = [plan, design, compiled, options.get('iteration'), options.get('lane_config', {})]
    if options.get('project_policy_digest'):
        digest_parts.append(options['project_policy_digest'])
    raw=json.dumps(digest_parts,sort_keys=True,ensure_ascii=False)
    compiled['digest']=hashlib.sha256(raw.encode()).hexdigest()
    return compiled


def execute_check(name, sandbox, design, options, base):
    if name=='diff':
        sandbox.git('diff','--check',base,'--')
        return 'Git diff --check'
    if name=='tests':
        r=sandbox.run(verification_command(design,options),options['timeout'])
        if r['exit_code'] or not r['passed']:
            raise ValueError((r['stdout']+r['stderr'])[-1800:] or '没有通过的测试')
        return f"{r['passed']} 项通过"
    if name=='smoke':
        from .smoke_runner import run_smoke
        rows=run_smoke(sandbox,design['smoke_scenarios'],options['timeout'])
        if not rows or not all(x['passed'] for x in rows):
            raise ValueError(str([x for x in rows if not x['passed']])[:1600])
        return f'{len(rows)} 项通过'
    raise ValueError('未知检查')


def reconcile(previous, report):
    """An absent scenario is not a pass. Reopened findings retain their history."""
    issues=copy.deepcopy(previous)
    summary=report['test_summary']
    sha=report['commit_sha']
    evidence='\n'.join(str(summary.get(k) or '') for k in ('stdout','stderr')).strip()
    results={}
    ok=not summary['exit_code'] and summary.get('passed',0)>0
    failures=re.findall(r'^(?:FAILED|ERROR) (\S+)',evidence,re.M)
    for name in re.findall(r'^PASSED (\S+)',evidence,re.M):
        results['test:'+name]=(True,'')
    if ok:
        results['test:build']=(True,'')
    if not ok:
        for name in failures or ['build']:
            results['test:'+name]=(False,evidence[-4500:])
    for row in report.get('smoke_scenarios',[]):
        results['smoke:'+row['name']]=(row['passed'],str(row)[:1600])
    cases = {'acceptance:'+row['name']:row for row in report.get('acceptance',[])}
    for key,row in cases.items():
        results[key]=(row['passed'],row['evidence'])
    for issue in issues:
        key=issue.get('key')
        if not key:
            continue
        if key not in results:
            issue.pop('verified_at',None)
            issue.update(status='missing')
            continue
        passed,note=results.pop(key)
        issue.setdefault('checks',[]).append(dict(commit=sha,passed=passed,evidence=note[:500]))
        if passed:
            issue.update(status='verified',verified_at=sha)
        else:
            issue.pop('verified_at',None)
            issue.update(status='open',evidence=note)
    for key,(passed,note) in results.items():
        if not passed:
            issues.append(dict(id=f'QA-{len(issues)+1:02}',key=key,stage=key.split(':')[0],
                               baseline=sha,evidence=note,status='open',attempts=[],
                               source=cases.get(key,{}).get('source'),checks=[dict(commit=sha,passed=False,evidence=note[:500])]))
    return issues



def lane_ledger(events):
    """Replay gate evidence. A merge or another worker passing cannot close a finding."""
    issues, active = [], {}
    for seq,kind,event in events:
        lane = event['workstream_id']
        if kind=='retry.triggered':
            for (key,_),item in active.items():
                if lane==key:
                    item['automatic']=True
            continue
        summary=event.get('test_summary',{})
        if event['status']=='passed':
            for key in list(active):
                if key[0]==lane:
                    active.pop(key).update(resolved=True,verified_seq=seq)
            continue
        evidence='\n'.join(str(summary.get(k) or '') for k in ('stderr','stdout')).strip() or '工作包检查失败'
        names=re.findall(r'^(?:FAILED|ERROR) (\S+)',evidence,re.M)
        for i,name in enumerate(dict.fromkeys(names or [evidence.splitlines()[0][:120]])):
            key=(lane,name)
            if key not in active:
                active[key]=dict(id=f'G-{seq}-{i+1}',lane=lane,key=name,evidence=evidence[:2400],
                                 automatic=False,resolved=False,failures=[])
                issues.append(active[key])
            active[key]['failures'].append(seq)
    return issues


def execution_trace(events, digest):
    trace=[]
    waiting=False
    for seq,kind,data in events:
        if kind=='flow.step':
            if waiting and data['node']=='dispatch' and data['status']=='running':
                trace.append(dict(seq=seq,node='human',status='done',digest=digest,note='恢复调度',lane=None))
                waiting=False
            trace.append(dict(seq=seq,**data))
        elif kind in ('review.reopened','hitl.paused'):
            waiting=True
            trace.append(dict(seq=seq,node='human',status='running',digest=digest,lane=None,
                              note=data.get('reason') or '审查退回 '+data.get('commit_sha','')))
    return trace
