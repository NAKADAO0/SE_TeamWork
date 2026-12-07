import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { filterLogLines, inferLevel, parseAnsiSegments } from "./logUtils.js";

const LEVEL_LABEL = { all: "全部", error: "错误", warn: "警告", info: "信息" };
const MAX_RETRY = 5;
const POLL_INTERVAL_MS = 3000;

function normalizeEntry(entry) {
  if (typeof entry === "string") {
    return { text: entry, level: inferLevel(entry), stream: "stdout", ts: "" };
  }
  const text = entry?.text ?? entry?.line ?? "";
  return {
    text,
    level: entry?.level || inferLevel(text),
    stream: entry?.stream || "stdout",
    ts: entry?.ts || entry?.timestamp || "",
  };
}

/** 把 SSE 事件转成一行可读日志；非 chunk 事件作为系统行展示。 */
function eventToLine(type, raw) {
  let payload = null;
  try {
    payload = typeof raw === "string" ? JSON.parse(raw) : raw;
  } catch {
    payload = null;
  }
  if (type === "terminal.chunk") {
    const text = payload?.chunk ?? payload?.text ?? payload?.line ?? "";
    const stream = payload?.stream || "stdout";
    return {
      text,
      level: stream === "stderr" ? "error" : inferLevel(text),
      stream,
      ts: payload?.ts || "",
    };
  }
  const brief = payload ? JSON.stringify(payload).slice(0, 200) : "";
  return {
    text: `[${type}] ${brief}`,
    level: type === "retry.triggered" ? "warn" : type === "hitl.paused" ? "warn" : "info",
    stream: "system",
    ts: payload?.ts || "",
  };
}

/**
 * 实时终端。
 *
 * - 传入 streamUrl 时走 SSE；断线按 1s/2s/4s/8s/16s 退避重连，5 次失败后降级为轮询。
 * - 未传 streamUrl 时退化为静态日志渲染（兼容原调用方）。
 * - 用户手动上翻后停止自动滚底，回到底部时恢复。
 */
export function AnsiTerminal({
  logs = [],
  taskResult = null,
  streamUrl = "",
  pollLogs = null,
  readonly = false,
}) {
  const [lines, setLines] = useState(() => (logs || []).map(normalizeEntry));
  const [filter, setFilter] = useState("all");
  const [autoScroll, setAutoScroll] = useState(true);
  const [connState, setConnState] = useState(streamUrl ? "connecting" : "static");
  const [copied, setCopied] = useState("");

  const boxRef = useRef(null);
  const esRef = useRef(null);
  const retryRef = useRef(0);
  const timerRef = useRef(null);
  const pollRef = useRef(null);
  const mountedRef = useRef(true);
  // 用 ref 持有轮询函数，避免父组件每次渲染生成新函数导致 SSE 反复重连
  const pollFnRef = useRef(pollLogs);

  const appendLine = useCallback((line) => {
    if (!mountedRef.current) return;
    setLines((prev) => {
      const next = prev.concat(line);
      // 防止长时间运行把内存吃满
      return next.length > 5000 ? next.slice(next.length - 5000) : next;
    });
  }, []);

  // 静态模式：外部 logs 变化时重置内容
  useEffect(() => {
    if (streamUrl) return;
    setLines((logs || []).map(normalizeEntry));
    setConnState("static");
  }, [logs, streamUrl]);

  const stopTimers = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const startPolling = useCallback(() => {
    if (pollRef.current) return;
    setConnState("polling");
    pollRef.current = setInterval(async () => {
      try {
        const items = await pollFnRef.current?.();
        if (Array.isArray(items) && mountedRef.current) {
          setLines(items.map(normalizeEntry));
        }
      } catch {
        /* 轮询失败保持现状，下次再试 */
      }
    }, POLL_INTERVAL_MS);
  }, []);

  useEffect(() => {
    pollFnRef.current = pollLogs;
  }, [pollLogs]);

  useEffect(() => {
    mountedRef.current = true;
    if (!streamUrl || typeof window === "undefined" || !window.EventSource) {
      if (streamUrl) setConnState("unsupported");
      return () => {
        mountedRef.current = false;
        stopTimers();
      };
    }

    const open = () => {
      if (!mountedRef.current) return;
      setConnState(retryRef.current ? "reconnecting" : "connecting");
      const es = new window.EventSource(streamUrl);
      esRef.current = es;

      es.onopen = () => {
        retryRef.current = 0;
        setConnState("open");
      };

      [
        "terminal.chunk",
        "node.status",
        "diff.updated",
        "retry.triggered",
        "hitl.paused",
        "integration.done",
      ].forEach((type) => {
        es.addEventListener(type, (evt) => appendLine(eventToLine(type, evt.data)));
      });

      es.onerror = () => {
        es.close();
        esRef.current = null;
        if (!mountedRef.current) return;
        retryRef.current += 1;
        if (retryRef.current > MAX_RETRY) {
          setConnState("polling");
          startPolling();
          return;
        }
        setConnState("reconnecting");
        timerRef.current = setTimeout(open, Math.min(1000 * 2 ** (retryRef.current - 1), 16000));
      };
    };

    open();
    return () => {
      mountedRef.current = false;
      stopTimers();
      esRef.current?.close();
      esRef.current = null;
    };
  }, [streamUrl, appendLine, startPolling, stopTimers]);

  // 自动滚底
  useEffect(() => {
    const el = boxRef.current;
    if (!el || !autoScroll) return;
    el.scrollTop = el.scrollHeight;
  }, [lines, autoScroll, filter]);

  const onScroll = () => {
    const el = boxRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    setAutoScroll(atBottom);
  };

  const visibleLines = useMemo(() => filterLogLines(lines, filter), [lines, filter]);

  const copyText = useCallback(async (text, tag) => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      document.body.removeChild(area);
    }
    setCopied(tag);
    setTimeout(() => setCopied(""), 1500);
  }, []);

  const errorText = lines
    .filter((l) => l.level === "error")
    .map((l) => (l.ts ? `${l.ts} ${l.text}` : l.text))
    .join("\n");

  const allText = visibleLines
    .map((l) => (l.ts ? `${l.ts} ${l.text}` : l.text))
    .join("\n");

  const counts = useMemo(() => {
    const acc = { error: 0, warn: 0, info: 0, success: 0 };
    for (const l of lines) acc[l.level] = (acc[l.level] || 0) + 1;
    return acc;
  }, [lines]);

  const connLabel = {
    static: "静态日志",
    connecting: "连接中…",
    open: "实时流已连接",
    reconnecting: `重连中（第 ${retryRef.current} 次）`,
    polling: "已降级为轮询",
    unsupported: "浏览器不支持 SSE",
  }[connState] || connState;

  return (
    <div className="rf-terminal-wrap">
      <div className="rf-term-toolbar">
        <span className="rf-term-conn" data-state={connState}>
          <i aria-hidden="true" />
          {connLabel}
        </span>

        <div className="rf-term-filters" role="group" aria-label="日志级别筛选">
          {["all", "error", "warn", "info"].map((lv) => (
            <button
              key={lv}
              type="button"
              className={`rf-term-filter${filter === lv ? " is-active" : ""}`}
              onClick={() => setFilter(lv)}
              data-level={lv}
            >
              {LEVEL_LABEL[lv]}
              {lv !== "all" && counts[lv] ? ` ${counts[lv]}` : ""}
            </button>
          ))}
        </div>

        <div className="rf-term-actions">
          <button
            type="button"
            className="rf-mini-btn"
            onClick={() => setAutoScroll((v) => !v)}
            title="上翻日志后自动锁定；点击可手动切换"
          >
            {autoScroll ? "滚底：开" : "滚底：关"}
          </button>
          <button
            type="button"
            className="rf-mini-btn"
            disabled={!allText}
            onClick={() => copyText(allText, "all")}
          >
            {copied === "all" ? "已复制" : "复制可见"}
          </button>
          <button
            type="button"
            className="rf-mini-btn"
            disabled={!errorText}
            onClick={() => copyText(errorText, "error")}
          >
            {copied === "error" ? "已复制" : `复制报错${counts.error ? ` (${counts.error})` : ""}`}
          </button>
        </div>
      </div>

      <div
        className="rf-terminal"
        ref={boxRef}
        onScroll={onScroll}
        aria-label="编译与单测日志（ANSI）"
        data-autoscroll={autoScroll ? "on" : "off"}
      >
        {visibleLines.length === 0 ? (
          <div className="rf-term-empty">
            {lines.length ? "当前筛选下没有日志" : "暂无日志，等待执行…"}
          </div>
        ) : (
          visibleLines.map((entry, idx) => (
            <div key={idx} className={`rf-term-line is-${entry.level}`} data-stream={entry.stream}>
              {parseAnsiSegments(entry.text).map((seg, sIdx) => (
                <span key={sIdx} style={seg.style}>{seg.text}</span>
              ))}
            </div>
          ))
        )}
      </div>

      {!autoScroll ? (
        <button
          type="button"
          className="rf-term-jump"
          onClick={() => {
            const el = boxRef.current;
            if (el) el.scrollTop = el.scrollHeight;
            setAutoScroll(true);
          }}
        >
          ↓ 回到最新
        </button>
      ) : null}

      {taskResult ? (
        <details className="rf-term-artifact" open>
          <summary>
            实时执行产出
            {typeof taskResult.exit_code === "number" ? ` · 退出码 ${taskResult.exit_code}` : ""}
            {taskResult.summary ? ` · ${taskResult.summary}` : ""}
          </summary>
          <pre>{taskResult.artifact || ""}</pre>
        </details>
      ) : null}
    </div>
  );
}
