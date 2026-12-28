"""Local generated-project workspaces. Worktrees isolate files, not OS privileges."""
from __future__ import annotations
import base64
import io
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shutil
import shlex
import signal
import socket
import subprocess
import secrets
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile


# Preview servers bind 127.0.0.1; proxy settings (HTTP(S)_PROXY/NO_PROXY) must
# never be applied to these local health checks.
_PREVIEW_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def safe_name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise ValueError("非法运行或工作包编号")
    return value


_COV_VALUE_FLAGS = {'--cov', '--cov-report', '--cov-fail-under', '--cov-config', '--cov-context'}


def _strip_cov_tokens(tokens: list[str]) -> list[str]:
    kept: list[str] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            if not tok.startswith('-'):
                continue
        if tok == '--no-cov' or tok.startswith('--cov='):
            continue
        if tok in _COV_VALUE_FLAGS:
            skip_next = True
            continue
        if tok.startswith('--cov-'):
            if '=' not in tok:
                skip_next = True
            continue
        kept.append(tok)
    return kept


def _pytest_addopts_override(root: Path) -> list[str]:
    """Return -o addopts=... override when a config enables pytest-cov flags, without modifying disk files."""
    for name in ('pytest.ini', 'pyproject.toml', 'setup.cfg', 'tox.ini'):
        cfg = root / name
        if not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        if '--cov' not in text and '--no-cov' not in text:
            continue
        raw_tokens: list[str] | None = None
        if name == 'pyproject.toml':
            m_str = re.search(r'(?m)^\s*addopts\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', text)
            m_list = re.search(r'(?ms)^\s*addopts\s*=\s*\[(.*?)\]', text)
            if m_str:
                try:
                    raw_tokens = shlex.split(m_str.group(1) if m_str.group(1) is not None else m_str.group(2))
                except ValueError:
                    return ['-o', 'addopts=']
            elif m_list:
                raw_tokens = [val for _, val in re.findall(r"""(['"])([^'"]*)\1""", m_list.group(1))]
        else:
            m_ini = re.search(r'(?m)^\s*addopts\s*=\s*(.*)$', text)
            if m_ini:
                try:
                    raw_tokens = shlex.split(m_ini.group(1))
                except ValueError:
                    return ['-o', 'addopts=']
        if raw_tokens is None:
            continue
        kept = _strip_cov_tokens(raw_tokens)
        if kept != raw_tokens:
            return ['-o', 'addopts=' + ' '.join(kept)]
    return []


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
    browsers = os.getenv('PLAYWRIGHT_BROWSERS_PATH')
    if not browsers and os.name == 'nt' and os.getenv('LOCALAPPDATA'):
        browsers = str(Path(os.environ['LOCALAPPDATA']) / 'ms-playwright')
    return {**{k: os.environ[k] for k in keys if k in os.environ},
            **({'PLAYWRIGHT_BROWSERS_PATH': browsers} if browsers else {}),
            'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1',
            'GIT_TERMINAL_PROMPT': '0'}


EPHEMERAL_EXCLUDE_PATTERNS = (
    '.execution-metrics/',
    '.studio-delivery/',
    '**/target/',
    '.worktrees/',
    '.gradle/',
    '**/build/',
    '.coverage',
    '.coverage.*',
    'htmlcov/',
    '.pytest_cache/',
    '.pytest-tmp-*',
    'pytest-of-*',
    '__pycache__/',
    '*.py[cod]',
    '.ruff_cache/',
    '.mypy_cache/',
    '*.db-wal',
    '*.db-shm',
    '*.sqlite3-wal',
    '*.sqlite3-shm',
    '*.sqlite-wal',
    '*.sqlite-shm',
    '.preview.log',
)

_EPHEMERAL_DIR_NAMES = {
    '.execution-metrics',
    '.studio-delivery',
    '.worktrees',
    '.pytest_cache',
    '.ruff_cache',
    '.mypy_cache',
    '__pycache__',
    'htmlcov',
}

_EPHEMERAL_FILE_SUFFIXES = (
    '.pyc', '.pyo', '.pyd',
    '.db-wal', '.db-shm',
    '.sqlite3-wal', '.sqlite3-shm',
    '.sqlite-wal', '.sqlite-shm',
)


def is_ephemeral_path(rel_path: str) -> bool:
    """Return True if a workspace-relative path is a transient test/cache/coverage artifact."""
    if not rel_path:
        return False
    norm = str(rel_path).replace('\\', '/').strip('/')
    if not norm:
        return False
    parts = norm.split('/')
    for part in parts:
        low = part.lower()
        if low in _EPHEMERAL_DIR_NAMES:
            return True
        if low == '.coverage' or low.startswith('.coverage.'):
            return True
        if low.startswith(('.pytest-tmp-', 'pytest-of-')):
            return True
    leaf = parts[-1].lower()
    if leaf == '.preview.log' or leaf.endswith(_EPHEMERAL_FILE_SUFFIXES):
        return True
    return False


def _diagnose_env_failure(args, result):
    """Classify deterministic test-runner / sandbox environment failures eligible for platform self-healing."""
    if not isinstance(result, dict) or result.get('exit_code') == 0:
        return None
    if not any(tok == 'pytest' for tok in args):
        return None
    combined = f"{result.get('stderr') or ''}\n{result.get('stdout') or ''}"
    cov_err = str(result.get('coverage_error') or '')
    full = f"{combined}\n{cov_err}"
    if re.search(r"unrecognized arguments:\s*--cov|No module named ['\"]pytest_cov['\"]", full, re.I):
        return dict(kind='pytest_cov_unrecognized', action='strip_addopts')
    if (re.search(r"coverage\.exceptions\.DataError|Couldn't use data file|Can't combine statement|database is locked|disk I/O error", full, re.I)
            and ('coverage' in full.lower() or '.execution-metrics' in full.lower() or '.coverage' in full.lower())):
        return dict(kind='coverage_data_corrupted', action='reset_coverage_data')
    if (re.search(r"PermissionError|WinError (?:5|32)|OSError:.*(?:pytest|cache|__pycache__)", full, re.I)
            and re.search(r"\.pytest_cache|\.pytest-tmp-|pytest-of-|__pycache__|basetemp", full, re.I)):
        return dict(kind='stale_temp_or_cache', action='isolated_cache_and_basetemp')
    return None


MAVEN_COMMANDS = {"mvn", "mvn.cmd", "mvnw", "mvnw.cmd", "./mvnw"}


def read_junit(paths, root, started):
    from xml.etree import ElementTree

    passed_cases = []
    skipped = failed = 0
    for report in paths:
        path = resolve_file(root, report.relative_to(root).as_posix())
        if path.stat().st_mtime_ns < started:
            continue
        try:
            cases = ElementTree.parse(path).iter("testcase")
        except ElementTree.ParseError:
            failed += 1
            continue
        for case in cases:
            if case.find("failure") is not None or case.find("error") is not None:
                failed += 1
            elif case.find("skipped") is not None:
                skipped += 1
            else:
                passed_cases.append(case.get("classname", "") + "::" + case.get("name", ""))
    return dict(passed=len(passed_cases), failed=failed, skipped=skipped, passed_cases=passed_cases)


def uses_maven(design):
    stack = design.get("target_stack", {})
    command = stack.get("test_command", "").split()
    return len(command) == 2 and command[0] in MAVEN_COMMANDS and command[1] in ("test", "verify")


def verification_command(design, options):
    if uses_maven(design):
        return "mvn verify"
    if options.get("verify_command"):
        return options["verify_command"]
    stack = design["target_stack"]
    if stack.get("backend") == "windows-desktop":
        return "studio-windows verify"
    if stack.get("backend") == "android-native":
        return "gradle testDebugUnitTest"
    return stack["test_command"]


def command_args(command, preview=False):
    if not isinstance(command, str) or any(c in command for c in ('\n', '\r', '&', '|', ';', '`', '$', '<', '>')):
        raise ValueError("命令含不允许的 Shell 字符")
    args = shlex.split(command)
    if not preview and args == ["studio-windows", "verify"]:
        return args
    if not preview and args and args[0] in ("gradle", "gradlew", "./gradlew", "gradlew.bat"):
        if args[1:] not in (["testDebugUnitTest"], ["assembleDebug"], ["connectedDebugAndroidTest"]):
            raise ValueError("Android 门禁仅接受固定的调试构建与测试任务")
        gradle = os.environ.get("STUDIO_GRADLE") or shutil.which("gradle")
        if not gradle or not Path(gradle).is_absolute() or not Path(gradle).is_file():
            raise ValueError("请配置 STUDIO_GRADLE 为本机已安装的 Gradle 可执行文件")
        return [gradle, "--no-daemon", "--rerun-tasks", args[1]]
    if not preview and args and args[0] in MAVEN_COMMANDS:
        if args[1:] not in (["test"], ["verify"]):
            raise ValueError("Maven 门禁仅支持 test 和 verify")
        maven = os.environ.get("STUDIO_MAVEN") or shutil.which("mvn")
        if not maven or not Path(maven).is_absolute() or not Path(maven).is_file():
            raise ValueError("请配置 STUDIO_MAVEN，指向本机安装的 Maven")
        return [maven, "--batch-mode", "--no-transfer-progress", args[1]]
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


# Git scans sibling worktree metadata while adding a branch. Serialize registration only.
_worktree_lock = threading.Lock()


def is_workspace_dirty(box, *, clean=True):
    """Check whether a Sandbox (or test Mock) has real source modifications."""
    if isinstance(box, Sandbox):
        return bool(box.dirty_status(clean=clean))
    return bool(box.git('status', '--porcelain'))


class Sandbox:
    def __init__(self, root, guard=None, audit=None):
        self.audit = audit
        self.guard = guard
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def run_process(self, *args, **kwargs):
        return (self.guard.run if self.guard else subprocess.run)(*args, **kwargs)

    def spawn(self, *args, **kwargs):
        return (self.guard.spawn if self.guard else subprocess.Popen)(*args, **kwargs)

    def git(self, *args, cwd=None, check=True, strip=True):
        if self.guard:
            if args[0] not in {'init','add','commit','merge','checkout','fetch','worktree','branch','remote',
                               'diff','rev-parse','status','ls-files','ls-tree','log','show','hash-object',
                               'merge-base','rev-list','symbolic-ref','cat-file','diff-tree','describe'}:
                self.guard.authorize('git', False)
            if args[0] == 'fetch':
                self.guard.authorize('fetch', len(args) == 4 and args[1] == '--no-tags'
                                     and Path(args[2]).is_absolute() and Path(args[2]).is_dir()
                                     and bool(re.fullmatch('[a-f0-9]{40}', args[3])))
            if args[0] in {'commit', 'checkout', 'init', 'merge'} and '--abort' not in args:
                op = self.guard.begin(self, args)
                if op is None:
                    return ''
                try:
                    result = self._git(*args, cwd=cwd, check=check, strip=strip)
                except RuntimeError:
                    if args[0] == 'merge' and self._git('diff', '--name-only', '--diff-filter=U'):
                        self._merge_op = op
                    else:
                        self.guard.finish(self, op)
                    raise
                self.guard.finish(self, op)
                return result
            if args[:2] == ('merge', '--abort') and getattr(self, '_merge_op', None):
                result = self._git(*args, cwd=cwd, check=check, strip=strip)
                self.guard.finish(self, self._merge_op)
                self._merge_op = None
                return result
        return self._git(*args, cwd=cwd, check=check, strip=strip)

    def _git(self, *args, cwd=None, check=True, strip=True):
        cwd = Path(cwd or self.root).resolve()
        cwd.relative_to(self.root)
        run = self.run_process if args[0] in {'commit','checkout','init','merge','fetch','worktree','add'} else subprocess.run
        result = run(['git', '-c', 'user.name=SE Execution', '-c', 'user.email=execution@localhost',
                                 '-c', 'core.hooksPath=' + os.devnull, *args], cwd=cwd,
                                env=clean_env(), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        if check and result.returncode:
            raise RuntimeError(result.stderr or result.stdout)
        return result.stdout.strip() if strip else result.stdout

    def _ensure_excludes(self):
        git_marker = self.root / '.git'
        if not git_marker.exists():
            return
        exclude = None
        if git_marker.is_dir():
            exclude = git_marker / 'info' / 'exclude'
        else:
            try:
                raw = self._git('rev-parse', '--git-common-dir', check=False)
                if raw:
                    common = Path(raw)
                    if not common.is_absolute():
                        common = (self.root / common).resolve()
                    exclude = common / 'info' / 'exclude'
            except OSError:
                exclude = None
        if not exclude:
            return
        existing = exclude.read_text(encoding='utf8', errors='replace') if exclude.exists() else ''
        existing_lines = set(existing.splitlines())
        missing = [pattern for pattern in EPHEMERAL_EXCLUDE_PATTERNS if pattern not in existing_lines]
        if missing:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            prefix = existing if (not existing or existing.endswith('\n')) else existing + '\n'
            exclude.write_text(prefix + '\n'.join(missing) + '\n', encoding='utf8')

    def clean_ephemeral(self):
        """Remove known untracked test/cache/coverage artifacts without touching source or git data."""
        cleaned = []
        tracked = set()
        if (self.root / '.git').exists():
            self._ensure_excludes()
            try:
                tracked = set(self._git('ls-files', '-z', strip=False).split('\0'))
            except RuntimeError:
                return []

        def _remove_path(target: Path, rel: str):
            if rel in tracked or any(name.startswith(rel + '/') for name in tracked):
                return
            try:
                if target.is_symlink() or target.is_junction():
                    return
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=False)
                elif target.exists():
                    target.unlink(missing_ok=True)
                cleaned.append(rel)
            except OSError:
                pass

        for dirpath, dirnames, filenames in os.walk(self.root, topdown=True):
            cur = Path(dirpath)
            rel_dir = cur.relative_to(self.root).as_posix() if cur != self.root else ''
            # Never recurse into .git, .worktrees, .venv, .execution-metrics, .studio-delivery, or node_modules.
            kept_dirs = []
            for d in dirnames:
                rel = f"{rel_dir}/{d}" if rel_dir else d
                if (cur / d).is_symlink() or (cur / d).is_junction():
                    continue
                low = d.lower()
                if low in ('.git', '.worktrees', '.venv', '.execution-metrics', '.studio-delivery', 'node_modules'):
                    continue
                if low in ('.pytest_cache', '.ruff_cache', '.mypy_cache', '__pycache__', 'htmlcov') or low.startswith(('.pytest-tmp-', 'pytest-of-')):
                    _remove_path(cur / d, rel)
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs
            for fname in filenames:
                rel = f"{rel_dir}/{fname}" if rel_dir else fname
                if is_ephemeral_path(rel):
                    _remove_path(cur / fname, rel)
        return cleaned

    def dirty_status(self, *, clean=True):
        """Return git porcelain status ignoring transient test/cache/coverage files."""
        if clean:
            self.clean_ephemeral()
        raw = self.git('status', '--porcelain')
        if not raw:
            return ''
        kept = []
        for line in raw.splitlines():
            if len(line) < 4:
                kept.append(line)
                continue
            path_part = line[3:].strip()
            if ' -> ' in path_part:
                path_part = path_part.split(' -> ', 1)[1].strip()
            path_part = path_part.strip('"')
            if is_ephemeral_path(path_part):
                continue
            kept.append(line)
        return '\n'.join(kept)

    def initialize(self, create_ignore=True):
        if not (self.root / '.git').exists():
            self.git('init', '-b', 'main')
            if create_ignore:
                ignore_lines = (
                    '.worktrees/', '__pycache__/', '.pytest_cache/', '.pytest-tmp-*', 'pytest-of-*',
                    '.coverage', '.coverage.*', 'htmlcov/', '.ruff_cache/', '.mypy_cache/',
                    '*.sqlite3', '*.sqlite3-wal', '*.sqlite3-shm', '*.db', '*.db-wal', '*.db-shm',
                    '.preview.log', '.gradle/', '**/build/', '.execution-metrics/',
                )
                (self.root / '.gitignore').write_text('\n'.join(ignore_lines) + '\n', encoding='utf8')
                if self.audit:
                    from . import provenance
                    provenance.record(self, ".gitignore", None, provenance.sha(self.root / ".gitignore"), "template")
        self._ensure_excludes()

    def gradle_wrapper(self, declared):
        wrapper = {"gradlew", "gradlew.bat", "gradle/wrapper/gradle-wrapper.properties",
                   "gradle/wrapper/gradle-wrapper.jar"}
        required = wrapper.intersection(declared)
        if not required:
            return
        # Use the installed distribution in an empty build, never a model-written JAR.
        gradle = command_args("gradle assembleDebug")[0]
        with tempfile.TemporaryDirectory(prefix="studio-wrapper-") as directory:
            build = Path(directory)
            (build / "settings.gradle").write_text("rootProject.name='wrapper'", encoding="utf8")
            env = clean_env()
            env.update({k: os.environ[k] for k in ("JAVA_HOME", "GRADLE_USER_HOME", "USERPROFILE", "HOME") if k in os.environ})
            self.run_process([gradle, "--offline", "wrapper"], cwd=build, env=env,
                           capture_output=True, check=True, timeout=120)
            for name in required:
                dest = resolve_file(self.root, name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if self.audit:
                    from . import provenance
                    before = provenance.sha(dest)
                shutil.copy2(build / name, dest)
                if self.audit:
                    provenance.record(self, name, before, provenance.sha(dest), "template")

    def write_files(self, files, allowed, *, source="generator", task=None):
        from . import provenance
        if not files or len(files) > 80:
            raise ValueError("files 必须包含 1–80 个文件")
        prepared, seen = [], set()
        for item in files:
            name, content = item['path'], item['content']
            if self.guard:
                self.guard.check_path(self.root, name, allowed)
            from .web_assets import approved
            managed = (source == "verified_dependency" and isinstance(content,str) and approved(name,content))
            if name not in allowed or name in seen or not isinstance(content, str) or (not managed and len(content.encode("utf8")) > 200000):
                raise ValueError(f"文件不在任务允许范围、重复或过大：{name}")
            dest = resolve_file(self.root, name)
            if dest.exists() and (not dest.is_file() or dest.stat().st_nlink != 1):
                raise ValueError("拒绝写入硬链接或非普通文件")
            prepared.append((dest, content))
            seen.add(name)
        for path, content in prepared:
            before = provenance.sha(path) if self.audit else None
            path.parent.mkdir(parents=True, exist_ok=True)
            if source == "verified_dependency":
                path.write_bytes(content.encode("utf8"))
            elif path.suffix.lower() in ('.png', '.ico') and content.startswith('base64:'):
                path.write_bytes(base64.b64decode(content[7:], validate=True))
            else:
                # Browser edits and Windows clients may already contain CRLF.
                path.write_text(content.replace('\r\n', '\n'), encoding='utf8')

            if self.audit:
                provenance.record(self, path.relative_to(self.root).as_posix(), before,
                                  provenance.sha(path), source, task)

    def commit(self, message):
        self.clean_ephemeral()
        self.git('add', '--all')
        self.git('commit', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def worktree(self, lane):
        safe_name(lane)
        self._ensure_excludes()
        target = self.root / '.worktrees' / lane
        with _worktree_lock:
            if not target.exists():
                self.git('worktree', 'add', '-b', f'feat/{lane}', str(target), 'main')
        if self.guard and (target.is_symlink() or target.is_junction() or target.resolve() != target):
            self.guard.authorize('worktree', False)
        box = Sandbox(target, guard=self.guard, audit=(*self.audit[:2], lane) if self.audit else None)
        box._ensure_excludes()
        return box

    def remove_worktree(self, lane):
        target = (self.root / '.worktrees' / safe_name(lane)).resolve()
        target.relative_to(self.root / '.worktrees')
        with _worktree_lock:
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
        for name in sorted(n for n in names if not is_ephemeral_path(n)):
            path = resolve_file(self.root, name)
            old = self.git('show', f'{base}:{name}', check=False, strip=False)
            new = path.read_text(encoding='utf8', errors='replace') if path.is_file() else ''
            tracked = bool(self.git('ls-tree', '--name-only', base, '--', name))
            result.append(dict(file_path=name, status='deleted' if not path.exists() else 'modified' if tracked else 'added',
                               before_lines=old.splitlines(), after_lines=new.splitlines()))
        return result

    def _live_http(self, env, timeout):
        """Start only an explicitly requested loopback fixture, with a separate database."""
        last_exc = None
        for attempt in range(2):
            server_env = dict(env, DATABASE_PATH=env["DATABASE_PATH"] + f".live{attempt}")
            proc = self.spawn([sys.executable, "-m", "uvicorn", "app.main:app",
                               "--host", "127.0.0.1", "--port", "0", "--no-access-log", "--no-use-colors"],
                              cwd=self.root, env=server_env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              start_new_session=os.name != "nt",
                              creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
            ports = queue.Queue()
            def read_port(p=proc, q=ports):
                with p.stderr:
                    for line in p.stderr:
                        found = re.search(rb"Uvicorn running on http://127[.]0[.]0[.]1:(\d+)", line)
                        if found:
                            q.put(int(found[1]))
                q.put(None)
            threading.Thread(target=read_port, daemon=True).start()
            try:
                try:
                    port = ports.get(timeout=min(timeout, 15))
                except queue.Empty as exc:
                    raise TimeoutError("本机 HTTP 测试服务启动超时") from exc
                if not port:
                    raise RuntimeError("本机 HTTP 测试服务启动失败")
                env["LIVE_HTTP_BASE_URL"] = f"http://127.0.0.1:{port}"
                return proc
            except BaseException as exc:
                self._close_live_http(proc)
                last_exc = exc
                if attempt == 0 and isinstance(exc, (TimeoutError, RuntimeError)):
                    time.sleep(0.2)
                    continue
                raise
        raise last_exc

    def _close_live_http(self, proc):
        if proc.poll() is None:
            kill_tree(proc)
        if self.guard:
            self.guard.done(proc)

    def run(self, command, timeout=60, emit=lambda *_: None, measure_coverage=False, coverage_files=None, *, acceptance_nodes=None):
        try:
            args = command_args(command)
            if acceptance_nodes is not None:
                if (not acceptance_nodes or args[1:3] != ["-m", "pytest"]
                        or not all(re.fullmatch(r"tests/(?:[A-Za-z0-9_]+/)*test_\w+\.py::test_ac_\w+", n)
                                   for n in acceptance_nodes)):
                    raise ValueError("非法验收用例路径")
                args.extend(acceptance_nodes)
        except ValueError:
            if self.guard:
                self.guard.authorize('verify', False)
            raise
        if self.guard:
            self.guard.authorize('verify', True)
        if args == ["studio-windows", "verify"]:
            return self.verify_windows(timeout, emit)
        android = args[1:3] == ["--no-daemon", "--rerun-tasks"]
        maven = args[1:3] == ["--batch-mode", "--no-transfer-progress"]
        env = clean_env()
        if maven:
            measure_coverage = False
            for key in ("USERPROFILE", "HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
            java_home = os.environ.get("STUDIO_JAVA_HOME") or os.environ.get("JAVA_HOME")
            if java_home:
                env["JAVA_HOME"] = java_home
            report_start = time.time_ns()
        if android:
            report_start = time.time_ns()
            measure_coverage = False
            for key in ("ANDROID_HOME", "ANDROID_USER_HOME", "ANDROID_SERIAL", "JAVA_HOME", "GRADLE_USER_HOME", "USERPROFILE", "HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
        metrics = self.root / '.execution-metrics'
        is_pytest = args[1:3] == ['-m', 'pytest']
        if is_pytest:
            self._ensure_excludes()
            metrics.mkdir(exist_ok=True)
            if metrics.is_symlink() or metrics.is_junction():
                raise ValueError('指标目录不能是符号链接')
        pytest_override = _pytest_addopts_override(self.root) if is_pytest else []

        def _build_run(extra_pytest_flags=(), cov_name='coverage'):
            run_env = dict(env)
            cov_file = metrics / cov_name
            junit_file = None
            if measure_coverage:
                if not is_pytest:
                    raise ValueError('覆盖率门禁只支持 python -m pytest')
                for name in coverage_files or []:
                    resolve_file(self.root, name)
                cov_file.unlink(missing_ok=True)
                run_env.update(
                    APP_SECRET_KEY=secrets.token_hex(32),
                    DATABASE_PATH=str(metrics / (secrets.token_hex(12) + '.db')),
                )
                junit_file = metrics / (secrets.token_hex(12) + '.xml')
                run_args = [
                    args[0], '-m', 'coverage', 'run', '--rcfile=' + os.devnull, '--branch',
                    '--data-file=' + str(cov_file),
                    ('--include=' + ','.join(coverage_files) if coverage_files else '--source=app'),
                    '-m', 'pytest', *pytest_override, *extra_pytest_flags, *args[3:],
                    '-rA', '--junitxml=' + str(junit_file),
                ]
            else:
                run_args = [*args, *pytest_override, *extra_pytest_flags] if is_pytest else list(args)
            return run_args, run_env, cov_file, junit_file

        def _execute_once(run_args, run_env, cov_file, junit_file):
            if is_pytest:
                # Nested coverage runs must never truncate the outer gate's data.
                with tempfile.TemporaryDirectory(prefix="studio-home-") as home:
                    isolated = dict(run_env, HOME=home, USERPROFILE=home,
                                    STUDIO_APP_DATA=home,
                                    COVERAGE_FILE=str(Path(home) / "nested-coverage"))
                    if measure_coverage:
                        # Give the generated coverage assertion a snapshot of the
                        # completed cases while keeping the outer report isolated.
                        plugin = Path(__file__).with_name("coverage_snapshot.py")
                        (Path(home) / "_studio_coverage_snapshot.py").write_bytes(plugin.read_bytes())
                        isolated["PYTHONPATH"] = home
                        run_args = [*run_args, "-p", "_studio_coverage_snapshot"]
                    return _execute_process(run_args, isolated, cov_file, junit_file)
            return _execute_process(run_args, run_env, cov_file, junit_file)

        def _execute_process(run_args, run_env, cov_file, junit_file):
            live = proc = None
            try:
                if measure_coverage and not acceptance_nodes and (self.root / "app/main.py").is_file():
                    selected = [p for p in command_args(command)[3:] if p.endswith(".py")]
                    paths = selected or [p.relative_to(self.root).as_posix() for p in (self.root / "tests").glob("test_*.py")]
                    if any("LIVE_HTTP_BASE_URL" in resolve_file(self.root,p).read_text(encoding="utf8")
                           for p in paths if (self.root / p).is_file()):
                        live = self._live_http(run_env, timeout)
                proc = self.spawn(run_args, cwd=self.root, env=run_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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
            finally:
                if live is not None:
                    self._close_live_http(live)
                if self.guard and proc is not None:
                    if proc.poll() is None:
                        kill_tree(proc)
                    self.guard.done(proc)
                if is_pytest:
                    self.clean_ephemeral()
            text = re.sub(r'\x1b\[[0-9;]*m', '', output['stdout'] + output['stderr'])
            def count(word):
                matches = re.findall(r'(\d+) ' + word, text)
                return int(matches[-1]) if matches else 0
            cov = re.search(r'TOTAL\s+.*?([\d.]+)%', text)
            coverage_value = float(cov[1]) if cov and not measure_coverage else None
            coverage_error = None
            missing_lines = {}
            if measure_coverage and not timed_out:
                cov_json = metrics / (cov_file.name + '.json')
                report = self.run_process([sys.executable,'-m','coverage','json','--rcfile='+os.devnull,
                                         '--data-file='+str(cov_file),'-o',str(cov_json)],
                                        cwd=self.root, env=clean_env(), capture_output=True, timeout=15)
                if report.returncode == 0:
                    data=json.loads(cov_json.read_text(encoding='utf8'))
                    coverage_value = data['totals']['percent_covered']
                    missing_lines = {name.replace('\\', '/'): item['missing_lines'][:50]
                                     for name, item in data['files'].items() if item.get('missing_lines')}
                else:
                    coverage_error = report.stderr.decode('utf8', errors='replace')[-2000:]
            passed, failed = count("passed"), count("failed")
            skipped, passed_cases = 0, []
            code = proc.returncode
            if android and not code and args[-1] != "assembleDebug":
                pattern = ("*/build/test-results/testDebugUnitTest/TEST-*.xml" if args[-1] == "testDebugUnitTest"
                           else "*/build/outputs/androidTest-results/connected/debug/**/TEST-*.xml")
                tests = read_junit(self.root.glob(pattern), self.root, report_start)
                passed, failed = tests["passed"], tests["failed"]
                skipped, passed_cases = tests["skipped"], tests["passed_cases"]
                if failed or skipped or not passed:
                    code = 1
            if measure_coverage and not timed_out:
                from xml.etree import ElementTree
                try:
                    cases = list(ElementTree.parse(junit_file).iter("testcase"))
                    skipped = sum(case.find("skipped") is not None for case in cases)
                    passed_cases = [case.get("classname", "") + "::" + case.get("name", "") for case in cases
                                    if all(case.find(k) is None for k in ("skipped", "error", "failure"))]
                    passed = len(passed_cases)
                    failed = len(cases) - skipped - passed
                    if skipped or failed or not passed:
                        code = code or 1
                        output["stderr"] += f"\n测试未全部通过，失败 {failed}，跳过 {skipped}，通过 {passed}"
                except (OSError, ElementTree.ParseError):
                    code = code or 1
                    output["stderr"] += "\n缺少有效 pytest JUnit 报告"
            unit = integration = None
            if maven:
                def reports(folder):
                    return read_junit(self.root.glob("**/target/" + folder + "/TEST-*.xml"),
                                      self.root, report_start)

                unit = reports("surefire-reports")
                integration = reports("failsafe-reports")
                passed_cases = unit["passed_cases"] + integration["passed_cases"]
                passed = len(passed_cases)
                failed = unit["failed"] + integration["failed"]
                skipped = unit["skipped"] + integration["skipped"]
                if failed or skipped or not passed:
                    code = code or 1
                    output["stderr"] += f" Maven 通过 {passed}，失败 {failed}，跳过 {skipped}"
            return dict(**output, exit_code=code, timed_out=timed_out, passed=passed, failed=failed,
                        skipped=skipped, passed_cases=passed_cases, missing_lines=missing_lines,
                        coverage=coverage_value, coverage_error=coverage_error,
                        **(dict(unit_tests=unit, integration_tests=integration) if maven else {}),
                        coverage_source='coverage.py' if measure_coverage and coverage_value is not None else None)

        run_args, run_env, cov_file, junit_file = _build_run()
        outcome = _execute_once(run_args, run_env, cov_file, junit_file)
        if is_pytest and not outcome.get('timed_out'):
            diagnosis = _diagnose_env_failure(run_args, outcome)
            if diagnosis:
                cleaned = self.clean_ephemeral()
                extra_flags = []
                cov_name = 'coverage'
                if diagnosis['action'] == 'strip_addopts':
                    extra_flags = ['-o', 'addopts=']
                elif diagnosis['action'] == 'reset_coverage_data':
                    for stale in metrics.glob('coverage*'):
                        try:
                            stale.unlink(missing_ok=True)
                        except OSError:
                            pass
                    cov_name = 'coverage-' + secrets.token_hex(6)
                elif diagnosis['action'] == 'isolated_cache_and_basetemp':
                    basetemp = metrics / ('pytest-tmp-' + secrets.token_hex(6))
                    extra_flags = ['-p', 'no:cacheprovider', '--basetemp=' + str(basetemp)]
                healed_info = dict(kind=diagnosis['kind'], action=diagnosis['action'],
                                   cleaned=cleaned[:20], retried=True)
                emit('platform.env_healed', healed_info)
                retry_args, retry_env, retry_cov, retry_junit = _build_run(extra_flags, cov_name=cov_name)
                outcome = _execute_once(retry_args, retry_env, retry_cov, retry_junit)
                outcome['env_healed'] = healed_info
        return outcome

    def compile_windows_library(self, timeout, emit):
        """Compile a partial tree without launching it or producing a release candidate."""
        compiler = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        sources = [resolve_file(self.root, p.relative_to(self.root).as_posix())
                   for p in sorted((self.root / 'src').rglob('*.cs'))]
        evidence = dict(passed=0, coverage=None, verification='compile_only',
                        checked_files=[p.relative_to(self.root).as_posix() for p in sources])
        with tempfile.TemporaryDirectory(prefix='studio-compile-') as folder:
            cmd = [str(compiler), '/nologo', '/utf8output', '/codepage:65001',
                   '/reference:System.Runtime.Serialization.dll', '/target:library',
                   '/out:' + str(Path(folder) / 'check.dll'), *map(str, sources)]
            try:
                result = self.run_process(cmd, cwd=self.root, env=clean_env(), capture_output=True,
                                        timeout=timeout, text=True, encoding='utf8', errors='replace')
            except (OSError, subprocess.TimeoutExpired) as exc:
                return dict(**evidence, exit_code=1, failed=1, stdout='', stderr=str(exc))
        for stream in ('stdout', 'stderr'):
            if getattr(result, stream):
                emit('terminal.chunk', dict(stream=stream, text=getattr(result, stream)))
        return dict(**evidence, exit_code=result.returncode, failed=int(bool(result.returncode)),
                    stdout=result.stdout, stderr=result.stderr)

    def verify_windows(self, timeout, emit):
        compiler = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        output = resolve_file(self.root, ".studio-delivery/StudioApp.exe")
        output.parent.mkdir(exist_ok=True)
        output.unlink(missing_ok=True)
        sources = sorted(path.relative_to(self.root).as_posix() for path in (self.root / "src").rglob("*.cs"))
        if os.name != "nt" or not compiler.is_file() or not sources:
            return dict(exit_code=1, passed=0, failed=1, coverage=None, build_passed=False, smoke_passed=None, stdout="", stderr="缺少 Windows C# 编译器或 src 下没有源码")
        for path in sources:
            resolve_file(self.root, path)
        with tempfile.TemporaryDirectory(prefix="studio-exe-test-") as directory:
            env = dict(clean_env(), STUDIO_APP_DATA=directory)
            commands = [
                [str(compiler), "/nologo", "/utf8output", "/codepage:65001", "/reference:System.Runtime.Serialization.dll", "/target:winexe", "/out:" + str(output), *(str(self.root / path) for path in sources)],
                [str(output), "--smoke-test"],
            ]
            logs = {"stdout": "", "stderr": ""}
            for index, command in enumerate(commands):
                gates = dict(build_passed=index == 1, smoke_passed=False if index == 1 else None)
                try:
                    result = self.run_process(command, cwd=self.root, env=env, capture_output=True, timeout=timeout)
                except subprocess.TimeoutExpired:
                    return dict(exit_code=1, passed=0, failed=1, coverage=None, **gates, **{**logs, "stderr": logs["stderr"] + "Windows 验证超时"})
                for stream in logs:
                    log = getattr(result, stream).decode("utf8", errors="replace")
                    logs[stream] += log
                    if log:
                        emit("terminal.chunk", dict(stream=stream, text=log))
                if result.returncode:
                    return dict(exit_code=result.returncode, passed=0, failed=1, coverage=None, **gates, **logs)
            if not (Path(directory) / "smoke.ok").is_file():
                return dict(exit_code=1, passed=0, failed=1, coverage=None, build_passed=True, smoke_passed=False, **{**logs, "stderr": logs["stderr"] + "缺少冒烟测试结果"})
        return dict(exit_code=0, passed=1, failed=0, coverage=None, build_passed=True, smoke_passed=True, **logs)

    def archive(self, apk=None, exe=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in self.git('ls-files').splitlines():
                path = resolve_file(self.root, name)
                if path.is_file():
                    archive.write(path, name)
            if apk:
                import hashlib
                path = resolve_file(self.root, "app/build/outputs/apk/debug/app-debug.apk")
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() != apk["sha256"]:
                    raise ValueError("APK 与验收报告摘要不符")
                archive.writestr("artifacts/app-debug.apk", content)
            if exe:
                import hashlib
                content = resolve_file(self.root, ".studio-delivery/StudioApp.exe").read_bytes()
                if hashlib.sha256(content).hexdigest() != exe["sha256"]:
                    raise ValueError("EXE 与验收报告摘要不符")
                archive.writestr("artifacts/StudioApp.exe", content)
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
            proc = subprocess.Popen(args, cwd=sandbox.root, env=dict(clean_env(), APP_SECRET_KEY=secrets.token_hex(32)),
                                    stdout=log, stderr=log,
                                    start_new_session=os.name != 'nt', creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
            log.close()
            self.processes[run_id] = proc
            url = f'http://127.0.0.1:{port}'
            for _ in range(80):
                if proc.poll() is not None:
                    break
                try:
                    with _PREVIEW_HTTP.open(url+'/health', timeout=.3) as response:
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
