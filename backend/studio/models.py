"""Strict, bounded public outputs from new collaboration calls."""
import json
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from .blueprint import Engineering, compile_engineering

class Role(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=80)
    focus: str = Field(min_length=1, max_length=400)

class Specialists(BaseModel):
    roles: list[Role] = Field(default_factory=list, max_length=2)

class ProposalSection(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=12000)
    requirement_ids: list[str] = Field(default_factory=list, max_length=80)

class Reply(BaseModel):
    proposal_id: str
    position: Literal["agree", "object", "supplement"]
    reason: str = Field(min_length=1, max_length=4000)
    change: str = Field(default="", max_length=4000)

class Alternatives(BaseModel):
    issue: str = Field(min_length=1, max_length=300)
    options: list[str] = Field(min_length=2, max_length=3)


class BallotChoice(BaseModel):
    motion: str
    choice: int = Field(ge=0, le=3)
    reason: str = Field(min_length=1, max_length=600)


class Ballot(BaseModel):
    summary: str = Field(min_length=1, max_length=1000)
    votes: list[BallotChoice]


class Proposal(BaseModel):
    alternatives: Alternatives | None = None
    summary: str = Field(min_length=1, max_length=12000)
    sections: list[ProposalSection] = Field(min_length=1, max_length=12)
    replies: list[Reply] = Field(default_factory=list, max_length=20)
    evidence: list[str] = Field(default_factory=list, max_length=30)
    risks: list[str] = Field(default_factory=list, max_length=30)
    questions: list[str] = Field(default_factory=list, max_length=5)
    disagreements: list[str] = Field(default_factory=list, max_length=30)

class Decision(BaseModel):
    proposal_id: str
    disposition: Literal["accepted", "rejected", "needs_evidence"]
    reason: str

class DecisionOption(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)

class RequirementReference(BaseModel):
    team_detail: Literal["test_setup", "document_maintenance", "implementation_detail"] | None = Field(default=None, exclude_if=lambda v: v is None)
    constraint_quote: str = Field(default="", exclude_if=lambda v: not v)
    requirement_ids: list[str] = Field(default_factory=list)
    project_level: bool = False

class DecisionRequest(RequirementReference):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
    question: str = Field(min_length=1, max_length=2000)
    topic_key: str = Field(default="", max_length=120)
    category: Literal["ordinary", "scope", "acceptance", "constraint"] = "scope"
    recommendation: str = Field(default="", max_length=2000)
    options: list[DecisionOption] = Field(default_factory=list, max_length=4)
    impact: str = Field(default="", max_length=2000)

class AIDecision(BaseModel):
    question: str
    choice: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    impact: str
    topic_key: str = ""

class Synthesis(BaseModel):
    summary: str = Field(min_length=1)
    spec: dict[str, Any]
    requirement_keywords: list[str] = Field(default_factory=list, max_length=24)
    product_keywords: list[str] = Field(default_factory=list, max_length=24)
    assumptions: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list, max_length=5)
    disagreements: list[str] = Field(default_factory=list)
    decision_requests: list[DecisionRequest] = Field(default_factory=list, max_length=5)
    decisions: list[Decision] = Field(default_factory=list)
    ai_decisions: list[AIDecision] = Field(default_factory=list, max_length=30)

class Issue(RequirementReference):
    question: str = ""
    impact: str = ""
    options: list[DecisionOption] = Field(default_factory=list)
    team_can_complete: bool = False
    category: Literal["ordinary", "scope", "acceptance", "constraint", "technical"] = "technical"
    id: str
    severity: Literal["blocking", "warning"]
    message: str
    requires_user: bool = False

class VerifiedAnswer(BaseModel):
    issue_id: str
    evidence: str = Field(min_length=1)

class Review(BaseModel):
    verified_answers: list[VerifiedAnswer] | None = Field(default=None, exclude_if=lambda value: value is None)
    summary: str
    passed: bool
    issues: list[Issue] = Field(default_factory=list)

class DesignChapter(BaseModel):
    title: str = Field(min_length=1)
    paragraphs: list[str] = Field(min_length=1)


class TermItem(BaseModel):
    term: str = Field(min_length=1)
    definition: str = Field(min_length=1)


class DesignIntro(BaseModel):
    purpose: str = Field(min_length=1)
    terms: list[TermItem] = Field(default_factory=list)


class ModuleOverview(BaseModel):
    scope: str = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)


class DataField(BaseModel):
    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    required: bool = True
    description: str = Field(min_length=1)


class DataEntity(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""
    fields: list[DataField] = Field(min_length=1)


class InterfaceDesign(BaseModel):
    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    input_params: list[str] = Field(default_factory=list)
    output_result: str = Field(min_length=1)
    error_codes: list[str] = Field(default_factory=list)


class ProcessFlow(BaseModel):
    name: str = Field(min_length=1)
    steps: list[str] = Field(min_length=1)
    exception_branches: list[str] = Field(default_factory=list)


class TargetStack(BaseModel):
    language: str = "python3.12"
    backend: str = "fastapi"
    database: str = "sqlite"
    frontend: str = "vanilla-web"
    install_command: str = "pip install -r requirements.txt"
    test_command: str = "python -m pytest -q"
    start_command: str = "uvicorn app.main:app --host 127.0.0.1 --port {port}"


class RepoLayoutItem(BaseModel):
    path: str = Field(min_length=1)
    role: Literal["scaffold", "contract", "backend", "frontend", "test"]
    owner_module: str = Field(min_length=1)
    responsibility: str = Field(min_length=1)


    @field_validator("path")
    @classmethod
    def concrete_path(cls, value: str) -> str:
        from pathlib import Path
        from .sandbox import resolve_file

        if "..." in value.split("/"):
            raise ValueError("repo_layout 必须使用完整包名和具体路径，请展开 ...")
        resolve_file(Path.cwd(), value)
        return value


class ApiContract(BaseModel):
    name: str = Field(min_length=1)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1)
    auth_required: bool = False
    request_schema: dict[str, Any] = Field(default_factory=dict)
    response_schema: dict[str, Any] = Field(default_factory=dict)
    error_codes: list[str] = Field(default_factory=list)


def interface_view(contract):
    """Render the compatibility view used by existing design readers."""
    return dict(name=contract["name"], path=f"{contract['method']} {contract['path']}",
                input_params=[json.dumps(contract.get("request_schema", {}), ensure_ascii=False)],
                output_result=json.dumps(contract.get("response_schema", {}), ensure_ascii=False),
                error_codes=contract.get("error_codes", []))


class DbTableDdl(BaseModel):
    table: str = Field(min_length=1)
    sql: str = Field(min_length=1)
    indexes: list[str] = Field(default_factory=list)


class SmokeStep(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1)
    json_body: dict[str, Any] | None = Field(default=None, alias="json")
    expect_status: int = Field(ge=100, le=599)
    assert_json: dict[str, Any] = Field(default_factory=dict)


class SmokeScenario(BaseModel):
    test_id: str | None = Field(default=None, min_length=1, exclude_if=lambda x: x is None)
    name: str = Field(min_length=1)
    steps: list[SmokeStep] = Field(min_length=1)


class DetailedDesign(BaseModel):
    engineering_v2: Engineering | None = Field(default=None, exclude_if=lambda x: x is None)
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    introduction: DesignIntro
    overview: ModuleOverview
    entities: list[DataEntity] = Field(default_factory=list)
    interfaces: list[InterfaceDesign] = Field(default_factory=list)
    flows: list[ProcessFlow] = Field(min_length=1)
    target_stack: TargetStack
    repo_layout: list[RepoLayoutItem] = Field(min_length=1)
    api_contracts: list[ApiContract] = Field(default_factory=list)
    db_ddl: list[DbTableDdl] = Field(default_factory=list)
    smoke_scenarios: list[SmokeScenario] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def derive_interface_view(cls, data):
        # Keep imported legacy documents intact, including non-HTTP interfaces.
        if not isinstance(data, dict) or data.get("interfaces") or not data.get("api_contracts"):
            return data
        contracts = [ApiContract.model_validate(item) for item in data["api_contracts"]]
        endpoints = {(c.method, c.path) for c in contracts}
        if len(endpoints) != len(contracts):
            raise ValueError("同一 HTTP 方法和路径只能定义一次")
        return {**data, "interfaces": [interface_view(c.model_dump()) for c in contracts]}

    @model_validator(mode="before")
    @classmethod
    def select_stack(cls, data):
        if isinstance(data, dict) and data.get("engineering_v2") is not None:
            return {**data, "target_stack": dict(backend="multi-component", language="",
                    database="", frontend="", install_command="", start_command="", test_command="")}
        return data

    @model_validator(mode="after")
    def validate_engineering(self):
        if self.engineering_v2 is not None:
            compile_engineering(self.engineering_v2, layout=[r.model_dump() for r in self.repo_layout])
        elif (self.target_stack.backend == "multi-component" or not self.entities or not self.interfaces
              or not self.api_contracts or not self.db_ddl or len(self.smoke_scenarios) < 3):
            raise ValueError("单栈设计须包含实体、接口、API、DDL 和至少三条冒烟场景")
        return self


OUTPUTS = {"detailed_design": DetailedDesign, "ballot": Ballot, "specialists": Specialists, "proposal": Proposal, "synthesis": Synthesis, "review": Review}
