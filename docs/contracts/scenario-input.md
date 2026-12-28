# 场景输入契约（ScenarioInput）

`ScenarioInput` 是进入 Studio **规划之前**的人工权威输入契约，用来描述：
项目背景、业务规则、功能/非功能/合规需求、技术约束、目标技术栈、编码/测试规范、
交付要求和待确认事项。

它不替代下游的 `DesignSpec` / `TaskPlan` / `ExecutionPlan`，而是作为后续“场景编译器 /
规划器”的标准化上游输入。

## 1. 契约位置

| 项 | 路径 |
| :--- | :--- |
| Python 模型 | `backend/app/contracts/scenario.py` |
| 导出的 JSON Schema | `backend/app/contracts/schema/scenario_input.schema.json` |
| 校验器 | `backend/app/validation/scenario.py` |
| 命令行校验 | `tools/validate_scenario.py` |
| 测试样例 | `examples/scenarios/` |
| 自动化测试 | `backend/tests/test_scenario_contract.py` |

Schema 与模型保持单一来源：修改模型后执行：

```bash
python -m backend.app.contracts.export_schema --write
python -m backend.app.contracts.export_schema --check
```

## 2. 根结构

```text
ScenarioInput
├── schema_version       "1.0"
├── scenario_id          场景稳定编号
├── version              场景修订号（>= 1）
├── title
├── project_type         greenfield | existing_project | feature_iteration
├── background           项目背景 / 目标 / 相关方 / 术语表
├── business_logic       核心业务流程、状态流转与关键交互
├── business_rules[]     业务规则（statement / acceptance / requirement_ids）
├── requirements[]       功能 / 非功能 / 合规需求
├── constraints[]        技术栈 / 平台 / 安全 / 基础设施 / 交付 / 编码规范
├── target_stack         语言、平台、后端、前端、数据库、部署方式
├── coding_standards     语言、风格指南、规范规则（must / should / may）
├── delivery             产物、测试策略、质量门禁、CI、审查要求
├── assumptions[]        假设及确认状态
├── open_questions[]     待确认问题（可标记 blocking）
├── out_of_scope[]       明确排除项
└── source_documents[]   原始资料元数据
```

### 业务规则

每条规则包含：

- `id`：如 `BR-BOOK-01`；
- `title`、`statement`、`acceptance`；
- `priority`：`P0`–`P3`；
- `category`：`invariant` / `workflow` / `validation` / `policy` / `compliance`；
- `requirement_ids`：受该规则约束的需求编号。

### 需求

每条需求包含：

- `id`、`title`、`goal`、`acceptance`；
- `category`：`functional` / `non_functional` / `compliance`；
- `priority`：`P0`–`P3`；
- `business_rule_ids`：必须满足的业务规则。

### 编码规范

`coding_standards.rules[]` 的每条规则包含：

- `id`、`category`、`level`（`must` / `should` / `may`）；
- `requirement`：规范正文；
- `applies_to`：适用文件 glob；
- `correct_example` / `wrong_example`；
- `forbidden_patterns`：可执行的正则禁止模式。

## 3. 校验规则

`validate_scenario_input(document)` 先按 JSON Schema 校验结构，再校验语义引用：

| 错误码 | 含义 |
| :--- | :--- |
| `FIELD_REQUIRED` / `FIELD_TYPE` / `FIELD_UNKNOWN` | 结构错误 |
| `SCENARIO_REQUIREMENT_ID_DUPLICATE` | 需求编号重复 |
| `SCENARIO_BUSINESS_RULE_ID_DUPLICATE` | 业务规则编号重复 |
| `SCENARIO_CONSTRAINT_ID_DUPLICATE` | 约束编号重复 |
| `SCENARIO_STANDARD_RULE_ID_DUPLICATE` | 编码规范编号重复 |
| `SCENARIO_RULE_REQUIREMENT_UNKNOWN` | 业务规则引用了不存在的需求 |
| `SCENARIO_REQUIREMENT_RULE_UNKNOWN` | 需求引用了不存在的业务规则 |

Schema 校验失败时不会继续做引用校验，避免在非法结构上产生噪声。

## 4. 测试样例

| 文件 | 期望结果 |
| :--- | :--- |
| `examples/scenarios/campus-secondhand.json` | PASS（Python/FastAPI 校园二手书） |
| `examples/scenarios/erp-desktop.json` | PASS（Windows C#/WinForms ERP） |
| `examples/scenarios/invalid/missing-coding-standards.json` | FAIL：`FIELD_REQUIRED` |
| `examples/scenarios/invalid/unknown-business-rule.json` | FAIL：`SCENARIO_REQUIREMENT_RULE_UNKNOWN` |

执行：

```powershell
python tools/validate_scenario.py examples/scenarios/campus-secondhand.json
python tools/validate_scenario.py examples/scenarios/invalid
python -m unittest backend.tests.test_scenario_contract -v
```

## 5. 后续接入方向

当前已完成契约、Schema、校验器、样例与测试；后续应接入：

1. Studio 输入阶段：支持 JSON/YAML 导入、自由文本抽取、人工确认；
2. 场景确认后生成/合并 `PROJECT_DEV_SPEC`，规划前冻结人工规范；
3. planner 读取 `ScenarioInput` 并生成 `TaskPlan`，任务引用需求、业务规则和规范 ID；
4. 规划校验器检查需求、业务规则、非功能约束、编码规范的覆盖；
5. 将同一契约传入执行、QA、代码审查与 Git Delivery 门禁。
