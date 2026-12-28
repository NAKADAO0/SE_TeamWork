"""WP2 pilot. The CLI returns file content, only the host imports a candidate."""

import fnmatch
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from ..app.planner.cli_runner import RecoverableHang, run_cli
from ..app.planner.providers import ClaudeCodeProvider, resolve_claude_bin
from . import long_runs, recovery, repair_router
from .acceptance import fingerprint, frozen_paths
from .candidate import promote, verify_tree
from .iterations import writable
from .sandbox import resolve_file


def validate_lane(lane, config):
    from .execution_api import LaneSettings

    if not isinstance(config, dict) or set(config) - LaneSettings.model_fields.keys():
        raise ValueError("invalid lane settings")
    return validate(
        lane, LaneSettings.model_validate(config).model_dump(exclude_unset=True)
    )


def isolation_available():
    if sys.platform not in ("darwin", "win32") or Path(sys.prefix).resolve() == Path("/"):
        return False
    probe = """
import sys
for name, mode in [('forbidden','w'), (sys.argv[1], 'r')]:
    try:
        open(name, mode)
    except OSError as exc:
        if exc.errno not in ((13, 30, 1) if mode == "w" else (13, 1, 2)):
            raise
        continue
    raise RuntimeError('isolation unavailable')
print('restricted')
"""
    with tempfile.TemporaryDirectory() as root, tempfile.NamedTemporaryFile() as canary:
        outside = Path(canary.name)
        if sys.platform == "win32":
            outside = Path("/mnt") / outside.drive[0].lower() / Path(*outside.parts[1:])
        try:
            result = run_cli(
                ["-c", probe, outside.as_posix()], root, {"isolated": True, "timeout": 15}
            )
        except OSError:
            return False
        return (
            result["reason"] == "exit"
            and result["exit_code"] == 0
            and result["stdout"].strip() == "restricted"
        )


def validate(lane, config):
    if any(
        k in config for k in ("coding_worker", "max_local_repairs", "lane_timeout_s")
    ):
        selected = config.get("coding_worker")
        if selected == "legacy":
            if any(k in config for k in ("max_local_repairs", "lane_timeout_s")):
                raise ValueError("legacy 不接受 CLI 专属预算")
            return config
        if selected != "codex_workspace" and (lane != "WP2" or selected != "cli"):
            raise ValueError("CLI 仅支持 WP2")
        if selected == "codex_workspace" and not lane:
            raise ValueError("invalid lane")
        for key, low, high in [
            ("max_local_repairs", 0, 3),
            ("lane_timeout_s", 1, 1200),
        ]:
            n = config.get(key, high)
            if type(n) != int or not low <= n <= high:
                raise ValueError(key)
    return config


def pilot(s):
    return s["lane"]["id"] == "WP2" and s["options"].get("coding_worker") == "cli"


def sources(box, s):
    data = {}
    for item in s["design"]["repo_layout"]:
        name = item["path"]
        if not name.endswith(".py"):
            continue
        path = resolve_file(box.root, name)
        if path.is_file():
            if path.stat().st_nlink != 1 or path.stat().st_size > 200000:
                raise ValueError("unsafe source")
            data[name] = path.read_text("utf8")
    for name, expected in s["options"]["baseline"]["files"].items():
        if name.endswith(".py"):
            data[name] = resolve_file(box.root, name).read_text("utf8")
        if fingerprint(resolve_file(box.root, name).read_text("utf8")) != expected:
            raise ValueError("baseline changed")
    return data


def generate(core, s, box):
    opts, lane = s["options"], s["lane"]
    if not pilot(s) or not opts.get("recovery"):
        return None
    rid = s["run_id"]
    validate(lane["id"], opts)
    baseline = opts.get("baseline", {}).get("files", {})
    protected = (
        set(baseline)
        | set(lane["gate_tests"])
        | {p for t in lane["tasks"] for p in t.get("test_files", [])}
    )
    protected.update(frozen_paths(opts))
    allowed = set(lane["allowed_files"]) & writable(s["design"]) - protected
    allowed &= {p for t in lane["tasks"] for p in t.get("target_files", [])}
    if opts.get("scope_paths"):
        patterns = opts["scope_paths"]
        if isinstance(patterns, str):
            patterns = [p.strip() for p in patterns.split(",")]
        allowed = {
            name
            for name in allowed
            if any(fnmatch.fnmatchcase(name, p) for p in patterns)
        }
    cli = Path(os.environ["WF_WORKER_CLI"]) if os.getenv("WF_WORKER_CLI") else None
    reason = None
    if os.getenv("WF_SUPER_AGENT_WORKER") != "1":
        reason = "disabled"
    elif (
        not baseline
        or not opts.get("acceptance_digest")
        or (opts.get("project_policy") or {}).get("status") != "frozen"
    ):
        reason = "baseline"
    elif (
        not allowed
        or any(not p.endswith(".py") for p in allowed)
        or s["design"]["target_stack"].get("backend") != "fastapi"
    ):
        reason = "unsupported"
    elif os.getenv("WF_CLI_WATCHDOG", "1") != "1":
        reason = "watchdog disabled"
    elif (cli and (not cli.is_absolute() or not cli.is_file())) or (
        not cli and not resolve_claude_bin()
    ):
        reason = "CLI unavailable"
    elif not isolation_available():
        reason = "isolation unavailable"
    if reason:
        if s.get("worker_result") or repair_router.has_job(core, rid, "WP2"):
            return {
                "error": "Worker stopped: " + reason,
                "worker_result": {"status": "blocked"},
                "prompt_preview": [],
                "model_usage": None,
            }
        core.emit(rid, "worker.fallback", {"lane": "WP2", "reason": reason})
        return None
    parent = box.git("rev-parse", "HEAD")
    key = recovery.digest(
        [
            rid,
            "WP2",
            parent,
            opts["acceptance_digest"],
            s["retry_count"],
            s.get("constraints"),
            lane["tasks"],
            sorted(allowed),
            s.get("feedback"),
        ]
    )
    checks = []
    info = {
        "status": "blocked",
        "candidate_id": key,
        "base_commit": parent,
        "changed_paths": [],
        "checks": checks,
        "usage": {},
        "error_category": None,
    }
    result = {
        "worker_result": info,
        "error": "",
        "prompt_preview": [],
        "model_usage": None,
    }
    claimed = False
    try:
        cached = repair_router.claim(
            core,
            rid,
            "WP2",
            key,
            opts.get("lane_timeout_s", 1200),
            1 + opts.get("max_local_repairs", 3),
        )
        if cached:
            if cached.get("error"):
                return cached
            if cached["worker_result"].get("content_digest") != fingerprint(
                sources(box, s)
            ):
                raise ValueError("stale replay")
            return cached
        claimed = True
        core.emit(
            rid,
            "repair.routed",
            {
                "repair_id": key,
                "executor": "coding_worker",
                "lane": "WP2",
                "source": "generate",
            },
        )
        original = sources(box, s)
        files = original.copy()
        tests = sorted(
            p for p in lane["gate_tests"] if p.endswith(".py") and p in original
        )
        commands = [["compile", *sorted(allowed)]]
        if importlib.util.find_spec("ruff"):
            commands.append(["ruff", *sorted(allowed)])
        if tests:
            commands.append(["pytest", *tests])
        req = {
            "run_id": rid,
            "lane_id": "WP2",
            "attempt_id": key,
            "parent": parent,
            "acceptance_digest": opts["acceptance_digest"],
            "contract": lane["tasks"],
            "constraints": s["constraints"],
            "allowed": sorted(allowed),
            "protected": sorted(protected),
            "signatures": s.get("context", {}).get("available_signatures", ""),
            "commands": commands,
            "failure": str(s.get("feedback") or "")[:2000],
        }
        script = cli.read_text("utf8") if cli else None
        model = None if cli else ClaudeCodeProvider.from_env()

        def cancelled():
            with core.db() as db:
                return bool(
                    db.execute(
                        "SELECT 1 FROM execution_pause WHERE run_id=? AND requested=1",
                        (rid,),
                    ).fetchone()
                )

        with tempfile.TemporaryDirectory(prefix="wp2-") as tmp:
            root = Path(tmp)

            def invoke(args, stdin=b"", *, test=False):
                left = deadline - time.time()
                if left <= 0:
                    raise ValueError("budget")
                response = run_cli(
                    args,
                    root,
                    {"timeout": left, "input": stdin, "isolated": True,
                     "test_data": test},
                    cancel=cancelled,
                )
                if response["reason"] == "hung" and not (
                    response["stdout"] or response["stderr"]
                ):
                    raise RecoverableHang(args, left)
                if response["reason"] != "exit":
                    raise ValueError(response["reason"])
                return response

            while True:
                deadline = repair_router.reserve(core, key)
                req.update(
                    files={p: files[p] for p in allowed if p in files},
                    remaining_s=deadline - time.time(),
                )
                core.emit(
                    rid,
                    "repair.started",
                    {"repair_id": key, "remaining_s": req["remaining_s"]},
                )
                if cancelled():
                    raise ValueError("cancelled")
                try:
                    response = request_files(core,rid,req,model,script,invoke,cancelled)
                    if model:
                        result["model_usage"] = info["usage"] = model.last_usage
                except Exception as exc:
                    if not isinstance(exc, RecoverableHang) and not isinstance(
                        exc.__cause__, RecoverableHang
                    ):
                        raise
                    if (
                        cancelled()
                        or sources(box, s) != original
                        or box.git("rev-parse", "HEAD") != parent
                    ):
                        raise ValueError("cancelled or stale")
                    repair_router.restart(core, key)
                    root = Path(tempfile.mkdtemp(dir=tmp))
                    files = original.copy()
                    req["failure"] = str(s.get("feedback") or "")[:2000]
                    core.emit(rid, "worker.restart", {"repair_id": key})
                    continue
                if response["exit_code"]:
                    raise ValueError(
                        "CLI failed: " + recovery.classify(response["stderr"])[0]
                    )
                edits = json.loads(response["stdout"])["files"]
                if not isinstance(edits, dict) or not edits or set(edits) - allowed:
                    raise ValueError("policy")
                for name, value in edits.items():
                    if (
                        not isinstance(value, str)
                        or not value.strip()
                        or len(value.encode()) > 200000
                    ):
                        raise ValueError("invalid candidate")
                    files[name] = value.replace("\r\n", "\n")
                if not allowed <= files.keys():
                    req["failure"] = "缺少业务文件：" + ", ".join(
                        sorted(allowed - files.keys())
                    )
                    continue
                for name, value in files.items():
                    path = resolve_file(root, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(value.encode("utf8"))
                for kind, *paths in commands:
                    args = {
                        "compile": [
                            "-c",
                            'import sys,pathlib; [compile(pathlib.Path(p).read_bytes(),p,"exec") for p in sys.argv[1:]]',
                        ],
                        "pytest": [
                            "-c",
                            'import sys,pytest; sys.path.insert(0,"."); sys.exit(pytest.main(sys.argv[1:]))',
                            "-p",
                            "no:cacheprovider",
                            "-s",
                            "-q",
                        ],
                        "ruff": ["-m", "ruff", "check", "--no-cache"],
                    }[kind]
                    check = invoke(args + paths, test=kind == "pytest")
                    checks.append(
                        {
                            "kind": kind,
                            "exit_code": check["exit_code"],
                            "duration_ms": check["duration_ms"],
                        }
                    )
                    if check["exit_code"]:
                        req["failure"] = (check["stdout"] + check["stderr"])[-2000:]
                        break
                else:
                    break
            verify_tree(root, files)
            changed = sorted(p for p in allowed if files.get(p) != original.get(p))
            if (
                cancelled()
                or not changed
                or sources(box, s) != original
                or box.git("rev-parse", "HEAD") != parent
                or deadline <= time.time()
            ):
                raise ValueError("stale or empty candidate")
            promote(box, original, files, allowed, protected, lambda: sources(box, s))
            info.update(
                status="imported",
                changed_paths=changed,
                content_digest=fingerprint(sources(box, s)),
            )
    except long_runs.Exhausted:
        if claimed:
            repair_router.finish(core, key, {"error": "budget", "worker_result": {"status": "blocked"}})
        raise
    except Exception as exc:  # noqa: BLE001 - after claiming a job every failure must block fallback
        category = str(exc)
        if category not in {
            "policy",
            "budget",
            "restart exhausted",
            "cancelled",
            "timeout",
            "hung",
            "unresolved",
            "baseline changed",
            "invalid candidate",
            "stale replay",
            "stale or empty candidate",
            "previous attempt unresolved",
            "unresolved candidate",
            "cancelled or stale",
            "unsafe source",
        }:
            category = (
                "billing"
                if "billing" in category or recovery.classify(category)[0] == "billing"
                else type(exc).__name__
            )
        info["error_category"] = category
        result["error"] = "Worker blocked: " + info["error_category"]
    if claimed:
        repair_router.finish(core, key, result)
        core.emit(
            rid,
            "repair.blocked" if result["error"] else "repair.finished",
            dict(repair_id=key, **info),
        )
    return result


def request_files(core,rid,req,model,script,invoke,cancelled):
    """One tool-free P3 model call. Callers own the budget and candidate."""
    if model:
        from .execution_limits import Resilient, active
        model.timeout = req["remaining_s"]
        limits = active.get()
        from . import model_slots
        client = Resilient(model, limits, "worker", deadline=time.monotonic()+model.timeout) if limits else model_slots.Client(model, "worker")
        from . import research
        raw = client.complete(
            research.augment([
                {
                    "role": "user",
                    "content": '按任务实现业务文件，仅输出 JSON {"files":{"相对路径":"完整内容"}}，禁止命令与工具。'
                    + json.dumps(req, ensure_ascii=False),
                }
            ],"coding"),
            cli_env={
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "WINDIR",
                    "USERPROFILE",
                    "TEMP",
                    "TMP",
                    "HOME",
                    "LANG",
                    "TMPDIR",
                    "HTTPS_PROXY",
                    "HTTP_PROXY",
                    "NO_PROXY",
                    "ANTHROPIC_API_KEY",
                    "ANTHROPIC_AUTH_TOKEN",
                    "ANTHROPIC_BASE_URL",
                    "CLAUDE_CODE_OAUTH_TOKEN",
                    "CLAUDE_CONFIG_DIR",
                }
            },
            cancel=cancelled,
        )
        response = {"exit_code": 0, "stdout": raw}
    
        core.emit(
            rid,
            "model.usage",
            {"lane": req["lane_id"], "usage": model.last_usage},
        )
    else:
        response = invoke(["-c", script], json.dumps(req).encode())
    return response
