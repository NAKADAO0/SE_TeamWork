# 苍穹外卖 Web 系统 · 架构讨论草案

本稿取自第二轮汇总，尚未完成逐条规则复审。

已完成苍穹外卖 Web 系统架构阶段（A1~A4）决策汇总：以 project_rules 为最高基线，确立 FastAPI 单体四段式挂载与 WP6 三文件前端收口方案（A1）、app/db.py 唯一 sqlite3 出口与 403 先于惰性超时写库的数据一致性方案（A2）、HMAC-SHA256 双密钥与 7 条公开白名单及非阻断审计方案（A3）、以及 WP1~WP8 泳道隔离与 L1~L5 分级门禁方案（A4）。本轮无阻断推进的范围、验收或约束冲突，无需新增人工答疑。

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

顾客端页面：店铺列表页（加载中/无可用商家空态/正常列表，仅展示审核通过且启用的商家，已禁用或未过审商家不展示且其菜单页不可访问 404/403）、菜单页（加载中/空分类/正常/下架提示）、购物车页（空态引导、1~99 边界、按店铺分组独立汇总、跨店加购拦截提示并需确认清空、下架条目自动移除一次性提示、实时汇总）、订单确认页、订单列表与详情（状态进度条+操作按钮：待支付与待接单均可取消[取消后转已取消并展示，已支付则支付记录标记已退款模拟]、确认收货）、个人中心。

### I7

商家端页面：订单看板（按状态分组、新订单高亮、接单/拒单[需填原因]/流转按钮）、菜单管理（分类与菜品 CRUD、上下架）、经营概览（当日订单数与销售额，仅统计已完成）。

### I8

管理端页面：商家入驻审核（通过/驳回）、商家账号启用/禁用、全局分类维护、账号管理。

### I9

支付页与异常态：支付中/成功/失败（失败可重试）、未登录跳转登录、无权限 403 提示页、接口错误统一提示并可重试。

### I10

全部 /api/** 写接口校验登录态与角色（未登录 401、越权 403），SQL 全参数化绑定，禁止硬编码密钥。

### I11

核心实体：用户（含角色）、商家（含入驻状态与启用状态）、分类、菜品（含上下架与价格）、购物车条目（用户+店铺+菜品+规格唯一）、订单（含状态、店铺归属、快照明细、幂等键）、支付记录。

### I12

数据隔离：顾客仅见本人订单，商家仅见本店订单与本店菜单写权限（跨店读写 403），管理员可见全局；管理员禁用商家后商家登录被拒且从顾客端列表移除。

### I13

拒单原因非空校验，顾客订单详情同步展示“已取消+原因”；顾客在待支付或待接单状态取消订单后转为已取消并展示，已支付则支付记录标记已退款（模拟）；菜品下架后顾客打开购物车或提交下单时自动移除该条目并一次性提示，并发下架场景仍返回 400 兜底。

### I14

顾客端店铺列表页视觉规范：桌面 Web 1280~1920px、最小 1024px、12 栅格、内容最大宽 1200px、页边距 24px；顶部导航高 56px（Logo 18px/600、搜索框 420×40、我的订单/购物车角标/登录）；H1「选择店铺」24px/600；店铺卡片 3 列（≥1440px）/2 列（1024~1439px）、高 160px、圆角 8px、间距 16px，卡片含 96×96 图片占位、店名 16px/600、评分月售与起送价 13px、营业状态标签（营业中绿底#ECFDF5/字#059669，休息中灰底#F3F4F6/字#6B7280），hover 边框 #2563EB 上浮 2px（150ms）；主色 #2563EB、成功 #059669、错误 #DC2626、文字 #111827/#6B7280/#9CA3AF、背景 #F9FAFB、卡片 #FFFFFF；字号阶梯 24/16/14/13/12px、行高 1.5；加载=3 张骨架卡、空态=「暂无营业中店铺」+刷新、失败=错误条+重试；Tab 顺序搜索框→搜索按钮→卡片（role=link，Enter 打开菜单页）→导航，焦点环 2px #2563EB；200% 缩放降为 1 列；首屏须同时可见导航、H1、副文案与至少 2 行店铺卡片，卡片内店名/状态/价格不截断。

### I15

顾客端菜单页视觉与交互：左侧分类栏 96px 吸顶、右侧菜品列表、底部悬浮购物车条 64px（非空时出现）；分类选中项左侧 3px 主色竖条+背景 #EFF6FF；菜品行高 96px（72×72 图、菜名 15px/500、描述 13px 单行省略、价格 16px/600/#DC2626）；加购控件状态机：未加购=32×32 圆形「+」（#2563EB）、已加购=「−/数量/+」、数量=99 时「+」禁用并提示「单菜品最多 99 份」、下架=整行 opacity .5+「已下架」标签；购物车条含数量角标（红底白字）+合计 18px/600/#DC2626+「去结算」主按钮（高 44px 圆角 22px），空车按钮禁用显示「未选购商品」；下架提示为一次性 Toast（3 秒，底#FEF2F2/字#DC2626）；键盘 Tab 分类栏（上下键切换）→菜品行→去结算；200% 缩放分类栏折叠为顶部横向标签；首屏须可见分类栏与至少 3 行菜品及加购控件。

### I16

顾客端购物车页与订单确认页：购物车按 store_id 分组卡片（组头店名+件数、组内行含菜名规格/单价/数量控件/小计、组尾小计+该店「去结算」），底部固定结算栏显示选中店铺合计+「提交订单」；跨店加购弹 400px 居中确认框「购物车中已有其他店铺商品」，主按钮「清空并加入」用警示色 #DC2626，Esc 取消；空态=「购物车是空的」+「去逛逛」。订单确认页 640px 居中单列表单：地址 textarea（必填星号）→联系方式 input（必填）→只读商品清单→金额明细（应付 20px/600/#DC2626）→「提交订单并支付」主按钮+「返回购物车」；提交时按钮 loading 防重复点击，校验失败在字段下方显示 13px/#DC2626 错误并聚焦首个错误字段、已填内容保留，网络失败错误条+重试复用同一幂等键；400 错误时数据库无新订单记录。

### I17

顾客端支付页与订单跟踪页：支付页 420px 居中卡片，支付中 spinner 禁用按钮、成功=绿对勾+订单号+「查看订单」/「返回首页」、失败=红图标+原因+「重新支付」（复用幂等键）/「取消订单」、超时=「支付超时，订单已自动取消」；倒计时「剩余 14:32 支付，超时自动取消」以服务端返回的过期时间为准（13px/#DC2626，aria-live=polite）。订单列表页 Tab 筛选（全部/待支付/待接单/进行中/已完成），订单卡片含状态标签色（待支付橙#D97706、待接单蓝#2563EB、配送中紫#7C3AED、已完成绿#059669、已取消灰#6B7280）。订单详情焦点为 4 节点状态进度条（当前节点实心主色 12px 圆点，已取消替换为红色横幅「已取消：{原因}」）+快照菜品清单+操作按钮（待支付=去支付/取消订单；待接单=取消订单含确认框提示已支付将标记退款模拟；配送中=确认收货；终态无按钮）。

### I18

商家端订单看板：桌面 ≥1280px，顶部导航（店名+状态筛选+退出）+4 列看板（待接单/备餐中/配送中/已完成，列头 sticky 高 48px 含数量徽标）；待接单列头红底白字徽标 #DC2626，新订单卡片顶部 3px 红条+「新」标签+200ms 淡入；订单卡片含订单号/时间/菜品清单（最多 3 行超出「等 N 件」）/金额/按钮行；按钮：待接单=主「接单」+次「拒单」（弹 400px 确认框含必填 textarea「请填写拒单原因，顾客可见」，空值 13px/#DC2626 校验）、备餐中=主「出餐完成」、配送中=主「完成」、已完成=灰标签无按钮；流转反馈=按钮 loading→成功后 150ms 位移动画移入下一列且列计数同步，失败（跳级/回退/并发冲突）=卡片原位+错误 Toast「操作失败：订单状态已变更，请刷新」+刷新按钮；加载=每列 3 张骨架卡，空列=「暂无订单」；200% 缩放降为单列纵向堆叠。

### I19

商家菜单管理与经营概览、管理端审核页：菜单管理左侧分类列表 200px（含「新增分类」）+右侧菜品表格（行高 48px，状态列 Toggle 开=#2563EB 关=#D1D5DB 旁注「在售/下架」，操作列「编辑」+文字「删除」#DC2626 含确认框「删除后顾客端立即不可见」），新增/编辑用右侧抽屉 480px（名称/价格/分类下拉/描述，保存 loading，失败字段级错误保留已填内容）。经营概览 3 张指标卡（高 96px，数值 28px/600，销售额 #DC2626）+注明「仅统计已完成订单」。管理端审核页 Tab（待审核/已通过/已驳回），待审核卡片行高 72px 含主按钮「通过」（#059669）+次按钮「驳回」（必填原因确认框）；账号启停 Toggle 含确认框「禁用后该商家将从顾客端列表移除且无法登录」；成功=行内状态即时更新+成功 Toast（2 秒），失败=错误 Toast+行状态回滚；Toggle 支持 Space，200% 缩放表格转卡片堆叠。

### I20

全局异常态与无障碍规范：未登录跳转 /login?next={path} 登录后回跳，401 由前端拦截器统一处理并保留表单草稿；403 页=「403」48px/#D1D5DB+说明+「返回首页」；接口错误统一顶部错误条（底#FEF2F2/字#DC2626/高 40px）含错误信息+「重试」（复用原参数与幂等键，成功后原位更新）；焦点环统一 2px #2563EB+2px 偏移，图标按钮必须 aria-label，Toast 容器 aria-live=polite（错误 assertive），正文最小 13px 行高 1.5，点击目标最小 36×36px，动效 150~200ms 遵循 prefers-reduced-motion 降级，正文对比度≥4.5:1；禁用态须同时有文字或图标冗余提示，不单靠颜色传达状态。

### I21

架构-技术栈与部署形态（A1 定稿）：Python 3.12 + FastAPI 单体服务（app.main:app）+ SQLite 文件 data/app.db（sqlite3 参数化占位符）+ vanilla-web 原生单页（static/）同源托管；单 uvicorn 进程启动 uvicorn app.main:app --host 127.0.0.1 --port {port}，无 CORS、无构建链、无独立迁移工具，启动时 CREATE TABLE IF NOT EXISTS 幂等建表；依赖 requirements.txt 仅含 fastapi/uvicorn/pytest/httpx；GET /health 为探活与 SCEN-01 首步。

### I22

架构-数据一致性（A2 定稿）：app/db.py 提供 with transaction() 上下文管理器（BEGIN IMMEDIATE→COMMIT/ROLLBACK），下单/支付回调/状态流转各自单事务；幂等三层防线=应用层 SELECT 快速路径→数据库 UNIQUE 兜底（orders.idempotency_key、payments.idempotency_key、cart_items 复合唯一索引）→乐观锁 UPDATE ... WHERE status=旧值（rowcount=0→409 STATE_CONFLICT）；状态机白名单硬编码于 order_service，跳级/回退在触库前返回 400；统计由状态派生（实时 SUM/COUNT status='completed'），不落冗余计数列；支付超时采用读路径惰性检查（now>pay_expire_at→cancelled），触发点为订单列表/详情读取、支付入口、商家看板读取三处；payments.idempotency_key 按 {order_id}:{uuid} 格式生成确保同订单重复回调命中同键；金额一律 INTEGER 分存储。

### I23

架构-鉴权与数据隔离（A3 定稿）：无状态 HMAC-SHA256 签名 token（密钥走环境变量 AUTH_TOKEN_SECRET，缺失时启动失败，禁硬编码，载荷 user_id/role/merchant_id/exp，默认 24h，支持双密钥轮换），标准库 hmac/hashlib 实现不引入外部依赖；密码用 hashlib.pbkdf2_hmac 哈希；FastAPI 三层依赖链 get_current_user（401）→require_role（403）→require_store_scope（商家 merchant_id 比对+实时校验 merchants.enabled/review_status，403），全部 /api/v1 写路由强制挂载无跳过开关；行级隔离在 SQL WHERE 参数化绑定实现（顾客 user_id=?、商家 store_id=?、管理员不加过滤）；app/db.py 为唯一 SQL 出口，仅接受 (sql, params) 签名；依赖挂载矩阵：公开白名单仅 /health、POST auth/login、POST auth/register、GET stores、GET stores/{id}/menu，其余 /api/v1/** 读写接口均需登录。

### I24

架构-测试与交付门禁（A4 定稿）：pytest 三层分层（service 单元层/TestClient 接口层/SCEN-01~10 冒烟层），conftest 提供临时 SQLite、TestClient、按角色分组的种子数据 fixture、随机 token 密钥注入；覆盖率命令 python -m pytest -q --cov=app --cov-branch --cov-fail-under=80（分支覆盖、范围仅 app/、阈值 80 不可下调）；CI 五步顺序=ruff lint→AST 安全扫描（禁 SQL 拼接/NotImplementedError/鉴权依赖遗漏/硬编码密钥）→测试静态扫描（禁 skip/空断言/仅 status_code==200）→全量 pytest→覆盖率门禁，任一步失败即阻断；静态扫描脚本纳入 tests/test_static_check.py 自测；SCEN-10 重启一致性以 conftest 关闭重开连接模拟，真实进程重启仅能手动走查（审查须如实标注该未验证边界）。

### I25

架构-安全补充（A3/A4 security 定稿）：新增 audit_logs 表（id、actor_user_id、actor_role、action、target_type、target_id、result、created_at），在依赖层成功/失败路径统一写入，覆盖登录、401/403 拦截、商家审核/启停、订单流转、支付回调、菜品上下架等敏感操作，写入失败不阻断主流程仅记 warning；敏感字段边界：password_hash 与 token 永不出现在任何 API 响应，orders.contact/address 仅本人/本店/管理员可见，错误响应不回显 SQL 细节或堆栈；登录限速：同 username 失败计数（内存滑动窗口，5 分钟内 5 次失败锁定 15 分钟），限速状态不持久化重启重置（首版可接受）；测试密钥经 conftest 随机注入，禁止用例硬编码 token。

### I26

架构-同源部署与路由回退（A1 定稿）：app/main.py 按声明顺序挂载——① APIRouter(prefix=/api/v1) 全部业务路由与 GET /health；② app.mount('/static', StaticFiles(directory=static))；③ GET / 与 catch-all GET /{full_path:path}：full_path 以 api/ 开头→404 JSON（不回退 HTML），static/{full_path} 文件存在→FileResponse，否则回退 static/index.html 实现 SPA 刷新不 404。冲突规则：/api/v1/** 永远由第一层处理，静态层与回退层不可截获（保证 401/403 JSON 语义不被 HTML 覆盖）；/static/** 缺失返回 404 不回退；catch-all 仅响应 GET/HEAD，其他未匹配方法返回 405 JSON。缓存：index.html 与回退响应 Cache-Control: no-cache，/static/** 为 public, max-age=3600（首版无指纹链的保守值）。前端以 path 路由为主（匹配 I20 /login?next={path} 契约），hash 路由仅作兜底。static 目录用 Path(__file__).parent 定位，不依赖 CWD。

### I27

架构-SQLite 连接与并发配置（A2 定稿）：每请求短连接（不引入连接池，事务结束即 close），连接建立时 PRAGMA foreign_keys=ON、busy_timeout=5000；启动初始化时 PRAGMA journal_mode=WAL（持久化于库文件）与 synchronous=NORMAL；写操作统一走 transaction()（BEGIN IMMEDIATE→COMMIT/ROLLBACK），异常路径 ROLLBACK 后由路由层转 500 且状态保持写前一致。乐观锁与幂等细节见 I22。

### I28

架构-静态扫描与 CI 命令（A4 定稿）：scripts/static_check.py（纯标准库 ast/re）两个子命令——security 模式（SQL-CONCAT：execute/executemany 首参为 f-string/BinOp/.format 即违规；NOT-IMPL：NotImplementedError 或函数体仅 pass/...；AUTH-MISSING：app/routers 中非公开白名单的写路由缺 get_current_user/require_role/require_store_scope 依赖；HARDCODED-SECRET：密钥类关键词赋值字符串字面量，排除 tests/conftest；PEP8：裸 except/Tab 混用/单行>120；NO-BARE-CONNECT：app/ 目录除 db.py 外出现 connect( 即违规，确保 transaction() 为唯一事务边界）与 tests 模式（SKIP：pytest.skip/skipif/xfail；EMPTY-TEST：test_* 仅 docstring/pass；WEAK-ASSERT：仅 status_code==200 无业务字段断言）。CI 五步：① ruff check app/ tests/ scripts/；② static_check.py security --path=app；③ static_check.py tests --path=tests；④ python -m pytest -q；⑤ python -m pytest -q --cov=app --cov-branch --cov-fail-under=80（pytest.ini 固化 addopts）。任一步退出码非 0 即失败，顺序不可调换。401/403 断言规范：未登录写接口断言 401、角色不符断言 403，禁仅断言非 2xx；新增安全用例：禁用商家持旧 token→403、双密钥轮换验签、登录限速窗口、响应不含 password_hash/token/SQL 细节。

### I29

架构-A1 定稿补充（本轮采纳）：状态机白名单硬编码于 app/order_service.py 为唯一流转出口，合法迁移 pending_pay→pending_accept（支付成功）/→cancelled（超时或顾客取消）、pending_accept→accepted（接单）/→cancelled（拒单，cancel_reason 必填）、accepted→delivering（出餐完成）、delivering→completed（完成/确认收货），completed/cancelled 为终态；跳级/回退触库前返回 400 STATE_INVALID。下单/支付回调/状态流转/顾客取消各自独立单事务，下单事务内依次校验→写 orders(status=pending_pay, pay_expire_at=now+15min)+order_items 快照→清空该店购物车→COMMIT。payments.idempotency_key 由服务端在首次回调事务内生成 {order_id}:{uuid} 并与写入同事务持久化。已支付订单被拒单/超时/顾客取消时同事务 UPDATE payments SET status='refunded' WHERE order_id=? AND status='success'。错误响应体统一 {"detail": string, "code": string}，code 取值 STATE_CONFLICT/STATE_INVALID/IDEMPOTENCY_CONFLICT/VALIDATION_FAILED。惰性超时函数 ensure_pay_timeout(order) 在三触发点（订单列表/详情、支付入口返回 410、商家看板）同事务内置 cancelled。

### I30

架构-A2 定稿补充（本轮采纳）：依赖挂载矩阵逐路由固化——公开白名单仅 5 条（GET /health、POST auth/login、POST auth/register、GET stores、GET stores/{id}/menu）；顾客订单与购物车路由挂 get_current_user（401）+本人校验（非本人 403）；/api/v1/merchant/** 挂 require_role('merchant')+require_store_scope；/api/v1/admin/** 挂 require_role('admin')。双密钥轮换环境变量名 AUTH_TOKEN_SECRET_OLD。audit_logs 固定 action 枚举：login_success/login_failed、auth_401/auth_403 拦截、merchant_review、merchant_toggle、order_transition、order_cancel、payment_callback、dish_toggle；audit 写入须用独立连接或捕获异常仅 warning，避免连带主事务回滚。登录限速参数：5 分钟窗口 5 次失败锁 15 分钟，成功登录清零，状态存内存重启重置。

### I31

架构-A3 定稿补充（本轮采纳）：conftest 为每个测试创建 tmp_path 下独立 .db 文件（非内存库，确保 SCEN-10 关闭重开可验证持久化），禁止多测试共享 data/app.db；数据类用例必须包含持久化表直接 SELECT 断言（写前写后 COUNT 对比、计数抵消序列「加3→减2→加1→减2」后 quantity 与初始一致）；分支覆盖需显式构造 UNIQUE 冲突、乐观锁 rowcount=0、ROLLBACK 三类异常路径用例；static_check security 模式新增 NO-BARE-CONNECT 判定（app/ 目录除 db.py 外出现 connect( 即违规），同步在 tests/test_static_check.py 自测用例中补充 NO-BARE-CONNECT 违规样例与合规样例；CI 失败时留存 ruff 报告、static_check 违规清单、pytest 失败摘要与 coverage.xml/html 作为审查证据。

### I32

架构-A1 泳道与基座边界定稿：app/main.py（WP1 冻结）按四段式顺序挂载：① /api/v1 业务 APIRouter（try/except ImportError 延迟导入各路由模块，缺失仅记 warning 不阻断启动）；② GET /health（200 {"status":"ok"}）；③ /static（check_dir=False，Cache-Control: public, max-age=3600）；④ GET / 与 GET /{full_path:path}（排除 api/、static/、docs、openapi.json、health 返回 404 JSON，static/index.html 不存在时返回 404 JSON）。三端单页前端严格收口至 WP6 规定的 static/index.html、static/styles.css、static/app.js 三个文件（移除原 repo_layout 中的 static/merchant.js 与 static/admin.js），app.js 内按 ApiClient/Router/CustomerViews/MerchantViews/AdminViews 分区组织。

### I33

架构-A2 数据出口与顺序一致性定稿：app/db.py 为全项目唯一 sqlite3.connect() 出口，支持 APP_DB_PATH 环境变量覆盖；购物车逻辑收口至 app/routers/cart.py（对齐 WP3 边界，不新增 app/cart_service.py）。单订单接口（GET /orders/{id}、POST /orders/{id}/pay、POST /orders/{id}/cancel）严格执行「先 404 判存 → 再 403 归属校验 → 最后惰性超时写库」，越权请求严禁触发写库；支付回调 payments.idempotency_key 采用 {order_id}:{client_idempotency_key} 落库，兼顾按订单防重与 SCEN-05 重复回调返回 409。

### I34

架构-A3 公开白名单与注册审计定稿：对齐 project_rules（AUTH-03、CUST-01、CUST-02），公开白名单统一为 7 条接口（GET /health、POST /api/v1/auth/login、POST /api/v1/auth/register、GET /api/v1/stores、GET /api/v1/stores/{store_id}、GET /api/v1/stores/{store_id}/menu、GET /api/v1/categories）及 /static/**、SPA 回退；POST /api/v1/auth/register 默认创建 customer 角色账号，严禁自注册 admin；app/audit.py 通过 app/db.py 获取独立短连接非阻断写入 audit_logs，不直接调用 sqlite3.connect()。

### I35

架构-A4 泳道与门禁参数定稿：WP1~WP8 严格按 project_rules.workstreams 文件边界隔离；requirements.txt 纳入 pytest-cov（及 ruff）以支撑 L2 门禁；pytest.ini 仅固化 testpaths 等基础配置，不将 --cov-fail-under=80 写入全局 addopts，避免 L3 单跑 tests/test_smoke.py 时误失败；scripts/static_check.py 的 AUTH-MISSING 同步采用 7 条公开白名单；WP8 验收报告（docs/acceptance-report.md）须按 L5 诚实边界声明，显式标注 SCEN-10 重启以重连模拟、UI-01~05 依赖人工走查及当前尚未执行实测。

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