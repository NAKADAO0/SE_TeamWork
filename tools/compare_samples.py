# -*- coding: utf-8 -*-
"""对比仓库内置样例与新版蓝图 fixture 的字段完整度。"""
import io
import json
import os

REPO_SAMPLE = r"_lab3_code\SE_TeamWork-main\examples\xiaohongshu-mvp\workspace.json"
NEW_SAMPLE = r"_lab3_deliverables\examples\xiaohongshu-mvp\workspace.json"
FIXTURE = r"C:\Users\32665\xwechat_files\wxid_h1utgc9c3yon22_de03\msg\file\2026-12\xiaohongshu-mvp-blueprint.fixture(1).json"

NEED = ["target_stack", "repo_layout", "api_contracts", "db_ddl", "smoke_scenarios"]


def describe(label, path):
    if not os.path.exists(path):
        print("{:<12} 文件不存在: {}".format(label, path))
        return
    d = json.load(io.open(path, encoding="utf-8"))
    dd = d.get("detailed_design") or {}
    print("{:<12} 顶层 {}".format(label, list(d)))
    print("             detailed_design 字段 {}".format(list(dd)))
    for k in NEED:
        v = dd.get(k)
        if isinstance(v, (list, dict)):
            print("               {:<16} 有，{} 项".format(k, len(v)))
        else:
            print("               {:<16} {}".format(k, "有" if v else "缺"))
    print()


describe("仓库样例", REPO_SAMPLE)
describe("我的新版", NEW_SAMPLE)
describe("上游 fixture", FIXTURE)
