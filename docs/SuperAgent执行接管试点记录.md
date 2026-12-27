# Super Agent 执行接管试点记录

基于 main 的 bb653a9。原评审稿保留在 [编排阻塞诊断与 Super Agent 自主接管方案](编排阻塞诊断与SuperAgent自主接管方案.md)。

## 使用与边界

用项目虚拟环境执行 `python -m backend`，从对话工作台新建项目，保留 Turbo。工作包自动修复沿用 auto_supervise、recovery 和结构化规则条件。静态危险操作、真实授权和正式发布依然受原门禁约束。可主动暂停，或在新项目关闭 Turbo 回到手动模式。旧项目不批量更改授权。

独立包先排空。无法继续时，LangGraph 的 supervise 节点调用已有的依赖重排、修复建议和受限 Worker。模型建议缓存绑定父提交、基线和输入，执行前检查暂停和父提交。剩余故障在 execution_incidents 中按运行和指纹去重，保留原有人工接管入口。waiting_provider、needs_authority 和 quarantined 为处置分类，主图仍使用 paused、failed 或 awaiting_approval 等兼容状态。额度不足不自动增加全局额度，服务恢复沿用原有重试和已知时间窗。

单栈 FastAPI 自动监督项目通过执行 API 完成后，校验提交和验收报告并在 .local/release-candidates 生成按 SHA-256 命名的本地源码 ZIP。内含 release-manifest.json，可用 backend.studio.release.verify_package_bytes 检查。candidate.blocked 表示打包失败，不应认定交付完成。多组件和桌面项目继续走既有交付通道。

## 查询进度

相对于 /studio/runs/{rid} 请求下列 GET 路径。

| 路径 | 用途 |
| --- | --- |
| /execution-summary | 状态、工作包、预算消耗、最近进度、last_seq 和候选包摘要 |
| /orchestration-stream?compact=true&after=游标 | 精简 SSE，重连优先采用较大的 Last-Event-ID。收到 execution.idle 后刷新最终状态 |
| /execution-events?after=游标 | 每页最多 100 条事件。按返回的 after 续读 |
| /orchestration-execution?checkpoints=false | 按需读取详细状态。省略参数可兼容旧的检查点历史 |

事件写入时由 SQLite 触发器同步投影。初始化时自动回填旧事件。在数据库副本上可在 engine.db() 事务中调用 execution_progress.rebuild(db) 重建。不要把心跳当成工作包进展。

## 离线验证

在仓库根目录用 PowerShell 运行。

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:WF_DEBUG_AGENT_ENABLED = "0"
.\.venv-execution\Scripts\python.exe -X utf8 -m pytest -q -s tests/test_execution_progress.py
.\.venv-execution\Scripts\python.exe -X utf8 tests/bench_execution_progress.py
```

固定模型冒烟样例共用最小 FastAPI 骨架，分别生成计票和待办筛选函数及其测试。Git 工作树、测试、集成、归档和清单核验实际执行，临时目录在每轮结束后释放。下表记录含打包核验的一次离线批次，时间包含模型替身和本机工具等待，未拆分等待时间。

| 样例 | 三轮耗时（秒） | 中位数 | 最慢 | 人工决定 | 模型审查调用 | 缓存命中 | 失败测试 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 计票 | 22.80 / 24.43 / 24.84 | 24.43 | 24.84 | 0 | 9 | 0 | 0 |
| 待办 | 25.25 / 25.09 / 22.92 | 25.09 | 25.25 | 0 | 9 | 0 | 0 |

本机 TestClient 在三事件样例上连续请求 100 次，摘要正文 235 字节，P95 为 3.95 毫秒。另一组含 1 MB 测试输出的投影重建测试，直接读取摘要 P95 为 0.98 毫秒。未用评审稿中的历史大库复测。

## 尚需实测

完整业务蓝图与真实模型、跨进程异常退出后的工作树核对、失联探测与备用路由切换、全程浏览器操作、跨包长时间运行和正式发布均未通过本批样例验证。超长响应拆分仅覆盖多文件批次。工作包的 900 秒时限约束受控模型调用，不能强制终止所有外部工具。正式上线前需另行测试。
