import test from "node:test";
import assert from "node:assert/strict";
import { supervisionHtml } from "../frontend/src/chat/recovery.js";

test("supervision is read-only and escapes evidence", () => {
  assert.equal(supervisionHtml(), "");
  const html = supervisionHtml({mode:"shadow",events:[
    {kind:"proposed",reason:"<script>",affected_lanes:["A","B"],owner_lane:"<img>",dispatch:["B"]}
  ]});
  assert.match(html,/仅观察/);
  assert.match(html,/A、B/);
  assert.match(html,/&lt;script&gt;/);
  assert.doesNotMatch(html,/<script|<img|<button/);
});
