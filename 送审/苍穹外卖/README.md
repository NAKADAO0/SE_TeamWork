# 苍穹外卖是怎样由 SE Studio 工作流生成的

**本仓库 `NAKADAO0/SE_TeamWork` 实现了 SE Studio 工作流，[NAKADAO0/sky-takeout](https://github.com/NAKADAO0/sky-takeout) 保存这套工作流生成和迭代的苍穹外卖项目。** 团队提交需求和规则、决定关键业务问题并参与复核。Studio 组织讨论、生成项目文档和任务计划，调度各个工作包开发、检查、合并，最后记录验收对应的 Git 提交。

[五次运行的原始字段摘录](./workflow-runs.json) · [82 条工作包验证记录](./verified-workstreams.csv) · [交付文件清单](https://github.com/NAKADAO0/sky-takeout/blob/main/PROVENANCE.json) · [本地核对脚本](../../tools/verify_sky_takeout.py)

## 从一次运行找到交付的源码

| 版本 | Studio 运行 | 执行计划 | 验收提交 | 工作包验证记录 |
| --- | --- | --- | --- | ---: |
| [V1.0](https://github.com/NAKADAO0/sky-takeout/tree/v1.0) | `RUN-dee4024f8c5c` | `EXE-f721ac6226c9` | [`2d41ad1`](https://github.com/NAKADAO0/sky-takeout/commit/2d41ad1cbd161e51b445e07ac23aefc24915baac) | 52 |
| [V1.1](https://github.com/NAKADAO0/sky-takeout/tree/v1.1) | `RUN-c2d5df80af39` | `EXE-daeba1e7580a` | [`6704f35`](https://github.com/NAKADAO0/sky-takeout/commit/6704f3570c85a308137b31f8a714a58c80ac060e) | 3 |
| [V1.2](https://github.com/NAKADAO0/sky-takeout/tree/v1.2) | `RUN-42830cad4578` | `EXE-a027869e0726` | [`57f01eb`](https://github.com/NAKADAO0/sky-takeout/commit/57f01ebf7b66a5634dfc0e0a47603e5514d8b058) | 11 |
| [V1.3](https://github.com/NAKADAO0/sky-takeout/tree/v1.3) | `RUN-8a2d819e9937` | `EXE-325d85de0f28` | [`fa9621f`](https://github.com/NAKADAO0/sky-takeout/commit/fa9621f2a8734e614723e3fc13bc4a2984a1e727) | 13 |
| [V1.3.1](https://github.com/NAKADAO0/sky-takeout/tree/v1.3.1) | `RUN-9910e5a09283` | `EXE-ec8af708157a` | [`b51fe32`](https://github.com/NAKADAO0/sky-takeout/commit/b51fe329f5cd0cfd8d822de6a2f9ab369f835eb2) | 3 |

表中最后一列统计每次运行写入的 `recovery.verified` 事件。同一个工作包修改后可以再次提交，沿用上版成果的包则无需重新提交。项目还保留了基础工程、合并、补测和修订等其他提交。

## 以 V1.1 首页改版为例

1. **找到任务。** 在[运行记录](./workflow-runs.json)里搜 `RUN-c2d5df80af39`。这次从 V1.0 的 `2d41ad1` 继续开发，计划 `PLAN-f4f66c8f26f0` 把前端任务 `T-MSG-VII` 分给 WP6。WP1 至 WP5 沿用上一版成果。
2. **找到生成和检查记录。** WP6 进入代码生成节点的事件号是 `37193`、`37500`、`38085`。在[工作包验证记录](./verified-workstreams.csv)里搜 `76ed095`，审查事件 `38120` 和验证事件 `38125` 对应同一个修订值。
3. **打开真正的代码改动。** 点击 [`76ed095`](https://github.com/NAKADAO0/sky-takeout/commit/76ed0954f25f00824718ed87e5d2d430dbe8589a)，可以看到三个前端文件。提交标题中的 `Verified workstream WP6` 和方括号里的修订值由 [Studio 的提交函数](../../backend/studio/recovery.py#L447-L461)写入。
4. **核对最终版本。** [`74e8fcd`](https://github.com/NAKADAO0/sky-takeout/commit/74e8fcd3af037accc451215ac5790ef542222c7d) 合并了这个工作包。WP7 和 WP8 完成检查后，集成事件 `39219` 记录验收通过，提交为 [`6704f35`](https://github.com/NAKADAO0/sky-takeout/commit/6704f3570c85a308137b31f8a714a58c80ac060e)，与 `v1.1` 标签一致。

## 工作流在哪些地方留下记录

| Studio 实现 | 对应的公开记录 |
| --- | --- |
| [L1 调度和合并](../../backend/studio/execution_core.py#L1025-L1044) · [L2 代码生成和检查](../../backend/studio/execution_core.py#L1532-L1544) | `workstreams` 列出工作包和任务，`generator_node` 列出进入生成节点的事件号，包括重试。 |
| [创建独立工作区并合并 Git 分支](../../backend/studio/sandbox.py#L560-L596) | `merged_commits` 对应每个包最终的合并提交。验收时沿用的工作包见 `reused`。 |
| [收集工作包提交](../../backend/studio/recovery.py#L532-L546) · [记录最终验收](../../backend/studio/execution_core.py#L2659-L2680) | `report.proofs` 记录各包采用的提交，`report.commit_sha` 是此次验收的项目版本。首版 WP1 和沿用旧成果的包指向本次起点 `base_commit`。 |

这些数据由交付后保存的 Studio 运行记录、执行检查点和事件日志按字段整理。CSV 中的 `review_seq` 是同一工作包、同一修订在验证前最后一次审查的事件号，`verified_seq` 是验证事件号，`rollback` 对应该提交的父提交。代码链接用于查看记录的生成机制。五次运行对应的应用版本以表中的 Git 提交为准。

## 在本地核对

完整克隆两个仓库后，在 SE Studio 仓库根目录执行以下命令。脚本使用 Python 3.11+ 和 Git，只读本地文件，不启动模型或服务。

```bash
python tools/verify_sky_takeout.py ../sky-takeout
```

脚本先对照两个仓库的运行编号、计划、验收结果和最新交付的 31 个文件，再核对五个版本标签、交付文件摘要、工作包提交和合并关系。原始工作区导出包使用 Windows 换行符（CRLF），Git 保存的文本使用 LF。清单分别记录两份摘要，核对时只转换换行符。若下载的是两个主分支 ZIP，可以执行 `python tools/verify_sky_takeout.py ../sky-takeout-main --snapshot`，只核对导出记录与当前文件。

## 从需求追到测试

三份说明书由 SE Studio 从 V1.0 的同一次运行导出。任务计划和验收记录根据这次运行的结构化数据整理。以“确认收货”为例，可以这样查阅。

| 材料 | 在文档中查找 | 要回答的问题 |
| --- | --- | --- |
| [01　需求规格说明书](./01-需求规格说明书.md) | `CUST-09` | 谁可以确认收货，什么状态下可以确认？ |
| [02　概要设计说明书](./02-概要设计说明书.md) | `I4` | 顾客在哪里看到订单进度和可用操作？ |
| [03　详细设计说明书](./03-详细设计说明书.md) | `FLOW-08` | 接口怎样检查订单归属和状态？ |
| [04　任务计划](./04-任务计划.md) | `CUST-09` | 哪些工作包负责开发、测试和验证？ |
| [05　验收记录](./05-验收记录.md) | `CUST-09.1`、`SCEN-02` | 哪个用例检查单条规则，哪个用例跑完整个下单流程？ |

## 预答辩展示的版本

上表的五份材料对应 V1.0 的运行 `RUN-dee4024f8c5c` 和提交 `2d41ad1`。PPT 第 15 页和视频后半段还演示了 V1.1 的店铺搜索与分类筛选，可以对照查看[V1.0 到 V1.1 的代码变化](https://github.com/NAKADAO0/sky-takeout/compare/v1.0...v1.1)。

[案例源码仓库](https://github.com/NAKADAO0/sky-takeout) · [版本记录](https://github.com/NAKADAO0/sky-takeout/tags) · [返回送审目录](../README.md)
