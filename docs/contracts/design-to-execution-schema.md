# Design-to-Execution Schema（第一组 → 第二组交接契约）

本文档定义第一组（上游设计与任务规划）向第二组（代码生成与沙箱执行）交付的唯一标准 JSON 契约。

## 1. `state["detailed_design"]` 必填字段

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `target_stack` | `TargetStack` | 是 | 目标技术栈（默认 `python3.12` + `fastapi` + `sqlite` + `vanilla-web`），含 `install_command`、`test_command`、`start_command` |
| `repo_layout` | `RepoLayoutItem[]` | 是 | 目标仓库文件清单，每项含 `path`、`role`（`scaffold`/`contract`/`backend`/`frontend`/`test`）、`owner_module`、`responsibility` |
| `api_contracts` | `ApiContract[]` | 是 | 机器级接口契约，含 `name`、`method`、`path`、`auth_required`、`request_schema`、`response_schema`、`error_codes` |
| `db_ddl` | `DbTableDdl[]` | 是 | 数据库建表语句与索引，含 `table`、`sql`、`indexes` |
| `smoke_scenarios` | `SmokeScenario[]` | 是（>=3） | 端到端冒烟用例，每条含 `name` 与 `steps`（`method`、`path`、`json`、`expect_status`、`assert_json`） |

## 2. `plan["tasks"]` 与 `plan["workstreams"]` 约束

1. 每个任务必须声明 `target_files: list[str]` 与 `test_files: list[str]`，且所有路径必须属于 `detailed_design.repo_layout`。
2. `workstreams` 数量为 4–8 个，按 `layer` 分为：`Layer 0`（基座契约 `WP1`）→ `Layer 1`（并行业务模块）→ `Layer 2`（集成测试）。
3. **同层互斥**：同一 `layer` 内不同工作包的 `target_files` 交集必须为空。
4. **追溯闭环**：所有任务的 `requirement_ids`、`module_ids`、`design_refs` 必须能在 `spec` 中找到对应定义，无悬空引用。
