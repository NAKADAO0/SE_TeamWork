# 第二组《任务要求与交付规范》
## —— LangGraph 编排、真实代码生成与沙箱执行组（Execution Core）

---

## 1. 组内定位与职责边界

- **核心目标**：彻底替换当前的内存草稿与模板模拟逻辑，实现基于 **LangGraph** 的持久化状态机、真实多文件代码与单测落盘、真实 **Git Worktree** 隔离沙箱、受控命令门禁、真实报错自愈循环（Reflection Loop）、HITL 约束重写，以及自动合并与目标项目本地预览启动。
- **负责范围**：L1 文档解析与动态扇出后端、L2 沙箱并行执行引擎、Context 检索与代码生成/自愈 Agent、Git 与命令行沙箱、SSE 实时日志/状态推流、自动对接 `review.py` 提交真实 `git diff`，以及生成项目打包与预览进程管理。
- **职责边界（不负责范围）**：
  - 不修改上游需求/产品圆桌协作流程与文档生成规则；
  - 不直接编写前端 React 组件与界面样式（通过既定 REST + SSE 契约与第三组联调）。

---

## 2. 现有代码基线

| 能力域 | 仓库文件位置 | 说明 |
| :--- | :--- | :--- |
| LangGraph 状态机引擎 | `backend/studio/langgraph_engine.py` | 已实现 `StateGraph` + `Send` 动态扇出 + 检查点骨架 |
| 编排 JSON DSL 装配 | `backend/studio/orchestration_dsl.py` | 组装 L1 蓝图、L2 泳道、Blackboard 与 HITL 数据契约 |
| API 路由入口 | `backend/studio/api.py` | 提供 `/orchestration-dsl`、`/orchestration-fanout`、`/orchestration-hitl` |
| 批次任务执行器 | `backend/studio/executor.py` | 驱动多批次任务执行（目前产出仍在内存中） |
| 交付代码审查引擎 | `backend/review.py` | 接收 `commit_sha` 与 `diff` 执行 AI 代码审查与门禁放行 |

---

## 3. 详细功能与技术要求

### 3.1 LangGraph 持久化状态机与条件自愈子图

1. **持久化检查点**：
   - 将当前内存态 `MemorySaver` 替换为基于 SQLite 的持久化 Checkpointer（例如 `langgraph-checkpoint-sqlite` 的 `SqliteSaver`，数据落地至 `.local/langgraph_checkpoints.sqlite3`）；
   - 确保服务重启后 `thread_id` 与历史 `checkpoint_id` 不丢失，支持断点恢复与历史回溯。
2. **真实条件自愈子图（落地 `BP-FANOUT` 复合节点）**：
   - 将 `module_sandbox_worker` 内部流程实现为真实状态循环：`context_node` → `generator_node` → `gate_node`；
   - `gate_node` 通过后进入集成汇合状态；
   - `gate_node` 失败且 `retry_count < max_retries` 时，条件边路由至 `reflection_node` 归因修复并重新进入 `generator_node`；
   - 达到 `max_retries` 仍失败时，将泳道/任务状态置为 `awaiting_approval`（或 `failed`），挂起等待人工在 UI 进行 HITL 介入。
3. **Blackboard 全局状态升级**：
   - Blackboard 统一维护 `workspace_root`、`base_commit`、`contracts`、`api_routes_registered`、`worktrees`、`active_constraints`、`test_metrics`，各节点按需读写，严禁在节点间传递超大原始文件全文导致上下文污染。

### 3.2 真实多文件代码生成与 Context 检索（新建 `backend/studio/codegen/`）

1. **`context_retriever.py`（Context Node）**：
   - 根据节点配置的 `scope_paths` 与 `token_budget`，从真实磁盘工作区读取已生成的契约/基座文件、目录树结构与邻近模块函数签名；
   - 输出实际注入模型的 `context_files` 清单、真实 `token_usage` 与完整 `prompt_preview`，供前端 Context/Prompt 透视面板展示。
2. **`contract_synthesizer.py`（对应 `BP-CONTRACT`）**：
   - 依据第一组提供的 `detailed_design`（`target_stack`、`repo_layout`、`api_contracts`、`db_ddl`），在 `workspaces/<run_id>/` 中真实创建目标项目骨架文件（例如 `requirements.txt`、数据库建表与连接模块、统一 Schema/错误码、主应用路由入口及 `/health` 接口），并在主分支提交 `base_commit`。
3. **`module_coder.py`（Generator Node）**：
   - 按任务绑定的 `target_files` 与 `test_files` 调用真实 LLM，强制输出并校验结构化多文件 JSON（`{"files": [{"path": "...", "content": "..."}], "summary": "..."}`）；
   - 写入前执行严格的相对路径与根目录边界校验，将生成源码与单元测试真实写入该泳道对应的 Git Worktree。
4. **`reflector.py`（Reflection Loop & HITL 重写）**：
   - 解析门禁失败的真实 stderr/stdout 堆栈，提取报错文件路径、行号与断言失败信息，结合 Blackboard 约束调用 LLM 输出修复后的文件覆盖落盘；
   - 接收到 `POST /orchestration-hitl` 的人工操作时：
     - 若提交了 `edited_code`（或指定文件编辑内容），将其直接写入对应 Worktree 文件并重跑门禁验证；
     - 若提交了 `request_changes` 行级 Comment，将批注作为约束写入 Blackboard 并通过 LangGraph 条件边回流调用 LLM 真实重写文件后重跑门禁。

### 3.3 真实 Git Worktree 沙箱、受控门禁与自动合并（新建 `backend/studio/sandbox.py`）

1. **Git Worktree 隔离沙箱**：
   - 在 `workspaces/<run_id>/` 初始化独立 Git 仓库与本地基准分支 `main`；
   - 为每条并行泳道真实执行 `git worktree add .worktrees/<ws_id> -b feat/<ws_id> main`；
   - 支持异常重跑时自动 `git worktree remove --force` 与重建清理。
2. **受控命令门禁（Gate / Verifier）**：
   - 在目标 Worktree 目录内通过 `subprocess` 执行节点配置的 `verify_command`（如 `python -m pytest -q`、`ruff check`）；
   - 实施安全护栏：限制工作目录在沙箱内、禁止危险 Shell 元字符注入、设置单次命令超时强杀机制（含子进程树清理）；
   - 捕获带 ANSI 颜色码的真实 stdout/stderr 输出流，并解析真实测试通过数、失败数、退出码及覆盖率信息。
3. **真实 Git Diff 提取**：
   - 通过 `git diff`（及对未追踪新文件的内容读取）计算真实文件差异列表 `files_diff`，准确输出每个变更文件的 `before_lines` 与 `after_lines`。
4. **自动合并与集成回归（`BP-INTEGRATE`）**：
   - 全部并行泳道通过门禁后，按依赖层顺序执行 `git merge --no-ff feat/<ws_id>` 合并回集成分支；
   - 发生冲突时立即中止合并并记录冲突文件列表、标记门禁受阻；
   - 合并完成后在集成分支执行一次全量测试及 `detailed_design.smoke_scenarios` 端到端冒烟验证。
5. **对接验证交付与目标应用预览**：
   - 集成通过后自动采集最终 `commit_sha`、完整 `git diff` 与测试报告，支持直接提交至 `backend/review.py`；
   - 提供源码打包下载与预览子进程管理能力，能够在本地随机闲置端口拉起新生成的目标项目并校验 `/health` 返回 `200 OK`。

---

## 4. 对外接口契约（第二组 ↔ 第三组）

1. **升级 `GET /studio/runs/{rid}/orchestration-dsl`**：
   - 任务检视器数据结构新增真实多文件列表 `files_diff`（同时保留主文件 `diff` 字段以向后兼容）：
     ```json
     {
       "files_diff": [
         {
           "file_path": "app/routers/auth.py",
           "status": "added",
           "before_lines": [],
           "after_lines": ["from fastapi import APIRouter", "..."]
         }
       ],
       "test_summary": {
         "exit_code": 0,
         "passed": 6,
         "failed": 0,
         "coverage": 88.5
       }
     }
     ```
2. **新增 SSE 实时流接口 `GET /studio/runs/{rid}/orchestration-stream`**：
   - 推送标准事件格式：`event: <type>\ndata: <json>\n\n`；
   - 约定事件类型：`node.status`、`terminal.chunk`、`diff.updated`、`retry.triggered`、`hitl.paused`、`integration.done`。
3. **新增执行、归档与预览接口**：
   - `POST /studio/runs/{rid}/orchestration-execute`：异步启动 LangGraph L2 并行编码、门禁与自愈流程；
   - `PUT /studio/runs/{rid}/orchestration-hitl` / `POST /studio/runs/{rid}/orchestration-hitl`：补充 `file_path` 精准写回对应 Worktree 文件；
   - `GET /studio/runs/{rid}/workspace-archive`：返回生成的完整项目源码 `.zip` 下载流；
   - `POST /studio/runs/{rid}/preview/start` 与 `POST /studio/runs/{rid}/preview/stop`：返回 `{ "url": "http://127.0.0.1:<port>", "port": 9001, "status": "running", "health_ok": true }`。

---

## 5. 必交交付物清单

1. **代码交付**：
   - 持久化 LangGraph 编排引擎（`SqliteSaver` + 条件自愈子图）；
   - `backend/studio/codegen/` 多文件代码生成、Context 检索与 Reflection 自愈模块；
   - `backend/studio/sandbox.py` Git Worktree 沙箱、受控命令执行与合并校验模块；
   - 执行启动、SSE 实时流、源码归档导出、本地预览启停接口，以及 `backend/review.py` 自动对接逻辑。
2. **架构与安全文档交付**：
   - `docs/architecture/langgraph-execution-engine.md`（状态流转图、Blackboard 结构、自愈条件边与检查点持久化说明）；
   - `docs/contracts/execution-to-ui-api.md`（多文件 Diff、SSE 事件格式、HITL 写回、源码打包与预览接口规范）；
   - `docs/security/sandbox-guardrails.md`（目录隔离、路径穿越拦截、命令白名单、超时与子进程回收策略）。
3. **测试交付**：
   - 沙箱单元测试（真实 `git init` / `worktree` / `merge` / 冲突检测 / 命令超时强杀）；
   - 自愈循环集成测试（Mock LLM 首轮故意返回含语法或断言错误的代码 → 真实 `pytest` 失败 → Reflection 读取堆栈修复 → 二轮门禁通过）；
   - 持久化恢复测试（执行中断后重建 `LangGraphOrchestrator` 实例验证 Checkpoint 可恢复）。

---

## 6. 验收标准（Definition of Done）

- [ ] 使用第一组任意标准化蓝图 Fixture 触发执行，能够在 `workspaces/<run_id>/` 真实生成完整可运行的项目源码并形成规范 Git 提交历史。
- [ ] 各并行泳道在独立 Git Worktree 中真实执行 `pytest` 门禁，Engineering Inspector 中的日志与 Diff 100% 源自真实命令输出与 `git diff`，无模板硬编码。
- [ ] 故意构造一次测试失败，LangGraph 条件边能自动触发 `reflection_node` 读取报错堆栈并修补文件，在 `max_retries` 内跑通门禁。
- [ ] 提交 HITL 行级批注打回或在线编辑保存后，对应 Worktree 磁盘文件真实更新并触发新一轮真实门禁校验。
- [ ] 调用 `/preview/start` 能成功拉起新生成的项目服务且 `GET /health` 返回 `200 OK`；调用 `/preview/stop` 能彻底清理预览子进程不留僵尸进程。
