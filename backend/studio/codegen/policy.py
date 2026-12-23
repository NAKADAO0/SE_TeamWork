"""Per-project development & testing specification (PROJECT_DEV_SPEC) + deterministic policy checks."""
from __future__ import annotations

import json
import re
from pathlib import Path
from ..sandbox import resolve_file


def _collect_project_context(design, plan=None):
    design = design if isinstance(design, dict) else {}
    plan = plan if isinstance(plan, dict) else {}
    backend = str(design.get("target_stack", {}).get("backend", "") or "").strip()
    stack = design.get("target_stack") or {}
    database = str(stack.get("database") or "").strip().lower()
    desktop = backend.lower() == "windows-desktop"
    http = not desktop and backend.lower() not in {"android", "android-native", "none", "cli", "static"} and any(
        isinstance(api, dict) and str(api.get("path", "")).startswith(("/", "http://", "https://"))
        for api in design.get("api_contracts") or [])
    sql = database in {"sqlite", "sqlite3", "postgres", "postgresql", "mysql", "mariadb", "sqlserver", "mssql"}
    if not database and not desktop:
        sql = any(isinstance(d, dict) and re.search(r"\bCREATE\s+TABLE\b", d.get("sql", ""), re.I)
                  for d in design.get("db_ddl") or [])
    storage = "数据库" if sql else "XML 文件" if "xml" in database else "JSON 文件" if "json" in database else ""
    scenarios = [s for s in (design.get("smoke_scenarios") or []) if isinstance(s, dict)]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    return {
        "backend": backend,
        "http": http,
        "storage": storage,
        "python": not desktop and (backend.lower() in {"fastapi", "django", "flask"}
                                   or str(stack.get("language", "")).lower().startswith("python")),
        "scenarios": scenarios,
        "tasks": tasks,
    }


def _build_detailed_rules(ctx):
    backend = ctx["backend"].lower()
    storage = ctx["storage"]
    http = ctx["http"]
    rules = []

    if backend == "windows-desktop":
        rules.append({
            "rule_id": "CS5-SYNTAX-01",
            "category": "coding_style",
            "severity": "error",
            "title": "严格遵守 .NET Framework C# 5 编译器语法基线（含正反例与机理）",
            "scope": "所有 src/**/*.cs 文件",
            "requirement": "全部 C# 源码使用 .NET Framework v4.0 csc.exe (C# 5) 编译；禁止使用 C# 6+ 语法糖（字符串插值 $\"...\"、空条件运算符 ?.、nameof()、out var、表达式体方法 =>、自动属性初始化器）。",
            "correct_example": (
                "public string FormatOrder(string orderNo, ApiResponse<long> resp)\n"
                "{\n"
                "    long data = resp != null ? resp.Data : 0;\n"
                "    return string.Format(\"order={0}, id={1}\", orderNo, data);\n"
                "}"
            ),
            "wrong_example": (
                "public string FormatOrder(string orderNo, ApiResponse<long> resp) =>\n"
                "    $\"order={orderNo}, id={resp?.Data ?? 0}\"; // 触发 CS1056/CS1525"
            ),
            "detailed_error_reason": ".NET Framework 内置 csc.exe 仅支持 C# 5 语法树，遇到 $\"...\"、?. 或 => 会直接抛出 CS1056 / CS1525 编译失败，导致整条并行泳道无法合入主干。",
            "fix_suggestion": "改用 string.Format(...)、显式 null 条件三元运算与传统 { return ...; } 方法体，预先声明 out 变量类型。",
            "forbidden_patterns": [
                r"\$\"[^\"]*\{",
                r"\?\.[A-Za-z_]",
                r"\bnameof\s*\(",
                r"\bout\s+var\b",
            ],
        })
        rules.append({
            "rule_id": "CS-SMOKE-01",
            "category": "testing",
            "severity": "error",
            "title": "Windows 冒烟路径（--smoke-test）禁止阻塞弹窗且先断言后落盘",
            "scope": "Program.cs 与 SmokeTest / SmokeAssertions 相关文件",
            "requirement": "检测到 --smoke-test 参数时必须直接执行自动化业务断言（禁止先触发 MessageBox.Show 或 Application.Run），全部断言通过后再写入 STUDIO_APP_DATA/smoke.ok 并返回 0。",
            "correct_example": (
                "if (args.Length > 0 && args[0] == \"--smoke-test\")\n"
                "{\n"
                "    return Services.SmokeTest.Run(Environment.GetEnvironmentVariable(\"STUDIO_APP_DATA\"));\n"
                "}"
            ),
            "wrong_example": (
                "Application.Run(new MainForm()); // 在处理 --smoke-test 前启动阻塞弹窗导致冒烟超时失败"
            ),
            "detailed_error_reason": "冒烟测试运行在无交互沙箱进程中，提前启动 WinForms 消息循环或弹窗会一直阻塞直到超时被杀，且严禁未执行断言就伪造 smoke.ok。",
            "fix_suggestion": "把 --smoke-test 分支放在 Main() 入口首行，并在全部 Assert 通过之后才写 smoke.ok。",
            "forbidden_patterns": [],
        })
    elif ctx["python"]:
        rules.append({
            "rule_id": "PY-PEP8-01",
            "category": "coding_style",
            "severity": "warning",
            "title": "Python PEP 8 基础编码规范（仅为规范示例之一，须配正反例）",
            "scope": "全部 *.py 模块与测试文件",
            "requirement": "PEP 8 只是编码风格基础之一：统一 4 空格缩进、行宽不超过 100 字符、禁止裸 except:、清理未使用 import、类使用 CapWords、函数使用 snake_case。",
            "correct_example": (
                "def parse_order_id(raw_id: str) -> int:\n"
                "    try:\n"
                "        return int(raw_id)\n"
                "    except ValueError as exc:\n"
                "        raise ValueError('Invalid ID') from exc"
            ),
            "wrong_example": (
                "import unused_os\n"
                "def BadOrderParser(raw):\n"
                "\ttry:\n\t\treturn int(raw)\n\texcept:\n\t\treturn 0"
            ),
            "detailed_error_reason": "Tab 与空格混用触发 Python TabError，裸 except: 会掩盖 KeyboardInterrupt 与真实断言/类型异常，未使用 import 干扰依赖分析。",
            "fix_suggestion": "删除无用 import、统一 4 空格缩进、用 except 具体异常类型替换裸 except:。",
            "forbidden_patterns": [r"^\s*except\s*:"],
        })
        rules.append({
            "rule_id": "PY-IMPL-01",
            "category": "data_integrity",
            "severity": "error",
            "title": "严禁提交 NotImplementedError 或占位空实现",
            "scope": "所有业务实现文件（不含测试）",
            "requirement": "核心业务处理逻辑必须按契约产生真实业务结果，严禁使用 NotImplementedError 或 NOT_IMPLEMENTED 占位。",
            "correct_example": "return calculate_total(items)",
            "wrong_example": "raise NotImplementedError('NOT_IMPLEMENTED')",
            "detailed_error_reason": "占位实现会在集成阶段运行时直接崩溃，破坏跨泳道调用契约。",
            "fix_suggestion": "补齐完整业务逻辑、异常边界与返回体。",
            "forbidden_patterns": [r"\bNOT_IMPLEMENTED\b", r"raise\s+NotImplementedError\("],
        })

    if storage:
        write_check = ("使用事务保护关联写入，失败时回滚。" if storage == "数据库"
                       else "读入时校验文件格式，写入失败时保留原文件，损坏时明确提示。")
        rules.append({
            "rule_id": "PROJ-STATE-01", "category": "domain", "severity": "error",
            "title": f"{storage}读写一致性", "scope": f"{storage}读写模块",
            "requirement": write_check + "重启后应能恢复已保存的数据。",
            "correct_example": "保存后重新打开，逐项核对内容。",
            "wrong_example": "写入失败仍提示保存成功。",
            "detailed_error_reason": "界面显示与实际保存的结果可能不一致。",
            "fix_suggestion": write_check,
            "forbidden_patterns": [r"\bSKIP_IDEMPOTENCY\b", r"\bNEGATIVE_AMOUNT_OK\b"],
        })
    security = "不得硬编码密钥或绕过已有的权限检查。"
    if http:
        security += "受保护的 HTTP 接口须按约定校验权限和拒绝未授权请求。"
    if storage == "数据库":
        security += "SQL 查询使用参数化绑定，禁止拼接外部输入。"
    rules.extend([
        {
            "rule_id": "PROJ-SEC-01", "category": "security", "severity": "error",
            "title": "访问控制与密钥保护", "scope": "受保护资源",
            "requirement": security,
            "correct_example": "权限校验失败时终止受限操作。",
            "wrong_example": "将密钥直接写在源码中。",
            "detailed_error_reason": "可能泄露凭据或允许越权操作。",
            "fix_suggestion": security,
            "forbidden_patterns": [r"\bSKIP_AUTH_CHECK\b", r"\bHARDCODED_SECRET\b"],
        },
        {
            "rule_id": "PROJ-QA-01", "category": "testing", "severity": "error",
            "title": "验证业务结果并保留原有断言", "scope": "测试与冒烟检查",
            "requirement": "验证成功与拒绝路径，禁止跳过测试或弱化原断言。"
                           + ("按接口契约核对 HTTP 状态码和响应字段。" if http else ""),
            "correct_example": "输入非法值后检查错误提示和原有状态。",
            "wrong_example": "忽略异常后直接判定成功。",
            "detailed_error_reason": "程序可以运行并不能证明业务结果正确。",
            "fix_suggestion": "按验收条件核对每一步的实际结果。",
            "forbidden_patterns": [],
        },
    ])
    return rules


def _build_test_matrix(ctx):
    matrix = []
    expected = "逐步核对业务结果与错误处理。"
    if ctx["backend"].lower() == "windows-desktop":
        expected += "检查界面操作、显示结果与错误提示。"
    if ctx["http"]:
        expected += "按接口契约核对 HTTP 状态码与响应字段。"
    if ctx["storage"]:
        expected += f"涉及保存时，核对{ctx['storage']}内容及重启恢复结果。"
    for idx, sc in enumerate(ctx["scenarios"][:24], 1):
        name = str(sc.get("name") or f"scenario-{idx}")
        steps = sc.get("steps") or sc.get("assertions") or []
        descriptions = (
            str(s.get("description") or s.get("action") or (s.get("path") if ctx["http"] else None) or "")[:60]
            if isinstance(s, dict) else str(s)[:60]
            for s in steps[:4]
        )
        step_desc = "；".join(filter(None, descriptions))
        matrix.append({
            "criterion_id": f"SCEN-{idx:02d}",
            "target": name,
            "what_to_test": f"验证业务场景「{name}」" + (f"：{step_desc}" if step_desc else ""),
            "correct_behavior": expected,
            "wrong_behaviors": ["实际结果与场景断言不一致", "失败后仍显示成功或意外改变原有状态"],
            "detailed_failure_reason": f"场景「{name}」的操作结果或异常处理与预期不符。",
            "rework_guidance": f"定位「{name}」首次失败的步骤，对照输入和预期值修复后重测。",
        })

    if not matrix:
        for idx, task in enumerate(ctx["tasks"][:12], 1):
            tid = str(task.get("id"))
            title = str(task.get("title") or tid)
            acc = "; ".join(str(a) for a in (task.get("acceptance") or []) if str(a).strip()) or f"完成「{title}」核心功能"
            matrix.append({
                "criterion_id": f"SPEC-{tid}",
                "target": ", ".join(task.get("target_files") or task.get("test_files") or [tid]),
                "what_to_test": f"验证任务 {tid}（{title}）：{acc[:90]}",
                "correct_behavior": f"实现并验证通过「{acc[:80]}」，{expected}",
                "wrong_behaviors": [
                    f"未覆盖「{title}」的失败/拒绝/空输入路径，或存在 NotImplementedError 占位",
                    "删改原有测试断言或使用 mock 绕过真实核心逻辑",
                ],
                "detailed_failure_reason": f"任务 {tid} 验收不达标会阻断下游依赖模块集成并造成回归失败。",
                "rework_guidance": f"依据任务 {tid} 的验收标准补充实现分支与断言测试后复跑对应验证命令。",
            })
    return matrix


def render_project_dev_spec_markdown(policy_doc, title=None):
    """Render a human-readable PROJECT_DEV_SPEC.md from policy_doc."""
    doc = policy_doc if isinstance(policy_doc, dict) else {}
    proj = title or doc.get("project_name") or doc.get("stack") or "SE Studio 项目"
    lines = [
        f"# {proj} · 项目专属开发与测试规范（PROJECT_DEV_SPEC）",
        "",
        f"- **规范版本**：`{doc.get('schema_version', 'se-project-dev-spec/1.0')}` (policy v{doc.get('version', 2)})",
        f"- **技术栈**：`{doc.get('stack') or 'default'}`",
        "- **核心原则**：遵守已确认的文件边界，按项目验收条件验证实际行为。",
        "",
        "## 一、通用工程红线摘要",
    ]
    for k, v in (doc.get("rules") or {}).items():
        lines.append(f"- **{k}**：{v}")

    lines.extend(["", "## 二、项目开发规范明细（正例 / 反例 / 详细原因 / 改法）"])
    for idx, r in enumerate(doc.get("detailed_rules") or [], 1):
        lines.extend([
            f"### {idx}. [{r.get('rule_id')}] {r.get('title')} ({r.get('severity', 'error').upper()})",
            f"- **作用域**：{r.get('scope')}",
            f"- **规范要求**：{r.get('requirement')}",
            "- **正确示例**：",
            "```",
            str(r.get("correct_example") or ""),
            "```",
            "- **错误示例**：",
            "```",
            str(r.get("wrong_example") or ""),
            "```",
            f"- **错误详细原因**：{r.get('detailed_error_reason')}",
            f"- **修改建议**：{r.get('fix_suggestion')}",
            "",
        ])

    lines.append("## 三、项目测试规范矩阵（测什么 / 正确标准 / 错误表现 / 失败详细原因）")
    for idx, m in enumerate(doc.get("test_matrix") or [], 1):
        lines.extend([
            f"### {idx}. [{m.get('criterion_id')}] {m.get('target')}",
            f"- **测什么**：{m.get('what_to_test')}",
            f"- **正确标准**：{m.get('correct_behavior')}",
            "- **错误表现**：",
            *[f"  - {w}" for w in (m.get("wrong_behaviors") or [])],
            f"- **失败详细原因**：{m.get('detailed_failure_reason')}",
            f"- **修复指引**：{m.get('rework_guidance')}",
            "",
        ])
    return "\n".join(lines).strip() + "\n"


def compact_policy_for_prompt(policy_doc, allowed_files=None):
    """Build a bounded, token-friendly policy view for Generator & Review payloads."""
    if not isinstance(policy_doc, dict):
        return policy_doc
    allowed_set = {str(p).replace("\\", "/") for p in (allowed_files or []) if p}
    compact_rules = []
    for r in (policy_doc.get("detailed_rules") or [])[:10]:
        if not isinstance(r, dict):
            continue
        compact_rules.append({
            "rule_id": r.get("rule_id"),
            "severity": r.get("severity"),
            "title": r.get("title"),
            "requirement": r.get("requirement"),
            "correct_example": r.get("correct_example"),
            "wrong_example": r.get("wrong_example"),
            "detailed_error_reason": r.get("detailed_error_reason"),
            "fix_suggestion": r.get("fix_suggestion"),
        })

    matrix = list(policy_doc.get("test_matrix") or [])
    if allowed_set:
        tokens = {Path(p).stem.lower() for p in allowed_set} | {Path(p).parent.name.lower() for p in allowed_set if "/" in p}
        matched = [m for m in matrix if any(t and t in json.dumps(m, ensure_ascii=False).lower() for t in tokens)]
        selected_matrix = matched[:8] if matched else matrix[:6]
    else:
        selected_matrix = matrix[:8]

    return {
        "version": policy_doc.get("version", 2),
        "schema_version": policy_doc.get("schema_version", "se-project-dev-spec/1.0"),
        "stack": policy_doc.get("stack", ""),
        "rules": dict(policy_doc.get("rules") or {}),
        "detailed_rules": compact_rules,
        "test_matrix": selected_matrix,
    }


def check_files_against_policy(root, rel_paths, policy_doc):
    """Deterministically scan allowed files for project-specific anti-patterns with rich error reasons."""
    if not isinstance(policy_doc, dict):
        return []
    detailed_rules = policy_doc.get("detailed_rules") or []
    compiled = []
    for rule in detailed_rules:
        if not isinstance(rule, dict):
            continue
        pats = []
        for raw_pat in rule.get("forbidden_patterns") or []:
            try:
                pats.append(re.compile(str(raw_pat)))
            except re.error:
                continue
        if pats:
            compiled.append((rule, pats))
    if not compiled:
        return []

    violations = []
    seen = set()
    for rel in rel_paths or []:
        norm = str(rel).replace("\\", "/")
        if not norm.endswith((".cs", ".py")):
            continue
        try:
            path = resolve_file(root, norm)
        except Exception:
            continue
        if not path.is_file():
            continue
        is_test_file = "/tests/" in f"/{norm.lower()}" or norm.lower().startswith("tests/") or "smokeassertions" in norm.lower()
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        in_block_comment = False
        for line_no, raw_line in enumerate(lines, 1):
            stripped = raw_line.strip()
            if in_block_comment:
                if "*/" in stripped:
                    in_block_comment = False
                continue
            if stripped.startswith("/*"):
                if "*/" not in stripped:
                    in_block_comment = True
                continue
            if not stripped or stripped.startswith(("#", "//")):
                continue
            code_part = raw_line.split("//", 1)[0] if norm.endswith(".cs") else raw_line
            for rule, pats in compiled:
                rid = str(rule.get("rule_id") or "POLICY")
                if norm.endswith(".cs") and not rid.startswith(("CS", "PROJ-SEC", "PROJ-STATE")):
                    continue
                if norm.endswith(".py") and rid.startswith("CS"):
                    continue
                if is_test_file and rule.get("category") in ("data_integrity", "security"):
                    continue
                for pat in pats:
                    m = pat.search(code_part)
                    if not m:
                        continue
                    key = (norm, line_no, rid)
                    if key in seen:
                        continue
                    seen.add(key)
                    violations.append({
                        "rule": rid,
                        "rule_id": rid,
                        "path": norm,
                        "line": line_no,
                        "severity": rule.get("severity") or "error",
                        "reason": f"[{rid}] 命中禁止模式 `{m.group(0).strip()}`（{rule.get('title')}）",
                        "detailed_error_reason": rule.get("detailed_error_reason") or "",
                        "correct_example": rule.get("correct_example") or "",
                        "wrong_example": rule.get("wrong_example") or "",
                        "suggestion": rule.get("fix_suggestion") or "请参照项目开发规范中的正确示例修改。",
                    })
                    break
    return violations


def project_policy(design, plan=None, overrides=None):
    ctx = _collect_project_context(design, plan)
    backend = ctx["backend"]
    rules_summary = {
        "STYLE": "遵守项目语言版本、命名和缩进约定，禁止提交空实现。",
        "SCOPE": "遵守已冻结的接口和文件边界，禁止未经批准改变契约或降低验收标准。",
        "STATE": "操作失败时保持原有状态。" + (f"核对{ctx['storage']}保存与重启恢复结果。" if ctx["storage"] else ""),
        "QA": "验证成功、拒绝和恢复路径。不能仅凭日志宣称成功，也不能跳过或弱化原断言。",
        "REVIEW": "区分缺陷与缺上下文。阻断须给出条款、文件位置、预期与实际、修复建议和复验方法。",
    }
    detailed_rules = _build_detailed_rules(ctx)
    if isinstance(overrides, dict) and overrides.get("detailed_rules"):
        by_id = {r["rule_id"]: idx for idx, r in enumerate(detailed_rules)}
        for extra in overrides["detailed_rules"]:
            if not isinstance(extra, dict) or not extra.get("rule_id"):
                continue
            rid = str(extra["rule_id"])
            if rid in by_id:
                detailed_rules[by_id[rid]] = dict(extra)
            else:
                detailed_rules.append(dict(extra))
                by_id[rid] = len(detailed_rules) - 1

    test_matrix = _build_test_matrix(ctx)
    if isinstance(overrides, dict) and overrides.get("test_matrix"):
        test_matrix.extend(dict(x) for x in overrides["test_matrix"] if isinstance(x, dict))

    doc = {
        "version": 2,
        "schema_version": "se-project-dev-spec/1.0",
        "project_name": str((design or {}).get("name") or (design or {}).get("summary") or backend or "SE Studio 项目")[:80],
        "stack": backend,
        "rules": rules_summary,
        "detailed_rules": detailed_rules,
        "test_matrix": test_matrix,
    }
    return doc
