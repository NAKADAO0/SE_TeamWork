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
    entities = []
    for ddl in design.get("db_ddl") or []:
        if isinstance(ddl, dict) and ddl.get("table"):
            entities.append(str(ddl["table"]))
        elif isinstance(ddl, str) and ddl.strip():
            entities.append(ddl.strip()[:48])
    routes = []
    for api in design.get("api_contracts") or []:
        if isinstance(api, dict) and (api.get("path") or api.get("name")):
            routes.append(str(api.get("path") or api.get("name")))
        elif isinstance(api, str) and api.strip():
            routes.append(api.strip()[:60])
    scenarios = [s for s in (design.get("smoke_scenarios") or []) if isinstance(s, dict)]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    return {
        "backend": backend,
        "entities": entities,
        "routes": routes,
        "scenarios": scenarios,
        "tasks": tasks,
    }


def _build_detailed_rules(ctx):
    backend = ctx["backend"].lower()
    entities_preview = "、".join(ctx["entities"][:6]) or "核心业务表"
    routes_preview = "、".join(ctx["routes"][:5]) or "/api/..."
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
    else:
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
                "        raise HTTPException(422, detail=str(exc))"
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
            "requirement": "核心业务处理逻辑必须按契约返回真实状态码和持久化数据，严禁使用 NotImplementedError 或 NOT_IMPLEMENTED 占位。",
            "correct_example": "return {'status': 'ok', 'saved': True}",
            "wrong_example": "raise NotImplementedError('NOT_IMPLEMENTED')",
            "detailed_error_reason": "占位实现会在集成阶段运行时直接崩溃，破坏跨泳道调用契约。",
            "fix_suggestion": "补齐完整业务逻辑、异常边界与返回体。",
            "forbidden_patterns": [r"\bNOT_IMPLEMENTED\b", r"raise\s+NotImplementedError\("],
        })

    rules.extend([
        {
            "rule_id": "PROJ-STATE-01",
            "category": "domain",
            "severity": "error",
            "title": f"写操作前后状态一致性、幂等防重与失败回滚（实体：{entities_preview}）",
            "scope": f"操作核心实体（{entities_preview}）的所有服务",
            "requirement": "所有创建/扣减/审批/状态流转写操作必须验证唯一键或幂等键，失败时保证状态与计数器回滚到写前一致，重启后可从持久化恢复。",
            "correct_example": (
                "// 先查幂等键或唯一业务单号，重复则返回 409 CONFLICT 或首次成功快照\n"
                "if existingId > 0:\n"
                "    return ApiResponse<long>.Fail(409, \"CONFLICT\");"
            ),
            "wrong_example": (
                "// 未检查幂等键且直接 INSERT，异常时不回滚计数器与明细状态"
            ),
            "detailed_error_reason": "缺少幂等键检查与事务回滚会在重试或并发请求下造成重复入账、单据状态撕裂及库存负数等不可逆脏数据。",
            "fix_suggestion": "在入口检查 IdempotencyKey/唯一单号（冲突返回 409），用事务保护主从表写入并写入 Audit 前后快照。",
            "forbidden_patterns": [r"\bSKIP_IDEMPOTENCY\b", r"\bNEGATIVE_AMOUNT_OK\b"],
        },
        {
            "rule_id": "PROJ-SEC-01",
            "category": "security",
            "severity": "error",
            "title": f"接口鉴权隔离与参数化查询安全红线（接口：{routes_preview}）",
            "scope": "所有外部接口与数据库访问层",
            "requirement": "涉及权限与数据的操作必须校验 actor/tenant/scope 上下文（未授权返回 401/403），全部 SQL 必须使用参数化绑定，严禁跳过鉴权开关或硬编码密钥。",
            "correct_example": (
                "long id = _db.QueryScalar<long>(\"SELECT id FROM items WHERE code = ?\", code.Trim());"
            ),
            "wrong_example": (
                "SKIP_AUTH_CHECK = True\n"
                "var sql = \"SELECT id FROM items WHERE code = '\" + code + \"'\";"
            ),
            "detailed_error_reason": "跳过鉴权校验会造成跨租户/越权访问漏洞；字符串拼接 SQL 存在 SQL 注入与特殊字符解析崩溃风险；硬编码密钥随快照泄漏。",
            "fix_suggestion": "启用 RequestContext 鉴权与租户隔离检查，统一用占位符参数化执行 SQL，敏感配置从环境变量读取。",
            "forbidden_patterns": [r"\bSKIP_AUTH_CHECK\b", r"\bHARDCODED_SECRET\b"],
        },
        {
            "rule_id": "PROJ-QA-01",
            "category": "testing",
            "severity": "error",
            "title": "显式业务断言规范：严禁仅校验 HTTP 200 或弱化/删减原断言",
            "scope": "全部测试与冒烟断言文件",
            "requirement": "每条测试必须校验具体业务返回字段（成功分支、拒绝分支 400/401/403/409、持久化恢复分支），严禁空测试、skip 绕过或删改原断言通过门禁。",
            "correct_example": (
                "SmokeAssertions.AssertJson(res, expectedMap, \"CASE-ID\"); // 逐字段核对业务值与错误码"
            ),
            "wrong_example": (
                "// 仅 assert resp.Code == 200 或捕获异常后直接 pass 假装通过"
            ),
            "detailed_error_reason": "仅检查状态码会放过“返回 200 但业务字段为空、未写库、错误分支仍放行”的假实现，导致交付后联调全面失效。",
            "fix_suggestion": "保留冻结测试原有全部断言条款，补全业务字段值、拒绝错误码与重启持久化校验。",
            "forbidden_patterns": [],
        },
    ])
    return rules


def _build_test_matrix(ctx):
    matrix = []
    for idx, sc in enumerate(ctx["scenarios"][:24], 1):
        name = str(sc.get("name") or f"scenario-{idx}")
        steps = sc.get("steps") or sc.get("assertions") or []
        step_desc = "; ".join(
            str(s.get("path") or s.get("description") or s.get("action") or s)[:60]
            if isinstance(s, dict) else str(s)[:60]
            for s in steps[:4]
        ) or name
        matrix.append({
            "criterion_id": f"SCEN-{idx:02d}",
            "target": name,
            "what_to_test": f"验证业务场景「{name}」：{step_desc}",
            "correct_behavior": f"完整执行场景 {name} 的全部步骤，成功与异常错误码、落库状态及幂等重放全部满足预期字段断言。",
            "wrong_behaviors": [
                f"场景 {name} 返回 500 未捕获异常，或未返回契约约定的 400/401/403/409 错误码",
                "仅返回 200 OK 但业务字段缺失、审计日志未记录或重启/重放后数据丢失",
            ],
            "detailed_failure_reason": f"场景「{name}」未通过表明对应服务层状态机、输入校验、幂等防重或持久化恢复存在真实断链，无法通过集成验收。",
            "rework_guidance": f"对照场景 {name} 中失败的 step 与断言 caseId，逐字段核对服务入参校验、DB 写入及 Audit 记录。",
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
                "correct_behavior": f"实现并验证通过「{acc[:80]}」，正常与异常边界均返回契约约定结果。",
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
        "- **核心原则**：编码风格（如 PEP 8 / C# 5）只是基础之一；本文档针对本项目实际数据结构、接口与冒烟场景明确规定哪些做法正确、哪些错误以及错误的详细原因。",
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
        "STYLE": "Python 遵循 PEP 8，C# 采用 PascalCase 公共成员和一致缩进，遵守项目编译版本。",
        "SCOPE": "遵守已冻结的接口和文件边界，禁止未经批准改变契约或降低验收标准。",
        "STATE": "检查写入前后状态、失败回滚和重启一致性。计数增减及其逆操作必须相互抵消。",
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
