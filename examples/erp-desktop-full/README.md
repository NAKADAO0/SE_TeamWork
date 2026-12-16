# 跨境电商 ERP 轻量桌面版（Windows Desktop EXE）全流程实测记录与样例快照

本目录保存了在 **SE Studio（`http://127.0.0.1:8012`）** 上从零创建、真实跑通三大主流程（Design Spec → 架构与编排执行 → 验证交付）并最终通过 `.NET Framework` `csc.exe` 编译产出的完整可运行记录与备份产物。

## 1. 运行记录标识与一键直达链接

- **运行 ID（Run ID）**：`RUN-53a5a94821a8`
- **产品名称**：跨境电商 ERP 轻量桌面版（CrossBorder ERP Desktop）
- **目标技术栈**：`windows-desktop`（C# 5 / WinForms，本地 XML 持久化 + `--smoke-test` 冒烟闭环）
- **在 SE Studio 中直接加载（已持久化保存在 `.local/plans.sqlite3` 中）**：
  - 总览 / 流程 1（Design Spec）：http://127.0.0.1:8012/frontend/studio.html?run=RUN-53a5a94821a8
  - 流程 2（架构与编排执行）：http://127.0.0.1:8012/frontend/studio.html?run=RUN-53a5a94821a8&stage=architecture
  - L2 编排执行看板：http://127.0.0.1:8012/frontend/studio.html?run=RUN-53a5a94821a8&stage=execution
  - 流程 3（验证交付与六大文档）：http://127.0.0.1:8012/frontend/studio.html?run=RUN-53a5a94821a8&stage=delivery
- **在页面左侧栏切换加载**：打开 `http://127.0.0.1:8012/frontend/studio.html`，在左侧「运行记录」列表中点击 `RUN-53a5a94821a8` 即可立即加载查看全部圆桌讨论、提案审查、检查点、任务 DAG、L2 泳道执行日志、Diff 与交付产物。

## 2. 全流程真实留痕统计

- **主流程状态机**：`sequence = 180`（共 **180 条** Studio 阶段事件，**57 次** 阶段节点执行记录，**4 版** 阶段产物快照）
- **流程 1（Design Spec）**：
  - `input`：圆桌讨论自动分析并一次性通过
  - `requirements`：完成第 1 轮圆桌与审查后进入 `needs_input` 澄清，经 `POST /commands (answer)` 确认目标栈与边界后完成第 2 轮收敛并 `confirm`
  - `product`：完成 2 轮产品设计圆桌评议与审查后 `confirm`
  - `detailed_design`：生成《详细设计说明书》（22 个文件布局、`target_stack.backend = windows-desktop`、11 个服务/接口契约、DDL 与 6 个冒烟场景）
- **流程 2（架构与编排执行）**：
  - `architecture`：完成架构圆桌提案、互评、投票与审查并 `confirm`
  - `planning` & `confirmation`：拆解生成 **7 条互斥工作包（`WP1`~`WP7`）** 与任务 DAG，确认计划后通过 `POST /orchestration-fanout` 启动真实 `ExecutionCore`
  - `execution`：共产生 **291 条** `execution_events` 运行事件；7 条泳道全部通过 `gate_node` 并经 Git Worktree 合并为 `merged`（最终提交 SHA `8b910685b66a96b5afb0ea6b39cdafd22a2de5a9`，总 diff 137,061 字符）；期间因跨泳道基座模型漂移与门禁测试冻结，按真实 `csc.exe` 编译器报错通过原生 `POST /orchestration-hitl`（含 `edited_code`）在正规 Worktree 流程内完成对齐，最终集成编译与 `--smoke-test` 一次通过（`status = complete`，`passed = True`）。
- **流程 3（验证交付）**：
  - 6 份 Markdown 说明书全部 `ready = True`：
    - `requirements_spec`（需求规格说明书）
    - `overview_design`（概要设计说明书）
    - `detailed_design`（详细设计说明书）
    - `completion_report`（项目完成情况说明书）
    - `requirements_review`（需求评审文档）
    - `experiment_review`（基础实验评审表）
  - （注：因总 diff 137,061 字符超过 `/execution-review` 接口上限 28,000 字符，按接口规范跳过自动评审提交，完整 diff 均保留在 `execution` 状态与本快照中。）

## 3. 交付可执行文件校验

- **可执行文件**：`StudioApp.exe`（来自 `GET /studio/runs/RUN-53a5a94821a8/workspace-archive` 压缩包内 `artifacts/StudioApp.exe`）
- **大小**：`68,608` 字节（PE 头 `MZ` 校验通过）
- **SHA-256**：`2a807c40c7c9b5a7293646c53baca9916119966b5bda64d8c97341d02efe75c5`
- **独立冒烟实测**：在干净临时 `STUDIO_APP_DATA` 目录下运行 `StudioApp.exe --smoke-test`，退出码 `0`，成功写出 `erp_data.xml` 与 `smoke.ok`（覆盖 SKU 创建回显、订单扣减与超卖拦截、低库存预警与补货审批、XML 重启重载一致性四段闭环断言）。

## 4. 目录文件说明

- `run_snapshot.json`：完整只读快照（含 `state`、180 条 `events`、`execution` 全泳道/Diff/检查点、`orchestration_dsl`、6 份文档元数据与校验信息）
- `RUN-53a5a94821a8-delivery.zip`：通过 `/workspace-archive` 导出的完整交付压缩包（含 `src/` 全部 C# 源码、`build/` 与 `artifacts/StudioApp.exe`）
- `StudioApp.exe`：从交付包中提取并完成独立 `--smoke-test` 验证的 Windows 桌面可执行程序
- `docs/*.md`：导出的六大 Markdown 说明书全文（`requirements-spec.md`、`overview-design.md`、`detailed-design.md`、`project-completion-report.md`、`requirements-review.md`、`experiment-review-table.md`）
