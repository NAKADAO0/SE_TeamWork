"""Offline paired smoke benchmark. Uses real worktrees and tests, deterministic model."""
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from backend.studio.execution_core import ExecutionCore
from test_recovery import Reviewed, blueprint


class Model(Reviewed):
    def __init__(self, case):
        super().__init__()
        self.case = case
        self.reviews = 0

    def complete(self, messages):
        if "Code Review Agent" in messages[0]["content"]:
            self.reviews += 1
            return super().complete(messages)
        result = json.loads(super().complete(messages))
        for f in result["files"]:
            if f["path"] == "app/value.py":
                f["content"] = self.case[0]
            if f["path"] == "tests/test_value.py":
                f["content"] = self.case[1]
        return json.dumps(result)


CASES = {
    "votes": ("def votes(items): return items.count('yes')\n",
              "from app.value import votes\ndef test_votes(): assert votes(['yes','no','yes'])==2\n"),
    "todos": ("def pending(items): return [name for name,done in items if not done]\n",
              "from app.value import pending\ndef test_todos(): assert pending([('a',True),('b',False)])==['b']\n")
}


def run(name, i):
    model = Model(CASES[name])
    with tempfile.TemporaryDirectory() as tmp:
        core = ExecutionCore(Path(tmp) / ".local", model)
        start = time.monotonic()
        try:
            state = core.execute(name, *blueprint(), dict(recovery=True,turbo=True,auto_supervise=True))
            from backend.studio.release import local_fastapi_candidate, verify_package_bytes
            candidate = local_fastapi_candidate(core,name,state)
            assert verify_package_bytes(candidate.read_bytes())["commit"] == state["report"]["commit_sha"]
            elapsed = time.monotonic()-start
            with core.db() as db:
                hits = db.execute("SELECT sum(json_extract(body,'$.hits')) FROM execution_events WHERE type='review.metrics'").fetchone()[0]
            report = state.get("report") or {}
            return dict(project=name,run=i,status=state["status"],passed=bool(report.get("passed")),
                        seconds=round(elapsed,2),reviews=model.reviews,hits=hits or 0,
                        decisions=sum(x["kind"]=="decision" for x in state.get("recovery_log",[])),
                        failed_tests=(report.get("test_summary") or {}).get("failed"),commit=report.get("commit_sha"))
        finally:
            core.close()


if __name__ == "__main__":
    rows = []
    for name in CASES:
        for i in range(3):
            row = run(name,i+1)
            print(json.dumps(row),flush=True)
            rows.append(row)
        times = [r["seconds"] for r in rows if r["project"]==name]
        print(name,statistics.median(times),max(times),flush=True)
    sys.exit(int(not all(r["passed"] and r["status"]=="complete" for r in rows)))
