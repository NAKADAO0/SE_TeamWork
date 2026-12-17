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
  `<span class="tag ${["passed", "done", "SUCCESS", "通过"].includes(s) ? "good" : ["blocked", "failed", "stale", "FAILURE", "失败"].includes(s) ? "bad" : ""}">${esc(labels[s] || s)}</span>`;
const link = (url, title) =>
  /^https:\/\/github\.com\//.test(url)
    ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(title)} ↗</a>`
    : esc(title);
async function api(path = "", intent, body) {
  const r = await fetch(
    "/studio/git-delivery" + path,
    intent
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "x-studio-intent": intent,
          },
          body: JSON.stringify(body),
        }
      : {},
  );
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
  panel.innerHTML = `<section><div class="row"><h1>${esc(j.title)}</h1>${tag(j.status)}</div>
  <small>${esc(j.branch)}　·　main @ ${esc(j.base?.slice(0, 8))} → ${esc(j.head?.slice(0, 8) || "待提交")}　${link(j.pr, j.pr ? "查看 PR" : "")}</small></section>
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
      ? `<section><div class="row"><h2>GitHub CI</h2><button id="refresh">刷新检查</button></div>
  ${(j.checks || []).map((c) => `<div class="row">${link(c.url, c.name)}${tag(c.state)}</div>`).join("")}</section>`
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
  ${j.status === "verified" ? '<p>请展开 Gate 核对完整差异。批准后将推送分支并创建 PR，保留人工合并。</p><button class="primary" id="publish">已审查差异，提交 PR</button>' : ""}</section>`;
}
async function load() {
  const { remote, runs } = await api();
  $("#remote").textContent = remote.replace("https://github.com/", "");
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
    current = (
      await api("", "trusted-local-run", {
        title: form.elements.title.value,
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
};
perform(() => {});
setInterval(() => {
  if (!form.hidden || !active) return;
  if (active.status === "running") perform(() => {});
  if (active.status === "ci" && Date.now() - lastCheck > 20000)
    perform(refresh);
}, 4000);
