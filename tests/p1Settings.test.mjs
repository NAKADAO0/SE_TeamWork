import test from "node:test";
import assert from "node:assert/strict";
import { configuration } from "../frontend/src/chat/versions.js";

test("early drafts require opt-in and model and task settings remain separate", () => {
  const initial = configuration({run:{}}, "l1");
  assert.doesNotMatch(initial, /name="early_development"[^>]+checked/);
  const html = configuration({run:{orchestration_config:{"BP-FANOUT":{
    early_development:true, parallelism:4, model_parallelism:1, repair_parallelism:2,
  }}}}, "l1");
  assert.match(html, /name="early_development"[^>]+checked/);
  assert.match(html, /name="parallelism"[^>]+value="4"/);
  assert.match(html, /name="model_parallelism"[^>]+value="1"/);
  assert.match(html, /name="repair_parallelism"[^>]+value="2"/);
});
