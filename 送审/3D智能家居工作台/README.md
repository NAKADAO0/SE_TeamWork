# 3D 智能家居工作台

[项目源码](https://github.com/NAKADAO0/smart-home-3d) · [本地试用](https://github.com/NAKADAO0/smart-home-3d#本地试用) · [页面截图](https://github.com/NAKADAO0/smart-home-3d#三步看效果) · [版本差异](https://github.com/NAKADAO0/smart-home-3d/compare/v1.0...v1.1) · [返回送审目录](../README.md)

把客厅里的沙发往前挪一点，切到俯视图看过道还够不够宽。再选「观影」，看看灯光效果。保存方案后，关掉服务再启动，还能加载之前的布置。这是第十二组用 **SE Studio 多智能体工作流** 开发的第二个送审案例，设备状态在网页中模拟。

[![V1.1 的客厅编辑界面](https://raw.githubusercontent.com/NAKADAO0/smart-home-3d/main/docs/screens/living-room.png)](https://github.com/NAKADAO0/smart-home-3d/blob/main/docs/screens/living-room.png)

## 从需求到工作包

项目最初有六项需求，涵盖空间漫游、家具编辑、环境调节、设备联动、方案持久化和技术栈约束。两次运行使用 `se-project-rules/2.0` 规则，Studio 记录的规则来源为 `auto`。首版把 15 项任务编排到 8 个工作包里。下表的任务号省略了 `T-MSG-` 前缀。

| 工作包 | 任务号 | 要做的事 |
| --- | --- | --- |
| WP1 | 01 | 声明运行依赖，建立应用入口 |
| WP2 | 02、07、10 | 提供 FastAPI 服务和方案接口，检查访问权限与 SQLite 事务 |
| WP3 | 03、11 | 渲染客厅和卧室，控制视角，验证浏览器中的实际画面 |
| WP4 | 04、12 | 添加、拖动、旋转和删除家具，检查画面是否跟着变化 |
| WP5 | 05、06、13 | 调整配色与光照，模拟灯光、空调和窗帘的场景联动 |
| WP6 | 08、14 | 保存、加载和管理多个方案，检查重启后能否恢复 |
| WP7 | 09 | 检查页面、接口与静态资源能否访问 |
| WP8 | 15 | 集成前后端，核对整体验收结果 |

例如，任务 08 要让用户能保存当前房间。它需要任务 03 提供房间和家具的状态，也要等任务 07 的方案接口可用。任务 14 会再验证重启后能否拿回方案。可对照[方案操作](https://github.com/NAKADAO0/smart-home-3d/blob/v1.1/static/js/plans.js)、[后端接口](https://github.com/NAKADAO0/smart-home-3d/blob/v1.1/app/routes/plans.py)和[恢复测试](https://github.com/NAKADAO0/smart-home-3d/blob/v1.1/tests/smoke/test_r5_plan_recovery.py)。

## 一次改动怎么进到成品里

V1.1 的改版范围是 5 项实现任务、8 个文件。WP1 沿用原成果，WP2 至 WP6 修改代码，WP7、WP8 复验。方案里另有 9 项回归任务，不能把整份计划的 15 项都算成重新开发。[查看本次迭代范围](./workflow-runs.json#L764)

以三维视口 `static/js/viewport.js` 为例，沿着运行 `RUN-0d10eaae2d0c` 可以查到以下记录。

| 步骤 | 在哪里看 |
| --- | --- |
| 生成 | [WP3 的生成节点](./workflow-runs.json#L595-L608)记录事件 `43295`，随后登记模型事件 `43298`。 |
| 写入 | [文件记录](./file-writes.csv#L80)中，事件 `43300` 写入视口代码，来源为 `patch`。 |
| 检查 | [工作包记录](./verified-workstreams.csv#L52)中，审查 `43337`、验证 `43416` 对应同一修订和 [`aaed60c`](https://github.com/NAKADAO0/smart-home-3d/commit/aaed60ccdf0f18d56cfcaf6bc0fafaef16dc0320)。 |
| 合并 | [`eabd4d9`](https://github.com/NAKADAO0/smart-home-3d/commit/eabd4d9f9923b9f713d522fd0a13d61eab3df8f0)合并 WP3，文件合入事件 `43430` 记录主线修改前后的文件摘要。 |
| 验收 | 后续工作包完成后，集成事件 `45896` 记录通过，代码为 [`bdb4706`](https://github.com/NAKADAO0/smart-home-3d/commit/bdb4706e29c440a240b5f32f51b0fbe8f0b1ecaf)。 |

## 两次交付

| 产品版本 | 运行编号 | 计划编号 | 验收提交 | 测试通过 | 后端综合覆盖率 |
| --- | --- | --- | --- | ---: | ---: |
| V1.0 | `RUN-6fdb5f91a25d` | `PLAN-c0aa6c019221` | [`9bfac3d`](https://github.com/NAKADAO0/smart-home-3d/commit/9bfac3d9506e99c2f0d1cdea211ccf8dec36a0db) | 70 | 83.54% |
| V1.1 | `RUN-0d10eaae2d0c` | `PLAN-de82707827fc` | [`bdb4706`](https://github.com/NAKADAO0/smart-home-3d/commit/bdb4706e29c440a240b5f32f51b0fbe8f0b1ecaf) | 70 | 83.58% |

每版均通过 14 个冒烟场景和 44 条验收条件。视觉检查在 1366 × 850 与 390 × 844 两种浏览器视口中都记录了 WebGL 渲染。产品版本采用需求中的 V1.0 和 V1.1，两次交付在 Studio 内的项目运行序号分别为 5 和 7。

两次运行共登记 56 条工作包验证提交，46 条有文件变化，10 条保留了验证结果且文件树未变。82 条文件合入记录包含同一文件的多次修改。V1.1 的 8 个合入文件中，5 个来源标记为 `patch`，3 个为 `debug_agent`。

团队提出需求并参与确认和复核。V1.1 前期部分返修通过本地辅助脚本调用 Studio 迭代模块，后续通过 Studio 接口继续。公开记录按工作包和文件摘录，模型事件没有用量数值。项目首页的本地启动器与截图在送审整理时附加，原始应用代码可按标签查看。

## 在本地核对

将 [SE_TeamWork](https://github.com/NAKADAO0/SE_TeamWork) 和 [smart-home-3d](https://github.com/NAKADAO0/smart-home-3d) 完整克隆到同一目录，在平台仓库根目录执行下列命令。需要 Python 3.11+ 和 Git。

```sh
python tools/verify_smart_home.py ../smart-home-3d
```

[核对脚本](../../tools/verify_smart_home.py)读取[运行与验收记录](./workflow-runs.json)、[工作包验证记录](./verified-workstreams.csv)、[文件写入与合并记录](./file-writes.csv)及应用的[交付清单](https://github.com/NAKADAO0/smart-home-3d/blob/main/PROVENANCE.json)。它将实际的 Git 文件变化、契约摘要和父提交按 Studio 的格式重新计算，核对审查修订值、事件顺序和合并关系。若只有两个主分支的 ZIP，可执行 `python tools/verify_smart_home.py ../smart-home-3d-main --snapshot`，只核对导出记录与当前交付文件。

[工作包内部流程](../../backend/studio/execution_core.py#L1532-L1543) · [审查修订值](../../backend/studio/recovery.py#L247-L255) · [验证后提交](../../backend/studio/recovery.py#L447-L460) · [合并与差异计算](../../backend/studio/sandbox.py#L586-L610) · [复跑应用测试](https://github.com/NAKADAO0/smart-home-3d/blob/main/docs/verification.md#复跑测试)
