# 苍穹外卖 V1.2 · 架构审查
独立审查：七项修订通过 7/7，架构条件通过 55/60。
本次仅审查架构，代码实测在开发后进行。
| 编号 | 结果 | 位置 | 证据或缺口 |
|---|---|---|---|
| ISSUE-1 | 通过 | I14 | 12 栅格、内容最大宽 1200px、页边距 24px |
| ISSUE-2 | 通过 | I28 | pytest.ini 仅配置发现规则，禁用全局覆盖率参数 |
| ISSUE-3 | 通过 | I37 | 返回店铺名及 business_status=open/closed |
| ISSUE-4 | 通过 | I19 | 允许编辑 name、price、category_id |
| ISSUE-5 | 通过 | I39 | 不写 payments 也不占用唯一键。复用原键 success |
| ISSUE-6 | 通过 | I41 | 上海时区当天零点至次日零点左闭右开换算 UTC |
| ISSUE-7 | 通过 | I19 | 商家只能选用已有的启用分类 |
| ARCH-01.1 | 通过 | I21 | HTML/CSS/JS 单页（static/）同源托管，无外部中间件与构建链 |
| ARCH-02.1 | 通过 | I32 | 缺静态目录采用 check_dir=False；缺单个业务模块时基座仍可启动 |
| ARCH-02.2 | 通过 | I32 | 未知 API 和缺首页均返回 404 JSON |
| ARCH-02.3 | 通过 | I32 | 合法前端路径返回 200 index.html |
| ARCH-03.1 | 通过 | I33 | app/db.py 为全项目唯一 sqlite3.connect() 调用点 |
| ARCH-03.2 | 通过 | I33 | transaction() 在异常时回滚全部写入 |
| ARCH-04.1 | 通过 | I33 | 金额一律 INTEGER 分、时间一律 UTC ISO-8601 |
| AUTH-01.1 | 待修订 |  | 未明确注册成功返回 200、写入 users 表及响应体字段，也未明确 password_hash 的带盐存储结构，无法验收盐值结构。建议 I35 补充：成功 200 且写入 users，仅返回 user_id/username/role，password_hash 按 pbkdf2_sha256$iter$salt$hash 存储，响应不含该字段。 |
| AUTH-01.2 | 通过 | I35 | 重复用户名捕获 UNIQUE 冲突返回 409 CONFLICT |
| AUTH-02.1 | 待修订 |  | 未定义登录成功 200 的响应契约，且 I25“token 永不出现在响应中”与登录需返回可用 Token 冲突；/auth/me 成功状态也未明确。建议 I35 明确登录成功 200 返回 access_token/token_type、不含 password/password_hash，/auth/me 200，并将 I25 限定为日志及错误/非登录响应不泄露 token。 |
| AUTH-02.2 | 通过 | I35 | 内存滑动窗口限速 5 分钟 5 次失败锁 15 分钟返回 429 |
| AUTH-02.3 | 通过 | I35 | 校验 enabled=1 与商家审核/启用状态（禁用/未过审返回 403） |
| AUTH-03.1 | 通过 | I35 | 非白名单接口缺失、伪造或过期 Token 一律 401 |
| AUTH-04.1 | 通过 | I35 | 跨用户、跨角色或跨店返回 403，业务数据不变，独立事务写入 audit_logs |
| AUTH-04.2 | 通过 | I35 | 跨用户、跨角色或跨店返回 403，业务数据不变 |
| AUTH-05.1 | 通过 | I35 | 停用商家旧 Token 立即返回 403 |
| CUST-01.1 | 通过 | I37 | 仅返回 approved 且 enabled=1 的店铺 |
| CUST-01.2 | 通过 | I37 | GET /api/v1/stores?q=关键词 按店名过滤 |
| CUST-02.1 | 通过 | I37 | 下架后立即从菜单消失 |
| CUST-03.1 | 待修订 |  | 仅规定跨店加购返回 409，未明确跨店校验先于写入，也未给出 409 后 cart_items 零变更、原店铺条目保持不变的验收断言。建议补充：POST /api/v1/cart/items 跨店时写入前拒绝并返回 409，事务不产生增删改，购物车仍仅含原店铺条目。 |
| CUST-03.2 | 待修订 |  | 仅规定数量超出 1~99 返回 400，未明确写入前拦截及失败后的数据状态。建议补充：quantity 为 0、负数或 100 时写入前返回 400，cart_items 零变更且原数量不变，并作为验收断言。 |
| CUST-03.3 | 通过 | I33 | 失败返回 400 不落库 |
| CUST-04.1 | 通过 | I38 | 空车、空地址或联系方式、未审核或未营业、店铺停用、菜品或分类下架返回 400 |
| CUST-04.2 | 通过 | I38 | POST /api/v1/orders 先查幂等键，重复 409 |
| CUST-05.1 | 通过 | I38 | 成功时同事务冻结 name、unit_price_snapshot |
| CUST-06.1 | 通过 | I34 | 校验本人/本店归属(403，严禁此前触发惰性超时 UPDATE) |
| CUST-06.2 | 通过 | I34 | 支付超时或已超时取消统一返回 410 GONE |
| CUST-06.3 | 通过 | I39 | 唯一成功流水并转 pending_accept，返回 200，重复成功 409 |
| CUST-06.4 | 通过 | I39 | result=failed 返回 200，维持 pending_pay |
| CUST-07.1 | 通过 | I39 | 转 cancelled，cancel_reason=支付超时自动取消 |
| CUST-08.1 | 通过 | I40 | 取消时同事务将 payments.status=refunded |
| CUST-08.2 | 通过 | I40 | accepted 起返回 400 STATE_INVALID |
| CUST-09.1 | 通过 | I40 | 本人也可在 delivering 确认收货。终态 |
| MERCH-01.1 | 通过 | I37 | 打烊后详情显示 closed，加购、下单返回 400 |
| MERCH-02.1 | 通过 | I38 | 菜品或分类下架返回 400，orders/order_items 零写入 |
| MERCH-03.1 | 通过 | I40 | accepted→delivering、delivering→completed |
| MERCH-03.2 | 通过 | I40 | 终态、跳级或回退在写入前返回 400 STATE_INVALID |
| MERCH-04.1 | 通过 | I40 | 拒单 reason 为空白返回 400，状态不变 |
| MERCH-04.2 | 通过 | I40 | 有效原因写 cancel_reason 并同事务退款 |
| MERCH-04.3 | 通过 | I40 | 未命中则回滚并返回 409，不覆盖已提交状态 |
| MERCH-05.1 | 通过 | I41 | COUNT 及 SUM(total_amount) 排除取消、拒单及历史订单 |
| ADMIN-01.1 | 通过 | I42 | 通过返回 200，启用店铺立即公开 |
| ADMIN-02.1 | 通过 | I42 | 停用后列表立即隐藏、旧商家令牌 403 |
| ADMIN-03.1 | 通过 | I42 | 停用后管理端仍可见，顾客端隐藏 |
| ADMIN-04.1 | 通过 | I42 | admin/audit-logs，返回 actor_user_id |
| DB-01.1 | 通过 | I33 | 启动时 CREATE TABLE IF NOT EXISTS 初始化 users |
| DB-02.1 | 通过 | I33 | 显式建立全部 5 类 UNIQUE 约束：users(username) |
| DB-03.1 | 通过 | I33 | 按唯一键查重后插入 admin、merchant1/2/3 |
| UI-01.1 | 待修订 |  | 缺少 1280×800 下无横向滚动条和骨架屏尺寸不跳动的实现与验收约束。修改建议：在 I14/I20 补充 scrollWidth <= innerWidth 断言，并规定骨架卡与真实卡片同列宽、同高度固定占位（如 160px 高、3 列），避免加载跳动。 |
| UI-02.1 | 通过 | I17 | 已取消替换为红色横幅「已取消：{原因}」 |
| UI-03.1 | 通过 | I17 | 待接单取消确认框显示「已支付将标记退款模拟」，Esc 关闭且不发请求。 |
| UI-03.2 | 通过 | I18 | 聚焦文本框，显示 13px #DC2626 红字，不发请求 |
| UI-04.1 | 通过 | I20 | 1024px 或 200% 缩放时店铺、看板转单列，分类折叠为横向标签 |
| UI-05.1 | 通过 | I16 | 空地址提交返回 400，不写订单，保留联系方式，聚焦地址框 |
| GATE-01.1 | 通过 | I28 | L1 检查四空格、行长不超过 120、snake_case |
| GATE-02.1 | 通过 | I28 | security 和 tests 均必须零违规、退出码 0 |
| GATE-03.1 | 通过 | I28 | tests 模式（SKIP：pytest.skip/skipif/xfail |
| GATE-04.1 | 通过 | I36 | 全量 pytest 0 failed/0 errors/0 skipped |
| GATE-05.1 | 通过 | I36 | SCEN-01 至 SCEN-10 必须 10/10 |
| GATE-06.1 | 通过 | I36 | GET /health 返回 200 {"status":"ok"} |