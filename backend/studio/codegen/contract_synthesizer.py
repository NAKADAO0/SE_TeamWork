"""Generate declared scaffold/contract files using the same validated code writer."""
from .module_coder import messages, generate
from ..sandbox import uses_maven


def synthesize(design, provider=None, on_usage=lambda _: None, allowed=None):
    if allowed is None:
        allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
    task = dict(id='BP-CONTRACT', title='创建可运行基座与固定接口契约', allowed_files=allowed,
                acceptance=['提供 /health 返回 200', '按 api_contracts 预设注册点，业务模块不得修改基座',
                            'requirements 只包含 target_stack 所需依赖；不执行安装命令'])
    if design.get('target_stack', {}).get('backend') == 'android-native':
        task['acceptance'] = [
            '按已确认的 applicationId、minSdk 与目标 SDK 建立 Android app 调试工程',
            '使用已安装的 Gradle 构建，保证约定的 Kotlin 包、资源和组件可以被后续工作包引用',
        ]
    if design.get('target_stack', {}).get('backend') == 'windows-desktop':
        task['acceptance'] = ['定义 .NET Framework 4.8 / C# 5 公共契约；程序入口由应用工作包实现。']
        if any(p.endswith('/Program.cs') for p in allowed):
            task['acceptance'] = ['Program.cs 实现唯一 [STAThread] static int Main(string[] args)，正常启动主窗体，--smoke-test 调用独立测试并返回正确退出码。']
    if uses_maven(design):
        task['acceptance'] = [
            '使用已声明的 JVM 技术栈与 Java 版本，配置 Maven Surefire 和 Failsafe',
            'mvn verify 必须真实执行已规划的集成测试，不得跳过或伪造测试报告',
        ]
    result = generate(messages(task, {}, [], design), provider, on_usage)
    if {f['path'] for f in result['files']} != set(allowed):
        raise ValueError('基座输出必须完整覆盖所有 scaffold/contract 文件')
    return result
