"""Generate declared scaffold/contract files using the same validated code writer."""
import re
import shlex
from .module_coder import messages, generate
from ..sandbox import uses_maven, _strip_cov_tokens


def _sanitize_pytest_config(path: str, content: str) -> str:
    """Strip unsupported pytest-cov flags from addopts in generated pytest configs."""
    low = (path or '').lower()
    if not isinstance(content, str) or ('--cov' not in content and '--no-cov' not in content):
        return content
    if not low.endswith(('pytest.ini', 'setup.cfg', 'tox.ini', 'pyproject.toml')):
        return content

    def clean_ini_line(match: re.Match) -> str:
        prefix, raw_val = match.group(1), match.group(2)
        try:
            tokens = shlex.split(raw_val)
            kept = _strip_cov_tokens(tokens)
            return f"{prefix}{' '.join(kept)}"
        except ValueError:
            return f"{prefix}"

    if low.endswith('pyproject.toml'):
        def clean_toml_str(match: re.Match) -> str:
            prefix, quote, raw_val = match.group(1), match.group(2), match.group(3)
            try:
                kept = _strip_cov_tokens(shlex.split(raw_val))
                return f"{prefix}{quote}{' '.join(kept)}{quote}"
            except ValueError:
                return f"{prefix}{quote}{quote}"

        def clean_toml_list(match: re.Match) -> str:
            prefix, body = match.group(1), match.group(2)
            items = re.findall(r"""(['"])([^'"]*)\1""", body)
            kept = _strip_cov_tokens([val for _, val in items])
            return f"{prefix}[{', '.join(repr(x) for x in kept)}]"

        updated = re.sub(r'(?m)^(\s*addopts\s*=\s*)(")([^"]*)"', clean_toml_str, content)
        updated = re.sub(r"(?m)^(\s*addopts\s*=\s*)(')([^']*)'", clean_toml_str, updated)
        updated = re.sub(r'(?ms)^(\s*addopts\s*=\s*)\[(.*?)\]', clean_toml_list, updated)
        return updated

    return re.sub(r'(?m)^(\s*addopts\s*=\s*)(.*)$', clean_ini_line, content)


def synthesize(design, provider=None, on_usage=lambda _: None, allowed=None, on_retry=None, policy=None):
    if allowed is None:
        allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
    allowed = list(dict.fromkeys(allowed))
    allowed_set = set(allowed)
    task = dict(id='BP-CONTRACT', title='创建可运行基座与固定接口契约', allowed_files=allowed,
                acceptance=['提供 /health 返回 200', '按 api_contracts 预设注册点，业务模块不得修改基座',
                            'requirements 只包含 target_stack 所需依赖；不执行安装命令',
                            'pytest.ini / pyproject.toml 严禁在 addopts 中写 --cov* 等第三方插件参数（沙箱禁用插件自动加载，覆盖率由平台 coverage 门禁统一测量）'])
    if design.get('target_stack', {}).get('backend') == 'android-native':
        task['acceptance'] = [
            '按已确认的 applicationId、minSdk 与目标 SDK 建立 Android app 调试工程',
            '使用已安装的 Gradle 构建，保证约定的 Kotlin 包、资源和组件可以被后续工作包引用',
        ]
    if design.get('target_stack', {}).get('backend') == 'windows-desktop':
        task['acceptance'] = ['定义 .NET Framework 4.8 / C# 5 公共契约；程序入口由应用工作包实现。']
        if any(p.endswith('/Program.cs') for p in allowed):
            task['acceptance'] = ['Program.cs 实现唯一 [STAThread] static int Main(string[] args)，正常启动主窗体，--smoke-test 调用独立测试并返回正确退出码。']
    if design.get('target_stack', {}).get('backend') == 'python-cli':
        task['acceptance'] = [
            '提供纯 Python 命令行入口 app/cli.py（无 Web 服务依赖），支持 --help 与明确的退出码语义',
            '参数校验失败返回非零退出码并输出清晰错误说明，重复执行保持幂等',
        ]
    if uses_maven(design):
        task['acceptance'] = [
            '使用已声明的 JVM 技术栈与 Java 版本，配置 Maven Surefire 和 Failsafe',
            '每条 smoke_scenarios.test_id 对应独立的完整类名::方法名，mvn verify 必须真实执行已规划的集成测试，不得跳过或伪造测试报告',
        ]
    if design.get("engineering_v2"):
        task["acceptance"] = ["仅写所声明的契约和基座文件，遵循组件协议、迁移与种子文件顺序。"]

    collected = {}
    extra = set()
    summary = '已生成基座文件'

    def absorb(res, valid_targets):
        nonlocal summary
        if res.get('summary'):
            summary = res['summary']
        for item in res.get('files', []):
            path = item['path']
            if path not in allowed_set:
                extra.add(path)
                continue
            if path in valid_targets and path not in collected:
                collected[path] = _sanitize_pytest_config(path, item['content'])

    # 第 1 轮：批量生成并自动过滤越界文件
    absorb(generate(messages(task, {"project_policy":policy}, [], design), provider, on_usage), allowed_set)
    missing = [p for p in allowed if p not in collected]

    # 第 2 轮：带详细规则原因自动打回定向补齐缺失文件
    if missing:
        extra_sorted = sorted(extra)
        reason_parts = [f"缺失：{', '.join(missing)}"]
        if extra_sorted:
            reason_parts.append(f"多余越界：{', '.join(extra_sorted)}")
        reason_parts.append("规则：基座须完整覆盖所有 scaffold/contract 声明文件且仅写白名单路径")
        reason = f"基座文件清单未覆盖完整（{'；'.join(reason_parts)}），自动打回 BP-CONTRACT 补齐缺失文件"
        if callable(on_retry):
            on_retry(reason)
        retry_task = dict(task, allowed_files=missing)
        retry_context = dict(project_policy=policy,
            generated_in_package=[dict(path=p, content=collected[p][:1200]) for p in allowed if p in collected]
        )
        from .. import debug_agent
        diagnosis = debug_agent.diagnose("contract", reason, provider)
        retry_feedback = dict(reason=reason, missing_files=missing, extra_files=extra_sorted,
                              debug_feedback=diagnosis)
        absorb(
            generate(messages(retry_task, retry_context, [], design, feedback=retry_feedback), provider, on_usage),
            set(missing),
        )
        missing = [p for p in allowed if p not in collected]

    # 第 3 轮：逐文件兜底补齐
    if missing:
        single_errors = []
        for name in list(missing):
            single_task = dict(task, allowed_files=[name])
            single_context = dict(project_policy=policy,
                generated_in_package=[dict(path=p, content=collected[p][:1200]) for p in allowed if p in collected]
            )
            single_feedback = dict(
                reason=f"上轮批量补齐仍遗漏该文件，当前仅输出单个文件 {name}",
                missing_files=[name],
            )
            try:
                absorb(
                    generate(
                        messages(single_task, single_context, [], design, feedback=single_feedback),
                        provider,
                        on_usage,
                    ),
                    {name},
                )
            except Exception as exc:
                single_errors.append(f"{name}: {exc}")
        missing = [p for p in allowed if p not in collected]
    else:
        single_errors = []

    if missing:
        detail = f"缺失：{', '.join(missing)}"
        if extra:
            detail += f"；多余越界：{', '.join(sorted(extra))}"
        if single_errors:
            detail += f"；逐文件补齐错误：{'; '.join(single_errors)}"
        raise ValueError(f"基座输出必须完整覆盖所有 scaffold/contract 文件（{detail}）")

    return dict(files=[dict(path=p, content=collected[p]) for p in allowed], summary=summary)
