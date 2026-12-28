import test from "node:test";
import assert from "node:assert/strict";
import { timingHtml } from "../frontend/src/chat/recovery.js";

test("old runs hide timings and new runs show the longest wait first", () => {
  assert.equal(timingHtml(), "");
  const html = timingHtml({
    stages: { gate_node: { count: 2, total_ms: 2050, max_ms: 1500 } },
    lanes: { short: { ready_wait_ms: 5 }, "<long>": { merge_wait_ms: 100 } },
  });
  assert.match(html, /质量门禁.*2 次.*2.05 秒.*1.50 秒/);
  assert.match(html, /&lt;long&gt;.*0.10 秒.*short/);
  assert.doesNotMatch(html, /<long>|NaN/);
});
