# 全链路 E2E 实测验收报告（修复版 v2）

| 项 | 内容 |
| :--- | :--- |
| 报告版本 | v2.0（2026-12-07 修复版） |
| 编写 | 第三组（Crescent350234） |
| 被测版本 | `origin/main` `7aa6678` + 本交付补丁 |
| 环境 | Windows 11 / Python 3.14.7 / Node 22.23.5 / 无模型密钥 |
| 配套清单 | `e2e-acceptance-checklist.md`（59 条） |

---

## 1 结论摘要

| 段 | 条目 | 通过 | 阻塞/未执行 | 说明 |
| :--- | ---: | ---: | ---: | :--- |
| 1 上游蓝图（fixture） | 9 | **9** | 0 | 仓库自带 fixture，`validate_blueprint.py` 9/9 |
| 1 样例 workspace | 6 | **6** | 0 | `validate_workspace.py` 6/6；实际 load+fanout 7 泳道 |
| 2 L1 扇出 | 5 | **1** | 4 | 同步扇出成功；UI 展开/折叠未做浏览器复核 |
| 3–6 L2 执行/自愈/HITL/合并 | 20 | 0 | 20 | 无模型密钥，未跑完整执行 |
| 7 交付体验 | 7 | 0 | 7 | 代码完成；真实 ZIP/预览未跑 |
| 8 检视器 | 8 | **3** | 5 | 代码完成；首版浏览器验证连接/筛选/复制/滚底；多文件未触发 |
| 9 回归与真实 E2E | 7 | **3** | 4 | 9.1/9.2/9.3 通过；9.4/9.5/9.6/9.7 阻塞 |
| 10 异常边界 | 5 | 0 | 5 | 未执行 |
| **合计** | **61** | **22** | **39** | 首版 9 项通过；修复版新增构建/回归/样例/文档证据 |

**判定：仍不可交付**。原因：真实 L2 执行与真实模型 E2E 未完成；本报告不把未验证项写成通过。

---

## 2 已实测（可复跑）

### 2.1 上游蓝图与演示样例

```text
python tools/validate_blueprint.py docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json
→ 9/9 PASS（fixture：5 需求 / 5 模块 / 4 设计条目 / 29 目录 / 9 接口 / 6 表 / 3 冒烟场景 / 17 任务 / 7 工作包 / 层级 0,1,2）

python tools/validate_workspace.py examples/xiaohongshu-mvp/workspace.json
→ 6/6 PASS（顶层字段、5 个蓝图字段、17 任务、7 工作包、12 事件、revision=1）

POST /studio/samples/xiaohongshu/load → 201
POST /studio/runs/{rid}/orchestration-preview → 200
GET  /studio/runs/{rid}/orchestration-dsl
→ fanout_state.completed=true, fanout_count=7, swimlanes=7
```

样例修复语义核对：与仓库原版相比仅新增 `target_stack / repo_layout / api_contracts / db_ddl / smoke_scenarios`、`schema` 升级和 `note`；12 条事件未变。

用户提供的 `D:\软件工程实践\xiaohongshu-mvp-blueprint.fixture.json` 也已完成验证：**9/9 PASS**，与仓库内置 fixture 语义一致（0 处差异）；交付样例的五个蓝图字段与之一一相等。详见 `fixture-validation-2026-12-07.md`。

### 2.2 构建与测试

```text
cd frontend/orchestration-flow && npm install && npm run build
→ ✓ built in 11.40s（零报错；产物 88 文件，6.1 MB）

python -m pytest tests backend/tests -q
→ 205 passed, 2 skipped, 47 subtests passed in 121s
（2 skipped = tests/test_e2e_full_pipeline.py，无密钥）

npm test
→ 54 passed, 0 failed
（新增 orchestration-inspector-utils.test.mjs：ANSI 解析/级别/筛选/files_diff/批注过滤）
```

### 2.3 三份交付文档指标

```text
GET /studio/runs/{rid}/documents → 200
completion_report      : 真实执行指标=True（未执行时为占位说明）
requirements_review    : 真实执行指标=True（未执行时为占位说明）
experiment_review      : 真实执行指标=True（未执行时为占位说明）
```

### 2.4 L2 执行控制（代码/接口级）

- 新增 `POST /studio/runs/{rid}/orchestration-pause`；空闲执行返回 409「当前执行不能暂停」，符合预期。
- 前端 L2 工具栏新增「▶ 启动并行沙箱执行 / ⏸ 暂停执行 / ▶ 继续执行」与状态徽标；轮询 `/orchestration-execution`，执行结束后刷新 DSL。
- 修复 `real_projection()`：扇出泳道保留，执行状态合并到任务；`tests/test_execution_projection.py` 2 项通过。
- 扇出改为同步 `/orchestration-preview`，不再启动真实执行。

---

## 3 未执行/阻塞

| 项 | 原因 |
| :--- | :--- |
| 完整 L2 沙箱执行（3–6 段） | 本机无 `PM_BASE_URL / PM_API_KEY / PM_MODEL` |
| 真实源码 ZIP / 预览 | 依赖集成门禁通过 |
| 两个真实题材 E2E（9.4/9.5） | 同上；脚本无密钥 skip=2 |
| 多文件 Diff 真实切换 | 样例任务均为单文件；需真实多文件 `files_diff` |
| 异常边界（10 段） | 未构造路径穿越/命令注入/重启恢复等场景 |

> 配置密钥后按 §6 执行；E2E 已补 `smoke_scenarios` 的 CRUD 状态码断言。

---

## 4 修复版与首版的差异

| 项 | 首版 | 修复版 |
| :--- | :--- | :--- |
| 构建 | 未执行 | 11.40s 通过，含 built 产物 |
| 后端回归 | 未执行 | 205 passed / 2 skipped |
| 前端测试 | 未执行 | 54 passed（含新增 5 项） |
| 三份文档指标 | 仅 1 份 | 3 份均接入 |
| L2 执行控制 | 缺 | 启动/暂停/继续 + pause API |
| 扇出/执行 | 混用异步接口 | 同步扇出；执行显式 |
| E2E CRUD 断言 | 缺 | 新增 smoke 断言 |
| QA 报告 | 自相矛盾 | 重写并如实标注 |

---

## 5 关键缺陷与修复

1. **执行态覆盖扇出状态**（`execution_api.py`）：已修复；保留 7 条泳道，合并执行状态；单元测试防回归。
2. **异步扇出误读**（`OrchestrationApp.jsx`）：已改为同步 `/orchestration-preview`；真实执行只由按钮触发。
3. **三份文档只回填一份**（`documents.py`）：已补齐；文档测试覆盖有/无执行数据两种分支。
4. **缺构建产物**：本包补齐 `frontend/built/`（88 文件）。

---

## 6 配置密钥后的补跑步骤

```powershell
$env:PM_BASE_URL="https://api.deepseek.com/v1"
$env:PM_API_KEY="sk-..."
$env:PM_MODEL="deepseek-chat"
$env:E2E_ALLOW_REAL="1"

python -m pytest tests/test_e2e_full_pipeline.py -v -s
```

两个题材：匿名投票系统、待办任务看板。每条用例会断言：

- 产物文件落盘；
- 目标项目测试 `exit_code=0` 且有通过用例；
- 真实 `commit_sha`；
- 源码 ZIP 内容；
- 预览 `/health`；
- **`smoke_scenarios` 的 HTTP 状态码**（含核心写操作）。

跑完后把结果与日志回填本报告 §1/§3，并把 DoD-2/3/4 的 ⬜/🟡 改为 ✅/❌。

---

## 7 附：可复跑命令

```powershell
# 补丁
git apply --stat change.patch
git apply --check change.patch

# 构建
cd frontend/orchestration-flow
npm install
npm run build

# 回归（在仓库根目录）
cd ../..
python -m pytest tests backend/tests -q
npm test

# QA 工具
python tools/validate_blueprint.py docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json
python tools/validate_workspace.py examples/xiaohongshu-mvp/workspace.json
python tools/scan_secrets.py .
```
