import unittest

from backend.app.planner.workstreams import validate_workstreams


class WorkstreamsTest(unittest.TestCase):
    def test_model_groups_must_partition_real_tasks(self):
        tasks = [{"id": "T1"}, {"id": "T2"}, {"id": "T3"}]
        raw = [{"id": "WP1", "title": "预约链路", "summary": "查询与提交", "task_ids": ["T1","T2"]},
               {"id": "WP2", "title": "回归验收", "summary": "覆盖预约冲突", "task_ids": ["T3"]}]
        self.assertEqual(validate_workstreams(raw, tasks), raw)
        raw[1]["task_ids"] = ["T2", "T4"]
        with self.assertRaises(ValueError):
            validate_workstreams(raw, tasks)
        with self.assertRaises(ValueError):
            validate_workstreams(raw[:1], tasks)
        with self.assertRaises(ValueError):
            validate_workstreams(None, tasks)

    def test_smart_decompose_generates_fine_grained_workstreams(self):
        from backend.app.planner.smart_rules import plan_with_provider
        spec = {
            "spec_id": "SPEC-WS-1",
            "product": "社交种草平台",
            "requirements": [
                {"id": "R1", "goal": "手机号验证码登录与鉴权", "acceptance": ["未登录返回401"]},
                {"id": "R2", "goal": "图文笔记发布与媒体直传", "acceptance": ["媒体未就绪返回409"]},
                {"id": "R3", "goal": "敏感词审核与状态隔离", "acceptance": ["非作者访问返回404"]},
                {"id": "R4", "goal": "点赞收藏与评论互动", "acceptance": ["重复点赞幂等"]},
            ],
            "modules": [
                {"id": "M1", "requirement_ids": ["R1"], "responsibility": "登录鉴权"},
                {"id": "M2", "requirement_ids": ["R2"], "responsibility": "笔记发布"},
                {"id": "M3", "requirement_ids": ["R3"], "responsibility": "内容审核"},
                {"id": "M4", "requirement_ids": ["R4"], "responsibility": "互动计数"},
            ],
            "design_items": [
                {"id": "D1", "kind": "interface", "requirement_ids": ["R1"], "description": "POST /login"},
                {"id": "D2", "kind": "page", "requirement_ids": ["R2"], "description": "发布页"},
            ],
        }
        res = plan_with_provider(
            spec,
            {"template_id": "default", "version": 1, "stages": ["design", "implement", "verify", "integrate"], "allowed_roles": ["backend", "frontend", "qa"]},
            {"max_concurrency": 2},
            mode="offline_rule",
        )
        self.assertEqual(res["status"], "succeeded")
        workstreams = res["plan"]["workstreams"]
        self.assertGreaterEqual(len(workstreams), 4)
        self.assertLessEqual(len(workstreams), 8)
        self.assertEqual(validate_workstreams(workstreams, res["plan"]["tasks"]), workstreams)


def test_shared_optimization_is_delegated_only_with_direct_dependency():
    from backend.app.planner.workstreams import assign_crosscutting_writes

    tasks = [
        dict(id='A', target_files=['store.cs'], description='load', depends_on=[]),
        dict(id='B', target_files=['store.cs','ui.cs'], description='speed', depends_on=[]),
    ]
    groups = [dict(id='x',task_ids=['A']),dict(id='y',task_ids=['B'])]
    assert not assign_crosscutting_writes(tasks,groups)
    tasks[1]['depends_on']=[dict(task_id='A')]
    assert assign_crosscutting_writes(tasks,groups)
    assert tasks[1]['target_files']==['ui.cs']
    assert 'speed' in tasks[0]['description']
    assert not assign_crosscutting_writes(tasks,groups)
