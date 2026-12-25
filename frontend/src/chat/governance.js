import { escapeHtml as h } from "../shared/dom.js";

const nodes = { default: "默认模型", discussion: "需求讨论", plan: "任务规划", contract: "架构契约",
  coding: "编码", review: "审查", repair: "修复", agent: "Agent" };
const limits = { calls: "模型调用次数", input_tokens: "输入 Token", output_tokens: "输出 Token",
  repairs: "修复次数", seconds: "模型总时长（秒）", cost: "费用上限" };
const defaults = () => ({ budget: { calls: 200, input_tokens: 2000000, output_tokens: 500000 }, routes: {} });
const row = (title, detail) => `<div class="run-row"><b>${h(title)}</b><small>${h(detail)}</small></div>`;
const pct = n => Number.isFinite(n) ? (100*n).toFixed(1)+"%" : "暂无数据";
const list = v => Array.isArray(v) ? v.map(x => typeof x === "object" ? JSON.stringify(x) : x).join("、") || "—" : v || "—";
const evidence = s => ({verified:"复验通过", stale:"已失效", unverified:"未验证"}[s] || s || "未验证");
const options = (values, current) => values.map(v =>
  `<option value="${h(v)}" ${v === current ? "selected" : ""}>${h(v || "沿用默认")}</option>`).join("");

export function models(config, profiles, primary) {
  const { budget = {}, routes = {}, settled = {}, reserved = {} } = config;
  return `<h3>本次运行预算</h3>
    <small>按调用上限预占，完成后结算。留空表示不限，填 0 会阻止对应消耗。费用使用服务端配置的计价单位。</small>
    <div class="run-fields">${Object.entries(limits).map(([k,label]) => `<label>${label}
    <input type="number" min="0" step="${["cost","seconds"].includes(k) ? "any" : "1"}" name="${k}" value="${h(budget[k])}" placeholder="不限">
    <small>已用 ${h(settled[k] ?? 0)} · 预占 ${h(reserved[k] ?? 0)}</small></label>`).join("")}</div>
    <label><input type="checkbox" name="strict_cost" ${budget.strict_cost ? "checked" : ""}> 仅允许可核算费用的模型</label>
    <small>缓存命中 ${h(settled.cached_tokens || 0)} Token · ${config.estimated ? "含估算值" : "按上报量结算"} · 未知用量 ${h(config.unknown || 0)}</small>
    ${config.frozen ? "<p>实际用量超过预占，调用已冻结。</p>" : ""}
    <h3>按节点选择模型</h3><small>environment 沿用仓库配置。agy 使用 Antigravity CLI，claude 使用 Claude Code 本机配置。保存后重新绑定指纹。</small>
    <div class="run-fields">${Object.entries(nodes).map(([k,label]) => `<label>${label}
    <select name="route_${k}">${options(k === "default" ? profiles : ["",...profiles], routes[k] || (k === "default" ? primary : ""))}</select>
    <small>${h(config.fingerprints?.[k]?.slice(0,16))}</small></label>`).join("")}</div>
    ${Object.entries(config.nodes || {}).map(([k,v])=>row(k, `${v.profile} · 已调用 ${v.settled.calls} 次 · 预占 ${v.reserved.calls} 次`)).join("")}`;
}

export function readConfig(fields, previous = {}) {
  const budget = {}, routes = { ...previous };
  for (const k of Object.keys(limits)) {
    const value = fields.get(k);
    if (value != null && value !== "") budget[k] = Number(value);
  }
  if (fields.has("strict_cost")) budget.strict_cost = true;
  for (const k of Object.keys(nodes)) {
    const v = fields.get("route_"+k);
    if (v) routes[k] = v;
    else delete routes[k];
  }
  return { budget, routes };
}

export function repository(fields) {
  if (!fields.get("repo_id")) return null;
  if (!fields.has("trusted_local_tests")) throw Error("请先确认仓库可信并允许在本机执行测试");
  if (!fields.get("files").replace(/[,，\s]/g, "")) throw Error("请指定允许修改的已有文件");
  return {repo_id:fields.get("repo_id"), revision:fields.get("revision").trim() || "HEAD",
    files:[...new Set(fields.get("files").split(/[,，\n]/).map(x=>x.trim()).filter(Boolean))],
    committed_only:fields.has("committed_only"), trusted_local_tests:true, change:fields.get("change").trim()};
}

function repoForm(repos, saved) {
  if (!repos.length) return "<p>暂无已登记仓库。管理员可通过 STUDIO_REPOSITORIES 登记可信本地仓库。</p>";
  return `<label>基线仓库<select name="repo_id"><option value="">不导入</option>${repos.map(r =>
    `<option value="${h(r.repo_id)}" ${saved?.repo_id===r.repo_id?"selected":""}>${h(r.repo_id)} · ${h(r.branch)} · ${h(r.head?.slice(0,10))}${r.dirty?" · 有未提交修改":""}</option>`).join("")}</select></label>
    <label>基线版本<input name="revision" value="${h(saved?.revision || "HEAD")}"></label>
    <label>允许修改的相对路径（每行一项，执行前必填）<textarea name="files" rows="3" placeholder="src/app.py">${h(saved?.files?.join("\n"))}</textarea></label>
    <label>变更说明<input name="change" value="${h(saved?.change)}" placeholder="默认使用对话需求"></label>
    <label><input type="checkbox" name="committed_only" ${saved?.committed_only?"checked":""}> 忽略未提交修改，只使用已提交版本</label>
    <label><input type="checkbox" name="trusted_local_tests" ${saved?.trusted_local_tests?"checked":""}> 我信任此仓库，允许在本机运行测试。工作区不提供系统级隔离。</label>`;
}

export function proof(g = {}) {
  return row("验收证据 · "+evidence(g.status), "证据 ID "+(g.evidence_id || "暂无")+" · 待对账 Git 操作 "+(g.pending || 0)) +
    row("工具权限 · "+(g.policy || "执行时启用"), `允许 ${g.tools?.allowed || 0} 次 · 拒绝 ${g.tools?.denied || 0} 次`) +
    "<p>提交前记录写入意图。验收绑定当前需求、编排、提交和源码，导出前再次校验。文件写入受路径限制。</p>";
}

export function matrix(r) {
  return row("需求覆盖率 "+pct(r.coverage), `${r.releasable?"满足追踪条件":"仍需核对"} · ${evidence(r.evidence_status)}`) +
    r.rows.map(x => row(x.requirement_id+" · "+x.status,
      `设计 ${list(x.designs)} ｜ 任务 ${list(x.tasks)} ｜ 提交 ${list(x.commits)} ｜ 测试 ${list(x.tests)} ｜ 缺口 ${list(x.gaps)}`)).join("");
}

export function benchmark(b) {
  return row(b.suite, b.status==="not_run" ? "尚未运行评测" :
    `通过 ${b.passed}/${b.total} · 误放行率 ${pct(b.false_green_rate)} · 覆盖率 ${pct(b.coverage)} · ${b.generated_at || ""}`) +
    (b.cases || []).map(x=>row(x.title || x.id, `${x.passed?"通过":"失败"} · ${x.duration_ms} ms`)).join("");
}

export function controls(status, enabled) {
  const button = (key, label) => `<button data-control="${key}">${label}</button>`;
  if (status === "running") return button("pause","暂停") + (enabled ? button("stop","强停") : "");
  return status === "paused" ? button("resume","恢复执行") : "";
}

export function governance({ api, showToast, transact, execute, getData, follow, refresh }) {
  const el = id => document.getElementById("run-"+id);
  const dialog = el("dialog"), form = el("options"), tabs = [...dialog.querySelectorAll("[data-pane]")];
  let draft = defaults(), baseline = null, current, serial = 0, opening = 0, tab, repoLoaded;
  function reset() {
    serial++; opening++;
    dialog.close();
    draft = defaults(); baseline = null; current = null;
    el("control").replaceChildren();
    el("meter").textContent = "";
  }
  function paint({run, path, execution}) {
    const stamp = ++serial;
    if (!run) {
      el("meter").textContent = [baseline?.repo_id, draft.budget.calls != null ? "最多调用 "+draft.budget.calls+" 次" : "未限制调用次数"].filter(Boolean).join(" · ");
      return;
    }
    const truncated = execution?.budget_stop?.reason === "output_truncated";
    el("control").innerHTML = truncated ? "" : controls(execution?.status, current?.enabled);
    api(path+"/chat-governance").then(g => {
      if (stamp !== serial) return;
      current = g;
      const stop = execution?.budget_stop;
      el("meter").textContent = g.enabled ? [
        `调用 ${g.settled.calls}/${g.budget.calls ?? "∞"}`,
        `输入 ${g.settled.input_tokens} · 输出 ${g.settled.output_tokens} Token`,
        evidence(g.guard.status),
        truncated ? "等待确认输出额度" : stop && [stop.reason,stop.metric].filter(Boolean).join(" "),
      ].filter(Boolean).join(" · ") : "可为当前项目启用运行设置";
      el("control").innerHTML = truncated ? "" : controls(execution?.status, g.enabled);
    }).catch(() => { if (stamp === serial) el("meter").textContent = "运行数据暂不可用"; });
  }
  function fail(e) {
    el("error").hidden = !e;
    el("error").textContent = e?.message || "";
  }
  async function select(key) {
    tab = key;
    const stamp = opening, {path, run} = getData();
    fail(null);
    for (const t of tabs) {
      const active = key === t.dataset.pane;
      t.setAttribute("aria-pressed", active);
      el(t.dataset.pane).hidden = !active;
    }
    el("save").hidden = !["models","repo"].includes(key);
    el("save").textContent = key === "repo" ? (run ? "导入基线" : "保存仓库") : "保存设置";
    const pane = el(key);
    if (key === "models" || key === "repo" && repoLoaded) return;
    if (key === "proof") { pane.innerHTML = proof(current?.guard); return; }
    if (!run && key === "matrix") { pane.textContent = "项目创建后可查看需求追踪。"; return; }
    pane.textContent = "正在读取…";
    try {
      if (key === "repo") {
        const [repos, tree] = await Promise.all([api("/studio/repositories"), run && api(path+"/lineage")]);
        if (stamp !== opening) return;
        pane.innerHTML = repoForm(repos, baseline) + (tree ? "<h3>版本谱系</h3>" + tree.versions.map(v =>
          row(`V${v.version} · ${v.run_id}`, [v.repo_id,v.change,v.parent_run_id && "父版本 "+v.parent_run_id,
            v.baseline_commit && "基线 "+v.baseline_commit,v.delivery_commit && "交付 "+v.delivery_commit].filter(Boolean).join(" · "))).join("") : "");
        repoLoaded = true;
      } else {
        const result = await api(key==="bench" ? "/studio/chat-benchmark" : path+"/rtm");
        if (stamp===opening) pane.innerHTML = key==="bench" ? benchmark(result) : matrix(result);
      }
    } catch(e) { if (stamp===opening) pane.textContent = e.message; }
  }
  tabs.forEach(t => t.onclick = () => select(t.dataset.pane));
  el("close").onclick = () => dialog.close();
  el("settings").onclick = async () => {
    const stamp = ++opening, {run,path} = getData();
    repoLoaded = false;
    form.reset();
    for (const t of tabs) el(t.dataset.pane).replaceChildren();
    el("models").textContent = "正在读取…";
    select("models");
    el("save").disabled = true;
    dialog.showModal();
    try {
      const [catalog, config] = await Promise.all([api("/studio/chat-profiles"), run && api(path+"/chat-governance")]);
      if (stamp !== opening) return;
      current = config;
      el("models").innerHTML = models(config?.enabled ? config : draft, catalog.profiles, catalog.default);
      el("save").disabled = false;
      if (tab === "proof") select(tab);
    } catch(e) { if (stamp===opening) fail(e); }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const {run,path} = getData(), stamp = opening;
    const fields = new FormData(form);
    el("save").disabled = true;
    try {
      if (tab === "repo") {
        if (!repoLoaded) throw Error("请先加载仓库");
        const repo = repository(fields);
        if (run) {
          if (!repo) throw Error("请选择仓库");
          if (!current?.enabled) throw Error("请先保存预算与模型设置");
          await api(path+"/import-baseline",repo);
        } else baseline = repo;
      } else if (tab === "models") {
        const config = readConfig(fields,current?.routes);
        if (run) await api(path+"/chat-governance",config,false,false,"PUT");
        else draft = config;
      } else return;
      if (stamp!==opening) return;
      dialog.close();
      showToast("已保存"+(tab==="repo"?"仓库设置":"预算与模型"),"success");
      if (run) await refresh(run.id,true);
      else paint(getData());
    } catch(e) { if (stamp===opening) fail(e); }
    finally { if (stamp===opening) el("save").disabled = false; }
  };
  el("control").onclick = e => {
    const key = e.target.dataset.control;
    if (!key || key==="stop" && !confirm("立即终止受管子进程？正在进行的外部请求可能需要等到返回后才停止。")) return;
    transact(async () => {
      if (key==="resume") await execute();
      else await api(getData().path+(key==="stop"?"/chat-force-stop":"/orchestration-pause"),{});
      follow();
      showToast(key==="resume"?"正在恢复":"请求已提交","success");
    });
  };
  return {paint, reset, payload: () => ({chat_governance:draft, ...(baseline ? {repository:baseline} : {})})};
}
