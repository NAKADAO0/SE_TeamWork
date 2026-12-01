"""编排器测试（成员 4）：拓扑分层、资源约束批次、槽位绑定、等待原因与契约对齐。"""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from backend.app.orchestration import compile_plan
from backend.app.validation import validate_execution_plan

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(rel: str) -> dict:
    return json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))


class OrchestrationTest(unittest.TestCase):
    def test_chat_contract_plan_compiles_and_passes_execution_validation(self) -> None:
        spec = _load("examples/contracts/chat/design-spec.json")
        plan = _load("examples/contracts/chat/task-plan.json")
        template = _load("templates/default-workflow.json")
        report = _load("examples/contracts/chat/validation-report.json")

        compiled = compile_plan(
            plan,
            spec=spec,
            template=template,
            validation_report=report,
            execution_plan_id="EXE-CHAT-TEST",
        )
        self.assertTrue(compiled["compiled"])
        self.assertEqual(
            compiled["batches"],
            [["C1"], ["C2", "C3"], ["C4", "C6"], ["C5"], ["C7"], ["C8"]],
        )
        self.assertEqual(len(compiled["nodes"]), 8)
        self.assertEqual(len(compiled["edges"]), 11)

        # 验证生成的 ExecutionPlan 严格符合成员 3 的 Schema 与校验器
        exec_report = validate_execution_plan(
            compiled["schema_execution_plan"],
            task_plan=plan,
            spec=spec,
            template=template,
            validation_report=report,
        )
        self.assertFalse(exec_report.blocked, [i.message for i in exec_report.issues])
        self.assertEqual(exec_report.issues, [])

    def test_determinism_and_role_capacity_change(self) -> None:
        tasks = [
            {"id": "A", "title": "后端A", "role": "backend", "priority": 1, "depends_on": []},
            {"id": "B", "title": "前端B", "role": "frontend", "priority": 1, "depends_on": []},
            {"id": "C", "title": "测试A", "role": "qa", "priority": 1, "depends_on": [{"task_id": "A", "reason": "测A"}]},
            {"id": "D", "title": "测试B", "role": "qa", "priority": 1, "depends_on": [{"task_id": "B", "reason": "测B"}]},
            {"id": "E", "title": "联调", "role": "qa", "priority": 2, "depends_on": [{"task_id": "C", "reason": "等C"}, {"task_id": "D", "reason": "等D"}]},
        ]
        plan = {"plan_id": "PLAN-CAP", "revision": 1, "tasks": tasks}

        narrow1 = compile_plan(copy.deepcopy(plan), config_override={"max_concurrency": 3, "role_capacity": {"backend": 1, "frontend": 1, "qa": 1}})
        narrow2 = compile_plan(copy.deepcopy(plan), config_override={"max_concurrency": 3, "role_capacity": {"backend": 1, "frontend": 1, "qa": 1}})
        wide = compile_plan(copy.deepcopy(plan), config_override={"max_concurrency": 3, "role_capacity": {"backend": 1, "frontend": 1, "qa": 2}})

        # 同输入完全一致（去除随机 execution_plan_id）
        self.assertEqual(narrow1["batches"], narrow2["batches"])
        self.assertEqual(narrow1["bindings"], narrow2["bindings"])
        self.assertEqual(narrow1["batch_details"], narrow2["batch_details"])

        # 提高 qa 容量后批次缩短为 3 批，拓扑层和依赖边不变
        self.assertEqual(narrow1["batches"], [["A", "B"], ["C", "D" if False else "C"][:1], ["D"], ["E"]])
        self.assertEqual(wide["batches"], [["A", "B"], ["C", "D"], ["E"]])
        self.assertEqual(narrow1["edges"], wide["edges"])
        self.assertEqual(narrow1["topological_levels"], wide["topological_levels"])

        # 区分资源等待与依赖等待
        batch2_waiting = {w["task_id"]: w["reason"] for w in narrow1["batch_details"][1]["waiting"]}
        self.assertIn("qa 容量已满", batch2_waiting["D"])
        self.assertIn("等待前置", batch2_waiting["E"])

    def test_execution_plan_id_is_reproducible_and_tracks_config(self) -> None:
        """V07：同修订同配置必须得到同一执行计划编号，配置变化才换编号。"""
        spec = _load("examples/contracts/chat/design-spec.json")
        plan = _load("examples/contracts/chat/task-plan.json")
        template = _load("templates/default-workflow.json")
        report = _load("examples/contracts/chat/validation-report.json")

        first = compile_plan(plan, spec=spec, template=template, validation_report=report)
        second = compile_plan(copy.deepcopy(plan), spec=spec, template=template, validation_report=report)
        self.assertEqual(first["execution_plan_id"], second["execution_plan_id"])
        self.assertTrue(first["execution_plan_id"].startswith("EXE-"))

        changed = compile_plan(
            copy.deepcopy(plan),
            spec=spec,
            template=template,
            validation_report=report,
            config_override={"max_concurrency": 3, "role_capacity": {"backend": 1, "frontend": 1, "qa": 2}},
        )
        self.assertNotEqual(first["execution_plan_id"], changed["execution_plan_id"])

    def test_config_digest_follows_plan_config_when_fields_are_omitted(self) -> None:
        """计划 config 省略 ordering 时，摘要仍须与计划原文一致，否则校验器判为过期。"""
        spec = _load("examples/contracts/chat/design-spec.json")
        plan = _load("examples/contracts/chat/task-plan.json")
        template = _load("templates/default-workflow.json")
        report = _load("examples/contracts/chat/validation-report.json")

        thin = copy.deepcopy(plan)
        thin["config"].pop("ordering")

        compiled = compile_plan(thin, spec=spec, template=template, validation_report=report)
        self.assertTrue(compiled["compiled"], compiled.get("blocked"))
        exec_report = validate_execution_plan(
            compiled["schema_execution_plan"],
            task_plan=thin,
            spec=spec,
            template=template,
            validation_report=report,
        )
        self.assertEqual(
            [issue.code for issue in exec_report.issues],
            [],
            [issue.message for issue in exec_report.issues],
        )

    def test_blocked_validation_report_prevents_compilation(self) -> None:
        """编排准入：报告 blocked=true 时领域函数本身也要拒绝（设计文档 §5.1）。"""
        spec = _load("examples/contracts/chat/design-spec.json")
        plan = _load("examples/contracts/chat/task-plan.json")
        template = _load("templates/default-workflow.json")
        report = _load("examples/contracts/chat/validation-report.json")
        blocked = copy.deepcopy(report)
        blocked["blocked"] = True

        with self.assertRaises(ValueError):
            compile_plan(plan, spec=spec, template=template, validation_report=blocked)

    def test_blocked_when_role_capacity_zero_or_cycle(self) -> None:
        cycle_plan = {
            "plan_id": "PLAN-CYC",
            "revision": 1,
            "tasks": [
                {"id": "T1", "role": "backend", "depends_on": [{"task_id": "T2", "reason": "loop"}]},
                {"id": "T2", "role": "backend", "depends_on": [{"task_id": "T1", "reason": "loop"}]},
            ],
        }
        res = compile_plan(cycle_plan)
        self.assertFalse(res["compiled"])
        self.assertEqual(len(res["blocked"]), 2)

        zero_cap = {
            "plan_id": "PLAN-ZERO",
            "revision": 1,
            "tasks": [{"id": "T1", "role": "qa", "depends_on": []}],
        }
        res_zero = compile_plan(zero_cap, config_override={"max_concurrency": 1, "role_capacity": {"qa": 0}})
        self.assertFalse(res_zero["compiled"])
        self.assertIn("容量", res_zero["blocked"][0]["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
