# 跨境电商 ERP 轻量桌面版（CrossBorder ERP Desktop）详细设计说明书

> 基于已确认 design_spec v2，为 WinForms 单文件 exe 的 4 模块（SKU 库存、订单履约、补货审批、看板日志）给出 C# 5/.NET Framework 4.8 可实施的实体、服务接口、XML 持久化、页签交互与冒烟闭环详细设计。

## 1. 引言
- **编写目的**：将已确认的 design_spec（R1-R8、M1-M4、I1-I15、C1-C6）展开为开发与测试可直接实施的实现细节：明确数据实体与 XML 结构、服务层方法签名与校验规则、WinForms 页签与对话框交互、原子扣减与低库存联动时序、审计与看板口径、--smoke-test 断言清单与退出码契约，指导编码、编译与 studio-windows verify 验证。
- **术语定义**：
  - `STUDIO_APP_DATA`：环境变量指定的本地数据目录，存放 erp_data.xml 与 smoke.ok
  - `原子扣减`：订单全部明细先校验后一次性扣减，任一明细不足则整单拒绝且库存不变
  - `目标仓`：订单明细行显式指定的发货仓，取值为国内仓或海外仓，不做站点到仓库映射
  - `低库存预警`：任一仓可用库存 < 安全库存阈值的 SKU，按 SKU 去重计数
  - `建议补货量`：安全阈值×2 − 当前可用库存，≤0 时取安全阈值，仅作可编辑默认值
  - `固定汇率`：1 USD = 7.20 CNY，仅用于看板库存总货值折算，不改订单原币金额
  - `smoke.ok`：冒烟全部断言通过后写入 STUDIO_APP_DATA 的成功标记文件

## 2. 模块概述
- **职责范围**：职责范围：M1 SKU 新增/查询/编辑与库存只读展示；M2 订单创建、原子扣减、标记已发货、退单回滚；M3 低库存预警生成、补货单人工/自动提交与审批通过/驳回；M4 审计日志记录与双条件筛选、看板四项汇总；以及 XML 原子持久化、4 页签中文界面与 --smoke-test 冒烟闭环。边界：不含登录/多租户/支付网关/汇率 API/云同步/时间范围筛选/库存直改入口/站点映射/轮询刷新/多实例并发。
- **上下游依赖**：
  - 调用方：WinForms 主窗体与 4 个页签/模态对话框（UI 层）
  - 调用方：--smoke-test 入口 Program.Main（冒烟层）
  - 被调用：Service 层（SkuService/OrderService/ReplenishService/AuditService/DashboardService）
  - 被调用：DataStore（XML 加载与临时文件+替换原子写入）
  - 被调用：.NET Framework 4.8 标准库（System.Windows.Forms、System.Xml、System.Runtime.Serialization）
  - 下游产物：STUDIO_APP_DATA/erp_data.xml、STUDIO_APP_DATA/smoke.ok、.studio-delivery/StudioApp.exe

## 3. 数据结构设计
### 3.1 Sku（SKU 主数据）
跨境商品 SKU 主数据，SKU编码为唯一主键不可改；库存字段仅由库存变更服务修改，编辑对话框只读（I5、R1）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | 是 | 内部自增主键（XML 中为 SkuId） |
| `skuCode` | `string` | 是 | SKU编码，唯一主键，非空不可重复不可修改 |
| `productName` | `string` | 是 | 品名，编辑可改 |
| `targetSite` | `string` | 是 | 目标站点，枚举 US/EU/JP |
| `usdCost` | `decimal` | 是 | USD采购成本，非负 |
| `cnyPrice` | `decimal` | 是 | CNY零售参考价，非负 |
| `domesticStock` | `int` | 是 | 国内仓可用库存，非负，编辑态只读 |
| `overseasStock` | `int` | 是 | 海外仓可用库存，非负，编辑态只读 |
| `safetyThreshold` | `int` | 是 | 安全库存阈值，非负，编辑可改 |

### 3.2 Order（跨境订单）
订单头+明细集合，订单号唯一；状态流转 待发货→已发货/已退单，已退单不可再操作（I6、R2、R3）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | 是 | 内部自增主键（XML 中为 OrderId） |
| `orderNo` | `string` | 是 | 订单号，唯一 |
| `channel` | `string` | 是 | 渠道，枚举 Amazon/Shopee/TikTok |
| `currency` | `string` | 是 | 货币，枚举 USD/CNY |
| `status` | `string` | 是 | 状态，枚举 待发货/已发货/已退单 |
| `createdAt` | `datetime` | 是 | 创建时间 ISO 8601 |
| `lines` | `List<OrderLine>` | 是 | 订单明细集合，至少 1 行 |

### 3.3 OrderLine（订单明细）
明细行显式指定发货仓，不做站点到仓库隐式映射（I9）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `skuCode` | `string` | 是 | SKU编码，须存在于 Sku |
| `quantity` | `int` | 是 | 数量，必须 > 0 |
| `unitPrice` | `decimal` | 是 | 单价，必须 > 0 |
| `warehouse` | `string` | 是 | 发货仓，枚举 国内仓/海外仓 |

### 3.4 ReplenishOrder（补货单）
低库存触发或人工提交的补货审批单（I7、R4）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | 是 | 内部自增主键 |
| `replenishNo` | `string` | 是 | 补货单号，唯一 |
| `skuCode` | `string` | 是 | SKU编码 |
| `warehouse` | `string` | 是 | 目标仓，枚举 国内仓/海外仓 |
| `quantity` | `int` | 是 | 补货数量，必须 > 0 |
| `triggerReason` | `string` | 是 | 触发原因，枚举 自动/人工 |
| `status` | `string` | 是 | 状态，枚举 待审批/已通过/已驳回 |
| `submittedAt` | `datetime` | 是 | 提交时间 |
| `approvedAt` | `datetime` | 否 | 审批时间，未审批为空 |
| `approvalNote` | `string` | 否 | 审批备注，可空 |

### 3.5 AuditLog（审计日志）
全量保留不清理，界面默认展示最近 200 条（I8、I12、R5）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | 是 | 内部自增主键 |
| `occurredAt` | `datetime` | 是 | 事件时间 ISO 8601 |
| `opType` | `string` | 是 | 操作类型：新增SKU/编辑SKU/订单扣减/订单退单/标记发货/补货审批通过/补货审批驳回 |
| `skuCode` | `string` | 是 | 关联 SKU编码 |
| `qtyDelta` | `int` | 是 | 数量变化，正数为 +、负数为 -，状态类事件为 0 |
| `summary` | `string` | 是 | 摘要说明 |

### 3.6 ErpData（XML 根）
STUDIO_APP_DATA/erp_data.xml 根实体，聚合四类集合，单进程写入

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | 是 | 根节点固定标识，值为 1 |
| `skus` | `List<Sku>` | 是 | SKU 集合 |
| `orders` | `List<Order>` | 是 | 订单集合 |
| `replenishOrders` | `List<ReplenishOrder>` | 是 | 补货单集合 |
| `auditLogs` | `List<AuditLog>` | 是 | 审计日志全量集合 |

## 4. 接口设计
### 新增 SKU
- **接口名称 / 路径**：`SkuService.CreateSku(SkuInput input)`
- **输入参数**：
  - skuCode 非空且唯一
  - productName 非空
  - targetSite ∈ {US,EU,JP}
  - usdCost ≥ 0
  - cnyPrice ≥ 0
  - domesticStock ≥ 0
  - overseasStock ≥ 0
  - safetyThreshold ≥ 0
- **输出结果**：返回新建 Sku；写审计「新增SKU」；触发低库存检查；立即保存 XML
- **异常错误码**：
  - E_DUP_SKU：SKU编码重复
  - E_INVALID_FIELD：字段为空/枚举非法/数值为负

### 编辑 SKU
- **接口名称 / 路径**：`SkuService.UpdateSku(string skuCode, SkuEditInput input)`
- **输入参数**：
  - skuCode 存在
  - 仅允许改 productName/targetSite/usdCost/cnyPrice/safetyThreshold
  - 库存两字段不接收（UI 置灰）
- **输出结果**：返回更新后 Sku；写审计「编辑SKU」；库存不变；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：SKU不存在
  - E_INVALID_FIELD：字段非法

### 查询 SKU
- **接口名称 / 路径**：`SkuService.SearchSkus(string keyword)`
- **输入参数**：
  - keyword 可空，按 SKU编码或品名包含匹配（不区分大小写）
- **输出结果**：返回匹配 Sku 列表，按 skuCode 升序
- **异常错误码**：
  - 无

### 创建订单（原子扣减）
- **接口名称 / 路径**：`OrderService.CreateOrder(OrderInput input)`
- **输入参数**：
  - orderNo 非空唯一
  - channel ∈ {Amazon,Shopee,TikTok}
  - currency ∈ {USD,CNY}
  - lines ≥ 1 行
  - 每行 skuCode 存在、quantity > 0、unitPrice > 0、warehouse ∈ {国内仓,海外仓}
- **输出结果**：全部明细库存充足时一次性扣减并返回订单；写审计「订单扣减」（每明细一条）；触发低库存检查；立即保存 XML
- **异常错误码**：
  - E_DUP_ORDER：订单号重复
  - E_LINE_INVALID：明细字段非法
  - E_INSUFFICIENT_STOCK：任一明细库存不足，返回缺口 SKU 与缺口数量，整单拒绝且库存不变

### 标记已发货
- **接口名称 / 路径**：`OrderService.MarkShipped(string orderNo)`
- **输入参数**：
  - orderNo 存在且状态为 待发货
- **输出结果**：仅状态改为 已发货，库存不变；写审计「标记发货」；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：订单不存在
  - E_INVALID_STATUS：非待发货状态（已发货/已退单）

### 订单退单
- **接口名称 / 路径**：`OrderService.RefundOrder(string orderNo)`
- **输入参数**：
  - orderNo 存在且状态为 待发货或已发货
- **输出结果**：按原明细原仓回滚库存，状态改为 已退单；写审计「订单退单」（每明细一条）；触发低库存检查；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：订单不存在
  - E_INVALID_STATUS：状态为已退单

### 人工新建补货单
- **接口名称 / 路径**：`ReplenishService.CreateManual(string skuCode, string warehouse, int quantity)`
- **输入参数**：
  - skuCode 存在
  - warehouse ∈ {国内仓,海外仓}
  - quantity > 0
- **输出结果**：创建 待审批 补货单（触发原因=人工）；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：SKU不存在
  - E_INVALID_FIELD：数量 ≤ 0 或枚举非法
  - E_DUP_PENDING：同 SKU+目标仓已存在待审批单

### 审批通过
- **接口名称 / 路径**：`ReplenishService.Approve(string replenishNo, string note)`
- **输入参数**：
  - replenishNo 存在且状态为 待审批
  - note 可空
- **输出结果**：目标仓库存 += quantity；状态改为 已通过并记录审批时间/备注；写审计「补货审批通过」；触发低库存检查；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：补货单不存在
  - E_INVALID_STATUS：非待审批状态

### 审批驳回
- **接口名称 / 路径**：`ReplenishService.Reject(string replenishNo, string note)`
- **输入参数**：
  - replenishNo 存在且状态为 待审批
  - note 可空
- **输出结果**：仅状态改为 已驳回，库存不变；写审计「补货审批驳回」；立即保存 XML
- **异常错误码**：
  - E_NOT_FOUND：补货单不存在
  - E_INVALID_STATUS：非待审批状态

### 低库存检查与自动补货单
- **接口名称 / 路径**：`ReplenishService.CheckLowStock()`
- **输入参数**：
  - 无，由库存变更成功后调用
- **输出结果**：对每个 任一仓 < 阈值 且 无同 SKU+目标仓待审批单 的 SKU 生成 待审批 补货单（触发原因=自动，数量=建议补货量）；立即保存 XML
- **异常错误码**：
  - 无

### 审计日志筛选
- **接口名称 / 路径**：`AuditService.QueryLogs(string opType, string skuKeyword, int take)`
- **输入参数**：
  - opType 为空或「全部」表示不限；否则精确匹配
  - skuKeyword 为空表示不限；否则 SKU 包含匹配（不区分大小写）
  - 两条件 AND 组合
  - take 默认 200
- **输出结果**：按 occurredAt 倒序返回最多 take 条日志（全量数据保留于 XML）
- **异常错误码**：
  - 无

### 看板汇总
- **接口名称 / 路径**：`DashboardService.GetSummary()`
- **输入参数**：
  - 无，基于当前内存数据快照
- **输出结果**：返回 { totalSku, lowStockCount, orderCount, inventoryValueCny }；totalSku=SKU 行数；lowStockCount=任一仓<阈值的 SKU 去重数；orderCount=订单总数；inventoryValueCny=Σ(国内+海外库存)×usdCost×7.20
- **异常错误码**：
  - 无

### XML 加载
- **接口名称 / 路径**：`DataStore.Load()`
- **输入参数**：
  - 读取 STUDIO_APP_DATA/erp_data.xml，文件不存在时返回空 ErpData
- **输出结果**：反序列化为 ErpData；损坏时抛出 DataCorruptedException
- **异常错误码**：
  - E_DATA_CORRUPT：XML 解析失败

### XML 原子保存
- **接口名称 / 路径**：`DataStore.Save(ErpData data)`
- **输入参数**：
  - 无，单进程调用
- **输出结果**：序列化到 erp_data.xml.tmp 后替换为 erp_data.xml（临时文件+替换）
- **异常错误码**：
  - E_IO_WRITE：写入或替换失败

### 冒烟入口
- **接口名称 / 路径**：`Program.Main(string[] args) 含 --smoke-test`
- **输入参数**：
  - args 含 --smoke-test
  - 读取 STUDIO_APP_DATA
- **输出结果**：不创建窗体，调用真实服务层执行四段闭环断言；全部通过写 smoke.ok 并退出码 0
- **异常错误码**：
  - 退出码 1：任一断言失败，不写 smoke.ok

### 健康检查
- **接口名称 / 路径**：`GET /health（本地 HTTP 探活，可选）`
- **输入参数**：
  - 无
- **输出结果**：{status:ok}
- **异常错误码**：
  - 无

## 5. 处理流程与核心逻辑
### SKU 新增/编辑流程（R1）
1. 1. UI 模态对话框收集字段，前端校验非空与数值可解析
2. 2. 调用 SkuService.CreateSku/UpdateSku，服务层校验唯一性、枚举、非负
3. 3. 更新内存 ErpData，写审计日志（新增SKU/编辑SKU）
4. 4. 调用 ReplenishService.CheckLowStock 检查低库存
5. 5. DataStore.Save 原子写 XML
6. 6. 刷新 Tab1 列表与 Tab4 汇总
- **异常分支**：
  - 校验失败返回错误码，UI 红字提示原因，不改内存不写 XML
  - XML 写失败回滚内存变更并提示 I/O 错误

### 订单创建与原子扣减（R2）
1. 1. 新建订单对话框收集订单头与明细行，前端校验行数 ≥ 1、数量/单价 > 0
2. 2. 服务层校验订单号唯一、枚举合法、SKU 存在
3. 3. 遍历全部明细累加同 SKU 同仓需求，逐项比对可用库存
4. 4. 任一明细不足则返回 E_INSUFFICIENT_STOCK（含缺口 SKU 与缺口数），整单拒绝
5. 5. 全部充足则一次性扣减全部明细库存
6. 6. 写审计「订单扣减」（每明细一条，qtyDelta 为负）
7. 7. 调用 CheckLowStock，DataStore.Save，刷新 Tab2/Tab3/Tab4
- **异常分支**：
  - 库存不足：整单拒绝，所有库存保持操作前值，UI 红字提示具体 SKU 与缺口并保留已填内容
  - 订单号重复：拒绝并提示

### 标记发货与退单（R3）
1. 1. Tab2 选中订单行执行「标记已发货」或「退单」
2. 2. 退单弹出二次确认对话框
3. 3. 服务层校验状态：发货要求 待发货；退单要求 待发货或已发货
4. 4. 发货仅改状态；退单按原明细原仓回滚库存
5. 5. 写审计（标记发货/订单退单），退单后调用 CheckLowStock
6. 6. DataStore.Save，刷新列表与汇总
- **异常分支**：
  - 状态非法（已退单不可再操作）：返回 E_INVALID_STATUS 并提示
  - 退单二次确认取消：不执行任何变更

### 低库存预警与补货审批（R4）
1. 1. 任一库存变更成功后调用 CheckLowStock
2. 2. 对 任一仓 < 阈值 的 SKU 检查是否已有同 SKU+目标仓待审批单
3. 3. 无重复则生成待审批补货单（自动，数量=建议补货量=阈值×2−当前库存，≤0 取阈值）
4. 4. Tab3 展示补货单列表，审核人员选中执行通过/驳回（可填备注）
5. 5. 通过：目标仓库存 += quantity，状态 已通过；驳回：仅状态 已驳回
6. 6. 写审计（补货审批通过/驳回），通过后调用 CheckLowStock，DataStore.Save，刷新库存与日志
- **异常分支**：
  - 同 SKU+目标仓已有待审批单：不重复生成
  - 非待审批状态审批：返回 E_INVALID_STATUS
  - 人工新建补货单重复：返回 E_DUP_PENDING

### 看板与日志（R5）
1. 1. Tab4 页签切换或任一数据变更事件触发 GetSummary 刷新四卡片
2. 2. 用户选择操作类型下拉与 SKU 关键字，双条件 AND 过滤
3. 3. AuditService.QueryLogs 按时间倒序取最近 200 条展示
4. 4. 重置按钮清空两条件并恢复默认 200 条
- **异常分支**：
  - 无匹配记录：表格显示空并提示「无符合条件记录」
  - 不轮询刷新，仅事件驱动

### XML 持久化与启动加载（R6）
1. 1. 启动时读取 STUDIO_APP_DATA/erp_data.xml，不存在则初始化空 ErpData
2. 2. 反序列化四类集合到内存
3. 3. 每次写操作成功后 DataStore.Save：写 erp_data.xml.tmp 再替换 erp_data.xml
4. 4. 关闭程序前确保最后一次 Save 完成
- **异常分支**：
  - XML 损坏：抛出 DataCorruptedException，UI 提示数据文件损坏并退出
  - 写入失败：提示 I/O 错误，保留内存数据供用户重试

### --smoke-test 冒烟闭环（R8）
1. 1. Program.Main 检测 --smoke-test，不创建窗体，读取 STUDIO_APP_DATA
2. 2. 段一：创建 SKU-001（US、10 USD、国内 50、海外 30、阈值 20）并断言列表可见与字段回显
3. 3. 段二：创建订单扣减（国内 10→40）断言成功；再构造超卖订单断言 E_INSUFFICIENT_STOCK 且库存不变
4. 4. 段三：制造低库存（国内 15 < 20）断言预警数 +1 与待审批补货单；审批通过断言库存增加与审计；驳回断言库存不变
5. 5. 段四：DataStore.Save 后重新 Load，断言 SKU/订单/补货单/日志与保存前一致
6. 6. 全部断言通过：写 STUDIO_APP_DATA/smoke.ok，退出码 0
- **异常分支**：
  - 任一断言失败：不写 smoke.ok，退出码 1
  - STUDIO_APP_DATA 未设置或目录不可写：退出码 1 并输出错误

## 6. 目标技术栈与工程结构
- **技术栈**：`csharp` / `windows-desktop` / `sqlite` / `winforms`
- **安装命令**：`csc.exe /target:winexe /out:.studio-delivery/StudioApp.exe /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Xml.dll /r:System.Runtime.Serialization.dll src/**/*.cs`
- **测试命令**：`studio-windows verify`
- **启动命令**：`set STUDIO_APP_DATA=%CD%\data && .studio-delivery\StudioApp.exe`
- **目录规划**：
  - `src/Program.cs` (scaffold, M0): 入口：解析 --smoke-test，正常模式启动 WinForms 主窗体，冒烟模式调用 SmokeRunner 并按结果写退出码
  - `src/MainForm.cs` (frontend, M0): 主窗体：中文 TabControl 4 页签容器，页签切换时刷新对应页数据
  - `src/Models/ErpData.cs` (contract, M0): XML 根实体，聚合 Skus/Orders/ReplenishOrders/AuditLogs 集合
  - `src/Models/Sku.cs` (contract, M1): SKU 实体与 SkuInput/SkuEditInput 输入模型
  - `src/Models/Order.cs` (contract, M2): 订单头与 OrderLine 明细实体、OrderInput 输入模型
  - `src/Models/ReplenishOrder.cs` (contract, M3): 补货单实体与状态枚举
  - `src/Models/AuditLog.cs` (contract, M4): 审计日志实体与操作类型常量
  - `src/Data/DataStore.cs` (backend, M0): XML 加载与临时文件+替换原子写入，路径取 STUDIO_APP_DATA/erp_data.xml
  - `src/Services/SkuService.cs` (backend, M1): SKU 增改查、字段校验、唯一性校验、写审计
  - `src/Services/OrderService.cs` (backend, M2): 订单创建原子扣减、标记发货、退单回滚、状态机校验
  - `src/Services/ReplenishService.cs` (backend, M3): 低库存检查与自动补货单、人工新建、审批通过/驳回
  - `src/Services/AuditService.cs` (backend, M4): 审计日志写入与双条件筛选、最近 200 条截断
  - `src/Services/DashboardService.cs` (backend, M4): 看板四项汇总计算（总 SKU、低库存数、订单总数、库存总货值）
  - `src/Smoke/SmokeRunner.cs` (test, M0): 冒烟四段闭环断言，成功写 smoke.ok 退出 0，失败退出 1
  - `src/Tests/ServiceTests.cs` (test, M0): 预留测试源码：服务层单元断言（扣减、退单、审批、筛选）占位
  - `src/UI/TabInventory.cs` (frontend, M1): Tab1 商品库存页：关键字查询、新增/编辑按钮、SKU 列表
  - `src/UI/DialogSkuEdit.cs` (frontend, M1): SKU 新增/编辑模态对话框，编辑态库存两字段 Enabled=false
  - `src/UI/TabOrders.cs` (frontend, M2): Tab2 订单履约页：订单列表、发货/退单行操作
  - `src/UI/DialogOrderCreate.cs` (frontend, M2): 新建订单对话框：订单头+明细行表格，库存不足红字提示
  - `src/UI/TabReplenish.cs` (frontend, M3): Tab3 补货审批页：补货单列表、通过/驳回、新建补货单
  - `src/UI/TabDashboard.cs` (frontend, M4): Tab4 看板与日志页：四汇总卡片、日志表格与双条件筛选控件
  - `build/build.bat` (scaffold, M0): 调用 csc.exe 编译 src/**/*.cs 产出 .studio-delivery/StudioApp.exe

## 7. 机器契约与冒烟场景
### 数据表 `erp_data.xml（本地 XML 持久化，非关系库）`

```sql
<!-- 根节点 ErpData，聚合四类集合；由 DataStore 以临时文件+替换方式原子写入 -->
<ErpData>
  <Skus>
    <Sku>
      <SkuId>1</SkuId><SkuCode>SKU-001</SkuCode><ProductName>示例品</ProductName>
      <TargetSite>US</TargetSite><UsdCost>10.00</UsdCost><CnyPrice>99.00</CnyPrice>
      <DomesticStock>50</DomesticStock><OverseasStock>30</OverseasStock><SafetyThreshold>20</SafetyThreshold>
    </Sku>
  </Skus>
  <Orders>
    <Order>
      <OrderId>1</OrderId><OrderNo>ORD-001</OrderNo><Channel>Amazon</Channel>
      <Currency>USD</Currency><Status>待发货</Status><CreatedAt>2026-12-09T00:00:00</CreatedAt>
      <Lines><Line><SkuCode>SKU-001</SkuCode><Quantity>10</Quantity><UnitPrice>12.50</UnitPrice><Warehouse>国内仓</Warehouse></Line></Lines>
    </Order>
  </Orders>
  <ReplenishOrders>
    <Replenish>
      <ReplenishId>1</ReplenishId><ReplenishNo>RPL-001</ReplenishNo><SkuCode>SKU-001</SkuCode>
      <Warehouse>国内仓</Warehouse><Quantity>25</Quantity><TriggerReason>自动</TriggerReason>
      <Status>待审批</Status><SubmittedAt>2026-12-09T00:00:00</SubmittedAt><ApprovedAt/><ApprovalNote/>
    </Replenish>
  </ReplenishOrders>
  <AuditLogs>
    <Log>
      <LogId>1</LogId><OccurredAt>2026-12-09T00:00:00</OccurredAt><OpType>新增SKU</OpType>
      <SkuCode>SKU-001</SkuCode><QtyDelta>0</QtyDelta><Summary>新增 SKU SKU-001</Summary>
    </Log>
  </AuditLogs>
</ErpData>
<!-- 非关系库，无索引；查询在内存执行：SKU 按 SkuCode 唯一，订单按 OrderNo 唯一，补货单按 ReplenishNo 唯一，日志按 LogId 自增 -->
```

### 数据表 `smoke.ok（冒烟成功标记）`

```sql
<!-- 冒烟全部断言通过后由 SmokeRunner 写入 STUDIO_APP_DATA/smoke.ok，内容为 PASS 与时间戳；失败时不创建 -->
PASS 2026-12-09T00:00:00
```

### 新增 SKU · `POST SkuService.CreateSku`

```json
{
  "name": "新增 SKU",
  "method": "POST",
  "path": "SkuService.CreateSku",
  "auth_required": false,
  "request_schema": {
    "skuCode": "string 非空唯一",
    "productName": "string 非空",
    "targetSite": "enum US|EU|JP",
    "usdCost": "decimal ≥ 0",
    "cnyPrice": "decimal ≥ 0",
    "domesticStock": "int ≥ 0",
    "overseasStock": "int ≥ 0",
    "safetyThreshold": "int ≥ 0"
  },
  "response_schema": {
    "ok": "bool",
    "sku": "Sku",
    "error": "string"
  },
  "error_codes": [
    "E_DUP_SKU",
    "E_INVALID_FIELD"
  ]
}
```

### 编辑 SKU · `PUT SkuService.UpdateSku`

```json
{
  "name": "编辑 SKU",
  "method": "PUT",
  "path": "SkuService.UpdateSku",
  "auth_required": false,
  "request_schema": {
    "skuCode": "string 存在",
    "productName": "string",
    "targetSite": "enum",
    "usdCost": "decimal",
    "cnyPrice": "decimal",
    "safetyThreshold": "int"
  },
  "response_schema": {
    "ok": "bool",
    "sku": "Sku",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_FIELD"
  ]
}
```

### 创建订单 · `POST OrderService.CreateOrder`

```json
{
  "name": "创建订单",
  "method": "POST",
  "path": "OrderService.CreateOrder",
  "auth_required": false,
  "request_schema": {
    "orderNo": "string 唯一",
    "channel": "enum Amazon|Shopee|TikTok",
    "currency": "enum USD|CNY",
    "lines": "OrderLine[] 至少1行，每行 skuCode/quantity>0/unitPrice>0/warehouse=国内仓|海外仓"
  },
  "response_schema": {
    "ok": "bool",
    "order": "Order",
    "error": "string",
    "shortage": "sku+缺口数"
  },
  "error_codes": [
    "E_DUP_ORDER",
    "E_LINE_INVALID",
    "E_INSUFFICIENT_STOCK"
  ]
}
```

### 标记已发货 · `PATCH OrderService.MarkShipped`

```json
{
  "name": "标记已发货",
  "method": "PATCH",
  "path": "OrderService.MarkShipped",
  "auth_required": false,
  "request_schema": {
    "orderNo": "string 存在且状态=待发货"
  },
  "response_schema": {
    "ok": "bool",
    "order": "Order",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_STATUS"
  ]
}
```

### 订单退单 · `POST OrderService.RefundOrder`

```json
{
  "name": "订单退单",
  "method": "POST",
  "path": "OrderService.RefundOrder",
  "auth_required": false,
  "request_schema": {
    "orderNo": "string 存在且状态∈{待发货,已发货}"
  },
  "response_schema": {
    "ok": "bool",
    "order": "Order",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_STATUS"
  ]
}
```

### 人工新建补货单 · `POST ReplenishService.CreateManual`

```json
{
  "name": "人工新建补货单",
  "method": "POST",
  "path": "ReplenishService.CreateManual",
  "auth_required": false,
  "request_schema": {
    "skuCode": "string 存在",
    "warehouse": "enum 国内仓|海外仓",
    "quantity": "int > 0"
  },
  "response_schema": {
    "ok": "bool",
    "replenish": "ReplenishOrder",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_FIELD",
    "E_DUP_PENDING"
  ]
}
```

### 审批通过 · `POST ReplenishService.Approve`

```json
{
  "name": "审批通过",
  "method": "POST",
  "path": "ReplenishService.Approve",
  "auth_required": false,
  "request_schema": {
    "replenishNo": "string 存在且状态=待审批",
    "note": "string 可空"
  },
  "response_schema": {
    "ok": "bool",
    "replenish": "ReplenishOrder",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_STATUS"
  ]
}
```

### 审批驳回 · `POST ReplenishService.Reject`

```json
{
  "name": "审批驳回",
  "method": "POST",
  "path": "ReplenishService.Reject",
  "auth_required": false,
  "request_schema": {
    "replenishNo": "string 存在且状态=待审批",
    "note": "string 可空"
  },
  "response_schema": {
    "ok": "bool",
    "replenish": "ReplenishOrder",
    "error": "string"
  },
  "error_codes": [
    "E_NOT_FOUND",
    "E_INVALID_STATUS"
  ]
}
```

### 审计日志查询 · `GET AuditService.QueryLogs`

```json
{
  "name": "审计日志查询",
  "method": "GET",
  "path": "AuditService.QueryLogs",
  "auth_required": false,
  "request_schema": {
    "opType": "string 空或操作类型",
    "skuKeyword": "string 空或关键字",
    "take": "int 默认200"
  },
  "response_schema": {
    "logs": "AuditLog[] 按时间倒序"
  },
  "error_codes": []
}
```

### 看板汇总 · `GET DashboardService.GetSummary`

```json
{
  "name": "看板汇总",
  "method": "GET",
  "path": "DashboardService.GetSummary",
  "auth_required": false,
  "request_schema": {},
  "response_schema": {
    "totalSku": "int",
    "lowStockCount": "int",
    "orderCount": "int",
    "inventoryValueCny": "decimal"
  },
  "error_codes": []
}
```

### 健康检查 · `GET /health`

```json
{
  "name": "健康检查",
  "method": "GET",
  "path": "/health",
  "auth_required": false,
  "request_schema": {},
  "response_schema": {
    "status": "string ok"
  },
  "error_codes": []
}
```

### 冒烟场景 · R1+R6 SKU 新增与持久化回显

```json
[
  {
    "method": "POST",
    "path": "SkuService.CreateSku(SKU-001, US, 10 USD, 国内50, 海外30, 阈值20)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "SkuService.SearchSkus(SKU-001)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "DataStore.Save + DataStore.Load 重新加载",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言重载后 SKU 全字段与保存前一致",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · R2 订单原子扣减与超卖拦截

```json
[
  {
    "method": "POST",
    "path": "OrderService.CreateOrder(国内10+海外40 明细)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言 SKU-001 国内仓 40、SKU-002 海外仓 30",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "OrderService.CreateOrder(超卖明细 SKU-002 海外 40 > 30)",
    "json": null,
    "expect_status": 409,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言返回 E_INSUFFICIENT_STOCK 且两 SKU 库存与操作前完全一致",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · R3 标记发货与退单回滚

```json
[
  {
    "method": "PATCH",
    "path": "OrderService.MarkShipped(ORD-001)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言状态=已发货且国内仓仍为 40",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "OrderService.RefundOrder(ORD-001)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言国内仓回到 50、状态=已退单、审计含订单退单记录",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · R4 低库存预警与补货审批

```json
[
  {
    "method": "POST",
    "path": "制造低库存：国内仓降至 15 < 阈值 20",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "DashboardService.GetSummary 断言 lowStockCount 含该 SKU",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言 M3 出现待审批补货单且同 SKU+目标仓不重复",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "ReplenishService.Approve(RPL-001)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言国内仓 += 补货数量且审计含补货审批通过",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "ReplenishService.Reject(另一待审批单)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言驳回后库存不变、状态=已驳回",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · R5 看板汇总与日志双条件筛选

```json
[
  {
    "method": "GET",
    "path": "DashboardService.GetSummary 断言 totalSku=列表行数、orderCount 与明细一致",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "AuditService.QueryLogs(opType=订单扣减)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言仅含订单扣减类型记录",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "AuditService.QueryLogs(skuKeyword=SKU-001)",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言仅含匹配 SKU 记录且默认最多 200 条",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · R8 冒烟退出契约

```json
[
  {
    "method": "POST",
    "path": "以 --smoke-test 启动执行四段闭环",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言 STUDIO_APP_DATA/smoke.ok 存在且退出码 0",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "method": "POST",
    "path": "人为制造断言失败后以 --smoke-test 启动",
    "json": null,
    "expect_status": 500,
    "assert_json": {}
  },
  {
    "method": "GET",
    "path": "断言 smoke.ok 不存在且退出码 1",
    "json": null,
    "expect_status": 500,
    "assert_json": {}
  }
]
```
