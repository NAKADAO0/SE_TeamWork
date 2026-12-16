# 跨境电商 ERP 轻量桌面版（CrossBorder ERP Desktop）：运营与审核人员在 Windows 单机离线桌面上管理跨境 SKU 多仓库存、创建并履约跨境订单、处理低库存补货审批，并通过看板与审计日志掌握经营情况；本期交付 4 个模块的 WinForms 单文件 exe，数据本地 XML 持久化，附带 --smoke-test 全链路冒烟校验。 · 需求评审文档

- **评审对象**：跨境电商 ERP 轻量桌面版（CrossBorder ERP Desktop）：运营与审核人员在 Windows 单机离线桌面上管理跨境 SKU 多仓库存、创建并履约跨境订单、处理低库存补货审批，并通过看板与审计日志掌握经营情况；本期交付 4 个模块的 WinForms 单文件 exe，数据本地 XML 持久化，附带 --smoke-test 全链路冒烟校验。 需求基线（`SPEC-DRAFT`）
- **需求审查门禁**：通过（无阻断项）
- **负责人确认备注**：确认 requirements 阶段方案

## 1. 需求逐项覆盖与可测试性评审表
| 需求编号 | 需求目标 | 归属模块 | 实现任务 | 验证任务 | 评审结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `R1` | 运营人员可新增、查询、编辑跨境 SKU，字段含 SKU编码、品名、目标站点 US/EU/JP、USD采购成本、CNY零售参考价、国内仓可用库存、海外仓可用库存、安全库存阈值；编辑仅开放品名、目标站点、USD采购成本、CNY零售参考价、安全库存阈值，SKU编码为主键不可改，国内仓/海外仓可用库存字段只读不可修改 | M1 | T-M1-SVC, T-M1-UI, T-MAINFORM, T-INTEGRATION | T-M1-VERIFY | 已闭环（验收与任务对齐） |
| `R2` | 创建跨境订单时对全部明细原子校验所选仓库可用库存，充足则一次性扣减，任一明细不足则整单拒绝且所有库存保持不变 | M2 | T-M2-SVC, T-M2-UI, T-MAINFORM, T-INTEGRATION | T-M2-VERIFY | 已闭环（验收与任务对齐） |
| `R3` | 订单支持标记已发货（仅状态变更）与退单（按原明细原仓回滚库存） | M2 | T-M2-SVC, T-M2-UI, T-MAINFORM, T-INTEGRATION | T-M2-VERIFY | 已闭环（验收与任务对齐） |
| `R4` | 任一仓可用库存低于安全库存阈值时产生低库存预警，审核人员可提交/审批补货单，通过后目标仓库存增加，驳回仅改状态 | M3 | T-M3-SVC, T-M3-UI, T-MAINFORM, T-INTEGRATION | T-M3-VERIFY | 已闭环（验收与任务对齐） |
| `R5` | 自动记录所有库存变更、订单扣减/退单、补货审批事件，并提供总 SKU 数、低库存预警数、订单总数、库存总货值汇总；日志支持操作类型下拉与 SKU 关键字双条件筛选，默认显示最近 200 条、全量保留 | M4 | T-M4-SVC, T-M4-UI, T-MAINFORM, T-INTEGRATION | T-M4-VERIFY | 已闭环（验收与任务对齐） |
| `R6` | 数据持久化到 STUDIO_APP_DATA 指定目录的本地 XML，重启后完整恢复 | M1 | T-BASE-01, T-M1-SVC, T-M2-SVC, T-M3-SVC, T-M4-SVC, T-SMOKE, T-INTEGRATION | T-BASE-02 | 已闭环（验收与任务对齐） |
| `R7` | 程序可由 csc.exe /target:winexe 编译为单一 exe，界面为中文 WinForms TabControl 4 页签、UTF-8，单机离线运行 | 通用 | T-BASE-01, T-MAINFORM, T-BUILD, T-INTEGRATION | T-R7-VERIFY | 已闭环（验收与任务对齐） |
| `R8` | --smoke-test 模式不弹窗，调用真实服务层完成四段闭环校验，全部通过后写 smoke.ok 并以退出码 0 退出；任一断言失败时不写 smoke.ok 且退出码为 1 | 通用 | T-BASE-01, T-SMOKE, T-INTEGRATION | T-SMOKE-VERIFY | 已闭环（验收与任务对齐） |

## 2. 历史评审与决策记录
- `2026-12-09T05:58:24.989964+00:00` · **需求分析** v2 · 确认通过：确认 requirements 阶段方案
- `2026-12-09T06:03:18.567381+00:00` · **产品设计** v1 · 确认通过：确认 product 阶段方案

## 3. 范围守恒与签字结论
- **纳入项数量**：7 项
- **显式排除项数量**：12 项
- **评审结论**：同意冻结本需求基线并转入开发与验证阶段

## 4. 真实执行指标

- 本次运行尚未产生真实执行记录（未启动 L2 沙箱执行，或集成门禁未通过）。
- 真实执行完成后，本表将自动回填：产物文件清单、commit_sha、单测通过率、覆盖率、自愈重试次数与 HITL 审批记录。
