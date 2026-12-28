"""Run queries and explicit commands. Browsing never changes execution."""
import json
import os
from urllib.parse import quote
from backend.chat_mode import chat_enabled
from typing import Any, Literal
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field
from ..app.contracts.models import content_digest
from ..app.contracts.spec_intake import parse_spec_input
from ..workflow import live_llm_env_ready, Config
from . import contract_gate as cg
from . import storage as db, output_limits, chat_models, chat_control, chat_delivery
from .adapter import PlanningAdapter
from .codegen.policy import (
    render_project_dev_spec_markdown,
    resolve_project_rules,
    validate_rule_overrides,
)
from .prompts import STAGES, LABELS, ROLES
from .roundtable import LAB1_TEAM, member
from .stage_proposal import proposal_html, detailed_design_html
from .documents import get_document, list_documents
from .langgraph_engine import LANGGRAPH_ENGINE
from .orchestration_dsl import build_orchestration_dsl
from .execution_api import core_for, real_projection
from .runtime import work, reassess_stage
from .requirements_handoff import answer_requests, artifacts as requirement_artifacts, populate_legacy
from .convergence import budget, topic_key
from .templates import PROJECT_ROUTER, TEMPLATE_REGISTRY

class InputAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=600000)


class NewRun(BaseModel):
    chat_governance: dict | None = None
    repository: chat_delivery.ImportBody | None = None
    source: str = Field(min_length=1, max_length=60000)
    input_mode: Literal["requirements", "spec"] = "requirements"
    roundtable: bool = False
    coordinated: bool = True
    attachments: list[InputAttachment] = Field(default_factory=list, max_length=5)
    template_id: str | None = Field(default=None, max_length=64)
    auto_route: bool = True
    route_with_llm: bool = False


class TemplateRouteBody(BaseModel):
    source: str = Field(min_length=1, max_length=60000)
    attachments: list[InputAttachment] = Field(default_factory=list, max_length=5)
    use_llm: bool = False


class UpdateTemplateBody(BaseModel):
    template_id: str = Field(min_length=1, max_length=64)
    expected_sequence: int | None = Field(default=None, ge=1)


class RoundtableMessage(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    stage: Literal["input", "requirements", "product"]
    text: str = Field(min_length=1, max_length=12000)
    reply_to: str | None = Field(default=None, max_length=300)


def clear_generated_rules(state):
    book = state.get("project_rules") or {}
    if book.get("rule_source") == "auto":
        book.pop("structured", None)
        book.pop("rule_source", None)
        book["status"] = "draft"
        book["detailed_rules"] = [r for r in book.get("detailed_rules", []) if r.get("source") != "structured"]
        state.pop("contract_reviews", None)


class ProjectRulesUpdate(BaseModel):
    rule_source: Literal["upload", "auto"] | None = None
    structured: dict[str, Any] | None = None
    web_search: dict[str, Any] | None = None
    rules: dict[str, str] | None = None
    detailed_rules: list[dict[str, Any]] | None = None
    domain_invariants: list[dict[str, Any]] | None = None
    test_matrix: list[dict[str, Any]] | None = None
    acceptance_policies: dict[str, dict[str, Any]] | None = None
    note: str = Field(default="", max_length=600)
    expected_sequence: int | None = None


class ProjectRulesFreeze(BaseModel):
    expected_sequence: int | None = None
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=1200)


def record_review(state, stage, action, note):
    artifact = next((a for a in reversed(state["artifacts"])
                     if a["stage_id"] == stage and not a.get("superseded")), None)
    if artifact and state.get("roundtable") and stage in ("requirements", "product"):
        state.setdefault("review_history", []).append(dict(
            stage=stage, action=action, note=note, version=artifact["version"], timestamp=db.now()))

class Command(BaseModel):
    action: Literal["expand_output", "retry_output", "start", "resume", "step", "pause", "confirm", "answer", "replan", "revise_design", "accept_risk", "extend_clarification", "reassess", "compile"]
    expected_sequence: int = Field(ge=1)
    note: str = Field(default="", max_length=12000)
    target_stage: Literal["requirements", "product", "architecture"] | None = None
    spec: dict[str, Any] | None = None
    delegate_input: bool = False
    acknowledge_provisional: bool = False
    answers: list[dict[str, str]] = Field(default_factory=list, max_length=5)
    config: Config | None = None


class DslNodeUpdate(BaseModel):
    node_id: str | None = Field(default=None, max_length=60)
    config: dict[str, Any] | None = None
    nodes: dict[str, dict[str, Any]] | None = None
    positions: dict[str, dict[str, dict[str, float]]] | None = None
    custom_nodes: list[dict[str, Any]] | None = None
    custom_edges: list[dict[str, Any]] | None = None
    collapsed_nodes: dict[str, bool] | None = None


class OrchestrationHitlBody(BaseModel):
    defer_resume: bool = False
    checkpoint: str | None = None
    recheck: bool = False
    task_id: str = Field(min_length=1, max_length=80)
    file_path: str = Field(default="", max_length=255)
    line_number: int = Field(default=1, ge=1, le=50000)
    comment: str = Field(default="", max_length=4000)
    action: Literal["request_changes", "approve"] = "request_changes"
    edited_code: str | None = Field(default=None, max_length=60000)


class OrchestrationFanoutBody(BaseModel):
    force: bool = False


def definitions():
    stages = [("input", "用户输入"), ("requirements", LABELS["requirements"]), ("product", LABELS["product"]), ("architecture", LABELS["architecture"]), ("detailed_design", "详细设计文档"), ("planning", "任务规划"), ("confirmation", "计划确认"), ("execution", "编排执行"), ("delivery", "验证交付")]
    nodes = [dict(id="collaborate", label="独立提案与讨论", renderer="discussion"),
             dict(id="generate", label="整理 / 修订方案", renderer="artifact"),
             dict(id="review", label="独立审查", renderer="review"),
             dict(id="confirm", label="人工确认", renderer="interaction")]
    detail_nodes = [("domain", "逻辑数据模型与状态机"), ("interactions", "HTTP API 与核心业务流程"),
                    ("design_check", "独立一致性评审"), ("write_design", "组装详细设计")]
    return dict(stages=[dict(id=k, label=v) for k,v in stages],
                team=[member(key) for key in LAB1_TEAM],
                roundtable_roles={stage: [dict(id=i, name=n, focus=f) for i,n,f in ROLES.get(stage, ())]
                                  for stage in ("input", "requirements", "product")}, subworkflows={
        **{stage: dict(nodes=nodes, edges=[dict(source="collaborate", target="generate", type="forward"),
                dict(source="generate", target="review", type="forward"), dict(source="review", target="confirm", type="conditional"),
                dict(source="review", target="generate", type="feedback")]) for stage in STAGES},
        "architecture": dict(nodes=[dict(id="architecture_initial", label="主架构师起草", renderer="artifact"),
                                    nodes[0], nodes[1], nodes[3]],
                             edges=[dict(source="architecture_initial", target="collaborate", type="forward"),
                                    dict(source="collaborate", target="generate", type="forward"),
                                    dict(source="generate", target="confirm", type="conditional")]),
        "detailed_design": dict(nodes=[dict(id=k, label=v, renderer="review" if k == "design_check" else "artifact")
                                      for k,v in detail_nodes + [("design_repair", "定向返修")]],
                                edges=[dict(source=a[0], target=b[0], type="forward")
                                       for a,b in zip(detail_nodes, detail_nodes[1:])] + [
                                    dict(source="design_check", target="design_repair", type="feedback"),
                                    dict(source="design_repair", target="design_check", type="forward")]),
        "planning": dict(nodes=[dict(id="spec_adapter", label="整理设计规格", renderer="artifact"), dict(id="plan", label="生成任务计划", renderer="tasks")],
                         edges=[dict(source="spec_adapter", target="plan", type="forward")]),
        "confirmation": dict(nodes=[dict(id="validate", label="契约与依赖校验", renderer="review"), dict(id="compile", label="资源编排", renderer="dag"), dict(id="confirm", label="人工确认计划", renderer="interaction")],
                             edges=[dict(source="validate", target="compile", type="forward"), dict(source="compile", target="confirm", type="forward")])},
                capabilities=dict(git_delivery=chat_enabled(),
                                  chat_iterations=chat_enabled()),
                sandbox_mode=os.getenv("STUDIO_CHAT_SANDBOX") == "1",
                project_templates=TEMPLATE_REGISTRY.summaries())


def studio_router(store, workflow, delivery):
    router = APIRouter(prefix="/studio", tags=["Observable workflow"])
    adapter = PlanningAdapter(workflow, delivery)
    if chat_enabled():
        from .git_delivery import delivery_router
        router.include_router(delivery_router())
    if chat_enabled():
        from .iteration_api import iteration_router
        router.include_router(iteration_router(store, adapter))
        router.include_router(chat_control.router(store))
        router.include_router(chat_delivery.router(store))

    @router.post("/samples/wechat/load", status_code=201)
    def load_wechat_sample():
        return db.load_wechat_sample(store)

    @router.post("/samples/xiaohongshu/load", status_code=201)
    def load_xiaohongshu_sample():
        return db.load_xiaohongshu_sample(store)

    @router.post("/samples/erp-desktop/load", status_code=201)
    def load_erp_desktop_sample():
        return db.load_erp_desktop_sample(store)

    @router.get("/definition")
    def definition():
        return definitions()

    @router.get("/templates")
    def list_project_templates():
        return {"templates": TEMPLATE_REGISTRY.summaries()}

    @router.post("/templates/route")
    def route_project_template(body: TemplateRouteBody):
        decision = PROJECT_ROUTER.route(
            body.source,
            [item.model_dump() for item in body.attachments],
            use_llm=body.use_llm,
        )
        return decision.model_dump()

    @router.put("/runs/{rid}/template")
    def update_run_template(rid: str, body: UpdateTemplateBody, request: Request):
        if chat_enabled():
            from .iteration_api import require_local
            require_local(request)
        try:
            tpl = TEMPLATE_REGISTRY.get(body.template_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        state = db.read(store, rid)
        if body.expected_sequence is not None and state["sequence"] != body.expected_sequence:
            raise HTTPException(409, "运行已更新，请刷新后再切换模板")
        existing_binding = state.get("project_template") or {}
        if existing_binding.get("status") == "frozen" or bool(core_for(store).read(rid)):
            raise HTTPException(409, "项目模板已冻结或执行已启动，请新建版本修订")
        alternatives = [
            t.id for t in TEMPLATE_REGISTRY.list_templates() if t.id != tpl.id
        ][:3]
        new_binding = PROJECT_ROUTER.build_binding(
            tpl,
            selection_source="human_override",
            confidence=1.0,
            reason=f"用户手动选择模板「{tpl.name}」",
            alternatives=alternatives,
            low_confidence=False,
        )

        def mutate(s):
            s["project_template"] = new_binding
            # Re-derive draft project rules with new template stack on next read
            old_rules = dict(s.get("project_rules") or {})
            if old_rules and old_rules.get("status") != "frozen":
                old_rules["domain_invariants"] = [
                    inv for inv in (old_rules.get("domain_invariants") or [])
                    if not (isinstance(inv, dict) and str(inv.get("invariant_id", "")).startswith("TPL-INV-"))
                ]
                s["project_rules"] = old_rules

        return db.change(
            store,
            rid,
            "template.updated",
            {"template_id": tpl.id, "selection_source": "human_override"},
            mutate,
            body.expected_sequence,
        )

    @router.get("/runs")
    def runs():
        summaries = []
        for s in db.list_runs(store):
            summary = {key: s[key] for key in ("id", "status", "stage", "updated_at", "sequence")}
            name = s["spec"].get("product")
            if not name and s.get("roundtable") and s.get("input_mode") == "requirements":
                name = s.get("source", "").strip().partition("\n")[0][:32].strip()
            tpl = s.get("project_template") or {}
            tpl_summary = (
                {
                    "template_id": tpl.get("template_id"),
                    "template_name": tpl.get("template_name"),
                    "runtime_backend": tpl.get("runtime_backend"),
                }
                if tpl.get("template_id")
                else None
            )
            summaries.append(dict(summary, product=name or "未命名项目", project_id=s.get('project_id', s['id']),
                                  version=s.get('version', 0), project_template=tpl_summary))
        return summaries

    @router.post("/runs", status_code=201)
    def create(body: NewRun, background: BackgroundTasks, request: Request):
        config = None
        if body.chat_governance is not None or body.repository is not None:
            if not chat_enabled():
                raise HTTPException(422, "项目对话未启用")
            chat_control.require_local(request)
            config = chat_control.validate(body.chat_governance or {})
        if not body.source.strip():
            raise HTTPException(422, "请输入需求或设计规格")
        spec = {}
        if body.input_mode == "spec":
            try:
                value = json.loads(body.source) if body.source.lstrip().startswith("{") else {"text": body.source}
                _, spec, _ = parse_spec_input(value)
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, "规格格式无效：" + str(exc)) from exc
        start_meeting = body.roundtable and body.coordinated
        if start_meeting and not live_llm_env_ready() and not (config and chat_models.ready(config)):
            raise HTTPException(503, "模型尚未配置，无法召开圆桌")
        attachments=[item.model_dump() for item in body.attachments]
        for item in attachments:
            if len(item['text'])>60000:
                if not chat_enabled() or not start_meeting:
                    raise HTTPException(422,'长文档仅限对话圆桌')
                from .spec_sections import index
                item['sections']=index(item['text'])
                item['sha256']=content_digest(item['text'])
        project_template = None
        if body.template_id:
            try:
                chosen_tpl = TEMPLATE_REGISTRY.get(body.template_id)
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
            alts = [t.id for t in TEMPLATE_REGISTRY.list_templates() if t.id != chosen_tpl.id][:3]
            project_template = PROJECT_ROUTER.build_binding(
                chosen_tpl,
                selection_source="human_override",
                confidence=1.0,
                reason=f"用户创建时指定模板「{chosen_tpl.name}」",
                alternatives=alts,
                low_confidence=False,
            )
        elif body.auto_route:
            decision = PROJECT_ROUTER.route(
                body.source,
                attachments,
                use_llm=body.route_with_llm,
            )
            chosen_tpl = TEMPLATE_REGISTRY.get(decision.selected_template_id)
            alts = [c.template_id for c in decision.candidates if c.template_id != chosen_tpl.id]
            project_template = PROJECT_ROUTER.build_binding(
                chosen_tpl,
                selection_source="router_llm" if decision.method == "llm" else "router_auto",
                confidence=decision.confidence,
                reason=decision.reason,
                alternatives=alts,
                low_confidence=decision.low_confidence,
            )
        bind = chat_delivery.attach(store, {}, body.repository, prepare=True) if body.repository else None
        state = db.create(store, body.source, body.input_mode, spec, roundtable=body.roundtable, coordinated=start_meeting,
                          input_attachments=attachments, project_template=project_template)
        if bind:
            state = db.change(store, state["id"], "repository.pinned", mutate=bind)
        if config:
            chat_models.configure(store, state["id"], config)
        if start_meeting:
            background.add_task(work, store, state["id"], adapter)
        return state

    @router.post("/runs/{rid}/messages")
    def post_message(rid: str, body: RoundtableMessage):
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "请输入发言内容")

        def append(state):
            if not state.get("roundtable"):
                raise HTTPException(409, "该运行没有开启圆桌")
            messages = state.setdefault("roundtable_messages", [])
            existing = next((m for m in messages if m["id"] == body.id), None)
            if existing:
                if (existing["text"], existing["stage"], existing.get("reply_to")) == (text, body.stage, body.reply_to):
                    return False
                raise HTTPException(409, "发言编号已被使用")
            if state["stage"] != body.stage:
                raise HTTPException(409, "阶段已切换，请在当前阶段发言")
            if body.reply_to:
                ids = {m["id"] for m in messages if m["stage"] == body.stage}
                for execution in state["executions"]:
                    if execution["stage_id"] == body.stage and execution["status"] == "succeeded":
                        ids.update((execution["id"], execution["key"]))
                if body.reply_to not in ids:
                    raise HTTPException(422, "引用的发言不属于本阶段")
            messages.append(dict(id=body.id, text=text, stage=body.stage, reply_to=body.reply_to, created_at=db.now()))

        return db.change(store, rid, "roundtable.human_message", {"message_id": body.id}, append)

    @router.get("/runs/{rid}/detailed-design", response_class=HTMLResponse)
    def read_detailed_design(rid: str, download: bool = False):
        state = db.read(store, rid)
        if not state.get("detailed_design"):
            raise HTTPException(404, "详细设计文档尚未生成")
        headers = {"Content-Disposition": f'attachment; filename="{rid}-detailed-design.html"'} if download else {}
        return HTMLResponse(detailed_design_html(state), headers=headers)

    @router.get("/runs/{rid}/documents")
    def read_documents(rid: str, sequence: int | None = Query(default=None, ge=1)):
        state = db.read(store, rid, sequence)
        return {"run_id": rid, "documents": list_documents(state, store)}

    @router.get("/runs/{rid}/documents/{doc_id}", response_class=PlainTextResponse)
    def read_document_markdown(
        rid: str,
        doc_id: str,
        sequence: int | None = Query(default=None, ge=1),
        download: bool = False,
    ):
        state = db.read(store, rid, sequence)
        doc = get_document(state, doc_id, store)
        headers = (
            {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(rid + '-' + doc['filename'], safe='')}"}
            if download
            else {}
        )
        return PlainTextResponse(
            doc["markdown"],
            media_type="text/markdown; charset=utf-8",
            headers=headers,
        )

    def _plan_for_rules(state: dict[str, Any]) -> dict[str, Any] | None:
        ref = state.get("plan_ref") or {}
        if not ref.get("plan_id"):
            return None
        try:
            return store.read(ref["plan_id"], ref.get("revision")).get("plan")
        except Exception:
            return None

    @router.get("/runs/{rid}/project-rules")
    def read_project_rules(rid: str):
        state = db.read(store, rid)
        plan = _plan_for_rules(state)
        rule_book = resolve_project_rules(state, plan)
        execution = core_for(store).read(rid)
        engine_started = bool(execution)
        rule_book = (execution.get("options") or {}).get("project_policy") or rule_book
        locked = rule_book.get("status") == "frozen" or engine_started
        return {
            "contract_reviews": {**state.get("contract_reviews", {}),
                **({"acceptance": execution["report"]["rule_matrix"]}
                   if ((execution or {}).get("report") or {}).get("rule_matrix") else {})},
            "architecture_preview": next((e["output"] for e in reversed(state.get("executions", []))
                if e.get("key", "").startswith("architecture:") and e["key"].endswith(":synthesis")
                and e["status"] == "succeeded"), None) if state.get("stage") == "architecture" else None,
            "rules": rule_book,
            "markdown": render_project_dev_spec_markdown(rule_book),
            "mandatory_ids": [r["rule_id"] for r in rule_book["detailed_rules"] if r.get("source") == "structured"] + [r["rule_id"] for r in resolve_project_rules(
                {**state, "project_rules": {}}, plan)["detailed_rules"] if r["severity"] == "error"],
            "locked": locked,
            "sequence": state["sequence"],
        }

    @router.put("/runs/{rid}/project-rules")
    def update_project_rules(rid: str, body: ProjectRulesUpdate, request: Request):
        from .iteration_api import require_local

        require_local(request)
        state = db.read(store, rid)
        if body.expected_sequence is not None and state["sequence"] != body.expected_sequence:
            raise HTTPException(409, "项目状态已更新，请刷新后再保存规则")
        existing = state.get("project_rules") or {}
        if existing.get("status") == "frozen" or bool(core_for(store).read(rid)):
            raise HTTPException(409, "项目规则已冻结或执行已启动，请新建版本修订")
        raw_payload = body.model_dump(exclude_none=True, exclude={"note", "expected_sequence", "rule_source", "structured"})
        try:
            validated = validate_rule_overrides(raw_payload)
            if existing.get("structured") and not body.rule_source and "detailed_rules" in validated:
                required = [r for r in resolve_project_rules(state)["detailed_rules"] if r.get("source") == "structured"]
                if required != [r for r in validated["detailed_rules"] if r.get("source") == "structured"]:
                    raise HTTPException(409, "结构化项目规则不可禁用、删除或降级")
            if body.rule_source:
                from .structured_rules import StructuredRules, generate
                from pydantic import ValidationError

                if (not state.get("detailed_design") or state["status"] != "ready"
                        or state["stage"] not in ("architecture", "planning") or state.get("plan_ref")):
                    raise HTTPException(409, "请在详细设计完成后、任务规划启动前选择项目规则")
                try:
                    document = generate(state) if body.rule_source == "auto" else StructuredRules.model_validate(body.structured)
                except ValidationError as exc:
                    issue = exc.errors(include_input=False)[0]
                    field = ".".join(map(str, issue["loc"]))
                    raise HTTPException(422, f"项目规则格式错误 {field}：{issue['msg']}") from exc
                retained = [r for r in existing.get("detailed_rules", []) if r.get("source") != "structured"]
                validated.update(rule_source=body.rule_source, structured=document.model_dump(),
                                 detailed_rules=retained + list(document.policies()))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        plan = _plan_for_rules(state)
        prev_rev = int(existing.get("revision") or 1)
        next_rev = prev_rev + 1
        changelog = [
            *list(existing.get("change_log") or [{"revision": prev_rev, "actor": "system", "reason": "初始化项目规则草稿"}]),
            {"revision": next_rev, "actor": "human", "reason": (body.note or "").strip() or "人工修订项目规则", "time": db.now()},
        ]
        merged_input = {
            **existing,
            **validated,
            "revision": next_rev,
            "status": "draft",
            "change_log": changelog[-20:],
        }
        updated_book = resolve_project_rules({**state, "project_rules": merged_input}, plan)

        def mutate(s):
            s["project_rules"] = updated_book
            if "acceptance_policies" in validated and plan and chat_enabled():
                flow_cfg = dict(s.get("flow_config") or {})
                cur_policies = dict(flow_cfg.get("policies") or {})
                for lid, pol in validated["acceptance_policies"].items():
                    if not isinstance(pol, dict):
                        continue
                    cleaned = {
                        k: v for k, v in pol.items()
                        if k in ("tier", "criterion", "demo", "rollback") and isinstance(v, str)
                    }
                    if cleaned.get("tier") in ("deterministic", "explore", "high") and cleaned.get("criterion", "").strip():
                        cur_policies[lid] = cleaned
                flow_cfg["policies"] = cur_policies
                s["flow_config"] = flow_cfg

        saved = db.change(
            store,
            rid,
            "project_rules.updated",
            {"revision": next_rev, "digest": updated_book["digest"]},
            mutate,
            state["sequence"],
        )
        return {
            "rules": saved["project_rules"],
            "markdown": render_project_dev_spec_markdown(saved["project_rules"]),
            "locked": False,
            "sequence": saved["sequence"],
        }

    @router.post("/runs/{rid}/project-rules/freeze")
    def freeze_project_rules(rid: str, body: ProjectRulesFreeze, request: Request):
        from .iteration_api import require_local

        require_local(request)
        reviewer = body.reviewer.strip()
        if not reviewer:
            raise HTTPException(422, "请填写规则确认人")
        state = db.read(store, rid)
        if bool(core_for(store).read(rid)):
            raise HTTPException(409, "执行已启动，规则已自动锁定")
        plan = _plan_for_rules(state)
        existing = dict(state.get("project_rules") or {})
        if existing.get("status") == "frozen" or body.expected_sequence not in (None, state["sequence"]):
            raise HTTPException(409, "规则已冻结或更新，请刷新")
        next_rev = int(existing.get("revision") or 1)
        rule_book = resolve_project_rules(state, plan)
        frozen_by = {"reviewer": reviewer, "note": body.note.strip(), "time": db.now()}
        changelog = [
            *list(rule_book.get("change_log") or []),
            {"revision": next_rev, "actor": reviewer, "reason": f"确认冻结规则：{body.note.strip() or '执行前锁定标准'}", "time": db.now()},
        ]
        rule_book.update(status="frozen", frozen_by=frozen_by, change_log=changelog[-20:])

        saved = db.change(
            store,
            rid,
            "project_rules.frozen",
            {"digest": rule_book["digest"], "reviewer": reviewer},
            lambda s: s.update(project_rules=rule_book),
            state["sequence"],
        )
        return {
            "rules": saved["project_rules"],
            "markdown": render_project_dev_spec_markdown(saved["project_rules"]),
            "locked": True,
            "sequence": saved["sequence"],
        }

    @router.get("/runs/{rid}/orchestration-dsl")
    def read_orchestration_dsl(rid: str, sequence: int | None = Query(default=None, ge=1)):
        state = db.read(store, rid, sequence)
        core_for(store)
        return real_projection(store, rid, build_orchestration_dsl(state, store)) if sequence is None else build_orchestration_dsl(state, store)

    @router.put("/runs/{rid}/orchestration-dsl")
    def update_orchestration_dsl(rid: str, body: DslNodeUpdate):
        if chat_enabled():
            if body.custom_nodes or body.custom_edges:
                raise HTTPException(422, '工作台仅接受已注册的可执行节点，请使用三级编排')
            if core_for(store).read(rid):
                raise HTTPException(409,'已启动的编排不可修改')
        def mutate(state):
            cfg = state.setdefault("orchestration_config", {})
            if body.node_id and isinstance(body.config, dict):
                cfg[body.node_id] = {**(cfg.get(body.node_id) or {}), **body.config}
            if isinstance(body.nodes, dict):
                for nid, ncfg in body.nodes.items():
                    if isinstance(ncfg, dict):
                        cfg[nid] = {**(cfg.get(nid) or {}), **ncfg}
            if isinstance(body.positions, dict):
                layout = state.setdefault("orchestration_layout", {})
                for view_key, coords in body.positions.items():
                    if isinstance(coords, dict):
                        bucket = layout.setdefault(view_key, {})
                        for nid, pos in coords.items():
                            if isinstance(pos, dict) and "x" in pos and "y" in pos:
                                bucket[nid] = {"x": float(pos["x"]), "y": float(pos["y"])}
            if body.custom_nodes is not None:
                state["orchestration_custom_nodes"] = body.custom_nodes
            if body.custom_edges is not None:
                state["orchestration_custom_edges"] = body.custom_edges
            if isinstance(body.collapsed_nodes, dict):
                collapsed = state.setdefault("orchestration_collapsed", {})
                for nid, flag in body.collapsed_nodes.items():
                    collapsed[nid] = bool(flag)

        updated = db.change(
            store,
            rid,
            "orchestration.dsl_updated",
            {"node_id": body.node_id},
            mutate,
        )
        return build_orchestration_dsl(updated, store)

    @router.post("/runs/{rid}/orchestration-fanout")
    def execute_orchestration_fanout(rid: str, body: OrchestrationFanoutBody | None = None):
        from .execution_compat import launch_real
        result=launch_real(store,rid)
        state=db.read(store,rid)
        dsl=real_projection(store,rid,build_orchestration_dsl(state,store))
        dsl['execution_request']=result
        return dsl

    @router.post("/runs/{rid}/orchestration-preview")
    def trigger_orchestration_fanout(rid: str, body: OrchestrationFanoutBody | None = None):
        state = db.read(store, rid)
        if not state.get("detailed_design") and not state.get("plan_ref"):
            raise HTTPException(409, "请先完成详细设计文档或任务规划，再执行 L1 文档解析与动态扇出")
        lg_result = LANGGRAPH_ENGINE.run_fanout(state, store)
        updated = db.change(
            store,
            rid,
            "orchestration.langgraph_fanout",
            {
                "engine": "langgraph",
                "force": bool(body.force) if body else False,
                "fanout_count": lg_result["fanout_count"],
                "thread_id": lg_result["thread_id"],
                "checkpoint_id": lg_result["checkpoint_id"],
            },
            lambda s: s.__setitem__("langgraph_fanout", lg_result),
        )
        return build_orchestration_dsl(updated, store)

    @router.put("/runs/{rid}/orchestration-hitl")
    @router.post("/runs/{rid}/orchestration-hitl")
    def submit_orchestration_hitl(rid: str, body: OrchestrationHitlBody, background: BackgroundTasks):
        state = db.read(store, rid)
        core = core_for(store)
        if core.read(rid):
            try:
                pending = core.hitl(rid, body.task_id, body.file_path, body.edited_code, body.comment, body.line_number, body.recheck, body.checkpoint)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if body.defer_resume:
                return pending
            background.add_task(core.execute, rid)
            return {"status": "running", "thread_id": f"execution:{rid}"}
        raise HTTPException(409,'尚无真实执行；请先启动执行。仅预览批注请使用 orchestration-preview-hitl')

    @router.post('/runs/{rid}/orchestration-preview-hitl')
    def submit_preview_hitl(rid: str, body: OrchestrationHitlBody):
        if body.action == "request_changes" and not body.comment.strip() and not (body.edited_code and body.edited_code.strip()):
            raise HTTPException(422, "打回修改时请填写批注意见或在线编辑后的代码")

        def mutate(state):
            comments = state.setdefault("hitl_comments", [])
            entry = {
                "id": f"HITL-{len(comments) + 1:03d}",
                "task_id": body.task_id,
                "file_path": body.file_path,
                "line_number": body.line_number,
                "comment": body.comment.strip(),
                "action": body.action,
                "timestamp": db.now(),
            }
            comments.append(entry)
            if body.edited_code is not None and body.edited_code.strip():
                edits = state.setdefault("hitl_edits", {})
                edits[body.task_id] = body.edited_code
            lg_updated = LANGGRAPH_ENGINE.run_hitl_regenerate(state, store, entry, body.edited_code)
            state["langgraph_fanout"] = lg_updated

        updated = db.change(
            store,
            rid,
            "orchestration.hitl_comment",
            {"task_id": body.task_id, "action": body.action, "engine": "langgraph"},
            mutate,
        )
        return build_orchestration_dsl(updated, store)

    @router.get("/runs/{rid}/proposals/{stage}", response_class=HTMLResponse)
    def read_proposal(rid: str, stage: Literal["requirements", "product"], version: int | None = Query(None, ge=1),
                      download: bool = False):
        state = db.read(store, rid)
        artifact = next((a for a in reversed(state["artifacts"]) if a["stage_id"] == stage
                         and (version is None or a["version"] == version)), None)
        if not artifact:
            raise HTTPException(404, "本阶段尚未生成该版本 Proposal")
        headers = {"Content-Disposition": f'attachment; filename="{rid}-{stage}-v{artifact["version"]}.html"'} if download else {}
        return HTMLResponse(proposal_html(state, artifact), headers=headers)

    @router.get("/runs/{rid}")
    def read(rid: str, sequence: int | None = Query(default=None, ge=1)):
        state = db.read(store, rid, sequence)
        if sequence is None and (stops := output_limits.legacy_stops(store, state)):
            state.update(output_stops=stops, error=None)
        return state

    @router.get("/runs/{rid}/events")
    def events(rid: str, after: int = Query(default=0, ge=0)):
        return db.events(store, rid, after)

    @router.post("/runs/{rid}/commands")
    def command(rid: str, body: Command, background: BackgroundTasks):
        state = db.read(store, rid)
        if state["sequence"] != body.expected_sequence:
            raise HTTPException(409, "运行已更新，请刷新后操作")
        action = body.action
        status = state["status"]
        stage = state["stage"]
        launch = False
        rules = state.get("project_rules") or {}
        if (action in ("start", "step") and status == "ready" and stage in ("architecture", "planning")
                and state.get("detailed_design") and not state.get("plan_ref") and (chat_enabled() or state.get("coordinated"))
                and rules.get("status") != "frozen" and not rules.get("structured")):
            raise HTTPException(409, "请先人工上传或自动生成项目规则")
        retry_output = action in ("expand_output", "retry_output")
        pending = state.get("output_stops") or output_limits.legacy_stops(store, state)
        if pending and not retry_output:
            raise HTTPException(409, "请先确认截断节点的输出额度")
        if retry_output and (status not in ("paused", "failed") or not pending):
            raise HTTPException(409, "没有待确认的截断节点")
        if action in ("expand_output", "retry_output", "start", "resume", "step", "answer", "replan", "revise_design", "extend_clarification") and not live_llm_env_ready() and not (chat_enabled() and chat_models.ready(chat_models.ledger.load(store, rid) or {})):
            raise HTTPException(503, "请先配置 PM_BASE_URL、PM_API_KEY、PM_MODEL，再启动真实 Agent")
        if action == "confirm" and rules.get("structured") and stage in ("architecture", "confirmation"):
            phase = "architecture" if stage == "architecture" else "planning"
            value = state["stages"].get(stage, {}).get("draft") if phase == "architecture" else _plan_for_rules(state)
            checked = (cg.architecture_valid(state) if phase == "architecture" else
                       cg.valid(state.get("contract_reviews", {}).get(phase), rules["structured"], phase, value))
            if not value or not checked:
                raise HTTPException(409, "逐条规则审查缺失、未通过或已过期，禁止确认")
        if action == "compile":
            if stage != "confirmation" or status != "awaiting_confirmation" or body.config is None:
                raise HTTPException(409, "仅待确认的计划可以调整资源并重新编排")
            db.change(store, rid, "compile.started", mutate=lambda s: s.update(status="confirming"), expected=body.expected_sequence)
            try:
                execution = adapter.compile(state["plan_ref"], body.config.model_dump(exclude_none=True))
            except Exception:
                db.change(store, rid, "compile.failed", mutate=lambda s: s.update(status="awaiting_confirmation"))
                raise
            return db.change(store, rid, "plan.recompiled", {"config": execution.get("config")},
                             lambda s: s.update(status="awaiting_confirmation", execution=execution))
        if action == "confirm" and status == "awaiting_confirmation" and stage == "confirmation":
            if state.get("execution", {}).get("compiled") is False:
                raise HTTPException(409, "资源编排受阻，请调整资源后重新计算")
            db.change(store, rid, "command.confirm", {"note": body.note},
                      lambda s: s.update(status="confirming"), body.expected_sequence)
            try:
                adapter.confirm(state["plan_ref"], state["execution"]["execution_plan_id"])
            except Exception:
                db.change(store, rid, "confirmation.failed", mutate=lambda s: s.update(status="awaiting_confirmation"))
                raise
            return db.change(store, rid, "plan.confirmed", mutate=lambda s: s.update(status="complete"))
        def mutate(s):
            nonlocal launch
            if action == "pause":
                if status != "running":
                    raise HTTPException(409, "只有运行中才能请求暂停")
                s.update(pause_requested=True, status="pausing")
            elif retry_output:
                s["output_stops"] = pending
                key = next(iter(pending))
                stop = s["output_stops"].pop(key)
                try:
                    retry = output_limits.approve(stop, action == "expand_output", body.note)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                s.setdefault("output_retries", {})[key] = retry
                if not s["output_stops"]:
                    s.update(status="running", pause_requested=False, error=None)
                    launch = True
            elif action in ("start", "resume", "step"):
                if status not in ("ready", "paused", "failed"):
                    raise HTTPException(409, "当前状态不能启动或继续")
                if (status == "failed" and stage == "planning"
                        and str(s.get("error")).startswith("任务规则校验未通过")):
                    s["planning_retry"] = s.get("planning_retry", 0) + 1
                s.update(status="running", pause_requested=False, error=None, step_remaining=1 if action == "step" else None)
                launch = True
            elif action == "confirm":
                if chat_enabled() and stage == "requirements" and not body.note.strip():
                    raise HTTPException(422, "请填写需求文档的人工审核意见")
                human_decision = (s.get("roundtable") and stage in ("requirements", "product")
                                  and status in ("needs_input", "needs_resolution")
                                  and bool(s["stages"].get(stage, {}).get("draft")))
                if status != "awaiting_confirmation" and not human_decision:
                    raise HTTPException(409, "当前没有可确认的产物")
                if stage in STAGES:
                    current = s["stages"][stage]
                    if s.get("roundtable") and stage in ("requirements", "product"):
                        seen = set(current["draft"].get("roundtable_message_ids", []))
                        if any(m["stage"] == stage and m["id"] not in seen for m in s.get("roundtable_messages", [])):
                            raise HTTPException(409, "Proposal 生成后有新发言，请退回修改，让圆桌纳入意见后再确认")
                    if current.get("provisional") and not body.acknowledge_provisional:
                        raise HTTPException(409,"请先明确确认 AI 暂定方案及其风险影响")
                    if current.get("hard_conflicts"):
                        raise HTTPException(409,"明确约束或程序校验仍冲突，请先编辑方案")
                    if not human_decision and not current["review"]["passed"] and not current.get("risk_accepted") and not (current.get("provisional") and body.acknowledge_provisional):
                        raise HTTPException(409, "审查未通过，不能确认")
                    s["spec"] = current["draft"]["spec"]
                    record_review(s, stage, "confirmed", body.note)
                    current["confirmed_with_open_issues"] = bool(human_decision)
                    current["confirmed"] = True
                    if stage == "requirements":
                        artifact = next((a for a in reversed(requirement_artifacts(s)) if not a.get("superseded")), None)
                        if artifact:
                            current["confirmed_version"] = artifact["version"]
                    current["confirmed_at"] = db.now()
                    current["confirmation_note"] = body.note
                    current["provisional_accepted"] = bool(current.get("provisional"))
                    index = STAGES.index(stage)
                    s.update(stage=STAGES[index+1] if index < 2 else "planning", status="ready")
                    if s.get("coordinated") and not s.get("imported_design"):
                        if stage == "architecture":
                            s.pop("detailed_design", None)
                            s.update(stage="detailed_design", planning_epoch=s.get("planning_epoch", 0)+1)
                        s["status"] = "running"
                        launch = True
                elif stage == "confirmation":
                    s.update(status="complete")
                else:
                    raise HTTPException(409, "此阶段不能确认")
            elif action == "revise_design":
                editable = (stage == "planning" and status == "ready" and s.get("detailed_design")
                            or stage == "detailed_design" and status == "paused" and s.get("design_blockers"))
                if (not editable or not s.get("coordinated") or s.get("imported_design") or s.get("plan_ref")
                        or rules.get("status") == "frozen" or not s["stages"].get("architecture", {}).get("confirmed")):
                    raise HTTPException(409, "仅在架构已确认、详细设计阻塞或待规划时可修订")
                if not body.note.strip():
                    raise HTTPException(422, "请说明详细设计需要修订的内容")
                epoch = s.get("planning_epoch", 1) + 1
                s["answers"].append(dict(stage_id="detailed_design", text=body.note.strip(),
                                         action=action, epoch=epoch, timestamp=db.now()))
                s.pop("detailed_design", None)
                clear_generated_rules(s)
                s.update(stage="detailed_design", status="running", planning_epoch=epoch,
                         step_remaining=None, pause_requested=False, error=None)
                launch = True
            elif action == "reassess":
                reassess_stage(s)
            elif action == "accept_risk":
                if status not in ("needs_input", "needs_resolution") or stage not in STAGES:
                    raise HTTPException(409, "当前没有可接受风险的方案")
                current = s["stages"][stage]
                if not body.note.strip():
                    raise HTTPException(422, "请填写明确接受哪些风险及原因")
                if current.get("hard_conflicts") or not any(
                    i["severity"] == "blocking" for i in current["review"]["issues"]
                ):
                    raise HTTPException(409, "请先修订方案并重新审查")
                if current.get("questions") or any(i.get("requires_user") for i in current["review"]["issues"]):
                    raise HTTPException(409, "需求或基线问题必须先回答并重新审查，不能仅接受风险")
                current["risk_accepted"] = dict(note=body.note, timestamp=db.now(), issues=current["review"]["issues"])
                s["answers"].append(dict(stage_id=stage, text="用户明确接受风险："+body.note, timestamp=db.now()))
                s.update(status="awaiting_confirmation")
            elif action == "answer" and stage == "input":
                info = s["stages"].get("input", {})
                question = info.get("draft", {}).get("clarification")
                if status != "needs_input" or not question:
                    raise HTTPException(409, "当前没有等待回答的输入问题")
                if body.delegate_input == bool(body.note.strip()):
                    raise HTTPException(422, "请填写回答或选择让团队先提方案")
                info.setdefault("resolutions", []).append(dict(
                    question=question, text=body.note, delegated=body.delegate_input, timestamp=db.now()))
                s.update(status="running", pause_requested=False, error=None, step_remaining=None)
                launch = True
            elif action in ("answer", "replan", "extend_clarification"):
                if status in ("running", "pausing", "confirming"):
                    raise HTTPException(409, "请先暂停，再修改运行")
                if not body.note.strip():
                    raise HTTPException(422, "请填写回答或变更原因")
                target = body.target_stage or stage
                if stage == "input":
                    raise HTTPException(409, "请在输入圆桌发言，或继续生成输入简报")
                if target not in STAGES:
                    raise HTTPException(422, "请选择需要修订的前置阶段")
                current_index = STAGES.index(stage) if stage in STAGES else 3
                if STAGES.index(target) > current_index:
                    raise HTTPException(409, "不能跳过尚未确认的上游阶段")
                previous = s["stages"].get(target, {})
                stage_budget=budget(s,target)
                if action=="answer":
                    if stage_budget["used"]>=stage_budget["limit"]:
                        raise HTTPException(409,"本阶段答疑额度已用完。可编辑方案，或明确追加一轮澄清。")
                    stage_budget["used"]+=1
                if action=="extend_clarification":
                    stage_budget["limit"]+=1
                s.setdefault("stage_budgets",{})[target]=stage_budget
                requests = previous.get("draft", {}).get("decision_requests") or [dict(id="Q"+str(index+1), question=question) for index,question in enumerate(previous.get("questions", []))]
                coordinated = action == "answer" and bool(previous.get("coordinator_questions"))
                if coordinated:
                    requests = previous["coordinator_questions"]
                elif target == "requirements":
                    requests = answer_requests(populate_legacy(s)) or requests
                by_id = {request["id"]: request for request in requests}
                if any(answer.get("question_id") not in by_id for answer in body.answers):
                    raise HTTPException(422, "回答引用了当前阶段不存在的问题，请刷新后重试")
                question_context = [by_id[answer["question_id"]] for answer in body.answers]
                if action == "answer" and not body.answers and len(requests) == 1:
                    question_context = requests
                s["answers"].append(dict(stage_id=target, text=body.note, choices=body.answers, questions=question_context, action=action, timestamp=db.now()))
                if coordinated:
                    choices = {a["question_id"]: " ".join([a.get("selected", ""), a.get("free_text", "")]).strip()
                               for a in body.answers}
                    if not all(choices.values()) or len(choices) != len(body.answers):
                        raise HTTPException(422, "回答为空或问题重复")
                    s["answers"][-1].update(pending_distribution=True, requests=requests)
                elif action=="answer":
                    chosen={answer["question_id"] for answer in body.answers}
                    for request in requests:
                        if not chosen or request["id"] in chosen:
                            s.setdefault("decision_ledger",[]).append(dict(stage_id=target,key=topic_key(request),question=request["question"],status="answered",answer=body.note))
                if body.spec is not None:
                    s["spec"] = body.spec
                else:
                    # Roll back to the last confirmed upstream baseline, retaining history.
                    idx = STAGES.index(target)
                    if idx:
                        upstream = s["stages"].get(STAGES[idx - 1], {}).get("draft")
                        if upstream:
                            s["spec"] = upstream["spec"]
                        elif not s.get("imported_design"):
                            raise HTTPException(409, "缺少上游规格，请先完成上一阶段")
                    elif s["input_mode"] == "requirements":
                        s["spec"] = {}
                if action == "replan":
                    record_review(s, target, "rejected", body.note)
                affected = list(STAGES[STAGES.index(target):])
                for name in affected:
                    old = s["stages"].get(name, {})
                    s["stages"][name] = dict(epoch=old.get("epoch", 1)+1, confirmed=False)
                    if name == target == "architecture" and old.get("draft"):
                        s["stages"][name]["previous_architecture"] = old["draft"].get("architecture")
                    if name == target and target == stage and previous.get("discussion"):
                        s["stages"][name].update(human_draft=body.spec or previous.get("draft", {}).get("spec"), human_edit=body.spec is not None)
                        if not (s.get("roundtable") and target in ("requirements", "product")):
                            s["stages"][name]["seed_discussion"] = previous["discussion"]
                            if (name == "architecture" and previous.get("review")
                                    and not previous["review"].get("passed") and rules.get("structured")):
                                s["stages"][name]["repair_review"] = previous["review"]
                                s.get("contract_reviews", {}).pop("architecture", None)
                for artifact in s["artifacts"]:
                    if artifact["stage_id"] in affected:
                        artifact["superseded"] = True
                feedback = dict(scope="internal" if target == stage else "cross_stage", source_stage=stage,
                                target_stage=target, stage_id=target, source_node="confirm" if status in ("needs_input", "needs_resolution", "awaiting_confirmation") else next((item["node_id"] for item in reversed(s["executions"]) if item["stage_id"]==stage and item["node_id"]!="artifact"), None), target_node="generate" if s["stages"][target].get("seed_discussion") else "collaborate", trigger=action, epoch=s["stages"][target]["epoch"], resolved=False, timestamp=db.now(), reason=body.note, affected_stages=affected+(["detailed_design"] if s.get("coordinated") else [])+["planning", "confirmation"])
                if coordinated:
                    s["stages"][target]["distributed_repairs"] = previous.get("internal_repairs", [])
                    s["stages"][target]["pending_distribution"] = dict(
                        stage=target, requests=requests, choices=choices, text=body.note, index=len(s["answers"])-1)
                s["feedback"].append(feedback)
                s.update(stage=target, status="running", error=None, pause_requested=False, plan_ref=None, step_remaining=None)
                if not s.get("imported_design"):
                    s.pop("detailed_design", None)
                    s.pop("design_blockers", None)
                    s.pop("blocked_parts", None)
                    if rules.get("rule_source") == "auto":
                        clear_generated_rules(s)
                s.pop("execution", None)
                s.pop("validation", None)
                s["planning_epoch"] = s.get("planning_epoch", 1)+1
                launch = True
        result = db.change(store, rid, "workflow.feedback" if action in ("replan", "answer") else "command."+action,
                           {"action": action, "note": body.note, "target_stage": body.target_stage}, mutate, body.expected_sequence)
        if launch:
            background.add_task(work, store, rid, adapter)
        return result

    return router
