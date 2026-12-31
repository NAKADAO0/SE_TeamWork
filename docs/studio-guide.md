# SE Studio 运行指南

[返回首页](../README.md) · [送审材料](../送审/)

## 本地工作台

在仓库根目录安装 [Python 依赖](../backend/requirements.txt)，再运行 `python -m backend`。启动入口读取根目录的 `.env`，已经配置的系统环境变量优先。

| 场景 | 命令或入口 | 用途 |
| --- | --- | --- |
| 项目对话 | [http://127.0.0.1:8010/](http://127.0.0.1:8010/) | 从需求材料开始，查看 Agent 发言和项目产物 |
| 独立试跑 | `python -m backend.chat_sandbox` | 另开 [8015 端口](http://127.0.0.1:8015/)，使用独立的运行数据 |
| 经典工作台 | [studio.html](http://127.0.0.1:8010/frontend/studio.html) | 查看已有工作流入口 |
| 编排视图 | [frontend/](http://127.0.0.1:8010/frontend/) | 从规格、计划进入依赖图和批次图 |
| 接口文档 | [/docs](http://127.0.0.1:8010/docs) | 查看本机服务公开的请求和返回结构 |

`HOST`、`PORT` 可修改主服务地址，`STUDIO_CHAT_PORT` 可修改试跑端口。单独试跑沿用本机模型配置。Git 工作树把各包文件分开，构建和测试进程仍以本机账户权限运行。只在已审查的项目上启用代码执行。详见[本地执行边界](./security/sandbox-guardrails.md)。

## 接入模型

选择一种与本机环境相符的方式，在启动服务前配置。请将实际密钥留在本地。

| 接入方式 | 配置 |
| --- | --- |
| HTTP | 设置 `PM_BASE_URL`、`PM_API_KEY`、`PM_MODEL` |
| Codex CLI | 完成本机登录，设置 `LLM_PROVIDER=codex`，需要指定程序路径时用 `CODEX_BIN` |
| Claude Code | 完成本机登录，设置 `LLM_PROVIDER=claude`，程序路径用 `CLAUDE_BIN` |
| AGY | 设置 `LLM_PROVIDER=agy`，程序路径用 `AGY_BIN` |
| OpenCode | 设置 `LLM_PROVIDER=opencode`，按本机配置选择模型 |

启动配置由[模型提供方模块](../backend/app/planner/providers.py)读取。也可以在对话页的运行设置里查看当前可用的节点路由。修改环境变量后重新启动服务。

## 从需求到执行

1. 在项目对话中填写目标，添加项目规则或已有设计材料。按提示解决仍有分歧的业务问题。
2. 打开“项目产物”，阅读需求规格、概要设计和详细设计。提交修改意见后核对新版本，再确认。
3. 检查任务详情、交付文件、依赖和工作包分组。调整资源上限时，先重新编排，再确认计划。
4. 点击“开始执行”。运行期间可检查工作包状态、协作记录和执行日志。若需要人工处理，先看失败用例和受影响的文件。
5. 对照本次提交的测试报告和 Git 变更进行审核。使用发布功能时，核实候选包与审批对应的提交一致。

## 复核计划接口

本机启动服务后，可在 [/docs](http://127.0.0.1:8010/docs) 对照以下顺序查看计划如何生成。项目对话和规格导入是不同的入口。

| 操作 | 接口 |
| --- | --- |
| 提交并确认规格 | `POST /specs`、`POST /specs/{id}/confirm` |
| 创建和查询规划作业 | `POST /planning-jobs`、`GET /planning-jobs/{id}` |
| 校验并编译当前修订 | `POST /plans/{id}/validate`、`POST /plans/{id}/compile` |
| 确认与导出 | `POST /plans/{id}/confirm`、`GET /plans/{id}/export` |
| 在 Studio 项目中执行 | `POST /studio/runs/{rid}/orchestration-execute` |

从 `/orchestration-fanout` 得到的是编排预览。实际代码、测试和提交要到对应运行的执行记录里查看。

## 验收

- 对需要浏览器的网页测试，在运行 Studio 的 Python 环境中执行 `python -m pip install playwright` 和 `python -m playwright install chromium`。具体条件见[网页验收说明](./studio-web-tools.md)。
- 前后端的自动检查项目和命令见 [Studio CI](../.github/workflows/studio.yml)。契约校验见[契约测试](../.github/workflows/contracts.yml)。
- 调试多组件项目时，先核对[运行时配置](./architecture/component-runtime.md)以及[服务间契约和用户路径](./architecture/contracts-and-journeys.md)。
