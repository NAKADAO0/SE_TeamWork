# -*- coding: utf-8 -*-
"""校验上游蓝图 fixture 是否满足第三组验收清单第 1 段（1.1–1.7）。

用法：
    python validate_blueprint.py <fixture.json>

输出：每条检查的 PASS/FAIL 与明细，可直接贴进验收报告。
"""
import io
import json
import sys
from collections import defaultdict

FIVE = ["target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios"]
REQ_KEYS = ("id", "requirement_id", "req_id")
MOD_KEYS = ("id", "module_id")
DES_KEYS = ("id", "design_id", "item_id")


def pick(obj, keys, default=""):
    for k in keys:
        if isinstance(obj, dict) and obj.get(k):
            return obj[k]
    return default


def normalize(path):
    return str(path).replace("\\", "/").strip().strip("/")


def main(fixture_path):
    data = json.load(io.open(fixture_path, encoding="utf-8"))
    if isinstance(data, dict) and "state" in data and "plan" in data and "detailed_design" not in data:
        print("检测到 Studio workspace 快照，不是 blueprint fixture。")
        print("请改用：python tools/validate_workspace.py <workspace.json>")
        print("蓝图校验请使用：python tools/validate_blueprint.py docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json")
        return 2
    spec = data.get("spec") or {}
    dd = data.get("detailed_design") or {}
    plan = data.get("plan") or {}

    tasks = plan.get("tasks") or []
    wss = plan.get("workstreams") or []
    layout = dd.get("repo_layout") or []

    rows = []

    def check(code, name, ok, detail=""):
        rows.append((code, name, "PASS" if ok else "FAIL", detail))

    # 1.1 五项非空
    missing = [f for f in FIVE if not dd.get(f)]
    check("1.1", "蓝图五项字段完整", not missing,
          "缺失：" + ", ".join(missing) if missing else "五项均非空")

    # 1.2 repo_layout 字段齐全且路径唯一
    bad_layout = [it for it in layout
                  if not all(it.get(k) for k in ("path", "role", "owner_module", "responsibility"))]
    paths = [normalize(it.get("path")) for it in layout]
    dup = [p for p, c in defaultdict(int, {p: paths.count(p) for p in paths}).items() if c > 1]
    check("1.2", "目录树字段齐全且路径唯一",
          not bad_layout and not dup,
          f"%d 条，缺字段 %d 条，重复路径 %d 个" % (len(layout), len(bad_layout), len(set(dup))))

    # 1.3 api_contracts 字段齐全
    need = ("name", "method", "path", "auth_required", "request_schema", "response_schema", "error_codes")
    bad_api = [a for a in (dd.get("api_contracts") or []) if not all(k in a for k in need)]
    check("1.3", "接口契约字段精确", not bad_api,
          f"{len(dd.get('api_contracts') or [])} 条，字段不全 {len(bad_api)} 条")

    # 1.4 冒烟场景 >=3
    smokes = dd.get("smoke_scenarios") or []
    bad_smoke = [s for s in smokes
                 if not s.get("name") or not s.get("steps")
                 or any(not all(k in st for k in ("method", "path", "expect_status")) for st in s["steps"])]
    check("1.4", "冒烟场景 ≥3 且结构完整", len(smokes) >= 3 and not bad_smoke,
          f"{len(smokes)} 条，结构不全 {len(bad_smoke)} 条")

    # 1.5 任务绑定文件且在目录树内
    # 规则：每个任务必须同时声明 target_files 与 test_files 两个字段（可为空数组）；
    #       implementation/support 类必须有 target_files；
    #       verification/integration 类必须有 test_files；
    #       所有声明路径都必须落在 repo_layout 内。
    layout_set = set(paths)
    no_bind, dangling, missing_key = [], [], []
    for t in tasks:
        tid = t.get("id")
        if "target_files" not in t or "test_files" not in t:
            missing_key.append(tid)
            continue
        tf = t.get("target_files") or []
        xf = t.get("test_files") or []
        kind = (t.get("kind") or "").lower()
        if kind in ("implementation", "support") and not tf:
            no_bind.append(tid)
        if kind in ("verification", "integration") and not xf:
            no_bind.append(tid)
        for p in list(tf) + list(xf):
            if normalize(p) not in layout_set:
                dangling.append((tid, p))
    check("1.5", "任务绑定文件且路径已规划",
          not no_bind and not dangling and not missing_key,
          f"{len(tasks)} 个任务，应绑未绑 {len(no_bind)}，越界路径 {len(dangling)}，缺字段 {len(missing_key)}")

    # 1.6 同层工作包文件互斥
    by_id = {t.get("id"): t for t in tasks}
    layer_files = defaultdict(lambda: defaultdict(set))
    for w in wss:
        lay = w.get("layer")
        for tid in (w.get("task_ids") or []):
            t = by_id.get(tid) or {}
            for p in (t.get("target_files") or []):
                layer_files[lay][w.get("id")].add(normalize(p))
    conflicts = []
    for lay, groups in layer_files.items():
        ids = list(groups)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                inter = groups[ids[i]] & groups[ids[j]]
                if inter:
                    conflicts.append((lay, ids[i], ids[j], sorted(inter)))
    check("1.6", "同层工作包文件互斥", not conflicts,
          f"冲突 {len(conflicts)} 处" if conflicts else "无交集冲突")

    # 1.7 工作包数量与分层
    layers = sorted({w.get("layer") for w in wss})
    check("1.7", "工作包 4–8 个且分层稳定",
          4 <= len(wss) <= 8 and len(layers) >= 3,
          f"{len(wss)} 个工作包，层级 {layers}")

    # 附加：引用闭环
    req_ids = {pick(r, REQ_KEYS) for r in (spec.get("requirements") or [])}
    mod_ids = {pick(m, MOD_KEYS) for m in (spec.get("modules") or [])}
    des_ids = {pick(d, DES_KEYS) for d in (spec.get("design_items") or [])}
    bad_refs = []
    for t in tasks:
        for rid in (t.get("requirement_ids") or []):
            if rid not in req_ids:
                bad_refs.append((t.get("id"), "requirement", rid))
        for mid in (t.get("module_ids") or []):
            if mid not in mod_ids:
                bad_refs.append((t.get("id"), "module", mid))
        for did in (t.get("design_refs") or []):
            if did not in des_ids:
                bad_refs.append((t.get("id"), "design", did))
    check("A1", "需求/模块/设计引用无悬空", not bad_refs,
          f"悬空 {len(bad_refs)} 处" if bad_refs else "全部可解析")

    # 附加：需求覆盖
    covered = set()
    for t in tasks:
        covered |= set(t.get("requirement_ids") or [])
    uncovered = sorted(req_ids - covered)
    check("A2", "每条需求都有任务覆盖", not uncovered,
          "未覆盖：" + ", ".join(uncovered) if uncovered else f"{len(req_ids)} 条需求全覆盖")

    # 输出
    print("=" * 78)
    print("蓝图校验：" + (data.get("name") or fixture_path))
    print("=" * 78)
    print(f"{'编号':<5}{'检查项':<28}{'结果':<7}明细")
    print("-" * 78)
    for code, name, status, detail in rows:
        pad = 28 - sum(2 if ord(c) > 127 else 1 for c in name)
        print(f"{code:<5}{name}{' ' * max(1, pad)}{status:<7}{detail}")
    print("-" * 78)
    fails = [r for r in rows if r[2] == "FAIL"]
    print(f"合计 {len(rows)} 项：通过 {len(rows) - len(fails)}，失败 {len(fails)}")
    if conflicts:
        print("\n文件冲突明细：")
        for lay, a, b, files in conflicts:
            print(f"  layer {lay}: {a} × {b} -> {files}")
    if bad_refs:
        print("\n悬空引用明细：")
        for item in bad_refs[:20]:
            print(f"  {item}")
    return 1 if fails else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python validate_blueprint.py <fixture.json>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
