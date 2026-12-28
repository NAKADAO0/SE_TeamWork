"""Runtime invariants and integration against existing planning/delivery services.

Model outputs are deterministic test doubles. These tests do not claim live model
quality, external platform validation, or code execution.
"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.api import create_app
from backend.store import PlanStore
from backend.studio import storage
from backend.studio.runtime import call_model
from backend.app.planner.smart_rules import plan_with_provider as original_plan

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads(
    (ROOT / "examples/contracts/chat/design-spec.json").read_text(encoding="utf-8")
)
ENV = {"PM_BASE_URL":"http://model.invalid", "PM_API_KEY":"test-only", "PM_MODEL":"test-only"}


def model(kind, context, role=None):
    from backend.studio.design_steps import SCHEMAS
    if kind in SCHEMAS:
        if kind.startswith("architecture_"):
            spec = context["baseline"]
            modules = [m["id"] for m in spec.get("modules", [])] or ["M1"]
            reply = dict(summary="预约架构", target_stack={}, layers="单体", communication="HTTP",
                infrastructure="统一认证", consistency="本地事务", decisions=["范围小，采用单体"],
                boundaries=[dict(module_id=m, requirement_ids=[r["id"] for r in spec["requirements"]], responsibility="预约", directory=m, depends_on=[], owns=[]) for m in modules],
                repo_layout=[dict(path="app/main.py", role="backend", owner_module=modules[0], responsibility="入口")])
            if kind.endswith("initial"):
                reply.update(reviewers=["data","security"])
            else:
                reply.update(responses=[dict(proposal_id=x["id"], disposition="accepted", reason="已采纳")
                                        for x in context["proposals"]])
        else:
            reply = {
                "domain": dict(entities=[],shared_types={},enums={},state_machines=[],invariants=[]),
                "interactions": dict(api_contracts=[], flows=[]),
                "design_repair": dict(states=dict(state_machines=[],invariants=[context.get("revision_note","预约")])),
                "design_check": dict(summary="一致",blockers=[]),
            }[kind]
        return SCHEMAS[kind].model_validate(reply).model_dump()
    if kind == "specialists":
        return {"roles": []}
    if kind == "proposal":
        return dict(summary=role["name"]+"独立方案", sections=[dict(title="职责设计",content="围绕已确认需求提供具体设计与验收边界",requirement_ids=["R1"])],
                    replies=[dict(proposal_id=context["reply_targets"][0]["id"],position="supplement",reason="补充边界",change="补充方案中的异常处理")] if context.get("reply_targets") else [],
                    evidence=["用户提供的规格"], risks=[], questions=[], disagreements=[])
    if kind == "synthesis":
        return dict(summary="保留输入规格，确认已有设计", spec=copy.deepcopy(context.get("human_draft") or context.get("baseline") or SPEC), assumptions=[], questions=[], disagreements=[],
                    decisions=[dict(proposal_id=p["id"],disposition="accepted",reason="符合已确认范围") for p in context["proposals"]])
    return dict(summary="审查通过", passed=True, issues=[])


def offline_pm(spec, template, config, **kwargs):
    return original_plan(spec, template, config, mode="offline_rule")


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"studio.sqlite3"
        self.env=patch.dict("os.environ",ENV)
        self.env.start(); self.addCleanup(self.env.stop)
        self.mock=patch("backend.studio.runtime.call_model",side_effect=model).start()
        self.addCleanup(patch.stopall)
        patch("backend.workflow.plan_with_provider",side_effect=offline_pm).start()
        self.client=TestClient(create_app(self.path))
        self.client.__enter__();self.addCleanup(self.client.__exit__,None,None,None)

    def create(self):
        response=self.client.post('/studio/runs',json={"source":json.dumps(SPEC),"input_mode":"spec"})
        response.raise_for_status();return response.json()["id"]

    def read(self,rid):return self.client.get('/studio/runs/'+rid).json()

    def command(self,rid,action,**extra):
        response=self.client.post('/studio/runs/'+rid+'/commands',json={"action":action,"expected_sequence":self.read(rid)["sequence"],**extra})
        response.raise_for_status();return self.read(rid)

    def test_resume_planning_gate_refreshes_only_exhausted_attempts(self):
        rid = self.create()
        store = PlanStore(self.path)
        with patch("backend.studio.api.work"):
            for error, cycle in [("任务规则校验未通过：重复写入", 1),
                                 ("模型请求超时", 1), ("任务规则校验未通过：缺证", 2)]:
                storage.change(store, rid, "test.failed", mutate=lambda s: s.update(
                    status="failed", stage="planning", planning_epoch=3, error=error))
                self.command(rid, "resume")
                state = storage.read(store, rid)
                self.assertEqual(state["planning_epoch"], 3)
                self.assertEqual(state["planning_retry"], cycle)

    def test_coordinator_merges_and_distributes_partial_reply(self):
        def coordinated_model(kind, context, role=None):
            if kind == "coordinate":
                self.assertEqual(role["id"], "coordinator")
                self.assertEqual(set(context["candidates"]), {"D1", "D2", "R1"})
                return dict(questions=[
                    dict(sources=refs, topic_key=key, question=text, new_conflict="",
                         recommendation="推荐第一项", impact="影响首版", options=[dict(label="是"), dict(label="否")])
                    for key, text, refs in [("web", "用 Web 吗？", ["D1", "R1"]), ("pdf", "需要 PDF 吗？", ["D2"])]
                ], internal={})
            if kind == "distribute":
                return dict(resolutions={"Q1":dict(quote="用 Web"), "Q2":dict(quote="", choice="支持 PDF", reason="便于打印")})
            result = model(kind, context, role)
            if not context.get("answers"):
                if kind == "synthesis":
                    result["questions"] = ["选择平台？", "导出格式？"]
                if kind == "review":
                    result.update(passed=False, issues=[dict(id="P", question="桌面还是网页？", severity="blocking",
                                                             message="平台未定", requires_user=True)])
            return result

        self.mock.side_effect = coordinated_model
        rid = self.create()
        storage.change(PlanStore(self.path), rid, "test.roundtable",
                       mutate=lambda s: s.update(roundtable=True, coordinated=True))
        state = self.command(rid, "start")
        self.assertEqual(state["status"], "needs_input", state.get("error"))
        info = state["stages"]["requirements"]
        self.assertEqual(info["questions"], ["用 Web 吗？", "需要 PDF 吗？"])
        state = self.command(rid, "answer", note="用 Web")
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        decisions = state["answers"][-1]["decisions"]
        self.assertEqual([d["status"] for d in decisions], ["answered", "delegated"])
        self.assertEqual(len(decisions[0]["sources"]), 2)
        self.assertEqual(state["stages"]["requirements"]["team_decisions"][0]["reason"], "便于打印")
        for kind in ("proposal", "synthesis", "review"):
            call = next(c for c in reversed(self.mock.call_args_list) if c.args[0] == kind)
            self.assertEqual(call.args[1]["resolved_decisions"], decisions)

    def test_saved_sample_handoff_reaches_product_request(self):
        result = self.client.post("/studio/samples/wechat/load")
        result.raise_for_status()
        rid = result.json()["id"]
        first, latest = self.read(rid)["artifacts"]
        self.assertEqual((first["version"], latest["version"]), (1, 2))
        snapshot = first["requirements_handoff"]
        gap = next(issue for issue in snapshot["open_issues"] if "REQ-SCOPE-001" in issue["requirement_ids"])
        rule = next(req for req in snapshot["requirements"] if req["id"] == "REQ-SCOPE-001")
        document = self.client.get(f"/studio/runs/{rid}/proposals/requirements?version=1&download=true")
        self.assertIn(rule["acceptance"], document.text)
        self.assertIn(gap["question"], document.text)
        decisions = [issue for issue in snapshot["open_issues"] if issue["owner"] == "decision"]
        self.assertGreater(len(decisions), 1)
        heading = "<h2>需要负责人决定</h2>"
        self.assertEqual(document.text.count(heading), 1)
        group = document.text.split(heading, 1)[1].split("</section>", 1)[0]
        self.assertEqual(group.count("<li>"), len(decisions))

        received = []
        original = call_model
        def capture(kind, context, role=None):
            if kind == "proposal" and context["stage"] == "product":
                output = model(kind, context, role)
                with patch("backend.studio.runtime.HttpProvider.from_env") as provider:
                    provider.return_value.complete.return_value = json.dumps(output)
                    result = original(kind, context, role)
                    request = provider.return_value.complete.call_args.args[0]
                    received.append(json.loads(request[-1]["content"])["requirements_handoff"])
                    return result
            if kind == "agenda":
                return dict(summary="设计议程", batches=[[dict(role="product", task="设计功能"),
                                                             dict(role="tester", task="设计验证")]])
            return model(kind, context, role)
        self.mock.side_effect = capture
        self.command(rid, "confirm")
        self.assertTrue(received)
        self.assertTrue(all(packet == latest["requirements_handoff"] for packet in received))

    def test_chat_sandbox_entry_preserves_classic_studio(self):
        with patch.dict("os.environ", {"STUDIO_CHAT_SANDBOX":"1"}):
            with TestClient(create_app(Path(self.temp.name) / "chat.sqlite3")) as client:
                response = client.get("/")
                self.assertEqual(response.url.path, "/frontend/chat.html")
                self.assertEqual(client.get("/index.html").status_code, 200)
                self.assertEqual(client.get("/frontend/studio.html").status_code, 200)
                self.assertEqual(client.get("/studio/runs").json(), [])
                client.post("/studio/runs", json={"source":"灵感笔记，做给谁用待讨论。","roundtable":True,"coordinated":False})
                self.assertIn("灵感笔记", client.get("/studio/runs").json()[0]["product"])

    def test_non_chat_answer_requires_new_spec_and_independent_review(self):
        spec = dict(product="实验室储物柜", requirements=[
            dict(id="LOCKER-7", goal="归还钥匙后处理柜位", acceptance="归还后更新记录"),
            dict(id="LOCKER-9", goal="查询空柜", acceptance="显示当前空柜数量"),
        ])
        revision = dict(id="LOCKER-7", goal="归还钥匙后立即释放柜位", acceptance="归还后空柜数量加一")
        def locker_model(kind, context, role=None):
            result = model(kind, context, role)
            if kind == "input_brief":
                return dict(summary="储物柜", confirmed_facts=[], assumptions=[], open_questions=[], clarification=None)
            if kind == "synthesis" and context["stage"] == "requirements":
                result["spec"] = copy.deepcopy(spec)
                if context["answers"]:
                    result["spec"]["requirements"][0] = revision
            if kind == "review" and context["stage"] == "requirements":
                if context["answers"]:
                    self.assertEqual(context["draft"]["spec"]["requirements"][0], revision)
                    result["verified_answers"] = [dict(issue_id="review:RETURN", evidence="归还立即释放，空柜数加一")]
                else:
                    result.update(passed=False, issues=[dict(id="RETURN", severity="blocking", requires_user=True,
                        message="归还流程缺少释放时点", question="归还钥匙时立即释放还是检查后释放？",
                        requirement_ids=["LOCKER-7", "LOCKER-9"], impact="影响空柜数量的更新时间")])
            return result

        self.mock.side_effect = locker_model
        rid = self.client.post("/studio/runs", json=dict(source="做一个实验室储物柜系统",
                               roundtable=True, coordinated=False)).json()["id"]
        self.command(rid, "start")
        original = self.command(rid, "start")["artifacts"][-1]["requirements_handoff"]
        self.assertEqual(original["open_issues"][0]["requirement_ids"], ["LOCKER-7", "LOCKER-9"])
        url = f"/studio/runs/{rid}/proposals/requirements?version="
        self.client.post(f"/studio/runs/{rid}/messages", json=dict(id="opinion", stage="requirements",
                         text="我倾向立即释放")).raise_for_status()
        self.assertEqual(self.read(rid)["artifacts"][-1]["requirements_handoff"], original)
        state = self.command(rid, "answer", note="决定立即释放",
                             answers=[dict(question_id="review:RETURN", free_text="立即释放")])
        updated = state["artifacts"][-1]["requirements_handoff"]
        self.assertEqual(updated["open_issues"], [])
        self.assertEqual(updated["requirements"][0], revision)
        self.assertEqual(len(updated["implemented"][0]["changes"]), 2)
        self.assertIn("归还后空柜数量加一", self.client.get(url+"2").text)
        old_document = self.client.get(url+"1").text
        self.assertIn("归还钥匙时立即释放还是检查后释放？", old_document)
        self.assertNotIn("已落实", old_document)
        self.command(rid, "confirm")
        self.command(rid, "start")
        packets = [call.args[1]["requirements_handoff"] for call in self.mock.call_args_list
                   if call.args[0] == "proposal" and call.args[1]["stage"] == "product"]
        self.assertTrue(packets)
        self.assertTrue(all(packet == updated for packet in packets))

    def test_three_human_gates_then_existing_planner_compile_confirm_export(self):
        rid=self.create()
        for stage,next_stage in [('requirements','product'),('product','architecture'),('architecture','planning')]:
            state=self.command(rid,'start')
            self.assertEqual(state['stage'],stage)
            self.assertEqual(state['status'],'awaiting_confirmation')
            self.assertFalse(state['stages'][stage].get('confirmed',False))
            state=self.command(rid,'confirm')
            self.assertEqual(state['stage'],next_stage)
            self.assertEqual(state['status'],'ready')
        state=self.command(rid,'start')
        self.assertEqual(state['status'],'awaiting_confirmation',state.get('error'))
        self.assertEqual(state['stage'],'confirmation')
        self.assertTrue(state['execution']['compiled'])
        ref=state['plan_ref']
        self.assertEqual(self.client.get(f"/plans/{ref['plan_id']}/export?revision=1").status_code,409)
        state=self.command(rid,'confirm')
        self.assertEqual(state['status'],'complete')
        exported=self.client.get(f"/plans/{ref['plan_id']}/export?revision=1")
        exported.raise_for_status()
        self.assertEqual(exported.json()['execution'],state['execution'])
        self.assertEqual(self.mock.call_count,27) # Requirements uses two contributors and a fixed roster.

    def test_roundtable_input_memory_replies_and_versioned_proposal_reviews(self):
        posted_during_turn = False

        def roundtable_model(kind, context, role=None):
            nonlocal posted_during_turn
            if kind == "proposal" and context["stage"] == "requirements" and not posted_during_turn:
                posted_during_turn = True
                self.client.post(route+"/messages", json=dict(
                    id="human-live", stage="requirements", text="讨论中补充：关注取消后的占用状态"
                )).raise_for_status()
            if kind == "input_brief":
                return dict(summary="确定会议室预约输入", confirmed_facts=[dict(material_id="message:human-1", quote="本校学生")],
                            assumptions=[], open_questions=[], clarification=None)
            return model(kind, context, role)

        self.mock.side_effect = roundtable_model
        result = self.client.post("/studio/runs", json=dict(source=json.dumps(SPEC), input_mode="spec", roundtable=True, coordinated=False))
        result.raise_for_status()
        rid = result.json()["id"]
        route = f"/studio/runs/{rid}"
        self.assertEqual(result.json()["stage"], "input")
        message = dict(id="human-1", stage="input", text="会议室只面向本校学生")
        sent = self.client.post(route+"/messages", json=message)
        sent.raise_for_status()
        self.assertEqual(self.client.post(route+"/messages", json=message).json()["sequence"], sent.json()["sequence"])
        self.assertEqual(self.client.post(route+"/messages", json={**message, "text":"不同的内容"}).status_code, 409)
        state = self.command(rid, "start")
        self.assertEqual(state["stage"], "requirements", state.get("error"))
        self.assertIn("human-1", state["input_brief"]["roundtable_message_ids"])
        state = self.command(rid, "start")
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        self.assertIn("human-live", state["stages"]["requirements"]["draft"]["roundtable_message_ids"])
        self.assertTrue(any(any(m["id"] == "human-live" for m in c.args[1].get("roundtable_messages", []))
                            for c in self.mock.call_args_list if c.args[0] == "proposal"))
        turn = next(e for e in state["executions"] if e["stage_id"] == "requirements" and e.get("role"))
        note = dict(id="human-2", stage="requirements", text="请明确冲突提示", reply_to=turn["key"])
        self.client.post(route+"/messages", json=note).raise_for_status()
        self.assertEqual(self.client.post(route+"/commands", json=dict(action="confirm",
                         expected_sequence=self.read(rid)["sequence"])).status_code, 409)
        state = self.command(rid, "replan", note="退回，补充冲突提示")
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        self.assertIn("human-2", state["stages"]["requirements"]["draft"]["roundtable_message_ids"])
        first = self.client.get(route+"/proposals/requirements?version=1")
        self.assertIn("已退回", first.text)
        self.assertIn("补充冲突提示", first.text)
        state = self.command(rid, "confirm")
        self.assertEqual(state["stage"], "product")
        self.assertIn("已确认", self.client.get(route+"/proposals/requirements").text)
        state = self.command(rid, "start")
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        self.assertTrue(any(c.args[1].get("role_memory") for c in self.mock.call_args_list
                            if c.args[0]=="proposal" and c.args[1]["stage"]=="product"))
        document = self.client.get(route+"/proposals/product?download=true")
        self.assertIn("产品设计 Proposal", document.text)
        self.assertIn("attachment", document.headers["content-disposition"])
        self.assertEqual(self.command(rid, "confirm")["stage"], "architecture")
        self.command(rid, "start")
        self.command(rid, "confirm")
        with patch("backend.workflow.plan_with_provider", side_effect=offline_pm) as pm:
            planned = self.command(rid, "start")
        self.assertEqual(planned["stage"], "confirmation", planned.get("error"))
        packet = pm.call_args.kwargs["proposal_handoff"]
        self.assertEqual(packet["input_brief"]["summary"], "确定会议室预约输入")
        self.assertEqual([(p["stage_id"], p["version"]) for p in packet["proposals"]],
                         [("requirements", 2), ("product", 1)])
        from backend.app.planner.prompt import build_messages, build_repair_messages
        for msgs in (build_messages(SPEC, {}, {}, packet), build_repair_messages(SPEC, {}, {}, "{}", [], packet)):
            self.assertEqual(json.loads(msgs[1]["content"])["proposal_handoff"], packet)
        stored = self.client.get("/plans/" + planned["plan_ref"]["plan_id"]).json()
        self.assertEqual(stored["plan"]["proposal_handoff"], packet)

    def test_coordinator_opens_meeting_batches_replies_and_stops_at_proposal(self):
        def meeting(kind, context, role=None):
            if kind == "agenda":
                return dict(summary="排查并发预约冲突", batches=[
                    [dict(role="product", task="梳理冲突反馈"), dict(role="requirements", task="明确占用条件")],
                    [dict(role="tester", task="验证预约冲突")]])
            if kind == "ballot":
                return dict(summary="比较备选", votes=[dict(motion=m["id"],choice=0 if not context.get("vote_results") else 2,
                            reason="检查并发预约与占用时刻") for m in context["motions"]])
            if kind == "input_brief":
                return dict(summary="预约冲突规则", confirmed_facts=[], assumptions=[],
                            open_questions=[], clarification=None)
            value = model(kind, context, role)
            if kind == "proposal" and role["id"] == "product" and not context["discussion_round"]:
                value["alternatives"] = dict(issue="占用时机", options=["审批后占用","提交即占用"])
            if kind == "proposal" and role["id"] == "tester" and context["discussion_round"]:
                value["replies"][0]["position"] = "object"
            return value
        self.mock.side_effect = meeting
        result = self.client.post("/studio/runs", json=dict(source="校园会议室预约", roundtable=True))
        result.raise_for_status()
        rid = result.json()["id"]
        state = self.read(rid)
        self.assertEqual((state["stage"], state["status"]), ("requirements", "awaiting_confirmation"), state.get("error"))
        self.assertEqual(state["executions"][0]["role"]["id"], "coordinator")
        intake_calls = [c.args[0] for c in self.mock.call_args_list if c.args[1]["stage"] == "input"]
        self.assertEqual(intake_calls, ["input_brief"])
        self.assertTrue(any(e["stage_id"] == "requirements" and ":d1:" in e["key"] for e in state["executions"]))
        state = self.command(rid, "confirm")
        self.assertEqual((state["stage"],state["status"]), ("product","awaiting_confirmation"),state.get("error"))
        self.assertEqual(self.client.get("/studio/runs/"+rid+"/proposals/product").status_code,200)

    def test_design_qa_inspects_draft_then_owner_responds_and_passes_criteria_to_codegen(self):
        def meeting(kind, context, role=None):
            if kind == "input_brief":
                return dict(summary="预约", confirmed_facts=[], assumptions=[], open_questions=[], clarification=None)
            if kind == "agenda":
                return dict(summary="讨论", batches=[[dict(role="product", task="流程"), dict(role="tester", task="测试")]])
            result = model(kind, context, role)
            if kind == "proposal" and role["id"] == "design_qa":
                if not context.get("draft"):
                    raise ValueError("设计 QA 缺少初稿")
                result["sections"] = [dict(title="预约表单", content="冲突时保留已选日期并聚焦时间框。", requirement_ids=["R1"])]
            return result

        self.mock.side_effect = meeting
        rid = self.client.post("/studio/runs", json=dict(source="预约", roundtable=True)).json()["id"]
        state = self.command(rid, "confirm")
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        posts = state["stages"]["product"]["discussion"]
        self.assertEqual([p["role"]["id"] for p in posts], ["product", "interaction", "design_qa", "product"])
        self.assertEqual(posts[-1]["replies"][0]["proposal_id"], posts[-2]["id"])
        self.assertEqual({e["role"]["id"] for e in state["executions"] if e["stage_id"] == "requirements"
                          and e.get("role")}, {"requirements", "product", "coordinator"})
        state = self.command(rid, "confirm")
        self.assertEqual((state["stage"],state["status"]), ("architecture","awaiting_confirmation"), state.get("error"))
        self.assertFalse(state.get("detailed_design"))
        self.assertEqual(len(state["stages"]["architecture"]["discussion"]), 2)
        state = self.command(rid, "confirm")
        self.assertEqual((state["stage"],state["status"]), ("planning","ready"), state.get("error"))
        self.assertFalse(state["stages"]["product"]["draft"]["spec"]["modules"])
        self.assertEqual(state["spec"]["modules"][0]["id"], "M1")
        self.assertEqual([e["node_id"] for e in state["executions"] if e["stage_id"] == "detailed_design"],
                         ["domain", "interactions", "design_check", "write_design"])
        self.assertIn("本地事务", self.client.get(f"/studio/runs/{rid}/documents/architecture").text)
        self.assertEqual(state["detailed_design"]["ui_acceptance"][0]["content"], "冲突时保留已选日期并聚焦时间框。")
        self.assertIn("冲突时保留已选日期并聚焦时间框。", self.client.get(f"/studio/runs/{rid}/proposals/product").text)
        documents = self.client.get(f"/studio/runs/{rid}/documents").json()["documents"]
        self.assertEqual([d["id"] for d in documents if d["stage_id"] == "detailed_design"],
                         ["data_model", "states", "contracts", "flows"])
        response = self.client.get(f"/studio/runs/{rid}/documents/overview_design")
        self.assertIn("冲突时保留已选日期并聚焦时间框。", response.text)
        self.assertNotIn("系统总体模块划分", response.text)
        for key in ("data_model", "states", "contracts", "flows"):
            response = self.client.get(f"/studio/runs/{rid}/documents/{key}?download=true")
            self.assertEqual(response.status_code, 200)
            self.assertIn("filename*", response.headers["content-disposition"])

        updated = self.command(rid, "revise_design", note="补充预约冲突说明")
        self.assertEqual(updated["stage"], "planning", updated.get("error"))
        self.assertEqual(updated["detailed_design"]["invariants"], ["补充预约冲突说明"])
        self.assertEqual(updated["stages"]["architecture"], state["stages"]["architecture"])
        self.assertEqual(updated["detailed_design"]["ui_acceptance"], state["detailed_design"]["ui_acceptance"])
        self.assertEqual(updated["stages"]["product"], state["stages"]["product"])
        self.assertEqual(updated["stages"]["requirements"], state["stages"]["requirements"])
        self.assertEqual(updated["review_history"], state["review_history"])
        self.assertEqual(self.client.get(f"/studio/runs/{rid}?sequence={state['sequence']}").json()["detailed_design"],
                         state["detailed_design"])

    def test_detail_repair_returns_only_to_affected_step(self):
        def blocked(kind, context, role=None):
            if kind == "input_brief":
                return dict(summary="订单", confirmed_facts=[], assumptions=[], open_questions=[], clarification=None)
            if kind == "agenda":
                return dict(summary="讨论", batches=[[dict(role="product", task="流程"), dict(role="tester", task="测试")]])
            result = model(kind, context, role)
            if kind == "design_check":
                result["blockers"] = [dict(step="contracts", evidence="统一认证", message="补充接口认证")]
            return result
        self.mock.side_effect = blocked
        rid = self.client.post("/studio/runs", json=dict(source="订单", roundtable=True)).json()["id"]
        for stage in ("product", "architecture", "detailed_design"):
            state = self.command(rid, "confirm")
            self.assertEqual(state["stage"],stage,state.get("error"))
        self.assertEqual(state["status"],"paused")
        self.assertEqual([call.args[0] for call in self.mock.call_args_list][-7:],
                         ["domain", "interactions", "design_check", "design_repair", "design_check", "design_repair", "design_check"])
        self.mock.reset_mock()
        self.mock.side_effect = model
        updated = self.command(rid, "revise_design", note="按已确认架构补充认证")
        self.assertEqual(updated["status"], "ready", updated.get("error"))
        self.assertEqual([call.args[0] for call in self.mock.call_args_list],["design_repair","design_check"])
        self.assertNotIn("blocked_parts", updated)
        self.assertEqual(updated["stages"]["architecture"],state["stages"]["architecture"])
        self.assertEqual(updated["project_rules"]["rule_source"],"auto")
        from backend.studio.contract_gate import architecture_valid
        self.assertTrue(architecture_valid(updated))
        updated["stages"]["architecture"]["draft"]["architecture"]["consistency"] = "不一致"
        self.assertFalse(architecture_valid(updated))

    def test_design_revision_cannot_skip_product_or_reopen_execution(self):
        rid = self.create()
        for stage,status in (("product","awaiting_confirmation"),("confirmation","complete"),("architecture","running")):
            state = storage.change(PlanStore(self.path),rid,"test",mutate=lambda s:s.update(
                stage=stage,status=status,coordinated=True,detailed_design={"title":"旧方案"}))
            r = self.client.post(f"/studio/runs/{rid}/commands",json={
                "action":"revise_design","expected_sequence":state["sequence"],"note":"修订"})
            self.assertEqual(r.status_code,409)

    def test_rejected_design_notes_do_not_become_ui_constraints(self):
        from backend.studio.roundtable import design_checks
        posts = [{"id": key, "role": {"id": "design_qa"}, "sections": [{"title": key}]}
                 for key in ("bad", "open", "ok")]
        decisions = [{"proposal_id": key, "disposition": outcome}
                     for key, outcome in (("bad", "rejected"), ("open", "needs_evidence"), ("ok", "accepted"))]
        self.assertEqual(design_checks(posts, decisions), [{"title": "ok"}])

    def test_only_unresolved_owner_returns_for_third_round(self):
        def meeting(kind, context, role=None):
            if kind == "input_brief":
                return dict(summary="预约", confirmed_facts=[], assumptions=[], open_questions=[], clarification=None)
            result = model(kind, context, role)
            if kind == "synthesis" and len(context["proposals"]) == 4:
                result["decisions"][-1]["disposition"] = "needs_evidence"
                result["disagreements"] = ["补充产品范围依据"]
            return result
        self.mock.side_effect = meeting
        rid = self.client.post("/studio/runs", json=dict(source="预约", roundtable=True)).json()["id"]
        state = self.read(rid)
        self.assertEqual([p["role"]["id"] for p in state["stages"]["requirements"]["discussion"]
                          if ":d2:" in p["id"]], ["product"])

    def test_only_unresolved_options_are_voted_on_again(self):
        def meeting(kind, context, role=None):
            if kind == "input_brief":
                return dict(summary="预约", confirmed_facts=[], assumptions=[], open_questions=[], clarification=None)
            if kind == "ballot":
                return dict(summary="投票", votes=[
                    dict(motion=m["id"], choice=1 if m["issue"]=="时段" or context.get("vote_results") else 0,
                         reason="采用一小时时段") for m in context["motions"]])
            result = model(kind, context, role)
            if kind == "proposal" and not context["discussion_round"]:
                result["alternatives"] = dict(issue="时段" if role["id"]=="product" else "提醒",
                                              options=["方案一","方案二"])
            return result
        self.mock.side_effect = meeting
        rid = self.client.post("/studio/runs", json=dict(source="预约", roundtable=True)).json()["id"]
        state = self.read(rid)
        ballots = [e["output"]["votes"] for e in state["executions"] if ":d2:vote:" in e["key"]]
        self.assertEqual([len(votes) for votes in ballots], [1,1])
        self.assertEqual({r["issue"]:r["winner"] for r in state["stages"]["requirements"]["draft"]["vote_results"]},
                         {"时段":1,"提醒":1})

    def test_intake_normal_entry_and_requirements_handoff(self):
        group = "给班级做一个 Android 群聊应用，首版只支持文字消息。"
        private = "做一个 Android 熟人私聊应用。"
        clear_projects = (group, private, "为实验室记录设备校准日期，到期前提醒负责人。",
                          "制作命令行工具，将目录中的观测数据转换成 CSV。")
        wechat = "我要做微信。"
        conflict = "首版必须支持班级群聊"
        attachment = "首版只做一对一聊天"
        received = []
        fail_next = False
        pause_run = None

        def complete(conversation):
            nonlocal fail_next, pause_run
            context = json.loads(conversation[1]["content"])
            self.assertNotIn("微信", conversation[0]["content"])
            self.assertNotIn("Android", conversation[0]["content"])
            materials = context["materials"]
            source = materials[0]["text"]
            resolutions = context["resolutions"]
            if fail_next and resolutions:
                fail_next = False
                raise RuntimeError("模拟模型调用中断")
            if pause_run:
                self.command(pause_run, "pause")
                pause_run = None
            evidence = [dict(material_id="source", quote=source)]
            brief = dict(summary=source, confirmed_facts=evidence, assumptions=[],
                         open_questions=["梳理业务流程和验收条件"], clarification=None)
            if source == wechat:
                brief.update(confirmed_facts=[], summary="希望做微信类应用，首版方向待形成")
                if resolutions:
                    brief["assumptions"] = ["目标用户、平台和首版范围由团队提出候选"]
                else:
                    brief["clarification"] = dict(topic_key="first-use", question="第一版最希望谁用它完成哪件事？",
                                                  impact="影响首版目标用户和核心场景", evidence=evidence)
            if source == conflict:
                if resolutions:
                    brief.update(summary="首版以班级群聊为准",
                                 confirmed_facts=[dict(material_id="answer:1", quote=resolutions[0]["text"])])
                else:
                    brief.update(summary="两份材料对首版聊天形态有冲突", confirmed_facts=[],
                                 clarification=dict(topic_key="chat-scope", question="首版以哪条为准？",
                                                    impact="决定首版采用群聊还是一对一聊天",
                                                    evidence=evidence + [dict(material_id="attachment:1", quote=attachment)]))
            return json.dumps(brief, ensure_ascii=False)

        def meeting(kind, context, role=None):
            if kind == "input_brief":
                return call_model(kind, context, role)
            self.assertEqual(context["stage"], "requirements")
            received.append(context["input_brief"])
            if kind == "agenda":
                return dict(summary="讨论首版要求", batches=[
                    [dict(role="product", task="梳理场景"), dict(role="requirements", task="梳理验收")]])
            return model(kind, context, role)

        self.mock.side_effect = meeting
        with patch("backend.studio.runtime.HttpProvider.from_env") as provider:
            provider.return_value.complete.side_effect = complete
            for source in (*clear_projects, wechat, conflict):
                with self.subTest(source=source):
                    received.clear()
                    options = dict(attachments=[dict(name="补充规格.md", text=attachment)]) if source == conflict else {}
                    response = self.client.post("/studio/runs", json=dict(source=source, roundtable=True, **options))
                    response.raise_for_status()
                    rid = response.json()["id"]
                    state = self.read(rid)
                    if source in (wechat, conflict):
                        self.assertEqual((state["stage"], state["status"]), ("input", "needs_input"), state.get("error"))
                        self.assertEqual(received, [])
                        waiting_sequence = state["sequence"]
                        question = state["stages"]["input"]["draft"]["clarification"]
                        if source == conflict:
                            self.assertEqual([e["quote"] for e in question["evidence"]], [conflict, attachment])
                            fail_next = True
                            state = self.command(rid, "answer", note="以正文为准，首版必须支持班级群聊")
                            self.assertEqual(state["status"], "failed")
                            saved = self.read(rid)["stages"]["input"]["resolutions"]
                            self.assertEqual(saved[0]["text"], "以正文为准，首版必须支持班级群聊")
                            pause_run = rid
                            self.assertEqual(self.command(rid, "resume")["status"], "paused")
                            self.assertFalse(received)
                            state = self.command(rid, "resume")
                            self.assertEqual(state["input_brief"]["resolutions"], saved)
                            self.assertEqual(state["input_brief"]["confirmed_facts"][0]["quote"], saved[0]["text"])
                        else:
                            state = self.command(rid, "answer", delegate_input=True)
                            self.assertTrue(state["input_brief"]["resolutions"][0]["delegated"])
                            self.assertEqual(state["input_brief"]["confirmed_facts"], [])
                        route = "/studio/runs/" + rid
                        replay = self.client.get(route, params=dict(sequence=waiting_sequence)).json()
                        self.assertEqual(replay["stages"]["input"]["draft"]["clarification"], question)
                        self.assertEqual(self.client.post(route + "/commands", json=dict(
                            action="answer", expected_sequence=waiting_sequence, delegate_input=True)).status_code, 409)
                    self.assertEqual((state["stage"], state["status"]), ("requirements", "awaiting_confirmation"), state.get("error"))
                    self.assertTrue(received)
                    self.assertTrue(all(packet == state["input_brief"] for packet in received))
                    self.assertIsNone(state["input_brief"]["clarification"])
                    if source in clear_projects:
                        self.assertEqual(state["input_brief"]["confirmed_facts"], [dict(material_id="source", quote=source)])
                    self.assertEqual(sum(e["stage_id"] == "requirements" and e["key"].endswith(":agenda")
                                         for e in state["executions"]), 1)

    def test_resource_recompile_snapshot_lock_and_manual_execution_boundary(self):
        rid = self.create()
        for _ in range(3):
            self.command(rid, 'start')
            self.command(rid, 'confirm')
        before = self.command(rid, 'start')
        config = dict(max_concurrency=1, role_capacity=dict(backend=1, frontend=1, qa=1))
        state = self.command(rid, 'compile', config=config)
        self.assertEqual(state['execution']['config']['max_concurrency'], 1)
        self.assertTrue(all(len(batch) <= 1 for batch in state['execution']['batches']))
        self.assertNotEqual(before['execution']['execution_plan_id'], state['execution']['execution_plan_id'])
        old = self.client.get(f'/studio/runs/{rid}?sequence={before["sequence"]}').json()
        self.assertEqual(old['execution'], before['execution'])
        stale = self.client.post(f'/studio/runs/{rid}/commands', json=dict(action='compile', expected_sequence=before['sequence'], config=config))
        self.assertEqual(stale.status_code, 409)
        with patch('backend.agent_bridge.lab1_request') as dispatch:
            confirmed = self.command(rid, 'confirm')
            dispatch.assert_not_called()
        self.assertEqual(confirmed['status'], 'complete')
        denied = self.client.post(f'/studio/runs/{rid}/commands', json=dict(action='compile', expected_sequence=confirmed['sequence'], config=config))
        self.assertEqual(denied.status_code, 409)
        exported = self.client.get(f'/plans/{state["plan_ref"]["plan_id"]}/export?revision=1').json()
        self.assertEqual(exported['execution'], state['execution'])

    def test_reviewer_receives_real_proposals_and_gate_uses_consolidated_questions(self):
        def questions(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='proposal':result['questions']=['重复问题']
            if kind=='synthesis':result['questions']=['合并后的阻断问题']
            return result
        self.mock.side_effect=questions
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['stages']['requirements']['questions'],['合并后的阻断问题'])
        review_call=next(c for c in self.mock.call_args_list if c.args[0]=='review')
        self.assertEqual(len(review_call.args[1]['proposals']),4)
        self.assertTrue(all(p['summary'] for p in review_call.args[1]['proposals']))

    def test_initial_proposals_are_independent(self):
        rid=self.create();self.command(rid,'start')
        calls=[c for c in self.mock.call_args_list if c.args[0]=='proposal' and c.args[1]['discussion_round']==0]
        self.assertEqual({call.args[2]["id"] for call in calls}, {"requirements", "product"})
        self.assertTrue(all(c.args[1]['previous_discussion']==[] for c in calls))

    def test_requires_user_never_auto_confirms_or_revises(self):
        def ask(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['questions']=['是否要求后台持续定位？']
            return result
        self.mock.side_effect=ask
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input',state.get('error'))
        self.assertEqual(len(state['artifacts']),1)
        response=self.client.post('/studio/runs/'+rid+'/commands',json={"action":"confirm","expected_sequence":state['sequence']})
        self.assertEqual(response.status_code,409)

    def test_review_repairs_at_most_twice_and_keeps_all_versions(self):
        def fail_review(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='review':result=dict(summary="接口证据不足",passed=False,issues=[dict(id='ARC1',severity='blocking',message='需要补设计',requires_user=False)])
            return result
        self.mock.side_effect=fail_review
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_resolution',state.get('error'))
        self.assertEqual(len(state['artifacts']),3)
        self.assertEqual(sum(f.get('trigger')=='automatic_revision' for f in state['feedback']),2)
        self.assertEqual(state['feedback'][0]['source_node'],'generate')
        self.assertEqual(state['feedback'][0]['target_node'],'collaborate')
        self.assertTrue(all(f['resolved'] for f in state['feedback']))
        self.assertEqual(sum(c.args[0]=='review' for c in self.mock.call_args_list),3)
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),4)

        self.mock.side_effect=model
        repaired=self.command(rid,'replan',note='补充接口设计并重新审查')
        self.assertEqual(repaired['status'],'awaiting_confirmation')
        self.assertEqual(repaired['stage_budgets'],state['stage_budgets'])

    def test_explicit_risk_acceptance_keeps_failed_review_and_requires_confirmation(self):
        def fail_review(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='review':result=dict(summary="尚有技术风险",passed=False,issues=[dict(id='ARC1',severity='blocking',message='平台需后续验证',requires_user=False)])
            return result
        self.mock.side_effect=fail_review
        rid=self.create();self.command(rid,'start')
        state=self.command(rid,'accept_risk',note='接受平台风险，将验证列为开发前置条件')
        self.assertEqual(state['status'],'awaiting_confirmation')
        self.assertFalse(state['stages']['requirements']['review']['passed'])
        self.assertTrue(state['stages']['requirements']['risk_accepted'])
        self.assertEqual(self.command(rid,'confirm')['stage'],'product')

    def test_unresolved_discussion_has_at_most_two_extra_rounds(self):
        def disagree(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['disagreements']=['平台能力尚无证据']
            return result
        self.mock.side_effect=disagree
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'awaiting_confirmation',state.get('error'))
        self.assertEqual(sum(c.args[0]=='synthesis' for c in self.mock.call_args_list),3)
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),6)
        self.assertEqual(state['stages']['requirements']['discussion_notes'],['平台能力尚无证据'])
        self.assertTrue(state['stages']['requirements']['review']['passed'])

    def test_advisory_disagreements_do_not_block_any_front_stage(self):
        def advisory(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['disagreements']=['窗口暂采用两小时，后续校准','删除备份的实现由架构阶段验证']
            if kind=='review':result.update(issues=[dict(id='NOTE',severity='warning',category='technical',message='实现验证尚未完成',requires_user=False)])
            return result
        self.mock.side_effect=advisory
        rid=self.create()
        for stage in ('requirements','product','architecture'):
            state=self.command(rid,'start')
            self.assertEqual(state['status'],'awaiting_confirmation',state.get('error'))
            self.assertEqual(state['stages'][stage]['questions'],[])
            self.assertEqual(state['stage_budgets'][stage]['used'],0)
            self.assertEqual(len(state['stages'][stage]['discussion_notes']),2)
            self.assertFalse(state['stages'][stage]['provisional'])
            self.command(rid,'confirm')

    def test_real_user_conflict_blocks_even_when_review_says_passed(self):
        def conflict(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['disagreements']=['违规次数和异常次数的口径不同']
            if kind=='review':result.update(issues=[dict(id='SCOPE',severity='blocking',category='scope',message='违规次数不能直接等同异常次数，需要用户裁决',requires_user=True)])
            return result
        self.mock.side_effect=conflict
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input')
        self.assertFalse(state['stages']['requirements']['review']['passed'])
        self.assertEqual(state['stages']['requirements']['discussion_notes'],[])
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='accept_risk',expected_sequence=state['sequence'],note='直接忽略'))
        self.assertEqual(response.status_code,409)

    def test_inconsistent_review_uses_bounded_repairs_without_empty_question_gate(self):
        def inconsistent(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='review':result.update(passed=False,issues=[])
            return result
        self.mock.side_effect=inconsistent
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_resolution')
        self.assertEqual(sum(c.args[0]=='review' for c in self.mock.call_args_list),3)
        self.assertFalse(state['stages']['requirements']['review']['passed'])
        self.assertEqual(state['stage_budgets']['requirements']['used'],0)

    def test_declared_critical_conflict_cannot_be_mislabelled_as_no_user_needed(self):
        def conflict(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='review':result.update(issues=[dict(id='SCOPE',severity='blocking',category='scope',message='存在范围冲突',requires_user=False)])
            return result
        self.mock.side_effect=conflict
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input')
        self.assertTrue(state['stages']['requirements']['review']['issues'][0]['requires_user'])
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='accept_risk',expected_sequence=state['sequence'],note='忽略范围冲突'))
        self.assertEqual(response.status_code,409)

    def test_reassess_old_false_gate_uses_saved_review_without_new_calls(self):
        rid=self.create();self.command(rid,'start')
        def old_gate(state):
            state['status']='needs_input'
            state['stages']['requirements']['review']['passed']=False
        storage.change(PlanStore(self.path),rid,'test.old_gate',mutate=old_gate)
        before=self.read(rid);calls=len(self.mock.call_args_list)
        after=self.command(rid,'reassess')
        self.assertEqual(after['status'],'awaiting_confirmation')
        self.assertEqual(len(self.mock.call_args_list),calls)
        self.assertEqual(after['stage_budgets'],before['stage_budgets'])
        self.assertFalse(after['stages']['requirements'].get('confirmed',False))
        self.assertEqual(after['artifacts'],before['artifacts'])

    def test_reassess_rejects_changed_artifact_and_real_questions(self):
        rid=self.create();self.command(rid,'start')
        def changed(state):
            state['status']='needs_input'
            state['stages']['requirements']['draft']['spec']['product']='尚未审查的新方案'
        storage.change(PlanStore(self.path),rid,'test.changed',mutate=changed)
        before=self.read(rid)
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='reassess',expected_sequence=before['sequence']))
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.read(rid),before)
        def ask(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['questions']=['确认范围']
            return result
        self.mock.side_effect=ask
        rid=self.create();before=self.command(rid,'start')
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='reassess',expected_sequence=before['sequence']))
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.read(rid),before)

    def test_program_gate_rejects_changed_imported_scope_even_when_model_passes(self):
        def change_scope(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['spec']['scope']['included'].append('支付')
            return result
        self.mock.side_effect=change_scope
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input',state.get('error'))
        self.assertFalse(state['stages']['requirements']['review']['passed'])
        self.assertTrue(any(i['id']=='BASELINE-scope' for i in state['stages']['requirements']['review']['issues']))

    def test_synthesis_repair_identifies_missing_and_unknown_proposals(self):
        from backend.studio.runtime import validate_decisions
        with self.assertRaisesRegex(ValueError, "missing-id.*unknown-id"):
            validate_decisions({"decisions": [{"proposal_id": "unknown-id"}]}, [{"id": "missing-id"}])

    def test_imported_architecture_lead_reviews_and_pm_handoff(self):
        rid = self.create()
        storage.change(PlanStore(self.path), rid, "test.import", mutate=lambda s: s.update(
            stage="architecture", imported_design={"name": "验收.md"},
            detailed_design={"title": "验收蓝图"}))
        ready = self.command(rid, "start")
        self.assertEqual(ready["status"], "awaiting_confirmation", ready.get("error"))
        discussion = ready["stages"]["architecture"]["discussion"]
        self.assertEqual([x["role"]["id"] for x in discussion], ["data","security"])
        self.assertEqual([c.args[0] for c in self.mock.call_args_list],
                         ["architecture_initial", "proposal", "proposal", "architecture_final"])
        state = self.command(rid, "confirm")
        from backend.studio.adapter import pm_handoff
        self.assertEqual(pm_handoff(state)["architecture_decisions"]["consistency"], "本地事务")
        self.assertEqual(state["detailed_design"], {"title":"验收蓝图"})

    def test_architecture_replan_invalidates_detail_and_preserves_history(self):
        rid = self.create()
        for _ in range(3):
            self.command(rid, "start")
            self.command(rid, "confirm")
        old = {"repo_layout": [{"path": "old.py"}]}
        storage.change(PlanStore(self.path), rid, "test.seed", mutate=lambda s: s.update(
            coordinated=True, roundtable=True, detailed_design=old, stage="confirmation", review_history=[],
            plan_ref={"plan_id": "old", "revision": 1}, execution={"old": True}, validation={"old": True}))
        before = self.read(rid)
        state = self.command(rid, "replan", target_stage="architecture", note="重新设计事务策略")
        self.assertIsNone(state["plan_ref"])
        self.assertNotIn("execution", state)
        self.assertNotIn("validation", state)
        self.assertNotIn("detailed_design", state)
        self.assertEqual(state["status"], "awaiting_confirmation", state.get("error"))
        state = self.command(rid, "confirm")
        self.assertEqual(state["stage"], "planning", state.get("error"))
        from backend.studio.adapter import pm_handoff
        self.assertEqual(pm_handoff(state)["detailed_design"]["repo_layout"][0]["path"], "app/main.py")
        snapshot = self.client.get(f"/studio/runs/{rid}?sequence={before['sequence']}").json()
        self.assertEqual(snapshot["detailed_design"], old)

    def test_cross_stage_replan_invalidates_downstream_but_preserves_history(self):
        rid=self.create()
        for _ in range(3):self.command(rid,'start');self.command(rid,'confirm')
        before=self.read(rid)
        state=self.command(rid,'replan',target_stage='product',note='重新核对页面异常状态')
        self.assertTrue(state['stages']['requirements']['confirmed'])
        self.assertFalse(state['stages']['product'].get('confirmed',False))
        self.assertFalse(state['stages']['architecture'].get('confirmed',False))
        self.assertGreater(len(state['artifacts']),len(before['artifacts']))
        self.assertTrue(any(a['superseded'] for a in state['artifacts']))
        cross=next(f for f in state['feedback'] if f['scope']=='cross_stage')
        self.assertEqual(cross['target_node'],'collaborate')
        self.assertEqual(cross['target_stage'],'product')
        snapshot=self.client.get(f"/studio/runs/{rid}?sequence={before['sequence']}").json()
        self.assertEqual(snapshot,before)

    def test_stale_commands_and_browsing_do_not_mutate(self):
        rid=self.create();before=self.read(rid)
        response=self.client.post('/studio/runs/'+rid+'/commands',json={"action":"start","expected_sequence":999})
        self.assertEqual(response.status_code,409)
        self.client.get('/studio/definition');self.client.get('/studio/runs/'+rid+'/events')
        self.client.get('/studio/runs/'+rid+'?sequence=1')
        self.assertEqual(self.read(rid),before)

    def test_pause_at_call_boundary_resume_reuses_successful_results(self):
        rid=self.create();triggered=False
        def pause(kind,context,role=None):
            nonlocal triggered
            result=model(kind,context,role)
            if kind=='proposal' and not triggered:
                triggered=True
                storage.change(PlanStore(self.path),rid,'command.pause',mutate=lambda s:s.update(pause_requested=True,status='pausing'))
            return result
        self.mock.side_effect=pause
        state=self.command(rid,'start')
        self.assertEqual(state['status'],'paused')
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),1)
        state=self.command(rid,'resume')
        self.assertEqual(state['status'],'awaiting_confirmation')
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),4)
        self.assertEqual(sum(f.get('trigger')=='peer_discussion' for f in state['feedback']),1)

    def test_bad_model_response_is_failed_not_silently_simulated(self):
        self.mock.side_effect=ValueError('模型 JSON 无效')
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'failed')
        self.assertEqual(state['artifacts'],[])
        self.assertIn('模型 JSON 无效',state['error'])
        self.mock.side_effect=model
        self.assertEqual(self.command(rid,'resume')['status'],'awaiting_confirmation')

    def test_server_restart_preserves_events_and_pauses_interrupted_run(self):
        rid=self.create()
        storage.change(PlanStore(self.path),rid,'command.start',mutate=lambda s:s.update(status='running'))
        with TestClient(create_app(self.path)) as restarted:
            state=restarted.get('/studio/runs/'+rid).json()
            self.assertEqual(state['status'],'paused')
            events=restarted.get('/studio/runs/'+rid+'/events').json()
            self.assertEqual([e['sequence'] for e in events],list(range(1,len(events)+1)))
            self.assertEqual(events[-1]['type'],'run.interrupted')

    def test_single_step_runs_one_new_node_and_pauses(self):
        rid=self.create()
        state=self.command(rid,'step')
        self.assertEqual(state['status'],'paused')
        self.assertEqual(len([e for e in state['executions'] if e['status']=='succeeded']),1)
        self.assertEqual(self.mock.call_count,1)
        state=self.command(rid,'step')
        self.assertEqual(state['status'],'paused')
        self.assertEqual(self.mock.call_count,2)
        self.assertEqual(self.command(rid,'resume')['status'],'awaiting_confirmation')

    def test_mandatory_peer_review_references_real_other_role_proposals(self):
        rid=self.create();state=self.command(rid,'start')
        rounds=[call for call in self.mock.call_args_list if call.args[0]=='proposal']
        self.assertEqual([call.args[1]['discussion_round'] for call in rounds],[0,0,1,1])
        for call in rounds[2:]:
            self.assertTrue(call.args[1]['reply_targets'])
            self.assertTrue(all(proposal['role']['id']!=call.args[2]['id'] for proposal in call.args[1]['reply_targets']))
        self.assertEqual(state['status'],'awaiting_confirmation')

    def test_invented_reply_target_is_rejected(self):
        def invented(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='proposal' and context['discussion_round']:
                result['replies'][0]['proposal_id']='invented-proposal'
            return result
        self.mock.side_effect=invented
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'failed')
        self.assertIn('回应引用',state['error'])
        self.assertEqual(state['artifacts'],[])

    def test_human_edit_reuses_proposals_and_only_integrates_then_reviews(self):
        def editable(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis' and context.get('human_draft'):
                result['spec']=copy.deepcopy(context['human_draft'])
            return result
        self.mock.side_effect=editable
        rid=self.create();before=self.command(rid,'start')
        count=len(self.mock.call_args_list)
        edited=copy.deepcopy(before['stages']['requirements']['draft']['spec'])
        edited['requirements'][0]['acceptance']='发送成功后返回消息编号，并在历史中可查询'
        after=self.command(rid,'replan',target_stage='requirements',note='补充验收条件',spec=edited)
        self.assertEqual([call.args[0] for call in self.mock.call_args_list[count:]],['synthesis','review'])
        self.assertEqual(after['status'],'awaiting_confirmation')
        returned=next(f for f in after['feedback'] if f.get('trigger')=='replan')
        self.assertEqual((returned['source_node'],returned['target_node']),('confirm','generate'))
        self.assertEqual(returned['epoch'],after['stages']['requirements']['epoch'])
        self.assertTrue(returned['resolved'])
        self.assertFalse(after['stages']['requirements'].get('confirmed',False))
        self.assertEqual(after['stages']['requirements']['draft']['spec'],edited)
        self.assertGreater(len(after['artifacts']),len(before['artifacts']))

    def test_ai_options_and_free_answer_are_recorded_before_reintegration(self):
        def ask(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis' and not context['answers']:
                result['questions']=['是否复用现有登录？']
                result['decision_requests']=[dict(id='Q1',question='是否复用现有登录？',recommendation='建议复用',options=[dict(label='复用',description='减少重复开发')],impact='影响鉴权设计')]
            return result
        self.mock.side_effect=ask
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input')
        count=len(self.mock.call_args_list)
        answer=dict(question_id='Q1',selected='复用',free_text='只接学校统一认证')
        state=self.command(rid,'answer',note='复用现有登录，只接学校统一认证',answers=[answer])
        self.assertEqual(state['answers'][-1]['choices'],[answer])
        self.assertEqual([call.args[0] for call in self.mock.call_args_list[count:]],['synthesis','review'])
        self.assertEqual(state['status'],'awaiting_confirmation')

    def test_opinion_only_model_output_cannot_count_as_role_design(self):
        with patch('backend.studio.runtime.HttpProvider.from_env') as provider:
            provider.return_value.complete.return_value=json.dumps(dict(summary='只列了风险，没有方案',evidence=[],risks=[],questions=[],disagreements=[]))
            with self.assertRaisesRegex(Exception,'返回格式无效'):
                call_model('proposal',{},dict(id='business',name='业务分析',focus='需求'))

    def test_stage_budget_two_answers_then_provisional_and_explicit_confirmation(self):
        def keeps_asking(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':
                number=len(context['answers'])+1
                result.update(questions=[f'关键选择{number}'],decision_requests=[dict(id='Q1',question=f'关键选择{number}',topic_key=f'topic-{number}',category='scope',recommendation='先采用可调整的最小方案',options=[],impact='最终确认可修改')])
            return result
        self.mock.side_effect=keeps_asking
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_input')
        self.command(rid,'answer',note='第一轮回答')
        state=self.command(rid,'answer',note='第二轮回答')
        self.assertEqual(state['stage_budgets']['requirements'],dict(used=2,limit=2))
        self.assertEqual(state['status'],'awaiting_confirmation')
        self.assertEqual(state['stages']['requirements']['questions'],[])
        self.assertTrue(state['stages']['requirements']['provisional'])
        self.assertFalse(state['stages']['requirements']['review']['passed'])
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='confirm',expected_sequence=state['sequence']))
        self.assertEqual(response.status_code,409)
        state=self.command(rid,'confirm',acknowledge_provisional=True)
        self.assertEqual(state['stage'],'product')
        self.assertEqual(state['stage_budgets']['requirements']['used'],2)

    def test_manual_edit_does_not_reset_or_consume_stage_budget(self):
        rid=self.create();self.command(rid,'start')
        self.command(rid,'answer',note='主动补充要求')
        state=self.read(rid)
        self.assertEqual(state['stage_budgets']['requirements']['used'],1)
        edited=state['stages']['requirements']['draft']['spec']
        state=self.command(rid,'replan',note='直接编辑',spec=edited)
        self.assertEqual(state['stage_budgets']['requirements']['used'],1)

    def test_explicit_extra_round_extends_only_chosen_stage(self):
        rid=self.create();self.command(rid,'start')
        state=self.command(rid,'extend_clarification',note='我主动要求额外澄清')
        self.assertEqual(state['stage_budgets']['requirements'],dict(used=0,limit=3))
        self.assertNotIn('product',state['stage_budgets'])

    def test_already_answered_topic_cannot_reopen_automatic_question(self):
        def repeat(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result.update(questions=['相同问题'],decision_requests=[dict(id='Q1',question='相同问题',topic_key='same-topic',category='scope',recommendation='保守方案',options=[],impact='可调整')])
            return result
        self.mock.side_effect=repeat
        rid=self.create();self.command(rid,'start')
        state=self.command(rid,'answer',note='已经明确回答')
        self.assertEqual(state['status'],'awaiting_confirmation')
        self.assertEqual(state['stages']['requirements']['questions'],[])

    def test_bad_output_is_repaired_once_with_field_diagnostics(self):
        valid=dict(summary='通过',passed=True,issues=[])
        with patch('backend.studio.runtime.HttpProvider.from_env') as provider:
            provider.return_value.complete.side_effect=['{}',json.dumps(valid)]
            self.assertEqual(call_model('review',{}),valid)
            self.assertEqual(provider.return_value.complete.call_count,2)

    def test_requirements_route_team_details_without_hiding_real_constraints(self):
        from backend.studio.runtime import route_requirement_details
        source = "验收规范要求使用指定编号"
        context = dict(source=source)
        for kind, field in (("synthesis", "decision_requests"), ("review", "issues")):
            entries = [
                dict(question="交付哪个功能？", category="scope"),
                dict(question="准备几条测试数据？", category="acceptance", team_detail="test_setup"),
                dict(question="沿用草稿编号？", category="constraint", team_detail="document_maintenance",
                     constraint_quote="草稿要求编号"),
                dict(question="两项外部编号要求冲突，哪项优先？", category="constraint",
                     team_detail="document_maintenance", constraint_quote=source),
                dict(question="内部如何组织缓存？", category="constraint", team_detail="implementation_detail"),
            ]
            result = {field: entries, "questions": [entry["question"] for entry in entries]}
            route_requirement_details(result, kind, context)
            self.assertEqual([e["category"] for e in entries], ["scope", "ordinary", "ordinary", "constraint", "ordinary"])
            if kind == "synthesis":
                self.assertEqual(result["questions"], [entries[0]["question"], entries[3]["question"]])
            else:
                self.assertTrue(all(e["team_can_complete"] and not e["requires_user"] for e in entries[1:3]))

    def test_ordinary_details_do_not_open_human_answer_round(self):
        def ordinary(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis' and not context['convergence'].get('resolve_ordinary_only'):
                result.update(questions=['按钮间距'],decision_requests=[dict(id='Q1',question='按钮间距',category='ordinary',recommendation='采用常规间距',options=[],impact='可调整')])
            return result
        self.mock.side_effect=ordinary
        rid=self.create();state=self.command(rid,'start')
        self.assertEqual(state['status'],'awaiting_confirmation')
        self.assertEqual(state['stage_budgets']['requirements']['used'],0)
        self.assertEqual(state['stages']['requirements']['questions'],[])
        self.assertTrue(state['stages']['requirements']['ai_decisions'])

    def test_explicit_baseline_conflict_cannot_be_waived_by_exhausted_budget(self):
        def conflict(kind,context,role=None):
            result=model(kind,context,role)
            if kind=='synthesis':result['spec']['scope']['included'].append('未经用户要求的支付')
            return result
        self.mock.side_effect=conflict
        rid=self.create()
        storage.change(PlanStore(self.path),rid,'test.budget',mutate=lambda state:state.update(stage_budgets={'requirements':dict(used=2,limit=2)}))
        state=self.command(rid,'start')
        self.assertEqual(state['status'],'needs_resolution')
        self.assertFalse(state['stages']['requirements']['provisional'])
        response=self.client.post('/studio/runs/'+rid+'/commands',json=dict(action='confirm',expected_sequence=state['sequence'],acknowledge_provisional=True))
        self.assertEqual(response.status_code,409)

    def test_model_output_shape_is_checked(self):
        with patch('backend.studio.runtime.HttpProvider.from_env') as provider:
            provider.return_value.complete.return_value='{"passed":"yes"}'
            with self.assertRaisesRegex(Exception,'返回格式无效'):call_model('review',{})

    def test_detailed_design_template_schema_and_html(self):
        from backend.studio.models import DetailedDesign
        from backend.studio.stage_proposal import detailed_design_html
        sample = DetailedDesign.model_validate({
            "title": "订单模块 详细设计说明书",
            "summary": "明确订单创建与支付回调细节。",
            "introduction": {
                "purpose": "明确本模块的实现细节，指导开发与测试。",
                "terms": [{"term": "MVP", "definition": "最小可行产品"}],
            },
            "overview": {
                "scope": "负责订单生命周期管理。",
                "dependencies": ["调用方：前端网关", "下游：支付服务"],
            },
            "entities": [{
                "name": "3.1 核心实体 orders",
                "description": "订单主表",
                "fields": [
                    {"name": "id", "type": "BIGINT", "required": True, "description": "主键"},
                    {"name": "status", "type": "VARCHAR(32)", "required": True, "description": "状态枚举（INIT/SUCCESS/FAIL）"},
                ],
            }],
            "interfaces": [{
                "name": "创建订单",
                "path": "POST /api/v1/orders",
                "input_params": ["user_id BIGINT 必填"],
                "output_result": "200 OK 返回 order_id",
                "error_codes": ["409 DUPLICATE_ORDER 幂等冲突"],
            }],
            "flows": [{
                "name": "下单处理流程",
                "steps": ["参数校验与幂等检查", "持久化数据并触发下游事件"],
                "exception_branches": ["超时触发补偿重试"],
            }],
            "target_stack": {"backend": "fastapi", "database": "sqlite", "frontend": "vanilla-web"},
            "repo_layout": [{"path": "app/main.py", "role": "scaffold", "owner_module": "M0", "responsibility": "入口"}],
            "api_contracts": [{"name": "创建订单", "method": "POST", "path": "/api/v1/orders", "auth_required": True, "request_schema": {}, "response_schema": {}, "error_codes": []}],
            "db_ddl": [{"table": "orders", "sql": "CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY);", "indexes": []}],
            "smoke_scenarios": [
                {"name": "健康检查", "steps": [{"method": "GET", "path": "/health", "expect_status": 200}]},
                {"name": "未登录拦截", "steps": [{"method": "POST", "path": "/api/v1/orders", "expect_status": 401}]},
                {"name": "查询订单", "steps": [{"method": "GET", "path": "/api/v1/orders", "expect_status": 200}]},
            ],
        }).model_dump(by_alias=True)
        html = detailed_design_html({"spec": {"product": "订单系统"}, "detailed_design": sample})
        design = dict(sample, ui_acceptance=[{"title":"焦点顺序","content":"提交后返回订单列表 <test>"}])
        self.assertIn("提交后返回订单列表 &lt;test&gt;", detailed_design_html({"detailed_design":design}))
        # Exercise the HTTP payload as well as the output schema. Free text
        # from this provider can contain invalid quotes in long specifications.
        with patch.dict("os.environ", {"PM_BASE_URL":"https://api.xiaomimimo.com/v1", "LLM_PROVIDER":"http"}), \
                patch("urllib.request.urlopen") as request:
            reply = {"choices":[{"message":{"content":json.dumps(sample)}}]}
            request.return_value.__enter__.return_value.read.return_value = json.dumps(reply).encode()
            self.assertEqual(call_model("detailed_design", {}), sample)
            body = json.loads(request.call_args.args[0].data)
            self.assertEqual(body.get("response_format"), {"type":"json_object"})
        for expected in ("1. 引言", "2. 模块概述", "3. 数据结构设计", "4. 接口设计", "5. 处理流程与核心逻辑", "<th>字段名</th>", "<code>BIGINT</code>", "POST /api/v1/orders"):
            self.assertIn(expected, html)

    def test_requirements_stage_outputs_keywords_and_renders_html(self):
        from backend.studio.models import Synthesis
        from backend.studio.stage_proposal import proposal_html
        parsed = Synthesis.model_validate({
            "summary": "需求分析摘要",
            "spec": {"product": "小红书 MVP", "scope": {"goal": "种草社区"}},
            "requirement_keywords": ["双列瀑布流发现", "图文笔记发布", "内容安全审核"],
        })
        self.assertEqual(len(parsed.requirement_keywords), 3)
        html = proposal_html(
            {"id": "RUN-test", "executions": [], "review_history": []},
            {
                "stage_id": "requirements",
                "version": 1,
                "summary": parsed.summary,
                "spec": parsed.spec,
                "requirement_keywords": parsed.requirement_keywords,
            },
        )
        self.assertIn("需求分析关键词", html)
        self.assertIn("双列瀑布流发现", html)

    def test_product_stage_outputs_keywords_and_renders_html(self):
        from backend.studio.models import Synthesis
        from backend.studio.stage_proposal import proposal_html
        parsed = Synthesis.model_validate({
            "summary": "产品方案摘要",
            "spec": {"product": "小红书 MVP", "scope": {"goal": "种草社区"}},
            "product_keywords": ["图文种草社区 MVP", "双列瀑布流发现页", "发布审核状态机"],
        })
        self.assertEqual(len(parsed.product_keywords), 3)
        html = proposal_html(
            {"id": "RUN-test", "executions": [], "review_history": []},
            {
                "stage_id": "product",
                "version": 1,
                "summary": parsed.summary,
                "spec": parsed.spec,
                "product_keywords": parsed.product_keywords,
            },
        )
        self.assertIn("产品方案关键词", html)
        self.assertIn("双列瀑布流发现页", html)

    def test_load_xiaohongshu_sample_restores_all_stages(self):
        loaded = self.client.post('/studio/samples/xiaohongshu/load')
        self.assertEqual(loaded.status_code, 201)
        rid = loaded.json()['id']
        run = self.client.get(f'/studio/runs/{rid}')
        self.assertEqual(run.status_code, 200)
        body = run.json()
        self.assertEqual(body['status'], 'complete')
        self.assertTrue(body['detailed_design']['introduction'])
        req_art = next(a for a in body['artifacts'] if a['stage_id'] == 'requirements')
        self.assertTrue(req_art.get('requirement_keywords'))
        prod_art = next(a for a in body['artifacts'] if a['stage_id'] == 'product')
        self.assertTrue(prod_art.get('product_keywords'))
        pid = body['plan_ref']['plan_id']
        rev = body['plan_ref']['revision']
        self.assertEqual(self.client.get(f'/plans/{pid}?revision={rev}').status_code, 200)
        review = self.client.get(f'/plans/{pid}/review?revision={rev}')
        self.assertEqual(review.status_code, 200)
        self.assertTrue(review.json()['downstream_ready'])

        docs_res = self.client.get(f'/studio/runs/{rid}/documents')
        self.assertEqual(docs_res.status_code, 200)
        docs = {d['id']: d for d in docs_res.json()['documents']}
        self.assertEqual(
            set(docs.keys()),
            {'requirements_spec', 'overview_design', 'detailed_design', 'completion_report', 'requirements_review', 'experiment_review'},
        )
        for doc in docs.values():
            self.assertTrue(doc['ready'], f"{doc['id']} should be ready")
        self.assertIn('需求规格说明书', docs['requirements_spec']['markdown'])
        self.assertIn('双列瀑布流发现', docs['requirements_spec']['markdown'])
        self.assertIn('概要设计说明书', docs['overview_design']['markdown'])
        self.assertIn('项目完成情况说明书', docs['completion_report']['markdown'])
        self.assertIn('需求评审文档', docs['requirements_review']['markdown'])
        self.assertIn('基础实验评审表', docs['experiment_review']['markdown'])

        dl_res = self.client.get(f'/studio/runs/{rid}/documents/experiment_review?download=true')
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn('text/markdown', dl_res.headers['content-type'])
        self.assertIn('基础实验评审表', dl_res.text)

        dsl_res = self.client.get(f'/studio/runs/{rid}/orchestration-dsl')
        self.assertEqual(dsl_res.status_code, 200)
        dsl = dsl_res.json()
        self.assertEqual(dsl['engine'], 'langgraph')
        self.assertFalse(dsl['fanout_state']['completed'])
        self.assertEqual(len(dsl['primitives']), 5)
        self.assertEqual(len(dsl['blueprint']['nodes']), 5)
        self.assertGreaterEqual(len(dsl['swimlanes']), 2)
        self.assertIn('active_constraints', dsl['blackboard'])

        fanout_res = self.client.post(f'/studio/runs/{rid}/orchestration-preview', json={'force': True})
        self.assertEqual(fanout_res.status_code, 200)
        fanout_dsl = fanout_res.json()
        self.assertTrue(fanout_dsl['fanout_state']['completed'])
        self.assertGreaterEqual(fanout_dsl['fanout_state']['fanout_count'], 4)
        self.assertTrue(fanout_dsl['fanout_state']['checkpoint_id'])
        bp_fanout = next(n for n in fanout_dsl['blueprint']['nodes'] if n['id'] == 'BP-FANOUT')
        self.assertEqual(bp_fanout['status'], 'done')

        upd = self.client.put(
            f'/studio/runs/{rid}/orchestration-dsl',
            json={
                'node_id': 'BP-FANOUT',
                'config': {'max_retries': 5, 'coverage_threshold': 85},
                'positions': {'blueprint': {'BP-FANOUT': {'x': 420, 'y': 140}}},
                'collapsed_nodes': {'BP-FANOUT': False},
                'custom_nodes': [{'id': 'CUSTOM-SEC', 'primitive': 'verifier', 'title': '安全扫描门禁', 'description': '检查密钥与依赖漏洞'}],
                'custom_edges': [{'id': 'CE-1', 'from': 'BP-FANOUT', 'to': 'CUSTOM-SEC', 'label': '安全检查', 'custom': True}],
            },
        )
        self.assertEqual(upd.status_code, 200)
        upd_dsl = upd.json()
        fan_node = next(n for n in upd_dsl['blueprint']['nodes'] if n['id'] == 'BP-FANOUT')
        self.assertEqual(fan_node['config']['max_retries'], 5)
        self.assertEqual(fan_node['loop_badge'], '↻ Max 5')
        self.assertEqual(len(fan_node['subgraph_nodes']), 4)
        self.assertEqual(upd_dsl['positions']['blueprint']['BP-FANOUT'], {'x': 420.0, 'y': 140.0})
        self.assertFalse(upd_dsl['collapsed_nodes']['BP-FANOUT'])
        self.assertTrue(any(n['id'] == 'CUSTOM-SEC' and n.get('custom') for n in upd_dsl['blueprint']['nodes']))
        self.assertTrue(any(e['from'] == 'BP-FANOUT' and e['to'] == 'CUSTOM-SEC' for e in upd_dsl['blueprint']['edges']))

        first_task_id = dsl['swimlanes'][0]['tasks'][0]['id']
        hitl = self.client.post(
            f'/studio/runs/{rid}/orchestration-preview-hitl',
            json={
                'task_id': first_task_id,
                'file_path': dsl['swimlanes'][0]['tasks'][0]['diff']['file_path'],
                'line_number': 4,
                'comment': '必须补充幂等键与 409 错误码检查',
                'action': 'request_changes',
            },
        )
        self.assertEqual(hitl.status_code, 200)
        hitl_dsl = hitl.json()
        self.assertEqual(hitl_dsl['blackboard']['hitl_constraint_count'], 1)
        self.assertTrue(any('必须补充幂等键与 409 错误码检查' in c for c in hitl_dsl['blackboard']['active_constraints']))
        self.assertTrue(hitl_dsl['fanout_state']['trace'])
        self.assertNotEqual(hitl_dsl['fanout_state']['checkpoint_id'], fanout_dsl['fanout_state']['checkpoint_id'])
        updated_task = hitl_dsl['swimlanes'][0]['tasks'][0]
        self.assertEqual(updated_task['retry']['count'], 1)
        self.assertEqual(updated_task['hitl_status'], 'changes_requested')

if __name__=='__main__':unittest.main()
