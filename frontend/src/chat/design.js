import { escapeHtml as h } from "../shared/dom.js";

const list = value => Array.isArray(value) ? value : [];
const show = value => value == null || value === "" ? "—" : Array.isArray(value) ? value.join("、") || "—" : String(value);
const escaped = value => h(show(value));
const details = (name, content, open=false) => `<details class="design-section" ${open ? "open" : ""}><summary>${name}</summary>${content}</details>`;
const table = (headers, rows) => rows.length
  ? `<div class="design-table-wrap"><table class="design-table"><thead><tr>${headers.map(label => `<th>${h(label)}</th>`).join("")}</tr></thead><tbody>${rows.map(cells => `<tr>${cells.map(value => `<td>${escaped(value)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
  : '<p class="design-muted">未提供条目。</p>';
const kv = rows => table(["字段", "值"], rows);
const jsonDetails = (label, doc) => details(label, `<pre>${h(JSON.stringify(doc, null, 2))}</pre>`);
const reqIds = run => list(run.spec?.requirements).map(r => r.id);

function requirementMatrix(run, logical) {
  const { boundaries, flows } = logical;
  const coverage = {...(run.design_preview?.engineering?.coverage || {})};
  for (const [scenario, ids] of Object.entries(run.detailed_design?.scenario_requirements || {})) {
    for (const id of list(ids)) {
      coverage[id] = [...new Set([...(coverage[id] || []), scenario])];
    }
  }
  return table(["需求", "逻辑模块", "业务流程", "工程验收场景"], reqIds(run).map(id => [
    id, list(boundaries).filter(b => list(b.requirement_ids).includes(id)).map(b => b.module_id),
    list(flows).filter(f => list(f.requirement_ids).includes(id)).map(f => f.name),
    coverage?.[id] || [],
  ]));
}

export function renderLogicalDesign(run, draftOnly=false) {
  const architecture = run.stages?.architecture?.draft?.architecture;
  const design = draftOnly ? architecture : (run.logical_design || architecture);
  if (!design) return '<p>逻辑架构尚未生成。</p>';
  const full = !draftOnly && !!run.logical_design;
  return `<h1>${full ? "V3 逻辑详细设计" : "V3 逻辑架构方案"}</h1>
    <p>${h(design.summary || architecture?.summary || "")}</p>
    ${details("需求 → 模块 → 流程 → 场景追踪", requirementMatrix(run, design), true)}
    ${details("技术栈、分层与通信", kv([...Object.entries(design.target_stack || {}), ["分层", architecture?.layers], ["通信", architecture?.communication], ["基础设施", architecture?.infrastructure], ["一致性", architecture?.consistency], ["决策", architecture?.decisions], ["约束", architecture?.constraints]]), true)}
    ${details("模块边界、职责及依赖", table(["模块", "需求", "职责", "目录", "依赖", "数据归属"], list(design.boundaries).map(b => [b.module_id,b.requirement_ids,b.responsibility,b.directory,b.depends_on,b.owns])), true)}
    ${details("仓库结构及文件归属", table(["路径", "类型", "角色", "模块", "职责"], list(design.repo_layout).map(f=>[f.path,f.kind,f.role,f.owner_module,f.responsibility])))}
    ${full ? `
      ${details("业务实体与字段", list(design.entities).map(e => `<h4>${escaped(e.name)} · ${escaped(e.owner)}</h4><p>${escaped(e.description)} · 约束 ${escaped(e.constraints)} · 关联 ${escaped(e.references)}</p>${table(["字段","类型","必需","说明"],list(e.fields).map(f=>[f.name,f.type,f.required===true?"是":"否",f.description]))}`).join("") || "<p>未提供实体。</p>")}
      ${details("状态机、共享类型与不变量", kv([...Object.entries(design.enums || {}),...Object.entries(design.shared_types || {}), ["不变量",design.invariants]]) + list(design.state_machines).map(m=>`<h4>${escaped(m.entity)} · ${escaped(m.enum)}</h4><p>冲突：${escaped(m.conflicts)}</p>${table(["起态","事件","目标态","条件","动作","操作者","幂等"],list(m.transitions).map(t=>[t.source,t.event,t.target,t.condition,t.effect,t.actor,t.idempotency]))}`).join(""))}
      ${details("接口契约与权限", list(design.api_contracts).map(c=>`<h4>${escaped(c.id)} · ${escaped(c.method)} ${escaped(c.path)}</h4>${kv([["模块",c.owner],["成功状态",c.success_status],["需登录",String(c.auth_required)],["权限",c.permission],["幂等",c.idempotency],["异常码",c.error_codes]])}${jsonDetails("请求与响应 Schema", {request:c.request_schema,response:c.response_schema})}`).join("") || "<p>未提供接口。</p>")}
      ${details("业务流程、异常分支与需求", table(["流程","需求","模块","契约","状态事件","步骤","异常分支"],list(design.flows).map(f=>[f.name,f.requirement_ids,f.module_ids,f.contract_ids,f.transitions,f.steps,f.exception_branches])))}
    ` : "<p>实体、状态机、接口及可执行验收在工程详细设计阶段进一步补齐。</p>"}
    ${jsonDetails("完整结构化设计", design)}`;
}

export function designBlockers(run) {
  const preview = run.design_preview || {};
  const rows = [...list(run.design_blockers), ...list(preview.issues), ...list(preview.runner_blockers)]
    .map(b => typeof b === "string" ? {code:"runner", reference:"工程环境", message:b} : b)
    .filter(b => b && typeof b === "object");
  const unique = new Map(rows.map(b => [JSON.stringify([b.code,b.reference,b.message]), b]));
  return [...unique.values()];
}

export function renderEngineeringPreview(run) {
  const preview = run.design_preview;
  if (!preview) return '<p>工程预检尚未生成。</p>';
  const blockers = designBlockers(run);
  const engineering = preview.engineering || {};
  const binding = run.design_prepared?.component_mapping || run.component_mapping || {};
  return `<h1>V3 工程详细设计与预检</h1>
      <div class="obs-badges"><span class="${blockers.length || preview.preview_ready === false ? "badge-bad" : preview.preview_ready === true ? "badge-ok" : "badge-muted"}">${blockers.length || preview.preview_ready === false ? "预检阻塞" : preview.preview_ready === true ? "结构及环境预检通过" : "预检待完成"}</span><span class="badge-muted">预检不是代码验收</span></div>
      <p>预检摘要 <code>${escaped(preview.digest)}</code></p>
      ${blockers.length ? details("工程缺口（需先处理）", table(["代码","对象","原因"], blockers.map(b=>[b.code,b.reference,b.message])), true) : ""}
      ${details("需求与工程验收场景", requirementMatrix(run,run.logical_design || {}), true)}
      ${details("可执行组件、依赖和构建顺序", `<p>${escaped(list(engineering.build_order).join(" → "))}</p>` + table(["组件","目录","适配器","依赖","提供","消费","交付方式"],list(engineering.components).map(c=>[c.id,c.root,c.adapter,c.build_after,c.provides,c.consumes,c.delivery])) + (Object.keys(binding).length ? kv(Object.entries(binding)) : ""), true)}
      ${details("资源与契约绑定", table(["资源","提供方","作用域","迁移所有者"],list(engineering.resources).map(r=>[r.id,r.provider,r.scope,r.migration_owner]))+table(["契约","版本","提供者","消费者"],Object.entries(engineering.bindings || {}).map(([id,b])=>[id,b.version,b.provider,b.consumers])))}
      ${details("必选验收及冻结约束", `<p>Profile ${escaped(engineering.profile)} · ${escaped(engineering.required)}</p>` + table(["检查","驱动","目标","模式","规格"],list(engineering.checks).map(c=>[c.check_id,c.driver,c.targets,c.mode,c.spec || c.action]))+kv(Object.entries(preview.retained_acceptance || {}).filter(([key])=>["digest","status","coverage_floor","unchanged"].includes(key))), true)}
      ${jsonDetails("完整预检证据", preview)}`;
}

export function designStageCard(run,id) {
  const logical = run.logical_design || run.stages?.architecture?.draft?.architecture;
  if (id === "architecture") {
    if (!logical) return "";
    return `<section class="record design-card"><h3>逻辑架构方案</h3><p>${list(logical.boundaries).length} 个模块边界 · ${list(logical.repo_layout).length} 个路径 · ${new Set(list(logical.boundaries).flatMap(b=>list(b.requirement_ids))).size}/${reqIds(run).length} 项需求已声明映射（未验证）</p></section>`;
  }
  const preview = run.design_preview;
  const blockers = designBlockers(run);
  if (!preview && !blockers.length) return "";
  return `<section class="record design-card" aria-label="工程设计预检"><h3>工程设计预检</h3>
    ${preview ? `<p>${list(preview.engineering?.components).length} 个可执行组件 · ${list(preview.engineering?.required).length} 项必选检查</p>` : ""}
    ${blockers.length ? `<div class="problem">阻塞 ${blockers.length} 项。${table(["原因","对象","说明"],blockers.map(b=>[b.code,b.reference,b.message]))}</div>` : preview?.preview_ready === true ? "<p>预检通过，待生成并确认任务图谱。代码尚未验收。</p>" : "<p>等待预检完成。</p>"}
    ${preview ? '<button type="button" data-file="engineering_preview" class="secondary">查看工程预检与需求追踪</button>' : ""}
  </section>`;
}

export function designConfirmationCard(run) {
  const signed = run.design_confirmation;
  const prepared = run.design_prepared;
  const plan = run.design_plan;
  return `<section class="record design-card" aria-label="设计与计划绑定"><h3>设计与计划绑定</h3>
    <p>${signed ? "已冻结当前设计与计划版本" : "核对当前设计和计划后再确认"}</p>
    ${kv([["设计绑定摘要",signed?.design_digest || plan?.design_digest || prepared?.digest], ["任务计划摘要",signed?.plan_digest || plan?.plan_digest], ["计划修订",signed?.plan_ref?.revision || plan?.plan_ref?.revision || run.plan_ref?.revision], ["冻结规则摘要",signed?.policy_digest], ["执行计划",signed?.execution_plan_id]])}
    <p>${signed ? "签署仅对上述摘要有效；执行由服务器再次校验。" : "确认将由服务器校验当前设计摘要与计划版本，过期记录必须重新确认。"}</p></section>`;
}

function recoveryAdvice(w) {
  if (w.recovery_action === "retry_same_version") return "处理 CLI 环境问题后，在证据与接管面板按冻结版本重试；服务器再次校验。";
  if (w.recovery_action === "wait_quota") return "等待已记录的额度恢复时间" + (w.quota_wait?.retry_at ? "：" + w.quota_wait.retry_at : "") + "（仅在预算窗口内可重试）";
  if (w.recovery_action === "new_revision") return "本次不能盲目重试。核对证据、修订后再确认执行。";
  if (w.recovery_action === "independent_gate") return "候选已导入，交由 Studio 宿主测试。";
  return "";
}
export function workspaceEvidence(execution) {
  if (!execution) return "";
  const rows = Object.values(execution.lanes || {}).filter(l=>l.worker_result?.requested_backend === "codex_workspace" || execution.options?.lane_config?.[l.id]?.coding_worker === "codex_workspace");
  if (!rows.length) return "";
  return `<section class="record design-card" aria-label="Codex 工作区执行证据"><h3>Codex 工作区执行证据</h3>
    <p>请求、真实 CLI 调用、候选导入与独立验收分别记录。导入不等于验收通过。</p>
    ${table(["工作包","请求执行器","实际后端与调用","候选变更","独立泳道验收","阻塞"],rows.map(l=>{
      const w = l.worker_result || {};
      return [l.id,"Codex 工作区",w.cli_invoked === true ? "已调用 · " + (w.actual_backend || "未提供后端名称") : w.status === "blocked" ? "未调用" : w.transport_started ? "传输已启动；待调用证据" : "未取得调用证据",
        w.status === "imported" ? `已导入（${list(w.changed_paths).length} 文件）` : w.status === "blocked" ? "阻塞未导入" : "待导入",
        w.status === "imported" && ["passed","merged"].includes(l.status) ? "已通过" : l.status === "failed" || l.status === "awaiting_approval" ? "未通过" : "待验证",[w.error_category,recoveryAdvice(w)].filter(Boolean).join("；")];
    }))}
    ${rows.map(l=>{const w=l.worker_result;if(!w)return "";return `<details><summary>${escaped(l.id)} · 审计与候选记录</summary>${kv([["候选 ID",w.candidate_id],["基准提交",w.base_commit],["冻结验收摘要",w.acceptance_digest],["候选摘要",w.content_digest],["已导入文件",w.changed_paths],["独立任务记录",list(l.tasks).map(t=>t.id + ": " + (t.test_summary?.exit_code == null ? "待验证" : "退出码 " + t.test_summary.exit_code))]])}</details>`}).join("")}
    ${execution.options?.recovery && execution.status === "awaiting_approval" ? '<button type="button" data-do="openRecovery" class="secondary">打开证据与接管</button>' : ""}
    <p>${execution.report?.passed === true && execution.status === "complete" ? "集成验收已通过，正式交付仍以审批和发布证据为准。" : "集成验收尚未通过或尚未完成。"}</p>
  </section>`;
}
