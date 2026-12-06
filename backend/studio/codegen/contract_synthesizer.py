"""Generate declared scaffold/contract files using the same validated code writer."""
from .module_coder import messages, generate


def synthesize(design, provider=None, on_usage=lambda _: None):
    allowed = [f['path'] for f in design['repo_layout'] if f['role'] in ('scaffold', 'contract')]
    task = dict(id='BP-CONTRACT', title='创建可运行基座与固定接口契约', allowed_files=allowed,
                acceptance=['提供 /health 返回 200', '按 api_contracts 预设注册点，业务模块不得修改基座',
                            'requirements 只包含 target_stack 所需依赖；不执行安装命令'])
    result = generate(messages(task, {}, [], design), provider, on_usage)
    if {f['path'] for f in result['files']} != set(allowed):
        raise ValueError('基座输出必须完整覆盖所有 scaffold/contract 文件')
    return result
