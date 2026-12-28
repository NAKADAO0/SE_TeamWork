"""Offline regressions for quota waits, superseded decisions and repair loops."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.store import PlanStore
from backend.studio import autonomy, qa_incremental as qa, recovery, runtime, storage, supervisor
from backend.studio.execution_core import ExecutionCore


QUOTA = "Codex CLI 调用失败（1）ERROR: You’ve hit your usage limit. try again at "


def failed_run(store, monkeypatch, error):
    store.initialize()
    storage.initialize(store)
    rid = storage.create(store, "project", "text", {}, coordinated=True)["id"]
    storage.change(store, rid, "start", mutate=lambda s: s.update(
        stage="architecture", turbo=True, auto_supervise=True))
    def fail(*args):
        raise ValueError(error)
    def review(store, key):
        runtime.operation(store, key, "architecture:1:v0:review", "review", fail)
    monkeypatch.setattr(runtime, "stage_work", review)
    monkeypatch.setattr(runtime, "_debug_stage", lambda *a: pytest.fail("provider already unavailable"))
    runtime.work(store, rid, None)
    return storage.read(store, rid)


def test_quota_classification_precedes_generic_errors():
    assert recovery.classify(QUOTA + "3:24 AM.")[0] == "quota"
    assert recovery.classify("HTTP 402")[0] == "billing"
    assert recovery.classify("HTTP 429")[0] == "transient"


def test_full_date_reset_uses_calendar_and_rolls_over_year():
    start = datetime(2026, 12, 31, 21, 0).astimezone()
    due = start + timedelta(hours=4, minutes=46)
    error = QUOTA + "Jan 1st, 2027 1:45 AM."
    assert not supervisor.quota_due(error, start.isoformat(), due - timedelta(seconds=1))
    assert supervisor.quota_due(error, start.isoformat(), due)
    assert not supervisor.quota_due(QUOTA + "Jan 3rd, 2027 1:45 AM.", start.isoformat(), due)
    assert not supervisor.quota_due(QUOTA + "Feb 30th, 2027 1:45 AM.", start.isoformat(), due)
    assert not supervisor.quota_due(QUOTA + "unknown", start.isoformat(), due)


def test_quota_wait_survives_restart_and_only_resumes_due_checkpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("WF_SUPERVISOR_MODE", raising=False)
    path = tmp_path / "test.db"
    start = datetime(2026, 12, 26, 23, 5).astimezone()
    monkeypatch.setattr(storage, "now", lambda: start.isoformat())
    s = failed_run(PlanStore(path), monkeypatch, QUOTA + "Dec 27th, 2026 1:45 AM.")
    store = PlanStore(path)
    storage.initialize(store)
    state = storage.read(store, s["id"])
    assert state["status"] == "failed"
    wait = state["provider_wait"]
    due = start + timedelta(hours=2, minutes=41)
    assert datetime.fromisoformat(wait["retry_at"]) == due
    assert not supervisor.workflow_action(state, now=due-timedelta(seconds=1))
    assert supervisor.workflow_action(state, now=due) == "resume"
    for changes in [dict(pause_requested=True), dict(status="paused"), dict(auto_supervise=False),
                    dict(stage="product"), dict(step_remaining=1), dict(turbo=False)]:
        assert not supervisor.workflow_action(dict(state, **changes), now=due)
    already = dict(action="resume", stage="architecture", quota_key=wait["key"])
    assert not supervisor.workflow_action(dict(state, supervisor_actions=[already]), now=due)
    assert not autonomy.planning_response(store, state)
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    assert not supervisor.workflow_action(state, now=due)


def test_unparseable_quota_does_not_call_debug_or_auto_resume(tmp_path, monkeypatch):
    state = failed_run(PlanStore(tmp_path / "test.db"), monkeypatch, QUOTA + "later.")
    assert not state.get("provider_wait")
    assert not supervisor.workflow_action(state)


def test_no_retry_advertised_when_supervision_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    state = failed_run(PlanStore(tmp_path / "plan.db"), monkeypatch, QUOTA + "3:24 AM.")
    assert "provider_wait" not in state


def test_repeat_clock_after_probe_is_not_tomorrows_reset(tmp_path, monkeypatch):
    start = datetime(2026, 12, 27, 2, 49).astimezone()
    monkeypatch.setattr(storage, "now", lambda: start.isoformat())
    s = failed_run(PlanStore(tmp_path / "plan.db"), monkeypatch, QUOTA + "3:24 AM.")
    s["supervisor_actions"] = [dict(action="resume", quota_key=s["provider_wait"]["key"])]
    s["executions"][-1]["ended_at"] = (start + timedelta(minutes=37)).isoformat()
    assert not recovery.provider_wait(s, s["error"])
    s["executions"][-1]["error"] = QUOTA + "5:00 AM."
    assert recovery.provider_wait(s, QUOTA + "5:00 AM.")


def test_planning_patch_quota_survives_and_noop_is_cached(tmp_path, monkeypatch):
    store = PlanStore(tmp_path / "plan.db")
    store.initialize()
    storage.initialize(store)
    rid = storage.create(store, "test", "text", {}, coordinated=True)["id"]
    storage.change(store, rid, "start", mutate=lambda s: s.update(
        stage="planning", turbo=True, auto_supervise=True, status="running"))
    answers = [QUOTA + "3:24 AM.", None]
    def repair(*args):
        error = answers.pop(0)
        if error:
            raise ValueError(error)
        return None, None
    monkeypatch.setattr(runtime, "_patch_plan_with_cli", repair)
    def patch(*args):
        return runtime.patch_plan(store, rid, "planning:1", dict(plan_id="p",revision=1),
                                  dict(tasks=[dict(id="t")]), {}, ["missing"])
    monkeypatch.setattr(runtime, "planning_work", patch)
    runtime.work(store,rid,None)
    state = storage.read(store,rid)
    assert state["provider_wait"]["node"] == "plan"
    assert patch() == patch() == (None, None)
    assert not answers and len(storage.read(store,rid)["executions"]) == 2


def test_stale_failure_and_force_stop_cannot_relaunch(tmp_path):
    calls = []
    store = SimpleNamespace(supervised_launch=lambda *a: calls.append(a))
    start = datetime.now().astimezone() - timedelta(minutes=10)
    due = start + timedelta(minutes=2)
    stamp = f"{due.hour % 12 or 12}:{due.minute:02d} {'PM' if due.hour >= 12 else 'AM'}."
    state = dict(checkpoint_id="cp", last_error=QUOTA + stamp, execution_limits=dict(caps={}))
    with closing(ExecutionCore(tmp_path)) as core:
        with core.db() as db:
            db.execute("INSERT INTO execution_events(run_id,type,body,created_at) VALUES(?,?,?,?)",
                       ("r", "execution.error", "{}", start.isoformat()))
            db.execute("INSERT INTO execution_pause VALUES ('r',2,'stop')")
        assert not supervisor.resume_quota(store, core, "r", state)
        assert not calls


def test_reviewed_history_no_longer_blocks_but_open_decisions_do():
    current = dict(draft=dict(spec={"title": "plans"}, disagreements=["旧方案已按用户答复撤回"]),
                   discussion_notes=["旧方案已按用户答复撤回"], questions=[],
                   review=dict(passed=True, verified_answers=[dict(issue_id="Q3", evidence="已落实多方案")]))
    state = dict(stage="requirements", coordinated=True, turbo=True, status="awaiting_confirmation",
                 stages=dict(requirements=current), answers=[dict(stage_id="requirements", action="answer")])
    assert supervisor.turbo_next(state) == "confirm"
    for update in [dict(questions=["open"]), dict(discussion_notes=[]),
                   dict(review=dict(passed=True, issues=[dict(requires_user=True)])),
                   dict(review=dict(passed=True, issues=[dict(severity="blocking")])),
                   dict(draft=dict(current["draft"], decision_requests=[dict(id="Q4")])),
                   dict(draft=dict(current["draft"], decisions=[dict(disposition="needs_evidence")]))]:
        alternate = dict(state, stages=dict(requirements=dict(current, **update)))
        assert not supervisor.turbo_next(alternate)
    assert not supervisor.turbo_next(dict(state,roundtable_messages=[dict(id="new",stage="requirements")]))


def stock_conflict():
    old = "409 INSUFFICIENT_BALANCE_OR_STOCK"
    question = f"项目库存不变量要求库存不足返回 {old}，接口契约要求 409 OUT_OF_STOCK。采用哪个错误码？"
    draft = dict(questions=[question,"是否开放预约？"], summary="库存不足错误码存在冲突，需用户决定。",
                 disagreements=["库存不足错误码冲突，等待 Q1 人工选择。","Q10 需确认"],
                 decision_requests=[dict(id="Q1", category="constraint", question=question),
                                    dict(id="Q10", category="scope", question="是否开放预约？")],
                 spec=dict(design_items=[
                     dict(id="I9", description="未登录返回 401；库存不足错误码待 Q1 决定；归还必须幂等。"),
                     dict(id="I15", description=f"保留验收。项目库存不变量要求 {old}，而接口契约指定 409 OUT_OF_STOCK；这是未解决的规范冲突，须由用户选择。")]))
    return dict(turbo=True, auto_supervise=True, coordinated=True, stage="architecture", status="needs_resolution",
                project_rules=dict(rule_source="auto", status="draft", revision=1, change_log=[dict(actor="system")],
                    domain_invariants=[dict(invariant_id="INV-NONNEG-STOCK",entity="stock",expected_error_code=old)]),
                detailed_design=dict(db_ddl=[dict(table="stock",sql="stock INTEGER")],
                                     api_contracts=[dict(path="/orders",error_codes=["409 OUT_OF_STOCK"])]),
                contract_reviews={"architecture":{"passed":True}},
                stages=dict(architecture=dict(draft=draft,discussion=[1],review=dict(issues=[]))))


def test_reconcile_replaces_stale_decision_and_requires_new_review():
    state = stock_conflict()
    original = deepcopy(state["stages"]["architecture"]["draft"])
    supervisor.reconcile_contract(state)
    cur = state["stages"]["architecture"]
    updated = cur["repair_draft"]
    assert updated["questions"] == ["是否开放预约？"]
    assert [q["id"] for q in updated["decision_requests"]] == ["Q10"]
    assert updated["disagreements"] == ["Q10 需确认"]
    a, b = [x["description"] for x in updated["spec"]["design_items"]]
    assert "401" in a and "归还必须幂等" in a and "保留验收" in b
    assert "409 OUT_OF_STOCK" in a and "409 OUT_OF_STOCK" in b
    assert "Q1" not in a and "未解决" not in b and "INSUFFICIENT" not in b
    assert b.count("409 OUT_OF_STOCK") == 1
    assert "冲突" not in updated["summary"]
    assert cur["draft"] == original and "architecture" not in state["contract_reviews"]
    assert state["status"] == "running" and not supervisor.turbo_next(state)


def test_ambiguous_contract_and_user_rules_remain_blocked():
    for variant in ("ambiguous", "frozen", "manual"):
        state = stock_conflict()
        if variant == "ambiguous":
            state["detailed_design"]["api_contracts"][0]["error_codes"].append("409 INSUFFICIENT_STOCK")
        elif variant == "manual":
            state["project_rules"]["change_log"].append(dict(actor="user"))
        else:
            state["project_rules"]["status"] = "frozen"
        with pytest.raises(ValueError):
            supervisor.reconcile_contract(state)


def test_no_fourth_rewrite_on_restart(tmp_path, monkeypatch):
    calls = []
    def reject(name, code, failures, ctx, *args):
        calls.append(ctx["repair_strategy"])
        raise ValueError("invalid edit")
    monkeypatch.setattr(qa, "_repair", reject)
    monkeypatch.setattr(qa.gate, "test_errors", lambda *a: ["missing assertion"])
    monkeypatch.setattr(qa.debug_agent, "enabled", lambda: True)
    monkeypatch.setattr(qa.debug_agent, "max_rounds", lambda: 3)
    for key in ("draft", "draft", "draft", "changed"):
        with closing(ExecutionCore(tmp_path)) as core:
            with pytest.raises(ValueError, match="invalid edit") as err:
                qa.review("test.py", "def test_ac_a(): assert ok", {}, [({}, dict(ac_id="A"))],
                          None, {}, qa.Progress(core,"r",key), lambda _: {}, lambda _: None,
                          lambda _: None, core, "r", autonomous=True)
            autonomy.recover(SimpleNamespace(), core, dict(status="failed", run_id="r",
                options=dict(turbo=True,auto_supervise=True,recovery=True), last_error=str(err.value)))
            assert recovery.classify(err.value)[0] == "repair_exhausted"
    assert calls == ["local","context","rewrite"] * 2


def test_invalid_saved_draft_fails_once_before_any_item_repair(tmp_path, monkeypatch):
    with closing(ExecutionCore(tmp_path)) as core:
        progress = qa.Progress(core,"r","draft")
        progress.save("   broken", {})
        with pytest.raises(ValueError, match="test.py:1"):
            qa.review("test.py", "", {}, [({},dict(ac_id=k)) for k in "ABCD"], None, {}, progress,
                      lambda _: pytest.fail("should not dispatch per-criterion repair"),
                      lambda _: None, lambda _: None, core, "r")


def test_user_pause_cancels_scheduled_retry(tmp_path, monkeypatch):
    from fastapi import BackgroundTasks
    from backend.studio import api
    store = PlanStore(tmp_path / "plan.db")
    state = failed_run(store, monkeypatch, QUOTA + "3:24 AM.")
    api.studio_router(store, SimpleNamespace(routes=[]), SimpleNamespace(routes=[]))
    result = store.supervised_command(state["id"], api.Command(
        action="pause", expected_sequence=state["sequence"]), BackgroundTasks())
    assert result["status"] == "paused" and not result.get("provider_wait")
    assert not supervisor.workflow_action(result)


def test_due_retry_runs_actual_command_once_after_restart(tmp_path, monkeypatch):
    from backend.studio import api
    store = PlanStore(tmp_path / "plan.db")
    start = datetime.now().astimezone() - timedelta(minutes=10)
    monkeypatch.setattr(storage, "now", lambda: start.isoformat())
    monkeypatch.setattr(api, "live_llm_env_ready", lambda: True)
    monkeypatch.setenv("WF_SUPERVISOR_MODE","bounded")
    error = QUOTA + f"{start.hour % 12 or 12}:{start.minute:02d} {'PM' if start.hour >= 12 else 'AM'}."
    state = failed_run(store, monkeypatch, error)
    rid = state["id"]
    storage.change(store, rid, "legacy", mutate=lambda s: s.pop("provider_wait"))
    api.studio_router(store, SimpleNamespace(routes=[]), SimpleNamespace(routes=[]))
    turns = iter([False, False, True])
    stop = SimpleNamespace(wait=lambda n: next(turns), is_set=lambda: False)
    supervisor.supervise_run(store, rid, stop)
    current = storage.read(store,rid)
    assert current["status"] == "failed" and len(current["executions"]) == 2
    assert len(current["supervisor_actions"]) == 1
    assert current["supervisor_actions"][0]["quota_key"] == state["provider_wait"]["key"]
    assert not current.get("provider_wait")


def test_repeat_diagnosis_ignores_ports_and_timing_but_not_new_evidence(tmp_path):
    launched = []
    store = SimpleNamespace(supervised_launch=lambda rid,body: launched.append(rid))
    with closing(ExecutionCore(tmp_path)) as core:
        core.graph = SimpleNamespace(get_state=lambda cfg: SimpleNamespace(next=("contract",)))
        state = dict(status="failed", run_id="r", main_commit="sha",
                     options=dict(turbo=True,auto_supervise=True,recovery=True,acceptance_digest="v1"),
                     execution_limits=dict(caps={}))
        for port in [8451,8222,8233]:
            state["last_error"] = f"assert wrong response 127.0.0.1:{port} after {port}ms"
            autonomy.recover(store, core, state)
        assert launched == ["r"]
        state["options"]["acceptance_digest"] = "v2"
        autonomy.recover(store,core,state)
        assert launched == ["r","r"]


@pytest.mark.parametrize("error", [QUOTA + "3:24 AM.", "HTTP 402"])
def test_provider_failure_is_not_a_code_repair(tmp_path, monkeypatch, error):
    from backend.studio import coding_worker, debug_agent, execution_core
    from backend.app.planner.models import ProviderError
    monkeypatch.setattr(debug_agent, "enabled", lambda: True)
    monkeypatch.setattr(execution_core, "run_route", lambda *a: [])
    monkeypatch.setattr(coding_worker, "generate", lambda *args: dict(error=error))
    with closing(ExecutionCore(tmp_path)) as core:
        assert not debug_agent.should_auto_invoke(core, "r", "wp", "quota", ["a.py"])
        sandbox = SimpleNamespace(worktree=lambda key: None)
        monkeypatch.setattr(core, "workspace", lambda rid: sandbox)
        with pytest.raises(ProviderError, match="usage limit|HTTP 402"):
            core._generate(dict(run_id="r", lane=dict(id="wp",allowed_files=["a.py"]),
                                options={"recovery": True}, constraints=[]))


def test_review_stops_admission_on_quota_and_persists_earlier_success(monkeypatch):
    from threading import Event
    from backend.studio import review_cache
    monkeypatch.setenv("WF_REVIEW_CONCURRENCY","2")
    blocked, saved = Event(), []
    calls = []
    def call(i):
        calls.append(i)
        if i == 0:
            assert blocked.wait(3), "second result was held behind an earlier slow request"
            raise ValueError(QUOTA + "3:24 AM.")
        return i
    def persist(i, result):
        saved.append(result)
        blocked.set()
    with pytest.raises(ValueError, match="usage limit"):
        review_cache.execute(SimpleNamespace(review_thread_safe=True), range(2),
                             dict(chunks=[{}, {}]), call, on_result=persist)
    assert saved == [1] and sorted(calls) == [0,1]


def test_known_structural_problem_does_not_spend_model_audit(monkeypatch):
    from backend.studio import contract_gate as cg
    doc = dict(workstreams=[dict(id="WP1", owned_files=["tests/t.py"])],rules=[])
    plan = dict(tasks=[dict(id=k,test_files=["tests/t.py"]) for k in ("a","b")])
    monkeypatch.setattr(cg,"audit",lambda *a,**k:pytest.fail("structural failure should be first"))
    matrix, errors = runtime.audit_plan(None,"r",{},doc,plan)
    assert matrix["rows"] == [] and len(errors)==1 and "tests/t.py" in errors[0]
    assert not cg.valid(matrix,doc,"planning",plan)


def test_parallel_review_saves_inflight_result_without_dispatching_more(monkeypatch):
    from threading import Event
    from backend.studio import review_cache
    monkeypatch.setenv("WF_REVIEW_CONCURRENCY", "2")
    started, failed = Event(), Event()
    calls, saved = [], []
    original = review_cache.wait
    def wait(*args, **kwargs):
        result = original(*args, **kwargs)
        failed.set()
        return result
    monkeypatch.setattr(review_cache, "wait", wait)
    def call(i):
        calls.append(i)
        if i == 0:
            assert started.wait(3)
            raise ValueError(QUOTA + "3:24 AM.")
        started.set()
        assert failed.wait(3)
        return i
    with pytest.raises(ValueError, match="usage limit"):
        review_cache.execute(SimpleNamespace(review_thread_safe=True), range(6),
                             dict(chunks=[{} for _ in range(6)]), call,
                             on_result=lambda i, value: saved.append(value))
    assert saved == [1] and sorted(calls) == [0,1]


def test_execution_claim_precedes_launch_and_rejects_stale_errors(tmp_path, monkeypatch):
    import json
    state = dict(checkpoint_id="cp", last_error=QUOTA+"1:45 AM.", execution_limits=dict(caps={}))
    claims = []
    monkeypatch.setattr(supervisor, "quota_due", lambda *a: True)
    with closing(ExecutionCore(tmp_path)) as core:
        def start(rid, body):
            claims.append(rid)
            if len(claims) == 1:
                assert not supervisor.resume_quota(store, core, rid, state)
        store = SimpleNamespace(supervised_launch=start)
        with core.db() as db:
            db.execute("INSERT INTO execution_events(run_id,type,body) VALUES('r','execution.error',?)",
                       (json.dumps(dict(error="new failure")),))
        assert not supervisor.resume_quota(store, core,"r",state)
        core.emit("r", "execution.error", dict(error=state["last_error"]))
        assert supervisor.resume_quota(store, core, "r", state)
        assert claims == ["r"]


def test_mixed_business_decision_not_closed_by_code_sync():
    state = stock_conflict()
    draft = state["stages"]["architecture"]["draft"]
    draft["questions"][0] += "是否允许负库存"
    draft["decision_requests"][0]["question"] = draft["questions"][0]
    supervisor.reconcile_contract(state)
    assert len(state["stages"]["architecture"]["repair_draft"]["decision_requests"]) == 2


def test_reconciliation_retains_other_open_issues_in_the_same_note():
    state = stock_conflict()
    draft = state["stages"]["architecture"]["draft"]
    draft["disagreements"][0] += "还需确认是否允许预约。"
    supervisor.reconcile_contract(state)
    notes = state["stages"]["architecture"]["repair_draft"]["disagreements"]
    assert any("是否允许预约" in note for note in notes)


def test_business_error_code_not_billed_as_provider_error():
    assert recovery.classify("契约冲突 409 INSUFFICIENT_BALANCE_OR_STOCK")[0] == "contract"
    assert recovery.classify("insufficient_balance")[0] == "billing"


def test_plan_review_bound_to_artifact_and_contract(tmp_path, monkeypatch):
    store = PlanStore(tmp_path / "plan.db")
    store.initialize()
    storage.initialize(store)
    rid = storage.create(store, "test", "text", {}, coordinated=True)["id"]
    calls = []
    def audit(*args, **kwargs):
        calls.append(1)
        return dict(rows=[dict(passed=False, evidence="missing", ac_id="X")])
    monkeypatch.setattr(runtime.cg, "audit", audit)
    doc = dict(workstreams=[], rules=[])
    plan = dict(tasks=[dict(id="t", acceptance=["initial"])])
    runtime.audit_plan(store,rid,{},doc,plan)
    runtime.audit_plan(store,rid,{},doc,dict(plan,revision=2))
    assert len(calls)==1
    plan["tasks"][0]["acceptance"].append("new")
    runtime.audit_plan(store,rid,{},doc,plan)
    runtime.audit_plan(store,rid,{},dict(doc,version=2),plan)
    assert len(calls)==3


def test_replay_normalized_plan_after_interrupted_review(tmp_path):
    from backend import workflow
    store = PlanStore(tmp_path / "plan.db")
    store.initialize()
    workflow.initialize(store)
    storage.initialize(store)
    rid = storage.create(store, "test", "text", {}, coordinated=True)["id"]
    state = storage.change(store, rid, "start", mutate=lambda s: s.update(
        stage="planning", turbo=True, auto_supervise=True, status="running"))
    doc = dict(workstreams=[], rules=[])
    tasks = [dict(id=k, kind=k, test_files=["tests/test_api.py"])
             for k in ("verification", "integration")]
    ref = dict(plan_id="chat-demo", revision=1)
    plan = dict(tasks=tasks, workstreams=[])
    first = runtime._prepare_audit(store, ref, plan, state, doc)
    assert first[0]["revision"] == 2 and not first[1]["tasks"][1]["test_files"]
    reopened = PlanStore(store.path)
    assert runtime._prepare_audit(reopened, ref, plan, storage.read(reopened,rid), doc) == first
    assert reopened.read("chat-demo")["revision"] == 2


def test_expired_or_invalid_wait_cannot_be_replayed(tmp_path, monkeypatch):
    start = datetime(2026, 12, 26, 23, 5).astimezone()
    monkeypatch.setattr(storage, "now", lambda: start.isoformat())
    state = failed_run(PlanStore(tmp_path / "test.db"), monkeypatch, QUOTA + "Dec 27th, 2026 1:45 AM.")
    assert not supervisor.workflow_action(state, now=start+timedelta(days=4))
    state["executions"][-1]["id"]="replacement"
    assert not supervisor.workflow_action(state, now=start+timedelta(hours=3))
    assert not supervisor.quota_due(QUOTA + "JanuaryBad 1st, 2027 1:45 AM.", start.isoformat(),
                                    datetime(2027, 1, 1, 3).astimezone())

