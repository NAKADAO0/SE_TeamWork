import test from "node:test";
import assert from "node:assert/strict";
import * as chat from "../src/chat/workflow.js";
import { graph, renderFile, reportText } from "../src/chat/artifacts.js";
import { thread, gate, steps, rewindTargetForPhase } from "../src/chat/timeline.js";
import { routeBar, deltaPlan, configuration } from "../src/chat/versions.js";
import { suggestRecoveryNotes } from "../src/chat/recovery.js";

test("test reports distinguish mock evidence and preserve legacy reports", () => {
  const report = { passed: true, commit_sha: "abc", smoke_scenarios: [], test_summary: {} };
  const render = () => reportText({ id: "tests" }, { execution: { report } });
  assert.doesNotMatch(render(), /验收证据/);
  report.checks = [{ check_id: "callback", status: "passed", mode: "mock", driver: "http" }];
  assert.match(render(), /callback · passed · mock · http/);
});

test("L2 shows actual worktree results and the current task per lane", () => {
  const flow = chat.liveFlow({
    status: "running",
    task_steps: [
      { lane: "A", task: "T1" },
      { lane: "B", task: "T2" },
      { lane: "B", task: "T3" },
    ],
    lanes: { A: { id: "A", status: "merged", tasks: [{ id: "T1" }] } },
  });
  assert.deepEqual(flow.execution.batches, [["T3"]]);
  assert.deepEqual(Object.keys(flow.results), ["T1"]);
  const run = {
    status: "awaiting_confirmation",
    stage: "requirements",
    stages: { requirements: { draft: {} } },
  };
  assert.match(gate({ run }), /人工审核通过/);
});

test("Architecture has three navigable steps and a commit-bound checkpoint", () => {
  const run = {
    status: "complete",
    stage: "confirmation",
    stages: {},
    iteration: { delta: { tasks: ["b"], regression: ["c"], reused: ["W0"] } },
  };
  const execution = { status: "complete", report: { passed: true, commit_sha: "new" } };
  const plan = {
    tasks: [
      { id: "a" },
      { id: "b", depends_on: [{ task_id: "a" }] },
      { id: "c", depends_on: [{ task_id: "b" }] },
    ],
    workstreams: [
      { id: "W0", task_ids: ["a"] },
      { id: "W1", task_ids: ["b", "c"] },
    ],
  };
  const data = { run, plan, execution };
  assert.equal(chat.stageOf(run, execution), "checkpoint");
  assert.match(gate(data), /签署检查点/);
  run.architecture_checkpoint = { commit_sha: "old" };
  assert.equal(chat.stageOf(run, execution), "checkpoint");
  run.architecture_checkpoint.commit_sha = "new";
  assert.equal(chat.stageOf(run, execution), "delivery");
  assert.equal(routeBar(data).match(/data-step=/g).length, 3);
  assert.deepEqual(
    chat.layers(deltaPlan(data).tasks).map((layer) => layer[0].id),
    ["b", "c"],
  );
  assert.match(configuration(data, "l2"), /W1/);
  assert.match(configuration(data, "l1"), /parallelism/);
});

test("A confirmed plan is not a completed execution or a release", () => {
  const run = { status: "complete", stage: "confirmation", stages: {} };
  assert.equal(chat.stageOf(run), "execution");
  assert.equal(chat.stageOf(run, { status: "awaiting_approval" }), "execution");
  assert.equal(chat.stageOf(run, { status: "complete", report: { passed: true } }), "delivery");
  assert.equal(
    chat.approvable(
      { status: "awaiting_human", mode: "live", commit_sha: "a" },
      { commit_sha: "b", passed: true },
    ),
    false,
  );
  assert.equal(
    chat.approvable(
      { status: "awaiting_human", mode: "live", commit_sha: "a" },
      { commit_sha: "a", passed: true },
    ),
    true,
  );
});

test("Only current stage results appear, no superseded artifacts or premature completion", () => {
  const run = {
    input_brief: { summary: "收集" },
    stages: { requirements: { draft: { summary: "新稿" } } },
    artifacts: [{ stage_id: "product", superseded: true }],
    plan_ref: { plan_id: "P" },
  };
  const ids = chat.outputs(run, { tasks: [{ id: "T" }] }).map((x) => x.id);
  assert.deepEqual(ids, ["input", "requirements_spec", "tasks"]);
  run.status = "complete";
  run.stages.architecture = { draft: {} };
  run.iteration = {};
  const docs = chat.outputs(run, { tasks: [{ id: "T" }] }, { lanes: { WP1: {} }, report: {} });
  assert.deepEqual(
    docs.filter((d) => chat.phaseOf(d.stage) === 1).map((d) => d.id),
    ["tasks", "l1", "l2"],
  );
  assert.equal(docs.find((d) => d.id === "tests").stage, "delivery");
});

test("Dependency graph respects parallelism, fan-in and missing references", () => {
  const tasks = [{ id: "C", depends_on: [{ task_id: "A" }, { task_id: "B" }] }, { id: "B" }, { id: "A" }];
  assert.deepEqual(
    chat.layers(tasks).map((row) => row.map((t) => t.id)),
    [["B", "A"], ["C"]],
  );
  assert.throws(() => chat.layers([{ id: "A", depends_on: ["B"] }]), /缺少/);
  assert.throws(() => chat.layers([{ id: "A", depends_on: ["A"] }]), /循环/);
});

test("Supplement during draft blocks confirmation and is routed for revision", () => {
  const run = {
    stage: "product",
    status: "awaiting_confirmation",
    stages: { product: { draft: { roundtable_message_ids: ["1"] } } },
    roundtable_messages: [
      { stage: "product", id: "1" },
      { stage: "product", id: "2", text: "调整留白" },
    ],
  };
  assert.equal(chat.pendingNotes(run), "调整留白");
  assert.equal(chat.intent(run), "replan");
  assert.equal(chat.intent({ ...run, status: "running" }), "message");
  assert.equal(chat.intent({ ...run, status: "needs_input" }), "answer");
});

test("Detailed design can be corrected before the architecture roundtable starts", () => {
  const run = {
    status: "ready",
    stage: "architecture",
    coordinated: true,
    detailed_design: { title: "设计" },
    stages: {},
  };
  assert.equal(chat.intent(run), "revise_design");
  assert.equal(chat.intent({ ...run, status: "running" }), null);
  assert.equal(chat.intent({ ...run, imported_design: { name: "file" } }), null);
});

test("Wide fan-out starts in compact mode and selection reveals the exact task", () => {
  const plan = {
    tasks: [
      { id: "A", title: "基座" },
      ...Array.from({ length: 10 }, (_, i) => ({
        id: "T" + i,
        title: "窗口 " + i,
        depends_on: ["A"],
        description: "对话框 <img src=x> " + i,
      })),
    ],
  };
  const html = graph(plan, "T7");
  assert.match(html, /aria-pressed="true"/);
  assert.match(html, /对话框 &lt;img src=x&gt; 7/);
  assert.match(html, /显示名称/);
  assert.doesNotMatch(html, /交付文件/);
});

test("Visible release follows the current server approval, stale review cannot open a decision", () => {
  const run = { stage: "confirmation", status: "complete", stages: {}, executions: [], source: "<script>" };
  run.architecture_checkpoint = { commit_sha: "sha" };
  const execution = { status: "complete", report: { passed: true, commit_sha: "sha", exe: {} } };
  const review = { current: { mode: "live", status: "awaiting_human", commit_sha: "sha" }, stale: true };
  const state = { run, execution, review, release: { candidate: {} }, docs: [], path: "/studio/runs/A" };
  assert.doesNotMatch(gate(state), /data-do="decide"/);
  assert.doesNotMatch(thread(state), /published|<script>/);
  state.release.approval = { reviewer: "user" };
  assert.match(thread(state), /release\/published/);
  assert.doesNotMatch(renderFile({ id: "input", stage: "input" }, state, run.source), /<script>/);
});

test("QA sections may contain several checks, so never label a section count as the check count", () => {
  const run = {
    stage: "product",
    status: "awaiting_confirmation",
    executions: [],
    source: "预约",
    stages: { product: { draft: { ui_acceptance: [{ title: "首屏", content: "1. 可滚动\n2. 可提交" }] } } },
  };
  const html = thread({ run, docs: [] });
  assert.match(html, /可滚动/);
  assert.doesNotMatch(html, /1 条验收标准/);
});

test("component preview escapes paths and keeps legacy detailed designs readable", () => {
  const design = { summary: "Module summary" };
  const run = {
    stage: "detailed_design",
    status: "awaiting_confirmation",
    executions: [],
    source: "Example",
    stages: {},
    detailed_design: design,
  };
  assert.match(thread({ run, docs: [] }), /Module summary/);
  design.engineering_v2 = {
    components: [
      { id: "api", root: "server", adapter: "jvm.maven" },
      { id: "ui", root: "<script>", adapter: "web.node" },
    ],
  };
  const html = thread({ run, docs: [] });
  assert.match(html, /api · server · jvm.maven/);
  assert.match(html, /ui · &lt;script&gt; · web.node/);
  assert.doesNotMatch(html, /<script>/);
});

test("report preserves cumulative verification and owner routing", () => {
  const report = { passed: false, commit_sha: "def", smoke_scenarios: [], test_summary: {},
    route: { owner: "implementation", owners: ["app"], check_id: "reserve" } };
  const text = reportText({ id: "tests" }, { execution: { report,
    regressions: [{ id: "M1", commit_sha: "abc", required: ["A", "B"] }] } });
  assert.match(text, /M1 · 2 项 · abc/);
  assert.match(text, /implementation · app · reserve/);
});

test("PR6 report and delivery card render four states, observability metrics, traceability, and packaging warnings", () => {
  const run = { id: "RUN-1", stage: "confirmation", status: "complete", stages: {}, executions: [], source: "多端" };
  run.architecture_checkpoint = { commit_sha: "sha1" };
  const execution = {
    status: "complete",
    design: { engineering_v2: { components: [] } },
    report: { passed: true, commit_sha: "sha1", smoke_scenarios: [{ name: "S1", passed: true }], test_summary: {} },
    observability: {
      stages: {
        build_passed: true,
        mock_integration_passed: true,
        live_integration_passed: null,
        awaiting_human_approval: true,
        published: false,
        modes_covered: ["local"],
      },
      metrics: {
        platform_failures: 1,
        model_failures: 2,
        human_interventions: 1,
        human_edits: 0,
        retries: 3,
        check_duration_seconds: 2.5,
        total_duration_seconds: 12.0,
        model_calls: 6,
        total_tokens: 1234,
      },
      traceability: [
        {
          id: "R1",
          required: true,
          workstreams: [{ id: "WP1", title: "服务", status: "merged", retries: 1, interventions: 0 }],
          scenarios: [{ check_id: "S1", status: "passed", mode: "local", driver: "http" }],
          repairs: [{ source: "recovery.review", lane: "WP1", rule_ids: ["SCOPE"], summary: "fix" }],
        },
      ],
    },
  };
  const release = {
    candidate: { sha256: "deadbeef" },
    platform_packaging_required: [{ component_id: "client", adapter: "client.miniapp" }],
    manifest: {
      delivery_mode: "source_only",
      manifest_digest: "cafebabe",
      environment_mode: "local",
      migrations: [{ resource: "db", version: "v1" }],
      platform_packaging_required: [{ component_id: "client", adapter: "client.miniapp" }],
    },
  };
  const text = reportText({ id: "tests" }, { run, execution, release });
  assert.match(text, /真实联调：真实联调未配置/);
  assert.match(text, /平台失败：1 · 模型失败：2/);
  assert.match(text, /仍需平台侧打包：client（client\.miniapp）/);
  assert.match(text, /R1（必选）/);
  assert.match(text, /SCOPE/);

  const html = thread({ run, execution, release, review: { current: null }, docs: [], path: "/studio/runs/RUN-1" });
  assert.match(html, /构建通过/);
  assert.match(html, /模拟\/本地通过/);
  assert.match(html, /真实联调未配置/);
  assert.match(html, /等待人工审批/);
  assert.match(html, /data-do="rebuildVerify"/);
  assert.match(html, /client（client\.miniapp）/);
  assert.match(html, /绑定项目 Git 仓库/);
  const gateHtml = gate({ run, execution, release: {}, review: { current: null }, docs: [], path: "/studio/runs/RUN-1" });
  assert.match(gateHtml, /data-do="quickApprove"/);
  assert.match(gateHtml, /一键审批放行/);
  assert.match(gateHtml, /AI 加强审查（可选）/);
});

test("Chat UI upgrades: engineering_v2 iterate button, openPolicy, inline HITL blocker card, and 4-tab tests report", () => {
  const run = {
    id: "RUN-V2",
    stage: "confirmation",
    status: "complete",
    stages: {},
    executions: [],
    source: "多组件项目",
    architecture_checkpoint: { commit_sha: "sha2" },
    detailed_design: { engineering_v2: { components: [{ id: "api" }] } },
  };
  const execution = {
    status: "complete",
    options: { recovery: true },
    report: { passed: true, commit_sha: "sha2", smoke_scenarios: [{ name: "S1", passed: true }], test_summary: {} },
    observability: {
      stages: { build_passed: true, mock_integration_passed: true, live_integration_passed: null, awaiting_human_approval: true, published: false, modes_covered: ["local"] },
      metrics: { platform_failures: 0, model_failures: 1, human_interventions: 0, human_edits: 0, retries: 1, check_duration_seconds: 1.5, model_calls: 4, total_tokens: 900 },
      traceability: [{ id: "R1", required: true, workstreams: [{ id: "WP1", title: "服务", status: "merged", retries: 1, interventions: 0 }], scenarios: [{ check_id: "S1", status: "passed", mode: "local" }], repairs: [{ source: "recovery.review", lane: "WP1", rule_ids: ["PROJ-STATE-01"], summary: "tx" }] }],
    },
  };
  const rb = routeBar({ run, execution, plan: { tasks: [] } }, [run], []);
  assert.equal((rb.match(/data-step=/g) || []).length, 3);
  assert.match(rb, /data-do="openPolicy"/);
  assert.match(rb, /data-do="iterate"/);

  const blockedExec = {
    status: "awaiting_approval",
    options: { recovery: true },
    lanes: { WP4: { id: "WP4", title: "库存", status: "awaiting_approval", tasks: [{ id: "T4", test_summary: { stderr: "boom" } }] } },
    recovery_log: [{ lane: "WP4", kind: "review", rule_ids: ["TXN-NONNEG-01"], reason: "库存扣减未保证非负" }],
  };
  const blockedHtml = thread({ run: { ...run, architecture_checkpoint: null }, execution: blockedExec, docs: [], path: "/studio/runs/RUN-V2" });
  assert.match(blockedHtml, /hitl-inline-card/);
  assert.match(blockedHtml, /TXN-NONNEG-01/);
  assert.match(blockedHtml, /data-do="openRecovery"/);

  const reportHtml = renderFile(
    { id: "tests", stage: "delivery", name: "构建与测试报告" },
    { run, execution, release: { platform_packaging_required: [{ component_id: "app", adapter: "android.gradle" }], manifest: { delivery_mode: "source_only", manifest_digest: "abc" } } },
    "# fallback",
  );
  for (const tab of ["overview", "trace", "manifest", "logs"]) {
    assert.match(reportHtml, new RegExp(`data-report-tab="${tab}"`));
    assert.match(reportHtml, new RegExp(`data-report-panel="${tab}"`));
  }
  assert.match(reportHtml, /PROJ-STATE-01/);
  assert.match(reportHtml, /android\.gradle/);
});

test("suggestRecoveryNotes produces actionable prefilled notes and prefers backend hints", () => {
  const missingNotes = suggestRecoveryNotes({
    lane: { id: "WP1_IMPL", tasks: [] },
    task: {
      id: "T-MSG-I2",
      title: "鉴权",
      test_summary: {
        stderr:
          "未按当前 L2 任务生成文件：期望 ['app/audit.py', 'app/auth.py', 'app/routers/auth.py']，实际 ['app/routers/auth.py']\n覆盖率 None 未满足 80%",
      },
    },
    events: [],
  });
  assert.ok(missingNotes.length >= 2);
  assert.equal(missingNotes[0].label, "补齐缺失文件并重验");
  assert.match(missingNotes[0].note, /app\/audit\.py/);
  assert.match(missingNotes[0].note, /app\/auth\.py/);
  assert.deepEqual(missingNotes[0].rule_ids, ["ORCH-SCOPE-01"]);

  const reviewNotes = suggestRecoveryNotes({
    lane: { id: "WP3", tasks: [] },
    task: { id: "T3", title: "订单", test_summary: {} },
    events: [
      {
        lane: "WP3",
        kind: "review",
        outcome: "rejected",
        rule_ids: ["TXN-NONNEG-01"],
        reviews: [{ passed: false, file: "app/orders.py", suggestion: "保证事务原子回滚", rule_ids: ["TXN-NONNEG-01"] }],
      },
    ],
  });
  assert.equal(reviewNotes[0].label, "按独立审查意见修复");
  assert.match(reviewNotes[0].note, /app\/orders\.py/);

  const remoteFirst = suggestRecoveryNotes({
    lane: { id: "WP8", tasks: [] },
    task: { id: "T8", title: "联调", test_summary: {} },
    execution: {
      recommended_notes: {
        WP8: [{ label: "服务端推荐", rule_ids: ["ORCH-SCOPE-01"], note: "服务端生成的首选批注" }],
      },
    },
  });
  assert.equal(remoteFirst[0].label, "服务端推荐");
  assert.equal(remoteFirst[0].note, "服务端生成的首选批注");

  const fallback = suggestRecoveryNotes({ lane: { id: "WP9", tasks: [] }, task: { id: "T9", title: "兜底" } });
  assert.ok(fallback.length >= 1);
  assert.match(fallback[0].note, /WP9/);
});

test("top phase bar exposes rewind targets when stopped/blocked and hides while running", () => {
  const baseRun = {
    id: "RUN-1",
    version: 0,
    stage: "confirmation",
    status: "complete",
    plan_ref: { plan_id: "P1", revision: 1 },
    detailed_design: { target_stack: { backend: "fastapi" } },
    stages: { architecture: { draft: {} } },
  };
  const blockedExec = { status: "awaiting_approval" };
  const barHtml = routeBar({ run: baseRun, execution: blockedExec, plan: { tasks: [] } }, [baseRun], []);
  assert.doesNotMatch(barHtml, /rerun-btn|data-do="rerunExecution"/);

  const stepsHtml = steps({ run: baseRun, execution: blockedExec });
  assert.match(stepsHtml, /data-phase="0"[^>]*data-rewind="design_end"/);
  assert.match(stepsHtml, /data-phase="1"[^>]*data-rewind="execution_start"/);
  assert.equal(rewindTargetForPhase(0, { run: baseRun, execution: blockedExec })?.target, "design_end");
  assert.equal(rewindTargetForPhase(1, { run: baseRun, execution: blockedExec })?.target, "execution_start");

  const runningExec = { status: "running" };
  assert.equal(rewindTargetForPhase(0, { run: baseRun, execution: runningExec }), null);
  assert.equal(rewindTargetForPhase(1, { run: baseRun, execution: runningExec }), null);
});

test("design completion requires a rule source before architecture", () => {
  const run = { stage: "architecture", status: "ready", stages: {}, detailed_design: {} };
  const pending = gate({ run });
  assert.match(pending, /人工上传 JSON/);
  assert.match(pending, /自动生成/);
  assert.doesNotMatch(pending, /data-do="start"/);
  run.project_rules = { rule_source: "upload", structured: { rules: [{}] } };
  assert.match(gate({ run }), /data-do="start"/);
  assert.match(gate({ run }), /下载 JSON/);
});
