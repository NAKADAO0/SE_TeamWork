import sys
import time

import pytest

from backend.app.planner.cli_runner import run_cli
from backend.studio.coding_worker import isolation_available

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows WSL adapter")


def test_isolated_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("UNRELATED_TOKEN", "private")
    root = tmp_path / "input"
    root.mkdir()
    (root / "frozen").write_bytes(b"original")
    (tmp_path / "outside").write_text("private")
    script = """
import os, pathlib, socket, sys
import subprocess, threading
t = threading.Thread(target=lambda: None)
t.start()
t.join()
try:
    subprocess.run([sys.executable, '-V'], check=True)
except PermissionError:
    pass
else:
    raise AssertionError('unexpected subprocess')
assert 'UNRELATED_TOKEN' not in os.environ
assert sys.stdin.buffer.read() == b'payload'
assert pathlib.Path('frozen').read_bytes() == b'original'
assert not any(pathlib.Path(p).exists() for p in ['/mnt/c','/mnt/e','/etc/passwd','../outside','/run/WSL'])
try:
    pathlib.Path('frozen').write_text('changed')
except PermissionError:
    pass
except OSError as exc:
    assert exc.errno == 30
else:
    raise AssertionError('candidate was writable')
assert [name for _,name in socket.if_nameindex()] == ['lo']
db = pathlib.Path(os.environ['DATABASE_PATH'])
assert not db.exists()
db.write_bytes(b'test data')
print('restricted')
"""
    for _ in range(2):
        result = run_cli(
            ["-c", script],
            root,
            {"isolated": True, "test_data": True, "timeout": 20, "input": b"payload"},
        )
        assert result["exit_code"] == 0, result
        assert result["stdout"].strip() == "restricted"
    assert (root / "frozen").read_bytes() == b"original"


def test_missing_distribution_fails_closed(monkeypatch):
    monkeypatch.setenv("WF_WSL_DISTRO", "missing-se-team-test-distro")
    assert not isolation_available()


@pytest.mark.parametrize("reason", ["timeout", "cancelled"])
def test_isolated_stop(tmp_path, reason):
    start = time.monotonic()
    r = run_cli(
        ["-c", "import time; print('ready',flush=True); time.sleep(60)"],
        tmp_path,
        {"isolated": True, "timeout": 2 if reason == "timeout" else 30},
        cancel=lambda: reason == "cancelled" and time.monotonic() - start > 2,
    )
    assert r["reason"] == reason and r["exit_code"] != 0
    assert "ready" in r["stdout"]
    assert time.monotonic() - start < 10
