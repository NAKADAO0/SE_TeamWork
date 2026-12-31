# SE Studio 工程笔记

01 至 10 篇是 2026 年 12 月 27 日整理的开发笔记，保留了当时的方案、实验和排障记录。第 11 篇沿着预答辩中的苍穹外卖案例，补充了后续交付与修复过程。

**配合预答辩阅读**　[圆桌如何讨论](./10-圆桌Prompt工程与角色记忆隔离.md) · [SuperAgent 如何处理阻塞](./04-从一错全堵到项目主管SuperAgent.md) · [苍穹外卖实际执行记录](./11-苍穹外卖从圆桌到验收.md)

| 编号 | 笔记 | 要解决的问题 |
| --- | --- | --- |
| 01 | [架构演进与关键决策](./01-架构演进编年史与关键决策.md) | 为什么把编排预览、真实执行和恢复分开？ |
| 02 | [排障实录](./02-踩坑与排障实录.md) | Windows 文件占用、Git 换行和测试误报是怎么查出来的？ |
| 03 | [项目规则与一致性](./03-告别抽卡式评审-规则与一致性思考.md) | 换一台机器或换一个模型，怎样共用同一组验收要求？ |
| 04 | [SuperAgent 与跨包阻塞](./04-从一错全堵到项目主管SuperAgent.md) | 一个工作包报错时，怎样判断哪些包需要等待，哪些还能继续？ |
| 05 | [本地沙箱与安全边界](./05-安全护栏与本地沙箱边界笔记.md) | Git 工作树隔离了什么，哪些操作仍会影响主机？ |
| 06 | [运行数据与实验档案](./06-真实运行数据与实验档案.md) | 哪些指标来自实际运行，哪些仍是待验证的目标？ |
| 07 | [契约冲突与仲裁](./07-契约冲突仲裁与经典边界案例.md) | 同一个请求应该返回 400 还是 409？如何找到互相矛盾的断言？ |
| 08 | [代码审查缓存](./08-审查分片缓存键设计与保守失效策略.md) | 只改一个文件，哪些旧审查结论还能用？ |
| 09 | [Git 交付与发布校验](./09-Git双轨交付与发布防篡改操作手册.md) | 怎样核对待发布的文件与验收过的提交一致？ |
| 10 | [圆桌讨论与角色记忆](./10-圆桌Prompt工程与角色记忆隔离.md) | 谁先提案、谁来评议，哪些决定需要人来做？ |
| 11 | [苍穹外卖从圆桌到验收](./11-苍穹外卖从圆桌到验收.md) | 从确认收货接口、支付时限报错，看到门店并发启停的修复。 |

## 代码与实验依据

- 项目规范与规则：[policy.py](../../backend/studio/codegen/policy.py) · [scenario-input.md](../../docs/contracts/scenario-input.md)
- 真实执行引擎：[langgraph-execution-engine.md](../../docs/architecture/langgraph-execution-engine.md)
- 多组件运行时：[component-runtime.md](../../docs/architecture/component-runtime.md)
- 交付与可观测性：[release-and-observability.md](../../docs/architecture/release-and-observability.md)
- 沙箱护栏：[sandbox-guardrails.md](../../docs/security/sandbox-guardrails.md)
- SuperAgent 升级计划：[super-agent-upgrade-plan.md](../../docs/super-agent-upgrade-plan.md)
- 编排验收记录：[编排验收记录.md](../../docs/编排验收记录.md)

[返回送审目录](../README.md) · [苍穹外卖案例仓库](https://github.com/NAKADAO0/sky-takeout)
