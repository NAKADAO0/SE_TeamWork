# 场景输入契约测试样例

本目录给出 `ScenarioInput` 契约（`backend/app/contracts/scenario.py`）的可运行样例：

| 文件 | 用途 | 期望 |
| :--- | :--- | :--- |
| `campus-secondhand.json` | 新项目（校园二手书平台）：背景、业务规则、功能/非功能需求、Python 编码规范 | PASS |
| `erp-desktop.json` | 存量/桌面项目（跨境电商 ERP 桌面版）：Windows/C# 5 约束、WinForms 规范 | PASS |
| `invalid/missing-coding-standards.json` | 缺少必填 `coding_standards` | FAIL（结构校验） |
| `invalid/unknown-business-rule.json` | 需求引用不存在的业务规则 `BR-NOT-FOUND` | FAIL（引用校验） |

## 校验方式

在仓库根目录执行：

```powershell
python tools/validate_scenario.py examples/scenarios/campus-secondhand.json
python tools/validate_scenario.py examples/scenarios
python -m backend.app.contracts.export_schema --check
```

或运行契约测试：

```powershell
python -m unittest backend.tests.test_scenario_contract -v
```

## 契约结构

`ScenarioInput` 根字段：

```text
schema_version / scenario_id / version / title / project_type
background            # 项目背景、目标、相关方、术语表
business_logic        # 核心业务流程、状态流转与关键交互
business_rules[]      # 业务规则：statement / acceptance / requirement_ids
requirements[]        # functional / non_functional / compliance，含验收口径与关联规则
constraints[]         # stack / platform / security / infrastructure / delivery / coding_standard
target_stack          # language / platform / backend / frontend / database / deployment
coding_standards      # language / style_guide / rules[]（must/should/may + 正反例 + forbidden_patterns）
delivery              # artifacts / test_strategy / quality_gates / ci / review
assumptions[]         # 假设与确认状态
open_questions[]      # 待确认问题及是否阻塞
out_of_scope[]        # 明确排除项
source_documents[]    # 原始资料元数据
```

Schema 文件：`backend/app/contracts/schema/scenario_input.schema.json`。

> 该契约是规划前的上游场景输入；目前只完成契约、Schema、校验、样例与测试，
> 后续再接入 Studio 主流程中的场景抽取、确认与 planner 转换。
