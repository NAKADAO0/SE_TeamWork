import io
import zipfile
import pytest
from backend.studio import release, recovery


def test_reject_changed_source_candidate():
    files = {"a/x": b"x"}
    manifest = {"files": {"a/x": release.sha(b"x")}}
    package = release.pack(files, manifest)
    assert release.verify(package, manifest) == files
    with pytest.raises(ValueError):
        release.verify(release.pack({"a/x":b"new"},manifest),manifest)
    with pytest.raises(ValueError):
        release.verify(package,dict(manifest,profile="new"))
    assert "release-manifest.json" in zipfile.ZipFile(io.BytesIO(package)).namelist()


def test_bound_approval():
    review = dict(downstream_ready=True,current=dict(mode="live",status="approved",commit_sha="abc",
        decision={"reviewer":"QA"},release_digest="x"))
    assert release.approved_commit(review,"abc","x")
    assert not release.approved_commit(review,"abc","y")


def test_dev_can_fix_rejected_draft_without_approving_risk():
    assert recovery.repairable_review([dict(owner="DEV",passed=False,risk="high")],True)
    assert not recovery.repairable_review([dict(owner="QA",passed=False,risk="high")],True)
    assert not recovery.repairable_review([dict(owner="DEV",passed=True,risk="high")],True)
    assert not recovery.repairable_review([dict(owner="DEV",passed=False,risk="high")],False)


def test_manifest_digest_tamper_and_approval_invalidation():
    files = {"service/main.py": b"print(1)", "web/index.html": b"<p>ok</p>"}
    hashes = {k: release.sha(v) for k, v in files.items()}
    base_manifest = release._attach_manifest_digest(
        dict(
            version=2,
            kind="source",
            delivery_mode="source_only",
            commit="a" * 40,
            profile="local",
            environment_mode="local",
            files=hashes,
            migrations=[dict(resource="db", order=1, version="v1", path="service/001.sql", sha256="x")],
        )
    )
    package = release.pack(files, base_manifest)
    parsed = release.verify_package_bytes(package)
    assert parsed["manifest_digest"] == base_manifest["manifest_digest"]

    # Replacing any component artifact invalidates digest verification and approval binding.
    tampered_pkg = release.pack({**files, "web/index.html": b"<p>tampered</p>"}, base_manifest)
    with pytest.raises(ValueError):
        release.verify_package_bytes(tampered_pkg)

    changed_manifest = release._attach_manifest_digest({**base_manifest, "environment_mode": "live"})
    assert changed_manifest["manifest_digest"] != base_manifest["manifest_digest"]
    review = dict(
        downstream_ready=True,
        current=dict(
            mode="live",
            status="approved",
            commit_sha="a" * 40,
            decision={"reviewer": "QA"},
            release_digest=release.sha(package),
            manifest_digest=base_manifest["manifest_digest"],
        ),
    )
    assert release.approved_commit(review, "a" * 40, release.sha(package), base_manifest["manifest_digest"])
    assert not release.approved_commit(review, "a" * 40, release.sha(package), changed_manifest["manifest_digest"])
    assert not release.approved_commit(review, "a" * 40, release.sha(tampered_pkg), base_manifest["manifest_digest"])


def test_source_candidate_includes_pr6_fields_and_platform_packaging(tmp_path):
    from backend.studio.sandbox import Sandbox
    from backend.studio.blueprint import compile_design
    from backend.studio.acceptance import freeze

    box = Sandbox(tmp_path / "repo")
    box.initialize()
    box.git("config", "core.autocrlf", "false")
    design = dict(
        title="多端演示",
        summary="包含服务与小程序源码",
        introduction=dict(purpose="demo"),
        overview=dict(scope="demo"),
        flows=[dict(name="f1", steps=["step1"])],
        repo_layout=[
            dict(path="service/main.py", role="backend", owner_module="service", responsibility="api"),
            dict(path="service/001_init.sql", role="scaffold", owner_module="service", responsibility="ddl"),
            dict(path="service/api.json", role="contract", owner_module="service", responsibility="openapi"),
            dict(path="service/http.json", role="test", owner_module="service", responsibility="test"),
            dict(path="miniapp/app.json", role="frontend", owner_module="client", responsibility="miniapp"),
        ],
        engineering_v2=dict(
            schema_version=2,
            delivery_mode="source_only",
            components=[
                dict(id="service", root="service", adapter="python.pytest", health_path="/health", provides=["api"], requires=["db"]),
                dict(id="client", root="miniapp", adapter="client.miniapp", consumes=["api"], delivery="source_only"),
            ],
            resources=[
                dict(id="db", provider="sql.sqlite", scope="run", migration_owner="service", migrations=["service/001_init.sql"]),
            ],
            contracts=[dict(id="api", source="service/api.json", kind="openapi", version=1)],
            requirements=[dict(id="R1", required=True, scenarios=["S1"])],
            scenarios=[dict(id="S1", driver="http", spec="service/http.json", targets=["service"], contracts=["api"])],
            profiles=dict(local=dict(required=["service.build", "client.build", "S1"])),
        ),
    )
    box.write_files(
        [
            dict(path="service/main.py", content="app = object()\n"),
            dict(path="service/001_init.sql", content="CREATE TABLE t (id INTEGER PRIMARY KEY);\n"),
            dict(path="service/api.json", content='{"openapi":"3.0.0","paths":{}}'),
            dict(path="service/http.json", content='{"S1":[]}'),
            dict(path="miniapp/app.json", content='{"pages":[]}'),
        ],
        [item["path"] for item in design["repo_layout"]],
    )
    commit = box.commit("init")
    plan = dict(
        tasks=[
            dict(id="T1", component_id="service", requirement_ids=["R1"], target_files=["service/main.py", "service/001_init.sql", "service/api.json"], test_files=["service/http.json"]),
            dict(id="T2", component_id="client", requirement_ids=["R1"], target_files=["miniapp/app.json"], test_files=[]),
        ],
        workstreams=[
            dict(id="WP1", title="service", layer=1, task_ids=["T1"]),
            dict(id="WP2", title="client", layer=1, task_ids=["T2"]),
        ],
    )
    opts = {}
    freeze(design, plan, opts)
    report = dict(
        commit_sha=commit,
        acceptance_digest=opts["acceptance_digest"],
        baseline=opts["baseline"],
        profile="local",
        passed=True,
        cleanup=True,
        checks=[
            dict(check_id="service.build", status="passed", commit=commit, baseline_digest=opts["acceptance_digest"], profile="local", mode="local", targets=["service"], driver="python.pytest", action="build", duration=0.2),
            dict(check_id="client.build", status="passed", commit=commit, baseline_digest=opts["acceptance_digest"], profile="local", mode="local", targets=["client"], driver="client.miniapp", action="build", duration=0.1),
            dict(check_id="S1", status="passed", commit=commit, baseline_digest=opts["acceptance_digest"], profile="local", mode="local", targets=["service"], driver="http", duration=0.5),
        ],
    )
    state = dict(status="complete", design=design, plan=plan, options=opts, report=report)
    data, manifest = release.source_candidate(box, state)
    assert release.verify_package_bytes(data)["manifest_digest"] == manifest["manifest_digest"]
    assert manifest["delivery_mode"] == "source_only"
    assert manifest["migrations"][0]["version"] == "v001"
    assert manifest["verification_summary"]["build_passed"] is True
    assert manifest["verification_summary"]["mock_integration_passed"] is True
    assert manifest["verification_summary"]["live_integration_passed"] is None
    assert [p["component_id"] for p in manifest["platform_packaging_required"]] == ["client"]


def test_observability_four_states_metrics_and_traceability():
    from backend.studio.observability import build_observability, git_delivery_observability

    state = dict(
        status="complete",
        design=dict(
            engineering_v2=dict(
                requirements=[dict(id="R1", required=True, scenarios=["S1"])],
            )
        ),
        plan=dict(
            tasks=[dict(id="T1", requirement_ids=["R1"])],
            workstreams=[dict(id="WP1", title="核心接口", task_ids=["T1"])],
        ),
        lanes=dict(WP1=dict(status="merged", tasks=[dict(retry=dict(count=2))])),
        report=dict(
            passed=True,
            commit_sha="b" * 40,
            checks=[
                dict(check_id="service.build", action="build", mode="local", status="passed", duration=0.5),
                dict(check_id="S1", driver="http", mode="local", status="passed", duration=1.25),
            ],
        ),
    )
    events = [
        (1, "model.usage", dict(usage=dict(prompt_tokens=100, completion_tokens=50, total_tokens=150)), "2026-12-23T00:00:00+00:00"),
        (2, "retry.triggered", dict(workstream_id="WP1"), "2026-12-23T00:00:02+00:00"),
        (3, "execution.error", dict(error="timeout"), "2026-12-23T00:00:10+00:00"),
    ]
    rec_log = [
        dict(kind="route", lane="WP1", category="environment", owner="环境", reason="missing"),
        dict(kind="review", lane="WP1", outcome="rejected", rule_ids=["PROJ-STATE-01"], reason="missing unique index"),
        dict(kind="takeover", lane="WP1", edited=True, comment="fixed"),
    ]
    obs = build_observability(state, events, rec_log)
    assert obs["stages"]["build_passed"] is True
    assert obs["stages"]["mock_integration_passed"] is True
    assert obs["stages"]["live_integration_passed"] is None
    assert obs["stages"]["awaiting_human_approval"] is True
    assert obs["stages"]["published"] is False
    assert obs["metrics"]["platform_failures"] == 2
    assert obs["metrics"]["model_failures"] == 1
    assert obs["metrics"]["human_interventions"] == 1
    assert obs["metrics"]["human_edits"] == 1
    assert obs["metrics"]["retries"] == 1
    assert obs["metrics"]["check_duration_seconds"] == 1.75
    assert obs["metrics"]["total_duration_seconds"] == 10.0
    assert obs["metrics"]["total_tokens"] == 150
    r1 = obs["traceability"][0]
    assert r1["id"] == "R1"
    assert r1["workstreams"][0]["id"] == "WP1"
    assert r1["scenarios"][0]["check_id"] == "S1"
    assert any("PROJ-STATE-01" in (rp.get("rule_ids") or []) for rp in r1["repairs"])

    gd = git_delivery_observability(
        dict(
            events=[
                dict(time="2026-12-23T00:00:00+00:00", action="model", usage=dict(total_tokens=42)),
                dict(time="2026-12-23T00:00:05+00:00", action="green", passed=False),
            ]
        )
    )
    assert gd["model_calls"] == 1 and gd["total_tokens"] == 42 and gd["model_failures"] == 1 and gd["duration_seconds"] == 5.0


def test_review_retries_dev_high_risk_without_static_danger_and_blocks_static_danger(tmp_path):
    import json
    from backend.studio.execution_core import ExecutionCore

    class HighRiskDevProvider:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, **kwargs):
            self.calls += 1
            payload = json.loads(messages[1]["content"])
            assert "prior_review_summary" in payload["shared"] or self.calls == 1
            return json.dumps(
                dict(
                    passed=False,
                    risk="high",
                    rule_ids=["SCOPE"],
                    reason="实现缺少参数校验",
                    suggestion="补充空值校验",
                    retest="复跑单测",
                    owner="DEV",
                )
            )

    core = ExecutionCore(tmp_path, HighRiskDevProvider())
    try:
        state = dict(
            run_id="r1",
            lane=dict(id="WP1", tasks=[dict(id="T1", title="api")], allowed_files=["app/main.py"], gate_tests=["tests/test_main.py"]),
            design=dict(engineering_v2=dict(schema_version=2), target_stack=dict(backend="multi-component"), api_contracts=[]),
            options=dict(recovery=True, project_policy=dict(rules=dict(SCOPE="scope"))),
            context={},
        )
        safe_changes = [dict(file_path="app/main.py", status="added", after_lines=["def ok(): return 1"])]
        with pytest.raises(ValueError, match="独立审核退回实现"):
            recovery.review(core, state, safe_changes, dict(parent="abc"))

        # Modified draft (different code) carries prior_review_summary from the previous rejection.
        second_changes = [dict(file_path="app/main.py", status="added", after_lines=["def ok(): return 2"])]
        with pytest.raises(ValueError, match="独立审核退回实现"):
            recovery.review(core, state, second_changes, dict(parent="abc"))

        # Exact same draft hits review_key cache without re-calling provider.
        calls_before = core.provider.calls
        with pytest.raises(ValueError, match="独立审核退回实现"):
            recovery.review(core, state, second_changes, dict(parent="abc"))
        assert core.provider.calls == calls_before

        # Static dangerous operation must still escalate as high risk rejection.
        danger_changes = [dict(file_path="app/main.py", status="added", after_lines=["DROP TABLE users;"])]
        with pytest.raises(ValueError, match="高风险审查退回"):
            recovery.review(core, state, danger_changes, dict(parent="abc"))
    finally:
        core.close()


def test_qa_validate_specs_rejects_nested_browser_expect():
    import json
    from backend.studio.qa_checks import validate_specs

    checks = [dict(id="ui-flow", driver="browser", targets=["web"])]
    nested = json.dumps({"ui-flow": [{"op": "open", "target": "web", "path": "/"}, {"expect": {"selector": "body", "text": "ok"}}]})
    with pytest.raises(ValueError, match="平铺对象"):
        validate_specs(nested, checks)

    valid = json.dumps({"ui-flow": [{"op": "open", "target": "web", "path": "/"}, {"op": "expect", "selector": "body", "text": "ok"}]})
    validate_specs(valid, checks)


def test_qa_validate_specs_rejects_http_array_assert_and_dollar_var():
    import json
    from backend.studio.qa_checks import validate_specs

    checks = [dict(id="api-flow", driver="http", targets=["service"], contracts=["api"])]
    array_assert = json.dumps({
        "api-flow": [
            {"target": "service", "method": "GET", "path": "/health", "status": 200, "contract": "api", "assert": [{"path": "status", "equals": "ok"}]}
        ]
    })
    with pytest.raises(ValueError, match="assert 必须是 JSON 对象"):
        validate_specs(array_assert, checks)

    dollar_var = json.dumps({
        "api-flow": [
            {"target": "service", "method": "GET", "path": "/items/${id}", "status": 200, "contract": "api", "assert": {"status": "ok"}}
        ]
    })
    with pytest.raises(ValueError, match=r"\{var\}"):
        validate_specs(dollar_var, checks)

    placeholder_assert = json.dumps({
        "api-flow": [
            {"target": "service", "method": "GET", "path": "/health", "status": 200, "contract": "api", "assert": {"field": "status", "value": "ok"}}
        ]
    })
    with pytest.raises(ValueError, match="严禁照抄"):
        validate_specs(placeholder_assert, checks)

    valid_http = json.dumps({
        "api-flow": [
            {"target": "service", "method": "POST", "path": "/items", "json": {"name": "a"}, "status": 201, "contract": "api", "assert": {"name": "a"}, "extract": {"item_id": "id"}},
            {"target": "service", "method": "GET", "path": "/items/{item_id}", "status": 200, "contract": "api", "assert": {"name": "a"}},
        ]
    })
    validate_specs(valid_http, checks)


def test_frozen_verification_lane_skips_empty_diff_llm_review(tmp_path):
    from backend.studio.execution_core import ExecutionCore

    class FailIfCalledProvider:
        calls = 0

        def complete(self, messages, **kwargs):
            self.calls += 1
            raise AssertionError("纯冻结验证工作包不应该调用大模型审查空 Diff")

    provider = FailIfCalledProvider()
    core = ExecutionCore(tmp_path, provider)
    try:
        state = dict(
            run_id="r-empty",
            lane=dict(id="WP-VERIFY", tasks=[dict(id="T-V", title="verify")], allowed_files=[], gate_tests=[]),
            design=dict(engineering_v2=dict(schema_version=2, scenarios=[]), target_stack=dict(backend="multi-component"), api_contracts=[]),
            options=dict(recovery=True, project_policy=dict(rules=dict(SCOPE="scope"))),
            context={},
        )
        rev = recovery.review(core, state, [], dict(parent="base-sha"))
        assert rev
        assert provider.calls == 0
        logged = [e for e in recovery.history(core, "r-empty") if e["kind"] == "review"]
        assert len(logged) == 1
        assert logged[0]["outcome"] == "reviewed"
        assert logged[0]["reviews"][0]["deterministic"] is True
    finally:
        core.close()


def test_quick_approve_merges_checkpoint_and_invalidates_on_tampered_digest(tmp_path):
    import json
    from backend.store import PlanStore
    from backend.workflow import transaction
    from backend.review import quick_approve_live
    from fastapi import HTTPException

    store = PlanStore(tmp_path / "plans.sqlite3")
    store.initialize()
    from backend.workflow import initialize as wf_init
    wf_init(store)
    with transaction(store) as db:
        db.execute("INSERT INTO plans VALUES ('P1', 1)")
        db.execute("INSERT INTO revisions VALUES ('P1', 1, ?)", (json.dumps({"tasks": []}),))
        db.execute("INSERT INTO artifacts VALUES ('P1', 1, 'execution', ?)", (json.dumps({"compiled": True, "execution_plan_id": "EP1"}),))
        db.execute("INSERT INTO artifacts VALUES ('P1', 1, 'confirmation', ?)", (json.dumps({"execution_plan_id": "EP1"}),))

    commit = "c" * 40
    cand_sha = "d" * 64
    man_sha = "e" * 64
    approved = quick_approve_live(store, "P1", 1, commit, "QA Reviewer", "核对通过", "RUN-1", cand_sha, man_sha)
    assert approved["downstream_ready"] is True
    assert release.approved_commit(approved, commit, cand_sha, man_sha)
    assert not release.approved_commit(approved, commit, "f" * 64, man_sha)
    assert not release.approved_commit(approved, commit, cand_sha, "0" * 64)

    with pytest.raises(HTTPException) as exc:
        quick_approve_live(store, "P1", 1, commit, "QA Reviewer", "替换制品", "RUN-1", "1" * 64, man_sha)
    assert exc.value.status_code == 409


def test_execution_review_reuses_matching_rebuild_proof(tmp_path, monkeypatch):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.store import PlanStore
    from backend.workflow import transaction
    from backend.studio import storage, execution_api, release as rel_mod

    store = PlanStore(tmp_path / "plans.sqlite3")
    store.initialize()
    storage.initialize(store)
    from backend.workflow import initialize as wf_init
    wf_init(store)
    rid = "RUN-REUSE"
    commit = "a" * 40
    with transaction(store) as db:
        db.execute("INSERT INTO plans VALUES ('P1', 1)")
        db.execute("INSERT INTO revisions VALUES ('P1', 1, ?)", (json.dumps({"tasks": []}),))
        db.execute("INSERT INTO artifacts VALUES ('P1', 1, 'execution', ?)", (json.dumps({"compiled": True, "execution_plan_id": "EP1"}),))
        db.execute("INSERT INTO artifacts VALUES ('P1', 1, 'confirmation', ?)", (json.dumps({"execution_plan_id": "EP1"}),))
        state = dict(
            id=rid, version=1, source="demo", input_mode="text", stage="confirmation", status="complete",
            sequence=1, created_at=storage.now(), updated_at=storage.now(), executions=[], artifacts=[], stages={},
            plan_ref=dict(plan_id="P1", revision=1), architecture_checkpoint=dict(commit_sha=commit),
            detailed_design=dict(engineering_v2=dict(schema_version=2)),
        )
        db.execute("INSERT INTO studio_runs VALUES (?,?,?)", (rid, state["updated_at"], json.dumps(state)))

    core = execution_api.core_for(store)
    fake_data = b"fake-zip-bytes"
    cand_sha = rel_mod.sha(fake_data)
    fake_manifest = dict(manifest_digest="m" * 64)
    core.emit(rid, "release.verified", dict(candidate=cand_sha, source_commit=commit, cleanup=True, manifest_digest="m" * 64))

    monkeypatch.setattr(rel_mod, "source_candidate", lambda box, result: (fake_data, fake_manifest))
    rebuild_calls = []
    monkeypatch.setattr(rel_mod, "rebuild", lambda *a, **kw: rebuild_calls.append(1) or {})
    monkeypatch.setattr(
        core,
        "read",
        lambda _: dict(
            status="complete",
            design=dict(engineering_v2=dict(schema_version=2)),
            report=dict(passed=True, commit_sha=commit, diff="diff --git a/x b/x\n", cleanup=True),
        ),
    )

    from backend.studio import iteration_api
    monkeypatch.setattr(iteration_api, "checked_report", lambda *a, **kw: dict(commit_sha=commit, passed=True))

    app = FastAPI()
    app.include_router(execution_api.execution_router(store))
    client = TestClient(app)
    res = client.post(f"/studio/runs/{rid}/release/approve", json=dict(commit_sha=commit, reviewer="Alice", note="ok"))
    assert res.status_code == 200, res.text
    assert res.json()["release_digest"] == cand_sha
    assert res.json()["manifest_digest"] == "m" * 64
    assert rebuild_calls == []
    with core.db() as db:
        reused = db.execute("SELECT count(*) FROM execution_events WHERE run_id=? AND type='release.verified_reused'", (rid,)).fetchone()[0]
    assert reused == 1
    execution_api.close_execution(store)
