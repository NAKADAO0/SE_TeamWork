"""Bounded CLI supervision and isolated macOS and Windows Python adapters."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def isolated_python(argv, cwd, scratch=None):
    root = Path(cwd).resolve()
    paths = [
        root,
        Path(sys.prefix),
        Path(sys.base_prefix) / "lib",
        Path(sys.executable).resolve(),
        Path(sys.prefix) / "bin",
        "/System",
        "/usr/lib",
        "/usr/share",
        "/private/var/db/timezone",
    ]
    rules = " ".join(
        "(subpath " + json.dumps(str(p), ensure_ascii=False) + ")" for p in paths
    )
    profile = f"""(version 1)(deny default)

    (allow file-read-metadata sysctl-read mach-lookup)
    (allow file-map-executable file-read* {rules} (literal "/dev/null") (literal "/dev/urandom"))
    (allow file-write-data (literal "/dev/null"))"""
    if scratch:
        # Only the fresh, disposable test-data directory can receive writes.
        literal = json.dumps(str(scratch), ensure_ascii=False)
        profile += f" (allow file-read* file-write* (subpath {literal}))"
    bootstrap = """
import ctypes,sys
lib=ctypes.CDLL('/usr/lib/libsandbox.dylib')
error=ctypes.c_char_p()
if lib.sandbox_init(sys.argv[1].encode(),0,ctypes.byref(error)):
    raise RuntimeError(error.value)
mode,code=sys.argv[2:4]
sys.argv=['-c',*sys.argv[4:]]
if mode=='-m':
    import runpy
    runpy.run_module(code,run_name='__main__')
else:
    exec(code,{'__name__':'__main__'})
"""
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "HOME": str(root),
    }


    if scratch:
        env.update(TMPDIR=str(scratch),DATABASE_PATH=str(scratch/"app.db"),APP_SECRET_KEY=os.urandom(32).hex())
    return [sys.executable, "-I", "-B", "-c", bootstrap, profile, *argv], env


def watchdog(last, now, observed):
    if not observed or now - last < 180:
        return "running"
    return "hung" if now - last >= 210 else "suspect"


def _activity(pid, root):
    if os.name != "posix":
        return None
    try:
        data = subprocess.check_output(
            ["ps", "-axo", "pgid=,pid=,state=,time="], timeout=2, text=True
        )
        group = [
            line.split()[1:]
            for line in data.splitlines()
            if line.split() and line.split()[0] == str(pid)
        ]
        files = [(p, p.lstat().st_mtime_ns) for p in root.rglob("*")]
        return (group, files) if group else None
    except (OSError, subprocess.SubprocessError):
        return None


def run_cli(argv, cwd, limits, on_event=None, cancel=None):
    if limits.get("test_data"):
        with tempfile.TemporaryDirectory(prefix="qa-data-") as tmp:
            return _run(argv,cwd,limits,on_event,cancel,Path(tmp).resolve())
    return _run(argv,cwd,limits,on_event,cancel,None)


def _windows_job(proc):
    """Keep Windows CLI descendants together, even through Python venv launchers."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    if not kernel.AssignProcessToJobObject(job, int(proc._handle)):
        kernel.CloseHandle(job)
        return None
    return kernel, job


def _run(argv,cwd,limits,on_event,cancel,scratch):
    root = Path(cwd).resolve()
    env = limits.get("env")
    packet = None
    if limits.get("isolated") and os.name == "nt":
        from .windows_isolation import prepare
        argv, packet = prepare(root, argv, limits)
        env = {"SystemRoot": os.environ["SystemRoot"]}
    elif limits.get("isolated"):
        argv, env = isolated_python(argv, root, scratch)
    start = time.monotonic()
    progress = [start]
    output = [bytearray(), bytearray()]
    reason = "exit"
    state = "running"
    sample = None
    next_sample = start
    watch = os.getenv("WF_CLI_WATCHDOG", "1") == "1"

    def drain(pipe, buf):
        with pipe:
            while chunk := pipe.read1(65536):
                progress[0] = time.monotonic()
                buf.extend(chunk[: max(0, 4000000 - len(buf))])

    with tempfile.TemporaryFile() as stdin:
        stdin.write(limits.get("input", b""))
        stdin.seek(0)
        proc = subprocess.Popen(
            argv,
            cwd=root,
            env=env,
            stdin=subprocess.PIPE if packet else stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name == "posix",
        )
        job = _windows_job(proc) if os.name == "nt" else None
        threads = [
            threading.Thread(target=drain, args=(pipe, buf), daemon=True)
            for pipe, buf in zip((proc.stdout, proc.stderr), output)
        ]
        if packet:
            def feed():
                try:
                    proc.stdin.write(packet)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            writer = threading.Thread(target=feed, daemon=True)
            writer.start()
        try:
            for thread in threads:
                thread.start()
            while proc.poll() is None:
                now = time.monotonic()
                if cancel and cancel():
                    reason = "cancelled"
                    break
                if now - start >= limits["timeout"]:
                    reason = "timeout"
                    break
                if watch and now >= next_sample and now - progress[0] >= 5:
                    current = _activity(proc.pid, root)
                    if current != sample and sample is not None:
                        progress[0] = now
                    sample = current
                    next_sample = now + 5
                status = watchdog(progress[0], now, sample is not None)
                if status != state:
                    state = status
                    if on_event:
                        on_event({"reason": status})
                    if status == "hung":
                        reason = status
                        break
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if packet:
                writer.join(timeout=0.2)
                if not writer.is_alive():
                    try:
                        proc.stdin.close()
                        proc.wait(timeout=1)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif job:
                kernel, handle = job
                try:
                    if not kernel.TerminateJobObject(handle, 1) and proc.poll() is None:
                        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=False)
                        if proc.poll() is None:
                            proc.kill()
                finally:
                    kernel.CloseHandle(handle)
            elif proc.poll() is None:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=False
                )
                if proc.poll() is None:
                    proc.kill()
            proc.wait()
            for thread in threads:
                thread.join(timeout=2)
                if thread.is_alive():
                    reason = "unresolved"
    result = {
        "exit_code": proc.returncode,
        "reason": reason,
        "duration_ms": int((time.monotonic() - start) * 1000),
        "last_progress_ms": int((progress[0] - start) * 1000),
    }
    if on_event:
        on_event(result.copy())
    return dict(
        result,
        stdout=output[0].decode(errors="replace"),
        stderr=output[1].decode(errors="replace"),
    )


class RecoverableHang(subprocess.TimeoutExpired):
    """A stopped process with no partial output or approval prompt."""


def supervised(argv, *, input, cwd, timeout, env=None, cancel=None, **kwargs):
    result = run_cli(
        argv,
        cwd,
        {"input": input.encode(), "timeout": timeout, "env": env},
        cancel=cancel,
    )
    if result["reason"] == "hung" and not (result["stdout"] or result["stderr"]):
        raise RecoverableHang(argv, timeout)
    if result["reason"] == "cancelled":
        raise InterruptedError("cancelled")
    if result["reason"] != "exit":
        raise subprocess.TimeoutExpired(
            argv, timeout, result["stdout"], result["stderr"]
        )
    return subprocess.CompletedProcess(
        argv, result["exit_code"], result["stdout"], result["stderr"]
    )
