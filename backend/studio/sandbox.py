"""Local generated-project workspaces. Worktrees isolate files, not OS privileges."""
from __future__ import annotations
import io
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile


def safe_name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError("非法运行或工作包编号")
    return value


def resolve_file(root, raw):
    if not isinstance(raw, str) or not raw or '\\' in raw or ':' in raw or PureWindowsPath(raw).is_absolute():
        raise ValueError("只能使用相对 POSIX 文件路径")
    parts = raw.split('/')
    if any(p.lower() in ('', '.', '..', '.git', '.worktrees', '.venv', '.execution-metrics') or p.lower().startswith('.env')
           or p != p.rstrip(' .') or p.startswith('-') or re.match(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)', p) for p in parts):
        raise ValueError("禁止越界或修改仓库/环境元数据")
    root = Path(root).resolve()
    path = root.joinpath(*parts)
    for parent in (path, *path.parents):
        if parent == root:
            break
        if parent.is_symlink() or parent.is_junction():
            raise ValueError("禁止通过符号链接或 junction 访问文件")
    path.resolve().relative_to(root)
    return path


def kill_tree(proc):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True, timeout=10)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def clean_env():
    keys = ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'COMSPEC', 'PATHEXT', 'LANG')
    return {**{k: os.environ[k] for k in keys if k in os.environ},
            'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1',
            'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'GIT_TERMINAL_PROMPT': '0'}


def command_args(command, preview=False):
    if not isinstance(command, str) or any(c in command for c in ('\n', '\r', '&', '|', ';', '`', '$', '<', '>')):
        raise ValueError("命令含不允许的 Shell 字符")
    args = shlex.split(command)
    prefixes = [('python', '-m', 'pytest'), ('python', '-m', 'ruff'), ('ruff', 'check')]
    if preview:
        prefixes = [('uvicorn',), ('python', '-m', 'uvicorn')]
    if not any(tuple(args[:len(p)]) == p for p in prefixes):
        raise ValueError("命令不在允许列表（pytest / ruff；预览仅 uvicorn）")
    if preview:
        tail = args[3:] if args[:3] == ['python','-m','uvicorn'] else args[1:]
        if len(tail) != 5 or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_]\w*',tail[0]) or tail[1:3] != ['--host','127.0.0.1'] or tail[3] != '--port' or not tail[4].isdigit():
            raise ValueError('预览只允许模块入口、--host 127.0.0.1 和 --port 随机端口')
    else:
        tail = args[3:] if args[0] == 'python' else args[2:]
        if args[:3] == ['python','-m','ruff']:
            if not tail or tail[0] != 'check':
                raise ValueError('ruff 只允许 check')
            tail = tail[1:]
        flags = {'-q','-v','-vv','-x','--disable-warnings','--no-header','--no-summary','--tb=short','--tb=long',
                 '--color=yes','--color=no','--maxfail=1','--output-format=concise'}
        for arg in tail:
            if arg in flags:
                continue
            if arg.startswith('-') or ':' in arg or '\\' in arg or arg.startswith('/') or any(p == '..' for p in arg.split('/')):
                raise ValueError('不允许的门禁选项或越界路径：'+arg)
            if not re.fullmatch(r'[A-Za-z0-9_./-]+',arg):
                raise ValueError('非法门禁参数：'+arg)
    if args[0] == 'python':
        args[0] = sys.executable
    elif args[0] in ('ruff', 'uvicorn'):
        args = [sys.executable, '-m', *args]
    return args


class Sandbox:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def git(self, *args, cwd=None, check=True, strip=True):
        cwd = Path(cwd or self.root).resolve()
        cwd.relative_to(self.root)
        result = subprocess.run(['git', '-c', 'user.name=SE Execution', '-c', 'user.email=execution@localhost',
                                 '-c', 'core.hooksPath=' + os.devnull, *args], cwd=cwd,
                                env=clean_env(), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        if check and result.returncode:
            raise RuntimeError(result.stderr or result.stdout)
        return result.stdout.strip() if strip else result.stdout

    def initialize(self):
        if not (self.root / '.git').exists():
            self.git('init', '-b', 'main')
            (self.root / '.gitignore').write_text('.worktrees/\n__pycache__/\n.pytest_cache/\n*.sqlite3\n*.db\n.preview.log\n.execution-metrics/\n', encoding='utf8')
        exclude = self.root / '.git/info/exclude'
        existing = exclude.read_text(encoding='utf8') if exclude.exists() else ''
        if '.execution-metrics/' not in existing:
            exclude.parent.mkdir(parents=True,exist_ok=True)
            exclude.write_text(existing+'\n.execution-metrics/\n',encoding='utf8')

    def write_files(self, files, allowed):
        if not files or len(files) > 80:
            raise ValueError("files 必须包含 1–80 个文件")
        prepared, seen = [], set()
        for item in files:
            name, content = item['path'], item['content']
            if name not in allowed or name in seen or not isinstance(content, str) or len(content.encode('utf8')) > 200000:
                raise ValueError(f"文件不在任务允许范围、重复或过大：{name}")
            prepared.append((resolve_file(self.root, name), content))
            seen.add(name)
        for path, content in prepared:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf8')

    def commit(self, message):
        self.git('add', '--all')
        self.git('commit', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def worktree(self, lane):
        safe_name(lane)
        target = self.root / '.worktrees' / lane
        if not target.exists():
            self.git('worktree', 'add', '-b', f'feat/{lane}', str(target), 'main')
        return Sandbox(target)

    def remove_worktree(self, lane):
        target = (self.root / '.worktrees' / safe_name(lane)).resolve()
        target.relative_to(self.root / '.worktrees')
        self.git('worktree', 'remove', '--force', str(target))
        self.git('branch', '-D', f'feat/{lane}')

    def merge(self, lane):
        lane = safe_name(lane)
        try:
            self.git('merge', '--no-ff', '--no-edit', f'feat/{lane}')
            return []
        except RuntimeError:
            conflicts = self.git('diff', '--name-only', '--diff-filter=U').splitlines()
            self.git('merge', '--abort', check=False)
            if not conflicts:
                raise
            return conflicts

    def diff(self, base='HEAD'):
        names = set(self.git('diff', '--name-only', base, '--').splitlines())
        names.update(self.git('ls-files', '--others', '--exclude-standard').splitlines())
        result = []
        for name in sorted(names):
            path = resolve_file(self.root, name)
            old = self.git('show', f'{base}:{name}', check=False, strip=False)
            new = path.read_text(encoding='utf8', errors='replace') if path.is_file() else ''
            tracked = bool(self.git('ls-tree', '--name-only', base, '--', name))
            result.append(dict(file_path=name, status='deleted' if not path.exists() else 'modified' if tracked else 'added',
                               before_lines=old.splitlines(), after_lines=new.splitlines()))
        return result

    def run(self, command, timeout=60, emit=lambda *_: None, measure_coverage=False, coverage_files=None):
        args = command_args(command)
        metrics = self.root / '.execution-metrics'
        if measure_coverage:
            if args[1:3] != ['-m','pytest']:
                raise ValueError('覆盖率门禁只支持 python -m pytest')
            metrics.mkdir(exist_ok=True)
            if metrics.is_symlink() or metrics.is_junction():
                raise ValueError('指标目录不能是符号链接')
            for name in coverage_files or []:
                resolve_file(self.root, name)
            args = [args[0], '-m','coverage','run','--rcfile='+os.devnull,'--branch',
                    '--data-file='+str(metrics/'coverage'),
                    '--include='+','.join(coverage_files or ['app/*']), '-m','pytest', *args[3:]]
        proc = subprocess.Popen(args, cwd=self.root, env=clean_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=os.name != 'nt', creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
        chunks = queue.Queue()
        def reader(stream, label):
            for chunk in iter(lambda: stream.read1(4096), b''):
                chunks.put((label, chunk.decode('utf8', errors='replace')))
            stream.close()
        readers = [threading.Thread(target=reader, args=(stream, label), daemon=True) for stream, label in ((proc.stdout, 'stdout'), (proc.stderr, 'stderr'))]
        for thread in readers:
            thread.start()
        started, output, size, timed_out = time.monotonic(), {'stdout': '', 'stderr': ''}, 0, False
        while proc.poll() is None or any(t.is_alive() for t in readers) or not chunks.empty():
            if time.monotonic() - started > timeout:
                timed_out = True
                kill_tree(proc)
                break
            try:
                label, text = chunks.get(timeout=.05)
            except queue.Empty:
                continue
            if size < 500000:
                text = text[:500000-size]
                size += len(text)
                output[label] += text
                emit('terminal.chunk', dict(stream=label, text=text))
        proc.wait(timeout=10)
        for thread in readers:
            thread.join(timeout=1)
        while not chunks.empty() and size < 500000:
            label, text = chunks.get_nowait()
            text = text[:500000-size]
            size += len(text)
            output[label] += text
            emit('terminal.chunk', dict(stream=label, text=text))
        text = re.sub(r'\x1b\[[0-9;]*m', '', output['stdout'] + output['stderr'])
        def count(word):
            matches = re.findall(r'(\d+) ' + word, text)
            return int(matches[-1]) if matches else 0
        cov = re.search(r'TOTAL\s+.*?([\d.]+)%', text)
        coverage_value = float(cov[1]) if cov else None
        coverage_error = None
        if measure_coverage and not timed_out:
            report = subprocess.run([sys.executable,'-m','coverage','json','--rcfile='+os.devnull,
                                     '--data-file='+str(metrics/'coverage'),'-o',str(metrics/'coverage.json')],
                                    cwd=self.root, env=clean_env(), capture_output=True, timeout=15)
            if report.returncode == 0:
                data=json.loads((metrics/'coverage.json').read_text(encoding='utf8'))
                coverage_value = data['totals']['percent_covered']
            else:
                coverage_error = report.stderr.decode('utf8', errors='replace')[-2000:]
        return dict(**output, exit_code=proc.returncode, timed_out=timed_out, passed=count('passed'), failed=count('failed'),
                    coverage=coverage_value, coverage_error=coverage_error,
                    coverage_source='coverage.py' if measure_coverage and coverage_value is not None else None)

    def archive(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in self.git('ls-files').splitlines():
                path = resolve_file(self.root, name)
                if path.is_file():
                    archive.write(path, name)
        return buf.getvalue()


class PreviewManager:
    def __init__(self):
        self.processes = {}
        self.lock = threading.Lock()

    def start(self, run_id, sandbox, command):
        with self.lock:
            self.stop(run_id)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            args = command_args(command.replace('{port}', str(port)), preview=True)
            if '--host' not in args or args[args.index('--host')+1] != '127.0.0.1' or '--reload' in args or '--workers' in args:
                raise ValueError("预览必须绑定 127.0.0.1，禁止 reload/workers")
            if '--port' not in args or args[args.index('--port')+1] != str(port):
                raise ValueError("预览启动命令必须使用 {port} 占位符")
            log = open(sandbox.root / '.preview.log', 'ab')
            proc = subprocess.Popen(args, cwd=sandbox.root, env=clean_env(), stdout=log, stderr=log,
                                    start_new_session=os.name != 'nt', creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
            log.close()
            self.processes[run_id] = proc
            url = f'http://127.0.0.1:{port}'
            for _ in range(80):
                if proc.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(url+'/health', timeout=.3) as response:
                        if response.status == 200:
                            return dict(url=url, port=port, status='running', health_ok=True)
                except (OSError, TimeoutError):
                    time.sleep(.1)
            self.stop(run_id)
            raise RuntimeError('预览启动失败或 /health 未返回 200；查看 .preview.log')

    def stop(self, run_id):
        proc = self.processes.pop(run_id, None)
        if proc:
            kill_tree(proc)
        return dict(status='stopped')

    def close(self):
        for run_id in list(self.processes):
            self.stop(run_id)
