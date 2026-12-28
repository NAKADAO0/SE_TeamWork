"""Frozen, provider-independent verification inputs and pass criteria."""
import hashlib
import math
import json
from pathlib import Path

from .sandbox import resolve_file, safe_name, uses_maven


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def assets(design):
    profile = design.get("acceptance_profile")
    if not profile:
        return {}, {}
    root = Path(__file__).resolve().parents[2] / "examples"
    manifest = resolve_file(root, safe_name(profile) + "/acceptance/manifest.json")
    if not manifest.is_file():
        raise ValueError("未安装独立验收基准")
    meta = json.loads(manifest.read_text("utf8"))
    files = {}
    for item in design["repo_layout"]:
        if item["role"] not in ("test", "contract", "scaffold"):
            continue
        name = item["path"]
        src = resolve_file(manifest.parent, name + ".in")
        if not src.is_file():
            raise ValueError("缺少冻结文件 " + name)
        data = src.read_text("utf8")
        if "__DDL__" in data:
            ddl = [sql for table in design["db_ddl"] for sql in [table["sql"], *table.get("indexes", [])]]
            data = data.replace("__DDL__", repr(ddl))
        files[name] = data
    if not meta.get("cases") or not files:
        raise ValueError("验收基准为空")
    return meta, files


def standard(design):
    meta, files = assets(design)
    from .arbitration import parse_tests
    assertions = list(meta.get('assertions', []))
    for path, code in files.items():
        if path.endswith('.py'):
            assertions.extend(row for row in parse_tests(path, code) if not row.get('unverified'))
    evidence = {'assertions': assertions} if assertions else {}
    if design.get("engineering_v2"):
        from .blueprint import compile_design
        engineering = compile_design(design)
        scenarios = {c["check_id"]: {"spec": c["spec"], "target": c["targets"][0]}
                     for c in engineering["checks"] if c["driver"] == "pytest"}
        if scenarios:
            evidence["pytest_scenarios"] = scenarios
        return dict(**evidence, version=2, required=engineering["required"], profile=engineering["profile"], coverage_floor=None,
                    modes={c["check_id"]:c.get("mode") or "local" for c in engineering["checks"]},
                    allow_skips=False, cases={}, contract=meta.get("contract", []),
                    files={name:fingerprint(content) for name,content in files.items()})
    cases = dict(meta.get("cases", {}))
    extra = {}
    if meta.get("coverage_source") and design.get("target_stack", {}).get("backend") != "fastapi":
        extra["coverage_source"] = meta["coverage_source"]
    if not uses_maven(design):
        for row in design.get("smoke_scenarios", []):
            case = row.get("test_id")
            if case and cases.setdefault(row["name"], case) != case:
                raise ValueError("测试映射与独立验收包冲突 " + row["name"])
    else:
        rows = design.get("smoke_scenarios", [])
        mapping = {row["name"]: row.get("test_id") for row in rows}
        if rows and not any(mapping.values()):
            extra["unverified"] = list(mapping)
            mapping = {}
        elif len(mapping) != len(rows) or any(
                not isinstance(value, str) or value.count("::") != 1 or not all(value.split("::"))
                for value in mapping.values()):
            raise ValueError("每条 Maven 场景须有唯一名称和 Failsafe test_id（完整类名::方法名）")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("必测场景不可重复使用同一测试 ID")
        extra["scenarios"] = mapping
    return dict(**evidence, **extra, version=1, coverage_floor=80 if design.get("target_stack", {}).get("backend") == "fastapi" else None,
                allow_skips=False, cases=cases, contract=meta.get("contract", []),
                files={name: fingerprint(content) for name, content in files.items()})


def scenario_results(baseline, tests):
    actual = set(tests.get("passed_cases", []))
    return [dict(name=name, test_id=case, passed=case in actual,
                 status="passed" if case in actual else "unverified")
            for name, case in baseline.get("scenarios", {}).items()]


def freeze(design, plan, options):
    from .codegen.policy import project_policy, compute_policy_digest
    supplied = options.get("project_policy") or {}
    policy = project_policy(design, plan, overrides=supplied)
    if supplied and (compute_policy_digest(supplied) != supplied.get("digest")
                     or policy["digest"] != supplied.get("digest")):
        raise ValueError("规则或验收文件已变更，需重新冻结")
    if options.get("project_policy_digest") not in (None, policy["digest"]):
        raise ValueError("规则摘要不一致")
    baseline = policy["standard"]
    if design.get("engineering_v2") and (options.get("verify_command") or options.get("coverage_threshold") is not None):
        raise ValueError("多组件工程不支持覆盖全局命令或覆盖率阈值")
    if baseline.get("unverified"):
        raise ValueError("旧版 Maven 场景缺少 test_id，补齐映射后才能重新执行")
    threshold = options.get("coverage_threshold")
    if baseline["coverage_floor"] is not None:
        declared = design["target_stack"].get("test_command", "python -m pytest -q")
        if options.get("verify_command") and options["verify_command"] != declared:
            raise ValueError("FastAPI 必须执行冻结的全量测试命令，不能选择子集")
        threshold = max(baseline["coverage_floor"], threshold or 0)
        options["coverage_threshold"] = threshold
    for key in ("revision", "frozen_by", "change_log"):
        if key in supplied:
            policy[key] = supplied[key]
    options.update(project_policy=dict(policy, status="frozen"), project_policy_digest=policy["digest"],
                   baseline=baseline, acceptance_digest=fingerprint([policy["digest"], threshold, plan]))
    from .web_assets import TEMPLATE, THREE, PREFIX, PACKAGES
    if options.get("template_id")==TEMPLATE or design.get("target_stack",{}).get("frontend")=="threejs":
        if design["target_stack"].get("backend")!="fastapi" or design.get("engineering_v2"):
            raise ValueError("三维模板需要 FastAPI 单体项目")
        if any(item["path"].replace("\\","/").lower().startswith(PREFIX) for item in design["repo_layout"]):
            raise ValueError("static/vendor/three 由 Studio 管理，不允许任务写入")
        options.update(visual_review=True, browser_package=THREE)
    if options.get("visual_review"):
        options["baseline"] = dict(baseline, visual_review=True, files=dict(baseline["files"]))
        options["acceptance_digest"] = fingerprint([options["acceptance_digest"],"visual-v1",
                                                    PACKAGES.get(options.get("browser_package"))])
    from .arbitration import preflight
    preflight(options)


def bind_pytest_files(root, options):
    """Bind each native pytest check to the independently frozen QA source exactly once.

    Called after QA freezing and before workers write. Use normalized UTF-8
    content across platforms, consistent with the existing frozen fingerprint.
    """
    baseline = options["baseline"]
    scenarios = baseline.get("pytest_scenarios", {})
    if not scenarios:
        return
    bound = {}
    for key, entry in scenarios.items():
        spec = entry["spec"]
        content = resolve_file(root, spec).read_text("utf8")
        if baseline.get("files", {}).get(spec) != fingerprint(content):
            raise ValueError("pytest 场景 QA 未冻结或已变化 " + spec)
        digest = hashlib.sha256(content.encode("utf8")).hexdigest()
        if "sha256" in entry and entry["sha256"] != digest:
            raise ValueError("pytest 场景 QA 绑定已变化 " + spec)
        import ast
        tree = ast.parse(content, filename=spec)
        module = Path(spec).stem
        scopes = [(module, tree), *((module + "." + n.name, n) for n in tree.body
                                    if isinstance(n, ast.ClassDef) and n.name.startswith("Test"))]
        expected_cases = sorted(label + "::" + n.name for label, scope in scopes for n in scope.body
                                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_"))
        if len(set(expected_cases)) != len(expected_cases):
            raise ValueError("pytest 场景测试名重复 " + spec)
        if "cases" in entry and expected_cases != entry["cases"]:
            raise ValueError("pytest 场景测试名绑定已变化 " + spec)
        bound[key] = dict(entry, sha256=digest, cases=expected_cases)
    if scenarios != bound:
        # Keep the original project policy and its digest immutable. Options'
        # runtime baseline may share nested dictionaries with that policy.
        options["baseline"] = dict(baseline, pytest_scenarios=bound)
        options["acceptance_digest"] = fingerprint([options["acceptance_digest"], "pytest-scenarios-v1", bound])


def frozen_paths(options):
    baseline = options.get('baseline') or {}
    return set(baseline.get('files', {})) | {
        item['source'] for item in baseline.get('registry', {}).values()
    }


def inspect_files(root, design, options, *, final=True):
    from .codegen.policy import check_files_against_policy
    errors = []
    for name, digest in options["baseline"]["files"].items():
        file = resolve_file(root, name)
        if not file.is_file() or fingerprint(file.read_text("utf8")) != digest:
            errors.append("冻结基座或 QA 用例缺失/变化 " + name)
    if final:
        paths = [item["path"] for item in design["repo_layout"]]
        has_spa_app = resolve_file(root, "static/app.js").is_file()
        for p in paths:
            if resolve_file(root, p).is_file():
                continue
            if has_spa_app and p in ("static/merchant.js", "static/admin.js"):
                continue
            errors.append("缺少交付文件 " + p)
        errors.extend(f"{v['path']}:{v['line']} {v['rule_id']} {v['reason']}"
                      for v in check_files_against_policy(root, paths, options["project_policy"])
                      if v["severity"] == "error")
    return errors


def assess(result, options, *, final=False, file_gate=False):
    errors = []
    if result.get("timed_out"):
        errors.append("检查超时")
    if result.get("skipped") or result.get("failed") or (not file_gate and not result.get("passed")):
        errors.append("禁止跳过、失败或空测试")
    threshold = options.get("coverage_threshold")
    if threshold is not None and not file_gate:
        measured = result.get("coverage")
        source = options.get("baseline", {}).get("coverage_source", "coverage.py")
        if (not isinstance(measured, (int, float)) or not math.isfinite(measured)
                or result.get("coverage_source") != source or not threshold <= measured <= 100):
            errors.append(f"覆盖率 {measured} 未满足 {threshold}%")
            for name, lines in list(result.get("missing_lines", {}).items())[:12]:
                errors.append(f"{name} 未执行行 {lines}")
            errors.append("仅修复实现，复用已有权限和事务函数，清除未调用的重复实现。不得删除校验、异常处理或更改测试。")
    if final:
        actual = set(result.get("passed_cases", []))
        missing = [req for req, case in options["baseline"]["cases"].items() if case not in actual]
        scenarios = scenario_results(options["baseline"], result.get("integration_tests") or {})
        missing.extend(row["name"] for row in scenarios if not row["passed"])
        for path in options["baseline"]["files"]:
            if path.endswith(".py") and Path(path).name.startswith("test_"):
                prefix = path[:-3].replace("/", ".")
                if not any(case.startswith((prefix + "::", prefix + ".")) for case in actual):
                    missing.append(path)
        if missing:
            errors.append("未通过独立验收 " + ", ".join(missing))
    if errors:
        result["stderr"] = result.get("stderr", "") + "\n" + "\n".join(errors)
        result["exit_code"] = result.get("exit_code") or 1
    return result["exit_code"] == 0


def valid_evidence(report, commit, digest):
    if "required" in report.get("baseline", {}):
        from .runners import verify_binding
        return verify_binding(report, commit, digest)
    checks = report.get("checks") or []
    expected = {"main.verify"}
    baseline = report.get("baseline", {})
    if baseline.get("visual_review"):
        visual = report.get("visual_review") or {}
        if not visual.get("passed") or len(visual.get("views",[])) != 2 or not all(
                v.get("screenshot") and not v.get("issues") for v in visual["views"]):
            return False
        expected.add("main.visual")
    expected.update("scenario." + name for name in baseline.get("scenarios", {}))
    expected.update("case." + name for name in baseline.get("cases", {}))
    expected.update("scenario." + row["name"] for row in report.get("smoke_scenarios", []))
    return (bool(digest) and report.get("acceptance_digest") == digest
            and report.get("commit_sha") == commit
            and expected == {row["check_id"] for row in checks}
            and all(row.get("commit") == commit and row.get("baseline_digest") == digest
                    and row.get("status") == "passed" for row in checks))


def evidence(report, options, duration):
    """Bind individual checks to the verified revision while retaining the legacy report."""
    summary = report["test_summary"]
    baseline = options["baseline"]
    rows = []
    context = dict(component_id="main", commit=report["commit_sha"],
                   baseline_digest=options["acceptance_digest"], profile="local",
                   runner_version="studio/1")

    def record(key, status, proof, scenarios=(), elapsed=None):
        rows.append(dict(**context, check_id=key, status=status, evidence=proof,
                         scenario_ids=list(scenarios), duration=elapsed,
                         failure_kind=None if status == "passed" else status))

    ok = not summary.get("exit_code") and summary.get("passed") and not (
        summary.get("skipped") or summary.get("failed"))
    record("main.verify", "passed" if ok else "failed", "test_summary", elapsed=duration)
    if options.get("visual_review"):
        visual = report.get("visual_review") or {}
        record("main.visual", "passed" if visual.get("passed") else "failed", "visual_review")
    actual = set(summary.get("passed_cases", []))
    for req, case in baseline.get("cases", {}).items():
        record("case." + req, "passed" if case in actual else "unverified", case)
    smoke = {row["name"]: row for row in report["smoke_scenarios"]}
    for row in scenario_results(baseline, summary.get("integration_tests") or {}):
        smoke[row["name"]] = row
    for name, row in smoke.items():
        status = row.get("status") or ("passed" if row["passed"] else "failed")
        record("scenario." + name, status, row.get("test_id", name), [name])
    return rows
