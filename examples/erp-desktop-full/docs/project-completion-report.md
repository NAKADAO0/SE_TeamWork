# 跨境电商 ERP 轻量桌面版（CrossBorder ERP Desktop）：运营与审核人员在 Windows 单机离线桌面上管理跨境 SKU 多仓库存、创建并履约跨境订单、处理低库存补货审批，并通过看板与审计日志掌握经营情况；本期交付 4 个模块的 WinForms 单文件 exe，数据本地 XML 持久化，附带 --smoke-test 全链路冒烟校验。 · 项目完成情况说明书

- **运行编号**：`RUN-53a5a94821a8`
- **当前状态**：complete（计划 `PLAN-9A3AD9286A`）
- **目标达成概述**：让跨境电商运营人员在一台 Windows 电脑上离线完成商品库存管理、订单扣减防超卖、低库存补货审批和经营看板审计四件事，本期交付可由 csc.exe 编译的单一 exe 与本地 XML 持久化。

## 1. 全流程阶段达成情况
| 工程阶段 | 完成状态 | 核心记录 / 摘要 |
| :--- | :--- | :--- |
| 输入简报 | 已完成 | 交付一个 Windows 桌面端单机跨境电商 ERP 轻量版（CrossBorder ERP Desktop），使用兼容 .NET Framework 4.0/4.8 的 C# 5 语法与 WinForms，禁止第三方 NuGet 包与外部数据库，源码位于 src/，可由 csc.exe /target:winexe 编译为单一可执行文件 .studio-delivery/StudioApp.exe。数据通过环境变量 STUDIO_APP_DATA 指定目录下的本地 XML 文件（如 erp_data.xml）持久化。首版包含 4 个核心模块：M1 商品与多仓库存管理（SKU 编码、品名、目标站点 US/EU/JP、USD 采购成本、CNY 零售参考价、国内仓/海外仓可用库存、安全库存阈值）；M2 跨境订单履约与防超卖扣减（订单号、渠道 Amazon/Shopee/TikTok、货币 USD/CNY、固定参考汇率 1 USD = 7.20 CNY、订单明细，原子校验并扣减库存，不足则拒绝且库存不变，支持已发货标记与退单回滚）；M3 低库存预警与补货审批（低于安全库存阈值触发补货单，审批通过/驳回，通过后自动增加库存）；M4 操作审计日志与经营看板（记录库存变更、订单扣减/退单、补货审批事件，汇总总 SKU 数、低库存预警数、订单总数、库存总货值）。界面为 WinForms TabControl 4 个标签页，中文界面、UTF-8 编码。非目标：用户登录/OAuth/多租户/在线支付网关/实时汇率外部 API/云同步/移动端适配。内置 `--smoke-test` 命令行冒烟测试模式，不弹窗，走真实服务层完成全链路闭环校验（创建 SKU 与库存 → 订单扣减与超卖拦截 → 低库存预警与补货审批 → 重新从 XML 加载校验持久化），全部断言通过后在 STUDIO_APP_DATA 写出 smoke.ok 并以退出码 0 退出。 |
| 需求分析 | 已确认 | 确认 requirements 阶段方案 |
| 产品设计 | 已确认 | 确认 product 阶段方案 |
| 详细设计文档 | 已生成 | 基于已确认 design_spec v2，为 WinForms 单文件 exe 的 4 模块（SKU 库存、订单履约、补货审批、看板日志）给出 C# 5/.NET Framework 4.8 可实施的实体、服务接口、XML 持久化、页签交互与冒烟闭环详细设计。 |
| 系统架构 | 已确认 | 确认 architecture 阶段方案 |
| 任务规划与编排 | 20 子任务 / 12 批 | PLAN-9A3AD9286A |
| 验证与人工放行 | 待审查 | - |

## 2. 编排工作包与任务拆解交付总览
| 工作包编号 | 大任务名称 | 包含子任务数 | 交付目标摘要 |
| :--- | :--- | :--- | :--- |
| `WP1` | 基座契约与持久化底座 | 2 | 交付实体模型、DataStore 原子 XML 持久化与 Program 双入口骨架，以及对应契约验证（唯一拥有 src/Tests/ServiceTests.cs） |
| `WP2` | M1 商品与多仓库存管理 | 3 | 交付 SkuService、Tab1 商品库存页与 SKU 编辑对话框，以及 R1 验收验证 |
| `WP3` | M2 跨境订单履约与防超卖 | 3 | 交付 OrderService 原子扣减与状态机、Tab2 订单履约页与新建订单对话框，以及 R2/R3 验收验证 |
| `WP4` | M3 低库存预警与补货审批 | 3 | 交付 ReplenishService 低库存联动与审批、Tab3 补货审批页，以及 R4 验收验证 |
| `WP5` | M4 审计日志与经营看板 | 3 | 交付 AuditService/DashboardService 筛选与汇总、Tab4 看板日志页，以及 R5 验收验证 |
| `WP6` | 冒烟闭环、主窗体装配与编译交付 | 5 | 交付 SmokeRunner 四段断言、MainForm 四页签容器、build.bat 编译脚本，以及 R8 退出契约与 R7 编译界面验收验证 |
| `WP7` | 端到端集成与冒烟验证 | 1 | 合并全部工作包后统一构建单文件 exe、运行 --smoke-test 与 4 页签离线冒烟 |

## 3. 工程产物清单
- `《需求规格说明书》`（Markdown / HTML）
- `《概要设计说明书》`（含产品方案核心关键词）
- `《详细设计说明书》`（5 章节实体、接口与流程契约）
- `《项目完成情况说明书》`、`《需求评审文档》`、`《基础实验评审表》`

## 4. 真实执行指标

- 本次运行尚未产生真实执行记录（未启动 L2 沙箱执行，或集成门禁未通过）。
- 真实执行完成后，本表将自动回填：产物文件清单、commit_sha、单测通过率、覆盖率、自愈重试次数与 HITL 审批记录。

## 5. 待跟踪假设与后续迭代建议
- 复用 design_spec 中 detailed_design.repo_layout 的文件清单作为各任务 target_files 与 test_files 的唯一来源
- src/Tests/ServiceTests.cs 由 WP1 的 T-BASE-02 单一所有，其他工作包的验证任务通过 depends_on 消费其产物，不重复声明该文件
- Service 层与 SmokeRunner 不引用 System.Windows.Forms，UI 层通过构造注入的 Service(ErpData, DataStore) 实例调用服务
- 所有写操作在服务层内部按 校验→改内存→写审计→CheckLowStock→DataStore.Save 顺序执行，UI 不直接操作 DataStore
- 集成阶段在全部工作包合并后统一构建与冒烟，单个工作包不单独产出 exe
- R7 断网环境判定采用禁用网卡或断开网络方式，不改变验收要求
- 补货建议量公式（安全阈值×2−当前可用库存，≤0 取安全阈值）按 I10 实现，仅作可编辑默认值
