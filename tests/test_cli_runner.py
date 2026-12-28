import sys
import time
from backend.app.planner.cli_runner import run_cli, watchdog


def test_watchdog():
    assert watchdog(0, 180, True) == "suspect"
    assert watchdog(0, 210, True) == "hung"
    assert watchdog(195, 210, True) == "running"
    assert watchdog(0, 300, False) == "running"


def test_drain(tmp_path):
    r = run_cli(
        [
            sys.executable,
            "-c",
            'import sys;print("a"*5000000);sys.stderr.write("billing");sys.exit(1)',
        ],
        tmp_path,
        dict(timeout=5),
    )
    assert len(r["stdout"]) == 4000000 and r["stderr"] == "billing"
    assert r["exit_code"] == 1 and r["reason"] == "exit"


def test_stop(tmp_path):
    child = 'import time;time.sleep(.6);open("escaped","w").close()'
    parent = f'import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",{child!r}]);time.sleep(20)'
    for cancel, reason in [(None, "timeout"), (lambda: True, "cancelled")]:
        r = run_cli(
            [sys.executable, "-c", parent], tmp_path, dict(timeout=0.25), cancel=cancel
        )
        assert r["reason"] == reason
    time.sleep(0.7)
    assert not (tmp_path / "escaped").exists()


def test_hung_process_reaped_after_grace(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.app.planner import cli_runner

    ticks = iter([0, 5, 180, 210, 210])
    monkeypatch.setenv("WF_CLI_WATCHDOG", "1")
    monkeypatch.setattr(
        cli_runner, "time", SimpleNamespace(monotonic=lambda: next(ticks))
    )
    monkeypatch.setattr(cli_runner, "_activity", lambda *_: ("sleeping",))
    events = []
    result = run_cli(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        tmp_path,
        {"timeout": 300},
        events.append,
    )
    assert events[0]["reason"] == "suspect"
    assert (
        result["reason"] == "hung"
        and result["exit_code"] != 0
        and result["duration_ms"] == 210000
    )
