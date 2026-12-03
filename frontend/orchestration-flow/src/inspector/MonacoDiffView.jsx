import React, { useEffect, useRef, useState } from "react";
import * as monaco from "monaco-editor";

let monacoConfigured = false;
function ensureMonacoEnv() {
  if (monacoConfigured || typeof window === "undefined") return;
  monacoConfigured = true;
  if (!window.MonacoEnvironment) {
    window.MonacoEnvironment = {
      getWorker() {
        const blob = new Blob(["self.onmessage = function() {};"], { type: "text/javascript" });
        return new Worker(URL.createObjectURL(blob));
      },
    };
  }
}

function inferLanguage(filePath = "") {
  if (filePath.endsWith(".py")) return "python";
  if (filePath.endsWith(".ts") || filePath.endsWith(".tsx")) return "typescript";
  if (filePath.endsWith(".js") || filePath.endsWith(".jsx")) return "javascript";
  if (filePath.endsWith(".json")) return "json";
  if (filePath.endsWith(".sql")) return "sql";
  return "javascript";
}

export function MonacoDiffView({
  taskId,
  filePath,
  beforeLines = [],
  afterLines = [],
  comments = [],
  readonly = false,
  onSubmitHitl,
}) {
  const containerRef = useRef(null);
  const diffEditorRef = useRef(null);
  const decorIdsRef = useRef([]);
  const [lineNumber, setLineNumber] = useState(4);
  const [comment, setComment] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const originalText = beforeLines.join("\n");
  const modifiedText = afterLines.join("\n");

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    ensureMonacoEnv();

    const lang = inferLanguage(filePath);
    const origModel = monaco.editor.createModel(originalText, lang);
    const modModel = monaco.editor.createModel(modifiedText, lang);

    const diffEditor = monaco.editor.createDiffEditor(el, {
      theme: "vs",
      renderSideBySide: true,
      originalEditable: false,
      readOnly: readonly,
      minimap: { enabled: false },
      fontSize: 12,
      lineNumbersMinChars: 3,
      scrollBeyondLastLine: false,
      automaticLayout: true,
      wordWrap: "on",
    });

    diffEditor.setModel({ original: origModel, modified: modModel });
    diffEditorRef.current = diffEditor;

    const modEditor = diffEditor.getModifiedEditor();
    const cursorSub = modEditor.onDidChangeCursorPosition((e) => {
      if (e?.position?.lineNumber) {
        setLineNumber(e.position.lineNumber);
      }
    });

    const hitlDecors = comments
      .filter((c) => c.action === "request_changes" && c.line_number)
      .map((c) => ({
        range: new monaco.Range(c.line_number, 1, c.line_number, 1),
        options: {
          isWholeLine: true,
          className: "monaco-hitl-highlight",
          glyphMarginClassName: "monaco-hitl-glyph",
          hoverMessage: { value: `**HITL 批注 L${c.line_number}**: ${c.comment}` },
        },
      }));
    decorIdsRef.current = modEditor.deltaDecorations([], hitlDecors);

    return () => {
      cursorSub?.dispose();
      diffEditorRef.current = null;
      diffEditor.dispose();
      origModel.dispose();
      modModel.dispose();
    };
  }, [taskId, filePath, originalText, modifiedText, readonly]);

  async function handleAction(action, withEditedCode = false) {
    if (submitting || readonly) return;
    const modEditor = diffEditorRef.current?.getModifiedEditor();
    const currentCode = modEditor ? modEditor.getValue() : modifiedText;
    if (action === "request_changes" && !comment.trim() && !withEditedCode) {
      return;
    }
    setSubmitting(true);
    try {
      await onSubmitHitl?.({
        task_id: taskId,
        file_path: filePath,
        line_number: Number(lineNumber) || 1,
        comment: comment.trim(),
        action,
        edited_code: withEditedCode || currentCode !== modifiedText ? currentCode : null,
      });
      if (action === "request_changes") setComment("");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="rf-monaco-wrap">
      <div className="rf-monaco-bar">
        <code>{filePath}</code>
        <span>Monaco Side-by-Side Diff · 点击右侧代码行定位批注（当前 L{lineNumber}）</span>
      </div>
      <div ref={containerRef} className="rf-monaco-container" />

      {comments.length ? (
        <div className="rf-hitl-history">
          {comments.map((c, idx) => (
            <div key={c.id || idx} className={`rf-hitl-item is-${c.action}`}>
              <strong>{c.action === "approve" ? "✓ 批准通过" : `↻ L${c.line_number} 带批注打回约束`}</strong>
              <span>{c.comment || "批准该文件变更"}</span>
            </div>
          ))}
        </div>
      ) : null}

      {!readonly ? (
        <form
          className="rf-hitl-form"
          onSubmit={(e) => {
            e.preventDefault();
            handleAction("request_changes", false);
          }}
        >
          <div className="rf-hitl-inputs">
            <label className="rf-hitl-line">
              <span>行号</span>
              <input
                type="number"
                min="1"
                max="50000"
                value={lineNumber}
                onChange={(e) => setLineNumber(Number(e.target.value) || 1)}
              />
            </label>
            <label className="rf-hitl-comment">
              <span>行级审查批注（打回将自动转为 Blackboard Constraint 注入 Generator 重生成）</span>
              <input
                type="text"
                maxLength={1000}
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="例如：L5 必须补充幂等键校验与 409 错误码处理"
              />
            </label>
          </div>
          <div className="rf-hitl-actions">
            <button type="submit" disabled={submitting || !comment.trim()}>
              {submitting ? "提交中…" : "带批注打回重生成"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={submitting}
              onClick={() => handleAction("approve", true)}
            >
              保存代码修改并继续 / 批准
            </button>
          </div>
        </form>
      ) : null}
    </div>
  );
}
