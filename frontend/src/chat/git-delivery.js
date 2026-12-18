const $ = (selector) => document.querySelector(selector);
const form = $("form"),
  panel = $("article");
let current,
  active,
  busy = false,
  lastCheck = 0;
const labels = {
  running: "运行中",
  blocked: "已阻断",
  verified: "待审查",
  ci: "CI 运行中",
  passed: "CI 通过",
  failed: "CI 失败",
  stale: "提交已变化",
  cancelled: "已取消",
  merged: "已合并",
  done: "已提交",
  testing: "测试中",
  implementing: "开发中",
  baseline: "基线",
  compatibility: "兼容性",
  red: "旧版复现",
  green: "修复验证",
  regression: "集成回归",
  commit: "提交",
};
const esc = (value) =>
  String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const tag = (s) =>
  `<span class="tag ${["passed", "merged", "done", "SUCCESS", "通过"].includes(s) ? "good" : ["blocked", "failed", "stale", "cancelled", "FAILURE", "失败"].includes(s) ? "bad" : ""}">${esc(labels[s] || s)}</span>`;
const link = (url, title) =>
  /^https:\/\/github\.com\//.test(url)
    ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(title)} ↗</a>`
    : esc(title);
async function api(path = "", intent, body, method = "POST") {
  const opts = intent
    ? {
        method,
        headers: {
          "x-studio-intent": intent,
          ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
        },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      }
    : {};
  const r = await fetch("/studio/git-delivery" + path, opts);
  const data = await r.json().catch(() => null);
  if (!r.ok)
    throw Error(
      typeof data?.detail === "string" ? data.detail : "操作失败 " + r.status,
    );
  return data;
}
function display(j) {
  const opened = new Set(
    [...panel.querySelectorAll("details[open]")].map((d) => d.id),
  );
  const baseBranch = j.base_branch || "main";
  const targetBranch = j.target_branch && j.target_branch !== baseBranch ? ` · PR → ${esc(j.target_branch)}` : "";
  panel.innerHTML = `<section><div class="row"><h1>${esc(j.title)}</h1>${tag(j.status)}</div>
  <div class="row"><small>${esc(j.branch)}　·　${esc(baseBranch)} @ ${esc(j.base?.slice(0, 8))}${targetBranch} → ${esc(j.head?.slice(0, 8) || "待提交")}　${link(j.pr, j.pr ? "查看 PR" : "")}</small>
  <div class="row">${j.status === "running" ? '<button id="cancel">取消任务</button>' : !j.repo_cleaned ? '<button id="cleanup">清理本地克隆</button>' : "<small>本地克隆已清理（证据已保留）</small>"}</div></div></section>
  <section><h2>功能 DAG</h2><small>独立功能按顺序调度，共享文件自动添加依赖。每项先复现，再实现，最多修复三次。</small>
  ${j.nodes
    .map(
      (
        n,
      ) => `<div class="node"><div class="row"><b>${esc(n.deps.join(" + ") || "main")} → ${esc(n.id)}</b>${tag(n.status === "done" ? "done" : j.status === "blocked" ? "blocked" : n.status || "等待")}</div>
  ${esc(n.goal)}<br><small>${esc(n.source)} · ${esc(n.test)}</small><br>
  ${[n.test_commit, n.commit]
    .filter(Boolean)
    .map((c) => link(j.remote + "/commit/" + c, c.slice(0, 8)))
    .join(" → ")}</div>`,
    )
    .join("")}</section>
  ${
    j.pr
      ? `<section><div class="row"><h2>GitHub CI</h2><div class="row"><button id="refresh">刷新检查</button>${j.status === "passed" ? '<button class="primary" id="merge">Squash 合并 PR</button>' : ""}</div></div>
  ${(j.checks || []).map((c) => `<div class="row">${link(c.url, c.name)}${tag(c.state)}</div>`).join("")}
  ${j.status === "failed" && !j.repo_cleaned ? '<form id="fix-ci-form" style="margin:12px 0 0;padding:12px;border:1px solid #e1e9ed;border-radius:10px"><label>CI 失败回修说明（可选）<textarea name="note" maxlength="2000" placeholder="可补充定位提示，留空将直接按 CI 失败日志回修"></textarea></label><button class="primary" type="submit">拉取 CI 失败日志并回修</button></form>' : ""}</section>`
      : ""
  }
  <section><h2>证据中心 · Router 决策记录</h2>
  ${j.events
    .map(
      (
        e,
        i,
      ) => `<details id="e${i}" ${opened.has("e" + i) ? "open" : ""}><summary><time>${new Date(e.time).toLocaleTimeString()}</time><b>${esc(labels[e.action] || e.action)}</b>　${esc(e.reason)} ${e.passed === undefined ? "" : tag(e.passed ? "通过" : "失败")}</summary>
  <pre>${esc([e.log, e.diff, JSON.stringify({ ...e, log: undefined, diff: undefined }, null, 2)].filter(Boolean).join("\n"))}</pre></details>`,
    )
    .join("")}
  ${j.status === "verified" ? `<p>请展开 Gate 核对完整差异。批准后将推送分支并${j.pr ? "更新已有 PR" : "创建 PR，保留人工合并"}。</p><div class="row"><button class="primary" id="publish">${j.pr ? "已审查差异，推送更新到 PR" : "已审查差异，提交 PR"}</button>${!j.repo_cleaned ? '<button id="rebase">基线变基并重验</button>' : ""}</div>` : ""}
  ${(j.status === "blocked" || j.status === "cancelled") && !j.repo_cleaned ? `<form id="resume-form" style="margin:12px 0 0;padding:12px;border:1px solid #e1e9ed;border-radius:10px"><label>人工批注与修改指导<textarea name="note" required minlength="2" maxlength="2000" placeholder="说明失败原因、边界条件或修改要求，将保留已冻结测试继续执行"></textarea></label><div class="row"><button class="primary" type="submit">附批注从失败节点续跑</button>${j.base ? '<button type="button" id="rebase">基线变基并重验</button>' : ""}</div></form>` : ""}</section>`;
}
async function load() {
  const { remote, default_branch, branches = [], runs } = await api();
  $("#remote").textContent = remote.replace("https://github.com/", "");
  if ($("#branch-options")) {
    $("#branch-options").innerHTML = branches
      .map((b) => `<option value="${esc(b)}"></option>`)
      .join("");
  }
  const baseInput = form.elements.base_branch;
  if (baseInput && !baseInput.dataset.touched) {
    baseInput.value = default_branch || "main";
  }
  active = runs.find((j) => j.id === current) || runs[0];
  $("nav").innerHTML = runs
    .map(
      (j) =>
        `<button data-id="${esc(j.id)}" class="${j === active ? "active" : ""}">${esc(j.title)}<br>${tag(j.status)} <small>${new Date(j.created).toLocaleString()}</small></button>`,
    )
    .join("");
  if (active) display(active);
  else if (form.hidden) $("#new").click();
}
async function perform(task) {
  if (busy) return;
  busy = true;
  $("#error").textContent = "";
  try {
    await task();
    await load();
  } catch (e) {
    $("#error").textContent = e.message;
  } finally {
    busy = false;
  }
}
function add() {
  if (form.querySelectorAll("fieldset").length >= 6) return;
  const field = document.createElement("fieldset");
  field.innerHTML =
    '<label>功能与验收标准<textarea name="goal" required minlength="4" maxlength="900"></textarea></label><label>已有源文件<input name="source" required placeholder="backend/studio/collaboration.py"></label><label>已有测试<input name="test" required placeholder="tests/test_collaboration.py"></label>';
  if ($("#features").children.length) {
    field.insertAdjacentHTML(
      "beforeend",
      '<label>依赖前序功能（可选）<input name="depends_on" placeholder="F1,F2"></label>',
    );
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "移除功能";
    button.onclick = () => {
      field.remove();
      for (const input of form.querySelectorAll("[name=depends_on]"))
        input.value = "";
    };
    field.append(button);
  }
  $("#features").append(field);
}
$("#new").onclick = () => {
  form.hidden = false;
  panel.hidden = true;
  if (!$("#features").children.length) add();
};
if (form.elements.base_branch) {
  form.elements.base_branch.addEventListener("input", () => {
    form.elements.base_branch.dataset.touched = "1";
  });
}
$("#add").onclick = add;
$("nav").onclick = (e) => {
  const id = e.target.closest("button")?.dataset.id;
  if (!id || busy) return;
  current = id;
  panel.innerHTML = "";
  panel.hidden = false;
  form.hidden = true;
  perform(() => {});
};
form.onsubmit = (e) => {
  e.preventDefault();
  const features = [...form.querySelectorAll("fieldset")].map((f) =>
    Object.fromEntries(
      [...f.elements]
        .filter((x) => x.name)
        .map((x) => [x.name, x.value.trim()]),
    ),
  );
  for (const feature of features) {
    feature.depends_on = (feature.depends_on || "")
      .toUpperCase()
      .split(/[,，\s]+/)
      .filter(Boolean);
  }
  perform(async () => {
    const base_branch = form.elements.base_branch?.value.trim() || "main";
    const target_branch = form.elements.target_branch?.value.trim() || null;
    current = (
      await api("", "trusted-local-run", {
        title: form.elements.title.value,
        base_branch,
        target_branch,
        features,
      })
    ).id;
    form.hidden = true;
    panel.hidden = false;
    panel.innerHTML = "";
  });
};
function refresh() {
  lastCheck = Date.now();
  return api("/" + active.id + "/checks", "refresh-ci");
}
panel.onclick = (e) => {
  if (e.target.id === "refresh") perform(refresh);
  if (e.target.id === "publish")
    perform(() =>
      api("/" + active.id + "/publish?head=" + active.head, "reviewed-diff"),
    );
  if (e.target.id === "cancel")
    perform(() => api("/" + active.id + "/cancel", "cancel-run"));
  if (e.target.id === "cleanup")
    perform(() => api("/" + active.id + "?keep_evidence=true", "cleanup-run", undefined, "DELETE"));
  if (e.target.id === "rebase")
    perform(() => api("/" + active.id + "/rebase", "rebase-base"));
  if (e.target.id === "merge")
    perform(() => api("/" + active.id + "/merge?head=" + active.head, "approve-merge"));
};
panel.onsubmit = (e) => {
  e.preventDefault();
  if (e.target.id === "resume-form") {
    const note = e.target.elements.note?.value.trim();
    if (!note) return;
    perform(() => api("/" + active.id + "/resume", "resume-blocked", { note }));
  } else if (e.target.id === "fix-ci-form") {
    const note = e.target.elements.note?.value.trim() || "";
    perform(() => api("/" + active.id + "/fix-ci", "fix-ci", { note }));
  }
};
perform(() => {});
setInterval(() => {
  if (!form.hidden || !active) return;
  if (active.status === "running") perform(() => {});
  if (active.status === "ci" && Date.now() - lastCheck > 20000)
    perform(refresh);
}, 4000);
