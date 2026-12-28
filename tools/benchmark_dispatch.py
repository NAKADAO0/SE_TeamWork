"""Offline A/B with real LangGraph, Git, pytest and HTTP. Run from repository root."""
import argparse
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import monotonic, sleep
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_execution_core import blueprint, FakeModel
from backend.studio.execution_core import ExecutionCore


def scenario():
    design, plan = blueprint()
    for num, name, dep in [(3, "price", "T0"), (4, "total", "T3")]:
        path, test = f"app/{name}.py", f"tests/test_{name}.py"
        design["repo_layout"].extend([dict(path=path, role="backend"), dict(path=test, role="test")])
        plan["tasks"].append(dict(id=f"T{num}", target_files=[path], test_files=[test],
                                  depends_on=[dict(task_id=dep)]))
        plan["workstreams"].append(dict(id=f"WP{num}", layer=num - 2, task_ids=[f"T{num}"]))
    return design, plan


class Model(FakeModel):
    sources = {
        "app/price.py": "def price(): return 7\n",
        "app/total.py": "from app.price import price\ndef total(): return price() * 2\n",
        "tests/test_price.py": "from app.price import price\ndef test_price(): assert price() == 7\n",
        "tests/test_total.py": "from app.total import total\ndef test_total(): assert total() == 14\n",
    }

    def __init__(self, scale):
        super().__init__()
        self.scale = scale
        self.calls = []

    def complete(self, messages):
        task = json.loads(messages[1]["content"])["task"]
        key = task["id"]
        self.calls.append(key)
        sleep(self.scale * {"WP1": 10, "WP3": 0.2, "WP4": 6}.get(key, 0))
        if key in ("WP3", "WP4"):
            return json.dumps(dict(files=[dict(path=p, content=self.sources[p])
                                          for p in task["allowed_files"]], summary="fixture"))
        return super().complete(messages)


def run(dynamic, scale):
    model = Model(scale)
    with tempfile.TemporaryDirectory() as tmp, closing(ExecutionCore(Path(tmp) / ".local", model)) as core:
        design, plan = scenario()
        start = monotonic()
        state = core.execute("BENCH", design, plan, dict(dynamic_dispatch=dynamic, parallelism=2))
        elapsed = monotonic() - start
        if state["status"] != "complete":
            raise RuntimeError([(k, v["status"], str(v.get("tasks"))[-800:]) for k,v in state["lanes"].items()])
        passed = state["report"]["test_summary"]["passed"]
        assert passed == 3 and all(l["status"] == "merged" for l in state["lanes"].values())
        with core.db() as db:
            events = [json.loads(r[0]) for r in db.execute(
                "SELECT body FROM execution_events WHERE type='execution.timing' ORDER BY seq")]
        workers = [e["lane"] for e in events if e["node"] == "module_sandbox_worker"]
        assert sorted(workers) == ["WP1", "WP2", "WP3", "WP4"]
        return dict(mode="dynamic" if dynamic else "batch", seconds=round(elapsed, 3),
                    tests=passed, calls=len(model.calls), finished=workers, lanes=state["timing"]["lanes"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args()
    samples = {True: [], False: []}
    for i in range(args.rounds):
        for mode in (bool(i % 2), not bool(i % 2)):
            result = run(mode, args.scale)
            print(json.dumps(result), flush=True)
            samples[mode].append(result["seconds"])
    a, b = median(samples[False]), median(samples[True])
    print(json.dumps(dict(batch_median=a, dynamic_median=b, reduction_pct=round(100*(1-b/a), 2))))
