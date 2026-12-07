# 用户提供蓝图 Fixture 验证记录

| 项 | 内容 |
| :--- | :--- |
| 验证日期 | 2026-12-07 |
| 验证对象 | `D:\软件工程实践\xiaohongshu-mvp-blueprint.fixture.json` |
| 文件大小 | 71,223 bytes |
| SHA-256 | `e345c92e11c33b17ad2ffd286c366eef80a64c10b9bda520bf4c25de6a2f84c9` |
| 验证工具 | 修复版 `tools/validate_blueprint.py` |
| 结论 | **9/9 PASS** |

## 1 执行命令

```powershell
cd D:\软件工程实践\第三组-Lab3交付-20261207\_lab3_deliverables
python tools/validate_blueprint.py D:\软件工程实践\xiaohongshu-mvp-blueprint.fixture.json
```

## 2 校验结果

```text
1.1  蓝图五项字段完整            PASS   五项均非空
1.2  目录树字段齐全且路径唯一    PASS   29 条，缺字段 0 条，重复路径 0 个
1.3  接口契约字段精确            PASS   9 条，字段不全 0 条
1.4  冒烟场景 ≥3 且结构完整      PASS   3 条，结构不全 0 条
1.5  任务绑定文件且路径已规划    PASS   17 个任务，应绑未绑 0，越界路径 0，缺字段 0
1.6  同层工作包文件互斥          PASS   无交集冲突
1.7  工作包 4–8 个且分层稳定     PASS   7 个工作包，层级 [0, 1, 2]
A1   需求/模块/设计引用无悬空    PASS   全部可解析
A2   每条需求都有任务覆盖        PASS   5 条需求全覆盖
----------------------------------------------------------------------
合计 9 项：通过 9，失败 0
```

## 3 结构摘要

| 维度 | 数量 |
| :--- | ---: |
| 需求 | 5 |
| 模块 | 5 |
| 设计条目 | 4 |
| 目录树条目 | 29 |
| 接口契约 | 9 |
| 数据库表 | 6 |
| 冒烟场景 | 3 |
| 任务 | 17 |
| 工作包 | 7（层级 0 / 1 / 2） |

## 4 与仓库内置 fixture / 交付样例的一致性

- 与 `origin/main` 的 `docs/contracts/fixtures/xiaohongshu-mvp-blueprint.fixture.json` **语义完全一致**（递归字段比较 0 处差异）；SHA-256 不同仅因序列化/换行差异。
- 交付样例 `examples/xiaohongshu-mvp/workspace.json` 的 `detailed_design` 五项与用户 fixture **逐项相等**：
  - `target_stack`：相同
  - `repo_layout`：29 条，相同
  - `api_contracts`：9 条，相同
  - `db_ddl`：6 条，相同
  - `smoke_scenarios`：3 条，相同
- 交付样例 `validate_workspace.py`：6/6 PASS（顶层字段、5 个蓝图字段、17 任务、7 工作包、12 事件、revision=1）。
- 修复版实际载入该样例后扇出：`completed=true / fanout_count=7 / swimlanes=7`。

## 5 结论

用户提供的 `xiaohongshu-mvp-blueprint.fixture.json` 通过全部 9 项蓝图校验；交付样例的五个工程蓝图字段与该 fixture 一致，样例可正常载入并扇出 7 条泳道。无需修改 fixture 或样例。
