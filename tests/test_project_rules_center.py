import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.planner import prompt as planner_prompt
from backend.store import PlanStore
from backend.studio import git_delivery as gd
from backend.studio import prompts as studio_prompts
from backend.studio import storage
from backend.studio.adapter import pm_handoff
from backend.studio.api import studio_router
from backend.studio.codegen.policy import (
    check_files_against_policy,
    check_test_matrix_coverage,
    project_policy,
    resolve_project_rules,
    validate_rule_overrides,
)
from backend.studio.execution_core import ExecutionCore


def _sample_state_and_plan():
    design = {
        "name": "跨境电商库存管理",
        "target_stack": {"backend": "fastapi"},
        "db_ddl": [
            {
                "table": "inventory_ledger",
                "sql": "CREATE TABLE inventory_ledger (id INTEGER PRIMARY KEY, sku TEXT UNIQUE, available_qty INTEGER NOT NULL)",
            }
        ],
        "api_contracts": [
            {
                "name": "扣减库存",
                "method": "POST",
                "path": "/api/v1/inventory/deduct",
                "auth_required": True,
                "request_schema": {"sku": "string", "qty": "int"},
                "error_codes": ["401 UNAUTHORIZED", "409 INSUFFICIENT_STOCK"],
            }
        ],
        "flows": [
            {
                "name": "库存扣减流程",
                "steps": ["1. 校验权限与幂等键", "2. 扣减库存并写流水"],
                "exception_branches": ["库存不足时原子回滚并返回 409"],
            }
        ],
        "smoke_scenarios": [
            {
                "name": "inventory_deduct",
                "steps": [{"method": "POST", "path": "/api/v1/inventory/deduct", "expect_status": 200}],
            }
        ],
    }
    plan = {
        "tasks": [
            {"id": "T1", "title": "库存账本扣减", "target_files": ["app/inventory.py"], "test_files": [], "depends_on": []},
            {"id": "T2", "title": "库存测试", "kind": "verification", "target_files": [], "test_files": ["tests/test_inventory.py"], "depends_on": [{"task_id": "T1"}]},
        ],
        "workstreams": [
            {"id": "WP1", "title": "库存账本服务", "task_ids": ["T1"], "layer": 1},
            {"id": "WP2", "title": "库存回归验证", "task_ids": ["T2"], "layer": 2},
        ],
    }
    return design, plan


def test_r2_synthesize_domain_invariants_test_matrix_and_validation():
    design, plan = _sample_state_and_plan()
    pol = project_policy(design, plan)
    assert pol["schema_version"] == "se-project-dev-spec/1.0"
    assert pol["rule_book_version"] == "se-project-rules/2.0"
    assert pol["digest"]
    inv_ids = [i["invariant_id"] for i in pol["domain_invariants"]]
    assert any(x.startswith("INV-NONNEG-") for x in inv_ids)
    assert any(x.startswith("INV-UNIQUE-") for x in inv_ids)
    assert any(x.startswith("INV-AUTH-") for x in inv_ids)
    assert pol["acceptance_policies"]["WP1"]["tier"] == "high"
    assert pol["test_matrix"][0]["inputs"]
    assert pol["test_matrix"][0]["expected_output"]

    # Reject vague test descriptions and incomplete custom rules
    with pytest.raises(ValueError, match="空泛|具体"):
        validate_rule_overrides({
            "test_matrix": [
                {
                    "criterion_id": "TC-1",
                    "what_to_test": "测试一下",
                    "correct_behavior": "正常",
                    "detailed_failure_reason": "失败原因",
                }
            ]
        })
    with pytest.raises(ValueError, match="缺少必填"):
        validate_rule_overrides({
            "detailed_rules": [
                {"rule_id": "CUSTOM-1", "title": "仅标题"}
            ]
        })


def test_design_and_planning_prompts_force_reading_project_rules():
    design, plan = _sample_state_and_plan()
    state = {
        "id": "RUN-RULES-1",
        "source": "跨境库存系统",
        "roundtable": False,
        "imported_design": True,
        "stages": {"product": {"confirmed": True}},
        "artifacts": [],
        "detailed_design": design,
        "spec": {"product": "跨境库存系统"},
    }
    handoff = pm_handoff(state)
    assert "project_rules" in handoff
    assert handoff["project_rules"]["domain_invariants"]

    msgs_design = studio_prompts.messages("detailed_design", {"project_rules": handoff["project_rules"]})
    assert "强制阅读项目规则" in msgs_design[0]["content"]
    msgs_proposal = studio_prompts.messages("proposal", {"project_rules": handoff["project_rules"]})
    assert "强制阅读项目规则" in msgs_proposal[0]["content"]

    pm_msgs = planner_prompt.build_messages(
        state["spec"],
        {"stages": ["planning"]},
        {},
        proposal_handoff=handoff,
    )
    assert "项目规则强约束" in pm_msgs[0]["content"]


def test_r1_project_rules_api_freeze_and_doc_download(tmp_path):
    store = PlanStore(tmp_path / "state" / "studio.sqlite3")
    store.initialize()
    storage.initialize(store)
    design, plan = _sample_state_and_plan()
    created = storage.create(store, "ERP 库存", "requirements", {})
    rid = created["id"]
    with store.connect() as conn:
        conn.execute("INSERT INTO plans VALUES ('PLAN-1', 1)")
        conn.execute("INSERT INTO revisions VALUES ('PLAN-1', 1, ?)", (json.dumps(plan, ensure_ascii=False),))
        conn.commit()
    storage.change(
        store,
        rid,
        "ready",
        mutate=lambda s: s.update(detailed_design=design, status="complete", plan_ref={"plan_id": "PLAN-1", "revision": 1}),
    )
    engine = ExecutionCore(tmp_path / "state")
    store._execution_core = engine

    app = FastAPI()
    app.include_router(studio_router(store, FastAPI(), FastAPI()))
    try:
        with TestClient(app) as client:
            res = client.get(f"/studio/runs/{rid}/project-rules")
            assert res.status_code == 200
            initial = res.json()
            assert initial["locked"] is False
            digest_v1 = initial["rules"]["digest"]

            # Reject vague test item
            bad = client.put(
                f"/studio/runs/{rid}/project-rules",
                json={"test_matrix": [{"criterion_id": "TC-BAD", "what_to_test": "正常", "correct_behavior": "ok", "detailed_failure_reason": "bad"}]},
            )
            assert bad.status_code == 422

            # Upgrade PY-PEP8-01 to error and add custom business rule
            upd = client.put(
                f"/studio/runs/{rid}/project-rules",
                json={
                    "detailed_rules": [
                        {
                            "rule_id": "PY-PEP8-01",
                            "title": "Python PEP 8 严格拦截",
                            "severity": "error",
                            "requirement": "禁止裸 except 与 Tab 缩进",
                            "correct_example": "except ValueError:",
                            "wrong_example": "except:",
                            "detailed_error_reason": "掩盖真实异常",
                            "fix_suggestion": "捕获明确异常",
                        }
                    ],
                    "web_search": {"mode": "force", "max_keyword": 2, "limit": 1},
                    "note": "开启 PEP 8 硬拦截",
                },
            )
            assert upd.status_code == 200, upd.text
            assert upd.json()["rules"]["digest"] != digest_v1
            pep8 = next(r for r in upd.json()["rules"]["detailed_rules"] if r["rule_id"] == "PY-PEP8-01")
            assert pep8["severity"] == "error"

            # Download PROJECT_DEV_SPEC.md
            doc = client.get(f"/studio/runs/{rid}/documents/project_dev_spec?download=true")
            assert doc.status_code == 200
            assert "INV-NONNEG-" in doc.text
            assert "PROJECT_DEV_SPEC" in doc.text

            # Freeze rules -> subsequent edits return 409
            frz = client.post(
                f"/studio/runs/{rid}/project-rules/freeze",
                json={"reviewer": "架构师", "note": "确认冻结"},
            )
            assert frz.status_code == 200
            assert frz.json()["locked"] is True
            assert frz.json()["rules"]["web_search"] == dict(enabled=False, mode="force", max_keyword=2, limit=1)
            assert client.post(f"/studio/runs/{rid}/project-rules/freeze", json={"reviewer": "B"}).status_code == 409
            assert (
                client.put(
                    f"/studio/runs/{rid}/project-rules",
                    json={"note": "冻结后尝试修改"},
                ).status_code
                == 409
            )
    finally:
        engine.close()


def test_r3_deterministic_ast_csharp_and_git_delivery_gate(tmp_path, monkeypatch):
    # 1. Python AST checks: SQL concat, empty pass, weak/skip tests, strict PEP8
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app/service.py").write_text(
        "import unused_sys\n"
        "def bad_query(conn, code):\n"
        "    return conn.execute(f\"SELECT * FROM items WHERE code = '{code}'\")\n"
        "def todo_stub(x):\n"
        "    pass\n"
        "def bare():\n"
        "\ttry:\n"
        "\t\treturn 1\n"
        "\texcept:\n"
        "\t\treturn 0\n",
        encoding="utf8",
    )
    (tmp_path / "tests/test_weak.py").write_text(
        "import pytest\n"
        "def test_empty():\n"
        "    x = 1\n"
        "def test_skip():\n"
        "    pytest.skip('skip gate')\n"
        "def test_status_only(client):\n"
        "    res = client.get('/items')\n"
        "    assert res.status_code == 200\n"
        "def test_ok_minimal():\n"
        "    assert True\n",
        encoding="utf8",
    )
    pol = project_policy(
        {"target_stack": {"backend": "fastapi"}},
        overrides={
            "detailed_rules": [
                {
                    "rule_id": "PY-PEP8-01",
                    "severity": "error",
                    "title": "strict",
                    "requirement": "req",
                    "correct_example": "a",
                    "wrong_example": "b",
                    "detailed_error_reason": "r",
                    "fix_suggestion": "f",
                }
            ]
        },
    )
    violations = check_files_against_policy(tmp_path, ["app/service.py", "tests/test_weak.py"], pol)
    rules_hit = {v["rule_id"] for v in violations}
    assert {"PY-SEC-SQL-01", "PY-IMPL-01", "PY-PEP8-01", "PY-QA-WEAK-01"} <= rules_hit
    assert any("test_ok_minimal" in v["reason"] for v in violations)

    # Coverage checker detects missing rejection branch in test files
    cov_diags = check_test_matrix_coverage(
        tmp_path,
        ["tests/test_weak.py"],
        {"test_matrix": [{"criterion_id": "TC-1", "lane_id": "WP1", "must_cover_branches": ["rejection"]}]},
        lane_id="WP1",
    )
    assert cov_diags and cov_diags[0]["criterion_id"] == "TC-1"

    # 2. C# 5 enhanced syntax + SmokeTest MessageBox.Show blocker
    (tmp_path / "src").mkdir()
    (tmp_path / "src/SmokeTest.cs").write_text(
        "using static System.Math;\n"
        "public class SmokeTest {\n"
        "    public string Name { get; set; } = \"demo\";\n"
        "    public int Double(int x) => x * 2;\n"
        "    public static int Run() { MessageBox.Show(\"hi\"); return 0; }\n"
        "}\n",
        encoding="utf8",
    )
    win_pol = project_policy({"target_stack": {"backend": "windows-desktop"}})
    cs_violations = check_files_against_policy(tmp_path, ["src/SmokeTest.cs"], win_pol)
    cs_rules = {v["rule_id"] for v in cs_violations}
    assert {"CS5-SYNTAX-01", "CS-SMOKE-01"} <= cs_rules

    # 3. Git delivery feature execution intercepts SQL concat / NotImplementedError before pytest
    monkeypatch.setattr(gd, "DATA", tmp_path / "gd-data")
    key = "fedcba987654"
    gd_repo = tmp_path / "gd-data" / key / "repo"
    gd_repo.mkdir(parents=True)
    box = gd.Sandbox(gd_repo)
    box.initialize()
    (gd_repo / "backend").mkdir()
    (gd_repo / "tests").mkdir()
    (gd_repo / "backend/sample.py").write_text("def query(conn, code):\n    return None\n", encoding="utf8")
    (gd_repo / "tests/test_sample.py").write_text("def test_old():\n    assert True\n", encoding="utf8")
    for tname in ("test_agent_routes", "test_sandbox_flow"):
        (gd_repo / f"tests/{tname}.py").write_text("def test_ok():\n    assert True\n", encoding="utf8")
    box.git("add", ".")
    base_sha = box.commit("init")
    monkeypatch.setattr(gd, "checkout", lambda j: gd.Sandbox(gd_repo))
    responses = iter([
        {"code": "def test_compat_existing():\n    assert True\ndef test_new_behavior():\n    from backend.sample import query\n    assert query(None, 'a') == ('a',)\n"},
        {"edits": [{"path": "backend/sample.py", "before": "    return None", "after": "    return conn.execute(f\"SELECT * FROM t WHERE c = '{code}'\")"}]},
        {"edits": [{"path": "backend/sample.py", "before": "    return conn.execute(f\"SELECT * FROM t WHERE c = '{code}'\")", "after": "    return (code,)"}]},
    ])
    monkeypatch.setattr(gd, "model", lambda *args: next(responses))
    job = {
        "id": key,
        "created": "2026-12-18T00:00:00+00:00",
        "remote": "https://github.com/org/repo",
        "branch": "studio/" + key,
        "base_branch": "main",
        "target_branch": "main",
        "base": base_sha,
        "title": "git policy gate test",
        "nodes": gd.plan(gd.Change(title="git policy gate test", features=[gd.Feature(goal="parameterized query", source="backend/sample.py", test="tests/test_sample.py")])),
        "events": [],
    }
    gd.run(job)
    assert job["status"] == "verified", job["events"][-1]
    assert any(e["action"] == "policy_gate" and e.get("passed") is False for e in job["events"])


def test_sql_whitelist_recovery_classify_and_file_output_extra(tmp_path):
    from backend.studio import recovery
    from backend.studio.codegen.module_coder import FileOutput

    # 1. PY-SEC-SQL-01 allows whitelisted table & constant parameterized WHERE clauses,
    #    while still blocking real dynamic SQL injection & shadowed constants.
    (tmp_path / "app").mkdir(exist_ok=True)
    (tmp_path / "app/safe_and_unsafe.py").write_text(
        "ALLOWED_TABLES = {'warehouses', 'products'}\n"
        "FIXED_TABLE = 'audit_logs'\n"
        "def safe_lookup(conn, table, entity_id):\n"
        "    if table not in {'warehouses', 'products'}:\n"
        "        raise ValueError('bad table')\n"
        "    return conn.execute('SELECT id FROM ' + table + ' WHERE id = ?', (entity_id,))\n"
        "def safe_lookup_const_set(conn, table, entity_id):\n"
        "    if table not in ALLOWED_TABLES:\n"
        "        raise ValueError('bad table')\n"
        "    return conn.execute(f'SELECT id FROM {table} WHERE id = ?', (entity_id,))\n"
        "def safe_where(conn, entity_type, entity_id):\n"
        "    clauses = []\n"
        "    params = []\n"
        "    if entity_type:\n"
        "        clauses.append('entity_type = ?')\n"
        "        params.append(entity_type)\n"
        "    if entity_id:\n"
        "        clauses.append('entity_id = ?')\n"
        "        params.append(entity_id)\n"
        "    where_sql = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''\n"
        "    return conn.execute('SELECT COUNT(*) FROM audit_logs' + where_sql, tuple(params))\n"
        "def unsafe_fstring(conn, code):\n"
        "    return conn.execute(f\"SELECT * FROM items WHERE code = '{code}'\")\n"
        "def unsafe_concat(conn, code):\n"
        "    return conn.execute(\"SELECT * FROM items WHERE code = '\" + code + \"'\")\n"
        "def unsafe_clause(conn, entity_type):\n"
        "    clauses = []\n"
        "    clauses.append(f\"entity_type = '{entity_type}'\")\n"
        "    where_sql = ' WHERE ' + ' AND '.join(clauses)\n"
        "    return conn.execute('SELECT * FROM audit_logs' + where_sql)\n"
        "def unsafe_shadowed(conn, FIXED_TABLE):\n"
        "    return conn.execute('SELECT * FROM ' + FIXED_TABLE)\n",
        encoding="utf8",
    )
    pol = project_policy({"target_stack": {"backend": "fastapi"}})
    violations = [
        v for v in check_files_against_policy(tmp_path, ["app/safe_and_unsafe.py"], pol)
        if v["rule_id"] == "PY-SEC-SQL-01"
    ]
    hit_lines = sorted(v["line"] for v in violations)
    assert hit_lines == [23, 25, 30, 32], violations

    # 2. recovery.classify maps policy violations & CodeOutput errors to ('code', 'DEV')
    assert recovery.classify("app/audit.py:100: PY-SEC-SQL-01 禁止通过字符串拼接") == ("code", "DEV")
    assert recovery.classify("app/orders.py:12: PY-IMPL-01 命中禁止模式") == ("code", "DEV")
    assert recovery.classify("1 validation error for CodeOutput\nfiles.0.summary\n  Extra inputs") == ("code", "DEV")
    assert recovery.classify("生成文件清单不匹配。缺少：['app/a.py']") == ("code", "DEV")

    # 3. FileOutput ignores harmless extra keys like summary/description
    fo = FileOutput.model_validate({"path": "app/a.py", "content": "x = 1\n", "summary": "ok", "description": "demo"})
    assert fo.path == "app/a.py"
    assert fo.content == "x = 1\n"
