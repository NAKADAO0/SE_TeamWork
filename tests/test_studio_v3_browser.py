"""Actual browser against disposable Studio HTTP/SQLite. No real model calls.

The staged snapshots below isolate rendering and navigation from model generation;
backend V3 confirmation semantics are covered by the design workflow tests.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import json
import socket
import threading
import time

import pytest
import uvicorn

from backend.api import create_app
from backend.store import PlanStore
from backend.studio import storage


@contextmanager
def browser_server(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    monkeypatch.setenv("WF_SUPERVISOR_MODE", "off")
    monkeypatch.delenv("WF_CODEX_WORKSPACE", raising=False)
    monkeypatch.setattr("backend.studio.api.live_llm_env_ready", lambda: True)
    monkeypatch.setattr("backend.studio.api.work", lambda *args, **kwargs: None)
    db = tmp_path / "studio.sqlite3"
    srv = uvicorn.Server(uvicorn.Config(create_app(db), log_level="error", host="127.0.0.1"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        t = threading.Thread(target=srv.run, kwargs={"sockets":[sock]}, daemon=True)
        t.start()
        try:
            limit = time.monotonic()+10
            while not srv.started and t.is_alive() and time.monotonic()<limit:
                time.sleep(.02)
            assert srv.started, "Disposable Studio service failed to start"
            yield base, PlanStore(db)
        finally:
            srv.should_exit = True
            t.join(timeout=10)


def test_actual_chat_v3_and_legacy_navigation_and_global_worker(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    chromium = os.getenv("STUDIO_TEST_CHROMIUM")
    with browser_server(tmp_path, monkeypatch) as (base, store), pw.sync_playwright() as p:
        if chromium:
            assert Path(chromium).is_file(), "STUDIO_TEST_CHROMIUM points to a missing browser"
        elif not Path(p.chromium.executable_path).is_file():
            pytest.skip("Install Playwright Chromium or set STUDIO_TEST_CHROMIUM")
        browser = p.chromium.launch(headless=True, executable_path=chromium)
        page = browser.new_page(viewport={"width":1400,"height":1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            # Real creation through the new UI selector and actual HTTP endpoint.
            page.goto(base+"/frontend/chat.html")
            page.locator("#studio-turbo").uncheck()
            page.locator("#design-flow").select_option("v3")
            page.locator("#studio-worker-default").select_option("codex_workspace")
            page.locator("#prompt").fill("设计订单管理示例")
            with page.expect_response(lambda r: r.url.endswith("/studio/runs") and r.request.method=="POST") as res:
                page.locator("#send").click()
            assert res.value.ok, res.value.text()
            rid = res.value.json()["id"]
            created=page.request.get(base+"/studio/runs/"+rid).json()
            assert created["design_flow"] == "v3"
            assert created["orchestration_config"]["BP-FANOUT"]["coding_worker_default"] == "codex_workspace"
            path = base+"/studio/runs/"+rid
            # Seed representative saved snapshots; navigation, documents and
            # config persistence below are real production UI/API paths.
            arch = dict(summary="订单架构",target_stack={"backend":"multi-component"}, layers="业务层",
                        communication="HTTP", boundaries=[dict(module_id="PAY",requirement_ids=["R1"],responsibility="付款",directory="app",depends_on=[],owns=[])],
                        repo_layout=[dict(path="app/pay.py",kind="file",role="backend",owner_module="PAY",responsibility="付款")])
            preview = dict(preview_ready=False,digest="preview-digest",issues=[{"code":"missing","reference":"R1","message":"缺少付款验收"}],
                           runner_blockers=["缺少适配器"],engineering={"components":[],"required":[],"coverage":{}},retained_acceptance={"coverage_floor":80})
            logical = dict(arch,flows=[dict(name="付款",requirement_ids=["R1"],module_ids=["PAY"],steps=["付款"])])
            def seed(state):
                state.update(status="paused",stage="detailed_design",spec={"product":"设计订单管理示例","requirements":[{"id":"R1"}]},
                             logical_design=logical,design_preview=preview,design_blockers=preview["issues"])
                state["stages"]={"architecture":{"draft":{"summary":"订单架构审查", "architecture":arch}},"detailed_design":{}}
            storage.change(store,rid,"fixture.ui",mutate=seed)
            page.goto(base+"/frontend/chat.html?run="+rid)
            page.locator("#stage-detailed_design").wait_for()
            assert page.locator("#thread").inner_text().index("逻辑架构") < page.locator("#thread").inner_text().index("工程详细设计")
            assert "缺少付款验收" in page.locator("#thread").inner_text()
            assert page.locator("#composer").is_visible()
            page.locator('[data-file="engineering_preview"]').first.click()
            page.locator("#content").get_by_role("heading",name="V3 工程详细设计与预检").wait_for()
            assert "缺少适配器" in page.locator("#content").inner_text()
            assert "预检不是代码验收" in page.locator("#content").inner_text()

            # Distinct questions must be answered by exact ID. The first
            # answer alone may not be recorded as resolution of the second.
            spec=json.loads((Path(__file__).resolve().parents[1]/"examples/contracts/chat/design-spec.json").read_text())
            def seed_questions(state):
                state.update(stage="architecture",status="needs_input",spec=spec)
                state["stages"]={
                    "product":{"draft":{"spec":spec,"summary":"产品确认"},"confirmed":True},
                    "architecture":{"draft":{"architecture":arch,"summary":"架构待决定","spec":spec,
                        "decision_requests":[{"id":"Q1","question":"付款方式？","options":[{"label":"在线支付"}]},
                                             {"id":"Q2","question":"退款时间？","options":[{"label":"即时退款"}]}]},
                        "questions":["付款方式？","退款时间？"]},
                }
            storage.change(store,rid,"fixture.questions",mutate=seed_questions)
            page.goto(base+"/frontend/chat.html?run="+rid)
            page.locator('[data-question="Q1"] [data-answer-option]').click()
            with page.expect_response(lambda r: r.url.endswith("/commands") and r.request.method=="POST") as res:
                page.locator("[data-submit-answers]").click()
            assert res.value.ok, res.value.text()
            answer=page.request.get(path).json()["answers"][-1]
            assert [q["question_id"] for q in answer["choices"]]==["Q1"]
            # Existing plan: settings save survives the actual API and old run
            # still uses old stage order. The sample remains disposable.
            legacy = page.request.post(base+"/studio/samples/xiaohongshu/load")
            assert legacy.ok
            old = legacy.json()["id"]
            old_path=base+"/studio/runs/"+old
            assert page.request.get(old_path).json().get("design_flow","legacy") != "v3"
            page.goto(base+"/frontend/chat.html?run="+old+"&view=l1")
            page.locator('#bar [data-settings="l1"]').click()
            sel=page.locator('select[name="coding_worker_default"]')
            assert sel.input_value()=="legacy"
            page.locator("#codex-capability").get_by_text("CLI 环境不可用",exact=False).wait_for()
            sel.select_option("codex_workspace")
            with page.expect_response(lambda r: r.url.endswith("/orchestration-dsl") and r.request.method=="PUT") as res:
                page.locator("#cfg-form button.primary").click()
            assert res.value.ok, res.value.text()
            assert page.request.get(old_path).json()["orchestration_config"]["BP-FANOUT"]["coding_worker_default"] == "codex_workspace"
            sel.select_option("legacy")
            with page.expect_response(lambda r: r.url.endswith("/orchestration-dsl") and r.request.method=="PUT") as res:
                page.locator("#cfg-form button.primary").click()
            assert res.value.ok, res.value.text()
            assert page.request.get(old_path).json()["orchestration_config"]["BP-FANOUT"]["coding_worker_default"] == "legacy"
            assert not errors, errors
        finally:
            browser.close()
