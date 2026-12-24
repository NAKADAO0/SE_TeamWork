# 苍穹外卖 V1.2 · 第三版架构修订稿

本稿用于架构评审。业务功能的实际验收在实现后进行。

已完成苍穹外卖 Web 系统架构阶段整合与审查问题闭环：保持已确认的 product、scope、requirements、modules 与 C1~C9 约束不变；汇总 A1~A4 全部 24 条提案，统一前端收口为 WP6 三文件（static/index.html、static/styles.css、static/app.js），统一 payments.idempotency_key 为 {order_id}:{client_idempotency_key}（清理早期 {order_id}:{uuid} 描述），并补齐 I17/I18/I20 中待接单取消确认框退款提示、Esc 关闭及拒单空原因聚焦红字校验，新增 I32~I36 覆盖四段式路由、唯一 SQLite 出口、404/403 先于惰性超时、三层鉴权审计与 WP1~WP8 门禁边界。

## 设计决策

### I1

订单状态机：待支付→支付成功后待接单→已接单（备餐中）→配送中→已完成；待接单可拒单→已取消（终态）；已完成/已取消为终态不可流转，禁止跳级与回退。

### I2

下单校验清单：购物车非空、菜品在售、分类在售、商家营业中、所选店铺为已审核通过且启用状态、地址与联系方式非空；任一失败返回 400 且不落库。

### I3

订单菜品快照：下单时复制菜品名称与价格到订单明细，后续改价不影响已建订单。

### I4

购物车条目以“店铺+菜品+规格”为唯一键，数量边界 1~99，增减操作可逆且与持久化计数一致；不同店铺菜品不可混入同一订单，购物车页按店铺分组结算。

### I5

模拟支付：支持成功、失败重试与超时分支；支付回调携带订单幂等键，重复回调不重复计数；待支付订单默认 15 分钟超时自动取消（可配置）。

### I6

顾客端页面：店铺列表页（加载中/无可用商家空态/正常列表，仅展示审核通过且启用的商家）、菜单页、购物车页（按店铺分组、跨店拦截、下架自动移除提示）、订单确认页、订单列表与详情（4节点进度条、待支付/待接单取消、配送中确认收货）、个人中心。

### I7

商家端页面：订单看板（按状态分组、新订单高亮、接单/拒单[需填原因]/流转按钮）、菜单管理（分类与菜品 CRUD、上下架）、经营概览（当日订单数与销售额，仅统计已完成）。

### I8

管理端页面：商家入驻审核（通过/驳回）、商家账号启用/禁用、全局分类维护、账号管理。

### I9

支付页与异常态：支付中/成功/失败（失败可重试）、未登录跳转登录、无权限 403 提示页、接口错误统一提示并可重试。

### I10

全部 /api/** 写接口校验登录态与角色（未登录 401、越权 403），SQL 全参数化绑定，禁止硬编码密钥。

### I11

核心实体：users、merchants、categories、dishes、cart_items、orders、order_items、payments、audit_logs 共 9 表。

### I12

数据隔离：顾客仅见本人订单，商家仅见本店订单与本店菜单写权限（跨店读写 403），管理员可见全局；管理员禁用商家后商家登录被拒且从顾客端列表移除。

### I13

拒单原因非空校验，顾客订单详情同步展示“已取消+原因”；已支付订单取消/拒单同事务标记已退款（模拟）；菜品下架后购物车自动移除并一次性提示，并发下架仍返回 400 兜底。

### I14

顾客端店铺列表页视觉规范：桌面 1280~1920px、最小 1024px、首屏可见导航/H1「选择店铺」/副文案与至少 2 行店铺卡片，卡片含店名/状态标签/价格不截断，200% 缩放降为 1 列。

### I15

顾客端菜单页视觉与交互：左侧 96px 吸顶分类栏、右侧菜品列表、底部 64px 悬浮购物车条；数量=99 时「+」禁用并提示「单菜品最多 99 份」；下架整行 opacity .5+「已下架」标签与 3 秒 Toast。

### I16

顾客端购物车页与订单确认页：按 store_id 分组结算、跨店加购 400px 确认框；订单确认校验失败字段下方 13px/#DC2626 报错、保留已填草稿并聚焦首个错误字段，400 不落库。

### I17

顾客端支付页与订单跟踪页：支付页 420px 卡片含服务端 pay_expire_at 倒计时；订单详情 4 节点状态进度条，已取消顶部渲染红色横幅「已取消：{原因}」，终态无操作按钮；待接单点击「取消订单」弹出确认框并明确提示「已支付将标记退款（模拟）」，按 Esc 可关闭弹窗且不发起取消请求，仅点击确认后才调用 POST /api/v1/orders/{id}/cancel；配送中显示「确认收货」按钮。

### I18

商家端订单看板：4 列看板（待接单/备餐中/配送中/已完成），待接单红徽标与新订单高亮；点击「拒单」弹出 400px 确认框（含必填 textarea「请填写拒单原因，顾客可见」），reason 留空或仅空白直接提交时自动聚焦文本框并显示 13px/#DC2626 红色校验文案且不发请求，按 Esc 关闭弹窗；并发冲突 409 卡片原位不动并弹出错误 Toast + 刷新按钮。

### I19

商家菜单管理与经营概览、管理端审核页：菜单管理 200px 分类栏+菜品表格+480px 右侧抽屉；经营概览 3 张指标卡注明「仅统计已完成订单」；管理端审核 Tab（通过/驳回必填原因）与账号启停 Toggle 确认框。

### I20

全局异常态与无障碍规范：401 跳转 /login?next={path} 保留表单草稿，403 提示页，统一顶部错误条与重试；2px #2563EB 焦点环、所有模态确认框支持 Esc 关闭且不发写请求、空值提交聚焦报错字段并显示 13px/#DC2626 校验文案、正文对比度>=4.5:1、点击目标>=36×36px、禁用态须有文字或图标冗余提示。

### I21

架构-技术栈与部署形态（A1 定稿）：Python 3.11+（目标 3.12）+ FastAPI 单体（app.main:app）+ SQLite（APP_DB_PATH 可覆盖，默认 data/app.db）+ 原生 HTML/CSS/JS 单页（static/）同源托管，无外部中间件与构建链，单 uvicorn 进程启动。

### I22

架构-数据一致性（A2 定稿）：app/db.py 提供 with transaction() 上下文管理器（BEGIN IMMEDIATE→COMMIT/ROLLBACK）；幂等三层防线=应用层 SELECT 快速路径→数据库 UNIQUE 兜底→乐观锁 UPDATE ... WHERE id=? AND status=?（rowcount=0→409 STATE_CONFLICT）；状态机白名单硬编码于 order_service；统计实时聚合 status='completed'；payments.idempotency_key 统一按 {order_id}:{client_idempotency_key} 存储；金额一律 INTEGER 分。

### I23

架构-鉴权与数据隔离（A3 定稿）：无状态 HMAC-SHA256 Token（AUTH_TOKEN_SECRET 环境变量，支持双密钥轮换 AUTH_TOKEN_SECRET_OLD），pbkdf2_hmac 密码哈希；三层依赖链 get_current_user(401)→require_role(403)→require_store_scope(403)；SQL WHERE 参数化绑定实现行级隔离。

### I24

架构-测试与交付门禁（A4 定稿）：pytest 三层分层（unit/TestClient/SCEN-01~10），覆盖率命令 python -m pytest -q --cov=app --cov-branch --cov-fail-under=80；CI 五步顺序不可调换，SCEN-10 重启一致性以关闭重开 SQLite 连接模拟并在验收报告标注未自动验证边界。

### I25

架构-安全补充（A3/A4 定稿）：audit_logs 表记录敏感操作与 401/403 拦截，写入失败仅 warning 不阻断主流程；password_hash 与 token 永不出现在响应中，错误响应不回显 SQL 细节或堆栈；登录限速 5 分钟 5 次失败锁 15 分钟。

### I26

架构-同源部署与路由回退（A1 定稿）：api/ 开头未命中返回 404 JSON，static/ 缺失返回 404，index.html 存在返回 no-cache HTML，/static/** 设置 public, max-age=3600；path 路由为主。

### I27

架构-SQLite 连接与并发配置（A2 定稿）：每请求短连接（事务结束即 close），建连执行 PRAGMA foreign_keys=ON、busy_timeout=5000；初始化执行 journal_mode=WAL、synchronous=NORMAL。

### I28

架构-静态扫描与 CI 命令（A4 定稿）：scripts/static_check.py 含 security（SQL-CONCAT/NOT-IMPL/AUTH-MISSING/HARDCODED-SECRET/PEP8/NO-BARE-CONNECT）与 tests（SKIP/EMPTY-TEST/WEAK-ASSERT）双模式检查。

### I29

架构-A1/A2 状态机与退款补充：状态机白名单硬编码于 app/order_service.py，非法流转触库前返回 400 STATE_INVALID；payments.idempotency_key 统一按 {order_id}:{client_idempotency_key} 与写入同事务持久化；已支付取消/拒单同事务置 payments.status='refunded'；统一错误体 {"detail": string, "code": string}。

### I30

架构-A2/A3 依赖挂载补充：公开白名单仅 GET /health、POST /api/v1/auth/login、POST /api/v1/auth/register、GET /api/v1/stores*、GET /api/v1/categories；audit_logs 固定 action 枚举并使用独立连接或异常捕获。

### I31

架构-A3/A4 测试补充：conftest 为每个测试创建 tmp_path 独立 .db 文件，分支覆盖显式构造 UNIQUE 冲突、乐观锁 rowcount=0、ROLLBACK 三类异常路径。

### I32

架构-A1 四段式挂载与 WP6 文件收口：① APIRouter(prefix=/api/v1) 按模块延迟导入；② GET /health 返回 200 {"status":"ok"}；③ StaticFiles(directory=static_dir, check_dir=False)；④ GET /{full_path:path} 排除 api/static/docs/openapi/health，index.html 存在返回 200 no-cache HTML，缺失返回 404 JSON；前端严格收口为 WP6 规定的 static/index.html、static/styles.css、static/app.js 三文件。

### I33

架构-A2 数据出口与契约补齐：app/db.py 为全项目唯一 sqlite3.connect() 调用点，支持 APP_DB_PATH 覆盖；显式建立全部 5 类 UNIQUE 约束：users(username)、orders(order_no)、orders(idempotency_key)、payments(idempotency_key)、cart_items(user_id,store_id,dish_id,spec)；幂等预置 admin/merchant1~3/customer1~2/分类/菜品；金额一律 INTEGER 分、时间一律 UTC ISO-8601；GET /api/v1/stores 支持可选 ?q= 关键词过滤且仅返回 approved+enabled；POST /api/v1/cart/items 前置校验菜品 on_sale=1、分类 enabled=1、店铺 approved+enabled+open，失败返回 400 不落库，跨店返回 409。

### I34

架构-A2 订单支付先后顺序与营业开关：订单详情/支付/取消等单订单接口严格按 ①查存在性(404)→②校验本人/本店归属(403，严禁此前触发惰性超时 UPDATE)→③执行 ensure_pay_timeout() 顺序执行；支付超时或已超时取消统一返回 410 GONE；payments.idempotency_key 统一按 {order_id}:{client_idempotency_key} 落库（替代早期 {order_id}:{uuid} 描述），重复成功回调返回 409；GET/PATCH /api/v1/merchant/store 支持本店资料读取与 business_status(open|closed) 切换（跨店 403，closed 后加购/下单返回 400）。

### I35

架构-A3 注册鉴权与实时停用：POST /api/v1/auth/register 校验 username 非空唯一与密码长度≥6，默认 role=customer，密码用 hashlib.pbkdf2_hmac('sha256', ...) + 16B 随机盐，重复用户名捕获 UNIQUE 冲突返回 409 CONFLICT；内存滑动窗口限速 5 分钟 5 次失败锁 15 分钟返回 429；login 校验 enabled=1 与商家审核/启用状态（禁用/未过审返回 403）；require_store_scope 实时查库校验 merchants.review_status=='approved' 与 enabled==1，停用商家旧 Token 立即返回 403。

### I36

架构-A4 泳道与验收边界：WP1~WP8 严格按 owned_files 隔离；WP6 响应 UI-04 要求 1024px/200% 缩放下单列降级与主按钮≥36×36px；WP8 执行真实 uvicorn 冷启（L4）并输出 docs/acceptance-report.md 如实标注模拟/未自动验证边界（如 SCEN-10 真实进程重启需人工走查，L5）。

## 工程约束

**C1** Python 遵循 PEP 8（4 空格、单行≤120 字符、禁裸 except、snake_case 函数名）。

**C2** 全部 SQL 使用参数化占位符，禁止 f-string/+/format 拼接查询（PY-SEC-SQL-01）。

**C3** /api/** 写接口必须校验 actor/tenant/scope，未授权返回 401/403，禁止跳过鉴权开关或硬编码密钥（PROJ-SEC-01）。

**C4** 所有写操作验证唯一键/幂等键，失败回滚至写前状态，重启后可从持久化恢复（PROJ-STATE-01）。

**C5** 测试门禁：核心冒烟全通过，FastAPI 分支综合覆盖率≥80%，禁 skip、空断言与仅校验 status_code==200（TEST_GATE、PROJ-QA-01）。

**C6** 禁止提交 NotImplementedError/NOT_IMPLEMENTED 或业务函数空 pass 占位（PY-IMPL-01）。

**C7** 联网搜索仅预留配置，当前不发起查询；检索结果不得覆盖冻结验收标准。

**C8** 技术栈与部署形态已由 A1 定稿：Python 3.12 + FastAPI 单体 + SQLite（data/app.db）+ vanilla-web 同源单页 + 单 uvicorn 进程（见 I21）。

**C9** 性能阈值（P95、并发量）按保守默认定稿：单机单进程、无并发压测硬性要求，数值不写入正式验收标准，待后续有压测需求时再回填（用户已确认）。