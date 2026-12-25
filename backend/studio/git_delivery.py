"""Local trusted-repository delivery, separate from generated workspace releases."""
import ast
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .codegen.policy import (
    check_files_against_policy,
    compact_policy_for_prompt,
    project_policy,
)
from .iteration_api import require_local
from .iterations import ask, apply_edits
from .sandbox import Sandbox, clean_env, resolve_file
from .workspace_git import validate_branch_name

ROOT = Path(__file__).resolve().parents[2]
DATA = (
    ROOT / '.local/chat-sandbox/git-delivery'
    if os.getenv('STUDIO_CHAT_SANDBOX') == '1'
    else ROOT / '.local/git-delivery'
)
LOCK = threading.Lock()
MAX_CONCURRENT_JOBS = max(1, int(os.getenv('STUDIO_GIT_MAX_CONCURRENT', '2')))
_STATE_LOCK = threading.Lock()
_JOB_LOCKS: dict[str, threading.Lock] = {}
_ACTIVE_JOBS: set[str] = set()
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_BASE_REGRESSION_TESTS = ('tests/test_agent_routes.py', 'tests/test_sandbox_flow.py')


class CancelledRun(Exception):
    """Raised when an active git-delivery run is cancelled by a user."""


def _job_lock(key: str) -> threading.Lock:
    with _STATE_LOCK:
        lock = _JOB_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _JOB_LOCKS[key] = lock
        return lock


def _max_concurrent() -> int:
    raw = os.getenv('STUDIO_GIT_MAX_CONCURRENT')
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return max(1, int(MAX_CONCURRENT_JOBS))


def _claim_slot(key: str) -> threading.Event:
    limit = _max_concurrent()
    with _STATE_LOCK:
        if key in _ACTIVE_JOBS:
            raise HTTPException(409, '当前任务正在运行中')
        if len(_ACTIVE_JOBS) >= limit:
            raise HTTPException(409, '已达到并发上限，请等待现有任务完成')
        cancel_event = threading.Event()
        _ACTIVE_JOBS.add(key)
        _CANCEL_EVENTS[key] = cancel_event
        return cancel_event


def _release_slot(key: str):
    with _STATE_LOCK:
        _ACTIVE_JOBS.discard(key)
        _CANCEL_EVENTS.pop(key, None)


def _check_cancelled(job: dict):
    ev = _CANCEL_EVENTS.get(job['id'])
    if ev is not None and ev.is_set():
        raise CancelledRun('任务已按人工指令取消')


def _require_local_client(request: Request, intent: str):
    require_local(request)
    client_host = request.client.host if request.client else ''
    if request.headers.get('x-studio-intent') != intent or client_host not in ('127.0.0.1', '::1', 'testclient'):
        raise HTTPException(403, '仅允许本机明确操作')


def _load_job(key: str) -> tuple[Path, dict]:
    if not re.fullmatch(r'[a-f0-9]{12}', key):
        raise HTTPException(403, '无效的任务标识')
    job_dir = DATA / key
    run_file = job_dir / 'run.json'
    if not run_file.exists():
        raise HTTPException(404, '任务不存在')
    return job_dir, json.loads(run_file.read_text(encoding='utf8'))


def _regression_tests(job: dict) -> list[str]:
    return sorted({n['test'] for n in job['nodes']} | set(_BASE_REGRESSION_TESTS))


def _is_ancestor(box: Sandbox, ancestor_sha: str, target_ref: str = 'HEAD') -> bool:
    if not ancestor_sha:
        return False
    code, _ = command(box.root, 'git', 'merge-base', '--is-ancestor', ancestor_sha, target_ref, test=True)
    return code == 0


def _rmtree_force(path: Path):
    if not path.exists():
        return

    def _on_error(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_on_error)
    else:
        shutil.rmtree(path, onerror=_on_error)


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


def list_branches():
    try:
        current = command(ROOT, 'git', 'rev-parse', '--abbrev-ref', 'HEAD')[1].strip()
    except (ValueError, subprocess.SubprocessError):
        current = 'main'
    if not current or current == 'HEAD':
        current = 'main'
    try:
        refs = command(
            ROOT,
            'git',
            'for-each-ref',
            '--format=%(refname:short)',
            'refs/heads',
            'refs/remotes/origin',
        )[1].splitlines()
    except (ValueError, subprocess.SubprocessError):
        refs = []
    branches = []
    seen = set()
    for raw in ['main', current, *refs]:
        name = raw.strip()
        if name.startswith('origin/'):
            name = name[len('origin/'):]
        if not name or name in ('HEAD', 'origin') or name in seen:
            continue
        try:
            validate_branch_name(name)
        except ValueError:
            continue
        seen.add(name)
        branches.append(name)
    return current, branches or ['main']


class Feature(BaseModel):
    goal: str = Field(min_length=4,max_length=900)
    source: str
    test: str
    depends_on: list[str] = Field(default_factory=list,max_length=5)


class Change(BaseModel):
    title: str = Field(min_length=4,max_length=90)
    base_branch: str = Field(default='main',min_length=1,max_length=120)
    target_branch: str | None = Field(default=None,max_length=120)
    features: list[Feature] = Field(min_length=1,max_length=6)


class ResumeRequest(BaseModel):
    note: str = Field(min_length=2,max_length=2000)
    extra_attempts: int = Field(default=3,ge=1,le=6)


class FixCiRequest(BaseModel):
    note: str = Field(default='',max_length=2000)
    max_attempts: int = Field(default=3,ge=1,le=6)



def plan(change):
    validate_branch_name(change.base_branch)
    if change.target_branch and change.target_branch.strip():
        validate_branch_name(change.target_branch)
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
    base_branch = validate_branch_name(job.get('base_branch') or 'main')
    command(ROOT,'git','clone','--no-local','--no-checkout',str(ROOT),str(repo))
    box = Sandbox(repo)
    box.git('remote','set-url','origin',remote+'.git')
    command(repo,'git','fetch','--no-tags','origin',f'refs/heads/{base_branch}')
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
    ok=(code==0 and bool(re.search(r'\b[1-9]\d* passed',log))
        and not re.search(r'\b[1-9]\d* (?:skipped|xfailed|xpassed|deselected)\b',log))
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


def execute_feature(job,box,n,*,human_note='',max_attempts=3):
    src,test=n['source'],n['test']
    read=lambda f: resolve_file(box.root,f).read_text(encoding='utf8')
    git_policy=project_policy({'target_stack':{'backend':'fastapi'},'name':job.get('title') or 'SE Studio Git Delivery'})
    prompt_policy=compact_policy_for_prompt(git_policy,[src,test])
    frozen_test = bool(n.get('test_commit') and _is_ancestor(box, n['test_commit']))
    note_prefix = f'人工指导：{human_note.strip()}' if human_note and human_note.strip() else ''

    if not frozen_test:
        _check_cancelled(job)
        n['status']='testing'
        record(job,'Router',n['id']+' 输入已就绪，先执行基线测试',deps=n['deps'])
        if not verify(job,box,n,'baseline',[test])[0]:
            raise ValueError('基线失败，暂停修改')
        original=read(test).rstrip()
        feedback=note_prefix
        for attempt in range(max_attempts):
            _check_cancelled(job)
            record(job,'Router',n['id']+' 校验新测试，兼容性用例必须在旧版通过',attempt=attempt+1)
            result=model(job,n,'QA Agent','仅输出 JSON {"code":"..."}。严格遵守 project_policy 中的测试规范与正反例，为 pytest 追加两个独立函数 def test_compat_existing() 和 def test_new_behavior()。前者验证兼容性，必须在旧版通过；后者覆盖全部新增要求，在旧版必须因断言或 DID NOT RAISE 失败。使用最小独立样例，避免无关的跨泳道依赖。只输出这两个函数，复用已有辅助函数，不执行外部命令。收到反馈时修正测试。',
                         dict(source=read(src),tests=original,feedback=feedback,project_policy=prompt_policy))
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
        if note_prefix:
            feedback = f'{note_prefix}\n\n{feedback}'
    else:
        last_logs = [e.get('log','') for e in reversed(job.get('events',[])) if e.get('reason')==n['id'] and e.get('log')]
        last_log = last_logs[0][-2400:] if last_logs else ''
        feedback = '\n\n'.join(filter(None, [note_prefix, last_log]))
        record(job,'Router',n['id']+' 已保留冻结测试，直接从实现阶段继续',test_commit=n['test_commit'])

    n['status']='implementing'
    for attempt in range(max_attempts):
        _check_cancelled(job)
        record(job,'Router',n['id']+' '+('旧版失败已复现，冻结测试并分派实现' if not attempt and not frozen_test else '继续/重试当前功能，保留测试与前序提交'),attempt=attempt+1)
        result=model(job,n,'DEV Agent','仅修改指定 source 文件，严格遵守 project_policy 中的安全、不变量与编码规范（禁止 NotImplementedError、SQL 拼接或跳过鉴权），按失败测试做最小实现，不改测试、禁止绕过校验、保留所有无关逻辑。输出 JSON {"edits":[{"path":"指定路径","before":"精确唯一的原文片段","after":"替换文本"}]}。片段尽量短，不包含无关代码。',
                     dict(path=src,source=read(src),tests=read(test),failure=feedback,project_policy=prompt_policy))
        try:
            apply_edits(box,[src],result['edits'])
        except ValueError as exc:
            feedback=str(exc)
            continue
        policy_errors = [
            v for v in check_files_against_policy(box.root, [src], git_policy)
            if v.get('severity', 'error') == 'error'
        ]
        if policy_errors:
            feedback = '\n'.join(
                f"{v['path']}:{v['line']}: {v['reason']} | 错误原因：{v['detailed_error_reason']} | 正确示例：{v['correct_example']} | 修改建议：{v['suggestion']}"
                for v in policy_errors[:4]
            )
            record(job, 'policy_gate', n['id'], passed=False, violations=policy_errors[:4], log=feedback[-2400:])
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
            _check_cancelled(job)
            ready=[n for n in job['nodes'] if n['id'] not in done and set(n['deps'])<=done]
            if not ready:
                raise ValueError('任务依赖无法满足')
            execute_feature(job,box,ready[0])
            done.add(ready[0]['id'])
        _check_cancelled(job)
        job['head']=box.git('rev-parse','HEAD')
        tests=_regression_tests(job)
        if not verify(job,box,dict(id='集成'),'regression',tests)[0] or box.git('status','--porcelain'):
            raise ValueError('回归未通过或工作区发生变化')
        job['status']='verified'
        record(job,'Gate','回归通过',commit=job['head'],diff=box.git('diff',job['base'],'HEAD'))
    except CancelledRun as exc:
        job['status']='cancelled'
        record(job,'取消',str(exc)[:1200])
    except Exception as exc:
        job['status']='blocked'
        record(job,'阻断',str(exc)[:1200])


def resume_run(job, note: str, extra_attempts: int = 3):
    try:
        repo_dir = DATA / job['id'] / 'repo'
        if not (repo_dir / '.git').exists():
            raise ValueError('本地隔离仓库不存在，无法从中断处续跑')
        box = Sandbox(repo_dir)
        box.git('reset', '--hard', 'HEAD')
        box.git('clean', '-fd')
        job['status'] = 'running'
        record(job, '人工批注', note.strip(), extra_attempts=extra_attempts)
        done = {
            n['id']
            for n in job['nodes']
            if n.get('status') == 'done' and _is_ancestor(box, n.get('commit', ''))
        }
        first_resumed = True
        while len(done) < len(job['nodes']):
            _check_cancelled(job)
            ready = [n for n in job['nodes'] if n['id'] not in done and set(n['deps']) <= done]
            if not ready:
                raise ValueError('任务依赖无法满足')
            execute_feature(
                job,
                box,
                ready[0],
                human_note=note if first_resumed else '',
                max_attempts=extra_attempts if first_resumed else 3,
            )
            first_resumed = False
            done.add(ready[0]['id'])
        _check_cancelled(job)
        job['head'] = box.git('rev-parse', 'HEAD')
        tests = _regression_tests(job)
        if not verify(job, box, dict(id='集成'), 'regression', tests)[0] or box.git('status', '--porcelain'):
            raise ValueError('回归未通过或工作区发生变化')
        job['status'] = 'verified'
        record(job, 'Gate', '回归通过', commit=job['head'], diff=box.git('diff', job['base'], 'HEAD'))
    except CancelledRun as exc:
        job['status'] = 'cancelled'
        record(job, '取消', str(exc)[:1200])
    except Exception as exc:
        job['status'] = 'blocked'
        record(job, '阻断', str(exc)[:1200])


def rebase_job(job, box):
    if box.git('status', '--porcelain'):
        raise ValueError('工作区存在未提交改动，无法执行基线变基')
    base_branch = validate_branch_name(job.get('base_branch') or 'main')
    command(box.root, 'git', 'fetch', '--no-tags', 'origin', f'refs/heads/{base_branch}')
    new_base = box.git('rev-parse', 'FETCH_HEAD')
    code, log = command(
        box.root,
        'git',
        '-c',
        'user.name=SE Execution',
        '-c',
        'user.email=execution@localhost',
        '-c',
        f'core.hooksPath={os.devnull}',
        'rebase',
        new_base,
        test=True,
    )
    if code:
        conflicts = [c for c in box.git('diff', '--name-only', '--diff-filter=U', check=False).splitlines() if c]
        box.git('rebase', '--abort', check=False)
        job['status'] = 'blocked'
        record(job, '变基冲突', f'与远端 {base_branch} 存在冲突', conflicts=conflicts, log=log[-2400:])
        raise ValueError('变基存在冲突，已中止并保留原分支：' + (', '.join(conflicts) or log[-400:]))
    job['base'] = new_base
    job['head'] = box.git('rev-parse', 'HEAD')
    tests = _regression_tests(job)
    ok, reg_log = verify(job, box, dict(id='集成'), 'regression', tests)
    if not ok or box.git('status', '--porcelain'):
        job['status'] = 'blocked'
        record(job, '阻断', '变基后回归未通过：' + reg_log[-800:])
        raise ValueError('变基后集成回归未通过')
    job['status'] = 'verified'
    record(job, 'Gate', '变基并回归通过', commit=job['head'], base=new_base, diff=box.git('diff', new_base, 'HEAD'))
    return dict(status=job['status'], base=job['base'], head=job['head'])


def fetch_ci_failure_log(job) -> str:
    failed = [
        c for c in (job.get('checks') or [])
        if c.get('state') in ('FAILURE', 'ERROR', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE')
    ]
    repo = job['remote'].split('github.com/')[1] if 'github.com/' in (job.get('remote') or '') else ''
    logs = []
    seen_runs = set()
    for check in failed:
        url = check.get('url') or ''
        m = re.search(r'/actions/runs/(\d+)', url)
        if m and repo and m.group(1) not in seen_runs and len(seen_runs) < 2:
            run_id = m.group(1)
            seen_runs.add(run_id)
            try:
                code, out = command(ROOT, 'gh', 'run', 'view', run_id, '--repo', repo, '--log-failed', timeout=35, test=True)
                if code == 0 and out:
                    logs.append(f'=== Actions Run {run_id} ({check.get("name")}) ===\n{out[-3000:]}')
                    continue
            except (ValueError, subprocess.SubprocessError):
                pass
        logs.append(f"- {check.get('name')}: {check.get('state')} {url}".strip())
    return '\n\n'.join(logs) or 'GitHub CI 检查未通过，未捕获到详细日志。'


def fix_ci_run(job, note: str = '', max_attempts: int = 3):
    try:
        repo_dir = DATA / job['id'] / 'repo'
        if not (repo_dir / '.git').exists():
            raise ValueError('本地隔离仓库不存在，无法回修 CI')
        box = Sandbox(repo_dir)
        box.git('reset', '--hard', 'HEAD')
        box.git('clean', '-fd')
        job['status'] = 'running'
        ci_log = fetch_ci_failure_log(job)
        record(job, 'CI 诊断', '已拉取 CI 失败日志，分派定向修复', log=ci_log[-5500:], note=note)

        allowed = sorted({n['source'] for n in job['nodes']})
        tests = _regression_tests(job)
        git_policy = project_policy({'target_stack': {'backend': 'fastapi'}, 'name': job.get('title') or 'SE Studio Git Delivery'})
        prompt_policy = compact_policy_for_prompt(git_policy, allowed)
        read = lambda f: resolve_file(box.root, f).read_text(encoding='utf8')
        feedback = '\n\n'.join(filter(None, [f'人工补充说明：{note.strip()}' if note and note.strip() else '', ci_log]))

        for attempt in range(max_attempts):
            _check_cancelled(job)
            record(job, 'Router', f'CI 红灯自动回修 · 第 {attempt + 1} 轮', attempt=attempt + 1)
            sources = {p: read(p) for p in allowed}
            test_contents = {p: read(p) for p in sorted({n['test'] for n in job['nodes']})}
            result = model(
                job,
                dict(id='CI修复', goal=job['title']),
                'DEV Agent',
                '仅修改 allowed 中已有的实现文件，严格遵守 project_policy 中的安全与编码规范，针对 GitHub CI 失败日志做最小定向修复，严禁修改测试或绕过校验。输出 JSON {"edits":[{"path":"指定路径","before":"精确唯一的原文片段","after":"替换文本"}]}。',
                dict(allowed=allowed, sources=sources, tests=test_contents, failure=feedback, project_policy=prompt_policy),
            )
            try:
                apply_edits(box, allowed, result['edits'])
            except ValueError as exc:
                feedback = str(exc)
                continue
            policy_errors = [
                v for v in check_files_against_policy(box.root, allowed, git_policy)
                if v.get('severity', 'error') == 'error'
            ]
            if policy_errors:
                feedback = '\n'.join(
                    f"{v['path']}:{v['line']}: {v['reason']} | 修改建议：{v['suggestion']}"
                    for v in policy_errors[:4]
                )
                record(job, 'policy_gate', 'CI修复', passed=False, violations=policy_errors[:4], log=feedback[-2400:])
                continue
            ok, feedback = verify(job, box, dict(id='CI修复'), 'green', tests)
            if ok:
                break
        else:
            raise ValueError('CI 自动回修预算耗尽，需要人工处理')

        changed = sorted(set(box.git('diff', '--name-only').splitlines()))
        if not changed or not set(changed) <= set(allowed) or box.git('ls-files', '--others', '--exclude-standard'):
            raise ValueError('CI 修复未产生合法的受控文件变更')
        job['head'] = commit(box, changed, 'fix(ci): ' + job['title'][:60])
        job['status'] = 'verified'
        record(job, 'Gate', 'CI 回修并通过本地回归', commit=job['head'], diff=box.git('diff', job['base'], 'HEAD'))
    except CancelledRun as exc:
        job['status'] = 'cancelled'
        record(job, '取消', str(exc)[:1200])
    except Exception as exc:
        job['status'] = 'blocked'
        record(job, '阻断', str(exc)[:1200])


def cleanup_job_repo(key: str, *, keep_evidence: bool = True) -> dict:
    with _STATE_LOCK:
        if key in _ACTIVE_JOBS:
            raise HTTPException(409, '任务正在运行中，无法清理本地仓库')
    job_dir, job = _load_job(key)
    repo_dir = job_dir / 'repo'
    removed_repo = repo_dir.exists()
    if removed_repo:
        _rmtree_force(repo_dir)
    if keep_evidence:
        if removed_repo or not job.get('repo_cleaned'):
            job['repo_cleaned'] = True
            save(job)
        return dict(id=key, removed_repo=removed_repo, keep_evidence=True)
    _rmtree_force(job_dir)
    return dict(id=key, removed_repo=True, keep_evidence=False)


def prune_old_repos(keep_days: int = 7) -> list[str]:
    now = datetime.now(timezone.utc)
    pruned = []
    for run_file in list(DATA.glob('*/run.json')):
        key = run_file.parent.name
        with _STATE_LOCK:
            if key in _ACTIVE_JOBS:
                continue
        try:
            job = json.loads(run_file.read_text(encoding='utf8'))
        except (OSError, ValueError):
            continue
        if job.get('repo_cleaned') or not (run_file.parent / 'repo').exists():
            continue
        if job.get('status') not in ('merged', 'passed', 'cancelled'):
            continue
        try:
            created = datetime.fromisoformat(job['created'])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if (now - created).total_seconds() >= keep_days * 86400:
            cleanup_job_repo(key, keep_evidence=True)
            pruned.append(key)
    return pruned


def publish(job,box):
    if not job['events'] or job['events'][-1].get('commit')!=job['head'] or job['events'][-1]['action']!='Gate':
        raise ValueError('缺少当前提交的审查证据')
    if box.git('rev-parse','HEAD')!=job['head'] or binding()!=job['remote']:
        raise ValueError('提交或仓库已变化')
    if box.git('status','--porcelain') or box.git('remote','get-url','--push','origin') != job['remote']+'.git':
        raise ValueError('本地文件或推送目标已变化')
    base_branch=validate_branch_name(job.get('base_branch') or 'main')
    target_branch=validate_branch_name(job.get('target_branch') or base_branch)
    remote_head=command(box.root,'git','ls-remote','origin',f'refs/heads/{base_branch}')[1].strip()
    remote_sha=remote_head.split()[0] if remote_head else ''
    if remote_sha!=job['base']:
        raise ValueError('远端基线已更新或分支不存在，请重新验证')
    existing_pr = job.get('pr')
    command(box.root,'git','push','origin','HEAD:refs/heads/'+job['branch'])
    if existing_pr:
        job['status']='ci'
        record(job,'PR 更新',existing_pr,commit=job['head'])
    else:
        repo=job['remote'].split('github.com/')[1]
        job['pr']=command(box.root,'gh','pr','create','--repo',repo,'--head',job['branch'],'--base',target_branch,
                          '--title',job['title'],'--body','由 SE Studio 增量流水线生成。已验证旧版测试失败、实现修复和集成回归。\n\n'+'\n'.join('- '+n['goal'] for n in job['nodes']))[1].splitlines()[-1]
        job['status']='ci'
        record(job,'PR',job['pr'])


def check_results(job, data):
    expected_base = job.get('target_branch') or job.get('base_branch') or 'main'
    if data['headRefOid'] != job['head'] or data['baseRefName'] != expected_base:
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
        from .observability import git_delivery_observability
        rows=[]
        for p in DATA.glob('*/run.json'):
            item=json.loads(p.read_text(encoding='utf8'))
            item['observability']=git_delivery_observability(item)
            rows.append(item)
        default_branch, branches = list_branches()
        return dict(remote=binding(), default_branch=default_branch, branches=branches,
                    runs=sorted(rows,key=lambda j:j['created'],reverse=True)[:12])

    @router.post('',status_code=202)
    def start(request:Request,change:Change):
        _require_local_client(request, 'trusted-local-run')
        try:
            nodes=plan(change)
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        base_branch = validate_branch_name(change.base_branch)
        target_branch = (validate_branch_name(change.target_branch)
                         if change.target_branch and change.target_branch.strip()
                         else base_branch)
        key=uuid4().hex[:12]
        job=dict(id=key,created=datetime.now(timezone.utc).isoformat(),remote=binding(),branch='studio/'+key,
                 base_branch=base_branch,target_branch=target_branch,
                 nodes=nodes,events=[],status='running',title=change.title)
        _claim_slot(key)
        def worker():
            try:
                with _job_lock(key):
                    run(job)
            finally:
                _release_slot(key)
        try:
            save(job)
            threading.Thread(target=worker,daemon=True).start()
        except Exception:
            _release_slot(key)
            raise
        return dict(id=key)

    @router.post('/cleanup')
    def cleanup_old(request:Request, keep_days:int=7):
        _require_local_client(request, 'cleanup-old-repos')
        if keep_days < 0:
            raise HTTPException(422, 'keep_days 不能为负数')
        pruned = prune_old_repos(keep_days)
        return dict(pruned=pruned, count=len(pruned))

    @router.post('/{key}/cancel')
    def cancel(key:str, request:Request):
        _require_local_client(request, 'cancel-run')
        _, job = _load_job(key)
        with _STATE_LOCK:
            ev = _CANCEL_EVENTS.get(key)
            if ev is not None:
                ev.set()
                return dict(id=key, status='cancelling')
        with _job_lock(key):
            _, current = _load_job(key)
            if current.get('status') == 'running':
                current['status'] = 'cancelled'
                record(current, '取消', '任务已在静默状态下人工取消')
                return dict(id=key, status='cancelled')
        return dict(id=key, status=job.get('status'))

    @router.post('/{key}/resume', status_code=202)
    def resume(key:str, body:ResumeRequest, request:Request):
        _require_local_client(request, 'resume-blocked')
        job_dir, job = _load_job(key)
        if job.get('status') not in ('blocked', 'cancelled'):
            raise HTTPException(409, '仅支持对已阻断或已取消的任务续跑')
        if not (job_dir / 'repo' / '.git').exists():
            raise HTTPException(409, '本地克隆目录不存在或已清理，无法续跑')
        _claim_slot(key)
        def worker():
            try:
                with _job_lock(key):
                    _, latest = _load_job(key)
                    resume_run(latest, body.note, body.extra_attempts)
            finally:
                _release_slot(key)
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            _release_slot(key)
            raise
        return dict(id=key, status='running')

    @router.post('/{key}/rebase')
    def rebase(key:str, request:Request):
        _require_local_client(request, 'rebase-base')
        job_dir, _ = _load_job(key)
        with _STATE_LOCK:
            if key in _ACTIVE_JOBS:
                raise HTTPException(409, '任务正在运行中，请稍后变基')
        with _job_lock(key):
            _, job = _load_job(key)
            if job.get('status') not in ('verified', 'blocked', 'stale'):
                raise HTTPException(409, '当前状态不支持基线变基')
            repo_dir = job_dir / 'repo'
            if not (repo_dir / '.git').exists():
                raise HTTPException(409, '本地克隆目录不存在或已清理')
            try:
                return rebase_job(job, Sandbox(repo_dir))
            except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                raise HTTPException(409, str(exc)) from exc

    @router.post('/{key}/fix-ci', status_code=202)
    def fix_ci(key:str, body:FixCiRequest, request:Request):
        _require_local_client(request, 'fix-ci')
        job_dir, job = _load_job(key)
        if job.get('status') != 'failed' or not job.get('pr'):
            raise HTTPException(409, '仅支持对 CI 失败且已创建 PR 的任务回修')
        if not (job_dir / 'repo' / '.git').exists():
            raise HTTPException(409, '本地克隆目录不存在或已清理')
        _claim_slot(key)
        def worker():
            try:
                with _job_lock(key):
                    _, latest = _load_job(key)
                    fix_ci_run(latest, body.note, body.max_attempts)
            finally:
                _release_slot(key)
        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            _release_slot(key)
            raise
        return dict(id=key, status='running')

    @router.post('/{key}/merge')
    def merge_pr(key:str, head:str, request:Request):
        _require_local_client(request, 'approve-merge')
        _load_job(key)
        with _STATE_LOCK:
            if key in _ACTIVE_JOBS:
                raise HTTPException(409, '任务正在运行中')
        with _job_lock(key):
            _, job = _load_job(key)
            if job.get('status') != 'passed' or not job.get('pr') or job.get('head') != head:
                raise HTTPException(409, '仅允许在 CI 通过且提交匹配时合并 PR')
            try:
                command(ROOT, 'gh', 'pr', 'merge', job['pr'], '--squash', timeout=45)
            except (ValueError, subprocess.TimeoutExpired) as exc:
                raise HTTPException(502, str(exc)) from exc
            job['status'] = 'merged'
            record(job, '合并', job['pr'], commit=job['head'])
            return dict(status='merged', pr=job['pr'], commit=job['head'])

    @router.delete('/{key}')
    def cleanup_single(key:str, request:Request, keep_evidence:bool=True):
        _require_local_client(request, 'cleanup-run')
        return cleanup_job_repo(key, keep_evidence=keep_evidence)

    @router.post('/{key}/publish')
    def release(key:str,head:str,request:Request):
        _require_local_client(request, 'reviewed-diff')
        job_dir, _ = _load_job(key)
        with _job_lock(key):
            _, job = _load_job(key)
            if job['status']!='verified' or job['head']!=head:
                raise HTTPException(409,'请核对最新提交')
            try:
                publish(job,Sandbox(job_dir/'repo'))
            except (RuntimeError,ValueError,subprocess.TimeoutExpired) as exc:
                raise HTTPException(409,str(exc)) from exc
            return job['pr']

    @router.post('/{key}/checks')
    def refresh(key:str,request:Request):
        require_local(request)
        if request.headers.get('x-studio-intent')!='refresh-ci' or not re.fullmatch('[a-f0-9]{12}',key):
            raise HTTPException(403,'仅允许本地刷新')
        _, job = _load_job(key)
        if not job.get('pr'):
            raise HTTPException(409,'还未创建 PR')
        try:
            raw=command(ROOT,'gh','pr','view',job['pr'],'--json','headRefOid,baseRefName,statusCheckRollup',timeout=25)[1]
        except (ValueError,subprocess.TimeoutExpired) as exc:
            raise HTTPException(502,str(exc)) from exc
        status,checks=check_results(job,json.loads(raw))
        with _job_lock(key):
            _, latest = _load_job(key)
            if latest.get('checks')!=checks or latest['status']!=status:
                latest.update(status=status,checks=checks)
                record(latest,'GitHub CI',status,commit=latest['head'],checks=checks)
            return dict(status=latest['status'],checks=latest.get('checks', checks))

    return router
