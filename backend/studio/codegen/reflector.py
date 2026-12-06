"""Extract bounded failure evidence for the next generator pass."""
import re


def reflect(result, comments):
    text = (result.get('stdout', '') + '\n' + result.get('stderr', ''))[-16000:]
    locations = re.findall(r'([\w./\\-]+\.py):(\d+)', text)
    return dict(exit_code=result.get('exit_code'), timed_out=result.get('timed_out'),
                locations=[dict(path=p, line=int(n)) for p,n in locations[-20:]],
                failure_output=text, human_comments=comments,
                instruction='修复实现以满足原验收，保留测试断言，不得以删测试/skip/xfail绕过失败。')
