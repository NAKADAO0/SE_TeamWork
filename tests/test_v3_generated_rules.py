"""V3 API-only Turbo rules preserve real HTTP checks, not synthetic browser tasks."""
import copy

import pytest

from backend.studio.structured_rules import generate


def example():
    return dict(id="RUN-fixture", design_flow="v3", spec=dict(product="quote calculator", requirements=[
        dict(id="R1", goal="计算报价", acceptance="输入3返回21"),
        dict(id="R2", goal="拒绝非法件数", acceptance="负数返回422")], design_items=[]),
        detailed_design=dict(design_version=3, target_stack=dict(backend="fastapi",frontend="none",database="sqlite"),
            repo_layout=[dict(path="app/main.py", owner_module="price", role="backend")],
            smoke_scenarios=[dict(name="three", steps=[dict(method="POST",path="/quote",expect_status=200,
                json={"quantity":3},assert_json={"total":21})]),
                dict(name="negative", steps=[dict(method="POST",path="/quote",expect_status=422,json={"quantity":-1})])],
            scenario_requirements={"three":["R1"],"negative":["R2"]},
            flows=[dict(name="报价", requirement_ids=["R1"], steps=["读取单价", "计算总价"]),
                   dict(name="拒绝", requirement_ids=["R2"], steps=["拒绝负数输入"]) ]))


def test_api_only_v3_does_not_turn_logic_into_browser_checks():
    generated=generate(example())
    assert [r.title for r in generated.rules]==["three","negative"]
    criteria=[a for r in generated.rules for a in r.acceptance_criteria]
    assert [a.verify_method for a in criteria]==["live_http_smoke","live_http_smoke"]
    assert [a.expected_http_status for a in criteria]==[200,422]
    assert "21" in criteria[0].then and all("/quote" in a.when for a in criteria)
    assert '"quantity": 3' in criteria[0].given and '"quantity": -1' in criteria[1].given
    assert "R1" in generated.rules[0].requirement and "输入3返回21" in generated.rules[0].requirement
    assert "读取单价" in generated.rules[0].requirement
    assert "R2" in generated.rules[1].requirement and "负数返回422" in generated.rules[1].requirement
    assert [s.name for s in generated.smoke_scenarios]==["three","negative"]


@pytest.mark.parametrize("change",["legacy","ui","page"])
def test_unrelated_or_ui_projects_keep_original_flow_checks(change):
    state=example()
    if change=="legacy":
        state.pop("design_flow")
    elif change=="ui":
        state["detailed_design"]["ui_acceptance"]= [dict(title="报价视图")]
    else:
        state["spec"]["design_items"]= [dict(id="I1",kind="page")]
    expected=copy.deepcopy(state)
    expected.pop("design_flow",None)
    assert generate(state).model_dump()==generate(expected).model_dump()
    assert any(a.verify_method=="manual_or_browser_check" for r in generate(state).rules for a in r.acceptance_criteria)


def test_missing_mapping_fails_instead_of_weakening_coverage():
    state=example()
    del state["detailed_design"]["scenario_requirements"]["negative"]
    with pytest.raises(ValueError,match="映射不完整"):
        generate(state)
