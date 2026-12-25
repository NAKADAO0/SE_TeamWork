import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.studio import acceptance, blueprint


def test_preflight_and_mandatory_checks(monkeypatch):
    from backend.studio.runners import preflight

    spec = json.loads(Path("examples/engineering-v2.json").read_text("utf8"))
    plan = blueprint.compile_design(spec)
    monkeypatch.setenv("STUDIO_NODE", "not-installed")
    assert any("node" in item.lower() for item in preflight(plan, spec["repo_layout"]))
    assert "S-CONFLICT" in plan["required"]
    with pytest.raises(ValueError):
        blueprint.Component(id="x", root=".", adapter="web.node", command="custom")


def test_runtime_reaps_process_on_exception(tmp_path):
    from backend.studio.resources import Lease

    with pytest.raises(RuntimeError, match="forced"):
        with Lease(tmp_path, 10) as lease:
            proc = lease.start([sys.executable, "-c", "import time; time.sleep(60)"], lease.path, {})
            folder = lease.path
            raise RuntimeError("forced")
    assert proc.poll() is not None and not folder.exists()


def test_cancel_and_timeout(tmp_path):
    from backend.studio.resources import Lease

    for cancelled in (False, True):
        with Lease(tmp_path, 0.25, lambda: cancelled) as lease:
            with pytest.raises(RuntimeError, match="超时|取消"):
                lease.run([sys.executable, "-c", "import time; time.sleep(30)"], lease.path, {})
        assert not lease.path.exists()


def test_late_readiness_and_early_exit(tmp_path):
    from backend.studio.resources import Lease

    with Lease(tmp_path, 4) as lease:
        port = lease.port()
        proc = lease.start(
            [
                sys.executable,
                "-c",
                f"import time,http.server;time.sleep(.2);http.server.HTTPServer(('127.0.0.1',{port}),http.server.SimpleHTTPRequestHandler).serve_forever()",
            ],
            lease.path,
            {},
        )
        lease.wait_http(proc, f"http://127.0.0.1:{port}/")
        dead = lease.start([sys.executable, "-c", "raise SystemExit(5)"], lease.path, {})
        with pytest.raises(RuntimeError, match="退出"):
            lease.wait_http(dead, f"http://127.0.0.1:{lease.port()}/")
    with socket.socket() as client:
        assert client.connect_ex(("127.0.0.1", port)) != 0


def test_parallel_resources_and_migration_failure(tmp_path):
    import sqlite3

    from backend.studio.resources import Lease, prepare

    resource = dict(id="data", provider="sql.sqlite", migrations=["init.sql"], seeds=["seed.sql"])
    (tmp_path / "init.sql").write_text("create table example (n int);")
    (tmp_path / "seed.sql").write_text("insert into example values(7);")

    def run(_):
        with Lease(tmp_path, 5) as lease:
            path = prepare(lease, resource, tmp_path)
            db = sqlite3.connect(path)
            assert db.execute("select * from example").fetchall() == [(7,)]
            db.close()
            return path

    with ThreadPoolExecutor(2) as pool:
        paths = list(pool.map(run, range(2)))
    assert len(set(paths)) == 2 and all(not Path(p).exists() for p in paths)
    (tmp_path / "init.sql").write_text("invalid query;")
    with pytest.raises(sqlite3.Error):
        run(3)


def test_missing_or_wrong_evidence_cannot_pass():
    from backend.studio.runners import verify_binding

    row = dict(check_id="ui.build", status="passed", commit="A", baseline_digest="B", profile="local")
    report = dict(
        checks=[row],
        commit_sha="A",
        acceptance_digest="B",
        profile="local",
        baseline={"required": ["ui.build", "ui.test"]},
    )
    assert not verify_binding(report, "A", "B")
    report["checks"].append(dict(row, check_id="ui.test"))
    assert verify_binding(report, "A", "B")
    report["checks"][0]["profile"] = "release"
    assert not verify_binding(report, "A", "B")


def test_verify_merged_component_isolated(tmp_path):
    from backend.studio.runners import execute
    from backend.studio.sandbox import Sandbox

    root = Sandbox(tmp_path / "repo")
    root.initialize()
    files = {
        "api/main.py": "def value(): return 2",
        "api/test_value.py": "from main import value\ndef test_value(): assert value()==2",
    }
    root.write_files([dict(path=k, content=v) for k, v in files.items()], files)
    commit = root.commit("fixture")
    raw = dict(
        schema_version=2,
        components=[dict(id="api", root="api", adapter="python.pytest")],
        requirements=[dict(id="R", scenarios=["S"])],
        scenarios=[dict(id="S", driver="http", spec="api/scenario.json", targets=["api"])],
        profiles={"local": {"required": ["api.verify"]}},
    )
    design = dict(engineering_v2=raw, repo_layout=[dict(path=p, role="backend") for p in files])
    plan = blueprint.compile_design(design)
    assert plan["blockers"]
    # This unit test isolates the component build and test lifecycle.
    plan.update(
        blockers=[],
        checks=[c for c in plan["checks"] if "action" in c],
        required=["api.build", "api.verify"],
    )
    opts = dict(timeout=10, acceptance_digest="frozen", baseline={"required": plan["required"]})
    result = execute(root, design, plan, opts, tmp_path / "leases")
    assert result["passed"], result
    assert result["cleanup"] and not list((tmp_path / "leases").iterdir())
    assert root.git("status", "--porcelain") == ""
    assert acceptance.valid_evidence(result, commit, "frozen")
    (root.root / "api/main.py").write_text("invalid syntax!")
    root.commit("broken")
    failed = execute(root, design, plan, opts, tmp_path / "leases")
    assert not failed["passed"] and failed["cleanup"]
    assert [c["status"] for c in failed["checks"]] == ["failed", "unverified"]


def test_recover_abandoned_attempt_but_keep_live_lease(tmp_path):
    import subprocess

    from backend.studio.resources import Lease

    script = (
        "from backend.studio.resources import Lease; import os,sys; "
        "lease=Lease(sys.argv[1],3).__enter__();print(lease.path,flush=True);os._exit(2)"
    )
    child = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True)
    abandoned = Path(child.stdout.strip())
    assert child.returncode == 2 and abandoned.is_dir()
    with Lease(tmp_path, 5) as outer:
        assert not abandoned.exists()
        with Lease(tmp_path, 5):
            assert outer.path.is_dir()


def test_reject_wrong_profile():
    from backend.studio.runners import verify_binding

    row = dict(check_id="api.build", status="passed", commit="a", baseline_digest="b", profile="release")
    report = dict(
        commit_sha="a",
        acceptance_digest="b",
        checks=[row],
        profile="release",
        baseline={"required": ["api.build"], "profile": "local"},
    )
    assert not verify_binding(report, "a", "b")
