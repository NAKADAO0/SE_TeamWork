import test from "node:test";
import assert from "node:assert/strict";
import { filterLogLines, inferLevel, parseAnsiSegments } from "../frontend/orchestration-flow/src/inspector/logUtils.js";
import {
  FILE_STATUS_LABEL,
  filterComments,
  normalizeFilesDiff,
} from "../frontend/orchestration-flow/src/inspector/diffUtils.js";

test("inferLevel recognizes error/warn/success/info", () => {
  assert.equal(inferLevel("Traceback (most recent call last):"), "error");
  assert.equal(inferLevel("FAILED tests/test_api.py"), "error");
  assert.equal(inferLevel("warning: old API is deprecated"), "warn");
  assert.equal(inferLevel("2 passed in 0.31s"), "success");
  assert.equal(inferLevel("GET /health 200"), "info");
});

test("parseAnsiSegments keeps ANSI colors and plain tails", () => {
  const parts = parseAnsiSegments("\u001b[31mFAILED\u001b[0m rest");
  assert.equal(parts.length, 2);
  assert.equal(parts[0].text, "FAILED");
  assert.equal(parts[0].style.color, "#f87171");
  assert.equal(parts[1].text, " rest");
  assert.deepEqual(parseAnsiSegments("plain"), [{ text: "plain", style: {} }]);
});

test("filterLogLines filters by level and keeps all", () => {
  const lines = [
    { text: "ok", level: "success" },
    { text: "bad", level: "error" },
    { text: "warn", level: "warn" },
  ];
  assert.deepEqual(filterLogLines(lines, "all"), lines);
  assert.deepEqual(filterLogLines(lines, "error"), [lines[1]]);
  assert.deepEqual(filterLogLines(lines, "success"), [lines[0]]);
});

test("normalizeFilesDiff supports multiple files and legacy single diff", () => {
  const multi = normalizeFilesDiff({
    files_diff: [
      { file_path: "app/main.py", status: "added", after_lines: ["x"] },
      { path: "app/routes.py", status: "deleted" },
    ],
  });
  assert.equal(multi.length, 2);
  assert.equal(multi[0].file_path, "app/main.py");
  assert.equal(multi[1].file_path, "app/routes.py");
  assert.equal(multi[1].status, "deleted");

  const single = normalizeFilesDiff({ diff: { before_lines: ["a"], after_lines: ["b"] } }, "T-API");
  assert.equal(single.length, 1);
  assert.equal(single[0].file_path, "src/t-api.py");
  assert.equal(single[0].status, "modified");

  assert.deepEqual(normalizeFilesDiff(null), []);
});

test("filterComments applies global comments to every file", () => {
  const comments = [
    { text: "global" },
    { file_path: "app/main.py", text: "main" },
    { file_path: "app/routes.py", text: "routes" },
  ];
  assert.deepEqual(filterComments(comments, "app/main.py").map((c) => c.text), ["global", "main"]);
  assert.deepEqual(filterComments(comments, "app/other.py").map((c) => c.text), ["global"]);
  assert.equal(FILE_STATUS_LABEL.added, "新增");
});
