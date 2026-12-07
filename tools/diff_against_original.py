# -*- coding: utf-8 -*-
"""对比我改过的文件与 ZIP 原始版本，确认改动范围符合预期。"""
import difflib
import io
import os
import sys

OLD_ROOT = r"_lab3_check_orig\SE_TeamWork-main"
NEW_ROOT = r"_lab3_code\SE_TeamWork-main"

PAIRS = [
    r"frontend\orchestration-flow\src\inspector\AnsiTerminal.jsx",
    r"frontend\orchestration-flow\src\inspector\EngineeringInspector.jsx",
    r"frontend\orchestration-flow\src\inspector\MonacoDiffView.jsx",
    r"frontend\orchestration-flow\src\OrchestrationApp.jsx",
    r"frontend\orchestration-flow\src\styles.css",
    r"frontend\src\studio\executionWorkspace.js",
    r"frontend\src\studio\studio.css",
]


def main():
    total_add = total_rm = 0
    for rel in PAIRS:
        old_path = os.path.join(OLD_ROOT, rel)
        new_path = os.path.join(NEW_ROOT, rel)
        if not os.path.exists(old_path) or not os.path.exists(new_path):
            print("{:<58s} 文件缺失，跳过".format(rel))
            continue
        old = io.open(old_path, encoding="utf-8").read().splitlines()
        new = io.open(new_path, encoding="utf-8").read().splitlines()
        d = list(difflib.unified_diff(old, new, lineterm="", n=0))
        add = sum(1 for x in d if x.startswith("+") and not x.startswith("+++"))
        rm = sum(1 for x in d if x.startswith("-") and not x.startswith("---"))
        hunks = sum(1 for x in d if x.startswith("@@"))
        total_add += add
        total_rm += rm
        flag = "" if (add or rm) else "  (未改动)"
        print("{:<58s} +{:<4d} -{:<4d} 块 {}{}".format(rel, add, rm, hunks, flag))
    print("-" * 84)
    print("合计 +{} -{}".format(total_add, total_rm))
    return 0


if __name__ == "__main__":
    sys.exit(main())
