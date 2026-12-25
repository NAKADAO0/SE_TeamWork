# 企业级多仓供应链与订单履约平台（Enterprise Supply Chain & OMS Platform）详细设计说明书

- **文档编号**：`DD-ENTERPRISE-OMS-V1`
- **技术栈**：Python 3.12 · FastAPI · SQLite（WAL + 外键 + CHECK 约束）· 原生 Web 管理台（`static/index.html`）
- **验证入口**：`python -m pytest -q` + `uvicorn app.main:app --host 127.0.0.1 --port {port}`
- **治理基线**：纳入 SE Studio 项目规则中心（`ProjectRuleBook`），强制执行参数化 SQL、状态机原子回滚、幂等键防重、显式鉴权隔离与业务断言门禁。

---

## 1. 编写目的与系统范围

本系统面向多仓库电商/零售企业的内部供应链履约场景，提供从**身份鉴权 → 仓库与商品主数据 → 多仓账本与低库存预警 → 订单幂等履约状态机 → 全链路审计与 Web 看板**的完整闭环。

### 1.1 核心模块边界
| 模块 ID | 名称 | 核心文件 | 职责 |
| :--- | :--- | :--- | :--- |
| `M-BASE` | 基座契约 | `requirements.txt`, `app/__init__.py`, `app/db.py`, `app/schemas.py`, `app/main.py` | SQLite 连接池/事务/DDL 初始化、Pydantic 契约、FastAPI 应用装配与 `/health` |
| `M-AUTH` | 身份与鉴权 | `app/auth.py`, `tests/test_auth.py` | 用户注册、登录签发 Bearer Token、角色校验（`admin`/`warehouse_ops`/`buyer`） |
| `M-CATALOG` | 仓库与 SKU 主数据 | `app/catalog.py`, `tests/test_catalog.py` | 仓库与商品 SKU 创建/查询、编码唯一性校验与安全库存阈值维护 |
| `M-INVENTORY` | 多仓账本与预警 | `app/inventory.py`, `tests/test_inventory.py` | 入库/盘点调整、可用与预占库存非负约束、低库存预警查询与流水记账 |
| `M-ORDER` | 订单状态机与履约 | `app/orders.py`, `tests/test_orders.py` | 幂等下单（自动预占）、超卖拦截（409）、发货核销、取消原子释放预占 |
| `M-AUDIT` | 全链路审计 | `app/audit.py`, `tests/test_audit.py` | 记录操作者、实体类型/ID、动作与前后状态快照，供管理员检索 |
| `M-WEB` | 管理台前端 | `static/index.html` | 单页工作台，支持登录、创仓/SKU、库存看板、下单/发货/取消与审计查看 |
| `M-E2E` | 集成验收 | `tests/test_e2e_oms.py` | 跨模块真实端到端履约闭环、并发/超卖/幂等/越权与重启持久化验证 |

### 1.2 明确排除项
- 不接入真实外部支付网关、快递面单 API 或短信服务；
- 不做跨币种结算、税务核算、推荐算法与多数据中心主主同步；
- 首期使用 SQLite 单机文件库（通过环境变量 `DATABASE_PATH` 支持测试隔离与重启持久化）。

---

## 2. 数据库表结构设计（SQLite DDL）

所有表在 `app/db.py` 的 `init_db()` 中以 `CREATE TABLE IF NOT EXISTS` 幂等创建，每次连接开启 `PRAGMA foreign_keys = ON`。

1. **`users`**：`id`、`username`（UNIQUE）、`password_hash`、`role`（CHECK `IN ('admin','warehouse_ops','buyer')`）、`created_at`
2. **`warehouses`**：`id`、`code`（UNIQUE）、`name`、`city`、`active`、`created_at`
3. **`products`**：`id`、`sku`（UNIQUE）、`name`、`unit_price_cents`（CHECK `>= 0`）、`safety_stock`（CHECK `>= 0`）、`created_at`
4. **`inventory_ledger`**：`id`、`warehouse_id`（FK）、`product_id`（FK）、`available_qty`（CHECK `>= 0`）、`reserved_qty`（CHECK `>= 0`）、`updated_at`，复合唯一约束 `UNIQUE(warehouse_id, product_id)`
5. **`orders`**：`id`、`order_no`（UNIQUE）、`idempotency_key`（UNIQUE）、`buyer_id`（FK）、`warehouse_id`（FK）、`status`（CHECK `IN ('PENDING','RESERVED','SHIPPED','CANCELLED')`）、`total_cents`（CHECK `>= 0`）、`created_at`、`updated_at`
6. **`order_items`**：`id`、`order_id`（FK）、`product_id`（FK）、`qty`（CHECK `> 0`）、`unit_price_cents`（CHECK `>= 0`）
7. **`audit_logs`**：`id`、`actor_username`、`action`、`entity_type`、`entity_id`、`before_json`、`after_json`、`created_at`

---

## 3. REST API 接口契约（14 个接口）

| 方法 | 路径 | 鉴权 | 正常状态 | 关键异常码 |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/health` | 否 | `200` `{"ok": true}` | - |
| `POST` | `/api/v1/auth/register` | 否 | `201` | `409 DUPLICATE_USERNAME`, `422` |
| `POST` | `/api/v1/auth/login` | 否 | `200` `{access_token, token_type, user}` | `401 INVALID_CREDENTIALS` |
| `POST` | `/api/v1/warehouses` | 是（`admin`） | `201` | `401`, `403`, `409 DUPLICATE_CODE` |
| `GET` | `/api/v1/warehouses` | 是 | `200` | `401` |
| `POST` | `/api/v1/products` | 是（`admin`） | `201` | `401`, `403`, `409 DUPLICATE_SKU` |
| `GET` | `/api/v1/products` | 是 | `200` | `401` |
| `POST` | `/api/v1/inventory/adjust` | 是（`admin`/`warehouse_ops`） | `200` | `401`, `403`, `404`, `409 NEGATIVE_STOCK` |
| `GET` | `/api/v1/inventory` | 是 | `200` | `401` |
| `GET` | `/api/v1/inventory/alerts` | 是 | `200`（`available_qty <= safety_stock`） | `401` |
| `POST` | `/api/v1/orders` | 是 | `201`（幂等重放返回 `200` 或 `201` 原单） | `401`, `404`, `409 INSUFFICIENT_STOCK` |
| `GET` | `/api/v1/orders` | 是 | `200`（buyer 仅看本人，admin/warehouse_ops 看全部） | `401` |
| `POST` | `/api/v1/orders/{order_id}/ship` | 是（`admin`/`warehouse_ops`） | `200` | `401`, `403`, `404`, `409 INVALID_STATUS` |
| `POST` | `/api/v1/orders/{order_id}/cancel` | 是（本人或 `admin`） | `200` | `401`, `403`, `404`, `409 INVALID_STATUS` |
| `GET` | `/api/v1/audit-logs` | 是（`admin`） | `200` | `401`, `403` |

---

## 4. 核心业务流程与异常回滚不变量

1. **下单与预占库存流程（`POST /api/v1/orders`）**
   - 入口先按 `idempotency_key` 查已有订单；若存在直接返回原订单快照，不重复预占。
   - 开启单一 SQLite 事务（`BEGIN IMMEDIATE`）：逐行检查 `inventory_ledger.available_qty >= item.qty`；任一 SKU 库存不足立即回滚并返回 `409 INSUFFICIENT_STOCK`，确保主表 `orders`、`order_items` 与其他 SKU 的 `available_qty`/`reserved_qty` 均未变化。
   - 全部足够时扣减 `available_qty`、增加 `reserved_qty`，写入 `orders(status='RESERVED')`、`order_items` 与 `audit_logs`。
2. **发货核销流程（`POST /api/v1/orders/{id}/ship`）**
   - 仅允许 `RESERVED` 状态；同一事务内将状态改为 `SHIPPED` 并扣减 `reserved_qty`，写入 `audit_logs`。重复发货返回 `409 INVALID_STATUS`。
3. **取消订单释放库存流程（`POST /api/v1/orders/{id}/cancel`）**
   - 仅允许 `PENDING` / `RESERVED` 状态；已发货或已取消返回 `409 INVALID_STATUS`。同一事务内将状态改为 `CANCELLED`，对 `RESERVED` 订单将 `reserved_qty` 原子加回 `available_qty`，并写入 `audit_logs`。

---

## 5. 项目规则与质量门禁要求

- **SQL 安全红线（`PY-SEC-SQL-01`）**：全部 SQLite 查询与写入必须使用 `?` 参数化占位符，严禁 f-string、`+` 拼接或 `.format()` 拼装 SQL。
- **鉴权与角色隔离（`PROJ-SEC-01`）**：禁止硬编码密钥或跳过鉴权开关；密码使用加盐哈希存储（`hashlib.pbkdf2_hmac`），签名密钥优先读环境变量 `APP_SECRET_KEY`。
- **禁止空实现（`PY-IMPL-01`）**：所有服务与路由必须返回真实持久层结果，严禁 `NotImplementedError` 或单条 `pass` 占位。
- **显式业务断言（`PY-QA-WEAK-01`）**：单元测试与 E2E 测试必须断言业务字段值、拒绝状态码（`401`/`403`/`409`）与重查持久化结果，禁止空测试、`pytest.skip` 或仅断言 `status_code == 200`。
- **代码风格（`PY-PEP8-01`）**：4 空格缩进、清理无用 import、禁止裸 `except:`。

---

## 6. 端到端冒烟验收场景

1. **`health_check`**：`GET /health` 返回 `200` 且 `{"ok": true}`。
2. **`auth_guard`**：匿名访问 `GET /api/v1/orders` 与 `GET /api/v1/audit-logs` 必须返回 `401`。
3. **`catalog_and_inventory`**：管理员登录 → 创仓 `WH-SH` → 创 SKU `SKU-1001`（安全库存 5）→ 入库 10 件 → 查询库存返回可用 `10`、预占 `0`。
4. **`order_reserve_idempotency_oversell`**：买家下单 7 件（带 `idempotency_key`）→ 预占成功，可用 `3`、预占 `7`、触发低库存预警；相同 `idempotency_key` 重放返回原单且库存仍为 `3/7`；再下单 5 件超卖返回 `409` 且库存保持 `3/7`。
5. **`cancel_release_and_audit`**：取消上述订单 → 状态变为 `CANCELLED`，库存恢复 `10/0`；再次取消返回 `409`；管理员查询 `audit-logs` 可追溯全部关键状态变更。
