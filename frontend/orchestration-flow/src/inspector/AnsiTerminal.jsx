import React from "react";

const ANSI_COLORS = {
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

function parseAnsiSegments(line) {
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

export function AnsiTerminal({ logs = [], taskResult = null }) {
  return (
    <div className="rf-terminal-wrap">
      <div className="rf-terminal" aria-label="编译与单测日志（ANSI）">
        {logs.map((entry, idx) => {
          const text = typeof entry === "string" ? entry : entry.text || "";
          const level = typeof entry === "string" ? "info" : entry.level || "info";
          const segments = parseAnsiSegments(text);
          return (
            <div key={idx} className={`rf-term-line is-${level}`}>
              {segments.map((seg, sIdx) => (
                <span key={sIdx} style={seg.style}>{seg.text}</span>
              ))}
            </div>
          );
        })}
      </div>
      {taskResult ? (
        <details className="rf-term-artifact" open>
          <summary>实时执行产出：{taskResult.summary}</summary>
          <pre>{taskResult.artifact || ""}</pre>
        </details>
      ) : null}
    </div>
  );
}
