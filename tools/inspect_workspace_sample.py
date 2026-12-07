# -*- coding: utf-8 -*-
"""分析仓库内置样例 workspace.json 的真实结构。"""
import io
import json

P = r"_lab3_code\SE_TeamWork-main\examples\xiaohongshu-mvp\workspace.json"
d = json.load(io.open(P, encoding="utf-8"))

print("顶层:", list(d))
print("schema:", json.dumps(d.get("schema"), ensure_ascii=False)[:200])

state = d.get("state") or {}
print("\nstate 字段:")
for k, v in state.items():
    if isinstance(v, (list, dict)):
        print("  {:<24} {} ({} 项)".format(k, type(v).__name__, len(v)))
    else:
        print("  {:<24} {!r}".format(k, str(v)[:40]))

dd = state.get("detailed_design") or {}
print("\nstate.detailed_design 字段:", list(dd) if dd else "（无）")
for k in ["target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios"]:
    v = dd.get(k)
    print("  {:<16} {}".format(k, ("有，%d 项" % len(v)) if v else "缺"))

print("\nevents 条数:", len(d.get("events") or []))
print("plan 字段:", list(d.get("plan") or {}))
