# -*- coding: utf-8 -*-
"""探针：载入最新小红书样例 → 检查蓝图字段 → 直接调扇出，看真实报错。"""
import httpx

BASE = "http://127.0.0.1:8010"


def main():
    c = httpx.Client(base_url=BASE, timeout=120)

    r = c.post("/studio/samples/xiaohongshu/load")
    print("载入样例:", r.status_code)
    r.raise_for_status()
    rid = r.json()["id"]
    print("新运行:", rid)

    run = c.get(f"/studio/runs/{rid}").json()
    dd = run.get("detailed_design") or {}
    print("\ndetailed_design 字段:", list(dd))
    for k in ["target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios"]:
        v = dd.get(k)
        print("  {:<16} {}".format(k, ("有，%d 项" % len(v)) if v else "缺"))

    print("\nstage =", run.get("stage"), " status =", run.get("status"))

    print("\n调用扇出 …")
    f = c.post(f"/studio/runs/{rid}/orchestration-fanout")
    print("HTTP", f.status_code)
    body = f.text
    print(body[:800])

    if f.status_code == 200:
        dsl = c.get(f"/studio/runs/{rid}/orchestration-dsl").json()
        lanes = dsl.get("swimlanes") or []
        print("\n扇出成功，泳道数:", len(lanes))
        for lane in lanes[:8]:
            print("  ", lane.get("id"), lane.get("title"))


if __name__ == "__main__":
    main()
