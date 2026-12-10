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
from .codegen.context_retriever import retrieve
from .codegen.reflector import reflect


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


class State(TypedDict, total=False):
    run_id: str
    design: dict
    plan: dict
    options: dict
    blackboard: dict
    lanes: Annotated[dict, merge_results]
    status: str
    report: dict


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
            db.execute('CREATE TABLE IF NOT EXISTS execution_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, type TEXT, body TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_hitl_pending(run_id TEXT PRIMARY KEY, lane_id TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_pause(run_id TEXT PRIMARY KEY, requested INTEGER, note TEXT)')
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

    def workspace(self, rid):
        return Sandbox(self.directory.parent / 'workspaces' / safe_name(rid))

    def config(self, rid, lane=None):
        return dict(configurable=dict(thread_id=f'execution:{safe_name(rid)}' + (f':{safe_name(lane)}' if lane else '')), recursion_limit=500, max_concurrency=4)

    def read(self, rid):
        snap = self.graph.get_state(self.config(rid))
        values = copy.deepcopy(snap.values)
        if values:
            with self.db() as db:
                records = [json.loads(row[0]).get('usage') for row in db.execute("SELECT body FROM execution_events WHERE run_id=? AND type='model.usage'", (rid,))]
            reported = [u for u in records if isinstance(u,dict) and isinstance(u.get('total_tokens'),int)]
            values['model_usage'] = dict(calls=len(records), reported_calls=len(reported), unknown_calls=len(records)-len(reported),
                                         reported_total_tokens=sum(u['total_tokens'] for u in reported),
                                         total_tokens=sum(u['total_tokens'] for u in reported) if len(records)==len(reported) and records else None)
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
        for task in tasks:
            for path in task.get('target_files', []) + task.get('test_files', []):
                if path not in layout:
                    raise ValueError(f'未规划文件：{path}')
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
                        lane_id = pending[0]
                        lane = copy.deepcopy(snap.values['lanes'][lane_id])
                        lane['status'] = 'awaiting_approval'
                        updates['lanes'] = {lane_id: lane}
                    data = Command(resume=True, update=updates)
                elif snap.next:
                    data = None
                else:
                    return self.read(rid)
            else:
                self.validate(design, plan)
                opts = dict(options or {})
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

    def _graph(self):
        graph = StateGraph(State)
        graph.add_node('contract', self._contract)
        graph.add_node('dispatch', self._dispatch)
        graph.add_node('module_sandbox_worker', self._lane)
        graph.add_node('merge', self._merge)
        graph.add_node('human', lambda s: (interrupt(dict(reason='门禁失败或合并冲突，请编辑或提交批注', lanes=s['lanes'])), dict(status='running'))[1])
        graph.add_node('integration', self._integrate)
        graph.add_edge(START, 'contract')
        graph.add_edge('contract', 'dispatch')
        graph.add_conditional_edges('dispatch', self._route)
        graph.add_edge('module_sandbox_worker', 'merge')
        graph.add_conditional_edges('merge', lambda s: 'human' if s['status'] == 'awaiting_approval' else 'dispatch')
        graph.add_edge('human', 'dispatch')
        graph.add_conditional_edges('integration', lambda s: END if s['status']=='complete' else 'human')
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
        root.initialize()
        marker = root.root / '.git' / 'execution-base.json'
        digest = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()
        if marker.exists():
            meta = json.loads(marker.read_text())
            if meta['design_digest'] != digest:
                raise ValueError('基座与蓝图版本不一致')
            commit = meta['base_commit']
        else:
            allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
            if allowed:
                result = contract_synthesizer.synthesize(design, self.provider,
                            lambda usage:self.emit(rid,'model.usage',dict(node='BP-CONTRACT',usage=usage)))
                root.write_files(result['files'], allowed)
            if design.get('target_stack', {}).get('backend') == 'android-native':
                root.gradle_wrapper(allowed)
            commit = root.commit('Create declared application contracts and scaffold')
            marker.write_text(json.dumps(dict(design_digest=digest, base_commit=commit)))
        lanes = {}
        windows = design['target_stack'].get('backend') == 'windows-desktop'
        roles = {item['path']: item['role'] for item in design['repo_layout']}
        by_id = {task['id']: task for task in s['plan']['tasks']}
        for workstream in s['plan']['workstreams']:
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
                tasks.append(dict(id=task_id, title=task.get('title', task_id), role=task.get('role', 'backend'),
                                  primitive='contract', status='done', files_diff=diffs,
                                  diff=(diffs[0] if diffs else {}), test_summary={},
                                  retry=dict(count=0, max=0), hitl_status='pending'))
            lanes[workstream['id']] = dict(id=workstream['id'], title=workstream.get('title', workstream['id']),
                                           layer=0, status='merged', tasks=tasks,
                                           sandbox=dict(isolation='base', merge_status='merged'))
        board = dict(workspace_root=str(root.root), base_commit=commit, contracts=design['api_contracts'],
                     api_routes_registered=[], worktrees={},
                     active_constraints=[], test_metrics={})
        self.emit(rid, 'node.status', dict(node='BP-CONTRACT', status='done', commit_sha=commit))
        return dict(blackboard=board, lanes=lanes)

    def _ready(self, s):
        deps = self.validate(s['design'], s['plan'])
        merged = {key for key, val in s.get('lanes', {}).items() if val.get('status') == 'merged'}
        return [w for w in s['plan']['workstreams'] if w['id'] not in merged and deps[w['id']] <= merged]

    def _route(self, s):
        ready = self._ready(s)
        if not ready:
            return 'integration'
        return [Send('module_sandbox_worker', dict(run_id=s['run_id'], design=s['design'], plan=s['plan'],
                     options=s['options'], lane=w, constraints=s['blackboard']['active_constraints'])) for w in ready]

    def _lane(self, s):
        lane = s['lane']
        root = self.workspace(s['run_id'])
        # Main graph fanout writes distinct worktrees; Git serializes ref updates itself.
        sandbox = root.worktree(lane['id'])
        tasks = [t for t in s['plan']['tasks'] if t['id'] in lane['task_ids']]
        # Borrow verifier-owned module tests; no undeclared path is invented.
        ids = set(lane['task_ids'])
        tests = set(p for t in tasks for p in t.get('test_files', []))
        if s['design']['target_stack'].get('backend') != 'windows-desktop' and not uses_maven(s['design']):
            for t in s['plan']['tasks']:
                deps = {d['task_id'] for d in t.get('depends_on', [])}
                if t.get('kind') == 'verification' and deps and deps <= ids:
                    tests.update(t.get('test_files', []))
        allowed = sorted(set(p for t in tasks for p in t.get('target_files', []) + t.get('test_files', [])) | tests)
        worker_input = dict(run_id=s['run_id'], lane=dict(lane, tasks=tasks, allowed_files=allowed, gate_tests=sorted(tests)),
                            design=s['design'], options=s['options'], constraints=s['constraints'], retry_count=0,
                            max_retries=s['options']['max_retries'], status='running')
        cfg = self.config(s['run_id'], lane['id'])
        previous = self.worker.get_state(cfg)
        if previous.next:
            worker_input = None
        elif previous.values:
            if previous.values.get('status') == 'passed':
                result = previous.values
                return dict(lanes={lane['id']: self._lane_result(result, sandbox)})
            # HITL has updated state; a fresh bounded attempt retains its feedback.
            worker_input.update(feedback=previous.values.get('feedback', {}), constraints=previous.values.get('constraints', s['constraints']))
        result = self.worker.invoke(worker_input, cfg)
        return dict(lanes={lane['id']: self._lane_result(result, sandbox)})

    def _lane_result(self, result, sandbox):
        lane = result['lane']
        test = result.get('test_summary', {})
        logs = [dict(level=level, text=test[key]) for key,level in (('stdout','info'),('stderr','error')) if test.get(key)]
        tasks = [dict(id=t['id'], title=t.get('title', t['id']), role=t.get('role','developer'), primitive='verifier' if t.get('kind') in ('verification','integration') else 'generator',
                 status='done' if result['status']=='passed' else result['status'], files_diff=result.get('files_diff', []),
                 diff=(result.get('files_diff') or [{}])[0], test_summary=result.get('test_summary', {}),
                 retry=dict(count=result.get('retry_count', 0), max=result['max_retries']),
                 context=result.get('context', {}), context_files=[f['path'] for f in result.get('context',{}).get('context_files',[])],
                 token_usage=(result.get('model_usage') or {}).get('prompt_tokens'),
                 token_usage_kind='provider_reported' if (result.get('model_usage') or {}).get('prompt_tokens') is not None else 'unavailable',
                 token_estimate=result.get('context',{}).get('token_estimate'), model_usage=result.get('model_usage'),
                 prompt_messages=result.get('prompt_preview', []), prompt_preview='\n\n'.join(m['role']+':\n'+m['content'] for m in result.get('prompt_preview', [])),
                 logs=logs,
                 hitl_status='awaiting_approval' if result['status'] != 'passed' else 'pending') for t in lane['tasks']]
        return dict(id=lane['id'], title=lane.get('title', lane['id']), layer=lane.get('layer'), status=result['status'], tasks=tasks,
                    sandbox=dict(worktree=str(sandbox.root), branch=f"feat/{lane['id']}", isolation='git-worktree', merge_status=result['status']))

    def _worker_graph(self):
        graph = StateGraph(WorkerState)
        graph.add_node('context_node', self._context)
        graph.add_node('generator_node', self._generate)
        graph.add_node('gate_node', self._gate)
        graph.add_node('reflection_node', self._reflect)
        graph.add_edge(START, 'context_node')
        graph.add_edge('context_node', 'generator_node')
        graph.add_edge('generator_node', 'gate_node')
        graph.add_conditional_edges('gate_node', lambda s: END if s['status'] == 'passed' or s['retry_count'] >= s['max_retries'] else 'reflection_node')
        graph.add_edge('reflection_node', 'context_node')
        return graph.compile(checkpointer=self.checkpointer)

    def _context(self, s):
        sandbox = self.workspace(s['run_id']).worktree(s['lane']['id'])
        layout = [f['path'] for f in s['design']['repo_layout']]
        patterns = s['options'].get('scope_paths') or layout
        if isinstance(patterns,str):
            patterns = [p.strip() for p in patterns.split(',') if p.strip()]
        scope = s['lane']['allowed_files'] + [f['path'] for f in s['design']['repo_layout'] if f['role'] in ('contract','scaffold')]
        scope += [name for name in layout if any(fnmatch.fnmatchcase(name,p) for p in patterns)]
        context = retrieve(sandbox.root, scope, s['options'].get('token_budget', 4000))
        context['directory_tree'] = [name for name in layout if resolve_file(sandbox.root,name).exists()]
        return dict(context=context)

    def _generate(self, s):
        rid, lane = s['run_id'], s['lane']
        # 自愈阶段冻结已规划的门禁测试：只让模型改实现，避免通过削弱断言“通过”。
        # 用“从允许集合中移除”而不是“写完后比对内容”，否则模型重新输出测试就会永久卡住。
        sandbox = self.workspace(rid).worktree(lane['id'])
        frozen = {path for path in lane['gate_tests']
                  if s.get('feedback') and resolve_file(sandbox.root, path).is_file()}
        allowed = [path for path in lane['allowed_files'] if path not in frozen]
        if not allowed and (s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design'])):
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
            result = module_coder.generate(conversation, self.provider, record_usage)
            if s['design']['target_stack'].get('backend') == 'windows-desktop':
                # Documentation outside the assigned scope cannot be written.
                result['files'] = [item for item in result['files'] if item['path'] in allowed]
            actual = {f['path'] for f in result['files']}
            if actual != set(allowed):
                raise ValueError(f'生成文件清单不匹配。缺少：{sorted(set(allowed) - actual)}；额外：{sorted(actual - set(allowed))}')
            sandbox.write_files(result['files'], allowed)
            return dict(error='', prompt_preview=conversation, model_usage=usage)
        except Exception as exc:
            return dict(error=str(exc), prompt_preview=conversation, model_usage=usage)

    def _gate(self, s):
        rid, lane = s['run_id'], s['lane']
        sandbox = self.workspace(rid).worktree(lane['id'])
        callback = lambda kind, data: self.emit(rid, kind, dict(data, workstream_id=lane['id']))
        file_gate = s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design'])
        if s.get('error'):
            result = dict(exit_code=-1, passed=0, failed=0, coverage=None, stdout='', stderr=s['error'])
        elif file_gate:
            missing = [path for path in lane['allowed_files'] if not resolve_file(sandbox.root, path).is_file()]
            result = dict(exit_code=1 if missing else 0, passed=0, failed=len(missing), coverage=None,
                          verification='file_scope', checked_files=lane['allowed_files'],
                          stdout='泳道文件范围检查。应用构建与冒烟测试在集成阶段执行。',
                          stderr='缺少泳道文件：' + '、'.join(missing) if missing else '')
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
        status = 'passed' if passed else 'awaiting_approval'
        if passed:
            sandbox.commit('Verified workstream ' + lane['id'])
        self.emit(rid, 'diff.updated', dict(workstream_id=lane['id'], files_diff=diff))
        self.emit(rid, 'node.status', dict(node='gate_node', workstream_id=lane['id'], status=status, test_summary=result))
        return dict(test_summary=result, files_diff=diff, status=status)

    def _reflect(self, s):
        count = s['retry_count'] + 1
        feedback = reflect(s['test_summary'], s['constraints'])
        self.emit(s['run_id'], 'retry.triggered', dict(workstream_id=s['lane']['id'], retry_count=count))
        return dict(retry_count=count, feedback=feedback)

    def _merge(self, s):
        root = self.workspace(s['run_id'])
        lanes = copy.deepcopy(s['lanes'])
        deps = self.validate(s['design'], s['plan'])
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
                merged_keys.add(key)
        failed = any(v['status'] not in ('passed', 'merged') for v in lanes.values())
        board['worktrees'] = {key: v.get('sandbox') for key,v in lanes.items()}
        board['test_metrics'] = {key: (v.get('tasks') or [{}])[0].get('test_summary') for key,v in lanes.items()}
        for key in lanes:
            worker = self.worker.get_state(self.config(s['run_id'], key)).values
            for item in worker.get('constraints', []):
                if item not in board['active_constraints']:
                    board['active_constraints'].append(item)
        if failed:
            self.emit(s['run_id'], 'hitl.paused', dict(reason='门禁或合并未通过'))
        return dict(lanes=lanes, blackboard=board, status='awaiting_approval' if failed else 'running')

    def _integrate(self, s):
        root = self.workspace(s['run_id'])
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
        report = dict(passed=passed, test_summary=result, smoke_scenarios=smoke,
                      base_commit=s['blackboard']['base_commit'], commit_sha=root.git('rev-parse', 'HEAD'),
                      diff=root.git('diff', s['blackboard']['base_commit'], 'HEAD', '--'), files_diff=root.diff(s['blackboard']['base_commit']))
        if exe:
            report['exe'] = exe
        if apk:
            report['apk'] = apk
        self.emit(s['run_id'], 'integration.done', dict(passed=passed, commit_sha=report['commit_sha']))
        board = copy.deepcopy(s['blackboard'])
        board['api_routes_registered'] = smoke[0].get('registered_routes', []) if smoke else []
        return dict(report=report, blackboard=board, status='complete' if passed else 'failed')

    def hitl(self, rid, task_id, file_path='', edited_code=None, comment='', line_number=1):
        with self.guard:
            lock = self.locks.setdefault(rid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('运行中不能修改文件，请等待门禁暂停')
        try:
            state = self.read(rid)
            if state.get('status') != 'awaiting_approval':
                raise ValueError('只有等待人工处理的执行才能修改')
            lane = next((w for w in state['plan']['workstreams'] if task_id in w['task_ids']), None)
            if not lane or state['lanes'].get(lane['id'], {}).get('sandbox', {}).get('isolation') == 'base':
                raise ValueError('任务不存在或属于冻结基座')
            if state['lanes'].get(lane['id'], {}).get('status') == 'merged':
                # Integration failure may require a post-merge correction. Bring the
                # target branch up to the current integration baseline before editing.
                lane_sandbox = self.workspace(rid).worktree(lane['id'])
                lane_sandbox.git('merge', '--no-edit', 'main')
            cfg = self.config(rid, lane['id'])
            worker = self.worker.get_state(cfg).values
            if edited_code is not None:
                sandbox = self.workspace(rid).worktree(lane['id'])
                sandbox.write_files([dict(path=file_path, content=edited_code)], worker['lane']['allowed_files'])
            constraint = dict(task_id=task_id, file_path=file_path, line_number=line_number, comment=comment)
            comments = worker.get('constraints', []) + ([constraint] if comment else [])
            # Keep the parent interrupt checkpoint intact; update only this worker.
            # The merge node incorporates persisted human constraints after resume.
            self.worker.update_state(cfg, dict(constraints=comments, feedback=reflect(worker.get('test_summary', {}), comments), retry_count=0,
                                               error='', status='awaiting_approval'), as_node='generator_node' if edited_code is not None else 'reflection_node')
            with self.db() as db:
                db.execute('INSERT OR REPLACE INTO execution_hitl_pending VALUES (?,?)', (rid, lane['id']))
            return dict(status='ready_to_resume', workstream_id=lane['id'])
        finally:
            lock.release()

    def close(self):
        self.connection.close()
