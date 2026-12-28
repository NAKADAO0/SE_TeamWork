"""Registered component actions for the merged revision. No blueprint shell strings."""

import importlib.util
from hashlib import sha256
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .resources import PROVIDERS, Lease, executable, pgtool, prepare
from .sandbox import clean_env, command_args, read_junit, resolve_file


def browser():
    explicit = os.getenv("STUDIO_BROWSER")
    if explicit:
        return executable("chrome", "STUDIO_BROWSER")
    return next(
        (
            path
            for path in (
                shutil.which("chromium"),
                shutil.which("google-chrome"),
                "C:/Program Files/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            )
            if path and Path(path).is_file()
        ),
        None,
    )


def node():
    return executable("node", "STUDIO_NODE")


def env_key(name):
    return "WF_" + re.sub("[^A-Z0-9]", "_", name.upper()) + "_URL"


def preflight(plan, layout):
    errors = []
    paths = {item["path"]: item["role"] for item in layout or []}

    def need(path, role=None):
        if layout is not None and (path not in paths or (role and paths[path] != role)):
            errors.append("缺少声明文件 " + path + (" (" + role + ")" if role else ""))

    components = {c["id"]: c for c in plan["components"]}
    keys = [env_key(r["id"]) for r in plan["resources"]] + [env_key(cid) for cid in components]
    if len(set(keys)) != len(keys):
        errors.append("组件和资源的环境变量名称冲突")
    for c in components.values():
        adapter = c["adapter"]
        if adapter not in RUNNERS:
            errors.append("未接入执行器 " + adapter)
            continue
        prefix = "" if c["root"] == "." else c["root"] + "/"
        tool = sys.executable
        if adapter == "web.node":
            tool = node()
            need(prefix + "build.mjs")
            if c["health_path"]:
                need(prefix + "server.mjs")
            if prefix + "package.json" in paths:
                need(prefix + "package-lock.json")
                if not shutil.which("npm.cmd" if os.name == "nt" else "npm"):
                    errors.append("缺少 npm")
        elif adapter == "python.pytest":
            if c["health_path"]:
                need(prefix + "main.py")
                if not importlib.util.find_spec("uvicorn"):
                    errors.append("缺少 uvicorn")
            if not importlib.util.find_spec("pytest"):
                errors.append("缺少 pytest")
        elif adapter == "jvm.maven":
            need(prefix + "pom.xml")
            tool = executable("mvn", "STUDIO_MAVEN")
            if c["health_path"] and not java():
                errors.append("Spring Boot 服务需要 JDK")
        if not tool:
            errors.append("缺少执行器工具 " + adapter)
        elif c["min_version"]:
            try:
                version = subprocess.check_output(
                    [tool, "--version"], env=clean_env(), timeout=5, stderr=subprocess.STDOUT
                ).decode("utf8", "replace")
                found = re.search(r"\d+\.\d+(?:\.\d+)?", version)
                if not found or tuple(map(int, found[0].split("."))) < tuple(
                    map(int, c["min_version"].split("."))
                ):
                    errors.append(adapter + " 版本低于 " + c["min_version"])
            except (OSError, subprocess.SubprocessError):
                errors.append("无法检查版本 " + adapter)
    for contract in plan["contracts"]:
        need(contract["source"], "scaffold" if contract["kind"] == "migration" else "contract")
    for resource in plan["resources"]:
        kind = resource["provider"]
        if kind not in PROVIDERS or resource["scope"] != "run":
            errors.append("不支持资源或作用域 " + kind + "/" + resource["scope"])
        if kind == "sql.mysql" and (
            not executable("mysqld", "STUDIO_MYSQL") or not importlib.util.find_spec("pymysql")
        ):
            errors.append("缺少 mysqld 或 pymysql")
        if kind == "sql.postgres" and (
            not pgtool("initdb") or not pgtool("pg_ctl") or not importlib.util.find_spec("psycopg")
        ):
            errors.append("缺少 PostgreSQL 工具链或 psycopg")
        if kind == "cache.redis" and (
            not executable("redis-server", "STUDIO_REDIS") or not importlib.util.find_spec("redis")
        ):
            errors.append("缺少 Redis 服务或客户端")
        for path in resource["migrations"] + resource["seeds"]:
            need(path, "scaffold")
    for check in plan["checks"]:
        if "action" in check:
            continue
        need(check["spec"], "test")
        from .journeys import adapter

        builtin = check["driver"] in ("http", "browser", "journey", "pytest") or (
            check["driver"] == "external" and check.get("mode") == "mock"
        )
        if (not builtin and not adapter(check)) or not check["targets"]:
            errors.append("检查缺少执行器 " + check["check_id"])
        if check["driver"] in ("browser", "journey") and (
            not browser() or not importlib.util.find_spec("playwright")
        ):
            errors.append("缺少浏览器或 playwright")
        for target in check["targets"]:
            if check["driver"] != "pytest" and not components[target]["health_path"]:
                errors.append("缺少服务健康路径 " + target)
    return errors


def python_action(action, lease, cwd, env):
    if action == "build":
        if not any(cwd.rglob("*.py")):
            raise ValueError("缺少 Python 源码")
        lease.run([sys.executable, "-m", "compileall", "-q", "."], cwd, env)
        return "compileall"
    if action == "start":
        return lease.start(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", env["PORT"]],
            cwd,
            env,
        )
    report = lease.path / (cwd.name + "-" + os.urandom(8).hex() + ".xml")
    started = time.time_ns()
    lease.run([sys.executable, "-m", "pytest", "-q", "--junitxml", str(report)], cwd, env)
    return checked_tests(read_junit([report], lease.path, started))


def checked_tests(result):
    if not result["passed"] or result["failed"] or result["skipped"]:
        raise ValueError("测试失败、跳过或为空")
    return result


def node_action(action, lease, cwd, env):
    if action == "build":
        if (cwd / "package.json").exists():
            npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            lease.run([npm, "ci", "--ignore-scripts", "--offline", "--no-audit", "--no-fund"], cwd, env)
        lease.run([node(), "build.mjs"], cwd, env)
        return "node build.mjs"
    if action == "start":
        return lease.start([node(), "server.mjs"], cwd, env)
    text = lease.run([node(), "--test", "--test-reporter=tap"], cwd, env)
    counts = {name: int(n) for name, n in re.findall(r"^# (pass|fail|skipped|todo) (\d+)", text, re.M)}
    return checked_tests(
        dict(passed=counts["pass"], failed=counts["fail"], skipped=counts["skipped"] + counts["todo"])
    )


def java():
    home = os.getenv("STUDIO_JAVA_HOME") or os.getenv("JAVA_HOME")
    return shutil.which("java", path=str(Path(home) / "bin") if home else None)


def boot_jar(cwd):
    candidates = [
        file
        for file in (cwd / "target").glob("*.jar")
        if not file.name.endswith(("-sources.jar", "-javadoc.jar", "-tests.jar"))
        and not file.name.startswith("original-")
    ]
    if len(candidates) != 1:
        raise ValueError("Spring Boot 构建必须生成唯一可执行 JAR")
    return resolve_file(cwd, candidates[0].relative_to(cwd).as_posix())


def maven_action(action, lease, cwd, env):
    if action == "start":
        return lease.start(
            [
                java(),
                "-jar",
                str(boot_jar(cwd)),
                "--server.address=127.0.0.1",
                "--server.port=" + env["PORT"],
            ],
            cwd,
            env,
        )
    env = {**env, **{k: os.environ[k] for k in ("USERPROFILE", "HOME", "JAVA_HOME") if k in os.environ}}
    if os.getenv("STUDIO_JAVA_HOME"):
        env["JAVA_HOME"] = os.environ["STUDIO_JAVA_HOME"]
    started = time.time_ns()
    lease.run(command_args("mvn verify"), cwd, env)
    paths = [
        path
        for folder in ("surefire-reports", "failsafe-reports")
        for path in cwd.glob("**/target/" + folder + "/TEST-*.xml")
    ]
    return checked_tests(read_junit(paths, cwd, started))


RUNNERS = {"python.pytest": python_action, "web.node": node_action, "jvm.maven": maven_action}


def verify_binding(report, commit, digest):
    checks = report.get("checks", [])
    required = report["baseline"]["required"]
    # The old registered drivers keep their existing evidence contract. Native
    # pytest requires a real frozen file and fresh named test cases, not only
    # an unverified "passed" flag or a different component action's evidence.
    pytest_checks = report["baseline"].get("pytest_scenarios", {})
    if not isinstance(pytest_checks, dict):
        return False
    if {row.get("check_id") for row in checks if row.get("driver") == "pytest"} != set(pytest_checks):
        return False
    for row in checks:
        if row.get("check_id") not in pytest_checks:
            continue
        entry = pytest_checks[row["check_id"]]
        proof = row.get("evidence")
        if not isinstance(entry, dict) or not isinstance(proof, dict):
            return False
        spec, target = entry.get("spec"), entry.get("target")
        cases, n = proof.get("passed_cases"), proof.get("passed")
        if not isinstance(spec, str):
            return False
        frozen = report["baseline"].get("files", {}).get(spec)
        expected_cases = entry.get("cases")
        if (not isinstance(expected_cases, list) or not all(isinstance(k, str) for k in expected_cases)
                or not isinstance(target, str) or row.get("targets") != [target]
                or proof.get("spec") != spec or not isinstance(frozen, str) or not re.fullmatch(r"[0-9a-f]{64}", frozen)
                or proof.get("frozen_fingerprint") != frozen or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) or proof.get("qa_sha256") != entry["sha256"]
                or type(n) is not int or n < 1 or not isinstance(cases, list) or len(cases) != n
                or not all(isinstance(case, str) and "::test_" in case for case in cases)
                or len(set(cases)) != n or {case.split("[", 1)[0] for case in cases} != set(expected_cases)
                or any(type(proof.get(k)) is not int or proof[k] != 0 for k in ("failed", "skipped"))):
            return False
    return (
        bool(required)
        and report.get("commit_sha") == commit
        and bool(digest)
        and report.get("profile") == report["baseline"].get("profile", "local")
        and report.get("acceptance_digest") == digest
        and len(checks) == len(required)
        and {row["check_id"] for row in checks} == set(required)
        and all(
            row["status"] == "passed"
            and row["commit"] == commit
            and row["baseline_digest"] == digest
            and row["profile"] == report["profile"]
            and row.get("mode", "local")
            == report["baseline"].get("modes", {}).get(row["check_id"], "local")
            for row in checks
        )
    )


def pytest_scenario(check, pinned, cwd, lease, env, expected):
    """Run exactly one independently frozen QA file against the merged component.

    The module loader starts outside project control; do not consume project
    addopts, conftest plugins, or unrelated collected tests for this check.
    Project code is importable, and subprocess-based CLI tests start at cwd.
    """
    from .acceptance import fingerprint

    content = pinned.read_bytes()
    if not expected or fingerprint(pinned.read_text("utf8")) != expected:
        raise ValueError("pytest 场景缺少冻结指纹或测试输入已变化 " + check["spec"])
    # Explicit trusted configuration instead of auto-discovering a project's
    # pytest.ini or a parent/user's plugins; use a fresh path for every case.
    work = lease.path / ("pytest-scenario-" + os.urandom(8).hex())
    work.mkdir()
    config, report = work / "pytest.ini", work / "result.xml"
    config.write_text("[pytest]\n", encoding="utf8")
    entry = ("import sys, pytest; sys.path.insert(0, sys.argv.pop(1)); "
             "raise SystemExit(pytest.main(sys.argv[1:]))")
    argv = [sys.executable, "-I", "-c", entry, str(cwd), "-q", "-c", str(config),
            "--rootdir", str(pinned.parent), "--noconftest", "-p", "no:cacheprovider", "--import-mode=importlib",
            "--basetemp", str(work / "tmp"), "--junitxml", str(report), str(pinned)]
    started = time.time_ns()
    lease.run(argv, cwd, dict(env, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"))
    if pinned.read_bytes() != content:
        raise ValueError("pytest 验证期间冻结文件已变化 " + check["spec"])
    counts = checked_tests(read_junit([report], work, started))
    return dict(counts, spec=check["spec"], qa_sha256=sha256(pinned.read_text("utf8").encode("utf8")).hexdigest(),
                frozen_fingerprint=expected)


def scenario(check, source, urls, lease, registry=None, resources=None):
    spec = resolve_file(source, check["spec"])
    steps = json.loads(spec.read_text("utf8"))[check["check_id"]]
    targets = {k: urls[k] for k in check["targets"]}
    if check["driver"] not in ("browser", "journey"):
        from .journeys import run

        return run(steps, check, urls, lease, registry, resources or {})
    # Keep the browser driver out of the API process and outside the generated repository.
    data = lease.path / ("journey-" + os.urandom(8).hex() + ".json")
    data.write_text(json.dumps(dict(steps=steps, targets=targets, browser=browser())), encoding="utf8")
    output = lease.run(
        [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            str(Path(__file__).with_name("browser_check.py")),
            str(data),
        ],
        lease.path,
        {},
    )
    return json.loads(output.strip().splitlines()[-1])


def execute(root, design, plan, options, parent, cancelled=lambda: False, notify=lambda *args: None):
    """Run against a clean copy. A partial result always retains the entire expected set."""
    commit = root.git("rev-parse", "HEAD")
    binding = dict(commit=commit, baseline_digest=options["acceptance_digest"], profile=plan["profile"])
    rows = {
        c["check_id"]: dict(
            **binding,
            check_id=c["check_id"],
            status="unverified",
            targets=c["targets"],
            driver=c["driver"],
            mode=c.get("mode") or "local",
        )
        for c in plan["checks"]
    }
    components = {c["id"]: c for c in plan["components"]}
    events = []
    urls = {}
    error = ""
    lease = Lease(parent, options["timeout"], cancelled)

    def record(phase, target):
        events.append(dict(phase=phase, target=target))
        notify(phase, target)

    def perform(key, run):
        row = rows[key]
        record("checking", key)
        started = time.monotonic()
        try:
            row.update(evidence=run(), status="passed")
        except Exception:
            row.update(status="failed")
            raise
        finally:
            row["duration"] = round(time.monotonic() - started, 3)

    try:
        if plan["blockers"]:
            raise ValueError("；".join(plan["blockers"]))
        if root.git("status", "--porcelain"):
            raise ValueError("合并工作区存在未提交的修改")
        from .contracts import Registry

        registry = Registry(design.get("engineering_v2") or plan, root.root)
        registry.assert_frozen(options["baseline"].get("registry"))
        with lease:
            source = lease.path / "src"
            for item in design["repo_layout"]:
                path = item["path"]
                target = resolve_file(source, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(resolve_file(root.root, path), target)
            # Capture the immutable QA inputs before executing any generated code.
            qa = lease.path / "qa"
            for check in plan["checks"]:
                if "spec" in check:
                    path = check["spec"]
                    pinned = resolve_file(qa, path)
                    pinned.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(resolve_file(source, path), pinned)
            resources = {}
            for resource in plan["resources"]:
                key = resource["id"]
                record("preparing", key)
                resources[key] = prepare(lease, resource, source)
                record("resource_ready", key)
            ports = {key: lease.port() for key, c in components.items() if c["health_path"]}
            urls = {key: f"http://127.0.0.1:{port}" for key, port in ports.items()}

            def action(cid, operation):
                c = components[cid]
                cwd = source if c["root"] == "." else resolve_file(source, c["root"])
                env = {env_key(key): resources[key] for key in c["requires"]}
                env.update({env_key(k): v for k, v in urls.items()})
                if cid in ports:
                    env["PORT"] = str(ports[cid])
                return RUNNERS[c["adapter"]](operation, lease, cwd, env)

            for cid in plan["build_order"]:
                perform(cid + ".build", lambda: action(cid, "build"))
            for check in plan["checks"]:
                if check.get("action") in ("verify", "test"):
                    perform(check["check_id"], lambda: action(check["targets"][0], check["action"]))
            for cid in plan["build_order"]:
                if cid in urls:
                    record("starting", cid)
                    proc = action(cid, "start")
                    lease.wait_http(proc, urls[cid] + components[cid]["health_path"])
                    record("service_ready", cid)
            from .long_runs import ordered
            for check in ordered(plan["checks"],options.get("milestones")):
                if "spec" in check:
                    if check["driver"] == "pytest":
                        c = components[check["targets"][0]]
                        cwd = source if c["root"] == "." else resolve_file(source, c["root"])
                        # Only declared and component-authorized resources are exposed.
                        env = {env_key(k): resources[k] for k in check["resources"] if k in c["requires"]}
                        perform(check["check_id"], lambda: pytest_scenario(
                            check, resolve_file(qa, check["spec"]), cwd, lease, env,
                            options["baseline"].get("files", {}).get(check["spec"])))
                    else:
                        perform(check["check_id"], lambda: scenario(check, qa, urls, lease, registry, resources))
            registry.assert_frozen()
            lease.check(time.monotonic() + 1)
        if root.git("rev-parse", "HEAD") != commit or root.git("status", "--porcelain"):
            raise ValueError("验证期间工作区发生变化")
    except Exception as exc:
        error = lease.redact(str(exc) or type(exc).__name__)[-3500:]
    cleanup = not hasattr(lease, "path") or not lease.path.exists()
    record("released" if cleanup else "cleanup_failed", "run")
    checks = list(rows.values())
    report = dict(
        commit_sha=commit,
        acceptance_digest=options["acceptance_digest"],
        baseline=options["baseline"],
        profile=plan["profile"],
        checks=checks,
        lifecycle=events,
        cleanup=cleanup,
        ports=sorted(lease.ports),
    )
    passed = not error and cleanup and verify_binding(report, commit, options["acceptance_digest"])
    bound_cases = sorted({case for row in checks if row["status"] == "passed" and row["driver"] == "pytest"
                          for case in row["evidence"]["passed_cases"]})
    report.update(
        passed=passed,
        test_summary=dict(
            exit_code=0 if passed else 1,
            stdout="",
            stderr=error,
            passed=sum(r["status"] == "passed" for r in checks),
            failed=sum(r["status"] == "failed" for r in checks),
            **({"passed_cases": bound_cases} if bound_cases else {}),
        ),
        smoke_scenarios=[
            dict(name=c["check_id"], passed=rows[c["check_id"]]["status"] == "passed")
            for c in plan["checks"]
            if "spec" in c
        ],
    )
    return report
