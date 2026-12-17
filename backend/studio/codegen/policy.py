"""Freeze a common review baseline for the lifetime of a guarded run."""


def project_policy(design):
    backend = design.get("target_stack", {}).get("backend", "")
    return {
        "version": 2,
        "stack": backend,
        "rules": {
            "STYLE": "Python 遵循 PEP 8，C# 采用 PascalCase 公共成员和一致缩进，遵守项目编译版本。",
            "SCOPE": "遵守已冻结的接口和文件边界，禁止未经批准改变契约或降低验收标准。",
            "STATE": "检查写入前后状态、失败回滚和重启一致性。计数增减及其逆操作必须相互抵消。",
            "QA": "验证成功、拒绝和恢复路径。不能仅凭日志宣称成功，也不能跳过或弱化原断言。",
            "REVIEW": "区分缺陷与缺上下文。阻断须给出条款、文件位置、预期与实际、修复建议和复验方法。",
        },
    }
