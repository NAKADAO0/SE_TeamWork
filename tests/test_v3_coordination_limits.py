"""No model calls: exercise V3 coordination, split replay and run-wide metering."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from backend.app.planner.models import ProviderError
from backend.studio.chat_ledger import Blocked
from backend.studio.convergence import remaining_requests, topic_key
from backend.studio.coordination import merge_questions
from backend.studio.output_limits import is_truncated, sections_for, split_sections


def request(id, **changes):
    return dict(dict(id=id, topic_key="offline", question="离线可以接单吗？", category="scope",
                     options=[{"label": "是"}, {"label": "否"}], recommendation="否",
                     impact="影响接单规则", requirement_ids=["R1"]), **changes)


def draft(*requests, **changes):
    return dict(dict(summary="架构决策", spec={}, questions=[r["question"] for r in requests],
                     decision_requests=list(requests), decisions=[], ai_decisions=[]), **changes)


def test_merge_exact_contracts_with_stable_source_ids_not_just_matching_topic_or_text():
    base = request("D1")
    requests = (base, dict(base, id="P1"), dict(base, id="D2", constraint_quote="必须离线接单"),
                dict(base, id="D3", requirement_ids=["R2"]))
    source = draft(*requests)
    untouched = deepcopy(source)
    result = merge_questions(source, {}, stage="architecture")
    assert source == untouched
    assert [r["id"] for r in result["decision_requests"]] == ["D1", "D2", "D3"]
    assert len(set(r["topic_key"] for r in result["decision_requests"])) == 3
    groups = result["coordination"]["questions"]
    assert [[s["id"] for s in g["sources"]] for g in groups] == [["D1", "P1"], ["D2"], ["D3"]]
    # New obligation is not suppressed by the earlier public topic's answer.
    ledger = [{"key": topic_key(result["decision_requests"][0]), "stage_id": "architecture",
               "status": "answered", "answer": "第一期不支持离线"}]
    state = {"decision_ledger": ledger, "stage_budgets": {"architecture": {"used": 1, "limit": 2}}}
    revisited = merge_questions(source, state)
    assert [q["id"] for q in remaining_requests(state, "architecture", revisited)] == ["D2", "D3"]
    assert [q["status"] for q in revisited["coordination"]["questions"]] == ["answered", "open", "open"]
    assert len(ledger) == 1 and state["stage_budgets"]["architecture"]["used"] == 1
    assert merge_questions(source, state, stage="product")["coordination"]["questions"][0]["status"] == "open"


def test_technical_delegation_preserves_provenance_and_does_not_weaken_review_or_user_authority():
    tech = request("D1", category="ordinary", team_detail="test_setup", question="如何建测试夹具？",
                   recommendation="使用隔离数据库")
    hard = dict(tech, id="R1", category="constraint", constraint_quote="必须使用现有数据库")
    recommendations = dict(tech, id="R2", category="ordinary", recommendation="")
    result = merge_questions(draft(tech, dict(tech, id="D2"), hard, recommendations,
                                   spec={"constraints": ["必须使用现有数据库"]}), {})
    assert [q["id"] for q in result["decision_requests"]] == ["R1", "R2"]
    assert len(result["ai_decisions"]) == 1
    assert result["ai_decisions"][0]["choice"] == "使用隔离数据库"
    assert result["spec"] == {"constraints": ["必须使用现有数据库"]}
    assert [s["id"] for s in result["coordination"]["delegated"][0]["sources"]] == ["D1", "D2"]
    assert "passed" not in result and "review" not in result


def test_unstructured_questions_are_not_lost_and_duplicate_ids_rejected():
    source = draft(request("Q1"), questions=["离线可以接单吗？", "选择上架渠道？"])
    assert [q["id"] for q in merge_questions(source, {})["decision_requests"]] == ["Q1", "Q2"]
    with pytest.raises(ValueError, match="ID 重复"):
        merge_questions(draft(request("A"), request("A", topic_key="other")), {})
    too_many = draft(questions=[str(i) for i in range(6)])
    with pytest.raises(ValidationError):
        merge_questions(too_many, {})


DATA = {"entities": [], "shared_types": {}, "enums": {}}
STATES = {"state_machines": [], "invariants": []}


def test_success_is_one_metered_call_and_oversized_group_is_split_only_at_declared_boundary():
    calls = []
    def ok(name):
        calls.append(name)
        return {**DATA, **STATES}
    assert split_sections("v3_domain", ok) == {**DATA, **STATES}
    assert calls == ["v3_domain"]

    def full(name):
        calls.append(name)
        if name == "v3_domain":
            raise ProviderError("模型输出被截断（finish_reason=length）")
        return DATA if name == "v3_data_model" else STATES
    emitted = []
    calls.clear()
    result = split_sections("v3_domain", full, on_split=lambda g, children: emitted.append((g, children)))
    assert result == {**DATA, **STATES}
    assert calls == ["v3_domain", "v3_data_model", "v3_states"]
    assert emitted == [("v3_domain", sections_for("v3_domain"))]


def test_pause_resume_reuses_split_decision_and_first_complete_child_without_spending_twice():
    checkpoints, calls = {}, []
    def run(key, fn):
        if key not in checkpoints:
            checkpoints[key] = fn()
        return checkpoints[key]
    def invoke(key):
        calls.append(key)
        if key == "v3_domain":
            raise ProviderError("finish_reason=length")
        if key == "v3_states" and calls.count(key) == 1:
            raise Blocked("blocked_budget", key, "calls")
        return STATES if key == "v3_states" else DATA

    with pytest.raises(Blocked) as err:
        split_sections("v3_domain", invoke, checkpoint=run)
    assert err.value.code == "blocked_budget"
    assert set(checkpoints) == {"v3_domain", "v3_data_model"}
    result = split_sections("v3_domain", invoke, checkpoint=run)
    assert calls == ["v3_domain", "v3_data_model", "v3_states", "v3_states"]
    assert checkpoints["v3_domain"]["action"] == "split" and result == {**DATA, **STATES}


@pytest.mark.parametrize("error", [ProviderError("context length exceeded"), ProviderError("模型响应缺少 content"),
                                   ProviderError("HTTP 401"), ValueError("finish_reason=length"),
                                   Blocked("blocked_budget", "design", "output_tokens")])
def test_no_retry_or_split_on_unrelated_error(error):
    calls = []
    def invoke(key):
        calls.append(key)
        raise error
    assert not is_truncated(error)
    with pytest.raises(type(error)):
        split_sections("v3_interactions", invoke)
    assert calls == ["v3_interactions"]


def test_invalid_model_or_checkpoint_cannot_forge_split_approval_or_lose_required_fields():
    with pytest.raises(ValidationError):
        split_sections("v3_domain", lambda _: {"action": "split", "reason": "output_length",
                                               "sections": list(sections_for("v3_domain"))})
    with pytest.raises(ValidationError):
        split_sections("v3_domain", lambda _: DATA)  # not a complete group
    with pytest.raises(ValueError, match="无效"):
        split_sections("v3_domain", lambda _: None,
                       checkpoint=lambda *_: {"action": "split", "sections": ["v3_any"]})
    with pytest.raises(KeyError):
        split_sections("v3_states", lambda _: None)


def test_child_truncation_propagates_without_second_level_of_fanout():
    calls = []
    def invoke(key):
        calls.append(key)
        raise ProviderError("finish_reason=length")
    with pytest.raises(ProviderError, match="finish_reason=length"):
        split_sections("v3_interactions", invoke)
    assert calls == ["v3_interactions", "v3_contracts"]
