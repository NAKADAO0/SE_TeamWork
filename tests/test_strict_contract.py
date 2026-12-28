import json
from copy import deepcopy
from pathlib import Path

import pytest

from backend.studio import contract_gate as cg
from backend.studio.acceptance import freeze
from backend.studio.codegen.policy import compact_policy_for_prompt, compact_rules_for_design, resolve_project_rules
from backend.studio.structured_rules import StructuredRules


@pytest.fixture
def doc():
    path = Path(__file__).resolve().parents[1] / 'docs/sky-takeout-v1.2/05-project-rules.structured.json'
    return StructuredRules.model_validate_json(path.read_bytes()).model_dump()


class Reviewer:
    def __init__(self, doc):
        self.rows = [[a["ac_id"], True, "证据段落" + a["ac_id"]] for _, a in cg.criteria(doc)]

    def complete(self, messages):
        return json.dumps({"rows": self.rows})


def test_strict_context_and_freeze(doc):
    design = json.loads((Path(__file__).resolve().parents[1] / 'docs/sky-takeout-v1.2/07-detailed-design.json').read_text(encoding='utf8'))
    state = dict(detailed_design=design, project_rules=dict(structured=doc, rule_source="upload"))
    book = resolve_project_rules(state)
    for view in (compact_rules_for_design(book), compact_policy_for_prompt(compact_policy_for_prompt(book))):
        assert len(view['strict_contract']['contract']['rules']) == 41
        assert len(view['strict_contract']['required_tests']) == 60
    opts = dict(project_policy=book)
    freeze(design, None, opts)
    assert opts["project_policy"]["structured"] == doc
    book['detailed_rules'][-1]['enabled'] = False
    assert resolve_project_rules(dict(state, project_rules=book))['detailed_rules'][-1]['enabled']


def test_audit_closed(doc):
    draft = {"summary": " ".join("证据段落"+a["ac_id"] for _,a in cg.criteria(doc))}
    provider = Reviewer(doc)
    def checked():
        return cg.audit(doc, "architecture", draft, provider=provider)
    m = checked()
    assert cg.valid(m, doc, "architecture", draft)
    assert not cg.valid(m, doc, "architecture", {"summary": "修改"})
    assert not cg.valid(m, dict(doc, executor="changed"), "architecture", draft)
    provider.rows[-1][2] = "实际并不存在的内容"
    assert len(cg.failures(checked())) == 1
    provider.rows[-1] = provider.rows[0]
    assert len(cg.failures(checked())) == 60
    provider.rows.pop()
    assert len(cg.failures(checked())) == 60


def test_no_test_no_pass(doc, tmp_path):
    report = dict(commit_sha="head", test_summary=dict(passed_cases=[], coverage=79,
                  coverage_source="coverage.py"), smoke_scenarios=[])
    results = cg.final_review(doc, tmp_path, report, Reviewer(doc))
    assert sum(not x['passed'] for x in results) == 71
    assert not cg.verified(doc, report)
    assert cg.test_errors(cg.criteria(doc), 'def test_ac_arch_01_1(): assert True')
    assert cg.ownership_errors(doc, {"tasks":[]})


def test_duplicate_ac(doc):
    bad = deepcopy(doc)
    bad["rules"][1]["acceptance_criteria"][0]["ac_id"] = doc["rules"][0]["acceptance_criteria"][0]["ac_id"]
    with pytest.raises(ValueError):
        StructuredRules.model_validate(bad)

def test_planning_repairs_missing_owner_before_compile(doc, monkeypatch):
    from backend.studio import runtime
    from types import SimpleNamespace
    arch = {"summary": " ".join("证据段落"+a["ac_id"] for _,a in cg.criteria(doc))}
    reviewer = Reviewer(doc)
    matrix = cg.audit(doc, "architecture", arch, provider=reviewer)
    state = dict(spec={}, project_rules={"structured":doc}, stages={"architecture":{"draft":arch}},
                 contract_reviews={"architecture":matrix})
    plan = dict(tasks=[dict(id="T", title=arch["summary"], target_files=[])], workstreams=[])
    plan.update(proposal_handoff={"previous_plan": {"spec": "history"}}, trace={"attempts": 1})
    calls = []
    def propose(ref, handoff):
        calls.append(handoff)
        if len(calls) == 2:
            assert set(handoff["previous_plan"]) == {"tasks", "workstreams"}
            assert "必须由一个任务负责" in handoff["mandatory_corrections"][0]
            plan["tasks"][0]["target_files"] = sum(cg.files_by_stream(doc).values(), [])
        return dict(plan_id="p",revision=len(calls))
    monkeypatch.setattr(runtime, "checkpoint", lambda *_:state)
    monkeypatch.setattr(runtime, "pm_handoff", lambda _: {})
    monkeypatch.setattr(runtime, "operation", lambda *args:args[4]())
    monkeypatch.setattr(runtime.db, "change", lambda *args:args[4](state))
    monkeypatch.setattr(runtime, "resolve_project_rules", lambda *args:state["project_rules"])
    monkeypatch.setattr(cg.chat_models, "provider", lambda *args, **kwargs:reviewer)
    adapter = SimpleNamespace(create_spec=lambda _: {}, plan=propose, validate=lambda _: {},
                              compile=lambda ref: {"compiled":ref["revision"]==2})
    runtime.planning_work(SimpleNamespace(read=lambda *_:{"plan":plan}), "test", adapter)
    assert len(calls) == 2
    assert state["status"] == "awaiting_confirmation"
    assert cg.valid(state["contract_reviews"]["planning"], doc, "planning", plan)


def test_architecture_auto_repair_and_exhaustion(doc, monkeypatch):
    from backend.studio import runtime
    from types import SimpleNamespace
    reviewer = Reviewer(doc)
    state = dict(id="test", source="", input_mode="requirements", stage="architecture", spec={},
                 stages={"architecture":{}}, feedback=[], answers=[], executions=[], project_rules={"structured":doc})
    attempts = []
    monkeypatch.setattr(runtime, "checkpoint", lambda *_:state)
    monkeypatch.setattr(runtime, "resolve_project_rules", lambda *_:state["project_rules"])
    monkeypatch.setattr(runtime, "budget", lambda *_:dict(used=0,limit=3))
    monkeypatch.setattr(runtime, "operation", lambda *args:args[4]())
    monkeypatch.setattr(runtime, "collect_proposals", lambda *_:[])
    monkeypatch.setattr(runtime, "_artifact", lambda *_:{})
    monkeypatch.setattr(runtime, "baseline_issues", lambda *_:[])
    monkeypatch.setattr(runtime, "remaining_requests", lambda *_:[])
    monkeypatch.setattr(runtime, "normalize_spec_dict", lambda s:s)
    monkeypatch.setattr(runtime, "gap_check_spec", lambda *_:dict(errors=[]))
    monkeypatch.setattr(runtime, "auto_records", lambda *_:[])
    monkeypatch.setattr(runtime.db, "change", lambda *args, **kw:(kw.get("mutate") or args[4])(state))
    monkeypatch.setattr(cg.chat_models, "provider", lambda *args, **kwargs:reviewer)
    def turn(store, rid, kind, context, *args):
        if kind == "specialists":
            return dict(roles=[])
        if kind == "review":
            return dict(passed=True, issues=[])
        attempts.append(context.get("review_feedback"))
        return dict(summary=" ".join("证据段落"+a["ac_id"] for _,a in cg.criteria(doc)),
                    spec={}, questions=[], disagreements=[], decisions=[])
    monkeypatch.setattr(runtime, "model_turn", turn)
    reviewer.rows[-1][1:] = [False, "缺少冷启动设计"]
    runtime.stage_work(SimpleNamespace(), "test")
    assert len(attempts) == 4 and all("冷启动" in str(x) for x in attempts[2:])
    assert state["status"] == "needs_resolution"
    assert not state["stages"]["architecture"]["review"]["passed"]

def test_citation_location_is_checked():
    data = {"spec":{"design_items":[{"id":"I21","description":"FastAPI 同源单体架构"}]}}
    assert cg.cited_text(data,'I21："FastAPI 同源单体架构"') == "FastAPI 同源单体架构"
    assert not cg.cited_text(data,'I22："FastAPI 同源单体架构"')
    assert not cg.cited_text(data,'I21："其他技术方案"')


def test_architecture_lead_receives_repair_findings(doc, monkeypatch):
    from backend.studio import runtime
    review = dict(passed=False, issues=[dict(message="补齐商家分类权限")])
    posts = [dict(id="p", role=dict(id="architect",name="架构"), summary="原讨论")]
    state = dict(id="test", source="", input_mode="requirements", stage="architecture",
                 coordinated=True, stages={"architecture":dict(seed_discussion=posts,repair_review=review)},
                 answers=[], spec={}, executions=[], project_rules={"structured":doc})
    monkeypatch.setattr(runtime, "checkpoint", lambda *_:state)
    monkeypatch.setattr(runtime, "resolve_project_rules", lambda *_:state["project_rules"])
    monkeypatch.setattr(runtime, "budget", lambda *_:dict(used=0,limit=3))
    monkeypatch.setattr(runtime.db, "change", lambda *args, **kw: None)
    monkeypatch.setattr(runtime, "operation", lambda *args:args[4]())
    def turn(store, rid, kind, context, *args):
        assert kind=="architecture_initial"
        assert context["review_feedback"] == review
        raise runtime.Paused()
    monkeypatch.setattr(runtime, "model_turn", turn)
    with pytest.raises(runtime.Paused):
        runtime.stage_work(None, "test")


def test_generated_flow_provenance_and_reassessment(monkeypatch):
    from backend.studio import runtime
    from backend.studio.structured_rules import generate
    from fastapi import HTTPException

    draft = dict(summary="订单模块负责交易", spec={})
    state = dict(id="r", stage="architecture", status="needs_resolution", spec={},
                 detailed_design=dict(title="订单", flows=[dict(name="交易", steps=["取消订单"])]))
    doc = generate(state).model_dump()
    state["project_rules"] = dict(rule_source="auto", structured=doc)
    issue = dict(id="AC-FLOW-01.1", severity="blocking", requires_user=False)
    state["stages"] = {"architecture": dict(draft=draft, review=dict(
        reported_passed=True, passed=False, issues=[issue]))}
    old = dict(contract=cg.fingerprint(doc), artifact=cg.fingerprint(cg.artifact("architecture", draft)),
               rows=[dict(ac_id="FLOW-01.1", passed=False, evidence="无法定位审计引用：取消订单")])
    state["contract_reviews"] = {"architecture": old}
    monkeypatch.setattr(runtime, "baseline_issues", lambda *_: [])
    monkeypatch.setattr(runtime, "gap_check_spec", lambda *_: {"errors": []})
    monkeypatch.setattr(runtime, "normalize_spec_dict", lambda data: data)
    monkeypatch.setattr(runtime, "remaining_requests", lambda *_: [])
    blocked = deepcopy(state)
    blocked["contract_reviews"]["architecture"]["rows"][0]["evidence"] = "缺少取消入口"
    with pytest.raises(HTTPException):
        runtime.reassess_stage(blocked)
    runtime.reassess_stage(state)
    assert state["status"] == "awaiting_confirmation"
    assert cg.architecture_valid(state)
    assert state["contract_reviews"]["architecture"]["deferred_to_tests"] == ["FLOW-01.1"]
    assert not cg.valid(state["contract_reviews"]["architecture"], doc, "planning", draft)
    assert not cg.architecture_valid(dict(state, project_rules=dict(rule_source="upload", structured=doc)))
    state["detailed_design"]["flows"][0]["steps"] = ["禁止取消"]
    assert not cg.architecture_valid(state)


def test_architecture_retries_only_invalid_quotes(doc, monkeypatch):
    seen = []
    class PartialReviewer:
        def complete(self, messages):
            ids = [row["criterion"]["ac_id"] for row in json.loads(messages[-1]["content"])["checks"]]
            seen.append(ids)
            return json.dumps({"rows": [[key, True, "错误引文" if len(seen)==1 and key==ids[0]
                                         else "真实证据段落"+key] for key in ids]})
    monkeypatch.setattr(cg.chat_models, "provider", lambda *a, **k: PartialReviewer())
    draft = dict(summary=" ".join("真实证据段落"+a["ac_id"] for _, a in cg.criteria(doc)))
    state = dict(project_rules=dict(rule_source="upload", structured=doc))
    checked = cg.architecture_review(state, draft)
    assert cg.valid(checked, doc, "architecture", draft)
    assert cg.architecture_review(state, draft, checked) == checked
    assert list(map(len, seen)) == [60, 1]


def test_generated_interfaces_have_one_source():
    from backend.studio.models import DetailedDesign
    path = Path(__file__).resolve().parents[1] / "docs/sky-takeout-v1.2/07-detailed-design.json"
    design = json.loads(path.read_text())
    design.pop("interfaces")
    result = DetailedDesign.model_validate(design)
    assert [i.path for i in result.interfaces] == [f"{c.method} {c.path}" for c in result.api_contracts]
    design["api_contracts"].append(design["api_contracts"][0])
    with pytest.raises(ValueError):
        DetailedDesign.model_validate(design)

def test_planner_retry_does_not_resend_saved_handoffs():
    from backend.app.planner.prompt import build_messages, build_repair_messages
    output = dict(tasks=[{"id": "T1"}], workstreams=[{"id": "WP1"}], assumptions=["中文 内容"], clarifications=[])
    packet = dict(previous_plan=dict(output, proposal_handoff={"previous_plan": "nested"}, spec={}, trace={}),
                  mandatory_corrections=["修订 T1"], detailed_design={"entities": ["Order"]})
    saved = deepcopy(packet)
    for messages in (build_messages({}, {}, {}, packet), build_repair_messages({}, {}, {}, "{}", [], packet)):
        text = messages[1]["content"]
        assert json.loads(text)["proposal_handoff"] == dict(packet, previous_plan=output)
        assert text == json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    assert packet == saved


def test_planning_rechecks_bad_quotes_without_waiving_global_limit(doc, monkeypatch):
    ids = [a["ac_id"] for _, a in cg.criteria(doc)]
    seen = []

    class Reviewer:
        def complete(self, messages):
            keys = [c["criterion"]["ac_id"] for c in json.loads(messages[1]["content"])["checks"]]
            seen.append(keys)
            if len(seen) == 1:
                return json.dumps({"rows": [[k, k != ids[-1], "共同证据段落" if k in ids[:4]
                                             else "不存在的引用" if k == ids[4]
                                             else "独立证据段落" + k] for k in keys]})
            return json.dumps({"rows": [[k, True, "共同证据段落"] for k in keys]})

    monkeypatch.setattr(cg.chat_models, "provider", lambda *a, **kw: Reviewer())
    plan = dict(tasks=[dict(title="共同证据段落 " + " ".join("独立证据段落"+k for k in ids))])
    matrix = cg.reviewed_artifact(doc, "planning", plan)
    assert seen == [ids, [ids[4]]]
    assert [r["ac_id"] for r in matrix["rows"] if not r["passed"]] == ids[:5] + ids[-1:]


def test_directory_ownership_reports_all_conflicting_writers():
    rules = dict(workstreams=[dict(id="WP1", owned_files=["src"])])
    plan = dict(tasks=[dict(id="A", target_files=["src"]), dict(id="B", test_files=["src"])])
    assert "A、B" in cg.ownership_errors(rules, plan)[0]
    plan["tasks"][1]["test_files"] = []
    assert not cg.ownership_errors(rules, plan)
