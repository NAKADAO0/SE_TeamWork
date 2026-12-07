# 第三组验收报告（修复版 v2）

| 项 | 内容 |
| :--- | :--- |
| 报告版本 | v2.0（2026-12-07 修复版） |
| 编写 | 第三组（Crescent350234） |
| 对应文档 | `第三组-前端可视化与全链路QA组-任务要求与交付文档` §6 |
| 配套材料 | `e2e-acceptance-checklist.md`、`e2e-verification-report.md`、`修复说明.md` |

---

## 1 DoD 逐条对照

| DoD | 判定 | 依据 |
| :--- | :--- | :--- |
| DoD-1 构建与前端单测 | 🟡 构建通过、54 项前端测试通过；纯 JS 的 `node --check` 通过；JSX 由 vite 编译覆盖 | `npm run build` 11.40s 零报错；`npm test` 54 passed；`node --check` 纯 JS 通过 |
| DoD-2 Inspector 全链路 | ⬜ 代码完成，未完成真实 L2 验收 | 多文件 Diff / SSE / HITL 代码存在；样例任务单文件；未跑完整沙箱执行 |
| DoD-3 验证交付闭环 | ⬜ 代码完成，未完成真实交付验收 | 三按钮与三份文档指标已实现；真实 ZIP/预览未跑 |
| DoD-4 回归与真实 E2E | 🟡 离线回归通过；真实 E2E 未跑 | `pytest` 205 passed / 2 skipped；E2E 无密钥 skip=2 |

**结论：0 项完全达成，2 项部分达成（DoD-1/DoD-4 的离线部分），2 项未达成（DoD-2/DoD-3）。**
与首版不同：不再写“0/4 已验证”这类过期结论，也不再声称已全部通过。

---

## 2 可复现证据

```text
# 构建
npm run build → ✓ built in 11.40s

# 后端
pytest tests backend/tests -q
→ 205 passed, 2 skipped, 47 subtests passed in 121s

# 前端
npm test → 54 passed, 0 failed

# 样例
load=201；fanout completed=true / fanout_count=7 / swimlanes=7
三份交付文档均含「真实执行指标」（无执行数据时占位降级）

# QA 工具
validate_blueprint.py 对仓库 fixture → 9/9 PASS
validate_workspace.py 对样例 → 6/6 PASS
scan_secrets.py → 0 命中
```

---

## 3 未达成项与阻塞原因

### DoD-2 Inspector

| 子项 | 状态 | 原因 |
| :--- | :--- | :--- |
| 多文件 Diff 切换 | ⬜ | 代码支持 `files_diff`，但样例任务均为单文件，未触发真实多文件数据 |
| ANSI 终端流 | 🟡 | 代码完成；首版浏览器实测通过连接/筛选/复制/滚底；断线重连未验 |
| Monaco 编辑写回 | ⬜ | HITL payload 带 `file_path`，但未验证后端文件真实更新 |
| 行级批注打回 | ⬜ | 未做真实执行验证 |

### DoD-3 验证交付

| 子项 | 状态 | 原因 |
| :--- | :--- | :--- |
| 源码 zip 下载 | ⬜ | 按钮/接口代码完成；需完整执行 |
| 预览启动与新窗口打开 | ⬜ | 需集成门禁通过 |
| 三份说明书实测指标 | 🟡 | 三份均已接入指标章节；无真实执行数据时为降级说明 |

### DoD-4 真实 E2E

- 离线回归：**通过**（205 passed / 2 skipped）。
- 两个真实题材（匿名投票 / 待办看板）：**未跑**，因为本机没有 `PM_BASE_URL / PM_API_KEY / PM_MODEL`。
- E2E 已补 `smoke_scenarios` CRUD 断言（解析占位符、断言状态码、要求至少一次写操作），但必须在配置密钥后才能产生真实证据。

---

## 4 本次已修复的代码问题

1. `real_projection()` 执行态覆盖扇出状态 → 保留扇出泳道，合并执行状态；新增单元测试。
2. `postFanout` 误用异步执行接口 → 改同步 `/orchestration-preview`；执行改为显式按钮。
3. 缺 L2 执行/暂停控制 → 新增按钮与 `POST /orchestration-pause`。
4. 三份文档只回填一份指标 → 三份均接入。
5. E2E 缺 CRUD 断言 → 新增 smoke 断言与占位符解析测试。
6. 缺构建产物 → 补齐 `frontend/built/`（88 文件）。
7. 缺前端专项测试 → 新增 5 项 Inspector 工具测试。
8. QA 报告矛盾 → 重写本报告与验证报告。
9. 校验工具路径错误 → 新增 `validate_workspace.py`，修正说明。

---

## 5 下一步（配置模型后）

1. 配置 `PM_*` 与 `E2E_ALLOW_REAL=1`；
2. 跑 `tests/test_e2e_full_pipeline.py` 两个题材；
3. 跑一次完整 L2 沙箱执行，验证多文件 Diff、HITL 写回、ZIP/预览；
4. 把结果回填本报告与 `e2e-verification-report.md`，把 🟡/⬜ 改为 ✅/❌；
5. 通过后再提交 PR 合并。
