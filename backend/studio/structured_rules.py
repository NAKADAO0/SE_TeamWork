"""Structured project rules are data only. Gate commands are never invoked here."""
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


def design_constraints(state):
    """Project constraints only. Keep the original IDs for traceability."""
    spec = state.get("spec") or {}
    arch = (state.get("stages", {}).get("architecture", {}).get("draft") or {}).get("architecture") or {}
    detail = state.get("detailed_design") or {}
    rows = []
    def add(source, ref, text, modules):
        if text:
            rows.append(dict(source=source, source_ref=ref, requirement=text,
                             scope=modules or ["*"], applies_to=[s for s in
                             ("architecture", "detailed_design", "planning", "development", "testing")
                             if s != source and not (source == "detailed_design" and s == "architecture")]))
    for r in spec.get("requirements", []):
        add("requirements", r["id"], r.get("acceptance"), [m["id"] for m in spec.get("modules", [])
                                                           if r["id"] in m.get("requirement_ids", [])])
    for c in spec.get("constraints", []):
        if c.get("status") == "specified":
            add("requirements", c["id"], c["detail"], [])
    for item in spec.get("design_items", []):
        if item.get("kind") == "rule":
            add("product", item["id"], item["description"], [m["id"] for m in spec.get("modules", [])
                if set(m.get("requirement_ids", [])) & set(item.get("requirement_ids", []))])
    for i, text in enumerate(arch.get("constraints", []), 1):
        add("architecture", f"ARCH-{i}", text, [])
    for i, text in enumerate(detail.get("invariants", []), 1):
        add("detailed_design", f"INV-{i}", text, [])
    for entity in detail.get("entities", []):
        for i, text in enumerate(entity.get("constraints", []), 1):
            add("detailed_design", f"{entity['name']}-{i}", text, [entity["owner"]])
    return rows


def _design_rules(state, streams):
    rules, scenarios = [], []
    for i, row in enumerate(design_constraints(state), 1):
        rid = f"CONSTRAINT-{i}"
        owner = next((w for w in streams if row["scope"] == [w.title]), None)
        if not owner:
            if streams[-1].layer != "L2":
                streams.append(Stream(id=f"WP{len(streams)+1}", layer="L2", title="集成验收",
                    depends_on=[w.id for w in streams], owned_files=[], gate_note="验证跨模块约束"))
            owner = streams[-1]
        text = row["requirement"]
        check = Criterion(ac_id=rid+".1", given=row["source_ref"], when="执行对应业务操作",
                          then=text, state_or_ui_assertion=text, expected_http_status=None, verify_method="behavior")
        rules.append(Rule(id=rid, title=row["source_ref"], category=row["source"], severity="blocker",
                          workstream=owner.id, requirement=text, mapped_policy_ids=[row["source_ref"]],
                          acceptance_criteria=[check]))
        scenarios.append(Scenario(id=f"SCEN-{i}", name=row["source_ref"], mapped_rules=[rid], key_assertions=text))
    return rules, scenarios


def generate(state):
    design = state["detailed_design"]
    title = design.get("title") or design.get("name") or state["spec"].get("product") or state["id"]
    stack = design.get("target_stack") or {}
    files = {}
    for item in design.get("repo_layout", []):
        files.setdefault(item["owner_module"], []).append(item["path"])
    if design.get("design_version") == 3:
        for module in state["spec"]["modules"]:
            files.setdefault(module["id"], [])
    elif "capabilities" in design:
        for module in design["capabilities"]:
            files.setdefault(module["module_id"], [])
    streams = [Stream(id=f"WP{i}", layer="L1", title=name, depends_on=[], owned_files=paths,
                      gate_note="通过模块测试及关联业务验收")
               for i, (name, paths) in enumerate(files.items(), 1)]
    if design.get("design_version") == 3 or "capabilities" in design:
        rules, scenarios = _design_rules(state, streams)
    else:
        rules, scenarios = _imported_scenarios(design, title, streams)
    return StructuredRules(schema_version="se-project-rules/2.0", project_name=title,
                           executor="SE Studio", source_run_id=state["id"],
                           stack=Stack(**{k: stack.get(k) or "未指定" for k in Stack.model_fields}),
                           non_goals=state.get("spec", {}).get("non_goals") or [], seed_data=[],
                           workstreams=streams, rules=rules, smoke_scenarios=scenarios,
                           quality_gates=[Gate(level="L1", name="项目测试", command=stack.get("test_command") or "manual_review",
                                               pass_criteria="测试通过，全部业务场景满足验收条件")])


def _imported_scenarios(design, title, streams):
    rules, scenarios = [], []
    for i, flow in enumerate((design.get("smoke_scenarios") or []) + (design.get("flows") or []) or
                             [dict(name=title, steps=[design.get("summary") or title])], 1):
        rid = f"FLOW-{i:02}"
        checks = []
        for j, step in enumerate(flow["steps"], 1):
            http = isinstance(step, dict)
            action = f"{step['method']} {step['path']}" if http else step
            status = step["expect_status"] if http else None
            result = f"HTTP {status}，响应符合 {step.get('assert_json', {})}" if http else f"完成「{action}」"
            checks.append(Criterion(ac_id=f"{rid}.{j}", given=flow["name"] + f"，已完成前 {j-1} 步",
                                    when=action, then=result, expected_http_status=status,
                                    state_or_ui_assertion=result, verify_method="live_http_smoke" if http else "manual_or_browser_check"))
        summary = "；".join(f"{a.when} → {a.then}" for a in checks)
        owner = next((w for w in streams if w.title in flow["name"]), None)
        if not owner:
            if not streams or streams[-1].layer != "L2":
                streams.append(Stream(id=f"WP{len(streams)+1}", layer="L2", title="集成验收",
                                      depends_on=[w.id for w in streams], owned_files=[], gate_note="全部业务场景通过"))
            owner = streams[-1]
        rules.append(Rule(id=rid, title=flow["name"], category="business", severity="blocker",
                          requirement=summary, workstream=owner.id, mapped_policy_ids=[], acceptance_criteria=checks))
        scenarios.append(Scenario(id=f"SCEN-{i:02}", name=flow["name"], mapped_rules=[rid], key_assertions=summary))
    return rules, scenarios
