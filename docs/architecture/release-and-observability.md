# PR6 交付清单、可观测性与链路精简

PR6 已在本地完成实现并验证，涵盖 `release-manifest.json` 规范、防篡改审批绑定、纯源码交付与平台侧打包清单、四态验收与需求下钻可观测性，以及面向真实执行体验的 4 项链路精简改进。

## 1. `release-manifest.json` 与审批防篡改

多组件与单栈交付均统一返回交付清单摘要：

- **核心绑定字段**：`version`、`kind`、`delivery_mode`（`source_only` / `artifacts`）、`commit`、`profile`、`environment_mode`、`files`、`components`、`artifacts`、`platform_packaging_required`、`acceptance_digest`、`checks`、`verification_summary`、`contracts`、`migrations`（含 `resource`、`order`、`version`、`path`、`sha256`）、`configuration_example`、`startup`、`build_order`、`rollback`、`manifest_digest`。
- **纯源码交付与平台侧打包标注**：`blueprint.py` 的 `Engineering` 支持 `delivery_mode`、`Component` 支持 `delivery` 与 `packaging_note`。当组件适配器属于 `android.gradle`、`desktop.windows`、`client.miniapp` 且为纯源码模式时，自动列入顶层 `platform_packaging_required` 并附平台打包说明。
- **审批失效机制**：`approved_commit(review, commit, release_digest, manifest_digest)` 同时校验提交号、候选包 SHA-256 与交付清单摘要。替换包内任何文件、或变更环境模式 / 迁移摘要 / 验收摘要，均会导致 `verify_package_bytes()` 拒绝且旧审批失效（正式下载渠道返回 `409`）。
- **新增接口**：
  - `GET /studio/runs/{rid}/release/manifest`：返回完整 `release-manifest.json`。
  - `POST /studio/runs/{rid}/release/rebuild-verify`：在干净临时目录从候选包复建并复验全部必选检查，写入 `release.verified` 事件。
  - `POST /studio/runs/{rid}/release/approve`：单期交付一键审批放行（绑定 `commit_sha`、`release_digest`、`manifest_digest`，复用匹配的干净目录复验凭证，并自动补签 `architecture_checkpoint`）。
- **Git 发布绑定**：`workspace_git.py` 的发布记录与 GitHub PR 描述自动附带 `release_digest`、`manifest_digest`、`delivery_mode` 及 `platform_packaging_required`。

## 2. 可观测性与需求下钻追溯

新增 `backend/studio/observability.py` 并在 `ExecutionCore.read()`、`GET /git-delivery` 及前端工作台统一展示：

- **四态验收总览**：明确区分 `build_passed`（构建）、`mock_integration_passed`（模拟/本地联调）、`live_integration_passed`（真实联调，`None` 表示未配置）、`awaiting_human_approval` / `published`（等待人工审批 / 已正式放行）。
- **分类指标**：分别统计 `platform_failures`、`model_failures`、`human_interventions`、`human_edits`、`retries`、`check_duration_seconds`、`total_duration_seconds`、`model_calls`、`prompt_tokens`、`completion_tokens`、`total_tokens` 以及可选的 `estimated_cost_usd`（按 `STUDIO_INPUT_COST_PER_1M` / `STUDIO_OUTPUT_COST_PER_1M` 计算，未配置时为 `null` 并标明 `tokens_only`）。
- **需求下钻树**：`需求 → 工作包（含重试/接管次数） → 场景（驱动/模式/状态/耗时） → 证据 → 修复与命中规则记录（rule_ids）`。
- **事件时间戳迁移**：`execution_events` 表无损增加 `created_at` 列（老库自动 `ALTER TABLE` 兼容）。

## 3. 降低人工接管与 4 项链路精简改进

- **规则锚定与去左右互搏（`recovery.py`）**：区分静态硬风险（`policy.tier` 或批量删除 SQL/命令）与模型主观 `risk="high"`；启用 `milestones` 或 `engineering_v2 + recovery` 时，无静态危险的 `DEV` 缺陷自动返工重试（单栈旧项目仍保持 `high_risk -> 人工复核`）；注入 `prior_review_summary`（排除出 `review_key` 哈希以防 reroll）；审查与补丁 Prompt 要求引用 `rule_ids`、以冻结验收场景为唯一事实依据、严禁要求回退需求/设计流程；`approve_patch` 附带冻结场景与规则上下文减少误拒。
- **链路精简 ①**：单期交付将 `checkpoint` 与最终审批合二为一（主按钮「一键审批放行」），保留「签署检查点」供多期迭代固化基线，全量 `AI_Review` 降为可选加强项；发起增量迭代时自动复用已审批提交作为基线。
- **链路精简 ②**：末期里程碑直达 `integration`（不重复跑末期 `regression`）；`execution-review` 与 `release/approve` 对同 `commit_sha + candidate_sha256 + manifest_digest` 复用已有的 `release.verified` 记录，不再重复 `rebuild()`。
- **链路精简 ③**：多组件纯冻结验证工作包（`changes=[]`、`allowed_files=[]`、无静态危险）仅记录确定性 `review` 证据，跳过空 Diff 大模型调用。
- **链路精简 ④**：清晰区分生成项目发布（「绑定项目 Git 仓库 / 推送当前项目到 Git」）与 Studio 本仓库自迭代（「Studio 自迭代（开发者）」并在 `git-delivery.html` 顶部注明范围）。

## 4. 设备预约系统真实大模型端到端对比（PR5 → PR6）

基于 `examples/reservation-demand.txt` 与 `mimo-v2.6-flash` 执行完整端到端验证，脱敏证据归档在 [device-reservation-pr6-evidence.json](device-reservation-pr6-evidence.json)（保留原 [long-run-evidence.json](long-run-evidence.json) 供对比）：

| 指标 | PR5 (`long-run-evidence.json`) | PR6 (`device-reservation-pr6-evidence.json`) | 变化 |
| --- | --- | --- | --- |
| 交付提交 | `337ad7c9c9...` | `dac7e03280...` | 完成 |
| 规划尝试次数 | 3 次 | 1 次 | -67% |
| 人工接管次数 | 6 次（含 3 次人工改码） | 1 次（0 次人工改码） | -83% |
| 泳道失败记录 | 5 条 | 1 条（已解决） | -80% |
| 模型调用 / Token | 32 次 / 288,606 | 30 次 / 234,609 | Token -19% |
| 平台失败 | 未单独统计 | 0 | 清零 |
| 里程碑与检查 | 2/2 里程碑，4/4 检查通过 | 2/2 里程碑，4/4 检查通过，`cleanup=true` | 通过 |
| 干净目录复建复验 | 通过 | 通过（`rebuild_commit=51f3346cd1...`） | 通过 |
| 负向篡改校验 | 未纳入证据 | `manifest_rejected=true`, `approval_invalidated=true` | 通过 |
| `source.zip` SHA-256 | `3aba49eac7...` | `95cd86fd59...` | 已绑定 |

试跑过程中额外发现并通用修复的 4 处平台/QA 问题（均已补单测，无业务特判）：

1. `backend/studio/resources.py`：Windows 下 `Lease.stop()` 后等待进程退出并增加 `_safe_rmtree` 重试，修复 `WinError 267` 清理竞争。
2. `backend/studio/qa_checks.py`：给出浏览器平铺 `op` 与 HTTP `assert`/`extract` 字典格式示例，逐条校验结构、拦截 `${var}` 与字面量 `{"field":...,"value":...}`，并明确共享数据库禁断言自增 ID 及列表每条独立子元素渲染。
3. `backend/studio/contracts/__init__.py`：`400`/`422` 负向输入校验测试允许发送非法请求体，仍严格校验响应状态码与响应体 schema。
4. `backend/studio/journeys.py` & `backend/studio/release.py`：断言路径缺失时输出字段与实际响应 keys；Windows `core.autocrlf` 下比对 Git 规范 blob 哈希避免误报工作区不一致（包内校验仍逐字节防篡改）。

## 5. 仍需平台或外部环境提供的边界

- 真机客户端打包（Android keystore、小程序开发者工具与 AppID、Windows 代码签名）与真实外部商户/支付联调仍需在对应平台环境单独取证。
- 示例设备预约系统仅供本地演示，无生产级登录鉴权与公网部署隔离。
