# 苍穹外卖 Web 系统 详细设计说明书

> 苍穹外卖面向顾客、商家、管理员。顾客按店选餐并模拟支付，商家接单配送，管理员审核店铺并追踪敏感操作。以 FastAPI、SQLite 和同源单页实现，金额按分结算，订单快照与退款均在事务内完成。

## 1. 引言
- **编写目的**：约定三端共享的数据结构、权限、接口、失败恢复与验收条件，供架构评审、任务拆分和测试设计使用。
- **术语定义**：
  - `幂等键`：orders.idempotency_key 与 payments.idempotency_key 唯一约束，用于下单与支付回调防重
  - `乐观锁`：UPDATE ... WHERE status=旧值，rowcount=0 时返回 409 STATE_CONFLICT
  - `状态机白名单`：硬编码于 order_service 的合法状态迁移表，跳级/回退在触库前返回 400
  - `惰性超时检查`：读路径发现 now>pay_expire_at 时将待支付订单置为已取消，触发点为订单列表/详情、支付入口、商家看板
  - `快照`：下单时复制菜品名称与价格到 order_items，后续改价不影响历史订单
  - `三层依赖链`：get_current_user(401)→require_role(403)→require_store_scope(403) 的 FastAPI 依赖挂载

## 2. 模块概述
- **职责范围**：职责范围：M1 用户鉴权、M2 分类菜品、M3 购物车、M4 订单、M5 支付、M6 商家工作台、M7 管理后台、M8 一致性与测试、M9~M11 三端页面。边界：不含真实支付、地图、优惠券、评价、配送调度（二期排除）。
- **上下游依赖**：
  - 上游调用方：原生前端 static/ 单页（同源 fetch 调用 /api/v1/**）
  - 下游依赖：SQLite 文件 data/app.db（sqlite3 参数化）
  - 探活：GET /health 供冒烟首步与运维检查
  - 测试依赖：pytest + httpx TestClient，覆盖率门禁 --cov-fail-under=80

## 3. 数据结构设计
### 3.1 users
用户账号与角色（顾客/商家/管理员）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `username` | `TEXT` | 是 | 登录名，UNIQUE |
| `password_hash` | `TEXT` | 是 | pbkdf2_hmac 哈希，永不出现在响应 |
| `role` | `TEXT` | 是 | customer\|merchant\|admin |
| `merchant_id` | `INTEGER` | 否 | 商家角色关联 merchants.id |
| `enabled` | `INTEGER` | 是 | 1 启用 0 禁用 |
| `created_at` | `TEXT` | 是 | ISO 时间 |

### 3.2 merchants
商家（入驻状态与启用状态）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `store_name` | `TEXT` | 是 | 店名 |
| `review_status` | `TEXT` | 是 | pending\|approved\|rejected |
| `enabled` | `INTEGER` | 是 | 1 启用 0 禁用 |
| `business_status` | `TEXT` | 是 | open\|closed 营业状态 |
| `reject_reason` | `TEXT` | 否 | 驳回原因 |

### 3.3 categories
分类（全局，管理员维护）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `name` | `TEXT` | 是 | 分类名 |
| `enabled` | `INTEGER` | 是 | 1 在售 0 下架 |

### 3.4 dishes
菜品（价格分、上下架、归属分类与商家）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `merchant_id` | `INTEGER` | 是 | 归属商家 |
| `category_id` | `INTEGER` | 是 | 归属分类，必须存在 |
| `name` | `TEXT` | 是 | 菜名 |
| `price` | `INTEGER` | 是 | 价格，单位分 |
| `description` | `TEXT` | 否 | 描述 |
| `image` | `TEXT` | 否 | 图片占位路径 |
| `on_sale` | `INTEGER` | 是 | 1 在售 0 下架 |

### 3.5 cart_items
购物车条目，复合唯一（user_id,store_id,dish_id,spec）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `user_id` | `INTEGER` | 是 | 归属用户 |
| `store_id` | `INTEGER` | 是 | 店铺隔离键 |
| `dish_id` | `INTEGER` | 是 | 菜品 |
| `spec` | `TEXT` | 是 | 规格，默认 default |
| `quantity` | `INTEGER` | 是 | 1~99 |

### 3.6 orders
订单（状态、店铺归属、幂等键、超时时间）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `order_no` | `TEXT` | 是 | 订单号，UNIQUE |
| `user_id` | `INTEGER` | 是 | 下单顾客 |
| `store_id` | `INTEGER` | 是 | 归属店铺 |
| `status` | `TEXT` | 是 | pending_pay\|pending_accept\|accepted\|delivering\|completed\|cancelled |
| `total_amount` | `INTEGER` | 是 | 金额分 |
| `address` | `TEXT` | 是 | 地址 |
| `contact` | `TEXT` | 是 | 联系方式 |
| `idempotency_key` | `TEXT` | 是 | 下单幂等键，UNIQUE |
| `pay_expire_at` | `TEXT` | 是 | 支付过期时间，创建+15min |
| `cancel_reason` | `TEXT` | 否 | 拒单/取消原因 |
| `created_at` | `TEXT` | 是 | 创建时间 |

### 3.7 order_items
订单菜品快照

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `order_id` | `INTEGER` | 是 | 归属订单 |
| `dish_id` | `INTEGER` | 是 | 原菜品 |
| `name` | `TEXT` | 是 | 下单时菜名快照 |
| `price` | `INTEGER` | 是 | 下单时单价快照，分 |
| `quantity` | `INTEGER` | 是 | 数量 |

### 3.8 payments
支付记录（幂等键、退款标记）

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `order_id` | `INTEGER` | 是 | 归属订单 |
| `idempotency_key` | `TEXT` | 是 | {order_id}:{uuid}，UNIQUE |
| `status` | `TEXT` | 是 | success\|failed\|refunded |
| `created_at` | `TEXT` | 是 | 创建时间 |

### 3.9 audit_logs
敏感操作审计

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | `INTEGER` | 是 | 主键 |
| `actor_user_id` | `INTEGER` | 是 | 操作者 |
| `actor_role` | `TEXT` | 是 | 角色 |
| `action` | `TEXT` | 是 | 动作名 |
| `target_type` | `TEXT` | 是 | 目标类型 |
| `target_id` | `INTEGER` | 是 | 目标 ID |
| `result` | `TEXT` | 是 | success\|denied |
| `created_at` | `TEXT` | 是 | 时间 |

## 4. 接口设计
### 登录
- **接口名称 / 路径**：`POST /api/v1/auth/login`
- **输入参数**：
  - username:string 必填
  - password:string 必填
- **输出结果**：{token, role, user_id, merchant_id}
- **异常错误码**：
  - 400 参数错误
  - 401 账号或密码错误
  - 403 商家被禁用或未过审
  - 429 登录限速锁定

### 注册
- **接口名称 / 路径**：`POST /api/v1/auth/register`
- **输入参数**：
  - username:string 必填且唯一
  - password:string 必填长度≥6
  - role:string customer|merchant
- **输出结果**：{user_id}
- **异常错误码**：
  - 400 参数或角色非法
  - 409 用户名已存在

### 店铺列表
- **接口名称 / 路径**：`GET /api/v1/stores`
- **输入参数**：
  - q:string 可选 按店名搜索
- **输出结果**：{stores:[{id,store_name,business_status,review_status}]} 仅 approved+enabled
- **异常错误码**：
  - 500 内部错误

### 店铺菜单
- **接口名称 / 路径**：`GET /api/v1/stores/{store_id}/menu`
- **输入参数**：
  - store_id:path 必填
- **输出结果**：{categories:[{id,name,dishes:[{id,name,price,on_sale}]}]} 仅在售且分类在售
- **异常错误码**：
  - 404 店铺不存在或不可访问

### 购物车增改
- **接口名称 / 路径**：`POST /api/v1/cart/items`
- **输入参数**：
  - store_id:int 必填
  - dish_id:int 必填
  - spec:string 默认 default
  - quantity:int 1~99
- **输出结果**：{item_id, quantity}
- **异常错误码**：
  - 400 数量越界或菜品下架
  - 401 未登录
  - 409 跨店冲突需先清空

### 购物车列表
- **接口名称 / 路径**：`GET /api/v1/cart`
- **输出结果**：{groups:[{store_id,store_name,items:[{dish_id,name,price,quantity,subtotal}],subtotal}]}
- **异常错误码**：
  - 401 未登录

### 下单
- **接口名称 / 路径**：`POST /api/v1/orders`
- **输入参数**：
  - store_id:int 必填
  - address:string 必填
  - contact:string 必填
  - idempotency_key:string 必填
- **输出结果**：{order_id, order_no, status:'pending_pay', total_amount, pay_expire_at}
- **异常错误码**：
  - 400 校验失败（空车/下架/非营业/未过审/地址空）
  - 401 未登录
  - 409 幂等键冲突

### 模拟支付回调
- **接口名称 / 路径**：`POST /api/v1/orders/{order_id}/pay`
- **输入参数**：
  - order_id:path
  - result:string success|failed|timeout
  - idempotency_key:string 必填
- **输出结果**：{order_id, status, payment_status}
- **异常错误码**：
  - 400 订单状态不允许支付
  - 401 未登录
  - 409 重复成功回调
  - 410 已超时自动取消
  - 403 非本人订单
  - 404 订单不存在

### 订单列表
- **接口名称 / 路径**：`GET /api/v1/orders`
- **输入参数**：
  - status:string 可选筛选
- **输出结果**：{orders:[{id,order_no,status,total_amount,store_name,created_at}]} 按角色过滤
- **异常错误码**：
  - 401 未登录

### 订单详情
- **接口名称 / 路径**：`GET /api/v1/orders/{order_id}`
- **输入参数**：
  - order_id:path
- **输出结果**：{order:{...}, items:[快照], progress:[4节点], cancel_reason}
- **异常错误码**：
  - 401 未登录
  - 403 非本人/非本店/非管理员
  - 404 不存在

### 顾客取消订单
- **接口名称 / 路径**：`POST /api/v1/orders/{order_id}/cancel`
- **输入参数**：
  - order_id:path
  - reason:string 可选
- **输出结果**：{status:'cancelled', refunded:bool}
- **异常错误码**：
  - 400 仅待接单/待支付可取消
  - 401 未登录
  - 403 非本人
  - 409 状态已变更

### 商家订单流转
- **接口名称 / 路径**：`POST /api/v1/merchant/orders/{order_id}/transition`
- **输入参数**：
  - order_id:path
  - action:string accept|reject|deliver|complete
  - reason:string reject 时必填
- **输出结果**：{order_id, status}
- **异常错误码**：
  - 400 跳级/回退/原因为空
  - 401 未登录
  - 403 非本店
  - 409 并发状态冲突

### 商家看板
- **接口名称 / 路径**：`GET /api/v1/merchant/orders`
- **输入参数**：
  - status:string 可选
- **输出结果**：{columns:[{status,orders:[...]}]} 仅本店
- **异常错误码**：
  - 401 未登录
  - 403 非本店商家

### 经营概览
- **接口名称 / 路径**：`GET /api/v1/merchant/stats`
- **输出结果**：{today_order_count, today_revenue} 仅统计 completed
- **异常错误码**：
  - 401 未登录
  - 403 非本店商家

### 菜品维护
- **接口名称 / 路径**：`POST /api/v1/merchant/dishes`
- **输入参数**：
  - category_id:int 必填
  - name:string 必填
  - price:int ≥0 分
  - description:string 可选
  - on_sale:int 0|1
- **输出结果**：{dish_id}
- **异常错误码**：
  - 400 参数错误
  - 401 未登录
  - 403 非本店

### 菜品上下架
- **接口名称 / 路径**：`PATCH /api/v1/merchant/dishes/{dish_id}`
- **输入参数**：
  - dish_id:path
  - on_sale:int 0|1
- **输出结果**：{dish_id, on_sale}
- **异常错误码**：
  - 401 未登录
  - 403 非本店
  - 404 不存在

### 管理员审核商家
- **接口名称 / 路径**：`POST /api/v1/admin/merchants/{merchant_id}/review`
- **输入参数**：
  - merchant_id:path
  - action:string approve|reject
  - reason:string reject 必填
- **输出结果**：{merchant_id, review_status}
- **异常错误码**：
  - 400 参数错误
  - 401 未登录
  - 403 非管理员
  - 409 状态已变更

### 管理员启停商家
- **接口名称 / 路径**：`POST /api/v1/admin/merchants/{merchant_id}/toggle`
- **输入参数**：
  - merchant_id:path
  - enabled:int 0|1
- **输出结果**：{merchant_id, enabled}
- **异常错误码**：
  - 401 未登录
  - 403 非管理员

### 健康检查
- **接口名称 / 路径**：`GET /health`
- **输出结果**：{status:'ok'}

### 公开分类
- **接口名称 / 路径**：`GET /api/v1/categories`
- **输入参数**：
  - 无请求体
- **输出结果**：categories:array
- **异常错误码**：
  - 400 BAD_REQUEST

### 修改数量
- **接口名称 / 路径**：`PATCH /api/v1/cart/items/{item_id}`
- **输入参数**：
  - quantity:integer
- **输出结果**：quantity:integer
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 移除购物车项
- **接口名称 / 路径**：`DELETE /api/v1/cart/items/{item_id}`
- **输入参数**：
  - 无请求体
- **输出结果**：removed:boolean
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 确认收货
- **接口名称 / 路径**：`POST /api/v1/orders/{order_id}/confirm`
- **输入参数**：
  - 无请求体
- **输出结果**：status:string
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 本店资料
- **接口名称 / 路径**：`GET /api/v1/merchant/store`
- **输入参数**：
  - 无请求体
- **输出结果**：store:object
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

### 更新店铺
- **接口名称 / 路径**：`PATCH /api/v1/merchant/store`
- **输入参数**：
  - name:string
  - business_status:string
- **输出结果**：store:object
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 409 CONFLICT

### 本店菜品
- **接口名称 / 路径**：`GET /api/v1/merchant/dishes`
- **输入参数**：
  - 无请求体
- **输出结果**：dishes:array
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

### 删除菜品
- **接口名称 / 路径**：`DELETE /api/v1/merchant/dishes/{dish_id}`
- **输入参数**：
  - 无请求体
- **输出结果**：removed:boolean
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 入驻列表
- **接口名称 / 路径**：`GET /api/v1/admin/merchants`
- **输入参数**：
  - status:string
- **输出结果**：merchants:array
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

### 分类管理
- **接口名称 / 路径**：`GET /api/v1/admin/categories`
- **输入参数**：
  - 无请求体
- **输出结果**：categories:array
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

### 新增分类
- **接口名称 / 路径**：`POST /api/v1/admin/categories`
- **输入参数**：
  - name:string
- **输出结果**：category_id:integer
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 409 CONFLICT

### 编辑分类
- **接口名称 / 路径**：`PATCH /api/v1/admin/categories/{category_id}`
- **输入参数**：
  - name:string
  - enabled:boolean
- **输出结果**：category:object
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 删除分类
- **接口名称 / 路径**：`DELETE /api/v1/admin/categories/{category_id}`
- **输入参数**：
  - 无请求体
- **输出结果**：removed:boolean
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN
  - 404 NOT_FOUND
  - 409 CONFLICT

### 平台概览
- **接口名称 / 路径**：`GET /api/v1/admin/stats`
- **输入参数**：
  - 无请求体
- **输出结果**：orders:integer,sales:integer
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

### 审计检索
- **接口名称 / 路径**：`GET /api/v1/admin/audit-logs`
- **输入参数**：
  - page:integer
  - action:string
- **输出结果**：logs:array
- **异常错误码**：
  - 400 BAD_REQUEST
  - 401 UNAUTHORIZED
  - 403 FORBIDDEN

## 5. 处理流程与核心逻辑
### 顾客下单闭环（REQ-BIZ-01/02、SCEN-02/03）
1. 1. 登录获取 token，GET /stores 选已审核通过且启用店铺
2. 2. GET /stores/{id}/menu 浏览在售菜品，POST /cart/items 加购（1~99 校验）
3. 3. POST /orders 携带幂等键：事务内校验空车/菜品在售/分类在售/营业中/店铺 approved+enabled/地址联系方式非空，任一失败 400 不落库
4. 4. 复制菜品名称价格到 order_items 快照，写 orders(status=pending_pay, pay_expire_at=now+15min)，同一事务清空本店购物车
5. 5. POST /orders/{id}/pay 模拟支付，写 payments 幂等键，订单转待接单
- **异常分支**：
  - 校验失败：ROLLBACK，返回 400 明确错误，断言 orders 无新增
  - 幂等键重复：应用层 SELECT 快速路径命中直接返回原结果，UNIQUE 冲突映射 409
  - 支付失败分支：订单保持待支付可重试
  - 超时：读路径惰性检查 now>pay_expire_at 置 cancelled

### 商家接单到完成（REQ-BIZ-03、SCEN-04/06）
1. 1. 商家登录，require_store_scope 实时校验 enabled/review_status
2. 2. GET /merchant/orders 看板按状态分组读取
3. 3. POST /merchant/orders/{id}/transition action=accept→accepted
4. 4. 执行 deliver 进入 delivering，顾客确认收货或商家 complete 后进入 completed
- **异常分支**：
  - 跳级/回退：触库前白名单校验返回 400
  - 并发冲突：UPDATE WHERE status=旧值 rowcount=0 返回 409 STATE_CONFLICT
  - 拒单 action=reject 原因非空校验，转 cancelled 并写 cancel_reason

### 支付幂等与拒单回滚（REQ-AC-06/03、SCEN-05）
1. 先检查订单存在性和归属，分别返回 404、403，越权请求不得触发超时写入。
2. 已超时则取消并返回 410。失败可重试，成功时同事务写入一笔成功流水并转 pending_accept。
3. 重复成功回调返回 409。并发更新以旧状态为条件，未命中则回滚。
4. 待支付可直接取消。待接单取消或商家拒单时，同事务标记 refunded 并记录原因，已接单后禁止取消。
5. 经营统计仅汇总本店 completed 的订单与金额。
- **异常分支**：
  - UNIQUE 冲突映射 409
  - 统计不落冗余列，回滚天然一致，断言销售额与计数不变

### 上下架联动（REQ-BIZ-05、SCEN-08）
1. 1. 商家 PATCH /merchant/dishes/{id} on_sale=0
2. 2. 顾客 GET menu 过滤 on_sale=0 与 enabled=0 分类
3. 3. 打开购物车时自动移除下架条目并一次性 Toast 提示
4. 4. 提交下单时再次校验兜底
- **异常分支**：
  - 并发下架：下单校验兜底返回 400，不创建订单

### 管理员审核与启停（REQ-FUNC-04、SCEN-09）
1. 1. 管理员登录，POST /admin/merchants/{id}/review approve→approved
2. 2. 商家登录成功且立即出现在 GET /stores
3. 3. POST /admin/merchants/{id}/toggle enabled=0
4. 4. 商家旧 token 请求被 require_store_scope 实时校验拦截 403
- **异常分支**：
  - 驳回：review_status=rejected，登录 403 且不出现在列表
  - 禁用：从店铺列表移除，菜单页 404/403

### 重启一致性（REQ-FUNC-06、SCEN-10）
1. 1. 订单状态与购物车持久化于 data/app.db
2. 2. 关闭重开 sqlite 连接模拟重启
3. 3. GET /orders/{id} 与 GET /cart 断言状态一致
- **异常分支**：
  - 真实进程重启仅手动走查，审查须如实标注该未验证边界

### 场景隔离与验收数据
1. 每个场景使用独立临时库，按角色准备种子账号，登录后仅在对应角色使用令牌。路径中的 1 为夹具示例，测试使用本次创建的真实 ID。
2. SCEN-03 与 08 预置购物车；04、06 预置已支付待接单订单；05 预置未支付订单；07 预置他人订单；09 预置待审核商家；10 预置已支付订单与另一份购物车，关闭并重开数据库后读取。
3. SCEN-09 保留审核通过后颁发的商家令牌，停用后用该令牌读取本店，预期 403；管理员查询审计记录。
4. SCEN-01 GET /health -> 200 {"status":"ok"}; GET / -> 200 HTML
5. SCEN-02 登录->查店->查菜单->加购->下单->支付->接单->配送->确认收货/完成 全链路 200
6. SCEN-03 空地址/下架菜品下单 -> 400，orders 与 order_items 计数不变
7. SCEN-04 本店顺序流转 200；跨店操作其他商家订单 403
8. SCEN-05 首次支付 200；二次回调 409；payments 仅 1 条 success
9. SCEN-06 非法流转返回 400 且 code=STATE_INVALID
10. SCEN-07 未登录 401；顾客调管理端 403；跨用户查单 403
11. SCEN-08 商家下架菜品后加购/下单返回 400
12. SCEN-09 审核 200；停用后顾客端隐藏、商家端实时 403、写 audit_logs
13. SCEN-10 关闭重开 SQLite 连接/进程后订单、快照、购物车与审计日志完整一致
- **异常分支**：
  - 失败时保留请求状态、脱敏响应与前后行数，回滚并清理临时库。

## 6. 目标技术栈与工程结构
- **技术栈**：`python3.12` / `fastapi` / `sqlite` / `vanilla-web`
- **安装命令**：`pip install -r requirements.txt`
- **测试命令**：`python -m pytest -q`
- **启动命令**：`uvicorn app.main:app --host 127.0.0.1 --port {port}`
- **目录规划**：
  - `app/main.py` (scaffold, M0): 应用入口，按顺序挂载 APIRouter(/api/v1)→/static→SPA 回退，GET /health
  - `app/db.py` (backend, M8): 唯一 SQL 出口，transaction() 上下文（BEGIN IMMEDIATE→COMMIT/ROLLBACK），PRAGMA 配置
  - `app/auth.py` (backend, M1): HMAC token 签发验签、pbkdf2 密码、三层依赖链与登录限速
  - `app/order_service.py` (backend, M4): 状态机白名单、下单校验、快照、乐观锁流转、惰性超时
  - `app/payment_service.py` (backend, M5): 模拟支付、幂等回调、超时取消、退款标记
  - `app/cart_service.py` (backend, M3): 购物车增删改查、1~99 边界、店铺隔离分组
  - `app/routers/auth.py` (contract, M1): 注册登录路由
  - `app/routers/stores.py` (contract, M2): 店铺列表与菜单路由
  - `app/routers/cart.py` (contract, M3): 购物车路由
  - `app/routers/orders.py` (contract, M4): 顾客订单路由
  - `app/routers/merchant.py` (contract, M6): 商家看板/流转/菜单/概览路由
  - `app/routers/admin.py` (contract, M7): 管理员审核启停与分类路由
  - `app/audit.py` (backend, M8): audit_logs 写入，失败仅 warning 不阻断
  - `static/index.html` (frontend, M9): SPA 壳与 path 路由入口
  - `static/app.js` (frontend, M9): 顾客端页面：店铺列表/菜单/购物车/确认/支付/订单跟踪
  - `static/merchant.js` (frontend, M10): 商家看板/菜单管理/经营概览
  - `static/admin.js` (frontend, M10): 管理端审核/启停/分类维护
  - `static/styles.css` (frontend, M9): I14~I20 视觉规范与无障碍样式
  - `tests/conftest.py` (test, M8): 临时 SQLite、TestClient、角色种子 fixture、随机密钥注入
  - `tests/test_static_check.py` (test, M8): 静态扫描脚本自测
  - `tests/test_auth.py` (test, M1): 401/403、禁用商家旧 token、双密钥轮换、限速、敏感字段断言
  - `tests/test_orders.py` (test, M4): 下单校验、状态机、快照、幂等用例
  - `tests/test_smoke.py` (test, M8): SCEN-01~10 冒烟场景
  - `scripts/static_check.py` (scaffold, M8): security/tests 双模式静态扫描
  - `requirements.txt` (scaffold, M0): fastapi/uvicorn/pytest/httpx
  - `pytest.ini` (scaffold, M8): 固化 addopts 覆盖率门禁

## 7. 机器契约与冒烟场景
### 数据表 `users`

```sql
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('customer','merchant','admin')), merchant_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username)
```

### 数据表 `merchants`

```sql
CREATE TABLE IF NOT EXISTS merchants (id INTEGER PRIMARY KEY AUTOINCREMENT, store_name TEXT NOT NULL, review_status TEXT NOT NULL DEFAULT 'pending' CHECK(review_status IN ('pending','approved','rejected')), enabled INTEGER NOT NULL DEFAULT 1, business_status TEXT NOT NULL DEFAULT 'open' CHECK(business_status IN ('open','closed')), reject_reason TEXT, created_at TEXT NOT NULL)
CREATE INDEX IF NOT EXISTS idx_merchants_review ON merchants(review_status, enabled)
```

### 数据表 `categories`

```sql
CREATE TABLE IF NOT EXISTS categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1)
```

### 数据表 `dishes`

```sql
CREATE TABLE IF NOT EXISTS dishes (id INTEGER PRIMARY KEY AUTOINCREMENT, merchant_id INTEGER NOT NULL, category_id INTEGER NOT NULL, name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price >= 0), description TEXT, image TEXT, on_sale INTEGER NOT NULL DEFAULT 1, FOREIGN KEY(merchant_id) REFERENCES merchants(id), FOREIGN KEY(category_id) REFERENCES categories(id))
CREATE INDEX IF NOT EXISTS idx_dishes_merchant ON dishes(merchant_id, on_sale)
```

### 数据表 `cart_items`

```sql
CREATE TABLE IF NOT EXISTS cart_items (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, store_id INTEGER NOT NULL, dish_id INTEGER NOT NULL, spec TEXT NOT NULL DEFAULT 'default', quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 99), FOREIGN KEY(user_id) REFERENCES users(id))
CREATE UNIQUE INDEX IF NOT EXISTS idx_cart_unique ON cart_items(user_id, store_id, dish_id, spec)
```

### 数据表 `orders`

```sql
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, order_no TEXT NOT NULL UNIQUE, user_id INTEGER NOT NULL, store_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending_pay' CHECK(status IN ('pending_pay','pending_accept','accepted','delivering','completed','cancelled')), total_amount INTEGER NOT NULL, address TEXT NOT NULL, contact TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, pay_expire_at TEXT NOT NULL, cancel_reason TEXT, created_at TEXT NOT NULL, FOREIGN KEY(user_id) REFERENCES users(id))
CREATE INDEX IF NOT EXISTS idx_orders_store_status ON orders(store_id, status)
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id)
```

### 数据表 `order_items`

```sql
CREATE TABLE IF NOT EXISTS order_items (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL, dish_id INTEGER NOT NULL, name TEXT NOT NULL, price INTEGER NOT NULL, quantity INTEGER NOT NULL, FOREIGN KEY(order_id) REFERENCES orders(id))
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id)
```

### 数据表 `payments`

```sql
CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL CHECK(status IN ('success','failed','refunded')), created_at TEXT NOT NULL, FOREIGN KEY(order_id) REFERENCES orders(id))
CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id)
```

### 数据表 `audit_logs`

```sql
CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_user_id INTEGER NOT NULL, actor_role TEXT NOT NULL, action TEXT NOT NULL, target_type TEXT NOT NULL, target_id INTEGER NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL)
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_logs(actor_user_id, created_at)
```

### 登录 · `POST /api/v1/auth/login`

```json
{
  "name": "登录",
  "method": "POST",
  "path": "/api/v1/auth/login",
  "auth_required": false,
  "request_schema": {
    "username": "string",
    "password": "string"
  },
  "response_schema": {
    "token": "string",
    "role": "string",
    "user_id": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "429 TOO_MANY_REQUESTS"
  ]
}
```

### 店铺列表 · `GET /api/v1/stores`

```json
{
  "name": "店铺列表",
  "method": "GET",
  "path": "/api/v1/stores",
  "auth_required": false,
  "request_schema": {
    "q": "string"
  },
  "response_schema": {
    "stores": "array"
  },
  "error_codes": [
    "500 INTERNAL_ERROR"
  ]
}
```

### 店铺菜单 · `GET /api/v1/stores/{store_id}/menu`

```json
{
  "name": "店铺菜单",
  "method": "GET",
  "path": "/api/v1/stores/{store_id}/menu",
  "auth_required": false,
  "request_schema": {
    "store_id": "integer"
  },
  "response_schema": {
    "categories": "array"
  },
  "error_codes": [
    "404 NOT_FOUND"
  ]
}
```

### 购物车加购 · `POST /api/v1/cart/items`

```json
{
  "name": "购物车加购",
  "method": "POST",
  "path": "/api/v1/cart/items",
  "auth_required": true,
  "request_schema": {
    "store_id": "integer",
    "dish_id": "integer",
    "spec": "string",
    "quantity": "integer"
  },
  "response_schema": {
    "item_id": "integer",
    "quantity": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "409 CONFLICT"
  ]
}
```

### 购物车列表 · `GET /api/v1/cart`

```json
{
  "name": "购物车列表",
  "method": "GET",
  "path": "/api/v1/cart",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "groups": "array"
  },
  "error_codes": [
    "401 UNAUTHORIZED"
  ]
}
```

### 下单 · `POST /api/v1/orders`

```json
{
  "name": "下单",
  "method": "POST",
  "path": "/api/v1/orders",
  "auth_required": true,
  "request_schema": {
    "store_id": "integer",
    "address": "string",
    "contact": "string",
    "idempotency_key": "string"
  },
  "response_schema": {
    "order_id": "integer",
    "order_no": "string",
    "status": "string",
    "pay_expire_at": "string",
    "total_amount": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "409 CONFLICT"
  ]
}
```

### 模拟支付 · `POST /api/v1/orders/{order_id}/pay`

```json
{
  "name": "模拟支付",
  "method": "POST",
  "path": "/api/v1/orders/{order_id}/pay",
  "auth_required": true,
  "request_schema": {
    "result": "string",
    "idempotency_key": "string"
  },
  "response_schema": {
    "order_id": "integer",
    "status": "string",
    "payment_status": "string"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "409 CONFLICT",
    "410 GONE",
    "403 FORBIDDEN",
    "404 NOT_FOUND"
  ]
}
```

### 订单列表 · `GET /api/v1/orders`

```json
{
  "name": "订单列表",
  "method": "GET",
  "path": "/api/v1/orders",
  "auth_required": true,
  "request_schema": {
    "status": "string"
  },
  "response_schema": {
    "orders": "array"
  },
  "error_codes": [
    "401 UNAUTHORIZED"
  ]
}
```

### 订单详情 · `GET /api/v1/orders/{order_id}`

```json
{
  "name": "订单详情",
  "method": "GET",
  "path": "/api/v1/orders/{order_id}",
  "auth_required": true,
  "request_schema": {
    "order_id": "integer"
  },
  "response_schema": {
    "order": "object",
    "items": "array",
    "progress": "array"
  },
  "error_codes": [
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND"
  ]
}
```

### 顾客取消订单 · `POST /api/v1/orders/{order_id}/cancel`

```json
{
  "name": "顾客取消订单",
  "method": "POST",
  "path": "/api/v1/orders/{order_id}/cancel",
  "auth_required": true,
  "request_schema": {
    "reason": "string"
  },
  "response_schema": {
    "status": "string",
    "refunded": "boolean"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "409 CONFLICT"
  ]
}
```

### 商家订单流转 · `POST /api/v1/merchant/orders/{order_id}/transition`

```json
{
  "name": "商家订单流转",
  "method": "POST",
  "path": "/api/v1/merchant/orders/{order_id}/transition",
  "auth_required": true,
  "request_schema": {
    "action": "string",
    "reason": "string"
  },
  "response_schema": {
    "order_id": "integer",
    "status": "string"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "409 CONFLICT"
  ]
}
```

### 商家看板 · `GET /api/v1/merchant/orders`

```json
{
  "name": "商家看板",
  "method": "GET",
  "path": "/api/v1/merchant/orders",
  "auth_required": true,
  "request_schema": {
    "status": "string"
  },
  "response_schema": {
    "columns": "array"
  },
  "error_codes": [
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 经营概览 · `GET /api/v1/merchant/stats`

```json
{
  "name": "经营概览",
  "method": "GET",
  "path": "/api/v1/merchant/stats",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "today_order_count": "integer",
    "today_revenue": "integer"
  },
  "error_codes": [
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 菜品维护 · `POST /api/v1/merchant/dishes`

```json
{
  "name": "菜品维护",
  "method": "POST",
  "path": "/api/v1/merchant/dishes",
  "auth_required": true,
  "request_schema": {
    "category_id": "integer",
    "name": "string",
    "price": "integer",
    "on_sale": "integer"
  },
  "response_schema": {
    "dish_id": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 菜品上下架 · `PATCH /api/v1/merchant/dishes/{dish_id}`

```json
{
  "name": "菜品上下架",
  "method": "PATCH",
  "path": "/api/v1/merchant/dishes/{dish_id}",
  "auth_required": true,
  "request_schema": {
    "on_sale": "integer"
  },
  "response_schema": {
    "dish_id": "integer",
    "on_sale": "integer"
  },
  "error_codes": [
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND"
  ]
}
```

### 管理员审核商家 · `POST /api/v1/admin/merchants/{merchant_id}/review`

```json
{
  "name": "管理员审核商家",
  "method": "POST",
  "path": "/api/v1/admin/merchants/{merchant_id}/review",
  "auth_required": true,
  "request_schema": {
    "action": "string",
    "reason": "string"
  },
  "response_schema": {
    "merchant_id": "integer",
    "review_status": "string"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "409 CONFLICT"
  ]
}
```

### 管理员启停商家 · `POST /api/v1/admin/merchants/{merchant_id}/toggle`

```json
{
  "name": "管理员启停商家",
  "method": "POST",
  "path": "/api/v1/admin/merchants/{merchant_id}/toggle",
  "auth_required": true,
  "request_schema": {
    "enabled": "integer"
  },
  "response_schema": {
    "merchant_id": "integer",
    "enabled": "integer"
  },
  "error_codes": [
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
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
    "status": "string"
  },
  "error_codes": []
}
```

### 顾客注册 · `POST /api/v1/auth/register`

```json
{
  "name": "顾客注册",
  "method": "POST",
  "path": "/api/v1/auth/register",
  "auth_required": false,
  "request_schema": {
    "username": "string",
    "password": "string"
  },
  "response_schema": {
    "user_id": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "409 CONFLICT"
  ]
}
```

### 公开分类 · `GET /api/v1/categories`

```json
{
  "name": "公开分类",
  "method": "GET",
  "path": "/api/v1/categories",
  "auth_required": false,
  "request_schema": {},
  "response_schema": {
    "categories": "array"
  },
  "error_codes": [
    "400 BAD_REQUEST"
  ]
}
```

### 修改数量 · `PATCH /api/v1/cart/items/{item_id}`

```json
{
  "name": "修改数量",
  "method": "PATCH",
  "path": "/api/v1/cart/items/{item_id}",
  "auth_required": true,
  "request_schema": {
    "quantity": "integer"
  },
  "response_schema": {
    "quantity": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 移除购物车项 · `DELETE /api/v1/cart/items/{item_id}`

```json
{
  "name": "移除购物车项",
  "method": "DELETE",
  "path": "/api/v1/cart/items/{item_id}",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "removed": "boolean"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 确认收货 · `POST /api/v1/orders/{order_id}/confirm`

```json
{
  "name": "确认收货",
  "method": "POST",
  "path": "/api/v1/orders/{order_id}/confirm",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "status": "string"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 本店资料 · `GET /api/v1/merchant/store`

```json
{
  "name": "本店资料",
  "method": "GET",
  "path": "/api/v1/merchant/store",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "store": "object"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 更新店铺 · `PATCH /api/v1/merchant/store`

```json
{
  "name": "更新店铺",
  "method": "PATCH",
  "path": "/api/v1/merchant/store",
  "auth_required": true,
  "request_schema": {
    "name": "string",
    "business_status": "string"
  },
  "response_schema": {
    "store": "object"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "409 CONFLICT"
  ]
}
```

### 本店菜品 · `GET /api/v1/merchant/dishes`

```json
{
  "name": "本店菜品",
  "method": "GET",
  "path": "/api/v1/merchant/dishes",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "dishes": "array"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 删除菜品 · `DELETE /api/v1/merchant/dishes/{dish_id}`

```json
{
  "name": "删除菜品",
  "method": "DELETE",
  "path": "/api/v1/merchant/dishes/{dish_id}",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "removed": "boolean"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 入驻列表 · `GET /api/v1/admin/merchants`

```json
{
  "name": "入驻列表",
  "method": "GET",
  "path": "/api/v1/admin/merchants",
  "auth_required": true,
  "request_schema": {
    "status": "string"
  },
  "response_schema": {
    "merchants": "array"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 分类管理 · `GET /api/v1/admin/categories`

```json
{
  "name": "分类管理",
  "method": "GET",
  "path": "/api/v1/admin/categories",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "categories": "array"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 新增分类 · `POST /api/v1/admin/categories`

```json
{
  "name": "新增分类",
  "method": "POST",
  "path": "/api/v1/admin/categories",
  "auth_required": true,
  "request_schema": {
    "name": "string"
  },
  "response_schema": {
    "category_id": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "409 CONFLICT"
  ]
}
```

### 编辑分类 · `PATCH /api/v1/admin/categories/{category_id}`

```json
{
  "name": "编辑分类",
  "method": "PATCH",
  "path": "/api/v1/admin/categories/{category_id}",
  "auth_required": true,
  "request_schema": {
    "name": "string",
    "enabled": "boolean"
  },
  "response_schema": {
    "category": "object"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 删除分类 · `DELETE /api/v1/admin/categories/{category_id}`

```json
{
  "name": "删除分类",
  "method": "DELETE",
  "path": "/api/v1/admin/categories/{category_id}",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "removed": "boolean"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN",
    "404 NOT_FOUND",
    "409 CONFLICT"
  ]
}
```

### 平台概览 · `GET /api/v1/admin/stats`

```json
{
  "name": "平台概览",
  "method": "GET",
  "path": "/api/v1/admin/stats",
  "auth_required": true,
  "request_schema": {},
  "response_schema": {
    "orders": "integer",
    "sales": "integer"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 审计检索 · `GET /api/v1/admin/audit-logs`

```json
{
  "name": "审计检索",
  "method": "GET",
  "path": "/api/v1/admin/audit-logs",
  "auth_required": true,
  "request_schema": {
    "page": "integer",
    "action": "string"
  },
  "response_schema": {
    "logs": "array"
  },
  "error_codes": [
    "400 BAD_REQUEST",
    "401 UNAUTHORIZED",
    "403 FORBIDDEN"
  ]
}
```

### 冒烟场景 · SCEN-01 健康检查与服务可用

```json
[
  {
    "path": "/health",
    "method": "GET",
    "expect_status": 200,
    "assert_json": {
      "status": "ok"
    }
  },
  {
    "path": "/",
    "method": "GET",
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-02 顾客完整闭环：浏览→加购→下单→支付→确认收货（REQ-BIZ-01、REQ-AC-01）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/stores",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/stores/1/menu",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/cart/items",
    "method": "POST",
    "json": {
      "store_id": 1,
      "dish_id": 1,
      "spec": "标准",
      "quantity": 1
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders",
    "method": "POST",
    "json": {
      "store_id": 1,
      "address": "软件园 1 号楼",
      "contact": "测试顾客 13800000000",
      "idempotency_key": "order-01"
    },
    "expect_status": 200,
    "assert_json": {
      "status": "pending_pay"
    }
  },
  {
    "path": "/api/v1/orders/1/pay",
    "method": "POST",
    "json": {
      "result": "success",
      "idempotency_key": "pay-01"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant1",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "accept"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "deliver"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders/1/confirm",
    "method": "POST",
    "json": {},
    "expect_status": 200,
    "assert_json": {
      "status": "completed"
    }
  }
]
```

### 冒烟场景 · SCEN-03 下单校验失败不落库（REQ-BIZ-02、REQ-AC-05）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders",
    "method": "POST",
    "json": {
      "store_id": 1,
      "address": "",
      "contact": "测试顾客 13800000000",
      "idempotency_key": "order-01"
    },
    "expect_status": 400,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-04 商家接单到完成闭环与隔离（REQ-BIZ-03、REQ-AC-02）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant2",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "accept"
    },
    "expect_status": 403,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant1",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "accept"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "deliver"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "complete"
    },
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-05 支付幂等重复回调（REQ-AC-06）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders/1/pay",
    "method": "POST",
    "json": {
      "result": "success",
      "idempotency_key": "pay-01"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders/1/pay",
    "method": "POST",
    "json": {
      "result": "success",
      "idempotency_key": "pay-01"
    },
    "expect_status": 409,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-06 状态机跳级拒绝（REQ-AC-07）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant1",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/orders/1/transition",
    "method": "POST",
    "json": {
      "action": "complete"
    },
    "expect_status": 400,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-07 越权访问拦截（REQ-FUNC-01、REQ-AC-04）

```json
[
  {
    "path": "/api/v1/orders",
    "method": "GET",
    "json": null,
    "expect_status": 401,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/admin/stats",
    "method": "GET",
    "json": null,
    "expect_status": 403,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders/1",
    "method": "GET",
    "json": null,
    "expect_status": 403,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-08 下架菜品下单拒绝（REQ-AC-05、REQ-AC-08）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant1",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/merchant/dishes/1",
    "method": "PATCH",
    "json": {
      "on_sale": 0
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/cart/items",
    "method": "POST",
    "json": {
      "store_id": 1,
      "dish_id": 1,
      "spec": "标准",
      "quantity": 1
    },
    "expect_status": 400,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders",
    "method": "POST",
    "json": {
      "store_id": 1,
      "address": "软件园 1 号楼",
      "contact": "测试顾客 13800000000",
      "idempotency_key": "order-01"
    },
    "expect_status": 400,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-09 管理员审核与启停（REQ-FUNC-04）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "admin",
      "password": "admin123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/admin/merchants/3/review",
    "method": "POST",
    "json": {
      "action": "approve"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "merchant3",
      "password": "merchant123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "admin",
      "password": "admin123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/admin/merchants/3/toggle",
    "method": "POST",
    "json": {
      "enabled": 0
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/stores",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/admin/audit-logs",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

### 冒烟场景 · SCEN-10 重启后状态一致（REQ-FUNC-06）

```json
[
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "customer1",
      "password": "customer123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/orders/1",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/cart",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/auth/login",
    "method": "POST",
    "json": {
      "username": "admin",
      "password": "admin123"
    },
    "expect_status": 200,
    "assert_json": {}
  },
  {
    "path": "/api/v1/admin/audit-logs",
    "method": "GET",
    "json": null,
    "expect_status": 200,
    "assert_json": {}
  }
]
```

## 设计 QA · 界面验收标准

| 编号 | 检查维度 | 验收要求 | 操作方法 | 预期结果 | 关联需求 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `UI-QA-01` | 首屏与信息密度 | 顾客打开店铺列表页（1280px宽），首屏须同时可见顶部导航、H1「选择店铺」、副文案与至少2行店铺卡片，卡片内店名/状态/价格不截断；菜单页首屏须可见分类栏与至少3行菜品及加购控件。 | 加载完成后直接观察。 | 无横向滚动、无内容溢出，加载态骨架尺寸与正常态一致不抖动。 | `REQ-BIZ-01`、`REQ-FUNC-04` |
| `UI-QA-02` | 文字对比度 | 抽查店铺卡片状态标签、菜单页价格#DC2626、错误文案13px/#DC2626、禁用按钮字#9CA3AF于底#E5E7EB，用对比度工具测量。 | - | 正文与关键信息≥4.5:1，禁用态虽低于但须同时有「已下架/禁用」文字或图标冗余提示，不单靠颜色传达状态。 | `REQ-BIZ-05`、`REQ-AC-08` |
| `UI-QA-03` | 焦点与操作可达性 | 键盘Tab走查菜单页：分类栏→菜品行「−/数量/+」→底部「去结算」，焦点环2px #2563EB清晰可见且顺序与视觉一致；数量=99时「+」禁用并有「单菜品最多99份」提示；看板拒单确认框内textarea空值提交须聚焦并显示13px红字校验。 | - | 无焦点丢失、无不可达控件，Esc可关闭确认框。 | `REQ-FUNC-02`、`REQ-BIZ-03` |
| `UI-QA-04` | 窗口缩小 | 浏览器缩放至200%（或窗口宽至1024px）后走查店铺列表、菜单页、订单看板。 | - | 列表降为1列、分类栏折叠为横向标签、看板降为单列堆叠，导航与按钮不溢出不重叠，「提交订单」「接单」等主按钮仍可点击（≥36×36px）。 | `REQ-FUNC-02`、`REQ-AC-02` |
| `UI-QA-05` | 错误恢复 | 构造三类失败：下单时地址为空、支付回调重复提交、看板并发流转冲突。 | - | 地址为空返回400且字段下方红字提示、焦点移到该字段、已填内容保留、数据库无新订单；重复回调订单状态与销售额/计数不变；并发冲突卡片原位不动+错误Toast+刷新按钮，刷新后视觉状态与后端一致。 | `REQ-BIZ-02`、`REQ-AC-06`、`REQ-AC-07` |
