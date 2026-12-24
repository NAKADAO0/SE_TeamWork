# 项目对话的受信基线和需求追踪

这些接口只挂在已启用的本机项目对话服务下。管理员可在启动服务前用 PowerShell 登记受信的本地 Git 工作目录。

```powershell
$env:STUDIO_REPOSITORIES = (@{shop='D:\repositories\trusted-shop'} | ConvertTo-Json -Compress)
```

只登记已审查、可在当前操作系统账户下运行的项目。Git 工作区仅分离文件，**不提供操作系统级隔离**。构建脚本、测试和依赖可以在本机执行。不要登记陌生仓库、密钥目录、网络共享或服务自身的工作目录。在线模型可能收到任务涉及的源代码。取消登记只会关闭后续导入，已导入的独立副本仍然保留。

- `GET /studio/repositories` 列出登记 ID、当前分支、HEAD 和脏状态。客户端不能提交本机路径代替登记 ID。
- 创建对话时传入可选的 `repository` 字段。未执行、未绑定基线的现有对话可改用 `POST /studio/runs/{rid}/import-baseline`，请求体直接使用下面的对象。用户必须显式确认本机测试并列出允许修改的现有实现文件。默认拒绝脏仓库，`committed_only` 仅导入选定提交。链接、子模块和未还原的 LFS 指针不受支持。

```json
{"repo_id":"shop","revision":"feature/orders","files":["src/orders.py"],"committed_only":false,"trusted_local_tests":true,"change":"调整订单校验"}
```

导入只传输所选提交的可达 Git 对象，内部副本独立持有提交与树。设计、任务计划需要与仓库布局匹配。增量执行沿用现有任务归属、冻结测试、依赖回归和局部补丁流程。若变更范围无法映射到已有实现任务，需要重新规划。不会自动安装外部项目依赖。

- `GET /studio/runs/{rid}/lineage` 按 project_id 返回项目的全部版本、父版本、基线和已发布或签认的提交。签认提交不表示已经推送到远端。
- `GET /studio/runs/{rid}/rtm` 复核当前提交的持久证据后返回需求、设计项、任务、可达提交、登记测试和缺失关联。多组件工程使用显式场景 ID，单栈支持验收基准中的需求 ID 和任务登记的测试 ID。不按标题猜测。没有必需需求时覆盖率为 null。追踪视图用于辅助审查，发布仍走已有审批流程。
- 在项目目录运行 `.local/wf-venv/Scripts/python.exe -m tools.verify_chat_delivery`，然后使用 `GET /studio/chat-benchmark` 查询最近一次离线结果。固定题库使用临时 Git 仓库和构造的追踪数据，不访问用户仓库或模型。coverage 为正例追踪覆盖率均值，false_green_rate 为放行用例中违反题库预期的比例。完整路由、签发与过期复核测试使用 `.local/wf-venv/Scripts/python.exe -m pytest -q tests/test_chat_delivery.py`。
