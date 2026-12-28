import test from "node:test";
import assert from "node:assert/strict";
import { configuration, configurationPatch } from "../frontend/src/chat/versions.js";

const plan = {
  tasks: [
    {id:"a", kind:"implementation", target_files:["src/calc.py"]},
    {id:"b", kind:"verification", target_files:["tests/test_calc.py"]},
    {id:"c", kind:"implementation", target_files:["src/add.py"]},
  ],
  workstreams: [{id:"PAY", task_ids:["a"]}, {id:"QA", task_ids:["b"]}, {id:"WP2", task_ids:["c"]}],
};
const render = (cfg = {}, execution) => configuration({run:{orchestration_config:cfg}, plan, execution}, "l2");
const field = (value, saved, node="PAY") => ({dataset:{node,saved}, name:"coding_worker", value});
const body = fields => JSON.parse(JSON.stringify(configurationPatch(fields)));

test("L2 exposes a separate, opt-in code executor on writable arbitrary lanes", () => {
  const html = render();
  assert.match(html, /<select name="coding_worker" data-node="PAY"/);
  assert.doesNotMatch(html, /<select name="coding_worker" data-node="QA"/);
  assert.doesNotMatch(html, /value="codex_workspace" selected/);
  assert.match(html, /验收/);
  assert.deepEqual(body([field("", "")]), {});
  assert.deepEqual(body([field("codex_workspace", "")]), {PAY:{coding_worker:"codex_workspace"}});
});

test("saved/frozen values win in their respective phases; neither implies a passed run", () => {
  const cfg = {PAY:{coding_worker:"codex_workspace"}, WP2:{coding_worker:"cli"}};
  const html = render(cfg);
  assert.match(html, /value="codex_workspace" selected/);
  assert.match(html, /value="cli" selected/);
  const locked = render(cfg, {options:{lane_config:{WP2:{coding_worker:"cli"}}}});
  assert.match(locked, /<fieldset disabled>/);
  assert.match(locked, /value="cli" selected/);
  assert.doesNotMatch(locked, /value="codex_workspace" selected|保存编排配置/);
});

test("clear is explicit; unchanged legacy pilot, unrelated fields and disabled controls survive", () => {
  assert.deepEqual(body([
    field("","codex_workspace"), field("cli","cli","WP2"),
    {dataset:{node:"PAY"},name:"max_retries",type:"number",valueAsNumber:3},
    {...field("codex_workspace","","QA"),disabled:true},
    {dataset:{node:"BP-FANOUT"},name:"early_development",type:"checkbox",checked:false},
  ]), {PAY:{coding_worker:null,max_retries:3},"BP-FANOUT":{early_development:false}});
  assert.deepEqual(body([field("cli","cli","WP2")]), {});
});
