"""Additional commands for the loopback-only conversational sandbox."""
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import storage
from .execution_api import core_for
from .iterations import impact
from .workspace_git import bind_workspace_remote, publish_workspace_commit, workspace_git_status
from ..workflow import transaction


class Directory(BaseModel):
    path: str = Field(min_length=1, max_length=1024)


class Checkpoint(BaseModel):
    commit_sha: str = Field(pattern=r'^[0-9a-f]{40}$')
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=1, max_length=1200)


class Iteration(BaseModel):
    change: str = Field(min_length=2, max_length=2400)


class WorkspaceGitConfig(BaseModel):
    remote: str = Field(min_length=1, max_length=400)
    base_branch: str = Field(default='main', min_length=1, max_length=120)
    branch_prefix: str = Field(default='studio/release', min_length=1, max_length=120)


class WorkspaceGitPublish(BaseModel):
    commit_sha: str = Field(pattern=r'^[0-9a-f]{40}$')
    branch: str | None = Field(default=None, max_length=120)
    tag: str | None = Field(default=None, max_length=80)
    create_pr: bool = False
    pr_title: str | None = Field(default=None, max_length=120)
    note: str = Field(default='', max_length=1200)
    publisher: str = Field(default='local', max_length=80)


def require_local(request):
    origin = request.headers.get('origin')
    if (request.url.hostname not in ('127.0.0.1', 'localhost', 'testserver')
            or (origin and origin != str(request.base_url).rstrip('/'))):
        raise HTTPException(403, '仅限本机沙盒')


def checked_report(engine, rid, commit):
    state = engine.read(rid)
    report = state.get('report') or {}
    if (not commit or state.get('status') != 'complete' or not report.get('passed')
            or report.get('commit_sha') != commit):
        raise HTTPException(409, '请先完成当前版本的构建、测试并核对提交')
    root = engine.workspace(rid)
    if root.git('rev-parse', 'HEAD') != commit or root.git('status','--porcelain'):
        raise HTTPException(409, '本地文件或提交已变化，不能沿用原测试结果')
    return report


def iteration_router(store, adapter):
    router = APIRouter()

    @router.post('/directory-picker')
    def pick(request: Request):
        require_local(request)
        script = ("import tkinter as tk; from tkinter import filedialog; "
                  "r=tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
                  "print(filedialog.askdirectory(parent=r,mustexist=True,title='选择 Studio 项目父目录')); r.destroy()")
        try:
            result = subprocess.run([sys.executable, '-X', 'utf8', '-c', script],
                                    encoding='utf8', capture_output=True, check=True, timeout=120)
            return dict(path=result.stdout.strip())
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, '目录选择器不可用，请直接输入绝对路径') from exc

    @router.put('/runs/{rid}/workspace')
    def bind(rid: str, body: Directory, request: Request):
        require_local(request)
        storage.read(store, rid)
        try:
            target = core_for(store).bind_directory(rid, Path(body.path.strip()))
        except (OSError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return storage.change(store, rid, 'workspace.bound', mutate=lambda s:s.update(workspace=str(target)))

    @router.post('/runs/{rid}/checkpoint')
    def sign(rid: str, body: Checkpoint, request: Request):
        require_local(request)
        state = storage.read(store, rid)
        report = checked_report(core_for(store), rid, body.commit_sha)
        if not body.note.strip() or not body.reviewer.strip():
            raise HTTPException(422, '请填写审查人和审查意见')
        record = dict(**body.model_dump(), time=storage.now(), plan_ref=state['plan_ref'],
                      exe_sha256=(report.get('exe') or {}).get('sha256'))
        return storage.change(store, rid, 'architecture.signed', record,
                              lambda s:s.update(architecture_checkpoint=record), state['sequence'])

    @router.post('/runs/{rid}/iterations', status_code=201)
    def iterate(rid: str, body: Iteration, request: Request):
        require_local(request)
        engine = core_for(store)
        parent = storage.read(store, rid)
        sha = (parent.get('architecture_checkpoint') or {}).get('commit_sha')
        checked_report(engine, rid, sha)
        design = parent['detailed_design']
        if design['target_stack'].get('backend') not in ('windows-desktop','fastapi') or not body.change.strip():
            raise HTTPException(422, '当前增量迭代支持 FastAPI Web 和 Windows 桌面应用，请填写变更需求')
        ref = parent['plan_ref']
        plan = store.read(ref['plan_id'], ref['revision'])['plan']
        try:
            delta = impact(engine.provider, plan, design, body.change,
                           lambda usage:engine.emit(rid, 'model.usage', dict(node='impact', usage=usage)))
        except (ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(422, '无法确定增量范围：'+str(exc)[:900]) from exc
        checked_report(engine, rid, sha)
        child = 'RUN-'+uuid4().hex[:12]
        new_ref = dict(plan_id='PLAN-'+uuid4().hex[:12], revision=1)
        plan.update(new_ref)
        plan.pop('status', None)
        for task in plan['tasks']:
            if task['id'] in delta['tasks']:
                task['description'] = task.get('description', '') + '\n本次变更：' + body.change
                task['acceptance'] = [*task.get('acceptance', []), body.change]
        engine.validate(design, plan)
        with transaction(store) as db:
            db.execute("INSERT INTO plans VALUES (?,1)", (new_ref['plan_id'],))
            db.execute("INSERT INTO revisions VALUES (?,1,?)", (new_ref['plan_id'], json.dumps(plan, ensure_ascii=False)))
        validation = adapter.validate(new_ref)
        if validation.get('errors'):
            raise HTTPException(422, str(validation['errors'])[:900])
        execution = adapter.compile(new_ref)
        project = parent.get('project_id', rid)
        state = {key:parent[key] for key in ('source','input_mode','spec','stages','artifacts','detailed_design',
                 'input_brief','roundtable','coordinated','orchestration_config','answers','feedback') if key in parent}
        state.update(id=child, project_id=project, created_at=storage.now(), updated_at=storage.now(),
                     stage='confirmation', status='awaiting_confirmation', sequence=0, executions=[],
                     plan_ref=new_ref, validation=validation, execution=execution, error=None, pause_requested=False,
                     iteration=dict(parent=rid, baseline=sha, change=body.change, delta=delta))
        if parent.get('workspace'):
            state['workspace'] = str(engine.bind_directory(child, Path(parent['workspace']).parent))
        with transaction(store) as db:
            rows = db.execute("SELECT body FROM studio_runs WHERE json_valid(body) AND json_extract(body,'$.project_id')=?",(project,))
            state['version'] = 1 + max((json.loads(row[0])['version'] for row in rows), default=0)
            db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (child, state['updated_at'], json.dumps(state, ensure_ascii=False)))
        return storage.change(store, child, 'iteration.created', dict(parent=rid, baseline=sha))

    @router.get('/runs/{rid}/git-status')
    def git_status(rid: str, request: Request):
        require_local(request)
        state = storage.read(store, rid)
        engine = core_for(store)
        execution = engine.read(rid)
        root = engine.directory_for(rid)
        workspace = engine.workspace(rid) if (root / '.git').exists() else None
        return workspace_git_status(state, execution, workspace)

    @router.put('/runs/{rid}/git-remote')
    def bind_git_remote(rid: str, body: WorkspaceGitConfig, request: Request):
        require_local(request)
        if request.headers.get('x-studio-intent') != 'bind-workspace-git':
            raise HTTPException(403, '需要本地显式确认绑定 Git 远端')
        storage.read(store, rid)
        engine = core_for(store)
        root = engine.directory_for(rid)
        workspace = engine.workspace(rid) if (root / '.git').exists() else None
        try:
            bound = bind_workspace_remote(workspace, body.remote, body.base_branch, body.branch_prefix)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

        def mutate(s):
            existing = dict(s.get('git_delivery') or {})
            releases = list(existing.get('releases') or [])
            s['git_delivery'] = {**bound, 'releases': releases}

        return storage.change(store, rid, 'git.remote_bound', dict(bound), mutate)

    @router.post('/runs/{rid}/git-publish')
    def publish_git(rid: str, body: WorkspaceGitPublish, request: Request):
        require_local(request)
        client_host = request.client.host if request.client else ''
        if request.headers.get('x-studio-intent') != 'publish-workspace-git' or client_host not in ('127.0.0.1', '::1', 'testclient'):
            raise HTTPException(403, '仅允许本机审查后推送 Git')
        state = storage.read(store, rid)
        engine = core_for(store)
        checked_report(engine, rid, body.commit_sha)
        workspace = engine.workspace(rid)
        try:
            release = publish_workspace_commit(
                state,
                workspace,
                body.commit_sha,
                branch=body.branch,
                tag=body.tag,
                create_pr=body.create_pr,
                pr_title=body.pr_title,
                note=body.note,
                publisher=body.publisher,
            )
        except ValueError as exc:
            message = str(exc)
            code = 409 if any(k in message for k in ('绑定', '一致', '变化', '初始化')) else 422
            raise HTTPException(code, message) from exc
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(502, str(exc)) from exc

        def mutate(s):
            cfg = dict(s.get('git_delivery') or {})
            releases = [*list(cfg.get('releases') or []), release]
            cfg['releases'] = releases
            s['git_delivery'] = cfg

        storage.change(store, rid, 'git.published', dict(release), mutate)
        return release

    return router
