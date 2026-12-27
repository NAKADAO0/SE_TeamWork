import test from "node:test";
import assert from "node:assert/strict";
import { gate } from "../frontend/src/chat/timeline.js";

test("quota wait exposes scheduled recovery and a pause control", () => {
  const run = {stage:"architecture", status:"failed", stages:{}, provider_wait:{
    retry_at:"2099-01-01T03:25:00+08:00", expires_at:"2099-01-02T03:25:00+08:00"
  }};
  const html=gate({run});
  assert.match(html,/额度/);
  assert.match(html,/自动重试/);
  assert.match(html,/暂停/);
  assert.match(html,/resume/);
  run.provider_wait.expires_at="2000-01-01T03:25:00+08:00";
  assert.doesNotMatch(gate({run}),/自动重试/);
});
