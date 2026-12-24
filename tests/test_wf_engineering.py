import time

import pytest

from backend.studio import acceptance, sandbox, blueprint
from backend.studio.models import SmokeScenario


def test_maven_evidence(tmp_path):
    folder = tmp_path / "target/failsafe-reports"
    folder.mkdir(parents=True)
    path = folder / "TEST-suite.xml"
    path.write_text('<testsuite><testcase classname="Suite" name="a"/>'
                    '<testcase classname="Suite" name="b"><skipped/></testcase></testsuite>')
    result = sandbox.read_junit([path], tmp_path, 0)
    assert result["passed_cases"] == ["Suite::a"]
    assert result["skipped"] == 1
    assert not sandbox.read_junit([path], tmp_path, time.time_ns()+1000000)["passed_cases"]
    opts = {"baseline": {"files": {}, "cases": {}}}
    assert not acceptance.assess(dict(result, exit_code=0), opts, final=True)


def test_scenario_mapping():
    design = {"target_stack": {"test_command": "mvn verify"},
              "smoke_scenarios": [{"name": x, "test_id": "Suite::"+x} for x in "abc"]}
    baseline = acceptance.standard(design)
    assert baseline["scenarios"]["b"] == "Suite::b"
    assert SmokeScenario.model_validate(dict(design["smoke_scenarios"][0], steps=[
        dict(method="GET", path="/", expect_status=200)])).test_id == "Suite::a"
    results = acceptance.scenario_results(baseline, {"passed_cases": ["Suite::a"]})
    assert [r["passed"] for r in results] == [True, False, False]
    assert all(r["passed"] for r in acceptance.scenario_results(
        baseline, {"passed_cases": list(baseline["scenarios"].values())}))
    del design["smoke_scenarios"][1]["test_id"]
    with pytest.raises(ValueError):
        acceptance.standard(design)


@pytest.fixture
def multi():
    return {"schema_version": 2, "components": [
        {"id": "api", "root": "server", "adapter": "jvm.maven", "provides": ["api-v1"]},
        {"id": "ui", "root": "web", "adapter": "web.node", "consumes": ["api-v1"]},
        {"id": "app", "root": "mobile", "adapter": "client.miniapp"}],
        "contracts": [{"id": "api-v1", "source": "server/schema.json", "kind": "openapi", "version": 1}],
        "requirements": [{"id": "R1", "scenarios": ["S1"]}],
        "scenarios": [{"id": "S1", "driver": "journey", "targets": ["api","ui"], "spec":"qa/test.yaml"}],
        "profiles": {"local": {"required": ["S1", "api.verify"]}}}


def test_build_graph(multi):
    result = blueprint.compile_engineering(multi)
    assert set(result["build_order"]) == {"api","ui","app"}
    assert result["build_deps"]["ui"] == []
    assert result["coverage"] == {"R1": ["S1"]}
    assert "S1" in result["required"]
    assert "ui.build" in result["required"]
    assert result["blockers"]
    assert blueprint.normalize_v1({"target_stack":{"backend":"fastapi"}})["components"][0]["root"] == "."


@pytest.mark.parametrize("change", [
    {"root":"../outside"}, {"root":"server"}, {"adapter":"unknown"},
    {"requires":["absent"]}, {"build_after":["ui"]}, {"consumes":["missing"]}])
def test_bad_component(multi, change):
    multi["components"][1].update(change)
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi)


def test_missing_coverage_and_writer(multi):
    multi["requirements"][0]["scenarios"] = []
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi)
    multi["requirements"][0]["scenarios"] = ["S1"]
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi, [{"id":"A","component_id":"ui","target_files":["server/a"]}])



def test_design_to_flow(multi):
    from backend.studio.models import DetailedDesign
    from backend.studio.flow import compile_flow
    from backend.studio.documents import _detailed_design_md
    from backend.studio.execution_core import ExecutionCore
    layout = [dict(path=c["root"]+"/x", role="frontend", owner_module=c["id"], responsibility="entry")
              for c in multi["components"]]
    raw = dict(title="multi", summary="multi", introduction={"purpose":"demo"}, overview={"scope":"all"},
               flows=[dict(name="flow", steps=["run"])], engineering_v2=multi, repo_layout=layout)
    design = DetailedDesign.model_validate(raw).model_dump()
    assert design["target_stack"]["backend"] == "multi-component"
    assert "web.node" in _detailed_design_md({"detailed_design":design})[0]
    tasks = [dict(id=c["id"], component_id=c["id"], target_files=[row["path"]], requirement_ids=["R1"])
             for c,row in zip(multi["components"],layout)]
    plan = dict(tasks=tasks, workstreams=[dict(id="WP1",task_ids=[t["id"] for t in tasks])])
    flow = compile_flow(plan,design,{}, {})
    assert len(flow["engineering"]["build_order"]) == 3
    with pytest.raises(ValueError,match="执行器"):
        ExecutionCore.validate(None, design, plan)
    del raw["engineering_v2"]
    with pytest.raises(ValueError):
        DetailedDesign.model_validate(raw)


def test_required_checks_bound_to_evidence():
    opts = {"acceptance_digest":"frozen","baseline":{"cases":{},"files":{},"scenarios":{"S":"C::x"}}}
    summary = dict(exit_code=0,passed=1,integration_tests={"passed_cases":["C::y"]})
    assert not acceptance.assess(summary, opts, final=True)
    report = dict(test_summary=summary, smoke_scenarios=[], commit_sha="abc", acceptance_digest="frozen")
    checks = acceptance.evidence(report, opts, 0.1)
    assert checks[-1]["status"] == "unverified"
    assert checks[-1]["commit"] == "abc"
    assert checks[-1]["baseline_digest"] == "frozen"


def test_independent_java_qa(monkeypatch):
    from backend.studio import qa_checks
    from backend.studio.codegen import module_coder
    path = "src/test/java/ExampleIT.java"
    design = {"target_stack":{"test_command":"mvn verify"},
              "smoke_scenarios":[{"name":"s","test_id":"ExampleIT::demo"}],
              "repo_layout":[{"path":path, "role":"test"}]}

    def generate(messages, provider, on_usage):
        assert "Failsafe" in messages[0]["content"]
        assert "ExampleIT::demo" in messages[1]["content"]
        return {"files":[{"path":path, "content":"class ExampleIT {}"}]}

    monkeypatch.setattr(module_coder,"generate",generate)
    assert qa_checks.prepare_tests(None, design, {}, {}, None)[0]["path"] == path


def test_profiles_and_ownership(multi):
    multi["profiles"]["release"] = {"extends":"local", "required":["app.test"]}
    result = blueprint.compile_engineering(multi, profile="release")
    assert {"S1","app.test","api.verify"} <= set(result["required"])
    multi["profiles"]["local"]["extends"] = "release"
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi)


def test_pure_client(multi):
    multi.update(components=[multi["components"][-1]], contracts=[], profiles={"local":{"required":[]}})
    multi["scenarios"][0]["targets"] = ["app"]
    assert blueprint.compile_engineering(multi)["build_order"] == ["app"]
    task = dict(id="a",component_id="app",target_files=["mobile/a"],requirement_ids=["R1"])
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi,[task,dict(task,id="b")])


def test_binding_rejects_changed_revision():
    report = dict(commit_sha="a",acceptance_digest="base",test_summary={"exit_code":0,"passed":1},
                  smoke_scenarios=[])
    opts = {"baseline":{}, "acceptance_digest":"base"}
    report["checks"] = acceptance.evidence(report,opts,1)
    assert acceptance.valid_evidence(report,"a","base")
    assert not acceptance.valid_evidence(report,"b","base")
    assert not acceptance.valid_evidence(report,"a","other")


def test_maven_execution_with_frozen_qa(tmp_path):
    """Optional real toolchain test. No credentials or external model needed."""
    import json
    import os
    from backend.studio.execution_core import ExecutionCore

    if not os.environ.get("STUDIO_MAVEN"):
        pytest.skip("set STUDIO_MAVEN to run real Maven integration")
    pom = """<project>
      <modelVersion>4.0.0</modelVersion><groupId>studio</groupId>
      <artifactId>example</artifactId><version>1</version>
      <properties><maven.compiler.release>17</maven.compiler.release></properties>
      <dependencies><dependency><groupId>junit</groupId><artifactId>junit</artifactId>
        <version>4.13.2</version><scope>test</scope></dependency></dependencies>
      <build><plugins><plugin><groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-failsafe-plugin</artifactId><version>3.2.5</version>
        <executions><execution><goals><goal>integration-test</goal><goal>verify</goal>
        </goals></execution></executions></plugin></plugins></build></project>"""
    implementation = "src/main/java/Adder.java"
    test = "src/test/java/AdderIT.java"
    files = {"pom.xml":pom, implementation:"class Adder { static int add(int a,int b){return a+b;} }",
             test: """public class AdderIT {
               @org.junit.Test public void sum() { org.junit.Assert.assertEquals(5, Adder.add(2,3)); }
             }"""}

    class Provider:
        def complete(self, messages):
            task = json.loads(messages[1]["content"])["task"]
            if test in task["allowed_files"]:
                assert task["id"] == "QA"
            return json.dumps(dict(summary="fixture", files=[
                dict(path=p,content=files[p]) for p in task["allowed_files"]]))

    design = dict(target_stack=dict(backend="jvm",test_command="mvn verify"),
                  repo_layout=[dict(path=p, role=r) for p,r in zip(files,["scaffold","backend","test"])],
                  api_contracts=[dict(path="/")], db_ddl=[dict(table="sample")],
                  smoke_scenarios=[dict(name="sum", test_id="AdderIT::sum")])
    tasks = [dict(id="A",target_files=["pom.xml"],test_files=[],depends_on=[]),
             dict(id="B",target_files=[implementation],test_files=[test],depends_on=[dict(task_id="A")])]
    plan = dict(tasks=tasks,workstreams=[dict(id="WP"+t["id"],layer=i,task_ids=[t["id"]])
                                         for i,t in enumerate(tasks)])
    engine = ExecutionCore(tmp_path / ".local", Provider())
    try:
        state = engine.execute("RUN-JVM",design,plan,options={"timeout":120})
        assert state["status"] == "complete", (state.get("report"),state.get("lane_failures"))
        report = state["report"]
        assert test in report["baseline"]["files"]
        assert acceptance.valid_evidence(report, report["commit_sha"], state["options"]["acceptance_digest"])
        assert report["checks"][-1]["evidence"] == "AdderIT::sum"
    finally:
        engine.close()


def test_pm_envelope_preserves_component_fields():
    from backend.app.planner.service import envelope
    task = dict(id="T1",component_id="ui",read_files=["server/api"],contract_refs=["api"],
                delivery_checks=["ui.build"],milestone_id="M1")
    plan = envelope({"tasks":[task]}, {}, {}, {}, "fixture", "1")
    assert plan["tasks"] == [task]


def test_no_downgrade_to_legacy(multi):
    bad = dict(engineering_v2={}, target_stack=dict(backend="fastapi"))
    with pytest.raises(ValueError):
        blueprint.compile_design(bad)
    with pytest.raises(ValueError):
        blueprint.compile_design({"target_stack":{"backend":"multi-component"}})


def test_non_maven_declared_case_mapping():
    design = {"target_stack":{"backend":"fastapi"}, "smoke_scenarios":[
        {"name":"find","test_id":"tests.test_api::test_find"}]}
    baseline = acceptance.standard(design)
    assert baseline["cases"]["find"] == "tests.test_api::test_find"
    summary = dict(exit_code=0,passed=1,passed_cases=["tests.test_api::test_other"])
    assert not acceptance.assess(summary,{"baseline":baseline},final=True)

def test_runner_specific_coverage_and_timeout():
    options = {"coverage_threshold":80, "baseline":{"coverage_source":"jacoco"}}
    result = dict(exit_code=0,passed=1,coverage=90,coverage_source="jacoco")
    assert acceptance.assess(result, options)
    assert not acceptance.assess(dict(result,coverage_source="coverage.py"), options)
    assert not acceptance.assess(dict(result,timed_out=True), options)
    assert not acceptance.assess(dict(result,coverage=float("nan")), options)


def test_read_legacy_maven_but_block_new_freeze():
    design = {"target_stack":{"test_command":"mvn verify"}, "smoke_scenarios":[{"name":"old"}]}
    assert acceptance.standard(design)["unverified"] == ["old"]
    with pytest.raises(ValueError, match="test_id"):
        acceptance.freeze(design, {}, {})


def test_blueprint_check_targets_and_profiles(multi):
    multi["resources"] = [{"id":"db","provider":"sql.mysql","migration_owner":"api"}]
    multi["components"][0]["requires"] = ["db"]
    multi["components"][1]["build_after"] = ["api"]
    plan = blueprint.compile_engineering(multi)
    assert plan["readiness"]["api"] == ["db"]
    assert plan["build_order"].index("api") < plan["build_order"].index("ui")
    assert {row["check_id"] for row in plan["checks"]} == set(plan["required"])
    assert next(row for row in plan["checks"] if row["check_id"]=="S1")["targets"] == ["api","ui"]
    assert plan["resources"][0]["provider"] == "sql.mysql"
    multi["scenarios"][0]["targets"] = []
    with pytest.raises(ValueError):
        blueprint.compile_engineering(multi)

