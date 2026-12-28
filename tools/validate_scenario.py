"""Validate Project Scenario Input JSON files against the scenario contract.

Examples:
    python tools/validate_scenario.py examples/scenarios/campus-secondhand.json
    python tools/validate_scenario.py examples/scenarios/campus-secondhand.json examples/scenarios/invalid
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.validation import validate_scenario_input  # noqa: E402


def _expand(args: list[str]) -> list[Path]:
    paths: list[Path] = []
    for raw in args:
        path = Path(raw)
        if path.is_dir():
            paths.extend(sorted(path.glob("*.json")))
        else:
            paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("用法: python tools/validate_scenario.py <scenario.json> [...]")
        return 2
    failed = 0
    for path in _expand(args):
        print(f"\n== {path} ==")
        if not path.exists():
            print("  [FAIL] 文件不存在")
            failed += 1
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"  [FAIL] 非法 JSON：{exc}")
            failed += 1
            continue
        issues = validate_scenario_input(document)
        if not issues:
            print("  [PASS] 场景契约校验通过")
            continue
        failed += 1
        for issue in issues:
            print(f"  [{issue.severity.upper()}] {issue.code} @ {issue.field_path}: {issue.message}")
    print(f"\n总计：{'PASS' if failed == 0 else f'FAIL ({failed} 个文件)'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
