# 长任务、恢复与回归

## 启用方式

旧项目可以继续提交原执行请求。多组件工程在已确认计划的 `POST /studio/runs/{rid}/orchestration-execute` 请求体或 ExecutionCore 的 options 中传入以下字段。示例中的工作包 ID 对应 tools/verify_component_example.py 编译的 Python 样例。

```json
{
  "milestones": [
    {"id":"api","lanes":["WP10"],"checks":["service.verify"]},
    {"id":"ui","lanes":["WP11","WP20"],"checks":["S-RESERVE","S-CONFLICT"]}
  ],
  "run_budget":{"calls":45,"seconds":1500,"repairs":5}
}
```

- 第 0 层契约和独立 QA 在开发前冻结。每个非基座工作包必须出现一次，依赖不得跨越到未来里程碑。里程碑按业务可运行切片划分，允许一个切片涉及多端。计划需预先声明文件归属。当前任务按实际可写文件细化生成，后续任务按依赖延迟调度。
- 中间回归在干净临时目录运行已选检查、前序检查和必需构建依赖，保留完整的契约提供方和消费者。每一轮独立准备和释放资源。中间摘要与最终验收摘要分离，最终交付仍使用完整必选集合。回归记录在 execution.regressions，失败保留 report 和 milestone.checked 事件。
- 预算是每次启动或继续执行的额度。calls 统计执行图中的模型请求，seconds 在节点和模型调用边界检查，repairs 统计反思重试、QA 返工和里程碑修复节点。在途调用和进程仍受各自超时控制。规划调用单列。达到限制后状态为 paused，budget_stop 记录原因和用量。继续执行可调整额度。重试会沿用冻结的任务、流程和项目规则，核对输入摘要、主分支、冻结文件，重新预检依赖。已完成的里程碑和已合并的工作包从检查点恢复。
- 里程碑执行启用 recovery 并显式设置 repairs 后，已定位的实现错误可以提出限定组件范围的补丁，必须经过独立审查并重新回归。环境问题由资源管理器在下一轮重新探测。契约冲突和测试歧义分别记录 design 或 qa，需要对应角色复核。禁止开发者直接更改冻结验收。无法确定的失败需要人工诊断。
- 变更从文件归属出发，经任务后继、接口消费者、共享迁移资源和构建依赖传播。归属未知时按全量影响估计，不授权未知路径写入。既有实现迭代只改指定文件，回归工作包只读。

## 新接口提案

本机已签署检查点的多组件工程可向 `POST /runs/{rid}/contract-proposals` 发送以下 JSON，路径相对 iteration_router 挂载点。

```json
{
  "change":"新增查询接口",
  "contract":"availability",
  "additions":{"/summary":{"get":{"responses":{"204":{"description":"No content"}}}}}
}
```

预览返回父提交、影响任务、供需方、下一版本、合并后的契约内容与摘要。将响应的 digest 作为 confirm_digest 加回同一请求才会创建子版本。父提交、原计划、契约或提案变更均需要重新确认。只支持已有 OpenAPI 文档新增路径，沿用既有实现文件和独立验收。新增测试场景、破坏性升级、增删组件仍须重新设计及冻结。旧用例通过不能证明新路径已经被覆盖。

## 真实模型复跑

在工程根目录配置 .env 的 PM_BASE_URL、PM_MODEL、PM_API_KEY，安装项目 Python 依赖、Playwright、可用的 Chrome 或 Edge 及 Node。仅在可信的隔离开发环境运行生成的工程。使用新的输出目录开始一次新规划，同目录用于继续执行。

```powershell
$env:E2E_ALLOW_REAL = "1"
python tools/verify_live_milestones.py .local/live-run --demand examples/reservation-demand.txt
```

验证器向配置的模型提供需求与双端技术约束，经 DetailedDesign、compile_flow、ExecutionCore 执行。模型生成设计、任务拆分、契约、独立 QA 脚本、业务代码并审查。保留 input.json、检查点和 evidence.json，核对最终提交与必选证据后生成本地 source.zip 并逐文件核对。它直接走核心链路，未模拟前端需求圆桌、人工签字和远程发布。

## 本轮交付复核

[真实执行记录](long-run-evidence.json)保留了成功交付这次运行的规划用量、执行用量、接管记录、已解决缺陷、两轮验收以及压缩包复验。此前一次独立试跑将场景生成成 Python 测试，未通过审查，不计入这份用量。第二次从需求重新规划，模型前两次返回未通过结构校验，第三次通过。服务端和网页端都经过接管批注，三个网页局部补丁由模型生成、经接管入口应用、再独立审查。没有人工放行未通过的检查。

交付提交为 `337ad7c9c937e2822dd329ef0fe93332bf91fea6`。中间运行服务端构建和 9 步 HTTP 链路，最终重新构建两个组件，依次运行 HTTP 和浏览器场景。累计场景按首次引入的里程碑排序，同一轮共享数据库。验收使用不同设备，HTTP 脚本依赖初始列表为空。没有验证任意交换场景顺序。

在新目录从 ZIP 构建并启动双端后，通过网页代理同时为相同设备、相同起止时刻提交两次预约，分别获得 201、409，复查只有成功者的 1 条记录。浏览器分别点击登记设备、提交预约，每次只发出一次 POST。此样例按起止时刻完全相同判重，未验证部分重叠时段。仅供本地演示，无登录和生产权限控制。
