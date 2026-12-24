"""Tests for declarative project orchestration templates, two-stage Router, and API binding."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.studio.codegen.contract_synthesizer import synthesize
from backend.studio.codegen.policy import resolve_project_rules
from backend.studio.execution_core import ExecutionCore
from backend.studio.templates import (
    PROJECT_ROUTER,
    TEMPLATE_REGISTRY,
    ProjectRouter,
    TemplateRegistry,
    compute_template_digest,
    template_execution_defaults,
    template_prompt_context,
)


def test_registry_loads_four_core_templates_with_stable_digest():
    templates = {t.id: t for t in TEMPLATE_REGISTRY.list_templates()}
    assert set(templates) >= {
        "web-crud-mvp",
        "enterprise-erp-oms",
        "win-desktop-business",
        "python-cli-automation",
    }
    for tpl in templates.values():
        assert compute_template_digest(tpl) == compute_template_digest(tpl.model_dump())

    with tempfile.TemporaryDirectory() as tmp:
        bad_dir = Path(tmp)
        (bad_dir / "bad.json").write_text('{"id":"BAD ID"}', encoding="utf-8")
        with pytest.raises(Exception):
            TemplateRegistry(bad_dir)


@pytest.mark.parametrize(
    "prompt,expected_id,expect_low",
    [
        ("做一个跨境电商 ERP 供应链管理系统，支持多仓出入库、RBAC 审批流和审计日志", "enterprise-erp-oms", False),
        ("做一个 Windows 单机离线桌面应用，WinForms 单文件 EXE，本地 XML 存储", "win-desktop-business", False),
        ("做一个 Python CLI 命令行工具，用于 CSV 批处理数据清洗与 ETL 转换", "python-cli-automation", False),
        ("做一个校园社团周末活动看板 Web 投票预约单页 MVP", "web-crud-mvp", False),
        ("不要做成网页，我要一个 Windows 桌面版 EXE 仓管工具", "win-desktop-business", False),
        ("帮我做个小东西记录每天喝水", "web-crud-mvp", True),
    ],
)
def test_router_deterministic_accuracy_and_strategy_b(prompt, expected_id, expect_low):
    decision = PROJECT_ROUTER.route(prompt, use_llm=False)
    assert decision.selected_template_id == expected_id
    assert decision.auto_proceed is True
    assert decision.low_confidence is expect_low
    assert decision.candidates


def test_router_reads_attachment_signals_and_llm_tie_break():
    att_decision = PROJECT_ROUTER.route(
        "根据附件实现工具",
        attachments=[{"name": "cli_spec.md", "text": "使用 argparse 实现命令行批处理脚本，返回退出码"}],
        use_llm=False,
    )
    assert att_decision.selected_template_id == "python-cli-automation"

    class _MockProvider:
        def complete(self, _messages):
            return json.dumps({
                "template_id": "enterprise-erp-oms",
                "confidence": 0.86,
                "reason": "需求涉及订单与库存状态管理，适合企业后台模板。",
            })

    llm_decision = PROJECT_ROUTER.route(
        "做一个订单库存工具",
        use_llm=True,
        provider=_MockProvider(),
    )
    assert llm_decision.method == "llm"
    assert llm_decision.selected_template_id == "enterprise-erp-oms"
    assert llm_decision.low_confidence is False

    class _BrokenProvider:
        def complete(self, _messages):
            raise RuntimeError("offline")

    fallback = PROJECT_ROUTER.route(
        "做一个订单库存工具",
        use_llm=True,
        provider=_BrokenProvider(),
    )
    assert fallback.auto_proceed is True
    assert fallback.method == "deterministic"


def test_api_templates_auto_route_switch_and_freeze(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CHAT_ENABLED", "1")
    db_file = tmp_path / "tpl.sqlite3"
    with TestClient(create_app(db_file)) as client:
        # 1. Definition & template listing
        defn = client.get("/studio/definition")
        assert defn.status_code == 200
        assert len(defn.json()["project_templates"]) >= 4

        lst = client.get("/studio/templates")
        assert lst.status_code == 200
        ids = {t["id"] for t in lst.json()["templates"]}
        assert "python-cli-automation" in ids

        # 2. Route preview endpoint
        rt = client.post(
            "/studio/templates/route",
            json={"source": "做一个支持 RBAC 和审计日志的 ERP 供应链系统"},
        )
        assert rt.status_code == 200
        assert rt.json()["selected_template_id"] == "enterprise-erp-oms"

        # 3. Create run with auto-route
        created = client.post(
            "/studio/runs",
            json={
                "source": "做一个 Python 命令行数据清洗脚本工具",
                "input_mode": "requirements",
                "roundtable": False,
                "coordinated": False,
            },
        )
        assert created.status_code == 201
        run_data = created.json()
        rid = run_data["id"]
        assert run_data["project_template"]["template_id"] == "python-cli-automation"
        assert run_data["project_template"]["status"] == "draft"

        # 4. Template drives default rules & prompt directives
        rules_res = client.get(f"/studio/runs/{rid}/project-rules")
        assert rules_res.status_code == 200
        assert rules_res.json()["rules"]["stack"] == "python-cli"
        assert any(
            inv.get("source") == "project_template"
            for inv in rules_res.json()["rules"]["domain_invariants"]
        )
        assert "python-cli" in template_prompt_context(run_data, "detailed_design")
        assert template_execution_defaults(run_data)["coverage_threshold"] == 70

        # 5. Switch template before freeze and verify rules update
        sw = client.put(
            f"/studio/runs/{rid}/template",
            json={"template_id": "enterprise-erp-oms", "expected_sequence": run_data["sequence"]},
        )
        assert sw.status_code == 200
        updated = sw.json()
        assert updated["project_template"]["template_id"] == "enterprise-erp-oms"
        assert updated["project_template"]["selection_source"] == "human_override"

        rules_after = client.get(f"/studio/runs/{rid}/project-rules").json()["rules"]
        assert rules_after["stack"] == "fastapi"

        # 6. Stale sequence rejected with 409
        stale = client.put(
            f"/studio/runs/{rid}/template",
            json={"template_id": "web-crud-mvp", "expected_sequence": run_data["sequence"]},
        )
        assert stale.status_code == 409

        # 7. Unknown template rejected with 404
        missing = client.put(
            f"/studio/runs/{rid}/template",
            json={"template_id": "non-existent", "expected_sequence": updated["sequence"]},
        )
        assert missing.status_code == 404

        # 8. Legacy run without project_template still works
        legacy_rules = resolve_project_rules({"source": "普通看板应用", "spec": {}})
        assert legacy_rules["stack"] == "fastapi"


def test_python_cli_stack_accepted_by_core_validate_and_synthesizer(tmp_path):
    core = ExecutionCore(tmp_path)
    try:
        design = {
            "target_stack": {
                "language": "python",
                "backend": "python-cli",
                "database": "filesystem",
                "frontend": "none",
                "test_command": "python -m pytest -q",
                "start_command": "python -m app.cli --help",
            },
            "repo_layout": [
                {"path": "app/cli.py", "role": "scaffold", "owner_module": "core"},
                {"path": "tests/test_cli.py", "role": "test", "owner_module": "qa"},
            ],
            "api_contracts": [{"name": "clean", "method": "GET", "path": "cli:clean"}],
            "db_ddl": [],
            "smoke_scenarios": [{"id": "S1", "title": "help", "path": "--help"}],
        }
        plan = {
            "tasks": [
                {
                    "id": "T1",
                    "title": "实现 CLI",
                    "kind": "implementation",
                    "target_files": ["app/cli.py"],
                    "test_files": ["tests/test_cli.py"],
                    "depends_on": [],
                }
            ],
            "workstreams": [{"id": "WP1", "title": "CLI 核心", "layer": 0, "task_ids": ["T1"]}],
        }
        core.validate(design, plan)
    finally:
        core.close()

    class _FakeProvider:
        def complete(self, _messages, **_kwargs):
            return json.dumps({
                "files": [{"path": "app/cli.py", "content": "def main():\n    return 0\n"}]
            })

    out = synthesize(design, provider=_FakeProvider(), allowed=["app/cli.py"])
    assert out["files"][0]["path"] == "app/cli.py"
