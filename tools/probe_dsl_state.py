# -*- coding: utf-8 -*-
"""查 DSL 里的 fanout 状态：判断是后端没存，还是前端没刷新。"""
import json

import httpx

BASE = "http://127.0.0.1:8010"
RID = "RUN-f1e8e9285c3c"


def main():
    c = httpx.Client(base_url=BASE, timeout=60)
    r = c.get(f"/studio/runs/{RID}/orchestration-dsl")
    print("HTTP", r.status_code)
    dsl = r.json()
    fs = dsl.get("fanout_state") or {}
    print("fanout_state.completed =", fs.get("completed"))
    print("fanout_state.fanout_count =", fs.get("fanout_count"))
    print("fanout_state.checkpoint_id =", fs.get("checkpoint_id"))
    print("swimlanes =", len(dsl.get("swimlanes") or []))
    for lane in (dsl.get("swimlanes") or [])[:8]:
        print("   ", lane.get("id"), len(lane.get("tasks") or []), "tasks")

    run = c.get(f"/studio/runs/{RID}").json()
    print("\nrun.stage =", run.get("stage"), " status =", run.get("status"))
    print("run.orchestration_layout keys =", list((run.get("orchestration_layout") or {}).keys()))


if __name__ == "__main__":
    main()
