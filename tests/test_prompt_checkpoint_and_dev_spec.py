"""Tests for bounded WP4 prompts, checkpoint/snapshot compression, and PROJECT_DEV_SPEC policy/reflector integration."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.studio.codegen.context_retriever import (
    compact_design_for_task,
    extract_csharp_signatures,
    retrieve,
    retrieve_scoped_signatures,
)
from backend.studio.codegen.module_coder import messages, regenerate_files
from backend.studio.codegen.policy import (
    check_files_against_policy,
    compact_policy_for_prompt,
    project_policy,
    render_project_dev_spec_markdown,
)
from backend.studio.codegen.reflector import reflect
from backend.studio.execution_core import ExecutionCore, _compact_interrupt_lanes
from backend.studio.sandbox import Sandbox
from backend.studio.storage import compact_studio_events, load_xiaohongshu_sample, read
from backend.store import PlanStore


def _large_windows_design_and_files(root: Path):
    modules = ["Oms", "Pms", "Wms", "Crm", "Fms", "Tms", "Fba", "Bi", "Iam", "Core"]
    layout = [{"path": "src/Contracts.cs", "role": "contract"}]
    api_contracts = []
    db_ddl = []
    smoke_scenarios = []

    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "Contracts.cs").write_text(
        "namespace StudioApp\n{\n"
        "    public class ApiResponse<T> { public int Code { get; set; } public string Error { get; set; } public T Data { get; set; } }\n"
        "    public class RequestContext { public string TraceId { get; set; } public string IdempotencyKey { get; set; } }\n"
        "}\n",
        encoding="utf-8",
    )
    for mod in modules:
        mod_dir = root / "src" / mod
        mod_dir.mkdir(parents=True, exist_ok=True)
        rel = f"src/{mod}/{mod}Service.cs"
        layout.append({"path": rel, "role": "backend", "description": f"{mod} 核心业务模块 " + ("X" * 300)})
        body_methods = "\n".join(
            f"        public ApiResponse<long> Execute{mod}{i}(string code, RequestContext ctx)\n"
            "        {\n"
            + ("            int x = 1;\n" * 18)
            + "            return new ApiResponse<long>();\n"
            "        }\n"
            for i in range(6)
        )
        (root / rel).write_text(
            "namespace StudioApp\n{\n"
            f"    public class {mod}Service\n"
            "    {\n"
            f"{body_methods}"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        for j in range(4):
            api_contracts.append({
                "name": f"{mod}Action{j}",
                "path": f"/api/{mod.lower()}/action-{j}",
                "summary": f"{mod} 接口契约细节 " + ("Y" * 260),
            })
            db_ddl.append({
                "table": f"{mod.lower()}_records_{j}",
                "ddl": f"CREATE TABLE {mod.lower()}_records_{j} (id INTEGER PRIMARY KEY, detail TEXT); " + ("-- col\n" * 20),
            })
        smoke_scenarios.append({
            "name": f"{mod.lower()}_flow",
            "steps": [{"path": f"/api/{mod.lower()}/action-0", "description": f"{mod} 端到端闭环 " + ("Z" * 160)}],
        })

    design = {
        "name": "ERP 桌面全链路系统",
        "target_stack": {"backend": "windows-desktop"},
        "ui_acceptance": {"layout": "WPF/WinForms 规则 " + ("U" * 2500)},
        "repo_layout": layout,
        "api_contracts": api_contracts,
        "db_ddl": db_ddl,
        "smoke_scenarios": smoke_scenarios,
    }
    return design, [item["path"] for item in layout]


def test_prompt_shrinks_dramatically_on_large_windows_design(tmp_path):
    design, scope_paths = _large_windows_design_and_files(tmp_path)
    raw_design_len = len(json.dumps(design, ensure_ascii=False))
    assert raw_design_len > 30000

    task = {
        "id": "T-OMS-01",
        "title": "实现 OMS 订单同步服务",
        "allowed_files": ["src/Oms/OmsService.cs"],
        "target_files": ["src/Oms/OmsService.cs"],
    }
    compacted = compact_design_for_task(design, task, ["src/Oms/OmsService.cs"])
    compacted_len = len(json.dumps(compacted, ensure_ascii=False))
    assert compacted_len < raw_design_len * 0.45
    assert any("OmsAction" in json.dumps(a) for a in compacted["api_contracts"])
    assert isinstance(compacted["ui_acceptance"], str)

    sigs = retrieve_scoped_signatures(tmp_path, scope_paths, ["src/Oms/OmsService.cs"], max_chars=8000)
    assert len(sigs) <= 8000
    assert "class ApiResponse<T>" in sigs
    assert "class OmsService" in sigs

    pol = project_policy(design, {"tasks": [task]})
    ctx = retrieve(tmp_path, scope_paths, token_budget=4000, priority_paths=["src/Oms/OmsService.cs", "src/Contracts.cs"])
    ctx["available_signatures"] = sigs
    ctx["project_policy"] = pol

    full_baseline = len(json.dumps(dict(task=task, context={"raw_sigs_pad": "S" * 40000}, design=design, constraints=[]), ensure_ascii=False))
    msgs = messages(task, ctx, [], design)
    assert len(msgs[1]["content"]) < full_baseline * 0.45


def test_regenerate_files_compacts_generated_in_package_above_budget():
    files_map = {
        "src/Designer.cs": "namespace StudioApp { partial class MainForm { private object btnSave; } }",
        "src/BigA.cs": "namespace StudioApp {\n  public class BigA {\n    public int Run() {\n" + ("      int x = 1;\n" * 650) + "      return 1;\n    }\n  }\n}\n",
        "src/Final.cs": "namespace StudioApp { public class Final {} }",
    }
    seen_payloads = []

    class RecordingProvider:
        def complete(self, conversation, **kwargs):
            payload = json.loads(conversation[1]["content"])
            seen_payloads.append(payload)
            target = payload["task"]["allowed_files"][0]
            return json.dumps({"files": [{"path": target, "content": files_map[target]}], "summary": "ok"})

    task = {"id": "T-BIG", "allowed_files": list(files_map.keys())}
    design = {"target_stack": {"backend": "windows-desktop"}, "repo_layout": []}
    out = regenerate_files(task, {}, [], design, None, RecordingProvider(), lambda _: None)
    assert len(out["files"]) == 3
    last_pkg = seen_payloads[-1]["context"]["generated_in_package"]
    assert [x["path"] for x in last_pkg] == ["src/Designer.cs", "src/BigA.cs"]
    assert "public int Run()" in last_pkg[1]["content"]
    assert len(last_pkg[1]["content"]) < 600


def test_lane_result_and_checkpoint_compaction_bound_sqlite_size(tmp_path):
    core = ExecutionCore(tmp_path / "state")
    try:
        sb = Sandbox(tmp_path / "ws")
        big_lines = [f"line_{i}" for i in range(400)]
        tasks = [{"id": f"T-{i}", "title": f"Task {i}", "target_files": [f"src/Mod{i}.cs"]} for i in range(8)]
        result = {
            "lane": {"id": "WP4", "title": "Large WP4", "layer": 1, "tasks": tasks},
            "status": "passed",
            "retry_count": 0,
            "max_retries": 2,
            "test_summary": {"exit_code": 0, "passed": 1, "checks": {}},
            "files_diff": [{"file_path": f"src/Mod{i}.cs", "status": "added", "after_lines": big_lines} for i in range(8)],
            "context": {
                "context_files": [{"path": f"src/Mod{i}.cs", "content": "C" * 5000, "token_estimate": 5000} for i in range(4)],
                "available_signatures": "S" * 40000,
                "directory_tree": [f"src/Mod{i}.cs" for i in range(20)],
                "token_estimate": 4000,
                "token_budget": 4000,
            },
            "prompt_preview": [{"role": "system", "content": "P" * 10000}, {"role": "user", "content": "U" * 80000}],
        }
        lane_out = core._lane_result(result, sb)
        serialized = json.dumps(lane_out, ensure_ascii=False)
        assert len(serialized) < 60000
        assert len(lane_out["tasks"][0]["files_diff"]) == 1
        assert lane_out["tasks"][0]["files_diff"][0]["truncated"] is True
        assert "content" not in lane_out["tasks"][0]["context"]["context_files"][0]
        assert lane_out["tasks"][0]["context"]["available_signatures_chars"] == 40000

        compact_lanes = _compact_interrupt_lanes({"WP4": lane_out})
        assert compact_lanes["WP4"]["task_ids"] == [f"T-{i}" for i in range(8)]

        with core.connection:
            for i in range(15):
                core.connection.execute(
                    "INSERT INTO checkpoints VALUES (?, '', ?, NULL, ?, '{}', X'7B7D')",
                    ("execution:RUN-COMPACT", f"ckpt-{i:04d}", "blob"),
                )
                core.connection.execute(
                    "INSERT INTO writes(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) VALUES (?, '', ?, 'task-1', 0, 'lanes', 'msgpack', X'01')",
                    ("execution:RUN-COMPACT", f"ckpt-{i:04d}"),
                )
        stats = core.compact_checkpoints("RUN-COMPACT", keep_latest=5)
        assert stats["deleted_checkpoints"] == 10
        assert stats["deleted_writes"] == 10
        remaining = core.connection.execute(
            "SELECT COUNT(*) FROM checkpoints WHERE thread_id=?",
            ("execution:RUN-COMPACT",),
        ).fetchone()[0]
        assert remaining == 5
    finally:
        core.close()


def test_storage_snapshot_transparent_compression_and_legacy_compat(tmp_path):
    db_file = tmp_path / "studio.sqlite3"
    store = PlanStore(db_file)
    store.initialize()
    from backend.workflow import initialize as workflow_initialize
    from backend.studio import storage as db

    workflow_initialize(store)
    db.initialize(store)
    loaded = load_xiaohongshu_sample(store)
    rid = loaded["id"]

    with sqlite3.connect(db_file) as conn:
        raw_snap = conn.execute(
            "SELECT snapshot FROM studio_events WHERE run_id=? ORDER BY sequence LIMIT 1",
            (rid,),
        ).fetchone()[0]
        assert raw_snap.startswith("zjson:")
        # Insert a legacy plain JSON row at sequence 999 to confirm backward compatibility
        conn.execute(
            "INSERT INTO studio_events VALUES (?, 999, ?, ?)",
            (rid, json.dumps({"sequence": 999}), json.dumps({"id": rid, "sequence": 999, "stages": {}, "artifacts": [], "executions": [], "pad": "L" * 1500})),
        )

    restored_compressed = read(store, rid, sequence=1)
    assert restored_compressed["id"] == rid
    restored_legacy = read(store, rid, sequence=999)
    assert restored_legacy["sequence"] == 999

    maint = compact_studio_events(store)
    assert maint["converted"] == 1
    assert read(store, rid, sequence=999)["pad"] == "L" * 1500


def test_project_dev_spec_policy_checks_and_reflector_integration(tmp_path):
    win_design = {
        "name": "跨境电商桌面端",
        "target_stack": {"backend": "windows-desktop"},
        "db_ddl": [{"table": "oms_channel_orders"}, {"table": "audit_logs"}],
        "api_contracts": [{"path": "/api/oms/sync"}],
        "smoke_scenarios": [
            {"name": "oms_sync_idempotency", "steps": [{"path": "/api/oms/sync", "description": "重复单号返回 409"}]},
        ],
    }
    win_pol = project_policy(win_design, {"tasks": [{"id": "T1", "title": "OMS同步"}]})
    assert win_pol["schema_version"] == "se-project-dev-spec/1.0"
    assert any(r["rule_id"] == "CS5-SYNTAX-01" for r in win_pol["detailed_rules"])
    assert any(m["criterion_id"] == "SCEN-01" for m in win_pol["test_matrix"])
    md = render_project_dev_spec_markdown(win_pol)
    assert "CS5-SYNTAX-01" in md and "错误详细原因" in md

    py_design = {
        "name": "Python FastAPI 服务",
        "target_stack": {"backend": "fastapi"},
        "db_ddl": [{"table": "orders"}],
        "api_contracts": [{"path": "/orders"}],
        "smoke_scenarios": [],
    }
    py_pol = project_policy(py_design, {"tasks": [{"id": "T-API", "title": "订单接口", "acceptance": ["返回 201"]}]})
    assert any(r["rule_id"] == "PY-PEP8-01" for r in py_pol["detailed_rules"])
    assert not any(r["rule_id"] == "CS5-SYNTAX-01" for r in py_pol["detailed_rules"])

    # Scan dirty C# 5 file and clean C# 5 file
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    bad_cs = tmp_path / "src" / "Bad.cs"
    bad_cs.write_text(
        "// comment $ should ignore $\"fake\"\n"
        "public class Bad {\n"
        "    public string Name(User u) => $\"hi {u?.Title}\";\n"
        "}\n",
        encoding="utf-8",
    )
    good_cs = tmp_path / "src" / "Good.cs"
    good_cs.write_text(
        "public class Good {\n"
        "    public string Name(User u) { return string.Format(\"hi {0}\", u != null ? u.Title : \"\"); }\n"
        "}\n",
        encoding="utf-8",
    )
    bad_v = check_files_against_policy(tmp_path, ["src/Bad.cs"], win_pol)
    good_v = check_files_against_policy(tmp_path, ["src/Good.cs"], win_pol)
    assert bad_v and bad_v[0]["rule_id"] == "CS5-SYNTAX-01"
    assert bad_v[0]["detailed_error_reason"] and bad_v[0]["correct_example"] and bad_v[0]["wrong_example"]
    assert good_v == []

    # Reflector combines policy_violations + compiler errors + smoke failure case
    refl = reflect(
        {
            "exit_code": 1,
            "stdout": "[SCEN-01] expected 409 CONFLICT but got 200",
            "stderr": r"src\Bad.cs(3,34): error CS1056: Unexpected character '$'",
            "policy_violations": bad_v,
        },
        [],
        project_policy=win_pol,
    )
    rules_hit = {d["rule"] for d in refl["diagnostics"]}
    assert {"CS5-SYNTAX-01", "CS1056", "SCEN-01"}.issubset(rules_hit)
    cs_diag = next(d for d in refl["diagnostics"] if d["rule"] == "CS1056")
    assert cs_diag["detailed_error_reason"] and cs_diag["correct_example"]
    scen_diag = next(d for d in refl["diagnostics"] if d["rule"] == "SCEN-01")
    assert scen_diag["detailed_error_reason"] and scen_diag["wrong_behaviors"]
