export const ANSI_COLORS = {
  30: "#1e293b",
  31: "#f87171",
  32: "#4ade80",
  33: "#fbbf24",
  34: "#60a5fa",
  35: "#c084fc",
  36: "#38bdf8",
  37: "#e2e8f0",
  90: "#94a3b8",
};

/** Split a log line into ANSI colored segments. */
export function parseAnsiSegments(line) {
  const regex = /\u001b\[([0-9;]+)m/g;
  const parts = [];
  let lastIndex = 0;
  let style = {};
  let match;

  while ((match = regex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ text: line.slice(lastIndex, match.index), style: { ...style } });
    }
    const codes = match[1].split(";").map(Number);
    for (const code of codes) {
      if (code === 0) style = {};
      else if (code === 1) style = { ...style, fontWeight: 700 };
      else if (ANSI_COLORS[code]) style = { ...style, color: ANSI_COLORS[code] };
    }
    lastIndex = regex.lastIndex;
  }
  if (lastIndex < line.length) {
    parts.push({ text: line.slice(lastIndex), style: { ...style } });
  }
  return parts.length ? parts : [{ text: line, style: {} }];
}

/** Infer the log level from one line, for filtering and error-stack copy. */
export function inferLevel(text) {
  if (/\b(traceback|error|failed|failure|exception|assertionerror)\b/i.test(text)) return "error";
  if (/\b(warn|warning|deprecated)\b/i.test(text)) return "warn";
  if (/\b(passed|success|ok)\b/i.test(text)) return "success";
  return "info";
}

export function filterLogLines(lines, filter) {
  if (filter === "all") return lines;
  return lines.filter((line) => line.level === filter);
}
