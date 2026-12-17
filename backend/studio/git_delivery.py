"""Local trusted-repository delivery, separate from generated workspace releases."""
import ast
import json
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .iteration_api import require_local
from .iterations import ask, apply_edits
from .sandbox import Sandbox, clean_env, resolve_file

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / '.local/chat-sandbox/git-delivery'
LOCK = threading.Lock()


def command(folder, *args, timeout=120, test=False):
    proc = subprocess.run(args, cwd=folder, capture_output=True, encoding='utf8', errors='replace',
                          timeout=timeout, env=clean_env() if test else None)
    log = (proc.stdout + proc.stderr).strip()
    if proc.returncode and not test:
        raise ValueError(log[-1300:])
    return proc.returncode, log


def binding():
    url = command(ROOT,'git','remote','get-url','origin')[1]
    if not re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+', url):
        raise ValueError('仅支持无凭据的 GitHub HTTPS origin')
    return url.removesuffix('.git')


class Feature(BaseModel):
    goal: str = Field(min_length=4,max_length=900)
    source: str
    test: str
    depends_on: list[str] = Field(default_factory=list,max_length=5)


class Change(BaseModel):
    title: str = Field(min_length=4,max_length=90)
    features: list[Feature] = Field(min_length=1,max_length=6)



def plan(change):
    nodes = []
    for i, feature in enumerate(change.features,1):
        if not re.fullmatch(r'backend/(?:\w+/)*\w+\.py',feature.source) or not re.fullmatch(r'tests/test_\w+\.py',feature.test):
            raise ValueError('请选择已有 backend Python 文件与 pytest 文件')
        deps=[n['id'] for n in nodes if n['source']==feature.source or n['test']==feature.test]
        if not set(feature.depends_on)<={n['id'] for n in nodes}:
            raise ValueError('只能依赖前面的功能，如 F1')
        deps=list(dict.fromkeys(deps+feature.depends_on))
        nodes.append(dict(id=f'F{i}',**feature.model_dump(),deps=deps,
                          required=['baseline','compatibility','red','green','diff','commit']))
    return nodes


def checkout(job):
    repo = DATA / job['id'] / 'repo'
    repo.parent.mkdir(parents=True,exist_ok=True)
    remote = job['remote']
    command(ROOT,'git','clone','--no-local','--no-checkout','--single-branch','--branch','main',
            str(ROOT),str(repo))
    box = Sandbox(repo)
    box.git('remote','set-url','origin',remote+'.git')
    command(repo,'git','fetch','--no-tags','origin','main')
    job['base']=box.git('rev-parse','FETCH_HEAD')
    box.git('checkout','-b',job['branch'],job['base'])
    for n in job['nodes']:
        for key in ('source','test'):
            path=resolve_file(repo,n[key])
            if not path.is_file() or path.is_symlink() or path.stat().st_size>80000:
                raise ValueError('文件不存在、过大或不受支持 '+n[key])
    return box


def save(job):
    path=DATA/job['id']/'run.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf8')
    tmp.replace(path)


def record(job,action,reason,**evidence):
    job['events'].append(dict(time=datetime.now(timezone.utc).isoformat(),action=action,reason=reason,**evidence))
    save(job)


def verify(job,box,node,stage,tests):
    code,log=command(box.root,sys.executable,'-m','pytest','-q','-rA',*tests,test=True)
    ok=code==0 and bool(re.search(r'\b[1-9]\d* passed',log))
    if stage=='red':
        ok=code==1 and 'FAILED ' in log and ('AssertionError' in log or 'DID NOT RAISE' in log or 'E       assert' in log)
    record(job,stage,node['id'],passed=ok,exit_code=code,tests=tests,log=log[-5500:],
           tree=box.git('rev-parse','HEAD'),diff=box.git('diff','--stat'))
    return ok,log[-2400:]


def model(job,node,role,prompt,context):
    def usage(data):
        record(job,role,node['id'],usage=data)
    return ask(None,prompt,dict(goal=node['goal'],**context),usage)


def commit(box,paths,title):
    if box.git('diff','--cached','--name-only'):
        raise ValueError('存在未授权的暂存变更')
    if set(box.git('diff','--name-only').splitlines())!=set(paths) or box.git('ls-files','--others','--exclude-standard'):
        raise ValueError('变更文件越界或没有有效修改')
    box.git('diff','--check')
    box.git('add','--',*paths)
    box.git('commit','-m',title,'--',*paths)
    return box.git('rev-parse','HEAD')


def execute_feature(job,box,n):
    src,test=n['source'],n['test']
    read=lambda f: resolve_file(box.root,f).read_text(encoding='utf8')
    n['status']='testing'
    record(job,'Router',n['id']+' 输入已就绪，先执行基线测试',deps=n['deps'])
    if not verify(job,box,n,'baseline',[test])[0]:
        raise ValueError('基线失败，暂停修改')
    original=read(test).rstrip()
    feedback=''
    for attempt in range(3):
        record(job,'Router',n['id']+' 校验新测试，兼容性用例必须在旧版通过',attempt=attempt+1)
        result=model(job,n,'QA Agent','仅输出 JSON {"code":"..."}。为 pytest 追加两个独立函数 def test_compat_existing() 和 def test_new_behavior()。前者验证兼容性，必须在旧版通过；后者覆盖全部新增要求，在旧版必须因断言或 DID NOT RAISE 失败。使用最小独立样例，避免无关的跨泳道依赖。只输出这两个函数，复用已有辅助函数，不执行外部命令。收到反馈时修正测试。',
                     dict(source=read(src),tests=original,feedback=feedback))
        code=result['code'].strip()
        if not code.startswith('def test_') or len(code)>5000:
            feedback='请仅返回两个函数'
            continue
        try:
            functions=ast.parse(code).body
            names={'test_compat_existing','test_new_behavior'}
            if len(functions)!=2 or {f.name for f in functions if isinstance(f,ast.FunctionDef) and not f.decorator_list}!=names:
                raise ValueError('仅允许两个独立测试函数')
        except (SyntaxError,ValueError) as exc:
            feedback=str(exc)
            continue
        suffix='_'+job['id']+'_'+n['id']
        for name in names:
            code=code.replace('def '+name+'(', 'def '+name+suffix+'(')
        resolve_file(box.root,test).write_text(original+'\n\n\n'+code+'\n',encoding='utf8')
        ok,feedback=verify(job,box,n,'compatibility',[test+'::test_compat_existing'+suffix])
        if ok:
            ok,feedback=verify(job,box,n,'red',[test+'::test_new_behavior'+suffix])
            if ok:
                break
    else:
        raise ValueError('未能验证新增测试，暂停修改')
    n['test_commit']=commit(box,[test],'test: '+n['goal'][:70])
    n['status']='implementing'
    for attempt in range(3):
        record(job,'Router',n['id']+' '+('旧版失败已复现，冻结测试并分派实现' if not attempt else '仅重试当前功能，保留测试与前序提交'),attempt=attempt+1)
        result=model(job,n,'DEV Agent','仅修改指定 source 文件，按失败测试做最小实现，不改测试、禁止绕过校验、保留所有无关逻辑，正则简洁且不重复判断。输出 JSON {"edits":[{"path":"指定路径","before":"精确唯一的原文片段","after":"替换文本"}]}。片段尽量短，不包含无关代码。',
                     dict(path=src,source=read(src),tests=read(test),failure=feedback))
        try:
            apply_edits(box,[src],result['edits'])
        except ValueError as exc:
            feedback=str(exc)
            continue
        ok,feedback=verify(job,box,n,'green',[test])
        if ok:
            break
    else:
        raise ValueError('修复预算耗尽，需要人工处理')
    n['commit']=commit(box,[src],'fix: '+n['goal'][:70])
    n['status']='done'
    record(job,'commit',n['id'],commit=n['commit'],diff=box.git('diff',n['test_commit']+'^','HEAD','--stat'))


def run(job):
    try:
        box=checkout(job)
        record(job,'Router','增量开发模板 · 逐个验证功能，每项最多三轮修复',base=job['base'])
        done=set()
        while len(done)<len(job['nodes']):
            ready=[n for n in job['nodes'] if n['id'] not in done and set(n['deps'])<=done]
            if not ready:
                raise ValueError('任务依赖无法满足')
            execute_feature(job,box,ready[0])
            done.add(ready[0]['id'])
        job['head']=box.git('rev-parse','HEAD')
        tests=sorted({n['test'] for n in job['nodes']}|{'tests/test_agent_routes.py','tests/test_sandbox_flow.py'})
        if not verify(job,box,dict(id='集成'),'regression',tests)[0] or box.git('status','--porcelain'):
            raise ValueError('回归未通过或工作区发生变化')
        job['status']='verified'
        record(job,'Gate','回归通过',commit=job['head'],diff=box.git('diff',job['base'],'HEAD'))

    except Exception as exc:
        job['status']='blocked'
        record(job,'阻断',str(exc)[:1200])


def publish(job,box):
    if not job['events'] or job['events'][-1].get('commit')!=job['head'] or job['events'][-1]['action']!='Gate':
        raise ValueError('缺少当前提交的审查证据')
    if box.git('rev-parse','HEAD')!=job['head'] or binding()!=job['remote']:
        raise ValueError('提交或仓库已变化')
    if box.git('status','--porcelain') or box.git('remote','get-url','--push','origin') != job['remote']+'.git':
        raise ValueError('本地文件或推送目标已变化')
    if command(box.root,'git','ls-remote','origin','refs/heads/main')[1].split()[0]!=job['base']:
        raise ValueError('远端基线已更新，请重新验证')
    command(box.root,'git','push','origin','HEAD:refs/heads/'+job['branch'])
    repo=job['remote'].split('github.com/')[1]
    job['pr']=command(box.root,'gh','pr','create','--repo',repo,'--head',job['branch'],'--base','main',
                      '--title',job['title'],'--body','由 SE Studio 增量流水线生成。已验证旧版测试失败、实现修复和集成回归。\n\n'+'\n'.join('- '+n['goal'] for n in job['nodes']))[1].splitlines()[-1]
    job['status']='ci'
    record(job,'PR',job['pr'])


def check_results(job, data):
    if data['headRefOid'] != job['head'] or data['baseRefName'] != 'main':
        return 'stale', []
    checks=[]
    for item in data['statusCheckRollup'] or []:
        checks.append(dict(name=item.get('name') or item.get('context'),
                           state=item.get('conclusion') or item.get('state') or item.get('status'),
                           url=item.get('detailsUrl') or item.get('targetUrl')))
    states={c['state'] for c in checks}
    if states & {'FAILURE','ERROR','CANCELLED','TIMED_OUT','ACTION_REQUIRED','STARTUP_FAILURE','STALE'}:
        return 'failed',checks
    if 'SUCCESS' in states and states <= {'SUCCESS','SKIPPED','NEUTRAL'}:
        return 'passed',checks
    return 'ci',checks


def delivery_router():
    router=APIRouter(prefix='/git-delivery')

    @router.get('')
    def index(request:Request):
        require_local(request)
        rows=[json.loads(p.read_text(encoding='utf8')) for p in DATA.glob('*/run.json')]
        return dict(remote=binding(),runs=sorted(rows,key=lambda j:j['created'],reverse=True)[:12])

    @router.post('',status_code=202)
    def start(request:Request,change:Change):
        require_local(request)
        if request.headers.get('x-studio-intent')!='trusted-local-run' or request.client.host not in ('127.0.0.1','::1','testclient'):
            raise HTTPException(403,'仅允许本机明确启动')
        try:
            nodes=plan(change)
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        key=uuid4().hex[:12]
        job=dict(id=key,created=datetime.now(timezone.utc).isoformat(),remote=binding(),branch='studio/'+key,
                 nodes=nodes,events=[],status='running',title=change.title)
        if not LOCK.acquire(False):
            raise HTTPException(409,'已有 Git 任务运行中')
        def worker():
            try:
                run(job)
            finally:
                LOCK.release()
        try:
            save(job)
            threading.Thread(target=worker,daemon=True).start()
        except Exception:
            LOCK.release()
            raise
        return dict(id=key)

    @router.post('/{key}/publish')
    def release(key:str,head:str,request:Request):
        require_local(request)
        if request.headers.get('x-studio-intent')!='reviewed-diff' or not re.fullmatch('[a-f0-9]{12}',key) or request.client.host not in ('127.0.0.1','::1','testclient'):
            raise HTTPException(403,'需要本地审查')
        with LOCK:
            path=DATA/key
            job=json.loads((path/'run.json').read_text(encoding='utf8'))
            if job['status']!='verified' or job['head']!=head:
                raise HTTPException(409,'请核对最新提交')
            try:
                publish(job,Sandbox(path/'repo'))
            except (RuntimeError,ValueError,subprocess.TimeoutExpired) as exc:
                raise HTTPException(409,str(exc)) from exc
            return job['pr']

    @router.post('/{key}/checks')
    def refresh(key:str,request:Request):
        require_local(request)
        if request.headers.get('x-studio-intent')!='refresh-ci' or not re.fullmatch('[a-f0-9]{12}',key):
            raise HTTPException(403,'仅允许本地刷新')
        path=DATA/key/'run.json'
        if not path.exists():
            raise HTTPException(404,'任务不存在')
        job=json.loads(path.read_text(encoding='utf8'))
        if not job.get('pr'):
            raise HTTPException(409,'还未创建 PR')
        try:
            raw=command(ROOT,'gh','pr','view',job['pr'],'--json','headRefOid,baseRefName,statusCheckRollup',timeout=25)[1]
        except (ValueError,subprocess.TimeoutExpired) as exc:
            raise HTTPException(502,str(exc)) from exc
        status,checks=check_results(job,json.loads(raw))
        with LOCK:
            if job.get('checks')!=checks or job['status']!=status:
                job.update(status=status,checks=checks)
                record(job,'GitHub CI',status,commit=job['head'],checks=checks)
        return dict(status=status,checks=checks)

    return router
