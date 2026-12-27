"""Persistent real execution graph, separate from the legacy visual planning projection."""
from __future__ import annotations
import copy
import hashlib
import fnmatch
import json
from pathlib import Path
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Annotated
from typing_extensions import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, interrupt, Command

from .sandbox import Sandbox, safe_name, resolve_file, is_workspace_dirty
from .sandbox import uses_maven, verification_command
from .codegen import contract_synthesizer, module_coder
from .codegen.context_retriever import retrieve, retrieve_scoped_signatures
from .codegen.reflector import reflect
from .codegen.policy import (
    check_files_against_policy,
    check_test_matrix_coverage,
    compact_policy_for_prompt,
    render_project_dev_spec_markdown,
)
from .agent_routes import run_route
from . import provenance, execution_limits, collaboration, long_runs, supervisor, diagnostics, integration_repair
from .flow import execute_check, reconcile, lane_ledger, execution_trace
from . import execution_progress, incident
from . import rolling, qa_checks, recovery, acceptance as gates
from .iterations import patch_sources, writable


def _smoke_plan(state):
    from .qa_harness import supplement
    return supplement(state["design"]["smoke_scenarios"], state["options"].get("smoke_inputs", {}))


def _gate_tests_cover_targets(root, gate_tests, coverage_files, design):
    """Return False only when other planned tests exist and gate_tests import none of coverage_files."""
    import re
    if not coverage_files or not gate_tests:
        return True
    all_tests = [
        item["path"]
        for item in (design.get("repo_layout") or [])
        if item.get("role") == "test" and item.get("path", "").endswith(".py")
        and not item["path"].endswith("conftest.py")
    ]
    if not set(all_tests) - set(gate_tests):
        return True
    packages = set()
    stems = set()
    for rel in coverage_files:
        parts = rel.replace("\\", "/").split("/")
        if len(parts) > 1 and parts[0]:
            packages.add(parts[0])
        stem = Path(rel).stem
        if stem and stem != "__init__":
            stems.add(stem)
    combined = []
    for rel in gate_tests:
        try:
            fp = resolve_file(root, rel)
            if fp.is_file():
                combined.append(fp.read_text(encoding="utf-8", errors="replace"))
        except (ValueError, OSError):
            continue
    text = "\n".join(combined)
    if not text.strip():
        return True
    if "TestClient" in text:
        return True
    for pkg in packages:
        if re.search(rf"\b(?:from|import)\s+{re.escape(pkg)}\b", text):
            return True
    for stem in stems:
        if re.search(rf"\b(?:from|import)\s+(?:[\w.]+\.)?{re.escape(stem)}\b", text):
            return True
    return False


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


def _dag_reaches(deps, start, target):
    seen, stack = set(), [start]
    while stack:
        cur = stack.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(deps.get(cur) or ())
    return False


def validate_dynamic_deps(deps, add_edges):
    """Validate and apply extra dependency edges (consumer -> provider) without introducing cycles."""
    merged = {k: set(v) for k, v in deps.items()}
    applied = []
    for pair in add_edges or ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f'非法依赖边：{pair!r}')
        consumer, provider = str(pair[0]), str(pair[1])
        if consumer not in merged or provider not in merged:
            raise ValueError(f'未知泳道依赖边：{consumer} -> {provider}')
        if consumer == provider:
            raise ValueError(f'禁止泳道自依赖：{consumer}')
        if provider in merged[consumer]:
            continue
        if _dag_reaches(merged, provider, consumer):
            raise ValueError(f'添加依赖会形成循环依赖：{consumer} -> {provider}')
        merged[consumer].add(provider)
        applied.append([consumer, provider])
    return merged, applied


def _has_downstream_verification(plan, lane_id):
    """Return True when downstream verification or integration still guards final acceptance."""
    workstreams = plan.get('workstreams') or []
    tasks = plan.get('tasks') or []
    by_id = {t['id']: t for t in tasks}
    for ws in workstreams:
        if ws['id'] == lane_id:
            continue
        ws_tasks = [by_id[tid] for tid in ws.get('task_ids', []) if tid in by_id]
        if any(t.get('kind') in ('verification', 'integration') or t.get('test_files') for t in ws_tasks):
            return True
    # Integration node always executes the full verification suite after all lanes merge.
    return bool(workstreams)


_WINDOW_BUILTINS = {
    'innerWidth', 'innerHeight', 'outerWidth', 'outerHeight', 'devicePixelRatio',
    'location', 'document', 'history', 'navigator', 'console', 'localStorage',
    'sessionStorage', 'fetch', 'setTimeout', 'clearTimeout', 'setInterval',
    'clearInterval', 'requestAnimationFrame', 'cancelAnimationFrame',
    'addEventListener', 'removeEventListener', 'dispatchEvent', 'getComputedStyle',
    'matchMedia', 'Event', 'CustomEvent', 'MouseEvent', 'PointerEvent', 'URL', 'Blob',
}


def _extract_readonly_ui_contract(root, baseline_files):
    """Extract read-only DOM selectors, roles, labels, texts and window globals from frozen QA tests."""
    import re
    if not baseline_files:
        return {}
    roles, labels, texts, selectors, globals_, assets = [], [], [], [], [], []
    for rel in sorted(baseline_files):
        if not rel.startswith('tests/') or not rel.endswith('.py'):
            continue
        try:
            fp = resolve_file(root, rel)
            if not fp.is_file():
                continue
            code = fp.read_text(encoding='utf8', errors='replace')
        except (ValueError, OSError):
            continue
        for role, name in re.findall(r"""get_by_role\(\s*['"]([^'"]+)['"]\s*,\s*name\s*=\s*['"]([^'"]+)['"]""", code):
            item = f'{role}:{name}'
            if item not in roles:
                roles.append(item)
        for lbl in re.findall(r"""get_by_label\(\s*['"]([^'"]+)['"]""", code):
            if lbl not in labels:
                labels.append(lbl)
        for txt in re.findall(r"""get_by_text\(\s*['"]([^'"]{1,60})['"]""", code):
            if txt not in texts:
                texts.append(txt)
        for sel in re.findall(r"""(?:locator|querySelector|querySelectorAll)\(\s*['"]([^'"]{1,80})['"]""", code):
            if sel not in selectors:
                selectors.append(sel)
        for gname in re.findall(r"""\bwindow\.([A-Za-z_][A-Za-z0-9_]*)\b""", code):
            if gname not in _WINDOW_BUILTINS and gname not in globals_:
                globals_.append(gname)
        for asset in re.findall(r"""['"](/static/[A-Za-z0-9_./-]+)['"]""", code):
            if asset not in assets:
                assets.append(asset)
    contract = {}
    if roles:
        contract['roles'] = roles[:25]
    if labels:
        contract['labels'] = labels[:25]
    if texts:
        contract['texts'] = texts[:25]
    if selectors:
        contract['selectors'] = selectors[:25]
    if globals_:
        contract['window_globals'] = globals_[:15]
    if assets:
        contract['static_assets'] = assets[:20]
    if not contract:
        return {}
    contract['note'] = (
        '以下为只读冻结浏览器测试期望的 UI 交互契约（按钮/角色名称、表单标签、选择器、window 全局对象与状态文案）。'
        '前端实现须严格对齐这些公开交互契约，严禁修改冻结测试文件。'
    )
    return contract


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


_PATCH_ERROR_PATTERNS = (
    '未得到可执行的局部修改',
    '修改数量超限',
    '生成文件清单不匹配',
    '未按当前 L2 任务生成文件',
    '补丁原文必须逐字唯一匹配',
    'Verifier repair failed',
    '工作区已变化，拒绝覆盖已保存草稿',
)


def _extract_failure_signals(summary):
    import re
    if not isinstance(summary, dict):
        return [], []
    combined = f"{summary.get('stdout') or ''}\n{summary.get('stderr') or ''}"
    failed_cases = []
    for line in combined.splitlines():
        s = line.strip()
        if s.startswith(('FAILED ', 'ERROR ')) and s not in failed_cases:
            failed_cases.append(s[:300])
            if len(failed_cases) >= 20:
                break
    missing_modules = []
    for m in re.finditer(r"No module named ['\"]([\w.]+)['\"]", combined):
        mod = m.group(1)
        if mod not in missing_modules:
            missing_modules.append(mod)
    return failed_cases, missing_modules


def _is_patch_or_wrapper_error(summary, error_text=''):
    if not isinstance(summary, dict):
        return False
    text = f"{error_text or ''}\n{summary.get('stderr') or ''}"
    if any(pat in text for pat in _PATCH_ERROR_PATTERNS):
        return True
    if (summary.get('exit_code') == -1 and not (summary.get('stdout') or '').strip()
            and not summary.get('failed') and summary.get('coverage') is None
            and not summary.get('policy_violations') and not summary.get('missing_lines')
            and not summary.get('timed_out')):
        return True
    return False


def _is_real_failure_summary(summary):
    if not isinstance(summary, dict):
        return False
    if summary.get('exit_code') == 0 and not summary.get('failed') and not summary.get('policy_violations'):
        return False
    if _is_patch_or_wrapper_error(summary):
        return False
    if (summary.get('failed') or summary.get('policy_violations') or summary.get('missing_lines')
            or summary.get('coverage') is not None or summary.get('timed_out')
            or (summary.get('stdout') or '').strip()):
        return True
    stderr = (summary.get('stderr') or '').strip()
    if not stderr:
        return False
    real_markers = (
        'Traceback', 'Error:', 'Exception:', 'FAILED ', 'ERROR ',
        'SyntaxError', 'ImportError', 'ModuleNotFoundError', 'AssertionError',
        'IndentationError', 'AttributeError', 'TypeError', 'NameError', 'ValueError',
        '缺少泳道文件', '覆盖率', '测试未全部通过', '缺少原失败用例的复验结果',
    )
    return summary.get('exit_code') not in (0, -1, None) or any(m in stderr for m in real_markers)


def _compact_failure_snapshot(summary, *, attempt=0):
    if not isinstance(summary, dict):
        return {}
    stdout = str(summary.get('stdout') or '')
    if len(stdout) > 6000:
        stdout = stdout[:4000] + '\n...[truncated]...\n' + stdout[-2000:]
    stderr = str(summary.get('stderr') or '')
    if len(stderr) > 3500:
        stderr = stderr[-3500:]
    failed_cases, missing_modules = _extract_failure_signals(summary)
    snap = dict(
        exit_code=summary.get('exit_code'),
        passed=summary.get('passed', 0),
        failed=summary.get('failed', 0),
        skipped=summary.get('skipped', 0),
        coverage=summary.get('coverage'),
        missing_lines=dict(summary.get('missing_lines') or {}),
        stdout=stdout,
        stderr=stderr,
        failed_cases=failed_cases,
        missing_modules=missing_modules,
        timed_out=bool(summary.get('timed_out', False)),
        attempt=attempt,
    )
    if summary.get('policy_violations'):
        snap['policy_violations'] = list(summary['policy_violations'])[:12]
    if summary.get('category'):
        snap['category'] = summary['category']
    if summary.get('smoke_scenarios'):
        snap['smoke_scenarios'] = summary['smoke_scenarios']
    return snap


def _preserve_original_failure(result, prior_original, prior_last_real, prior_patch_errors, *, error_text='', attempt=0):
    """Preserve the real underlying test/gate failure so patcher/wrapper errors never blind SuperAgent."""
    orig = copy.deepcopy(prior_original) if isinstance(prior_original, dict) and prior_original else {}
    last_real = copy.deepcopy(prior_last_real) if isinstance(prior_last_real, dict) and prior_last_real else {}
    patch_errors = [str(e) for e in (prior_patch_errors or []) if e][-6:]
    updated = dict(result)
    if _is_real_failure_summary(updated):
        snap = _compact_failure_snapshot(updated, attempt=attempt)
        if not orig:
            orig = snap
        last_real = snap
        updated['original_failure'] = orig
        updated['last_real_failure'] = last_real
        if patch_errors:
            updated['patch_errors'] = patch_errors
        return updated, orig, last_real, patch_errors
    err = (error_text or updated.get('stderr') or '').strip()
    if err and _is_patch_or_wrapper_error(updated, err):
        if not patch_errors or patch_errors[-1] != err[:1000]:
            patch_errors = [*patch_errors, err[:1000]][-6:]
        updated['patch_error'] = err[:1000]
        updated['patch_errors'] = patch_errors
    if orig:
        updated['original_failure'] = orig
        if last_real:
            updated['last_real_failure'] = last_real
        if not updated.get('missing_lines') and orig.get('missing_lines'):
            updated['missing_lines'] = dict(orig['missing_lines'])
        if updated.get('coverage') is None and orig.get('coverage') is not None:
            updated['original_coverage'] = orig['coverage']
        if orig.get('failed_cases') and not updated.get('failed_cases'):
            updated['failed_cases'] = list(orig['failed_cases'])
        if orig.get('missing_modules') and not updated.get('missing_modules'):
            updated['missing_modules'] = list(orig['missing_modules'])
    return updated, orig, last_real, patch_errors


class State(TypedDict, total=False):
    inflight: list[str]
    supervisor_priority: dict | None
    supervisor_budget: dict
    regressions: list
    main_commit: str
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
    failure_signature: str
    retry_count: int
    max_retries: int
    test_summary: dict
    original_failure: dict
    last_real_failure: dict
    patch_errors: list
    files_diff: list
    status: str
    error: str
    gate_base: str
    worker_result: dict | None
    model_usage: dict | None


class ExecutionCore:
    @property
    def provider(self):
        return long_runs.active.get() or self._provider

    @provider.setter
    def provider(self, value):
        self._provider = value

    def __init__(self, directory, provider=None):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.provider = provider
        self.connection = sqlite3.connect(self.directory / 'langgraph_checkpoints.sqlite3', check_same_thread=False)
        self.checkpointer = SqliteSaver(self.connection)
        self.checkpointer.setup()
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS execution_outputs(run_id TEXT,key TEXT,output TEXT,PRIMARY KEY(run_id,key))')
            collaboration.install(db)
            recovery.install(db)
            execution_limits.install(db)
            supervisor.install(db)
            integration_repair.install(db)
            db.execute('CREATE TABLE IF NOT EXISTS execution_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, type TEXT, body TEXT, created_at TEXT DEFAULT "")')
            cols = {r[1] for r in db.execute('PRAGMA table_info(execution_events)').fetchall()}
            if 'created_at' not in cols:
                db.execute('ALTER TABLE execution_events ADD COLUMN created_at TEXT DEFAULT ""')
            db.execute('CREATE TABLE IF NOT EXISTS execution_hitl_pending(run_id TEXT PRIMARY KEY, lane_id TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_pause(run_id TEXT PRIMARY KEY, requested INTEGER, note TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS execution_roots(run_id TEXT PRIMARY KEY, parent TEXT NOT NULL)')
            execution_progress.install(db)
            incident.install(db)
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
        import sys
        from datetime import datetime, timezone
        if kind == 'model.usage' and isinstance(sys.exc_info()[1],long_runs.Exhausted):
            return
        stamp = datetime.now(timezone.utc).isoformat()
        with self.db() as db:
            db.execute('INSERT INTO execution_events(run_id,type,body,created_at) VALUES (?,?,?,?)', (rid, kind, json.dumps(value, ensure_ascii=False), stamp))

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
        from .chat_guard import for_run
        return Sandbox(self.directory_for(rid), guard=for_run(self, rid), audit=(self,rid,"main"))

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
                if values['options'].get('supervisor_mode') in ('shadow','bounded'):
                    values['supervision'] = supervisor.history(self,rid,values['options'])
                values['waiting'] = recovery.schedule(values,self._deps(values))[1]
                has_failed_report = bool(values.get('report') and not values['report'].get('passed'))
                values['recommended_notes'] = {
                    lid: recovery.recommend_notes(
                        lid,
                        ldata,
                        values.get('recovery_log') or [],
                        values.get('qa') or [],
                    )
                    for lid, ldata in (values.get('lanes') or {}).items()
                    if isinstance(ldata, dict) and (
                        ldata.get('status') == 'awaiting_approval'
                        or (has_failed_report and ldata.get('status') == 'merged'
                            and (ldata.get('sandbox') or {}).get('isolation') != 'base')
                    )
                }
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
            if last and last[0]=='budget.stop':
                values.update(status='paused', budget_stop=event)
            if pause and pause[0] and snap.interrupts:
                values['status']='paused'
            from .observability import build_observability
            with self.db() as db:
                obs_rows = db.execute('SELECT seq,type,body,created_at FROM execution_events WHERE run_id=? ORDER BY seq', (rid,)).fetchall()
            obs_events = [(n, k, json.loads(raw), ts or '') for n, k, raw, ts in obs_rows]
            with self.db() as db:
                counts = db.execute("SELECT kind,scope,used FROM execution_counts WHERE run=?", (rid,)).fetchall()
            values["execution_limits"] = dict(
                caps=next((d for _,k,d,_ in reversed(obs_events) if k=="limits.active"), {}),
                used=[dict(kind=k, scope=scope, count=n) for k,scope,n in counts],
                transport_retries=sum(k=="transport.retry" for _,k,_,_ in obs_events))
            slots = [d for _, k, d, _ in obs_events if k == "model.slot"]
            values["model_slots"] = dict(count=len(slots), peak=max((d["occupied"] for d in slots), default=0),
                capacity=values.get("options", {}).get("model_parallelism", 4),
                wait_ms=round(sum(d["wait_ms"] for d in slots), 2))
            values["draft_stats"] = {phase: sum(k == "draft." + phase for _, k, _, _ in obs_events)
                                     for phase in ("started", "reused", "discarded")}
            values["timing"] = rolling.summary(d for _, k, d, _ in obs_events if k == "execution.timing")
            reviews = [d for _,k,d,_ in obs_events if k=="review.metrics"]
            values["review_stats"] = {key: sum(row.get(key,0) for row in reviews)
                                      for key in ("total","hits","misses","wall_ms")}
            values['observability'] = build_observability(values, obs_events, values.get('recovery_log') or [])
        return values

    def history(self, rid):
        return [dict(checkpoint_id=s.config['configurable'].get('checkpoint_id'), status=s.values.get('status'), next=list(s.next))
                for s in self.graph.get_state_history(self.config(rid), limit=30)]

    def validate(self, design, plan):
        from .blueprint import compile_design
        engineering = compile_design(design, plan)
        if engineering["blockers"]:
            raise ValueError("；".join(engineering["blockers"]))
        plan = android_build_plan(design, plan)
        for key in ('target_stack', 'repo_layout', 'api_contracts', 'db_ddl', 'smoke_scenarios'):
            if engineering['schema_version'] == 2 and key not in ('repo_layout', 'target_stack'):
                continue
            if key == 'db_ddl' and design.get('target_stack', {}).get('backend') == 'python-cli':
                continue
            if not design.get(key):
                raise ValueError(f'detailed_design.{key} 缺失；请先由上游补齐工程蓝图')
        if uses_maven(design) and gates.standard(design).get('unverified'):
            raise ValueError('旧版 Maven 场景缺少 test_id，补齐映射后才能重新执行')
        layout = {f['path'] for f in design['repo_layout']}
        for name in layout:
            resolve_file(self.directory / 'path-validation', name)
        tasks = plan.get('tasks', [])
        ids = {t['id'] for t in tasks}
        assigned = set()
        for ws in plan.get('workstreams', []):
            safe_name(ws['id'])
            for tid in ws['task_ids']:
                if tid not in ids or tid in assigned:
                    raise ValueError('工作包任务须存在且恰好归组一次')
                assigned.add(tid)
        if assigned != ids or not tasks:
            raise ValueError('任务或工作包缺失')
        owners = {tid: w['id'] for w in plan['workstreams'] for tid in w['task_ids']}
        dependencies = {w['id']: set() for w in plan['workstreams']}
        producers = {}
        for t in tasks:
            for p in t.get('target_files', []):
                producers.setdefault(p, set()).add(t['id'])
            if t.get('kind') != 'verification':
                for p in t.get('test_files', []):
                    producers.setdefault(p, set()).add(t['id'])

        def _readonly_test_ref(task, p):
            return (
                task.get('kind') == 'verification'
                and p in task.get('test_files', [])
                and p not in task.get('target_files', [])
            )

        file_writers = {}
        for task in tasks:
            dep_ids = {d['task_id'] for d in task.get('depends_on', [])}
            for path in task.get('target_files', []) + task.get('test_files', []):
                if path not in layout:
                    raise ValueError(f'未规划文件：{path}')
                if _readonly_test_ref(task, path) and (producers.get(path, set()) & dep_ids):
                    continue
                file_writers.setdefault(path, []).append((owners[task['id']], task))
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
        ancestors = {}
        for key in dependencies:
            seen, stack = set(), list(dependencies[key])
            while stack:
                cur = stack.pop()
                if cur not in seen:
                    seen.add(cur)
                    stack.extend(dependencies[cur])
            ancestors[key] = seen
        for path, writers in file_writers.items():
            for i in range(len(writers)):
                ws_a, task_a = writers[i]
                for j in range(i + 1, len(writers)):
                    ws_b, task_b = writers[j]
                    if ws_a == ws_b:
                        continue
                    ordered_integration = (
                        (ws_a in ancestors[ws_b] and task_b.get('kind') == 'integration')
                        or (ws_b in ancestors[ws_a] and task_a.get('kind') == 'integration')
                    )
                    ordered_verification_ref = (
                        (ws_a in ancestors[ws_b] and _readonly_test_ref(task_b, path))
                        or (ws_b in ancestors[ws_a] and _readonly_test_ref(task_a, path))
                    )
                    if not (ordered_integration or ordered_verification_ref):
                        raise ValueError(f'工作包重复写文件：{path}')
        return dependencies

    def execute(self, rid, design=None, plan=None, options=None):
        store = getattr(self, 'chat_store', None)
        if store is not None:
            from . import chat_models
            with chat_models.scope(store, rid):
                return self._execute(rid, design, plan, options)
        return self._execute(rid, design, plan, options)

    def _execute(self, rid, design=None, plan=None, options=None):
        with incident.lease(self.directory, rid):
            return self._execute_locked(rid, design, plan, options)

    def _execute_locked(self, rid, design=None, plan=None, options=None):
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
                    _PLAN_META = ('revision', 'status')
                    same_plan = (
                        saved_plan == plan
                        or {k: v for k, v in saved_plan.items() if k not in _PLAN_META}
                           == {k: v for k, v in plan.items() if k not in _PLAN_META}
                    )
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
                        if (
                            (options or {}).get('plan_repaired')
                            and snap.values.get('design') == design
                            and not snap.values.get('blackboard')
                            and not snap.values.get('lanes')
                        ):
                            thread_id = self.config(rid)['configurable']['thread_id']
                            self.checkpointer.delete_thread(thread_id)
                            self.emit(rid, 'checkpoint.reset_for_repaired_plan', dict(thread_id=thread_id))
                            snap = self.graph.get_state(self.config(rid))
                        else:
                            raise ValueError('蓝图已变化，请创建新的运行，不能覆盖旧检查点')
            if snap.values:
                saved = snap.values
                frozen = saved['options']
                if frozen.get('milestones') or frozen.get('run_budget'):
                    if options and options.get('milestones') and options['milestones'] != frozen.get('stage_input'):
                        raise ValueError('里程碑已变化，请创建新版本')
                    incoming = dict(frozen, **{k:v for k,v in (options or {}).items() if v is not None})
                    if frozen.get('input_digest') and frozen['input_digest'] != long_runs.input_digest(
                            saved['design'],saved['plan'],incoming):
                        raise ValueError('执行输入摘要已变化，请创建新版本')
                    self.validate(saved['design'], saved['plan'])
                    if saved.get('blackboard'):
                        root = self.workspace(rid)
                        if root.git('status','--porcelain'):
                            raise ValueError('恢复前请检查未提交的工作区变更')
                        if saved.get('main_commit') and saved['main_commit'] != root.git('rev-parse','HEAD') and not integration_repair.resume(self,saved,root):
                            raise ValueError('恢复时主分支提交已变化')
                        errors = gates.inspect_files(root.root, saved['design'], frozen, final=False)
                        if errors:
                            raise ValueError('；'.join(errors))
                        for row in saved.get('regressions', []):
                            root.git('merge-base','--is-ancestor',row['commit_sha'],'HEAD')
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
                        if frozen.get('milestones'):
                            changed = set(updates['lanes'])
                            keep = []
                            for previous in saved.get('regressions',[]):
                                stage = frozen['milestones'][len(keep)]
                                if changed.intersection(stage['lanes']):
                                    break
                                keep.append(previous)
                            updates['regressions'] = keep
                        backend = state['design']['target_stack'].get('backend')
                        if (state['design'].get('engineering_v2') or (backend == 'fastapi' and 'qa_budget' in state['options'])
                                or (backend == 'windows-desktop' and state['options'].get('recovery'))):
                            deps = self._deps(state)
                            from . import arbitration
                            evidence = recovery.history(self,rid)
                            for key in _affected_checks(state['plan'], deps, set(updates['lanes'])):
                                if arbitration.pending(evidence, key) and key not in updates['lanes']:
                                    continue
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
                deps = self.validate(design, plan)
                opts = dict(options or {})
                for key, high in (("model_parallelism", 16), ("repair_parallelism", 4)):
                    if key in opts and (type(opts[key]) is not int or not 1 <= opts[key] <= high):
                        raise ValueError(f"{key} 必须在 1 到 {high} 之间")
                opts['supervisor_mode'] = supervisor.configured()
                integration_repair.configure(opts)
                gates.freeze(design, plan, opts)
                if opts.get('milestones'):
                    opts['stage_input'] = opts['milestones']
                    opts['milestones'] = long_runs.compile_stages(design, plan,
                        opts.get('flow',{}).get('deps',deps), opts['milestones'], opts['baseline']['required'])
                    opts['acceptance_digest'] = gates.fingerprint([opts['acceptance_digest'],opts['milestones']])
                if opts.get('milestones') or opts.get('run_budget'):
                    opts['input_digest'] = long_runs.input_digest(design,plan,opts)
                if opts.get("flow"):
                    opts["collaboration_enabled"]=True
                opts['max_retries'] = max(0, min(int(opts.get('max_retries', 2)), 5))
                opts['timeout'] = max(1, min(int(opts.get('timeout', 60)), 300))
                data = dict(run_id=rid, design=design, plan=plan, options=opts, lanes={}, status='running')
            window_caps = {**(snap.values.get('options',{}).get('run_budget') or {}),
                           **((options or {}).get('run_budget') or {})}
            window = long_runs.Window(window_caps, self.provider) if window_caps else None
            opts = snap.values.get("options", {}) if snap.values else data["options"]
            with self.db() as db:
                previous_caps = db.execute("""SELECT body FROM execution_events
                    WHERE run_id=? AND type='limits.active' ORDER BY seq DESC LIMIT 1""", (rid,)).fetchone()
            caps = ((options or {}).get("execution_limits")
                    or (json.loads(previous_caps[0]) if previous_caps else opts.get("execution_limits")))
            limits = execution_limits.Limits(self, rid, caps) if opts.get("recovery") or caps else None
            if limits:
                self.emit(rid, "limits.active", limits.caps)
            limit_token = execution_limits.active.set(limits)
            token = long_runs.active.set(window)
            try:
                try:
                    from . import model_slots
                    with model_slots.session(self, rid, opts), rolling.session():
                        outcome = self.graph.invoke(data, self.config(rid))
                finally:
                    long_runs.active.reset(token)
                    execution_limits.active.reset(limit_token)
                with self.db() as db:
                    db.execute('DELETE FROM execution_hitl_pending WHERE run_id=?', (rid,))
                final = outcome or {}
                status = 'awaiting_approval' if final.get('__interrupt__') else final.get('status','paused')
                self.emit(rid, 'execution.settled', dict(status=status))
            except long_runs.Exhausted as exc:
                snapshot = self.graph.get_state(self.config(rid)).values
                incident.route(self, dict(snapshot or {},run_id=rid), 'budget', budget=exc.args[0])
                self.emit(rid, 'budget.stop', exc.args[0])
            except Exception as exc:
                snapshot = self.graph.get_state(self.config(rid)).values
                incident.route(self,dict(snapshot or {},run_id=rid), 'runtime', str(exc))
                self.emit(rid, 'node.status', dict(status='failed', error=str(exc)))
                category, owner = recovery.classify(str(exc))
                self.emit(rid, 'diagnosis.runtime', dict(category=category, owner=owner,
                          error_type=type(exc).__name__, action='wait_provider' if category == 'quota' else 'human'))
                raise
            return self.read(rid)
        finally:
            lock.release()

    def _step(self, s, node, status, note='', lane=None):
        flow = s.get('options',{}).get('flow')
        if flow:
            self.emit(s['run_id'],'flow.step',dict(node=node,status=status,digest=flow['digest'],
                       lane=lane or s.get('lane',{}).get('id'),note=str(note)[:1600]))

    def _chat_checkpoint(self, rid, node, *, after=False):
        if not getattr(self, 'chat_store', None):
            return
        from .chat_models import _active
        if not _active.get():
            return
        with self.db() as db:
            row = db.execute("SELECT requested FROM execution_pause WHERE run_id=?", (rid,)).fetchone()
        if row and row[0] == 2:
            raise long_runs.Exhausted(dict(reason='force_stop', node=node))
        if not after and row and row[0] and node != 'dispatch':
            raise long_runs.Exhausted(dict(reason='pause_requested', node=node))

    def _tracked(self, node, fn):
        tracked = self._run_node(node, fn)

        def timed(s):
            dispatch = rolling.active.get()
            if not dispatch:
                return tracked(s)
            key = (s.get("lane") or {}).get("id")
            event = dict(node=node, lane=key)
            if node == "module_sandbox_worker":
                event["ready_wait_ms"] = dispatch.start(key)
            if node == "merge":
                event["merge_wait_ms"] = dispatch.merge_wait()
            start = time.perf_counter()
            try:
                return tracked(s)
            finally:
                event["duration_ms"] = round((time.perf_counter() - start) * 1000, 2)
                if node == "module_sandbox_worker":
                    dispatch.finish(key)
                self.emit(s["run_id"], "execution.timing", event)
        return timed

    def _run_node(self, node, fn):
        def run(s):
            if window := long_runs.active.get():
                window.reserve('repairs' if node in ('reflection_node','qa_rework','milestone_repair','integration_repair') else None)
            self._step(s,node,'running')
            try:
                self._chat_checkpoint(s['run_id'], node)
                try:
                    lane = s.get('lane') or {}
                    tasks = lane.get('task_ids') or []
                    with execution_limits.task_scope(tasks[0] if len(tasks)==1 else ''):
                        result = fn(s)
                finally:
                    self._chat_checkpoint(s['run_id'], node, after=True)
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
        graph.add_node('rolling', lambda s: rolling.active.get().tick(self, s))
        graph.add_edge('rolling', 'merge')
        graph.add_node('merge', self._tracked('merge', self._merge))
        graph.add_node('human', lambda s: (interrupt(dict(reason='门禁失败或合并冲突，请编辑或提交批注', lanes=_compact_interrupt_lanes(s.get('lanes')))), dict(status='running'))[1])
        graph.add_node('integration', self._tracked('integration', self._integrate))
        graph.add_node('integration_repair', self._tracked('integration_repair', lambda s: integration_repair.execute(self,s,'integration_repair')))
        graph.add_node('qa_rework', self._tracked('qa_rework', self._qa_rework))
        graph.add_node('regression',self._tracked('regression',self._regression))
        graph.add_node('milestone_repair',self._tracked('milestone_repair',lambda s:long_runs.repair(self,s)))
        graph.add_conditional_edges('milestone_repair', lambda s:'dispatch' if s['status']=='running' else 'human')
        graph.add_conditional_edges('regression',lambda s: 'dispatch' if s['status']=='running' else
                                    'milestone_repair' if long_runs.needs_patch(s) else 'human')
        def supervise(s):
            from . import autonomy
            rid = s['run_id']
            report = s.get('report') or {}
            # Defer joint planning until independent ready work has drained.
            if not report and autonomy.active(s):
                lanes = copy.deepcopy(s.get('lanes',{}))
                if any(v.get('status')=='awaiting_approval' for v in lanes.values()):
                    self.emit(rid,'supervision.started',dict(status='supervising'))
                    update = autonomy.repair(self,s,lanes)
                    if update and self._stage_ready(dict(s,lanes=lanes,**update)):
                        self.emit(rid,'supervision.repair',dict(status='repairing'))
                        return dict(update,lanes=lanes,status='running')
            decision = incident.route(self,s,'integration' if report else 'dispatch',
                                      str(report.get('error') or (report.get('test_summary') or {}).get('stderr','')))
            self.emit(rid,'hitl.paused',dict(reason=decision['reason'],action=decision['action']))
            return dict(status='awaiting_approval')

        graph.add_node('supervise', supervise)
        graph.add_conditional_edges('supervise',lambda s:'dispatch' if s['status']=='running' else 'human')
        def supervised(router):
            def classify_route(s):
                dest = router(s)
                return 'supervise' if dest == 'human' and s['options'].get('auto_supervise') else dest
            return classify_route

        graph.add_edge(START, 'contract')
        graph.add_edge('contract', 'dispatch')
        graph.add_conditional_edges('dispatch', supervised(self._route))
        graph.add_edge('module_sandbox_worker', 'merge')
        graph.add_conditional_edges('merge', supervised(self._after_merge))
        graph.add_edge('human', 'dispatch')
        graph.add_conditional_edges('integration', supervised(self._after_integration))
        graph.add_conditional_edges('integration_repair', supervised(lambda s: 'integration' if s['status']=='running' else 'human'))
        graph.add_conditional_edges('qa_rework', supervised(lambda s: 'integration' if s['status']=='running' else 'human'))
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
        from . import qa_harness
        if data := qa_harness.proposal(s):
            return dict(status="running", **qa_harness.verify_proposal(self, s, data))
        if name := qa_harness.requested(s):
            if any(v.get("status") == "pending" for v in s.get("lanes", {}).values()):
                update = qa_harness.route_ui_failure(self, s, name)
                return dict(status="running", **(update or qa_harness.revise(self, s, name)))
        return dict(status='running')

    def _contract(self, s):
        rid, design = s['run_id'], s['design']
        root = self.workspace(rid)
        root.initialize(create_ignore=not s['options'].get('iteration'))
        deferred_ui = {}
        marker = root.root / '.git' / 'execution-base.json'
        iteration = s['options'].get('iteration')
        digest = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()
        multi=design.get("engineering_v2")
        if multi:
            from .contracts import Registry
        if marker.exists():
            meta = json.loads(marker.read_text())
            if meta['design_digest'] != digest:
                raise ValueError('基座与蓝图版本不一致')
            commit = meta['base_commit']
            deferred_ui = meta.get('deferred_ui', {})
        elif iteration:
            commit = iteration['baseline']
            parent = self.workspace(iteration['parent'])
            root.git('fetch', '--no-tags', str(parent.root), commit)
            root.git('checkout', '-B', 'main', commit)
            provenance.snapshot(self, rid, root, initial=True, inherited=True)
            if proposal := iteration['delta'].get('proposal'):
                path = proposal['source']
                root.write_files([dict(path=path,content=proposal['content'])],[path],source='confirmed_contract')
                commit = root.commit('Apply confirmed interface change '+proposal['digest'])
            marker.write_text(json.dumps(dict(design_digest=digest, base_commit=commit)))
        else:
            if s["options"].get("browser_package"):
                from . import web_assets
                web_assets.install(root, self.directory / "browser-cache")
                self.emit(rid, "dependencies.verified", dict(package=web_assets.THREE))
            allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
            if design['target_stack'].get('backend') == 'windows-desktop' and 'qa_budget' in s['options']:
                owned = {p for t in s['plan']['tasks'] for p in t.get('target_files', []) + t.get('test_files', [])}
                allowed = [p for p in allowed if p not in owned]
            if s['options']['baseline']['files']:
                meta, pinned = gates.assets(design)
                root.write_files([dict(path=p, content=c) for p,c in pinned.items()], list(pinned), source="baseline")
                errors = gates.inspect_files(root.root, design, s['options'], final=False)
                if errors:
                    raise ValueError('; '.join(errors))
                self.emit(rid, 'qa.frozen', dict(digest=s['options']['acceptance_digest'], cases=meta['cases']))
            else:
                policy = s['options'].get('project_policy')
                def report(note):
                    self._step(s, 'contract', 'running', note)

                def scaffold():
                    if not allowed:
                        return
                    report("工程骨架正在生成或恢复")
                    result = long_runs.checkpoint(self, rid, 'base:' + digest,
                        lambda: contract_synthesizer.synthesize(
                            design, self.provider,
                            lambda usage: self.emit(rid, 'model.usage', dict(node='BP-CONTRACT', usage=usage)),
                            allowed=allowed, policy=policy, on_retry=report), persist=True)
                    pending = []
                    for item in result['files']:
                        path = resolve_file(root.root, item['path'])
                        if path.is_file() and path.suffix not in ('.png', '.ico'):
                            if path.read_text(encoding='utf8') == item['content'].replace('\r\n', '\n'):
                                continue
                        pending.append(item)
                    if pending:
                        root.write_files(pending, allowed, source="scaffold")
                    report(f"工程骨架已就绪，共 {len(allowed)} 个文件，复用 {len(allowed) - len(pending)} 个")

                def independent(ready):
                    prior_failure = next((step["note"] for step in reversed(self.read(rid).get("trace", []))
                                          if step.get("node") == "contract" and step.get("status") == "failed"
                                          and str(step.get("note", "")).startswith("独立测试未通过")), "")
                    return qa_checks.prepare_tests(
                        self.provider, design, s['plan'], policy,
                        lambda usage: self.emit(rid, 'model.usage', dict(node='independent_qa', usage=usage)),
                        registry=Registry(multi, root.root) if multi else None,
                        checkpoint=lambda key, fn: long_runs.checkpoint(self, rid, "qa:" + key, fn, persist=True),
                        workspace_root=root.root, debug_core=self, debug_run_id=rid, prior_failure=prior_failure,
                        on_retry=report, scaffold_ready=ready, defer=deferred_ui if ready else None,
                        autonomous=bool(s["options"].get("auto_supervise") and s["options"].get("turbo")))

                tests = []
                if design['target_stack'].get('backend') == 'fastapi' and not multi and allowed:
                    tests = qa_checks.parallel_base(scaffold, independent)
                else:
                    scaffold()
                    if uses_maven(design) or multi or design['target_stack'].get('backend') == 'fastapi':
                        tests = independent(None)
                if tests:
                    root.write_files(tests, [f['path'] for f in tests], source="independent_qa")
            if design.get('target_stack', {}).get('backend') == 'android-native':
                root.gradle_wrapper(allowed)
            commit = root.commit('Create declared application contracts and scaffold')
            marker.write_text(json.dumps(dict(design_digest=digest, base_commit=commit, deferred_ui=deferred_ui)))
        options = copy.deepcopy(s['options'])
        if deferred_ui:
            options['deferred_ui'] = deferred_ui
        if (design['target_stack'].get('backend') == 'fastapi' or uses_maven(design) or design.get('engineering_v2')) and not options['baseline']['files']:
            by_id = {task['id']: task for task in s['plan']['tasks']}
            downstream_writable = {
                p
                for ws in s['plan']['workstreams']
                if ws.get('layer') != 0
                for tid in ws.get('task_ids', [])
                if tid in by_id and by_id[tid].get('kind') != 'verification'
                for p in by_id[tid].get('target_files', [])
            }
            pinned = {}
            for item in design['repo_layout']:
                if item['role'] in ('test', 'contract', 'scaffold'):
                    name = item['path']
                    if item['role'] == 'contract' and name in downstream_writable:
                        continue
                    f = resolve_file(root.root, name)
                    if not f.is_file():
                        raise ValueError("缺少 QA 或契约文件 " + name)
                    pinned[name] = gates.fingerprint(f.read_text('utf8'))
            options['baseline'] = dict(options['baseline'], files=pinned)
            options['acceptance_digest'] = gates.fingerprint([options['acceptance_digest'], pinned])
            self.emit(rid, 'qa.frozen', dict(digest=options['acceptance_digest'], files=list(pinned)))
        if multi:
            registry=Registry(multi,root.root)
            options['baseline']=dict(options['baseline'],registry=registry.manifest)
            options['acceptance_digest']=gates.fingerprint([options['acceptance_digest'],registry.manifest])
            self.emit(rid,'contracts.frozen',dict(contracts=registry.manifest,digest=options['acceptance_digest']))
        if options.get("browser_package"):
            from . import web_assets
            assets = web_assets.pins(root.root)
            options["baseline"]["files"].update(assets)
            options["acceptance_digest"] = gates.fingerprint([options["acceptance_digest"],assets])
        dev_spec_doc = options['project_policy']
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
        if options.get("turbo"):
            from . import preflight
            contracts = preflight.service_contracts(design)
            if contracts:
                options["service_contracts"] = contracts
                board["active_constraints"].append(dict(comment=preflight.contract_note(contracts)))
        board['active_constraints'].extend(run_route(self,s,'l1:plan',root,board['active_constraints']))
        if s["options"].get("collaboration_enabled"):
            collaboration.assign(self,s,lanes,commit)
        return dict(blackboard=board, lanes=lanes, options=options, main_commit=commit)

    def _deps(self,s):
        flow=s['options'].get('flow')
        deps = {k:set(v) for k,v in flow['deps'].items()} if flow else self.validate(s['design'], s['plan'])
        if deferred := s['options'].get('deferred_ui') or s['options'].get('browser_checks'):
            from . import qa_incremental
            qa_incremental.dependencies(s['plan'], deps, deferred)
        if dynamic := s['options'].get('dynamic_deps'):
            for consumer, providers in dynamic.items():
                if consumer not in deps:
                    continue
                for provider in providers or ():
                    if provider in deps and provider != consumer and not _dag_reaches(deps, provider, consumer):
                        deps[consumer].add(provider)
        return deps

    def _ready(self, s):
        deps = self._deps(s)
        if s['options'].get('recovery'):
            return recovery.schedule(s, deps)[0]
        merged = {key for key, val in s.get('lanes', {}).items() if val.get('status') == 'merged'}
        return [w for w in s['plan']['workstreams'] if w['id'] not in merged and deps[w['id']] <= merged]

    def _after_merge(self, s):
        if s.get('inflight'):
            return 'rolling'
        if s['status'] == 'awaiting_approval' and not (s['options'].get('recovery') and self._ready(s)):
            return 'human'
        return 'dispatch'

    def _stage_ready(self, s):
        ready = self._ready(s)
        if stage := long_runs.current(s):
            ready = [w for w in ready if w['id'] in stage['lanes']]
        return ready

    def _route(self, s):
        ready = self._stage_ready(s)
        if stage := long_runs.current(s):
            if not ready:
                if any(s['lanes'].get(k,{}).get('status') != 'merged' for k in stage['lanes']):
                    return 'human'
                if stage != s['options']['milestones'][-1]:
                    return 'regression'
                if s['options'].get('recovery') and recovery.schedule(s,self._deps(s))[1]:
                    return 'human'
                return 'integration'
        if not ready:
            if s['options'].get('recovery') and recovery.schedule(s,self._deps(s))[1]:
                return 'human'
            return 'integration'
        if s.get('supervisor_priority'):
            ready = supervisor.order(self,s,self._deps(s),ready)
        elif priority_lanes := s['options'].get('priority_lanes'):
            order_map = {lid: idx for idx, lid in enumerate(priority_lanes)}
            ready = sorted(ready, key=lambda w: (0 if w['id'] in order_map else 1, order_map.get(w['id'], 999)))
        dispatch = rolling.active.get()
        if dispatch:
            dispatch.observe(ready)
        from .file_scopes import compatible
        batch = compatible(s['plan'], ready)[:rolling.capacity(s)]
        if dispatch and len(ready) == 1 and s["options"].get("early_development"):
            dispatch.drafts.arm(self, s, ready[0])
        # Supervisor decisions have a frozen batch snapshot. Keep those boundaries.
        if (dispatch and len(batch) > 1 and s['options'].get('dynamic_dispatch', True)
                and supervisor.mode(s['options']) == 'off'):
            candidates = rolling.eligible(s, batch, initial=True)
            if len(candidates) > 1:
                return 'rolling'
            if candidates:
                batch = candidates
        return [Send('module_sandbox_worker', self._payload(s, w)) for w in batch]

    @staticmethod
    def _payload(s, w):
        from .coding_worker import validate_lane
        return dict(run_id=s['run_id'], design=s['design'], plan=s['plan'],
                    options={**s['options'], **validate_lane(w['id'], s['options'].get('lane_config', {}).get(w['id'], {}))},
                    lane=w, constraints=s['blackboard']['active_constraints'])

    @staticmethod
    def _worker_input(s):
        lane = s["lane"]
        by_id = {t['id']:t for t in s['plan']['tasks']}
        tasks = [by_id[tid] for tid in lane['task_ids']]
        # Borrow verifier-owned module tests; no undeclared path is invented.
        ids = set(lane['task_ids'])
        tests = set(p for t in tasks for p in t.get('test_files', []))
        if not s['design'].get('engineering_v2') and s['design']['target_stack'].get('backend') != 'windows-desktop' and not uses_maven(s['design']):
            for t in s['plan']['tasks']:
                deps = {d['task_id'] for d in t.get('depends_on', [])}
                if t.get('kind') == 'verification' and deps and deps <= ids:
                    tests.update(t.get('test_files', []))
        allowed = sorted(set(p for t in tasks for p in t.get('target_files', []) + t.get('test_files', [])) | tests)
        web = s['design']['target_stack'].get('backend') == 'fastapi' and 'qa_budget' in s['options']
        if web:
            integration_targets = {p for t in tasks if t.get('kind') == 'integration' for p in t.get('target_files', [])}
            foreign = {p for t in s['plan']['tasks'] if t['id'] not in ids for p in t.get('target_files', [])} - integration_targets
            allowed = [p for p in allowed if p not in foreign]
        if iteration := s['options'].get('iteration'):
            allowed = sorted(set(allowed).intersection(iteration['delta']['files']))
            readonly = lane['id'] in iteration['delta'].get('checks',[])
            selected = iteration['delta']['regression' if readonly else 'tasks']
            tasks = [t for t in tasks if t['id'] in selected]
            if (not readonly and not allowed) or not tasks:
                raise ValueError('增量编排没有可执行的任务或文件')
        deferred_tests_cfg = (s['options'].get('deferred_lane_tests') or {}).get(lane['id']) or []
        is_impl_lane = any(t.get('target_files') and t.get('kind') not in ('verification', 'integration') for t in tasks)
        deferred_tests = []
        if web and is_impl_lane and s['options'].get('deferred_ui'):
            # A mixed lane can build its module before the complete browser
            # application exists. Keep all independent unit tests local.
            browser = set(s['options']['deferred_ui']) & set(s['options'].get('baseline', {}).get('files', {}))
            deferred_tests_cfg = set(deferred_tests_cfg) | browser
            if tests & browser:
                tests = {p for p in tests if not p.endswith('/conftest.py') and p != 'conftest.py'}
        if deferred_tests_cfg and is_impl_lane and _has_downstream_verification(s['plan'], lane['id']):
            deferred_set = set(deferred_tests_cfg)
            deferred_tests = sorted(tests & deferred_set)
            tests = tests - deferred_set
        ws_has_tests = {
            w['id'] for w in s['plan']['workstreams']
            if any(by_id[tid].get('test_files') for tid in w['task_ids'])
        }
        owners = {tid: w['id'] for w in s['plan']['workstreams'] for tid in w['task_ids']}
        # The backend may include a human-readable stack description. A validated
        # Python reschedule still needs its downstream pytest verification.
        scheduled_pytest = bool(deferred_tests) and str(
            s['design']['target_stack'].get('test_command', '')
        ).split()[:3] == ['python', '-m', 'pytest']
        deferred = (web or scheduled_pytest) and not tests and bool(allowed) and (bool(deferred_tests) or any(
            ids.intersection(d['task_id'] for d in t.get('depends_on', []))
            and (
                (t.get('kind') == 'verification' and t.get('test_files'))
                or (t.get('kind') == 'integration' and (owners.get(t['id']) in ws_has_tests or bool(s['design'].get('smoke_scenarios'))))
            )
            for t in s['plan']['tasks']
        ))
        return dict(run_id=s['run_id'], lane=dict(lane, tasks=tasks, allowed_files=allowed, gate_tests=sorted(tests), deferred=deferred, deferred_tests=deferred_tests),
                            design=s['design'], options=s['options'], constraints=s['constraints'], retry_count=0,
                            max_retries=s['options']['max_retries'], status='running',
                            original_failure={}, last_real_failure={}, patch_errors=[])

    def _lane(self, s):
        with execution_limits.lane_window(s['options'].get('auto_supervise')):
            return self._run_lane(s)

    def _run_lane(self, s):
        lane = s['lane']
        root = self.workspace(s['run_id'])
        # Main graph fanout writes distinct worktrees; Git serializes ref updates itself.
        sandbox = root.worktree(lane['id'])
        worker_input = self._worker_input(s)
        tasks = worker_input["lane"]["tasks"]
        allowed = worker_input["lane"]["allowed_files"]
        tests = set(worker_input["lane"]["gate_tests"])
        web = s['design']['target_stack'].get('backend') == 'fastapi' and 'qa_budget' in s['options']
        cfg = self.config(s['run_id'], lane['id'])
        previous = self.worker.get_state(cfg)
        if previous.values and previous.values.get('status') != 'passed' and s['options'].get('recovery'):
            # A failed lane may contain drafts while a provider fix has already
            # merged. Refresh the base only when the update cannot overwrite drafts.
            head = sandbox.git('rev-parse', 'HEAD')
            main_head = root.git('rev-parse', 'HEAD')
            if head != main_head:
                incoming = set(sandbox.git('diff', '--name-only', head, main_head, '--').splitlines())
                modified = set(sandbox.git('diff', '--name-only', 'HEAD', '--').splitlines())
                untracked = set(sandbox.git('ls-files', '--others', '--exclude-standard').splitlines())
                if incoming.isdisjoint(modified | untracked):
                    try:
                        sandbox.git('merge', '--ff-only', main_head)
                    except RuntimeError:
                        # A diverged lane uses its normal merge or recovery path.
                        pass
        if previous.next == ('gate_node',) and worker_input['lane']['deferred_tests']:
            # HITL resumes from a checkpoint that predates the supervisor's schedule.
            saved_lane = previous.values['lane']
            current = worker_input['lane']
            if set(saved_lane['allowed_files']) != set(current['allowed_files']):
                raise ValueError('重调度前后文件边界不一致，需要重新规划')
            self.worker.update_state(cfg, dict(lane=current, options=s['options']), as_node='generator_node')
        readonly = not allowed and (web or s['design'].get('engineering_v2') or (
            s['design']['target_stack'].get('backend') == 'windows-desktop'
            and s['options'].get('recovery')))
        frozen_verifier = (web and tasks and all(not t.get("target_files") for t in tasks)
                           and tests and tests <= set(s["options"].get("baseline", {}).get("files", {})))
        if (readonly or frozen_verifier) and previous.values:
            # Both interrupted and completed checks must see the corrected main.
            if isinstance(sandbox, Sandbox):
                sandbox.clean_ephemeral()
            sandbox.git('merge', '--ff-only', 'main')
            if previous.next and frozen_verifier and previous.values.get("options") != s["options"]:
                self.worker.update_state(cfg, dict(options=s["options"]), as_node="generator_node")
        elif previous.values and not previous.next and previous.values.get('status') != 'passed':
            # When a lane is rescheduled after newly merged providers, sync main into its worktree safely.
            if not is_workspace_dirty(sandbox):
                main_head = root.git('rev-parse', 'HEAD')
                lane_head = sandbox.git('rev-parse', 'HEAD')
                if main_head != lane_head and sandbox.git('merge-base', '--is-ancestor', main_head, lane_head, check=False) == '':
                    try:
                        sandbox.git('merge', '--ff-only', 'main')
                    except RuntimeError:
                        try:
                            sandbox.git('merge', '--no-edit', 'main')
                        except RuntimeError:
                            sandbox.git('merge', '--abort', check=False)
        if previous.next:
            worker_input = None
        elif previous.values:
            if not (readonly or frozen_verifier) and previous.values.get('status') == 'passed':
                result = previous.values
                return dict(lanes={lane['id']: self._lane_result(result, sandbox)})
            # HITL has updated state; a fresh bounded attempt retains its feedback.
            worker_input.update(
                feedback=previous.values.get('feedback', {}),
                constraints=previous.values.get('constraints', s['constraints']),
                original_failure=previous.values.get('original_failure') or (previous.values.get('test_summary') or {}).get('original_failure') or {},
                last_real_failure=previous.values.get('last_real_failure') or (previous.values.get('test_summary') or {}).get('last_real_failure') or {},
                patch_errors=previous.values.get('patch_errors') or [],
            )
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
        orig_failure = result.get('original_failure') or test.get('original_failure') or {}
        last_real_failure = result.get('last_real_failure') or test.get('last_real_failure') or {}
        return dict(id=lane['id'], base_commit=result.get('gate_base'), title=lane.get('title', lane['id']), layer=lane.get('layer'), status=result['status'], tasks=tasks,
                    original_failure=orig_failure, last_real_failure=last_real_failure,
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

    def _context(self, s, sandbox=None):
        sandbox = sandbox or self.workspace(s['run_id']).worktree(s['lane']['id'])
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
        budget = s['options'].get('token_budget', 4000)
        required = {}
        if s['design'].get('engineering_v2'):
            from .contracts import Registry
            registry = Registry(s['design']['engineering_v2'], sandbox.root)
            registry.assert_frozen(s['options']['baseline'].get('registry'))
            owners = {t['component_id'] for t in s['lane']['tasks']}
            required = registry.context(owners, budget)
            frozen = {c['source'] for c in registry.manifest.values()}
            scope = [p for p in scope if p not in frozen]
            contracts = [p for p in contracts if p not in frozen]
            budget -= len(json.dumps(required, ensure_ascii=False).encode())
        context = retrieve(sandbox.root, scope, budget, priority_paths=allowed_files + contracts)
        if s['options'].get('milestones'):
            scenarios = recovery.review_inputs(s,sandbox.root)
            if len(json.dumps(scenarios,ensure_ascii=False).encode()) > s['options'].get('token_budget',16000)*4:
                raise ValueError('验收场景超出上下文预算，请拆分工作包')
            context['readonly_scenarios'] = scenarios
        elif s['design'].get('engineering_v2') and s.get('retry_count', 0) > 0:
            scenarios = recovery.review_inputs(s, sandbox.root)
            if scenarios:
                capped = {}
                used = 0
                for k, v in scenarios.items():
                    text = str(v)
                    if used >= 8000:
                        break
                    chunk = text[:8000 - used]
                    capped[k] = chunk
                    used += len(chunk)
                context['frozen_verification_scenarios'] = {
                    'note': '以下为只读冻结验收场景，禁止修改测试文件；实现须与声明的公开交互契约和断言对齐。',
                    'files': capped,
                }
        if required:
            context['required_contracts'] = required
        if is_win:
            context['available_signatures'] = retrieve_scoped_signatures(sandbox.root, scope, allowed_files, max_chars=14000)
        context['directory_tree'] = [name for name in layout if resolve_file(sandbox.root,name).exists()]
        if s['options'].get('baseline', {}).get('contract'):
            context['frozen_contract'] = s['options']['baseline']['contract']
        if 'project_policy' in s['options']:
            context['project_policy'] = compact_policy_for_prompt(s['options']['project_policy'], allowed_files)
            from .contract_gate import implementation_notes
            notes = implementation_notes(s['options']['project_policy'].get('structured'))
            if notes:
                context['implementation_contract'] = notes
        if (any(p.endswith(('.html', '.css', '.js', '.tsx', '.vue')) for p in allowed_files)
                and (frozen_files := (s['options'].get('baseline') or {}).get('files'))):
            ui_contract = _extract_readonly_ui_contract(sandbox.root, frozen_files)
            if ui_contract:
                context['readonly_ui_acceptance_contract'] = ui_contract
        return dict(context=context)

    def _generate(self,s):
        old = (s.get('feedback') or {}).get('rules_digest')
        if old and old != s['options'].get('project_policy_digest'):
            self.emit(s['run_id'],'feedback.expired',dict(lane=s['lane']['id'],rules_digest=old))
            s = dict(s,feedback={},original_failure={},last_real_failure={},test_summary={})
        lane=s['lane']
        sandbox=self.workspace(s['run_id']).worktree(lane['id'])
        if (s['options'].get('recovery') and not s['options'].get('baseline', {}).get('files')
                and s.get('test_summary',{}).get('category')=='test'):
            try:
                return recovery.qa_retry(self,s,sandbox)
            except Exception as exc:
                return dict(error='测试变更需要接管：'+str(exc),prompt_preview=[],model_usage=None)
        notes=run_route(self,s,'l3:'+lane['id'],sandbox,s['constraints'],lane['allowed_files'])
        constraints=[*s['constraints'],*notes]
        from . import coding_worker
        request = dict(s, constraints=constraints)
        result = coding_worker.generate(self, request, sandbox)
        if result is None:
            result = self._generate_files(request)
        if recovery.classify(result.get("error") or "")[0] in ("quota", "billing"):
            from ..app.planner.models import ProviderError
            raise ProviderError(result["error"])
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
        frozen.update(gates.frozen_paths(s['options']))
        allowed = [path for path in lane['allowed_files'] if path not in frozen]
        if not allowed and (frozen or s['design'].get('engineering_v2') or 'qa_budget' in s['options'] or s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design'])):
            if not lane['allowed_files'] and s['design']['target_stack'].get('backend') == 'fastapi' and 'qa_budget' in s['options']:
                return dict(error='', prompt_preview=[], model_usage=None)
            for task in lane['tasks']:
                self.emit(rid,'l2.task',dict(lane=lane['id'],task=task['id'],step='verify',files=task.get('test_files',[])))
            return dict(error='', prompt_preview=[], model_usage=None)
        last_constraint = (s.get('constraints') or [{}])[-1]
        if (isinstance(last_constraint, dict) and last_constraint.get('verifier_repair')
                and last_constraint.get('file_path') in lane['allowed_files'] and s['options'].get('turbo')):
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
                                  dict(change=s['options']['iteration'].get('change'), constraints=s['constraints'],
                                       contracts=s['context'].get('required_contracts'), feedback=s.get('feedback')), record_usage)
                return dict(error='', prompt_preview=[], model_usage=usage)
            # A stack description such as "FastAPI；Vue 3" still uses the
            # FastAPI generator's per-file batches and incremental repairs.
            backend = s['design']['target_stack'].get('backend','').strip().lower()
            if backend.startswith(('fastapi；', 'fastapi;', 'fastapi ')):
                backend = 'fastapi'
            if backend == 'fastapi' and s['options'].get('recovery') and s.get('feedback'):
                existing = [p for p in allowed if resolve_file(sandbox.root, p).is_file()]
                missing = sorted(set(allowed) - set(existing))
                if not missing and existing:
                    summary = s.get('test_summary') or {}
                    cited = recovery.rejected_files(self, s, sandbox, existing)
                    if not cited:
                        cited = [p for p in existing if p in str(summary.get('stderr') or '')]
                    targets = cited or existing
                    owners = [t['id'] for t in lane['tasks'] if set(targets) & set(t.get('target_files', []))]
                    task_id = (owners or lane['task_ids'])[0]
                    self.emit(rid, 'l2.task', dict(lane=lane['id'], task=task_id, step='patch', files=targets))
                    try:
                        with execution_limits.task_scope(task_id):
                            patch_sources(self.provider, sandbox, s['design'], targets,
                                          dict(failure=s['feedback'], contract=recovery.contract(s),
                                               constraints=s['constraints'], focused=True), record_usage)
                        return dict(error='', prompt_preview=[], model_usage=usage)
                    except ValueError as patch_exc:
                        if not any(k in str(patch_exc) for k in ('未得到可执行的局部修改', '修改数量超限', '补丁')):
                            raise
                        # Fall through to full-file regeneration for the affected targets instead of aborting.
                        allowed = targets
                        task_view = dict(task_view, allowed_files=allowed)
                        conversation = module_coder.messages(task_view, s['context'], s['constraints'], s['design'], s.get('feedback'))
                if missing and existing:
                    allowed = missing
                    task_view = dict(task_view, allowed_files=allowed)
                    conversation = module_coder.messages(task_view, s['context'], s['constraints'], s['design'], s.get('feedback'))
            if (backend == 'fastapi' and frozen and allowed and s.get('retry_count')
                    and s.get('test_summary', {}).get('passed_cases') is not None
                    and all(resolve_file(sandbox.root, p).is_file() for p in allowed)):
                self.emit(rid, 'l2.task', dict(lane=lane['id'], task=lane['task_ids'][0], step='patch', files=allowed))
                patch_sources(self.provider, sandbox, s['design'], allowed,
                              dict(failure=s['feedback'], contract=s['options']['baseline']['contract'],
                                   policy=s['context'].get('project_policy'), constraints=s['constraints']), record_usage)
                return dict(error='', prompt_preview=[], model_usage=usage)
            large_windows = (s['options'].get('recovery') and backend == 'windows-desktop'
                             and len(s['design']['repo_layout']) > 12)
            if large_windows and (targets := recovery.rejected_files(self, s, sandbox, allowed)):
                for path in targets:
                    owner = next(t for t in lane['tasks'] if path in t.get('target_files', []) + t.get('test_files', []))
                    self.emit(rid, 'l2.task', dict(lane=lane['id'], task=owner['id'], step='patch', files=[path]))
                    patch_sources(self.provider, sandbox, s['design'], [path],
                                  dict(contract=recovery.contract(s), feedback=s['feedback']), record_usage)
                return dict(error='', prompt_preview=[], model_usage=usage)
            if s['options'].get('milestones') or large_windows or ('qa_budget' in s['options'] and backend == 'fastapi'):
                pending = set(allowed)
                partial = '未按当前 L2 任务生成文件' in (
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
                    if partial and all(
                        resolve_file(sandbox.root, p).is_file()
                        and resolve_file(sandbox.root, p).stat().st_size > 0
                        for p in paths
                    ):
                        # Only reuse the generated prefix on a manifest error. The full lane
                        # is still independently reviewed and tested before commit.
                        self.emit(rid, 'l2.task', dict(lane=lane['id'], task=task['id'],
                                                       step='reuse_draft', files=sorted(paths)))
                        pending -= paths
                        continue
                    partial = False
                    split_single = large_windows or (backend == 'fastapi' and len(paths) > 1)
                    batches = [[p] for p in sorted(paths)] if split_single else [sorted(paths)]
                    for batch in batches:
                        with execution_limits.task_scope(task['id']):
                            try:
                                self._generate_batch(s, lane, task, batch, view, split_single, large_windows,
                                                     rid, sandbox, record_usage)
                            except Exception as exc:
                                if len(batch)<2 or recovery.classify(exc)[0]!='output_limit':
                                    raise
                                self.emit(rid,'generation.split',dict(lane=lane['id'],files=batch))
                                for path in batch:
                                    self._generate_batch(s,lane,task,[path],view,True,large_windows,
                                                         rid,sandbox,record_usage)
                    pending -= paths
                return dict(error='', prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)
            dispatch = rolling.active.get()
            draft = dispatch.drafts.take(self, s, conversation, sandbox) if dispatch else None
            if draft is None and (limits := execution_limits.active.get()):
                limits.reserve(*[('generations', tid) for tid in lane['task_ids']])
            if (s['design']['target_stack'].get('backend') == 'windows-desktop' and 1 < len(allowed) <= 8
                    and '生成文件清单不匹配' in (s.get('feedback') or {}).get('failure_output', '')):
                result = module_coder.regenerate_files(task_view, s['context'], s['constraints'], s['design'],
                                                      s['feedback'], self.provider, record_usage)
            else:
                result = draft if draft is not None else module_coder.generate(conversation, self.provider, record_usage)
            if s['design']['target_stack'].get('backend') == 'windows-desktop':
                result['files'] = [item for item in result['files'] if item['path'] in allowed]
            actual = {f['path'] for f in result['files']}
            if actual != set(allowed):
                raise ValueError(f'生成文件清单不匹配。缺少：{sorted(set(allowed) - actual)}；额外：{sorted(actual - set(allowed))}')
            sandbox.write_files(result['files'], allowed)
            return dict(error='', prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)
        except Exception as exc:
            if recovery.classify(exc)[0] in ('quota','billing','output_limit'):
                raise
            return dict(error=str(exc), prompt_preview=_compact_prompt_messages(conversation), model_usage=usage)

    def _batch_prompt(self, s, lane, batch, view, split_single, sandbox):
        scoped = dict(view, allowed_files=batch)
        ctx = self._context(dict(s, lane=dict(lane, allowed_files=batch)), sandbox)['context']
        conversation = module_coder.messages(scoped, ctx, s['constraints'], s['design'], s.get('feedback'))
        if split_single:
            conversation[0]['content'] += (
                ' 本次只生成一个完整文件 ' + batch[0] +
                '。即使任务涉及其他文件，其他文件另行生成。严格沿用已有签名与命名空间。')
        else:
            conversation[0]['content'] += (
                ' 本次只允许返回以下文件：' + ', '.join(batch) +
                '。禁止附带本泳道其他任务的文件或任何额外文件。')
        return conversation, ctx

    def _generate_batch(self, s, lane, task, batch, view, split_single, large_windows, rid, sandbox, record_usage):
        limits = execution_limits.active.get()
        if limits:
            signature = gates.fingerprint([lane['id'], task, batch, s.get('feedback'), s['constraints'],
                                           s['options'].get('acceptance_digest'), sandbox.git('rev-parse','HEAD')])
            with self.db() as db:
                row = db.execute("SELECT output FROM execution_outputs WHERE run_id=? AND key=?",
                                 (rid, 'draft:' + signature)).fetchone()
            if row:
                current = {p: provenance.sha(resolve_file(sandbox.root, p)) for p in batch}
                if current != json.loads(row[0]):
                    raise ValueError('工作区已变化，拒绝覆盖已保存草稿')
                self.emit(rid, 'l2.task', dict(lane=lane['id'], task=task['id'], step='reuse_draft', files=batch))
                return
        conversation, ctx = self._batch_prompt(s, lane, batch, view, split_single, sandbox)
        def generate(messages):
            if dispatch := rolling.active.get():
                draft = dispatch.drafts.take(self, s, messages, sandbox)
                if draft is not None:
                    return draft
            if limits:
                limits.reserve(('generations', task['id'] + ':' + ','.join(batch)))
            return module_coder.generate(messages, self.provider, record_usage)

        if s['options'].get('milestones'):
            key = gates.fingerprint([lane['id'],task['id'],s.get('retry_count'),conversation])
            out = long_runs.checkpoint(self,rid,key,lambda: generate(conversation))
        else:
            out = generate(conversation)
        batch_set = set(batch)
        actual = [f['path'] for f in out['files']]
        collected = {}
        for item in out['files']:
            fpath = item['path']
            if fpath in batch_set and fpath not in collected:
                collected[fpath] = item['content']
        if set(actual) - batch_set and set(actual) <= set(lane['allowed_files']):
            self.emit(rid, 'l2.task', dict(
                lane=lane['id'], task=task['id'], step='filter_sibling_files',
                kept=sorted(collected), ignored=sorted(set(actual) - batch_set)))
        missing = [p for p in batch if p not in collected]
        if missing and not large_windows:
            # 第 2 轮：定向补齐缺失文件，保留已生成文件签名上下文。
            self.emit(rid, 'l2.task', dict(
                lane=lane['id'], task=task['id'], step='fill_missing',
                files=missing, kept=sorted(collected)))
            retry_scoped = dict(view, allowed_files=missing)
            retry_ctx = dict(ctx, generated_in_package=[
                dict(path=p, content=collected[p][:1200]) for p in batch if p in collected
            ])
            retry_fb = dict(
                **(s.get('feedback') if isinstance(s.get('feedback'), dict) else {}),
                reason=f"[ORCH-CONTRACT-01] 上轮遗漏文件：{missing}，仅输出缺失文件，保持已生成文件签名一致",
                missing_files=missing,
            )
            retry_conv = module_coder.messages(retry_scoped, retry_ctx, s['constraints'], s['design'], retry_fb)
            retry_conv[0]['content'] += (
                ' 本次仅输出以下缺失文件：' + ', '.join(missing) +
                '。已生成文件见 generated_in_package，请保持签名与契约一致。')
            if s['options'].get('milestones'):
                rkey = gates.fingerprint([lane['id'], task['id'], s.get('retry_count'), 'fill_missing', missing])
                rout = long_runs.checkpoint(self, rid, rkey, lambda:
                    generate(retry_conv))
            else:
                rout = generate(retry_conv)
            for item in rout['files']:
                fpath = item['path']
                if fpath in missing and fpath not in collected:
                    collected[fpath] = item['content']
            missing = [p for p in batch if p not in collected]
        if missing and not large_windows:
            # 第 3 轮：逐文件兜底补齐。
            for name in list(missing):
                single_scoped = dict(view, allowed_files=[name])
                single_ctx = dict(ctx, generated_in_package=[
                    dict(path=p, content=collected[p][:1200]) for p in batch if p in collected
                ])
                single_fb = dict(
                    reason=f"[ORCH-CONTRACT-01] 上轮批量补齐仍遗漏 {name}，当前仅输出单个完整文件 {name}",
                    missing_files=[name],
                )
                single_conv = module_coder.messages(single_scoped, single_ctx, s['constraints'], s['design'], single_fb)
                single_conv[0]['content'] += f' 当前仅输出单个完整文件：{name}，禁止返回其他文件。'
                try:
                    if s['options'].get('milestones'):
                        skey = gates.fingerprint([lane['id'], task['id'], s.get('retry_count'), 'fill_single', name])
                        sout = long_runs.checkpoint(self, rid, skey, lambda:
                            generate(single_conv))
                    else:
                        sout = generate(single_conv)
                    for item in sout['files']:
                        if item['path'] == name and name not in collected:
                            collected[name] = item['content']
                except Exception:
                    continue
            missing = [p for p in batch if p not in collected]
        if missing:
            raise ValueError(
                '未按当前 L2 任务生成文件：期望 ' + str(batch) +
                '，实际 ' + str(sorted(collected)) +
                '，缺失 ' + str(missing))
        files_to_write = [dict(path=p, content=collected[p]) for p in batch]
        sandbox.write_files(files_to_write, batch)
        if limits:
            hashes = {p: provenance.sha(resolve_file(sandbox.root, p)) for p in batch}
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO execution_outputs VALUES (?,?,?)",
                           (rid, 'draft:' + signature, json.dumps(hashes)))

    def _gate(self, s, *, after_debug=False):
        rid, lane = s['run_id'], s['lane']
        sandbox = self.workspace(rid).worktree(lane['id'])
        callback = lambda kind, data: self.emit(rid, kind, dict(data, workstream_id=lane['id']))
        revision=None
        guarded=s['options'].get('recovery')
        from . import arbitration
        conflict = arbitration.check_lane(self,s,sandbox) if guarded else None
        if conflict:
            s = dict(s,error='契约冲突，等待人工裁决')
        policy_result = None
        if s['options'].get('baseline', {}).get('files'):
            errors = gates.inspect_files(sandbox.root, s['design'], s['options'], final=False)
            if errors:
                s = dict(s, error='；'.join(errors))
        last = (s.get("constraints") or [{}])[-1]
        if (not after_debug and not s.get("error") and last.get("verifier_repair")
                and last["file_path"] in lane["allowed_files"] and s["options"].get("turbo")):
            from . import debug_agent
            sources = {p.relative_to(sandbox.root).as_posix(): p.read_text(encoding="utf8")
                       for p in (sandbox.root / "app").glob("*.py") if not p.is_symlink()}
            import ast
            for test_file in (sandbox.root / "tests").glob("test_*.py"):
                if test_file.is_symlink():
                    continue
                content = test_file.read_text(encoding="utf8")
                for node in ast.parse(content).body:
                    if isinstance(node, ast.FunctionDef) and node.name in last["comment"]:
                        sources["tests/" + test_file.name + "::" + node.name] = ast.get_source_segment(content, node)
            paths = last.get("repair_paths") or [last["file_path"]]
            if not set(paths) <= set(lane["allowed_files"]) - gates.frozen_paths(s["options"]):
                raise ValueError("修复越过工作包所有权边界")
            repair = debug_agent.run_debug_agent(core=self, run_id=rid, workdir=sandbox.root,
                lane_id=lane["id"], stage="verifier_repair", allowed_files=paths,
                protected_files=sorted(gates.frozen_paths(s["options"])),
                error_detail=last["comment"] + " 核对同类调用及参数和返回值，修复所有同类错误，保留权限与租户隔离。",
                extra_context=dict(readonly_implementation=sources,
                                   repair_strategy=last.get("repair_strategy","local")))
            if repair.get("status") != "fixed":
                s = dict(s, error=repair.get("error") or repair.get("root_cause") or "Verifier repair failed")
        if not s.get("error") and s["options"].get("service_contracts"):
            from . import preflight
            for path in set(lane["allowed_files"]) & {"app/services.py", "app/routes.py"}:
                source = resolve_file(sandbox.root, path)
                if source.is_file():
                    errors = preflight.check_contracts(s["options"]["service_contracts"], path,
                                                        source.read_text(encoding="utf8"))
                    if errors:
                        s = dict(s, error="；".join(errors))
                        break
        if not s.get('error') and lane['allowed_files']:
            _frozen_policy_files = set((s.get('options') or {}).get('baseline', {}).get('files', {}).keys())
            _policy_targets = [p for p in lane['allowed_files'] if p not in _frozen_policy_files]
            policy_violations = [
                v for v in check_files_against_policy(sandbox.root, _policy_targets, s['options'].get('project_policy'))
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
                    initial = sandbox.diff()
                    # Before asking for a decision, collect read-only contract evidence.
                    # Do not execute unapproved changes for this preflight.
                    if s['options'].get('auto_supervise') and recovery.static_gate(s,initial):
                        from . import contract_gate as cg
                        doc = (s['options'].get('project_policy') or {}).get('structured')
                        frozen = (s['options'].get('baseline') or {}).get('files',{})
                        paths = [p for p in lane['allowed_files'] if p not in frozen]
                        if doc and paths and not s['design'].get('engineering_v2'):
                            matrices = cg.lane_review(doc,sandbox.root,paths,self.provider)
                            errors = [msg for m in matrices for msg in cg.failures(m)]
                            if errors:
                                raise ValueError('failed 规则复核未通过：'+'；'.join(errors))
                    if not s['options'].get('turbo') or recovery.static_gate(s, initial):
                        revision = recovery.review(self, s, initial, dict(
                            parent=parent, inputs=recovery.review_inputs(s, sandbox.root)))
                if not guarded or revision:
                    run_route(self,s,'review:'+lane['id'],sandbox,s['constraints'],lane['allowed_files'])
            except Exception as exc:
                if recovery.classify(exc)[0] in ("quota", "billing", "output_limit"):
                    raise
                s = dict(s,error=str(exc))
        if not s.get("error") and policy_result is None and (dispatch := rolling.active.get()):
            dispatch.drafts.start(self, s, sandbox)
        multi = bool(s['design'].get('engineering_v2'))
        file_gate = multi or s['design']['target_stack'].get('backend') == 'windows-desktop' or uses_maven(s['design']) or lane.get('deferred')
        if s.get('error'):
            result = dict(exit_code=-1, passed=0, failed=0, coverage=None, stdout='', stderr=s['error'])
        elif policy_result is not None:
            result = policy_result
        elif file_gate and guarded and not multi and not lane['allowed_files']:
            result = sandbox.run(verification_command(s['design'],s['options']),s['options']['timeout'],callback)
        elif file_gate:
            checked = lane['allowed_files']
            if multi and not checked:
                checked = sorted(recovery.review_inputs(s,sandbox.root))
            missing = [path for path in checked if not resolve_file(sandbox.root, path).is_file()]
            result = dict(exit_code=1 if missing else 0, passed=0, failed=len(missing), coverage=None,
                          verification='file_scope', checked_files=checked,
                          stdout='泳道文件范围检查。应用构建与冒烟测试在集成阶段执行。',
                          stderr='缺少泳道文件：' + '、'.join(missing) if missing else '')
            if lane.get("deferred_tests"):
                result.update(deferred_to_integration=True, deferred_tests=lane["deferred_tests"])
                for path in checked:
                    if path.endswith(".py") and not path.startswith("tests/") and path not in missing:
                        try:
                            compile(resolve_file(sandbox.root, path).read_bytes(), path, "exec")
                        except SyntaxError as exc:
                            result.update(exit_code=1, failed=result["failed"] + 1,
                                          stderr=result["stderr"] + f"\nSyntaxError: {exc}")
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
                    smoke = run_smoke(sandbox, _smoke_plan(s), s['options']['timeout'])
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
            has_downstream_tests = any(
                (item.get('role') == 'test') for item in ((s.get('design') or {}).get('repo_layout') or [])
                if isinstance(item, dict)
            ) or any(
                (other.get('id') != lane['id']) and bool(other.get('gate_tests') or other.get('test_files'))
                for other in ((s.get('plan') or {}).get('workstreams') or [])
                if isinstance(other, dict)
            ) or any(
                bool(t.get('test_files'))
                for t in ((s.get('plan') or {}).get('tasks') or [])
                if isinstance(t, dict) and t.get('id') not in {lt.get('id') for lt in lane.get('tasks') or []}
            )
            if has_downstream_tests and lane['allowed_files']:
                import py_compile
                syntax_errors = []
                checked_py = 0
                for rel in lane['allowed_files']:
                    if not rel.endswith('.py'):
                        continue
                    fp = resolve_file(sandbox.root, rel)
                    if fp.is_file():
                        checked_py += 1
                        try:
                            py_compile.compile(str(fp), doraise=True)
                        except py_compile.PyCompileError as exc:
                            syntax_errors.append(str(exc))
                if syntax_errors:
                    result = dict(exit_code=1, passed=0, failed=len(syntax_errors), coverage=None,
                                  stdout='', stderr='\n'.join(syntax_errors))
                else:
                    check_cov = False
                    result = dict(
                        exit_code=0,
                        passed=max(1, checked_py),
                        failed=0,
                        coverage=None,
                        deferred_to_integration=True,
                        stdout=f'语法检查通过（{checked_py} 个 Python 文件）；本泳道无独立 test_files，覆盖率与业务测试将在下游集中测试/集成门禁统一验证',
                        stderr='',
                    )
            else:
                result = dict(exit_code=-1, passed=0, failed=0, coverage=None, stdout='', stderr='该泳道没有已规划的测试文件，不能声明门禁通过')
        else:
            command = verification_command(s['design'], s['options'])
            # Explicit test paths make module verification independent of unfinished lanes.
            coverage_files = [p for p in lane['allowed_files'] if p.endswith('.py') and not p.startswith('tests/')]
            is_android = s['design']['target_stack'].get('backend') == 'android-native'
            is_frozen_qa_full = bool(
                s['options'].get('baseline', {}).get('files')
                and not any(t.get('target_files') for t in lane['tasks'])
                and not coverage_files and lane.get('gate_tests')
                and all(p in s['options']['baseline']['files'] for p in lane['gate_tests'])
            )
            full_suite = s['options'].get('baseline', {}).get('files') and (
                any(t.get('kind') == 'integration' for t in lane['tasks'])
                or is_frozen_qa_full
            )
            gate = command if is_android or full_suite else command + ' ' + ' '.join(lane['gate_tests'])
            check_cov = True
            if (not is_android and not full_suite
                    and not _gate_tests_cover_targets(sandbox.root, lane['gate_tests'], coverage_files, s['design'])):
                check_cov = False
            if full_suite and s["options"].get("browser_checks") and gate.startswith("python -m pytest"):
                gate += " -x --tb=short"
            result = sandbox.run(gate, s['options']['timeout'], callback,
                                 measure_coverage=check_cov, coverage_files=coverage_files)
            if not check_cov:
                import py_compile
                syntax_errors = []
                for rel in coverage_files:
                    fp = resolve_file(sandbox.root, rel)
                    if fp.is_file():
                        try:
                            py_compile.compile(str(fp), doraise=True)
                        except py_compile.PyCompileError as exc:
                            syntax_errors.append(str(exc))
                if syntax_errors:
                    result.update(exit_code=1, stderr=(result.get('stderr', '') + '\n' + '\n'.join(syntax_errors)).strip())
        baseline_files = (s.get('options') or {}).get('baseline', {}).get('files') or {}
        _gate_list = list(lane.get('gate_tests') or [])
        _skip_matrix_audit = (
            bool(baseline_files)
            and bool(_gate_list)
            and all(p in baseline_files for p in _gate_list)
            and result.get('passed', 0) > 0
            and result.get('failed', 0) == 0
            and result.get('skipped', 0) == 0
        )
        coverage_diags = (
            []
            if _skip_matrix_audit
            else check_test_matrix_coverage(
                sandbox.root,
                lane['gate_tests'] or lane['allowed_files'],
                s['options'].get('project_policy'),
                lane_id=lane['id'],
            )
        )
        diff = sandbox.diff(self.read(rid)['blackboard']['base_commit'])
        if coverage_diags:
            result['coverage_diagnostics'] = coverage_diags
            if not file_gate:
                result.update(exit_code=1, stderr=result.get("stderr", "") + "\n" + "\n".join(d["reason"] for d in coverage_diags))
        assess_opts = s['options']
        if not locals().get('check_cov', True):
            assess_opts = dict(s['options'], coverage_threshold=None)
        passed = gates.assess(result, assess_opts, file_gate=file_gate)
        if passed and s['options'].get('baseline', {}).get('files'):
            changes = gates.inspect_files(sandbox.root, s['design'], s['options'], final=False)
            if changes:
                passed = False
                result.update(exit_code=1, stderr='；'.join(changes))
        if passed and (flow := s['options'].get('flow')):
            error = self._checks(s,sandbox,flow['lanes'][lane['id']]['steps'],self.read(rid)['blackboard']['base_commit'])
            if error:
                passed = False
                result.update(exit_code=1,stderr=error)
        if passed and guarded and (missing_cases:=recovery.missing_retests(self,rid,lane['id'],result)):
            pending = [case for case in missing_cases if case.split('::')[0] in result.get('deferred_tests', [])]
            if pending:
                result['pending_integration_cases'] = pending
                missing_cases = sorted(set(missing_cases) - set(pending))
        if passed and guarded and missing_cases:
            passed=False
            result.update(exit_code=1,stderr='缺少原失败用例的复验结果：'+', '.join(missing_cases))
        doc = (s['options'].get('project_policy') or {}).get('structured')
        _has_code_files = any(
            not p.lower().endswith(('.md', '.txt', '.rst'))
            for p in (lane.get('allowed_files') or [])
        )
        if passed and guarded and not revision:
            try:
                if sandbox.diff() != initial:
                    raise ValueError('测试期间代码发生变化，必须复验')
                revision = recovery.review(self, s, initial, dict(
                    parent=parent, inputs=recovery.review_inputs(s, sandbox.root)))
                run_route(self,s,'review:'+lane['id'],sandbox,s['constraints'],lane['allowed_files'])
            except Exception as exc:
                if recovery.classify(exc)[0] in ("quota", "billing", "output_limit"):
                    raise
                passed = False
                result.update(exit_code=-1, stderr=str(exc))
        if passed and doc and not _skip_matrix_audit and not file_gate and _has_code_files:
            from . import contract_gate as cg
            _review_paths = [p for p in lane['allowed_files'] if p not in baseline_files]
            matrices = cg.lane_review(doc, sandbox.root, _review_paths, self.provider) if _review_paths else []
            result['rule_matrices'] = matrices
            errors = [msg for m in matrices for msg in cg.failures(m)]
            if errors:
                passed = False
                result.update(exit_code=1, stderr="；".join(errors),
                              policy_violations=[dict(rule=msg.split()[0], reason=msg, severity="error",
                                                      path=lane["allowed_files"][0], line=1) for msg in errors])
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
                    incident.check_pause(self,rid)
                    commit = recovery.verified_commit(self,s,sandbox,revision,result)
                except ValueError as exc:
                    result.update(exit_code=-1,stderr=str(exc))
                    status='awaiting_approval'
            else:
                commit = sandbox.commit('Verified workstream ' + lane['id'])
        if status == 'passed':
            orig_failure, last_real_failure, patch_errors = {}, {}, []
        else:
            prior_orig = s.get('original_failure') or (s.get('test_summary') or {}).get('original_failure') or {}
            prior_last = s.get('last_real_failure') or (s.get('test_summary') or {}).get('last_real_failure') or {}
            prior_patches = s.get('patch_errors') or (s.get('test_summary') or {}).get('patch_errors') or []
            result, orig_failure, last_real_failure, patch_errors = _preserve_original_failure(
                result,
                prior_orig,
                prior_last,
                prior_patches,
                error_text=s.get('error') or '',
                attempt=int(s.get('retry_count') or 0),
            )
        if guarded and status!='passed':
            if conflict:
                category,owner='contract','架构'
                result.update(reason_code='contract_conflict', conflict_id=conflict['conflict_id'])
            elif result.get('policy_violations'):
                category,owner='code','DEV'
            elif result.get('patch_error') and orig_failure:
                category,owner='code','DEV'
            else:
                category,owner=recovery.classify(result.get('stderr','')+' '+result.get('stdout',''))
            _is_readonly_verifier = (
                bool(baseline_files)
                and not any(t.get('target_files') for t in lane['tasks'])
                and bool(lane.get('gate_tests'))
                and set(lane.get('gate_tests') or ()) <= set(baseline_files)
            )
            if not _is_readonly_verifier and lane['allowed_files'] and (category in ('code','transient') or (category=='test' and lane['gate_tests'])) and s['retry_count']<s['max_retries']:
                route='retry'
            else:
                route='takeover'
            from . import debug_agent
            err_parts = [result.get('stderr') or '', result.get('stdout') or '']
            if result.get('patch_error') and orig_failure:
                err_parts.extend([
                    '[保留的原始失败 stderr]\n' + str(orig_failure.get('stderr') or ''),
                    '[保留的原始失败 stdout]\n' + str(orig_failure.get('stdout') or ''),
                ])
            err_text = '\n'.join(p for p in err_parts if p).strip()
            is_approval_wait = ('高风险操作等待用户审批' in err_text) and not result.get('policy_violations')
            if (s.get('worker_result') or {}).get('status') == 'blocked':
                route = 'takeover'
            repeated = False
            signature = None
            limits = execution_limits.active.get()
            turbo = s["options"].get("turbo")
            if (limits or turbo) and (category in ("code", "test", "unknown")
                                      or (turbo and result.get("timed_out"))):
                signature = recovery.digest([lane['id'], err_text[:2000], diff])
                try:
                    if s['options'].get('turbo'):
                        from . import preflight
                        key_summary = (last_real_failure or orig_failure) if result.get('patch_error') and (last_real_failure or orig_failure) else result
                        signature = preflight.failure_key(sandbox.git("rev-parse", "HEAD"),
                                                          s["options"].get("acceptance_digest"), diff, key_summary)
                        last = next((e for e in reversed(recovery.history(self, rid))
                                     if e['lane'] == lane['id'] and e['kind'] in ('gate_failure','route','verified','takeover')), {})
                        recovery.record(self, rid, lane['id'], 'gate_failure', revision or '',
                                        dict(signature=signature))
                        if last.get('signature') == signature:
                            raise long_runs.Exhausted(dict(reason='repeated_error'))
                    if limits:
                        limits.reserve(('identical', lane['id'] + ':' + signature))
                except long_runs.Exhausted:
                    repeated = True
                    route = 'takeover'
                    result['reason_code'] = 'identical_failure_limit'
            prefer_patch = (route == 'retry' and category == 'code' and not s.get('retry_count')
                            and s['design']['target_stack'].get('backend') == 'fastapi')
            blocked_categories = {'contract','billing','quota','transient','review_transport','high_risk','workspace_changed'}
            if (not repeated and not prefer_patch and not s.get('worker_result') and not conflict
                    and category not in blocked_categories and not is_approval_wait
                    and int(after_debug) < debug_agent.max_rounds()
                    and debug_agent.should_auto_invoke(self, rid, lane['id'], category, lane['allowed_files'])):
                protected = sorted(
                    gates.frozen_paths(s['options'])
                    | set(lane.get('gate_tests', []))
                    | {p for t in lane.get('tasks', []) for p in (t.get('test_files') or [])}
                )
                dbg = debug_agent.run_debug_agent(
                    core=self,
                    run_id=rid,
                    workdir=sandbox.root,
                    stage='gate_node',
                    lane_id=lane['id'],
                    error_detail=err_text,
                    allowed_files=list(lane['allowed_files']),
                    protected_files=protected,
                    extra_context=dict(
                        retry_count=s['retry_count'],
                        max_retries=s['max_retries'],
                        category=category,
                        owner=owner,
                        policy_violations=result.get('policy_violations') or [],
                        original_failure=orig_failure or None,
                    ),
                    revision=revision or '',
                )
                result['debug_agent'] = dict(
                    status=dbg.get('status'),
                    fixed=dbg.get('fixed'),
                    modified_files=dbg.get('modified_files', []),
                    root_cause=dbg.get('root_cause', ''),
                    fix_summary=dbg.get('fix_summary', ''),
                    boundary_violation=dbg.get('boundary_violation', False),
                )
                if dbg.get('fixed'):
                    # Clear stale error and immediately recheck the exact edits before any generator overwrites them.
                    return self._gate(dict(s, error='', original_failure=orig_failure,
                                           last_real_failure=last_real_failure, patch_errors=patch_errors),
                                      after_debug=int(after_debug) + 1)
            diag_source = (last_real_failure or orig_failure) if result.get('patch_error') and (last_real_failure or orig_failure) else result
            result.update(route=route,category=category,owner=owner,
                          diagnostics=reflect(diag_source, [], project_policy=s['options'].get('project_policy'))['diagnostics'])
            recovery.record(self,rid,lane['id'],'route',revision or '',dict(
                owner=owner,category=category,route=route,signature=signature,diagnostics=result['diagnostics'],attempt=s['retry_count']+1,
                reason=(diag_source.get('stderr') or diag_source.get('stdout') or '')[-900:]))
        if status=='passed':
            if guarded and doc and s['options'].get('arbitration_enabled'):
                arbitration.observe(self,rid,lane['id'],s['options']['acceptance_digest'],'','',None)
            self._step(s,'commit','done',commit)
        if status != "passed" and (dispatch := rolling.active.get()):
            dispatch.drafts.reject(self, rid, lane["id"])
        self.emit(rid, 'diff.updated', dict(workstream_id=lane['id'], files_diff=diff))
        self.emit(rid, 'node.status', dict(node='gate_node', workstream_id=lane['id'], status=status, test_summary=result))
        output = dict(test_summary=result, files_diff=diff, status=status,
                      original_failure=orig_failure, last_real_failure=last_real_failure, patch_errors=patch_errors)
        if guarded and supervisor.mode(s['options']) != 'off':
            output['gate_base'] = sandbox.git('rev-parse','HEAD')
        return output

    def _reflect(self, s):
        count = s['retry_count'] + 1
        summary = dict(s.get('test_summary') or {})
        effective = summary
        if summary.get('patch_error') and (orig := (summary.get('last_real_failure') or summary.get('original_failure') or s.get('original_failure'))):
            effective = dict(orig)
            effective['stderr'] = (
                f"[局部补丁器未应用：{summary['patch_error']}]\n"
                f"[保留的原始测试失败]\n{orig.get('stderr') or ''}"
            ).strip()
        feedback = reflect(effective, s['constraints'], project_policy=s['options'].get('project_policy'))
        if summary.get('patch_error') and (orig := (summary.get('last_real_failure') or summary.get('original_failure') or s.get('original_failure'))):
            feedback['patch_error'] = summary['patch_error']
            feedback['original_failure'] = orig
        from .preflight import failure_key
        signature = failure_key(s['lane']['id'], s['options'].get('acceptance_digest'),
                                s.get('files_diff', []), effective)
        repeated = count > 1 and signature == s.get('failure_signature')
        feedback['rules_digest'] = s['options'].get('project_policy_digest')
        if repeated:
            feedback["repair_strategy"] = "trace_root_cause"
            feedback["instruction"] = ("同一份变更再次触发相同错误。沿失败断言或报错位置追踪调用链，"
                                       "更换修复方案，仅修改允许的实现文件，保留契约和测试断言。")
        self.emit(s['run_id'], 'retry.triggered', dict(workstream_id=s['lane']['id'], retry_count=count,
                                                      repeated=repeated, signature=signature))
        return dict(retry_count=count, feedback=feedback, failure_signature=signature)

    def _merge(self, s):
        root = self.workspace(s['run_id'])
        lanes = copy.deepcopy(s['lanes'])
        deps = self._deps(s)
        board = copy.deepcopy(s['blackboard'])
        merged_keys = {k for k, v in lanes.items() if v.get('status') == 'merged'}
        for key in merge_order(lanes):
            if lanes[key]['status'] == 'passed' and deps.get(key, set()) <= merged_keys:
                merge_parent = root.git('rev-parse','HEAD')
                incident.check_pause(self,s['run_id'])
                conflicts = root.merge(key)
                if conflicts:
                    # Sandbox.merge has already aborted. Never patch the clean main tree.
                    lanes[key].update(status='awaiting_approval', conflicts=conflicts)
                    self.emit(s['run_id'],'diagnosis.merge',dict(lane=key,action='human',count=len(conflicts)))
                    continue
                provenance.merged(self, s['run_id'], root, key, merge_parent)
                self.emit(s['run_id'],'lane.merged',dict(lane=key,status='merged'))
                lanes[key]['status'] = 'merged'
                lanes[key]['sandbox']['merge_status'] = 'merged'
                if supervisor.mode(s['options']) != 'off':
                    lanes[key]['merged_commit'] = root.git('rev-parse','HEAD')
                self._step(s,'merged','done',lane=key)
                merged_keys.add(key)
                if s['options'].get('collaboration_enabled'):
                    collaboration.merged(self,s,key,root.git('rev-parse','HEAD'))
        if dispatch := rolling.active.get():
            dispatch.drafts.confirm(self, s["run_id"], lanes)
        failed = any(v['status'] not in ('passed', 'merged', 'pending') for v in lanes.values())
        board['worktrees'] = {key: v.get('sandbox') for key,v in lanes.items()}
        board['test_metrics'] = {key: (v.get('tasks') or [{}])[0].get('test_summary') for key,v in lanes.items()}
        for key in lanes:
            if key in s.get('inflight', ()):
                continue
            worker = self.worker.get_state(self.config(s['run_id'], key)).values
            for item in worker.get('constraints', []):
                if item.get('verifier_repair') or item.get('scope')=='handoff' or item.get('scope','').startswith(('l2:','l3:','review:')):
                    continue
                if item not in board['active_constraints']:
                    board['active_constraints'].append(item)
        extra = {}
        from . import autonomy
        if failed and not s.get('inflight') and not autonomy.active(s):
            self.emit(s['run_id'], 'hitl.paused', dict(reason='门禁或合并未通过'))
        if not s.get('inflight') and (deferred := s['options'].get('deferred_ui')):
            from . import qa_incremental
            verify = qa_incremental.dependencies(s['plan'], deps, deferred)
            if qa_incremental.browser_ready(s['plan'], deps, verify, merged_keys):
                updated = copy.deepcopy(s['options'])
                try:
                    qa_incremental.finalize_ui(self, s, root, updated)
                    extra['options'] = updated
                except ValueError as exc:
                    if not autonomy.active(s):
                        raise
                    action = autonomy.repair(self,s,lanes,str(exc))
                    if not action:
                        raise
                    extra.update(action)
        monitoring = supervisor.mode(s['options']) != 'off'
        if s['options'].get('input_digest') or monitoring or autonomy.active(s):
            extra['main_commit'] = root.git('rev-parse','HEAD')
        if monitoring and not s.get('inflight'):
            extra['supervisor_budget'] = supervisor.budget()
            batch = dict(s, lanes=lanes, blackboard=board, **extra)
            decision = supervisor.observe(self,batch,self._deps(batch))
            lanes.update(decision.pop('lanes', {}))
            extra.update(decision)
        return dict(lanes=lanes, blackboard=board, **extra, status='awaiting_approval' if failed else 'running')

    def _regression(self, s):
        from .blueprint import compile_design
        from .runners import execute
        rid = s['run_id']
        root = self.workspace(rid)
        stage = long_runs.current(s)
        design, plan, options = long_runs.scope(s,compile_design(s['design'],s['plan']))
        errors = gates.inspect_files(root.root,design,options)
        if errors:
            raise ValueError('；'.join(errors))
        def cancelled():
            with self.db() as db:
                row = db.execute('SELECT requested FROM execution_pause WHERE run_id=?',(rid,)).fetchone()
            return bool(row and row[0])

        report = execute(root,design,plan,options,self.directory/'runtime'/rid,cancelled,
                         lambda phase,target:self.emit(rid,'runtime.'+phase,dict(target=target)))
        if cancelled():
            interrupt(dict(reason='暂停里程碑回归，恢复时重新准备环境'))
        row = long_runs.evidence(stage,report)
        if not report['passed']:
            report['route'] = row['route'] = long_runs.route_failure(report)
        self.emit(rid,'milestone.checked',row)
        if not report['passed']:
            return dict(status='awaiting_approval',report=report)
        return dict(status='running', regressions=[*s.get('regressions',[]),row])

    def _integrate(self, s):
        result = self._integration_report(s)
        result = integration_repair.retested(self, s, result)
        from . import autonomy
        if (result.get("status") == "failed" and autonomy.active(s)
                and not result.get("report",{}).get("reused_failure")):
            lanes = copy.deepcopy(s["lanes"])
            report = result["report"]
            issues = [v for v in report.get("acceptance",[]) if not v.get("passed")]
            failures = [v for v in report.get("smoke_scenarios",[]) if not v.get("passed")]
            update = autonomy.repair(self,dict(s,report=report),lanes,
                                     "integration: "+str(issues+failures)[:3000])
            if update:
                for w in s["plan"]["workstreams"]:
                    if all(not t.get("target_files") for t in s["plan"]["tasks"] if t["id"] in w["task_ids"]):
                        if w["id"] in lanes and lanes[w["id"]].get("sandbox",{}).get("isolation")!="base":
                            lanes[w["id"]]["status"] = "pending"
                return dict(update, lanes=lanes, status="running",report={})
        return result

    def _integration_report(self, s):
        opts = s['options']
        if not opts.get('turbo') or not opts.get('acceptance_digest') or opts.get('deferred_ui'):
            return self._fresh_integration(s)
        rid = s['run_id']
        root = self.workspace(rid)
        sha = root.git('rev-parse', 'HEAD')
        if is_workspace_dirty(root):
            return self._fresh_integration(s)
        key = 'failed-integration:' + recovery.digest([sha, s['design'], opts['acceptance_digest'],
            opts.get('baseline'), opts.get('project_policy'), opts.get('flow'), opts.get('timeout'),
            s['blackboard'].get('active_constraints')])
        with self.db() as db:
            row = db.execute('SELECT output FROM execution_outputs WHERE run_id=? AND key=?',
                             (rid, key)).fetchone()
        if row:
            self.emit(rid, 'integration.reused', dict(commit_sha=sha))
            return dict(status='failed', report=dict(json.loads(row[0]), reused_failure=True))
        result = self._fresh_integration(s)
        report = result['report']
        if (result['status'] == 'failed' and report.get('commit_sha') == sha
                and not is_workspace_dirty(root)
                and recovery.classify(str(report.get('test_summary', {}).get('stderr', '')))[0]
                    not in ('billing','quota','environment','transient','review_transport')):
            from .review_cache import save
            save(self, rid, key, report)
        return result

    def _fresh_integration(self, s):
        if s['options'].get('deferred_ui'):
            raise ValueError('前端验收仍在等待，禁止交付')
        started = time.monotonic()
        root = self.workspace(s['run_id'])
        if flow := s['options'].get('flow'):
            paths = s['options'].get('iteration',{}).get('delta',{}).get('files',[])
            run_route(self,s,'l1:integration',root,s['blackboard']['active_constraints'],paths)
            error = self._checks(s,root,flow['before_integration'],s['blackboard']['base_commit'])
            if error:
                return dict(status='failed',report=dict(passed=False,commit_sha=root.git('rev-parse','HEAD'),
                    test_summary=dict(exit_code=1,stdout='',stderr=error,passed=0),smoke_scenarios=[]))
        errors = gates.inspect_files(root.root, s['design'], s['options'])
        if errors:
            return dict(status='failed', report=dict(passed=False, commit_sha=root.git('rev-parse','HEAD'),
                        test_summary=dict(exit_code=1, stdout='', stderr='\n'.join(errors), passed=0),
                        smoke_scenarios=[], acceptance_digest=s['options']['acceptance_digest']))
        proofs=recovery.integration_evidence(self,s,root) if s['options'].get('recovery') else {}
        probe = qa_checks.checks.get(s['run_id'])
        acceptance = probe(root, s) if probe else []
        if s['design'].get('engineering_v2'):
            from .blueprint import compile_design
            from .runners import execute
            rid = s['run_id']

            def cancelled():
                with self.db() as db:
                    row = db.execute('SELECT requested FROM execution_pause WHERE run_id=?',(rid,)).fetchone()
                return bool(row and row[0])

            report = execute(root,s['design'],compile_design(s['design'],s['plan']),s['options'],
                             self.directory/'runtime'/rid,cancelled,
                             lambda phase,target:self.emit(rid,'runtime.'+phase,dict(target=target)))
            if cancelled():
                interrupt(dict(reason='已暂停并释放运行环境，继续时重新验证合并版本'))
            base = s['blackboard']['base_commit']
            report.update(acceptance=acceptance,base_commit=base,files_diff=root.diff(base),
                          diff=root.git('diff',base,'HEAD','--'),proofs=proofs)
            report['passed'] = report['passed'] and all(row['passed'] for row in acceptance)
            qa = reconcile(s.get('qa', []), report)
            if any(q.get('key') and q['status'] != 'verified' for q in qa):
                report['passed'] = False
            if s['options'].get('collaboration_enabled'):
                collaboration.integrate(self,s,report)
            if s['options'].get('recovery'):
                recovery.record(self,rid,'integration','integration',report['commit_sha'],
                                dict(passed=report['passed'],issues=[dict(id=q['id'],status=q['status']) for q in qa]))
            self.emit(rid,'integration.done',dict(passed=report['passed'],commit_sha=report['commit_sha']))
            extra = {}
            if not report['passed']:
                report['route'] = long_runs.route_failure(report)
            if report['passed'] and (stage := long_runs.current(s)):
                row = long_runs.evidence(stage,report)
                self.emit(rid,'milestone.checked',row)
                extra['regressions'] = [*s.get('regressions',[]),row]
            from .chat_guard import seal
            seal(self, s, report)
            return dict(report=report,qa=qa, **extra,
                        status='complete' if report['passed'] else 'failed')
        result = root.run(verification_command(s['design'], s['options']),
                          s['options']['timeout'], lambda kind, data: self.emit(s['run_id'], kind, data), measure_coverage=True)
        if s['options'].get('deferred_lane_tests'):
            recovery.verify_deferred_cases(self, s['run_id'], result)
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
            smoke = gates.scenario_results(s['options']['baseline'], tests)
            if not smoke:
                result['stderr'] = result.get('stderr', '') + ' 缺少冻结场景映射，请重新确认验收基线'
        elif result['exit_code'] == 0:
            # Prefer real passing pytest scenario cases when declarative smoke steps omit write payloads (json: null).
            passed_cases = [str(c) for c in (result.get('passed_cases') or [])]
            has_null_write_payload = any(
                str(step.get('method') or '').upper() in ('POST', 'PUT', 'PATCH')
                and step.get('json') is None and step.get('body') is None and step.get('request_body') is None
                for sc in s['design']['smoke_scenarios']
                for step in (sc.get('steps') or [])
            )
            matched_pytest_smoke = []
            if has_null_write_payload and passed_cases:
                import re as _re
                for sc in s['design']['smoke_scenarios']:
                    m = _re.search(r'(SCEN-\d+)', str(sc.get('name') or ''), _re.IGNORECASE)
                    if not m:
                        matched_pytest_smoke = []
                        break
                    token = m.group(1).lower().replace('-', '_')
                    hit = next((c for c in passed_cases if f'test_{token}' in c.lower()), None)
                    if not hit:
                        matched_pytest_smoke = []
                        break
                    matched_pytest_smoke.append(dict(name=sc['name'], passed=True, source='pytest', case=hit, steps=[]))
            if matched_pytest_smoke and len(matched_pytest_smoke) == len(s['design']['smoke_scenarios']):
                smoke = matched_pytest_smoke
            else:
                # Run imports and smoke requests in a separate subprocess, never in the API server.
                from .smoke_runner import run_smoke
                smoke = run_smoke(root, _smoke_plan(s), s['options']['timeout'])
        passed = result['exit_code'] == 0 and result['passed'] > 0 and bool(smoke) and all(x['passed'] for x in smoke)
        if s['design']['target_stack'].get('backend') == 'fastapi':
            expected = [sc['name'] for sc in s['design']['smoke_scenarios']]
            passed = passed and [sc['name'] for sc in smoke] == expected
        gate_options = s['options']
        backend = s['design']['target_stack'].get('backend', '').strip().lower()
        if backend.startswith(('fastapi；', 'fastapi;', 'fastapi ')):
            # Existing checkpoints can contain a descriptive backend value.
            gate_options = dict(gate_options, coverage_threshold=max(
                80, gate_options.get('coverage_threshold') or 0))
        passed = gates.assess(result, gate_options, final=True) and passed
        if s['options']['baseline']['files']:
            drift = gates.inspect_files(root.root, s['design'], s['options'], final=False)
            if drift:
                result.update(exit_code=1, stderr='\n'.join(drift))
                passed = False
        visual = None
        if s["options"].get("visual_review") and passed:
            from . import visual_review
            visual = visual_review.run(self,s,root)
            acceptance = [*acceptance, visual]
        passed = passed and all(row['passed'] for row in acceptance)
        report = dict(passed=passed, acceptance=acceptance, test_summary=result, smoke_scenarios=smoke,
                      acceptance_digest=s['options']['acceptance_digest'], baseline=s['options']['baseline'],
                      base_commit=s['blackboard']['base_commit'], commit_sha=root.git('rev-parse', 'HEAD'),
                      diff=root.git('diff', s['blackboard']['base_commit'], 'HEAD', '--'), files_diff=root.diff(s['blackboard']['base_commit']))
        if visual:
            report["visual_review"] = visual
        doc = (s['options'].get('project_policy') or {}).get('structured')
        if doc:
            from . import contract_gate as cg
            acceptance = list(acceptance) + cg.final_review(doc, root.root, report, self.provider)
            report['acceptance'] = acceptance
            passed = report['passed'] = passed and all(row['passed'] for row in acceptance)
        report['checks'] = gates.evidence(report, s['options'], time.monotonic() - started)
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
                if category in ('billing','quota','environment','contract','test','repair_exhausted'):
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
        from .chat_guard import seal
        seal(self, s, report)
        return dict(report=report, blackboard=board, qa=qa, status='complete' if passed else 'failed')

    def _after_integration(self, s):
        if s.get("status") == "running" and not s.get("report") and s["options"].get("auto_supervise"):
            return "dispatch"
        if (s.get('report') or {}).get('reused_failure'):
            return 'human'
        if s['status'] == 'complete':
            if integration_repair.enabled(s):
                report = s.get('report') or {}
                if (not report.get('passed') or report.get('acceptance_digest') != s['options'].get('acceptance_digest')
                        or report.get('commit_sha') != self.workspace(s['run_id']).git('rev-parse','HEAD')
                        or any(q.get('key') and q['status']!='verified' for q in s.get('qa',[]))):
                    return 'human'
            return END
        if long_runs.needs_patch(s):
            return 'milestone_repair'
        if integration_repair.enabled(s):
            return integration_repair.route(s)
        if (s.get('report') and s['design']['target_stack'].get('backend') in ('windows-desktop','fastapi')
                and (s['options'].get('recovery') or qa_checks.rounds(s.get('qa',[])) < min(s['options'].get('qa_budget',0),3))
                and any(q['status']=='open' for q in s.get('qa',[]))):
            return 'qa_rework'
        return 'human'

    def _qa_rework(self, s):
        if integration_repair.enabled(s):
            return integration_repair.execute(self,s,'qa_rework')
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
            protected.update(gates.frozen_paths(s['options']))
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
            diagnosis = diagnostics.diagnose("integration", evidence, self.provider)
            self.emit(rid, "debug_agent.done", dict(stage="integration", diagnosis=diagnosis))
            edits, note = propose_patch(self.provider, root, s['design'], allowed,
                dict(failure=issue, debug_feedback=diagnosis, previous=[q.get('summary') for q in qa], constraints=s['blackboard']['active_constraints']),
                lambda usage: self.emit(rid, 'model.usage', dict(node='qa_rework',usage=usage)))
            recovery.approve_patch(self,s,root,allowed,edits,[issue])
            if root.git('rev-parse','HEAD') != report['commit_sha'] or root.git('status','--porcelain'):
                raise ValueError('工作区已变化，拒绝写入过期补丁')
            files=apply_edits(root,allowed,edits)
            root.git('add', '--', *files)
            root.git('commit', '-m', 'Fix integration '+issue['id'], '--', *files)
            issue.update(files=files, summary=note, commit=root.git('rev-parse','HEAD'), status='retesting')
        except Exception as exc:
            from . import debug_agent
            fixed_by_dbg = False
            try:
                allowed_dbg = locals().get('allowed') or []
                protected_dbg = sorted(set(locals().get('protected') or ()) | gates.frozen_paths(s['options']))
                if (root.git('rev-parse','HEAD') != report['commit_sha'] or root.git('status','--porcelain')):
                    allowed_dbg = []
                if allowed_dbg and debug_agent.should_auto_invoke(self, rid, issue.get('lane') or 'integration', 'code', allowed_dbg):
                    dbg = debug_agent.run_debug_agent(
                        core=self,
                        run_id=rid,
                        workdir=root.root,
                        stage='qa_rework',
                        lane_id=issue.get('lane') or 'integration',
                        error_detail=f"集成返工失败：{exc}\n\n原始集成缺陷证据：\n{evidence}",
                        allowed_files=allowed_dbg,
                        protected_files=protected_dbg,
                        extra_context={'issue_id': issue.get('id'), 'previous_error': str(exc)[:500]},
                    )
                    if dbg.get('fixed') and dbg.get('modified_files'):
                        root.git('add', '--', *dbg['modified_files'])
                        root.git('commit', '-m', 'DebugAgent fix integration ' + str(issue.get('id', '')), '--', *dbg['modified_files'])
                        issue.update(
                            files=dbg['modified_files'],
                            summary=(dbg.get('fix_summary') or dbg.get('root_cause') or 'DebugAgent 自动修复')[:800],
                            commit=root.git('rev-parse', 'HEAD'),
                            status='retesting',
                        )
                        fixed_by_dbg = True
            except Exception:
                pass
            if not fixed_by_dbg:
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

    def hitl(self, rid, task_id, file_path='', edited_code=None, comment='', line_number=1, recheck=False, checkpoint=None, arbitration_body=None, actor='human'):
        with self.guard:
            lock = self.locks.setdefault(rid, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ValueError('运行中不能修改文件，请等待门禁暂停')
        try:
            state = self.read(rid)
            from . import arbitration
            if arbitration_body:
                for event in state.get('recovery_log', []):
                    if (event['kind']=='arbitration_decision' and event['lane']==arbitration_body.get('lane')
                            and event['conflict_id']==arbitration_body.get('conflict_id')
                            and event['acceptance_digest']==arbitration_body.get('acceptance_digest')):
                        return dict(status='already_decided', decision=event)
            if edited_code is not None and file_path in state["options"].get("baseline", {}).get("files", {}):
                raise ValueError("已冻结的契约和独立 QA 文件必须通过新版本修改")
            if state['options'].get('recovery') and checkpoint:
                if any(x['kind']=='takeover' and x['revision']==checkpoint and x['task']==task_id for x in state['recovery_log']):
                    raise ValueError('该操作已提交，请刷新')
            if checkpoint and checkpoint!=state.get('checkpoint_id'):
                raise ValueError('检查点已变化，请刷新')
            has_awaiting_lane = any(
                isinstance(v, dict) and v.get('status') == 'awaiting_approval'
                for v in (state.get('lanes') or {}).values()
            )
            if state.get('status') not in ('awaiting_approval', 'paused') and not (
                state.get('status') == 'failed' and has_awaiting_lane
            ):
                raise ValueError('只有等待人工处理或已暂停的执行才能修改')
            lane = next((w for w in state['plan']['workstreams'] if task_id in w['task_ids']), None)
            if not lane or state['lanes'].get(lane['id'], {}).get('sandbox', {}).get('isolation') == 'base':
                raise ValueError('任务不存在或属于冻结基座')
            opened = arbitration.pending(state.get('recovery_log', []), lane['id'])
            if opened or arbitration_body:
                if not arbitration_body or arbitration_body.get('lane')!=lane['id'] or not recheck or edited_code is not None:
                    raise ValueError('请先处理契约冲突')
                box = self.workspace(rid).worktree(lane['id'])
                arbitration.validate(state, opened, arbitration_body, arbitration.source_revision(box))
                if arbitration_body['action']=='request_baseline_revision':
                    return dict(status='revision_requested',
                                decision=arbitration.save(self,rid,opened,arbitration_body))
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
                sandbox.write_files([dict(path=file_path, content=edited_code)], worker['lane']['allowed_files'], source='human', task=task_id)
            constraint = dict(task_id=task_id, file_path=file_path, line_number=line_number, comment=comment)
            comments = worker.get('constraints', []) + ([constraint] if comment else [])
            if actor == "superagent" and comment.startswith("SuperAgent verifier traceback"):
                constraint["verifier_repair"] = True
            # Keep the parent interrupt checkpoint intact; update only this worker.
            # The merge node incorporates persisted human constraints after resume.
            self.worker.update_state(cfg, dict(options=state['options'], constraints=comments, feedback=reflect(worker.get('test_summary', {}), comments, project_policy=state['options'].get('project_policy')), retry_count=0,
                                               error='', status='awaiting_approval'), as_node='generator_node' if edited_code is not None or recheck or actor == 'superagent' else 'reflection_node')
            with self.db() as db:
                row = db.execute('SELECT lane_id FROM execution_hitl_pending WHERE run_id=?', (rid,)).fetchone()
                ids = _pending_lanes(row[0]) if row else []
                if lane['id'] not in ids:
                    ids.append(lane['id'])
                db.execute('INSERT OR REPLACE INTO execution_hitl_pending VALUES (?,?)', (rid, json.dumps(ids)))
            if state['options'].get('recovery'):
                recovery.record(self,rid,lane['id'],'takeover',state['checkpoint_id'],dict(
                    task=task_id,file=file_path,edited=edited_code is not None,comment=comment[:600],recheck=recheck,actor=actor))
            if arbitration_body:
                arbitration.save(self,rid,opened,arbitration_body)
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
