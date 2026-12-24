import pytest

from backend.studio.coordination import Coordination, Distribution, consolidate, distribute, validate
from backend.studio.convergence import topic_key


def test_prior_choice_only_reopened_for_new_conflict():
    source = dict(id="P", question="要离线吗？", topic_key="offline")
    candidates = {"D1": source}
    result = Coordination(questions=[dict(
        sources=["D1"], topic_key="platform", question="是否离线使用？",
        options=[dict(label="是"), dict(label="否")], recommendation="支持离线", impact="断网使用")],
        internal={}).model_dump()
    history = [dict(key=topic_key(source), status="delegated")]
    assert not consolidate(result, candidates, history)[0]
    result["questions"][0]["new_conflict"] = "新增要求所有记录必须实时核验，与离线方案冲突"
    assert len(consolidate(result, candidates, history)[0]) == 1
    result["internal"]["D1"] = "重复处理"
    with pytest.raises(ValueError):
        validate("coordinate", result, dict(candidates=candidates))


def test_answer_provenance_and_explicit_choice_priority():
    q = dict(id="Q1", topic_key="export", question="导出格式？", aliases=[], sources=[])
    pending = dict(stage="product", requests=[q], choices={}, text="仅用 PDF")
    result = Distribution(resolutions={"Q1": dict(quote="PNG")}).model_dump()
    with pytest.raises(ValueError):
        validate("distribute", result, pending)
    pending["choices"]["Q1"] = "仅用 PDF"
    validate("distribute", result, pending)
    assert distribute(pending, result)[0]["choice"] == "仅用 PDF"
    pending["choices"] = {}
    result["resolutions"]["Q1"]["quote"] = ""
    with pytest.raises(ValueError):
        validate("distribute", result, pending)


def test_coordinator_recovers_original_ids_and_retries_with_precise_differences():
    import json
    from unittest.mock import patch
    from backend.studio.runtime import call_model
    context = dict(candidates={**{f"D{i}": dict(id=f"Q{i}") for i in range(1, 4)},
                               **{f"R{i}": dict(id=f"ISSUE-{i}") for i in range(1, 4)}})
    q = dict(topic_key="platform", question="首版平台？", recommendation="Web", impact="安装方式",
             options=[dict(label="Web"), dict(label="桌面")])
    bad = dict(questions=[dict(q, sources=["D1", "R1", "X"])], internal={"D1": "重复", "D2": " "})
    good = dict(questions=[dict(q, sources=["Q1", "D1", "issue-1"])],
                internal={key: "按已确认规格" for key in ["D2", "D3", "R2", "R3"]})
    with patch("backend.studio.runtime.HttpProvider.from_env") as provider:
        provider.return_value.complete.side_effect = [json.dumps(bad), json.dumps(good)]
        result = call_model("coordinate", context)
        messages = provider.return_value.complete.call_args.args[0]
    assert "ISSUE-1" not in messages[1]["content"]
    for text in ["遗漏 D3、R2、R3", "未知 X", "重复 D1", "缺少内部处理依据 D2"]:
        assert text in messages[-1]["content"]
    assert result["questions"][0]["sources"] == ["D1", "R1"]
    assert context["candidates"]["D1"]["id"] == "Q1"
