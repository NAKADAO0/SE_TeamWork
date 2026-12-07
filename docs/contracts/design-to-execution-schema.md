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

## 3. 接收端读取规则

Studio 将本轮已确认的设计置于 `proposal_handoff.detailed_design`。独立规划入口也可从 `spec.detailed_design` 读取，前者优先。离线样例直接提供 `spec`、`detailed_design`、`plan` 三个对象。样例用于测试文件归属与任务交接，完整持久化计划的版本、模板和调度配置见 [TaskPlan Schema](../../backend/app/contracts/schema/task_plan.schema.json)。

| 对象 | 必填内容 | 缺省值与校验边界 |
|---|---|---|
| 设计正文 | 非空字符串 title、summary，对象 introduction、overview，数组 entities、interfaces、flows | 三个数组各至少一项。正文和上面五个蓝图字段都要提供 |
| target_stack | 对象必填，内部七项均为字符串 | language、backend、database、frontend 默认 python3.12、fastapi、sqlite、vanilla-web。安装、测试、启动命令分别默认 `pip install -r requirements.txt`、`python -m pytest -q`、`uvicorn app.main:app --host 127.0.0.1 --port {port}` |
| repo_layout | 至少一项，四个字段均为非空字符串 | role 取值见第 1 节。文件路径按完整字符串匹配，公共入口由 WP1 维护 |
| api_contracts | 至少一项，name、method、path 必填 | method 支持 GET、POST、PUT、PATCH、DELETE。auth_required 默认 false，request_schema、response_schema 默认空对象，error_codes 默认空字符串数组 |
| db_ddl | 至少一项，table、sql 均为非空字符串 | indexes 默认为空字符串数组，按表的建表语句、索引语句顺序执行 |
| smoke_scenarios | 每个场景有非空名称和至少一步。每步有 method、path、expect_status | 方法同 API，状态码范围 100–599。json 可缺省或为 null，assert_json 默认为空对象。请求体对外键名为 `json`，场景内保留会话 |
| tasks | 新蓝图应显式提供两个路径数组 | QA 可写 `target_files: []` 并填入测试文件。旧计划允许缺省这两个字段。通过 workstreams[].task_ids 反查所属工作包 |

## 4. 错误处理与兼容范围

- 详细设计校验失败时返回字段诊断并自动修复一次。计划存在错误时也仅追加一次修复，仍失败则返回 `invalid_output`。
- 已传入目录清单时校验两种路径。整数层级相同的不同工作包发生目标文件冲突，或引用的需求、模块、设计条目不存在，均触发规划错误。缺失引用与引用集合为空是两种情况，验收另查需求覆盖。
- 第 2 节给出正式交付目标。通用规划器兼容历史小计划，少于四个任务允许一个包，否则至少两个包，最多八个包。缺少整数层级时无法检查同层冲突。离线验收额外核查三层结构和跨包依赖。
- 需求或产品回退会清除下游蓝图。架构重审在确认时比较规格摘要，发生变化则重新生成蓝图。仅调度配置变化可沿用现有蓝图。
