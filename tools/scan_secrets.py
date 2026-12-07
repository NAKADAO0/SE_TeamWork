# -*- coding: utf-8 -*-
"""打包前扫描密钥泄漏。

只扫文本类文件，跳过 node_modules / .git / .local / workspaces / __pycache__ /
dist / build / built（built 是生成产物，已由源码扫描覆盖）。

判定规则刻意收紧：`sk-` 前必须是词边界，避免把 `task-xxx` 当成密钥。
"""
import io
import os
import re
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
SKIP_DIRS = {"node_modules", ".git", ".local", "workspaces", "__pycache__", "dist", "build", "built"}
EXTS = (".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".jsonl", ".md", ".html", ".css",
        ".yml", ".yaml", ".txt", ".ini", ".cfg", ".sh", ".ps1")

PATTERNS = [
    ("OpenAI/DeepSeek 风格", re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9]{16,}")),
    ("AWS Access Key", re.compile(r"(?<![A-Za-z0-9])(AKIA|ASIA)[0-9A-Z]{16}")),
    ("显式赋值", re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']")),
    ("私钥块", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]


def walk(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn.lower().endswith(EXTS):
                yield os.path.join(dirpath, fn)


def main():
    hits = 0
    scanned = 0
    for path in walk(ROOT):
        scanned += 1
        try:
            text = io.open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        for name, pat in PATTERNS:
            for m in pat.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                snippet = m.group(0)[:12] + "…"
                print("[{}] {}:{}  {}".format(name, os.path.relpath(path, ROOT), line_no, snippet))
                hits += 1
    print("-" * 60)
    print("扫描文件 {} 个，命中 {} 处".format(scanned, hits))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
