"""REST/SSE contract for the real local execution core."""
import asyncio
import hashlib
import io
import json
from pathlib import Path
import threading
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from .execution_core import ExecutionCore
from .sandbox import verification_command, PreviewManager
from .documents import _load_plan_bundle
from .release import approved_commit, candidate_archive
from . import storage

_init_lock = threading.Lock()


def core_for(store):
    with _init_lock:
        if not hasattr(store, '_execution_core'):
            store._execution_core = ExecutionCore(Path(store.path).parent)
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


class ExecuteBody(BaseModel):
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout: int = Field(default=60, ge=1, le=300)
    token_budget: int = Field(default=4000, ge=256, le=16000)
    coverage_threshold: float | None = Field(default=None, ge=0, le=100)
    submit_review: bool = False
    verify_command: str | None = Field(default=None, max_length=500)


class PauseBody(BaseModel):
    note: str = Field(default="", max_length=500)


def execution_router(store):
    router = APIRouter(prefix='/studio/runs/{rid}', tags=['Real execution'])

    def core(rid):
        storage.read(store, rid)
        value = core_for(store)
        return value

    def launch(rid, body):
        engine = core(rid)
        state = storage.read(store, rid)
        plan = _load_plan_bundle(state, store)['plan']
        if not plan:
            raise HTTPException(409, '缺少已确认任务计划')
        ref = state.get('plan_ref') or {}
        from ..review import confirmed_snapshot
        with closing(store.connect()) as conn:
            if not confirmed_snapshot(conn, ref['plan_id'], ref['revision']):
                raise HTTPException(409, '执行前请先人工确认有效计划')
        try:
            engine.validate(state.get('detailed_design', {}), plan)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        thread = store._execution_threads.get(rid)
        if thread and thread.is_alive():
            raise HTTPException(409, '执行已启动')
        fanout = (state.get('orchestration_config') or {}).get('BP-FANOUT', {})
        context_cfg = (state.get('orchestration_config') or {}).get('BP-PARSE', {})
        options = {k:v for k,v in {**context_cfg, **fanout}.items() if k in ('max_retries','timeout','token_budget','coverage_threshold','verify_command','scope_paths')}
        options.update(body.model_dump(exclude_unset=True))
        try:
            options = ExecuteBody.model_validate({k:v for k,v in options.items() if k != 'scope_paths'}).model_dump() | ({'scope_paths':options['scope_paths']} if 'scope_paths' in options else {})
        except ValidationError as exc:
            raise HTTPException(422, '蓝图执行配置不合法：'+str(exc)) from exc
        if not options.get('verify_command'):
            options.pop('verify_command', None)
        from .sandbox import command_args
        try:
            command_args(verification_command(state['detailed_design'], options))
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        def work():
            try:
                result = engine.execute(rid, state['detailed_design'], plan, options)
                if result.get('status') == 'complete' and body.submit_review:
                    submit_review(rid)
            except Exception as exc:
                engine.emit(rid, 'execution.error', dict(error=str(exc)))
        with _init_lock:
            thread = store._execution_threads.get(rid)
            if thread and thread.is_alive():
                raise HTTPException(409,'执行已启动')
            thread = threading.Thread(target=work, daemon=True)
            store._execution_threads[rid] = thread
            thread.start()
        return dict(status='running', thread_id=f'execution:{rid}')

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

    @router.get('/orchestration-execution')
    def read(rid: str):
        engine = core(rid)
        state = engine.read(rid)
        if not state:
            raise HTTPException(404, '尚未启动真实执行')
        # Prompt and context are bounded and contain no server credential values.
        return dict(state=state, checkpoints=engine.history(rid))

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
        if state['report'].get('exe'):
            return release_download(rid, 'candidate')
        return StreamingResponse(io.BytesIO(engine.workspace(rid).archive((state.get('report') or {}).get('apk'), (state.get('report') or {}).get('exe'))), media_type='application/zip',
                                 headers={'Content-Disposition':f'attachment; filename="{rid}.zip"'})

    def release_snapshot(rid):
        from ..review import review_router

        engine = core(rid)
        execution = engine.read(rid)
        report = execution.get('report') or {}
        result = dict(execution_status=execution.get('status'), commit_sha=report.get('commit_sha'),
                      test=report.get('test_summary'), smoke=report.get('smoke_scenarios', []),
                      exe=report.get('exe'), candidate=None, approval=None)
        if execution.get('status') != 'complete' or not report.get('passed') or not report.get('exe'):
            return result, None
        ref = storage.read(store, rid).get('plan_ref')
        try:
            data = candidate_archive(Path(store.path).parent / 'release-candidates', engine.workspace(rid), report)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, '无法生成候选包：' + str(exc)) from exc
        result['candidate'] = dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        if ref:
            read_review = next(route.endpoint for route in review_router(store).routes if 'GET' in route.methods)
            result['approval'] = approved_commit(read_review(ref['plan_id'], ref['revision']), report['commit_sha'])
        return result, data

    @router.get('/release')
    def release_status(rid: str):
        return release_snapshot(rid)[0]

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

    @router.post('/execution-review')
    def submit_review(rid: str):
        engine = core(rid)
        result = engine.read(rid)
        if result.get('status') != 'complete':
            raise HTTPException(409, '集成未通过，不能提交审查')
        state = storage.read(store, rid)
        ref, report = state['plan_ref'], result['report']
        diff = report['diff']
        if len(diff) > 28000:
            raise HTTPException(422, '真实 diff 超过现有审查接口 28000 字符限制，已保留完整差异；请分批审查，不截断提交')
        from ..review import review_router, Submission, Snapshot
        routes = {(route.path, method): route.endpoint for route in review_router(store).routes for method in route.methods}
        current = routes[('/plans/{pid}/review', 'GET')](ref['plan_id'], ref['revision'])['current']
        submitted = routes[('/plans/{pid}/review', 'POST')]
        submitted(ref['plan_id'], Submission(revision=ref['revision'], commit_sha=report['commit_sha'],
                  previous_sha=(current or {}).get('commit_sha'), author='Execution Core', change_ref=rid, mode='live', diff=diff))
        return routes[('/plans/{pid}/review/ai', 'POST')](ref['plan_id'], Snapshot(revision=ref['revision'], commit_sha=report['commit_sha']))

    return router
