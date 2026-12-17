"""Extract bounded failure evidence for the next generator pass."""
import re


_LOCATION = re.compile(
    r'(?P<path>(?:[A-Za-z]:)?[\w./\\-]+\.(?:cs|py))'
    r'(?:\((?P<cs>\d+),\d+\)|:(?P<py>\d+)(?::\d+)?)'
    r'(?P<detail>[^\r\n]*)'
)
_ADVICE = {
    'CS0103': '核对当前作用域、标识符拼写及上游定义，禁止新增同名占位实现。',
    'CS1061': '对照接收对象的类型和已提交的公开成员，修正调用或命名空间。',
    'CS1503': '逐项对照方法签名检查实参顺序与类型，保留业务精度。',
    'CS0246': '检查类型名、命名空间与编译包含的文件，避免重复定义。',
    'E501': '按项目行宽拆分长行，优先使用括号隐式续行。',
    'E302': '按 PEP 8 在顶层函数或类之间保留两个空行。',
    'E225': '按 PEP 8 补齐运算符两侧空格。',
    'F401': '确认是否为公开导出，移除确实未使用的导入。',
}


def reflect(result, comments):
    text = (result.get('stdout', '') + '\n' + result.get('stderr', ''))[-16000:]
    locations, diagnostics = [], []
    for match in _LOCATION.finditer(text):
        location = dict(path=match['path'], line=int(match['cs'] or match['py']))
        locations.append(location)
        detail = match['detail'].strip(': ')[:500]
        code = re.search(r'\b(CS\d{4}|[EFW]\d{3})\b', detail)
        if code:
            rule = code.group()
            diagnostics.append(dict(**location, rule=rule, reason=detail,
                                    suggestion=_ADVICE.get(rule, '按原诊断修复并复跑同一检查。')))
    return dict(exit_code=result.get('exit_code'), timed_out=result.get('timed_out'),
                locations=locations[-20:], diagnostics=diagnostics[-20:],
                failure_output=text, human_comments=comments,
                instruction='修复实现以满足原验收，保留测试断言，不得以删测试/skip/xfail绕过失败。'
                            '对照原诊断逐条修改并复跑原失败用例及相关回归。')
