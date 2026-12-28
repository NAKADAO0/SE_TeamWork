"""Additional commands for the loopback-only conversational sandbox."""
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import storage, chat_models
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


class RewindRequest(BaseModel):
    target: str = Field(pattern=r'^(design_end|execution_start)$')


class ContractChange(Iteration):
    contract: str
    additions: dict[str,dict]
    confirm_digest: str | None = None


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
        raise HTTPException(403, '仅限本机访问')


def checked_report(engine, rid, commit):
    state = engine.read(rid)
    report = state.get('report') or {}
    if (not commit or state.get('status') != 'complete' or not report.get('passed')
            or report.get('commit_sha') != commit):
        raise HTTPException(409, '请先完成当前版本的构建、测试并核对提交')
    from . import chat_guard
    store = getattr(engine, 'chat_store', None)
    chat_guard.require(engine, rid, state, storage.read(store, rid) if store else None)
    if 'checks' in report:
        from .acceptance import valid_evidence
        if not valid_evidence(report, commit, state['options'].get('acceptance_digest')):
            raise HTTPException(409, '验收证据缺失或与当前基线不一致')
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
        return create_iteration(rid,body,request)

    @router.post('/runs/{rid}/rerun-execution', status_code=201)
    def rerun_execution(rid: str, request: Request):
        import copy
        from . import preflight_repair

        require_local(request)
        engine = core_for(store)
        parent = storage.read(store, rid)
        design = parent.get('detailed_design')
        ref = parent.get('plan_ref') or {}
        if not design or not ref.get('plan_id'):
            raise HTTPException(409, '缺少可复用的详细设计与任务计划')
        plan = copy.deepcopy(store.read(ref['plan_id'], ref.get('revision', 1))['plan'])
        repaired_plan, repairs = preflight_repair.diagnose_and_repair(
            design,
            plan,
            validator=engine.validate,
            provider=None,
        )
        blockers = preflight_repair.find_preflight_blockers(design, repaired_plan, validator=engine.validate)
        if blockers:
            raise HTTPException(422, '；'.join(f"[{b['rule_id']}] {b['message']}" for b in blockers))
        plan = repaired_plan
        child = 'RUN-' + uuid4().hex[:12]
        new_ref = dict(plan_id='PLAN-' + uuid4().hex[:12], revision=1)
        plan.update(new_ref)
        plan.pop('status', None)
        with transaction(store) as db:
            db.execute("INSERT INTO plans VALUES (?,1)", (new_ref['plan_id'],))
            db.execute("INSERT INTO revisions VALUES (?,1,?)", (new_ref['plan_id'], json.dumps(plan, ensure_ascii=False)))
        validation = adapter.validate(new_ref)
        if validation.get('errors'):
            raise HTTPException(422, str(validation['errors'])[:900])
        execution = adapter.compile(new_ref)
        exec_id = execution.get('execution_plan_id')
        if exec_id:
            adapter.confirm(new_ref, exec_id)
        else:
            with transaction(store) as db:
                db.execute(
                    "INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)",
                    (new_ref['plan_id'], 1, 'confirmation', json.dumps({'execution_plan_id': ''}, ensure_ascii=False)),
                )
        if repairs:
            with transaction(store) as db:
                db.execute(
                    "INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)",
                    (new_ref['plan_id'], 1, 'preflight_repair', json.dumps({'from_run': rid, 'repairs': repairs}, ensure_ascii=False)),
                )

        project = parent.get('project_id', rid)
        ts = storage.now()
        reuse_keys = (
            'source', 'input_mode', 'spec', 'stages', 'artifacts', 'detailed_design',
            'input_brief', 'roundtable', 'roundtable_messages', 'review_history',
            'coordinated', 'role_memories', 'orchestration_config', 'answers',
            'feedback', 'decision_ledger', 'stage_budgets', 'project_rules', 'contract_reviews',
            'turbo', 'auto_supervise', 'visual_review', 'search_config',
        )
        state = {key: copy.deepcopy(parent[key]) for key in reuse_keys if key in parent}
        # An empty legacy rule book cannot certify the newly compiled plan.
        rules = state.get("project_rules") or {}
        if not (rules.get("structured") or rules.get("detailed_rules") or rules.get("domain_invariants")):
            state.pop("project_rules", None)
            state.pop("contract_reviews", None)
        from . import recovery
        revisions = [e for e in recovery.history(engine,rid)
                     if e['kind']=='arbitration_decision' and e.get('action')=='request_baseline_revision']
        if revisions:
            rules = copy.deepcopy(parent.get('project_rules') or {})
            rules.pop('frozen_by', None)
            state['project_rules'] = dict(rules,status='draft',revision=int(rules.get('revision') or 1)+1)
            state['baseline_revision'] = dict(parent=rid, previous_digest=rules.get('digest'),
                conflicts=[e['conflict_id'] for e in revisions], reasons=[e['reason'] for e in revisions])
        if parent.get('project_template'):
            tpl = copy.deepcopy(parent['project_template'])
            tpl['status'] = 'draft'
            state['project_template'] = tpl
        state.update(
            id=child,
            project_id=project,
            created_at=ts,
            updated_at=ts,
            stage='confirmation',
            status='complete',
            sequence=0,
            executions=[],
            plan_ref=new_ref,
            validation=validation,
            execution=execution,
            error=None,
            pause_requested=False,
            flow_config={},
            rerun_from=rid,
        )
        if parent.get('workspace'):
            parent_dir = Path(parent['workspace']).parent
            if parent_dir.is_dir():
                state['workspace'] = str(engine.bind_directory(child, parent_dir))
        with transaction(store) as db:
            rows = db.execute(
                "SELECT body FROM studio_runs WHERE json_valid(body) AND (id=? OR json_extract(body,'$.project_id')=?)",
                (project, project),
            ).fetchall()
            state['version'] = 1 + max((int(json.loads(row[0]).get('version') or 0) for row in rows), default=0)
            db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (child, state['updated_at'], json.dumps(state, ensure_ascii=False)))
            chat_models.inherit(db, rid, child)
        result = storage.change(store, child, 'rerun.created', dict(parent=rid, plan_ref=new_ref, repairs=repairs))
        if state.get('turbo') and state.get('auto_supervise') and hasattr(store, 'register_supervision'):
            store.register_supervision(child)
        return result

    @router.post('/runs/{rid}/rewind', status_code=201)
    def rewind_run(rid: str, body: RewindRequest, request: Request):
        if body.target == 'execution_start':
            return rerun_execution(rid, request)

        import copy

        require_local(request)
        engine = core_for(store)
        parent = storage.read(store, rid)
        if not parent.get('detailed_design'):
            raise HTTPException(409, '当前运行尚未完成详细设计，无法回退到需求与设计结束节点')

        child = 'RUN-' + uuid4().hex[:12]
        project = parent.get('project_id', rid)
        ts = storage.now()
        keep_stages = ('input', 'requirements', 'product', 'detailed_design')
        state = {
            key: copy.deepcopy(parent[key])
            for key in (
                'source', 'input_mode', 'spec', 'input_brief', 'detailed_design',
                'roundtable', 'coordinated', 'answers', 'feedback',
                'orchestration_config', 'stage_budgets',
                'turbo', 'auto_supervise', 'visual_review', 'search_config',
            )
            if key in parent
        }
        if isinstance(state.get('stage_budgets'), dict) and 'architecture' in state['stage_budgets']:
            arch_budget = dict(state['stage_budgets']['architecture'])
            arch_budget['used'] = 0
            state['stage_budgets']['architecture'] = arch_budget
        parent_stages = parent.get('stages') or {}
        state['stages'] = {
            k: copy.deepcopy(parent_stages[k])
            for k in ('input', 'requirements', 'product')
            if k in parent_stages
        }
        state['artifacts'] = [
            copy.deepcopy(a) for a in (parent.get('artifacts') or [])
            if isinstance(a, dict) and a.get('stage_id') in keep_stages
        ]
        state['roundtable_messages'] = [
            copy.deepcopy(m) for m in (parent.get('roundtable_messages') or [])
            if isinstance(m, dict) and m.get('stage') in keep_stages
        ]
        state['decision_ledger'] = [
            copy.deepcopy(d) for d in (parent.get('decision_ledger') or [])
            if isinstance(d, dict) and d.get('stage_id') in keep_stages
        ]
        state['review_history'] = [
            copy.deepcopy(r) for r in (parent.get('review_history') or [])
            if isinstance(r, dict) and r.get('stage_id') in keep_stages
        ]
        state['executions'] = [
            copy.deepcopy(e) for e in (parent.get('executions') or [])
            if isinstance(e, dict) and e.get('stage_id') not in ('architecture', 'planning', 'confirmation', 'execution')
        ]
        if isinstance(parent.get('role_memories'), dict):
            state['role_memories'] = {
                k: copy.deepcopy(v) for k, v in parent['role_memories'].items()
                if k not in ('architect', 'architecture', 'planning', 'planner')
            }
        if parent.get('project_template'):
            tpl = copy.deepcopy(parent['project_template'])
            tpl['status'] = 'draft'
            state['project_template'] = tpl

        state.update(
            id=child,
            project_id=project,
            created_at=ts,
            updated_at=ts,
            stage='architecture',
            status='ready',
            sequence=0,
            planning_epoch=1,
            plan_ref=None,
            validation=None,
            execution=None,
            error=None,
            pause_requested=False,
            flow_config={},
            rewind_from=rid,
            rewind_target='design_end',
        )
        if parent.get('workspace'):
            parent_dir = Path(parent['workspace']).parent
            if parent_dir.is_dir():
                state['workspace'] = str(engine.bind_directory(child, parent_dir))
        with transaction(store) as db:
            rows = db.execute(
                "SELECT body FROM studio_runs WHERE json_valid(body) AND (id=? OR json_extract(body,'$.project_id')=?)",
                (project, project),
            ).fetchall()
            state['version'] = 1 + max((int(json.loads(row[0]).get('version') or 0) for row in rows), default=0)
            db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (child, state['updated_at'], json.dumps(state, ensure_ascii=False)))
            chat_models.inherit(db, rid, child)
        result = storage.change(store, child, 'rewind.created', dict(parent=rid, target='design_end'))
        if state.get('turbo') and state.get('auto_supervise') and hasattr(store, 'register_supervision'):
            store.register_supervision(child)
        return result

    @router.post('/runs/{rid}/contract-proposals')
    def propose(rid: str, body: ContractChange, request: Request):
        return create_iteration(rid,body,request)

    def create_iteration(rid,body,request):
        require_local(request)
        engine = core_for(store)
        parent = storage.read(store, rid)
        sha = (parent.get('architecture_checkpoint') or {}).get('commit_sha')
        if not sha and parent.get('plan_ref'):
            from ..review import review_router
            from .release import approved_commit
            pref = parent['plan_ref']
            read_review = next(route.endpoint for route in review_router(store).routes if 'GET' in route.methods)
            try:
                rev = read_review(pref['plan_id'], pref['revision'])
                candidate_sha = ((engine.read(rid).get('report') or {}).get('commit_sha'))
                if candidate_sha and approved_commit(rev, candidate_sha):
                    sha = candidate_sha
            except HTTPException:
                sha = None
        checked_report(engine, rid, sha)
        design = parent['detailed_design']
        if design['target_stack'].get('backend') not in ('windows-desktop','fastapi','multi-component') or not body.change.strip():
            raise HTTPException(422, '当前增量迭代支持多组件、FastAPI Web 和 Windows 桌面应用，请填写变更需求')
        ref = parent['plan_ref']
        plan = store.read(ref['plan_id'], ref['revision'])['plan']
        try:
            if isinstance(body,ContractChange):
                from .iterations import proposal
                from .contracts import Registry
                if not design.get("engineering_v2"):
                    raise ValueError("需要多组件工程")
                registry = Registry(design["engineering_v2"],engine.workspace(rid).root)
                proposed = proposal(plan,design,registry,sha,body.contract,body.additions,body.change)
                if not body.confirm_digest:
                    return proposed
                if proposed["digest"] != body.confirm_digest:
                    raise HTTPException(409,"提案已变化，请重新确认")
                for item in design["engineering_v2"]["contracts"]:
                    if item["id"] == body.contract:
                        item["version"] = proposed["version"]
                delta = dict(proposed["delta"], proposal=proposed)
            else:
                with chat_models.scope(store, rid):
                    delta = impact(engine.provider, plan, design, body.change,
                                   lambda usage:engine.emit(rid, 'model.usage', dict(node='impact', usage=usage)))
        except chat_models.Blocked as exc:
            raise HTTPException(409, exc.args[0]) from exc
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
            chat_models.inherit(db, rid, child)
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
        execution = engine.read(rid)
        rel_manifest = None
        rel_digest = None
        if (execution.get('design') or {}).get('engineering_v2'):
            from .release import sha, source_candidate
            try:
                data, rel_manifest = source_candidate(workspace, execution)
                rel_digest = sha(data)
            except (OSError, ValueError, RuntimeError):
                rel_manifest = None
        else:
            from .release import single_stack_manifest
            rel_manifest = single_stack_manifest(workspace, execution)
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
                release_manifest=rel_manifest,
                release_digest=rel_digest,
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
