# SuperAgent 设计与分阶段实施方案

> 状态：设计提案，尚未实施。适用项目为 SE_TeamWork-main。以下新增模块、事件、配置和耗时均为拟议方案。复用现有 Python 3.11+、LangGraph、SQLite、Git worktree 和 Studio 前端。

**目标**　在不降低冻结验收标准的前提下，减少重复审查和无效修复，让开发 Agent 在受限环境中完成实现与自测，让调度器依据全局证据协调跨泳道问题。首批试点为启用 recovery、具有冻结基线的 FastAPI 项目。其他技术栈沿用原流程。

**实施顺序**　P0 审查提速 → P1 冲突仲裁 → P2 运行护栏 → P3 自主开发 → P4 全局监督 → P4.5 全局集成自愈 → P5 双项目完整交付验收 → 旧执行器退役复验（第 4 节）。P0 先建立测量基线，P5 复用同一套统计。每个阶段独立提交、验证和关闭。首个可交付版本止于 P0。

## 1. 现状与设计依据

苍穹外卖样本 `RUN-8279f8cafb7c` 的本地 execution_events 快照有 255 条 model.usage、86 条 debug_agent.done、78 条 recovery.debug_agent、39 条 recovery.review 和 25 条 hitl.paused。WP2 的 17 条八分片审查中有 6 条整轮复用，另 11 轮对应 88 个待审分片。两类 Debug 事件可能描述同一次修复，不能相加。事件数不能直接换算成模型请求数、人工操作次数或净运行时长。

原始运行报告还记录了单轮 64k 输出上限、900 秒超时、一次八分片审查约 10～15 分钟及 Claude CLI 长时间无进展。以上是历史观察，需用 P0 计时复测。小改复验 1～2 分钟、同类项目执行 30～60 分钟均为挑战目标。

| 现有入口 | 已有能力及限制 | 改造位置 |
|---|---|---|
| [execution_core.py](../backend/studio/execution_core.py) 的 _graph、_route、_merge | L1 按依赖、里程碑和 parallelism 派发，支持 lane_config，图配置 max_concurrency 为 4 | 保留 Send 和检查点，在派发前过滤已裁决的等待项 |
| 同文件 _worker_graph、_generate、_gate | L2 经上下文、生成、门禁和反馈，_generate 还有 qa_retry 与 run_route 分支 | 只替换 _generate_files 调用点，保留前置逻辑与门禁 |
| [recovery.py](../backend/studio/recovery.py) 的 review、schedule、record | 每 16000 字符切片，整轮缓存，串行调用。等待审批的泳道会保留文件占用。record 同事务写恢复日志和事件 | 分片复用、冲突记录、恢复后去重 |
| [acceptance.py](../backend/studio/acceptance.py) 的 freeze、inspect_files、assess、valid_evidence | 冻结策略、测试命令、覆盖率与验收摘要 | 绑定执行版本，拒绝旧证据 |
| [debug_agent.py](../backend/studio/debug_agent.py) 与 [providers.py](../backend/app/planner/providers.py) | 部分 CLI 使用固定超时。full_authority() 会跳过一层越界回滚检查，默认修复轮数为 6，环境可覆盖 | 统一进程监管和文件导入边界，不能依赖提示词 |
| [execution_api.py](../backend/studio/execution_api.py) 与 [main.js](../frontend/src/chat/main.js) | 真实执行、人工接管和事件展示 | 增量展示冲突证据、运行预算、监督建议 |

相关约束见[执行引擎](architecture/langgraph-execution-engine.md)、[接口契约](contracts/execution-to-ui-api.md)、[沙箱护栏](security/sandbox-guardrails.md)和 [OMS 验收说明](../examples/enterprise-supply-chain-oms/ACCEPTANCE.md)。

## 2. 目标架构与权限

```mermaid
flowchart TD
    A[确认计划与冻结验收] --> B{契约预检}
    B -->|通过| C[L1 dispatch 与 schedule]
    B -->|明确冲突| H[人工仲裁]
    C --> D[L2 context 与 generator]
    D --> E[传统生成器或受限 CLI Worker]
    E --> F[候选改动导入与独立门禁]
    F -->|通过| G[merge 与回归、集成验收]
    F -->|可修复| D
    F -->|冲突或超预算| H
    F -.失败证据.-> S[Supervisor 汇总与建议]
    S -.受限建议.-> C
    H -->|同版本复验| C
    H -->|批准修改基线| A
    G -->|集成失败| R{故障分类与预算检查}
    R -->|可定位的跨模块缺陷| T[隔离修复与受影响模块回归]
    T -->|独立审查通过后合并| G
    R -->|冲突或耗尽| H
    G -->|全量通过| I[候选包冷启动复验与当前提交人工审批]
```

图示为职责关系。L2 内部重试仍走原图反馈边。Supervisor 只读全局快照，不能写代码、直接派发、修改 DAG、批准风险或宣布测试通过。Worker 和 Debug Agent 只能提交允许路径内的业务改动。独立审查只给出证据，门禁由引擎执行。项目负责人确认任何基线变更。

**不可破坏的约束**

- 保留 REQ、API、DDL、冻结测试、冒烟场景、静态检查、项目规定的 ruff / pytest、覆盖率和高风险审批。FastAPI 最终验收使用冻结的全量命令，覆盖率按项目策略下限执行。局部自测结果不能替代验收证据。
- 审查缓存、审批、验证提交分别管理。哪怕所有分片命中，也要重算风险、生成当前 revision 的审查记录并重新验证当前提交。
- 新功能默认关闭。启动时解析服务端开关，将有效配置固化进运行 options。泳道只能收紧服务端权限和预算。旧检查点缺字段时走旧路径。不能通过切换开关消除待审批事项。
- 新增事件只存摘要、标识、耗时、哈希和脱敏错误。禁止记录密钥、完整环境、原始 CLI 输出。可恢复的裁决用 recovery.record，普通运行指标用 core.emit，避免重复计数。

## 3. 分阶段开发清单

完整路径相对仓库根目录。仅列文件名的后端模块均位于 backend/studio/。每个勾选项以对应测试先失败、实现后通过为完成条件。下列新测试文件随阶段新增。每阶段结束时运行列出的命令，检查 git diff，再单独提交该阶段的代码、测试和接口说明。

### P0　先计时，再拆分缓存与并发

**修改**　backend/studio/recovery.py、execution_core.py。**新增**　backend/studio/review_cache.py、tests/test_review_cache.py。建议拆成计时、串行缓存、并发三个提交。

- [ ] 在 review 入口、review_chunk 前后和汇总处记录 review.metrics。字段包括 run_id、lane、revision、attempt_id、total、hits、misses、queue_ms、wall_ms、failed。用单调时钟计算耗时，异常路径也要记账。先关闭优化，固定样本跑一遍。
- [ ] 提取分片请求构造器，先在单线程下接入缓存。保留原 revision 和 review_key 供整轮审计，新增独立的 chunk_key。旧 review-v5 记录缺少新键时按未命中处理。
- [ ] 初版沿用 recovery_log 的成功写入事务，在 reviews 每项保存 chunk_key、来源 seq 和分片位置。一次读取本 run、本泳道历史并建索引。只复用结构校验通过的正常低风险通过项，拒绝项、高风险、异常及不完整记录重新审。分片复用不能填充整轮 reused_from。
- [ ] 使用进程共享的有界线程池，默认最多 3 个审查请求，首版上限 4。检查 Provider 是否可并发，不能确认时串行。线程只负责调用和收集用量，主线程按原 index 校验、汇总、落库。单片失败不得部分放行。多进程部署需另行分配总额度。
- [ ] 每次重新执行静态风险扫描、空变更分支和审批检查。验证 _gate 中普通重试与 Debug 分支都不会把纯审批等待当成代码错误。

**缓存接口草案**　以实际发给模型的完整结构化载荷为基础，采用现有 recovery.digest。运行标识放在索引范围内。

```python
def chunk_key(payload, *, reviewer, prompt, acceptance_digest, dependency_digest):
    return digest(["review-chunk-v1", reviewer, prompt, acceptance_digest,
                   dependency_digest, payload])
```

payload 包括 contract、change、planned_tests、shared。reviewer 必须能区分提供方和模型版本。dependency_digest 初版使用基座提交、可用签名、当前文件全文和相关依赖文件的内容摘要。共享输入包含 changed_files、目录树、冻结场景等，任一变化可导致整批失效。保留这种保守行为。对同文件跨片改动先失效整文件，公共接口或数据模型变化时失效受影响调用方，无法判定影响范围则整泳道重审。不要把包含所有 changes 的 revision 拼入分片键。

**验收**　用 FakeModel 构造 8 个单片文件。冷启动调用 8 次，同一文件集合仅改 1 个独立文件再调用 1 次，原样重跑新增 0 次。改变策略、接口或审查模型后不得误命中。模拟乱序返回、单片异常、两泳道同时启动，确认顺序稳定且峰值不超上限。

```powershell
python -m pytest -q tests/test_review_cache.py tests/test_recovery.py tests/test_review_gates.py
```

**回退**　将拟新增 WF_REVIEW_CONCURRENCY 设为 1 可单独关闭并发。关闭 WF_REVIEW_CHUNK_CACHE 恢复原整轮缓存，保留耗时统计。

### P1　提前识别契约冲突，停止重复修复

**修改**　backend/studio/acceptance.py、execution_core.py、recovery.py、execution_api.py、frontend/src/chat/main.js、docs/contracts/execution-to-ui-api.md。**新增**　backend/studio/arbitration.py、tests/test_arbitration.py。

- [ ] 实现 detect_conflicts(policy, baseline) 返回冲突清单。在 freeze 形成摘要后、首个 Worker 派发前运行。按操作、前置状态、输入条件和期望字段匹配结构化证据。不同业务条件下的 400 与 409 可以同时成立。无法解析的 Python 断言仅标记待核实，不能自动判冲突。
- [ ] 在 _gate 的普通重试及 Debug 调用前统一分类。纯高风险审批直接等待。相同基线、泳道、规则、测试、条件和互斥值构成 conflict_id。连续两个不同 attempt 出现同一冲突时暂停，重复事件不累计，成功或条件变化清零。首轮已有确凿双侧证据时直接暂停。
- [ ] 通过 recovery.record 写 arbitration_open。复用 awaiting_approval 并附 reason_code=contract_conflict。运行中由 schedule 保留文件占用，独立泳道继续。预检阶段尚无工作树时在执行入口返回结构化阻断清单，禁止启动该批次。
- [ ] 在接管卡展示双方原文位置、版本、受影响泳道与可选动作。复验必须校验 checkpoint、acceptance_digest、当前 revision。裁决独立于高风险 decision，增加按 run、conflict_id、基线版本唯一的裁决记录，重复点击只返回已有结果。
- [ ] 误报允许附理由复验。确需变更时提交规则或测试修订，负责人确认后重新 freeze，使用新 run 并关联旧 run。旧记录只读，禁止在原 worktree 修改冻结断言继续放行。

**案例判别**　下例仅表示历史疑似冲突。按 v1.2 的 QA 补充约定，非法跳级、回退或终态再流转要求 400，合法接单与拒单竞争时过期条件更新影响零行要求 409。两者必须分开测试，只有同一前置条件下的互斥要求才触发仲裁。

**示例事件载荷**　以下为历史案例的简化展示，实际记录还需存储证据位置与摘要。

```json
{
  "lane": "WP2",
  "reason_code": "contract_conflict",
  "rule_id": "MERCH-03",
  "test_id": "test_ac_merch_04_3",
  "contract_expected": "400 STATE_INVALID",
  "test_expected": "409",
  "status": "awaiting_approval",
  "actions": ["recheck", "request_baseline_revision"]
}
```

**验收**　构造同条件互斥断言并另测上述不同条件不误报，断言触发后 Debug 调用增量为零，独立泳道仍能合并，依赖泳道等待。补测不同前置条件、重启恢复、重复裁决和过期审批。关闭 WF_CONFLICT_ARBITRATION 后新运行回到原接管路径，已有冲突仍需处理。

```powershell
python -m pytest -q tests/test_arbitration.py tests/test_acceptance_baseline.py tests/test_recovery.py tests/test_execution_projection.py
```

### P2　统一 CLI 进程管理与写入边界

**修改**　backend/app/planner/providers.py、backend/studio/debug_agent.py、sandbox.py、execution_core.py、docs/security/sandbox-guardrails.md。**新增**　backend/app/planner/cli_runner.py、backend/studio/candidate.py、tests/test_cli_runner.py、tests/test_candidate_boundary.py。

- [ ] 新增 run_cli(argv, cwd, limits, on_event, cancel) 接口，返回 exit_code、reason、duration_ms、last_progress_ms 和受限输出。先迁移一个 Claude 调用路径，再迁移 Debug 中直接启动的 CLI。保留各适配器原有解析逻辑、绝对超时和计费错误分类。
- [ ] 持续排空 stdout 和 stderr，分别记录输出、进程树 CPU、子任务状态、候选文件变化。180 秒无有效进展先标记 suspect，再观察 30 秒。活动恢复则撤销。观测不可用时依靠硬超时，不能仅凭静默判死。取消、超时需终止并回收整个进程树，Windows 验证子进程不会残留。
- [ ] 只对可恢复的挂起允许一次重启。确认旧进程已退出并丢弃失败候选，从相同可信提交和任务输入重新开始。billing、权限不足、用户取消、策略违规和审批等待不自动重启。重启计入泳道总预算，进程恢复后不得重置计数。
- [ ] 将写操作放进临时候选目录，使用受限执行环境隔离正式工作树、验收源和宿主凭据。可信侧比较执行前后的内容摘要，包括原本已改、未跟踪、删除、重命名和链接。拒绝越界、链接逃逸和受保护文件改动。仅将校验后的允许文件通过 sandbox.write_files 导入。首版拒绝删除和重命名。
- [ ] 修订 Debug 的 full_authority 分支及对应提示词。冻结模式下任何权限设置均不得修改保护文件，空允许列表不得写入。覆盖运行时修复、泳道修复、合并冲突及集成修复入口。无法提供隔离的写入路径禁用自主写入，转人工接管。

**边界说明**　Git worktree 只提供工作目录隔离。当前项目在本机权限下执行命令，事后 diff 无法限制进程访问宿主。P3 开启前必须验证受限账户或容器仅能写候选目录，冻结输入只读，CLI 仅获得必要配置。无法满足时保留原受控文本生成流程。

**验收**　使用假时钟和本地测试进程模拟静默、持续工作、挂起、子进程残留、取消和计费失败。验证正常等待不被误杀，模拟挂起 210 秒触发清理，最多启动两次。预先修改保护文件后再让 Agent 修改同一文件，必须拒绝导入且原内容保持不变。

```powershell
python -m pytest -q tests/test_cli_runner.py tests/test_candidate_boundary.py tests/test_debug_agent.py tests/test_claude_provider.py tests/test_codex_provider.py tests/test_agy_provider.py
```

**回退**　关闭 WF_CLI_WATCHDOG 可回到固定超时。同步停用依赖它的自主 Worker，冻结文件保护始终生效。

### P3　以单泳道试点自主开发

**修改**　backend/studio/execution_core.py、execution_api.py。**新增**　backend/studio/coding_worker.py、tests/test_coding_worker.py。先接通一个已通过 P2 的 CLI，其他适配器逐个验收。

- [ ] 在 _generate 保留 qa_retry、run_route、constraints 后选择执行器。服务端 WF_SUPER_AGENT_WORKER=1、泳道配置 coding_worker=cli、有效冻结基线、允许业务文件、P2 隔离和监管全部满足才进入新路径。试点只打开 WP2。无开发文件的 QA 泳道和不支持的技术栈继续走原路径。
- [ ] 构造 WorkerRequest，包含 run_id、lane_id、attempt_id、parent、acceptance_digest、任务契约、已合并接口签名、允许和保护路径、局部命令、预算与上轮失败摘要。命令由可信配置选取。每轮只传必要上下文，禁止 Worker 自行扩大允许路径。
- [ ] CLI 在候选目录分文件实现，执行适用的 py_compile、ruff 和对应 pytest。建议每泳道最多 3 轮局部修复、累计 20 分钟，包含重启与工具耗时。引擎统一核算剩余额度，禁止 CLI、Debug 和图重试各自重新获得完整预算。
- [ ] WorkerResult 包含 status、candidate_id、base_commit、changed_paths、checks、usage、error_category。可信侧重新计算变更并核对当前基座，拒绝陈旧候选。导入后映射回原有 error、prompt_preview、model_usage 字段，由 _gate 独立检查。Worker 不提交、不合并、不审批。
- [ ] 首次启动前能力缺失可直接选回 _generate_files，并记录原因。已写入候选后失败时先隔离失败产物。策略违规、预算耗尽和未知副作用必须接管，避免回退后重复执行。重放同一 attempt_id 不得重复导入。

**建议试点配置**　以下为新增选项示意，需在 API 校验和 _route 的 lane_config 合并处共同验证。

```json
{
  "recovery": true,
  "parallelism": 2,
  "lane_config": {
    "WP2": {"coding_worker": "cli", "max_local_repairs": 3, "lane_timeout_s": 1200}
  }
}
```

**验收**　假 CLI 第一次写入语法错误，第二次修复，验证只导入最终候选。假造自测成功但真实测试失败必须被门禁拦截。模拟跨文件大任务，确认 CLI 路径不调用单轮生成器。对照开关关闭时的生成、QA 复验和高风险审批行为。

```powershell
python -m pytest -q tests/test_coding_worker.py tests/test_execution_core.py tests/test_recovery.py tests/test_acceptance_baseline.py
```

**回退**　关闭 WF_SUPER_AGENT_WORKER 或移除指定泳道的 cli 配置。运行中先停止派发并处理未导入候选，在新的安全执行边界恢复传统生成。

### P4　全局监督先观察，再有限参与调度

**修改**　backend/studio/execution_core.py、recovery.py、frontend/src/chat/main.js。**新增**　backend/studio/supervisor.py、tests/test_supervisor.py。

- [x] 在 _merge 收齐当前批次结果后、下一次 _dispatch 前形成只读快照。包括 DAG、里程碑、已合并提交、等待原因、失败指纹、预算、审批状态和当前基线。仅在跨泳道重复失败或预算接近耗尽时生成建议，避免每轮额外调用大模型。
- [x] 实现 propose(snapshot) 返回 action、affected_lanes、owner_lane、evidence_refs、snapshot_digest、reason。先用规则归并同一基座版本、同一接口和同类异常。可选模型负责解释，结构不合法、引文不存在或快照过期时丢弃建议。
- [x] WF_SUPERVISOR_MODE=shadow 仅写 supervisor.proposed，记录建议与实际处理差异。确认无越权后切换 bounded，仅允许对已有 ready 集合排序、合并重复诊断、请求人工接管。暂停必须持久化等待原因并沿用 schedule 的文件占用规则。
- [x] _route 应先处理里程碑、依赖和文件冲突，再应用受限排序，最后按 parallelism 截断。新增等待项后重算 ready 和 waits。全部等待必须进入 human，不能因 ready 为空误入 integration。禁止跳过 regression、QA 或人工审批。
- [x] 以快照摘要和动作生成幂等键，区分 proposed、applied、rejected。恢复时先核对已执行决策。监督器超时或返回非法动作时沿用原调度与预算限制。

**示例**　三条泳道同时报告公共数据库字段缺失。先核对是否引用同一提交和同一接口。若基座任务仍可调度则优先处理它。若基座已合并，则提交一次修订请求，列出受影响泳道，不自动重开已合并任务。修订获批后重建受影响上下文并复验，不相关泳道继续。

**验收**　同一故障只产生一次修订请求。不同提交或不同字段不误归并。影子模式下派发顺序与关闭时一致。重启不重复执行，全部阻塞不进入集成。回退顺序为 bounded → shadow → off，已记录的人工等待保留。

```powershell
python -m pytest -q tests/test_supervisor.py tests/test_recovery.py tests/test_execution_core.py tests/test_execution_projection.py
```

**运行说明**　服务端通过 `WF_SUPERVISOR_MODE` 选择模式，默认 `off`，只作用于启用 recovery 的运行。建议先用 `shadow` 对照原顺序，核对后再以 `bounded` 启动新运行。启动模式是权限上限。旧检查点缺少配置时保持关闭。降级后原接管状态与文件占用继续生效。

- 规则识别带表名的缺失列、缺失表，以及有接口、错误码和字段的结构化异常。提交或冻结摘要缺失、接口归属歧义、审批或计费错误不自动指定提供方。剩余运行预算不超过 20% 时，可建议优先处理直接下游较多的就绪泳道。建议计算超时为 500 毫秒，不调用模型。
- 在“证据与接管 → 全局监督”查看最近 30 条记录。影子建议同时显示原顺序与建议顺序。修订请求通过 `supervisor.applied` 的 `request_revision` 留证，并在受影响泳道保留等待原因。审批和复验仍走原接管流程。冻结输入需要变化时必须创建新版本。
- 运行时异常使用只读分类，合并冲突由 Git 中止合并后转人工。检查点和 SQLite 决策记录共同避免重放重复请求。P4 不执行跨模块修复。

### P4.5　全局集成自愈

**目标**　各泳道已合并但真实业务链路仍失败时，在同一 run 中定位跨模块问题、生成受限补丁、重新验证最终提交。原任务与历史提交保持可追溯，禁止将已合并任务直接改回开发中。

**修改**　backend/studio/execution_core.py 的 _graph、_after_integration、_qa_rework、_integrate，配合 qa_checks.py、recovery.py 和 P2/P3 的候选导入与 Worker。**新增**　backend/studio/integration_repair.py、tests/test_integration_repair.py。建议开关 WF_INTEGRATION_REPAIR 默认关闭，开启前要求 P2 隔离、P3 Worker 与 P4 监督快照可用。

#### 路由与责任边界

| 集成结果 | 唯一处理路径 |
|---|---|
| 当前提交验证通过且无未关闭阻断项 | 沿用 complete，进入交付复验 |
| long_runs.needs_patch 命中 | 保留 milestone_repair 优先级 |
| 测试与契约矛盾、审批等待、环境或计费错误 | 分别转 P1、人工审批或运行故障处理，不派代码修复 |
| 单模块 QA 缺陷 | 沿用 qa_rework 和 qa_checks.repair，共享修复预算 |
| 跨模块或公共基座缺陷，证据充分且范围明确 | 新增 integration_repair 节点，完成后回到 integration |
| 归属不明、范围越界、预算耗尽或修复无进展 | 保留失败证据，进入 human，阻止交付 |

- [ ] **先确定可复现的失败。** 在 _after_integration 中保留原成功和里程碑分支，在普通 QA 分支之前做互斥分类。读取 report.commit_sha、失败节点或场景、期望与实际值、QA 证据和 DAG。相同问题只能由一条修复路径消费。新增节点必须有明确的 integration 和 human 出边。
- [ ] **生成专项任务。** 由 Supervisor 提议责任模块，引擎核对 task.target_files、接口调用关系和下游依赖。记录 repair_id、parent_sha、acceptance_digest、issue_ids、owners、affected_lanes、allowed_files、attempt。可写集合取责任任务文件与 writable(design) 的交集，再扣除冻结基座、测试及其他保护路径，并遵守 iteration 范围。公共基座受保护时转 P1，不能放宽权限。
- [ ] **隔离修复。** 每个 run 同时只运行一个集成修复任务。从失败提交创建临时候选，先复现失败，再由 P3 Worker 提交最小改动。可信侧核对完整 diff 和基线，执行独立审查、静态门禁、原失败用例及所有受影响模块回归。任一步失败不合并。依赖范围无法收窄时执行全量回归。
- [ ] **合并后重新验收。** 合并前复核 HEAD 和验收摘要，已变化则废弃候选、重新诊断。通过后创建独立修复提交，将问题设为 retesting，旧提交的审批与验收证据不得沿用。调用 _integrate 重跑全量测试、覆盖率、所有场景和启动检查。按新报告逐项销账，出现新阻断项继续分流。
- [ ] **限制循环并支持恢复。** 建议同一根因最多 2 次、每个 run 集成代码修复共 3 次，受总时间预算约束。根因指纹包含基线、失败场景、接口与错误类型，不包含不断变化的提交号。连续两次相同失败且未减少阻断项则停止。预算先持久化再启动，重启或切换 QA 路径不得重置。
- [ ] **保存可审计记录。** 用 recovery.record 记录 integration_repair 的计划、执行、拒绝、提交与复验结果。以 run、repair_id、attempt 和阶段去重，提交附 repair_id。若提交后、写回检查点前崩溃，恢复时核对提交和父版本，直接复验已落地补丁，禁止二次合并。

**回归样本**　苍穹外卖模拟下单金额与支付金额不一致，覆盖订单快照、支付幂等及重启一致性。OMS 模拟订单创建后库存与审计记录不一致，核对订单、库存和审计三方证据。仅在独立测试夹具中注入缺陷，正式验收使用原冻结包。两例均要求模块单测先通过、集成先失败、修复后全量通过。另测越界、陈旧候选、重复提交、修复引入新回归、关停后恢复原路由。

```powershell
python -m pytest -q tests/test_integration_repair.py tests/test_qa_incremental.py tests/test_long_runs.py tests/test_execution_core.py tests/test_recovery.py
```

**回退**　停派新修复并隔离未合并候选，关闭开关后新运行沿用原 QA 路由。已有补丁若需撤回，通过独立反向提交并重新全量验收。保留每次失败和人工决定。

### P5　苍穹外卖与 OMS 双项目完整交付验收

**发布目标**　正式批次强制使用第 4 节的 superagent 模式，旧执行器不得参与。苍穹外卖 v1.2 与供应链 OMS 分别达到 100% 完整跑通。两个项目必须各自达标，不能用平均分抵消缺项。建议正式验收窗口为每项目预登记连续 3 次独立全流程冷启动，要求苍穹外卖 3/3、OMS 3/3，合计 6/6。该门槛只描述指定版本和环境的实测结果。

**修改**　tools/verify_acceptance.py，保留原 OMS 参数和默认行为。**新增**　tools/superagent_benchmark.py、tests/test_superagent_benchmark.py、docs/super-agent-benchmark.md。报告工具只读关联运行事件、恢复日志、阶段确认记录、验收报告和交付清单，按 run_id 导出明细。缺失证据标为未验证并阻断通过。

#### P5.1　锁定两套项目清单

| 核对项 | 苍穹外卖 v1.2 | 供应链 OMS |
|---|---|---|
| 权威输入 | [需求](sky-takeout-v1.2/01-requirements_spec.md)、[规则](sky-takeout-v1.2/05-project-rules.structured.json)、[详细设计](sky-takeout-v1.2/07-detailed-design.json)、[QA 补充](sky-takeout-v1.2/qa-interfaces.json) | [规格](../examples/enterprise-supply-chain-oms/design-spec.md)、[计划](../examples/enterprise-supply-chain-oms/acceptance-plan.json)、[验收清单](../examples/enterprise-supply-chain-oms/acceptance/manifest.json)、[详细设计](../examples/enterprise-supply-chain-oms/detailed-design.json) |
| 固定基准 | 7 个工作包、41 条规则、60 个唯一验收条件，逐项绑定证据 | 10 条需求、15 个任务、8 个工作包、13 个必测 pytest 节点 |
| 必测场景 | SCEN-01 至 SCEN-10 全部 10/10，包括支付幂等、越权拦截和重启一致性 | health_check、auth_guard、admin_login_and_catalog、inventory_queries、audit_logs_query 全部 5/5 |
| 质量门禁 | L1～L5 全过，静态与安全扫描零错误，分支覆盖率至少 80%，实测与模拟分列 | 静态规则通过，行与分支综合覆盖率至少 80%，完整 JUnit、覆盖率与 HTTP 证据齐全 |
| 独立冷启动 | 新进程请求 /health、/、/api/v1/stores 均返回 200，验证重启后数据 | 按 [OMS 启动说明](../examples/enterprise-supply-chain-oms/ACCEPTANCE.md) 在新目录启动，真实执行 5 个 HTTP 场景并核验响应内容 |

- [ ] 苍穹外卖按 ac_id 核对 48 条 pytest、4 条静态检查、1 条静态审阅、1 条真实 HTTP、6 条人工或浏览器检查，共 60/60。每条记录执行方法、预期、实测、证据路径与提交。单独验证金额快照、超时取消和过期拒单的 QA 补充条件。覆盖率报告需单独核算分支比例。
- [ ] 为苍穹外卖补齐可复跑的任务计划、冻结测试包及 ac_id 到测试节点或核验记录的映射。现有设计 JSON 不能替代可执行验收包。OMS 按 manifest 逐一比对必测节点身份，不能只比较总数。两项目均需冻结文件哈希、命令、环境版本与验收摘要。输入不全时标记阻塞，不得改用精简样本宣布通过。

#### P5.2　区分性能对照和正式全流程

- [ ] **固定计划对照。** 每项目依次比较 A 原流程、B 仅 P0、C 加 P1/P2、D 加 P3、E 加 P4、F 加 P4.5。每组至少 3 次冷启动，固定同项目的基座、计划、冻结包、模型、并发与环境，轮换组别顺序。另测同 run 单文件小改。只对相同摘要组报告中位数与范围。历史样本、故障注入和人工接管结果单列。
- [ ] **正式全流程。** 固定需求输入、评测规则、独立验收包和引擎版本，每轮从新 run、新工作区、新业务数据库与空执行缓存开始。依次走需求分析与确认、产品设计与确认、架构审查、PM 拆解、DAG 校验与计划确认、冻结、开发、合并、集成、候选包复验和正式审批。保存每阶段产物版本与确认记录。新计划可有不同任务数，但必须完整映射原需求和验收项，并记录本轮摘要，不能与固定计划混算。
- [ ] **定义人工边界。** 必需的阶段确认、高风险审批、规定的人工验收和发布审批允许且留痕。预算内自动修复可计入本轮成功，单列首次集成通过率。人工编改代码、手工修库、替换测试、绕过门禁或新建 run 救场，原轮均判未通过。确需调整基线时重新冻结并开启新验收批次，保留旧批次。
- [ ] **预登记验收批次。** 锁定两个项目各 3 个轮次、超时预算、配置及失败判定。超时、崩溃、取消和未完成轮次不能删除或补位。等待必要审批期间标记待验收，不能计成功。任一轮失败则本批不达标，修复后重新开批，历史累计成功率同时披露。

#### P5.3　逐轮判定与发布证据

以下各项全部满足才计一次通过。分母为空、缺少预期 ID、重复 ID 冒充覆盖或证据与当前提交不符均不得通过。

- [ ] 全流程阶段记录齐全，确认后的 DAG 任务完成率和工作包合并率均为 100%，无阻塞、未合并或待接管项。
- [ ] 冻结文件与摘要一致，完整测试套件零失败、零错误、零跳过，所有必测节点实际通过，无预期失败或筛选漏跑。所有需求、规则、场景、界面及人工核验项均有通过证据。覆盖率达到对应门槛，更严的冻结策略优先。
- [ ] 集成后的最终提交无开放 QA 缺陷、未裁决冲突或未决风险。将候选包解压至新目录，使用独立数据库、真实进程和真实 HTTP 复验，不借用开发服务或已有工作树。验证停止与重启。进程启动失败、只有模拟响应或仅有单测通过均判失败。
- [ ] 候选清单、Git SHA、包哈希、验收摘要、审批记录和正式交付物可相互核对。审批针对当前提交，任何后续代码变更必须重新验证与审批。技术验收通过但待签字的候选包不得计为已交付。
- [ ] 输出逐轮证据索引和首个失败阶段。自动化测试至少覆盖 6/6 通过、单项目 2/3、缺失一个场景、跳过一个节点、缺浏览器证据、摘要过期、人工接管及重复 run_id。只有完整且互不重复的 6 个正式成功记录可以发布达标结论。

**现有工具边界**　下列 OMS 命令用于真实固定计划复跑，消耗模型额度。它不覆盖前置需求流程和正式审批，也不能单凭 --recovery 证明 P4.5 已启用。后续需记录实际生效的开关和路由。--recheck 仅计为包复验。

```powershell
python tools/verify_acceptance.py --recovery --repeat 3
```

**验收报告初始状态**

| 项目 | 正式全流程 | 关键证据 | 结论 |
|---|---|---|---|
| 苍穹外卖 | 未执行，目标 3/3 | 60/60 条件、10/10 场景、L1～L5 | 待验收 |
| OMS | 未执行，目标 3/3 | 13/13 必测节点、5/5 场景、完整交付 | 待验收 |

#### P5.4　性能与成本单独报告

| 指标 | 计算口径 | 发布判断 |
|---|---|---|
| 端到端墙钟 | 确认执行到最终验收完成，含等待，需求讨论另计 | 如实报告，未完成单列 |
| 净执行耗时 | 墙钟减去全局无可运行任务的人工等待区间并集，不能减去与其他泳道重叠的等待 | 30～60 分钟为试点挑战目标 |
| 小改复验 | 从提交小改到本轮独立审查结束，另列完整门禁耗时 | 审查目标 1～2 分钟 |
| 缓存与调用 | hits / total、实际请求开始次数、重试次数、可用的 token 与费用 | 同时报告绝对值和变化率 |
| 返工 | 首次过门禁泳道占比、每泳道修复轮次、唯一人工接管数 | 区分代码失败、冲突和审批 |
| 交付质量 | 同一冻结包全量执行、覆盖率、风险审批、提交与验收摘要一致性 | 全部满足原标准，任何绕过均阻断发布 |

```powershell
python -m pytest -q tests/test_superagent_benchmark.py
python -m pytest -q tests
```

**完成定义**　两个项目同批分别 3/3，全流程合计 6/6，提交逐轮证据、分组结果、失败历史及回退演练记录。质量达标但耗时未达目标时仅保留已证实有效的阶段，按关键路径数据继续优化。不得以降低覆盖率、跳过审查或剔除失败运行换取提速。

## 4. Debug Agent 逐步替换与最终退役

**目标**　P5 正式验收时，两个试点项目都要在旧执行器完全禁用的条件下跑通。通过双项目验收后再决定是否删除旧实现。其他技术栈和未完成的历史运行需要单独核查。退役范围包括独立的修复循环、直接写入路径及其权限开关，保留诊断能力和历史证据。

### 4.1 按调用点迁移

| 阶段 | 现有入口 | 接管方式与阶段出口 |
|---|---|---|
| P0～P1 | execution_core.py 的 _execute、_gate、_merge、_qa_rework，qa_incremental.py 和 execution_api.py 的手动触发 | 记录每次修复的调用源、原因、实际执行器与结果。审批、契约冲突、计费错误先分流，禁止同时启动两个执行器 |
| P2 | debug_agent.py 的 CLI 调用、权限、轮次与超时 | 抽出公共进程监管、候选导入和预算账本。新旧路径共享限制，旧配置不得重新授予冻结文件写权限 |
| P3 | _gate 的局部代码修复及 qa_incremental.py 的局部返工 | 试点泳道由 Coding Worker 接管。QA 仍负责提出问题和独立复验。Worker 失败不能再次触发旧 Agent 获得新预算 |
| P4 | _execute 的运行故障、_merge 的冲突、runtime.py 与 codegen/contract_synthesizer.py、codegen/module_coder.py 的诊断和提示生成 | 将 diagnose、format_repair 等只读能力迁到独立诊断模块。Supervisor 归因，调度器按权限派发。无法安全解决的合并冲突转人工 |
| P4.5 | _qa_rework、qa_checks.py 和 qa_incremental.py 的集成回退 | 单模块交给受限 Worker，跨模块交给 integration_repair。原 Debug 兜底不再执行。手动触发也必须经过相同路由与预算检查 |
| P5 | 自动入口、手动接口、重启恢复、异常回退 | 正式批次强制仅用新路径。阻断并记录所有旧执行器调用尝试，任一次尝试即判该轮不满足退役条件 |

### 4.2 单一修复入口与回退

- [ ] 新增 backend/studio/repair_router.py 和 tests/test_repair_router.py。由服务端解析拟新增 WF_REPAIR_MODE，支持 legacy、migrate、superagent 三种模式。启动时保存模式和各类故障的归属。legacy 仅用于迁移期兼容，migrate 按上表逐项切换，superagent 禁止加载旧执行器。泳道参数和手动请求不能降低限制。
- [ ] 每次修复先以 run、作用域、失败指纹、基座和尝试号登记唯一任务。自动、手动与重启恢复共用同一记录和预算。并发请求返回已有任务。旧进程状态不明时先停止派发，确认退出并核对候选和提交后才能继续。
- [ ] 写入 repair.routed、repair.started、repair.finished 或 repair.blocked，关联 repair_id、来源、执行器、耗时、预算余量和提交摘要。旧 debug_agent.done 同时包含诊断事件，不能用其数量代替实际执行次数。缺少路由证据时不得声称旧调用为零。
- [ ] 迁移期回退只影响新 run。当前任务先暂停、回收进程和隔离候选，保留原证据。禁止在同一失败上静默切回 legacy。若正式批次需要旧路径救场，保留该轮失败并另开批次。

### 4.3 删除旧实现的准入条件

以下条件必须同时满足。先停用，再清理代码，最后用删除后的版本复跑。

- [ ] P5 两项目各 3/3，六轮旧执行器启动、回退及被拦截的旧调用尝试均为零。另用故障注入覆盖局部、运行、合并、单模块 QA、跨模块集成、手动触发与断点恢复，验证每次仅一个执行器消费任务。正常全绿但未触发修复的运行不能替代这些测试。
- [ ] 其他受支持技术栈均有经验证的新处理路径或明确的人工接管策略。清点未结束的旧检查点，按原版本排空或经迁移测试后恢复，不能因删除模块导致旧 run 无法读取。
- [ ] execution_api.py 的 GET /debug-agent 通过只读适配器继续展示旧记录。POST /debug-agent 在兼容期转交统一路由，更新前端与接口文档，确认调用方迁移后再下线旧写接口。保留历史事件、审计记录与只读回放测试。
- [ ] 移除 debug_agent.py 的独立执行循环、所有生产导入及 WF_DEBUG_AGENT_ENABLED、WF_DEBUG_AGENT_MAX_ROUNDS、WF_DEBUG_AGENT_TIMEOUT、WF_DEBUG_AGENT_FULL_AUTHORITY。将 tests/test_debug_agent.py 的有效断言迁到路由、诊断、进程监管和边界测试。部署配置若仍传旧开关，应显式提示已失效。
- [ ] 在独立清理提交上运行全套回归和 P5 双项目正式复跑，再次达到 6/6 后才标记最终退役。若失败，暂停发布并回退清理提交，保持新路径的权限限制。发布记录列明最后兼容版本、清理提交、两批报告及恢复演练结果。

## 5. 首个开发迭代

首个 PR 只做 P0 计时与八文件回归样本，记录优化前调用次数及耗时。第二个 PR 在串行模式验证缓存正确性。第三个 PR 接入全局有界并发并复测。三个 PR 均通过后，再开始 P1。这样能分别回答重复审查有多少、缓存节省多少调用、并发节省多少墙钟时间。
