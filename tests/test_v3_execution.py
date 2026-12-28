import json
from unittest.mock import Mock

import pytest

from backend.studio import v3_execution as v3
from backend.studio.execution_core import ExecutionCore


def logical():
    return dict(design_version=3, target_stack=dict(backend="fastapi", database="sqlite"),
                entities=[dict(name="Item")], api_contracts=[dict(method="GET", path="/items")],
                repo_layout=[dict(path="app/core", role="scaffold"), dict(path="tests", role="test")],
                db_ddl=[], smoke_scenarios=[])


def test_execution_assets_cached_and_scoped(tmp_path):
    engine = ExecutionCore(tmp_path)
    engine.provider = Mock()
    engine.provider.complete.return_value = json.dumps(dict(
        db_ddl=[dict(table="item", sql="CREATE TABLE item(id INTEGER PRIMARY KEY)")],
        smoke_scenarios=[dict(name=str(i), steps=[dict(method="GET", path="/items", expect_status=200)])
                         for i in range(3)]))
    design = logical()
    plan = dict(tasks=[dict(id="T1", target_files=["app/core"], test_files=["tests"])],
                workstreams=[dict(id="W1", task_ids=["T1"])])
    try:
        assert v3.required(design)
        with pytest.raises(ValueError, match="db_ddl"):
            engine.validate(design, plan)
        full = v3.prepare(engine, "RUN-test", design)
        assert v3.prepare(engine, "RUN-test", design) == full
        engine.provider.complete.assert_called_once()
        projected, tasks = v3.project_files(full, plan)
        assert tasks["tasks"][0]["target_files"] == ["app/core/__init__.py"]
        assert tasks["tasks"][0]["test_files"] == ["tests/test_api.py"]
        assert engine.validate(projected, tasks) == {"W1": set()}
        assert design == logical() and plan["tasks"][0]["target_files"] == ["app/core"]
    finally:
        engine.close()


def test_reject_incomplete_and_preserve_other_stacks():
    design = logical()
    assert not v3.required(dict(design, design_version=2))
    assert not v3.required(dict(design, engineering_v2={"schema_version": 2}))
    assert not v3.required(dict(design, entities=[]))
    provider = Mock()
    provider.complete.return_value = '{"db_ddl":[],"smoke_scenarios":[]}'
    with pytest.raises(ValueError):
        v3.generate(design, provider)


def test_freeze_preserves_design_constraints():
    from backend.studio.acceptance import freeze
    from backend.studio.codegen.policy import compute_policy_digest, project_policy

    design = logical()
    design["entities"][0]["fields"] = []
    policy = project_policy(design, {})
    policy["design_constraints"] = [{"source_ref": "R1", "requirement": "隔离用户数据"}]
    policy["digest"] = compute_policy_digest(policy)
    options = dict(project_policy=policy)
    freeze(design, {}, options)
    assert options["project_policy"]["design_constraints"] == policy["design_constraints"]
    policy["design_constraints"] = []
    with pytest.raises(ValueError, match="重新冻结"):
        freeze(design, {}, dict(project_policy=policy))


def test_qa_batches_cover_all_criteria():
    from backend.studio.contract_gate import assigned_tests
    design, plan = v3.project_files(logical(), dict(tasks=[dict(test_files=["tests"])]))
    criteria = [dict(ac_id=f"AC-{i}") for i in range(109)]
    doc = dict(rules=[dict(workstream="WP1", acceptance_criteria=criteria)])
    design, plan = v3.split_tests(design, plan, dict(structured=doc))
    groups = assigned_tests(doc, design["repo_layout"])
    assert len(groups) == 14 and max(map(len, groups.values())) == 8
    assert set(groups) == set(plan["tasks"][0]["test_files"])
    assert {a["ac_id"] for group in groups.values() for _, a in group} == {a["ac_id"] for a in criteria}


def test_audit_uses_only_explicit_execution_files():
    from backend.studio.contract_gate import files_by_stream
    design, _ = v3.project_files(logical(), {"tasks": []})
    doc = dict(workstreams=[dict(id="WP", owned_files=["tests", "app/main.py"])])
    assert files_by_stream(doc) == {"WP": ["tests", "app/main.py"]}
    assert files_by_stream(doc, design["repo_layout"]) == {"WP": ["tests/test_api.py", "app/main.py"]}


def test_resume_reuses_completed_generation_only(tmp_path):
    from backend.studio.long_runs import checkpoint
    engine = ExecutionCore(tmp_path)
    try:
        produce = Mock(side_effect=[ValueError("truncated"), {"files": ["ok"]}])
        with pytest.raises(ValueError):
            checkpoint(engine, "run", "key", produce, persist=True)
        for _ in range(2):
            assert checkpoint(engine, "run", "key", produce, persist=True) == {"files": ["ok"]}
        assert produce.call_count == 2
    finally:
        engine.close()


def test_review_feedback_includes_previous_test(monkeypatch):
    from backend.studio import qa_checks, contract_gate
    from backend.studio.codegen import module_coder
    name = "tests/test_batch_000.py"
    prompt = [dict(content="QA"), dict(content=json.dumps(dict(context={}, design={})))]
    pairs = [(dict(requirement="read"), dict(ac_id="a"))]
    code = "def test_ac_a():\n    assert read() == 2"
    result = dict(files=[dict(path=name, content=code)])
    generate = Mock(side_effect=[result, dict(files=[dict(path=name, content=code + "\n")])])
    monkeypatch.setattr(module_coder, "generate", generate)
    monkeypatch.setattr(contract_gate, "audit", Mock(side_effect=[
        dict(rows=[dict(passed=False, ac_id="a", evidence="check state")]), dict(rows=[dict(passed=True)])]))
    batch = qa_checks.projected_tests(prompt, name, pairs, {}, None, None, None, None)
    assert batch["content"].strip() == code
    messages = generate.call_args.args[0]
    assert json.loads(messages[-2]["content"]) == result
    assert "check state" in messages[-1]["content"]


def test_duplicate_rejected_output_stops_without_extra_review(monkeypatch):
    from backend.studio import qa_checks, contract_gate
    from backend.studio.codegen import module_coder
    name = "tests/test_batch_000.py"
    prompt = [dict(content="QA"), dict(content=json.dumps(dict(context={}, design={})))]
    pairs = [(dict(requirement="read"), dict(ac_id="a"))]
    generate = Mock(return_value=dict(files=[dict(path=name, content="def test_ac_a():\n    assert read() == 1")]))
    monkeypatch.setattr(module_coder, "generate", generate)
    audit = Mock(return_value=dict(rows=[dict(passed=False, ac_id="a", evidence="missing state")]))
    monkeypatch.setattr(contract_gate, "audit", audit)
    with pytest.raises(ValueError, match="重复输出"):
        qa_checks.projected_tests(prompt, name, pairs, {}, None, None, None, None)
    assert generate.call_count == 2
    audit.assert_called_once()


def test_merge_hoists_future_preserving_strings_and_assertions():
    from backend.studio.qa_checks import merge_test_parts
    text = merge_test_parts([
        'def test_a():\n    assert x == "from __future__ import annotations"',
        'from __future__ import (\n annotations,\n)\ndef test_b():\n    assert y',
        'from __future__ import annotations; import os\n',
    ], "test_combined.py")
    assert text.startswith("from __future__ import annotations\n")
    assert "import os" in text and 'assert x == "from __future__ import annotations"' in text
    assert "assert y" in text
