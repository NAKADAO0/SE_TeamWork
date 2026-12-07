# -*- coding: utf-8 -*-
"""生成可 git apply 的补丁（基于 ZIP 原版与当前改动版逐行对比）。"""
import difflib
import io
import os
import sys

OLD_ROOT = r"_lab3_check_orig\SE_TeamWork-main"
NEW_ROOT = r"_lab3_code\SE_TeamWork-main"
OUT = os.path.join("_lab3_deliverables", "change.patch")

FILES = [
    r"frontend\orchestration-flow\src\inspector\AnsiTerminal.jsx",
    r"frontend\orchestration-flow\src\inspector\EngineeringInspector.jsx",
    r"frontend\orchestration-flow\src\OrchestrationApp.jsx",
    r"frontend\orchestration-flow\src\styles.css",
    r"frontend\src\studio\executionWorkspace.js",
    r"frontend\src\studio\studio.css",
    r"backend\studio\documents.py",
]


def main():
    chunks = []
    total_add = total_del = 0
    for rel in FILES:
        old_lines = io.open(os.path.join(OLD_ROOT, rel), encoding="utf-8").read().splitlines(keepends=True)
        new_lines = io.open(os.path.join(NEW_ROOT, rel), encoding="utf-8").read().splitlines(keepends=True)
        posix = rel.replace("\\", "/")
        diff = list(difflib.unified_diff(
            old_lines, new_lines,
            fromfile="a/" + posix, tofile="b/" + posix,
            n=3,
        ))
        if not diff:
            continue
        add = sum(1 for x in diff if x.startswith("+") and not x.startswith("+++"))
        dele = sum(1 for x in diff if x.startswith("-") and not x.startswith("---"))
        total_add += add
        total_del += dele
        print("{:<58s} +{:<4d} -{:<4d}".format(posix, add, dele))
        for line in diff:
            chunks.append(line if line.endswith("\n") else line + "\n")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    io.open(OUT, "w", encoding="utf-8", newline="").write("".join(chunks))
    print("-" * 78)
    print("合计 +{} -{}，写入 {}".format(total_add, total_del, OUT))
    print("文件大小: {} KB".format(round(os.path.getsize(OUT) / 1024, 1)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
