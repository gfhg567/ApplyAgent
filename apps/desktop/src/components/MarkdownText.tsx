import { Fragment, type ReactNode } from 'react';

const INLINE_TOKEN_RE = /(\*\*[^*\n]+?\*\*|__[^_\n]+?__|`[^`\n]+?`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g;

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;
  INLINE_TOKEN_RE.lastIndex = 0;

  while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    const key = `${keyPrefix}-${idx++}`;
    if (
      (token.startsWith('**') && token.endsWith('**')) ||
      (token.startsWith('__') && token.endsWith('__'))
    ) {
      nodes.push(
        <strong key={key} className="ag-md-strong">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(
        <code key={key} className="ag-md-code">
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith('[')) {
      const sep = token.indexOf('](');
      if (sep > 1) {
        const label = token.slice(1, sep);
        const url = token.slice(sep + 2, -1);
        nodes.push(
          <span key={key} className="ag-md-link" title={url}>
            {label}
          </span>,
        );
      } else {
        nodes.push(token);
      }
    } else {
      nodes.push(token);
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

/**
 * Pure-React, XSS-safe Markdown subset renderer for AI assistant chat bubbles.
 * Never uses dangerouslySetInnerHTML; cleanly renders headings, bold, inline code,
 * fenced code blocks, blockquotes, and bullet/numbered lists without raw `**` clutter.
 */
export function MarkdownText({ text }: { text: string }) {
  const normalized = (text || '').replace(/\r\n/g, '\n');
  const lines = normalized.split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;
  let blockIdx = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block
    if (trimmed.startsWith('```')) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push(
        <pre key={`b-${blockIdx++}`} className="ag-md-pre">
          <code>{codeLines.join('\n')}</code>
        </pre>,
      );
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push(<hr key={`b-${blockIdx++}`} className="ag-md-hr" />);
      i += 1;
      continue;
    }

    // Heading (# .. ####)
    const headingMatch = trimmed.match(/^#{1,4}\s+(.+)$/);
    if (headingMatch) {
      blocks.push(
        <div key={`b-${blockIdx++}`} className="ag-md-h">
          {renderInline(headingMatch[1].trim(), `h-${blockIdx}`)}
        </div>,
      );
      i += 1;
      continue;
    }

    // Blockquote (> ...)
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      blocks.push(
        <blockquote key={`b-${blockIdx++}`} className="ag-md-quote">
          {quoteLines.map((ql, qi) => (
            <Fragment key={qi}>
              {qi > 0 ? <br /> : null}
              {renderInline(ql, `q-${blockIdx}-${qi}`)}
            </Fragment>
          ))}
        </blockquote>,
      );
      continue;
    }

    // Unordered list (- / * / •)
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ''));
        i += 1;
      }
      blocks.push(
        <ul key={`b-${blockIdx++}`} className="ag-md-ul">
          {items.map((item, li) => (
            <li key={li}>{renderInline(item, `ul-${blockIdx}-${li}`)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    // Ordered list (1. / 2.)
    if (/^\d+[.)、]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+[.)、]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+[.)、]\s+/, ''));
        i += 1;
      }
      blocks.push(
        <ol key={`b-${blockIdx++}`} className="ag-md-ol">
          {items.map((item, li) => (
            <li key={li}>{renderInline(item, `ol-${blockIdx}-${li}`)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    // Regular paragraph (group consecutive plain lines)
    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i].trim();
      if (
        !cur ||
        cur.startsWith('```') ||
        cur.startsWith('>') ||
        /^#{1,4}\s+/.test(cur) ||
        /^[-*•]\s+/.test(cur) ||
        /^\d+[.)、]\s+/.test(cur) ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(cur)
      ) {
        break;
      }
      paraLines.push(cur);
      i += 1;
    }
    blocks.push(
      <p key={`b-${blockIdx++}`} className="ag-md-p">
        {paraLines.map((pl, pi) => (
          <Fragment key={pi}>
            {pi > 0 ? <br /> : null}
            {renderInline(pl, `p-${blockIdx}-${pi}`)}
          </Fragment>
        ))}
      </p>,
    );
  }

  return <div className="ag-md">{blocks}</div>;
}
