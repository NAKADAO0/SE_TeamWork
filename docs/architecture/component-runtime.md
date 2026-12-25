# WF 组件执行和资源管理

多组件入口沿用详细设计、任务规划、工作流画布、执行和导出。单栈项目不需要迁移。只有带 `engineering_v2` 的工程进入组件运行路径。现有 V1 的 Android、Windows、Maven 和 Python 流程继续独立工作。

## 设备预约复跑

在仓库根目录使用独立虚拟环境。验证时使用 Windows、Python 3.12、Node 22.17、PostgreSQL 16.2 和本机 Chrome。浏览器驱动使用 Playwright。安装可选依赖后，WF 后端和验证脚本应使用同一个 Python 环境。

```powershell
python -m venv .local/wf-venv
.local/wf-venv/Scripts/python -m pip install -r backend/requirements-components.txt
.local/wf-venv/Scripts/python tools/verify_component_example.py --output .local/wf3-report.json
```

运行前准备 Node 22.13 或更高版本。可用 `STUDIO_NODE`、`STUDIO_BROWSER` 指定可执行文件绝对路径。数据库使用 `STUDIO_PG_BIN` 所指目录，或 pgserver 附带的程序，或 PATH 中的 initdb 和 pg_ctl。无需已有的数据库账号。示例只在本轮临时目录初始化数据库。

[示例蓝图](../../examples/engineering-v2.json)和[源码](../../examples/device-reservation/)分别定义业务和工程文件。脚本将这些文件作为固定模型响应交给 ExecutionCore，按文件核对审查输入。既有 Git 工作树、并行开发分支、合并、独立 QA 文件冻结、真实测试和浏览器断言都会运行。该实验不评价模型生成质量、角色权限或生产部署。源码中的两个测试文件带 .in 后缀，独立 QA 阶段才交付到各自组件，避免被宿主仓库的测试发现机制收集。

## 执行约定

| 适配器 | 构建与检查 | 启动 |
| --- | --- | --- |
| python.pytest | compileall，test 和 verify 解析 pytest JUnit XML | uvicorn main:app |
| web.node | node build.mjs，test 和 verify 解析 node --test 的 TAP 汇总 | node server.mjs |
| jvm.maven | 每项调用已配置的 mvn verify，解析 Surefire 和 Failsafe | 选择 target 下唯一可执行应用 JAR，java -jar 绑定本轮端口 |

- 构建依赖使用 `build_after`。编译后的开发 DAG 决定工作包并行关系。合并后以组件构建拓扑依次构建、测试，随后启动服务，执行场景。仅有文件检查通过的工作包仍需集成验收。
- 提供 `health_path` 的组件会启动，监听 127.0.0.1 和分配的 `PORT`，健康检查需返回 HTTP 200。没有该字段的组件只构建和测试。组件或资源 id 转为大写，非字母数字替换为下划线，用 `WF_<ID>_URL` 注入。组件只能得到已声明的资源地址。服务地址在启动前统一分配。
- 蓝图不接受任意 shell 命令。Python 使用预装依赖。Web 项目如声明 package.json，须提供 package-lock.json，npm ci 使用离线缓存并禁用安装脚本。Maven 使用本机受信工具。工具版本下限由 `min_version` 设置。
- 对每个 run 创建私有目录和资源。sql.sqlite 返回数据库文件路径，sql.postgres 返回带临时口令的连接 URL，sql.mysql 需要 MySQL 8 的 mysqld 或 STUDIO_MYSQL 可执行文件，cache.redis 要求本机 redis-server 或 `STUDIO_REDIS`，使用独立实例和随机口令。SQL 资源按 migrations、seeds 的数组顺序准备数据，文件必须位于 migration_owner 组件且声明为 scaffold。迁移失败会阻止下游。
- 声明的场景文件为独立 QA 冻结的 JSON 对象，键是检查 ID。HTTP 步骤支持 target、method、path、json、status 和 expect。browser 或 journey 支持 open、fill、select、click 和 expect。浏览器仅向声明的本轮 HTTP 服务发送页面请求，使用独立浏览器上下文。参见[设备预约操作脚本](../../examples/device-reservation/web/tests/booking.yaml)。
- 工程执行目前使用 local 配置。每一项必测检查均绑定提交、验收摘要与配置。构建失败、缺失测试、跳过、超时、服务提前退出、断言失败和清理异常都会阻断交付。V2 不接受全局单栈命令和全局覆盖率覆盖值。
- 暂停请求触发环境释放，继续时在新环境重新验证合并提交。生命周期使用退出栈回收子进程、数据库及目录。Windows 安装 pywin32 时将子进程加入 Job Object，宿主退出时关闭任务组。下次进入同一运行目录时检查租约，只回收带标记且已失去锁的临时目录。

## 当前边界

- 使用本机用户权限执行代码。临时副本、受限参数、环境变量白名单和进程组有助于隔离不同运行，无法提供容器级权限或网络隔离。只在受控环境运行已审查的代码。
- 数据库按运行隔离。同一轮测试和场景共享数据库，测试数据需避免跨场景冲突。独立工作包环境、外部共享资源、缺少受信驱动的移动端或真实外部检查会在预检时显示阻塞原因。参阅[契约中心与跨端联合验收](contracts-and-journeys.md)。
- V2 构建目录用完即回收，归档仍走现有源码交付流程。发布制品收集与签批留在后续交付阶段。

## 本次可复现实验

[完整检查记录](device-reservation-evidence.json)保留两轮运行的检查项、浏览器文本断言、生命周期事件、提交与基线摘要。临时仓库会在验证后移除，提交号仅用于关联本次证据。并发两轮各自独立，使用相同的需求和源码输入。

| 检查 | 实际结果 |
| --- | --- |
| service.build | Python 源码编译通过 |
| service.verify | 读取种子设备，同时提交两次相同时段的预约，恰好一次 201 和一次 409 |
| web.build | Node 构建 TypeScript 网页入口和静态文件 |
| web.test | Node 测试确认构建产物与入口匹配 |
| S-RESERVE | 浏览器发布光谱仪并成功预约 |
| S-CONFLICT | 浏览器发布显微镜，预约成功后再次提交，看到“该时段已被预约” |

负向对照只在本轮独立 QA 输入中将 S-CONFLICT 的最后一条文本预期临时改为 `impossible assertion`。测试驱动返回失败，后续 S-RESERVE 保持未验证状态，工作流进入等待接管，未交付。两轮正向运行和负向运行结束后均复查了端口释放。
