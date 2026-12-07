"""Adapt the old live Agent API to real, persistent Studio execution. Demo is separate."""
from contextlib import closing
import hashlib
import json
from uuid import uuid4

from fastapi import HTTPException
from . import storage
from .documents import _load_plan_bundle
from .execution_api import core_for, execution_router, ExecuteBody
from .sandbox import resolve_file


def launch_real(store, rid):
    endpoint=next(r.endpoint for r in execution_router(store).routes if r.path.endswith('/orchestration-execute'))
    return endpoint(rid,ExecuteBody())


def _aliases(store):
    with closing(store.connect()) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS execution_aliases(id TEXT PRIMARY KEY, studio_run_id TEXT, plan_id TEXT, revision INTEGER, execution_id TEXT)')


def lookup(store, alias):
    _aliases(store)
    with closing(store.connect()) as db:
        row=db.execute('SELECT studio_run_id,plan_id,revision,execution_id FROM execution_aliases WHERE id=?',(alias,)).fetchone()
    return dict(zip(('rid','pid','revision','execution_id'),row)) if row else None


def start(store, pid, bundle):
    candidates=[s for s in storage.list_runs(store,limit=-1) if s.get('plan_ref')==dict(plan_id=pid,revision=bundle['revision']) and s.get('detailed_design')]
    if not candidates:
        raise HTTPException(422,'实时执行需要关联的完整工程蓝图；不能以 Markdown 草稿代替源码执行')
    source=candidates[0]
    result=launch_real(store,source['id'])
    _aliases(store)
    alias=uuid4().hex[:14]
    with closing(store.connect()) as db,db:
        db.execute('INSERT INTO execution_aliases VALUES (?,?,?,?,?)',(alias,source['id'],pid,bundle['revision'],bundle['execution']['execution_plan_id']))
    return view(store,alias,bundle)


def view(store, alias, bundle):
    link=lookup(store,alias)
    if not link or (link['pid'],link['revision'],link['execution_id']) != (bundle['plan_id'],bundle['revision'],bundle['execution']['execution_plan_id']):
        raise HTTPException(404,'运行不属于本计划修订')
    state=core_for(store).read(link['rid'])
    tasks=bundle['plan'].get('tasks',[])
    nodes={t['id']:dict(task=t,agent=t.get('role','developer')) for t in tasks}
    execution=dict(id=link['execution_id'],plan_id=link['pid'],revision=link['revision'],nodes=nodes,batches=bundle['execution'].get('batches',[]))
    statuses={t['id']:t for lane in state.get('lanes',{}).values() for t in lane.get('tasks',[])}
    results={}
    for task in tasks:
        metadata=statuses.get(task['id'])
        if not metadata:
            continue
        files=[]
        lane=next(w for w in state['plan']['workstreams'] if task['id'] in w['task_ids'])
        sandbox=core_for(store).workspace(link['rid']).worktree(lane['id'])
        for name in task.get('target_files',[])+task.get('test_files',[]):
            path=resolve_file(sandbox.root,name)
            if path.is_file():
                data=path.read_bytes()
                files.append(dict(path=name,bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
        results[task['id']]=dict(summary=f"{task.get('title',task['id'])}：{metadata['status']}",provenance='real_execution',
                                files=files,checks=[dict(name='真实测试门禁',status='passed' if metadata['status']=='done' else 'failed',detail=metadata.get('test_summary'))])
    status=state.get('status','running')
    return dict(id=alias,studio_run_id=link['rid'],engine='langgraph',mode='live',status='done' if status=='complete' else status,
                execution=execution,results=results,error=state.get('last_error'),pending_gate=None,
                cursor=sum(all(statuses.get(t,{}).get('status')=='done' for t in batch) for batch in execution['batches']),
                messages=[],previews=[],decisions=[],model_usage=state.get('model_usage'),checkpoint_id=state.get('checkpoint_id'))


def read_file(store, alias, bundle, task_id, index):
    current=view(store,alias,bundle)
    files=current['results'].get(task_id,{}).get('files',[])
    if not 0 <= index < len(files):
        raise HTTPException(404,'任务文件不存在')
    link=lookup(store,alias)
    state=core_for(store).read(link['rid'])
    lane=next(w for w in state['plan']['workstreams'] if task_id in w['task_ids'])
    path=resolve_file(core_for(store).workspace(link['rid']).worktree(lane['id']).root,files[index]['path'])
    return dict(files[index],content=path.read_text(encoding='utf8'))
