# -*- coding: utf-8 -*-
"""All three delivery documents must expose the real execution metrics."""
import unittest

from backend.studio.documents import _experiment_review_md, _requirements_review_md


STATE = {
    "id": "RUN-TEST",
    "spec": {
        "spec_id": "SPEC-TEST",
        "product": "Demo",
        "scope": {"included": ["a"], "excluded": []},
        "requirements": [
            {"id": "R1", "goal": "do it", "acceptance": "works", "module_ids": []}
        ],
        "modules": [],
    },
    "plan_ref": {"plan_id": "PLAN-1", "revision": 1},
    "stages": {"requirements": {"confirmed": True}},
    "report": {
        "files": [{"file_path": "app/main.py"}, {"file_path": "tests/test_main.py"}],
        "commit_sha": "a1b2c3d4e5f6",
        "test_summary": {"passed": 9, "failed": 1, "coverage": 88.5},
        "retry_count": 2,
    },
    "hitl_comments": [{"text": "检查边界"}],
    "hitl_edits": {"app/main.py": "code"},
}
BUNDLE = {"plan": {"tasks": []}}


class DocumentMetricsTests(unittest.TestCase):
    def test_requirements_review_contains_real_metrics(self):
        markdown, ready, _ = _requirements_review_md(STATE, BUNDLE)
        self.assertTrue(ready)
        self.assertIn("真实执行指标", markdown)
        self.assertIn("90.0%", markdown)
        self.assertIn("a1b2c3d4e5f6", markdown)
        self.assertIn("2", markdown)

    def test_experiment_review_contains_real_metrics(self):
        markdown, _, _ = _experiment_review_md(STATE, BUNDLE)
        self.assertIn("真实执行指标", markdown)
        self.assertIn("90.0%", markdown)
        self.assertIn("88.5%", markdown)

    def test_no_execution_data_degrades_honestly(self):
        state = dict(STATE, report={}, hitl_comments=[], hitl_edits={})
        for builder in (_requirements_review_md, _experiment_review_md):
            markdown, _, _ = builder(state, BUNDLE)
            self.assertIn("真实执行指标", markdown)
            self.assertIn("尚未产生真实执行记录", markdown)
            self.assertNotIn("90.0%", markdown)


if __name__ == "__main__":
    unittest.main()
