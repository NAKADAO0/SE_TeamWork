"""Compare two local source trees in fresh interpreters using deterministic model responses."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter, sleep
from contextlib import closing
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def repairs(mode):
    import os
    from contextlib import nullcontext
    from unittest.mock import patch
    from backend.studio import qa_incremental as qa
    from backend.studio.execution_core import ExecutionCore

    ids = ["a", "b", "c", "d"]
    draft = "".join(f"def test_ac_{key}(): assert 1 + 1 == 3\n" for key in ids)
    def transport(cmd, **kwargs):
        sleep(0.4)
        edits = [dict(path="test_qa.py", old="1 + 1 == 3", new="1 + 1 == 2")]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(dict(root_cause="arithmetic", edits=edits)), "")

    def audit(doc, stage, data, provider, subset):
        return dict(rows=[dict(ac_id=a["ac_id"], passed="== 3" not in data["test_qa.py"],
                               evidence="arithmetic") for _, a in subset])

    with TemporaryDirectory() as tmp, closing(ExecutionCore(tmp)) as core:
        session = nullcontext()
        if mode == "p1":
            from backend.studio import model_slots
            session = model_slots.session(core, "test", dict(model_parallelism=2, repair_parallelism=2))
        with (session, patch.dict(os.environ, {"WF_DEBUG_AGENT_ENABLED":"1", "LLM_PROVIDER":"agy"}),
              patch.object(qa.debug_agent, "resolve_agy_bin", return_value="stub"),
              patch.object(qa.debug_agent, "supervised", side_effect=transport) as calls,
              patch.object(qa.gate, "audit", side_effect=audit)):
            start = perf_counter()
            result = qa.review("test_qa.py", draft, {}, [({}, dict(ac_id=k)) for k in ids], None, {},
                              qa.Progress(core,"test","v1"), lambda _: dict(fixtures={}),
                              lambda _: None, lambda _: None, core,"test")
            elapsed = perf_counter() - start
            assert calls.call_count == 4 and result == draft.replace("== 3","== 2")
            return dict(mode=mode, seconds=round(elapsed, 3), calls=4, repaired=4)


def measure(root, mode, scenario_name):
    sys.path[:0] = [str(root), str(root / "tools"), str(root / "tests")]
    if scenario_name == "repairs":
        return repairs(mode)
    from benchmark_dispatch import Model, ExecutionCore, scenario

    class Timed(Model):
        def complete(self, messages):
            task = json.loads(messages[1]["content"])["task"]
            sleep({"WP1": 0.1, "WP3": 3, "WP4": 3}.get(task["id"], 0))
            return super().complete(messages)

    design, plan = scenario()
    if scenario_name == "chain":
        plan["tasks"][1]["test_files"] = plan["tasks"].pop(2)["test_files"]
        plan["workstreams"].pop(2)
        plan["tasks"][2]["depends_on"] = [dict(task_id="T1")]
        plan["workstreams"][2]["layer"] = 2
        plan["workstreams"][3]["layer"] = 3
    opts = dict(dynamic_dispatch=True, parallelism=2)
    if mode == "p1":
        opts.update(early_development=True, model_parallelism=2)
    model = Timed(0)
    with TemporaryDirectory() as tmp, closing(ExecutionCore(Path(tmp)/".local", model)) as core:
        start = perf_counter()
        result = core.execute("BENCH", design, plan, opts)
        duration = perf_counter() - start
        with core.db() as db:
            drafts = list(db.execute("SELECT type,body FROM execution_events WHERE type LIKE 'draft.%' ORDER BY seq"))
        assert result["status"] == "complete", [(k,v["status"]) for k,v in result["lanes"].items()]
        assert all(v["status"] == "merged" for v in result["lanes"].values())
        assert result["report"]["test_summary"]["passed"] == 3
        assert len(model.calls) == len(plan["workstreams"]), (model.calls, drafts)
        return dict(mode=mode, seconds=round(duration, 3), tests=3, calls=len(model.calls),
                    reused=sum(k=="draft.reused" for k,_ in drafts), events=drafts,
                    slots=result.get("model_slots"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--scenario", choices=["chain", "mixed", "repairs"], default="chain")
    parser.add_argument("--mode", choices=["p0", "p1"])
    args = parser.parse_args()
    if args.mode:
        print(json.dumps(measure(args.baseline.resolve() if args.mode == "p0" else ROOT, args.mode, args.scenario)))
    else:
        samples = {"p0": [], "p1": []}
        for i in range(args.rounds):
            for mode in (["p1", "p0"] if i % 2 == 0 else ["p0", "p1"]):
                out = subprocess.check_output([sys.executable, __file__, "--baseline", str(args.baseline),
                                               "--mode", mode, "--scenario", args.scenario], text=True)
                data = json.loads(out.strip().splitlines()[-1])
                print(json.dumps(data), flush=True)
                samples[mode].append(data["seconds"])
        a, b = [statistics.median(v) for v in samples.values()]
        print(json.dumps(dict(p0=a, p1=b, reduction_pct=round(100*(1-b/a), 2))))
