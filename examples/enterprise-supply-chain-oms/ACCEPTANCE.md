# 供应链 OMS 验收

从仓库根目录运行，使用安装了 backend/requirements.txt 的 Python 3.12 环境。本机已有 .local/chat-sandbox/runtime/Scripts/python.exe 可用。模型配置在服务端读取，密钥不得提交。

## 复跑

```powershell
$py = ".local/chat-sandbox/runtime/Scripts/python.exe"
& $py -m backend
```

在另一个终端使用同一个 Python 环境进行真实生成。每轮会消耗模型额度，生成的代码在本机权限下运行。仅使用可信的本地工程和模型配置。

```powershell
python tools/verify_acceptance.py --repeat 2
python tools/verify_acceptance.py --provider PM --provider SECOND --repeat 2 --jobs 2
```

默认读取 PM_BASE_URL、PM_API_KEY、PM_MODEL。第二个兼容服务使用 SECOND_BASE_URL、SECOND_API_KEY、SECOND_MODEL。每个前缀均可选配 _INPUT_PER_MILLION 和 _OUTPUT_PER_MILLION，按每百万输入和输出 token 的单价估算费用。单位由配置决定，未计缓存折扣。未配置价格时只统计服务商返回的用量。并发上限为两轮，默认串行。报告在 .local/acceptance 下的新目录，任一轮未通过时命令退出码非零。保留每轮失败记录，不能用接管后的结果覆盖首次成功率。

只复验已生成的可信候选包时不需要 API 配置。下面的命令在独立临时目录检查包内清单、冻结文件、静态规则、完整 pytest 和 HTTP 冒烟结果，不重走生成和工作包合并。

```powershell
python tools/verify_acceptance.py --recheck path/to/first/candidate.zip path/to/second/candidate.zip
```

## 基准如何固定

- design-spec.md 给出 10 条需求。detailed-design.json 声明路由、数据库、文件清单和 5 个 HTTP 场景。
- acceptance-plan.json 源于已有真实规划的 15 个任务，补齐了跨工作包黑盒测试的前置依赖。基准评测固定此计划。若需重新生成 PM 计划，可另用 run_live_studio_test.py，计划不同的运行不应直接比较。
- acceptance/manifest.json 给出共享接口约定和 13 个必须实际通过的 pytest 节点。验收模板包含 6 份测试文件、公共夹具和应用基座，数据库建表语句来自详细设计。开发模型生成鉴权、仓库商品、库存、订单、审计和 Web 管理台。
- 独立 QA 在生成前提供验收用例。未配置本地验收包的 FastAPI 工程由单独的 QA 模型调用按设计准备测试并在本轮冻结。跨轮需要完全相同的用例时，应使用同一版本的验收包。只有验收摘要相同的轮次才属于同一比较组。
- FastAPI 工作包和集成检查都执行静态规则。代码测试用 coverage.py 的行与分支综合指标，最低 80%，可上调。界面等延迟验证的工作包先校验文件，随后必须通过集成。pytest 结果读取 JUnit，跳过、无测试、失败、缺失必测节点或缺失覆盖率证据均会阻断。集成还要通过完整的设计冒烟场景。
- 测试矩阵中的拒绝分支静态检查用于发现缺漏。固定节点和真实请求提供可执行证据。新增自然语言验收条款时，应在基准中添加对应的可执行用例和节点映射。
- 默认按 Studio 常规执行路径验证。传入 --recovery 可另行启用沙盒的独立模型审查和人工决策流程。技术验收通过只生成候选包，正式发布保留原有审批。
- 联网搜索仅预留 web_search 配置。enabled 固定为 false，mode 可选 auto 或 force，max_keyword 与 limit 可保存 1 到 3。当前不会发送搜索请求。

## 启动候选包

将 candidate.zip 解压到新目录，在该目录中使用已安装依赖的 Python 运行以下命令。示例为本机演示，每次重启更换密钥会使旧令牌失效。可通过 /docs 的注册接口创建本地账号，然后在首页登录。示例允许自行选择注册角色，仅用于隔离的本地验证。

```powershell
$env:APP_SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(48))"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```
