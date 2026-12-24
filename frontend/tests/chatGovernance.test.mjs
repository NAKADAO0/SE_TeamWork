import test from "node:test";
import assert from "node:assert/strict";
import { readConfig, models, repository, controls, proof, matrix, benchmark } from "../src/chat/governance.js";

test("证据状态与待对账记录不会被误报通过",()=>{
  const view=proof({status:"stale",pending:2,evidence_id:"<id>"});
  assert.match(view,/已失效/);
  assert.match(view,/Git 操作 2/);
  assert.doesNotMatch(view,/<id>/);
});
test("运行控制按执行状态和是否启用提供",()=>{
  assert.match(controls("running",true),/强停/);
  assert.doesNotMatch(controls("running",false),/强停/);
  assert.match(controls("paused",true),/恢复执行/);
  assert.equal(controls("complete",true),"");
});
test("预算允许零上限，留空不限，显示结算和预占",()=>{
  const f = new URLSearchParams({input_tokens:"",calls:"0",cost:"0.01",strict_cost:"on"});
  assert.deepEqual(readConfig(f).budget,{calls:0,cost:0.01,strict_cost:true});
  assert.match(models({settled:{calls:2},reserved:{calls:1}},["environment"]),/已用 2 · 预占 1/);
});
test("保留额外路由且可重置已知路由",()=>{
  const f=new URLSearchParams({route_default:"local",route_coding:"",route_review:"managed"});
  assert.deepEqual(readConfig(f,{coding:"a",custom:"x"}).routes,{default:"local",review:"managed",custom:"x"});
  assert.match(models({routes:{default:"local"}},["local"]),/value="local" selected/);
});
test("仓库导入需明示信任和文件范围",()=>{
  const f=new URLSearchParams({repo_id:"one",revision:"",files:"",change:""});
  assert.throws(()=>repository(f),/信任|可信/);
  f.set("trusted_local_tests","on");
  assert.throws(()=>repository(f),/文件/);
  f.set("files","a,b，a\nc");
  assert.deepEqual(repository(f).files,["a","b","c"]);
});
test("追踪链覆盖设计与测试且区分未评测",()=>{
  assert.match(matrix({coverage:0.5,rows:[{requirement_id:"R1",designs:["M1"],tests:["T1"]}]}),/50.0%.*M1.*T1/);
  assert.match(benchmark({status:"not_run"}),/尚未运行/);
});
test("工具拒绝计数",()=>assert.match(proof({tools:{allowed:3,denied:2}}),/允许 3 次 · 拒绝 2 次/));
