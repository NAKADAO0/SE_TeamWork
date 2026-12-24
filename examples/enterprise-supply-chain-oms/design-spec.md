# 企业级多仓供应链与订单履约平台

文档编号：SPEC-ENTERPRISE-OMS
版本：v1.0
范围：多角色鉴权、仓库与 SKU 主数据、多仓账本与低库存预警、幂等订单履约状态机、全链路审计日志与管理台单页界面。

## 产品范围

面向多仓库电商与零售企业的内部供应链履约平台，提供 FastAPI 后端 API、SQLite 本地持久化存储与原生 Web 管理台。

- 支持注册与 Bearer Token 登录，严格区分 `admin`、`warehouse_ops`、`buyer` 三类角色权限。
- 支持仓库与商品 SKU 建档（编码唯一、价格与安全库存非负）。
- 支持多仓入库、盘点调整、可用/预占库存分离账本与低库存预警查询。
- 支持带 `idempotency_key` 的幂等下单、自动预占库存、超卖拦截（409）、发货核销与取消原子释放库存。
- 支持全链路操作审计日志记录与管理台可视化操作。

明确排除：

- 不接入真实支付网关、外部物流面单或短信通道。
- 不做跨币种财税结算、推荐算法与多机房分布式主主复制。
- 不引入第三方前端构建框架，保持轻量原生 `static/index.html`。

## 需求条目

| 编号 | 行为描述 | 验收条件 |
| --- | --- | --- |
| REQ-OMS-01 | 用户注册与 Bearer Token 登录 | 重复用户名返回 409；错误密码返回 401；登录成功返回 access_token 与角色信息；密码加盐哈希存储。 |
| REQ-OMS-02 | 接口鉴权与角色权限隔离 | 匿名访问受保护接口返回 401；buyer 调用创仓、创 SKU、库存调整、发货或审计接口返回 403 且数据未变更。 |
| REQ-OMS-03 | 仓库与商品 SKU 主数据管理 | 管理员可创建与查询仓库和 SKU；重复仓库编码或重复 SKU 返回 409；负价格或负安全库存返回 422。 |
| REQ-OMS-04 | 多仓入库、盘点调整与低库存预警 | 管理员与仓管员可增减库存；扣减导致可用库存为负时返回 409 且原值不变；低库存预警返回 available_qty <= safety_stock 记录。 |
| REQ-OMS-05 | 幂等下单与库存自动预占 | 下单携带 idempotency_key；同一事务扣减 available_qty 并增加 reserved_qty；相同键重放返回原订单不双扣。 |
| REQ-OMS-06 | 超卖拦截与异常原子回滚 | 下单数量大于可用库存时返回 409 INSUFFICIENT_STOCK；订单主表、明细表与库存账本均保持下单前状态。 |
| REQ-OMS-07 | 订单发货核销 | 仅管理员或仓管员可将 RESERVED 订单转为 SHIPPED 并扣减 reserved_qty；重复发货或非法状态返回 409。 |
| REQ-OMS-08 | 订单取消与库存释放 | 买家本人或管理员可取消 RESERVED 订单，原子将 reserved_qty 加回 available_qty；已发货或已取消再次取消返回 409。 |
| REQ-OMS-09 | 全链路操作审计日志 | 创仓、创 SKU、库存调整、下单、发货与取消均写入 audit_logs；仅 admin 可查询且包含操作者与前后状态快照。 |
| REQ-OMS-10 | 内置 Web 管理台与健康检查 | GET /health 返回 200 且 ok=true；static/index.html 提供登录、主数据、库存预警、订单操作与审计视图。 |

## 模块

| 编号 | 职责 | 关联需求 |
| --- | --- | --- |
| M-BASE | SQLite DDL 初始化、事务辅助、Pydantic 契约与 FastAPI 装配 | REQ-OMS-10 |
| M-AUTH | 注册、登录签发 Bearer Token 与角色鉴权依赖 | REQ-OMS-01、REQ-OMS-02 |
| M-CATALOG | 仓库与商品 SKU 主数据创建与查询 | REQ-OMS-03 |
| M-INVENTORY | 多仓账本入库/盘点调整、非负约束与低库存预警 | REQ-OMS-04 |
| M-ORDER | 订单状态机、幂等防重、预占/发货/取消原子事务 | REQ-OMS-05、REQ-OMS-06、REQ-OMS-07、REQ-OMS-08 |
| M-AUDIT | 审计日志写入与管理员查询 | REQ-OMS-09 |
| M-WEB | 原生 Web 管理台界面 | REQ-OMS-10 |

## 设计条目

| 编号 | 类型 | 描述 | 关联需求 |
| --- | --- | --- | --- |
| I-AUTH | interface | POST /api/v1/auth/register 与 /api/v1/auth/login | REQ-OMS-01、REQ-OMS-02 |
| I-CATALOG | interface | POST/GET /api/v1/warehouses 与 /api/v1/products | REQ-OMS-03 |
| I-INVENTORY | interface | POST /api/v1/inventory/adjust、GET /api/v1/inventory 与 /api/v1/inventory/alerts | REQ-OMS-04 |
| I-ORDER | interface | POST/GET /api/v1/orders、POST /api/v1/orders/{order_id}/ship 与 /cancel | REQ-OMS-05、REQ-OMS-06、REQ-OMS-07、REQ-OMS-08 |
| I-AUDIT | interface | GET /api/v1/audit-logs | REQ-OMS-09 |
| D-INVARIANTS | rule | inventory_ledger 可用库存与预占库存非负，订单状态机严格单向转换且写操作同事务记审计 | REQ-OMS-04、REQ-OMS-05、REQ-OMS-06、REQ-OMS-07、REQ-OMS-08、REQ-OMS-09 |
| P-WEB | page | static/index.html 单页供应管理台 | REQ-OMS-10 |

## 约束

- 后端使用 Python 3.12 + FastAPI + SQLite，所有 SQL 必须参数化占位符，严禁拼接字符串或 f-string 构造 SQL。
- 密码必须加盐哈希存储，密钥通过环境变量 APP_SECRET_KEY 读取，不得硬编码秘密或跳过鉴权。
- 写操作必须使用 SQLite 事务，失败时保证状态与库存完全回滚且进程重启后数据不丢失。
- 严禁提交 NotImplementedError、空 pass 函数、pytest.skip 或仅校验 HTTP 200 的弱断言测试。
- 全部代码遵循 PEP 8 基础规范（4 空格缩进、清理未使用 import、禁止裸 except）。
