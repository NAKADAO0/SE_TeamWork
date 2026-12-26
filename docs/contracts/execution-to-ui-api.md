# 第二组 → 第三组：真实执行接口

所有路径前缀 `/studio/runs/{rid}`，运行和已确认的计划必须存在。

| 方法与后缀 | 行为 |
|---|---|
| POST `/orchestration-execute` | 202 异步启动或从持久化检查点恢复；重复启动返回 409 |
| GET `/orchestration-execution` | 主图状态、检查点历史、泳道任务检视数据 |
| GET `/orchestration-dsl` | 原 DSL 加 `execution_state`，真实运行时覆盖泳道、测试、Blackboard |
| GET `/orchestration-stream?after=0` | 可回放 SSE，支持 `Last-Event-ID` |
| POST/PUT `/orchestration-hitl` | 等待人工时写文件或提交批注，自动恢复执行 |
| GET `/workspace-archive` | 集成通过后下载 zip，仅包含生成仓库 Git 跟踪文件 |
| POST `/preview/start` | 集成通过后拉起本地目标应用，等待 `/health` 返回 200 |
| POST `/preview/stop` | 回收预览进程树 |
| POST `/execution-review` | 将真实 SHA、完整 diff 提交现有审查并触发 AI Review；之后仍待人工批准 |

执行请求：`{"max_retries":2,"timeout":60,"token_budget":4000,"coverage_threshold":null,"submit_review":false}`。
`max_retries` 是初次失败后的修复次数，范围 0–5；timeout 每条命令 1–300 秒。
`submit_review=true` 会在成功后自动提交真实模型审查，产生模型调用。

人工请求：`{"task_id":"T1","file_path":"app/value.py","line_number":1,"comment":"修正边界","action":"request_changes","edited_code":"完整文件"}`。
`edited_code` 支持空字符串（清空文件）；指定文件必须属于该泳道允许集合。
直接改代码从 Gate 重跑，只有批注则从 Context/Generator 重写。`approve` 不能跳过测试或强行放行失败门禁。
当前只支持冻结基座之外的业务泳道人工修改；不允许运行中写入。一次提交针对一个泳道。

SSE 示例：

```text
id: 21
event: terminal.chunk
data: {"workstream_id":"WP2","stream":"stderr","text":"..."}

```

标准事件：`node.status`、`terminal.chunk`、`diff.updated`、`retry.triggered`、`hitl.paused`、`integration.done`；异常另发 `execution.error`。
事件 ID 是持久化 SQLite 序号，重连从最后 ID 继续；心跳是 SSE 注释。终端块保留 ANSI，累计每条命令最多 500000 字符。
`integration.done` 需检查 `passed`，不能只凭事件名显示成功。

任务检视器真实字段：

```json
{"files_diff":[{"file_path":"app/value.py","status":"added","before_lines":[],"after_lines":["..."]}],"test_summary":{"exit_code":0,"passed":1,"failed":0,"coverage":null,"stdout":"...","stderr":"","timed_out":false}}
```

保留主文件 `diff`，新 UI 应优先用 `files_diff`。暂无覆盖率数据时不要显示百分比。
Context 的 `token_estimate` 为 UTF-8 字节保守上界，`token_usage=null` 明确表示未测得实际用量。
兼容旧检视器时，任务顶层 `token_usage` 填估算值并带 `token_usage_kind=estimate`（旧界面标签是 Token 估算）；真实模型用量仍未测得。`prompt_preview` 为实际消息拼接文本，`prompt_messages` 为结构化原消息。
预览响应：`{"url":"http://127.0.0.1:随机端口","port":12345,"status":"running","health_ok":true}`。
现有 review 接口最大 diff 为 28000 字符；超过限制明确阻断，不截断冒充完整审查，不改写原审核规则。

## 契约仲裁

新运行默认启用，设置 `WF_CONFLICT_ARBITRATION=0` 可关闭新运行的检测。已有运行沿用冻结选项，未裁决记录仍阻塞。冻结包 manifest 的 assertions 列表每项应提供 test_id、given、when、可选 inputs、expected_http_status、location。结构化规则的验收编号按 test_ac_* 映射。Python 函数须由 JSON 文档字符串明确给出 given 和 when，并包含单个直接的 status_code 等值断言。无法确定条件的断言只标记待核实。当前只判定 HTTP 状态码。

冻结预检失败返回 HTTP 409，detail.reason_code 为 contract_conflict，detail.conflicts 为证据数组。运行时独立证据立即暂停，仍可由当前泳道修改的测试在两个不同尝试重复冲突后暂停。recovery_log 的 arbitration_open 记录中包含 evidence、revision、acceptance_digest、conflict_id。受影响泳道等待接管，其他泳道沿用文件和依赖调度。

本机 POST /studio/runs/{rid}/arbitration-decision 要求同源浏览器提供 lane、task_id、checkpoint、revision、acceptance_digest、conflict_id、reason 和 action。recheck 只触发原门禁复验，不跳过测试。request_baseline_revision 保留旧阻断，通过 rerun-execution 创建关联草稿，须修订并由负责人重新冻结。裁决独立于风险审批。重复请求返回已有裁决。
