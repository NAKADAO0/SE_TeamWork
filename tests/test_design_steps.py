"""Offline checks for bounded repairs and frozen architecture."""
import copy
from collections import Counter

import pytest
from pydantic import ValidationError

from backend.studio import runtime, design_steps
from backend.studio.codegen.policy import compact_rules_for_design, resolve_project_rules

SPEC = dict(product="商城", modules=[dict(id="M", requirement_ids=["R"])],
            scope=dict(goal="完成订单"), requirements=[dict(id="R", acceptance="同一订单不得重复扣款")])
ARCH = dict(summary="单体", target_stack=dict(backend="fastapi"), repo_layout=[],
            boundaries=[dict(module_id="M", depends_on=[])], layers="应用层", communication="HTTP",
            constraints=["统一认证"])
PARTS = dict(
             data_model=dict(entities=[dict(name="Order", owner="M", constraints=["金额非负"], references=[],
                 fields=[dict(name="amount", type="int", description="分")])], shared_types={}, enums={}),
             states=dict(state_machines=[], invariants=[]), contracts=dict(api_contracts=[]),
             flows=dict(flows=[]))


@pytest.mark.parametrize("finding,expected", [("first", 2), ("always", 3), ("upstream", 1)])
def test_bounded_repair(monkeypatch, finding, expected):
    state = dict(spec=SPEC, stages=dict(architecture=dict(draft=dict(architecture=copy.deepcopy(ARCH)))))
    calls = Counter()
    def run(store, rid, kind, payload, role):
        calls[kind] += 1
        if kind == "design_check":
            step = "upstream" if finding == "upstream" else "contracts"
            errors = [] if finding == "first" and calls[kind] > 1 else [
                dict(step=step, evidence="同一订单不得重复扣款", message="支付幂等契约缺失")]
            return dict(summary="评审", blockers=errors)
        if kind == "design_repair":
            return dict(contracts=PARTS["contracts"])
        return {k:v for step in design_steps.GROUPS[kind] for k,v in PARTS[step].items()}
    monkeypatch.setattr(runtime,"model_turn",run)
    monkeypatch.setattr(runtime,"operation",lambda *args: args[4]())
    monkeypatch.setattr(runtime.db,"change",lambda *args: args[4](state))
    if finding == "first":
        assert runtime.design_parts(None,"rid",state,dict(project_rules={}, design_spec=SPEC),1)["entities"]
    else:
        with pytest.raises(runtime.Paused):
            runtime.design_parts(None,"rid",state,dict(project_rules={}, design_spec=SPEC),1)
        assert state["design_blockers"] and state["status"] == "paused"
    assert calls["design_check"] == expected
    assert calls["design_repair"] == expected - 1
    assert calls["domain"] == calls["interactions"] == 1
    assert state["stages"]["architecture"]["draft"]["architecture"] == ARCH


def test_constraints_and_references():
    parts = copy.deepcopy(PARTS)
    parts["flows"]["flows"] = [dict(name="支付",contract_ids=["missing"], transitions=[], module_ids=["M"], requirement_ids=["R"])]
    assert [i["step"] for i in design_steps.inspect(parts, SPEC, ARCH)] == ["flows"]
    state = dict(coordinated=True, spec=SPEC, stages=dict(architecture=dict(draft=dict(architecture=ARCH))),
                 detailed_design=design_steps.assemble(PARTS,SPEC,ARCH))
    rules = resolve_project_rules(state)
    assert not rules["domain_invariants"]
    def selected(module):
        return [r["requirement"] for r in compact_rules_for_design(rules,"development", module)["design_constraints"]]
    assert "金额非负" in selected("M")
    assert selected("other") == ["统一认证"]


def test_no_duplicate_reviewers():
    with pytest.raises(ValidationError, match="审查角色不能重复"):
        design_steps.Initial.model_validate(dict(ARCH, reviewers=["data","data"], infrastructure="认证",
            consistency="事务",decisions=[],boundaries=[dict(module_id="M",requirement_ids=["R"],responsibility="订单",depends_on=[],owns=[],directory="app")],
            repo_layout=[dict(path="app/main.py",owner_module="M",role="backend",responsibility="入口")]))


def test_real_schema_retry_only_reasks_reviewer(monkeypatch):
    import json
    from types import SimpleNamespace
    calls = []

    def complete(messages):
        calls.append(messages[0]["content"])
        evidence = "不存在的片段" if len(calls) == 1 else "同一订单不得重复扣款"
        return json.dumps(dict(summary="缺少幂等接口", blockers=[
            dict(step="contracts", evidence=evidence, message="缺少幂等接口")]))
    monkeypatch.setattr(runtime.chat_models, "provider", lambda *a, **k: SimpleNamespace(complete=complete, model="offline"))
    result = runtime.call_model("design_check", {"design_spec": SPEC}, {"id": "reviewer"})
    assert result["blockers"][0]["evidence"] == "同一订单不得重复扣款"
    assert len(calls) == 2 and all("独立评审" in c for c in calls)


def test_wrong_owner_and_illegal_transition():
    parts = copy.deepcopy(PARTS)
    parts["states"]["state_machines"] = [dict(entity="Order", enum="Status",
        transitions=[dict(source="open",target="missing",event="pay")])]
    arch = dict(boundaries=[dict(module_id="M", depends_on=[], owns=[]),
                            dict(module_id="payment", depends_on=["M"], owns=["Order"])])
    errors = design_steps.inspect(parts, SPEC, arch)
    assert {e["step"] for e in errors} == {"data_model","states"}


def test_architecture_allocates_modules_and_maps_requirements():
    spec = dict(SPEC, modules=[])
    plan = dict(ARCH, questions=[], responses=[], boundaries=[
        dict(module_id=mid, responsibility="订单", requirement_ids=["R"], directory=mid,
             depends_on=[], owns=[]) for mid in ("client", "orders")])
    design_steps.check_architecture(plan, spec)
    assert [m["id"] for m in design_steps.synthesis(plan, spec)["spec"]["modules"]] == ["client", "orders"]
    assert spec["modules"] == []
    plan["boundaries"][0]["requirement_ids"] = ["unknown"]
    with pytest.raises(ValueError, match="需求"):
        design_steps.check_architecture(plan, spec)


@pytest.mark.parametrize("split", ["domain", "interactions"])
def test_split_only_truncated_group(monkeypatch, split):
    state = dict(spec=SPEC, stages=dict(architecture=dict(draft=dict(architecture=ARCH))))
    calls = Counter()
    def run(store, rid, kind, payload, role):
        calls[kind] += 1
        if kind == split:
            raise runtime.output_limits.Truncated("key", 16384, 32768, kind)
        if kind == "design_check":
            return dict(summary="通过", blockers=[])
        if kind in design_steps.STEPS:
            return PARTS[kind]
        return {k:v for step in design_steps.GROUPS[kind] for k,v in PARTS[step].items()}
    monkeypatch.setattr(runtime, "model_turn", run)
    monkeypatch.setattr(runtime, "operation", lambda *args: args[4]())
    result = runtime.design_parts(None, "rid", state, dict(project_rules={}, design_spec=SPEC), 1)
    assert calls == Counter(["domain","interactions", *design_steps.GROUPS[split], "design_check"])
    assert "capabilities" not in result and "internal_contracts" not in result
    assert result["entities"][0]["name"] == "Order"


def test_repair_keeps_unaffected_sections_and_checks_references(monkeypatch):
    state = dict(spec=SPEC, stages=dict(architecture=dict(draft=dict(architecture=ARCH))))
    calls = []
    def run(store, rid, kind, payload, role):
        calls.append(kind)
        if kind == "domain":
            return dict(**PARTS["data_model"], **PARTS["states"])
        if kind == "interactions":
            return dict(api_contracts=[], flows=[dict(name="下单", steps=["创建订单"], module_ids=["M"],
                transitions=["Order.missing"], requirement_ids=["R"], contract_ids=[])])
        if kind == "design_repair":
            assert "Order.missing" in payload["findings"][0]["message"]
            return dict(flows=dict(flows=[]))
        return dict(summary="通过", blockers=[])
    monkeypatch.setattr(runtime, "model_turn", run)
    monkeypatch.setattr(runtime, "operation", lambda *args: args[4]())
    result = runtime.design_parts(None, "rid", state, dict(project_rules={}, design_spec=SPEC), 1)
    assert calls == ["domain", "interactions", "design_repair", "design_check"]
    assert result["entities"][0]["name"] == "Order"


def test_payment_documents_share_references_without_copying_effects():
    from backend.studio.documents import detail_markdown
    parts = copy.deepcopy(PARTS)
    parts["data_model"]["enums"] = {"OrderStatus": ["pending", "paid"]}
    parts["states"]["state_machines"] = [dict(entity="Order", enum="OrderStatus", conflicts="拒绝冲突",
        transitions=[dict(source="pending", target="paid", event="pay", actor="本人", condition="未超时",
                          effect="销量增加一次", idempotency="重复支付无副作用")])]
    parts["contracts"]["api_contracts"] = [dict(id="PAY", name="支付", owner="M", method="POST",
        path="/orders/{id}/pay", auth_required=True, permission="本人", idempotency="引用 Order.pay",
        success_status=200, request_schema={"id": "integer"}, response_schema={"status":{"$ref":"OrderStatus"}},
        error_codes=["409 状态冲突"])]
    parts["flows"]["flows"] = [dict(name="支付", requirement_ids=["R"], module_ids=["M"], contract_ids=["PAY"],
        transitions=["Order.pay"], steps=["提交支付请求"], exception_branches=["失败时保持原状态"])]
    parts = {k: design_steps.STEPS[k][0].model_validate(v).model_dump() for k,v in parts.items()}
    assert not design_steps.inspect(parts, SPEC, ARCH)
    pages = detail_markdown(design_steps.assemble(parts, SPEC, ARCH))
    assert "Order.pay" in pages["flows"] and "409 状态冲突" in pages["contracts"]
    assert [k for k, page in pages.items() if "销量增加一次" in page] == ["states"]
    parts["contracts"]["api_contracts"][0]["response_schema"]["status"]["$ref"] = "Missing"
    assert "Missing" in design_steps.inspect(parts, SPEC, ARCH)[0]["message"]


def test_large_page_set_only_splits_interactions_before_request(monkeypatch):
    from types import SimpleNamespace
    provider = SimpleNamespace(model="offline", max_tokens=16384)
    monkeypatch.setattr(runtime.chat_models, "provider", lambda *a, **k: provider)
    context = dict(design_spec=dict(SPEC, design_items=[{"kind":"page"}] * 80), architecture=ARCH)
    assert not design_steps.should_split("domain", context, provider.max_tokens)
    assert runtime.call_model("interactions", context)["split"]
    assert not design_steps.should_split("interactions", context, 32768)


def test_second_round_audit_only_rechecks_previous_findings(monkeypatch):
    import json
    from types import SimpleNamespace

    state = dict(spec=SPEC, stages=dict(architecture=dict(draft=dict(architecture=copy.deepcopy(ARCH)))))
    seen_findings = []
    first_blocker = dict(step="contracts", evidence="同一订单不得重复扣款", message="支付幂等契约缺失")

    def run(store, rid, kind, payload, role):
        if kind == "design_check":
            seen_findings.append(payload.get("findings"))
            return dict(summary="评审", blockers=[] if len(seen_findings) > 1 else [first_blocker])
        if kind == "design_repair":
            return dict(contracts=PARTS["contracts"])
        return {k: v for step in design_steps.GROUPS[kind] for k, v in PARTS[step].items()}

    monkeypatch.setattr(runtime, "model_turn", run)
    monkeypatch.setattr(runtime, "operation", lambda *args: args[4]())
    assert runtime.design_parts(None, "rid", state, dict(project_rules={}, design_spec=SPEC), 1)["entities"]
    assert seen_findings == [None, [first_blocker]]
    assert "本轮为复核" in design_steps.prompt("design_check", {"design_spec": SPEC, "findings": [first_blocker]})[0]["content"]

    calls = []

    def complete(messages):
        calls.append(messages[0]["content"])
        if len(calls) == 1:
            return json.dumps(dict(summary="发散", blockers=[
                dict(step="states", evidence="同一订单不得重复扣款", message="新增状态机问题")]))
        return json.dumps(dict(summary="已解决", blockers=[]))

    monkeypatch.setattr(runtime.chat_models, "provider", lambda *a, **k: SimpleNamespace(complete=complete, model="offline"))
    res = runtime.call_model("design_check", {"design_spec": SPEC, "findings": [first_blocker]}, {"id": "reviewer"})
    assert res["blockers"] == [] and len(calls) == 2

    finding = design_steps.Finding.model_validate(dict(
        step="upstream", evidence="同一订单不得重复扣款", message="需明确是否允许重新占用库存",
        options=["允许重试支付重新占用库存", "失败即关闭订单，需重新下单"]))
    assert len(finding.options) == 2
    check_prompt = design_steps.prompt("design_check", {"design_spec": SPEC})[0]["content"]
    assert "错误码细粒度枚举" in check_prompt and "options" in check_prompt


@pytest.mark.parametrize("mode,expected", [
    ("technical", "awaiting_confirmation"),
    ("conflict", "needs_input"),
    ("answered", "awaiting_confirmation"),
])
def test_architecture_only_requests_outstanding_business_decisions(monkeypatch, mode, expected):
    from backend.studio.documents import _architecture_md
    from backend.studio.convergence import topic_key
    request = dict(id="Q1", category="scope", question="首版需要接入真实支付吗？",
                   impact="决定是否需要真实支付验收", recommendation="采用模拟支付",
                   options=[dict(label="模拟支付"), dict(label="真实支付")])
    plan = dict(ARCH, infrastructure="SQLite", consistency="本地事务", decisions=["服务端持久化会话"],
                boundaries=[dict(module_id="M", requirement_ids=["R"], responsibility="订单",
                                 directory="app", depends_on=[], owns=[])],
                repo_layout=[dict(path="app/main.py",owner_module="M",role="backend",responsibility="入口")],
                responses=[dict(proposal_id="P", disposition="needs_evidence", reason="开发验证扫描周期")],
                follow_ups=["详设确定超时配置"], questions=["已选定持久化恢复登录态"],
                decision_requests=[] if mode == "technical" else [request])
    result = design_steps.Final.model_validate(plan).model_dump()
    state = dict(spec=SPEC, stages={"architecture": {}}, answers=[])
    if mode == "answered":
        state["decision_ledger"] = [dict(stage_id="architecture", key=topic_key(request), status="answered")]
    monkeypatch.setattr(runtime, "operation", lambda *args: args[4]())
    monkeypatch.setattr(runtime.db, "change", lambda *args: args[4](state))
    monkeypatch.setattr(runtime, "_artifact", lambda *args: None)
    monkeypatch.setattr(runtime, "publish_batch", lambda *args: [dict(id="P")])
    monkeypatch.setattr(runtime, "model_turn", lambda _, __, kind, *args:
                        dict(reviewers=["data"]) if kind=="architecture_initial" else result)
    runtime.lead_architecture(None, "rid", state, {}, "architecture:1")
    stage = state["stages"]["architecture"]
    assert state["status"] == expected and not stage["confirmed"]
    assert stage["questions"] == ([request["question"]] if mode == "conflict" else [])
    assert stage["review"]["passed"] == (mode != "conflict")
    architecture = stage["draft"]["architecture"]
    md = _architecture_md(architecture)[0]
    assert "详设确定超时配置" in md and "开发验证扫描周期" in md and "持久化恢复登录态" in md
    assert "详设确定超时配置" in design_steps.generation_context(
        "domain", dict(design_spec=SPEC), architecture, {})["architecture"]["follow_ups"]
