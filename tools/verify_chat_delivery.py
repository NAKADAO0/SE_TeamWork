"""Fixed, offline chat verification benchmark. Run with python -m tools.verify_chat_delivery."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.studio.chat_delivery import BENCHMARK_PATH, import_commit, trace_rows
from backend.studio.sandbox import Sandbox

CASES = (
    ("complete", "完整需求链", True),
    ("shared", "多任务共享提交", True),
    ("missing-design", "缺少设计关联", False),
    ("missing-task", "需求无任务", False),
    ("missing-commit", "不可达提交", False),
    ("missing-test", "缺少登记测试", False),
    ("tamper", "测试证据版本不一致", False),
    ("stale", "证据已失效", False),
    ("failed", "验收测试失败", False),
    ("empty", "空需求不能放行", False),
    ("partial", "部分需求未覆盖", False),
    ("import", "非主分支只读导入", True),
    ("unsafe-ref", "非法版本拒绝导入", False),
)


def evaluate(key):
    if key in ("import", "unsafe-ref"):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = Sandbox(root / "trusted repo")
            source.initialize()
            source.git("checkout", "-b", "feature")
            (source.root / "module.py").write_bytes(b"n=1\n")
            head = source.commit("first")
            refs = source.git("show-ref")
            try:
                commit, _, _ = import_commit(source.root, root / "copy",
                                              "feature" if key == "import" else "--help", ["module.py"])
            except ValueError as exc:
                if key == "unsafe-ref" and "版本名" in str(exc):
                    return False, None
                raise
            if refs != source.git("show-ref") or commit != head or source.git("status", "--porcelain"):
                raise RuntimeError("external repository changed")
            return True, None

    spec = dict(requirements=[dict(id="R")], modules=[dict(id="M", requirement_ids=["R"])])
    tasks = [dict(id="T", requirement_ids=["R"], module_ids=["M"])]
    commits = {"T": "candidate"}
    check = dict(check_id="case.R", status="passed", commit="candidate", baseline_digest="frozen")
    report = dict(passed=True, commit_sha="candidate", checks=[check], evidence_id="E",
                  baseline=dict(cases={"R": "test_1"}))
    if key == "shared":
        tasks.append(dict(tasks[0], id="T2"))
        commits["T2"] = "candidate"
    elif key == "missing-design":
        spec["modules"].clear()
    elif key == "missing-task":
        tasks.clear()
    elif key == "missing-commit":
        commits.clear()
    elif key == "missing-test":
        report["checks"].clear()
    elif key == "tamper":
        check["commit"] = "old"
    elif key == "failed":
        check["status"] = "failed"
    elif key == "partial":
        spec["requirements"].append(dict(id="R2"))
    elif key == "empty":
        spec["requirements"].clear()
    execution = dict(status="complete", report=report, options=dict(acceptance_digest="frozen"),
                     plan=dict(tasks=tasks), design={})
    result = trace_rows(spec, execution, "stale" if key == "stale" else "verified", commits)
    return result["releasable"], result["coverage"]


def run(path=BENCHMARK_PATH):
    rows = []
    for key, title, oracle in CASES:
        started = time.monotonic()
        try:
            accepted, coverage = evaluate(key)
            passed = accepted == oracle
        except Exception as exc:
            accepted, coverage, passed = None, None, False
            title += " (" + type(exc).__name__ + ")"
        rows.append(dict(id=key, title=title, passed=passed, accepted=accepted, oracle_passed=oracle,
                         coverage=coverage, duration_ms=round(1000*(time.monotonic()-started), 2)))
    accepted = [row for row in rows if row["accepted"]]
    positives = [row for row in rows if row["oracle_passed"] and row["id"] != "import"]
    count = sum(row["passed"] for row in rows)
    result = dict(suite="chat-delivery-v1", status="passed" if count == len(rows) else "failed",
                  passed=count, total=len(rows), cases=rows,
                  generated_at=datetime.now(timezone.utc).isoformat(),
                  false_green_rate=sum(not r["oracle_passed"] for r in accepted)/len(accepted) if accepted else None,
                  coverage=sum(r["coverage"] or 0 for r in positives)/len(positives))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf8")
    temp.replace(path)
    return result


if __name__ == "__main__":
    report = run()
    print(report["suite"], report["status"], report["passed"], "/", report["total"])
    raise SystemExit(int(report["status"] != "passed"))
