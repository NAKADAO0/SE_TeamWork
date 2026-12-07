# -*- coding: utf-8 -*-
"""新建一个只扇出、不执行的 run，验证 DSL 是否保留 completed=true。"""
import httpx

BASE = "http://127.0.0.1:8010"


def main():
    c = httpx.Client(base_url=BASE, timeout=300)

    rid = c.post("/studio/samples/xiaohongshu/load").json()["id"]
    print("新运行:", rid)

    r = c.post(f"/studio/runs/{rid}/orchestration-preview", json={"force": True})
    print("同步扇出:", r.status_code)
    fs = (r.json() or {}).get("fanout_state") or {}
    print("  返回 completed =", fs.get("completed"), " lanes =", len((r.json() or {}).get("swimlanes") or []))

    d = c.get(f"/studio/runs/{rid}/orchestration-dsl").json()
    fs2 = d.get("fanout_state") or {}
    print("GET DSL: completed =", fs2.get("completed"), " fanout_count =", fs2.get("fanout_count"),
          " swimlanes =", len(d.get("swimlanes") or []))

    print("\n打开这个地址验证 UI：")
    print(f"  http://127.0.0.1:8010/frontend/studio.html?run={rid}")


if __name__ == "__main__":
    main()
