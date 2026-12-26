"""Trusted WSL helper, run by absolute interpreter path with isolated imports."""

import base64
import json
import os
import resource
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# FastAPI needs threads. Allow clone(CLONE_THREAD) and make libc use
# clone instead of opaque clone3 arguments. Fail closed on missing libseccomp.
BOOTSTRAP = """
import ctypes as c, errno, sys
lib = c.CDLL('libseccomp.so.2')
lib.seccomp_init.restype = c.c_void_p
ctx = c.c_void_p(lib.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
if not ctx:
    raise RuntimeError('seccomp init failed')
class Compare(c.Structure):
    _fields_ = [('arg', c.c_uint), ('op', c.c_int), ('mask', c.c_uint64), ('value', c.c_uint64)]
def deny(name, error=errno.EPERM, compare=None):
    number = lib.seccomp_syscall_resolve_name(name.encode())
    if number == -1 or lib.seccomp_rule_add_array(
        ctx, 0x50000 | error, number, int(compare is not None),
        c.byref(compare) if compare is not None else None
    ) != 0:
        raise RuntimeError('seccomp rule failed: ' + name)
for name in ('fork', 'vfork', 'execve', 'execveat', 'setns', 'unshare', 'ptrace'):
    deny(name)
deny('clone3', errno.ENOSYS)
deny('clone', compare=Compare(0, 7, 0x10000, 0))  # SCMP_CMP_MASKED_EQ
if lib.seccomp_load(ctx) != 0:
    raise RuntimeError('seccomp load failed')
lib.seccomp_release(ctx)
code = sys.argv.pop(1)
exec(code, {'__name__': '__main__'})
"""


def main():
    packet = json.loads(sys.stdin.buffer.readline())
    home = Path.home() / ".local/share/se-team-isolation"
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        root = Path(folder)
        for name, content in packet["files"].items():
            path = root / name
            if not path.is_relative_to(root) or ".." in path.parts:
                raise ValueError("invalid candidate path")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(content))
        cmd = [
            str(home / "usr/bin/bwrap"),
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--new-session",
            "--die-with-parent",
            "--clearenv",
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/usr/lib",
            "/usr/lib",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib64",
            "/lib64",
            "--ro-bind",
            "/usr/lib64",
            "/usr/lib64",
            "--ro-bind",
            "/usr/bin/python3.12",
            "/usr/bin/python3.12",
            "--symlink",
            "python3.12",
            "/usr/bin/python3",
            "--ro-bind",
            str(home / "venv"),
            "/venv",
            "--ro-bind",
            str(root),
            "/work",
            "--chdir",
            "/work",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--remount-ro",
            "/proc",
            "--setenv",
            "PATH",
            "/venv/bin:/usr/bin",
            "--setenv",
            "HOME",
            "/work",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--setenv",
            "RAYON_NUM_THREADS",
            "2",
        ]
        if packet["test"]:
            cmd += [
                "--size",
                "134217728",
                "--tmpfs",
                "/tmp",
                "--setenv",
                "TMPDIR",
                "/tmp",
                "--setenv",
                "DATABASE_PATH",
                "/tmp/app.db",
                "--setenv",
                "APP_SECRET_KEY",
                os.urandom(32).hex(),
            ]
        args = packet["args"]
        if args[:2] == ["-m", "ruff"]:
            args = ["/venv/bin/ruff", *args[2:]]
        elif args[0] == "-c":
            args = ["/venv/bin/python", "-I", "-B", "-c", BOOTSTRAP, *args[1:]]
        else:
            raise ValueError("unsupported sandbox command")
        cmd += [
            "--remount-ro",
            "/",
            "--",
            *args,
        ]
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
        resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
        with (
            tempfile.TemporaryFile(dir="/tmp") as data,
            selectors.DefaultSelector() as monitor,
        ):
            data.write(base64.b64decode(packet["stdin"]))
            data.seek(0)
            monitor.register(sys.stdin, selectors.EVENT_READ)
            deadline = time.monotonic() + packet["timeout"]
            with subprocess.Popen(cmd, stdin=data, env={"PATH": "/usr/bin"}) as child:
                try:
                    while child.poll() is None:
                        if monitor.select(0.05) or time.monotonic() >= deadline:
                            return 124
                    return child.returncode
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()


if __name__ == "__main__":
    sys.exit(main())
