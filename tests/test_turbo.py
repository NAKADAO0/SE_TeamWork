import json
import pytest
from backend.studio import recovery, supervisor, review_cache
from backend.studio.api import NewRun
from test_recovery import engine
from test_review_cache import sample


def test_turbo_default_and_gates():
    assert NewRun(source="test").turbo
    cur = dict(draft=dict(spec={"ok": True}), review=dict(passed=True))
    state = dict(stage="requirements", coordinated=True, turbo=True,
                 status="awaiting_confirmation", stages=dict(requirements=cur))
    assert supervisor.turbo_next(state) == "confirm"
    for key in ("provisional", "hard_conflicts", "unresolved_requests"):
        cur[key] = True
        assert not supervisor.turbo_next(state)
        del cur[key]
    assert not supervisor.turbo_next(dict(state, turbo=False))
    assert not supervisor.turbo_next(dict(state, pause_requested=True))


def test_turbo_dependencies():
    _, changes = sample()
    changes[0]["after_lines"] = ["from lib import run"]
    changes[1].update(file_path="lib.py", after_lines=["def run(): return 0"])
    before = review_cache.dependencies(changes, "base", {}, True)
    changes[1]["after_lines"] = ["def run(): return 1"]
    after = review_cache.dependencies(changes, "base", {}, True)
    assert {p for p in after if before[p] != after[p]} == {"0.py", "lib.py"}


def test_high_passed_and_static(engine):
    class Reviewer:
        model = "review"
        calls = 0

        def complete(self, messages):
            self.calls += 1
            return json.dumps(dict(passed=True, risk="high", reason="audit"))

    engine.provider = Reviewer()
    state, changes = sample()
    state["options"].update(turbo=True, recovery=True)
    for _ in range(2):
        recovery.review(engine, state, changes, dict(parent="base"))
    assert engine.provider.calls == len(changes)
    assert recovery.history(engine, "demo")[-1]["risks"]
    changes[0]["after_lines"] = ["# DROP TABLE users"]
    assert recovery.static_gate(state, changes)
    with pytest.raises(ValueError, match="审批"):
        recovery.review(engine, state, changes, dict(parent="base"))
    assert engine.provider.calls == len(changes)+1


def test_failed_commit(engine, monkeypatch):
    class Root:
        sha = "abc"

        def git(self, cmd, *args):
            return self.sha if cmd == "rev-parse" else ""

    root = Root()
    calls = []
    def fresh(s):
        calls.append(root.sha)
        return dict(status="failed", report=dict(passed=False, commit_sha=root.sha))
    monkeypatch.setattr(engine, "workspace", lambda rid: root)
    monkeypatch.setattr(engine, "_fresh_integration", fresh)
    state = dict(run_id="demo", options=dict(turbo=True, acceptance_digest="a"), design={}, blackboard={})
    engine._integration_report(state)
    assert engine._integration_report(state)["report"]["reused_failure"]
    root.sha = "other"
    engine._integration_report(state)
    state["options"]["acceptance_digest"] = "b"
    engine._integration_report(state)
    assert len(calls) == 3


def test_login_failure_stops_scenarios(monkeypatch, capsys):
    import sys
    from types import ModuleType
    from fastapi import FastAPI
    from backend.studio.smoke_runner import SCRIPT
    module = ModuleType("app.main")
    module.app = FastAPI()
    module.app.post("/api/login", status_code=400)(lambda: {})
    monkeypatch.setitem(sys.modules, "app.main", module)
    step = dict(path="/api/login", method="POST", expect_status=200)
    scenario = dict(name="auth", steps=[step, step])
    monkeypatch.setattr(sys, "argv", ["smoke", json.dumps([scenario, scenario])])
    exec(SCRIPT, {})
    rows = json.loads(capsys.readouterr().out.split("SMOKE_RESULT=")[1])
    assert len(rows) == len(rows[0]["steps"]) == 1
    assert not rows[0]["passed"]


def test_ui_change_keeps_unaffected_reviews():
    changes = [dict(file_path=name, after_lines=[text]) for name, text in
               [("a.js", "function run() {}"), ("a.css", "body {color:#fff}")]]
    before = review_cache.dependencies(changes, "base", {}, True)
    changes[1]["after_lines"] = ["body {color:#aaa}"]
    after = review_cache.dependencies(changes, "base", {}, True)
    assert before["a.js"] == after["a.js"]
    assert before["a.css"] != after["a.css"]
    changes[1]["after_lines"] = ["div {color:#aaa}"]
    assert before["a.js"] != review_cache.dependencies(changes, "base", {}, True)["a.js"]


def test_turbo_real_gate_skips_review_of_broken_draft(engine, monkeypatch):
    from test_recovery import Reviewed, blueprint
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")

    class Reviewer(Reviewed):
        high = True

        def complete(self, messages):
            if 'Code Review Agent' in messages[0]['content']:
                change = json.loads(messages[1]['content'])['change']
                if change:
                    assert "def value(): return 0" not in change["code"]
            return super().complete(messages)

    engine.provider = Reviewer(fail_first=True)
    result = engine.execute("turbo-retry", *blueprint(), dict(recovery=True, turbo=True))
    assert result["status"] == "complete", result["recovery_log"][-2:]
    assert any(r.get("route") == "retry" for r in result["recovery_log"])
    assert any(r.get("risks") for r in result["recovery_log"])


def test_repeat_stops_second_gate(engine, monkeypatch):
    from test_recovery import Reviewed, blueprint
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED", "0")
    engine.provider = Reviewed(fail_always=True)
    result = engine.execute("repeat", *blueprint(), dict(recovery=True, turbo=True, max_retries=4))
    routes = [r["route"] for r in result["recovery_log"] if r["kind"] == "route"]
    assert routes == ["retry", "takeover"]


def test_verified_answers_allow_one_rewrite_only():
    state = dict(turbo=True, coordinated=True, stage="requirements",
                 answers=[dict(stage_id="requirements", action="answer")])
    review = dict(issues=[dict(requires_user=True)], verified_answers=[dict(issue_id="Q1")])
    assert supervisor.repair_answered(state, review, [], [], 0)
    assert not supervisor.repair_answered(state, review, [], [], 1)
    assert not supervisor.repair_answered(state, review, ["new"], [], 0)
    assert not supervisor.repair_answered(state, review, [], ["conflict"], 0)
    assert not supervisor.repair_answered(dict(state, turbo=False), review, [], [], 0)


def test_architecture_requires_current_audit(monkeypatch):
    from backend.studio import runtime, contract_gate
    state = dict(stage="architecture", status="ready", turbo=True, coordinated=True,
                 project_rules={"structured": {"version": 1}}, artifacts=[], detailed_design={"title":"A"},
                 stages={"product":{"confirmed": True}})
    assert supervisor.turbo_next(state) == "start_architecture"
    runtime._turbo_advance(state)
    assert state["status"] == "running"
    state["status"] = "awaiting_confirmation"
    state["stages"]["architecture"] = dict(draft=dict(spec={"title":"A"}), review=dict(passed=True))
    monkeypatch.setattr(contract_gate, "valid", lambda matrix,*args: matrix == "valid")
    assert not supervisor.turbo_next(state)
    state["contract_reviews"] = {"architecture":"valid"}
    assert supervisor.turbo_next(state) == "advance_planning"
    runtime._turbo_advance(state)
    assert state["stage"] == "planning"
    assert state["stages"]["architecture"]["confirmed_by"] == "superagent"


def test_rules_generated_from_http_steps():
    from backend.studio import runtime
    state = dict(id="RUN-library", spec={}, detailed_design=dict(
        title="Library", target_stack=dict(backend="fastapi"),
        repo_layout=[dict(owner_module="books", path="app/books.py")],
        smoke_scenarios=[dict(name="borrow", steps=[dict(method="POST", path="/loans", expect_status=201)])]))
    book = runtime.turbo_rules(state, runtime.resolve_project_rules(state))
    assert book["structured"]["rules"][0]["acceptance_criteria"][0]["expected_http_status"] == 201
    assert book["change_log"][-1]["actor"] == "superagent"
    assert book["status"] == "draft"


def test_fastapi_stack_normalized_for_existing_and_new_projects():
    from backend.studio.execution_api import _design_with_owned_files
    from backend.studio.models import TargetStack
    assert TargetStack(backend="FastAPI").backend == "fastapi"
    design = dict(target_stack=dict(backend="FastAPI"))
    assert _design_with_owned_files(dict(detailed_design=design))["target_stack"]["backend"] == "fastapi"
    assert design["target_stack"]["backend"] == "FastAPI"


def test_split_audit_still_checks_global_citation_reuse(monkeypatch):
    from backend.studio import contract_gate as cg
    monkeypatch.setenv("WF_REVIEW_CONCURRENCY", "3")
    rows = [dict(ac_id=f"A{i}", verify_method="manual") for i in range(49)]
    doc = dict(rules=[dict(id="R", workstream="WP1", requirement="borrow", acceptance_criteria=rows)])
    calls = []
    class Client:
        review_thread_safe = True

        def complete(self, messages):
            checks = json.loads(messages[-1]["content"])["checks"]
            calls.append(len(checks))
            return json.dumps(dict(rows=[[c["criterion"]["ac_id"], True, "repeated evidence"] for c in checks]))
    matrix = cg.audit(doc, "architecture", dict(summary="repeated evidence"), provider=Client(), turbo=True)
    assert len(calls) == 3
    assert [r["ac_id"] for r in matrix["rows"]] == [a["ac_id"] for a in rows]
    assert len(cg.failures(matrix)) == 49


def test_only_missing_decisions_are_repaired():
    from backend.studio.runtime import repair_decisions
    class Client:
        def complete(self, messages):
            assert json.loads(messages[1]["content"])["proposals"] == [dict(id="B")]
            return json.dumps(dict(decisions=[dict(proposal_id="B", disposition="needs_evidence", reason="missing")]))
    first = dict(proposal_id="A", disposition="rejected", reason="conflict")
    draft = dict(summary="abc", spec={"a":1}, disagreements=[], decisions=[first])
    repair_decisions(Client(), draft, [dict(id="A"),dict(id="B")])
    assert draft["decisions"][0] == first
    assert draft["decisions"][1]["disposition"] == "needs_evidence"
    assert draft["spec"] == {"a":1}


def test_supervised_lifecycle_is_bounded():
    state = dict(stage="architecture", status="failed", error="synthesis 返回格式无效",
                 turbo=True, coordinated=True)
    assert supervisor.workflow_action(state) == "resume"
    assert not supervisor.workflow_action(dict(state, status="paused"))
    assert not supervisor.workflow_action(dict(state, supervisor_actions=[dict(action="resume", stage="architecture")]))
    state.update(stage="confirmation", status="awaiting_confirmation", validation=dict(errors=[]),
                 plan_ref={"revision": 1}, execution=dict(execution_plan_id="e"), project_rules=dict(structured={"x":1}),
                 stages=dict(architecture=dict(confirmed=True)))
    assert supervisor.workflow_action(state) == "confirm"
    assert not supervisor.workflow_action(dict(state, validation=dict(errors=["broken"])))
    assert supervisor.workflow_action(dict(state, status="complete")) == "execute"
    assert not supervisor.workflow_action(dict(state, turbo=False))


def test_login_contract_does_not_require_existing_session():
    from backend.studio.codegen.policy import _synthesize_domain_invariants
    contract = dict(path="/auth/login", method="POST", auth_required=False,
                    error_codes=["401 UNAUTHORIZED"], request_schema={"password":"string"})
    rules = _synthesize_domain_invariants(dict(contracts=[contract, dict(contract, path="/books", auth_required=True)]))
    assert "凭据" in rules[0]["expression"]
    assert "强制校验" in rules[1]["expression"]
    issue = dict(message="/auth/login 登录是否需要身份", requires_user=True)
    state = dict(stage="architecture", status="needs_input", coordinated=True, turbo=True,
                 detailed_design=dict(api_contracts=[contract]),
                 stages=dict(architecture=dict(review=dict(issues=[issue]))))
    assert supervisor.workflow_action(state) == "replan"
    contract["auth_required"] = True
    assert not supervisor.workflow_action(state)


def test_architecture_patch_keeps_baseline_and_rejects_unknown_ids(monkeypatch):
    from backend.studio import runtime
    draft = dict(spec=dict(design_items=[dict(id="I9", description="existing")]),
                 questions=["open"], decisions=[{"proposal_id":"first"}])
    updates = {"I9": "GET returns HTTP 200"}
    class Client:
        def complete(self, messages):
            return json.dumps({"append":updates})
    monkeypatch.setattr(runtime.chat_models, "provider", lambda *a, **kw: Client())
    patched = runtime.patch_architecture(draft, {"issues":[]}, {})
    assert patched["spec"]["design_items"][0]["description"] == "existing GET returns HTTP 200"
    assert draft["spec"]["design_items"][0]["description"] == "existing"
    assert patched["questions"] == draft["questions"]
    assert patched["decisions"] == draft["decisions"]
    updates["bad"] = "unknown"
    with pytest.raises(ValueError):
        runtime.patch_architecture(draft, {"issues":[]}, {})


def test_recheck_only_unlocated_positive_evidence():
    from backend.studio import contract_gate as cg
    checks = [dict(ac_id=key, verify_method="manual") for key in ["A", "B", "C"]]
    doc = dict(rules=[dict(id="R", workstream="WP1", requirement="borrow", acceptance_criteria=checks)])
    class Client:
        def complete(self, messages):
            ids = [c["criterion"]["ac_id"] for c in json.loads(messages[-1]["content"])["checks"]]
            if len(ids) == 3:
                return json.dumps(dict(rows=[["A",True,"invented"],["B",False,"missing"],["C",True,"correct text"]]))
            assert ids == ["A"]
            return json.dumps(dict(rows=[["A",True,"actual quote"]]))
    matrix = cg.audit(doc, "architecture", dict(summary="actual quote correct text"), provider=Client(), turbo=True)
    assert [r["passed"] for r in matrix["rows"]] == [True,False,True]


def test_high_risk_rejection_is_repairable_in_turbo(engine):
    class Reviewer:
        model = "review"
        def complete(self, messages):
            return json.dumps(dict(passed=False, risk="high", reason="login status", owner="DEV",
                                   suggestion="fix status", retest="check 401"))
    engine.provider = Reviewer()
    state, changes = sample()
    state["options"].update(turbo=True, recovery=True)
    with pytest.raises(ValueError, match="failed 独立审核退回实现"):
        recovery.review(engine, state, changes, dict(parent="base"))
    assert recovery.history(engine, "demo")[-1]["outcome"] == "rejected"
