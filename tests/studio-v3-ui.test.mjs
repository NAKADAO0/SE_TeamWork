import test from "node:test";
import assert from "node:assert/strict";
import {stagesFor, outputs, intent} from "../frontend/src/chat/workflow.js";
import {thread, gate} from "../frontend/src/chat/timeline.js";
import {renderLogicalDesign, renderEngineeringPreview, workspaceEvidence, designConfirmationCard} from "../frontend/src/chat/design.js";
import {configuration, configurationPatch, capabilityMessage} from "../frontend/src/chat/versions.js";

const architecture = {summary:"逻辑架构", target_stack:{backend:"multi-component"},boundaries:[{module_id:"PAY",requirement_ids:["R1"],directory:"app",responsibility:"<script>alert(1)</script>"}],repo_layout:[{path:"app/payment.py",kind:"file",role:"backend",owner_module:"PAY"}]};
const logical = {...architecture,entities:[{name:"Order",owner:"PAY",fields:[{name:"status",type:"string",required:true,description:"状态"}]}],state_machines:[{entity:"Order",enum:"Status",transitions:[{source:"pending",event:"pay",target:"paid",condition:"valid"}]}],api_contracts:[{id:"PAY1",method:"POST",path:"/pay"}],flows:[{name:"付款",requirement_ids:["R1"],module_ids:["PAY"],contract_ids:["PAY1"],steps:["检查金额"]}]};
const preview = {preview_ready:false,digest:"first-preview",issues:[{code:"requirement_missing",reference:"R1",message:"缺少验证"}],runner_blockers:["缺少驱动"],engineering:{components:[{id:"backend",root:"app",adapter:"python.pytest"}],coverage:{R1:["case-pay"]},required:["case-pay"],build_order:["backend"]},retained_acceptance:{coverage_floor:80,unchanged:true}};
const base = {id:"r",source:"demo",status:"paused",stage:"detailed_design",sequence:2,spec:{requirements:[{id:"R1"}]},stages:{architecture:{draft:{summary:"审查完成",architecture}},detailed_design:{}},executions:[],artifacts:[],logical_design:logical,design_preview:preview};
const v3 = {...base, design_flow:"v3"};

test("new workflow places architecture before detailed design; old runs retain legacy order", ()=>{
  assert.ok(Object.keys(stagesFor(v3)).indexOf("architecture") < Object.keys(stagesFor(v3)).indexOf("detailed_design"));
  assert.ok(Object.keys(stagesFor(base)).indexOf("detailed_design") < Object.keys(stagesFor(base)).indexOf("architecture"));
  const docs = outputs(v3);
  const html = thread({run:v3,docs});
  assert.ok(html.indexOf('id="stage-architecture"') < html.indexOf('id="stage-detailed_design"'));
  assert.match(html,/工程设计预检/);
  assert.match(html,/缺少验证/);
  assert.doesNotMatch(outputs(base).map(d=>d.id).join(" "),/logical_design|engineering_preview/);
  assert.equal(intent(v3),"revise_design");
  assert.match(gate({run:v3}),/继续运行/);
});

test("structured documents show ownership, references, blockers and distinct preview status", ()=>{
  const html=renderLogicalDesign(v3);
  for(const str of ["R1","PAY","Order","app/payment.py","POST","/pay","付款","case-pay"]) assert.ok(html.includes(str));
  assert.doesNotMatch(html,/<script>/);
  const eng=renderEngineeringPreview(v3);
  assert.match(eng,/预检阻塞/);
  assert.match(eng,/requirement_missing/);
  assert.match(eng,/缺少驱动/);
  assert.match(eng,/预检不是代码验收/);
  assert.doesNotMatch(eng,/代码验收已通过/);
});

test("confirmation only asserts binding when server provides confirmation digest",()=>{
  const d = {...v3, design_prepared:{design_digest:"foo"}, design_plan:{plan_digest:"bar",plan_ref:{revision:2}}};
  assert.match(designConfirmationCard(d),/核对当前设计/);
  assert.doesNotMatch(designConfirmationCard(d),/已冻结当前设计/);
  assert.match(designConfirmationCard({...d,design_confirmation:{design_digest:"foo",plan_digest:"bar",plan_ref:{revision:2}}}),/已冻结当前设计/);
});

test("requested, CLI invoked, imported and independently passed are separate",()=>{
  const options={lane_config:{PAY:{coding_worker:"codex_workspace"}}};
  const make = (worker_result,status="pending")=>workspaceEvidence({options,lanes:{PAY:{id:"PAY",status,worker_result}},status:"running",report:{passed:false}});
  const requested=make(undefined);
  assert.match(requested,/未取得调用证据/);
  assert.doesNotMatch(requested,/已导入（|已通过<\/td>/);
  const blocked=make({requested_backend:"codex_workspace",actual_backend:"codex_workspace",cli_invoked:false,status:"blocked",error_category:"isolation_unavailable"},"failed");
  assert.match(blocked,/未调用/);
  assert.match(blocked,/阻塞未导入/);
  assert.doesNotMatch(blocked,/已调用<\/td>/);
  const imported=make({requested_backend:"codex_workspace",cli_invoked:true,status:"imported",changed_paths:["app/pay.py"]},"running");
  assert.match(imported,/已调用/);assert.match(imported,/已导入（1 文件）/);assert.match(imported,/待验证/);
  const passed=make({requested_backend:"codex_workspace",cli_invoked:true,status:"imported",changed_paths:["app/pay.py"]},"merged");
  assert.match(passed,/已通过<\/td>/);
  assert.match(passed,/集成验收尚未通过/);
});

test("global and explicit override are distinct with capability, no default promotion",()=>{
  const plan={workstreams:[{id:"PAY",task_ids:["a"]}],tasks:[{id:"a",kind:"implementation",target_files:["app.py"]}]};
  const cap={available:false,reason:"disabled",eligible_lanes:[],unsupported_lanes:{PAY:"mixed_scope"},host_lanes:[]};
  const render=(level,cfg={},execution)=>configuration({run:{orchestration_config:cfg},plan,execution,codexCapability:cap},level);
  assert.match(render("l1"),/name="coding_worker_default"/);
  assert.doesNotMatch(render("l1"),/value="codex_workspace" selected/);
  assert.match(render("l1"),/mixed_scope/);
  const lane=render("l2",{"BP-FANOUT":{coding_worker_default:"codex_workspace"}});
  assert.match(lane,/单独使用原执行器/);assert.match(lane,/继承全局执行器/);
  assert.doesNotMatch(lane,/value="codex_workspace"/);
  const f=(name,value,saved,node)=>({name,value,dataset:{node,saved}});
  const patch=configurationPatch([f("coding_worker_default","codex_workspace","legacy","BP-FANOUT"),f("coding_worker","legacy","","PAY")]);
  assert.deepEqual(JSON.parse(JSON.stringify(patch)),{"BP-FANOUT":{coding_worker_default:"codex_workspace"},PAY:{coding_worker:"legacy"}});
  assert.match(capabilityMessage(cap),/CLI 环境不可用/);
});
