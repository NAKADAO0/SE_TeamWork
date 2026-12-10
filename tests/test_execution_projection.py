# -*- coding: utf-8 -*-
"""Unit tests for the execution→DSL projection (no real sandbox required)."""
import unittest

from backend.studio.execution_api import real_projection


class FakeCore:
    def __init__(self, state):
        self.state = state

    def read(self, rid):
        return self.state


class FakeStore:
    def __init__(self, state):
        self._execution_core = FakeCore(state)


class ExecutionProjectionTests(unittest.TestCase):
    def test_execution_metadata_does_not_replace_fanout_lanes(self):
        store = FakeStore({
            "status": "running",
            "checkpoint_id": "ckpt-1",
            "report": {"passed": False},
            "blackboard": {"active_constraints": ["must use sqlite"]},
            "lanes": {
                "WP1": {
                    "id": "WP1",
                    "status": "running",
                    "sandbox": {"worktree": "wt/wp1", "branch": "feat/wp1"},
                    "tasks": [
                        {
                            "id": "T1",
                            "status": "done",
                            "files_diff": [{"file_path": "app/main.py", "status": "added"}],
                            "token_usage": 123,
                        }
                    ],
                }
            },
        })
        dsl = {
            "swimlanes": [
                {"id": "WP1", "title": "API", "tasks": [{"id": "T1", "title": "build", "status": "waiting"}]},
                {"id": "WP2", "title": "UI", "tasks": [{"id": "T2", "title": "screen", "status": "waiting"}]},
            ],
            "blackboard": {},
            "blueprint": {"nodes": [{"id": "BP-FANOUT", "status": "done"}, {"id": "BP-INTEGRATE", "status": "waiting"}]},
            "fanout_state": {"completed": True, "fanout_count": 2},
        }

        projected = real_projection(store, "RUN-1", dsl)

        self.assertEqual(len(projected["swimlanes"]), 2)
        self.assertEqual(projected["fanout_state"]["completed"], True)
        self.assertEqual(projected["fanout_state"]["fanout_count"], 2)
        self.assertEqual(projected["fanout_state"]["execution_status"], "running")
        self.assertEqual(projected["execution_state"]["status"], "running")
        self.assertEqual(projected["blackboard"]["active_constraints"], ["must use sqlite"])
        lane = next(lane for lane in projected["swimlanes"] if lane["id"] == "WP1")
        self.assertEqual(lane["execution_status"], "running")
        self.assertEqual(lane["sandbox"]["branch"], "feat/wp1")
        self.assertEqual(lane["tasks"][0]["status"], "done")
        self.assertEqual(lane["tasks"][0]["token_usage"], 123)
        nodes = {node["id"]: node for node in projected["blueprint"]["nodes"]}
        self.assertEqual(nodes["BP-FANOUT"]["status"], "done")
        self.assertEqual(nodes["BP-INTEGRATE"]["status"], "running")

    def test_merged_execution_workstream_replaces_planned_task_layout(self):
        workstreams = [{"id": "WP1", "title": "Build", "layer": 1, "task_ids": ["T1", "T2"]}]
        store = FakeStore({
            "status": "complete",
            "plan": {"workstreams": workstreams},
            "lanes": {"WP1": {"id": "WP1", "status": "merged", "tasks": [
                {"id": "T1", "status": "done"}, {"id": "T2", "status": "done"},
            ]}},
        })
        dsl = {
            "swimlanes": [
                {"id": "WP1", "tasks": [{"id": "T1", "title": "API"}]},
                {"id": "WP2", "tasks": [{"id": "T2", "title": "UI"}]},
            ],
            "blackboard": {},
            "fanout_state": {"completed": False},
        }
        projected = real_projection(store, "RUN-3", dsl)
        self.assertEqual(projected["execution_state"]["workstreams"], workstreams)
        self.assertEqual(projected["fanout_state"]["execution_lane_count"], 1)
        self.assertFalse(projected["fanout_state"]["completed"])
        self.assertEqual(projected["swimlanes"][0]["tasks"], [
            {"id": "T1", "title": "API", "status": "done"},
            {"id": "T2", "title": "UI", "status": "done"},
        ])
        self.assertEqual(len(projected["swimlanes"]), 1)

    def test_falls_back_to_execution_lanes_without_fanout(self):
        store = FakeStore({
            "status": "complete",
            "report": {"passed": True},
            "lanes": {"WP1": {"id": "WP1", "status": "merged", "tasks": []}},
        })
        projected = real_projection(store, "RUN-2", {
            "swimlanes": [],
            "blackboard": {},
            "blueprint": {"nodes": [{"id": "BP-INTEGRATE", "status": "waiting"}]},
            "fanout_state": {},
        })
        self.assertEqual([lane["id"] for lane in projected["swimlanes"]], ["WP1"])
        self.assertEqual(projected["blueprint"]["nodes"][0]["status"], "done")
        self.assertNotIn("completed", projected["fanout_state"])


if __name__ == "__main__":
    unittest.main()
