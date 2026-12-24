import json
from collections import Counter
from pathlib import Path
from threading import Barrier

import pytest

from backend.app.orchestration.compiler import compile_plan
from backend.app.planner.models import ProviderError
from backend.app.planner.service import generate
from backend.studio.execution_core import ExecutionCore

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "examples/contracts/chat/design-spec.json").read_text())
TEMPLATE = json.loads((ROOT / "templates/default-workflow.json").read_text())
DESIGN = dict(target_stack={"backend": "fastapi"}, api_contracts=[{"path": "/messages"}],
              db_ddl=[{"table": "messages"}], smoke_scenarios=[{"name": "发送后查询"}],
              repo_layout=[dict(path=f"{name}.py", owner_module=owner, role=role)
                           for name, owner in [("send", "M-MSG"), ("history", "M-HISTORY")]
                           for name, role in [(name, "backend"), ("test_" + name, "test")]])


class Model:
    name = "live_llm"

    def __init__(self, fault=None):
        self.calls = Counter()
        self.fault = fault
        self.parallel = Barrier(2, timeout=5)

    def complete(self, messages):
        data = json.loads(messages[1]["content"])
        key = data.get("package", {}).get("id", "global")
        self.calls[key] += 1
        if key == "global":
            groups = [dict(id=f"WP{i}", units=[f"U{i}"], title="模块", summary="实现和测试",
                           implements=[f"R{i}"], verifies=[f"R{i}"]) for i in (1, 2)]
            edges = [dict(id="X1", producer="WP1", consumer="WP2", deliverable="消息写入结果")]
            if self.fault == "cycle":
                edges.append(dict(id="X2", producer="WP2", consumer="WP1", deliverable="分页结果"))
            return json.dumps(dict(packages=groups, transfers=edges))
        if self.calls[key] == 1:
            self.parallel.wait()
        assert len(data["requirements"]) == 1
        assert data["global_contract"]["digest"] == "frozen"
        common = dict(description="实现已确认的需求", requirement_ids=data["package"]["implements"],
                      design_refs=[data["design_items"][0]["id"]], acceptance=["消息内容一致"],
                      hours=1, basis="单模块")
        tasks = [dict(common, id="I", title="实现", kind="implementation", stage="implement",
                      role="backend", files=[data["files"][0]["path"]],
                      exports=list(data["exports"]), consumes=list(data["consumes"])),
                 dict(common, id="V", title="验证", kind="verification", stage="verify",
                      role="qa", files=[data["files"][1]["path"]], depends_on={"I": "验证产物"})]
        if key == "WP2":
            if self.fault == "unlinked":
                tasks[1]["depends_on"] = {}
            if self.fault == "foreign":
                tasks[0]["files"].append("send.py")
            if self.fault == "missing":
                tasks[0]["consumes"] = []
            if self.fault == "truncate" and self.calls[key] == 1:
                raise ProviderError("finish_reason=length")
        return json.dumps({"tasks": tasks[::-1]})


def run_model(model):
    return generate(SPEC, TEMPLATE, {"max_concurrency": 2}, model, require_workstreams=True,
                    proposal_handoff=dict(detailed_design=DESIGN, global_contract={"digest": "frozen"}))


def test_merge_and_execute_dependencies(tmp_path, monkeypatch):
    monkeypatch.setenv("PM_PLANNING_MODE", "auto")
    model = Model("truncate")
    result = run_model(model)
    assert result.status == "ok", result.issues
    assert model.calls == {"global": 1, "WP1": 1, "WP2": 2}
    assert result.trace.attempts == 4
    plan = result.plan
    assert [t["id"] for t in plan["tasks"]] == ["WP1-I", "WP1-V", "WP2-I", "WP2-V"]
    task = plan["tasks"][2]
    assert task["inputs"][-1]["ref"] == "WP1-I/OUT-WP1-I"
    assert task["depends_on"] == [dict(task_id="WP1-I", reason="消息写入结果")]
    assert compile_plan(plan, spec=SPEC, template=TEMPLATE)["compiled"]
    core = ExecutionCore.__new__(ExecutionCore)
    core.directory = tmp_path
    assert core.validate(DESIGN, plan) == {"WP1": set(), "WP2": {"WP1"}}


@pytest.mark.parametrize("fault", ["cycle", "foreign", "missing", "unlinked"])
def test_reject_bad_graph_or_local_output(fault, monkeypatch):
    monkeypatch.setenv("PM_PLANNING_MODE", "packages")
    model = Model(fault)
    result = run_model(model)
    assert result.status == "invalid_output" and result.plan is None
    assert model.calls == ({"global": 2} if fault == "cycle" else {"global": 1, "WP1": 1, "WP2": 2})


def test_single_mode_and_legacy_design(monkeypatch):
    from backend.app.planner.decomposition import enabled
    handoff = dict(detailed_design=DESIGN, global_contract={"digest": "abc"})
    monkeypatch.setenv("PM_PLANNING_MODE", "single")
    assert not enabled(SPEC, handoff)
    monkeypatch.setenv("PM_PLANNING_MODE", "auto")
    assert not enabled(SPEC, {"detailed_design": DESIGN})
    assert not enabled(SPEC, dict(handoff, detailed_design={}))
    assert not enabled(dict(SPEC, requirements=SPEC["requirements"][:1]), handoff)


def test_foundation_group_and_desktop():
    from backend.app.planner.module_contracts import candidates
    layout = [dict(path="main.py", owner_module="M-MSG", role="scaffold"), *DESIGN["repo_layout"]]
    assert candidates(SPEC, dict(DESIGN, repo_layout=layout))["U1"]["base"]
    desktop = dict(DESIGN, repo_layout=layout, target_stack={"backend": "windows-desktop"})
    assert not any(unit["base"] for unit in candidates(SPEC, desktop).values())


def test_only_offending_package_retried_after_validation(monkeypatch):
    from backend.app.planner import service
    from backend.app.planner.models import PlanIssue
    monkeypatch.setenv("PM_PLANNING_MODE", "auto")
    model = Model()
    validate = service._run_validation

    def check(*args, **kwargs):
        issues = validate(*args, **kwargs)
        if model.calls["WP1"] == 1:
            issues.append(PlanIssue("E_TEST", "error", "需补充实现描述", "WP1-I"))
        return issues

    monkeypatch.setattr(service, "_run_validation", check)
    assert run_model(model).status == "ok"
    assert model.calls == {"global": 1, "WP1": 2, "WP2": 1}
