"""Ephemeral, run-local dependencies. No attachment to a developer's database."""

import http.client
import importlib.util
import os
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import tempfile
import time
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import urlsplit

from .sandbox import clean_env, kill_tree, resolve_file


def _safe_rmtree(path, retries=5, delay=0.15):
    """Remove a directory tree tolerating read-only files and brief Windows handle delays."""
    target = Path(path)
    if not target.exists():
        return

    def _on_error(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass
        func(p)

    last_err = None
    for attempt in range(retries):
        try:
            if os.name == "nt":
                shutil.rmtree(target, onexc=_on_error)
            else:
                shutil.rmtree(target, onexc=_on_error)
            return
        except OSError as exc:
            last_err = exc
            if not target.exists():
                return
            if attempt + 1 < retries:
                time.sleep(delay * (attempt + 1))
    if last_err is not None and target.exists():
        raise last_err


def executable(name, setting):
    explicit = os.getenv(setting)
    if explicit:
        return explicit if Path(explicit).is_absolute() and Path(explicit).is_file() else None
    return shutil.which(name)


def pgtool(name):
    folder = os.getenv("STUDIO_PG_BIN")
    if not folder:
        spec = importlib.util.find_spec("pgserver")
        if spec and spec.origin:
            folder = str(Path(spec.origin).parent / "pginstall" / "bin")
    return shutil.which(name, path=folder)


def _lock(handle):
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _recover(parent):
    """Only reap marked attempts whose owner no longer holds the OS lock."""
    for path in parent.glob("wf-????????"):
        marker = path / ".studio-lease"
        if not marker.is_file() or marker.is_symlink() or path.resolve() != path:
            continue
        try:
            with marker.open("r+b") as handle:
                _lock(handle)
                if handle.read() != b"studio-runtime-v1":
                    continue
            if path.resolve().parent == parent and path.resolve() == path:
                _safe_rmtree(path)
        except OSError:
            # Active attempt or a concurrent janitor.
            continue


class Lease:
    """One isolated workspace and process group per validation attempt."""

    def __init__(self, parent, timeout, cancelled=lambda: False):
        self.parent = Path(parent).resolve()
        self.timeout = timeout
        self.cancelled = cancelled
        self.stack = ExitStack()
        self.ports = set()
        self.services = []
        self.logs = {}
        self.secrets = []
        self.job = None

    def __enter__(self):
        self.parent.mkdir(parents=True, exist_ok=True)
        _recover(self.parent)
        try:
            self.path = Path(tempfile.mkdtemp(prefix="wf-", dir=self.parent)).resolve()
            self.stack.callback(_safe_rmtree, self.path)
            marker = self.stack.enter_context((self.path / ".studio-lease").open("x+b"))
            _lock(marker)
            marker.write(b"studio-runtime-v1")
            marker.flush()
            if os.name == "nt" and importlib.util.find_spec("win32job"):
                import win32job

                self.job = win32job.CreateJobObject(None, "wf-" + secrets.token_hex(16))
                info = win32job.QueryInformationJobObject(
                    self.job, win32job.JobObjectExtendedLimitInformation
                )
                info["BasicLimitInformation"]["LimitFlags"] |= (
                    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                win32job.SetInformationJobObject(
                    self.job, win32job.JobObjectExtendedLimitInformation, info
                )
                self.stack.callback(self.job.Close)
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        self.stack.close()

    def port(self):
        while True:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                if port not in self.ports:
                    self.ports.add(port)
                    return port

    def tail(self, proc):
        with self.logs[proc.pid].open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 3000))
            return self.redact(stream.read().decode("utf8", "replace"))

    def redact(self, text):
        for value in self.secrets:
            text = text.replace(value, "***")
        return text

    def start(self, args, cwd, extra):
        if self.cancelled():
            raise RuntimeError("运行已取消")
        log = self.path / (secrets.token_hex(8) + ".log")
        env = dict(clean_env(), **extra)
        with log.open("wb") as stream:
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        self.logs[proc.pid] = log
        self.stack.callback(self.stop, proc)
        if self.job is not None and proc.poll() is None:
            import win32job

            try:
                win32job.AssignProcessToJobObject(self.job, int(proc._handle))
            except OSError:
                if proc.poll() is None:
                    raise
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            kill_tree(proc)
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def check(self, deadline):
        if self.cancelled():
            raise RuntimeError("运行已取消")
        if time.monotonic() >= deadline:
            raise RuntimeError("运行超时")
        for proc in self.services:
            if proc.poll() is not None:
                raise RuntimeError(f"服务提前退出 {proc.returncode} " + self.tail(proc))

    def run(self, args, cwd, extra):
        proc = self.start(args, cwd, extra)
        deadline = time.monotonic() + self.timeout
        while proc.poll() is None:
            self.check(deadline)
            time.sleep(0.05)
        if proc.returncode:
            raise RuntimeError(f"{Path(args[0]).name} 退出 {proc.returncode} " + self.tail(proc))
        return self.tail(proc)

    def wait_http(self, proc, url):
        u = urlsplit(url)
        deadline = time.monotonic() + self.timeout
        self.services.append(proc)
        while True:
            self.check(deadline)
            conn = http.client.HTTPConnection("127.0.0.1", u.port, timeout=0.4)
            try:
                conn.request("GET", u.path or "/")
                if conn.getresponse().status == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(0.08)


def postgres(lease, work):
    import psycopg

    port = lease.port()
    data = work / "data"
    password = secrets.token_hex(24)
    lease.secrets.append(password)
    pwfile = work / "password"
    pwfile.write_text(password, encoding="ascii")
    env = {"PATH": str(Path(pgtool("initdb")).parent) + os.pathsep + os.environ["PATH"]}
    lease.run(
        [
            pgtool("initdb"),
            "-D",
            str(data),
            "-U",
            "studio",
            "--auth=scram-sha-256",
            "--no-locale",
            "-E",
            "UTF8",
            "--pwfile",
            str(pwfile),
        ],
        work,
        env,
    )
    pwfile.unlink()
    cmd = [pgtool("pg_ctl"), "-D", str(data)]
    lease.run(
        cmd
        + [
            "-l",
            str(work / "postgres.log"),
            "-o",
            f"-h 127.0.0.1 -p {port}",
            "-w",
            "-t",
            str(max(1, int(lease.timeout))),
            "start",
        ],
        work,
        env,
    )
    lease.stack.callback(
        subprocess.run,
        cmd + ["-m", "fast", "-w", "stop"],
        cwd=work,
        env=dict(clean_env(), **env),
        capture_output=True,
        timeout=15,
    )
    dsn = f"postgresql://studio:{password}@127.0.0.1:{port}/postgres"
    with psycopg.connect(dsn, connect_timeout=3) as db:
        db.execute("SELECT 1")
    return dsn


def redis_cache(lease, work):
    import redis

    port = lease.port()
    password = secrets.token_hex(24)
    lease.secrets.append(password)
    config = work / "redis.conf"
    config.write_text(f'bind 127.0.0.1\nport {port}\nsave ""\nappendonly no\nrequirepass {password}\n')
    proc = lease.start([executable("redis-server", "STUDIO_REDIS"), config.name], work, {})
    lease.services.append(proc)
    url = f"redis://:{password}@127.0.0.1:{port}/0"
    deadline = time.monotonic() + lease.timeout
    with redis.Redis.from_url(url, socket_timeout=0.5) as client:
        while True:
            lease.check(deadline)
            try:
                if client.ping():
                    return url
            except (redis.ConnectionError, redis.TimeoutError):
                time.sleep(0.1)


def mysql(lease, work):
    import pymysql

    binary = executable("mysqld", "STUDIO_MYSQL")
    port = lease.port()
    data = work / "data"
    root_key, key = secrets.token_hex(24), secrets.token_hex(24)
    lease.secrets.extend([root_key, key])
    args = [
        binary,
        "--no-defaults",
        f"--datadir={data}",
        "--console",
        "--mysqlx=OFF",
        "--skip-log-bin",
        "--innodb-buffer-pool-size=32M",
    ]
    # Initialization is offline. The bootstrap account is locked down before serving connections.
    lease.run(args + ["--initialize-insecure"], work, {})
    init = work / "bootstrap.sql"
    init.write_text(
        "ALTER USER 'root'@'localhost' ACCOUNT LOCK;\n"
        f"CREATE USER 'lifecycle'@'127.0.0.1' IDENTIFIED BY '{root_key}';\n"
        "GRANT SHUTDOWN ON *.* TO 'lifecycle'@'127.0.0.1';\n"
        "CREATE DATABASE studio CHARACTER SET utf8mb4;\n"
        f"CREATE USER 'studio'@'127.0.0.1' IDENTIFIED BY '{key}';\n"
        "GRANT ALL ON studio.* TO 'studio'@'127.0.0.1';\n",
        encoding="ascii",
    )
    proc = lease.start(
        args
        + [
            "--bind-address=127.0.0.1",
            f"--port={port}",
            f"--init-file={init.as_posix()}",
            "--skip-name-resolve",
        ],
        work,
        {},
    )
    lease.services.append(proc)
    deadline = time.monotonic() + lease.timeout
    login = dict(host="127.0.0.1", port=port, connect_timeout=1, read_timeout=3)
    while True:
        lease.check(deadline)
        try:
            with pymysql.connect(**login, user="studio", password=key, database="studio"):
                break
        except pymysql.OperationalError:
            time.sleep(0.15)
    init.unlink()

    def shutdown():
        if proc.poll() is None:
            with pymysql.connect(**login, user="lifecycle", password=root_key) as db:
                db.query("SHUTDOWN")
            proc.wait(timeout=15)

    lease.stack.callback(shutdown)
    return f"mysql://studio:{key}@127.0.0.1:{port}/studio"


PROVIDERS = {
    "sql.mysql": mysql,
    "sql.sqlite": lambda lease, work: str(work / "data.sqlite"),
    "sql.postgres": postgres,
    "cache.redis": redis_cache,
}


def prepare(lease, resource, source):
    work = Path(tempfile.mkdtemp(dir=lease.path))
    kind = resource["provider"]
    url = PROVIDERS[kind](lease, work)
    scripts = [
        resolve_file(source, p).read_text("utf8")
        for p in resource.get("migrations", []) + resource.get("seeds", [])
    ]
    if kind == "sql.sqlite":
        with closing(sqlite3.connect(url)) as db:
            for sql in scripts:
                db.executescript(sql)
            db.commit()
    elif kind == "sql.postgres":
        import psycopg

        with psycopg.connect(url, connect_timeout=3) as db:
            db.execute(
                "SELECT set_config('statement_timeout', %s, false)", (str(int(lease.timeout * 1000)),)
            )
            for sql in scripts:
                db.execute(sql)
    elif kind == "sql.mysql":
        import pymysql
        from pymysql.constants import CLIENT

        addr = urlsplit(url)
        with pymysql.connect(
            host=addr.hostname,
            port=addr.port,
            user=addr.username,
            password=addr.password,
            database=addr.path[1:],
            read_timeout=lease.timeout,
            client_flag=CLIENT.MULTI_STATEMENTS,
        ) as db:
            with db.cursor() as cursor:
                for sql in scripts:
                    cursor.execute(sql)
                    while cursor.nextset():
                        pass
            db.commit()
    elif scripts:
        raise ValueError("非 SQL 资源不接受 SQL 脚本")
    return url
