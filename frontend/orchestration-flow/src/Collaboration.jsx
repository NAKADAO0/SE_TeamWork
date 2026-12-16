import React, { useState } from "react";

const kinds = {HANDOFF:"交付",PROPOSAL:"提案",REVIEW:"审查",OBJECTION:"异议",ESCALATE:"上报",REQUEST:"咨询"};
const entries = graphs => Object.entries(graphs).flatMap(([scope,g]) =>
  g.nodes.map(n => [scope + "/" + n.id,n]));
const names = {plan:"计划调度",integration:"集成验收"};
const topic = key => key?.replace("@task/","任务 · ").replace("@lane/","合并基线 · ").replace("@integration","集成报告");
const labels = {commit:"提交",tasks:"任务",tests:"通过测试",mode:"执行方式",passed:"通过",note:"结论"};

export function ContractEditor({node,scope,graphs,editable,edit}) {
  const c = node.contract || {};
  const others = entries(graphs).filter(([key])=>key!==scope+"/"+node.id);
  const outputs = others.filter(([,n])=>n.contract?.output);
  const set = patch => edit({contract:{ ...c,...patch }});
  const inputs = c.inputs || [];
  const missing = inputs.filter(name=>!outputs.some(([,n])=>n.contract.output===name));
  return <details className="coop-contract" open={!!node.contract}>
    <summary>协商与交付契约</summary>
    <p>只读取所选交付物的最新版本。跨泳道输入需要直接依赖。</p>
    <b>必需输入 · {inputs.length}</b>
    {outputs.length===0 && <p>先在上游节点填写交付物名称。</p>}
    {[...outputs.map(([key,n])=>[key,n.contract.output,n.name]),...missing.map(k=>["?"+k,k,"来源已删除"])].map(([key,name,owner])=>
      <label className="coop-input" key={key}>
        <input type="checkbox" checked={inputs.includes(name)} disabled={!editable}
          onChange={e=>set({inputs:e.target.checked?[...inputs,name]:inputs.filter(k=>k!==name)})}/>
        {name} · {owner}
      </label>)}
    <label>交付物名称<input value={c.output || ""} disabled={!editable} maxLength={48} placeholder="例如 查询约定"
      onChange={e=>set({output:e.target.value})}/></label>
    <label>必填输出字段<input disabled={!editable} placeholder="匹配规则，回归点"
      value={(c.fields||[]).join("，")} onChange={e=>set({fields:e.target.value?e.target.value.split(/[,，]/).map(s=>s.trim()):[]})}/></label>
    <p>逗号分隔，最多 8 项。留空时交付结论。字段缺失、为空或版本冲突会阻断执行。</p>
    <label>交付消息<select disabled={!editable} value={c.kind||"HANDOFF"} onChange={e=>set({kind:e.target.value})}>
      {Object.entries(kinds).filter(([k])=>k!=="REQUEST").map(([k,v])=><option value={k} key={k}>{v}</option>)}
    </select></label>
    <label>执行前咨询<select disabled={!editable} value={c.peer||""} onChange={e=>set({peer:e.target.value,question:""})}>
      <option value="">不咨询</option>
      {others.map(([k,n])=><option value={k} key={k}>{n.name} · {k.split("/")[0]}</option>)}
    </select></label>
    {c.peer && <><label>咨询问题<textarea placeholder="留空时由 Agent 自主判断是否提问" rows={3} maxLength={500} disabled={!editable}
      value={c.question||""} onChange={e=>set({question:e.target.value})}/></label>
      <p>填入问题时固定咨询一次。留空时先由 Agent 判断是否提问，最多增加两次模型调用。不会提前执行对方的工作包。</p></>}
  </details>;
}

export function Collaboration({data,graphs}) {
  const [tab,select]=useState("消息");
  const [filter,search]=useState("");
  const {facts=[],messages=[]}=data||{};
  const actors=Object.fromEntries(entries(graphs));
  const name=k=>actors[k]?.name||names[k]||k;
  const latest=new Map();
  for (const row of facts) if (!latest.has(row.name)) latest.set(row.name,row.version);
  const match = (...values)=>values.join(" ").toLowerCase().includes(filter.toLowerCase().trim());
  const items=tab==="消息"?messages.filter(m=>match(name(m.sender),name(m.recipient),m.sender,m.recipient,topic(m.topic),m.content,kinds[m.kind])):
    facts.filter(f=>match(f.author,name(f.author),topic(f.name),JSON.stringify(f.value)));
  return <div className="coop">
    <div className="ex-label">项目协作 · 全部层级</div>
    <div className="coop-tabs">{["消息","黑板"].map(t=>
      <button key={t} aria-pressed={t===tab} onClick={()=>select(t)}>{t} {t==="消息"?messages.length:latest.size}</button>)}</div>
    <input aria-label="筛选协作记录" placeholder="搜索 Agent、工作包或交付物" value={filter} onChange={e=>search(e.target.value)}/>
    <p>{tab==="消息"?"按时间倒序，最多显示最近 200 条。":"按发布时间倒序，最多显示最近 160 个版本。"}</p>
    {!items.length && <p>{filter?"没有匹配记录":"尚无协作记录。新执行会在这里记录分派、咨询和交付。"}</p>}
    {tab==="消息"?items.map(m=><article key={m.id}>
      <small>{kinds[m.kind]} · {m.created.slice(11)} UTC · {m.received?"已接收":m.topic && latest.get(m.topic)>m.version?"已被替代":"待接收"}</small>
      <strong>{name(m.sender)} → {name(m.recipient)}</strong>
      {m.topic && <button onClick={()=>{select("黑板");search(topic(m.topic))}}>{topic(m.topic)} · v{m.version}</button>}
      <p>{m.content}</p>
      {m.thread && <small>会话 {m.thread.slice(0,8)}</small>}
    </article>):items.map(f=><article key={f.name+":"+f.version}>
      <small>{name(f.author)} · {latest.get(f.name)===f.version?"当前版本":"历史版本"}</small>
      <strong>{topic(f.name)} · v{f.version}</strong>
      {Object.entries(f.value).map(([k,v])=><p key={k}><b>{labels[k]||k}</b>　{Array.isArray(v)?v.join("、"):typeof v==="boolean"?v?"是":"否":String(v)}</p>)}
    </article>)}
  </div>;
}
