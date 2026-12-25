# WF 契约中心与跨端联合验收

执行范围为单仓工程蓝图 v2。旧单栈仍走原路径。现有 v2 工程未声明契约检查时，原 HTTP 与浏览器场景可以继续执行。工作流画布列出版本、唯一提供方和消费者。报告逐项展示驱动、模式、执行结果与证据。

## 复跑设备预约系统

从仓库根目录运行。验证机器使用 JDK 23、Maven 3.9.9、Spring Boot 3.5.7、MySQL 8.0.39、Redis 8.12.2、Node 22.17 和本机 Chrome。先安装 [PR3 依赖](../../backend/requirements-components.txt)，包括这个环境中的 PostgreSQL 工具链。首次 Maven 构建需要依赖缓存或可用的软件仓库。启动前确保 MySQL、Redis 和 Maven 的可执行文件在 PATH 中，也可在当前进程指定绝对路径。以下示例沿用验证机器上的位置。

```powershell
.local/wf-venv/Scripts/python -m pip install -r backend/requirements-components.txt
$env:STUDIO_JAVA_HOME = "E:/JDK23"
$env:STUDIO_MAVEN = (Resolve-Path .local/toolchains/apache-maven-3.9.9/bin/mvn.cmd).Path
$env:STUDIO_MYSQL = "E:/MySQL/MySQL Server 8.0/bin/mysqld.exe"
$env:STUDIO_REDIS = (Resolve-Path .local/toolchains/redis812/*/redis-server.exe).Path
.local/wf-venv/Scripts/python tools/verify_component_example.py --jvm --output .local/jvm.json
.local/wf-venv/Scripts/python tools/verify_component_example.py --fault field
.local/wf-venv/Scripts/python tools/verify_component_example.py --fault button
.local/wf-venv/Scripts/python tools/verify_component_example.py
.local/wf-venv/Scripts/python -m pytest tests/test_wf_contracts.py -q -rs
```

[Java 工程蓝图](../../examples/engineering-jvm.json)与[原 Python 工程](../../examples/engineering-v2.json)共用浏览器端、种子数据和操作脚本。验证器从 Java 样例优先取文件，未覆盖时回退到原样例。模型响应是预先写好的源码和测试，审查按文件比对。执行器实际创建 Git 工作树、合并源码、初始化数据库、编译、运行测试、启动服务和浏览器。两个故障选项在内存中改变实现，保持 QA 断言不变。它们只在 WF 确实拒绝交付且故障类型符合预期时返回成功。临时运行仓库在复跑结束后移除。

## 契约中心

每个组件通过 `provides` 和 `consumes` 声明契约 ID。蓝图编译阶段检查唯一提供方、未知引用、场景目标与资源归属。基座写入后，Registry 读取声明文件，把内容摘要、版本和依赖关系纳入验收基线。开发与 QA 的上下文包含关联契约全文。超出预算时会要求拆分工作包或提高预算，不会静默截断。当前没有自动重新规划超预算任务。

| kind | 文件和用法 |
| --- | --- |
| openapi | JSON 或 YAML 的路径、方法、响应码和 application/json 请求及响应 schema。支持无环文档内引用与路径参数 |
| event、jsonschema | 以 JSON Schema 校验收到的消息，拒绝远程引用 |
| state | JSON 对象内的 transitions 数组，每项为起始和目标状态组成的二元组 |
| migration | 使用 scaffold 角色和相对路径固定迁移脚本，记录版本与摘要，脚本执行顺序由资源 migrations 数组决定 |

HTTP 步骤使用 `contract` 引用具体契约。需在场景的 `contracts` 数组中声明对应 ID。声明却没有执行校验会阻断验收。报告中可从错误定位版本和依赖方。接口检查覆盖场景实际调用的接口，不推断所有端点或所有历史版本的兼容性。OpenAPI 校验以 JSON Schema 子集为限，未覆盖 multipart、全部格式约束或递归引用。

## 驱动与隔离

- **HTTP** 支持按目标和角色隔离 Cookie、点路径提取字段、变量替换、状态码和响应断言。可直接给步骤数组，或提供带 steps、cleanup 的对象。已提取的变量只在当前场景有效。cleanup 在失败后也执行。
- **浏览器** 每个角色使用独立浏览上下文。操作脚本支持 open、fill、select、click、expect。真实浏览器只向声明的本次 HTTP 服务发送页面请求。验证两个角色的页面行为不等于验证鉴权策略。
- **事件与模拟回调** [联合验收脚本](../../examples/device-reservation-jvm/service/joint.json)展示 Redis 订阅、消息等待、状态转换、重复和乱序投递。clock 只在 mock 模式前进，通过 X-WF-Time 请求头向支持测试时钟的本地服务注入时间，不改主机时钟。过期事件须无业务效果。
- **设备和外部服务** 由管理员注册本机受信驱动，环境变量命名为 STUDIO_DEVICE_LOCAL_DRIVER 或 STUDIO_EXTERNAL_TEST_DRIVER、STUDIO_EXTERNAL_LIVE_DRIVER 等。驱动只接收一个 JSON 文件路径，包含 check、steps、targets。最后一行输出 JSON，须提供相同的 check_id、mode、passed=true、非空 evidence，以及声明过的契约 ID 数组 contracts。项目不能自带执行命令。未注册时预检阻塞。当前只实测本地浏览器、HTTP、Redis 与模拟回调，未接入真机、商户或第三方测试系统。
- **服务和资源** JVM 用配置的 JDK 启动 target 下唯一的应用 JAR。MySQL 通过 --no-defaults 在临时目录离线初始化，启动时锁定 root、建立独立业务账号及仅有 SHUTDOWN 权限的关停账号。Redis 独立实例使用临时口令。服务均监听回环地址，地址与资源按运行分配。服务端不得把测试口令写入日志。脚本在本机用户权限下执行，仍需使用可信工程。
- **隔离范围** 单轮内数据库共享。样例使用不同记录且不依赖其他场景创建的数据，场景之间不会自动还原整个数据库。事件验收覆盖重复、旧版本和过期投递，未验证数据库提交与 Redis 发布之间发生进程崩溃的情况。

## 运行证据

[联合验收记录](joint-acceptance-evidence.json)包含两种技术栈、两项故障注入、版本与消费者、实际检查结果和资源释放状态。用例没有发起对外支付或调用真实商户。
