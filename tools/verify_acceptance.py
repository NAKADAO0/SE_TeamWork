"""Rebuild an approved project plan in clean workspaces against one pinned QA pack."""
import argparse
import hashlib
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.__main__ import _load_dotenv
from backend.app.contracts.spec_intake import parse_spec_input
from backend.app.planner.providers import HttpProvider
from backend.studio.acceptance import assess, freeze, inspect_files
from backend.studio.execution_core import ExecutionCore
from backend.studio.flow import compile_flow
from backend.studio.sandbox import Sandbox, safe_name, verification_command
from backend.studio.smoke_runner import run_smoke


def provider_for(prefix):
    if prefix == "PM":
        return HttpProvider.from_env()
    prefix = safe_name(prefix)
    return HttpProvider(*(os.environ[prefix + "_" + k] for k in ("BASE_URL", "API_KEY", "MODEL")), timeout=180)


def attempt(folder, design, plan, options, prefix):
    rid = "RUN-" + uuid.uuid4().hex[:12]
    directory = folder / rid / "state"
    directory.mkdir(parents=True)
    provider = provider_for(prefix)
    core = ExecutionCore(directory, provider)
    start = time.monotonic()
    row = dict(run_id=rid, provider=prefix, model=getattr(provider, "model", prefix),
               digest=options["acceptance_digest"], workspace=str(core.directory_for(rid)), passed=False)
    print("Starting", rid, row["model"], flush=True)
    try:
        state = core.execute(rid, design, plan, options)
        report = state.get("report") or {}
        row.update(status=state["status"], usage=state["model_usage"], commit=report.get("commit_sha"),
                   lanes={}, smoke=report.get("smoke_scenarios"), tests=report.get("test_summary"))
        for name, lane in state["lanes"].items():
            task = lane["tasks"][0]
            summary = task.get("test_summary", {})
            row["lanes"][name] = dict(status=lane["status"], retries=task["retry"]["count"],
                                      passed=summary.get("passed"), coverage=summary.get("coverage"),
                                      error=(summary.get("stderr") or "")[-1800:])
        row["passed"] = bool(state["status"] == "complete" and report.get("passed")
                             and report.get("acceptance_digest") == options["acceptance_digest"]
                             and len(row["lanes"]) == len(plan["workstreams"])
                             and all(v["status"] == "merged" for v in row["lanes"].values()))
        with core.db() as db:
            usage = [json.loads(x[0]).get("usage") for x in db.execute(
                "SELECT body FROM execution_events WHERE run_id=? AND type='model.usage'", (rid,))]
        if usage and all(isinstance(u, dict) and "prompt_tokens" in u and "completion_tokens" in u for u in usage):
            row["input_tokens"] = sum(u["prompt_tokens"] for u in usage)
            row["output_tokens"] = sum(u["completion_tokens"] for u in usage)
            rates = [os.getenv(prefix + key) for key in ("_INPUT_PER_MILLION", "_OUTPUT_PER_MILLION")]
            if all(rates):
                row["estimated_cost"] = round((row["input_tokens"] * float(rates[0])
                                               + row["output_tokens"] * float(rates[1])) / 1_000_000, 6)
        if row["passed"]:
            box = core.workspace(rid)
            if box.git("status", "--porcelain") or row["commit"] != box.git("rev-parse", "HEAD"):
                raise ValueError("验证后工作区变化")
            (folder / rid / "candidate.zip").write_bytes(box.archive())
    except Exception as exc:
        row.update(status="error", passed=False, error=str(exc)[:1500])
    finally:
        core.close()
    row["seconds"] = round(time.monotonic() - start, 2)
    print(rid, row["status"], row.get("error", ""), flush=True)
    return row


def recheck(candidate, design, options):
    """Run the integration gate on a trusted local candidate without contacting a provider."""
    row = dict(package=str(candidate), digest=options["acceptance_digest"], passed=False)
    start = time.monotonic()
    try:
        row["sha256"] = hashlib.sha256(candidate.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(prefix="studio-recheck-") as tmp, zipfile.ZipFile(candidate) as archive:
            expected = {item["path"] for item in design["repo_layout"]} | {".gitignore"}
            if (set(archive.namelist()) != expected or len(archive.namelist()) != len(expected)
                    or any(i.file_size > 200000 for i in archive.infolist())):
                raise ValueError("交付包文件清单与基准不符")
            box = Sandbox(Path(tmp))
            box.write_files([dict(path=p, content=archive.read(p).decode("utf8")) for p in expected], expected)
            errors = inspect_files(box.root, design, options)
            if errors:
                raise ValueError("；".join(errors))
            tests = box.run(verification_command(design, options), options["timeout"], measure_coverage=True)
            row["tests"] = tests
            if not assess(tests, options, final=True):
                raise ValueError("集成测试未通过")
            smoke = run_smoke(box, design["smoke_scenarios"], options["timeout"])
            row["smoke"] = smoke
            row["passed"] = (bool(smoke) and all(s["passed"] for s in smoke)
                             and [s["name"] for s in smoke] == [s["name"] for s in design["smoke_scenarios"]]
                             and not inspect_files(box.root, design, options))
    except Exception as exc:
        row["error"] = str(exc)[:1500]
    row["seconds"] = round(time.monotonic() - start, 2)
    print(candidate.parent.name, row["passed"], row.get("error", ""), flush=True)
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--example", default="enterprise-supply-chain-oms")
    parser.add_argument("--provider", action="append", help="Environment prefix, e.g. PM or SECOND")
    parser.add_argument("--recheck", type=Path, nargs="+", help="Only run integration checks on trusted local ZIPs")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--jobs", type=int, choices=[1, 2], default=1)
    parser.add_argument("--recovery", action="store_true", help="Include additional sandbox model review and human gates")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    if not args.recheck:
        _load_dotenv(ROOT / ".env")
    base = ROOT / "examples" / safe_name(args.example)
    issues, spec, _ = parse_spec_input({"text": (base / "design-spec.md").read_text("utf8")})
    if issues.get("errors"):
        raise ValueError(issues["errors"])
    design = json.loads((base / "detailed-design.json").read_text("utf8"))
    plan = json.loads((base / "acceptance-plan.json").read_text("utf8"))
    options = dict(max_retries=3, timeout=90, token_budget=16000, parallelism=4, qa_budget=2, recovery=args.recovery)
    freeze(design, plan, options)
    required = {r["id"] for r in spec["requirements"]}
    missing = required - options["baseline"]["cases"].keys()
    if not required or missing:
        raise ValueError(f"缺少需求对应验收用例 {missing}")
    options["flow"] = compile_flow(plan, design, options, {})
    folder = ROOT / ".local" / "acceptance" / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True)
    print(folder, flush=True)
    data = dict(requirements=sorted(required), tasks=len(plan["tasks"]), rules=options["project_policy_digest"],
                baseline=options["baseline"], recovery=args.recovery, runs=[], passed=False)
    targets = args.recheck or [prefix for prefix in args.provider or ["PM"] for _ in range(args.repeat)]
    data["mode"] = "recheck" if args.recheck else "generate"

    def run_one(target):
        if args.recheck:
            return recheck(target, design, options)
        return attempt(folder, design, plan, options, target)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for row in pool.map(run_one, targets):
            data["runs"].append(row)
            data["successes"] = sum(r["passed"] for r in data["runs"])
            data["passed"] = data["successes"] == len(targets)
            data["success_rate"] = data["successes"] / len(targets)
            (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
    return 0 if data["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
