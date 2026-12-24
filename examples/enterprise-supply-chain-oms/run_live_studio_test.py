"""Live end-to-end verification runner for Enterprise Supply Chain & OMS on SE Studio."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.__main__ import _load_dotenv
from backend.api import create_app
from backend.app.contracts.spec_intake import parse_spec_input
from backend.store import PlanStore
from backend.studio import storage
from backend.studio.adapter import pm_handoff
from backend.studio.execution_api import core_for
from backend.studio.execution_core import ExecutionCore
from backend.studio.flow import compile_flow

HERE = Path(__file__).resolve().parent
VERIFY_ROOT = ROOT / ".local" / "oms-live-verify"


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _db_sizes_mb(state_dir: Path) -> dict[str, float]:
    out: dict[str, float] = {}
    for p in sorted(state_dir.rglob("*.sqlite3")):
        try:
            out[str(p.relative_to(state_dir))] = round(p.stat().st_size / (1024 * 1024), 3)
        except OSError:
            pass
    return out


def _save_report(report: dict) -> Path:
    VERIFY_ROOT.mkdir(parents=True, exist_ok=True)
    out = VERIFY_ROOT / "latest-report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reuse-plan-db", type=Path, default=None, help="Reuse a previously generated real LLM plan from sqlite3")
    args = parser.parse_args()

    started_at = time.time()
    _load_dotenv(ROOT / ".env")
    os.environ["STUDIO_CHAT_SANDBOX"] = "1"
    os.environ["STUDIO_CHAT_MODE"] = "1"

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_dir = VERIFY_ROOT / f"run-{stamp}"
    state_dir = run_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "studio.sqlite3"

    spec_md = (HERE / "design-spec.md").read_text(encoding="utf-8")
    design = json.loads((HERE / "detailed-design.json").read_text(encoding="utf-8"))

    report: dict = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(run_dir),
        "db_path": str(db_path),
        "stages": {},
    }

    try:
        # Stage A: Spec parsing & project rules synthesis
        _log("Stage A: 解析 design-spec.md 并初始化独立沙盒...")
        parsed_issues, spec_obj, _ = parse_spec_input({"text": spec_md})
        report["stages"]["spec_intake"] = {
            "passed": not parsed_issues.get("errors"),
            "errors": parsed_issues.get("errors") or [],
            "warnings": parsed_issues.get("warnings") or [],
            "requirements_count": len(spec_obj.get("requirements") or []),
            "modules_count": len(spec_obj.get("modules") or []),
            "design_items_count": len(spec_obj.get("design_items") or []),
        }
        if parsed_issues.get("errors"):
            _log(f"Stage A 失败：{parsed_issues['errors']}")
            report["overall"] = "spec_parse_failed"
            _save_report(report)
            return 1

        app = create_app(db_path)
        with TestClient(app, raise_server_exceptions=False) as client:
            store = PlanStore(db_path)
            store.initialize()
            storage.initialize(store)

            created = storage.create(store, spec_md, "spec", spec_obj)
            rid = created["id"]
            report["run_id"] = rid
            storage.change(
                store,
                rid,
                "design.imported",
                mutate=lambda s: s.update(
                    detailed_design=design,
                    imported_design=True,
                    stages={"product": {"confirmed": True}},
                    status="ready",
                    stage="planning",
                ),
            )
            _log(f"已创建独立运行 {rid}")

            rules_resp = client.get(f"/studio/runs/{rid}/project-rules")
            rules_resp.raise_for_status()
            initial_rules = rules_resp.json()["rules"]
            report["stages"]["initial_project_rules"] = {
                "digest": initial_rules["digest"],
                "detailed_rules_count": len(initial_rules.get("detailed_rules") or []),
                "domain_invariants": [i["invariant_id"] for i in initial_rules.get("domain_invariants") or []],
                "test_matrix_count": len(initial_rules.get("test_matrix") or []),
            }
            _log(
                f"规则中心已合成：{len(initial_rules['detailed_rules'])} 条编码/安全规则、"
                f"{len(initial_rules['domain_invariants'])} 条业务不变量、"
                f"{len(initial_rules['test_matrix'])} 条测试矩阵项"
            )

            # Stage B: Live PM planning with forced project_rules handoff (or reuse existing real plan)
            t_plan = time.time()
            if args.reuse_plan_db and args.reuse_plan_db.is_file():
                _log(f"Stage B: 复用已有真实 LLM 规划数据库：{args.reuse_plan_db}")
                with sqlite3.connect(args.reuse_plan_db) as src_conn:
                    row = src_conn.execute("SELECT plan_id, revision, document FROM revisions ORDER BY rowid DESC LIMIT 1").fetchone()
                if not row:
                    raise RuntimeError("指定的 sqlite3 中未找到 plan revision")
                pid, rev, plan_json = row
                plan_doc = json.loads(plan_json)
                plan_ref = {"plan_id": pid, "revision": rev}
                with store.connect() as dst_conn:
                    dst_conn.execute("INSERT OR IGNORE INTO plans VALUES (?,?)", (pid, rev))
                    dst_conn.execute("INSERT OR REPLACE INTO revisions VALUES (?,?,?)", (pid, rev, plan_json))
                    dst_conn.commit()
                val_res = {"errors": [], "warnings": [], "reused_from": str(args.reuse_plan_db)}
                comp_res = {"compiled": True, "reused_from": str(args.reuse_plan_db)}
                plan_elapsed = round(time.time() - t_plan, 2)
            else:
                _log("Stage B: 调用真实 LLM 进行 PM 任务规划（携带 project_rules）...")
                spec_res = client.post("/specs", json={"text": spec_md})
                spec_res.raise_for_status()
                spec_body = spec_res.json()
                sid = quote(spec_body["spec_id"], safe="")
                conf_res = client.post(f"/specs/{sid}/confirm", json={"expected_version": spec_body["version"]})
                conf_res.raise_for_status()
                spec_ref = conf_res.json()["spec_ref"]

                state_now = storage.read(store, rid)
                handoff = pm_handoff(state_now)
                assert "project_rules" in handoff, "pm_handoff 缺失 project_rules"

                job_res = client.post(
                    "/planning-jobs",
                    json={"spec_ref": spec_ref, "mode": "live_llm", "proposal_handoff": handoff},
                )
                job_res.raise_for_status()
                job_id = job_res.json()["job_id"]
                plan_job = client.get(f"/planning-jobs/{job_id}").json()
                plan_elapsed = round(time.time() - t_plan, 2)

                if plan_job.get("status") != "succeeded":
                    _log(f"Stage B 失败（耗时 {plan_elapsed}s）：{json.dumps(plan_job, ensure_ascii=False)[:1000]}")
                    report["stages"]["planning"] = {
                        "passed": False,
                        "elapsed_sec": plan_elapsed,
                        "job": plan_job,
                    }
                    report["overall"] = "planning_failed"
                    _save_report(report)
                    return 2

                plan_ref = plan_job["plan_ref"]
                pid, rev = plan_ref["plan_id"], plan_ref["revision"]
                plan_doc = client.get(f"/plans/{quote(pid, safe='')}", params={"revision": rev}).json()["plan"]
                val_res = client.post(f"/plans/{quote(pid, safe='')}/validate", json={"revision": rev}).json()
                comp_res = client.post(f"/plans/{quote(pid, safe='')}/compile", json={"revision": rev}).json()
                client.post(
                    f"/plans/{quote(pid, safe='')}/confirm",
                    json={"revision": rev, "execution_plan_id": comp_res["execution_plan_id"]},
                ).raise_for_status()

            storage.change(
                store,
                rid,
                "plan.ready",
                mutate=lambda s: s.update(
                    plan_ref=plan_ref,
                    validation=val_res,
                    execution=comp_res,
                    stage="confirmation",
                    status="complete",
                ),
            )

            # Freeze rules before execution
            frz_res = client.post(
                f"/studio/runs/{rid}/project-rules/freeze",
                json={"reviewer": "OMS-Live-Validator", "note": "大型 OMS 实测执行前冻结全部规则"},
            )
            frz_res.raise_for_status()
            frozen_rules = frz_res.json()["rules"]

            engine = ExecutionCore(state_dir)
            try:
                deps = engine.validate(design, plan_doc)
                flow_doc = compile_flow(
                    plan_doc,
                    design,
                    {"project_policy_digest": frozen_rules["digest"], "parallelism": 4, "qa_budget": 1},
                    {},
                )
                report["stages"]["planning"] = {
                    "passed": True,
                    "elapsed_sec": plan_elapsed,
                    "plan_ref": plan_ref,
                    "tasks_count": len(plan_doc.get("tasks") or []),
                    "workstreams_count": len(plan_doc.get("workstreams") or []),
                    "workstreams": [
                        {
                            "id": w["id"],
                            "title": w.get("title"),
                            "layer": w.get("layer"),
                            "tasks": w.get("task_ids"),
                            "deps": sorted(deps.get(w["id"], set())),
                            "tier": (frozen_rules.get("acceptance_policies") or {}).get(w["id"], {}).get("tier"),
                        }
                        for w in plan_doc.get("workstreams") or []
                    ],
                    "validation_errors": val_res.get("errors") or [],
                    "frozen_rules_digest": frozen_rules["digest"],
                }
                _log(
                    f"Stage B 完成（{plan_elapsed}s）：{len(plan_doc['workstreams'])} 个泳道 / "
                    f"{len(plan_doc['tasks'])} 个任务，规则已冻结 digest={frozen_rules['digest'][:12]}"
                )

                # Stage C: Real multi-lane execution with AST policy gate + Git worktree + pytest + smoke
                _log("Stage C: 启动真实多泳道代码生成、AST 门禁、Git Worktree 合并与集成测试...")
                t_exec = time.time()
                options = {
                    "recovery": True,
                    "project_policy": frozen_rules,
                    "project_policy_digest": frozen_rules["digest"],
                    "flow": flow_doc,
                    "max_retries": 2,
                    "parallelism": 4,
                    "timeout": 90,
                    "qa_budget": 1,
                }
                result = engine.execute(rid, design, plan_doc, options)
                exec_elapsed = round(time.time() - t_exec, 2)

                lanes_summary = {}
                for lid, ldata in (result.get("lanes") or {}).items():
                    ts = ldata.get("test_summary") or next(
                        (t["test_summary"] for t in ldata.get("tasks", []) if t.get("test_summary")), {})
                    lanes_summary[lid] = {
                        "status": ldata.get("status"),
                        "retries": max((t.get("retry", {}).get("count", 0) for t in ldata.get("tasks") or []), default=0),
                        "exit_code": ts.get("exit_code"),
                        "passed": ts.get("passed"),
                        "failed": ts.get("failed"),
                        "coverage": ts.get("coverage"),
                        "policy_violations": ts.get("policy_violations") or [],
                        "coverage_diagnostics": ts.get("coverage_diagnostics") or [],
                        "stderr_tail": (ts.get("stderr") or "")[-800:],
                        "error": ldata.get("error") or "",
                    }

                ws_dir = engine.directory_for(rid)
                generated_files = sorted(
                    str(p.relative_to(ws_dir)).replace("\\", "/")
                    for p in ws_dir.rglob("*")
                    if p.is_file() and ".git" not in p.parts and ".worktrees" not in p.parts and "__pycache__" not in p.parts
                ) if ws_dir.exists() else []

                final_report = result.get("report") or {}
                summary = final_report.get("test_summary") or {}
                report["stages"]["execution"] = {
                    "status": result.get("status"),
                    "elapsed_sec": exec_elapsed,
                    "lanes": lanes_summary,
                    "integration_report": {
                        "passed": final_report.get("passed"),
                        "exit_code": summary.get("exit_code"),
                        "tests_passed": summary.get("passed"),
                        "coverage": summary.get("coverage"),
                        "acceptance_digest": final_report.get("acceptance_digest"),
                        "smoke_scenarios": final_report.get("smoke_scenarios") or [],
                        "stderr_tail": (summary.get("stderr") or "")[-1200:],
                    },
                    "generated_files": generated_files,
                    "waiting": result.get("waiting") or {},
                    "db_sizes_mb": _db_sizes_mb(state_dir),
                }
                report["overall"] = result.get("status")
                _log(f"Stage C 结束（{exec_elapsed}s）：status={result.get('status')}，生成文件={len(generated_files)}")
            finally:
                engine.close()

    except Exception as exc:
        import traceback
        report["overall"] = "exception"
        report["exception"] = traceback.format_exc()[-3000:]
        _log(f"运行异常：{exc}")
    finally:
        report["total_elapsed_sec"] = round(time.time() - started_at, 2)
        saved = _save_report(report)
        _log(f"完整报告已写入：{saved}")

    return 0 if report.get("overall") == "complete" else 3


if __name__ == "__main__":
    raise SystemExit(main())
