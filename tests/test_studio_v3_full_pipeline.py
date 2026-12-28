"""Deterministic end-to-end Studio v3 lifecycle fixtures.

Only planning/LLM *responses*, child CLI transport and native capability probe
are replaced. The tests start from a natural-language goal and call real HTTP
commands. No plan/confirmation database rows are injected; schema validation,
real planner/graph, frozen acceptance, Git, pytest and delivery stay active.
"""
import copy
from contextvars import ContextVar
import io
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.app.planner.providers import HttpProvider
from backend.app.planner.smart_rules import smart_decompose
from backend.studio import acceptance, codex_worker, runtime
from test_strict_contract import Reviewer, doc


ROLE = ContextVar("fixture_stage_role", default=None)
MODULE = "M-CORE"
WEB_SOURCE = "app/quote.py"
WEB_TEST = "tests/test_quote.py"
CLI_SOURCE = "cli/counter.py"
CLI_TEST = "cli/tests/test_count.py"
WEB_GOOD = """import sqlite3

def quote(units):
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE rates(currency TEXT PRIMARY KEY, unit_price INTEGER NOT NULL)")
        db.execute("INSERT INTO rates VALUES('CNY', 7)")
        return db.execute("SELECT unit_price * ? FROM rates WHERE currency='CNY'", (units,)).fetchone()[0]
"""
WEB_MAIN = """from fastapi import FastAPI
from pydantic import BaseModel, Field
from app.quote import quote

app = FastAPI()

class Request(BaseModel):
    units: int = Field(gt=0)

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/quote")
def price(request: Request):
    return {"total": quote(request.units)}
"""
WEB_QA = """from fastapi.testclient import TestClient
from app.main import app

def test_quote_values():
    client = TestClient(app)
    assert client.get("/health").json() == {"ok": True}
    assert client.post("/quote", json={"units": 3}).json() == {"total": 21}
    assert client.post("/quote", json={"units": 4}).json() == {"total": 28}

def test_negative_quantity_is_rejected():
    client = TestClient(app)
    assert client.post("/quote", json={"units": -1}).status_code == 422
"""
CLI_GOOD = """import sys

def count_words(text):
    return len(text.split())

if __name__ == "__main__":
    print(count_words(sys.argv[1]))
"""
CLI_QA = """from pathlib import Path
import subprocess
import sys

def test_command_counts_words_and_empty_text():
    entry = Path.cwd() / "counter.py"
    for text, expected in (("one two three", "3"), ("a  b", "2"), ("", "0")):
        result = subprocess.run([sys.executable, str(entry), text], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected
"""


def row(path, role):
    return dict(path=path, kind="file", role=role, owner_module=MODULE, responsibility=path)


def inputs(cli=False):
    if cli:
        name = "空白分词统计命令"
        goal = "命令行接收一个字符串，输出按空白分隔后的单词数量。"
        expect = "one two three 输出3；a空格空格b 输出2；空字符串输出0；退出码0"
        stack = dict(language="python3", backend="python-cli", database="none", frontend="none",
                     install_command="", test_command="python -m pytest -q", start_command="")
        layout = [row("cli/__init__.py","scaffold"), row(CLI_SOURCE,"backend"), row(CLI_TEST,"test")]
        domain = dict(entities=[], shared_types={}, enums={}, state_machines=[], invariants=["连续空白不产生额外词"])
        contracts = []
        steps = ["读取单个命令行参数", "按空白分词", "输出计数并返回退出码0"]
        engineering = dict(schema_version=2, components=[dict(id="counter",root="cli",adapter="python.pytest")],
                           requirements=[dict(id="R1",scenarios=["word-count"])],
                           scenarios=[dict(id="word-count",driver="pytest",spec=CLI_TEST,targets=["counter"])],
                           profiles={"local": {"required":["counter.verify"]}})
        prep = dict(repo_layout=layout,db_ddl=[],smoke_scenarios=[],scenario_requirements={},
                    entity_tables={},engineering=engineering,component_mapping={MODULE:"counter"})
        files={"cli/__init__.py":"# component\n",CLI_TEST:CLI_QA,CLI_SOURCE:CLI_GOOD}
        source=CLI_SOURCE
        module_directory="cli"
    else:
        name="固定单价报价接口"
        goal="FastAPI 通过 POST /quote 接收正整数件数，从内存 SQLite rates 表读取每件7元并返回总价，拒绝非正数。"
        expect="件数3返回21、件数4返回28、负数返回HTTP422，不保留用户数据"
        stack=dict(language="python3",backend="fastapi",database="sqlite",frontend="none",
                   install_command="pip install -r requirements.txt",test_command="python -m pytest -q",
                   start_command="uvicorn app.main:app --host 127.0.0.1 --port {port}")
        layout=[row("requirements.txt","scaffold"),row("app/__init__.py","scaffold"),row("app/main.py","contract"),
                row(WEB_SOURCE,"backend"),row(WEB_TEST,"test")]
        rate=dict(name="Rate",description="固定价格",owner=MODULE, constraints=["currency唯一","unit_price正整数"], references=[],
                  fields=[dict(name="currency",type="string",description="币种",required=True),
                          dict(name="unit_price",type="integer",description="单位价格",required=True)])
        domain=dict(entities=[rate],shared_types={},enums={},state_machines=[],invariants=["报价为件数乘固定单价7"])
        contracts=[dict(id="QUOTE",name="报价",owner=MODULE,method="POST",path="/quote",auth_required=False,
                        permission="anonymous",idempotency="pure",success_status=200,
                        request_schema={"units":"positive integer"},response_schema={"total":"integer"},error_codes=["422"])]
        steps=["校验正整数输入","查询固定单价","计算并返回总价"]
        smoke=[dict(name="three",steps=[dict(method="POST",path="/quote",json={"units":3},expect_status=200,assert_json={"total":21})]),
               dict(name="four",steps=[dict(method="POST",path="/quote",json={"units":4},expect_status=200,assert_json={"total":28})]),
               dict(name="negative",steps=[dict(method="POST",path="/quote",json={"units":-1},expect_status=422)])]
        prep=dict(repo_layout=layout,db_ddl=[dict(table="rates",sql="CREATE TABLE rates(currency TEXT PRIMARY KEY, unit_price INTEGER NOT NULL)")],
                  smoke_scenarios=smoke,scenario_requirements={s["name"]:["R1"] for s in smoke},entity_tables={"Rate":"rates"},
                  engineering=None,component_mapping={})
        files={"requirements.txt":"fastapi\nuvicorn\npytest\nhttpx\n","app/__init__.py":"# app package\n",
               "app/main.py":WEB_MAIN,WEB_TEST:WEB_QA,WEB_SOURCE:WEB_GOOD}
        source=WEB_SOURCE
        module_directory="."
    spec=dict(schema_version="1.0",spec_id="SPEC-FIXTURE",version=1,product=name,
              scope=dict(goal=goal,included=[goal],excluded=["不包含账号、支付或外部服务"]),
              requirements=[dict(id="R1",goal=goal,acceptance=expect)],
              modules=[dict(id=MODULE,responsibility=goal,requirement_ids=["R1"])],
              design_items=[dict(id="I1",kind="interface",description=expect,requirement_ids=["R1"])],
              constraints=[dict(id="C1",category="stack",detail=stack["backend"] + " Python 本地可验证",status="specified")])
    architecture=dict(summary=name,target_stack=stack,layers="单组件实现与独立验收",communication="进程或HTTP边界",
                      boundaries=[dict(module_id=MODULE,requirement_ids=["R1"],responsibility=goal,directory=module_directory,
                                       depends_on=[],owns=[e["name"] for e in domain["entities"]])],repo_layout=layout,
                      infrastructure="本地Python环境",consistency="无外部副作用",decisions=["以真实行为验收"],constraints=[])
    interactions=dict(api_contracts=contracts,flows=[dict(name="core",steps=steps,exception_branches=["无效输入处理"],
                         requirement_ids=["R1"],module_ids=[MODULE],contract_ids=[c["id"] for c in contracts],transitions=[])])
    return dict(cli=cli,goal=goal,spec=spec,architecture=architecture,domain=domain,interactions=interactions,
                prep=prep,files=files,source=source,test=CLI_TEST if cli else WEB_TEST)


class FixtureProvider:
    name="fixture"
    model="deterministic-test"
    max_tokens=16000
    last_usage=None

    def __init__(self, data, *, gap=False, invalid_plan=False):
        self.data=data
        self.calls=[]
        self.gap=gap
        self.invalid_plan=invalid_plan
        self.legacy_dev=[]

    def stage(self, kind, context):
        f=self.data
        spec=copy.deepcopy(f["spec"])
        decisions=[dict(proposal_id=p["id"],disposition="accepted",reason="符合本次输入与验收")
                   for p in context.get("proposals",[])]
        synthesis=dict(summary=f["goal"],spec=spec,decisions=decisions,
                       assumptions=[],questions=[],disagreements=[])
        if kind=="input_brief":
            return dict(summary=f["goal"],confirmed_facts=[],assumptions=[],open_questions=[],clarification=None)
        if kind=="specialists":
            return dict(roles=[])
        if kind=="proposal":
            return dict(summary=f["goal"],sections=[dict(title="明确交付",content=spec["requirements"][0]["acceptance"],
                        requirement_ids=["R1"])], replies=[dict(proposal_id=p["id"],position="agree",reason="同一需求",
                        change="保留边界") for p in context.get("reply_targets",[])], evidence=["用户目标"],
                        risks=[],questions=[],disagreements=[])
        if kind=="synthesis":
            return synthesis
        if kind=="review":
            return dict(passed=True,summary="固定测试替身的文档审查",issues=[])
        if kind=="v3_architecture_initial":
            return dict(architecture=copy.deepcopy(f["architecture"]),reviewers=["data","delivery"])
        if kind=="v3_architecture_final":
            return dict(architecture=copy.deepcopy(f["architecture"]),draft=synthesis)
        if kind in ("v3_domain","v3_data_model","v3_states"):
            domain=copy.deepcopy(f["domain"])
            keys={"v3_data_model":("entities","shared_types","enums"),
                  "v3_states":("state_machines","invariants")}.get(kind,domain.keys())
            return {k:domain[k] for k in keys}
        if kind in ("v3_interactions","v3_contracts","v3_flows"):
            result=copy.deepcopy(f["interactions"])
            if self.gap:
                result["flows"][0]["contract_ids"].append("MISSING-API")
            keys={"v3_contracts":("api_contracts",),"v3_flows":("flows",)}.get(kind,result.keys())
            return {k:result[k] for k in keys}
        if kind=="v3_engineering":
            return copy.deepcopy(f["prep"])
        raise AssertionError(f"unexpected document fixture call: {kind}")

    def plan(self, payload):
        f=self.data
        raw=smart_decompose(payload["design_spec"],payload["workflow_template"])
        tasks=raw["tasks"]
        assert len(tasks)==3, tasks
        base, impl, verify=tasks
        assert [x["kind"] for x in tasks]==["support","implementation","verification"]
        base.update(target_files=[r["path"] for r in f["architecture"]["repo_layout"] if r["role"] in ("scaffold","contract")],
                    test_files=[])
        impl.update(target_files=["unplanned.py"] if self.invalid_plan else [f["source"]],test_files=[])
        verify.update(target_files=[],test_files=[f["test"]])
        if f["cli"]:
            for t in tasks:
                t.update(component_id="counter",read_files=[],contract_refs=[],delivery_checks=[])
        raw["workstreams"]=[dict(id=lane,title=task["title"],summary=task["description"][:160],task_ids=[task["id"]],layer=i)
                            for i,(lane,task) in enumerate(zip(("WP0","WP7","WP8"),tasks))]
        return raw

    def complete(self, messages, **kwargs):
        if stage:=ROLE.get():
            kind,context=stage
            self.calls.append(kind)
            return json.dumps(self.stage(kind,context),ensure_ascii=False)
        if "Code Review Agent" in messages[0]["content"]:
            return json.dumps(dict(passed=True,risk="normal",reason="fixture"))
        payload=json.loads(messages[1]["content"])
        if "workflow_template" in payload and "design_spec" in payload:
            self.calls.append("plan")
            return json.dumps(self.plan(payload),ensure_ascii=False)
        if "task" in payload:
            task=payload["task"]
            paths=task["allowed_files"]
            if self.data["source"] in paths:
                self.legacy_dev.append(paths)
                raise AssertionError("explicit workspace backend fell back")
            self.calls.append(task["id"])
            return json.dumps(dict(files=[dict(path=p,content=self.data["files"][p]) for p in paths],
                                   summary="deterministic transport output"))
        raise AssertionError("unknown fixture transport")


def install_fixtures(monkeypatch, provider, *, repair=False):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED","1")
    monkeypatch.setenv("WF_SUPERVISOR_MODE","off")
    monkeypatch.setenv("WF_DEBUG_AGENT_ENABLED","0")
    monkeypatch.setenv("WF_CODEX_WORKSPACE","1")
    monkeypatch.setenv("CODEX_BIN",sys.executable)
    monkeypatch.setenv("PM_BASE_URL","http://model.invalid")
    monkeypatch.setenv("PM_API_KEY","fixture-only")
    monkeypatch.setenv("PM_MODEL","fixture")
    monkeypatch.setenv("LLM_PROVIDER","deepseek")
    monkeypatch.setattr(HttpProvider,"from_env",classmethod(lambda cls:provider))
    actual=runtime.call_model
    def call(kind, context, role=None):
        token=ROLE.set((kind,context))
        try:
            return actual(kind,context,role)
        finally:
            ROLE.reset(token)
    monkeypatch.setattr(runtime,"call_model",call)
    monkeypatch.setattr(codex_worker,"capability_probe",lambda *a,**kw:dict(available=True,reason="fixture"))
    monkeypatch.setattr(codex_worker,"isolation_available",lambda:True)
    calls=[]
    def transport(root,request,timeout,cancel):
        calls.append(request)
        source=provider.data["source"]
        assert request["allowed"]==[source] and not (Path(root)/provider.data["test"]).exists()
        text=provider.data["files"][source]
        if repair and len(calls)==1:
            text=text.replace("VALUES('CNY', 7)","VALUES('CNY', 8)")
        script=("import pathlib,sys; p=pathlib.Path(sys.argv[1]); "
                "p.parent.mkdir(parents=True,exist_ok=True); p.write_text(sys.argv[2])")
        child=subprocess.run([sys.executable,"-c",script,source,text],cwd=root,capture_output=True,text=True,timeout=10)
        return dict(reason="exit",exit_code=child.returncode,cli_invoked=True,duration_ms=1,stdout=child.stdout,stderr=child.stderr)
    monkeypatch.setattr(codex_worker,"run_workspace",transport)
    return calls


class Studio:
    def __init__(self,client,fixture):
        self.client=client
        created=client.post("/studio/runs",json=dict(source=fixture["goal"],input_mode="requirements",design_flow="v3",
                        roundtable=True,coordinated=False,turbo=False,auto_route=False))
        assert created.status_code==201,created.text
        self.rid=created.json()["id"]
        self.url="/studio/runs/"+self.rid
        self.visited=[]
    def read(self):
        result=self.client.get(self.url)
        assert result.status_code==200,result.text
        return result.json()
    def command(self,action,state=None,**kwargs):
        state=state or self.read()
        response=self.client.post(self.url+"/commands",json=dict(action=action,expected_sequence=state["sequence"],
                                 note="Fixture user确认本阶段真实输出",**kwargs))
        assert response.status_code==200,response.text
        return self.read()
    def drive(self, *, stop_at=None, allow_failure=False):
        for _ in range(18):
            s=self.read()
            self.visited.append((s["stage"],s["status"]))
            if s["stage"]==stop_at:
                return s
            if s["status"]=="complete":
                return s
            if s["status"] in ("failed","needs_resolution","needs_input","paused"):
                if allow_failure:
                    return s
                pytest.fail(str((s["stage"],s["status"],s.get("error"),s.get("stages",{}).get(s["stage"]))))
            if s["status"]=="awaiting_confirmation":
                self.command("confirm",s)
            elif s["status"]=="ready":
                self.command("start",s)
            else:
                time.sleep(.1)
        pytest.fail(str(self.visited))
    def execute(self,*,repair=False):
        body=dict(coding_worker_default="codex_workspace",max_retries=1 if repair else 0, timeout=40,
                  lane_config={"WP7":dict(coding_worker="codex_workspace",max_retries=1 if repair else 0,
                                         max_local_repairs=1 if repair else 0,lane_timeout_s=90)})
        response=self.client.post(self.url+"/orchestration-execute",json=body)
        assert response.status_code==202,response.text
        deadline=time.monotonic()+100
        while time.monotonic()<deadline:
            response=self.client.get(self.url+"/orchestration-execution")
            if response.status_code==200:
                s=response.json()["state"]
                if s["status"] in ("complete","failed","awaiting_approval","paused"):
                    return s
            time.sleep(.1)
        pytest.fail("execution timeout")


@pytest.mark.parametrize("cli",[False,True],ids=["quote-web","word-count-cli"])
def test_natural_goal_v3_to_clean_delivery(tmp_path,monkeypatch,cli):
    f=inputs(cli)
    provider=FixtureProvider(f)
    calls=install_fixtures(monkeypatch,provider,repair=not cli)
    with TestClient(create_app(tmp_path/"studio.sqlite")) as client:
        studio=Studio(client,f)
        assert studio.client.post(studio.url+"/orchestration-execute",json={}).status_code in (409,422)
        s=studio.drive()
        assert s["status"]=="complete" and s["design_flow"]=="v3"
        assert s["logical_design"]["design_version"]==3
        assert s["design_confirmation"] and s["design_prepared"]["digest"]
        assert all(key in provider.calls for key in ("v3_architecture_initial","v3_architecture_final","v3_domain","v3_interactions","v3_engineering","plan"))
        assert ("architecture","awaiting_confirmation") in studio.visited
        assert ("confirmation","awaiting_confirmation") in studio.visited
        executed=studio.execute(repair=not cli)
        assert executed["status"]=="complete",executed
        assert executed["lanes"]["WP7"]["worker_result"]["cli_invoked"] is True
        assert len(calls)==(1 if cli else 2) and not provider.legacy_dev
        assert len({c["attempt_id"] for c in calls})==len(calls)
        report=executed["report"]
        assert report["passed"]
        assert executed["options"]["design_flow"] == "v3"
        assert executed["options"]["project_policy_digest"] == s["design_confirmation"]["policy_digest"]
        assert acceptance.valid_evidence(report,report["commit_sha"],executed["options"]["acceptance_digest"])
        archive=client.get(studio.url+"/workspace-archive")
        assert archive.status_code==200,archive.text
        if not cli:
            # The first CLI exit was transport-success; the real host gate was not.
            # Read actual durable event evidence, never set the checkpoint or verdict.
            with sqlite3.connect(tmp_path/"execution_events.sqlite3") as records:
                events=[(seq,kind,json.loads(value)) for seq,kind,value in records.execute(
                    "SELECT seq,type,body FROM execution_events WHERE run_id=? ORDER BY seq",(studio.rid,))]
            starts=[seq for seq,kind,d in events if kind=="codex_worker.started" and d.get("lane")=="WP7"]
            failed=[seq for seq,kind,d in events if kind=="node.status" and d.get("node")=="gate_node"
                    and d.get("workstream_id")=="WP7" and d.get("test_summary",{}).get("failed",0)>0]
            assert len(starts)==2 and failed and starts[0]<failed[0]<starts[1]
        if cli:
            assert not executed["design"]["db_ddl"] and not executed["design"]["api_contracts"]
            assert report["checks"] and all(row["status"]=="passed" for row in report["checks"])
            native=next(row for row in report["checks"] if row["check_id"]=="word-count")
            assert native["driver"]=="pytest"
            assert native["evidence"]["passed_cases"]==["test_count::test_command_counts_words_and_empty_text"]
            assert native["evidence"]["frozen_fingerprint"]==acceptance.fingerprint(f["files"][f["test"]])
            rebuild=client.post(studio.url+"/release/rebuild-verify")
            assert rebuild.status_code==200,rebuild.text
            proof=rebuild.json()
            assert proof["source_commit"]==report["commit_sha"] and proof["cleanup"]
            assert {row["check_id"] for row in proof["checks"]}=={"counter.build","counter.verify","word-count"}
            assert all(row["status"]=="passed" for row in proof["checks"])
        else:
            assert report["test_summary"]["coverage"]>=80
            from tools.verify_acceptance import recheck
            candidate=tmp_path/"candidate.zip"
            candidate.write_bytes(archive.content)
            assert recheck(candidate,executed["design"],executed["options"])["passed"]
        import zipfile
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            assert z.read(f["test"]).decode()==f["files"][f["test"]]


@pytest.mark.parametrize("gap,invalid_plan",[(True,False),(False,True)],ids=["missing-contract","unplanned-file"])
def test_v3_rejects_invalid_generated_design_or_plan(tmp_path,monkeypatch,gap,invalid_plan):
    f=inputs()
    provider=FixtureProvider(f,gap=gap,invalid_plan=invalid_plan)
    calls=install_fixtures(monkeypatch,provider)
    with TestClient(create_app(tmp_path/"studio.sqlite")) as client:
        studio=Studio(client,f)
        state=studio.drive(allow_failure=True)
        assert state["status"]!="complete" and not state.get("design_confirmation")
        assert client.post(studio.url+"/orchestration-execute",json={}).status_code in (409,422)
        assert not calls
        assert not provider.legacy_dev

def test_v3_semantic_rejection_survives_passing_named_test_and_coverage(doc,tmp_path):
    from backend.studio import contract_gate as cg
    rule, criterion = cg.criteria(doc)[0]
    ac = criterion["ac_id"]
    fn = cg.test_name(ac)
    test_path = next(path for paths in cg.files_by_stream(doc).values() for path in paths
                     if Path(path).name.startswith("test_") and path.endswith(".py"))
    source = tmp_path/test_path
    source.parent.mkdir(parents=True)
    source.write_text(f"def {fn}():\n    assert 2+2==4\n","utf8")
    provider=Reviewer(doc)
    provider.rows[0]=[ac,False,"Assertion does not verify the required business behavior"]
    report=dict(commit_sha="a"*40,test_summary=dict(passed_cases=[test_path+"::"+fn],
                coverage=100,coverage_source="coverage.py",exit_code=0,failed=0,skipped=0),smoke_scenarios=[])
    rows=cg.final_review(doc,tmp_path,report,provider,strict_semantics=True)
    rejected=next(r for r in rows if r["name"]=="AC/"+ac)
    assert not rejected["passed"], rejected
    assert not cg.verified(doc,report)

def test_v3_public_rule_revision_cannot_run_stale_confirmation(tmp_path,monkeypatch):
    f=inputs()
    provider=FixtureProvider(f)
    calls=install_fixtures(monkeypatch,provider)
    with TestClient(create_app(tmp_path/"studio.sqlite")) as client:
        studio=Studio(client,f)
        state=studio.drive()
        assert state["design_confirmation"]["design_digest"]==state["design_prepared"]["digest"]
        response=client.put(studio.url+"/project-rules",json=dict(expected_sequence=state["sequence"],
                    rules={"STYLE":"使用明确的函数命名和格式"},note="人工修改冻结前规则"))
        assert response.status_code==200,response.text
        changed=studio.read()
        assert changed["project_rules"]["digest"]!=state["design_confirmation"]["policy_digest"]
        response=client.post(studio.url+"/orchestration-execute",json=dict(coding_worker_default="codex_workspace"))
        assert response.status_code==409,response.text
        assert not calls and client.get(studio.url+"/orchestration-execution").status_code==404

