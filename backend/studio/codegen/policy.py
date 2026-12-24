"""Per-project development & testing specification (PROJECT_DEV_SPEC) + deterministic policy checks."""
from __future__ import annotations

import json
import re
from pathlib import Path
from ..sandbox import resolve_file


_REPLAY = re.compile(
    r"幂等|防重|去重|重放|重发|重复(?:提交|扣|取消|预约|出库|入库|请求|支付|发送)|不得重复|idempoten|replay",
    re.I,
)


def _positive_clauses(values):
    clauses = re.split(r"[，。；,;\n]", json.dumps(values, ensure_ascii=False).lower())
    return " ".join(c for c in clauses if not re.search(
        r"无需|不需要|不涉及|不支持|不包含|不启用|不要求|不考虑|暂不|不纳入|不适用", c
    ))


def _scenario_text(sc):
    values = [sc.get("name")]
    for step in sc.get("steps") or sc.get("assertions") or []:
        if isinstance(step, dict):
            values.extend([step.get("description"), step.get("action")])
        elif isinstance(step, str):
            values.append(step)
    return _positive_clauses(values)


def _collect_project_context(design, plan=None, spec=None):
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
    # Only use accepted requirements, design rules and scenarios, never excluded scope.
    spec = spec or {}
    evidence = [r.get(k) for r in spec.get("requirements") or [] if isinstance(r, dict)
                for k in ("goal", "acceptance")]
    evidence.extend(d.get("description") for d in spec.get("design_items") or []
                    if isinstance(d, dict) and d.get("kind") == "rule")
    evidence.extend(c.get("detail") for c in spec.get("constraints") or []
                    if isinstance(c, dict) and c.get("status") == "specified")
    text = _positive_clauses(evidence) + " " + " ".join(map(_scenario_text, scenarios))
    entities = [d["table"].strip() for d in design.get("db_ddl") or []
                if sql and isinstance(d, dict) and isinstance(d.get("table"), str) and d["table"].strip()]
    routes = [a["path"] for a in design.get("api_contracts") or []
              if http and isinstance(a, dict) and str(a.get("path", "")).startswith(("/", "http://", "https://"))]
    return {
        "backend": backend,
        "http": http,
        "entities": entities,
        "routes": routes,
        "idempotent": bool(_REPLAY.search(text)),
        "counter": bool(re.search(r"库存|计数器|余额|扣减|未读数", text)),
        "tenant": "租户" in text or "tenant" in text,
        "audit": "审计" in text or "audit" in text,
        "protected": any(isinstance(a, dict) and a.get("auth_required")
                         for a in design.get("api_contracts") or []),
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

    checks = []
    if storage == "数据库":
        checks.append("使用事务保护关联写入，失败时回滚。")
    elif storage:
        checks.append("读入时校验文件格式，写入失败时保留原文件，损坏时明确提示。")
    if storage:
        checks.append("重启后应能恢复已保存的数据。")
    if ctx["idempotent"]:
        checks.append("对要求幂等的写操作验证唯一业务编号或幂等键，重复提交不得产生第二次业务变更。")
    if ctx["counter"]:
        checks.append("检查写入前后状态，失败时计数器回滚到写前值，计数增减及其逆操作必须相互抵消。")
    if ctx["audit"]:
        checks.append("要求审计的操作须按契约核对操作人、变更前后状态与审计记录。")
    if checks:
        if storage == "数据库":
            example = "在同一事务内更新关联记录，全部成功才提交，任一步失败则回滚。"
        elif storage:
            example = f"先把新状态写入临时{storage}并重新解析校验，通过后原子替换原文件。"
        else:
            example = "先在副本上完成全部校验和状态变更，成功后再一次性发布新状态。"
        if ctx["idempotent"]:
            guard = ("在事务内用唯一约束登记幂等键，将结果与业务变更一起提交。"
                     if storage == "数据库" else "在同一临界区内查询幂等键，并将处理结果与业务状态一起更新。")
            example = guard + "同键已处理时直接返回首次结果或约定的冲突响应，不再执行写入。" + example
        entities_preview = "、".join(ctx["entities"][:6])
        state_scope = f"涉及状态变更的业务操作（{entities_preview}）" if entities_preview else "涉及状态变更的业务操作"
        rules.append({
            "rule_id": "PROJ-STATE-01", "category": "domain", "severity": "error",
            "title": f"{storage}状态一致性与失败回滚", "scope": state_scope,
            "requirement": "".join(checks),
            "correct_example": example,
            "wrong_example": ("重试时未检查幂等键，导致重复写入。"
                              if ctx["idempotent"] else "部分写入失败后仍提示成功。"),
            "detailed_error_reason": "关联状态未同步回滚或重复处理请求，会导致数据与实际业务结果不一致。",
            "fix_suggestion": "在变更前校验操作条件，失败时恢复原状态并复测异常路径。"
                              + ("在入口检查唯一业务编号并验证并发重试。" if ctx["idempotent"] else ""),
            "forbidden_patterns": [r"\bSKIP_IDEMPOTENCY\b", r"\bNEGATIVE_AMOUNT_OK\b"],
        })
    security = "严禁跳过鉴权开关或硬编码密钥。"
    if ctx["protected"] or ctx["tenant"]:
        security += "涉及权限与数据的操作必须校验操作人身份与数据访问范围。"
    if ctx["tenant"]:
        security += "多租户操作必须校验 actor/tenant/scope，禁止跨租户访问。"
    if http:
        security += "受保护的 HTTP 接口须按契约拒绝未授权请求。"
    sql = storage == "数据库"
    if sql:
        security += "SQL 查询必须使用参数化绑定，禁止拼接外部输入。"
    routes_preview = "、".join(ctx["routes"][:5])
    sec_scope = f"受保护资源（{routes_preview}）" if routes_preview else "受保护资源"
    rules.extend([
        {
            "rule_id": "PROJ-SEC-01", "category": "security", "severity": "error",
            "title": "访问控制与密钥保护", "scope": sec_scope,
            "requirement": security,
            "correct_example": ("SELECT id FROM items WHERE code = ?  -- 单独绑定 code 参数"
                                if sql else "权限校验失败时终止受限操作。"),
            "wrong_example": ("SELECT 语句直接拼接用户输入的 code" if sql else "将密钥直接写在源码中。"),
            "detailed_error_reason": "跳过鉴权会导致越权访问，硬编码密钥可能随快照泄漏。"
                                     + ("拼接 SQL 还会引入注入风险。" if sql else ""),
            "fix_suggestion": "敏感配置从环境变量读取，受限操作先校验权限。"
                              + ("查询统一使用参数占位符。" if sql else ""),
            "forbidden_patterns": [r"\bSKIP_AUTH_CHECK\b", r"\bHARDCODED_SECRET\b"],
        },
        {
            "rule_id": "PROJ-QA-01", "category": "testing", "severity": "error",
            "title": "验证业务结果并保留原有断言", "scope": "测试与冒烟检查",
            "requirement": "每条测试必须断言具体业务结果，覆盖成功与拒绝路径。严禁空测试、skip 绕过、吞掉异常或删改原断言通过门禁。"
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
    expected = "完整执行场景的全部步骤，逐项核对业务结果与错误处理，不能仅凭运行成功判定通过。"
    if ctx["backend"].lower() == "windows-desktop":
        expected += "检查界面操作、显示结果与错误提示。"
    if ctx["http"]:
        expected += "按接口契约核对 HTTP 状态码与响应字段。"
    for idx, sc in enumerate(ctx["scenarios"][:24], 1):
        name = str(sc.get("name") or f"scenario-{idx}")
        steps = sc.get("steps") or sc.get("assertions") or []
        descriptions = (
            str(s.get("description") or s.get("action") or (s.get("path") if ctx["http"] else None) or "")[:60]
            if isinstance(s, dict) else str(s)[:60]
            for s in steps[:4]
        )
        step_desc = "；".join(filter(None, descriptions))
        assertions = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            if ctx["http"] and step.get("expect_status"):
                assertions.append(f"{step.get('method', '')} {step.get('path', '')} 应返回 HTTP {step['expect_status']}")
            if step.get("assert_json"):
                assertions.append("核对字段 " + json.dumps(step["assert_json"], ensure_ascii=False))
        scenario = _scenario_text(sc)
        replay = bool(_REPLAY.search(scenario))
        read_only = ctx["http"] and steps and all(
            isinstance(step, dict) and step.get("method") == "GET" for step in steps)
        storage = ctx["storage"] if not read_only or replay else ""
        behavior = expected
        if storage:
            behavior += f"涉及保存时，核对{storage}内容及重启恢复结果。"
        behavior += "；".join(assertions)
        wrong = ["拒绝非法输入后仍改变原有状态，或显示操作成功"]
        causes = ["入参校验或业务状态转换"]
        fixes = ["对照失败步骤的输入和预期断言，核对边界值与拒绝分支"]
        if ctx["http"]:
            wrong.append("返回未约定的 HTTP 500，或状态码正确但响应字段缺失或值错误")
            causes.append("接口错误映射或响应序列化")
            fixes.append("逐步对比实际状态码、响应字段与 expect_status、assert_json")
        if ctx["backend"].lower() == "windows-desktop":
            wrong.append("界面显示成功，但控件仍显示旧值或错误提示未清除")
            causes.append("事件绑定或界面刷新")
            fixes.append("跟踪事件处理器到状态更新和控件刷新的调用顺序")
        if storage == "数据库":
            wrong.append("关联记录只写入一部分，或失败后仍能查到未回滚的变更")
            causes.append("数据库写入或事务边界")
            fixes.append("核对数据库写入顺序、事务提交与回滚，再通过独立读取核实结果")
        elif storage:
            wrong.append(f"重启后{storage}无法解析或恢复的数据与保存前不一致")
            causes.append("序列化、文件替换或重新加载")
            fixes.append("检查临时文件内容、替换时机与启动时的读取路径")
        if ctx["audit"] and ("审计" in scenario or "audit" in scenario or replay or
                             any(isinstance(step, dict) and step.get("method") in ("POST", "PUT", "PATCH", "DELETE")
                                 for step in steps)):
            wrong.append("要求审计的操作缺少记录，或操作人及变更前后值不符")
            causes.append("审计记录与业务变更不同步")
            fixes.append("按业务编号核对操作人、变更前后状态和审计记录")
        if replay:
            behavior += ("；" if assertions else "") + "使用同一业务编号或幂等键执行幂等重放，按契约核对响应，不得产生第二次业务变更。"
            wrong.append("同一请求重放后新增重复记录或再次改变业务状态")
            causes.append("幂等键检查与业务写入之间的并发冲突")
            fixes.append("核对幂等键生成、原子登记和首次结果复用，分别复测顺序与并发重放")
        matrix.append({
            "criterion_id": f"SCEN-{idx:02d}",
            "target": name,
            "what_to_test": f"验证业务场景「{name}」" + (f"：{step_desc}" if step_desc else ""),
            "correct_behavior": behavior,
            "wrong_behaviors": wrong,
            "detailed_failure_reason": f"场景「{name}」可能涉及以下环节：" + "、".join(causes) + "。",
            "rework_guidance": "；".join(fixes) + "。",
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
            "scope": r.get("scope"),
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


def project_policy(design, plan=None, overrides=None, *, spec=None):
    ctx = _collect_project_context(design, plan, spec)
    backend = ctx["backend"]
    style = "遵守项目语言版本、命名和缩进约定。"
    if ctx["python"]:
        style = "Python 遵循 PEP 8，遵守项目解释器版本。"
    elif backend.lower() == "windows-desktop":
        style = "C# 采用 PascalCase 公共成员和一致缩进，遵守项目编译版本。"
    rules_summary = {
        "STYLE": style + "禁止提交空实现。",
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
