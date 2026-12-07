# -*- coding: utf-8 -*-
"""修复内置演示样例：把新版执行蓝图字段合并进 state.detailed_design。

背景
----
examples/xiaohongshu-mvp/workspace.json 是早期生成的运行快照，
state.detailed_design 只有 7 个展示字段，缺少执行引擎必需的
target_stack / repo_layout / api_contracts / db_ddl / smoke_scenarios，
导致「解析详细设计文档并动态扇出」直接报：
    LangGraph 扇出失败：detailed_design.target_stack 缺失

做法
----
只**新增**这 5 个字段，其余字段、events、plan、state 一律不动，
保证样例原有的阶段状态与计划引用保持自洽。
"""
import io
import json
import shutil

REPO_SAMPLE = r"_lab3_code\SE_TeamWork-main\examples\xiaohongshu-mvp\workspace.json"
FIXTURE = r"C:\Users\32665\xwechat_files\wxid_h1utgc9c3yon22_de03\msg\file\2026-12\xiaohongshu-mvp-blueprint.fixture(1).json"

BLUEPRINT_FIELDS = ["target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios"]


def main():
    workspace = json.load(io.open(REPO_SAMPLE, encoding="utf-8"))
    fixture = json.load(io.open(FIXTURE, encoding="utf-8"))

    state = workspace.setdefault("state", {})
    dd = state.setdefault("detailed_design", {})
    src = fixture.get("detailed_design") or {}

    added, skipped = [], []
    for key in BLUEPRINT_FIELDS:
        value = src.get(key)
        if not value:
            skipped.append(key)
            continue
        if dd.get(key):
            skipped.append(key)
            continue
        dd[key] = value
        added.append(key)

    workspace["schema"] = "xiaohongshu-sample-v2"
    workspace["note"] = (
        "v2：补齐执行蓝图字段（target_stack / repo_layout / api_contracts / db_ddl / smoke_scenarios），"
        "使内置样例可被 LangGraph 执行引擎直接消费。其余内容沿用 v1 快照。"
    )

    shutil.copyfile(REPO_SAMPLE, REPO_SAMPLE + ".bak")
    io.open(REPO_SAMPLE, "w", encoding="utf-8").write(
        json.dumps(workspace, ensure_ascii=False, indent=2)
    )

    print("已写入:", REPO_SAMPLE)
    print("新增字段:", added)
    print("跳过字段:", skipped)
    print("新 schema:", workspace["schema"])
    print("\n合并后 detailed_design 字段:")
    for k, v in dd.items():
        print("  {:<18} {}".format(k, ("%d 项" % len(v)) if isinstance(v, (list, dict)) else "有"))


if __name__ == "__main__":
    main()
