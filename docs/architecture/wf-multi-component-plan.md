# WF 通用多组件工程改造方案

PR1 至 PR6 均已在本地实现并验证，PR4 的适配范围和未验证项见[联合验收说明](contracts-and-journeys.md)，PR5 的执行方式和限制见[长任务与回归](long-runs.md)，PR6 的交付清单、防篡改审批、可观测性与链路精简见[交付与可观测性](release-and-observability.md)及[PR6 设备预约端到端证据](device-reservation-pr6-evidence.json)。下文的缺口表记录改造前的状态，基于 SE_TeamWork-main 的 2b9278f 和当时的未提交改动。

### 当前可用范围

- **单栈执行与验收**。现有项目沿用原执行路径。新报告增加 `checks`，带有提交、验收摘要、检查状态和证据索引，保留 `test_summary` 与 `smoke_scenarios`。导出前重新核对证据。旧报告仍可读取，旧报告没有新增的逐项证据。
- **Maven 迁移**。每条 `smoke_scenarios` 增加唯一 `test_id`，例如 `com.example.AvailabilityIT::rejectConflict`。以 Failsafe XML 的 classname 和 name 为准，Surefire 同名用例不能代替集成测试。测试源码在目录清单中标为 test，Java 和 Kotlin 测试由独立 QA 在开发前生成并冻结。缺少全部映射的旧项目可读取，新执行需先补齐。部分映射、重复映射均需修正。pytest 项目可选用同一字段绑定 JUnit 用例 ID，现有独立验收包继续生效。
- **多组件规划**。把本文示例中的版本、组件和验收设置放入详细设计的 `engineering_v2` 字段。可直接参考[设备预约双端详细设计](../../examples/engineering-v2.json)。开发依赖用任务的 `depends_on`，构建依赖用组件的 `build_after`，运行资源用 `requires`，契约用 `provides` 和 `consumes`。组件根目录互不重叠。每个写入任务指定 `component_id`，文件写入全集覆盖 `repo_layout`。默认使用 local 配置，必选需求对应场景与全部组件构建自动加入，配置继承只能增加检查。
- **交付清单与可观测性（PR6）**。统一生成 `release-manifest.json`（含 `delivery_mode`、`environment_mode`、`artifacts`、`platform_packaging_required`、迁移版本、配置示例、四态摘要与 `manifest_digest`），支持干净目录复建复验（`POST /studio/runs/{rid}/release/rebuild-verify`）、单期一键审批放行（`POST /studio/runs/{rid}/release/approve`）及审批失效防篡改。前端报告与「证据与接管」面板支持四态区分、平台/模型失败/人工修改/重试/耗时/Token 统计与需求→工作包→场景→证据→修复记录下钻。
- **执行限制**。工作流画布返回 `engineering`，可检查构建顺序、资源依赖、验收清单与阻塞项。支持 Python、Node、Maven 组件，具体动作、数据库和验收驱动见[组件运行说明](component-runtime.md)。尚未接入的能力（如真机、真实第三方商户与外部平台签名打包）在预检或交付清单中明确标注。V2 暂不接受单栈全局覆盖率阈值。

### 本地验证

在安装了 `backend/requirements.txt` 的环境中运行以下命令。若要运行真实 JVM 夹具，将 `STUDIO_MAVEN` 设为本机 Maven 可执行文件绝对路径，并配置支持 Java 17 的 JDK。夹具使用固定模型输出、真实 Git 与 Maven，不需要模型凭据。

```text
python -m pytest tests/test_wf_engineering.py -q -rs
python -m pytest tests backend/tests -q -rs
python -m backend.app.contracts.export_schema --check
node --test
```

## 1. 交付边界

WF 对已确认范围内的需求、工程计划、源代码、可复现构建、运行环境说明、验证证据和候选交付物负责。沿用需求、设计、计划确认和最终人工审批。平台可以明确报告缺少工具、凭据或人工验证。模拟通过、真实联调通过、允许发布分别呈现。生产账号申请、真实交易和上线运营由项目方控制。

| 归属 | 放什么 | 如何约束 |
| --- | --- | --- |
| WF 核心 | 组件图、任务调度、契约版本、资源租约、检查结果、恢复、发布判定 | 仅依赖稳定接口和能力标识，不读取项目名称、技术栈名称或业务词 |
| 平台适配器 | 工具链识别、构建、测试报告解析、客户端驱动、依赖服务、制品打包 | 平台维护注册表，逐个做一致性测试。每个适配器可跨项目复用 |
| 项目蓝图与独立验收包 | 组件选型、业务状态与规则、具体 API、迁移、测试数据、必测用例、环境配置 | 放在项目工作区或 examples 下。业务变化只改项目输入和测试 |

首版以单仓多目录为界，沿用现有 Git Worktree 和 LangGraph。先支持本地受控运行及 CI，不引入跨仓事务、分布式集群或新的编排引擎。

## 2. 当前链路与缺口

下列路径相对 backend/studio，按工作区代码定位。

| 位置 | 已实现 | 对复杂项目的影响 |
| --- | --- | --- |
| models.py:161–231、prompts.py:43 | 一份 TargetStack、一组命令、API、DDL 和 HTTP 场景 | 无法分别声明各端目录、工具、依赖与制品。纯客户端或库也被要求填 API、表和至少三条场景 |
| flow.py:12–49、execution_core.py:312 起 | 工作包 DAG、依赖检查、可配置检查节点 | 检查选项按主后端判断。开发依赖、构建顺序、启动就绪条件缺少独立表达 |
| sandbox.py:72–145、execution_api.py:430 | 受限命令与预览，已有 Python、Maven、Android、Windows 等路径 | Maven 由命令字符串识别。单启动命令无法证明多服务已就绪，也没有在该入口看到通用 Node 构建和客户端联调 |
| collaboration.py:23 起、codegen/context_retriever.py:217 | 有唯一写入者、交接事实和上下文检索 | Agent 交接不等同于消费者兼容检查。按相关性截取可能遗漏必要契约 |
| execution_core.py:980、1166–1184 | Maven 工作包可先过文件检查，集成阶段读取 Failsafe 结果 | sandbox.py:375 起已过滤旧报告，但 Maven 跳过项未计入 skipped，统计通过数不能证明逐条设计场景被执行。FastAPI 另有场景名比对 |
| acceptance.py:40–69、87 起、smoke_runner.py:13–51 | 独立冻结、必测节点、覆盖率和进程内 HTTP 测试 | 部分规则绑定 pytest、coverage.py 和 TestClient。自动提取特定字段不适合多角色、多服务场景 |
| iterations.py:13–35 | 文件影响分析、任务依赖闭包、已有实现局部修复 | 下游回归工作包筛选限定 FastAPI。新增接口或模块需要重规划，缺少契约变更后的局部重规划 |
| release.py:8–36、git_delivery.py | 有提交绑定审批与 Git 交付，Windows 候选包绑定 EXE 摘要 | 需统一描述多个制品与同一份验证报告的对应关系 |

## 3. 建议的数据模型

新增可选 engineering_v2 分支，旧版经 normalize_v1 转换。两者编译成同一个内部执行计划。旧版数据原样保留，无法无损转换的检查继续走兼容适配器。下例只展示组件与验收关系，省略既有任务和文件清单。

```yaml
schema_version: 2
components:
  - {id: service, root: server, adapter: jvm.maven, provides: [public-api], requires: [db]}
  - {id: console, root: web, adapter: web.node, consumes: [public-api]}
  - {id: client, root: client, adapter: client.miniapp, consumes: [public-api]}
resources:
  - {id: db, provider: sql.mysql, scope: run, migration_owner: service}
contracts:
  - {id: public-api, kind: openapi, source: contracts/public.yaml, version: 1}
requirements:
  - {id: R1, required: true, scenarios: [S1]}
scenarios:
  - {id: S1, driver: journey, spec: qa/S1.yaml, targets: [console, service, client]}
checks:
  - {id: external.live, driver: external, mode: live, spec: qa/external.yaml}
profiles:
  local: {required: [service.verify, console.build, client.build, S1]}
  release: {extends: local, required: [external.live]}
```

示例中的 external.live 是项目声明的外部检查，service.verify 等内置动作由对应适配器提供。组件可以只构建、不启动。契约消费者可基于已冻结定义并行开发，运行场景才要求提供方就绪。构建依赖必须无环，运行时相互调用不直接转为构建依赖。资源提供者也可替换为已有隔离环境。

执行前生成只读锁定清单，记录蓝图、依赖锁文件、契约、独立测试、策略、适配器版本和环境模式的摘要。密钥只存引用。模型不得生成可直接执行的任意命令。编译器拒绝未知适配器、越界路径、重复文件写入者、悬空引用、未覆盖的必选需求和不可执行的必选检查。

## 4. 实施顺序与合并条件

### PR 1 · 先堵住验收漏判（P0）

- 在 acceptance.py 抽出 CheckSpec 与 CheckResult。字段包含 check_id、scenario_ids、component_id、status、commit、baseline_digest、profile、runner_version、evidence、duration、failure_kind。保留原报告字段供旧 UI 读取。
- 独立 QA 在生成前冻结场景 ID 到测试 ID 的映射。Maven 解析 Surefire/Failsafe XML 的类名与方法名，pytest 复用节点 ID。只认可当前运行新生成的报告。禁止用测试总数推断场景通过。场景无法映射时标为未验证，旧项目可读旧报告，不能自动升级成新版通过。
- 必选检查逐项核对。失败、跳过、缺失、证据过期、环境阻塞都不能判通过。文件检查只代表可合并待验证。覆盖率按适配器声明指标、工具和阈值，保留既有 FastAPI 下限，其他栈显式配置，禁止跨语言平均抵消。
- 合并条件：冻结三条场景，仅一条通过时必须指出其余两条。复用旧 XML、零测试、改动基线或切换环境均不能冒充本次通过。

### PR 2 · 蓝图、规划和兼容层（P0）

- 在 models.py 增加版本联合类型，新增 blueprint.py 统一转换与校验。同步 prompts.py、documents.py、adapter.py、backend/app/planner、execution_core.py 的前置校验和前端预览。v2 按实际能力要求数据表与场景，移除无关必填项。
- 任务新增 component_id、requirement_ids、读写文件、契约引用、交付检查、milestone_id。工作包可含跨组件前置任务，但每个写入任务只有一个组件所有者。共享文件由专门任务写入。
- flow.py 分别编译开发 DAG、构建 DAG、资源就绪条件和验收计划。强制检查不可被 UI 删除。确认计划前显示覆盖矩阵、未满足依赖和缺失工具。
- 合并条件：现有单栈样例和历史检查点可读，旧版验收不放宽。一个服务和两个客户端能编译出各自的构建节点，纯客户端不必伪造 DDL。

### PR 3 · 注册式执行器和环境生命周期（P0）

- 新增 runners/ 与 resources/。适配器声明 probe、build、test、start、ready、collect、stop 等可选动作及产物类型。先包装现有路径，再补 Node/Web、平台客户端工具。执行前检查版本、锁文件、设备和依赖可用性。
- sandbox.py 继续负责目录、进程树、超时和环境变量限制。将逻辑动作映射为受控参数。构建脚本本身能执行代码，处理生成项目时使用隔离执行环境，按需分配网络和临时凭据，禁止继承宿主机完整权限与密钥。
- 资源管理器按 run/工作包分配端口、数据库或 schema、缓存命名空间。按准备、健康检查、迁移、种子数据、运行、回收执行。并行测试隔离写入，最终集成在合并提交上使用干净环境。失败、取消、崩溃恢复均按租约回收，外部已有资源只释放连接。
- 合并条件：并发两轮数据互不可见，服务延迟就绪可等待，依赖缺失在派工前指出，迁移失败停止下游，取消后无本轮残留进程。

### PR 4 · 契约与跨组件验收（P0）

- 增加 contracts/，按需支持 API 规范、事件 schema、状态转换表与迁移版本。项目决定业务语义。生成前冻结生产者与消费者关系，生成客户端类型或契约测试。必读契约按引用精确注入，不参与普通上下文截断。超预算时拆包。
- 扩展 smoke_runner.py 为场景调度器。支持真实 HTTP、浏览器、平台客户端、事件订阅、受控时间和外部回调驱动。步骤显式声明角色会话、提取路径、断言、等待超时和清理动作。每个场景独立变量空间，禁止靠上条用例残留数据通过。
- 外部连接按接口提供模拟、测试环境和真实环境模式。模拟器验证重复、乱序、失败和超时，保留模式标签。真实环境必须单独取证。缺少客户端工具时明确标记阻塞，API 测试不可替代客户端操作。
- 合并条件：故意修改一个返回字段，必须定位受影响消费者。接口正常但按钮失效时 UI 检查失败。重复事件只触发一次业务效果由项目断言验证。

### PR 5 · 长任务、恢复和回归（P1，完整试跑前完成）

- 复用现有检查点和 iterations.py。按可运行的纵向功能分里程碑，每轮只细化当前任务，冻结全局接口与前序验收。每个里程碑合并后执行累计回归。预算按模型调用、耗时、修复次数分别控制，超限保留证据和恢复点。
- 变更影响集合为文件所有者、契约消费者、迁移依赖及任务后继的传递闭包。删除 FastAPI 专属回归筛选。新增接口走变更提案，列出影响和新版基线，确认后只重排受影响工作包。分析不完整时全量回归。
- 恢复时比对输入摘要，重新探测资源。实现错误交给所有者修复，环境错误交资源管理器处理，契约冲突退回设计，验收歧义交独立 QA。开发 Agent 无权降低门槛。
- 合并条件：中断后继续不重复执行已确认的有效任务，修改公共契约会触发全部消费者回归。最终候选提交仍须完整运行所有必选检查。

### PR 6 · 交付与可观测性（P1）

- 扩展 release.py、git_delivery.py、execution_api.py 和前端报告，生成 release-manifest，绑定提交、环境模式、验收摘要、各组件制品摘要、迁移版本、配置示例、启动与回滚说明。审批任一绑定项变化即失效。
- UI 从需求下钻到工作包、场景、证据与修复记录。区分构建通过、模拟联调通过、真实联调通过、等待人工审批。分别记录平台失败、模型失败、人工修改、重试、耗时及成本。
- 合并条件：在干净目录从候选版本复建并复验，替换任何制品后拒绝沿用旧审批。支持纯源码交付配置，明确哪些端仍需平台侧打包。

## 5. 验证通用性与目标项目

每次改造先跑已有 test_execution_core、test_sandbox_flow、test_acceptance_baseline、test_chat_iterations 和 test_git_delivery，再增加适配器一致性测试、跨组件故障注入及真实工具链集成测试。固定模型响应用于验证编排，真实模型完整跑用于评价交付能力，两类结果分开报告。

| 验证工程 | 核心问题 | 通过依据 |
| --- | --- | --- |
| 现有 OMS | 旧项目是否退化 | 保留原冻结验收包、必测节点、覆盖率及 HTTP 场景 |
| 非餐饮双端样例，如设备预约 | 是否能替换行业和技术栈 | Python 服务与 Web 客户端完成预约、冲突拒绝、取消、状态同步。只换项目输入与已注册适配器 |
| 苍穹外卖完整版 | 三端和异步依赖能否联合交付 | 使用同一版核心，完整验收包逐项通过。模拟和真实联调分列 |

目标项目建议先冻结完整需求矩阵，再按以下顺序做累计验收。纵向试跑只用于提前发现问题，不缩减最终范围。

1. 三端可构建，数据库与缓存可重建。后台发布商品，客户端可见，验证一条跨端链路。
2. 补齐员工与权限、营业状态、分类、菜品、套餐、口味、文件、登录、地址簿和购物车。
3. 下单、支付回调、接单、拒单、取消、配送、完成、退款、历史订单、再来一单，覆盖越权、重复提交、并发和失败补偿。
4. 来单提醒、催单、定时任务、工作台、报表与导出。核对交易明细和汇总一致性。
5. 从干净环境复建、复验、审批。需要真实平台的项目单列缺失条件。最终范围以确认后的需求清单为准。

通用性判据是更换业务时核心代码零修改，更换工具时只增加适配器及其测试。禁止在核心提示词、调度器、验收器中加入行业字段或样例名称分支。保留失败记录，按同一冻结输入重复试跑并报告通过次数与总次数。
