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
import sys
import tempfile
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


MAVEN_COMMANDS = {"mvn", "mvn.cmd", "mvnw", "mvnw.cmd", "./mvnw"}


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

    def initialize(self, create_ignore=True):
        if not (self.root / '.git').exists():
            self.git('init', '-b', 'main')
            if create_ignore:
                (self.root / '.gitignore').write_text('.worktrees/\n__pycache__/\n.pytest_cache/\n*.sqlite3\n*.db\n.preview.log\n.gradle/\n**/build/\n.execution-metrics/\n', encoding='utf8')
        exclude = self.root / '.git/info/exclude'
        existing = exclude.read_text(encoding='utf8') if exclude.exists() else ''
        required = ('.execution-metrics/', '.studio-delivery/', '**/target/', '.worktrees/', '.gradle/', '**/build/')
        missing = [pattern for pattern in required if pattern not in existing.splitlines()]
        if missing:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(existing + '\n' + '\n'.join(missing) + '\n', encoding='utf8')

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
            subprocess.run([gradle, "--offline", "wrapper"], cwd=build, env=env,
                           capture_output=True, check=True, timeout=120)
            for name in required:
                dest = resolve_file(self.root, name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(build / name, dest)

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
            if path.suffix.lower() in ('.png', '.ico') and content.startswith('base64:'):
                path.write_bytes(base64.b64decode(content[7:], validate=True))
            else:
                # Browser edits and Windows clients may already contain CRLF.
                path.write_text(content.replace('\r\n', '\n'), encoding='utf8')

    def commit(self, message):
        self.git('add', '--all')
        self.git('commit', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def worktree(self, lane):
        safe_name(lane)
        target = self.root / '.worktrees' / lane
        with _worktree_lock:
            if not target.exists():
                self.git('worktree', 'add', '-b', f'feat/{lane}', str(target), 'main')
        return Sandbox(target)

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
            measure_coverage = False
            for key in ("ANDROID_HOME", "ANDROID_USER_HOME", "ANDROID_SERIAL", "JAVA_HOME", "GRADLE_USER_HOME", "USERPROFILE", "HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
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
                    '--include='+','.join(coverage_files or ['app/*']), '-m','pytest', *args[3:], '-rA']
        proc = subprocess.Popen(args, cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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
        passed, failed = count("passed"), count("failed")
        if android and proc.returncode == 0 and args[-1] != "assembleDebug":
            from xml.etree import ElementTree
            passed = failed = 0
            pattern = "*/build/test-results/testDebugUnitTest/TEST-*.xml" if args[-1] == "testDebugUnitTest" else "*/build/outputs/androidTest-results/connected/debug/**/TEST-*.xml"
            for report in self.root.glob(pattern):
                for case in ElementTree.parse(report).iter("testcase"):
                    if case.find("failure") is not None or case.find("error") is not None:
                        failed += 1
                    elif case.find("skipped") is None:
                        passed += 1
        unit = integration = None
        if maven:
            from xml.etree import ElementTree

            def reports(folder):
                totals = dict(passed=0, failed=0)
                for report in self.root.glob("**/target/" + folder + "/TEST-*.xml"):
                    path = resolve_file(self.root, report.relative_to(self.root).as_posix())
                    if path.stat().st_mtime_ns < report_start:
                        continue
                    for case in ElementTree.parse(path).iter("testcase"):
                        if case.find("failure") is not None or case.find("error") is not None:
                            totals["failed"] += 1
                        elif case.find("skipped") is None:
                            totals["passed"] += 1
                return totals

            unit = reports("surefire-reports")
            integration = reports("failsafe-reports")
            passed = unit["passed"] + integration["passed"]
            failed = unit["failed"] + integration["failed"]
        return dict(**output, exit_code=proc.returncode, timed_out=timed_out, passed=passed, failed=failed,
                    coverage=coverage_value, coverage_error=coverage_error,
                    **(dict(unit_tests=unit, integration_tests=integration) if maven else {}),
                    coverage_source='coverage.py' if measure_coverage and coverage_value is not None else None)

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
                result = subprocess.run(cmd, cwd=self.root, env=clean_env(), capture_output=True,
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
                    result = subprocess.run(command, cwd=self.root, env=env, capture_output=True, timeout=timeout)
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
