# 将 fxy 工作流整合到 main 的执行计划

## 给执行 AI 的任务

在本地新分支 `fxy_superagent` 上完成代码整合、测试和启动。以 main 的模型接入、执行、恢复及验收机制为基础，接入 fxy 的圆桌协调、架构先行、分步详细设计、评审修订和输出超限处理。请直接实施并记录结果。本文是计划，复选框表示尚待完成的工作。

保留原分支、原工作目录、未提交修改和 8010、8011 服务。新服务仅监听 127.0.0.1:8012。不要推送、发布、替用户批准产品决策或修改原数据库。不要复制原项目的 .env、凭据、工作区、运行历史。每阶段完成后在新工作树的本文副本中记录提交、验证命令和结果。

## 1. 固定输入，防止遗漏本地代码

仓库在 /Users/xinyu/Desktop/Study/软件工程-project/SE_TeamWork。相邻的 se-superagent 是同仓库的 main 工作树。8010 实际从 .local/sky-main-bb653a9 运行，不能以运行目录代替 Git 基线。

| 输入 | 制定计划时的值 |
|---|---|
| 共同祖先 | 325b9b0a957be518632a4d315fb54c5a1146e1e5 |
| main | bb653a99459528080db17234507f22fee8e1718a |
| fxy_branch | b673a8831e260186d11d1b4daab75ce5d2254ad4 |
| fxy 独有提交 | 51fcf39 圆桌协调，b673a88 架构先行、输出限制及设计评审 |
| 额外输入 | 7 个未提交文件，合计增加 57 行、删除 10 行 |
| git diff HEAD --binary 的 SHA-256 | 62cbf185551fcd422ea14cf54d62f2e45284c512bddcd93732525c3205bc5d85 |

- [ ] 阅读仓库指引、fxy 的 docs/architecture-before-detail.md、main 的 README 和 docs/super-agent-upgrade-plan.md。升级文档含规划内容，逐项用代码和测试核实已实现范围及启用条件。
- [ ] 检查 git status、worktree、已有分支、端口和依赖。核对下列 7 个文件的实际 diff。若基线或补丁变化，先解释差异并重新计算冲突。保留新的相关工作，排除无关修改。不要静默覆盖同名分支、目录或快照。
- [ ] 在独立的 detached worktree 中生成含本地修改的快照，再从 main 合并该快照。这样只解决一次最终版本的冲突。仅合并 fxy_branch 会漏掉未提交代码。

以下命令供逐段执行。使用同一 Bash 会话，任何意外错误先处理再继续。路径设在本仓库 .local 下，使用前确认 git check-ignore 生效。若已有整合工作树，检查进度后续做。

```bash
cd /Users/xinyu/Desktop/Study/软件工程-project/SE_TeamWork
SRC=$(git rev-parse --show-toplevel)
MAIN=$(git rev-parse main)
FXY=$(git rev-parse fxy_branch)
BASE=$(git merge-base "$MAIN" "$FXY")
PLAN=docs/fxy-superagent-integration-plan.md
ROOT="$SRC/.local/fxy-superagent-integration"
SNAP="$ROOT/source"
DEST="$ROOT/app"
PY="$SRC/.venv-new/bin/python"
git status --short --branch
git worktree list
git branch --list fxy_superagent
git check-ignore "$ROOT/probe"
printf '%s\n' "$BASE" "$MAIN" "$FXY"
git diff HEAD --stat
git diff HEAD --binary | shasum -a 256
"$PY" --version
lsof -nP -iTCP:8012 -sTCP:LISTEN
```

确认当前 HEAD 为 FXY、目标目录未使用、8012 空闲后执行。仅导出已核对的路径。补丁属于本地源代码，保存在受限目录内。

```bash
mkdir -m 700 "$ROOT"
git diff HEAD --binary -- backend/app/planner/{prompt,providers,smart_rules}.py \
  backend/studio/{chat_models,runtime}.py tests/{test_chat_models,test_strict_contract}.py \
  > "$ROOT/fxy.patch"
shasum -a 256 "$ROOT/fxy.patch"
git worktree add --detach "$SNAP" "$FXY"
git -C "$SNAP" apply --check "$ROOT/fxy.patch"
git -C "$SNAP" apply --index "$ROOT/fxy.patch"
git -C "$SNAP" diff --cached --stat
git -C "$SNAP" commit -m "Preserve fxy local planner, model and contract changes for integration"
INPUT=$(git -C "$SNAP" rev-parse HEAD)
git worktree add -b fxy_superagent "$DEST" "$MAIN"
git diff --stat "$BASE" "$INPUT"
git diff --stat "$BASE" "$MAIN"
```

如果 7 个文件后来已全部提交，直接使用核对后的 FXY 作为 INPUT，跳过空补丁及快照提交。原工作树禁止 stash、reset、checkout 或清理。若 Git 元数据写入受限，申请工作树所需权限。

## 2. 先跑基线，再合并

- [ ] 在 DEST 合并前和 SNAP 分别运行第 6 节的离线测试，日志按 main、fxy、merged 分开。记录已有失败、依赖缺口和耗时。检查两边 backend/requirements.txt，依赖不兼容时为新树建独立虚拟环境，避免升级正在服务原项目的环境。
- [ ] 从两个版本各取一个脱敏的小型测试样例，保存确认阶段、产物结构、任务 ID、执行前检查结果。优先复用现有测试夹具。不要拿正式项目做写入实验。
- [ ] 在 DEST 开始合并。出现冲突时确认 MERGE_HEAD 存在。若失败原因为未配置身份、权限或路径冲突，先解决实际问题。

```bash
cd "$DEST"
git merge --no-ff --no-commit "$INPUT"
git status --short
git diff --name-only --diff-filter=U
git ls-files -u
```

此时 ours 为 main，theirs 为含本地修改的 fxy 快照。可用 git show :1:路径、:2:路径、:3:路径比较祖先、main、fxy。不要对整个文件批量选一侧。将原计划复制到新树，若已存在则先比较内容。

```bash
cp -n "$SRC/$PLAN" "$DEST/$PLAN"
```

## 3. 按依赖顺序解决冲突

只读三方预检发现 20 个共同修改文件，其中下列 10 个有 20 处冲突。实际合并以 Git 输出为准。每解决一个文件就检查差异并单独 git add。保留主分支原有的兼容路径和受控启用条件。

| 顺序 | 文件 | 预计处数 | 必须同时保留的行为 |
|---|---|---:|---|
| 1 | backend/studio/chat_models.py | 1 | Codex 探测、路由、计量、CLI 生命周期及 fxy 的 output_policy、节点输出上限。检查显式配置优先级和旧配置指纹 |
| 2 | backend/app/planner/prompt.py | 1 | 上次计划与返修意见、无效 ID 列表、旧快照重试兼容。去除重复的大段上下文 |
| 3 | backend/studio/contract_gate.py | 2 | main 的检查项和异常诊断，fxy 架构子集审查和定向修订。解析失败不能当作通过 |
| 4 | backend/studio/runtime.py | 8 | 按下方清单逐段重构。先画出状态转移，再改调用和恢复分支 |
| 5 | backend/studio/api.py | 1 | 区分 provider_wait 与输出截断等待。旧运行恢复和显式用户操作均应可用 |
| 6 | backend/studio/iteration_api.py | 1 | 明确 input、requirements、product、architecture 各自继承及失效规则，防止复用已过期产物 |
| 7 | backend/studio/execution_core.py | 1 | 嵌套任务限额作用域与节点输出重试作用域。节点函数只运行一次，异常及取消后上下文正确释放 |
| 8 | backend/studio/execution_api.py | 3 | 同时保留 ExecutionLimits、OutputDecision、文件归属合并、诊断和仲裁。检查请求模型、路径和异常码 |
| 9 | frontend/src/chat/main.js | 1 | 区分 contract_conflict 与 409 output_truncated，分别展示契约定位和单节点扩容操作，取消后不得自动重发 |
| 10 | frontend/src/chat/timeline.js | 1 | 显示服务商等待、详细设计阻塞、恢复入口。避免同时展示相互矛盾的操作 |

### runtime.py 的八项检查

- [ ] 模型调用同时进入 main 的模型作用域和 fxy 的输出限制作用域，测试正常、异常、取消及并发。
- [ ] 详细设计上下文与其他阶段分离，限制重复输入，保留需求、界面验收和架构引用。
- [ ] 架构评审与契约检查使用各自的缓存键。修订后旧结果不能错误命中。
- [ ] 区分仅审计、架构未通过、定向返修和等待人工确认，限制返修次数。
- [ ] 圆桌提问、用户决策和 supervisor 的修复答复分别处理，重复提交不推进两次。
- [ ] PM 输入保留 Web 模板约束和必要的上游文档，验证压缩后仍包含模块及接口 ID。
- [ ] 详细设计复用分步产物，保留 UI 验收检查，不再额外生成一份互相矛盾的完整设计。
- [ ] 进入规划前校验已确认架构与设计版本，携带上轮规划反馈。过期设计必须回到对应步骤。

### 自动合并后仍需人工核查

- [ ] 复查 backend/app/planner/providers.py、backend/studio/{adapter,models,prompts,structured_rules}.py、backend/studio/codegen/policy.py。对比 Codex、HTTP 和其他 CLI 的参数、输出限制、错误分类及计量。CLI 不支持的参数不能直接传入。
- [ ] 复查 frontend/src/chat/{artifacts,governance}.js、tests/test_chat_iterations.py、tests/test_studio.py。确认两边的断言都保留。
- [ ] 对照原始 7 文件补丁逐条复核，尤其 smart_rules.py、test_strict_contract.py 和 test_chat_models.py。执行 git diff --cached "$MAIN" 及 git diff --cached "$INPUT" 检查是否丢失任一侧行为。

## 4. 打通详细设计到 SuperAgent 的交接

- [ ] 追踪实际调用链，从 runtime.py 的设计保存开始，经过 adapter.py、规划器、蓝图、执行前检查、execution_api.py 到 execution_core.py。列出真实字段名、类型、版本、生产者、消费者和缺失时的处理。以运行态结构为准，Markdown 用于展示。
- [ ] 在现有转换层集中处理差异，只有发现缺口才新增适配代码。补充以下数据契约测试。

| 上游产物 | 下游必须验证 |
|---|---|
| 需求、产品和 UI 验收 | 需求 ID 可追溯到模块、任务及验收项，界面约束未丢失 |
| 总体架构 | 技术栈、模块边界、依赖、公共入口、数据归属与可写文件范围一致 |
| 逻辑数据模型、状态机 | 实体、枚举、状态转换和权限引用有效，不凭空补物理迁移 |
| HTTP 契约、核心业务流程 | 接口 ID、方法、路径、字段、响应及错误与任务、冻结测试一致 |
| 规划与编排 | 任务 ID 唯一、依赖无环、文件归属明确，共享文件冲突进入仲裁 |
| 冻结基线 | 设计修订后旧蓝图、旧验收和旧执行检查点不能直接用于新版本 |

- [ ] 保留需求、产品、架构的人工确认。架构确认后自动生成详细设计，评审通过后停在待规划。必须沿用原有规划确认、执行授权及交付审批。
- [ ] 检查 main 的 SuperAgent 触发条件、支持的技术栈、恢复开关、冻结基线和任务范围。用测试证明符合条件时确实进入监督执行，不符合时走已有兼容路径。禁止为跑通演示强行开启全部代理。
- [ ] 旧运行缺少新字段时按原版本读取，必要时提供明确的重新确认入口。不得修改历史已确认文档或把缺失数据标成已通过。

## 5. 必做场景与证据

使用隔离 SQLite、临时工作区和可重复的模拟模型。建议新增 tests/test_fxy_superagent_integration.py 及 tests/fxy-superagent.test.mjs。每项记录测试名、预期、实际结果及脱敏事件。

| 编号 | 操作 | 通过条件 |
|---|---|---|
| A | 新建一个含订单、库存两个模块的 FastAPI 样例，走需求、产品、架构确认 | 决策卡片可用，未确认不越级，架构先于四份详细设计，评审后停在待规划 |
| B | 修改一个接口，再退回架构修改模块边界 | 局部修订复用无关章节，上游变更使相关下游失效，旧版本仍可查看 |
| C | 模拟合并输出截断、单项截断、同意扩容、拒绝扩容 | 仅拆分或重试目标步骤，拒绝后暂停，超限无死循环，其他节点预算不变 |
| D | 模拟 CLI 缺失、超时、额度等待与取消，再恢复 | 错误可辨认、子进程被回收、等待与截断不混淆、无重复扣减或重复执行 |
| E | 制造契约与测试不一致，再修订重新冻结 | 前后端展示冲突位置，冻结前不得执行，修订后可继续 |
| F | 从 A 的真实保存结果规划并执行，注入一次可修复失败 | 同一 run 可追踪到计划、工作包、监督事件、修复、独立复验和待审批，不能绕过设计直接构造执行输入 |
| G | 两个并发任务中一个受阻，另一个完成，随后重启恢复 | 滚动调度遵守依赖、并发与预算，已完成任务不重复派发，失败达到上限会暂停 |
| H | 重放 main 与 fxy 旧快照，切换 HTTP、Codex 和单节点路由 | 旧数据可读，路由选择正确，未泄漏密钥，原有入口可用 |
| I | 模拟越界补丁、修改冻结测试、集成失败 | 拒绝越界写入，冻结标准不放宽，修复失败保留阻塞证据，交付仍需人工批准 |

## 6. 测试与运行

先检查测试是否会连接外部服务。离线测试使用 mock 或 replay，禁用真实调用。以下命令在各自工作树根目录运行，每次指定独立 LABEL。不要把空测试集记为通过。

```bash
LABEL=merged
export STUDIO_STATE_DIR="$ROOT/test-state-$LABEL"
mkdir -p "$STUDIO_STATE_DIR"
export PLAN_DB="$STUDIO_STATE_DIR/test.sqlite3"
"$PY" -m unittest discover -s tests -p 'test_*.py' -v
"$PY" -m unittest discover -s backend/tests -t . -p 'test_*.py' -v
npm test
```

重点回归 test_coordination、test_design_steps、test_output_limits、test_strict_contract、test_chat_models、test_codex_provider、test_cli_runner、test_execution_core、test_supervisor、test_superagent_batch、test_superagent_resilience、test_integration_repair、test_recovery、test_autonomy、test_rolling_dispatch。单文件使用 unittest discover -s tests -p 'test_design_steps.py' -v。检查是否有仅 pytest 收集的测试并按仓库要求补跑。

- [ ] 对比基线，所有新增场景通过，新增失败为零。对已存在失败记录复现证据和影响。检查 git diff --check、git diff --cached --check、git ls-files -u 和冲突标记，检查未跟踪文件及暂存内容，不提交数据库、日志或凭据。
- [ ] 确认 codex 可发现且已登录，复核本机可用模型。8010 配置曾使用 gpt-6-luna、low，不能据此假定当前账号有权限。首次真实调用用无敏感信息的短提示，确认输出解析。真实调用消耗额度，未获授权时仅执行模拟测试并标明实测缺口。
- [ ] 在新终端从新树启动，确保应用未继承测试数据库或原项目状态路径。以下示例使用已确认可用的模型名，必要时改为本机支持的配置。

```bash
SRC=/Users/xinyu/Desktop/Study/软件工程-project/SE_TeamWork
cd "$SRC/.local/fxy-superagent-integration/app"
STUDIO_STATE_DIR="$PWD/.local" STUDIO_CHAT_PORT=8012 \
  STUDIO_CHAT_ENABLED=1 LLM_PROVIDER=codex CODEX_MODEL=gpt-6-luna \
  CODEX_EFFORT=low CODEX_TIMEOUT=480 \
  "$SRC/.venv-new/bin/python" -m backend.chat_sandbox
```

- [ ] 在另一终端执行 curl -fsSL http://127.0.0.1:8012/，核对监听 PID、工作目录和实际数据库路径。沙盒隔离项目数据，执行代码仍使用本机权限。确认 8010、8011 保持原状。
- [ ] 浏览器验证新建项目、模型设置、决策卡片、文档、阻塞提示、刷新恢复和执行时间线。检查控制台及网络错误。将浏览器验证、模拟端到端验证、真实模型验证分别报告。

## 7. 交付与回退

- [ ] 在整合分支完成本地合并提交，后续适配和测试可分提交保存。记录输入快照及最终提交 SHA。确认 main、fxy_branch 指针未变，原工作树 7 个文件补丁校验值未变。
- [ ] 交付新目录、分支、8012 链接、启动和停止方法、改动摘要、测试统计、未验证事项、已知问题以及复现步骤。保留报告与脱敏证据，明确是否真的执行过 SuperAgent。
- [ ] 若合并尚未提交且需要回退，先保存新树中的人工修改，再仅在 DEST 核对当前分支和 MERGE_HEAD 后执行 git merge --abort。提交后优先在整合分支做修复提交。停止服务只针对核实过的 8012 进程。不要清理原项目、删除工作树或强制重置分支。
