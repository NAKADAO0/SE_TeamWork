import json
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.api import create_app
from backend.store import PlanStore


class AgentBridgeTest(TestCase):
    def test_uses_confirmed_snapshot_and_rejects_a_foreign_run(self):
        with TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "test.sqlite3"
            with TestClient(create_app(db_file)) as client:
                path = "/plans/chat-demo/agent-run"
                self.assertEqual(client.post(path, json={"revision": 1, "mode": "demo"}).status_code, 409)
                with closing(PlanStore(db_file).connect()) as db, db:
                    db.executemany("INSERT INTO artifacts VALUES ('chat-demo', 1, ?, ?)", [
                        ("confirmation", json.dumps({"execution_plan_id": "example"})),
                        ("execution", json.dumps({"execution_plan_id": "example", "batches": [["C1"]]})),
                    ])
                with patch("backend.agent_bridge.lab1_request") as upstream:
                    upstream.return_value = {"id": "a" * 14}
                    self.assertEqual(client.post(path, json={"revision": 1, "mode": "demo"}).status_code, 201)
                    url, body = upstream.call_args.args
                    self.assertEqual(url, "/api/executions")
                    self.assertEqual(body["bundle"]["execution"]["batches"], [["C1"]])
                    upstream.reset_mock()
                    upstream.return_value = {"execution": {"plan_id": "other", "revision": 1}}
                    response = client.post(path + "/" + "a" * 14 + "/interrupt?revision=1", json={"text": "hold"})
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(upstream.call_count, 1)
                    upstream.reset_mock()
                    upstream.return_value = {"id": "a" * 14, "execution": {
                        "plan_id": "chat-demo", "revision": 1, "id": "example"}}
                    self.assertEqual(client.post(path + "/" + "a" * 14 + "/interrupt?revision=1",
                                                 json={"text": "check overlap"}).status_code, 200)
                    self.assertEqual(upstream.call_args.args[1], {"text": "check overlap"})
                    decision = {"token":"snapshot", "decision":"reject", "reason":"缺少回滚依据", "reviewer":"林"}
                    self.assertEqual(client.post(path + "/" + "a" * 14 + "/decision?revision=1",
                                                 json=decision).status_code, 200)
                    self.assertEqual(upstream.call_args.args, ("/api/runs/" + "a" * 14 + "/decision", decision))
                    response = client.get(path + "/" + "a" * 14 + "/file",
                                          params={"revision":1, "task_id":"part/A", "index":0})
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(upstream.call_args.args[0].endswith("/file?task_id=part%2FA&index=0"))

    def test_builtin_studio_executor_runs_demo_end_to_end(self):
        with TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "test.sqlite3"
            with TestClient(create_app(db_file)) as client:
                with closing(PlanStore(db_file).connect()) as db, db:
                    db.executemany(
                        "INSERT INTO artifacts VALUES ('chat-demo', 1, ?, ?)",
                        [
                            ("confirmation", json.dumps({"execution_plan_id": "exec-builtin"})),
                            ("execution", json.dumps({
                                "execution_plan_id": "exec-builtin",
                                "nodes": [{"id": "T1", "title": "任务一", "owner_role": "backend"}, {"id": "T2", "title": "任务二"}],
                                "batches": [["T1"], ["T2"]],
                            })),
                        ],
                    )
                path = "/plans/chat-demo/agent-run"
                started = client.post(path, json={"revision": 1, "mode": "demo"})
                self.assertEqual(started.status_code, 201)
                run_id = started.json()["id"]

                # Interrupt while running or paused, then resume to completion
                interrupted = client.post(f"{path}/{run_id}/interrupt?revision=1", json={"text": "检查边界"})
                self.assertEqual(interrupted.status_code, 200)
                resumed = client.post(f"{path}/{run_id}/resume?revision=1")
                self.assertEqual(resumed.status_code, 200)

                final_state = resumed.json()
                for _ in range(30):
                    final_state = client.get(f"{path}/{run_id}?revision=1").json()
                    if final_state["status"] == "done":
                        break
                    time.sleep(0.1)
                self.assertEqual(final_state["status"], "done")
                self.assertIn("T1", final_state["results"])
                self.assertIn("T2", final_state["results"])

                file_resp = client.get(f"{path}/{run_id}/file", params={"revision": 1, "task_id": "T1", "index": 0})
                self.assertEqual(file_resp.status_code, 200)
                self.assertIn("T1", file_resp.json()["content"])
