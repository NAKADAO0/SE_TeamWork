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
    calls = []
    def propose(ref, handoff):
        calls.append(handoff)
        if len(calls) == 2:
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


def test_targeted_revision_reuses_discussion(doc, monkeypatch):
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
        assert kind=="synthesis"
        assert context["review_feedback"] == review
        assert context["proposals"] == posts
        raise runtime.Paused()
    monkeypatch.setattr(runtime, "model_turn", turn)
    with pytest.raises(runtime.Paused):
        runtime.stage_work(None, "test")
