export const FILE_STATUS_LABEL = { added: "新增", modified: "修改", deleted: "删除" };

/** Normalize backend `files_diff` (or legacy single `diff`) for the file switcher. */
export function normalizeFilesDiff(activeMeta, fallbackTaskId = "task") {
  const list = activeMeta?.files_diff;
  if (Array.isArray(list) && list.length) {
    return list.map((file) => ({
      file_path: file.file_path || file.path || "unknown",
      status: file.status || "modified",
      before_lines: file.before_lines || [],
      after_lines: file.after_lines || [],
    }));
  }
  const single = activeMeta?.diff;
  if (!single) return [];
  return [
    {
      file_path: single.file_path || `src/${String(fallbackTaskId).toLowerCase()}.py`,
      status: single.status || "modified",
      before_lines: single.before_lines || [],
      after_lines: single.after_lines || [],
    },
  ];
}

/** Comments without a file_path apply to every file; others only to their file. */
export function filterComments(comments, filePath) {
  return (comments || []).filter((comment) => !comment.file_path || comment.file_path === filePath);
}
