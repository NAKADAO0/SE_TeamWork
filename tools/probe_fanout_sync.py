# -*- coding: utf-8 -*-
"""探针 2：用同步扇出接口 /orchestration-preview 真正生成 L2 泳道。"""
import json

import httpx

BASE = "http://127.0.0.1:8010"
RID = "RUN-f1e8e9285c3c"


def main():
    c = httpx.Client(base_url=BASE, timeout=300)

    r = c.post(f"/studio/runs/{RID}/orchestration-preview", json={"force": True})
    print("同步扇出 HTTP:", r.status_code)
    body = r.text
    try:
        data = r.json()
        fs = (data or {}).get("fanout_state") or {}
        print("completed   =", fs.get("completed"))
        print("fanout_count=", fs.get("fanout_count"))
        print("lanes       =", len(data.get("swimlanes") or []))
        for lane in (data.get("swimlanes") or [])[:10]:
            print("   ", lane.get("id"), (lane.get("title") or "")[:28])
        if not data.get("swimlanes"):
            print("\n原始返回前 500 字：", body[:500])
    except Exception:
        print("返回不是 JSON：", body[:600])


if __name__ == "__main__":
    main()
