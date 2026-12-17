const escape = (v) =>
  String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const pretty = (v) => escape(JSON.stringify(v, null, 2));
const names = {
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

export function recoveryPanel({ execution: s, path }, api, refresh) {
  if (!s?.options?.recovery) return;
  const box = document.createElement("dialog");
  box.className = "recovery-panel";
  const events = s.recovery_log || [];
  const lanes = Object.values(s.lanes || {});
  const canEdit = s.status === "awaiting_approval";
  const choices = lanes.filter(
    (l) =>
      l.status === "awaiting_approval" ||
      (l.status === "merged" &&
        l.sandbox?.isolation !== "base" &&
        s.report &&
        !s.report.passed),
  );
  box.innerHTML = `<header><div><small>SE STUDIO　/　执行记录</small><h2>证据与接管</h2></div><button id="rc-close">关闭</button></header>
  <p>检查点　${escape(s.checkpoint_id)} · ${escape(s.status)}</p>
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
    .map(
      (e) =>
        `<details><summary>${escape(e.lane)}　${escape(names[e.kind] || e.kind)}　${escape(e.owner || e.outcome || e.commit?.slice(0, 8) || "")}</summary><pre>${pretty(e)}</pre></details>`,
    )
    .join("")}`;
  document.body.append(box);
  box.onclose = () => box.remove();
  const find = (id) => box.querySelector("#rc-" + id);
  find("close").onclick = () => box.close();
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
      find("slot").innerHTML =
        `<pre>${escape(t.test_summary?.stderr || t.test_summary?.stdout || "查看下方证据")}</pre>
        <details><summary>查看 Git 差异与测试</summary><pre>${pretty({ files, tests: t.test_summary })}</pre></details>
        ${pending ? `<div class="rc-risk">高风险操作 · ${escape(review.risks.join("；"))}<br>仅对当前代码版本有效。<br><button id="rc-deny">退回</button> <button id="rc-yes">本人批准并复验</button></div>` : ""}
        <select aria-label="选择修改文件" id="rc-file"><option value="">仅批注或重新检查</option>${files.map((d, i) => `<option value="${i}">${escape(d.file_path)}</option>`).join("")}</select>
        <textarea hidden id="rc-code" spellcheck="false" aria-label="修改代码"></textarea>
        <textarea id="rc-note" maxlength="4000" placeholder="输入修复要求，例如保留订单号唯一约束"></textarea>
        <button id="rc-save">提交修改并继续</button> <button id="rc-check">仅重新验证</button>`;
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
  const flow = await api(path + "/workflow");
  if (flow.legacy) throw Error("当前计划不支持分级验收");
  const box = document.createElement("dialog");
  box.className = "recovery-panel";
  const policies = structuredClone(flow.config.policies || {});
  box.innerHTML = `<header><h2>泳道验收策略</h2><button id="policy-close">关闭</button></header>
    <p>默认按计划中的测试和契约验收。启动执行后冻结规则，后续变更请创建新版本。</p>
    ${Object.entries(flow.lanes)
      .filter(([, l]) => ["work", "patch"].includes(l.mode))
      .map(([id, l]) => {
        const p = policies[id] || {};
        return `<fieldset data-lane="${escape(id)}" ${flow.locked ? "disabled" : ""}>
      <legend>${escape(id)} · ${escape(l.title)}</legend>
      <select aria-label="节点分级">${[
        ["deterministic", "确定型 · 契约与回归"],
        ["explore", "探索型 · 演示与转正审批"],
        ["high", "高风险 · 先审批后运行"],
      ]
        .map(
          ([k, v]) =>
            `<option value="${k}" ${k === p.tier ? "selected" : ""}>${v}</option>`,
        )
        .join("")}</select>
      <textarea maxlength="1000" placeholder="验收条款，留空沿用原计划">${escape(p.criterion)}</textarea>
      <textarea maxlength="1000" placeholder="探索型填写计划中的演示文件路径，高风险填写灰度范围和回滚方案">${escape(p.demo || p.rollback)}</textarea></fieldset>`;
      })
      .join("")}
    <p role="alert"></p>${flow.locked ? "已冻结" : '<button id="rc-save">保存验收策略</button>'}`;
  document.body.append(box);
  box.onclose = () => box.remove();
  box.querySelector("#policy-close").onclick = () => box.close();
  if (!flow.locked)
    box.querySelector("#rc-save").onclick = async () => {
      for (const group of box.querySelectorAll("fieldset")) {
        const key = group.dataset.lane,
          tier = group.querySelector("select").value;
        const [criterion, extra] = Array.from(
          group.querySelectorAll("textarea"),
          (t) => t.value.trim(),
        );
        if (tier === "deterministic" && !criterion) delete policies[key];
        else
          policies[key] = {
            tier,
            criterion,
            ...(tier === "high"
              ? { rollback: extra }
              : tier === "explore"
                ? { demo: extra }
                : {}),
          };
      }
      try {
        await api(
          path + "/workflow",
          { sequence: flow.sequence, config: { ...flow.config, policies } },
          false,
          false,
          "PUT",
        );
        box.close();
        await refresh();
      } catch (e) {
        box.querySelector('[role="alert"]').textContent = e.message;
      }
    };
  box.showModal();
}
