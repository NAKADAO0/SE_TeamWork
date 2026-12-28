"""Structured project rules are data only. Gate commands are never invoked here."""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Stack(Record):
    backend: Text
    frontend: Text
    database: Text
    middleware: Text


class Seed(Record):
    role: Text
    username: Text
    password: Text
    note: Text


class Stream(Record):
    id: Text
    layer: Text
    title: Text
    depends_on: list[Text]
    owned_files: list[Text]
    gate_note: Text


class Criterion(Record):
    ac_id: Text
    given: Text
    when: Text
    then: Text
    expected_http_status: Annotated[int, Field(ge=100, le=599)] | None
    state_or_ui_assertion: Text
    verify_method: Text


class Rule(Record):
    id: Text
    category: Text
    severity: Literal["blocker", "error", "warning"]
    workstream: Text
    mapped_policy_ids: list[Text]
    title: Text
    requirement: Text
    acceptance_criteria: list[Criterion] = Field(min_length=1)


class Gate(Record):
    level: Text
    name: Text
    command: Text
    pass_criteria: Text


class Scenario(Record):
    id: Text
    name: Text
    mapped_rules: list[Text]
    key_assertions: Text


class StructuredRules(Record):
    schema_version: Text = Field(pattern=r"^.+-rules/2\.0$")
    project_name: Text
    executor: Text
    source_run_id: Text
    stack: Stack
    non_goals: list[Text]
    seed_data: list[Seed]
    workstreams: list[Stream] = Field(min_length=1)
    rules: list[Rule] = Field(min_length=1)
    quality_gates: list[Gate] = Field(min_length=1)
    smoke_scenarios: list[Scenario] = Field(min_length=1)

    @model_validator(mode="after")
    def references(self):
        for items in (self.workstreams, self.rules, self.smoke_scenarios):
            if len({item.id for item in items}) != len(items):
                raise ValueError("工作包、规则或场景编号重复")
        from .contract_gate import test_name
        names = [test_name(a.ac_id) for r in self.rules for a in r.acceptance_criteria]
        if len(set(names)) != len(names):
            raise ValueError("验收编号重复或对应测试名冲突")
        streams = {w.id for w in self.workstreams}
        rules = {r.id for r in self.rules}
        for w in self.workstreams:
            if set(w.depends_on) - (streams - {w.id}):
                raise ValueError(f"{w.id} 的依赖无效")
        for r in self.rules:
            if r.workstream not in streams:
                raise ValueError(f"{r.id} 的工作包不存在")
        for s in self.smoke_scenarios:
            if set(s.mapped_rules) - rules:
                raise ValueError(f"{s.id} 引用了未知规则")
        return self

    def policies(self):
        for rule in self.rules:
            checks = "；".join(f"{a.given} → {a.when} → {a.then}（{a.state_or_ui_assertion}）"
                              for a in rule.acceptance_criteria)
            yield dict(rule_id="PROJECT-" + rule.id, title=rule.title,
                       severity="error",
                       requirement=rule.requirement + "；验收：" + checks,
                       correct_example=checks, wrong_example="未满足：" + rule.requirement,
                       detailed_error_reason="违反项目规则 " + rule.id,
                       fix_suggestion=rule.requirement, enabled=True,
                       enforcement="contract_gate", checker="manual", source="structured")


def generate(state):
    design = state["detailed_design"]
    title = design.get("title") or design.get("name") or state["spec"].get("product") or state["id"]
    stack = design.get("target_stack") or {}
    files = {}
    for item in design.get("repo_layout", []):
        files.setdefault(item["owner_module"], []).append(item["path"])
    streams = [Stream(id=f"WP{i}", layer="L1", title=name, depends_on=[], owned_files=paths,
                      gate_note="通过模块测试及关联业务验收")
               for i, (name, paths) in enumerate(files.items(), 1)]
    rules, scenarios = [], []
    # A V3 legacy API-only blueprint already maps each concrete HTTP scenario
    # to the confirmed requirements. Logical flow prose is design evidence,
    # not an additional browser test. Keep every real step and source contract;
    # only use this projection when the design explicitly declares no UI.
    api_only = (state.get("design_flow") == "v3" and design.get("design_version") == 3
                and stack.get("backend") == "fastapi" and not design.get("engineering_v2")
                and str(stack.get("frontend") or "").strip().lower() in ("none", "api-only", "无")
                and not design.get("ui_acceptance") and not any(r.get("role") == "frontend" for r in design.get("repo_layout", []))
                and not any(item.get("kind") == "page" for item in state.get("spec", {}).get("design_items", [])))
    flows = (design.get("smoke_scenarios") or []) + (design.get("flows") or [])
    if api_only:
        flows = design.get("smoke_scenarios") or []
        requirements = {r["id"]: r for r in state["spec"]["requirements"]}
        mapping = design.get("scenario_requirements") or {}
        if (not flows or set(mapping) != {f["name"] for f in flows}
                or set().union(*map(set, mapping.values())) != set(requirements)
                or any(not ids for ids in mapping.values())):
            raise ValueError("V3 HTTP 场景与全部已确认需求的映射不完整，先修订工程设计")
    for i, flow in enumerate(flows or [dict(name=title, steps=[design.get("summary") or title])], 1):
        rid = f"FLOW-{i:02}"
        checks = []
        for j, step in enumerate(flow["steps"], 1):
            http = isinstance(step, dict)
            action = f"{step['method']} {step['path']}" if http else step
            status = step["expect_status"] if http else None
            result = f"完成「{action}」"
            if http:
                result = f"HTTP {status}"
                if step.get("assert_json"):
                    result += f"，响应符合 {step['assert_json']}"
            given = flow["name"] + f"，已完成前 {j-1} 步"
            if api_only and http and step.get("json") is not None:
                given += "，明确请求体：" + json.dumps(step["json"], ensure_ascii=False, sort_keys=True)
            checks.append(Criterion(ac_id=f"{rid}.{j}", given=given,
                                    when=action, then=result, expected_http_status=status,
                                    state_or_ui_assertion=result, verify_method="live_http_smoke" if http else "manual_or_browser_check"))
        summary = "；".join(f"{a.when} → {a.then}" for a in checks)
        source_summary = summary
        if api_only:
            ids = mapping[flow["name"]]
            source_summary += "；本场景与其他映射场景共同覆盖的已确认需求：" + "；".join(
                f"{key} {requirements[key]['goal']}；验收：{requirements[key]['acceptance']}" for key in ids)
            related = [row for row in design.get("flows", []) if set(row.get("requirement_ids", [])) & set(ids)]
            if related:
                source_summary += "；关联逻辑流程（设计审查依据）：" + "；".join(
                    row["name"] + "：" + " → ".join(row["steps"]) for row in related)
        owner = next((w for w in streams if w.title in flow["name"]), None)
        if not owner:
            if not streams or streams[-1].layer != "L2":
                streams.append(Stream(id=f"WP{len(streams)+1}", layer="L2", title="集成验收",
                                      depends_on=[w.id for w in streams], owned_files=[], gate_note="全部业务场景通过"))
            owner = streams[-1]
        rules.append(Rule(id=rid, title=flow["name"], category="business", severity="blocker",
                          requirement=source_summary, workstream=owner.id, mapped_policy_ids=[], acceptance_criteria=checks))
        scenarios.append(Scenario(id=f"SCEN-{i:02}", name=flow["name"], mapped_rules=[rid], key_assertions=summary))
    return StructuredRules(schema_version="se-project-rules/2.0", project_name=title,
                           executor="SE Studio", source_run_id=state["id"],
                           stack=Stack(**{k: stack.get(k) or "未指定" for k in Stack.model_fields}),
                           non_goals=state.get("spec", {}).get("non_goals") or [], seed_data=[],
                           workstreams=streams, rules=rules, smoke_scenarios=scenarios,
                           quality_gates=[Gate(level="L1", name="项目测试", command=stack.get("test_command") or "manual_review",
                                               pass_criteria="测试通过，全部业务场景满足验收条件")])
