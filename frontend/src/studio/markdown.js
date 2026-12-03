import { escapeHtml as h } from "../shared/dom.js";

function inlineMarkdown(raw) {
  let text = h(raw ?? "");
  const codeSpans = [];
  text = text.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) =>
    `<a href="${url}" target="_blank" rel="noopener">${label}</a>`);
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,;!?]|$)/g, "$1<em>$2</em>");
  return text.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSpans[Number(idx)] ?? "");
}

function splitTableRow(line) {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  const cells = [];
  let current = "";
  for (let i = 0; i < trimmed.length; i++) {
    if (trimmed[i] === "\\" && trimmed[i + 1] === "|") {
      current += "|";
      i++;
    } else if (trimmed[i] === "|") {
      cells.push(current.trim());
      current = "";
    } else {
      current += trimmed[i];
    }
  }
  cells.push(current.trim());
  return cells;
}

function isTableSeparator(line) {
  const trimmed = line.trim();
  if (!trimmed.includes("|") || !trimmed.includes("-")) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

export function renderMarkdown(source) {
  const lines = String(source ?? "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      i++;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      out.push(`<pre class="md-code"${lang ? ` data-lang="${h(lang)}"` : ""}><code>${h(buf.join("\n"))}</code></pre>`);
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      out.push(`<h${level}>${inlineMarkdown(headingMatch[2])}</h${level}>`);
      i++;
      continue;
    }

    if (/^([-*_]){3,}$/.test(trimmed)) {
      out.push("<hr>");
      i++;
      continue;
    }

    if (trimmed.startsWith(">")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${quoteLines.map((l) => `<p>${inlineMarkdown(l)}</p>`).join("")}</blockquote>`);
      continue;
    }

    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(trimmed);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim()) {
        rows.push(splitTableRow(lines[i].trim()));
        i++;
      }
      out.push(
        `<div class="md-table-wrap"><table><thead><tr>${headers.map((c) => `<th>${inlineMarkdown(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${headers.map((_, ci) => `<td>${inlineMarkdown(r[ci] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`,
      );
      continue;
    }

    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length) {
        const cur = lines[i];
        const m = cur.match(/^(\s*)[-*+]\s+(.+)$/);
        if (!m) break;
        items.push(`<li>${inlineMarkdown(m[2])}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length) {
        const m = lines[i].trim().match(/^\d+\.\s+(.+)$/);
        if (!m) break;
        items.push(`<li>${inlineMarkdown(m[1])}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,4}\s+|```|>|[-*+]\s+|\d+\.\s+|([-*_]){3,}$)/.test(lines[i].trim()) &&
      !(lines[i].trim().includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      para.push(lines[i].trim());
      i++;
    }
    out.push(`<p>${inlineMarkdown(para.join(" "))}</p>`);
  }

  return out.join("\n");
}

export function documentDownloadUrl(runId, docId, download = false) {
  if (!runId || !docId) return "#";
  return `/studio/runs/${encodeURIComponent(runId)}/documents/${encodeURIComponent(docId)}${download ? "?download=true" : ""}`;
}

export function documentCardMarkup(doc, { runId = "", compact = false } = {}) {
  if (!doc) return "";
  const keywords = doc.keywords?.length
    ? `<div class="rt-keyword-list md-doc-keywords">${doc.keywords.map((k) => `<span class="rt-keyword-chip">${h(k)}</span>`).join("")}</div>`
    : "";
  const rawUrl = runId ? documentDownloadUrl(runId, doc.id, false) : "";
  const dlUrl = runId ? documentDownloadUrl(runId, doc.id, true) : "";
  return `
    <article class="md-doc-card${compact ? " is-compact" : ""}" data-doc-card="${h(doc.id)}" data-md-view="preview">
      <header class="md-doc-head">
        <div class="md-doc-title">
          <strong>《${h(doc.title)}》</strong>
          <span class="md-doc-badge" data-ready="${Boolean(doc.ready)}">${doc.ready ? "已生成" : "待完成"}</span>
        </div>
        <div class="md-doc-toolbar">
          <div class="md-mode-switch" role="group" aria-label="文档查看方式">
            <button type="button" data-md-mode="preview" aria-pressed="true">Markdown 预览</button>
            <button type="button" data-md-mode="source" aria-pressed="false">.md 源码</button>
          </div>
          <button type="button" data-md-copy>复制 MD</button>
          ${rawUrl ? `<a class="md-doc-link" href="${rawUrl}" target="_blank" rel="noopener">新窗口 ↗</a>` : ""}
          ${dlUrl ? `<a class="md-doc-link" href="${dlUrl}" download="${h(doc.filename || `${doc.id}.md`)}">下载 .md</a>` : ""}
        </div>
      </header>
      ${keywords}
      <div class="md-rendered">${renderMarkdown(doc.markdown)}</div>
      <pre class="md-source" hidden>${h(doc.markdown)}</pre>
    </article>`;
}

export function documentTabsMarkup(docs, { runId = "", activeDocId = "", groupKey = "docs", heading = "", subtitle = "" } = {}) {
  if (!docs?.length) return "";
  const active = docs.find((d) => d.id === activeDocId) ?? docs[0];
  const tabsHtml = docs
    .map(
      (d) =>
        `<button type="button" class="md-doc-tab" data-doc-group="${h(groupKey)}" data-doc-tab="${h(d.id)}" aria-selected="${d.id === active.id}">
          <span>《${h(d.title)}》</span>
          <small>${d.ready ? "已就绪" : "草稿"}</small>
        </button>`,
    )
    .join("");
  return `
    <section class="md-doc-suite" data-doc-suite="${h(groupKey)}">
      ${heading ? `<header class="md-suite-head"><div><h4>${h(heading)}</h4>${subtitle ? `<p>${h(subtitle)}</p>` : ""}</div></header>` : ""}
      <div class="md-doc-tabs" role="tablist" aria-label="${h(heading || "Markdown 说明书")}">${tabsHtml}</div>
      ${documentCardMarkup(active, { runId })}
    </section>`;
}
