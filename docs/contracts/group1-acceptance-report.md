# 第一组（上游设计与任务规划）验收报告

## 1. 已实现功能清单
- **可执行详细设计 Schema（`backend/studio/models.py`）**：在 `DetailedDesign` 中新增并强校验 `target_stack`、`repo_layout`、`api_contracts`、`db_ddl`、`smoke_scenarios`（至少 3 条），并在 `runtime.py` 中使用 `model_dump(by_alias=True)` 保证 `"json"` 字段序列化一致。
- **提示词与文档导出（`backend/studio/prompts.py`、`documents.py`）**：同步更新详细设计生成提示词与《详细设计说明书》Markdown 渲染。
- **文件绑定与同层互斥校验（`backend/app/planner/`）**：
  - `fields.py` 注册 `target_files` 与 `test_files`，确保任务文件绑定完整保留；
  - `service.py` 接入 `allowed_files`（来自 `proposal_handoff` / `spec`）与 `validate_traceability`；
  - `workstreams.py` 实现同层（`layer`）`target_files` 互斥检测与 ID 追溯闭环校验（无空集合绕过）。
- **重规划同步（`backend/studio/api.py`）**：支持需求/产品/架构变更时按影响范围清理并重生成 `detailed_design`，保留历史快照。

## 2. 自动化测试与 Fixture 验证结果
- **全量后端回归**：`178 passed, 0 failed`。
- **三套标准化 Fixture**：
  - `docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json`（小红书图文社区 MVP）：通过全部校验。
  - `docs/contracts/fixtures/anonymous-poll-blueprint.fixture.json`（匿名投票系统）：已补齐 `design_items` 并通过全部校验。
  - `docs/contracts/fixtures/todo-kanban-blueprint.fixture.json`（待办任务看板）：已补齐 `spec`、任务依赖与引用并通过全部校验。

## 3. 真实大模型端到端验收结果
- **校园二手交易平台（高复杂度）**：完整跑通需求 → 概要 → 详细设计（5 条冒烟场景）→ 任务规划（16 个任务全部保留文件绑定，同层互斥与白名单校验通过）。
- **校园失物招领平台 / 自习室座位预约系统**：已完成需求、概要与详细设计说明书（各生成 6 / 5 条冒烟场景），规划节点待后续按需补跑。

## 4. 与第二组的交接约定
- 交接契约文档：`docs/contracts/design-to-execution-schema.md`
- 离线联调蓝图：`docs/contracts/fixtures/*.fixture.json`

## 5. 合理工程差异与已知限制
- **工作包数量弹性**：提示词要求 4–8 个，校验器对小规模任务（`< 4` 个任务）保留弹性下限，避免无意义拆分。
- **QA 任务允许 `target_files` 为空**：验证/集成类任务仅输出 `test_files`，不强制分配业务源码路径。
- **动态文件规划**：由 LLM 动态分配文件路径并由程序执行确定性白名单与同层互斥校验，兼顾跨题材泛化能力与并发安全。
