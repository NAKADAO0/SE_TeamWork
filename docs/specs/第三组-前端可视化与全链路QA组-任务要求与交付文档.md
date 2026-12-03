# 第三组《任务要求与交付规范》
## —— 前端可视化工作台、交付体验与全链路 QA 组（Studio UI & QA）

---

## 1. 组内定位与职责边界

- **核心目标**：升级前端 React Flow + Monaco 工程工作台以全面承接真实多文件 Diff、SSE 流式终端日志、HITL 磁盘写回与目标应用一键预览；将真实构建与测试指标自动回填至交付类 Markdown 文档；并建设覆盖全开发闭环的自动化 QA 验收体系。
- **负责范围**：React Flow 双层视图与无边画布、Engineering Inspector（多文件 Diff / 实时流 Terminal / Context 透视）、验证交付工作台（源码 ZIP 下载 + 一键预览 + 真实 Git Diff 审查 + 实测评审表）、全链路 E2E 测试与官方演示样例维护。
- **职责边界（不负责范围）**：
  - 不修改 LangGraph 后端状态机与 Git/命令沙箱逻辑；
  - 不修改上游需求/产品圆桌协作逻辑与提示词。

---

## 2. 现有代码基线

| 能力域 | 仓库文件位置 | 说明 |
| :--- | :--- | :--- |
| 前端编排工作台入口 | `frontend/src/studio/executionWorkspace.js`、`frontend/studio.html` | 管理 L1/L2 工具栏、全屏无边幕布与验证交付区 |
| React Flow 画布核心 | `frontend/orchestration-flow/src/OrchestrationApp.jsx`、`src/layout.js` | 实现双层视图拓扑、节点拖拽、拉线与 Blackboard 面板 |
| 自定义节点组件 | `frontend/orchestration-flow/src/nodes/BlueprintNode.jsx`、`SwimlaneNode.jsx` | L1 蓝图/折叠复合节点与 L2 泳道状态卡片 |
| 工程检视器 | `frontend/orchestration-flow/src/inspector/*` | 包含 `EngineeringInspector.jsx`、`MonacoDiffView.jsx`、`AnsiTerminal.jsx` |
| 交付评审文档生成 | `backend/studio/documents.py` | 生成《项目完成情况说明书》《需求评审文档》《基础实验评审表》 |
| 自动化回归测试集 | `tests/test_studio.py`、`backend/tests/test_langgraph_engine.py` | 现有全链路与 LangGraph 单元测试 |

---

## 3. 详细功能与技术要求

### 3.1 Engineering Inspector 工程检视器升级

1. **多文件真实 Monaco Side-by-Side Diff**：
   - 在 `MonacoDiffView.jsx` 顶部新增文件选择器（读取 `task.files_diff` 列表），支持在同一任务下自由切换业务代码、路由文件与单元测试文件；
   - 标注每个文件的新增/修改/删除状态；
   - 用户在右侧 Monaco 编辑器修改任一文件后，点击「保存修改并重跑门禁」时把目标 `file_path` 与新代码正文准确回传给后端 HITL/写回接口，并即时刷新 Diff 状态。
2. **SSE 实时终端流（`AnsiTerminal.jsx`）**：
   - 接入第二组提供的 `GET /studio/runs/{rid}/orchestration-stream`（`EventSource`），按泳道与任务实时追加渲染带 ANSI 颜色的编译与测试日志；
   - 提供自动滚底锁定、日志级别筛选、一键复制报错堆栈功能，并在 SSE 断开时支持自动重连与降级轮询兜底。
3. **Context / Prompt 透视增强**：
   - 展示本次实际注入的源码文件清单、Token 消耗分布、Blackboard 当前生效的原始约束与 HITL 新增约束，帮助开发者一眼区分“上下文缺失”与“生成逻辑错误”。

### 3.2 L1 / L2 画布执行联动与状态编码

1. **执行控制闭环**：
   - 在 L1 完成「解析详细设计文档并动态扇出 → L2」并解锁 L2 视图后，在工具栏提供清晰的 **「▶ 启动并行沙箱执行」**、**「⏸ 暂停 / 恢复」** 控制入口（调用 `POST /orchestration-execute`）；
   - 实时消费 SSE 状态更新事件，在 L2 泳道节点与子任务芯片上准确触发 5 种视觉编码：运行中（蓝色脉冲）、门禁通过（绿色）、自愈重试中（黄色 + `↻ 2/3` 徽章）、等待人工审批（橙色高亮呼吸灯）、彻底失败（红色）。
2. **高密度画布交互保障**：
   - 保障 4–8 条并行泳道、折叠子图展开、自定义节点增删、端口拉线、展开无边幕布与全屏沉浸切换时画布布局清晰、不卡顿、状态不丢失，并同步维护前端构建产物与静态资源版本号。

### 3.3 验证交付工作台与实测评审文档闭环

1. **交付操作增强**：
   - 在「验证交付」界面新增操作按钮区：
     - **「📦 下载完整源码 (.zip)」**：对接 `GET /studio/runs/{rid}/workspace-archive`；
     - **「🚀 启动并预览生成的项目」 / 「⏹ 停止预览」**：对接 `/preview/start` 与 `/preview/stop`，健康检查通过后展示可点击打开新标签页的本地访问地址；
     - **「一键提交真实 Git Diff 审查」**：自动拉取已合并分支的真实 `commit_sha` 与 Diff 进入自动审查流程。
2. **实测数据回填交付文档**：
   - 改造 `backend/studio/documents.py` 中交付组文档（《项目完成情况说明书》《需求评审文档》《基础实验评审表》）的提取逻辑：自动填入本次运行的真实产物文件清单、真实 `commit_sha`、真实单测通过率与覆盖率、LangGraph 自愈重试次数及 HITL 审批记录（无真实执行数据时优雅降级为既有占位说明）。

### 3.4 全链路 QA 自动化验收体系

1. **快速 Mock CI 回归套件**：
   - 维护不依赖外网大模型即可高速运行的端到端测试集，完整覆盖：`POST /studio/runs` → 圆桌/设计确认 → 任务规划确认 → L1 动态扇出 → L2 沙箱执行 → HITL 修改重跑 → 自动合并 → 交付文档与源码 ZIP 下载。
2. **真实全链路验收脚本（独立标记，不阻塞快速 CI）**：
   - 编写独立验收脚本（如 `tests/test_e2e_full_pipeline.py`），使用真实 LLM 跑通至少 2 个差异化题材需求（如“匿名投票系统”与“待办看板应用”），自动化断言：
     - 目标磁盘目录文件完整生成；
     - 目标项目自身测试命令退出码为 `0`；
     - 拉起目标项目服务后 `GET /health` 返回 `200 OK`，且核心增删改查 API 返回预期状态码。

---

## 4. 对外协作契约

- 严格遵守第二组发布的 `docs/contracts/execution-to-ui-api.md` 契约，前端不依赖未声明的内部私有状态结构；
- 在第二组真实 SSE 流与多文件接口完成前，先行构建前端可切换的 Mock 数据适配器完成多文件 Monaco Diff 与终端流渲染开发，联调阶段直接切换为真实后端接口。

---

## 5. 必交交付物清单

1. **代码交付**：
   - 升级后的 React Flow / Monaco 前端源码与构建产物（`frontend/built/orchestration-flow.js` & `frontend/built/orchestration-flow.css`）；
   - `backend/studio/documents.py` 交付文档实测指标回填实现；
   - 全链路回归测试及独立真实 E2E 验收脚本（`tests/test_e2e_full_pipeline.py`）。
2. **QA 与演示资产交付**：
   - `docs/qa/e2e-acceptance-checklist.md`（覆盖全流程的功能与异常边界检查清单）；
   - `docs/qa/e2e-verification-report.md`（真实需求跑通后的实测验收报告，记录生成的项目结构、单测通过率、预览验证结果与关键问题记录）；
   - 维护并更新仓库内置完整可二次载入的演示样例（如 `examples/xiaohongshu-mvp/workspace.json`）。

---

## 6. 验收标准（Definition of Done）

- [ ] `frontend/orchestration-flow` 执行 `npm run build` 零报错，`node --check` 与 `node --test` 前端单元测试全部通过。
- [ ] 在 L2 Engineering Inspector 中可以流畅切换同一任务的多个真实代码/测试文件 Diff、实时观看带 ANSI 颜色的终端流，并能在 Monaco 中直接编辑代码或按行添加批注打回，确认后端真实文件已更新。
- [ ] 在「验证交付」页能够一键下载可独立运行的源码 `.zip`、成功启动预览并在新窗口打开使用生成出来的 Web 应用，且三大交付说明书准确显示本次运行的实测文件数、单测通过率与 `commit_sha`。
- [ ] 全量离线回归测试 `python -m pytest tests backend/tests` 100% 通过，且至少 2 个真实题材需求的全链路 E2E 验收脚本完整跑通。
