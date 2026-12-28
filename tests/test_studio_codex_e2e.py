"""Studio's formal API to disk-changing CLI to independent host test.

The deterministic cases replace only the model/CLI transport and isolation
probe. They do not claim an actual Codex login or sandbox penetration test.
The real-CLI case is separately opt-in and keeps the native isolation probe.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.store import PlanStore
from backend.studio import acceptance, codex_worker, storage
from backend.studio.execution_core import ExecutionCore
from test_execution_core import blueprint, FakeModel


LANE = "WP7"
TEST_FILE = "tests/test_value.py"
SOURCE = "app/value.py"
TEST_SOURCE = (
    "from app.value import value\n"
    "from app.main import health\n"
    "def test_value():\n"
    "    assert value() == 42\n"
    "    assert health() == {'ok': True}\n"
)


class FixtureProvider(FakeModel):
    """Only scaffold, independent QA and review are deterministic."""
    def __init__(self):
        super().__init__()
        self.unexpected_dev = []

    def complete(self, messages):
        if "Code Review Agent" in messages[0]["content"]:
            return json.dumps(dict(passed=True, risk="normal", reason="fixture"))
        task = json.loads(messages[1]["content"])["task"]
        if task["id"] == "QA":
            assert task["allowed_files"] == [TEST_FILE]
            return json.dumps(dict(files=[dict(path=TEST_FILE, content=TEST_SOURCE)],
                                   summary="Frozen independent functional checks"))
        if SOURCE in task.get("allowed_files", []):
            self.unexpected_dev.append(task["id"])
            raise AssertionError("An explicitly selected CLI lane must never fall back")
        return super().complete(messages)


def fixed_inputs():
    design, plan = blueprint()
    design["target_stack"]["backend"] = "fastapi"
    implementation = plan["tasks"][1]
    implementation.update(title="Implement app.value.value() returning integer 42",
                          description="Provide the specified pure function without side effects",
                          test_files=[TEST_FILE])
    plan["tasks"] = plan["tasks"][:2]
    plan["workstreams"] = plan["workstreams"][:2]
    plan["workstreams"][1]["id"] = LANE
    return design, plan


def event_rows(engine, rid):
    rows = []
    after = 0
    while chunk := engine.events(rid, after):
        rows.extend(chunk)
        after = chunk[-1]["id"]
    return rows


def launch(tmp_path, monkeypatch, provider, *, timeout=60, repairs=0, retries=0):
    """Seed an already confirmed deterministic design; launch through actual API."""
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    db_path = tmp_path / "studio" / "plans.sqlite3"
    cores = []

    def engine_factory(directory):
        core = ExecutionCore(directory, provider)
        cores.append(core)
        return core

    monkeypatch.setattr("backend.studio.execution_api.ExecutionCore", engine_factory)
    with TestClient(create_app(db_path)) as client:
        store = PlanStore(db_path)
        run = storage.create(store, "test", "spec",
                             dict(product="test", scope={}, modules=[], constraints=[]))
        rid = run["id"]
        design, plan = fixed_inputs()
        with closing(store.connect()) as db, db:
            db.execute("UPDATE revisions SET document=? WHERE plan_id='chat-demo' AND revision=1",
                       (json.dumps(plan),))
        storage.change(store, rid, "fixture", mutate=lambda s: s.update(
            plan_ref=dict(plan_id="chat-demo", revision=1), detailed_design=design))
        url = f"/studio/runs/{rid}"
        body = dict(max_retries=retries, timeout=timeout,
                    lane_config={LANE: dict(coding_worker="codex_workspace",
                                           max_local_repairs=repairs, max_retries=retries,
                                           lane_timeout_s=min(1200, timeout*3))})
        assert client.post(url + "/orchestration-execute", json=body).status_code == 409
        with closing(store.connect()) as db, db:
            db.executemany("INSERT INTO artifacts VALUES ('chat-demo',1,?,?)", [
                ("confirmation", json.dumps(dict(execution_plan_id="EX-1"))),
                ("execution", json.dumps(dict(execution_plan_id="EX-1", compiled=True))),
            ])
        response = client.post(url + "/orchestration-execute", json=body)
        assert response.status_code == 202, response.text
        deadline = time.monotonic() + timeout * 4
        while time.monotonic() < deadline:
            response = client.get(url + "/orchestration-execution")
            if response.status_code == 200:
                state = response.json()["state"]
                if state["status"] in ("complete", "failed", "paused", "awaiting_approval"):
                    break
            time.sleep(.1)
        else:
            pytest.fail("Studio did not reach a terminal/blocked state")
        assert len(cores) == 1
        engine = cores[0]
        # Observe completion through the API only; inspection is read-only.
        base = engine.workspace(rid)
        frozen_file = base.root / TEST_FILE
        assert frozen_file.read_text("utf8") == TEST_SOURCE
        assert state["options"]["baseline"]["files"][TEST_FILE] == acceptance.fingerprint(TEST_SOURCE)
        assert not provider.unexpected_dev
        workers = engine.worker.get_state(engine.config(rid, LANE)).values
        events = event_rows(engine, rid)
        archive = client.get(url + "/workspace-archive")
        if archive.status_code == 200:
            data = archive.content
        else:
            data = None
        return state, workers, events, data, base.root.joinpath(SOURCE).is_file()


_FAKE_SCRIPT = r"""
import sys
from pathlib import Path
mode = sys.argv[1]
if mode not in ('noop', 'timeout'):
    p = Path('app/value.py')
    p.parent.mkdir(parents=True, exist_ok=True)
    value = 43 if mode == 'wrong' else 42
    p.write_text(f'def value(): return {value}\\n'.replace('\\n', '\n'))
if mode == 'frozen':
    Path('tests').mkdir(exist_ok=True)
    Path('tests/test_value.py').write_text('def test_value(): assert True\n')
if mode == 'foreign':
    Path('unplanned.txt').write_text('outside manifest')
if mode == 'timeout':
    # Simulate transport timeout without a long wall-clock test.
    raise SystemExit(124)
print('worker declares success')
"""


def fake_process(monkeypatch, mode):
    calls = []

    def execute(root, request, timeout, cancel):
        calls.append((Path(root), request))
        # Worker may see the stated task but must not receive frozen QA source.
        assert request["allowed"] == [SOURCE]
        assert not (Path(root) / TEST_FILE).exists()
        selected = mode[min(len(calls)-1, len(mode)-1)] if isinstance(mode, tuple) else mode
        process = subprocess.run([sys.executable, "-c", _FAKE_SCRIPT, selected],
                                 cwd=root, capture_output=True, text=True,
                                 timeout=10, check=False)
        return dict(reason="timeout" if selected == "timeout" else "exit",
                    exit_code=process.returncode, stdout=process.stdout,
                    stderr=process.stderr, duration_ms=1, usage=None,
                    commands=[], last_progress_ms=0)

    monkeypatch.setenv("WF_CODEX_WORKSPACE", "1")
    monkeypatch.setenv("CODEX_BIN", sys.executable)
    monkeypatch.setattr(codex_worker, "isolation_available", lambda: True)
    # This suite deliberately replaces the preflight probe; separate API tests
    # exercise genuine capability-unavailable early rejection.
    monkeypatch.setattr(codex_worker, "capability_probe", lambda: dict(available=True, reason="fixture"))
    monkeypatch.setattr(codex_worker, "run_workspace", execute)
    return calls


def assert_proven(state, workers, events, archive, tmp_path):
    assert state["status"] == "complete", state
    report = state["report"]
    assert report["passed"] and state["lanes"][LANE]["status"] == "merged"
    assert workers["worker_result"]["actual_backend"] == "codex_workspace"
    assert workers["worker_result"]["cli_invoked"] is True
    assert state["lanes"][LANE]["worker_result"]["cli_invoked"] is True
    assert report["test_summary"]["passed"] >= 1
    assert report["test_summary"]["failed"] == 0
    assert report["test_summary"]["coverage"] >= 80
    assert acceptance.valid_evidence(report, report["commit_sha"],
                                     state["options"]["acceptance_digest"])
    assert any(e["type"] == "codex_worker.started" and e["data"]["lane"] == LANE for e in events)
    assert any(e["type"] == "codex_worker.imported" and SOURCE in e["data"]["changed_paths"] for e in events)
    assert archive
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        assert package.read(TEST_FILE).decode() == TEST_SOURCE
        assert SOURCE in package.namelist()
        assert "unplanned.txt" not in package.namelist()
    # Re-run the frozen, full-suite acceptance in an entirely fresh extraction.
    from tools.verify_acceptance import recheck
    package_path = tmp_path / "candidate.zip"
    package_path.write_bytes(archive)
    proof = recheck(package_path, state["design"], state["options"])
    assert proof["passed"], proof
    assert proof["digest"] == state["options"]["acceptance_digest"]


def test_formal_studio_codex_non_wp2_success(tmp_path, monkeypatch):
    calls = fake_process(monkeypatch, "good")
    state, workers, events, archive, source_exists = launch(
        tmp_path, monkeypatch, FixtureProvider())
    assert calls and source_exists
    assert_proven(state, workers, events, archive, tmp_path)


@pytest.mark.parametrize("mode", ["wrong", "frozen", "foreign", "noop", "timeout"])
def test_formal_studio_codex_false_success_blocks_delivery(tmp_path, monkeypatch, mode):
    calls = fake_process(monkeypatch, mode)
    state, workers, events, archive, source_exists = launch(
        tmp_path, monkeypatch, FixtureProvider())
    assert calls
    assert state["status"] != "complete"
    assert state["lanes"][LANE]["status"] != "merged"
    assert not (state.get("report") or {}).get("passed")
    assert archive is None and not source_exists
    assert workers["worker_result"]["actual_backend"] == "codex_workspace"
    assert any(e["type"] == "codex_worker.started" for e in events)
    if mode == "wrong":
        # A successful transport is not a successful host test.
        assert workers["worker_result"]["status"] == "imported"
        assert state["lanes"][LANE]["tasks"][0]["test_summary"]["failed"] >= 1
    else:
        expected = {"frozen": "candidate_boundary", "foreign": "candidate_boundary",
                    "noop": "missing_files", "timeout": "timeout"}
        expected_category = expected[mode]
        assert workers["worker_result"]["error_category"] == expected_category
        assert not any(e["type"] == "codex_worker.imported" for e in events)


def test_formal_studio_codex_disabled_never_falls_back(tmp_path, monkeypatch):
    calls = fake_process(monkeypatch, "good")
    monkeypatch.setenv("WF_CODEX_WORKSPACE", "0")
    state, workers, events, archive, source_exists = launch(
        tmp_path, monkeypatch, FixtureProvider())
    assert not calls
    assert state["status"] != "complete" and archive is None and not source_exists
    assert workers["worker_result"]["actual_backend"] == "codex_workspace"
    assert workers["worker_result"]["error_category"] == "disabled"
    assert workers["worker_result"]["cli_invoked"] is False
    assert state["lanes"][LANE]["worker_result"]["cli_invoked"] is False
    assert not any(e["type"] == "codex_worker.started" for e in events)


def test_formal_studio_codex_retry_after_real_gate_failure(tmp_path, monkeypatch):
    calls = fake_process(monkeypatch, ("wrong", "good"))
    state, workers, events, archive, source_exists = launch(
        tmp_path, monkeypatch, FixtureProvider(), repairs=1, retries=1)
    assert len(calls) == 2 and source_exists
    assert calls[0][1]["attempt_id"] != calls[1][1]["attempt_id"]
    assert state["options"]["acceptance_digest"] == calls[0][1]["acceptance_digest"] == calls[1][1]["acceptance_digest"]
    assert calls[1][1]["failure"]
    starts = [e for e in events if e["type"] == "codex_worker.started"]
    assert len(starts) == 2 and starts[0]["data"]["attempt_id"] != starts[1]["data"]["attempt_id"]
    failed = [e for e in events if e["type"] == "node.status"
              and e["data"].get("node") == "gate_node"
              and e["data"].get("workstream_id") == LANE
              and e["data"].get("test_summary", {}).get("failed", 0) >= 1]
    assert failed and starts[0]["id"] < failed[0]["id"] < starts[1]["id"]
    assert_proven(state, workers, events, archive, tmp_path)


@pytest.mark.skipif(os.getenv("STUDIO_E2E_REAL_CODEX") != "1",
                    reason="explicit opt-in required; uses authenticated Codex account")
def test_real_cli_from_studio(tmp_path, monkeypatch):
    if not codex_worker.isolation_available():
        pytest.skip("actual native CLI candidate isolation not available")
    monkeypatch.setenv("WF_CODEX_WORKSPACE", "1")
    # No fake CLI and no mocked isolation: same frozen independent fixture.
    state, workers, events, archive, source_exists = launch(
        tmp_path, monkeypatch, FixtureProvider(), timeout=240, repairs=1)
    assert source_exists
    assert_proven(state, workers, events, archive, tmp_path)
