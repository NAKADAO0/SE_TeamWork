"""Durable guard for chat runs only. Git and process waits never hold a DB transaction."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import threading
from uuid import uuid4

from fastapi import HTTPException

POLICY = 'chat-local-v1'
_lock = threading.RLock()
_processes = {}


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def studio_hash(state):
    return digest({k: state.get(k) for k in ('source', 'spec', 'plan_ref', 'detailed_design',
                  'project_rules', 'orchestration_config', 'project_template', 'flow_config')})


def for_run(engine, rid):
    with engine.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_runs'").fetchone():
            return None
        if db.execute('SELECT 1 FROM chat_runs WHERE rid=?', (rid,)).fetchone():
            return Guard(engine, rid)


def enable(engine, rid, studio_state=None):
    with engine.db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS chat_runs(
              rid TEXT PRIMARY KEY, inputs TEXT, cancelled INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS chat_git(
              id INTEGER PRIMARY KEY, rid TEXT, lane TEXT, kind TEXT, intent TEXT, status TEXT, head TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS chat_one_mutation ON chat_git(rid,lane)
              WHERE status IN ('pending','needs_reconciliation');
            CREATE TABLE IF NOT EXISTS chat_evidence(
              id TEXT PRIMARY KEY, rid TEXT, signature TEXT, status TEXT);
            CREATE INDEX IF NOT EXISTS chat_latest ON chat_evidence(rid);
            CREATE TABLE IF NOT EXISTS chat_tools(rid TEXT, action TEXT, allowed INTEGER);
            CREATE INDEX IF NOT EXISTS chat_tools_run ON chat_tools(rid);
        """)
        inputs = studio_hash(studio_state) if studio_state is not None else None
        db.execute("""INSERT INTO chat_runs(rid,inputs) VALUES(?,?)
                   ON CONFLICT(rid) DO UPDATE SET cancelled=0,inputs=COALESCE(excluded.inputs,inputs)""",
                   (rid, inputs))
    guard = Guard(engine, rid)
    guard.reconcile()
    return guard


def cancel(engine, rid):
    guard = for_run(engine, rid)
    if not guard:
        return
    with _lock, engine.db() as db:
        db.execute('UPDATE chat_runs SET cancelled=1 WHERE rid=?', (rid,))
        active = list(_processes.get(guard.key, ()))
    from .sandbox import kill_tree
    for proc in active:
        if proc.poll() is None:
            kill_tree(proc)


def event(db, rid, kind, payload):
    db.execute("""INSERT INTO execution_events(run_id,type,body,created_at)
               VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
               (rid, kind, json.dumps(payload)))


class Guard:
    def __init__(self, engine, rid):
        self.engine, self.rid = engine, rid
        self.key = (str(engine.directory), rid)

    def authorize(self, action, allowed):
        with self.engine.db() as db:
            db.execute('INSERT INTO chat_tools VALUES(?,?,?)', (self.rid, action, int(allowed)))
            if not allowed:
                event(db, self.rid, 'tool.denied', dict(action=action, policy=POLICY))
        if not allowed:
            raise ValueError('会话工具权限拒绝：' + action)

    def check_path(self, root, name, allowed):
        from .sandbox import resolve_file
        try:
            target = resolve_file(root, name)
            parts = name.casefold().split('/')
            valid = (name in allowed and not set(parts).intersection({
                '.ssh', '.aws', '.azure', '.kube', '.github', '.studio-delivery', '.gitmodules',
                '.gitconfig', '.npmrc', '.netrc', 'credentials', 'id_rsa', 'id_ed25519',
            }) and not parts[-1].endswith(('.pem', '.key', '.pfx', '.p12', '.jks'))
                     and not (target.exists() and target.stat().st_nlink > 1))
        except (OSError, ValueError):
            valid = False
        self.authorize('write', valid)

    def spawn(self, *args, **kwargs):
        with _lock:
            with self.engine.db() as db:
                if db.execute('SELECT cancelled FROM chat_runs WHERE rid=?', (self.rid,)).fetchone()[0]:
                    raise ValueError('会话执行已取消')
            kwargs.setdefault('start_new_session', os.name != 'nt')
            proc = subprocess.Popen(*args, **kwargs)
            _processes.setdefault(self.key, set()).add(proc)
        return proc

    def done(self, proc):
        with _lock:
            group = _processes.get(self.key)
            if group:
                group.discard(proc)
                if not group:
                    _processes.pop(self.key, None)

    def run(self, argv, *, timeout, capture_output=True, check=False, **kwargs):
        from .sandbox import kill_tree
        if capture_output:
            kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc = self.spawn(argv, **kwargs)
        try:
            out, err = proc.communicate(timeout=timeout)
            result = subprocess.CompletedProcess(argv, proc.returncode, out, err)
            if check:
                result.check_returncode()
            return result
        except BaseException:
            kill_tree(proc)
            proc.communicate()
            raise
        finally:
            self.done(proc)

    @staticmethod
    def _unstaged_snapshot(git):
        status = git('status', '--porcelain=v1', '-z', strip=False)
        rows = status.rstrip('\0').split('\0')
        if not status or any(not row.startswith((' M ', '?? ')) for row in rows):
            return None
        snapshot = [status, git('diff', '--binary', '--no-ext-diff', 'HEAD', strip=False)]
        untracked = [row[3:] for row in rows if row.startswith('?? ')]
        if untracked:
            paths = git('ls-files', '--others', '--exclude-standard', '-z', strip=False)
            snapshot.append([(p, git('hash-object', '--no-filters', '--', p))
                             for p in paths.rstrip('\0').split('\0') if p])
        return digest(snapshot)

    def begin(self, box, args):
        git = box._git
        lane = box.root.relative_to(self.engine.directory_for(self.rid)).as_posix()
        kind = args[0]
        head = git('rev-parse', '--verify', 'HEAD', check=False) if (box.root / '.git').exists() else ''
        branch = git('symbolic-ref', '--short', 'HEAD') if head else 'main'
        intent = dict(before=head, branch=branch, parents=[head] if head else [], tree=None)
        if kind == 'commit':
            intent.update(tree=git('write-tree'), message=digest(args[args.index('-m')+1]))
            for path in git('diff', '--cached', '--name-only', '-z', strip=False).split('\0'):
                if path:
                    self.check_path(box.root, path, [path])
        elif kind == 'checkout':
            intent.update(target=git('rev-parse', args[-1] + '^{commit}'))
        elif kind == 'merge':
            target = git('rev-parse', args[-1] + '^{commit}')
            base = git('merge-base', head, target)
            if target == base:
                intent['target'] = head
            elif head == base and '--no-ff' not in args:
                intent['target'] = target
            else:
                intent['parents'].append(target)
                intent['tree'] = git('merge-tree', '--write-tree', head, target, check=False).splitlines()[0]
            if intent.get('target') and not git('rev-parse', '--verify', 'MERGE_HEAD', check=False):
                if snapshot := self._unstaged_snapshot(git):
                    intent['unstaged_snapshot'] = snapshot
        with self.engine.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if kind == 'commit' and head:
                previous = db.execute("""SELECT intent FROM chat_git WHERE rid=? AND lane=? AND head=?
                             AND kind='commit' AND status='applied' ORDER BY id DESC LIMIT 1""",
                             (self.rid, lane, head)).fetchone()
                if previous:
                    old = json.loads(previous[0])
                    if old['tree'] == intent['tree'] and old['message'] == intent['message']:
                        return None
            try:
                op = db.execute("""INSERT INTO chat_git(rid,lane,kind,intent,status)
                          VALUES(?,?,?,?,'pending')""", (self.rid, lane, kind, json.dumps(intent))).lastrowid
            except sqlite3.IntegrityError as exc:
                raise ValueError('工作树已有未完成的 Git 操作') from exc
            event(db, self.rid, 'mutation.started', dict(op_id=op, kind=kind, lane=lane))
        return op

    def finish(self, box, op, *, reconcile=False):
        with self.engine.db() as db:
            row = db.execute("SELECT kind,intent,status FROM chat_git WHERE id=? AND rid=?",
                             (op, self.rid)).fetchone()
        if not row or row[2] not in ('pending', 'needs_reconciliation'):
            return
        kind, raw, previous_status = row
        intent = json.loads(raw)
        if previous_status == 'needs_reconciliation' and (
            not reconcile or kind != 'merge' or not intent.get('target')
        ):
            raise ValueError('存在未对账 Git 操作，请人工核对')
        git = box._git
        exists = (box.root / '.git').exists()
        head = git('rev-parse', '--verify', 'HEAD', check=False) if exists else ''
        status = 'needs_reconciliation'
        if kind == 'init' and not head:
            status = 'applied' if exists else 'not_applied'
        elif exists and git('symbolic-ref', '--short', 'HEAD', check=False) == intent['branch']:
            settled = not git('rev-parse', '--verify', 'MERGE_HEAD', check=False)
            clean = settled and not git('status', '--porcelain')
            snapshot = intent.get('unstaged_snapshot')
            preserved = bool(settled and snapshot and snapshot == self._unstaged_snapshot(git))
            if (clean or preserved) and head and (head == intent.get('target') or (
                    intent['tree'] == git('rev-parse', 'HEAD^{tree}')
                    and intent['parents'] == git('show','-s','--format=%P','HEAD').split()
                    and (kind != 'commit' or digest(git('show','-s','--format=%s','HEAD')) == intent['message']))):
                status = 'applied'
            elif head == intent['before'] and (clean or preserved or (
                    kind == 'commit' and git('write-tree') == intent['tree']
                    and not git('diff', '--name-only') and not git('ls-files','--others','--exclude-standard'))):
                status = 'not_applied'
        with self.engine.db() as db:
            changed = status != previous_status and db.execute(
                "UPDATE chat_git SET status=?,head=? WHERE id=? AND rid=? AND status=?",
                (status, head, op, self.rid, previous_status),
            ).rowcount
            if changed:
                event(db, self.rid, 'mutation.' + status, dict(op_id=op, head=head))
                if status != 'not_applied':
                    db.execute("UPDATE chat_evidence SET status='stale' WHERE rid=?", (self.rid,))
        if status == 'needs_reconciliation':
            raise ValueError('Git 操作与预期不符，请人工核对仓库')

    def reconcile(self):
        from .sandbox import Sandbox
        with self.engine.db() as db:
            rows = db.execute("""SELECT id,lane,status FROM chat_git WHERE rid=?
                               AND status IN ('pending','needs_reconciliation')""", (self.rid,)).fetchall()
        for op, lane, status in rows:
            path = self.engine.directory_for(self.rid) / lane
            if not path.is_dir() or path.resolve() != path:
                raise ValueError('存在未对账 Git 操作，请人工核对')
            self.finish(Sandbox(path, guard=self), op, reconcile=True)


def signature(engine, rid, state, report, inputs):
    from .acceptance import valid_evidence
    from .sandbox import resolve_file
    box = engine.workspace(rid)
    head = report.get('commit_sha')
    opts = state.get('options', {})
    from .contract_gate import verified
    doc = (opts.get("project_policy") or {}).get("structured")
    if doc and not verified(doc, report):
        raise ValueError("缺少与当前提交一致的逐条验收证据")
    if (not head or not report.get('passed') or box.git('rev-parse', 'HEAD') != head
            or box.git('status', '--porcelain') or not valid_evidence(report, head, opts.get('acceptance_digest'))):
        raise ValueError('候选版本或验收记录不完整')
    files = {}
    for name in box.git('ls-files', '-z', strip=False).split('\0'):
        if name:
            path = resolve_file(box.root, name)
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest(dict(run_id=rid, inputs=inputs, design=state['design'], plan=state['plan'],
                       options=opts, policy=POLICY, source=files, evidence=report))


def seal(engine, state, report):
    rid = state['run_id']
    if not for_run(engine, rid) or not report.get('passed'):
        return
    with engine.db() as db:
        inputs = db.execute('SELECT inputs FROM chat_runs WHERE rid=?', (rid,)).fetchone()[0]
    eid = uuid4().hex
    report['evidence_id'] = eid
    value = signature(engine, rid, state, report, inputs)
    with engine.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if pending(db, rid):
            raise ValueError('存在未对账操作')
        db.execute("UPDATE chat_evidence SET status='stale' WHERE rid=?", (rid,))
        db.execute("INSERT INTO chat_evidence VALUES(?,?,?,'verified')", (eid, rid, value))
        event(db, rid, 'evidence.verified', dict(evidence_id=eid, commit=report['commit_sha']))


def pending(db, rid):
    return db.execute("""SELECT count(*) FROM chat_git WHERE rid=? AND status IN
                         ('pending','needs_reconciliation')""", (rid,)).fetchone()[0]


def require(engine, rid, execution, studio_state=None):
    if not for_run(engine, rid):
        return
    if studio_state is None and getattr(engine, 'chat_store', None) is not None:
        from . import storage
        studio_state = storage.read(engine.chat_store, rid)
    report = execution.get('report') or {}
    with engine.db() as db:
        row = db.execute("""SELECT e.signature,r.inputs FROM chat_evidence e
                           JOIN chat_runs r ON e.rid=r.rid WHERE e.rid=? AND e.id=?
                           AND e.status='verified' AND r.cancelled=0""",
                         (rid, report.get('evidence_id'))).fetchone()
    try:
        if row and execution.get('status') == 'complete':
            inputs = studio_hash(studio_state) if studio_state is not None and row[1] else row[1]
            if signature(engine, rid, execution, report, inputs) == row[0]:
                with engine.db() as db:
                    if not pending(db, rid) and db.execute(
                            "SELECT 1 FROM chat_evidence WHERE id=? AND status='verified'",
                            (report['evidence_id'],)).fetchone():
                        return
    except (ValueError, KeyError, OSError, RuntimeError, TypeError, subprocess.SubprocessError):
        pass
    raise HTTPException(409, '验收证据缺失、已过期或存在未对账 Git 操作，请重新验证')


def summary(engine, rid):
    if not for_run(engine, rid):
        return dict(status='unverified', pending=0, policy=None, tools={}, evidence_id=None)
    with engine.db() as db:
        row = db.execute('SELECT id,status FROM chat_evidence WHERE rid=? ORDER BY rowid DESC LIMIT 1',
                         (rid,)).fetchone()
        counts = dict(db.execute('SELECT allowed,count(*) FROM chat_tools WHERE rid=? GROUP BY allowed', (rid,)))
        count = pending(db, rid)
    status = row[1] if row else 'unverified'
    if status == 'verified':
        try:
            require(engine, rid, engine.read(rid))
        except HTTPException:
            status = 'stale'
    return dict(status=status, pending=count, policy=POLICY, evidence_id=row[0] if row else None,
                tools=dict(allowed=counts.get(1, 0), denied=counts.get(0, 0)))
