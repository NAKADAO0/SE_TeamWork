# -*- coding: utf-8 -*-
"""真实全链路 E2E 验收：自然语言需求 → 蓝图 → 沙箱执行 → 预览。

设计原则
--------
1. **默认跳过**：没有真实模型密钥时整份文件 skip，不阻塞快速 CI。
2. **只用真实接口**：不 mock 模型、不 mock 沙箱、不读内部状态，全部走 HTTP。
3. **断言外部可观察结果**：落盘文件数、pytest 退出码、/health 状态码。

运行方式
--------
    $env:PM_BASE_URL="https://api.deepseek.com/v1"
    $env:PM_API_KEY="sk-..."
    $env:PM_MODEL="deepseek-chat"
    $env:E2E_ALLOW_REAL="1"
    python -m pytest tests/test_e2e_full_pipeline.py -v -s

未设置 `PM_API_KEY` 或 `E2E_ALLOW_REAL` 时，全部用例标记为 skipped。

状态说明
--------
本脚本尚未在本机跑通（本机无模型密钥），首次运行请预留 10–20 分钟并观察
`orchestration-execution` 的阶段推进；任何一步失败都会打印当时的 run 状态，
便于定位是模型输出、门禁还是预览阶段的问题。
"""
import io
import os
import re
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

# 注意：不在模块级 import fastapi / backend.api。
# 否则在缺少依赖的环境里，连"跳过"都做不到，会直接 ImportError 污染 CI。

REAL_ENABLED = bool(os.environ.get("PM_API_KEY")) and os.environ.get("E2E_ALLOW_REAL") == "1"

# DoD 要求至少 2 个差异化题材
TOPICS = [
    (
        "匿名投票系统",
        "做一个校园匿名投票系统：管理员可创建投票与选项，学生匿名投票，"
        "每人每个投票只能投一次，结束后展示各选项票数与占比。",
    ),
    (
        "待办任务看板",
        "做一个待办任务看板：支持创建任务、设置负责人与截止日期、"
        "在待办/进行中/已完成三列之间移动，按负责人筛选并统计完成率。",
    ),
]

EXECUTION_TIMEOUT_SEC = 900
POLL_INTERVAL_SEC = 3


@unittest.skipUnless(
    REAL_ENABLED,
    "需要真实模型：设置 PM_BASE_URL / PM_API_KEY / PM_MODEL 且 E2E_ALLOW_REAL=1",
)
class FullPipelineE2E(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        from backend.api import create_app

        self.tmp = tempfile.TemporaryDirectory(prefix="e2e-lab3-")
        self.addCleanup(self.tmp.cleanup)
        self.app = create_app(path=Path(self.tmp.name) / "plans.sqlite3")
        self.client = self.enterContext(TestClient(self.app))

    # ---------- 基础操作 ----------

    def read(self, rid):
        res = self.client.get(f"/studio/runs/{rid}")
        res.raise_for_status()
        return res.json()

    def command(self, rid, action):
        state = self.read(rid)
        res = self.client.post(
            f"/studio/runs/{rid}/commands",
            json={"action": action, "expected_sequence": state["sequence"]},
        )
        res.raise_for_status()
        return self.read(rid)

    def create_run(self, topic, requirement):
        res = self.client.post(
            "/studio/runs",
            json={"source": f"{topic}：{requirement}", "input_mode": "requirements", "roundtable": True},
        )
        res.raise_for_status()
        return res.json()["id"]

    # ---------- 流程驱动 ----------

    def drive_to_plan_confirmation(self, rid):
        """走完三个设计阶段的人工确认，一直到计划确认前的检查点。"""
        for _ in range(10):
            state = self.read(rid)
            if state["status"] == "awaiting_confirmation" and state["stage"] == "confirmation":
                return state
            if state["status"] == "awaiting_confirmation":
                self.command(rid, "confirm")
            elif state["status"] == "ready":
                self.command(rid, "start")
            elif state["status"] == "complete":
                return state
            else:
                self.fail(f"驱动流程卡住：stage={state.get('stage')} status={state.get('status')} "
                          f"error={state.get('error')}")
        self.fail("驱动流程超出预期轮次")

    def wait_execution(self, rid):
        """启动 L2 并行沙箱执行并轮询到结束。"""
        started = self.client.post(f"/studio/runs/{rid}/orchestration-execute")
        self.assertIn(started.status_code, (200, 202), f"启动执行失败：{started.text[:300]}")

        deadline = time.time() + EXECUTION_TIMEOUT_SEC
        last = None
        while time.time() < deadline:
            res = self.client.get(f"/studio/runs/{rid}/orchestration-execution")
            if res.status_code == 404:
                time.sleep(POLL_INTERVAL_SEC)
                continue
            last = res.json().get("state") or {}
            if last.get("status") in ("complete", "failed", "awaiting_approval"):
                return last
            time.sleep(POLL_INTERVAL_SEC)
        self.fail(f"执行超时（{EXECUTION_TIMEOUT_SEC}s），最后状态：{last}")

    # ---------- 验收断言 ----------

    @staticmethod
    def _resolve(value, context):
        """Recursively resolve simple {key} placeholders from earlier responses."""
        if isinstance(value, str):
            def replace(match):
                key = match.group(1)
                return str(context[key]) if key in context else match.group(0)
            return re.sub(r"\{([A-Za-z0-9_]+)\}", replace, value)
        if isinstance(value, dict):
            return {key: FullPipelineE2E._resolve(item, context) for key, item in value.items()}
        if isinstance(value, list):
            return [FullPipelineE2E._resolve(item, context) for item in value]
        return value

    @staticmethod
    def _learn(payload, context):
        """Collect scalar fields and list item ids for later smoke steps."""
        if not isinstance(payload, dict):
            return
        for key, value in payload.items():
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                context.setdefault(key, value)
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    if isinstance(item, dict) and item.get("id") is not None:
                        context.setdefault(f"{key}_{index}_id", item["id"])
                    FullPipelineE2E._learn(item, context)
            elif isinstance(value, dict):
                FullPipelineE2E._learn(value, context)

    def assert_smoke_scenarios(self, rid, preview_url):
        """Run the generated project's smoke scenarios against the preview URL.

        DoD-4 requires core CRUD endpoints to return their expected status codes,
        not just a healthy root page. Placeholders are resolved from earlier
        responses; a step with an unresolved placeholder is skipped.
        """
        import httpx

        studio = self.read(rid)
        design = studio.get("detailed_design") or {}
        scenarios = design.get("smoke_scenarios") or []
        self.assertTrue(scenarios, "详细设计缺少 smoke_scenarios，无法验证核心 CRUD")

        executed = 0
        mutations = 0
        skipped = 0
        # The preview server is on 127.0.0.1; never route local health/CRUD calls
        # through HTTP(S)_PROXY (which may return 502 or reject malformed NO_PROXY).
        with httpx.Client(base_url=preview_url, timeout=20, follow_redirects=True, trust_env=False) as http:
            for scenario in scenarios:
                context = {}
                for step in scenario.get("steps") or []:
                    method = str(step.get("method") or "GET").upper()
                    path = FullPipelineE2E._resolve(step.get("path") or "/", context)
                    body = FullPipelineE2E._resolve(step.get("json"), context) if step.get("json") is not None else None
                    if "{" in path:
                        skipped += 1
                        continue
                    response = http.request(method, path, json=body)
                    expect = step.get("expect_status")
                    self.assertEqual(
                        response.status_code, expect,
                        f"{method} {path} 期望 {expect}，实际 {response.status_code}：{response.text[:300]}",
                    )
                    executed += 1
                    if method != "GET":
                        mutations += 1
                    try:
                        FullPipelineE2E._learn(response.json(), context)
                    except ValueError:
                        pass
        self.assertGreaterEqual(executed, 1, "没有可执行的冒烟场景步骤")
        self.assertGreaterEqual(mutations, 1, "冒烟场景没有覆盖任何写操作，无法验证核心 CRUD")
        print(f"\n[smoke] executed={executed}, mutations={mutations}, skipped={skipped}")

    def assert_deliverables(self, rid, state):
        report = state.get("report") or {}
        self.assertTrue(report, "执行结束但没有 report")

        # 1. 集成门禁通过
        self.assertEqual(state.get("status"), "complete", f"执行未完成：{state.get('status')}")
        self.assertTrue(report.get("passed"), f"集成门禁未通过：{report.get('failures')}")

        # 2. 目标项目单测退出码为 0
        tests = report.get("test_summary") or {}
        self.assertEqual(tests.get("exit_code"), 0, f"目标项目测试失败：{tests}")
        self.assertGreater(tests.get("passed") or 0, 0, "目标项目没有任何通过的测试")

        # 3. 产物文件真实落盘
        files = report.get("files_diff") or []
        self.assertGreaterEqual(len(files), 3, f"产物文件过少：{len(files)}")
        paths = [f.get("file_path") if isinstance(f, dict) else f for f in files]
        self.assertTrue(any(p.endswith(".py") for p in paths), f"没有生成 Python 源文件：{paths[:10]}")

        # 4. 真实 commit
        self.assertTrue(report.get("commit_sha"), "缺少真实 commit_sha")

        # 5. 源码包可下载且内容与产物一致
        archive = self.client.get(f"/studio/runs/{rid}/workspace-archive")
        self.assertEqual(archive.status_code, 200, f"源码包下载失败：{archive.text[:200]}")
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
            names = zf.namelist()
        self.assertGreaterEqual(len(names), 3, f"zip 内容过少：{names}")
        self.assertTrue(any(n.endswith(".py") for n in names), f"zip 里没有源码：{names[:10]}")

        # 6. 预览能拉起，并跑通生成项目的冒烟/CRUD 场景
        preview = self.client.post(f"/studio/runs/{rid}/preview/start")
        self.assertEqual(preview.status_code, 200, f"预览启动失败：{preview.text[:300]}")
        info = preview.json()
        self.assertTrue(info.get("url"), f"预览未返回地址：{info}")
        self.assertTrue(info.get("health_ok"), f"预览健康检查未通过：{info}")
        try:
            self.assert_smoke_scenarios(rid, info["url"])
        finally:
            stopped = self.client.post(f"/studio/runs/{rid}/preview/stop")
            self.assertEqual(stopped.status_code, 200, f"预览停止失败：{stopped.text[:200]}")

        return report

    def run_topic(self, topic, requirement):
        rid = self.create_run(topic, requirement)
        state = self.drive_to_plan_confirmation(rid)
        if state["status"] != "complete":
            state = self.command(rid, "confirm")
        self.assertEqual(state["status"], "complete", f"计划确认失败：{state.get('error')}")

        executed = self.wait_execution(rid)
        report = self.assert_deliverables(rid, executed)
        print(f"\n[{topic}] 产物 {len(report.get('files_diff') or [])} 个 / "
              f"测试 {report['test_summary'].get('passed')} 通过 / "
              f"commit {report.get('commit_sha')[:12]}")

    # ---------- 用例 ----------

    def test_topic_a_anonymous_voting(self):
        self.run_topic(*TOPICS[0])

    def test_topic_b_todo_board(self):
        self.run_topic(*TOPICS[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class SmokeResolverTests(unittest.TestCase):
    """The placeholder resolver is usable without a real model/key."""

    def test_resolve_placeholders_from_context(self):
        context = {"share_code": "abc123", "poll_id": 7}
        resolved = FullPipelineE2E._resolve(
            {"path": "/api/v1/polls/{share_code}/vote", "json": {"poll": "{poll_id}"}},
            context,
        )
        self.assertEqual(resolved["path"], "/api/v1/polls/abc123/vote")
        self.assertEqual(resolved["json"]["poll"], "7")

    def test_unresolved_placeholder_is_kept_for_skipping(self):
        self.assertEqual(
            FullPipelineE2E._resolve("/api/v1/polls/{missing}/results", {}),
            "/api/v1/polls/{missing}/results",
        )

    def test_learn_collects_scalars_and_list_ids(self):
        context = {}
        FullPipelineE2E._learn(
            {"share_code": "abc", "options": [{"id": 11}, {"id": 22}]},
            context,
        )
        self.assertEqual(context["share_code"], "abc")
        self.assertEqual(context["options_0_id"], 11)
        self.assertEqual(context["options_1_id"], 22)


class SmokeRunnerTests(unittest.TestCase):
    """Exercise assert_smoke_scenarios against a local fake app (no model)."""

    def read(self, rid):
        return {"detailed_design": {"smoke_scenarios": [
            {"steps": [
                {"method": "GET", "path": "/health", "expect_status": 200},
                {"method": "POST", "path": "/api/v1/items", "json": {"title": "t"}, "expect_status": 201},
                {"method": "GET", "path": "/api/v1/items/{missing}", "expect_status": 200},
            ]}
        ]}}

    def test_smoke_runner_asserts_status_and_write(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status = 200 if self.path == "/health" else 404
                body = json.dumps({"status": "ok"}).encode() if status == 200 else b"not found"
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                self.rfile.read(length)
                body = json.dumps({"id": 1}).encode()
                self.send_response(201)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            FullPipelineE2E.assert_smoke_scenarios(self, "RUN-TEST", f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            server.server_close()
