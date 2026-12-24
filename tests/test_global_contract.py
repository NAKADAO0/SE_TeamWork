import json
from unittest.mock import Mock

import pytest

from backend.app.planner.prompt import build_messages
from backend.studio import runtime
from backend.studio.global_contract import checked_contract, contract_markdown


def test_frozen_before_planning_and_reused(monkeypatch):
    state = dict(id="run", source="预约", sequence=1, spec={"version": 1}, imported_design=True,
                 detailed_design=dict(title="预约", target_stack={"backend": "fastapi"},
                                      repo_layout=[dict(path="app.py", owner_module="booking")],
                                      smoke_scenarios=[dict(name="新增预约")]))
    events = []

    def change(store, rid, event, payload=None, mutate=None, expected=None):
        events.append(event)
        mutate(state)
        return state

    monkeypatch.setattr(runtime, "checkpoint", lambda *args: state)
    monkeypatch.setattr(runtime.db, "change", change)
    monkeypatch.setattr(runtime, "operation", lambda store, rid, key, node, invoke: invoke())

    def plan(ref, handoff):
        assert events[0] == "global_contract.frozen"
        contract = checked_contract(state)
        messages = build_messages(state["spec"], {}, {}, handoff)
        frozen = json.loads(messages[1]["content"])["proposal_handoff"]["global_contract"]
        assert frozen["digest"] == contract["digest"]
        assert frozen["acceptance"][0]["target"] == "新增预约"
        assert frozen["rules"] == contract["policy"]["rules"]
        return "plan"

    adapter = Mock(plan=plan, validate=lambda ref: {}, compile=lambda ref: {})
    runtime.planning_work(None, "run", adapter)
    runtime.planning_work(None, "run", adapter)
    assert events.count("global_contract.frozen") == 1
    doc = contract_markdown(state)
    assert "app.py" not in doc and "新增预约" not in doc and state["global_contract"]["digest"] in doc
    state["detailed_design"]["title"] = "已修改"
    with pytest.raises(ValueError, match="重新规划"):
        checked_contract(state)


def test_contract_document_endpoint(tmp_path):
    from fastapi.testclient import TestClient
    from backend.api import create_app
    from backend.store import PlanStore
    from backend.studio import storage
    from backend.studio.global_contract import freeze_contract

    path = tmp_path / "contracts.sqlite3"
    with TestClient(create_app(path)) as client:
        rid = client.post("/studio/runs", json={"source": "预约"}).json()["id"]
        url = f"/studio/runs/{rid}/documents/global_contract"
        assert client.get(url).status_code == 404

        def freeze(state):
            state["detailed_design"] = dict(title="预约", summary="预约管理")
            state["global_contract"] = freeze_contract(state)

        state = storage.change(PlanStore(path), rid, "global_contract.frozen", mutate=freeze)
        response = client.get(url, params={"sequence": state["sequence"], "download": True})
        assert response.status_code == 200
        assert state["global_contract"]["digest"] in response.text
        assert "global-contract.md" in response.headers["content-disposition"]


def test_pm_whitelist_keeps_final_inputs_and_human_constraints():
    from backend.studio.adapter import build_pm_planning_context, pm_handoff
    ui = [{"content": "错误后保留输入"}]
    design = {"ui_acceptance": ui, "repo_layout": [{"path": "login.py"}]}
    state = dict(id="r", source="长原文", roundtable=True, detailed_design=design,
                 stages={s: dict(confirmed=True, draft={"ui_acceptance": ui}, confirmation_note="保留 XML")
                         for s in ("requirements", "product")},
                 artifacts=[dict(stage_id=s, spec={"old": True}, vote_results=[1]) for s in ("requirements", "product")],
                 decision_ledger=[dict(stage_id="product", question="离线？", answer="是", status="answered", key="x")])
    context = build_pm_planning_context(state)
    assert context == dict(detailed_design=design,
                           confirmation_notes={"requirements": "保留 XML", "product": "保留 XML"},
                           human_decisions=[dict(stage_id="product", question="离线？", answer="是")])
    assert pm_handoff(state)["proposals"][0]["vote_results"] == [1]
    state["imported_design"] = True
    assert "长原文" not in json.dumps(build_pm_planning_context(state), ensure_ascii=False)


@pytest.mark.parametrize("backend,database,http,sql,xml", [
    ("windows-desktop", "none", False, False, False),
    ("windows-desktop", "xml", False, False, True),
    ("windows-desktop", "sqlite", False, True, False),
    ("fastapi", "none", True, False, False),
    ("fastapi", "sqlite", True, True, False),
    ("cli", "none", False, False, False),
])
def test_policy_matches_actual_stack(backend, database, http, sql, xml):
    from backend.studio.global_contract import freeze_contract, planning_contract
    design = dict(summary="预约管理", target_stack=dict(backend=backend, database=database),
                  repo_layout=[dict(path="app.py", owner_module="M1", responsibility="查询预约")],
                  api_contracts=[dict(path="/appointments", name="查询预约", method="GET")],
                  db_ddl=[dict(table="dummy", sql="CREATE TABLE dummy(id INT)")],
                  interfaces=[dict(path="Booking.Find", name="查询预约")],
                  smoke_scenarios=[dict(name="查询", steps=[dict(path="/appointments")])])
    state = dict(spec={"modules": [{"id": "M1", "name": "预约模块"}]}, detailed_design=design)
    contract = state["global_contract"] = freeze_contract(state)
    md = contract_markdown(state)
    for text in (md, json.dumps(planning_contract(contract), ensure_ascii=False)):
        assert ("HTTP" in text) == http
        assert ("SQL 查询" in text) == sql
        assert ("数据库" in text) == sql
        assert ("XML 文件" in text) == xml
    assert all(value not in md for value in ("预约模块", "app.py", "/appointments", "Booking.Find"))
    assert md.index("## 技术校验信息") < md.index(contract["digest"])
    assert contract["policy"]["test_matrix"][0]["target"] == "查询"


def test_contract_only_displays_shared_policy():
    from backend.studio.global_contract import freeze_contract
    spec = dict(constraints=[dict(id="C1", status="specified", detail="仅限本人预约"),
                             dict(id="C2", status="unspecified", detail="每日次数"),
                             dict(status="not_applicable", detail="异地审批")],
                design_items=[dict(id="D1", kind="rule", description="时段不可重叠")],
                scope={"excluded": ["批量预约"]})
    check = dict(title="预约表单", content="冲突时保留已选日期", requirement_ids=["R1"])
    state = dict(spec=spec, detailed_design=dict(title="预约", ui_acceptance=[check]),
                 stages={"product": dict(confirmed=True, draft={"ui_acceptance": [check]})})
    state["global_contract"] = freeze_contract(state)
    md = contract_markdown(state)
    public, technical = md.split("## 技术详情")
    assert all(x not in md for x in ["仅限本人预约", "时段不可重叠", "批量预约", "关联需求：R1",
                                     "每日次数", "冲突时保留已选日期", "异地审批"])
    policy = state["global_contract"]["policy"]
    assert all(rule in public for rule in policy["rules"].values())
    assert "错误原因" not in public and "错误原因" in technical
    assert state["global_contract"]["digest"] in technical


def test_business_rules_reach_planning_without_copying_excluded_scope():
    from backend.studio.global_contract import freeze_contract, planning_contract

    design = dict(target_stack=dict(backend="windows-desktop", database="xml"))
    spec = dict(requirements=[dict(goal="库存扣减", acceptance="重复提交不得重复扣减")],
                design_items=[dict(kind="rule", description="按租户隔离数据")],
                constraints=[dict(status="specified", detail="记录审计轨迹")])
    contract = freeze_contract(dict(spec=spec, detailed_design=design))
    prompt = json.dumps(planning_contract(contract), ensure_ascii=False)
    for rule in ("幂等键", "逆操作", "跨租户", "审计记录", "空测试", "XML 文件", "PascalCase"):
        assert rule in prompt
    assert "SQL 查询" not in prompt and "HTTP" not in prompt

    spec = dict(scope=dict(excluded=["库存扣减、租户、审计、重复提交"]),
                requirements=[dict(goal="计算器", acceptance="无需多租户，暂不支持审计")],
                constraints=[dict(status="not_applicable", detail="幂等")])
    design["target_stack"]["database"] = "none"
    policy = freeze_contract(dict(spec=spec, detailed_design=design))["policy"]
    assert not any(r["rule_id"] == "PROJ-STATE-01" for r in policy["detailed_rules"])
    assert "租户" not in json.dumps(policy, ensure_ascii=False)


def test_http_assertions_and_idempotency_without_database():
    from backend.studio.codegen.policy import project_policy

    design = dict(target_stack=dict(backend="fastapi", database="none"),
                  api_contracts=[dict(path="/messages", auth_required=True)],
                  smoke_scenarios=[dict(name="重复提交消息", steps=[
                      dict(method="POST", path="/messages", expect_status=201, assert_json={"count": 1})])])
    policy = project_policy(design)
    text = policy["test_matrix"][0]["correct_behavior"]
    assert 'HTTP 201' in text and '"count": 1' in text
    rules = {r["rule_id"]: r["requirement"] for r in policy["detailed_rules"]}
    assert "幂等" in rules["PROJ-STATE-01"]
    assert "访问范围" in rules["PROJ-SEC-01"]
    assert "数据库" not in text and "SQL 查询" not in rules["PROJ-SEC-01"]


def test_worker_scope_and_scenario_specific_guidance():
    from backend.studio.codegen.policy import compact_policy_for_prompt, project_policy
    design = dict(target_stack=dict(backend="fastapi", database="sqlite"),
                  db_ddl=[dict(table="stock")], api_contracts=[dict(path="/stock")],
                  smoke_scenarios=[
                      dict(name="重复提交出库", steps=[dict(method="POST", path="/stock", expect_status=201)]),
                      dict(name="查询库存", steps=[dict(method="GET", path="/stock", expect_status=200)])])
    spec = dict(requirements=[dict(goal="记录出库审计")])
    worker = compact_policy_for_prompt(project_policy(design, spec=spec))
    rules = {r["rule_id"]: r for r in worker["detailed_rules"]}
    assert "stock" in rules["PROJ-STATE-01"]["scope"]
    assert "/stock" in rules["PROJ-SEC-01"]["scope"]
    example = rules["PROJ-STATE-01"]["correct_example"]
    assert "唯一约束" in example and "首次结果" in example
    write, read = worker["test_matrix"]
    assert "幂等重放" in write["correct_behavior"] and "HTTP 201" in write["correct_behavior"]
    assert "重复记录" in "".join(write["wrong_behaviors"])
    assert "并发冲突" in write["detailed_failure_reason"]
    assert all(x in write["rework_guidance"] for x in ["数据库写入", "审计记录", "幂等键"])
    assert all(x not in str(read) for x in ["重放", "事务", "审计记录", "幂等"])


def test_xml_replay_ignores_placeholder_routes_and_tables():
    from backend.studio.codegen.policy import compact_policy_for_prompt, project_policy
    design = dict(target_stack=dict(backend="windows-desktop", database="xml"),
                  api_contracts=[dict(path="/placeholder")], db_ddl=[dict(table="placeholder")],
                  smoke_scenarios=[dict(name="消息发送", steps=[dict(action="超时重发")])])
    worker = compact_policy_for_prompt(project_policy(design))
    assert all(x not in str(worker) for x in ["placeholder", "事务", "HTTP 500"])
    rule = next(r for r in worker["detailed_rules"] if r["rule_id"] == "PROJ-STATE-01")
    assert "原子替换" in rule["correct_example"]
    row = worker["test_matrix"][0]
    assert "幂等重放" in row["correct_behavior"]
    assert "临时文件" in row["rework_guidance"] and "事件处理器" in row["rework_guidance"]
