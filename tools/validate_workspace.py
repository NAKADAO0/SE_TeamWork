# -*- coding: utf-8 -*-
"""Validate a Studio workspace snapshot (examples/.../workspace.json).

This checks the *workspace* shape used by the demo sample, not the upstream
blueprint fixture.  For the blueprint contract use validate_blueprint.py with
docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json instead.

Usage:
    python tools/validate_workspace.py examples/xiaohongshu-mvp/workspace.json
"""
import io
import json
import sys

FIVE = ("target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios")
REQUIRED = ("schema", "state", "plan", "events")


def main(path):
    data = json.load(io.open(path, encoding="utf-8"))
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    check("顶层字段", all(key in data for key in REQUIRED),
          "缺少：" + ", ".join(key for key in REQUIRED if key not in data) if not all(key in data for key in REQUIRED) else "schema/state/plan/events 均存在")
    state = data.get("state") or {}
    design = state.get("detailed_design") or {}
    missing = [key for key in FIVE if not design.get(key)]
    check("detailed_design 五项", not missing, "缺失：" + ", ".join(missing) if missing else "target_stack / repo_layout / api_contracts / db_ddl / smoke_scenarios 均非空")
    plan = data.get("plan") or {}
    document = plan.get("document") or {}
    tasks = document.get("tasks") or []
    workstreams = document.get("workstreams") or []
    check("plan.document 任务", len(tasks) > 0, f"tasks={len(tasks)}")
    check("plan.document 工作包", 4 <= len(workstreams) <= 8, f"workstreams={len(workstreams)}")
    check("事件流", len(data.get("events") or []) > 0, f"events={len(data.get('events') or [])}")
    check("revision", isinstance(plan.get("revision"), int) and plan.get("revision") >= 1, f"revision={plan.get('revision')}")

    print("=" * 68)
    print("workspace 校验：" + str(path))
    print("=" * 68)
    for name, ok, detail in checks:
        print(f"{name:<24} {'PASS' if ok else 'FAIL'}   {detail}")
    print("-" * 68)
    failed = [item for item in checks if not item[1]]
    print(f"合计 {len(checks)} 项：通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python tools/validate_workspace.py <workspace.json>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
