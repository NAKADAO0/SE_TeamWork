"""Run a reproducible multi-component fixture through the real execution graph."""

import argparse
import json
import socket
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.studio.acceptance import valid_evidence
from backend.studio.execution_core import ExecutionCore
from backend.studio.flow import compile_flow
from backend.studio.models import DetailedDesign
from backend.studio.sandbox import resolve_file


class FixtureProvider:
    """Only the model responses are replayed. No test outcomes are injected."""

    def __init__(self, jvm=False, fault=None):
        self.fault = fault
        self.jvm = jvm

    def source(self, path):
        if self.jvm:
            file = resolve_file(ROOT / "examples/device-reservation-jvm", path)
            if file.is_file() or file.with_name(file.name + ".in").is_file():
                return file
        return resolve_file(ROOT / "examples/device-reservation", path)

    def content(self, path):
        file = self.source(path)
        if not file.is_file():
            file = file.with_name(file.name + ".in")
        text = file.read_text("utf8")
        if self.fault == "field" and path.endswith("ReservationApp.java"):
            text = text.replace("public Device publish", "public Map<String,String> publish").replace(
                "return device;", 'return Map.of("label",device.name());'
            )
        if self.fault == "button" and path == "web/index.ts":
            text = text.replace(
                'querySelector("#book")!.addEventListener("click"',
                'querySelector("#book")!.addEventListener("dblclick"',
            )
        return text

    def complete(self, messages):
        payload = json.loads(messages[1]["content"])
        if "change" in payload and "contract" in payload:
            change = payload["change"]
            match = not change or (
                change["path"] in payload["contract"]["files"]
                and change["code"].strip() == self.content(change["path"]).strip()
            )
            return json.dumps(
                dict(passed=match, risk="normal", reason="Compare with tracked source fixture")
            )
        task = payload["task"]
        files = []
        for path in task["allowed_files"]:
            files.append(dict(path=path, content=self.content(path)))
        return json.dumps(dict(files=files, summary="Replayed source fixture"))


def example(jvm=False):
    design = DetailedDesign.model_validate_json(
        (ROOT / ("examples/engineering-jvm.json" if jvm else "examples/engineering-v2.json")).read_text(
            "utf8"
        )
    ).model_dump(by_alias=True)
    groups = {}
    for file in design["repo_layout"]:
        group = {"scaffold": "base", "contract": "base", "test": "qa"}.get(file["role"], "implement")
        groups.setdefault((group, file["owner_module"]), []).append(file["path"])
    tasks, streams = [], []
    previous = []
    for layer, group in enumerate(("base", "implement", "qa")):
        current = []
        for (stage, component), paths in groups.items():
            if stage != group:
                continue
            key = group + "-" + component
            current.append(key)
            tasks.append(
                dict(
                    id=key,
                    component_id=component,
                    requirement_ids=["R-PUBLISH", "R-BOOK"],
                    kind="verification" if layer == 2 else "implementation",
                    target_files=paths if layer != 2 else [],
                    test_files=paths if layer == 2 else [],
                    depends_on=[dict(task_id=t) for t in previous],
                )
            )
        for i, ids in enumerate([current] if layer != 1 else [[key] for key in current]):
            streams.append(
                dict(id=f"WP{layer}{i}", layer=layer, task_ids=ids, title=group, summary=group)
            )
        previous = current
    return design, dict(tasks=tasks, workstreams=streams)


def run(folder, jvm=False, fault=None):
    design, plan = example(jvm)
    options = dict(
        timeout=240 if jvm else 60, token_budget=16000, parallelism=2, max_retries=0, recovery=True
    )
    options["flow"] = compile_flow(plan, design, options, {})
    engine = ExecutionCore(folder / ".local", FixtureProvider(jvm, fault))
    try:
        result = engine.execute("RUN-BOOKING", design, plan, options)
        report = result.get("report") or {}
        if fault:
            statuses = {r["check_id"]: r["status"] for r in report.get("checks", [])}
            message = report.get("test_summary", {}).get("stderr", "")
            expected = (
                statuses.get("S-API") == "failed" and "web" in message and "name" in message
                if fault == "field"
                else statuses.get("S-API") == "passed"
                and statuses.get("S-CONFLICT") == "failed"
                and "Missing visible text" in message
            )
            if not expected or report.get("passed") or result["status"] != "awaiting_approval":
                raise RuntimeError(str((result["status"], statuses, message)))
        elif result["status"] != "complete" or not report.get("passed"):
            raise RuntimeError(
                str(
                    (
                        result["status"],
                        result.get("lane_failures"),
                        report.get("test_summary"),
                        report.get("lifecycle"),
                    )
                )
            )
        root = engine.workspace("RUN-BOOKING")
        if valid_evidence(
            report, root.git("rev-parse", "HEAD"), result["options"]["acceptance_digest"]
        ) == bool(fault):
            raise RuntimeError("Invalid evidence")
        if root.git("status", "--porcelain") or not report["cleanup"]:
            raise RuntimeError("Dirty workspace or orphan lease")
        for port in report["ports"]:
            with socket.socket() as sock:
                sock.settimeout(0.3)
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    raise RuntimeError("Service still running")
        if fault:
            return dict(
                fault=fault,
                status=result["status"],
                checks=statuses,
                cleanup=report["cleanup"],
                diagnostic=message.strip().splitlines()[-1],
            )
        return {
            "contracts": report["baseline"].get("registry", {}),
            **{
                k: report[k]
                for k in (
                    "passed",
                    "commit_sha",
                    "acceptance_digest",
                    "profile",
                    "checks",
                    "lifecycle",
                    "ports",
                    "cleanup",
                    "test_summary",
                )
            },
        }
    finally:
        engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jvm", action="store_true")
    parser.add_argument("--fault", choices=["field", "button"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        report = run(Path(temp), args.jvm or bool(args.fault), args.fault)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf8")
