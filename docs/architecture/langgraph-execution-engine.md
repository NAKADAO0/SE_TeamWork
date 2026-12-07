# 第二组：真实执行引擎

## 职责与入口

`ExecutionCore` 消费已确认的 `detailed_design` 和 `plan`，不改变第一组的需求及规划。
真实运行入口为 `POST /studio/runs/{rid}/orchestration-execute`。
旧 `/orchestration-fanout` 保留为编排预览，不能作为真实生成或测试证据；新检视器读取 `execution_state`。

```mermaid
flowchart TD
  A[生成冻结基座并提交] --> B[按工作包依赖选择就绪泳道]
  B --> C[LangGraph Send 并行执行]
  C --> D[Context 检索]
  D --> E[LLM 多文件生成并写盘]
  E --> F[真实测试门禁]
  F -->|失败且仍可重试| G[Reflection 提取堆栈]
  G --> D
  F -->|通过| H[提交泳道代码]
  F -->|重试耗尽| I[interrupt 等待人工]
  I -->|编辑或批注并恢复| D
  H --> J[按依赖合并]
  J -->|还有任务| B
  J -->|全部合并| K[全量测试与 HTTP 冒烟]
  K -->|失败| I
  K -->|通过| L[源码下载/本地预览/提交真实审查]
```

## 持久化

主图及每个泳道子图使用 `SqliteSaver`，默认 `.local/langgraph_checkpoints.sqlite3`。
线程 ID 为 `execution:<rid>` 和 `execution:<rid>:<workstream_id>`。相同 run 不接受替换后的蓝图；重新规划应新建运行。
事件和待应用人工操作保存在 `.local/execution_events.sqlite3`。
恢复时读取 `snapshot.next`：有待执行节点则 `invoke(None)`，有人工中断则 `Command(resume=True)`；成功泳道不重新生成。
源码写入与 Git 提交是外部副作用，进程突然中断时可能重复执行当前节点；基座提交通过 `.git/execution-base.json` 检查已有结果，泳道提交可能出现额外空提交，但不自动丢弃人工文件。

## Blackboard

包含 `workspace_root`、`base_commit`、`contracts`、`api_routes_registered`、`worktrees`、`active_constraints`、`test_metrics`。
`api_routes_registered` 在基座阶段为空，实际导入目标应用并运行冒烟后，从应用路由表填入；路由存在不代表业务已验证，实际验收以冒烟结果为准。
Context 在磁盘上按文件清单读取，默认 4000 的 UTF-8 字节上界预算，过长 Python 文件优先取类/函数签名。
`token_usage=null` 表示未取得模型实际 token 数据；`token_estimate` 是保守估算，不伪称真实用量。
`prompt_preview` 保存实际发给模型的消息。大文件不直接塞入跨节点全局 Blackboard。

## 并行和测试归属

公共 scaffold/contract 先在 main 生成并提交。按任务依赖推导工作包依赖，无依赖的工作包通过 Send 并行。
泳道只写规划文件。第一组样例的验证任务集中在 Layer 2，因此将仅依赖单泳道的验证任务所绑定测试文件用于本泳道门禁；跨模块测试仍在集成层运行。
无测试、pytest 未收集测试、非零退出码都不能判通过。未获取覆盖率时返回 null；显式要求覆盖率阈值但无实际指标时不通过。
自愈不允许改写已存在的门禁测试，以免通过放宽断言绕过失败；测试本身需要修正时，人工直接编辑对应文件再验证。
冒烟验证支持请求 `json`/`body`/`request_body`、`assert_json`/`expect_json` 精确字段值及 HTTP 状态码；只验证实际列出的 steps，不把场景标题当成完整链路已验证。

## 运行

建议 Python 3.12+，项目根目录执行：

```powershell
python -m venv .venv-execution
.\.venv-execution\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv-execution\Scripts\python.exe -m backend
```

默认目标栈仅支持 Python/FastAPI/SQLite/原生网页；依赖由操作者预装到执行环境。不执行蓝图中的任意 pip 安装命令。
目前本地单服务进程，不支持多 API worker 抢同一项目；预览进程由当前服务管理，正常退出会回收，强制杀死 API 后应检查遗留进程。
外部 LLM、生成测试的语义质量和大项目上下文效果仍需现场验证；自动测试使用固定模型响应，但真实 Git/pytest/HTTP。

## 验证

```powershell
.\.venv-execution\Scripts\python.exe -X utf8 -m unittest discover -s tests -p test_execution_core.py -v
```

覆盖真实文件、Git 合并冲突中止、命令超时、自愈、重建实例恢复、人工写回、打包、健康检查和审查人工门禁。
