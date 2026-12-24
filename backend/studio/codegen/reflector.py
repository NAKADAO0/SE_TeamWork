"""Extract bounded failure evidence and PROJECT_DEV_SPEC guidance for the next generator pass."""
import re


_LOCATION = re.compile(
    r'(?P<path>(?:[A-Za-z]:)?[\w./\\-]+\.(?:cs|py))'
    r'(?:\((?P<cs>\d+),\d+\)|:(?P<py>\d+)(?::\d+)?)'
    r'(?P<detail>[^\r\n]*)'
)
_CASE_TAG = re.compile(r'\[(?P<case>[A-Z]{2,10}(?:-[A-Z0-9]{1,16})+)\]\s*(?P<msg>[^\r\n]+)')

_ADVICE = {
    'CS0103': '核对当前作用域、标识符拼写及上游定义，禁止新增同名占位实现。',
    'CS1061': '对照接收对象的类型和已提交的公开成员，修正调用或命名空间。',
    'CS1503': '逐项对照方法签名检查实参顺序与类型，保留业务精度。',
    'CS0246': '检查类型名、命名空间与编译包含的文件，避免重复定义。',
    'CS1056': 'C# 5 编译器不支持 $"..." 字符串插值、\\u 或新语法字符，请改为 string.Format(...)。',
    'CS1525': '检查是否误用了 C# 6+ 语法糖（?.、=>、out var 等）或表达式语法缺漏，改回 C# 5 标准写法。',
    'CS0117': '对照上下文签名（Contracts/模型定义），核实所访问的枚举值或静态/成员名称是否拼写一致。',
    'CS0122': '目标成员或类型访问级别为 private/internal，核对是否缺少 public 修饰符。',
    'CS0029': '类型隐式转换失败，按接口契约显式转换返回值类型（如 long/int/ApiResponse<T>）。',
    'CS0535': '实现类尚未完整实现接口声明的方法或属性，补齐全部接口成员签名。',
    'CS0161': '方法存在未返回值路径，确保所有 if/else 及异常捕获分支都有明确 return。',
    'E501': '按项目行宽拆分长行，优先使用括号隐式续行。',
    'E302': '按 PEP 8 在顶层函数或类之间保留两个空行。',
    'E225': '按 PEP 8 补齐运算符两侧空格。',
    'E722': '禁止裸 except:，替换为 except ValueError/Exception as exc:。',
    'F401': '确认是否为公开导出，移除确实未使用的导入。',
    'N801': '按 PEP 8 将类名调整为 CapWords 大驼峰格式。',
    'N802': '按 PEP 8 将函数名调整为 snake_case 小写下划线格式。',
    'W191': '移除行首 Tab 制表符，统一使用 4 空格缩进。',
    'E999': '修复 Python 括号匹配、缩进或语法错误。',
}

_DETAILED_REASONS = {
    'CS1056': '目标编译环境为 .NET Framework v4.0 C# 5，遇到 C# 6+ 字符串插值 $"..." 或非法词法记号会直接触发词法语法中断。',
    'CS1525': '常见原因为误用了 C# 6+ 运算符（?.、out var、=> 方法体）或括号失配，导致 C# 5 解析器无法构建表达式树。',
    'CS0103': '当前作用域中不存在该变量或静态类型，通常源于遗漏 using 命名空间或引用了尚未声明的成员名。',
    'CS1061': '调用方访问了与真实类型签名不一致的方法或属性（常见于自行臆造字段而非对齐 Contracts/available_signatures）。',
    'CS1503': '调用传参与接收方公开签名类型/顺序不一致，说明未严格按照冻结契约和上游签名调用。',
    'CS0246': '未引入对应命名空间或项目文件未纳入编译范围，或存在重名定义冲突。',
    'E722': '裸 except: 会静默捕获系统退出与关键程序异常，将错误伪装成正常流程，导致数据异常被吞掉。',
    'F401': '残留未使用的导入会引入虚假模块耦合，违反项目清理规则。',
}


def _policy_rule_map(project_policy):
    rules = {}
    if not isinstance(project_policy, dict):
        return rules
    for item in project_policy.get('detailed_rules') or []:
        if isinstance(item, dict) and item.get('rule_id'):
            rules[str(item['rule_id'])] = item
    return rules


def _match_rule_for_code(rule_code, rules_by_id):
    if rule_code in ('CS1056', 'CS1525') and 'CS5-SYNTAX-01' in rules_by_id:
        return rules_by_id['CS5-SYNTAX-01']
    if rule_code in ('E501', 'E302', 'E225', 'F401', 'E722', 'W191', 'N801', 'N802', 'E999') and 'PY-PEP8-01' in rules_by_id:
        return rules_by_id['PY-PEP8-01']
    return None


def reflect(result, comments, *, project_policy=None):
    text = (result.get('stdout', '') + '\n' + result.get('stderr', ''))[-8000:]
    rules_by_id = _policy_rule_map(project_policy)
    locations, diagnostics = [], []

    # 1. Pre-existing deterministic policy check violations carry richest context
    for pv in result.get('policy_violations') or []:
        if not isinstance(pv, dict):
            continue
        diag = {
            'path': pv.get('path') or '<unknown>',
            'line': int(pv.get('line') or 1),
            'rule': pv.get('rule') or pv.get('rule_id') or 'POLICY',
            'reason': pv.get('reason') or '',
            'detailed_error_reason': pv.get('detailed_error_reason') or '',
            'correct_example': pv.get('correct_example') or '',
            'wrong_example': pv.get('wrong_example') or '',
            'suggestion': pv.get('suggestion') or '按项目专属规范正例修改后复验。',
        }
        locations.append({'path': diag['path'], 'line': diag['line']})
        diagnostics.append(diag)

    # 2. Compiler / Linter line diagnostics
    for match in _LOCATION.finditer(text):
        location = dict(path=match['path'], line=int(match['cs'] or match['py']))
        locations.append(location)
        detail = match['detail'].strip(': ')[:500]
        code = re.search(r'\b(CS\d{4}|[EFWN]\d{3})\b', detail)
        if code:
            rule = code.group()
            diag = dict(
                **location,
                rule=rule,
                reason=detail,
                suggestion=_ADVICE.get(rule, '按原诊断修复并复跑同一检查。'),
            )
            if rule in _DETAILED_REASONS:
                diag['detailed_error_reason'] = _DETAILED_REASONS[rule]
            matched_rule = _match_rule_for_code(rule, rules_by_id)
            if matched_rule:
                diag.setdefault('detailed_error_reason', matched_rule.get('detailed_error_reason', ''))
                diag['policy_rule_id'] = matched_rule.get('rule_id')
                diag['correct_example'] = matched_rule.get('correct_example', '')
                diag['wrong_example'] = matched_rule.get('wrong_example', '')
                if matched_rule.get('fix_suggestion') and rule not in _ADVICE:
                    diag['suggestion'] = matched_rule['fix_suggestion']
            diagnostics.append(diag)

    # 3. Business / smoke assertion case diagnostics matched against project test_matrix
    test_matrix = (project_policy or {}).get('test_matrix') or [] if isinstance(project_policy, dict) else []
    for cm in _CASE_TAG.finditer(text):
        case_id = cm.group('case')
        msg = cm.group('msg').strip()[:300]
        matched_crit = next(
            (m for m in test_matrix if isinstance(m, dict) and (
                case_id.lower() in str(m.get('criterion_id', '')).lower()
                or case_id.lower() in str(m.get('target', '')).lower()
                or case_id.lower() in str(m.get('what_to_test', '')).lower()
            )),
            None,
        )
        diag = {
            'path': (matched_crit or {}).get('target') or 'smoke_test',
            'line': 1,
            'rule': case_id,
            'reason': msg,
            'suggestion': (matched_crit or {}).get('rework_guidance') or '修复对应业务逻辑以符合该测试点业务断言，严禁删改原断言。',
        }
        if matched_crit:
            diag['what_to_test'] = matched_crit.get('what_to_test', '')
            diag['correct_behavior'] = matched_crit.get('correct_behavior', '')
            diag['wrong_behaviors'] = matched_crit.get('wrong_behaviors', [])
            diag['detailed_error_reason'] = matched_crit.get('detailed_failure_reason', '')
        elif 'PROJ-QA-01' in rules_by_id:
            diag['detailed_error_reason'] = rules_by_id['PROJ-QA-01'].get('detailed_error_reason', '')
            diag['correct_example'] = rules_by_id['PROJ-QA-01'].get('correct_example', '')
            diag['wrong_example'] = rules_by_id['PROJ-QA-01'].get('wrong_example', '')
        diagnostics.append(diag)

    hint = ""
    if '422' in text and re.search(r'"loc"\s*:\s*\[\s*"body"\s*\]', text):
        hint = ("若契约没有请求体，检查路由及其依赖函数中的 dict 参数。身份必须由 "
                "Depends(current_user) 注入，不能当作请求体，也不得跳过权限检查。")
    return dict(
        exit_code=result.get('exit_code'),
        timed_out=result.get('timed_out'),
        locations=locations[-20:],
        diagnostics=diagnostics[-20:],
        failure_output=text,
        human_comments=comments,
        instruction='修复实现以满足原验收，保留测试断言，不得以删测试/skip/xfail绕过失败。'
                    '对照原诊断（含错误详细原因与正反例）逐条修改并复跑原失败用例及相关回归。' + hint,
    )
