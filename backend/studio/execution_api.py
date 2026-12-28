"""REST/SSE contract for the real local execution core."""
import asyncio
import hashlib
import io
import json
import os
from backend.chat_mode import chat_enabled
from pathlib import Path
import threading
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Query
from fastapi.responses import StreamingResponse
from pydantic import field_validator, BaseModel, Field, ValidationError

from .execution_core import ExecutionCore
from .sandbox import verification_command, PreviewManager
from .documents import _load_plan_bundle
from .release import approved_commit, candidate_archive
from . import storage, chat_models, chat_guard, arbitration

_init_lock = threading.Lock()


def core_for(store):
    with _init_lock:
        if not hasattr(store, '_execution_core'):
            store._execution_core = ExecutionCore(Path(store.path).parent)
            store._execution_core.chat_store = store
            store._execution_threads = {}
            store._execution_previews = PreviewManager()
        return store._execution_core


def close_execution(store):
    if hasattr(store, '_execution_core'):
        store._execution_previews.close()
        # Do not close a SQLite checkpointer underneath an active generation call.
        threads = list(store._execution_threads.values())
        for thread in threads:
            thread.join(timeout=2)
        if not any(t.is_alive() for t in threads):
            store._execution_core.close()


EXECUTION_TASK_FIELDS = (
    'status', 'files_diff', 'test_summary', 'retry', 'hitl_status',
    'logs', 'context_files', 'token_usage', 'token_usage_kind', 'prompt_preview',
)


def _merge_execution_lanes(dsl, lanes):
    """Merge live execution metadata into the fanned-out DSL lanes.

    The execution core persists its own lane list; replacing ``dsl['swimlanes']``
    with it loses the rich L2 fanout data and makes L2 appear locked after a run.
    Keep the fanout lanes and copy execution state onto the matching task ids.
    """
    lanes = lanes or {}
    swimlanes = dsl.get('swimlanes') or []
    if not swimlanes:
        dsl['swimlanes'] = list(lanes.values())
        return
    by_id = {lane.get('id'): lane for lane in swimlanes}
    for lane_id, executed in lanes.items():
        lane = by_id.get(lane_id)
        if not lane:
            continue
        lane['execution_status'] = executed.get('status')
        if executed.get('sandbox'):
            lane['sandbox'] = executed['sandbox']
        if executed.get('worker_result'):
            lane['worker_result'] = executed['worker_result']
        task_map = {task.get('id'): task for task in (lane.get('tasks') or [])}
        for item in executed.get('tasks') or []:
            target = task_map.get(item.get('id'))
            if target is None:
                continue
            for key in EXECUTION_TASK_FIELDS:
                if key in item:
                    target[key] = item[key]


def real_projection(store, rid, dsl):
    core = getattr(store, '_execution_core', None)
    if not core:
        return dsl
    state = core.read(rid)
    if not state:
        return dsl
    report = state.get('report') or {}
    lanes = state.get('lanes') or {}
    workstreams = (state.get('plan') or {}).get('workstreams') or []
    dsl['execution_state'] = dict(
        status=state['status'],
        checkpoint_id=state.get('checkpoint_id'),
        timing=state.get('timing', {}),
        report=report,
        completed=state['status'] == 'complete',
        workstreams=workstreams,
    )
    dsl['blackboard'].update(state.get('blackboard', {}))
    if workstreams and lanes:
        planned = {lane['id']: lane for lane in dsl.get('swimlanes') or []}
        planned_tasks = {task['id']: task for lane in planned.values() for task in lane.get('tasks', [])}
        if {lane['id']: set(lane['task_ids']) for lane in workstreams} != {
            key: {task['id'] for task in lane.get('tasks', [])} for key, lane in planned.items()
        }:
            dsl['swimlanes'] = [
                {**planned.get(group['id'], {}), **group,
                 'tasks': [dict(planned_tasks.get(task_id, {'id': task_id})) for task_id in group['task_ids']]}
                for group in workstreams
            ]
    _merge_execution_lanes(dsl, lanes)
    for node in (dsl.get('blueprint') or {}).get('nodes') or []:
        if node.get('id') == 'BP-INTEGRATE':
            node['status'] = 'done' if report.get('passed') else (
                'running' if state.get('status') in ('running', 'paused') else 'waiting'
            )
    fanout = dsl.setdefault('fanout_state', {})
    fanout['integration_report'] = report
    fanout['execution_status'] = state['status']
    if lanes and workstreams:
        fanout['execution_lane_count'] = len(workstreams)
    fanout['execution_thread_id'] = f'execution:{rid}'
    # fanout.completed belongs to the fanout step; do not overwrite it with the
    # execution status or L2 becomes unreachable once execution starts.
    return dsl


class Milestone(BaseModel):
    id: str = Field(min_length=1,max_length=80)
    lanes: list[str] = Field(min_length=1)
    checks: list[str]


class ExecutionLimits(BaseModel):
    model_config = {'extra': 'forbid'}
    calls: int = Field(default=200, ge=1, le=10000)
    task_calls: int = Field(default=15, ge=1, le=1000)
    generations: int = Field(default=3, ge=1, le=20)
    debug: int = Field(default=3, ge=1, le=30)
    identical: int = Field(default=2, ge=1, le=10)


class ExecuteBody(BaseModel):
    dynamic_dispatch: bool = True
    early_development: bool = False
    model_parallelism: int = Field(default=4, ge=1, le=16)
    repair_parallelism: int = Field(default=2, ge=1, le=4)
    execution_limits: ExecutionLimits | None = None
    lane_config: dict[str, dict] = Field(default_factory=dict)
    coding_worker_default: Literal["legacy", "codex_workspace"] | None = None

    @field_validator("lane_config")
    @classmethod
    def validate_lanes(cls, value):
        from .coding_worker import validate_lane
        return {lane: validate_lane(lane, config) for lane, config in value.items()}

    milestones: list[Milestone] | None = None
    run_budget: dict[str,int] | None = None
    flow_digest: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout: int = Field(default=60, ge=1, le=300)
    token_budget: int = Field(default=4000, ge=256, le=16000)
    coverage_threshold: float | None = Field(default=None, ge=0, le=100)
    submit_review: bool = False
    verify_command: str | None = Field(default=None, max_length=500)


class PauseBody(BaseModel):
    note: str = Field(default="", max_length=500)


class QuickApproveBody(BaseModel):
    commit_sha: str = Field(pattern=r'^[0-9a-f]{40}$')
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=1, max_length=1200)


class LaneSettings(BaseModel):
    coding_worker: str | None = None
    max_local_repairs: int = Field(default=3, strict=True, ge=0, le=3)
    lane_timeout_s: int = Field(default=1200, strict=True, ge=1, le=1200)

    token_budget: int = Field(default=16000, ge=256, le=16000)
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout: int = Field(default=60, ge=1, le=300)


class DispatchSettings(BaseModel):
    parallelism: int = Field(default=4, ge=1, le=4)
    qa_budget: int = Field(default=3, ge=0, le=3)
    coding_worker_default: Literal["legacy", "codex_workspace"] | None = None


def sandbox_options(state, plan, options):
    config = state.get('orchestration_config', {})
    if 'token_budget' not in config.get('BP-PARSE', {}) and options.get('token_budget') == 4000:
        options['token_budget'] = 16000
    fanout = config.get('BP-FANOUT', {})
    dispatch = DispatchSettings.model_validate(fanout).model_dump()
    default = options.get('coding_worker_default') or dispatch.pop('coding_worker_default')
    dispatch.pop('coding_worker_default', None)
    options.update(dispatch)
    if default:
        options['coding_worker_default'] = default
    for key in ("model_parallelism", "repair_parallelism", "early_development"):
        if key in fanout and key not in options:
            options[key] = getattr(ExecuteBody.model_validate({key: fanout[key]}), key)
    from .coding_worker import validate_lane
    lanes = options.setdefault('lane_config', {})
    for w in plan['workstreams']:
        key = w['id']
        if key in config or key in lanes:
            stored = LaneSettings.model_validate(config.get(key, {})).model_dump(exclude_unset=True)
            lanes[key] = validate_lane(key, {**stored, **lanes.get(key, {})})
    if state.get('repository') and not state.get('iteration'):
        from .chat_delivery import iteration_for
        try:
            options['iteration'] = iteration_for(state, plan)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    elif state.get('iteration'):
        options['iteration'] = state['iteration']
    return options


def _design_with_owned_files(state):
    """Merge strict project_rules owned_files into repo_layout for validation/execution."""
    design = state.get('detailed_design') or {}
    # Already persisted designs predate the target stack validator.
    stack = design.get('target_stack') or {}
    if str(stack.get('backend')).strip().casefold() == 'fastapi':
        design = dict(design, target_stack=dict(stack, backend='fastapi'))
    layout = list(design.get('repo_layout') or [])
    known = {item.get('path') for item in layout if isinstance(item, dict) and isinstance(item.get('path'), str)}
    rules = state.get('project_rules') or {}
    ws_list = (
        ((rules.get('structured') or {}).get('workstreams'))
        or (((rules.get('strict_contract') or {}).get('contract') or {}).get('workstreams'))
        or []
    )
    added = []
    for ws in ws_list:
        if not isinstance(ws, dict):
            continue
        for rel in (ws.get('owned_files') or []):
            if not isinstance(rel, str) or not rel.strip():
                continue
            norm = rel.strip().replace('\\', '/')
            if norm in known:
                continue
            known.add(norm)
            if norm.startswith('tests/'):
                role = 'test'
            elif norm.startswith('static/'):
                role = 'frontend'
            elif norm.startswith('docs/'):
                role = 'docs'
            else:
                role = 'backend'
            added.append({'path': norm, 'role': role, 'purpose': f"Synced from project_rules {ws.get('id', '')}"})
    if not added:
        return design
    return dict(design, repo_layout=layout + added)


def _diagnose(store, rid, *args, **kwargs):
    from . import preflight_repair
    with chat_models.scope(store, rid):
        try:
            return preflight_repair.diagnose_and_repair(*args, **kwargs)
        except chat_models.Blocked as exc:
            raise HTTPException(409, str(exc.args[0])) from exc


def execution_router(store):
    router = APIRouter(prefix='/studio/runs/{rid}', tags=['Real execution'])

    def core(rid):
        storage.read(store, rid)
        value = core_for(store)
        return value

    def compile_canvas(state, plan, options, cfg):
        from .codegen.policy import resolve_project_rules
        from .flow import compile_flow
        from .execution_core import android_build_plan
        design = _design_with_owned_files(state)
        opts = dict(options or {})
        if not opts.get('project_policy_digest'):
            opts['project_policy_digest'] = resolve_project_rules(dict(state, detailed_design=design), plan)['digest']
        if isinstance(cfg, dict) and cfg.get('policies') and not chat_enabled():
            raise HTTPException(422, '分级策略需启用对话工作台')
        try:
            from . import codex_worker
            effective_plan = android_build_plan(design, plan)
            codex_worker.resolve_lanes(design, effective_plan, opts)
            return compile_flow(effective_plan, design, opts, cfg)
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(422, '编排定义无效：'+str(exc)) from exc

    def _persist_repaired_plan(rid, state, ref, repaired_plan, repairs):
        pid, old_rev = ref['plan_id'], int(ref['revision'])
        new_rev = old_rev + 1
        with storage.transaction(store) as db:
            doc_row = db.execute("SELECT document FROM revisions WHERE plan_id=? AND revision=?", (pid, old_rev)).fetchone()
            orig_doc = json.loads(doc_row[0]) if doc_row else {}
            new_doc = dict(orig_doc, tasks=repaired_plan['tasks'], workstreams=repaired_plan['workstreams'], revision=new_rev)
            db.execute("UPDATE plans SET revision=? WHERE id=?", (new_rev, pid))
            db.execute("INSERT INTO revisions VALUES (?,?,?)", (pid, new_rev, json.dumps(new_doc, ensure_ascii=False)))
            for kind in ('execution', 'confirmation'):
                arow = db.execute("SELECT body FROM artifacts WHERE plan_id=? AND revision=? AND kind=?", (pid, old_rev, kind)).fetchone()
                if arow:
                    db.execute("INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)", (pid, new_rev, kind, arow[0]))
            db.execute(
                "INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?)",
                (pid, new_rev, 'preflight_repair', json.dumps({'from_revision': old_rev, 'repairs': repairs}, ensure_ascii=False)),
            )

        def _apply_repaired(s):
            s['plan_ref'] = {'plan_id': pid, 'revision': new_rev}
            s['flow_config'] = {}
            rules = dict(s.get('project_rules') or {})
            if rules.get('status') == 'frozen':
                rules['status'] = 'draft'
                rules.pop('digest', None)
                s['project_rules'] = rules

        updated_state = storage.change(
            store,
            rid,
            'plan.auto_repaired',
            {'plan_ref': {'plan_id': pid, 'revision': new_rev}, 'repairs': repairs},
            _apply_repaired,
        )
        return updated_state, new_doc

    @router.get('/codex-workspace-capability')
    def codex_workspace_capability(rid: str, request: Request):
        from .iteration_api import require_local
        from . import codex_worker
        require_local(request)
        state = storage.read(store, rid)
        plan = _load_plan_bundle(state, store)['plan']
        info = codex_worker.capability_probe()
        if plan:
            inventory = codex_worker.lane_inventory(_design_with_owned_files(state), plan,
                                                    sandbox_options(state, plan, {}))
            info.update(inventory)
        return info

    @router.get('/workflow')
    def flow(rid: str):
        engine = core(rid)
        state = storage.read(store,rid)
        saved = engine.read(rid)
        frozen = (saved.get('options') or {}).get('flow')
        if saved and not frozen:
            return dict(legacy=True,locked=True)
        if not frozen:
            plan = _load_plan_bundle(state, store)['plan']
            if not plan:
                raise HTTPException(409,'需先生成任务计划')
            opts = sandbox_options(state,plan,{})
            try:
                frozen = compile_canvas(state,plan,opts,state.get('flow_config',{}))
            except HTTPException as exc:
                ref = state.get('plan_ref') or {}
                if (state.get('design_flow') == 'v3' or opts.get('coding_worker_default') == 'codex_workspace'
                        or any(c.get('coding_worker') == 'codex_workspace' for c in opts.get('lane_config', {}).values())
                        or exc.status_code != 422 or not ref.get('plan_id') or ref.get('revision') is None):
                    raise
                from . import preflight_repair
                with _init_lock:
                    saved = engine.read(rid)
                    if saved:
                        frozen = (saved.get('options') or {}).get('flow')
                        if not frozen:
                            return dict(legacy=True, locked=True)
                        return dict(**frozen, locked=True, sequence=storage.read(store, rid)['sequence'])
                    state = storage.read(store, rid)
                    plan = _load_plan_bundle(state, store)['plan']
                    if not plan:
                        raise HTTPException(409, '需先生成任务计划')
                    try:
                        frozen = compile_canvas(state, plan, sandbox_options(state, plan, {}), state.get('flow_config', {}))
                        return dict(**frozen, locked=False, sequence=state['sequence'])
                    except HTTPException as inner_exc:
                        if (inner_exc.status_code != 422 or state.get('design_flow') == 'v3'
                                or (state.get('orchestration_config') or {}).get('BP-FANOUT', {}).get('coding_worker_default') == 'codex_workspace'
                                or any((c or {}).get('coding_worker') == 'codex_workspace' for c in (state.get('orchestration_config') or {}).values())):
                            raise
                        cur_ref = state.get('plan_ref') or {}
                        if not cur_ref.get('plan_id') or cur_ref.get('revision') is None:
                            raise
                        repaired_plan, repairs = _diagnose(store, rid,
                            state.get('detailed_design', {}),
                            plan,
                            validator=engine.validate,
                            provider=None,
                            on_event=lambda ev: engine.emit(rid, 'plan.repair', ev),
                        )
                        if not repairs:
                            raise
                        candidate_opts = sandbox_options(state, repaired_plan, {})
                        compile_canvas(state, repaired_plan, candidate_opts, {})
                        state, new_doc = _persist_repaired_plan(rid, state, cur_ref, repaired_plan, repairs)
                        frozen = compile_canvas(state, new_doc, sandbox_options(state, new_doc, {}), {})
        return dict(**frozen, locked=bool(saved),sequence=state['sequence'])

    @router.put('/workflow')
    def save_flow(rid: str, body: dict, request: Request):
        from .iteration_api import require_local
        require_local(request)
        if not chat_enabled():
            raise HTTPException(403,'请启用对话工作台')
        engine = core(rid)
        with _init_lock:
            thread=store._execution_threads.get(rid)
            if engine.read(rid) or (thread and thread.is_alive()):
                raise HTTPException(409,'运行已锁定，请新建版本')
            state = storage.read(store,rid)
            if (state.get('project_rules') or {}).get('status') == 'frozen':
                raise HTTPException(409,'验收已冻结，请新建版本')
            if body.get('sequence') != state['sequence']:
                raise HTTPException(409,'计划已更新，请刷新')
            plan = _load_plan_bundle(state,store)['plan']
            cfg = body.get('config')
            compiled = compile_canvas(state,plan,sandbox_options(state,plan,{}),cfg)
            updated = storage.change(store,rid,'workflow.updated',dict(digest=compiled['digest']),
                                     lambda s:s.update(flow_config=cfg),state['sequence'])
            return dict(**compiled,locked=False,sequence=updated['sequence'])

    def launch(rid, body):
        engine = core(rid)
        state = storage.read(store, rid)
        plan = _load_plan_bundle(state, store)['plan']
        if not plan:
            raise HTTPException(409, '缺少已确认任务计划')
        from . import contract_gate as cg
        if state.get('baseline_revision'):
            rules = state.get('project_rules') or {}
            if (rules.get('status')!='frozen' or not (rules.get('frozen_by') or {}).get('reviewer')
                    or rules.get('digest')==state['baseline_revision']['previous_digest']):
                raise HTTPException(409,'请在新运行中修订基线，由负责人确认并重新冻结')
        doc = (state.get("project_rules") or {}).get("structured")
        reviews = state.get("contract_reviews", {})
        if doc:
            arch = state.get("stages", {}).get("architecture", {}).get("draft") or {}
            if (not cg.valid(reviews.get("architecture"), doc, "architecture", arch)
                    or not cg.valid(reviews.get("planning"), doc, "planning", plan)
                    or cg.ownership_errors(doc, plan)):
                raise HTTPException(409, "缺少当前架构或任务的完整规则审查，请修订后重新确认")
        ref = state.get('plan_ref') or {}
        from ..review import confirmed_snapshot
        with closing(store.connect()) as conn:
            if not confirmed_snapshot(conn, ref['plan_id'], ref['revision']):
                raise HTTPException(409, '执行前请先人工确认有效计划')
        from . import preflight_repair, codex_worker
        from .execution_core import android_build_plan
        repairs = []
        plan_repaired = False
        design = _design_with_owned_files(state)
        bound_v3 = state.get('design_flow') == 'v3'
        if bound_v3:
            from . import v3_flow
            try:
                if not v3_flow.verify_prepared(state, design, plan) or android_build_plan(design, plan) != plan:
                    raise ValueError("正式执行计划与已确认的 V3 设计不一致")
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        # Explicit work-package backend selection must be resolved and probed
        # before any automatic plan repair, template freeze or model call.
        saved_opts = (engine.read(rid) or {}).get('options')
        try:
            if saved_opts is not None:
                for lane, cfg in body.lane_config.items():
                    if 'coding_worker' in cfg and cfg['coding_worker'] != saved_opts.get('lane_config', {}).get(lane, {}).get('coding_worker'):
                        raise HTTPException(409, '执行器选择已冻结，请新建版本')
                if body.coding_worker_default is not None and body.coding_worker_default != (saved_opts.get('coding_worker_default') or 'legacy'):
                    raise HTTPException(409, '执行器选择已冻结，请新建版本')
                selected_opts = saved_opts
            else:
                selected_opts = body.model_dump(exclude_unset=True)
                if chat_enabled():
                    sandbox_options(state, plan, selected_opts)
                codex_worker.resolve_lanes(design, android_build_plan(design, plan), selected_opts)
            selected_cli = any(c.get('coding_worker') == codex_worker.BACKEND for c in selected_opts.get('lane_config', {}).values())
            if selected_cli:
                if not chat_enabled():
                    raise HTTPException(422, 'Codex 工作区执行器只通过正式 Studio 验收流程运行')
                # A completed frozen execution is replayable even if its
                # original CLI is currently unavailable; no new process runs.
                if (engine.read(rid) or {}).get('status') != 'complete':
                    status = codex_worker.capability_probe()
                    if not status['available']:
                        raise HTTPException(409, dict(reason_code='codex_workspace_unavailable', reason=status['reason']))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if bound_v3 or selected_cli:
            # V3 and explicit workspace execution are tied to the confirmed file
            # owners and plan digest. Repairing it silently changes authority.
            repaired_plan = plan
        else:
            repaired_plan, repairs = _diagnose(store, rid,
                design,
                plan,
                validator=engine.validate,
                provider=engine.provider,
                on_event=lambda ev: engine.emit(rid, 'plan.repair', ev),
                on_usage=lambda usage: engine.emit(rid, 'model.usage', dict(node='plan_repair_agent', usage=usage)),
            )
        remaining_blockers = preflight_repair.find_preflight_blockers(design, repaired_plan, validator=engine.validate)
        if remaining_blockers:
            detail_msg = '；'.join(f"[{b['rule_id']}] {b['message']}" for b in remaining_blockers)
            if repairs:
                detail_msg += f"（已尝试 {len(repairs)} 次自动修复仍未完全收敛）"
            raise HTTPException(422, detail_msg)
        if repairs and doc:
            with chat_models.scope(store, rid):
                matrix = cg.audit(doc, "planning", repaired_plan)
            gaps = cg.failures(matrix) + cg.ownership_errors(doc, repaired_plan)
            if gaps:
                raise HTTPException(409, "预检修改未通过规则审查："+"；".join(gaps))
        if repairs:
            state, plan = _persist_repaired_plan(rid, state, ref, repaired_plan, repairs)
            plan_repaired = True
            if doc:
                state = storage.change(store, rid, "contract.rechecked",
                    mutate=lambda s: s["contract_reviews"].update(planning=matrix), expected=state["sequence"])
        thread = store._execution_threads.get(rid)
        if thread and thread.is_alive():
            raise HTTPException(409, '执行已启动')
        from .templates import template_execution_defaults
        tpl_defaults = template_execution_defaults(state)
        fanout = (state.get('orchestration_config') or {}).get('BP-FANOUT', {})
        context_cfg = (state.get('orchestration_config') or {}).get('BP-PARSE', {})
        options = {k:v for k,v in {**tpl_defaults, **context_cfg, **fanout}.items() if k in ('max_retries','timeout','token_budget','coverage_threshold','verify_command','scope_paths','parallelism','qa_budget','model_parallelism','repair_parallelism','early_development','coding_worker_default')}
        options.update(body.model_dump(exclude_unset=True))
        try:
            from .codegen.policy import resolve_project_rules

            extras = {k: options[k] for k in ('scope_paths', 'parallelism', 'qa_budget') if k in options}
            options = ExecuteBody.model_validate({k:v for k,v in options.items() if k not in ('scope_paths','parallelism','qa_budget')}).model_dump() | extras
            tpl_binding = state.get('project_template') or {}
            if tpl_binding.get('template_id'):
                options['template_id'] = tpl_binding['template_id']
                options['template_digest'] = tpl_binding.get('template_digest', '')
            resolved_rules = resolve_project_rules(dict(state, detailed_design=design), plan)
            saved_rules = state.get('project_rules') or {}
            if saved_rules.get('status') == 'frozen' and saved_rules.get('digest') != resolved_rules['digest']:
                raise HTTPException(409, '验收基准已改变，请创建新版本并重新确认')
            resolved_rules['status'] = 'frozen'
            if doc:
                options["qa_budget"] = max(2, options.get("qa_budget") or 0)
                options["max_retries"] = max(2, options.get("max_retries") or 0)
            options['project_policy'] = resolved_rules
            options['project_policy_digest'] = resolved_rules['digest']
            from .acceptance import freeze
            if bound_v3 and not design.get("engineering_v2") and design.get("v3_coverage_floor") is not None:
                options["coverage_threshold"] = max(options.get("coverage_threshold") or 0, design["v3_coverage_floor"])
            if state.get("visual_review") and design.get("target_stack",{}).get("backend") == "fastapi":
                options["visual_review"] = True
            freeze(design, plan, options)
            if plan_repaired:
                options['plan_repaired'] = True
            if bound_v3:
                options['design_flow'] = 'v3'
            if tpl_binding.get('template_id') and tpl_binding.get('status') != 'frozen':
                def _freeze_tpl(s):
                    cur = dict(s.get('project_template') or {})
                    if cur:
                        cur['status'] = 'frozen'
                        s['project_template'] = cur
                state = storage.change(store, rid, 'template.frozen', {'template_id': tpl_binding['template_id']}, _freeze_tpl)
            if chat_enabled():
                sandbox_options(state, plan, options)
                options['recovery'] = True
                options['turbo'] = bool(state.get('turbo'))
                options['auto_supervise'] = bool(state.get('auto_supervise') and options['turbo'])
                # Freeze the selections determined before any repair or mutation.
                if selected_cli or saved_opts is not None:
                    options['lane_config'] = selected_opts.get('lane_config', {})
                    options['coding_worker_default'] = selected_opts.get('coding_worker_default')
                codex_worker.resolve_lanes(design, android_build_plan(design, plan), options)
                options['flow'] = compile_canvas(state,plan,options,state.get('flow_config',{}))
                if not plan_repaired and body.flow_digest and body.flow_digest != options['flow']['digest']:
                    raise HTTPException(409,'画布已更新，请刷新后按最新定义启动')
            from .long_runs import compile_stages, Window
            if options.get('run_budget'):
                Window(options['run_budget'],None)
            if options.get('milestones'):
                deps = options.get('flow',{}).get('deps') or engine.validate(state['detailed_design'],plan)
                compile_stages(state['detailed_design'],plan,deps,options['milestones'],options['baseline']['required'])
        except arbitration.Blocked as exc:
            raise HTTPException(409, dict(reason_code='contract_conflict',conflicts=exc.conflicts)) from exc
        except ValueError as exc:
            raise HTTPException(422, '蓝图执行配置不合法：'+str(exc)) from exc
        if not options.get('verify_command'):
            options.pop('verify_command', None)
        from .sandbox import command_args
        try:
            if state['detailed_design'].get('engineering_v2') and (options.get('verify_command') or options.get('coverage_threshold') is not None):
                raise ValueError('多组件工程不支持覆盖全局命令或覆盖率阈值')
            if not state['detailed_design'].get('engineering_v2'):
                command_args(verification_command(state['detailed_design'], options))
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        def work():
            try:
                result = engine.execute(rid, design, plan, options)
                if result.get('status') == 'complete' and body.submit_review:
                    submit_review(rid)
            except Exception as exc:
                engine.emit(rid, 'execution.error', dict(error=str(exc)))
        with _init_lock:
            thread = store._execution_threads.get(rid)
            if thread and thread.is_alive():
                raise HTTPException(409,'执行已启动')
            if storage.read(store,rid)['sequence'] != state['sequence']:
                raise HTTPException(409,'配置已变化，请重新执行')
            if chat_models.ledger.load(store, rid):
                chat_guard.enable(engine, rid, state)
            thread = threading.Thread(target=work, daemon=True)
            store._execution_threads[rid] = thread
            thread.start()
        return dict(status='running', thread_id=f'execution:{rid}')

    store.supervised_launch = launch

    @router.post('/orchestration-execute', status_code=202)
    def execute(rid: str, body: ExecuteBody = ExecuteBody()):
        return launch(rid, body)

    @router.post('/orchestration-pause', status_code=202)
    def pause(rid: str, body: PauseBody = PauseBody()):
        engine = core(rid)
        try:
            engine.request_pause(rid, body.note)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return dict(status='pause_requested')

    @router.get('/visual/{digest}')
    def screenshot(rid: str, digest: str, request: Request):
        import base64
        import hashlib
        from fastapi.responses import Response
        from .iteration_api import require_local
        require_local(request)
        with core(rid).db() as db:
            row = db.execute("SELECT output FROM execution_outputs WHERE run_id=? AND key=?",
                             (rid, "visual:"+digest)).fetchone()
        if not row:
            raise HTTPException(404, "无此截图")
        data = base64.b64decode(row[0],validate=True)
        if hashlib.sha256(data).hexdigest()!=digest:
            raise HTTPException(409, "截图摘要不一致")
        return Response(data, media_type="image/png", headers={"Cache-Control":"no-store"})

    @router.get('/orchestration-execution')
    def read(rid: str):
        engine = core(rid)
        state = engine.read(rid)
        if not state:
            raise HTTPException(404, '尚未启动真实执行')
        worker = getattr(store, '_execution_threads', {}).get(rid)
        lock = engine.locks.get(rid)
        is_active = bool((worker and worker.is_alive()) or (lock and lock.locked()))
        if is_active and state.get('status') == 'failed' and not state.get('last_error'):
            state['status'] = 'running'
        elif state.get('status') == 'running' and not is_active:
            state['status'] = 'paused'
            state['stale_running'] = True
        # Prompt and context are bounded and contain no server credential values.
        return dict(state=state, checkpoints=engine.history(rid))

    @router.post('/arbitration-decision')
    def arbitrate(rid:str, body:dict, request:Request, background:BackgroundTasks):
        from .iteration_api import require_local
        require_local(request)
        if (not chat_enabled() or not request.headers.get('origin')
                or request.client.host not in ('127.0.0.1','::1','testclient')):
            raise HTTPException(403,'请在本机工作台裁决')
        engine = core(rid)
        try:
            outcome = engine.hitl(rid,body.get('task_id'),recheck=True,
                                  checkpoint=body.get('checkpoint'),arbitration_body=body)
        except ValueError as exc:
            raise HTTPException(409,str(exc)) from exc
        if outcome['status']=='ready_to_resume':
            background.add_task(engine.execute,rid)
        return outcome

    @router.get('/file-provenance')
    def file_provenance(rid: str):
        from . import provenance
        engine = core(rid)
        state = engine.graph.get_state(engine.config(rid)).values
        if not state:
            raise HTTPException(404, '尚未启动执行')
        writes = provenance.history(engine, rid)
        if not writes:
            return dict(run_id=rid, available=False, files=[], writes=[])
        box = engine.workspace(rid)
        return dict(run_id=rid, available=True, writes=writes,
                    verified_commit=(state.get('report') or {}).get('commit_sha'),
                    dirty=bool(box.git('status','--porcelain')),
                    **provenance.snapshot(engine,rid,box))

    @router.post('/recovery-decision')
    def decide(rid:str, body:dict, request:Request, background:BackgroundTasks):
        import sqlite3
        from .iteration_api import require_local
        from . import recovery
        require_local(request)
        if not chat_enabled() or request.client.host not in ('127.0.0.1', '::1', 'testclient'):
            raise HTTPException(403, '仅限本机对话工作台')
        if not request.headers.get('origin') or type(body.get('approved')) is not bool:
            raise HTTPException(403,'需要用户在本机浏览器明确选择')
        engine=core(rid)
        if not body.get('checkpoint') or body['checkpoint']!=engine.read(rid).get('checkpoint_id'):
            raise HTTPException(409,'检查点已变化')
        try:
            items = body.get('items', [body])
            if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
                raise ValueError('审批列表无效')
            pairs = [(str(i.get('lane')), str(i.get('revision'))) for i in items]
            if len({lane for lane, _ in pairs}) != len(pairs):
                raise ValueError('重复泳道')
            if len(pairs) > 1:
                for lane, revision in pairs:
                    recovery.validate_decision(engine, rid, lane, revision)
            for lane, revision in pairs:
                recovery.decide(engine, rid, lane, revision, body['approved'])
        except (ValueError,sqlite3.IntegrityError) as exc:
            raise HTTPException(409,'审批无效或已处理：'+str(exc)) from exc
        if body['approved']:
            background.add_task(engine.execute,rid)
        return dict(approved=body['approved'])

    @router.get('/debug-agent')
    def list_debug_agent_runs(rid: str, lane: str | None = Query(default=None)):
        from . import debug_agent
        engine = core(rid)
        items = debug_agent.history(engine, rid, lane_id=lane)
        return dict(run_id=rid, enabled=debug_agent.enabled(), max_rounds=debug_agent.max_rounds(), items=items)

    @router.post('/debug-agent')
    def trigger_debug_agent(rid: str, body: dict = {}, request: Request = None):
        from . import debug_agent
        from .iteration_api import require_local
        if request is not None:
            require_local(request)
        engine = core(rid)
        lane_id = str(body.get('lane') or '').strip() or None
        dry_run = bool(body.get('dry_run', False))
        timeout = body.get('timeout')
        try:
            ctx = debug_agent.collect_run_error_context(engine, rid, lane_id=lane_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        error_detail = str(body.get('error_detail') or ctx['error_detail'] or '').strip()
        if not error_detail:
            raise HTTPException(409, '当前运行没有可诊断的错误信息，可通过 error_detail 手动传入')
        allowed_files = body.get('allowed_files')
        if not isinstance(allowed_files, list):
            allowed_files = ctx['allowed_files']
        allowed_files = sorted(set(allowed_files) & set(ctx['allowed_files']))
        ws = engine.workspace(rid)
        target_lane = ctx['lane_id']
        from . import recovery
        events = recovery.history(engine,rid)
        lanes = {e['lane'] for e in events}
        if any(arbitration.pending(events, key) for key in lanes):
            raise HTTPException(409,'契约冲突等待裁决，禁止手动修复')
        if recovery.classify(ctx.get('error_detail') or '')[0] in ('billing','contract') or '高风险操作等待用户审批' in str(ctx.get('error_detail')):
            raise HTTPException(409,'请先处理计费、契约或审批问题')
        workdir = ws.root
        if target_lane and target_lane != 'integration':
            try:
                wt = ws.worktree(target_lane)
                if wt and Path(wt.root).is_dir():
                    workdir = wt.root
            except Exception:
                workdir = ws.root
        result = debug_agent.run_debug_agent(
            core=engine,
            run_id=rid,
            workdir=workdir,
            stage=str(body.get('stage') or ctx['stage']),
            lane_id=target_lane,
            error_detail=error_detail,
            allowed_files=allowed_files,
            protected_files=ctx['protected_files'],
            extra_context=ctx['extra_context'],
            timeout=int(timeout) if timeout else None,
            dry_run=dry_run,
            verify_command=str(body['verify_command']) if body.get('verify_command') else None,
        )
        return result

    @router.get('/orchestration-stream')
    async def stream(rid: str, request: Request, after: int = Query(default=0, ge=0)):
        engine = core(rid)
        try:
            cursor = max(after, int(request.headers.get('last-event-id', '0')))
        except ValueError as exc:
            raise HTTPException(400,'Last-Event-ID 必须为整数') from exc
        async def events():
            nonlocal cursor
            while not await request.is_disconnected():
                rows = await asyncio.to_thread(engine.events, rid, cursor)
                for event in rows:
                    cursor = event['id']
                    yield f"id: {cursor}\nevent: {event['type']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                if not rows:
                    yield ': heartbeat\n\n'
                await asyncio.sleep(.25)
        return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})

    @router.get('/workspace-archive')
    def archive(rid: str):
        engine = core(rid)
        state = engine.read(rid)
        if state.get('status') != 'complete':
            raise HTTPException(409, '仅集成门禁通过的项目可导出')
        from .iteration_api import checked_report
        checked_report(engine, rid, state['report'].get('commit_sha'))
        if state['report'].get('exe') or state.get('design',{}).get('engineering_v2'):
            return release_download(rid, 'candidate')
        return StreamingResponse(io.BytesIO(engine.workspace(rid).archive((state.get('report') or {}).get('apk'), (state.get('report') or {}).get('exe'))), media_type='application/zip',
                                 headers={'Content-Disposition':f'attachment; filename="{rid}.zip"'})

    def release_snapshot(rid):
        from .iteration_api import checked_report
        from .release import single_stack_manifest, source_candidate
        from ..review import review_router

        engine = core(rid)
        execution = engine.read(rid)
        report = execution.get('report') or {}
        result = dict(execution_status=execution.get('status'), commit_sha=report.get('commit_sha'),
                      test=report.get('test_summary'), smoke=report.get('smoke_scenarios', []),
                      exe=report.get('exe'), candidate=None, approval=None, manifest=None,
                      manifest_digest=None, delivery_mode=None, platform_packaging_required=[],
                      verification_summary=None, last_rebuild=None)
        with engine.db() as db:
            row = db.execute(
                "SELECT body FROM execution_events WHERE run_id=? AND type='release.verified' ORDER BY seq DESC LIMIT 1",
                (rid,),
            ).fetchone()
        if row:
            result['last_rebuild'] = json.loads(row[0])
        multi = execution.get('design',{}).get('engineering_v2')
        if execution.get('status') != 'complete' or not report.get('passed'):
            return result, None
        chat_guard.require(engine, rid, execution, storage.read(store, rid))
        if not (multi or report.get('exe')):
            manifest = single_stack_manifest(engine.workspace(rid), execution)
            result.update(manifest=manifest, manifest_digest=manifest.get('manifest_digest'),
                          delivery_mode=manifest.get('delivery_mode'),
                          platform_packaging_required=manifest.get('platform_packaging_required', []),
                          verification_summary=manifest.get('verification_summary'))
            return result, None
        ref = storage.read(store, rid).get('plan_ref')
        try:
            if 'checks' in report:
                checked_report(engine, rid, report['commit_sha'])
            if multi:
                data, manifest = source_candidate(engine.workspace(rid), execution)
            else:
                data = candidate_archive(Path(store.path).parent / 'release-candidates', engine.workspace(rid), report)
                manifest = single_stack_manifest(engine.workspace(rid), execution, hashlib.sha256(data).hexdigest())
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, '无法生成候选包：' + str(exc)) from exc
        result['candidate'] = dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        result.update(manifest=manifest, manifest_digest=manifest.get('manifest_digest'),
                      delivery_mode=manifest.get('delivery_mode'),
                      platform_packaging_required=manifest.get('platform_packaging_required', []),
                      verification_summary=manifest.get('verification_summary'))
        if ref:
            read_review = next(route.endpoint for route in review_router(store).routes if 'GET' in route.methods)
            result['approval'] = approved_commit(
                read_review(ref['plan_id'], ref['revision']),
                report['commit_sha'],
                result['candidate']['sha256'] if multi else None,
                manifest.get('manifest_digest') if multi else None,
            )
        return result, data

    @router.get('/release')
    def release_status(rid: str):
        return release_snapshot(rid)[0]

    @router.get('/release/manifest')
    def release_manifest(rid: str):
        snap, _ = release_snapshot(rid)
        if not snap.get('manifest'):
            raise HTTPException(409, '当前版本尚未生成交付清单')
        return snap['manifest']

    @router.post('/release/rebuild-verify')
    def release_rebuild_verify(rid: str, request: Request):
        from .iteration_api import require_local
        from .release import rebuild, source_candidate
        require_local(request)
        engine = core(rid)
        execution = engine.read(rid)
        if execution.get('status') != 'complete' or not (execution.get('report') or {}).get('passed'):
            raise HTTPException(409, '仅集成验收通过的版本可执行干净目录复建复验')
        if not execution.get('design', {}).get('engineering_v2'):
            raise HTTPException(422, '当前干净目录复建复验仅支持多组件工程')
        try:
            box = engine.workspace(rid)
            data, manifest = source_candidate(box, execution)
            proof = rebuild(data, box, execution, engine.directory / 'rebuild' / rid)
            proof['manifest_digest'] = manifest.get('manifest_digest')
            engine.emit(rid, 'release.verified', proof)
            return proof
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, '干净目录复建复验失败：' + str(exc)) from exc

    @router.get('/release/{channel}')
    def release_download(rid: str, channel: str):
        if channel not in ('candidate', 'published'):
            raise HTTPException(404, '交付渠道不存在')
        snapshot, data = release_snapshot(rid)
        if data is None or (channel == 'published' and not snapshot['approval']):
            raise HTTPException(409, '当前提交尚未满足该渠道的交付条件')
        return StreamingResponse(io.BytesIO(data), media_type='application/zip',
                                 headers={'Content-Disposition': f'attachment; filename="{rid}-{channel}.zip"',
                                          'Cache-Control': 'no-store'})

    @router.post('/preview/start')
    def preview(rid: str):
        engine = core(rid)
        state = engine.read(rid)
        if state.get('status') != 'complete':
            raise HTTPException(409, '集成未通过，不能启动预览')
        try:
            return store._execution_previews.start(rid, engine.workspace(rid), state['design']['target_stack']['start_command'])
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post('/preview/stop')
    def stop(rid: str):
        core(rid)
        return store._execution_previews.stop(rid)

    def _reuse_or_rebuild(rid, engine, result):
        """Reuse an existing clean rebuild proof for the exact same commit, candidate, and manifest digest."""
        from .release import rebuild, source_candidate

        box = engine.workspace(rid)
        data, manifest = source_candidate(box, result)
        cand_sha = hashlib.sha256(data).hexdigest()
        commit_sha = result['report']['commit_sha']
        man_digest = manifest.get('manifest_digest')
        with engine.db() as db:
            row = db.execute(
                "SELECT body FROM execution_events WHERE run_id=? AND type='release.verified' ORDER BY seq DESC LIMIT 1",
                (rid,),
            ).fetchone()
        if row:
            existing = json.loads(row[0])
            if (existing.get('candidate') == cand_sha
                    and existing.get('source_commit') == commit_sha
                    and existing.get('cleanup') is True
                    and (not existing.get('manifest_digest') or existing.get('manifest_digest') == man_digest)):
                engine.emit(rid, 'release.verified_reused', dict(candidate=cand_sha, source_commit=commit_sha, manifest_digest=man_digest))
                return existing, manifest
        proof = rebuild(data, box, result, engine.directory / 'rebuild' / rid)
        proof['manifest_digest'] = man_digest
        engine.emit(rid, 'release.verified', proof)
        return proof, manifest

    @router.post('/release/approve')
    def quick_approve(rid: str, body: QuickApproveBody, request: Request):
        from .iteration_api import checked_report, require_local
        from ..review import quick_approve_live

        require_local(request)
        engine = core(rid)
        checked_report(engine, rid, body.commit_sha)
        result = engine.read(rid)
        state = storage.read(store, rid)
        ref = state.get('plan_ref')
        if not ref:
            raise HTTPException(409, '缺少审查计划')
        release_digest = None
        manifest_digest = None
        if result.get('design', {}).get('engineering_v2'):
            try:
                proof, manifest = _reuse_or_rebuild(rid, engine, result)
                release_digest = proof['candidate']
                manifest_digest = manifest.get('manifest_digest')
            except (ValueError, RuntimeError, OSError) as exc:
                raise HTTPException(409, '干净目录复建复验失败：' + str(exc)) from exc
        approved = quick_approve_live(
            store,
            ref['plan_id'],
            ref['revision'],
            body.commit_sha,
            body.reviewer,
            body.note,
            rid,
            release_digest=release_digest,
            manifest_digest=manifest_digest,
        )
        # Merge checkpoint signing into single-step release approval when not yet signed for this commit.
        if (state.get('architecture_checkpoint') or {}).get('commit_sha') != body.commit_sha:
            cp_record = dict(
                commit_sha=body.commit_sha,
                reviewer=body.reviewer.strip(),
                note=body.note.strip(),
                time=storage.now(),
                plan_ref=ref,
                exe_sha256=((result.get('report') or {}).get('exe') or {}).get('sha256'),
            )
            storage.change(store, rid, 'architecture.signed', cp_record,
                           lambda s: s.update(architecture_checkpoint=cp_record))
        return dict(review=approved, release_digest=release_digest, manifest_digest=manifest_digest, commit_sha=body.commit_sha)

    @router.post('/execution-review')
    def submit_review(rid: str):
        engine = core(rid)
        result = engine.read(rid)
        if result.get('status') != 'complete':
            raise HTTPException(409, '集成未通过，不能提交审查')
        state = storage.read(store, rid)
        ref, report = state['plan_ref'], result['report']
        if chat_enabled():
            from .iteration_api import checked_report
            checked_report(engine, rid, (state.get('architecture_checkpoint') or {}).get('commit_sha'))
        diff = report['diff']
        from ..ai_code_review import MAX_REVIEW_DIFF
        if len(diff) > MAX_REVIEW_DIFF:
            raise HTTPException(422, f'真实 Git Diff 超过审查预算 {MAX_REVIEW_DIFF} 字符，已保留完整差异')
        from ..review import review_router, Submission, Snapshot
        routes = {(route.path, method): route.endpoint for route in review_router(store).routes for method in route.methods}
        current = routes[('/plans/{pid}/review', 'GET')](ref['plan_id'], ref['revision'])['current']
        submitted = routes[('/plans/{pid}/review', 'POST')]
        release_digest = None
        manifest_digest = None
        if result.get('design',{}).get('engineering_v2'):
            try:
                proof, manifest = _reuse_or_rebuild(rid, engine, result)
                release_digest = proof['candidate']
                manifest_digest = manifest.get('manifest_digest')
            except (ValueError,RuntimeError,OSError) as exc:
                raise HTTPException(409,str(exc)) from exc
        submitted(ref['plan_id'], Submission(revision=ref['revision'], commit_sha=report['commit_sha'],
                  release_digest=release_digest, manifest_digest=manifest_digest,
                  previous_sha=(current or {}).get('commit_sha'), author='Execution Core', change_ref=rid, mode='live', diff=diff))
        from . import chat_models
        try:
            with chat_models.scope(store, rid):
                return routes[('/plans/{pid}/review/ai', 'POST')](
                    ref['plan_id'], Snapshot(revision=ref['revision'], commit_sha=report['commit_sha']))
        except chat_models.Blocked as exc:
            raise HTTPException(409, exc.args[0]) from exc

    @router.post('/execution-review/reopen', status_code=202)
    def reopen_review(rid: str, background: BackgroundTasks):
        from ..review import review_router

        engine = core(rid)
        ref = storage.read(store, rid).get('plan_ref')
        if not ref:
            raise HTTPException(409, '缺少审查计划')
        read_review = next(route.endpoint for route in review_router(store).routes if 'GET' in route.methods)
        review = read_review(ref['plan_id'], ref['revision'])
        current = review.get('current') or {}
        if review.get('stale') or current.get('mode') != 'live' or current.get('status') != 'changes_requested':
            raise HTTPException(409, '当前版本没有真实审查返工要求')
        try:
            engine.reopen_review(rid, current['commit_sha'])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        background.add_task(engine.execute, rid)
        return dict(status='running')

    return router
