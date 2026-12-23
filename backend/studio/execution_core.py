"""Persistent real execution graph, separate from the legacy visual planning projection."""
from __future__ import annotations
import copy
import hashlib
import fnmatch
import json
from pathlib import Path
import sqlite3
import threading
from contextlib import contextmanager
from typing import Annotated
from typing_extensions import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, interrupt, Command

from .sandbox import Sandbox, safe_name, resolve_file
from .sandbox import uses_maven, verification_command
from .codegen import contract_synthesizer, module_coder
from .codegen.context_retriever import retrieve, retrieve_scoped_signatures
from .codegen.reflector import reflect
from .codegen.policy import (
    check_files_against_policy,
    compact_policy_for_prompt,
    project_policy,
    render_project_dev_spec_markdown,
)
from .agent_routes import run_route
from . import collaboration
from .flow import execute_check, reconcile, lane_ledger, execution_trace
from . import qa_checks, recovery
from .iterations import patch_sources, writable


def android_build_plan(design, plan):
    """Execute a single Gradle app module as a compilation unit.

    PM packages still own the logical tasks. UI, repository and device tests
    compile against the same app sources, including tests listed by both their
    implementer and verifier.
    """
    if design.get("target_stack", {}).get("backend") != "android-native":
        return plan
    packages = plan.get("workstreams", [])
    features = [group for group in packages if group.get("layer") != 0]
    if len(features) < 2:
        return plan
    module = dict(features[0], title="应用实现与测试",
                  task_ids=[tid for group in features for tid in group["task_ids"]])
    return dict(plan, workstreams=[group for group in packages if group.get("layer") == 0] + [module])


def merge_results(a, b):
    return {**(a or {}), **(b or {})}


def merge_order(lanes):
    """按依赖层、再按泳道编号排序，保证合并顺序与蓝图依赖一致。

    只按泳道 ID 排序会把 WP10 排在 WP9 之前，跨越依赖层合并。
    """
    return sorted(lanes, key=lambda key: ((lanes[key].get('layer') or 0), key))


def _compact_lines(lines, head=30, tail=20):
    if not isinstance(lines, list):
        return lines, False
    if len(lines) <= head + tail:
        return lines, False
    omitted = len(lines) - (head + tail)
    return [*lines[:head], f"... [truncated {omitted} lines from checkpoint; read worktree file for full diff] ...", *lines[-tail:]], True


def _compact_diff_entry(entry):
    if not isinstance(entry, dict):
        return entry
    compacted = dict(entry)
    truncated = False
    for key in ('before_lines', 'after_lines'):
        if key in compacted and isinstance(compacted[key], list):
            total = len(compacted[key])
            trimmed, was_cut = _compact_lines(compacted[key])
            if was_cut:
                compacted[key] = trimmed
                compacted[f'{key}_total'] = total
                truncated = True
    if truncated:
        compacted['truncated'] = True
    return compacted


def _compact_context_meta(ctx):
    if not isinstance(ctx, dict):
        return {}
    files_meta = [
        {
            'path': f.get('path'),
            'truncated': bool(f.get('truncated', False)),
            'token_estimate': f.get('token_estimate', 0),
        }
        for f in (ctx.get('context_files') or [])
        if isinstance(f, dict) and f.get('path')
    ]
    out = {
        'context_files': files_meta,
        'token_usage': ctx.get('token_usage'),
        'token_estimate': ctx.get('token_estimate', 0),
        'token_budget': ctx.get('token_budget', 4000),
        'tokenizer': ctx.get('tokenizer', 'utf8-byte-upper-bound'),
    }
    if 'directory_tree' in ctx:
        out['directory_tree_count'] = len(ctx.get('directory_tree') or [])
    if 'available_signatures' in ctx:
        out['available_signatures_chars'] = len(ctx.get('available_signatures') or '')
    return out


def _compact_prompt_messages(messages, max_chars=800):
    compacted = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = str(m.get('content') or '')
        compacted.append({
            'role': m.get('role', 'user'),
            'chars': len(content),
            'content': content if len(content) <= max_chars else (content[:max_chars] + f'... [+{len(content) - max_chars} chars]'),
        })
    return compacted


def _task_scoped_diffs(task, compacted_diffs):
    if not compacted_diffs:
        return []
    owned = {
        str(p).replace('\\', '/')
        for p in ((task.get('target_files') or []) + (task.get('test_files') or []))
        if p
    }
    if not owned:
        return compacted_diffs[:1]
    matched = [
        d for d in compacted_diffs
        if isinstance(d, dict) and str(d.get('file_path') or '').replace('\\', '/') in owned
    ]
    return matched or compacted_diffs[:1]


def _compact_interrupt_lanes(lanes):
    if not isinstance(lanes, dict):
        return {}
    return {
        k: {
            'status': v.get('status'),
            'error': v.get('error'),
            'conflicts': v.get('conflicts'),
            'task_ids': [t.get('id') for t in (v.get('tasks') or []) if isinstance(t, dict) and t.get('id')],
        }
        for k, v in lanes.items()
        if isinstance(v, dict)
    }


class State(TypedDict, total=False):
    run_id: str
    design: dict
    plan: dict
    options: dict
    blackboard: dict
    lanes: Annotated[dict, merge_results]
    status: str
    report: dict
    qa: list


class WorkerState(TypedDict, total=False):
    run_id: str
    lane: dict
    design: dict
    options: dict
    constraints: list
    context: dict
    prompt_preview: list
    feedback: dict
    retry_count: int
    max_retries: int
    test_summary: dict
    files_diff: list
    status: str
    error: str
    model_usage: dict | None


class ExecutionCore:
    def __init__(self, directory, provider=None):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.provider = provider
        self.connection = sqlite3.connect(self.directory / 'langgraph_checkpoints.sqlite3', check_same_thread=False)
        self.checkpointer = SqliteSaver(self.connection)
        self.checkpointer.setup()
        with self.db() as db:
            collaboration.install(db)
            recovery.install(db)
            db.execute('CREATE TABLE IF NOT EXISTS execution_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, type TEXT, body TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_hitl_pending(run_id TEXT PRIMARY KEY, lane_id TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_pause(run_id TEXT PRIMARY KEY, requested INTEGER, note TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_roots(run_id TEXT PRIMARY KEY, parent TEXT NOT NULL)')
        self.locks, self.guard = {}, threading.Lock()
        self.worker = self._worker_graph()
        self.graph = self._graph()

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.directory / 'execution_events.sqlite3', timeout=30)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def emit(self, rid, kind, value):
        with self.db() as db:
            db.execute('INSERT INTO execution_events(run_id,type,body) VALUES (?,?,?)', (rid, kind, json.dumps(value, ensure_ascii=False)))

    def events(self, rid, after=0):
        with self.db() as db:
            rows = db.execute('SELECT seq,type,body FROM execution_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 100', (rid, after)).fetchall()
        return [dict(id=r[0], type=r[1], data=json.loads(r[2])) for r in rows]

    def directory_for(self, rid):
        with self.db() as db:
            row = db.execute('SELECT parent FROM execution_roots WHERE run_id=?', (rid,)).fetchone()
        parent = Path(row[0]) if row else self.directory.parent / 'workspaces'
        if parent.resolve() != parent:
            raise ValueError('工作目录已被重定向')
        return resolve_file(parent, safe_name(rid))

    def bind_directory(self, rid, path):
        path = Path(path)
        if not path.is_absolute() or str(path).startswith(('//', '\\\\')) or not path.is_dir():
            raise ValueError('请选择已有的本地绝对目录')
        parent = path.resolve()
        target = resolve_file(parent, safe_name(rid))
        with self.guard:
            if rid in self.locks or self.graph.get_state(self.config(rid)).values:
                raise ValueError('已开始执行，工作目录已锁定')
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT parent FROM execution_roots WHERE run_id=?', (rid,)).fetchone()
                if row and Path(row[0]) == parent:
                    return target
                if row or target.exists():
                    raise ValueError('目录已绑定或子目录已存在，不能接管已有文件')
                target.mkdir()
                db.execute('INSERT INTO execution_roots VALUES (?,?)', (rid, str(parent)))
        return target

    def workspace(self, rid):
        return Sandbox(self.directory_for(rid))

    def config(self, rid, lane=None):
        return dict(configurable=dict(thread_id=f'execution:{safe_name(rid)}' + (f':{safe_name(lane)}' if lane else '')), recursion_limit=500, max_concurrency=4)

    def read(self, rid):
        snap = self.graph.get_state(self.config(rid))
        values = copy.deepcopy(snap.values)
        if values:
            with self.db() as db:
                records = [json.loads(row[0]).get('usage') for row in db.execute("SELECT body FROM execution_events WHERE run_id=? AND type='model.usage'", (rid,))]
                rows=db.execute("""SELECT seq,type,body FROM execution_events WHERE run_id=? AND
                    (type IN ('flow.step','l2.task','hitl.paused','review.reopened','retry.triggered') OR
                     (type='node.status' AND json_extract(body,'$.node')='gate_node')) ORDER BY seq""",(rid,)).fetchall()
            events=[(n,k,json.loads(raw)) for n,k,raw in rows]
            values['lane_failures']=lane_ledger((n,k,d) for n,k,d in events if k in ('node.status','retry.triggered'))
            digest=values.get('options',{}).get('flow',{}).get('digest')
            values['trace']=execution_trace(events,digest)
            if digest:
                values['collaboration']=collaboration.Bus(self,values).read()
            values['task_steps']=[d for _,k,d in events if k=='l2.task']
            reported = [u for u in records if isinstance(u,dict) and isinstance(u.get('total_tokens'),int)]
            values['model_usage'] = dict(calls=len(records), reported_calls=len(reported), unknown_calls=len(records)-len(reported),
                                         reported_total_tokens=sum(u['total_tokens'] for u in reported),
                                         total_tokens=sum(u['total_tokens'] for u in reported) if len(records)==len(reported) and records else None)
            if values.get('options',{}).get('recovery'):
                values['recovery_log']=recovery.history(self,rid)
                values['waiting'] = recovery.schedule(values,self._deps(values))[1]
            values['checkpoint_id'] = snap.config['configurable'].get('checkpoint_id')
            values['interrupted'] = bool(snap.interrupts)
            if snap.interrupts:
                values['status'] = 'awaiting_approval'
            with self.db() as db:
                last = db.execute('SELECT type,body FROM execution_events WHERE run_id=? ORDER BY seq DESC LIMIT 1', (rid,)).fetchone()
            if last:
                event = json.loads(last[1])
                if last[0]=='execution.error' or (last[0]=='node.status' and event.get('status')=='failed'):
                    values.update(status='failed', last_error=event.get('error'))
            with self.db() as db:
                pause = db.execute('SELECT requested FROM execution_pause WHERE run_id=?',(rid,)).fetchone()
            if pause and pause[0] and snap.interrupts:
                values['status']='paused'
        return values

    def history(self, rid):
        return [dict(checkpoint_id=s.config['configurable'].get('checkpoint_id'), status=s.values.get('status'), next=list(s.next))
                for s in self.graph.get_state_history(self.config(rid), limit=30)]

    def validate(self, design, plan):
        plan = android_build_plan(design, plan)
        for key in ('target_stack', 'repo_layout', 'api_contracts', 'db_ddl', 'smoke_scenarios'):
            if not design.get(key):
                raise ValueError(f'detailed_design.{key} 缺失；请先由上游补齐工程蓝图')
        layout = {f['path'] for f in design['repo_layout']}
        for name in layout:
            resolve_file(self.directory / 'path-validation', name)
        tasks = plan.get('tasks', [])
        ids = {t['id'] for t in tasks}
        assigned, writes = set(), {}
        for ws in plan.get('workstreams', []):
            safe_name(ws['id'])
            for tid in ws['task_ids']:
                if tid not in ids or tid in assigned:
                    raise ValueError('工作包任务须存在且恰好归组一次')
                assigned.add(tid)
        if assigned != ids or not tasks:
            raise ValueError('任务或工作包缺失')
        owners = {tid: w['id'] for w in plan['workstreams'] for tid in w['task_ids']}
        by_id = {t['id']: t for t in tasks}
        dependencies = {w['id']: set() for w in plan['workstreams']}
        web = design['target_stack'].get('backend') == 'fastapi'
        producers = {p:t['id'] for t in tasks for p in t.get('target_files', [])}
        for task in tasks:
            for path in task.get('target_files', []) + task.get('test_files', []):
                if path not in layout:
                    raise ValueError(f'未规划文件：{path}')
                if (web and task.get('kind') == 'verification' and path in task.get('test_files', [])
                        and path not in task.get('target_files', []) and path in producers
                        and producers[path] in {d['task_id'] for d in task.get('depends_on', [])}):
                    continue
                previous = writes.setdefault(path, owners[task['id']])
                if previous != owners[task['id']]:
                    raise ValueError(f'工作包重复写文件：{path}')
            for d in task.get('depends_on', []):
                if d['task_id'] not in ids:
                    raise ValueError('任务依赖不存在')
                if owners[d['task_id']] != owners[task['id']]:
                    dependencies[owners[task['id']]].add(owners[d['task_id']])
        done = set()
        while len(done) < len(dependencies):
            ready = {key for key, deps in dependencies.items() if key not in done and deps <= done}
            if not ready:
                raise ValueError('工作包依赖成环')
            done |= ready
        return dependencies

    def execute(self, rid, design=None, plan=None, options=None):
        if design and plan:
            plan = android_build_plan(design, plan)
        with self.guard:
            lock = self.locks.setdefault(rid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('该项目已在执行')
        try:
            with self.db() as db:
                db.execute('UPDATE execution_pause SET requested=0 WHERE run_id=?',(rid,))
            self.emit(rid,'node.status',dict(node='execution',status='running'))
            snap = self.graph.get_state(self.config(rid))
            if snap.values:
                if design:
                    saved_plan = android_build_plan(snap.values['design'], snap.values['plan'])
                    same_plan = saved_plan == plan
                    # Older Windows checkpoints stored their original tasks in one combined package.
                    if not same_plan and design['target_stack'].get('backend') == 'windows-desktop':
                        saved_groups = saved_plan.get('workstreams') or []
                        same_plan = (
                            len(saved_groups) == 1
                            and saved_groups[0].get('title') == 'Windows 应用实现与测试'
                            and saved_groups[0]['task_ids'] == [
                                task_id for group in plan['workstreams'] for task_id in group['task_ids']
                            ]
                            and dict(saved_plan, workstreams=plan['workstreams']) == plan
                        )
                    if snap.values['design'] != design or not same_plan:
                        raise ValueError('蓝图已变化，请创建新的运行，不能覆盖旧检查点')
                if snap.interrupts:
                    with self.db() as db:
                        pending = db.execute('SELECT lane_id FROM execution_hitl_pending WHERE run_id=?', (rid,)).fetchone()
                    updates = {}
                    if pending:
                        updates['lanes'] = {
                            key: dict(snap.values['lanes'][key], status='pending' if snap.values['options'].get('recovery') else 'awaiting_approval')
                            for key in _pending_lanes(pending[0])
                        }
                        state = snap.values
                        backend = state['design']['target_stack'].get('backend')
                        if ((backend == 'fastapi' and 'qa_budget' in state['options'])
                                or (backend == 'windows-desktop' and state['options'].get('recovery'))):
                            deps = self._deps(state)
                            for key in _affected_checks(state['plan'], deps, set(updates['lanes'])):
                                if state['lanes'].get(key, {}).get('status') in ('merged','awaiting_approval'):
                                    updates['lanes'][key] = dict(state['lanes'][key], status='pending', tasks=[])
                    if snap.values['options'].get('recovery') and not pending and any(
                            v['status']=='awaiting_approval' for v in snap.values['lanes'].values()):
                        raise ValueError('请先选择被阻断的任务并提交接管内容')
                    data = Command(resume=True, update=updates)
                elif snap.next:
                    data = None
                else:
                    return self.read(rid)
            else:
                self.validate(design, plan)
                opts = dict(options or {})
                if opts.get("project_policy"):
                    if not opts["project_policy"].get("test_matrix"):
                        opts["project_policy"] = dict(opts["project_policy"], test_matrix=project_policy(design, plan)["test_matrix"])
                elif opts.get("recovery"):
                    opts["project_policy"] = project_policy(design, plan)
                if opts.get("flow"):
                    opts["collaboration_enabled"]=True
                opts['max_retries'] = max(0, min(int(opts.get('max_retries', 2)), 5))
                opts['timeout'] = max(1, min(int(opts.get('timeout', 60)), 300))
                data = dict(run_id=rid, design=design, plan=plan, options=opts, lanes={}, status='running')
            try:
                self.graph.invoke(data, self.config(rid))
                with self.db() as db:
                    db.execute('DELETE FROM execution_hitl_pending WHERE run_id=?', (rid,))
            except Exception as exc:
                self.emit(rid, 'node.status', dict(status='failed', error=str(exc)))
                raise
            return self.read(rid)
        finally:
            lock.release()

    def _step(self, s, node, status, note='', lane=None):
        flow = s.get('options',{}).get('flow')
        if flow:
            self.emit(s['run_id'],'flow.step',dict(node=node,status=status,digest=flow['digest'],
                       lane=lane or s.get('lane',{}).get('id'),note=str(note)[:1600]))

    def _tracked(self, node, fn):
        def run(s):
            self._step(s,node,'running')
            try:
                result = fn(s)
            except Exception as exc:
                self._step(s,node,'failed',exc)
                raise
            failed = result.get('error') or result.get('status') in ('failed','awaiting_approval')
            self._step(s,node,'failed' if failed else 'done',result.get('error') or '')
            return result
        return run

    def _checks(self,s,sandbox,steps,base):
        for name in steps:
            key = 'check.' + name
            self._step(s,key,'running')
            try:
                note = execute_check(name,sandbox,s['design'],s['options'],base)
            except Exception as exc:
                self._step(s,key,'failed',exc)
                return str(exc) or name
            self._step(s,key,'done',note)
        return ''

    def _graph(self):
        graph = StateGraph(State)
        graph.add_node('contract', self._tracked('contract', self._contract))
        graph.add_node('dispatch', self._tracked('dispatch', self._dispatch))
        graph.add_node('module_sandbox_worker', self._tracked('module_sandbox_worker', self._lane))
        graph.add_node('merge', self._tracked('merge', self._merge))
        graph.add_node('human', lambda s: (interrupt(dict(reason='门禁失败或合并冲突，请编辑或提交批注', lanes=_compact_interrupt_lanes(s.get('lanes')))), dict(status='running'))[1])
        graph.add_node('integration', self._tracked('integration', self._integrate))
        graph.add_node('qa_rework', self._tracked('qa_rework', self._qa_rework))
        graph.add_edge(START, 'contract')
        graph.add_edge('contract', 'dispatch')
        graph.add_conditional_edges('dispatch', self._route)
        graph.add_edge('module_sandbox_worker', 'merge')
        graph.add_conditional_edges('merge', lambda s: 'human' if s['status'] == 'awaiting_approval' and not (s['options'].get('recovery') and self._ready(s)) else 'dispatch')
        graph.add_edge('human', 'dispatch')
        graph.add_conditional_edges('integration', self._after_integration)
        graph.add_conditional_edges('qa_rework', lambda s: 'integration' if s['status']=='running' else 'human')
        return graph.compile(checkpointer=self.checkpointer)

    def request_pause(self, rid, note):
        if self.read(rid).get('status') not in ('running','paused'):
            raise ValueError('当前执行不能暂停')
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO execution_pause VALUES (?,1,?)',(rid,note))
        self.emit(rid,'pause.requested',dict(note=note))

    def _dispatch(self, s):
        with self.db() as db:
            row=db.execute('SELECT requested,note FROM execution_pause WHERE run_id=?',(s['run_id'],)).fetchone()
        if row and row[0]:
            interrupt(dict(reason='人工请求暂停',note=row[1]))
        return dict(status='running')

    def _contract(self, s):
        rid, design = s['run_id'], s['design']
        root = self.workspace(rid)
        root.initialize(create_ignore=not s['options'].get('iteration'))
        marker = root.root / '.git' / 'execution-base.json'
        iteration = s['options'].get('iteration')
        digest = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()
        if marker.exists():
            meta = json.loads(marker.read_text())
            if meta['design_digest'] != digest:
                raise ValueError('基座与蓝图版本不一致')
            commit = meta['base_commit']
        elif iteration:
            commit = iteration['baseline']
            parent = self.workspace(iteration['parent'])
            root.git('fetch', '--no-tags', str(parent.root), commit)
            root.git('checkout', '-B', 'main', commit)
            marker.write_text(json.dumps(dict(design_digest=digest, base_commit=commit)))
        else:
            allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
            if design['target_stack'].get('backend') == 'windows-desktop' and 'qa_budget' in s['options']:
                owned = {p for t in s['plan']['tasks'] for p in t.get('target_files', []) + t.get('test_files', [])}
                allowed = [p for p in allowed if p not in owned]
            if allowed:
                result = contract_synthesizer.synthesize(design, self.provider,
                            lambda usage:self.emit(rid,'model.usage',dict(node='BP-CONTRACT',usage=usage)), allowed=allowed)
                root.write_files(result['files'], allowed)
            if design.get('target_stack', {}).get('backend') == 'android-native':
                root.gradle_wrapper(allowed)
            commit = root.commit('Create declared application contracts and scaffold')
            marker.write_text(json.dumps(dict(design_digest=digest, base_commit=commit)))
        dev_spec_doc = s['options'].get('project_policy') if isinstance(s['options'].get('project_policy'), dict) else project_policy(design, s['plan'])
        (root.root / '.git' / 'project-dev-spec.md').write_text(
            render_project_dev_spec_markdown(dev_spec_doc),
            encoding='utf-8',
        )
        lanes = {}
        windows = design['target_stack'].get('backend') == 'windows-desktop'
        roles = {item['path']: item['role'] for item in design['repo_layout']}
        by_id = {task['id']: task for task in s['plan']['tasks']}
        for workstream in s['plan']['workstreams']:
            if iteration and workstream['id'] in iteration['delta']['reused']:
                lanes[workstream['id']] = dict(workstream, status='merged', reused=True,
                    tasks=[dict(id=tid, title=by_id[tid].get('title',tid), status='done', reused=True)
                           for tid in workstream['task_ids']],
                    sandbox=dict(isolation='base', merge_status='merged', commit_sha=commit))
                continue
            if windows or workstream.get('layer') != 0:
                continue
            tasks = []
            for task_id in workstream['task_ids']:
                task = by_id[task_id]
                bound = list(task.get('target_files') or []) + list(task.get('test_files') or [])
                foreign = [name for name in bound if roles.get(name) not in ('scaffold', 'contract')]
                if foreign:
                    # 第 0 层由基座合成器直接产出并标记 merged，不经过泳道执行；
                    # 若这里混入实现任务，它会被静默跳过，因此直接拒绝。
                    raise ValueError(f'第 0 层只允许基座任务；{task_id} 绑定了非基座文件：{", ".join(foreign)}')
                diffs = []
                for name in bound:
                    path = resolve_file(root.root, name)
                    diffs.append(dict(
                        file_path=name, status='added', before_lines=[],
                        after_lines=path.read_text(encoding='utf8', errors='replace').splitlines() if path.exists() else [],
                    ))
                self.emit(rid, 'l2.task', dict(lane=workstream['id'], task=task_id, step='contract', files=list(bound)))
                tasks.append(dict(id=task_id, title=task.get('title', task_id), role=task.get('role', 'backend'),
                                  primitive='contract', status='done', files_diff=diffs,
                                  diff=(diffs[0] if diffs else {}), test_summary={},
                                  retry=dict(count=0, max=0), hitl_status='pending'))
            lanes[workstream['id']] = dict(id=workstream['id'], title=workstream.get('title', workstream['id']),
                                           layer=0, status='merged', tasks=tasks,
                                           sandbox=dict(isolation='base', merge_status='merged'))
        board = dict(workspace_root=str(root.root), base_commit=commit, contracts=design['api_contracts'],
                     api_routes_registered=[], worktrees={},
                     active_constraints=[dict(comment=iteration['change'])] if iteration else [], test_metrics={})
        self.emit(rid, 'node.status', dict(node='BP-CONTRACT', status='done', commit_sha=commit))
        board['active_constraints'].extend(run_route(self,s,'l1:plan',root,board['active_constraints']))
        if s["options"].get("collaboration_enabled"):
            collaboration.assign(self,s,lanes,commit)
        return dict(blackboard=board, lanes=lanes)

    def _deps(self,s):
        flow=s['options'].get('flow')
        if flow:
            return {k:set(v) for k,v in flow['deps'].items()}
        return self.validate(s['design'], s['plan'])

    def _ready(self, s):
        deps = self._deps(s)
        if s['options'].get('recovery'):
            return recovery.schedule(s, deps)[0]
        merged = {key for key, val in s.get('lanes', {}).items() if val.get('status') == 'merged'}
        return [w for w in s['plan']['workstreams'] if w['id'] not in merged and deps[w['id']] <= merged]

    def _route(self, s):
        ready = self._ready(s)
        if not ready:
            if s['options'].get('recovery') and recovery.schedule(s,self._deps(s))[1]:
                return 'human'
            return 'integration'
        ready = ready[:s['options'].get('parallelism', 4)]
        return [Send('module_sandbox_worker', dict(run_id=s['run_id'], design=s['design'], plan=s['plan'],
                     options={**s['options'], **s['options'].get('lane_config', {}).get(w['id'], {})},
                     lane=w, constraints=s['blackboard']['active_constraints'])) for w in ready]

    def _lane(self, s):
        lane = s['lane']
        root = self.workspace(s['run_id'])
        # Main graph fanout writes distinct worktrees; Git serializes ref updates itself.
        sandbox = root.worktree(lane['id'])
        by_id = {t['id']:t for t in s['plan']['tasks']}
        tasks = [by_id[tid] for tid in lane['task_ids']]
        # Borrow verifier-owned module tests; no undeclared path is invented.
        ids = set(lane['task_ids'])
        tests = set(p for t in tasks for p in t.get('test_files', []))
        if s['design']['target_stack'].get('backend') != 'windows-desktop' and not uses_maven(s['design']):
            for t in s['plan']['tasks']:
                deps = {d['task_id'] for d in t.get('depends_on', [])}
                if t.get('kind') == 'verification' and deps and deps <= ids:
                    tests.update(t.get('test_files', []))
        allowed = sorted(set(p for t in tasks for p in t.get('target_files', []) + t.get('test_files', [])) | tests)
        web = s['design']['target_stack'].get('backend') == 'fastapi' and 'qa_budget' in s['options']
        if web:
            foreign = {p for t in s['plan']['tasks'] if t['id'] not in ids for p in t.get('target_files', [])}
            allowed = [p for p in allowed if p not in foreign]
        if iteration := s['options'].get('iteration'):
            allowed = sorted(set(allowed).intersection(iteration['delta']['files']))
            readonly = lane['id'] in iteration['delta'].get('checks',[])
            selected = iteration['delta']['regression' if readonly else 'tasks']
            tasks = [t for t in tasks if t['id'] in selected]
            if (not readonly and not allowed) or not tasks:
                raise ValueError('增量编排没有可执行的任务或文件')
        deferred = web and not tests and bool(allowed) and any(
            t.get('kind') == 'verification' and t.get('test_files') and
            ids.intersection(d['task_id'] for d in t.get('depends_on', [])) for t in s['plan']['tasks'])
        worker_input = dict(run_id=s['run_id'], lane=dict(lane, tasks=tasks, allowed_files=allowed, gate_tests=sorted(tests), deferred=deferred),
                            design=s['design'], options=s['options'], constraints=s['constraints'], retry_count=0,
                            max_retries=s['options']['max_retries'], status='running')
        cfg = self.config(s['run_id'], lane['id'])
        previous = self.worker.get_state(cfg)
        readonly = not allowed and (web or (
            s['design']['target_stack'].get('backend') == 'windows-desktop'
            and s['options'].get('recovery')))
        if readonly and previous.values:
            # Both interrupted and completed checks must see the corrected main.
            sandbox.git('merge', '--ff-only', 'main')
        if previous.next:
            worker_input = None
        elif previous.values:
            if not readonly and previous.values.get('status') == 'passed':
                result = previous.values
                return dict(lanes={lane['id']: self._lane_result(result, sandbox)})
            # HITL has updated state; a fresh bounded attempt retains its feedback.
            worker_input.update(feedback=previous.values.get('feedback', {}), constraints=previous.values.get('constraints', s['constraints']))
        if worker_input is not None:
            constraints = list(worker_input['constraints'])
            if s['options'].get('collaboration_enabled'):
                constraints = [x for x in constraints if x.get('scope')!='handoff'] + collaboration.receive(self,s)
            notes = run_route(self,worker_input,'l2:'+lane['id'],sandbox,constraints)
            worker_input['constraints'] = [*constraints,*notes]
        result = self.worker.invoke(worker_input, cfg)
        return dict(lanes={lane['id']: self._lane_result(result, sandbox)})

    def _lane_result(self, result, sandbox):
        lane = result['lane']
        test = result.get('test_summary', {})
        logs = [dict(level=level, text=test[key]) for key,level in (('stdout','info'),('stderr','error')) if test.get(key)]
        compacted_diffs = [_compact_diff_entry(d) for d in (result.get('files_diff') or [])]
        compact_ctx = _compact_context_meta(result.get('context'))
        compact_msgs = _compact_prompt_messages(result.get('prompt_preview'))
        preview_str = '\n\n'.join(m['role'] + ':\n' + m['content'] for m in compact_msgs)[:1200]
        raw_ctx_paths = [f['path'] for f in (result.get('context') or {}).get('context_files', []) if isinstance(f, dict) and f.get('path')]
        tasks = []
        for idx, t in enumerate(lane['tasks']):
            task_diffs = _task_scoped_diffs(t, compacted_diffs)
            tasks.append(dict(
                id=t['id'], title=t.get('title', t['id']), role=t.get('role', 'developer'),
                primitive='verifier' if t.get('kind') in ('verification', 'integration') else 'generator',
                status='done' if result['status'] == 'passed' else result['status'],
                files_diff=task_diffs,
                diff=(task_diffs[0] if task_diffs else {}),
                test_summary=test.get('checks', {}).get(t['id'], test),
                retry=dict(count=result.get('retry_count', 0), max=result['max_retries']),
                context=compact_ctx if idx == 0 else {'token_estimate': compact_ctx.get('token_estimate', 0)},
                context_files=raw_ctx_paths,
                token_usage=(result.get('model_usage') or {}).get('prompt_tokens'),
                token_usage_kind='provider_reported' if (result.get('model_usage') or {}).get('prompt_tokens') is not None else 'unavailable',
                token_estimate=(result.get('context') or {}).get('token_estimate'),
                model_usage=result.get('model_usage'),
                prompt_messages=compact_msgs if idx == 0 else [],
                prompt_preview=preview_str if idx == 0 else '',
                logs=[dict(level=level, text=summary[k]) for summary in [test['checks'][t['id']]]
                      for k, level in (('stdout', 'info'), ('stderr', 'error')) if summary.get(k)]
                     if t['id'] in test.get('checks', {}) else logs,
                hitl_status='awaiting_approval' if result['status'] != 'passed' else 'pending',
            ))
        if checks := test.get('checks'):
            for task in tasks:
                check = checks.get(task['id'])
                if check is None:
                    task.update(status='pending', test_summary={}, logs=[], hitl_status='pending')
                elif check['exit_code'] == 0 and check['passed'] and (task['id'] != list(checks)[-1] or result['status'] == 'passed'):
                    task.update(status='done', hitl_status='pending')
        return dict(id=lane['id'], title=lane.get('title', lane['id']), layer=lane.get('layer'), status=result['status'], tasks=tasks,
                    sandbox=dict(worktree=str(sandbox.root), branch=f"feat/{lane['id']}", isolation='git-worktree', merge_status=result['status']))

    def _worker_graph(self):
        graph = StateGraph(WorkerState)
        graph.add_node('context_node', self._tracked('context_node', self._context))
        graph.add_node('generator_node', self._tracked('generator_node', self._generate))
        graph.add_node('gate_node', self._tracked('gate_node', self._gate))
        graph.add_node('reflection_node', self._tracked('reflection_node', self._reflect))
        graph.add_edge(START, 'context_node')
        graph.add_edge('context_node', 'generator_node')
        graph.add_edge('generator_node', 'gate_node')
        graph.add_conditional_edges('gate_node', lambda s: END if s['status'] == 'passed' or s['retry_count'] >= s['max_retries'] or not s['lane']['allowed_files'] or s.get('test_summary',{}).get('route')=='takeover' else 'reflection_node')
        graph.add_edge('reflection_node', 'context_node')
        return graph.compile(checkpointer=self.checkpointer)

    def _context(self, s):
        sandbox = self.workspace(s['run_id']).worktree(s['lane']['id'])
        layout = [f['path'] for f in s['design']['repo_layout']]
        patterns = s['options'].get('scope_paths') or layout
        if isinstance(patterns,str):
            patterns = [p.strip() for p in patterns.split(',') if p.strip()]
        allowed_files = list(s['lane'].get('allowed_files') or [])
        contracts = [f['path'] for f in s['design']['repo_layout'] if f['role'] in ('contract','scaffold')]
        scope = allowed_files + contracts + [name for name in layout if any(fnmatch.fnmatchcase(name,p) for p in patterns)]
        is_win = s['design']['target_stack'].get('backend') == 'windows-desktop'
        if is_win:
            scope.sort(key=lambda p: (not p.endswith('.cs'), p.endswith('Designer.cs')))
        context = retrieve(sandbox.root, scope, s['options'].get('token_budget', 4000), priority_paths=allowed_files + contracts)
        if is_win:
            context['available_signatures'] = retrieve_scoped_signatures(sandbox.root, scope, allowed_files, max_chars=14000)
        context['directory_tree'] = [name for name in layout if resolve_file(sandbox.root,name).exists()]
        if 'project_policy' in s['options']:
            context['project_policy'] = compact_policy_for_prompt(s['options']['project_policy'], allowed_files)
        return dict(context=context)

    def _generate(self,s):
        lane=s['lane']
        sandbox=self.workspace(s['run_id']).worktree(lane['id'])
        if s['options'].get('recovery') and s.get('test_summary',{}).get('category')=='test':
            try:
                return recovery.qa_retry(self,s,sandbox)
            except Exception as exc:
                return dict(error='测试变更需要接管：'+str(exc),prompt_preview=[],model_usage=None)
        notes=run_route(self,s,'l3:'+lane['id'],sandbox,s['constraints'],lane['allowed_files'])
        constraints=[*s['constraints'],*notes]
        result=self._generate_files(dict(s,constraints=constraints))
        if notes:
            result['constraints']=constraints
        return result

    def _generate_files(self, s):
        rid, lane = s['run_id'], s['lane']
        # 自愈阶段冻结已规划的门禁测试：只让模型改实现，避免通过削弱断言“通过”。
        # 用“从允许集合中移除”而不是“写完后比对内容”，否则模型重新输出测试就会永久卡住。
        sandbox = self.workspace(rid).worktree(lane['id'])
        frozen = {path for path in lane['gate_tests']
                  if s.get('feedback') and resolve_file(sandbox.root, path).is_file()}
        allowed = [path for path in lane['allowed_files'] if path not in frozen]
        if not allowed and ('qa_budget' in s['options'] or s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design'])):
            if not lane['allowed_files'] and s['design']['target_stack'].get('backend') == 'fastapi' and 'qa_budget' in s['options']:
                return dict(error='', prompt_preview=[], model_usage=None)
            for task in lane['tasks']:
                self.emit(rid,'l2.task',dict(lane=lane['id'],task=task['id'],step='verify',files=task.get('test_files',[])))
            return dict(error='', prompt_preview=[], model_usage=None)
        task_view = dict(lane, allowed_files=allowed)
        conversation = module_coder.messages(task_view, s['context'], s['constraints'], s['design'], s.get('feedback'))
        self.emit(rid, 'node.status', dict(node='generator_node', workstream_id=lane['id'], status='running'))
        usage = None
        def record_usage(value):
            nonlocal usage
            usage = value
            self.emit(rid,'model.usage',dict(node='generator_node',workstream_id=lane['id'],usage=value))
        try:
            if s['options'].get('iteration'):
                for task in lane['tasks']:
                    paths = sorted(set(allowed).intersection(task.get('target_files', [])))
                    if not paths:
                        continue
                    self.emit(rid,'l2.task',dict(lane=lane['id'],task=task['id'],step='patch',files=paths))
                    patch_sources(self.provider, sandbox, s['design'], paths,
                                  dict(change=s['constraints'], feedback=s.get('feedback')), record_usage)
                return dict(error='', prompt_preview=[], model_usage=usage)
            backend = s['design']['target_stack'].get('backend','').lower()
            large_windows = (s['options'].get('recovery') and backend == 'windows-desktop'
                             and len(s['design']['repo_layout']) > 12)
            if large_windows and (targets := recovery.rejected_files(self, s, sandbox, allowed)):
                for path in targets:
                    owner = next(t for t in lane['tasks'] if path in t.get('target_files', []) + t.get('test_files', []))
                    self.emit(rid, 'l2.task', dict(lane=lane['id'], task=owner['id'], step='patch', files=[path]))
                    patch_sources(self.provider, sandbox, s['design'], [path],
                                  dict(contract=recovery.contract(s), feedback=s['feedback']), record_usage)
                return dict(error='', prompt_preview=[], model_usage=usage)
            if large_windows or ('qa_budget' in s['options'] and backend == 'fastapi'):
                pending = set(allowed)
                partial = large_windows and '未按当前 L2 任务生成文件' in (
                    s.get('feedback') or {}).get('failure_output', '')
                for index, task in enumerate(lane['tasks']):
                    paths = pending.intersection(task.get('target_files', []) + task.get('test_files', []))
                    if index == len(lane['tasks'])-1:
                        paths = pending.copy()
                    self.emit(rid, 'l2.task', dict(lane=lane['id'],task=task['id'],step='generate' if paths else 'verify', files=sorted(paths)))
                    if not paths:
                        continue
                    related = [task]
                    if large_windows:
                        # A single file may implement several tasks. Generate it once with
                        # every relevant acceptance clause, including read-only checks.
                        related += [other for other in lane['tasks'] if other != task and (
                            not other.get('target_files') or paths.intersection(other['target_files']))]
                    view = dict(task_view, tasks=related, task_ids=[t['id'] for t in related], allowed_files=sorted(paths))
                    if partial and all(resolve_file(sandbox.root, p).is_file() for p in paths):
                        # Only reuse the generated prefix on a manifest error. The full lane
                        # is still independently reviewed and tested before commit.
                        self.emit(rid, 'l2.task', dict(lane=lane['id'], task=task['id'],
                                                       step='reuse_draft', files=sorted(paths)))
                        pending -= paths
                        continue
                    partial = False
                    batches = [[p] for p in sorted(paths)] if large_windows else [sorted(paths)]
                    for batch in batches:
                        scoped = dict(view, allowed_files=batch)
                        ctx = self._context(dict(s, lane=dict(lane, allowed_files=batch)))['context']
                        conversation = module_coder.messages(scoped, ctx, s['constraints'], s['design'], s.get('feedback'))
                        if large_windows:
                            conversation[0]['content'] += (
                                ' 本次只生成一个完整文件 ' + batch[0] +
                                '。即使任务涉及其他文件，其他文件另行生成。严格沿用已有签名与命名空间。')
                        out = module_coder.generate(conversation, self.provider, record_usage)
                        actual = [f['path'] for f in out['files']]
                        if sorted(actual) != batch:
                            raise ValueError('未按当前 L2 任务生成文件：期望 '+str(batch)+'，实际 '+str(actual)[:500])
                        sandbox.write_files(out['files'], batch)
                    pending -= paths
                return dict(error='', prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)
            if (s['design']['target_stack'].get('backend') == 'windows-desktop' and 1 < len(allowed) <= 8
                    and '生成文件清单不匹配' in (s.get('feedback') or {}).get('failure_output', '')):
                result = module_coder.regenerate_files(task_view, s['context'], s['constraints'], s['design'],
                                                      s['feedback'], self.provider, record_usage)
            else:
                result = module_coder.generate(conversation, self.provider, record_usage)
            if s['design']['target_stack'].get('backend') == 'windows-desktop':
                # Documentation outside the assigned scope cannot be written.
                result['files'] = [item for item in result['files'] if item['path'] in allowed]
            actual = {f['path'] for f in result['files']}
            if actual != set(allowed):
                raise ValueError(f'生成文件清单不匹配。缺少：{sorted(set(allowed) - actual)}；额外：{sorted(actual - set(allowed))}')
            sandbox.write_files(result['files'], allowed)
            return dict(error='', prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)
        except Exception as exc:
            return dict(error=str(exc), prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)

    def _gate(self, s):
        rid, lane = s['run_id'], s['lane']
        sandbox = self.workspace(rid).worktree(lane['id'])
        callback = lambda kind, data: self.emit(rid, kind, dict(data, workstream_id=lane['id']))
        revision=None
        guarded=s['options'].get('recovery')
        policy_result = None
        if not s.get('error') and guarded and lane['allowed_files']:
            policy_violations = [
                v for v in check_files_against_policy(sandbox.root, lane['allowed_files'], s['options'].get('project_policy'))
                if v.get('severity', 'error') == 'error'
            ]
            if policy_violations:
                policy_result = dict(
                    exit_code=1,
                    passed=0,
                    failed=len(policy_violations),
                    coverage=None,
                    stdout='',
                    stderr='\n'.join(
                        f"{v['path']}:{v['line']}: {v['rule']} {v['reason']}（错误原因：{v['detailed_error_reason']}）"
                        for v in policy_violations[:6]
                    ),
                    policy_violations=policy_violations,
                )
        if not s.get('error') and policy_result is None:
            try:
                if guarded:
                    parent=sandbox.git('rev-parse','HEAD')
                    replay=recovery.recover_commit(self,s,sandbox,parent)
                    if replay:
                        return replay
                    for name in lane['allowed_files']:
                        if name.startswith('build/') and name.lower().endswith(('.cmd','.bat','.ps1')) and resolve_file(sandbox.root,name).is_file():
                            sandbox.git('add','-f','--',name)
                    revision=recovery.review(self,s,sandbox.diff(),dict(parent=parent))
                run_route(self,s,'review:'+lane['id'],sandbox,s['constraints'],lane['allowed_files'])
            except Exception as exc:
                s = dict(s,error=str(exc))
        file_gate = s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design']) or lane.get('deferred')
        if s.get('error'):
            result = dict(exit_code=-1, passed=0, failed=0, coverage=None, stdout='', stderr=s['error'])
        elif policy_result is not None:
            result = policy_result
        elif file_gate and guarded and not lane['allowed_files']:
            result = sandbox.run(verification_command(s['design'],s['options']),s['options']['timeout'],callback)
        elif file_gate:
            missing = [path for path in lane['allowed_files'] if not resolve_file(sandbox.root, path).is_file()]
            result = dict(exit_code=1 if missing else 0, passed=0, failed=len(missing), coverage=None,
                          verification='file_scope', checked_files=lane['allowed_files'],
                          stdout='泳道文件范围检查。应用构建与冒烟测试在集成阶段执行。',
                          stderr='缺少泳道文件：' + '、'.join(missing) if missing else '')
            if (not missing and guarded and len(s['design']['repo_layout']) > 12
                    and s['design']['target_stack'].get('backend') == 'windows-desktop'
                    and any(path.endswith('.cs') for path in lane['allowed_files'])):
                result = sandbox.compile_windows_library(s['options']['timeout'], callback)
        elif not lane['allowed_files'] and 'qa_budget' in s['options'] and s['design']['target_stack'].get('backend') == 'fastapi':
            from .smoke_runner import run_smoke
            checks = {}
            for task in lane['tasks']:
                files = task.get('test_files', [])
                self.emit(rid, 'l2.task', dict(lane=lane['id'], task=task['id'], step='verify', files=files))
                command = verification_command(s['design'], s['options'])
                if files:
                    command += ' ' + ' '.join(files)
                result = sandbox.run(command, s['options']['timeout'], callback, measure_coverage=True)
                if not files and not result['exit_code'] and s['design'].get('smoke_scenarios'):
                    smoke = run_smoke(sandbox, s['design']['smoke_scenarios'], s['options']['timeout'])
                    result['smoke_scenarios'] = smoke
                    if not smoke or not all(x['passed'] for x in smoke):
                        result.update(exit_code=1, stderr=json.dumps(smoke, ensure_ascii=False))
                checks[task['id']] = result
                if result['exit_code'] or not result['passed']:
                    break
            result = dict(result, checks=checks)
        elif not lane['allowed_files'] and 'qa_budget' in s['options']:
            result = sandbox.run(verification_command(s['design'], s['options']), s['options']['timeout'], callback, measure_coverage=True)
        elif not lane['gate_tests']:
            result = dict(exit_code=-1, passed=0, failed=0, coverage=None, stdout='', stderr='该泳道没有已规划的测试文件，不能声明门禁通过')
        else:
            command = verification_command(s['design'], s['options'])
            # Explicit test paths make module verification independent of unfinished lanes.
            coverage_files = [p for p in lane['allowed_files'] if p.endswith('.py') and not p.startswith('tests/')]
            is_android = s['design']['target_stack'].get('backend') == 'android-native'
            gate = command if is_android else command + ' ' + ' '.join(lane['gate_tests'])
            result = sandbox.run(gate, s['options']['timeout'], callback,
                                 measure_coverage=True, coverage_files=coverage_files)
        diff = sandbox.diff(self.read(rid)['blackboard']['base_commit'])
        passed = result['exit_code'] == 0 and (file_gate or result['passed'] > 0)
        threshold = s['options'].get('coverage_threshold')
        if threshold is not None and not file_gate:
            passed = passed and result['coverage'] is not None and result['coverage'] >= threshold
        if passed and (flow := s['options'].get('flow')):
            error = self._checks(s,sandbox,flow['lanes'][lane['id']]['steps'],self.read(rid)['blackboard']['base_commit'])
            if error:
                passed = False
                result.update(exit_code=1,stderr=error)
        if passed and guarded and (missing_cases:=recovery.missing_retests(self,rid,lane['id'],result)):
            passed=False
            result.update(exit_code=1,stderr='缺少原失败用例的复验结果：'+', '.join(missing_cases))
        status = 'passed' if passed else 'awaiting_approval'
        if passed:
            # The generic Gradle ignore rule also matches declared Windows build scripts.
            if s['design']['target_stack'].get('backend') == 'windows-desktop':
                for name in lane['allowed_files']:
                    if name.startswith('build/') and name.lower().endswith(('.cmd', '.bat', '.ps1')):
                        resolve_file(sandbox.root, name)
                        sandbox.git('add', '-f', '--', name)
            if guarded:
                try:
                    commit = recovery.verified_commit(self,s,sandbox,revision,result)
                except ValueError as exc:
                    result.update(exit_code=-1,stderr=str(exc))
                    status='awaiting_approval'
            else:
                commit = sandbox.commit('Verified workstream ' + lane['id'])
        if guarded and status!='passed':
            category,owner=recovery.classify(result.get('stderr','')+' '+result.get('stdout',''))
            if lane['allowed_files'] and (category in ('code','transient') or (category=='test' and lane['gate_tests'])) and s['retry_count']<s['max_retries']:
                route='retry'
            else:
                route='takeover'
            result.update(route=route,category=category,owner=owner,
                          diagnostics=reflect(result, [], project_policy=s['options'].get('project_policy'))['diagnostics'])
            recovery.record(self,rid,lane['id'],'route',revision or '',dict(
                owner=owner,category=category,route=route,diagnostics=result['diagnostics'],attempt=s['retry_count']+1,
                reason=(result.get('stderr') or result.get('stdout') or '')[-900:]))
        if status=='passed':
            self._step(s,'commit','done',commit)
        self.emit(rid, 'diff.updated', dict(workstream_id=lane['id'], files_diff=diff))
        self.emit(rid, 'node.status', dict(node='gate_node', workstream_id=lane['id'], status=status, test_summary=result))
        return dict(test_summary=result, files_diff=diff, status=status)

    def _reflect(self, s):
        count = s['retry_count'] + 1
        feedback = reflect(s['test_summary'], s['constraints'], project_policy=s['options'].get('project_policy'))
        self.emit(s['run_id'], 'retry.triggered', dict(workstream_id=s['lane']['id'], retry_count=count))
        return dict(retry_count=count, feedback=feedback)

    def _merge(self, s):
        root = self.workspace(s['run_id'])
        lanes = copy.deepcopy(s['lanes'])
        deps = self._deps(s)
        board = copy.deepcopy(s['blackboard'])
        merged_keys = {k for k, v in lanes.items() if v.get('status') == 'merged'}
        for key in merge_order(lanes):
            if lanes[key]['status'] == 'passed' and deps.get(key, set()) <= merged_keys:
                conflicts = root.merge(key)
                if conflicts:
                    lanes[key].update(status='awaiting_approval', conflicts=conflicts)
                    break
                lanes[key]['status'] = 'merged'
                lanes[key]['sandbox']['merge_status'] = 'merged'
                self._step(s,'merged','done',lane=key)
                merged_keys.add(key)
                if s['options'].get('collaboration_enabled'):
                    collaboration.merged(self,s,key,root.git('rev-parse','HEAD'))
        failed = any(v['status'] not in ('passed', 'merged', 'pending') for v in lanes.values())
        board['worktrees'] = {key: v.get('sandbox') for key,v in lanes.items()}
        board['test_metrics'] = {key: (v.get('tasks') or [{}])[0].get('test_summary') for key,v in lanes.items()}
        for key in lanes:
            worker = self.worker.get_state(self.config(s['run_id'], key)).values
            for item in worker.get('constraints', []):
                if item.get('scope')=='handoff' or item.get('scope','').startswith(('l2:','l3:','review:')):
                    continue
                if item not in board['active_constraints']:
                    board['active_constraints'].append(item)
        if failed:
            self.emit(s['run_id'], 'hitl.paused', dict(reason='门禁或合并未通过'))
        return dict(lanes=lanes, blackboard=board, status='awaiting_approval' if failed else 'running')

    def _integrate(self, s):
        root = self.workspace(s['run_id'])
        if flow := s['options'].get('flow'):
            paths = s['options'].get('iteration',{}).get('delta',{}).get('files',[])
            run_route(self,s,'l1:integration',root,s['blackboard']['active_constraints'],paths)
            error = self._checks(s,root,flow['before_integration'],s['blackboard']['base_commit'])
            if error:
                return dict(status='failed',report=dict(passed=False,commit_sha=root.git('rev-parse','HEAD'),
                    test_summary=dict(exit_code=1,stdout='',stderr=error,passed=0),smoke_scenarios=[]))
        proofs=recovery.integration_evidence(self,s,root) if s['options'].get('recovery') else {}
        probe = qa_checks.checks.get(s['run_id'])
        acceptance = probe(root, s) if probe else []
        result = root.run(verification_command(s['design'], s['options']),
                          s['options']['timeout'], lambda kind, data: self.emit(s['run_id'], kind, data), measure_coverage=True)
        smoke = []
        apk = exe = None
        windows = s['design']['target_stack'].get('backend') == 'windows-desktop'
        if result['exit_code'] == 0 and windows:
            path = resolve_file(root.root, '.studio-delivery/StudioApp.exe')
            exe = dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            smoke.append(dict(name='Windows EXE 冒烟测试', passed=True))
        elif result['exit_code'] == 0 and s['design']['target_stack'].get('backend') == 'android-native':
            emit = lambda kind, data: self.emit(s['run_id'], kind, data)
            built = root.run('gradle assembleDebug', s['options']['timeout'], emit)
            apk_path = resolve_file(root.root, 'app/build/outputs/apk/debug/app-debug.apk')
            if built['exit_code'] == 0 and apk_path.is_file():
                apk = dict(path=apk_path.relative_to(root.root).as_posix(),
                           sha256=hashlib.sha256(apk_path.read_bytes()).hexdigest())
                device = root.run('gradle connectedDebugAndroidTest', s['options']['timeout'], emit)
                smoke.append(dict(name='Android 设备测试', passed=device['exit_code'] == 0 and device['passed'] > 0, result=device))
            else:
                smoke.append(dict(name='Android APK 构建', passed=False, result=built))
        elif result['exit_code'] == 0 and uses_maven(s['design']):
            tests = result.get('integration_tests') or {}
            smoke.append(dict(name='Maven Failsafe 集成测试',
                              passed=tests.get('passed', 0) > 0 and not tests.get('failed'),
                              result=tests))
        elif result['exit_code'] == 0:
            # Run imports and smoke requests in a separate subprocess, never in the API server.
            from .smoke_runner import run_smoke
            smoke = run_smoke(root, s['design']['smoke_scenarios'], s['options']['timeout'])
        passed = result['exit_code'] == 0 and result['passed'] > 0 and bool(smoke) and all(x['passed'] for x in smoke)
        threshold = s['options'].get('coverage_threshold')
        if threshold is not None:
            passed = passed and result['coverage'] is not None and result['coverage'] >= threshold
        passed = passed and all(row['passed'] for row in acceptance)
        report = dict(passed=passed, acceptance=acceptance, test_summary=result, smoke_scenarios=smoke,
                      base_commit=s['blackboard']['base_commit'], commit_sha=root.git('rev-parse', 'HEAD'),
                      diff=root.git('diff', s['blackboard']['base_commit'], 'HEAD', '--'), files_diff=root.diff(s['blackboard']['base_commit']))
        if proofs:
            report['proofs']=proofs
        if exe:
            report['exe'] = exe
        if apk:
            report['apk'] = apk
        self.emit(s['run_id'], 'integration.done', dict(passed=passed, commit_sha=report['commit_sha']))
        board = copy.deepcopy(s['blackboard'])
        board['api_routes_registered'] = smoke[0].get('registered_routes', []) if smoke else []
        previous = s.get('qa', [])
        qa = reconcile(previous,report)
        for issue in qa:
            if issue.get('source'):
                tasks = {t['id'] for t in s['plan']['tasks'] if issue['source'] in t.get('target_files',[])}
                issue['lane'] = next((w['id'] for w in s['plan']['workstreams'] if tasks.intersection(w['task_ids'])),None)
        for issue in qa[len(previous):]:
            self.emit(s['run_id'],'qa.opened',issue)
        for issue in qa:
            used=len(issue.get('attempts',[])) if s['options'].get('recovery') else qa_checks.rounds(qa)
            if issue['status']=='open' and s['options'].get('recovery'):
                category,owner=recovery.classify(issue['evidence'])
                issue.update(category=category,assigned_to=owner)
                if category in ('billing','environment','contract','test'):
                    issue.update(status='manual')
            if issue['status']=='open' and used >= s['options'].get('qa_budget',0):
                issue['status']='unresolved'
        if any(i.get('key') and i['status']!='verified' for i in qa):
            passed = report['passed'] = False
        if s['options'].get('recovery'):
            recovery.record(self,s['run_id'],'integration','integration',report['commit_sha'],
                            dict(passed=passed,issues=[dict(id=q['id'],status=q['status']) for q in qa]))
        if s['options'].get('collaboration_enabled'):
            collaboration.integrate(self,s,report)
        return dict(report=report, blackboard=board, qa=qa, status='complete' if passed else 'failed')

    def _after_integration(self, s):
        if s['status'] == 'complete':
            return END
        if (s.get('report') and s['design']['target_stack'].get('backend') in ('windows-desktop','fastapi')
                and (s['options'].get('recovery') or qa_checks.rounds(s.get('qa',[])) < min(s['options'].get('qa_budget',0),3))
                and any(q['status']=='open' for q in s.get('qa',[]))):
            return 'qa_rework'
        return 'human'

    def _qa_rework(self, s):
        rid, report = s['run_id'], s['report']
        root = self.workspace(rid)
        qa = copy.deepcopy(s.get('qa', []))
        if any(q.get('source') and q['status']=='open' for q in qa):
            return qa_checks.repair(self,s,root,qa)
        issue = min((q for q in qa if q['status']=='open'),key=lambda q:len(q['attempts']))
        evidence = issue['evidence']
        try:
            eligible = writable(s['design'])
            protected = {p for t in s['plan']['tasks'] for p in t.get('test_files', [])}
            if iteration := s['options'].get('iteration'):
                eligible.intersection_update(iteration['delta']['files'])
            allowed = sorted({p for task in s['plan']['tasks'] for p in task.get('target_files', [])
                              if p in eligible - protected})
            matches = [name for name in allowed if name in evidence]
            if matches:
                allowed = matches
            issue['owners'] = [t['id'] for t in s['plan']['tasks'] if set(allowed).intersection(t.get('target_files',[]))]
            if not allowed or not evidence:
                raise ValueError('没有可定位的错误证据或允许修改的实现文件')
            if root.git('rev-parse', 'HEAD') != report['commit_sha'] or root.git('status','--porcelain'):
                raise ValueError('工作区已变化，需人工审阅')
            from .iterations import propose_patch, apply_edits
            edits, note = propose_patch(self.provider, root, s['design'], allowed,
                dict(failure=issue, previous=[q.get('summary') for q in qa], constraints=s['blackboard']['active_constraints']),
                lambda usage: self.emit(rid, 'model.usage', dict(node='qa_rework',usage=usage)))
            recovery.approve_patch(self,s,root,allowed,edits,[issue])
            files=apply_edits(root,allowed,edits)
            root.git('add', '--', *files)
            root.git('commit', '-m', 'Fix integration '+issue['id'], '--', *files)
            issue.update(files=files, summary=note, commit=root.git('rev-parse','HEAD'), status='retesting')
        except Exception as exc:
            issue.update(status='manual', summary=str(exc)[:800])
        issue['attempts'].append(dict(baseline=report['commit_sha'],commit=issue.get('commit'),summary=issue.get('summary')))
        self.emit(rid, 'qa.rework', issue)
        return dict(qa=qa, status='running' if issue['status']=='retesting' else 'awaiting_approval')

    def reopen_review(self, rid, commit):
        with self.guard:
            lock = self.locks.setdefault(rid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('当前工作区正在执行')
        try:
            state = self.read(rid)
            if state.get('status') != 'complete' or (state.get('report') or {}).get('commit_sha') != commit:
                raise ValueError('只有当前待返工的集成产物可以重新打开')
            self.graph.update_state(self.config(rid), dict(status='awaiting_approval', report={}), as_node='integration')
            self.emit(rid, 'review.reopened', dict(commit_sha=commit))
        finally:
            lock.release()

    def hitl(self, rid, task_id, file_path='', edited_code=None, comment='', line_number=1, recheck=False, checkpoint=None):
        with self.guard:
            lock = self.locks.setdefault(rid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('运行中不能修改文件，请等待门禁暂停')
        try:
            state = self.read(rid)
            if state['options'].get('recovery') and checkpoint:
                if any(x['kind']=='takeover' and x['revision']==checkpoint and x['task']==task_id for x in state['recovery_log']):
                    raise ValueError('该操作已提交，请刷新')
            if checkpoint and checkpoint!=state.get('checkpoint_id'):
                raise ValueError('检查点已变化，请刷新')
            if state.get('status') not in ('awaiting_approval', 'paused'):
                raise ValueError('只有等待人工处理或已暂停的执行才能修改')
            lane = next((w for w in state['plan']['workstreams'] if task_id in w['task_ids']), None)
            if not lane or state['lanes'].get(lane['id'], {}).get('sandbox', {}).get('isolation') == 'base':
                raise ValueError('任务不存在或属于冻结基座')
            if state.get('status') == 'paused' and (
                    not state['options'].get('recovery') or edited_code is None
                    or state['lanes'].get(lane['id'], {}).get('status') != 'merged'):
                raise ValueError('主动暂停仅允许接管已合并的受控泳道源码')
            if state['lanes'].get(lane['id'], {}).get('status') == 'merged':
                # Integration failure may require a post-merge correction. Bring the
                # target branch up to the current integration baseline before editing.
                lane_sandbox = self.workspace(rid).worktree(lane['id'])
                lane_sandbox.git('merge', '--no-edit', 'main')
            cfg = self.config(rid, lane['id'])
            worker = self.worker.get_state(cfg).values
            if state['options'].get('recovery'):
                if not worker or state['lanes'].get(lane['id'],{}).get('status') not in ('awaiting_approval','merged'):
                    raise ValueError('请选择可接管的任务')
                if edited_code is not None and file_path in worker['lane']['gate_tests']:
                    raise ValueError('冻结测试需要先变更契约')
            if edited_code is not None:
                sandbox = self.workspace(rid).worktree(lane['id'])
                sandbox.write_files([dict(path=file_path, content=edited_code)], worker['lane']['allowed_files'])
            constraint = dict(task_id=task_id, file_path=file_path, line_number=line_number, comment=comment)
            comments = worker.get('constraints', []) + ([constraint] if comment else [])
            # Keep the parent interrupt checkpoint intact; update only this worker.
            # The merge node incorporates persisted human constraints after resume.
            self.worker.update_state(cfg, dict(constraints=comments, feedback=reflect(worker.get('test_summary', {}), comments, project_policy=state['options'].get('project_policy')), retry_count=0,
                                               error='', status='awaiting_approval'), as_node='generator_node' if edited_code is not None or recheck else 'reflection_node')
            with self.db() as db:
                row = db.execute('SELECT lane_id FROM execution_hitl_pending WHERE run_id=?', (rid,)).fetchone()
                ids = _pending_lanes(row[0]) if row else []
                if lane['id'] not in ids:
                    ids.append(lane['id'])
                db.execute('INSERT OR REPLACE INTO execution_hitl_pending VALUES (?,?)', (rid, json.dumps(ids)))
            if state['options'].get('recovery'):
                recovery.record(self,rid,lane['id'],'takeover',state['checkpoint_id'],dict(
                    task=task_id,file=file_path,edited=edited_code is not None,comment=comment[:600],recheck=recheck))
            return dict(status='ready_to_resume', workstream_id=lane['id'])
        finally:
            lock.release()

    def compact_checkpoints(self, rid=None, keep_latest=10, vacuum=False):
        """Retain recent checkpoints per thread while pruning historical intermediate state blobs."""
        keep = max(1, int(keep_latest))
        prefix = f'execution:{safe_name(rid)}' if rid else 'execution:'
        deleted_ckpts = 0
        deleted_writes = 0
        with self.connection:
            threads = [
                r[0] for r in self.connection.execute(
                    'SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE ?',
                    (prefix + '%',),
                ).fetchall()
            ]
            for tid in threads:
                ids = [
                    r[0] for r in self.connection.execute(
                        'SELECT checkpoint_id FROM checkpoints WHERE thread_id=? ORDER BY checkpoint_id DESC',
                        (tid,),
                    ).fetchall()
                ]
                stale = ids[keep:]
                if not stale:
                    continue
                placeholders = ','.join('?' for _ in stale)
                cur_w = self.connection.execute(
                    f'DELETE FROM writes WHERE thread_id=? AND checkpoint_id IN ({placeholders})',
                    (tid, *stale),
                )
                cur_c = self.connection.execute(
                    f'DELETE FROM checkpoints WHERE thread_id=? AND checkpoint_id IN ({placeholders})',
                    (tid, *stale),
                )
                deleted_writes += max(0, cur_w.rowcount)
                deleted_ckpts += max(0, cur_c.rowcount)
        if vacuum:
            self.connection.execute('VACUUM')
        return {'threads_scanned': len(threads), 'deleted_checkpoints': deleted_ckpts, 'deleted_writes': deleted_writes}

    def close(self):
        self.connection.close()


def _pending_lanes(value):
    # Earlier checkpoints stored only one unencoded workstream id.
    return json.loads(value) if value.startswith('[') else [value]


def _affected_checks(plan, deps, changed):
    targets = {t['id'] for t in plan['tasks'] if t.get('target_files')}
    checks = {w['id'] for w in plan['workstreams'] if not targets.intersection(w['task_ids'])}
    affected = set(changed)
    while added := {k for k in deps.keys() - affected if deps[k] & affected}:
        affected.update(added)
    return (affected - changed) & checks
