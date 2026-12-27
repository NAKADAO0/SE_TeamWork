const escape = (v) =>
  String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const pretty = (v) => escape(JSON.stringify(v, null, 2));
const names = {
  arbitration_open: "契约冲突",
  arbitration_decision: "契约裁决",
  agent: "Agent 决策",
  test_change: "用例变更",
  patch_review: "修复审查",
  route: "异常分派",
  review: "代码审查",
  verified: "节点证据",
  precommit: "提交前检查",
  takeover: "接管",
  integration: "集成验证",
  decision: "审批决定",
};

const parsePathList = (raw) => {
  const quoted = Array.from(String(raw || "").matchAll(/['"]([^'"]+)['"]/g), (m) => m[1].trim()).filter(Boolean);
  if (quoted.length) return [...new Set(quoted)];
  return [...new Set(String(raw || "").split(",").map((s) => s.trim()).filter(Boolean))];
};

export function suggestRecoveryNotes({ lane, task, events = [], execution = {} } = {}) {
  const laneId = lane?.id || "";
  const seen = new Set();
  const out = [];
  const push = (item) => {
    const note = String(item?.note || "").trim();
    if (!note || seen.has(note)) return;
    seen.add(note);
    out.push({
      label: String(item?.label || "推荐修复批注"),
      rule_ids: [...new Set((item?.rule_ids || []).map((r) => String(r).trim()).filter(Boolean))],
      note,
    });
  };

  // Prefer server-computed recommendations when available.
  const remote = laneId ? execution?.recommended_notes?.[laneId] : null;
  if (Array.isArray(remote)) {
    for (const item of remote) push(item);
  }

  // Local deterministic fallback/enrichment for offline tests and older snapshots.
  const laneEvents = (events || []).filter((e) => e?.lane === laneId);
  const texts = [];
  const pushText = (v) => {
    const s = String(v || "").trim();
    if (s && !texts.includes(s)) texts.push(s);
  };
  pushText(task?.test_summary?.stderr);
  pushText(task?.test_summary?.stdout);
  for (const t of lane?.tasks || []) {
    pushText(t?.test_summary?.stderr);
    pushText(t?.test_summary?.stdout);
  }
  const latestRoute = [...laneEvents].reverse().find((e) => e?.kind === "route");
  pushText(latestRoute?.reason);
  const combined = texts.join("\n");

  const mismatch = combined.match(/未按当前\s*L2\s*任务生成文件[：:]\s*期望\s*\[([^\]]*)\][，,]\s*实际\s*\[([^\]]*)\]/);
  if (mismatch) {
    const expected = parsePathList(mismatch[1]);
    const actual = new Set(parsePathList(mismatch[2]));
    const missing = expected.filter((p) => !actual.has(p));
    const targetDesc = (missing.length ? missing : expected).join("、");
    const actualDesc = actual.size ? [...actual].sort().join("、") : "无";
    push({
      label: "补齐缺失文件并重验",
      rule_ids: ["ORCH-SCOPE-01"],
      note: `请严格补齐本泳道缺失的声明文件：${targetDesc}（上一轮仅生成：${actualDesc}）。保持已生成文件与冻结接口契约一致，禁止跳过测试、修改冻结测试或输出白名单之外的文件；完成后重新执行全量测试并确认覆盖率达标。`,
    });
  }

  const latestReview = [...laneEvents].reverse().find((e) => e?.kind === "review");
  if (latestReview?.outcome === "rejected") {
    const issues = (latestReview.reviews || []).filter((r) => r && !r.passed);
    const ruleIds = [...(latestReview.rule_ids || [])];
    const parts = [];
    for (const item of issues.slice(0, 4)) {
      ruleIds.push(...(item.rule_ids || []));
      const loc = String(item.file || "").trim();
      const advice = String(item.suggestion || item.reason || "").trim().slice(0, 240);
      const retest = String(item.retest || "").trim().slice(0, 120);
      let seg = `${loc ? loc + "：" : ""}${advice}`;
      if (retest) seg += `（复验：${retest}）`;
      if (seg) parts.push(seg);
    }
    if (parts.length) {
      push({
        label: "按独立审查意见修复",
        rule_ids: ruleIds,
        note: `请按独立审查退回意见逐项修复：${parts.join("；")}。修复时保留全部校验与冻结测试断言，完成后重新提交审查与测试。`,
      });
    }
  }

  const cov = combined.match(/覆盖率\s*([^\s未]+)\s*未满足\s*([0-9]+%?)/);
  if (cov) {
    const targetCov = cov[2].endsWith("%") ? cov[2] : `${cov[2]}%`;
    push({
      label: "修复阻断并补足覆盖率",
      rule_ids: ["PROJ-QA-01"],
      note: `当前覆盖率 ${cov[1]} 未达到 ${targetCov}：请先修复导致测试未执行或文件缺失的阻断项，确保本泳道所有声明模块均被真实实现、导入并被现有测试覆盖（禁止删除校验、伪造断言或 skip）。`,
    });
  }

  if (/契约冲突|契约不一致|合并冲突|merge conflict/i.test(combined)) {
    push({
      label: "按冻结契约对齐接口",
      rule_ids: ["ORCH-SCOPE-01"],
      note: "请以冻结的 api_contracts 与上游接口签名为唯一依据，对齐路由路径、参数、状态码和返回结构，消除冲突后重新执行全部验证且不得改动冻结测试。",
    });
  }

  const hitRules = combined.match(/\b(?:PY|CS5?|PROJ|ORCH|TXN)-[A-Z0-9-]+/g) || [];
  if (/(?:assert|error cs|syntaxerror|traceback|failed|命中禁止模式|禁止通过字符串拼接)/i.test(combined) || hitRules.length) {
    const firstErr = combined
      .split(/\r?\n/)
      .map((l) => l.trim())
      .find((l) => /(?:assert|error|syntaxerror|failed|禁止|未按|覆盖率)/i.test(l));
    push({
      label: "修复核心报错并保持冻结测试",
      rule_ids: hitRules.length ? hitRules.slice(0, 4) : ["PROJ-QA-01"],
      note: `请围绕核心报错修复实现：${(firstErr || "参见下方测试 stderr").slice(0, 220)}。严禁修改、弱化或跳过冻结测试，修复后复跑对应验证并检查受影响边界条件。`,
    });
  }

  if (!out.length) {
    const title = String(task?.title || laneId || "当前任务");
    const snippet = combined ? combined.split(/\r?\n/)[0].trim().slice(0, 180) : "参见执行记录与测试输出";
    push({
      label: "按报错定向修复并复验",
      rule_ids: [],
      note: `请针对泳道 ${laneId || ""}（${title}）的最新阻断原因定向修复实现：${snippet}。保留冻结契约与测试断言，修复后重新执行测试验证。`,
    });
  }

  return out.slice(0, 3);
}

export function timingHtml(timing) {
  const stages = Object.entries(timing?.stages || {});
  if (!stages.length) return "";
  const names = new Map(Object.entries({
    contract: "基座与契约", dispatch: "调度", module_sandbox_worker: "泳道执行",
    context_node: "上下文", generator_node: "代码生成", gate_node: "质量门禁",
    reflection_node: "失败分析", merge: "合并", regression: "里程碑回归",
    milestone_repair: "里程碑修复", integration: "集成验收",
    integration_repair: "集成修复", qa_rework: "验收返工",
  }));
  const seconds = (ms) => ms == null ? "—" : (Number(ms) / 1000).toFixed(2) + " 秒";
  const lanes = Object.entries(timing.lanes || {}).sort(([, a], [, b]) =>
    ((b.ready_wait_ms || 0) + (b.merge_wait_ms || 0)) -
    ((a.ready_wait_ms || 0) + (a.merge_wait_ms || 0)));
  return `<details><summary>编排耗时与等待 · ${lanes.length} 条泳道</summary>
    <p>按累计等待时间排序。就绪等待从调度器发现可执行任务时开始，等待合并从泳道结束时开始。</p>
    ${lanes.map(([id, t]) => `<div class="rc-row"><b>${escape(id)}</b><span>就绪等待 ${seconds(t.ready_wait_ms)} · 执行 ${seconds(t.duration_ms)} · 等待合并 ${seconds(t.merge_wait_ms)}</span></div>`).join("")}
    <p>各阶段按已结束的调用累计。并发和嵌套阶段的时间有重叠。</p>
    ${stages.map(([key, t]) => `<div class="rc-row"><b>${escape(names.get(key) || key)}</b><span>${escape(t.count)} 次 · 累计 ${seconds(t.total_ms)} · 最长 ${seconds(t.max_ms)}</span></div>`).join("")}
  </details>`;
}

export function recoveryPanel({ execution: s, path }, api, refresh) {
  if (!s?.options?.recovery) return;
  const box = document.createElement("dialog");
  box.className = "recovery-panel";
  const events = s.recovery_log || [];
  const lanes = Object.values(s.lanes || {});
  const canEdit =
    s.status === "awaiting_approval" ||
    (s.status === "failed" && lanes.some((l) => l.status === "awaiting_approval"));
  const choices = lanes.filter(
    (l) =>
      l.status === "awaiting_approval" ||
      (l.status === "merged" &&
        l.sandbox?.isolation !== "base" &&
        s.report &&
        !s.report.passed),
  );
  const obs = s.observability;
  const traceHtml = (obs?.traceability || []).length
    ? `<h3>需求下钻追溯</h3>${obs.traceability
        .map(
          (req) => `<details><summary>${escape(req.id)}${req.required ? "（必选）" : ""} · ${req.workstreams?.length || 0} 工作包 · ${req.scenarios?.length || 0} 场景 · ${req.repairs?.length || 0} 修复</summary>
            <div style="padding-left:12px">
              ${(req.workstreams || []).map((w) => `<p>工作包 ${escape(w.id)} ${escape(w.title)} · ${escape(w.status)}（重试 ${w.retries} / 接管 ${w.interventions}）</p>`).join("")}
              ${(req.scenarios || []).map((sc) => `<p>场景 ${escape(sc.check_id)} · ${escape(sc.status)} · ${escape(sc.mode || "local")}${sc.duration != null ? " · " + sc.duration + "s" : ""}</p>`).join("")}
              ${(req.repairs || []).map((rp) => `<p>修复 ${escape(rp.source)} · ${escape(rp.lane || "")}${rp.rule_ids?.length ? " [" + escape(rp.rule_ids.join(", ")) + "]" : ""} · ${escape(rp.summary || "")}</p>`).join("")}
            </div></details>`,
        )
        .join("")}`
    : "";
  const metricsHtml = obs?.metrics
    ? `<p>平台失败 ${obs.metrics.platform_failures} · 模型失败 ${obs.metrics.model_failures} · 人工接管 ${obs.metrics.human_interventions}（修改 ${obs.metrics.human_edits}） · 重试 ${obs.metrics.retries}${obs.metrics.check_duration_seconds != null ? ` · 检查耗时 ${obs.metrics.check_duration_seconds}s` : ""}${obs.metrics.total_tokens != null ? ` · Token ${obs.metrics.total_tokens}` : ""}</p>`
    : "";
  box.innerHTML = `<header><div><small>SE STUDIO　/　执行记录</small><h2>证据与接管</h2></div><button id="rc-close">关闭</button></header>
  <p>检查点　${escape(s.checkpoint_id)} · ${escape(s.status)}</p>
  ${metricsHtml}
  ${timingHtml(s.timing)}
  ${s.model_slots?.count ? `<p>模型并发峰值 ${escape(s.model_slots.peak)} / ${escape(s.model_slots.capacity)} · 累计排队 ${(s.model_slots.wait_ms / 1000).toFixed(2)} 秒</p>` : ""}
  ${s.draft_stats?.started ? `<p>提前开发 ${escape(s.draft_stats.started)} 项 · 已复用 ${escape(s.draft_stats.reused)} 项 · 已丢弃 ${escape(s.draft_stats.discarded)} 项</p>` : ""}
  ${s.review_stats ? '<p>代码审查共 ' + s.review_stats.total + ' 片，复用 ' + s.review_stats.hits + ' 片，重新审查 ' + s.review_stats.misses + ' 片。网络重试 ' + (s.execution_limits?.transport_retries || 0) + ' 次。</p>' : ''}
  <button id="rc-origin">查看文件来源</button><section id="rc-audit"></section>
  ${s.budget_stop ? '<h3>预算暂停</h3><pre>' + pretty(s.budget_stop) + '</pre>' : ''}
  ${(s.regressions || []).map(m => '<p>已通过 ' + escape(m.id) + ' · ' + escape(m.required.length) + ' 项 · ' + escape(m.commit_sha) + '</p>').join('')}
  ${traceHtml}
  ${supervisionHtml(s.supervision)}
  <h3>泳道与依赖</h3>
  ${(s.plan?.workstreams || [])
    .map((l) => {
      const w = s.waiting?.[l.id];
      return `<div class="rc-row"><b>${escape(l.id)}　${escape(l.title)}</b><span>${escape(w ? w.reason + " · " + w.owners.join(", ") : s.lanes[l.id]?.status || "等待调度")}</span></div>`;
    })
    .join("")}
  <h3>缺陷核销</h3>
  ${(s.qa || []).map((q) => `<details><summary>${escape(q.id + " · " + q.key + " · " + q.status)}　${q.attempts?.length || 0} 次修复</summary><pre>${pretty(q)}</pre></details>`).join("") || "暂无集成缺陷"}
  <section id="rc-edit"></section><p role="alert"></p>
  <h3>事件与证据 · ${events.length}</h3>
  ${[...events]
    .reverse()
    .map((e) => {
      const ruleChips = (e.rule_ids || []).length
        ? e.rule_ids.map((r) => `<span class="rule-chip">${escape(r)}</span>`).join("")
        : "";
      const brief = String(e.reason || e.comment || e.review?.reason || "").slice(0, 240);
      return `<details><summary>${escape(e.lane)}　${escape(names[e.kind] || e.kind)}　${escape(e.owner || e.outcome || e.commit?.slice(0, 8) || "")}${e.rule_ids?.length ? `　[${escape(e.rule_ids.join(", "))}]` : ""}</summary>
        ${brief || ruleChips ? `<div class="rc-event-summary">${ruleChips}<span>${escape(brief)}</span></div>` : ""}
        <details><summary>原始 JSON</summary><pre>${pretty(e)}</pre></details>
      </details>`;
    })
    .join("")}`;
  document.body.append(box);
  box.onclose = () => box.remove();
  const find = (id) => box.querySelector("#rc-" + id);
  find("close").onclick = () => box.close();
  find("origin").onclick = async () => {
    const target = find("audit");
    target.textContent = "正在核对工作区与写入记录…";
    try {
      const report = await api(path + "/file-provenance");
      if (!report.available) {
        target.textContent = "本次运行没有文件写入记录，无法追溯来源。";
        return;
      }
      const names = { template:"模板", confirmed_contract:"已确认契约", generator:"代码生成", scaffold:"基座生成", independent_qa:"独立测试",
        debug_agent:"调试修复", human:"人工编辑", worker:"隔离工作器", baseline:"冻结基线",
        inherited:"继承", patch:"局部补丁", integration_repair:"集成修复",
        unattributed:"来源未知", unreadable:"无法读取" };
      target.innerHTML = "<p>主工作区 " + escape(report.commit?.slice(0, 10) || "尚未提交") +
        (report.dirty ? " · 有未提交变更" : "") + " · 无法归属 " + report.unknown + " 项</p>" +
        report.files.map(f => "<details><summary>" + escape(f.path) + " · " +
          escape(names[f.source] || f.source) + "</summary><pre>" +
          pretty({ current: f, history: report.writes.filter(w => w.path === f.path) }) +
          "</pre></details>").join("");
    } catch (err) { target.textContent = err.message; }
  };
  async function submit(endpoint, payload) {
    for (const b of box.querySelectorAll("section button")) b.disabled = true;
    try {
      await api(path + "/" + endpoint, {
        ...payload,
        checkpoint: s.checkpoint_id,
      });
      box.close();
      await refresh();
    } catch (e) {
      box.querySelector('[role="alert"]').textContent = e.message;
      for (const b of box.querySelectorAll("section button"))
        b.disabled = false;
    }
  }
  if (canEdit && choices.length) {
    const tasks = choices.flatMap((l) => l.tasks.map((t) => ({ l, t })));
    find("edit").innerHTML =
      `<h3>接管任务</h3><select aria-label="选择任务" id="rc-task">${tasks.map(({ l, t }, i) => `<option value="${i}">${escape(l.id + " · " + t.title)}</option>`).join("")}</select><div id="rc-slot"></div>`;
    const render = () => {
      const { l, t } = tasks[Number(find("task").value)];
      const arb = events.filter(e => e.lane === l.id &&
        ["arbitration_open", "arbitration_decision"].includes(e.kind)).at(-1);
      if (arb && arb.action !== "recheck") {
        const evidence = arb.evidence;
        const slot = find("slot");
        slot.innerHTML = "<h3>契约冲突</h3><p></p>";
        slot.querySelector("p").textContent = [
          l.id, "版本 " + evidence.version, JSON.stringify(evidence.condition),
          evidence.contract_location + " 要求 " + evidence.contract_expected,
          evidence.test_location + " 要求 " + evidence.test_expected,
          "基线 " + arb.acceptance_digest, "源码 " + arb.revision,
        ].join(" ｜ ");
        if (arb.action === "request_baseline_revision") {
          slot.append("已申请修订。请在关联的新运行中修订并确认基线。");
          const create = document.createElement("button");
          create.textContent = "创建关联运行";
          create.onclick = async () => {
            create.disabled = true;
            try {
              const child = await api(path + "/rerun-execution", {});
              location.assign(location.pathname + "?run=" + encodeURIComponent(child.id));
            } catch (error) {
              create.disabled = false;
              box.querySelector('[role="alert"]').textContent = error.message;
            }
          };
          slot.append(create);
          return;
        }
        const reason = document.createElement("textarea");
        reason.placeholder = "填写裁决理由";
        slot.append(reason);
        for (const [action, label] of [["recheck","误报，重新验证"], ["request_baseline_revision","申请修订基线"]]) {
          const btn = document.createElement("button");
          btn.textContent = label;
          btn.onclick = () => submit("arbitration-decision", {
            action, reason: reason.value.trim(), task_id: t.id, lane: l.id,
            acceptance_digest: arb.acceptance_digest, conflict_id: arb.conflict_id, revision: arb.revision,
          });
          slot.append(btn);
        }
        return;
      }
      const files = t.files_diff || [];
      const review = events
        .filter((e) => e.lane === l.id && e.kind === "review")
        .at(-1);
      const pending =
        review?.outcome === "approval" &&
        !events.some(
          (e) =>
            e.kind === "decision" &&
            e.revision === review.revision &&
            e.lane === l.id,
        );
      const batch = [...new Set(tasks.map(({ l }) => l.id))]
        .map(lane => events.filter(e => e.lane === lane && e.kind === "review").at(-1))
        .filter(r => r?.outcome === "approval" && !events.some(e =>
          e.kind === "decision" && e.lane === r.lane && e.revision === r.revision));
      const suggestions = suggestRecoveryNotes({ lane: l, task: t, events, execution: s });
      const suggestionHtml = suggestions.length
        ? `<div class="rc-suggestions">
            <div class="rc-suggestions-head">
              <strong>推荐批注</strong>
              <span>已自动填入首选建议，可直接修改或点选切换</span>
              <button type="button" id="rc-clear-note">清空</button>
            </div>
            <div class="rc-suggestion-list">
              ${suggestions
                .map(
                  (sg, idx) => `<button type="button" class="rc-suggestion-btn${idx === 0 ? " is-active" : ""}" data-sg-idx="${idx}">
                    <b>${escape(sg.label)}</b>
                    ${sg.rule_ids?.length ? sg.rule_ids.map((r) => `<span class="rule-chip">${escape(r)}</span>`).join("") : ""}
                    <small>${escape(sg.note.slice(0, 110))}${sg.note.length > 110 ? "…" : ""}</small>
                  </button>`,
                )
                .join("")}
            </div>
          </div>`
        : "";
      find("slot").innerHTML =
        `<pre>${escape(t.test_summary?.stderr || t.test_summary?.stdout || "查看下方证据")}</pre>
        <details><summary>查看 Git 差异与测试</summary><pre>${pretty({ files, tests: t.test_summary })}</pre></details>
        ${pending ? `<div class="rc-risk">高风险操作 · ${escape(review.risks.join("；"))}<br>仅对当前代码版本有效。<br><button id="rc-deny">退回</button> <button id="rc-yes">本人批准并复验</button></div>` : ""}
        <select aria-label="选择修改文件" id="rc-file"><option value="">仅批注或重新检查</option>${files.map((d, i) => `<option value="${i}">${escape(d.file_path)}</option>`).join("")}</select>
        <textarea hidden id="rc-code" spellcheck="false" aria-label="修改代码"></textarea>
        ${suggestionHtml}
        <textarea id="rc-note" maxlength="4000" placeholder="已预填推荐批注，可按需修改后提交"></textarea>
        <button id="rc-save">提交修改并继续</button> <button id="rc-check">仅重新验证</button>`;
      if (suggestions.length) {
        find("note").value = suggestions[0].note;
        const sgBtns = Array.from(find("slot").querySelectorAll("[data-sg-idx]"));
        for (const btn of sgBtns) {
          btn.onclick = () => {
            const idx = Number(btn.dataset.sgIdx);
            find("note").value = suggestions[idx]?.note || "";
            box.querySelector('[role="alert"]').textContent = "";
            for (const other of sgBtns) other.classList.toggle("is-active", other === btn);
          };
        }
        const clearBtn = find("clear-note");
        if (clearBtn) {
          clearBtn.onclick = () => {
            find("note").value = "";
            find("note").focus();
            for (const other of sgBtns) other.classList.remove("is-active");
          };
        }
      }
      find("file").onchange = () => {
        const file = files[find("file").value];
        find("code").hidden = !file;
        find("code").value = file?.after_lines.join("\n") || "";
      };
      find("save").onclick = () => {
        const file = files[find("file").value],
          comment = find("note").value.trim();
        if (!file && !comment) {
          box.querySelector('[role="alert"]').textContent =
            "请填写批注或选择需要编辑的文件";
          return;
        }
        submit("orchestration-hitl", {
          task_id: t.id,
          comment,
          ...(file
            ? { file_path: file.file_path, edited_code: find("code").value }
            : {}),
        });
      };
      find("check").onclick = () =>
        submit("orchestration-hitl", { task_id: t.id, recheck: true });
      if (pending && batch.length > 1) {
        const btn = document.createElement("button");
        btn.textContent = "批量审批 " + batch.length + " 个工作包";
        btn.onclick = () => {
          if (window.confirm("批准以下版本并复验？\n" + batch.map(r =>
            r.lane + " " + r.revision.slice(0, 10) + " " + r.risks.join("；")).join("\n")))
            submit("recovery-decision", { approved: true,
              items: batch.map(({lane, revision}) => ({lane, revision})) });
        };
        find("slot").append(btn);
      }
      if (pending)
        for (const id of ["yes", "deny"])
          find(id).onclick = () =>
            submit("recovery-decision", {
              lane: l.id,
              revision: review.revision,
              approved: id === "yes",
            });
    };
    find("task").onchange = render;
    render();
  }
  box.showModal();
}

export async function policyPanel(path, api, refresh) {
  const [rulesResp, flow] = await Promise.all([
    api(path + "/project-rules"),
    api(path + "/workflow").catch(() => ({ legacy: true, locked: false, config: {}, lanes: {} })),
  ]);
  const ruleBook = structuredClone(rulesResp.rules || {});
  const policies = structuredClone({ ...ruleBook.acceptance_policies, ...flow.config?.policies });
  const locked = Boolean(rulesResp.locked || (!flow.legacy && flow.locked));
  const mandatory = new Set(rulesResp.mandatory_ids || []);
  const search = ruleBook.web_search || { enabled: false, mode: "auto", max_keyword: 1, limit: 1 };
  const records = search.enabled ? (await api(path + "/research").catch(() => ({}))).records || [] : [];
  const doc = ruleBook.structured;
  const filename = doc && doc.schema_version.split("/")[0]
    .replace(/[^a-zA-Z0-9_-]/g, "_").replace(/(?<!project)-rules$/, "-project-rules") + ".structured.json";
  const source = ruleBook.rule_source === "upload" ? "人工上传" : "自动生成";
  const reviews = rulesResp.contract_reviews || {};
  const preview = rulesResp.architecture_preview;
  const total = doc?.rules.reduce((n, r) => n + r.acceptance_criteria.length, 0);
  let activeTab = doc ? "structured" : "rules";

  const box = document.createElement("dialog");
  box.className = "recovery-panel";

  const render = () => {
    const rulesList = (ruleBook.detailed_rules || []).map(rule => ({ ...rule, mandatory: mandatory.has(rule.rule_id) }));
    const invariants = ruleBook.domain_invariants || [];
    const matrix = ruleBook.test_matrix || [];
    const lanes = Object.entries(flow.lanes || {}).filter(([, l]) => ["work", "patch"].includes(l.mode));
    const frozenText = ruleBook.frozen_by
      ? `已由 ${escape(ruleBook.frozen_by.reviewer)} 于 ${escape(ruleBook.frozen_by.time)} 冻结`
      : locked
        ? "已锁定（执行已启动或规则已冻结）"
        : "草稿可编辑（执行后自动冻结）";

    box.innerHTML = `<header>
      <div><small>PROJECT RULE BOOK · ${escape(doc?.schema_version || ruleBook.schema_version || "se-project-rules/2.0")} · r${escape(ruleBook.revision || 1)} · ${escape((ruleBook.digest || "").slice(0, 12))}</small>
      <h2>项目规则与验收中心</h2></div>
      <button type="button" id="policy-close">关闭</button>
    </header>
    ${doc ? `<section style="background:#eef3ff;border-radius:12px;padding:14px;overflow-wrap:anywhere">
      <strong>${source} · ${escape(doc.project_name)}</strong>
      <div style="margin:8px 0">${escape(filename)} <button type="button" id="download-structured">下载 JSON</button></div>
      <div>项目规则 ${doc.rules.length} 条 · 验收条件 ${total} 条 · 其他规则 ${rulesList.filter(r => r.source !== "structured").length} 条 · 合计 ${rulesList.length} 条</div>
    </section>` : ""}
    <p>${frozenText}</p>
    ${flow.engineering ? `<section><h3>组件构建顺序</h3>
      <p>${flow.engineering.build_order.map(escape).join(" → ")}</p>
      <p>必测项 ${flow.engineering.required.map(escape).join("、")}</p>
      ${Object.entries(flow.engineering.bindings || {}).map(([id, binding]) =>
        `<p>契约 ${escape(id)} v${escape(binding.version)} · ${escape(binding.provider)} → ${binding.consumers.map(escape).join("、") || "无消费者"}</p>`
      ).join("")}
      ${Object.entries(flow.engineering.coverage).map(([id, cases]) => `<p>${escape(id)} → ${cases.map(escape).join("、")}</p>`).join("")}
      <p>${flow.engineering.blockers.map(escape).join("；")}</p></section>` : ""}
    <p>强制验收 · 禁止空测试与跳过，全部冒烟场景必须通过${ruleBook.standard?.coverage_floor ? "，覆盖率至少 " + Number(ruleBook.standard.coverage_floor) + "%" : ""}。</p>
    <details><summary>联网搜索 · ${search.enabled ? "已开启" : "已关闭"}</summary>
      <p>仅发送公共主题词，按阶段缓存。未配置全网服务时查询 MDN、npm 和 Stack Overflow。资料不改变验收标准。</p>
      ${records.map(row => `<p>${escape(row.step)} · ${escape(row.topic)} · ${escape(row.status)}
        ${row.results.filter(it => it.url.startsWith("https://")).map(it => `<br><a target="_blank" rel="noopener noreferrer" href="${escape(it.url)}">${escape(it.title)}</a>`).join("")}</p>`).join("")}
      <fieldset id="search-config" ${locked ? "disabled" : ""}>
        <label><input type="checkbox" name="enabled" ${search.enabled ? "checked" : ""}>启用搜索</label>
        <label>检索模式 <select name="mode">
          <option value="auto" ${search.mode === "auto" ? "selected" : ""}>自动判断</option>
          <option value="force" ${search.mode === "force" ? "selected" : ""}>强制搜索</option>
        </select></label>
        <label>关键词上限 <input name="max_keyword" type="number" min="1" max="3" value="${Number(search.max_keyword)}"></label>
        <label>轮次上限 <input name="limit" type="number" min="1" max="3" value="${Number(search.limit)}"></label>
      </fieldset>
    </details>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:10px 0">
      ${doc ? `<button type="button" data-tab="structured" class="${activeTab === "structured" ? "primary" : ""}">项目规则 JSON (${doc.rules.length})</button>` : ""}
      <button type="button" data-tab="rules" class="${activeTab === "rules" ? "primary" : ""}">1. 开发与安全规则 (${rulesList.length})</button>
      <button type="button" data-tab="matrix" class="${activeTab === "matrix" ? "primary" : ""}">2. 业务不变量与测试矩阵 (${invariants.length}/${matrix.length})</button>
      <button type="button" data-tab="tiers" class="${activeTab === "tiers" ? "primary" : ""}">3. 泳道验收分级 (${lanes.length})</button>
      <button type="button" data-tab="preview" class="${activeTab === "preview" ? "primary" : ""}">4. PROJECT_DEV_SPEC.md</button>
    </div>

    ${doc && activeTab === "structured" ? `<div data-pane="structured">
      <p>来源快照 · ${doc.workstreams.length} 个工作包 · ${doc.quality_gates.length} 项质量门禁 · ${doc.smoke_scenarios.length} 个冒烟场景</p>
      ${preview ? `<details><summary>架构讨论草案（未定稿）</summary><p>${escape(preview.summary)}</p>
        ${(preview.spec?.design_items || []).map(i => `<p>${escape(i.id)} · ${escape(i.description)}</p>`).join("")}</details>` : ""}
      ${Object.entries({architecture:"架构审查",planning:"任务审查",acceptance:"最终验收"}).map(([phase,label]) => {
        const rows = reviews[phase]?.rows || [];
        return `<details><summary>${label} · ${rows.length ? rows.filter(x => x.passed).length + "/" + total + " 通过" : "待验证"}</summary>
          ${rows.map(x => `<p><b>${escape(x.ac_id)} · ${x.passed ? "通过" : "未通过"}</b>　${escape(x.evidence)}</p>`).join("")}</details>`;
      }).join("")}
      <details><summary>查看完整 JSON（含测试账号）</summary><pre>${escape(JSON.stringify(doc, null, 2))}</pre></details>
      ${doc.rules.map(r => `<details>
        <summary><b>[${escape(r.id)}] ${escape(r.title)}</b> · ${escape(r.workstream)} · ${escape(r.severity)}</summary>
        <p>${escape(r.requirement)}</p>
        ${r.acceptance_criteria.map(a => `<p><b>${escape(a.ac_id)}</b> · ${escape(a.verify_method)}<br>
          前提：${escape(a.given)}<br>操作：${escape(a.when)}<br>预期：${escape(a.then)}<br>
          ${a.expected_http_status ? "HTTP " + a.expected_http_status + " · " : ""}${escape(a.state_or_ui_assertion)}</p>`).join("")}
      </details>`).join("")}
    </div>` : ""}
    <div data-pane="rules" ${activeTab === "rules" ? "" : "hidden"}>
      ${rulesList
        .map(
          (r, idx) => `<div style="border:1px solid #d5e0e6;border-radius:10px;padding:10px;margin:8px 0">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <b>[${escape(r.rule_id)}] ${escape(r.title)}</b>
            <div style="display:flex;gap:8px;align-items:center">
              <label style="display:inline-flex;align-items:center;gap:4px"><input type="checkbox" data-rule-enabled="${idx}" ${r.enabled !== false ? "checked" : ""} ${locked || r.mandatory ? "disabled" : ""}> ${r.mandatory ? "强制" : "启用"}</label>
              <select data-rule-sev="${idx}" ${locked || r.mandatory ? "disabled" : ""}>
                <option value="error" ${r.severity === "error" ? "selected" : ""}>ERROR 阻断</option>
                <option value="warning" ${r.severity === "warning" ? "selected" : ""}>WARNING 提示</option>
              </select>
            </div>
          </div>
          <small>检查器：${escape(r.checker || "regex")} · 执行层：${escape(r.enforcement || "deterministic")} · 作用域：${escape(r.scope)}</small>
          <p style="margin:6px 0">${escape(r.requirement)}</p>
          <details><summary>正反例、错误原因与修改建议</summary>
            <small>正确示例：</small><pre>${escape(r.correct_example)}</pre>
            <small>错误示例：</small><pre>${escape(r.wrong_example)}</pre>
            <p><b>错误详细原因：</b>${escape(r.detailed_error_reason)}</p>
            <p><b>修改建议：</b>${escape(r.fix_suggestion)}</p>
          </details>
        </div>`,
        )
        .join("")}
      ${
        locked
          ? ""
          : `<details style="margin-top:12px"><summary><b>＋ 新增项目专属开发/安全规则</b></summary>
          <form id="add-rule-form" style="display:grid;gap:6px;margin-top:8px">
            <input name="rule_id" required placeholder="规则编号，如 PROJ-ERP-01">
            <input name="title" required placeholder="规则标题">
            <select name="severity"><option value="error">ERROR 阻断</option><option value="warning">WARNING 提示</option></select>
            <textarea name="requirement" required placeholder="明确规范要求"></textarea>
            <textarea name="correct_example" required placeholder="正确代码示例"></textarea>
            <textarea name="wrong_example" required placeholder="错误代码示例"></textarea>
            <textarea name="detailed_error_reason" required placeholder="错误详细原因（为什么会出事故）"></textarea>
            <textarea name="fix_suggestion" required placeholder="修改建议"></textarea>
            <input name="forbidden_pattern" placeholder="可选：禁止正则模式（regex）">
            <button type="submit">添加到规则草稿</button>
          </form></details>`
      }
    </div>

    <div data-pane="matrix" ${activeTab === "matrix" ? "" : "hidden"}>
      ${Object.entries(ruleBook.standard?.cases || {}).map(([id, node]) =>
        `<p><b>${escape(id)}</b> · <code>${escape(node)}</code></p>`).join("")}
      <h3>业务不变量清单</h3>
      ${invariants
        .map(
          (inv) => `<div style="border-left:3px solid #096959;padding:8px 10px;margin:8px 0;background:#f7fbf9">
          <b>[${escape(inv.invariant_id)}] ${escape(inv.entity)}</b> · 预期拦截 <code>${escape(inv.expected_error_code)}</code>
          <p style="margin:4px 0">${escape(inv.expression)}</p>
          <small>违反情形：${escape(inv.violated_when)}</small>
        </div>`,
        )
        .join("") || "<p>尚未合成业务不变量。</p>"}
      <h3>测试规范矩阵（测什么 / 输入 / 期望输出 / 失败原因）</h3>
      ${matrix
        .map(
          (m) => `<div style="border:1px solid #d5e0e6;border-radius:10px;padding:10px;margin:8px 0">
          <b>[${escape(m.criterion_id)}] ${escape(m.target)}</b> ${m.lane_id ? `<small>· 泳道 ${escape(m.lane_id)}</small>` : ""}
          <p style="margin:4px 0"><b>测什么：</b>${escape(m.what_to_test)}</p>
          <p style="margin:4px 0"><b>输入：</b>${escape(m.inputs || "-")} · <b>期望输出：</b>${escape(m.expected_output || m.correct_behavior)}</p>
          <p style="margin:4px 0"><b>失败详细原因：</b>${escape(m.detailed_failure_reason)}</p>
        </div>`,
        )
        .join("")}
      ${
        locked
          ? ""
          : `<details style="margin-top:12px"><summary><b>＋ 新增具体测试矩阵项</b></summary>
          <form id="add-matrix-form" style="display:grid;gap:6px;margin-top:8px">
            <input name="criterion_id" required placeholder="编号，如 TC-STOCK-01">
            <input name="target" required placeholder="目标模块或场景">
            <input name="lane_id" placeholder="关联泳道（可选，如 WP2）">
            <textarea name="what_to_test" required minlength="6" placeholder="具体测什么（禁止空泛写“测试一下”）"></textarea>
            <input name="inputs" placeholder="测试输入样例">
            <textarea name="correct_behavior" required placeholder="期望输出与正确标准"></textarea>
            <textarea name="detailed_failure_reason" required placeholder="失败详细原因"></textarea>
            <button type="submit">添加到测试矩阵</button>
          </form></details>`
      }
    </div>

    <div data-pane="tiers" ${activeTab === "tiers" ? "" : "hidden"}>
      ${
        lanes.length
          ? lanes
              .map(([id, l]) => {
                const p = policies[id] || {};
                return `<fieldset data-lane="${escape(id)}" ${locked ? "disabled" : ""}>
                <legend>${escape(id)} · ${escape(l.title)}</legend>
                <select aria-label="节点分级">${[
                  ["deterministic", "确定型 · 契约与回归"],
                  ["explore", "探索型 · 演示与转正审批"],
                  ["high", "高风险 · 先审批后运行"],
                ]
                  .map(([k, v]) => `<option value="${k}" ${k === p.tier ? "selected" : ""}>${v}</option>`)
                  .join("")}</select>
                <textarea maxlength="1000" placeholder="验收条款，留空沿用原计划">${escape(p.criterion)}</textarea>
                <textarea maxlength="1000" placeholder="探索型填写计划中的演示文件路径，高风险填写灰度范围和回滚方案">${escape(p.demo || p.rollback)}</textarea></fieldset>`;
              })
              .join("")
          : "<p>生成任务计划后可按泳道配置分级验收策略。</p>"
      }
    </div>

    <div data-pane="preview" ${activeTab === "preview" ? "" : "hidden"}>
      <div style="margin-bottom:8px"><a href="${escape(path)}/documents/project_dev_spec?download=true">下载 PROJECT_DEV_SPEC.md ↗</a></div>
      <pre style="max-height:420px;overflow:auto">${escape(rulesResp.markdown || "")}</pre>
    </div>

    <p role="alert"></p>
    ${
      locked
        ? ""
        : `<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:10px">
            <button type="button" id="rc-save" class="primary">保存规则与验收草稿</button>
            <input id="freeze-reviewer" placeholder="确认人姓名" style="width:140px">
            <button type="button" id="rc-freeze">确认冻结规则</button>
          </div>`
    }`;

    box.querySelector("#policy-close").onclick = () => box.close();
    if (doc) box.querySelector("#download-structured").onclick = () => {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }));
      link.download = filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    };
    for (const tabBtn of box.querySelectorAll("[data-tab]")) {
      tabBtn.onclick = () => {
        syncDraftFromDom();
        activeTab = tabBtn.dataset.tab;
        render();
      };
    }

    const syncDraftFromDom = () => {
      const config = box.querySelector("#search-config");
      search.enabled = config.querySelector('[name="enabled"]').checked;
      search.mode = config.querySelector('[name="mode"]').value;
      for (const key of ["max_keyword", "limit"]) search[key] = Number(config.querySelector('[name="' + key + '"]').value);
      for (const cb of box.querySelectorAll("[data-rule-enabled]")) {
        const i = Number(cb.dataset.ruleEnabled);
        if (ruleBook.detailed_rules?.[i]) ruleBook.detailed_rules[i].enabled = cb.checked;
      }
      for (const sel of box.querySelectorAll("[data-rule-sev]")) {
        const i = Number(sel.dataset.ruleSev);
        if (ruleBook.detailed_rules?.[i]) ruleBook.detailed_rules[i].severity = sel.value;
      }
      for (const group of box.querySelectorAll("fieldset[data-lane]")) {
        const key = group.dataset.lane,
          tier = group.querySelector("select").value;
        const [criterion, extra] = Array.from(group.querySelectorAll("textarea"), (t) => t.value.trim());
        if (tier === "deterministic" && !criterion) delete policies[key];
        else
          policies[key] = {
            tier,
            criterion,
            ...(tier === "high" ? { rollback: extra } : tier === "explore" ? { demo: extra } : {}),
          };
      }
    };

    const addRuleForm = box.querySelector("#add-rule-form");
    if (addRuleForm) {
      addRuleForm.onsubmit = (e) => {
        e.preventDefault();
        syncDraftFromDom();
        const fd = Object.fromEntries(new FormData(e.target));
        const pat = (fd.forbidden_pattern || "").trim();
        ruleBook.detailed_rules = [
          ...(ruleBook.detailed_rules || []),
          {
            rule_id: fd.rule_id.trim(),
            title: fd.title.trim(),
            severity: fd.severity,
            enforcement: pat ? "deterministic" : "review_ai",
            checker: "regex",
            enabled: true,
            scope: "项目相关源码与测试",
            requirement: fd.requirement.trim(),
            correct_example: fd.correct_example.trim(),
            wrong_example: fd.wrong_example.trim(),
            detailed_error_reason: fd.detailed_error_reason.trim(),
            fix_suggestion: fd.fix_suggestion.trim(),
            forbidden_patterns: pat ? [pat] : [],
          },
        ];
        render();
      };
    }

    const addMatrixForm = box.querySelector("#add-matrix-form");
    if (addMatrixForm) {
      addMatrixForm.onsubmit = (e) => {
        e.preventDefault();
        syncDraftFromDom();
        const fd = Object.fromEntries(new FormData(e.target));
        ruleBook.test_matrix = [
          ...(ruleBook.test_matrix || []),
          {
            criterion_id: fd.criterion_id.trim(),
            target: fd.target.trim(),
            lane_id: fd.lane_id.trim(),
            what_to_test: fd.what_to_test.trim(),
            inputs: fd.inputs.trim() || "按规格构造正反输入",
            expected_output: fd.correct_behavior.trim(),
            correct_behavior: fd.correct_behavior.trim(),
            wrong_behaviors: ["仅返回 200 未验证业务状态或忽略异常拒绝分支"],
            detailed_failure_reason: fd.detailed_failure_reason.trim(),
            rework_guidance: "对照规范条款修复实现与对应断言。",
            must_cover_branches: ["happy_path", "rejection"],
          },
        ];
        render();
      };
    }

    const saveDraft = async () => {
      syncDraftFromDom();
      const saved = await api(path + "/project-rules", {
        expected_sequence: rulesResp.sequence,
        web_search: search,
        rules: ruleBook.rules,
        detailed_rules: ruleBook.detailed_rules,
        domain_invariants: ruleBook.domain_invariants,
        test_matrix: ruleBook.test_matrix,
        acceptance_policies: policies,
        note: "通过项目规则中心更新",
      }, false, false, "PUT");
      rulesResp.sequence = saved.sequence;
    };
    const saveBtn = box.querySelector("#rc-save");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        try {
          await saveDraft();
          box.close();
          await refresh();
        } catch (e) {
          box.querySelector('[role="alert"]').textContent = e.message;
        }
      };
    }

    const freezeBtn = box.querySelector("#rc-freeze");
    if (freezeBtn) {
      freezeBtn.onclick = async () => {
        const reviewer = box.querySelector("#freeze-reviewer")?.value.trim();
        if (!reviewer) {
          box.querySelector('[role="alert"]').textContent = "请先填写冻结确认人";
          return;
        }
        try {
          await saveDraft();
          await api(path + "/project-rules/freeze", { reviewer, expected_sequence: rulesResp.sequence, note: "执行前锁定项目规则" }, false, false, "POST");
          box.close();
          await refresh();
        } catch (e) {
          box.querySelector('[role="alert"]').textContent = e.message;
        }
      };
    }
  };

  document.body.append(box);
  box.onclose = () => box.remove();
  render();
  box.showModal();
}

export function supervisionHtml(supervision) {
  if (!supervision?.events?.length) return "";
  const labels = { proposed: "建议", applied: "已执行", rejected: "已丢弃" };
  const modes = { shadow: "仅观察", bounded: "受限调度", off: "已关闭" };
  return `<h3>全局监督 · ${escape(modes[supervision.mode] || "已关闭")}</h3>` +
    supervision.events.map((e) => {
      const title = [labels[e.kind], e.reason, e.affected_lanes?.join("、")].filter(Boolean).join(" · ");
      const owner = e.owner_lane ? "关联泳道 " + e.owner_lane : "";
      const order = e.dispatch ? "派发顺序 " + e.dispatch.join("、") : "";
      return `<details><summary>${escape(title)}</summary><p>${escape([owner,order].filter(Boolean).join(" · "))}</p><pre>${pretty(e)}</pre></details>`;
    }).join("");
}
