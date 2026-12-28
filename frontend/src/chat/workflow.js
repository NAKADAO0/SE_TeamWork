export const phases = [
  {
    name: "需求与设计",
    stages: { input: "项目简报", requirements: "需求分析", product: "产品设计", detailed_design: "详细设计" },
  },
  {
    name: "架构与编排",
    stages: {
      architecture: "系统架构",
      planning: "任务图谱规划",
      confirmation: "计划确认",
      execution: "编排执行",
      checkpoint: "架构与编排检查点",
    },
  },
  { name: "验证交付", stages: { delivery: "构建与审查" } },
];
export const stages = Object.assign({}, ...phases.map((p) => p.stages));
export const v3Phases = [
  { name: "需求与产品", stages: {input: "项目简报", requirements: "需求分析", product: "产品设计"} },
  { name: "架构、设计与编排", stages: {
    architecture: "逻辑架构", detailed_design: "工程详细设计", planning: "任务图谱规划",
    confirmation: "计划确认", execution: "编排执行", checkpoint: "架构与编排检查点",
  } },
  phases[2],
];
export const phasesFor = run => run?.design_flow === "v3" ? v3Phases : phases;
export const stagesFor = run => Object.assign({}, ...phasesFor(run).map(p => p.stages));
export function liveFlow(execution) {
  if (!execution) return null;
  const results = {},
    running = new Map();
  for (const event of execution.task_steps || []) running.set(event.lane, event.task);
  for (const lane of Object.values(execution.lanes || {})) {
    if (["merged", "passed"].includes(lane.status)) {
      running.delete(lane.id);
      for (const t of lane.tasks || []) results[t.id] = t;
    } else if (lane.status === "awaiting_approval")
      running.set(lane.id, running.get(lane.id) || lane.tasks?.[0]?.id);
  }
  return {
    results,
    cursor: 0,
    status: execution.status,
    execution: { batches: [[...running.values()].filter(Boolean)] },
  };
}
export const phaseOf = (stage, run) => phasesFor(run).findIndex((p) => Object.hasOwn(p.stages, stage));
export function stageOf(run, execution) {
  if (run?.status !== "complete") return run?.stage || "input";
  if (execution?.status !== "complete" || !execution.report?.passed) return "execution";
  return execution.report.commit_sha &&
    run.architecture_checkpoint?.commit_sha !== execution.report.commit_sha
    ? "checkpoint"
    : "delivery";
}
export function approvable(review, report) {
  return Boolean(
    report?.passed &&
    report.commit_sha &&
    review?.mode === "live" &&
    review.status === "awaiting_human" &&
    review.commit_sha === report.commit_sha,
  );
}
export function pendingNotes(run) {
  const seen = run.stages[run.stage]?.draft?.roundtable_message_ids || [];
  return (run.roundtable_messages || [])
    .filter((m) => m.stage === run.stage && !seen.includes(m.id))
    .map((m) => m.text)
    .join("\n");
}
export function intent(run, execution) {
  if (!run) return "create";
  if (run.status === "complete") return execution?.status === "awaiting_approval" ? "hitl" : null;
  if (run.design_flow === "v3" && run.stage === "detailed_design" && ["paused", "failed"].includes(run.status)) return "revise_design";
  if (
    run.design_flow !== "v3" &&
    run.stage === "architecture" &&
    run.status === "ready" &&
    run.coordinated &&
    run.detailed_design &&
    !run.imported_design &&
    !run.plan_ref
  )
    return "revise_design";
  if (run.status === "needs_input") {
    const b = run.stages[run.stage]?.budget;
    return b && b.used >= b.limit ? "extend_clarification" : "answer";
  }
  if (
    ["requirements", "product", "architecture", ...(run.design_flow === "v3" ? ["detailed_design"] : [])].includes(run.stage) &&
    ["awaiting_confirmation", "needs_resolution"].includes(run.status)
  )
    return "replan";
  if (
    run.roundtable !== false &&
    ["input", "requirements", "product"].includes(run.stage) &&
    ["running", "paused", "ready"].includes(run.status)
  )
    return "message";
  return null;
}

export function outputs(run, plan, execution, review) {
  if (!run) return [];
  const docs = [];
  function add(id, stage, name, hint, icon = "file") {
    docs.push({ id, stage, name, hint, icon });
  }
  const current = (stage) => run.stages[stage]?.draft;
  if (run.input_brief) add("input", "input", "项目简报", "目标与范围");
  if (current("requirements"))
    add("requirements_spec", "requirements", "需求分析文档", "需求规格说明书 · SRS");
  if (current("product")) add("overview_design", "product", "产品设计文档", "概要设计说明书");
  if (run.design_flow === "v3" && run.stages?.architecture?.draft?.architecture)
    add("architecture", "architecture", "逻辑架构方案", "模块边界、路径与需求映射", "layers");
  if (run.design_flow === "v3" && run.logical_design)
    add("logical_design", "detailed_design", "逻辑详细设计", "实体、状态机、流程与契约", "layers");
  if (run.design_flow === "v3" && run.design_preview)
    add("engineering_preview", "detailed_design", "工程设计与预检", "组件、依赖、验收覆盖及阻塞证据", "check");
  if (run.detailed_design) add("detailed_design", "detailed_design", "详细设计文档", "模块、接口与验收");
  if (run.plan_ref && plan?.tasks?.length) {
    add("tasks", "planning", "任务计划", plan.tasks.length + " 项任务", "list");
    if (run.status === "complete") {
      add("l1", "execution", "L1 编排蓝图", "全局流程与节点配置", "graph");
      add("l2", "execution", "L2 工作包泳道", (plan.workstreams?.length || 0) + " 个工作包", "layers");
    }
  }
  if (execution?.report) add("tests", "delivery", "构建与测试报告", "集成门禁与冒烟测试", "check");
  if (execution?.report?.diff)
    add(
      "diff",
      "delivery",
      "Git 变更审查",
      review?.current?.commit_sha === execution.report.commit_sha ? "审查意见与代码差异" : "代码差异",
      "code",
    );
  if (execution?.status === "complete" && execution.report?.passed) {
    add("completion_report", "delivery", "项目完成情况说明书", "交付范围与任务");
    add("requirements_review", "delivery", "需求评审文档", "需求覆盖");
    add("experiment_review", "delivery", "实验评审表", "验证记录");
  }
  return docs;
}
export function dependencies(task) {
  return (task.depends_on || []).map((d) => (typeof d === "string" ? d : d.task_id));
}
export function layers(tasks) {
  const ids = new Set(tasks.map((t) => t.id));
  const done = new Set(),
    rows = [];
  for (const t of tasks) {
    for (const d of dependencies(t)) if (!ids.has(d)) throw Error("缺少前置任务 " + d);
  }
  while (done.size < ids.size) {
    const ready = tasks.filter((t) => !done.has(t.id) && dependencies(t).every((d) => done.has(d)));
    if (!ready.length) throw Error("任务之间存在循环依赖");
    rows.push(ready);
    for (const t of ready) done.add(t.id);
  }
  return rows;
}
export const projectName = (value) => (typeof value === "object" ? value?.name : value);
