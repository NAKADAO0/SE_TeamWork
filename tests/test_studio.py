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
        self.assertEqual(self.mock.call_count,30) # 3 x (role selection + 3 proposals + synthesis + review)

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
                return dict(summary="确定会议室预约输入", confirmed_facts=["仅本校学生"], assumptions=[],
                            open_questions=[], decisions=[dict(proposal_id=p["id"], disposition="accepted",
                            reason="明确输入范围") for p in context["proposals"]])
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
        from threading import Barrier
        together = Barrier(2)
        peers = Barrier(3)
        def meeting(kind, context, role=None):
            if kind == "agenda":
                return dict(summary="排查并发预约冲突", batches=[
                    [dict(role="product", task="梳理冲突反馈"), dict(role="requirements", task="明确占用条件")],
                    [dict(role="tester", task="验证预约冲突")]])
            if kind == "ballot":
                return dict(summary="比较备选", votes=[dict(motion=m["id"],choice=0 if not context.get("vote_results") else 2,
                            reason="检查并发预约与占用时刻") for m in context["motions"]])
            if kind == "input_brief":
                return dict(summary="预约冲突规则", confirmed_facts=[], assumptions=[], open_questions=[],
                            decisions=[dict(proposal_id=p["id"], disposition="accepted", reason="纳入")
                                       for p in context["proposals"]])
            if kind == "proposal" and context["stage"] == "input" and not context["discussion_round"]:
                together.wait(timeout=5)
            if kind == "proposal" and context["stage"] == "input" and len(context["previous_discussion"]) == 3:
                peers.wait(timeout=5)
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
        self.assertEqual(len(state["stages"]["input"]["roles"]), 3)
        turns = [c.args[1] for c in self.mock.call_args_list if c.args[0]=="proposal" and c.args[1]["stage"]=="input"]
        self.assertEqual([len(c["reply_targets"]) for c in turns[:3]], [0, 0, 2])
        published = [e["role"]["id"] for e in state["executions"] if e["key"].startswith("input:1:v0:d1:") and "sections" in e["output"] and e["key"].count(":")==4]
        self.assertEqual(published, ["product","requirements","tester"])
        self.assertEqual(state["input_brief"]["vote_results"][0]["winner"],2)
        self.assertEqual(state["input_brief"]["vote_results"][0]["counts"],[0,0,3])
        self.assertTrue(any(e["output"].get("results", [{}])[0].get("outcome") == "全部否决" for e in state["executions"]))
        self.assertTrue(any(":d2:" in p["id"] for p in turns[-1]["reply_targets"]))
        self.assertTrue(turns[-1]["direct_question"])
        state = self.command(rid, "confirm")
        self.assertEqual((state["stage"],state["status"]), ("product","awaiting_confirmation"),state.get("error"))
        self.assertEqual(self.client.get("/studio/runs/"+rid+"/proposals/product").status_code,200)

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
        self.assertEqual(len(review_call.args[1]['proposals']),6)
        self.assertTrue(all(p['summary'] for p in review_call.args[1]['proposals']))

    def test_initial_proposals_are_independent(self):
        rid=self.create();self.command(rid,'start')
        calls=[c for c in self.mock.call_args_list if c.args[0]=='proposal' and c.args[1]['discussion_round']==0]
        self.assertEqual(len(calls),3)
        self.assertTrue(all(c.args[1]['previous_discussion']==[] for c in calls))
        self.assertEqual(len({c.args[2]['id'] for c in calls}),3)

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
        self.assertEqual(state['status'],'needs_input',state.get('error'))
        self.assertEqual(len(state['artifacts']),3)
        self.assertEqual(sum(f.get('trigger')=='automatic_revision' for f in state['feedback']),2)
        self.assertEqual(state['feedback'][0]['source_node'],'generate')
        self.assertEqual(state['feedback'][0]['target_node'],'collaborate')
        self.assertTrue(all(f['resolved'] for f in state['feedback']))
        self.assertEqual(sum(c.args[0]=='review' for c in self.mock.call_args_list),3)
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),6)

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
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),9)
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
        self.assertEqual(sum(c.args[0]=='proposal' for c in self.mock.call_args_list),6)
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
        self.assertEqual([call.args[1]['discussion_round'] for call in rounds],[0,0,0,1,1,1])
        for call in rounds[3:]:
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
        }).model_dump()
        html = detailed_design_html({"spec": {"product": "订单系统"}, "detailed_design": sample})
        for expected in ("1. 引言", "2. 模块概述", "3. 数据结构设计", "4. 接口设计", "5. 处理流程与核心逻辑", "<th>字段名</th>", "<code>BIGINT</code>", "POST /api/v1/orders"):
            self.assertIn(expected, html)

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
        prod_art = next(a for a in body['artifacts'] if a['stage_id'] == 'product')
        self.assertTrue(prod_art.get('product_keywords'))
        pid = body['plan_ref']['plan_id']
        rev = body['plan_ref']['revision']
        self.assertEqual(self.client.get(f'/plans/{pid}?revision={rev}').status_code, 200)
        review = self.client.get(f'/plans/{pid}/review?revision={rev}')
        self.assertEqual(review.status_code, 200)
        self.assertTrue(review.json()['downstream_ready'])

if __name__=='__main__':unittest.main()
