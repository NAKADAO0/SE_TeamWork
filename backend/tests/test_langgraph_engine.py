import unittest
from unittest.mock import patch

from backend.app.planner.models import ProviderError
from backend.studio.langgraph_engine import LANGGRAPH_ENGINE, LangGraphOrchestrator


class _DummyStore:
    def read(self, plan_id: str, revision: int | None = None):
        return {
            "plan_id": plan_id,
            "revision": revision or 1,
            "plan": {
                "plan_id": plan_id,
                "revision": 1,
                "tasks": [
                    {"id": "T-CTX", "title": "梳理用户模型契约", "kind": "support", "stage": "design", "role": "backend", "module_ids": ["M1"], "requirement_ids": ["R1"]},
                    {"id": "T-AUTH", "title": "实现登录接口", "kind": "code", "stage": "implement", "role": "backend", "module_ids": ["M1"], "requirement_ids": ["R1"]},
                    {"id": "T-FEED", "title": "实现首页瀑布流", "kind": "code", "stage": "implement", "role": "frontend", "module_ids": ["M2"], "requirement_ids": ["R2"]},
                    {"id": "T-QA", "title": "端到端联调回归", "kind": "verification", "stage": "verify", "role": "qa", "module_ids": ["M3"], "requirement_ids": ["R3"]},
                ],
                "workstreams": [
                    {"id": "WP1", "title": "模型契约基座", "summary": "基座", "task_ids": ["T-CTX"]},
                    {"id": "WP2", "title": "登录鉴权模块", "summary": "认证", "task_ids": ["T-AUTH"]},
                    {"id": "WP3", "title": "发现瀑布流模块", "summary": "瀑布流", "task_ids": ["T-FEED"]},
                    {"id": "WP4", "title": "集成回归验证", "summary": "测试", "task_ids": ["T-QA"]},
                ],
            },
            "review_gates": {"downstream_ready": True},
        }


def _sample_state():
    return {
        "id": "RUN-lg-test-01",
        "source": "社交发现平台 MVP",
        "plan_ref": {"plan_id": "PLAN-1", "revision": 1},
        "spec": {
            "product": "社交发现平台",
            "scope": {"goal": "图文发现与登录"},
            "constraints": [{"detail": "统一 JWT 鉴权"}],
            "modules": [
                {"id": "M1", "name": "登录鉴权"},
                {"id": "M2", "name": "发现瀑布流"},
                {"id": "M3", "name": "集成验证"},
            ],
        },
        "detailed_design": {
            "summary": "详细设计涵盖 User、Note 与 Feed 接口。",
            "entities": [{"name": "User"}, {"name": "Note"}],
            "interfaces": [{"name": "登录", "path": "POST /api/login"}, {"name": "发现流", "path": "GET /api/feed"}],
        },
        "orchestration_config": {"BP-FANOUT": {"max_retries": 4, "coverage_threshold": 85}},
        "hitl_comments": [],
        "hitl_edits": {},
    }


class LangGraphEngineTest(unittest.TestCase):
    def test_run_fanout_executes_stategraph_and_send_workers(self):
        engine = LangGraphOrchestrator()
        store = _DummyStore()
        state = _sample_state()

        res = engine.run_fanout(state, store)
        self.assertEqual(res["engine"], "langgraph")
        self.assertTrue(res["completed"])
        self.assertTrue(res["checkpoint_id"])
        self.assertEqual(res["fanout_count"], 4)
        self.assertEqual(
            res["nodes_executed"],
            ["parse_design_doc", "generate_contracts", "module_sandbox_worker", "integrate_gate", "hitl_review_gate"],
        )
        self.assertGreaterEqual(len(res["blackboard_contracts"]), 4)
        self.assertEqual(set(res["lane_snapshots"].keys()), {"WP1", "WP2", "WP3", "WP4"})
        self.assertTrue(res["integration_report"]["passed"])

    def test_run_hitl_regenerate_updates_checkpoint_and_lane_logs(self):
        engine = LangGraphOrchestrator()
        store = _DummyStore()
        state = _sample_state()
        fanout = engine.run_fanout(state, store)
        state["langgraph_fanout"] = fanout

        entry = {
            "id": "HITL-001",
            "task_id": "T-AUTH",
            "file_path": "src/m1/t-auth.py",
            "line_number": 5,
            "comment": "补充登录限流与 429 错误码",
            "action": "request_changes",
        }
        state["hitl_comments"].append(entry)
        regen = engine.run_hitl_regenerate(state, store, entry)

        self.assertTrue(regen["completed"])
        self.assertNotEqual(regen["checkpoint_id"], fanout["checkpoint_id"])
        auth_lane = regen["lane_snapshots"]["WP2"]
        auth_task = next(t for t in auth_lane["tasks"] if t["id"] == "T-AUTH")
        self.assertEqual(auth_task["retry"]["count"], 1)
        self.assertEqual(auth_task["hitl_status"], "changes_requested")
        self.assertTrue(any("LangGraph Reflection" in log["text"] for log in auth_task["logs"]))

    def test_execute_batch_fanout_collects_outputs_and_propagates_errors(self):
        def fake_runner(mode, tid, node, human_notes):
            return {"summary": f"done {tid}", "files": []}, [f"content {tid}"]

        res = LANGGRAPH_ENGINE.execute_batch(
            "run1234",
            0,
            ["T1", "T2", "T3"],
            {"T1": {"agent": "backend"}, "T2": {"agent": "frontend"}, "T3": {"agent": "qa"}},
            "demo",
            ["note-1"],
            fake_runner,
        )
        self.assertEqual([tid for tid, _ in res["outputs"]], ["T1", "T2", "T3"])
        self.assertTrue(res["checkpoint_id"])

        def failing_runner(mode, tid, node, human_notes):
            raise ProviderError("upstream failure")

        with self.assertRaises(ProviderError):
            LANGGRAPH_ENGINE.execute_batch(
                "run5678",
                0,
                ["T1"],
                {"T1": {}},
                "live",
                [],
                failing_runner,
            )


if __name__ == "__main__":
    unittest.main()
